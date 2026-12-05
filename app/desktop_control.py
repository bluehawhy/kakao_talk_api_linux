"""Internal X11 desktop primitives for the container's isolated display.

No HTTP routes are provided here. Callers must verify the intended window and
UI state before performing an action; command success does not prove that the
application accepted it. Human noVNC input is outside this module's lock.
"""

from __future__ import annotations

from contextlib import contextmanager
import fcntl
from io import BytesIO
import os
from pathlib import Path
import re
import subprocess
import threading
import time
from typing import Iterator
from uuid import uuid4

from PIL import Image, ImageFilter, ImageOps

_LOCK_PATH = Path("/tmp/kakao-desktop-control.lock")
_THREAD_LOCK = threading.RLock()
_THREAD_STATE = threading.local()
_KEY_SEQUENCE = re.compile(r"^[A-Za-z0-9_]+(?:\+[A-Za-z0-9_]+)*$")
_MAX_CLIPBOARD_BYTES = 1024 * 1024


class DesktopError(RuntimeError):
    """An action failed or could not be verified."""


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
    if not _THREAD_LOCK.acquire(timeout=timeout):
        raise DesktopLockTimeout("desktop is busy")
    depth = getattr(_THREAD_STATE, "depth", 0)
    fd = None
    try:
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
        _THREAD_LOCK.release()


def _run(*args: str, input_bytes: bytes | None = None, timeout: float = 5.0) -> bytes:
    """Do not log arguments, output, clipboard content, or screenshots."""
    try:
        result = subprocess.run(
            args,
            input=input_bytes,
            stdin=subprocess.DEVNULL if input_bytes is None else None,
            # xclip -in forks a clipboard owner; do not leave a captured stdout
            # pipe open in that background process.
            stdout=subprocess.DEVNULL if input_bytes is not None else subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DesktopError(f"{args[0]} could not complete") from exc
    if result.returncode:
        raise DesktopError(f"{args[0]} failed with exit code {result.returncode}")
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

    def screenshot_png(self) -> bytes:
        """Return PNG bytes in memory; no screenshot file or log is created."""
        with desktop_transaction():
            data = _run("scrot", "-", timeout=10.0)
            if not data.startswith(b"\x89PNG\r\n\x1a\n"):
                raise DesktopError("screen capture did not return PNG data")
            return data

    def recognize_screen(self) -> dict[str, object]:
        """OCR the active window enlarged, returning word boxes in screen coordinates."""
        with desktop_transaction(timeout=45.0):
            png = _run("scrot", "-", timeout=10.0)
            if not png.startswith(b"\x89PNG\r\n\x1a\n"):
                raise DesktopError("screen capture did not return PNG data")
            width, height = map(int, _run("xdotool", "getdisplaygeometry").split())
            window = self.active_window()
            geometry = self.window_geometry(int(window["id"]))
            title = str(window.get("title", "")).casefold()
            language = "eng" if "wine mono" in title else "kor+eng"
            try:
                screen_image = Image.open(BytesIO(png)).convert("L")
                left = max(0, geometry["x"])
                top = max(0, geometry["y"])
                right = min(screen_image.width, geometry["x"] + geometry["width"])
                bottom = min(screen_image.height, geometry["y"] + geometry["height"])
                if right <= left or bottom <= top:
                    left, top, right, bottom = 0, 0, screen_image.width, screen_image.height
                crop = screen_image.crop((left, top, right, bottom))
                scale = min(3.0, max(1.0, 900.0 / max(1, crop.height)))
                resized = crop.resize(
                    (max(1, round(crop.width * scale)), max(1, round(crop.height * scale))),
                    Image.Resampling.LANCZOS,
                )
                enhanced = ImageOps.autocontrast(resized).filter(
                    ImageFilter.UnsharpMask(radius=1.5, percent=140, threshold=3)
                )
                scaled_png = BytesIO()
                enhanced.save(scaled_png, format="PNG")
                ocr_image = scaled_png.getvalue()
                scale_x = enhanced.width / crop.width
                scale_y = enhanced.height / crop.height
            except (OSError, ValueError) as exc:
                raise DesktopError("could not prepare active window for OCR") from exc

            page_results: list[dict[str, object]] = []
            for page_mode in ("6", "11", "12"):
                try:
                    result = subprocess.run(
                        ["tesseract", "stdin", "stdout", "-l", language, "--psm", page_mode,
                         "-c", "user_defined_dpi=300", "-c", "preserve_interword_spaces=1", "tsv"],
                        input=ocr_image,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        timeout=20.0,
                        check=False,
                    )
                except (OSError, subprocess.TimeoutExpired) as exc:
                    raise DesktopError("screen OCR could not complete") from exc
                if result.returncode:
                    error = result.stderr.decode("utf-8", errors="replace")[-500:]
                    raise DesktopError(f"screen OCR failed in PSM {page_mode}: {error.strip()}")

                words: list[dict[str, object]] = []
                lines: dict[tuple[str, str, str, str], list[str]] = {}
                for row in result.stdout.decode("utf-8", errors="replace").splitlines()[1:]:
                    fields = row.split("\t", 11)
                    if len(fields) != 12 or fields[0] != "5":
                        continue
                    try:
                        word_left, word_top, word_width, word_height = map(int, fields[6:10])
                        confidence = float(fields[10])
                    except ValueError:
                        continue
                    text = fields[11].strip()
                    if not text:
                        continue
                    box_left = left + round(word_left / scale_x)
                    box_top = top + round(word_top / scale_y)
                    box_width = max(1, round(word_width / scale_x))
                    box_height = max(1, round(word_height / scale_y))
                    words.append({
                        "text": text,
                        "confidence": round(confidence, 1),
                        "box": {"x": box_left, "y": box_top, "width": box_width, "height": box_height},
                    })
                    lines.setdefault((fields[1], fields[2], fields[3], fields[4]), []).append(text)
                page_results.append({
                    "psm": int(page_mode),
                    "text": "\n".join(" ".join(parts) for parts in lines.values()),
                    "words": words,
                    "word_count": len(words),
                })

            return {
                "click_performed": False,
                "screen": {"width": width, "height": height},
                "active_window": window,
                "window_geometry": geometry,
                "language": language,
                "recognition_region": {
                    "x": left,
                    "y": top,
                    "width": right - left,
                    "height": bottom - top,
                    "scale_x": round(scale_x, 2),
                    "scale_y": round(scale_y, 2),
                },
                "ocr": page_results,
            }

    def active_window(self) -> dict[str, object]:
        with desktop_transaction():
            try:
                window_id = _positive_int(int(_run("xdotool", "getactivewindow").strip()), "window_id")
                title = _run("xdotool", "getwindowname", str(window_id)).decode("utf-8", errors="replace").rstrip("\n")
            except ValueError as exc:
                raise DesktopError("could not determine active window") from exc
            return {"id": window_id, "title": title}

    def activate_window(self, window_id: int) -> None:
        with desktop_transaction():
            _run("xdotool", "windowactivate", "--sync", str(_positive_int(window_id, "window_id")))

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
            _run("xdotool", "mousemove", "--sync", str(x), str(y), "click", "--repeat", str(count), "--delay", "100", str(button))

    def click_named_button(
        self,
        *,
        window_title: str,
        button_names: tuple[str, ...],
        ocr_language: str = "kor+eng",
        fallback_ratio: tuple[float, float] | None = None,
        fallback_button_name: str | None = None,
    ) -> dict[str, object]:
        """Click OCR-detected text in a named window, with an optional safe fallback."""
        if not isinstance(window_title, str) or not window_title.strip():
            raise ValueError("window_title is required")
        if not button_names or any(not isinstance(name, str) or not name.strip() for name in button_names):
            raise ValueError("button_names are required")

        normalize = lambda value: re.sub(r"[^0-9a-z가-힣]", "", value.casefold())
        accepted = {normalize(name) for name in button_names}
        with desktop_transaction():
            window = self.active_window()
            title = str(window["title"])
            if window_title.casefold() not in title.casefold():
                raise DesktopError("active window title does not match")
            geometry = self.window_geometry(int(window["id"]))
            png = _run("scrot", "-", timeout=10.0)
            candidates: list[tuple[float, int, int, int, int, str]] = []
            # Sparse-page OCR (PSM 11) can miss small button labels when a
            # dialog also contains several paragraphs. Try block layout first,
            # then retain sparse layout as a fallback for simpler windows.
            for page_mode, minimum_confidence in (("6", 15), ("11", 20), ("12", 20)):
                try:
                    result = subprocess.run(
                    [
                        "tesseract", "stdin", "stdout", "-l", ocr_language,
                        "--psm", page_mode, "-c", "user_defined_dpi=300", "tsv",
                    ],
                        input=png,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        timeout=12.0,
                        check=False,
                    )
                except (OSError, subprocess.TimeoutExpired) as exc:
                    raise DesktopError("button text recognition could not complete") from exc
                if result.returncode:
                    continue

                for line in result.stdout.decode("utf-8", errors="replace").splitlines()[1:]:
                    fields = line.split("\t", 11)
                    if len(fields) != 12 or fields[0] != "5":
                        continue
                    try:
                        left, top, width, height = map(int, fields[6:10])
                        confidence = float(fields[10])
                    except ValueError:
                        continue
                    text = fields[11].strip()
                    if normalize(text) not in accepted or confidence < minimum_confidence:
                        continue
                    center_x = left + width // 2
                    center_y = top + height // 2
                    if center_x < geometry["x"] + geometry["width"] * 0.45:
                        continue
                    if center_y < geometry["y"] + geometry["height"] * 0.58:
                        continue
                    if center_x >= geometry["x"] + geometry["width"] or center_y >= geometry["y"] + geometry["height"]:
                        continue
                    candidates.append((confidence, center_x, center_y, width, height, text))
                if candidates:
                    break

            if not candidates:
                if fallback_ratio is None:
                    raise DesktopError("named button was not found in the active window")
                ratio_x, ratio_y = fallback_ratio
                if not (0.5 <= ratio_x <= 0.98 and 0.6 <= ratio_y <= 0.98):
                    raise ValueError("fallback button position is outside the safe button area")
                x = geometry["x"] + round(geometry["width"] * ratio_x)
                y = geometry["y"] + round(geometry["height"] * ratio_y)
                self.click(x, y)
                return {
                    "window_title": title,
                    "button_name": fallback_button_name or f"{button_names[0]} (position fallback)",
                    "confidence": 0.0,
                    "x": x,
                    "y": y,
                }
            confidence, x, y, _, _, label = max(candidates, key=lambda item: (item[0], item[1], item[2]))
            self.click(x, y)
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

    def copy_selection(self, *, timeout: float = 3.0) -> str:
        """Copy the current selection; reject unchanged clipboard on failure."""
        if not 0 < timeout <= 30:
            raise ValueError("invalid copy timeout")
        with desktop_transaction(timeout=max(15.0, timeout + 5.0)):
            marker = "kakao-copy-marker-" + uuid4().hex
            self.set_clipboard(marker)
            self.press("ctrl+c")
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                try:
                    value = self.get_clipboard(timeout=min(0.5, max(0.05, deadline - time.monotonic())))
                except DesktopError:
                    time.sleep(0.05)
                    continue
                if value != marker:
                    return value
                time.sleep(0.05)
            raise DesktopError("copy could not be confirmed")
