"""Operator-visible direct sending with a proved target, newest tail and draft."""
from __future__ import annotations

import hmac
import time

from app.current_chat import NativeDraft, _is_direct_kind
from app.desktop_control import DesktopError, desktop_transaction
from app.named_chat import NamedChatError
from app.strict_send_proof import SendProofError, capture_tail, prove_append, require_same_presend
from app.visual_composer import _digest
from app.web_steps import ChatSteps, StageSlot


class StrictDirectSend:
    """The API never scrolls, sends without a staged draft, or repeats a click."""

    def __init__(self,current,slot=None):
        self.current=current
        self.slot=slot or StageSlot()

    @staticmethod
    def _direct(focus):
        return _is_direct_kind(focus)

    def _tail(self,name,text,authorize,expected=None):
        current=self.current
        focus=current.focus(authorize)
        if focus.title!=name or (expected is not None and expected!=focus):
            raise NamedChatError("strict_direct_room_changed")
        try:
            return capture_tail(current.hybrid,focus,name,text,authorize,
                                direct_probe=self._direct,deadline=time.monotonic()+14)
        except SendProofError as exc:
            raise NamedChatError(str(exc)) from None

    def _latest(self,before,name,text,authorize):
        exact=self._tail(name,text,authorize,expected=before.focus)
        try:
            outcome=require_same_presend(before,exact)
        except SendProofError as exc:
            raise NamedChatError(str(exc)) from None
        return exact,outcome

    def _draft_is_exact(self,focus,text,session):
        candidate=self.current._drafts.get(focus)
        return (isinstance(candidate,NativeDraft) and candidate.viewer is not None and
                hmac.compare_digest(candidate.viewer,_digest(session)) and
                hmac.compare_digest(candidate.digest,_digest(text)) and
                candidate.expires>time.monotonic())

    def _delivered(self,prior,expected,text,authorize):
        current=self.current
        try:
            authorize()
            current.hybrid._guard_room(prior.focus,authorize)
            data,row,_=current.hybrid._snapshot_room(prior.focus,authorize,allow_equivalent=True)
            if not row[10]&512 or row[10]&1024:
                return False
            after=self._tail(expected,text,authorize,expected=prior.focus)
            return prove_append(prior,after,composer_empty=True)=="outgoing_bubble_verified"
        except (NamedChatError,DesktopError,OSError,ValueError):
            return False

    def run(self,stage,session,name,text,request_id,authorize,*,ticket=None):
        ChatSteps.valid_text(text)
        if not isinstance(name,str) or not name or name.strip()!=name or len(name)>120 or not name.isprintable():
            raise NamedChatError("invalid_chat_request",422)
        ledger=self.current.service.ledger
        fingerprint=self.current.service._fingerprint("\0strict-direct:"+name,text)
        expected_digest=self.slot.digest(text)
        with desktop_transaction(timeout=4):
            authorize()
            if stage=="check":
                self.slot.current=None
                prior=self._tail(name,text,authorize)
                if prior.latest_outgoing_equal:
                    return {"state":"already_present"}
                if ledger.read(request_id) is not None or ledger.unresolved_fingerprint(fingerprint):
                    raise NamedChatError("strict_direct_previous_send_unknown")
                return {"state":"preflight_verified","ticket":self.slot.issue(
                    session,"checked",name,prior,request_id,expected_digest,fingerprint)}
            state="checked" if stage=="draft" else "drafted"
            if stage not in {"draft","send"}:
                raise NamedChatError("invalid_chat_request",422)
            bound,prior,request,digest,bound_fp=self.slot.read(
                session,ticket,{state},consume=True).data
            if request!=request_id or bound!=name or not hmac.compare_digest(digest,expected_digest):
                raise NamedChatError("stage_expired_or_changed")
            if not hmac.compare_digest(fingerprint,bound_fp) or (
                    ledger.read(request_id) is not None or ledger.unresolved_fingerprint(fingerprint)):
                raise NamedChatError("strict_direct_previous_send_unknown")
            proof,outcome=self._latest(prior,name,text,authorize)
            if outcome=="already_sent":
                return {"state":"already_present"}
            if stage=="draft":
                self.current.draft(text,authorize,viewer=session,expected_focus=proof.focus)
                if not self._draft_is_exact(proof.focus,text,session):
                    raise NamedChatError("strict_direct_draft_unverified")
                return {"state":"draft_verified","ticket":self.slot.issue(
                    session,"drafted",name,proof,request_id,expected_digest,fingerprint)}
            if not self._draft_is_exact(proof.focus,text,session) or not self._direct(proof.focus):
                raise NamedChatError("strict_direct_draft_unverified")
            result=self.current.send(request_id,authorize,viewer=session,
                                     ticket_binding=(proof.focus,_digest(text),fingerprint))
            if result["state"]!="dispatched_unconfirmed":
                return result
            if self._delivered(proof,name,text,authorize):
                ledger.change(request_id,"dispatched_unconfirmed","outgoing_bubble_verified")
                return {"state":"outgoing_bubble_verified","outgoing_verified":True,"delivery_verified":False}
            return result
