"""Authenticated web trigger for the fixed, operator-confirmed self-chat test."""

from dataclasses import dataclass
import hashlib
import hmac
import secrets
from threading import Lock
import time

from app.desktop.desktop_control import desktop_transaction
from app.handler.internal_draft import DraftRejected, Focus, current_focus, paste_draft
from app.selftest.internal_self_test import TEST_MESSAGE, send_confirmed_draft, verify_test_draft

_TTL = 90


@dataclass(frozen=True)
class Prepared:
    token_hash: bytes
    owner_hash: bytes
    focus: Focus
    expires_at: float


def _hash(value: str) -> bytes:
    return hashlib.sha256(value.encode()).digest()


class SelfChatCheck:
    def __init__(self, clock=time.monotonic) -> None:
        self.clock = clock
        self.lock = Lock()
        self.pending: Prepared | None = None

    def prepare(self, owner: str, authorize) -> str:
        if not self.lock.acquire(blocking=False):
            raise DraftRejected("self_test_busy")
        try:
            if self.pending is not None and self.clock() < self.pending.expires_at:
                raise DraftRejected("self_test_already_prepared")
            self.pending = None
            with desktop_transaction(timeout=5):
                authorize()
                before = current_focus()
                paste_draft(TEST_MESSAGE, window_id=before.window, expected_title=before.title)
                verify_test_draft(before)
                authorize()
            token = secrets.token_urlsafe(26)
            self.pending = Prepared(_hash(token), _hash(owner), before, self.clock() + _TTL)
            return token
        finally:
            self.lock.release()

    def send(self, owner: str, token: str, authorize) -> None:
        if not self.lock.acquire(blocking=False):
            raise DraftRejected("self_test_busy")
        try:
            pending = self.pending
            if (pending is None or pending.expires_at <= self.clock() or
                    not hmac.compare_digest(_hash(token), pending.token_hash) or
                    not hmac.compare_digest(_hash(owner), pending.owner_hash)):
                raise DraftRejected("self_test_preparation_invalid")
            # Consume before touching the desktop, including on uncertain delivery.
            self.pending = None
            send_confirmed_draft(window_id=pending.focus.window, expected_title=pending.focus.title,
                                 expected_focus=pending.focus, before_dispatch=authorize)
        finally:
            self.lock.release()
