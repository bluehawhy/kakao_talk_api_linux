"""Local KakaoTalk draft input; does not open rooms, expose HTTP, or send."""

from __future__ import annotations

import argparse
import json
from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from app.handler.chat_text import canonical_message
from app.desktop.desktop_control import DesktopCommandError, DesktopError, _run, desktop_transaction

_KAKAO_IMAGES = {"kakaotalkui.exe", "kakaotalk.exe"}
_LOCAL_DISPLAY = re.compile(r":[0-9]+(?:\.[0-9]+)?\Z")
_MAX_BYTES = 2048


class DraftRejected(DesktopError):
    pass


class DraftUnconfirmed(DesktopError):
    """Direct text keys may have reached the application; never retry automatically."""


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


def composer_rect(data, row) -> tuple[int, int, int, int]:
    """Convert one proved native composer rectangle into absolute coordinates."""
    x, y, _, _ = data["bounds"]
    left, top, w, h = row[1:5]
    return x + left, y + top, x + left + w, y + top + h


def _rect_spec(rect) -> str:
    if (not isinstance(rect,(tuple,list)) or len(rect)!=4 or
            any(type(v) is not int for v in rect) or
            rect[2]<=rect[0] or rect[3]<=rect[1] or
            any(abs(v)>16384 for v in rect)):
        raise DraftRejected("composer_rectangle_unverified")
    return ",".join(map(str, rect))


def _native_composer(focus, *, require="known"):
    """Strict single native read for local legacy callers without pinned geometry."""
    # Import lazily: HybridRoom itself uses the draft primitive.
    from app.handler.hybrid_room import HybridRoom
    from app.handler.named_chat import NamedChatError
    room=HybridRoom()
    def guard():
        if current_focus()!=focus:
            raise DraftRejected("focus_changed")
    try:
        data,row,_=room._snapshot_native_composer(focus,guard,require=require,max_attempts=1)
        room._native_composer_focus(focus,data,row,guard,native_timeout=3)
        guard()
    except (NamedChatError, DesktopError, OSError, ValueError):
        raise DraftRejected("composer_native_unverified") from None
    return composer_rect(data,row)


def paste_draft(text: str, *, window_id: int, expected_title: str,
                before_dispatch=None, rect=None) -> None:
    """Compatibility entrypoint: direct keys for single line, targeted setter for multiline, never send.

    All callers, including the older CLI and self-test paths, require an exact
    empty native Edit scoped to the active room; the native bridge rechecks it
    before dispatch. Multiline uses one local targeted writer, never Enter;
    unsupported or uncertain setters are never retried.
    """
    try:
        text=canonical_message(text)
        payload=text.encode("utf-8")
    except (ValueError,UnicodeError):
        raise DraftRejected("one_printable_line_required") from None
    multiline="\n" in text
    if type(window_id) is not int or window_id<=0 or not expected_title or not expected_title.strip():
        raise DraftRejected("exact_focus_required")
    with desktop_transaction(timeout=4):
        before=current_focus()
        if before.window!=window_id or before.title!=expected_title:
            raise DraftRejected("wrong_window")
        spec=_rect_spec(_native_composer(before,require="empty") if rect is None else rect)
        if current_focus()!=before:
            raise DraftRejected("focus_changed")
        if before_dispatch is not None:
            before_dispatch()
        if current_focus()!=before:
            raise DraftRejected("focus_changed")
        try:
            mode="direct_room_multiline" if multiline else "direct_room_keys"
            _run("wine","/opt/kakao/kakao-accessibility.exe",mode,expected_title,spec,
                 expected_xid=window_id,input_bytes=payload,timeout=25)
        except DesktopCommandError as exc:
            # Only the native prekey exit range explicitly guarantees that no
            # keystrokes occurred. Timeout/unknown exit can be a partial write.
            if exc.kind=="exit" and exc.returncode in range(90,97):
                if multiline and exc.returncode==93:
                    raise DraftRejected("composer_multiline_writer_unavailable") from None
                raise DraftRejected("composer_native_input_rejected") from None
            raise DraftUnconfirmed("direct_keys_dispatched_or_unconfirmed") from None
        except (DesktopError,OSError,ValueError):
            raise DraftUnconfirmed("direct_keys_dispatched_or_unconfirmed") from None
        try:
            if current_focus()!=before:
                raise DraftUnconfirmed("focus_changed_after_dispatch")
        except (DesktopError,OSError,ValueError):
            raise DraftUnconfirmed("focus_changed_after_dispatch") from None


def read_native_draft(focus, *, rect=None) -> str:
    """Read actual native composer value, with no clipboard or keystrokes.

    The helper returns JSON only for a unique, focused, non-password native
    Edit. Never log or expose the response body; it remains in process memory
    for exact draft verification.
    """
    with desktop_transaction(timeout=4):
        if current_focus()!=focus:
            raise DraftRejected("focus_changed")
        spec=_rect_spec(_native_composer(focus) if rect is None else rect)
        if current_focus()!=focus:
            raise DraftRejected("focus_changed")
        try:
            raw=_run("wine","/opt/kakao/kakao-accessibility.exe","read_room_draft",focus.title,spec,
                     expected_xid=focus.window,timeout=4)
            if len(raw)>16384:
                raise ValueError("oversize")
            actual=canonical_message(json.loads(raw),allow_blank=True)
        except (DesktopError,OSError,ValueError,UnicodeError,TypeError):
            raise DraftRejected("draft_native_read_unavailable") from None
        if current_focus()!=focus:
            raise DraftRejected("focus_changed")
        return actual


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Type one draft into the already focused KakaoTalk chat. Never send.")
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
        print("Text keys may have reached the app. Check the composer; do not retry blindly.", file=sys.stderr)
        return 2
    except (DesktopError, UnicodeError, OSError):
        print("Draft input unavailable. Check the local display and UTF-8 input.", file=sys.stderr)
        return 1
    print("Text keys dispatched once. Confirm the draft in the app; nothing was sent.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
