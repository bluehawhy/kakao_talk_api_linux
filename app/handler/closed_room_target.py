"""Opt-in launcher for a closed Kakao chat with operator-enrolled search evidence."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import time

from PIL import Image

from app.runtime.operation_log import legacy_line
from app.desktop.desktop_control import ClipboardProofError, DesktopControl, DesktopError, _run, desktop_transaction
from app.handler.internal_draft import _LOCAL_DISPLAY, _proc_identity, current_focus, temporary_clipboard
from app.handler.internal_room_target import RoomTargetError, assert_unique_room

_LAUNCH_DIR = Path("/data/wine/.kakao-closed-launch-v1")
API_SELF_CHAT_LAUNCH_DIR = Path("/data/wine/.kakao-web-self-room-v1")
_MAIN_TITLES = {"카카오톡", "KakaoTalk"}
_MAX_RECORD = 4096


class ClosedRoomError(DesktopError):
    _STATUS = {
        "closed_room_not_enrolled": 404,
        "search_control_unverified": 409,
        "search_text_unverified": 409,
        "search_copy_unavailable": 409,
        "search_results_changed": 409,
        "search_client_changed": 409,
        "closed_room_open_unconfirmed": 409,
        "close_self_chat_first": 409,
    }

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code
        self.status = self._STATUS[code]


def copy_guarded_search(control, guard, expected, *, receipt=None):
    """Compare an owned one-line search Edit without exposing its text."""
    guarded_error=[]
    def checked():
        try:
            guard()
        except Exception as exc:
            guarded_error.append(exc)
            raise
    def report(code):
        print("KAKAO_SEARCH_COPY",code,flush=True)
        if receipt is not None:
            receipt(code)
    checked()
    try:
        control.press("Home")
    except DesktopError:
        report("selection_start_unconfirmed")
        return "blocked"
    checked()
    try:
        control.press("shift+End")
    except DesktopError:
        report("selection_range_unconfirmed")
        return "blocked"
    checked()
    try:
        copied=control.copy_selection(timeout=1.5,guard=checked)
    except DesktopError as exc:
        if guarded_error:
            raise guarded_error[0]
        checked()
        control.press("Right")
        checked()
        report(exc.reason if isinstance(exc,ClipboardProofError) else "copy_unavailable")
        return "unavailable"
    checked()
    control.press("Right")
    checked()
    verdict="clipboard" if copied==expected else "mismatch"
    report("copy_exact" if verdict=="clipboard" else "copy_value_mismatch")
    return verdict


@dataclass(frozen=True)
class Shell:
    id: int
    pid: int
    process_start: str
    title: str
    width: int
    height: int


@dataclass(frozen=True)
class Anchor:
    rect: tuple[int, int, int, int]
    point: tuple[int, int]
    digest: str


@dataclass(frozen=True)
class SearchPlan:
    shell: Shell
    entry: Anchor
    result: Anchor
    clicks: int
    visual_readback: bool
    tab: Anchor | None = None


def shell_identity(window_id: int, *, focused=False) -> Shell:
    if window_id < 1 or not _LOCAL_DISPLAY.fullmatch(os.environ.get("DISPLAY", "")):
        raise ClosedRoomError("search_client_changed")
    try:
        title = _run("xdotool", "getwindowname", str(window_id), timeout=1).decode("utf-8").removesuffix("\n")
        if title not in _MAIN_TITLES:
            raise ClosedRoomError("search_client_changed")
        pid = int(_run("xdotool", "getwindowpid", str(window_id), timeout=1))
        if pid < 1:
            raise ClosedRoomError("search_client_changed")
        start = _proc_identity(pid)
        if focused and any(int(_run("xdotool", key, timeout=1)) != window_id
                           for key in ("getactivewindow", "getwindowfocus")):
            raise ClosedRoomError("search_client_changed")
        g = DesktopControl().window_geometry(window_id)
        return Shell(window_id, pid, start, title, g["width"], g["height"])
    except (OSError, UnicodeError, ValueError, DesktopError):
        raise ClosedRoomError("search_client_changed") from None


def _key(name: str) -> str:
    if (not isinstance(name, str) or not name.strip() or len(name) > 120 or
            not all(c.isprintable() for c in name)):
        raise ValueError("invalid room name")
    return hashlib.sha256(name.encode()).hexdigest()


def _validated_rect(shell: Shell, rect, point, *, result: bool) -> None:
    if (len(rect) != 4 or len(point) != 2 or
            not all(type(x) is int for x in (*rect, *point))):
        raise ValueError("invalid search geometry")
    left, top, width, height = rect
    x, y = point
    # A result anchor must include a list panel, not just a title or avatar.
    minimum_width = max(110, int(shell.width * .76)) if result else 45
    if not (left >= 0 and top >= 0 and width >= minimum_width and
            height >= (max(95, int(shell.height * .48)) if result else 12) and left + width <= shell.width and
            top + height <= shell.height and left <= x < left + width and top <= y < top + height):
        raise ValueError("invalid search geometry")
    if result and (shell.width - left - width > 18 or shell.height - top - height > 85):
        raise ValueError("cover the full visible search result pane")


def verified_new_foreground(name):
    try:
        focus = current_focus()
    except DesktopError:
        raise RoomTargetError("room_not_found") from None
    if focus.title != name:
        raise RoomTargetError("room_not_found")
    assert_unique_room(name, focus)
    return focus


class NativeSearch:
    def __init__(self):
        self.desktop = DesktopControl()

    def guard(self, shell: Shell, *, focused=True):
        if shell_identity(shell.id, focused=focused) != shell:
            raise ClosedRoomError("search_client_changed")

    def activate(self, shell: Shell, *, authorize):
        from app.desktop.window_switch import _measure, _require_control, _x11_foreground
        authorize()
        self.guard(shell, focused=False)
        source=_x11_foreground()
        target=_measure("main",None,self.desktop)
        if target.focus.window!=shell.id or target.focus.pid!=shell.pid or target.focus.process_start!=shell.process_start:
            raise ClosedRoomError("search_client_changed")
        if source!=shell.id:
            def approve():
                authorize()
                self.guard(shell,focused=False)
                if _measure("main",None,self.desktop)!=target or _x11_foreground()!=source:
                    raise ClosedRoomError("search_client_changed")
            _require_control("activate",target,source,approve)
        authorize()
        self.guard(shell)

    def snapshot(self, shell: Shell, anchor: Anchor) -> tuple[str, tuple[int, int]]:
        self.guard(shell)
        payload, bounds, context = self.desktop.capture_foreground_png(expected_window_id=shell.id)
        _, _, gx, gy, w, h = context
        x, y, width, height = anchor.rect
        left, top, right, bottom = gx + x, gy + y, gx + x + width, gy + y + height
        if ((w, h) != (shell.width, shell.height) or
                not (bounds[0] <= left < right <= bounds[2] and bounds[1] <= top < bottom <= bounds[3])):
            raise ClosedRoomError("search_client_changed")
        with Image.open(BytesIO(payload)) as image:
            digest = hashlib.sha256(image.crop((left, top, right, bottom)).convert("RGB").tobytes()).hexdigest()
        self.guard(shell)
        return digest, (gx + anchor.point[0], gy + anchor.point[1])

    def shortcut(self, shell: Shell):
        self.guard(shell)
        self.desktop.press("ctrl+f")

    @staticmethod
    def unicode_keys(name):
        # Only simple Korean names use the clipboard-independent path. Avoid
        # applying input-method or Unicode normalization guesses to emojis or
        # mixing two input methods in the same search.
        return (bool(name) and len(name) <= 32 and all(
            0x3131 <= ord(ch) <= 0x318E or 0xAC00 <= ord(ch) <= 0xD7A3
            for ch in name))

    def enter_query(self, shell: Shell, point, name: str, *, force_clipboard=False,
                    pointer_guard=None):
        self.guard(shell)
        if pointer_guard is None:
            self.desktop.click(*point)
        else:
            self.desktop.click_positioned(guard=pointer_guard)
        self.guard(shell)
        direct = self.unicode_keys(name) and not force_clipboard
        if direct:
            # Emit Unicode X keysyms, never shell syntax, Return, or hotkeys.
            # The registered empty input and window identity are prerequisites.
            for ch in name:
                self.guard(shell)
                self.desktop.press(f"U{ord(ch):04X}")
            time.sleep(.5)
        else:
            with temporary_clipboard(name.encode("utf-8")):
                self.guard(shell)
                self.desktop.press("ctrl+v")
                time.sleep(.75)
        try:
            self.verify_query(shell, name)
        except ClosedRoomError as exc:
            legacy_line(f"KAKAO_SEARCH_INPUT method={'unicode_keys' if direct else 'clipboard'} result={exc.code}")
            raise
        legacy_line(f"KAKAO_SEARCH_INPUT method={'unicode_keys' if direct else 'clipboard'} result=exact_copy")

    def verify_query(self, shell: Shell, name: str):
        # Retry reads only: the Qt field can repaint or acquire the selection
        # after key dispatch. Never retype, click a result, or accept a mismatch.
        mismatch = False
        for attempt in range(2):
            self.guard(shell)
            self.desktop.press("Home")
            self.guard(shell)
            self.desktop.press("shift+End")
            time.sleep(.18 if attempt == 0 else .35)
            self.guard(shell)
            try:
                query = self.desktop.copy_selection(timeout=1.5)
            except DesktopError:
                query = None
            self.guard(shell)
            if query == name:
                self.desktop.press("Right")
                return
            mismatch |= bool(query)
        self.desktop.press("Right")
        raise ClosedRoomError("search_text_unverified" if mismatch else "search_copy_unavailable")

    def choose(self, shell: Shell, point, count: int):
        self.guard(shell)
        self.desktop.click(*point)
        if count == 2:
            time.sleep(.065)
            try:
                self.guard(shell)
            except ClosedRoomError:
                # If the first click opened a new window, do not send the
                # second click into that new window.
                return
            self.desktop.click(*point)


class ClosedRoomLauncher:
    def __init__(self, directory=_LAUNCH_DIR, gui=None, clock=time.monotonic, wait=time.sleep,
                 foreground=verified_new_foreground):
        self.directory = Path(directory)
        self.gui = gui if gui is not None else NativeSearch()
        self.clock, self.wait, self.foreground = clock, wait, foreground

    def _file(self, name):
        return self.directory / (_key(name) + ".json")

    def _load(self, name: str):
        try:
            fd = os.open(self._file(name), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd) as stream:
                s = os.fstat(stream.fileno())
                if (not stat.S_ISREG(s.st_mode) or s.st_uid != os.geteuid() or
                        stat.S_IMODE(s.st_mode) != 0o600 or s.st_size > _MAX_RECORD):
                    raise ValueError("untrusted enrollment")
                return json.load(stream)
        except (OSError, ValueError):
            raise ClosedRoomError("closed_room_not_enrolled") from None

    def _store(self, name, record):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        saved = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", dir=self.directory, delete=False) as f:
                saved = f.name
                json.dump(record, f, separators=(",", ":"))
            os.replace(saved, self._file(name))
        finally:
            if saved:
                Path(saved).unlink(missing_ok=True)

    @staticmethod
    def _anchor(shell, record, *, result):
        anchor = Anchor(tuple(record["rect"]), tuple(record["point"]), record["digest"])
        _validated_rect(shell, anchor.rect, anchor.point, result=result)
        if len(anchor.digest) != 64 or not all(x in "0123456789abcdef" for x in anchor.digest):
            raise ValueError("invalid anchor")
        return anchor

    def enroll(self, stage, name, shell: Shell, rect, point, clicks, *, expected_digest=None, visual_readback=False):
        _key(name)
        result = stage == "result"
        _validated_rect(shell, rect, point, result=result)
        with desktop_transaction(timeout=5):
            if result:
                record = self._load(name)
                if Shell(**record["shell"]) != shell or clicks not in {1, 2}:
                    raise ClosedRoomError("search_client_changed")
                try:
                    self.gui.verify_query(shell, name)
                except ClosedRoomError as exc:
                    if exc.code != "search_copy_unavailable" or not visual_readback:
                        raise
                    # The authenticated preview must cover BOTH the full query
                    # and the list, not merely the selected result's row.
                    entry = self._anchor(shell, record["entry"], result=False)
                    ex, ey, ew, eh = entry.rect
                    x, y, w, h = rect
                    if (expected_digest is None or not (x <= ex and y <= ey and
                            x + w >= ex + ew and y + h >= ey + eh and point[1] >= ey + eh)):
                        raise ClosedRoomError("search_control_unverified")
                    record["visual_readback"] = True
                else:
                    record.pop("visual_readback", None)
            elif stage == "tab":
                record = self._load(name)
                if Shell(**record["shell"]) != shell:
                    raise ClosedRoomError("search_client_changed")
            else:
                record = {"shell": asdict(shell)}
            anchor = Anchor(tuple(rect), tuple(point), "")
            digest, _ = self.gui.snapshot(shell, anchor)
            if expected_digest is not None and digest != expected_digest:
                raise ClosedRoomError("search_results_changed" if result else "search_control_unverified")
            record[stage] = asdict(Anchor(anchor.rect, anchor.point, digest))
            if result:
                record["clicks"] = clicks
            self._store(name, record)

    def _wait_for_anchor(self, shell, anchor, seconds, error):
        deadline = self.clock() + seconds
        matches = 0
        # Bounded enumeration even if the monotonic source becomes unavailable.
        for _ in range(max(1, int(seconds * 8))):
            actual, point = self.gui.snapshot(shell, anchor)
            matches = matches + 1 if actual == anchor.digest else 0
            if matches == 2:
                return point
            if self.clock() >= deadline:
                break
            self.wait(.18)
        raise ClosedRoomError(error)

    def prepare_query(self, name, shell, authorize, *, visual_preview=False):
        """Enter only the enrolled name into the proven empty search control."""
        with desktop_transaction(timeout=3):
            try:
                record = self._load(name)
                if Shell(**record["shell"]) != shell:
                    raise ClosedRoomError("search_client_changed")
                entry = self._anchor(shell, record["entry"], result=False)
            except (ValueError, KeyError, TypeError):
                raise ClosedRoomError("closed_room_not_enrolled") from None
            try:
                self._wait_for_anchor(shell, entry, 1.6, "search_control_unverified")
            except ClosedRoomError as exc:
                if exc.code != "search_control_unverified":
                    raise
                # A prior paste might have worked after its first read timed
                # out. Reuse only an exact freshly copied query; no new input.
                authorize()
                try:
                    self.gui.verify_query(shell, name)
                except ClosedRoomError as error:
                    if not visual_preview or error.code != "search_copy_unavailable":
                        raise
                    # Already pasted by an earlier server attempt; preview only.
                    return True
                return False
            authorize()
            exact, point = self.gui.snapshot(shell, entry)
            if exact != entry.digest:
                raise ClosedRoomError("search_control_unverified")
            try:
                self.gui.enter_query(shell, point, name)
            except ClosedRoomError as error:
                if not visual_preview or error.code != "search_copy_unavailable":
                    raise
                return True
            return False

    def prepare_chat_tab(self, name, *, authorize):
        """Verify that the requested client is in the chat-tab search view."""
        with desktop_transaction(timeout=5):
            try:
                record = self._load(name)
                shell = Shell(**record["shell"])
                entry = self._anchor(shell, record["entry"], result=False)
                result = self._anchor(shell, record["result"], result=True)
                clicks = record["clicks"]
                if type(clicks) is not int or clicks not in {1, 2}:
                    raise ValueError("invalid click plan")
                tab = self._anchor(shell, record["tab"], result=False) if "tab" in record else None
            except (ValueError, KeyError, TypeError):
                raise ClosedRoomError("closed_room_not_enrolled") from None
            authorize()
            self.gui.activate(shell,authorize=authorize)
            seen, _ = self.gui.snapshot(shell, entry)
            if seen != entry.digest and tab is not None:
                # Only click a previously confirmed tab control in this exact
                # client. An unverified coordinate can never switch tabs.
                point = self._wait_for_anchor(shell, tab, 1.6, "search_control_unverified")
                authorize()
                exact, position = self.gui.snapshot(shell, tab)
                if exact != tab.digest or position != point:
                    raise ClosedRoomError("search_control_unverified")
                self.gui.choose(shell, point, 1)
                seen, _ = self.gui.snapshot(shell, entry)
            if seen != entry.digest:
                self.gui.shortcut(shell)
            self._wait_for_anchor(shell, entry, 2.4, "search_control_unverified")
            return SearchPlan(shell, entry, result, clicks, record.get("visual_readback") is True, tab)

    def search_chat(self, name, plan, *, authorize):
        """Enter the registered search name, without selecting or opening."""
        with desktop_transaction(timeout=5):
            field = self._wait_for_anchor(plan.shell, plan.entry, 2.4, "search_control_unverified")
            authorize()
            try:
                self.gui.enter_query(plan.shell, field, name)
            except ClosedRoomError as exc:
                if exc.code != "search_copy_unavailable" or not plan.visual_readback:
                    raise
            return self._wait_for_anchor(plan.shell, plan.result, 3.5, "search_results_changed")

    def select_chat(self, name, plan, point, *, authorize):
        """Use the verified search result; trust only the new exact native window."""
        with desktop_transaction(timeout=5):
            authorize()
            final, checked_point = self.gui.snapshot(plan.shell, plan.result)
            if final != plan.result.digest or checked_point != point:
                raise ClosedRoomError("search_results_changed")
            self.gui.choose(plan.shell, point, plan.clicks)
            return self._confirm_foreground(plan.shell, name)

    def open(self, name, *, authorize=None):
        if authorize is None:
            authorize = lambda: None
        with desktop_transaction(timeout=5):
            plan = self.prepare_chat_tab(name, authorize=authorize)
            point = self.search_chat(name, plan, authorize=authorize)
            return self.select_chat(name, plan, point, authorize=authorize)

    def _confirm_foreground(self, shell, name):
        deadline = self.clock() + 4
        for _ in range(16):
            try:
                focus = self.foreground(name)
            except RoomTargetError as exc:
                if exc.code != "room_not_found":
                    raise
            else:
                if focus.window == shell.id or focus.pid != shell.pid or focus.process_start != shell.process_start:
                    raise ClosedRoomError("closed_room_open_unconfirmed")
                return focus
            if self.clock() >= deadline:
                break
            self.wait(.22)
        raise ClosedRoomError("closed_room_open_unconfirmed")

    def open_visible(self, name, shell, anchor, *, authorize):
        """Open the operator-approved result already visible in the chat tab."""
        _key(name)
        _validated_rect(shell, anchor.rect, anchor.point, result=True)
        with desktop_transaction(timeout=5):
            authorize()
            # Deliberately do not activate any different UI, paste, or use a
            # match from the result of a failed automatic search attempt.
            self.gui.guard(shell)
            point = self._wait_for_anchor(shell, anchor, 2.4, "search_results_changed")
            authorize()
            final, checked_point = self.gui.snapshot(shell, anchor)
            if final != anchor.digest or checked_point != point:
                raise ClosedRoomError("search_results_changed")
            self.gui.choose(shell, point, 2)
            return self._confirm_foreground(shell, name)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Enroll an operator-verified Kakao search control/result.")
    parser.add_argument("stage", choices=("entry", "result", "tab"))
    parser.add_argument("--name", required=True)
    parser.add_argument("--profile", choices=("named-chat","api-self-chat"), default="named-chat")
    parser.add_argument("--window-id", type=lambda v: int(v, 0), required=True)
    parser.add_argument("--rect", nargs=4, type=int, required=True, metavar=("X","Y","W","H"))
    parser.add_argument("--point", nargs=2, type=int, required=True, metavar=("X","Y"))
    parser.add_argument("--clicks", type=int, choices=(1, 2), default=2)
    parser.add_argument("--confirm-visible-unique-result", action="store_true",
                        help="Verify the complete filtered panel and selected target; result stage only.")
    parser.add_argument("--confirm-chat-tab", action="store_true",
                        help="Verify the selected region and point belong to the chat tab only.")
    args = parser.parse_args(argv)
    from app.handler.named_chat import NamedChat
    try:
        if args.profile == "api-self-chat":
            if os.environ.get("KAKAO_API_SELF_CHAT_NAME") != args.name:
                parser.error("use the configured API self-chat target")
            directory = API_SELF_CHAT_LAUNCH_DIR
        else:
            NamedChat._allow(args.name)
            directory = _LAUNCH_DIR
        if args.stage == "result" and not args.confirm_visible_unique_result:
            parser.error("result enrollment requires operator confirmation")
        if args.stage == "tab" and not args.confirm_chat_tab:
            parser.error("chat tab enrollment requires operator confirmation")
        shell = shell_identity(args.window_id, focused=True)
        ClosedRoomLauncher(directory=directory).enroll(args.stage, args.name, shell, args.rect, args.point, args.clicks)
    except (DesktopError, RuntimeError, OSError, ValueError):
        print("Search control or result enrollment was not confirmed.", file=sys.stderr)
        return 1
    print("Search evidence enrolled. This command did not open the chat or send any message.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
