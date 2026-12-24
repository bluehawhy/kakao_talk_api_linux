"""Local KakaoTalk draft input; does not open rooms, expose HTTP, or send."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from app.desktop.desktop_control import DesktopError, _run, desktop_transaction

_KAKAO_IMAGES = {"kakaotalkui.exe", "kakaotalk.exe"}
_LOCAL_DISPLAY = re.compile(r":[0-9]+(?:\.[0-9]+)?\Z")
_MAX_BYTES = 2048


class DraftRejected(DesktopError):
    pass


class DraftUnconfirmed(DesktopError):
    """The paste key may have reached the application; never retry automatically."""


@dataclass(frozen=True)
class Focus:
    window: int
    keyboard_window: int
    title: str
    pid: int
    process_start: str


def _proc_identity(pid: int) -> str:
    proc = Path("/proc") / str(pid)
    if proc.stat().st_uid != os.geteuid():
        raise DraftRejected("unexpected_process_owner")
    with (proc / "cmdline").open("rb") as stream:
        argv0 = stream.read(4096).split(b"\0", 1)[0]
    executable = re.split(r"[/\\]", os.fsdecode(argv0))[-1].lower()
    if executable not in _KAKAO_IMAGES:
        raise DraftRejected("unexpected_process_image")
    # Field 22 is PID start time. The comm field can contain blanks/parens.
    return (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]


def current_focus() -> Focus:
    """An X11 app/window guard, not proof of a Kakao room ID or editable widget."""
    if not _LOCAL_DISPLAY.fullmatch(os.environ.get("DISPLAY", "")):
        raise DraftRejected("local_display_required")
    try:
        win = int(_run("xdotool", "getactivewindow", timeout=2))
        keys = int(_run("xdotool", "getwindowfocus", timeout=2))
        title = _run("xdotool", "getwindowname", str(win), timeout=2).decode("utf-8").rstrip("\n")
        pid = int(_run("xdotool", "getwindowpid", str(win), timeout=2))
        if win <= 0 or keys != win or pid <= 0 or not title.strip():
            raise DraftRejected("uncertain_keyboard_focus")
        label = title.casefold().strip()
        if label in {"카카오톡", "kakaotalk"} or any(
                marker in label for marker in ("setup", "installer", "login", "설치", "로그인")):
            raise DraftRejected("not_a_chat_window")
        return Focus(win, keys, title, pid, _proc_identity(pid))
    except (OSError, ValueError, UnicodeError, IndexError):
        raise DraftRejected("focus_unavailable") from None


@contextmanager
def temporary_clipboard(payload: bytes):
    """Own a temporary UTF-8 selection; yield a read-only exact-payload check.

    No previous clipboard contents are persisted/restored, and exiting never
    overwrites another owner. The caller may recheck after its UI focus proof.
    """
    process = subprocess.Popen(
        ["xclip", "-selection", "clipboard", "-target", "UTF8_STRING", "-quiet", "-in"],
        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        assert process.stdin is not None
        process.stdin.write(payload)
        process.stdin.close()
        def exact_payload():
            if process.poll() is not None:
                return False
            try:
                actual = _run("xclip", "-selection", "clipboard", "-target", "UTF8_STRING", "-out", timeout=.25)
            except (DesktopError,OSError):
                return False
            return actual == payload and process.poll() is None

        def verify(*, guard=None):
            if not exact_payload():
                raise DraftRejected("utf8_clipboard_payload_unverified")
            if guard is not None:
                guard()
            # If validating focus took long enough to lose X ownership,
            # stopping our original process must not leave a stale paste.
            if process.poll() is not None:
                raise DraftRejected("utf8_clipboard_payload_unverified")

        deadline = time.monotonic() + 1.8
        while time.monotonic() < deadline and process.poll() is None:
            if exact_payload():
                break
            time.sleep(.04)
        else:
            raise DraftRejected("utf8_clipboard_unavailable")
        yield verify
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def paste_draft(text: str, *, window_id: int, expected_title: str, before_dispatch=None) -> None:
    """Paste once into the already focused composer; no Return, retry or send."""
    payload = text.encode("utf-8")
    if (not text.strip() or len(payload) > _MAX_BYTES or
            not all(ch.isprintable() or ch == "\u200d" for ch in text)):
        raise DraftRejected("one_printable_line_required")
    if window_id <= 0 or not expected_title or not expected_title.strip():
        raise DraftRejected("exact_focus_required")
    with desktop_transaction(timeout=4):
        before = current_focus()
        if before.window != window_id or before.title != expected_title:
            raise DraftRejected("wrong_window")
        with temporary_clipboard(payload) as verify_payload:
            if current_focus() != before:
                raise DraftRejected("focus_changed")
            if before_dispatch is not None:
                verify_payload()
                before_dispatch()
                verify_payload()
                if current_focus() != before:
                    raise DraftRejected("focus_changed")
            try:
                _run("xdotool", "key", "--clearmodifiers", "ctrl+v", timeout=2)
                # Wine can request the X selection after the key dispatch returns.
                time.sleep(.6)
                if current_focus() != before:
                    raise DraftUnconfirmed("focus_changed_after_dispatch")
            except DesktopError:
                raise DraftUnconfirmed("paste_dispatched_or_unconfirmed") from None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Paste one draft to the already focused KakaoTalk chat. Never send.")
    parser.add_argument("--window-id", type=lambda val: int(val, 0), required=True)
    parser.add_argument("--expected-title", required=True)
    parser.add_argument("--focused-composer", action="store_true", required=True,
                        help="Confirm the intended chat and cursor in its message composer before running.")
    args = parser.parse_args(argv)
    try:
        data = sys.stdin.buffer.read(_MAX_BYTES + 1)
        if len(data) > _MAX_BYTES:
            raise DraftRejected("one_printable_line_required")
        paste_draft(data.decode("utf-8"), window_id=args.window_id, expected_title=args.expected_title)
    except DraftRejected as exc:
        # These messages are fixed codes only; never print the title or body.
        print(f"Draft input blocked: {exc}.", file=sys.stderr)
        return 1
    except DraftUnconfirmed:
        print("Paste may have reached the app. Check the composer; do not retry blindly.", file=sys.stderr)
        return 2
    except (DesktopError, UnicodeError, OSError):
        print("Draft input unavailable. Check the local display and UTF-8 input.", file=sys.stderr)
        return 1
    print("Paste key dispatched once. Confirm the draft in the app; nothing was sent.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
