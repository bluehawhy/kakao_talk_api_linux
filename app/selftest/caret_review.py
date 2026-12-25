"""Fixed, explicitly reviewed self-only caret test. Never a generic sender."""
from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import secrets
import time
from uuid import uuid4

from PIL import ImageChops

from app.desktop.desktop_control import DesktopCommandError, DesktopError, _run, desktop_transaction
from app.desktop.window_switch import _measure_focus
from app.handler.internal_draft import current_focus, composer_rect
from app.handler.named_chat import Ledger
from app.handler.strict_send_proof import TailProof
from app.history.visible_bubbles import capture_parent_rows
from app.uia.accessibility_overlay import align_snapshot, parse, _crop


TEST_TEXT = "테스트 전달"
SOURCES = {"uia_current_name","uia_name_property","uia_value_property","uia_value_pattern",
           "uia_text","legacy_name","legacy_value","msaa_value","win32_value","child_name"}
STATES = {"read","empty","unavailable","conflict","rejected"}


def _fail(code):
    raise DesktopError(code)


def _session(session):
    if not isinstance(session,str) or not session:
        _fail("self_review_target")
    return hashlib.sha256(session.encode()).digest()


def _parse_facts(raw):
    try:
        if len(raw)>128000:
            raise ValueError
        data=json.loads(raw)
        if set(data)!={"candidate_count","eligible","focus_proof","pointer","value_state","sources","send_button_count","send_enabled"}:
            raise ValueError
        if (type(data["candidate_count"]) is not int or not 0<=data["candidate_count"]<=256 or
            type(data["eligible"]) is not bool or data["focus_proof"] not in {"uia","msaa","caret","win32","unavailable"} or
            data["pointer"] not in {"same_root","same_pid_background","foreign","unavailable"} or
            data["value_state"] not in {"empty","exact","different","unavailable","conflict"} or
            type(data["send_button_count"]) is not int or not 0<=data["send_button_count"]<=256 or
            (data["send_enabled"] is not None and type(data["send_enabled"]) is not bool) or
            not isinstance(data["sources"],list) or len(data["sources"])>len(SOURCES)):
            raise ValueError
        seen=set()
        for x in data["sources"]:
            if set(x)!={"source","status","length","text"} or x["source"] not in SOURCES or x["source"] in seen or x["status"] not in STATES or type(x["length"]) is not int:
                raise ValueError
            seen.add(x["source"])
            if x["status"] in {"read","empty"}:
                if not isinstance(x["text"],str) or len(x["text"].encode("utf-16-le"))//2!=x["length"] or not 0<=x["length"]<=2048:
                    raise ValueError
                if (x["status"]=="empty")!=(x["text"]==""):
                    raise ValueError
            elif x["text"] is not None or not -1<=x["length"]<=2049:
                raise ValueError
        if seen!=SOURCES:
            raise ValueError
        return data
    except (ValueError,TypeError,KeyError,UnicodeError):
        _fail("self_review_composer")


@dataclass(frozen=True)
class Sample:
    target: object
    rect: tuple
    footer: tuple
    pixels: object
    facts: dict


@dataclass(frozen=True)
class Review:
    expiry: float
    session: bytes
    stage: str
    sample: Sample


def _same(a,b):
    if a.target!=b.target or a.rect!=b.rect or a.footer!=b.footer or a.facts!=b.facts or a.pixels.size!=b.pixels.size:
        return False
    delta=ImageChops.difference(a.pixels,b.pixels).getbbox()
    if delta is None:
        return True
    x,y,_,_=a.footer
    l,t,r,btm=a.rect
    return (delta[2]-delta[0]<=3 and delta[3]-delta[1]<=32 and
            l<=x+delta[0]<x+delta[2]<=r and t<=y+delta[1]<y+delta[3]<=btm)


class ReviewedSelfCaret:
    def __init__(self,current,ledger=None):
        self.current=current
        self.hybrid=current.hybrid
        self.ledger=ledger if ledger is not None else Ledger(Path("/data/wine/.kakao-self-caret-review-v1.sqlite3"))
        self.tickets={}
        self.attempt=None

    def _owner(self):
        name=os.environ.get("KAKAO_WEB_AUTO_SELF_CHAT_NAME","")
        if not name or len(name)>120 or name.strip()!=name:
            _fail("self_review_target")
        return name

    def _fingerprint(self,kind):
        return self.current.service._fingerprint("\0self-caret-review:"+kind+":"+self._owner(),TEST_TEXT)

    def _target(self,authorize):
        authorize()
        focus=current_focus()
        if focus.title!=self._owner():
            _fail("self_review_target")
        self.hybrid._guard_room(focus,authorize)
        target=_measure_focus(focus,self.hybrid.desktop)
        if target.focus!=focus or not target.native.foreground:
            _fail("self_review_target")
        return target

    def _native(self,mode,target,rect,timeout=8):
        return _run("wine","/opt/kakao/kakao-accessibility.exe",mode,target.focus.title,
                    ",".join(map(str,rect)),expected_xid=target.focus.window,timeout=timeout)

    def _snapshot(self,authorize):
        target=self._target(authorize)
        focus=target.focus
        desktop=self.hybrid.desktop
        data=align_snapshot(parse(_run("wine","/opt/kakao/kakao-accessibility.exe","inspect_room",
                  focus.title,expected_xid=focus.window,timeout=8),room=True),target.rect)
        w,h=data["bounds"][2:]
        rows=[r for r in data["rows"] if r[5]==50004 and r[7] and r[2]>=h*.65 and r[3]>=w/3]
        if len(rows)!=1:
            _fail("self_review_composer")
        rect=composer_rect(data,rows[0])
        x,y,gw,gh=target.rect
        l,t,r,b=rect
        if not (x<=l<r<=x+gw and y<=t<b<=y+gh):
            _fail("self_review_composer")
        # Full footer including the send control, not a selective text image.
        footer=(x,t,gw,y+gh-t)
        facts=_parse_facts(self._native("inspect_self_review_composer",target,rect))
        if (facts["candidate_count"]!=1 or not facts["eligible"] or facts["focus_proof"]=="unavailable" or
            facts["pointer"] not in {"same_root","same_pid_background"}):
            _fail("self_review_composer")
        first=_crop(desktop.screenshot_png(),footer)
        self._check_target(target,authorize)
        second=_crop(desktop.screenshot_png(),footer)
        self._check_target(target,authorize)
        a=Sample(target,rect,footer,first,facts)
        b=Sample(target,rect,footer,second,facts)
        if not _same(a,b):
            _fail("self_review_changed")
        # Require actually painted visible footer, not a solid unrendered image.
        if max(hi-lo for lo,hi in second.getextrema())<12:
            _fail("self_review_composer")
        return b

    def _check_target(self,target,authorize):
        if self._target(authorize)!=target:
            _fail("self_review_changed")

    def _stage(self,sample,stage):
        f=sample.facts
        if stage=="draft" and f["value_state"] not in {"empty","unavailable"}:
            _fail("self_review_value")
        if stage=="send":
            if f["value_state"] not in {"exact","unavailable"}:
                _fail("self_review_value")
            if f["send_button_count"]!=1 or f["send_enabled"] is not True:
                _fail("self_review_button")

    def _public(self,sample):
        out=BytesIO()
        sample.pixels.save(out,format="PNG")
        return {"png":base64.b64encode(out.getvalue()).decode("ascii"),
                "room_name":sample.target.focus.title,"test_text":TEST_TEXT,"facts":sample.facts}

    def _prior(self,session,target):
        if (self.attempt is None or self.attempt[:2]!=(_session(session),target.identity()) or
                self.attempt[3]):
            _fail("self_review_prior_attempt")

    def preview(self,session,stage,authorize):
        if stage not in {"draft","send"}:
            _fail("self_review_invalid")
        with desktop_transaction(timeout=5):
            authorize()
            sample=self._snapshot(authorize)
            self._stage(sample,stage)
            if stage=="draft":
                if self.attempt is not None or self.ledger.unresolved_fingerprint(self._fingerprint("draft")):
                    _fail("self_review_prior_attempt")
            else:
                self._prior(session,sample.target)
            self.tickets.clear()
            token=secrets.token_urlsafe(24)
            self.tickets[token]=Review(time.monotonic()+60,_session(session),stage,sample)
            return {"state":"preview","stage":stage,"ticket":token,**self._public(sample)}

    def _consume(self,session,ticket,stage,authorize,confirmed):
        if confirmed is not True:
            _fail("self_review_confirmation")
        proof=self.tickets.pop(ticket,None)
        if not proof or proof.expiry<=time.monotonic() or proof.session!=_session(session) or proof.stage!=stage:
            _fail("self_review_ticket")
        sample=self._snapshot(authorize)
        self._stage(sample,stage)
        if not _same(proof.sample,sample):
            _fail("self_review_changed")
        return sample

    def draft(self,session,ticket,authorize,confirmed=True):
        with desktop_transaction(timeout=5):
            authorize()
            sample=self._consume(session,ticket,"draft",authorize,confirmed)
            fp=self._fingerprint("draft")
            if self.attempt is not None or self.ledger.unresolved_fingerprint(fp):
                _fail("self_review_prior_attempt")
            draft_id=str(uuid4())
            self._check_target(sample.target,authorize)
            self.ledger.begin(draft_id,fp)
            self.ledger.change(draft_id,"prepared","dispatching")
            self.attempt=(_session(session),sample.target.identity(),draft_id,False)
            try:
                response=self._native("self_review_keys",sample.target,sample.rect,timeout=25)
                if response.strip()!=b"keys_attempted":
                    _fail("self_review_invalid")
            except DesktopCommandError as exc:
                if exc.kind=="exit" and exc.returncode in {90,92,95,96}:
                    self.ledger.change(draft_id,"dispatching","blocked")
                    self.attempt=None
                    return {"state":"draft_blocked","reason":{90:"self_review_target",92:"self_review_composer",95:"self_review_value",96:"self_review_composer"}[exc.returncode]}
                self.ledger.change(draft_id,"dispatching","dispatch_unknown")
                return {"state":"draft_unknown"}
            except (DesktopError,OSError,ValueError):
                self.ledger.change(draft_id,"dispatching","dispatch_unknown")
                return {"state":"draft_unknown"}
            self.ledger.change(draft_id,"dispatching","dispatched_unconfirmed")
            try:
                after=self._snapshot(authorize)
                if after.target!=sample.target:
                    _fail("self_review_changed")
                return {"state":"draft_verified" if after.facts["value_state"]=="exact" else "draft_attempted",**self._public(after)}
            except (DesktopError,OSError,ValueError):
                return {"state":"draft_attempted"}

    def _tail(self,sample,authorize):
        self._check_target(sample.target,authorize)
        receipt=capture_parent_rows(self.hybrid,sample.target.focus,authorize,sample.target.rect,time.monotonic()+7)
        self._check_target(sample.target,authorize)
        if (not isinstance(receipt,dict) or receipt.get("room_name")!=sample.target.focus.title or
            receipt.get("state")!="read" or receipt.get("clipped_or_limited") or not receipt.get("items")):
            _fail("self_review_history")
        seq=[]
        last=None
        for item in receipt["items"]:
            if item.get("status")!="read" or item.get("source") not in {"uia","msaa"} or item.get("direction") not in {"incoming","outgoing"} or not isinstance(item.get("text"),str):
                _fail("self_review_history")
            direction="left" if item["direction"]=="incoming" else "right"
            seq.append((direction,hashlib.sha256(item["text"].encode("utf-8")).digest()))
            if direction=="right":
                last=item["text"]
        if last is None:
            _fail("self_review_history")
        return TailProof(sample.target.focus,sample.target.rect,tuple(seq),last==TEST_TEXT)

    def send(self,session,ticket,request_id,authorize,confirmed=True):
        with desktop_transaction(timeout=5):
            authorize()
            if confirmed is not True:
                _fail("self_review_confirmation")
            fp=self._fingerprint("send")
            previous=self.ledger.read(request_id)
            if previous:
                if previous[0]!=fp:
                    _fail("self_review_invalid")
                return {"state":self.current.service._visible(previous[1])}
            sample=self._consume(session,ticket,"send",authorize,confirmed)
            self._prior(session,sample.target)
            before=self._tail(sample,authorize)
            if before.latest_outgoing_equal:
                self.ledger.begin(request_id,fp)
                self.ledger.change(request_id,"prepared","blocked")
                return {"state":"already_present","delivery_verified":False}
            if self.ledger.unresolved_fingerprint(fp):
                _fail("self_review_prior_attempt")
            # Reobserve exact same reviewed draft after reading history.
            fresh=self._snapshot(authorize)
            self._stage(fresh,"send")
            if not _same(sample,fresh):
                _fail("self_review_changed")
            self.ledger.begin(request_id,fp)
            self.ledger.change(request_id,"prepared","dispatching")
            self.attempt=(*self.attempt[:3],True)
            try:
                response=self._native("self_review_send",fresh.target,fresh.rect)
                if response.strip()!=b"send_attempted":
                    _fail("self_review_invalid")
            except DesktopCommandError as exc:
                blocked={80:"self_review_button",81:"self_review_button",82:"self_review_button",
                         83:"self_review_changed",90:"self_review_target",92:"self_review_composer",95:"self_review_value"}
                if exc.kind=="exit" and exc.returncode in blocked:
                    self.ledger.change(request_id,"dispatching","blocked")
                    self.attempt=(*self.attempt[:3],False)
                    return {"state":"not_dispatched","reason":blocked[exc.returncode],"delivery_verified":False}
                self.ledger.change(request_id,"dispatching","dispatch_unknown")
                return {"state":"dispatch_unknown","delivery_verified":False}
            except (DesktopError,OSError,ValueError):
                self.ledger.change(request_id,"dispatching","dispatch_unknown")
                return {"state":"dispatch_unknown","delivery_verified":False}
            self.ledger.change(request_id,"dispatching","dispatched_unconfirmed")
            for _ in range(3):
                try:
                    time.sleep(.25)
                    after=self._tail(fresh,authorize)
                    # Independently prove a newly appended fixed outgoing
                    # row. Do not assert a provider-omitted composer is empty.
                    old,new=before.sequence,after.sequence
                    if (before.focus!=after.focus or before.geometry!=after.geometry or
                        before.latest_outgoing_equal or not after.latest_outgoing_equal or
                        not new or new[-1][0]!="right"):
                        _fail("self_review_history")
                    overlaps=[k for k in range(2,min(len(old),len(new)-1)+1) if old[-k:]==new[:k]]
                    if len(overlaps)!=1 or len(new)!=overlaps[0]+1:
                        _fail("self_review_history")
                    anchor=old[-overlaps[0]:]
                    if sum(old[i:i+len(anchor)]==anchor for i in range(len(old)-len(anchor)+1))!=1:
                        _fail("self_review_history")
                except (DesktopError,OSError,ValueError):
                    continue
                self.ledger.change(request_id,"dispatched_unconfirmed","outgoing_bubble_verified")
                return {"state":"outgoing_bubble_verified","outgoing_verified":True,"delivery_verified":False}
            return {"state":"dispatched_unconfirmed","delivery_verified":False}
