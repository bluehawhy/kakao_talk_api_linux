"""One API-only KakaoTalk self-chat test, with durable no-retry dispatch."""
from __future__ import annotations

import hashlib
import hmac
from contextlib import closing
import os
from pathlib import Path

from app.closed_room_target import ClosedRoomError, ClosedRoomLauncher
from app.desktop_control import DesktopError, desktop_transaction
from app.internal_draft import paste_draft
from app.internal_room_target import RoomTargetError, _unique_candidate, _validate_name, assert_unique_room
from app.internal_self_test import TEST_MESSAGE, SendUnconfirmed, send_confirmed_draft, verify_test_draft
from app.named_chat import Ledger, NamedChatError


_ROOT = Path("/data/wine")
_SAFE_BLOCKERS = frozenset({
    "closed_room_not_enrolled", "search_control_unverified", "search_results_changed",
    "search_client_changed", "search_text_unverified", "search_copy_unavailable",
    "closed_room_open_unconfirmed", "close_self_chat_first", "room_ambiguous",
    "room_unverified", "room_lookup_unavailable",
})


class StatusLedger(Ledger):
    def latest(self):
        if not self.path.is_file():
            return {"state": "not_run", "delivery_verified": False}
        with closing(self._connect()) as db:
            state = db.execute("SELECT state FROM requests ORDER BY rowid DESC LIMIT 1").fetchone()
        return {"state": _visible_state(state[0]) if state else "not_run", "delivery_verified": False}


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
        self.launcher = launcher if launcher is not None else ClosedRoomLauncher(_ROOT / ".kakao-web-self-room-v1")

    def run(self, request_id, authorize):
        name = os.environ.get("KAKAO_API_SELF_CHAT_NAME", "")
        if not name:
            raise NamedChatError("api_self_chat_not_configured", 503)
        _validate_name(name)
        key = os.environ["KAKAO_CONTROL_TOKEN"].encode()
        fingerprint = hmac.new(key, (name + "\0" + TEST_MESSAGE).encode(), hashlib.sha256).hexdigest()
        with desktop_transaction(timeout=5):
            authorize()
            previous = self.ledger.read(request_id)
            if previous:
                if not hmac.compare_digest(previous[0], fingerprint):
                    raise NamedChatError("request_id_payload_conflict")
                return {"state": _visible_state(previous[1]), "delivery_verified": False}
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
