"""Viewer-authenticated, opt-in web delivery to a verified Kakao room."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path

from app.handler.closed_room_target import ClosedRoomError
from app.handler.hybrid_room import HybridRoom
from app.desktop.desktop_control import DesktopError, desktop_transaction
from app.handler.internal_room_target import RoomTargetError, assert_unique_room
from app.selftest.internal_self_test import SendUnconfirmed
from app.handler.named_chat import Ledger, NamedChatError
from app.runtime.operation_log import Event, Outcome, Phase, Reason, Step, conclude, emit, phase, traced


class WebChatSend:
    def __init__(self, *, ledger=None, hybrid=None):
        self.ledger = ledger if ledger is not None else Ledger(Path("/data/wine/.kakao-web-send-v1.sqlite3"))
        self.hybrid = hybrid if hybrid is not None else HybridRoom()

    @staticmethod
    def _fingerprint(name,text):
        secret = os.environ.get("KAKAO_CONTROL_TOKEN","")
        if len(secret)<12:
            raise NamedChatError("web_send_not_configured",503)
        payload = json.dumps([name,text], ensure_ascii=False, separators=(",",":")).encode()
        return hmac.new(secret.encode(),payload,hashlib.sha256).hexdigest()

    @staticmethod
    def _visible(state):
        if state == "dispatching":
            return "dispatch_unknown"
        if state == "prepared":
            return "not_dispatched"
        return state

    def status(self, request_id):
        row = self.ledger.read(request_id)
        if row is None:
            raise NamedChatError("request_not_found",404)
        return self._visible(row[1])

    @traced(Step.SEND)
    def run(self,request_id,name,text,authorize,*,uia_only=False):
        with phase(Phase.VALIDATE):
            if (not name or name.strip()!=name or len(name)>120 or not name.isprintable()
                    or not text.strip() or len(text)>512 or len(text.encode())>2048
                    or not all(c.isprintable() or c=="\u200d" for c in text)):
                emit(Step.SEND, Event.INVALID_INPUT)
                raise NamedChatError("invalid_chat_request",422)
        with desktop_transaction(timeout=5):
            with phase(Phase.AUTHORIZE):
                authorize()
            emit(Step.SEND, Event.STARTED)
            with phase(Phase.VALIDATE):
                fingerprint = self._fingerprint(name,text)
            previous = self.ledger.read(request_id)
            if previous:
                if not hmac.compare_digest(fingerprint,previous[0]):
                    emit(Step.SEND, Event.BLOCKED, reason=Reason.SEND_REPLAY_CONFLICT)
                    raise NamedChatError("request_id_payload_conflict")
                emit(Step.SEND, Event.REPLAY)
                state = self._visible(previous[1])
                if state == "dispatch_unknown":
                    conclude(Outcome.DISPATCH_UNKNOWN)
                elif state == "dispatched_unconfirmed":
                    conclude(Outcome.DISPATCH_UNCONFIRMED)
                elif state == "blocked":
                    conclude(Outcome.REJECTED)
                return state
            self.ledger.begin(request_id,fingerprint)
            reserved = False
            failure = Reason.SEND_TARGET

            def guard_send():
                # Reserve before emitting the input event. If anything fails
                # afterwards, callers must check delivery rather than resend.
                nonlocal reserved
                authorize()
                assert_unique_room(name,focus)
                self.ledger.change(request_id,"prepared","dispatching")
                reserved = True
                emit(Step.SEND, Event.DISPATCH_RESERVED)

            try:
                with phase(Phase.FIND_TARGET):
                    emit(Step.SEND, Event.TARGET_SEARCH)
                    emit(Step.SEND, Event.AUTO_SEARCH)
                    focus=(self.hybrid.open_accessibility if uia_only else self.hybrid.open)(name,authorize=authorize)
                failure = Reason.SEND_FOCUS
                with phase(Phase.VERIFY_TARGET):
                    authorize()
                    assert_unique_room(name,focus)
                    emit(Step.SEND, Event.TARGET_VERIFIED)
                failure = Reason.SEND_DRAFT
                with phase(Phase.PASTE_DRAFT):
                    emit(Step.SEND, Event.DRAFT_PASTE_REQUESTED)
                    composer=(self.hybrid.paste_accessibility if uia_only else self.hybrid.paste)(focus,text,authorize=authorize)
                with phase(Phase.VERIFY_DRAFT):
                    if uia_only:
                        self.hybrid.verify_accessibility(focus,text,authorize=authorize)
                    else:
                        composer=self.hybrid.verify(focus,text,authorize=authorize,fallback=composer)
                    emit(Step.SEND, Event.DRAFT_VERIFIED)
                failure = Reason.SEND_GATE
                with phase(Phase.DISPATCH):
                    if uia_only:
                        self.hybrid.send_accessibility(focus,text,authorize=authorize,before_dispatch=guard_send)
                    else:
                        self.hybrid.send(focus,text,authorize=authorize,before_dispatch=guard_send,fallback=composer)
            except (DesktopError,OSError,ValueError,NamedChatError) as exc:
                uncertain=reserved or isinstance(exc,SendUnconfirmed)
                self.ledger.change(request_id,"dispatching" if reserved else "prepared",
                                   "dispatch_unknown" if uncertain else "blocked")
                if uncertain:
                    conclude(Outcome.DISPATCH_UNKNOWN)
                    emit(Step.SEND, Event.DISPATCH_UNKNOWN)
                    return "dispatch_unknown"
                conclude(Outcome.REJECTED)
                emit(Step.SEND, Event.BLOCKED, reason=failure)
                if isinstance(exc,(ClosedRoomError,RoomTargetError,NamedChatError)):
                    raise
                raise NamedChatError("send_blocked") from None
            self.ledger.change(request_id,"dispatching","dispatched_unconfirmed")
            conclude(Outcome.DISPATCH_UNCONFIRMED)
            emit(Step.SEND, Event.DISPATCHED_UNCONFIRMED)
            return "dispatched_unconfirmed"
