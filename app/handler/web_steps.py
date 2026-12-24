"""Explicit viewer-authenticated stages for Kakao login and chat actions."""
from dataclasses import dataclass
import hmac
import secrets
import time

from fastapi import HTTPException

from app.desktop.desktop_control import DesktopError, desktop_transaction
from app.handler.internal_draft import DraftRejected, current_focus
from app.handler.internal_room_target import RoomTargetError, open_registered_room
from app.selftest.internal_self_test import SendUnconfirmed
from app.handler.named_chat import NamedChatError
from app.desktop.window_render import resize_unavailable_login_form


@dataclass(frozen=True)
class Ticket:
    key: bytes
    owner: bytes
    stage: str
    expires: float
    data: tuple


class StageSlot:
    """One short-lived workflow per shared desktop; no plaintext credentials."""
    def __init__(self, clock=time.monotonic):
        self.current = None
        self.clock = clock
        self.secret = secrets.token_bytes(32)

    def digest(self, value):
        return hmac.digest(self.secret, value.encode("utf-8"), "sha256")

    def issue(self, session, stage, *data):
        token = secrets.token_urlsafe(24)
        self.current = Ticket(self.digest(token), self.digest(session), stage,
                              self.clock() + 180, data)
        return token

    def read(self, session, token, allowed, *, consume=False):
        current = self.current
        if (not token or not current or current.expires <= self.clock() or
                current.stage not in allowed or
                not hmac.compare_digest(current.key, self.digest(token)) or
                not hmac.compare_digest(current.owner, self.digest(session))):
            raise NamedChatError("stage_expired_or_changed")
        if consume:
            self.current = None
        return current


class LoginProbe:
    """Bind every native operation to the active XID; only missing reads recover."""
    _READ_ONLY = frozenset({"login_form", "login_fields", "login_verify_account"})

    def __init__(self, desktop, window, native, authorize):
        self.desktop, self.window = desktop, window
        self.native, self.authorize = native, authorize
        self.xid = window.get("id")
        self.resizes = 0

    def active(self):
        self.authorize()
        return type(self.xid) is int and self.xid > 0 and self.desktop.active_window() == self.window

    def run(self, mode, *, account=None):
        while True:
            if not self.active():
                return 51
            result = self.native(mode, account=account, expected_xid=self.xid)
            if result != 50 or mode not in self._READ_ONLY or self.resizes >= 2:
                return result
            self.resizes += 1
            if not resize_unavailable_login_form(self.desktop, self.window, self.authorize):
                return result

    def enter(self, mode, value, *, before_dispatch=None):
        """One directly keyed credential, on the exact active login form.

        Only the account is read back as an equality verdict. The protected
        password is never requested as text; its focused field is checked
        again. Nonzero receipts stop immediately and are never retried.
        """
        if mode not in {"account","password"}:
            return 51
        if self.run("login_"+mode) or self.run("login_check_"+mode) or not self.active():
            return 51
        if before_dispatch is not None:
            before_dispatch()
        if not self.active():
            return 51
        result=self.native("direct_login_"+mode,value=value,expected_xid=self.xid)
        if result:
            return result
        if not self.active():
            return 51
        if mode=="account":
            return 52 if self.run("login_verify_account",account=value) else 0
        return 51 if self.run("login_check_password") else 0


class LoginSteps:
    def __init__(self, desktop, native, slot=None):
        self.desktop = desktop
        self.native = native
        self.slot = slot or StageSlot()

    @staticmethod
    def valid(value):
        return value and all(ord(c) >= 32 and ord(c) != 127 for c in value)

    def run(self, action, session, authorize, *, ticket=None, account=None, password=None):
        if action == "account":
            if not self.valid(account) or len(account) > 254 or account.strip() != account:
                raise NamedChatError("invalid_login_fields",422)
        elif action == "password":
            if not self.valid(password) or len(password) > 256:
                raise NamedChatError("invalid_login_fields",422)
        elif action == "submit":
            if not self.valid(account) or len(account) > 254:
                raise NamedChatError("invalid_login_fields",422)
        else:
            raise NamedChatError("invalid_login_fields",422)

        with desktop_transaction(timeout=15):
            authorize()
            desktop = self.desktop()
            current = desktop.active_window()
            if current.get("title") not in {"KakaoTalk","카카오톡"}:
                raise NamedChatError("kakao_login_window_not_active")
            if action == "account":
                self.slot.current = None
            else:
                expected = "account_entered" if action == "password" else "password_entered"
                record = self.slot.read(session,ticket,{expected},consume=True)
                window, digest = record.data
                if current != window or (action == "submit" and
                        not hmac.compare_digest(digest,self.slot.digest(account))):
                    raise NamedChatError("stage_expired_or_changed")

            probe = LoginProbe(desktop, current, self.native, authorize)

            def check(mode, error, *, account=None):
                if probe.run(mode, account=account):
                    raise NamedChatError(error)

            if action in {"account","password"}:
                check("login_fields","kakao_login_fields_not_detected")
                result=probe.enter(action,account if action=="account" else password)
                if result:
                    raise NamedChatError("kakao_login_account_unverified" if result==52 and action=="account" else
                                         "kakao_login_focus_unverified" if result==51 else
                                         "kakao_login_input_failed")
                stage = "account_entered" if action == "account" else "password_entered"
                authorize()
                key = self.slot.issue(session,stage,current,self.slot.digest(account) if action == "account" else digest)
                return {"state":stage,"ticket":key}
            check("login_verify_account","kakao_login_account_unverified",account=account)
            check("login_check_password","kakao_login_focus_unverified")
            authorize()
            check("login_submit","kakao_login_submit_unverified")
            for _ in range(3):
                try:
                    if probe.run("login_status") == 53:
                        return {"state":"credentials_rejected"}
                except DesktopError:
                    break
                time.sleep(.3)
            return {"state":"submitted_unconfirmed"}


class ChatSteps:
    def __init__(self, service, slot=None, open_existing=open_registered_room):
        self.service = service
        self.hybrid = service.hybrid
        self.slot = slot or StageSlot()
        self.open_existing = open_existing

    def open(self, session, name, uia_only, authorize):
        if not name or len(name)>120 or name.strip()!=name or not name.isprintable():
            raise NamedChatError("invalid_chat_request",422)
        with desktop_transaction(timeout=5):
            authorize()
            self.slot.current = None
            try:
                focus = self.open_existing(name)
            except RoomTargetError as exc:
                if exc.code!="room_not_found":
                    raise
                focus = self.hybrid.open_uia(name,authorize=authorize)
            self.hybrid._guard_room(focus,authorize)
            return self._opened(session,name,focus,uia_only)

    def _opened(self,session,name,focus,uia_only):
        return {"state":"opened","room_name":name,
                "ticket":self.slot.issue(session,"opened",name,focus,uia_only)}

    def attach(self,session,uia_only,authorize):
        """Bind the frontmost chat without opening any other window."""
        with desktop_transaction(timeout=5):
            authorize()
            self.slot.current=None
            try:
                focus=current_focus()
            except DraftRejected as exc:
                code="not_a_chat_window" if str(exc)=="not_a_chat_window" else "open_chat_unverified"
                raise NamedChatError(code) from None
            self.hybrid._guard_room(focus,authorize)
            return self._opened(session,focus.title,focus,uia_only)

    def read_context(self,session,ticket,authorize):
        with desktop_transaction(timeout=5):
            authorize()
            name,focus,_ = self.slot.read(session,ticket,{"opened","draft"}).data[:3]
            self.hybrid._guard_room(focus,authorize)
            return name,focus

    @staticmethod
    def valid_text(text):
        if (not text or not text.strip() or len(text)>512 or len(text.encode())>2048 or
                not all(c.isprintable() or c=="\u200d" for c in text)):
            raise NamedChatError("invalid_chat_request",422)

    def draft(self,session,ticket,request_id,text,authorize):
        self.valid_text(text)
        with desktop_transaction(timeout=5):
            authorize()
            name,focus,strict=self.slot.read(session,ticket,{"opened"},consume=True).data
            self.hybrid._guard_room(focus,authorize)
            fingerprint=self.service._fingerprint(name,text)
            self.service.ledger.begin(request_id,fingerprint)
            try:
                self.hybrid.paste_accessibility(focus,text,authorize=authorize)
                self.hybrid.verify_accessibility(focus,text,authorize=authorize)
                authorize()
                return {"state":"draft_verified","request_id":request_id,
                        "ticket":self.slot.issue(session,"draft",name,focus,strict,request_id,fingerprint)}
            except (NamedChatError,RoomTargetError,DesktopError,OSError,ValueError):
                self.service.ledger.change(request_id,"prepared","blocked")
                raise

    def send(self,session,ticket,request_id,text,authorize):
        self.valid_text(text)
        with desktop_transaction(timeout=5):
            authorize()
            name,focus,strict,pending_id,fingerprint=self.slot.read(session,ticket,{"draft"},consume=True).data
            if pending_id!=request_id or not hmac.compare_digest(fingerprint,self.service._fingerprint(name,text)):
                self.service.ledger.change(pending_id,"prepared","blocked")
                raise NamedChatError("stage_expired_or_changed")
            reserved=False
            def reserve():
                nonlocal reserved
                self.hybrid._guard_room(focus,authorize)
                self.service.ledger.change(request_id,"prepared","dispatching")
                reserved=True
            try:
                self.hybrid._guard_room(focus,authorize)
                self.hybrid.send_accessibility(focus,text,authorize=authorize,before_dispatch=reserve)
            except (NamedChatError,RoomTargetError,DesktopError,OSError,ValueError) as exc:
                if reserved or isinstance(exc,SendUnconfirmed):
                    self.service.ledger.change(request_id,"dispatching" if reserved else "prepared","dispatch_unknown")
                    return {"state":"dispatch_unknown","delivery_verified":False}
                self.service.ledger.change(request_id,"prepared","blocked")
                raise
            self.service.ledger.change(request_id,"dispatching","dispatched_unconfirmed")
            result={"state":"dispatched_unconfirmed","delivery_verified":False}
            # A confirmed dispatch is not confirmation of delivery. Offer a
            # fresh room ticket only if the same foreground window still matches.
            try:
                self.hybrid._guard_room(focus,authorize)
                opened=self._opened(session,name,focus,strict)
                result.update(room_name=opened["room_name"],room_ticket=opened["ticket"])
            except (HTTPException,NamedChatError,RoomTargetError,DesktopError,OSError,ValueError):
                pass
            return result
