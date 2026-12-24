"""One API-only KakaoTalk self-chat test, with durable no-retry dispatch."""
from __future__ import annotations

import hashlib
import hmac
from contextlib import closing
from dataclasses import dataclass
import time
import os
from pathlib import Path

from app.handler.closed_room_target import API_SELF_CHAT_LAUNCH_DIR, ClosedRoomError, ClosedRoomLauncher, Shell
from app.desktop.desktop_control import DesktopControl, DesktopError, desktop_transaction
from app.handler.internal_draft import paste_draft
from app.handler.internal_room_target import RoomTargetError, _unique_candidate, _validate_name, assert_unique_room
from app.selftest.internal_self_test import TEST_MESSAGE, SendUnconfirmed, send_confirmed_draft, verify_test_draft
from app.handler.named_chat import Ledger, NamedChatError


_ROOT = Path("/data/wine")
_SAFE_BLOCKERS = frozenset({
    "closed_room_not_enrolled", "search_control_unverified", "search_results_changed",
    "search_client_changed", "search_text_unverified", "search_copy_unavailable",
    "closed_room_open_unconfirmed", "close_self_chat_first", "room_ambiguous",
    "room_unverified", "room_lookup_unavailable",
})


_PHASES = ("chat-tab", "search", "select-room", "send-and-close")


@dataclass
class PendingRun:
    id: str
    name: str
    deadline: float
    next_phase: int = 0
    plan: object = None
    point: object = None
    focus: object = None


class StatusLedger(Ledger):
    def _progress_table(self, conn):
        conn.execute("CREATE TABLE IF NOT EXISTS progress (request_id TEXT PRIMARY KEY, phase TEXT NOT NULL, outcome TEXT NOT NULL)")

    def progress(self, request_id, phase, outcome):
        with closing(self._connect()) as db:
            self._progress_table(db)
            db.execute("INSERT INTO progress VALUES (?, ?, ?) ON CONFLICT(request_id) DO UPDATE SET phase=excluded.phase, outcome=excluded.outcome",
                       (request_id, phase, outcome))

    def latest(self):
        if not self.path.is_file():
            return {"state": "not_run", "delivery_verified": False}
        with closing(self._connect()) as db:
            state = db.execute("SELECT id, state FROM requests ORDER BY rowid DESC LIMIT 1").fetchone()
            self._progress_table(db)
            progress = db.execute("SELECT phase, outcome FROM progress WHERE request_id=?", (state[0],)).fetchone() if state else None
        result = {"state": _visible_state(state[1]) if state else "not_run", "delivery_verified": False}
        if progress:
            result.update(phase=progress[0], outcome=progress[1])
        return result


def _visible_state(state):
    if state == "dispatching":
        return "dispatch_unknown"
    if state == "prepared":
        return "not_dispatched"
    return state


class ApiSelfChatCheck:
    def __init__(self, ledger=None, launcher=None):
        self.ledger = ledger if ledger is not None else StatusLedger(_ROOT / ".kakao-api-self-chat-v1.sqlite3")
        # Reuse a verified native-click enrollment; do not accept manual visible
        # panels, an already opened room, or coordinates from the HTTP caller.
        self.launcher = launcher if launcher is not None else ClosedRoomLauncher(API_SELF_CHAT_LAUNCH_DIR)
        self.pending = None

    def readiness(self):
        name = os.environ.get("KAKAO_API_SELF_CHAT_NAME", "")
        if not name:
            return "target_not_configured"
        try:
            with desktop_transaction(timeout=.25):
                record = self.launcher._load(name)
                shell = Shell(**record["shell"])
                self.launcher._anchor(shell, record["entry"], result=False)
                self.launcher._anchor(shell, record["result"], result=True)
                self.launcher.gui.guard(shell, focused=False)
                if "tab" not in record:
                    return "tab_not_enrolled"
                self.launcher._anchor(shell, record["tab"], result=False)
            return "ready"
        except ClosedRoomError as exc:
            return "anchors_not_enrolled" if exc.code=="closed_room_not_enrolled" else "anchors_stale"
        except (DesktopError,OSError,ValueError,TypeError,KeyError):
            return "anchors_unconfirmed"

    @staticmethod
    def configured_target():
        name = os.environ.get("KAKAO_API_SELF_CHAT_NAME", "")
        if not name:
            raise NamedChatError("api_self_chat_not_configured", 503)
        _validate_name(name)
        key = os.environ["KAKAO_CONTROL_TOKEN"].encode()
        fingerprint = hmac.new(key, (name + "\0" + TEST_MESSAGE).encode(), hashlib.sha256).hexdigest()
        return name, fingerprint

    def run(self, request_id, authorize):
        name, fingerprint = self.configured_target()
        with desktop_transaction(timeout=5):
            authorize()
            previous = self.ledger.read(request_id)
            if previous:
                if not hmac.compare_digest(previous[0], fingerprint):
                    raise NamedChatError("request_id_payload_conflict")
                return {"state": _visible_state(previous[1]), "delivery_verified": False}
            if self.pending and self.pending.deadline > time.monotonic():
                raise NamedChatError("api_self_chat_stage_busy")
            self.ledger.begin(request_id, fingerprint)
            reserved = False

            def reserve_once():
                nonlocal reserved
                authorize()
                assert_unique_room(name, focus)
                self.ledger.change(request_id, "prepared", "dispatching")
                reserved = True

            try:
                try:
                    _unique_candidate(name)
                except RoomTargetError as exc:
                    if exc.code != "room_not_found":
                        raise
                else:
                    raise ClosedRoomError("close_self_chat_first")
                focus = self.launcher.open(name, authorize=authorize)
                authorize()
                assert_unique_room(name, focus)
                paste_draft(TEST_MESSAGE, window_id=focus.window, expected_title=name)
                verify_test_draft(focus)
                send_confirmed_draft(window_id=focus.window, expected_title=name, expected_focus=focus,
                                     before_dispatch=reserve_once)
            except SendUnconfirmed:
                self.ledger.change(request_id, "dispatching" if reserved else "prepared", "dispatch_unknown")
                return {"state": "dispatch_unknown", "delivery_verified": False}
            except (DesktopError, OSError, ValueError, NamedChatError) as exc:
                # After reserving the send, err on the side of 'unknown';
                # a crash or unexpected response must never lead to a replay.
                self.ledger.change(request_id, "dispatching" if reserved else "prepared",
                                   "dispatch_unknown" if reserved else "blocked")
                if reserved:
                    return {"state": "dispatch_unknown", "delivery_verified": False}
                code = getattr(exc, "code", "")
                if code in _SAFE_BLOCKERS:
                    raise
                raise NamedChatError("api_self_chat_blocked") from None
            self.ledger.change(request_id, "dispatching", "dispatched_unconfirmed")
            return {"state": "dispatched_unconfirmed", "delivery_verified": False}


    def _close_exact_window(self, name, focus):
        assert_unique_room(name, focus)
        # Graceful close of the proven foreground chat, never a force kill or
        # click in the main window. A late focus change still fails closed.
        DesktopControl().press("alt+F4")
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            try:
                candidate = _unique_candidate(name)
            except RoomTargetError as exc:
                if exc.code == "room_not_found":
                    return True
                return False
            if candidate != focus:
                return False
            time.sleep(.10)
        return False

    def step(self, request_id, phase, authorize):
        """Run a single authenticated stage; no step can be skipped/replayed."""
        name, fingerprint = self.configured_target()
        with desktop_transaction(timeout=5):
            authorize()
            old = self.ledger.read(request_id)
            if old is not None and not hmac.compare_digest(old[0], fingerprint):
                raise NamedChatError("request_id_payload_conflict")
            if old is not None and old[1] != "prepared":
                return {"phase":phase, "state":_visible_state(old[1]), "delivery_verified":False}
            now = time.monotonic()
            p = self.pending
            if p and p.deadline <= now:
                self.ledger.change(p.id, "prepared", "blocked")
                self.ledger.progress(p.id, _PHASES[p.next_phase], "stage_expired")
                self.pending = p = None
                if old is not None:
                    raise NamedChatError("stage_expired")
            if p is None:
                if old is not None:
                    raise NamedChatError("preparation_lost")
                if phase != "chat-tab":
                    raise NamedChatError("phase_out_of_order")
                self.ledger.begin(request_id, fingerprint)
                self.pending = p = PendingRun(request_id, name, now + 120)
            if p.id != request_id or p.name != name:
                raise NamedChatError("api_self_chat_stage_busy")
            if phase != _PHASES[p.next_phase]:
                raise NamedChatError("phase_out_of_order")
            self.ledger.progress(request_id, phase, "running")
            reserved = False

            def reserve():
                nonlocal reserved
                authorize()
                assert_unique_room(name, p.focus)
                self.ledger.change(request_id, "prepared", "dispatching")
                reserved = True

            try:
                if phase == "chat-tab":
                    try:
                        _unique_candidate(name)
                    except RoomTargetError as exc:
                        if exc.code != "room_not_found":
                            raise
                    else:
                        raise ClosedRoomError("close_self_chat_first")
                    p.plan = self.launcher.prepare_chat_tab(name, authorize=authorize)
                    result = "chat_tab_verified"
                elif phase == "search":
                    p.point = self.launcher.search_chat(name, p.plan, authorize=authorize)
                    result = "result_verified"
                elif phase == "select-room":
                    try:
                        _unique_candidate(name)
                    except RoomTargetError as exc:
                        if exc.code != "room_not_found":
                            raise
                    else:
                        raise ClosedRoomError("close_self_chat_first")
                    p.focus = self.launcher.select_chat(name, p.plan, p.point, authorize=authorize)
                    result = "room_open_verified"
                else:
                    assert_unique_room(name, p.focus)
                    paste_draft(TEST_MESSAGE, window_id=p.focus.window, expected_title=name)
                    verify_test_draft(p.focus)
                    send_confirmed_draft(window_id=p.focus.window, expected_title=name, expected_focus=p.focus,
                                         before_dispatch=reserve)
            except (DesktopError, OSError, ValueError, NamedChatError) as exc:
                self.pending = None
                outcome = "dispatch_unknown" if reserved or isinstance(exc, SendUnconfirmed) else "blocked"
                error_code = getattr(exc, "code", "")
                self.ledger.change(request_id, "dispatching" if reserved else "prepared", outcome)
                self.ledger.progress(request_id, phase, error_code if error_code in _SAFE_BLOCKERS else outcome)
                if outcome == "dispatch_unknown":
                    return {"phase":phase, "state":outcome, "delivery_verified":False, "closed":False}
                if error_code in _SAFE_BLOCKERS:
                    raise
                raise NamedChatError("api_self_chat_blocked") from None
            if phase != "send-and-close":
                p.next_phase += 1
                self.ledger.progress(request_id, phase, result)
                return {"phase":phase, "state":result, "delivery_verified":False}

            self.pending = None
            self.ledger.change(request_id, "dispatching", "dispatched_unconfirmed")
            try:
                authorize()
                closed = self._close_exact_window(name, p.focus)
            except (DesktopError, OSError, ValueError):
                closed = False
            self.ledger.progress(request_id, phase, "window_closed" if closed else "close_unconfirmed")
            return {"phase":phase, "state":"dispatched_unconfirmed", "delivery_verified":False, "closed":closed}
