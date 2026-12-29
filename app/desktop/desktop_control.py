"""Internal X11 desktop primitives for the container's isolated display.

No HTTP routes are provided here. Callers must verify the intended window and
UI state before performing an action; command success does not prove that the
application accepted it. Human noVNC input is outside this module's lock.
"""

from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
from io import BytesIO
import os
from pathlib import Path
import re
from app.runtime.ocr_policy import require_legacy_ocr
import subprocess
import threading
import time
from typing import Callable, Iterator
from uuid import uuid4

from PIL import Image

from app.install.installer_diagnostics import installer_log
from app.runtime.operation_log import Phase, phase
from app.ocr.screen_ocr import recognize_dialog

_LOCK_PATH = Path("/tmp/kakao-desktop-control.lock")
_THREAD_LOCK = threading.RLock()
_THREAD_STATE = threading.local()
_KEY_SEQUENCE = re.compile(r"^[A-Za-z0-9_]+(?:\+[A-Za-z0-9_]+)*$")
_MAX_CLIPBOARD_BYTES = 1024 * 1024
_SETUP_WINDOW = r"^[[:space:]]*(KakaoTalk Setup|카카오톡 설치|Installer Language)[[:space:]]*$"
_CLIENT_WINDOW = r"^[[:space:]]*(KakaoTalk( Login)?|카카오톡( 로그인)?)[[:space:]]*$"


class DesktopError(RuntimeError):
    """An action failed or could not be verified."""


class DesktopCommandError(DesktopError):
    """Fixed metadata for callers; never interrogate command output for errors."""

    def __init__(self, message: str, *, kind: str, returncode: int | None = None):
        super().__init__(message)
        self.kind = kind
        self.returncode = returncode


class ClipboardProofError(DesktopError):
    """A fixed phase code, without clipboard text, markers or command output."""

    def __init__(self, reason):
        super().__init__("copy could not be confirmed")
        self.reason=reason


class DesktopLockTimeout(DesktopError):
    """Another automation operation held the desktop lock too long."""


@contextmanager
def desktop_transaction(timeout: float = 15.0) -> Iterator[None]:
    """Serialize cooperating threads and processes; supports nested calls.

    Keep compound workflows in one transaction so another worker cannot change
    the focused window or clipboard between a check and its action.
    """
    if timeout <= 0:
        raise ValueError("timeout must be positive")
    deadline = time.monotonic() + timeout
    depth = getattr(_THREAD_STATE, "depth", 0)
    fd = None
    locked = False
    try:
        with phase(Phase.DESKTOP_LOCK):
            if not _THREAD_LOCK.acquire(timeout=timeout):
                raise DesktopLockTimeout("desktop is busy")
            locked = True
            if depth == 0:
                flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
                fd = os.open(_LOCK_PATH, flags, 0o600)
                while True:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if time.monotonic() >= deadline:
                            raise DesktopLockTimeout("desktop is busy")
                        time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
            _THREAD_STATE.depth = depth + 1
        try:
            yield
        finally:
            _THREAD_STATE.depth = depth
            if fd is not None:
                fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        if fd is not None:
            os.close(fd)
        if locked:
            _THREAD_LOCK.release()


def native_context_env(xid: int, *, main_xid: int | None = None) -> dict[str, str]:
    """Private server-selected Wine scope; never accept a browser HWND/XID."""
    if type(xid) is not int or not 0 < xid <= 0xffffffff:
        raise DesktopError("native_window_context_unverified")
    if main_xid is not None and (type(main_xid) is not int or not 0 < main_xid <= 0xffffffff):
        raise DesktopError("native_window_context_unverified")
    env = os.environ.copy()
    env["KAKAO_EXPECTED_XID"] = str(xid)
    env.pop("KAKAO_MAIN_CONTEXT_XID", None)
    if main_xid is not None:
        env["KAKAO_MAIN_CONTEXT_XID"] = str(main_xid)
    return env


def _run(*args: str, input_bytes: bytes | None = None, timeout: float = 5.0,
         expected_xid: int | None = None, main_xid: int | None = None,
         capture_with_input: bool = False) -> bytes:
    """Do not log arguments, output, clipboard content, or screenshots."""
    operation = " ".join(args[:2])
    options = {}
    if expected_xid is not None:
        if args[:2] != ("wine", "/opt/kakao/kakao-accessibility.exe"):
            raise DesktopError("native_window_context_unverified")
        options["env"] = native_context_env(expected_xid, main_xid=main_xid)
    elif main_xid is not None:
        raise DesktopError("native_window_context_unverified")
    from app.handler.favorite_request import bounded_room_timeout
    timeout=bounded_room_timeout(timeout)
    started=time.monotonic()
    try:
        if timeout<=0:
            raise subprocess.TimeoutExpired(args[:2],timeout)
        result = None
        if input_bytes is None and expected_xid is not None and main_xid is None:
            from app.desktop.observation_worker import observe
            result = observe(args, options["env"], timeout)
        if result is None:
            # A failed pooled observation may fall back only within the
            # original pure-read budget; it is not a new full timeout.
            remaining=bounded_room_timeout(timeout-(time.monotonic()-started))
            if remaining<=0:
                raise subprocess.TimeoutExpired(args[:2],timeout)
            result = subprocess.run(
                args,
                input=input_bytes,
                stdin=subprocess.DEVNULL if input_bytes is None else None,
                # xclip -in forks a clipboard owner; do not leave a captured stdout
                # pipe open in that background process.
                stdout=subprocess.DEVNULL if input_bytes is not None and not capture_with_input else subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=remaining,
                check=False,
                **options,
            )
    except subprocess.TimeoutExpired as exc:
        raise DesktopCommandError(f"{operation} timed out after {timeout:.1f}s", kind="timeout") from exc
    except OSError as exc:
        raise DesktopCommandError(f"{operation} is unavailable", kind="unavailable") from exc
    if result.returncode:
        raise DesktopCommandError(f"{operation} failed with exit code {result.returncode}",
                                  kind="exit", returncode=result.returncode)
    return result.stdout or b""


def _positive_int(value: int, name: str) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value


class DesktopControl:
    """Use only within the container X11 session, not the host Wayland desktop."""

    def screen_size(self) -> tuple[int, int]:
        with desktop_transaction():
            try:
                width, height = map(int, _run("xdotool", "getdisplaygeometry").split())
                return _positive_int(width, "width"), _positive_int(height, "height")
            except ValueError as exc:
                raise DesktopError("could not determine screen geometry") from exc

    def screenshot_png(self, *, timeout: float = 10.0) -> bytes:
        """Return PNG bytes in memory; no screenshot file or log is created."""
        with desktop_transaction():
            data = _run("scrot", "-", timeout=timeout)
            if not data.startswith(b"\x89PNG\r\n\x1a\n"):
                raise DesktopError("screen capture did not return PNG data")
            return data

    def capture_foreground_png(self, *, expected_window_id=None):
        """Bind existing screenshot access to the real foreground, without input."""
        def context():
            # Unlike generic desktop OCR, don't guess the focus from titled windows.
            window_id = _positive_int(int(_run("xdotool", "getactivewindow", timeout=2).strip()), "window_id")
            title = _run("xdotool", "getwindowname", str(window_id), timeout=2)
            if not title.strip() or (expected_window_id is not None and window_id != expected_window_id):
                raise DesktopError("foreground window unavailable")
            return window_id, title, self.window_geometry(window_id)

        with desktop_transaction(timeout=2.0):
            try:
                window_id, title, geometry = context()
                png = self.screenshot_png()
                if context() != (window_id, title, geometry):
                    raise DesktopError("foreground window changed during capture")
                gx, gy, w, h = (geometry[key] for key in ("x", "y", "width", "height"))
                with Image.open(BytesIO(png)) as image:
                    bounds = max(0, gx), max(0, gy), min(image.width, gx + w), min(image.height, gy + h)
                if bounds[2] <= bounds[0] or bounds[3] <= bounds[1]:
                    raise DesktopError("foreground window outside screen")
            except (ValueError, OSError) as exc:
                raise DesktopError("foreground capture failed") from exc
        # Appearance and title are not used as Kakao room identity.
        return png, bounds, (window_id, hashlib.sha256(title).hexdigest(), gx, gy, w, h)

    def capture_foreground_region(self, rect, *, expected_window_id=None):
        """Read exactly a visible in-window rectangle from a bound frame."""
        png, bounds, context = self.capture_foreground_png(expected_window_id=expected_window_id)
        left, top, right, bottom = rect
        if not (bounds[0] <= left < right <= bounds[2] and bounds[1] <= top < bottom <= bounds[3]):
            raise DesktopError("region outside foreground window")
        try:
            with Image.open(BytesIO(png)) as image:
                crop = image.crop(rect).convert("RGB")
        except (ValueError, OSError) as exc:
            raise DesktopError("foreground crop failed") from exc
        return crop, (*context, *rect)

    def recognize_screen(self, *, ocr_language: str | None = None) -> dict[str, object]:
        """Read window text and keep word boxes in virtual screen coordinates."""
        require_legacy_ocr()
        with desktop_transaction(timeout=8.0):
            window = self.active_window()
            geometry = self.window_geometry(int(window["id"]))
            png = self.screenshot_png()

        title = str(window.get("title", ""))
        normalized_title = title.casefold()
        # Installer dialogs currently render their copy in English. Using the
        # Korean+English model on these short, compact messages tends to split
        # English words into punctuation and stray characters (for example,
        # the KakaoTalk current-user warning). Keep the normal desktop OCR
        # bilingual, and use the English model only for known installer UI.
        installer_window = any(name in normalized_title for name in (
            "wine mono", "kakaotalk setup",
        ))
        kakao_window = any(name in normalized_title for name in ("kakaotalk", "카카오"))
        language = ocr_language or (
            "eng" if installer_window else "kor" if kakao_window else "kor+eng"
        )
        if language not in {"eng", "kor", "kor+eng"}:
            raise ValueError("unsupported OCR language profile")
        try:
            with Image.open(BytesIO(png)) as image:
                width, height = image.size
                left = max(0, geometry["x"])
                top = max(0, geometry["y"])
                right = min(width, geometry["x"] + geometry["width"])
                bottom = min(height, geometry["y"] + geometry["height"])
                if right <= left or bottom <= top:
                    left, top, right, bottom = 0, 0, width, height
                crop = image.crop((left, top, right, bottom)).convert("RGB")
            pages, selected, scale = recognize_dialog(
                crop, origin=(left, top), language=language, window_title=title,
            )
        except (OSError, ValueError) as exc:
            raise DesktopError("screen OCR could not complete") from exc

        return {
            "click_performed": False,
            "screen": {"width": width, "height": height},
            "active_window": window,
            "window_geometry": geometry,
            "language": selected["language"],
            "ocr_selection": {"psm": selected["psm"], "quality_score": selected["quality_score"]},
            "recognition_region": {
                "x": left, "y": top, "width": right - left, "height": bottom - top,
                "scale_x": round(scale[0], 2), "scale_y": round(scale[1], 2),
            },
            "ocr": pages,
        }

    def observe_kakao_windows(self) -> str:
        """Disambiguate setup and the foreground client using X11 IDs, never pixels."""
        def visible_ids(pattern: str) -> set[int]:
            try:
                result = subprocess.run(
                    ("xdotool", "search", "--onlyvisible", "--name", pattern),
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    timeout=3, check=False,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise DesktopError("KakaoTalk window check unavailable") from exc
            if result.returncode == 0 and result.stdout.strip() and not result.stderr:
                try:
                    return {_positive_int(int(value), "window_id") for value in result.stdout.split()}
                except ValueError as exc:
                    raise DesktopError("KakaoTalk window check returned invalid IDs") from exc
            if result.returncode == 1 and not result.stderr and not result.stdout.strip():
                return set()
            raise DesktopError("KakaoTalk window check unavailable")

        def active_main_fallback() -> bool:
            # A visible-name regex search can miss an actual Wine main
            # window even while that exact HWND is active (observed on Xvfb).
            # Do not activate or scan unrelated windows, and do not interpret
            # an arbitrary chat title or another process as the main client.
            def xid(command: str, *, allow_empty=False) -> int:
                try:
                    raw=_run("xdotool",command,timeout=2).strip()
                except DesktopCommandError as exc:
                    if not allow_empty or exc.kind!="exit" or exc.returncode!=1:
                        raise
                    raw=b"0"
                if not re.fullmatch(rb"[0-9]{1,10}",raw) or not 0<=int(raw)<=0xffffffff:
                    raise DesktopError("KakaoTalk active window check unverified")
                value=int(raw)
                if value==0:
                    # Legitimate headless/no-active state after two empty
                    # searches. Do not turn a missing property, nonzero ID,
                    # command outage or partial parse into "none".
                    if not allow_empty:
                        raise DesktopError("KakaoTalk active window check unverified")
                    prop=_run("xprop","-root","-notype","_NET_ACTIVE_WINDOW",timeout=2)
                    if not re.fullmatch(rb"_NET_ACTIVE_WINDOW: window id # 0x0(?:\n)?",prop):
                        raise DesktopError("KakaoTalk active window absence unverified")
                return value

            def title(window: int) -> str:
                try:
                    return _run("xdotool","getwindowname",str(window),
                                timeout=2).decode("utf-8").removesuffix("\n")
                except UnicodeError:
                    raise DesktopError("KakaoTalk active window check unverified") from None

            def window_class(window: int) -> str:
                raw=_run("xprop","-id",hex(window),"-notype","WM_CLASS",timeout=2)
                match=re.fullmatch(rb'WM_CLASS\s*=\s*"([A-Za-z0-9.]+)",\s*"([A-Za-z0-9.]+)"\s*',raw)
                if not match:
                    raise DesktopError("KakaoTalk active window class unverified")
                left,right=(part.decode("ascii").lower() for part in match.groups())
                return left if left==right else ""

            def viewable(window: int) -> bool:
                raw=_run("env","LC_ALL=C","xwininfo","-id",hex(window),timeout=2)
                states=re.findall(rb"^\s*Map State:\s*([A-Za-z]+)\s*$",raw,re.M)
                if len(states)!=1:
                    raise DesktopError("KakaoTalk active window map unverified")
                return states[0]==b"IsViewable"

            # This is readiness (not keyboard ownership). The active
            # client's focused child may differ from its top-level XID; UIA
            # login and all actual action paths independently check focus.
            active=xid("getactivewindow",allow_empty=True)
            if active==0:
                return False
            first_title=title(active)
            if first_title not in {"KakaoTalk","카카오톡"}:
                return False
            first_class=window_class(active)
            if first_class not in {"kakaotalkui.exe","kakaotalk.exe"}:
                return False
            if not viewable(active):
                raise DesktopError("KakaoTalk active window map unverified")
            if (title(active)!=first_title or window_class(active)!=first_class or
                    not viewable(active) or xid("getactivewindow")!=active):
                raise DesktopError("KakaoTalk active window changed")
            return True

        setup = visible_ids(_SETUP_WINDOW)
        client = visible_ids(_CLIENT_WINDOW)
        if not setup:
            if client:
                return "client"
            if active_main_fallback():
                installer_log("installer_complete","active_main_window_verified")
                return "client"
            return "none"
        if client:
            # A mapped installer can remain behind the actual login window.
            # Use the real X11 focus, not active_window()'s visible-area
            # fallback, which could promote a background or unrelated window.
            try:
                focused = _positive_int(int(_run("xdotool", "getactivewindow", timeout=3).strip()), "window_id")
            except (DesktopError, ValueError):
                return "setup"
            if focused in client and focused not in setup:
                return "client"
        return "setup"

    def active_window(self) -> dict[str, object]:
        with desktop_transaction():
            active_error = None
            try:
                window_id = _positive_int(int(_run("xdotool", "getactivewindow").strip()), "window_id")
                title = _run("xdotool", "getwindowname", str(window_id)).decode("utf-8", errors="replace").rstrip("\n")
                if title:
                    return {"id": window_id, "title": title}
                active_error = DesktopError("active window has no title")
            except (DesktopError, ValueError) as exc:
                active_error = exc

            # Some headless X11 window-manager states have no EWMH active
            # window even though KakaoTalk is visible in the VNC framebuffer.
            # In that case, search mapped windows and prefer a KakaoTalk window.
            try:
                output = _run("xdotool", "search", "--onlyvisible", "--name", ".")
            except DesktopError as exc:
                raise DesktopError(
                    f"active window lookup failed ({active_error}); visible window search failed ({exc})"
                ) from exc

            candidates = []
            for value in output.decode("ascii", errors="ignore").splitlines()[:40]:
                try:
                    candidate_id = _positive_int(int(value), "window_id")
                    candidate_title = _run(
                        "xdotool", "getwindowname", str(candidate_id), timeout=2.0,
                    ).decode("utf-8", errors="replace").rstrip("\n")
                    if not candidate_title.strip():
                        continue
                    geometry = self.window_geometry(candidate_id)
                except (DesktopError, ValueError):
                    continue
                area = geometry["width"] * geometry["height"]
                candidates.append((candidate_id, candidate_title, area))

            if not candidates:
                raise DesktopError(
                    f"active window lookup failed ({active_error}); no visible titled windows found"
                ) from active_error

            kakao_windows = [
                candidate for candidate in candidates
                if any(marker in candidate[1].casefold() for marker in ("kakao", "카카오", "wine mono"))
            ]
            window_id, title, _ = max(kakao_windows or candidates, key=lambda item: item[2])
            return {"id": window_id, "title": title}

    def activate_window(self, window_id: int) -> None:
        with desktop_transaction():
            _run("xdotool", "windowactivate", "--sync", str(_positive_int(window_id, "window_id")))

    def raise_active_window(self, window_id: int, *, guard: Callable[[], None]) -> bool:
        """Raise only the positively verified active client or its WM frame.

        No closing/minimizing other windows, clicks, or persistent above state.
        Openbox reparents clients: raising a child inside its frame is not
        sufficient to resolve overlapping top-level windows.
        """
        window_id = _positive_int(window_id, "window_id")

        def parent_chain(xid):
            raw = _run("xwininfo", "-id", hex(xid), "-tree", timeout=1).decode("utf-8", errors="replace")
            pair=[]
            for label in ("Root window id", "Parent window id"):
                matches=re.findall(r"^\s*"+label+r": (0x[0-9a-fA-F]+)\b",raw,re.M)
                if len(matches)!=1:
                    raise DesktopError("window ancestry unverified")
                pair.append(int(matches[0],16))
            if not all(pair):
                raise DesktopError("window ancestry unverified")
            return tuple(pair)

        with desktop_transaction():
            guard()
            try:
                root,parent=parent_chain(window_id)
                frame=window_id if parent==root else parent
                if parent!=root and parent_chain(frame)!=(root,root):
                    return False
                guard()
                if parent_chain(window_id)!=(root,parent):
                    return False
                # Exactly the same client and parent chain must still be present.
                _run("xdotool","windowraise",str(frame),timeout=1)
                guard()
                return parent_chain(window_id)==(root,parent)
            except (DesktopError,OSError,UnicodeError,ValueError):
                # Recheck outside the exception path; a changed foreground is
                # not a harmless inability to raise the frame.
                guard()
                return False

    def window_geometry(self, window_id: int) -> dict[str, int]:
        """Return the window's X11 geometry without executing shell output."""
        with desktop_transaction():
            output = _run("xdotool", "getwindowgeometry", "--shell", str(_positive_int(window_id, "window_id")))
            fields: dict[str, int] = {}
            try:
                for line in output.decode("ascii").splitlines():
                    name, separator, value = line.partition("=")
                    if separator and name in {"X", "Y", "WIDTH", "HEIGHT"}:
                        fields[name] = int(value)
                if set(fields) != {"X", "Y", "WIDTH", "HEIGHT"}:
                    raise ValueError("geometry is incomplete")
                _positive_int(fields["WIDTH"], "width")
                _positive_int(fields["HEIGHT"], "height")
            except (ValueError, UnicodeDecodeError) as exc:
                raise DesktopError("could not determine window geometry") from exc
            return {"x": fields["X"], "y": fields["Y"], "width": fields["WIDTH"], "height": fields["HEIGHT"]}

    def click(self, x: int, y: int, *, button: int = 1, count: int = 1) -> None:
        """Screen-absolute coordinates; valid buttons are left, middle, right."""
        if type(x) is not int or type(y) is not int or x < 0 or y < 0:
            raise ValueError("coordinates must be non-negative integers")
        if type(button) is not int or button not in (1, 2, 3):
            raise ValueError("invalid mouse button")
        if type(count) is not int or count not in (1, 2):
            raise ValueError("count must be 1 or 2")
        with desktop_transaction():
            width, height = self.screen_size()
            if not (0 <= x < width and 0 <= y < height):
                raise ValueError("coordinates outside the virtual display")
            try:
                # --sync can wait indefinitely when Wine's modal loop temporarily
                # blocks pointer acknowledgements. Move and click as separate
                # commands so the click is still sent without that handshake.
                _run("xdotool", "mousemove", str(x), str(y))
                _run("xdotool", "click", "--repeat", str(count), "--delay", "100", str(button))
            except DesktopError as exc:
                raise DesktopError(f"mouse input at ({x}, {y}) failed: {exc}") from exc

    def click_positioned(self, *, guard, count: int = 1) -> None:
        """Dispatch one guarded gesture at the already-settled pointer."""
        if type(count) is not int or count not in (1, 2):
            raise ValueError("count must be 1 or 2")
        with desktop_transaction():
            guard()
            _run("xdotool", "click", "--repeat", str(count), "--delay", "100", "1")

    def click_named_button(
        self,
        *,
        window_title: str,
        button_names: tuple[str, ...],
        ocr_language: str = "kor+eng",
        fallback_ratio: tuple[float, float] | None = None,
        fallback_button_name: str | None = None,
        fallback_key: str | None = None,
        prefer_bottommost: bool = False,
        prefer_topmost: bool = False,
        installer_step: str | None = None,
        expected_window: dict[str, object] | None = None,
        ocr_condition: Callable[[str], bool] | None = None,
        dispatch_guard: Callable[[], bool] | None = None,
    ) -> dict[str, object]:
        """Click OCR-detected text in a named window, with an optional safe fallback."""
        if not isinstance(window_title, str) or not window_title.strip():
            raise ValueError("window_title is required")
        if not button_names or any(not isinstance(name, str) or not name.strip() for name in button_names):
            raise ValueError("button_names are required")

        normalize = lambda value: re.sub(r"[^0-9a-z가-힣]", "", value.casefold())
        accepted = {normalize(name) for name in button_names}

        def record(event: str, **metrics: str | int | bool) -> None:
            if installer_step is not None:
                installer_log(installer_step, event, **metrics)

        def dispatch(method: str, action, *args) -> None:
            if dispatch_guard is not None and not dispatch_guard():
                record("input_not_dispatched", reason="dispatch_not_authorized")
                raise DesktopError("installer input was not authorized")
            record("input_dispatch_started", method=method)
            try:
                action(*args)
            except DesktopError:
                # The command can fail or time out after X11 received the input.
                record("input_dispatch_unconfirmed", method=method)
                raise
            record("input_dispatched", method=method)
        with desktop_transaction():
            window = self.active_window()
            title = str(window["title"])
            if expected_window is not None and window != expected_window:
                record("input_not_dispatched", reason="unexpected_window")
                raise DesktopError("active window changed after installer notice verification")
            if window_title.casefold() not in title.casefold():
                record("input_not_dispatched", reason="unexpected_window")
                raise DesktopError("active window title does not match")
            geometry = self.window_geometry(int(window["id"]))
            png = _run("scrot", "-", timeout=10.0)
            candidates: list[tuple[float, int, int, int, int, str]] = []
            left = max(0, geometry["x"])
            top = max(0, geometry["y"])
            with Image.open(BytesIO(png)) as image:
                screen_width, screen_height = image.size
                right = min(screen_width, geometry["x"] + geometry["width"])
                bottom = min(screen_height, geometry["y"] + geometry["height"])
                if right <= left or bottom <= top:
                    left, top, right, bottom = 0, 0, screen_width, screen_height
                crop = image.crop((left, top, right, bottom)).convert("RGB")
            try:
                pages, _, _ = recognize_dialog(
                    crop, origin=(left, top), language=ocr_language, window_title=title,
                )
            except (OSError, ValueError) as exc:
                record("input_not_dispatched", reason="button_ocr_failed")
                raise DesktopError("button text recognition could not complete") from exc

            if ocr_condition is not None and not any(
                ocr_condition(str(page.get("text", ""))) for page in pages
            ):
                record("input_not_dispatched", reason="dialog_body_changed")
                raise DesktopError("installer notice text changed before clicking")

            # Reuse the same active-window OCR and localized footer pass shown
            # to the user. This keeps button clicks aligned with the visible
            # OCR coordinates instead of running a separate full-screen read.
            rejected_label = rejected_invalid = rejected_confidence = rejected_position = 0
            for page in pages:
                minimum_confidence = 15 if page.get("psm") in (6, 7) else 20
                for item in page.get("words", []):
                    text = str(item.get("text", "")).strip()
                    if normalize(text) not in accepted:
                        rejected_label += 1
                        continue
                    try:
                        box = item["box"]
                        word_x = int(box["x"])
                        word_y = int(box["y"])
                        width = int(box["width"])
                        height = int(box["height"])
                        confidence = float(item["confidence"])
                    except (KeyError, TypeError, ValueError):
                        rejected_invalid += 1
                        continue
                    if confidence < minimum_confidence:
                        rejected_confidence += 1
                        continue
                    center_x = word_x + width // 2
                    center_y = word_y + height // 2
                    if not (geometry["x"] <= center_x < geometry["x"] + geometry["width"]):
                        rejected_position += 1
                        continue
                    if not (geometry["y"] <= center_y < geometry["y"] + geometry["height"]):
                        rejected_position += 1
                        continue
                    if not (prefer_bottommost or prefer_topmost):
                        if center_x < geometry["x"] + geometry["width"] * 0.45:
                            rejected_position += 1
                            continue
                        if center_y < geometry["y"] + geometry["height"] * 0.58:
                            rejected_position += 1
                            continue
                    candidates.append((confidence, center_x, center_y, width, height, text))

            record(
                "button_candidates",
                accepted=len(candidates), rejected_label=rejected_label,
                rejected_invalid=rejected_invalid, rejected_confidence=rejected_confidence,
                rejected_position=rejected_position,
            )

            # OCR may take several seconds. Never send a click or Return to a
            # different window if the wizard lost focus during recognition.
            if self.active_window() != window:
                record("input_not_dispatched", reason="focus_changed")
                raise DesktopError("active window changed during button recognition")
            if not candidates:
                if fallback_key is not None:
                    dispatch("keyboard_fallback", self.press, fallback_key)
                    return {
                        "window_title": title,
                        "button_name": fallback_button_name or f"{button_names[0]} (keyboard fallback)",
                        "confidence": 0.0,
                        "x": None,
                        "y": None,
                    }
                if fallback_ratio is None:
                    record("input_not_dispatched", reason="no_accepted_button")
                    raise DesktopError("named button was not found in the active window")
                ratio_x, ratio_y = fallback_ratio
                if not (0.5 <= ratio_x <= 0.98 and 0.6 <= ratio_y <= 0.98):
                    raise ValueError("fallback button position is outside the safe button area")
                x = geometry["x"] + round(geometry["width"] * ratio_x)
                y = geometry["y"] + round(geometry["height"] * ratio_y)
                dispatch("position_fallback", self.click, x, y)
                return {
                    "window_title": title,
                    "button_name": fallback_button_name or f"{button_names[0]} (position fallback)",
                    "confidence": 0.0,
                    "x": x,
                    "y": y,
                }
            if prefer_bottommost:
                confidence, x, y, _, _, label = max(candidates, key=lambda item: (item[2], item[1], item[0]))
            elif prefer_topmost:
                confidence, x, y, _, _, label = min(candidates, key=lambda item: (item[2], -item[0], item[1]))
            else:
                confidence, x, y, _, _, label = max(candidates, key=lambda item: (item[0], item[1], item[2]))
            dispatch("ocr_click", self.click, x, y)
            return {
                "window_title": title,
                "button_name": label,
                "confidence": round(confidence, 1),
                "x": x,
                "y": y,
            }

    def scroll(self, direction: str, *, steps: int = 1) -> None:
        """Scroll at the current pointer location."""
        buttons = {"up": "4", "down": "5", "left": "6", "right": "7"}
        if direction not in buttons or type(steps) is not int or not 1 <= steps <= 100:
            raise ValueError("invalid scroll request")
        with desktop_transaction():
            _run("xdotool", "click", "--repeat", str(steps), "--delay", "50", buttons[direction], timeout=10.0)

    def press(self, keys: str) -> None:
        """Send one X11 key or combination, e.g. Return or ctrl+shift+a."""
        if not isinstance(keys, str) or len(keys) > 100 or not _KEY_SEQUENCE.fullmatch(keys):
            raise ValueError("invalid key combination")
        with desktop_transaction():
            _run("xdotool", "key", "--clearmodifiers", keys)

    def set_clipboard(self, text: str) -> None:
        if not isinstance(text, str):
            raise TypeError("clipboard content must be text")
        data = text.encode("utf-8")
        if len(data) > _MAX_CLIPBOARD_BYTES:
            raise ValueError("clipboard content is too large")
        with desktop_transaction():
            _run("xclip", "-selection", "clipboard", "-in", input_bytes=data)

    def get_clipboard(self, *, timeout: float = 5.0) -> str:
        if not 0 < timeout <= 30:
            raise ValueError("invalid clipboard timeout")
        with desktop_transaction():
            data = _run("xclip", "-selection", "clipboard", "-out", timeout=timeout)
            if len(data) > _MAX_CLIPBOARD_BYTES:
                raise DesktopError("clipboard content is too large")
            try:
                return data.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise DesktopError("clipboard does not contain UTF-8 text") from exc

    def paste_text(self, text: str) -> None:
        """Set the clipboard and paste without pressing Enter or sending a message."""
        with desktop_transaction():
            self.set_clipboard(text)
            self.press("ctrl+v")

    def copy_selection(self, *, timeout: float = 3.0, guard=None) -> str:
        """Copy the current selection; reject unchanged clipboard on failure."""
        if not 0 < timeout <= 30:
            raise ValueError("invalid copy timeout")
        with desktop_transaction(timeout=max(15.0, timeout + 5.0)):
            if guard is not None:
                guard()
            marker = "kakao-copy-marker-" + uuid4().hex
            try:
                self.set_clipboard(marker)
            except (DesktopError,OSError) as exc:
                if guard is None:
                    raise
                raise ClipboardProofError("marker_write_failed") from exc
            if guard is not None:
                guard()
                # Writing the marker is not enough: otherwise an old
                # clipboard value might be mistaken for this exact copy.
                marker_ready=False
                read_marker=False
                for _ in range(3):
                    try:
                        actual=self.get_clipboard(timeout=.3)
                    except (DesktopError,OSError):
                        time.sleep(.03)
                        continue
                    read_marker=True
                    if actual==marker:
                        marker_ready=True
                        break
                    time.sleep(.03)
                if not marker_ready:
                    raise ClipboardProofError("marker_unverified" if read_marker else "marker_read_failed")
                guard()
            try:
                self.press("ctrl+c")
            except (DesktopError,OSError) as exc:
                if guard is None:
                    raise
                raise ClipboardProofError("copy_key_unconfirmed") from exc
            deadline = time.monotonic() + timeout
            marker_still_owned=False
            while time.monotonic() < deadline:
                try:
                    value = self.get_clipboard(timeout=min(0.5, max(0.05, deadline - time.monotonic())))
                except DesktopError:
                    time.sleep(0.05)
                    continue
                if guard is not None:
                    guard()
                if value != marker:
                    return value
                marker_still_owned=True
                time.sleep(0.05)
            if guard is not None:
                raise ClipboardProofError("copy_marker_unchanged_timeout" if marker_still_owned else "copy_read_failed")
            raise DesktopError("copy could not be confirmed")
