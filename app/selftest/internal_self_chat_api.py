"""Container-local self-chat API. Pair an observed self chat locally before use."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import stat
import tempfile
from threading import Lock
import time

from app.desktop.desktop_control import desktop_transaction
from app.handler.internal_draft import DraftRejected, Focus, current_focus, paste_draft
from app.selftest.internal_self_test import send_confirmed_draft, verify_test_draft

_GRANT = Path("/tmp/kakao-self-chat-arm-v1.json")
_ARM_TTL = 180
_SEND_TTL = 90


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _scope(focus: Focus) -> str:
    return _hash(json.dumps(asdict(focus), sort_keys=True, ensure_ascii=False))


class LocalArm:
    """One operator-created grant; no raw secret, title or message on disk."""

    def __init__(self, path: Path = _GRANT, clock=time.time):
        self.path = path
        self.clock = clock

    def issue(self, window_id: int, expected_title: str) -> str:
        with desktop_transaction(timeout=5):
            focus = current_focus()
            if focus.window != window_id or focus.title != expected_title:
                raise DraftRejected("wrong_window")
            raw = secrets.token_urlsafe(32)
            record = {"hash": _hash(raw), "scope": _scope(focus), "expires": self.clock() + _ARM_TTL}
            name = None
            try:
                with tempfile.NamedTemporaryFile(mode="w", dir=self.path.parent, delete=False) as stream:
                    name = stream.name
                    json.dump(record, stream)
                    stream.flush()
                os.replace(name, self.path)
            finally:
                if name is not None:
                    Path(name).unlink(missing_ok=True)
            return raw

    def consume(self, token: str, focus: Focus) -> None:
        """Call only while holding the shared desktop transaction."""
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd) as stream:
                record_stat = os.fstat(stream.fileno())
                if (not stat.S_ISREG(record_stat.st_mode) or record_stat.st_uid != os.geteuid() or
                        stat.S_IMODE(record_stat.st_mode) != 0o600 or record_stat.st_size > 2048):
                    raise DraftRejected("arm_invalid")
                record = json.load(stream)
                if (float(record["expires"]) <= self.clock() or
                        not hmac.compare_digest(_hash(token), record["hash"]) or
                        not hmac.compare_digest(_scope(focus), record["scope"])):
                    raise DraftRejected("arm_invalid")
            self.path.unlink()
        except (OSError, TypeError, KeyError, ValueError):
            raise DraftRejected("arm_invalid") from None


@dataclass(frozen=True)
class Pending:
    focus: Focus
    text_hash: str
    token_hash: str
    expires: float


class InternalSelfChat:
    def __init__(self, arm=None, clock=time.monotonic):
        self.arm = arm if arm is not None else LocalArm()
        self.clock = clock
        self._lock = Lock()
        self.pending: Pending | None = None

    def prepare(self, arm: str, text: str) -> str:
        if not self._lock.acquire(blocking=False):
            raise DraftRejected("busy")
        try:
            if self.pending and self.clock() < self.pending.expires:
                raise DraftRejected("already_prepared")
            self.pending = None
            with desktop_transaction(timeout=5):
                focus = current_focus()
                self.arm.consume(arm, focus)
                paste_draft(text, window_id=focus.window, expected_title=focus.title)
                verify_test_draft(focus, text)
            ticket = secrets.token_urlsafe(32)
            self.pending = Pending(focus, _hash(text), _hash(ticket), self.clock() + _SEND_TTL)
            return ticket
        finally:
            self._lock.release()

    def send(self, ticket: str, text: str) -> None:
        if not self._lock.acquire(blocking=False):
            raise DraftRejected("busy")
        try:
            p = self.pending
            if (p is None or self.clock() >= p.expires or
                    not hmac.compare_digest(_hash(ticket), p.token_hash) or
                    not hmac.compare_digest(_hash(text), p.text_hash)):
                raise DraftRejected("prepare_invalid")
            self.pending = None
            send_confirmed_draft(window_id=p.focus.window, expected_title=p.focus.title,
                                 expected_focus=p.focus, expected_text=text)
        finally:
            self._lock.release()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Arm a single internal send to the already-open self chat.")
    parser.add_argument("--window-id", type=lambda value: int(value, 0), required=True)
    parser.add_argument("--expected-title", required=True)
    parser.add_argument("--confirm-self-chat", action="store_true", required=True,
                        help="Verify the actual self-chat and focus its empty composer first.")
    args = parser.parse_args(argv)
    try:
        token = LocalArm().issue(args.window_id, args.expected_title)
    except (DraftRejected, OSError):
        print("Could not arm the confirmed self-chat window.", file=__import__("sys").stderr)
        return 1
    print(token)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
