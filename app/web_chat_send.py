"""Viewer-authenticated, opt-in web delivery to a verified Kakao room."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path

from app.auto_self_room import AutoSelfError, AutoSelfRoom
from app.accessibility_self import AccessibilitySelf, is_smoke_test
from app.closed_room_target import API_SELF_CHAT_LAUNCH_DIR, ClosedRoomError, ClosedRoomLauncher
from app.desktop_control import DesktopError, desktop_transaction
from app.internal_draft import paste_draft
from app.internal_room_target import RoomTargetError, _unique_candidate, assert_unique_room
from app.internal_self_test import SendUnconfirmed, send_confirmed_draft, verify_test_draft
from app.named_chat import Ledger, NamedChatError
from app.operation_log import Event, Outcome, Phase, Reason, Step, conclude, emit, phase, traced


class WebChatSend:
    def __init__(self, *, ledger=None, launcher=None, auto_self=None, accessibility=None):
        self.ledger = ledger if ledger is not None else Ledger(Path("/data/wine/.kakao-web-send-v1.sqlite3"))
        self.launcher = launcher if launcher is not None else ClosedRoomLauncher(API_SELF_CHAT_LAUNCH_DIR)
        self.auto_self = auto_self if auto_self is not None else AutoSelfRoom()
        self.accessibility = accessibility if accessibility is not None else AccessibilitySelf()

    @staticmethod
    def _allow(name):
        try:
            allowed = json.loads(os.environ.get("KAKAO_WEB_SEND_ROOMS", "[]"))
        except (TypeError, ValueError):
            raise NamedChatError("web_send_not_configured",503) from None
        if (not isinstance(allowed,list) or not allowed or len(allowed)>10 or
                not all(isinstance(x,str) and x and x.isprintable() for x in allowed)):
            raise NamedChatError("web_send_not_configured",503)
        if name not in allowed:
            raise NamedChatError("chat_not_allowed",403)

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
    def run(self,request_id,name,text,authorize):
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
            try:
                with phase(Phase.VALIDATE):
                    self._allow(name)
                    fingerprint = self._fingerprint(name,text)
            except NamedChatError:
                emit(Step.SEND, Event.BLOCKED, reason=Reason.SEND_ALLOWLIST)
                raise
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
            uia_only = is_smoke_test(name, text)

            def guard_send():
                # Reserve before emitting the input event. If anything fails
                # afterwards, callers must check delivery rather than resend.
                nonlocal reserved
                authorize()
                self._allow(name)
                assert_unique_room(name,focus)
                self.ledger.change(request_id,"prepared","dispatching")
                reserved = True
                emit(Step.SEND, Event.DISPATCH_RESERVED)

            try:
                with phase(Phase.FIND_TARGET):
                    emit(Step.SEND, Event.TARGET_SEARCH)
                    try:
                        _unique_candidate(name)
                    except RoomTargetError as exc:
                        if exc.code!="room_not_found":
                            raise
                    else:
                        # An exact display title is not proof of the recipient.
                        # Require using a registered search result and fresh window.
                        raise ClosedRoomError("close_self_chat_first")
                    if uia_only:
                        # This fixed, owner-configured smoke test must establish
                        # accessibility alone; never silently fall back to OCR.
                        emit(Step.SEND, Event.AUTO_SEARCH)
                        focus = self.accessibility.open(name, authorize=authorize)
                    else:
                        try:
                            focus=self.launcher.open(name,authorize=authorize)
                        except ClosedRoomError as exc:
                            # Only the owner-configured self-room can derive fresh
                            # visual search proof instead of reusing an old enrollment.
                            if exc.code not in {"closed_room_not_enrolled","search_client_changed"} or name!=os.environ.get("KAKAO_WEB_AUTO_SELF_CHAT_NAME"):
                                raise
                            emit(Step.SEND, Event.AUTO_SEARCH)
                            focus=self.auto_self.open(name,authorize=authorize)
                failure = Reason.SEND_FOCUS
                with phase(Phase.VERIFY_TARGET):
                    authorize()
                    assert_unique_room(name,focus)
                    emit(Step.SEND, Event.TARGET_VERIFIED)
                failure = Reason.SEND_DRAFT
                with phase(Phase.PASTE_DRAFT):
                    emit(Step.SEND, Event.DRAFT_PASTE_REQUESTED)
                    paste_draft(text,window_id=focus.window,expected_title=name)
                with phase(Phase.VERIFY_DRAFT):
                    if uia_only:
                        self.accessibility.verify_draft(name, focus)
                    else:
                        verify_test_draft(focus,text)
                    emit(Step.SEND, Event.DRAFT_VERIFIED)
                failure = Reason.SEND_GATE
                with phase(Phase.DISPATCH):
                    if uia_only:
                        self.accessibility.send(name, focus, before_dispatch=guard_send)
                    else:
                        send_confirmed_draft(window_id=focus.window,expected_title=name,expected_focus=focus,
                                             before_dispatch=guard_send,expected_text=text)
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
                if isinstance(exc,AutoSelfError):
                    raise NamedChatError(exc.code) from None
                if isinstance(exc,(ClosedRoomError,RoomTargetError,NamedChatError)):
                    raise
                raise NamedChatError("send_blocked") from None
            self.ledger.change(request_id,"dispatching","dispatched_unconfirmed")
            conclude(Outcome.DISPATCH_UNCONFIRMED)
            emit(Step.SEND, Event.DISPATCHED_UNCONFIRMED)
            return "dispatched_unconfirmed"
