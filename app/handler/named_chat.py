"""Internal workflow for an explicitly paired, exact-name KakaoTalk chat."""

from __future__ import annotations

import argparse
from contextlib import closing
from dataclasses import dataclass
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import sys
import time

from app.desktop.desktop_control import DesktopError, desktop_transaction
from app.handler.internal_room_target import RoomTargetError
from app.handler.internal_draft import DraftRejected, Focus, current_focus, paste_draft
from app.selftest.internal_self_chat_api import LocalArm
from app.selftest.internal_self_test import SendUnconfirmed, send_confirmed_draft, verify_test_draft

_STATES = {"prepared", "blocked", "dispatching", "dispatch_unknown", "dispatched_unconfirmed", "outgoing_bubble_verified"}
_TTL = 90
NAMED_ARM_PATH = Path("/tmp/kakao-named-chat-arm-v1.json")


class NamedChatError(RuntimeError):
    def __init__(self, code: str, status: int = 409):
        super().__init__(code)
        self.code = code
        self.status = status


class Ledger:
    """Persist same-ID send exclusion across worker restarts; no plaintext."""

    def __init__(self, path: Path):
        self.path = path

    def _connect(self, *, existing_only=False):
        if not self.path.parent.is_dir():
            raise NamedChatError("request_store_unavailable", 503)
        try:
            flags=os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
            if not existing_only:
                flags|=os.O_CREAT
            fd = os.open(self.path, flags, 0o600)
            try:
                s = os.fstat(fd)
                if not stat.S_ISREG(s.st_mode) or s.st_uid != os.geteuid() or stat.S_IMODE(s.st_mode) != 0o600:
                    raise NamedChatError("request_store_unavailable", 503)
            finally:
                os.close(fd)
            c = sqlite3.connect(self.path.absolute().as_uri()+"?mode=rw" if existing_only else self.path,
                                uri=existing_only,timeout=2,isolation_level=None)
            try:
                c.execute("PRAGMA synchronous=FULL")
                if existing_only:
                    # Absence in a freshly created ledger is not evidence
                    # about an earlier request. Do not create a store here.
                    c.execute("SELECT id,fingerprint,state FROM requests LIMIT 0")
                else:
                    c.execute("CREATE TABLE IF NOT EXISTS requests ("
                              "id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, state TEXT NOT NULL)")
            except sqlite3.Error:
                c.close()
                raise
            return c
        except (OSError, sqlite3.Error):
            raise NamedChatError("request_store_unavailable", 503) from None

    def read(self, request_id: str, *, existing_only=False):
        try:
            with closing(self._connect(existing_only=existing_only)) as c:
                return c.execute("SELECT fingerprint, state FROM requests WHERE id = ?", (request_id,)).fetchone()
        except sqlite3.Error:
            raise NamedChatError("request_store_unavailable", 503) from None

    def block_unattempted(self, request_id: str):
        """Permanently fence an ID without deleting or changing attempted sends.

        The caller must hold the desktop transaction. Missing IDs may only
        be fenced after a known pre-dispatch refusal or explicit operator
        confirmation and independent current-draft verification.
        """
        try:
            with closing(self._connect(existing_only=True)) as c:
                c.execute("BEGIN IMMEDIATE")
                row=c.execute("SELECT state FROM requests WHERE id=?",(request_id,)).fetchone()
                if row is None:
                    # Fixed sentinel, not an invented fingerprint of the
                    # previous (unknown) room or message.
                    c.execute("INSERT INTO requests VALUES (?, ?, 'blocked')",
                              (request_id,"pre_dispatch_fenced"))
                elif row[0]=="prepared":
                    c.execute("UPDATE requests SET state='blocked' WHERE id=? AND state='prepared'",(request_id,))
                elif row[0]!="blocked":
                    c.rollback()
                    raise NamedChatError("pending_send_outcome_unknown")
                c.commit()
        except sqlite3.Error:
            raise NamedChatError("request_store_unavailable",503) from None

    def unresolved_fingerprint(self, fingerprint: str):
        """Keep a strict repeat blocked across process restarts, without plaintext."""
        try:
            with closing(self._connect()) as c:
                return c.execute(
                    "SELECT 1 FROM requests WHERE fingerprint = ? AND state IN "
                    "('dispatching','dispatch_unknown','dispatched_unconfirmed') LIMIT 1",
                    (fingerprint,)).fetchone() is not None
        except sqlite3.Error:
            raise NamedChatError("request_store_unavailable",503) from None

    def reviewed_fingerprint_exists(self, fingerprint: str):
        """Never allow a diagnostic input or send to restart an attempted test."""
        try:
            with closing(self._connect()) as c:
                return c.execute(
                    "SELECT 1 FROM requests WHERE fingerprint = ? AND state IN "
                    "('dispatching','dispatch_unknown','dispatched_unconfirmed','outgoing_bubble_verified') LIMIT 1",
                    (fingerprint,)).fetchone() is not None
        except sqlite3.Error:
            raise NamedChatError("request_store_unavailable",503) from None

    def reviewed_attempt(self, fingerprint: str):
        """Only one actual prior attempted reviewed send can be reconciled."""
        try:
            with closing(self._connect()) as c:
                rows=c.execute(
                    "SELECT id,state FROM requests WHERE fingerprint = ? AND state IN "
                    "('dispatching','dispatch_unknown','dispatched_unconfirmed','outgoing_bubble_verified')",
                    (fingerprint,)).fetchall()
                if len(rows)!=1 or rows[0][1]=="dispatching":
                    raise NamedChatError("self_review_reconcile_record")
                return tuple(rows[0])
        except sqlite3.Error:
            raise NamedChatError("request_store_unavailable",503) from None

    def reconcile_reviewed(self, fingerprint: str, request_id: str, expected: str):
        """CAS an existing attempted send; record the evidence disposition only."""
        if expected not in {"dispatch_unknown","dispatched_unconfirmed"}:
            raise NamedChatError("self_review_reconcile_record")
        try:
            with closing(self._connect()) as c:
                c.execute("BEGIN IMMEDIATE")
                rows=c.execute(
                    "SELECT id,state FROM requests WHERE fingerprint = ? AND state IN "
                    "('dispatching','dispatch_unknown','dispatched_unconfirmed','outgoing_bubble_verified')",
                    (fingerprint,)).fetchall()
                if rows!=[(request_id,expected)]:
                    c.rollback()
                    raise NamedChatError("self_review_reconcile_record")
                c.execute("CREATE TABLE IF NOT EXISTS reviewed_reconciliations ("
                          "id TEXT PRIMARY KEY, disposition TEXT NOT NULL, observed_at INTEGER NOT NULL)")
                c.execute("INSERT INTO reviewed_reconciliations VALUES (?, ?, ?)",
                          (request_id,"existing_outgoing_operator_confirmed_prior_send",int(time.time())))
                if c.execute("UPDATE requests SET state = 'outgoing_bubble_verified' "
                             "WHERE id = ? AND fingerprint = ? AND state = ?",
                             (request_id,fingerprint,expected)).rowcount!=1:
                    c.rollback()
                    raise NamedChatError("self_review_reconcile_record")
                c.commit()
        except sqlite3.Error:
            raise NamedChatError("request_store_unavailable",503) from None

    def begin(self, request_id: str, fingerprint: str):
        try:
            with closing(self._connect()) as c:
                c.execute("INSERT INTO requests VALUES (?, ?, 'prepared')", (request_id, fingerprint))
        except sqlite3.IntegrityError:
            raise NamedChatError("request_id_already_used") from None
        except sqlite3.Error:
            raise NamedChatError("request_store_unavailable", 503) from None

    def change(self, request_id: str, expected: str, state: str):
        assert expected in _STATES and state in _STATES
        try:
            with closing(self._connect()) as c:
                if c.execute("UPDATE requests SET state = ? WHERE id = ? AND state = ?",
                             (state, request_id, expected)).rowcount != 1:
                    raise NamedChatError("request_state_changed")
        except sqlite3.Error:
            raise NamedChatError("request_store_unavailable", 503) from None


@dataclass
class PreparedDispatch:
    """Record one prepared request across the UIA dispatch boundary."""
    ledger: Ledger
    request_id: str
    reserved: bool = False

    def reserve(self):
        # Commit the transition before the single native event can be issued.
        self.ledger.change(self.request_id, "prepared", "dispatching")
        self.reserved = True

    def fail(self, exc):
        uncertain = self.reserved or isinstance(exc, SendUnconfirmed)
        self.ledger.change(self.request_id, "dispatching" if self.reserved else "prepared",
                           "dispatch_unknown" if uncertain else "blocked")
        return uncertain

    def finish(self):
        self.ledger.change(self.request_id, "dispatching", "dispatched_unconfirmed")


@dataclass(frozen=True)
class Stage:
    id: str
    focus: Focus
    fingerprint: str
    ticket_hmac: str
    expires: float


class NamedChat:
    def __init__(self, *, ledger: Ledger, navigate, assert_unique, open_closed=None, arm=None, clock=time.monotonic):
        self.ledger = ledger
        self.navigate = navigate
        self.open_closed = open_closed
        self.assert_unique = assert_unique
        self.arm = arm if arm is not None else LocalArm(NAMED_ARM_PATH)
        self.clock = clock
        self.pending: Stage | None = None

    @staticmethod
    def _hmac(*values) -> str:
        key = os.environ.get("KAKAO_CONTROL_TOKEN", "")
        if len(key) < 12:
            raise NamedChatError("control_token_not_configured", 503)
        encoded = json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode()
        return hmac.new(key.encode(), encoded, hashlib.sha256).hexdigest()

    @staticmethod
    def _allow(name: str):
        try:
            allowed = json.loads(os.environ.get("KAKAO_ALLOWED_CHAT_NAMES", "[]"))
        except ValueError:
            raise NamedChatError("allowlist_invalid", 503) from None
        if not isinstance(allowed, list) or any(not isinstance(x, str) or not x for x in allowed):
            raise NamedChatError("allowlist_invalid", 503)
        if name not in allowed:
            raise NamedChatError("chat_not_allowed", 403)

    def open(self, name: str) -> None:
        self._allow(name)
        with desktop_transaction(timeout=5):
            self._expire()
            if self.pending:
                raise NamedChatError("draft_pending")
            try:
                self.navigate(name)
            except RoomTargetError as exc:
                if exc.code != "room_not_found" or self.open_closed is None:
                    raise
                self.open_closed(name)

    def _expire(self):
        if self.pending and self.pending.expires <= self.clock():
            self.ledger.change(self.pending.id, "prepared", "blocked")
            self.pending = None

    def prepare(self, request_id: str, name: str, text: str, arm_token: str) -> str:
        self._allow(name)
        fingerprint = self._hmac(name, text)
        with desktop_transaction(timeout=5):
            self._expire()
            previous = self.ledger.read(request_id)
            if previous:
                raise NamedChatError("request_id_already_used" if hmac.compare_digest(
                    previous[0], fingerprint) else "request_id_payload_conflict")
            if self.pending:
                raise NamedChatError("draft_pending")
            focus = self.navigate(name)
            try:
                self.arm.consume(arm_token, focus)
            except DraftRejected:
                raise NamedChatError("room_binding_invalid") from None
            self.ledger.begin(request_id, fingerprint)
            try:
                paste_draft(text, window_id=focus.window, expected_title=focus.title)
                verify_test_draft(focus, text)
            except (DesktopError, OSError, ValueError):
                self.ledger.change(request_id, "prepared", "blocked")
                raise NamedChatError("draft_blocked_or_unconfirmed") from None
            ticket = secrets.token_urlsafe(32)
            self.pending = Stage(request_id, focus, fingerprint, self._hmac("ticket", ticket),
                                 self.clock() + _TTL)
            return ticket

    def send(self, request_id: str, name: str, text: str, ticket: str) -> str:
        fingerprint = self._hmac(name, text)
        with desktop_transaction(timeout=5):
            self._expire()
            previous = self.ledger.read(request_id)
            if previous is None:
                raise NamedChatError("request_not_found", 404)
            if not hmac.compare_digest(previous[0], fingerprint):
                raise NamedChatError("request_id_payload_conflict")
            if previous[1] != "prepared":
                return "dispatch_unknown" if previous[1] == "dispatching" else previous[1]
            self._allow(name)
            p = self.pending
            if (p is None or p.id != request_id or
                    not hmac.compare_digest(p.ticket_hmac, self._hmac("ticket", ticket))):
                raise NamedChatError("missing_or_expired_confirmation")
            self.pending = None
            reserved = False

            def reserve_once():
                nonlocal reserved
                self.assert_unique(name, p.focus)
                self.ledger.change(request_id, "prepared", "dispatching")
                reserved = True

            try:
                self.assert_unique(name, p.focus)
                send_confirmed_draft(window_id=p.focus.window, expected_title=p.focus.title,
                                     expected_focus=p.focus, before_dispatch=reserve_once,
                                     expected_text=text)
            except SendUnconfirmed:
                self.ledger.change(request_id, "dispatching", "dispatch_unknown")
                return "dispatch_unknown"
            except (DesktopError, NamedChatError):
                self.ledger.change(request_id, "dispatching" if reserved else "prepared", "blocked")
                raise NamedChatError("send_blocked") from None
            self.ledger.change(request_id, "dispatching", "dispatched_unconfirmed")
            return "dispatched_unconfirmed"

    def status(self, request_id: str) -> str:
        with desktop_transaction(timeout=5):
            self._expire()
            r = self.ledger.read(request_id)
            if r is None:
                raise NamedChatError("request_not_found", 404)
            if r[1] == "dispatching":
                return "dispatch_unknown"
            if r[1] == "prepared" and (self.pending is None or self.pending.id != request_id):
                return "preparation_lost"
            return r[1]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Authorize one message in the operator-confirmed named Kakao chat.")
    parser.add_argument("--name", required=True)
    parser.add_argument("--window-id", type=lambda value: int(value, 0), required=True)
    parser.add_argument("--confirm-bound-chat", action="store_true", required=True,
                        help="Verify this exact conversation and focus its empty message field before proceeding.")
    args = parser.parse_args(argv)
    try:
        NamedChat._allow(args.name)
        token = LocalArm(NAMED_ARM_PATH).issue(args.window_id, args.name)
    except (DesktopError, NamedChatError, OSError):
        print("Named chat could not be authorized.", file=sys.stderr)
        return 1
    print(token)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
