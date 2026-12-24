"""Operator-confirmed, single-message self-chat smoke test; no network API."""

from __future__ import annotations

import argparse
import sys

from app.desktop.desktop_control import DesktopControl, DesktopError, desktop_transaction
from app.handler.internal_draft import DraftRejected, current_focus, paste_draft

TEST_MESSAGE = "테스트 성공!"


class SendUnconfirmed(DesktopError):
    """The single send action may have occurred. Do not automatically retry."""


def read_focused_draft(before) -> str:
    """Read a previously proven composer; release its selection without Enter."""
    control = DesktopControl()
    if current_focus() != before:
        raise DraftRejected("focus_changed_before_selection")
    control.press("ctrl+a")
    if current_focus() != before:
        raise DraftRejected("focus_changed_before_copy")
    try:
        draft = control.copy_selection(timeout=1.5)
    except DesktopError:
        raise DraftRejected("draft_not_confirmed") from None
    if current_focus() != before:
        raise DraftRejected("focus_changed_after_copy")
    control.press("Right")
    if current_focus() != before:
        raise DraftRejected("focus_changed_after_comparison")
    return draft


def verify_test_draft(before, expected_text: str = TEST_MESSAGE) -> None:
    """Confirm the exact fixed draft; never send here."""
    if read_focused_draft(before) != expected_text:
        raise DraftRejected("draft_does_not_exactly_match")


def send_confirmed_draft(*, window_id: int, expected_title: str,
                         expected_focus=None, before_dispatch=None, expected_text: str = TEST_MESSAGE) -> None:
    """Only send the fixed text after reading it back from the composer.

    The operator must have opened the self-chat via KakaoTalk's self-chat menu
    and confirmed a focused composer. An X11 title alone is not room identity.
    """
    with desktop_transaction(timeout=5):
        before = current_focus()
        if (before.window != window_id or before.title != expected_title or
                (expected_focus is not None and before != expected_focus)):
            raise DraftRejected("wrong_window")
        verify_test_draft(before, expected_text)
        if before_dispatch is not None:
            before_dispatch()
        if current_focus() != before:
            raise DraftRejected("focus_changed_before_send")
        try:
            DesktopControl().press("Return")
        except DesktopError:
            raise SendUnconfirmed() from None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Local KakaoTalk self-chat smoke test.")
    parser.add_argument("action", choices=("draft", "send"))
    parser.add_argument("--window-id", type=lambda val: int(val, 0), required=True)
    parser.add_argument("--expected-title", required=True)
    parser.add_argument(
        "--confirm-self-chat", action="store_true", required=True,
        help="The intended room was opened via ‘나와의 채팅’ and its composer is focused.",
    )
    args = parser.parse_args(argv)
    try:
        if args.action == "draft":
            paste_draft(TEST_MESSAGE, window_id=args.window_id, expected_title=args.expected_title)
            print("Draft key dispatched. Confirm the text in KakaoTalk; nothing was sent.")
        else:
            send_confirmed_draft(window_id=args.window_id, expected_title=args.expected_title)
            print("Send key dispatched once. Confirm the new self-chat bubble; do not retry blindly.")
    except SendUnconfirmed:
        print("Send may have occurred. Check the self-chat bubble; do not retry blindly.", file=sys.stderr)
        return 2
    except DesktopError:
        print("Test stopped; check self-chat focus and confirm the exact text before proceeding.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
