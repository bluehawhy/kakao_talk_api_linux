"""Fixed, explicitly reviewed self/heart caret tests. Never a generic sender."""
from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
from io import BytesIO
import json
import os
import re
from pathlib import Path
import secrets
import time
from uuid import uuid4

from PIL import ImageChops, ImageDraw

from app.desktop.desktop_control import DesktopCommandError, DesktopError, _run, desktop_transaction
from app.desktop.window_switch import _measure_focus
from app.handler.internal_draft import current_focus, composer_rect
from app.handler.named_chat import Ledger, NamedChatError
from app.desktop.window_maximize import Window, alternate_verified_mode
from app.handler.strict_send_proof import TailProof
from app.history.visible_bubbles import capture_parent_rows, _parent_entries
from app.uia.accessibility_overlay import align_snapshot, parse, _crop, inspect


TEST_TEXT = "테스트 전달"
HEART_TITLE = "내사랑🩷"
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
        if set(data)!={"candidate_count","eligible","focus_proof","pointer","value_state","sources","send_button_count","send_enabled","room_kind"}:
            raise ValueError
        if (type(data["candidate_count"]) is not int or not 0<=data["candidate_count"]<=256 or
            type(data["eligible"]) is not bool or data["focus_proof"] not in {"uia","msaa","caret","win32","unavailable"} or
            data["pointer"] not in {"same_root","same_pid_background","foreign","unavailable"} or
            data["value_state"] not in {"empty","exact","different","unavailable","conflict"} or
            data["room_kind"] not in {"self","one_to_one","group","unknown","conflict"} or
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
    media: tuple = ()


@dataclass(frozen=True)
class Review:
    expiry: float
    session: bytes
    stage: str
    sample: Sample
    history_state: str = "not_requested"
    tail: TailProof | None = None


def _same(a,b):
    if a.target!=b.target or a.rect!=b.rect or a.footer!=b.footer or a.facts!=b.facts or a.media!=b.media or a.pixels.size!=b.pixels.size:
        return False
    difference=ImageChops.difference(a.pixels,b.pixels)
    # Only provider-confirmed media child rectangles, not the parent message
    # row containing sender/time or any header/composer area.
    draw=ImageDraw.Draw(difference)
    for (l,t,r,btm),_ in a.media:
        draw.rectangle((l,t,r-1,btm-1),fill=(0,0,0))
    delta=difference.getbbox()
    if delta is None:
        return True
    x,y,_,_=a.footer
    l,t,r,btm=a.rect
    return (delta[2]-delta[0]<=3 and delta[3]-delta[1]<=32 and
            l<=x+delta[0]<x+delta[2]<=r and t<=y+delta[1]<y+delta[3]<=btm)


class ReviewedSelfCaret:
    def __init__(self,current,ledger=None,*,target="self"):
        if target not in {"self","heart"}:
            raise ValueError("invalid diagnostic target")
        self.target=target
        self.current=current
        self.hybrid=current.hybrid
        self.ledger=ledger if ledger is not None else Ledger(Path("/data/wine/.kakao-self-caret-review-v1.sqlite3"))
        self.tickets={}
        self.attempt=None

    def _owner(self):
        if self.target=="heart":
            return HEART_TITLE
        name=os.environ.get("KAKAO_WEB_AUTO_SELF_CHAT_NAME","")
        if not name or len(name)>120 or name.strip()!=name:
            _fail("self_review_target")
        return name

    def _fingerprint(self,kind):
        return self.current.service._fingerprint("\0"+self.target+"-caret-review:"+kind+":"+self._owner(),TEST_TEXT)

    def _target(self,authorize):
        authorize()
        focus=current_focus()
        if focus.title!=self._owner() or (self.target=="heart" and self.current.verified_open_focus()!=focus):
            _fail("self_review_target")
        self.hybrid._guard_room(focus,authorize)
        target=_measure_focus(focus,self.hybrid.desktop)
        if target.focus!=focus or not target.native.foreground:
            _fail("self_review_target")
        return target

    def _native(self,mode,target,rect,timeout=8):
        return _run("wine","/opt/kakao/kakao-accessibility.exe",mode,target.focus.title,
                    ",".join(map(str,rect)),expected_xid=target.focus.window,timeout=timeout)

    def _media(self,target,composer,authorize):
        """Only the actual witnessed photo parent + contained visual child."""
        snapshot=inspect(authorize,self.hybrid.desktop,scope="room",include_names=True,
                         native_context=True,read_bubbles=True,allow_unpainted_read=True,
                         provider_diagnostics=True,native_timeout=3)
        self._check_target(target,authorize)
        if (snapshot.get("_native_room_focus")!=target.focus or
            snapshot.get("context_binding",{}).get("x11_window")!=target.focus.window or
            tuple(snapshot.get("window_identity",{}).get("x11",{}).get("rect",()))!=target.rect):
            _fail("self_review_changed")
        rows=snapshot.get("rows",[])
        names={e["id"]:e for e in snapshot.get("names",[])}
        raw=set(snapshot.get("raw_name_scope",[]))
        protected=set(snapshot.get("password_ids",[]))
        x0,y0,w,h=target.rect
        limit=composer[1]-y0
        evidence=[]
        for row in rows:
            i,x,y,rw,rh,role,*_=row
            n=names.get(i,{})
            label=n.get("name")
            if (role!=50020 or rw<w*.8 or y<64 or y+rh>limit or i in protected or
                i not in raw or n.get("status")!="read" or not isinstance(label,str) or
                not re.fullmatch(r"[^,\n]{1,120}, 사진, (?:오전|오후) (?:[1-9]|1[0-2]):[0-5][0-9]",label)):
                continue
            children=[r for r in rows if r[5]==50026 and r[0] not in protected and
                      x<=r[1]<r[1]+r[3]<=x+rw and y<=r[2]<r[2]+r[4]<=y+rh and
                      32<=r[3]<=w*.75 and r[4]>=32 and
                      0<=r[1]<r[1]+r[3]<=w and 64<=r[2]<r[2]+r[4]<=limit]
            if len(children)!=1:
                continue
            child=children[0]
            _,cx,cy,cw,ch,*_=child
            # Don't exempt another provider text/control lying within child.
            if any(r[0] not in {i,child[0]} and r[5] in {50004,50020,50000} and
                   max(cx,r[1])<min(cx+cw,r[1]+r[3]) and max(cy,r[2])<min(cy+ch,r[2]+r[4])
                   for r in rows):
                continue
            evidence.append(((cx,cy,cx+cw,cy+ch),hashlib.sha256(label.encode()).digest()))
        return tuple(sorted(evidence))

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
        footer=target.rect if self.target=="heart" else (x,t,gw,y+gh-t)
        facts=_parse_facts(self._native("inspect_self_review_composer",target,rect))
        if (facts["candidate_count"]!=1 or not facts["eligible"] or facts["focus_proof"]=="unavailable" or
            facts["pointer"] not in {"same_root","same_pid_background"}):
            _fail("self_review_composer")
        if self.target=="heart" and facts["room_kind"] not in {"one_to_one","unknown"}:
            _fail("self_review_target")
        media=self._media(target,rect,authorize) if self.target=="heart" else ()
        first=_crop(desktop.screenshot_png(),footer)
        self._check_target(target,authorize)
        second=_crop(desktop.screenshot_png(),footer)
        self._check_target(target,authorize)
        media_after=self._media(target,rect,authorize) if self.target=="heart" else ()
        a=Sample(target,rect,footer,first,facts,media)
        b=Sample(target,rect,footer,second,facts,media_after)
        if not _same(a,b):
            _fail("self_review_changed")
        # Require actually painted visible footer, not a solid unrendered image.
        if max(hi-lo for lo,hi in second.crop((0,t-footer[1],footer[2],footer[3])).getextrema())<12:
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
                "room_name":sample.target.focus.title,"test_text":TEST_TEXT,"facts":sample.facts,
                **({"target":"heart","room_kind":sample.facts["room_kind"],"media_count":len(sample.media)} if self.target=="heart" else {})}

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
            history_state="not_requested"
            tail=None
            if stage=="send" and self.target=="heart":
                try:
                    tail=self._tail(sample,authorize)
                    if tail.latest_outgoing_equal:
                        return {"state":"already_present","target":"heart","delivery_verified":False}
                    if sample.media:
                        history_state="visual_review"
                    else:
                        history_state="complete"
                except DesktopError as exc:
                    if str(exc)!="self_review_history":
                        raise
                    history_state="visual_review"
                fresh=self._snapshot(authorize)
                if not _same(sample,fresh):
                    _fail("self_review_changed")
                sample=fresh
            print("KAKAO_REVIEWED_CARET",self.target,"preview",stage,"media",len(sample.media),"history",history_state,flush=True)
            self.tickets.clear()
            token=secrets.token_urlsafe(24)
            self.tickets[token]=Review(time.monotonic()+60,_session(session),stage,sample,history_state,tail)
            return {"state":"preview","stage":stage,"ticket":token,**self._public(sample),**({"history_state":history_state} if self.target=="heart" else {})}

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
        return sample,proof

    def draft(self,session,ticket,authorize,confirmed=True,*,identity_confirmed=False):
        with desktop_transaction(timeout=5):
            authorize()
            if self.target=="heart" and identity_confirmed is not True:
                _fail("self_review_confirmation")
            sample,_=self._consume(session,ticket,"draft",authorize,confirmed)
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
            print("KAKAO_REVIEWED_CARET",self.target,"draft","keys_attempted",flush=True)
            latest=None
            target=sample.target
            for index in range(3):
                try:
                    after=self._snapshot(authorize)
                    if after.target.identity()!=target.identity():
                        _fail("self_review_changed")
                    latest=after
                    if after.facts["value_state"]=="exact":
                        return {"state":"draft_verified",**self._public(after)}
                    if after.facts["value_state"] in {"different","conflict"}:
                        break
                except (DesktopError,OSError,ValueError,NamedChatError):
                    latest=None
                if index==2 or not self._redraw(target,authorize):
                    break
                latest=None
            return {"state":"draft_attempted",**(self._public(latest) if latest else {})}

    def _redraw(self,target,authorize):
        """One exact-identity size transition, no repeat input or send."""
        f=target.focus
        expected=Window(f.window,f.pid,f.process_start,f.title)
        try:
            if self._target(authorize).identity()!=target.identity():
                return False
            return bool(alternate_verified_mode(authorize,expected) and
                        self._target(authorize).identity()==target.identity())
        except (DesktopError,NamedChatError,OSError,ValueError):
            return False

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

    def _media_append(self, before, target, authorize):
        """Prove a unique prior photo anchor followed by one new terminal row.

        Only used after an explicit same-frame visual latest-history review.
        No prior empty conversation assumption or remote delivery claim.
        """
        if self.target!="heart" or len(before.media)!=1:
            return False
        _,anchor=before.media[0]
        if self._target(authorize).identity()!=target.identity():
            return False
        snapshot=inspect(authorize,self.hybrid.desktop,scope="room",include_names=True,
                         native_context=True,read_bubbles=True,allow_unpainted_read=True,
                         provider_diagnostics=True,native_timeout=3)
        self._check_target(target,authorize)
        if (snapshot.get("_native_room_focus")!=target.focus or
            snapshot.get("context_binding",{}).get("x11_window")!=target.focus.window or
            tuple(snapshot.get("window_identity",{}).get("x11",{}).get("rect",()))!=target.rect):
            return False
        rows=snapshot.get("rows",[])
        names={e["id"]:e for e in snapshot.get("names",[])}
        raw=set(snapshot.get("raw_name_scope",[]))
        protected=set(snapshot.get("password_ids",[]))
        w,h=snapshot["bounds"][2:]
        # A readable anchor must still be uniquely present in a full-width
        # parent row, before the new outgoing message, not a preview or header.
        anchors=[r for r in rows if r[5]==50020 and r[0] in raw and r[0] not in protected
                 and r[3]>=w*.8 and r[2]>=64 and r[2]+r[4]<=h
                 and names.get(r[0],{}).get("status")=="read"
                 and isinstance(names.get(r[0],{}).get("name"),str)
                 and hashlib.sha256(names[r[0]]["name"].encode()).digest()==anchor]
        if len(anchors)!=1:
            return False
        parent=anchors[0]
        _,px,py,pw,ph,*_=parent
        images=[r for r in rows if r[5]==50026 and r[0] not in protected and
                px<=r[1]<r[1]+r[3]<=px+pw and py<=r[2]<r[2]+r[4]<=py+ph and
                32<=r[3]<=w*.75 and r[4]>=32 and
                0<=r[1]<r[1]+r[3]<=w and 64<=r[2]<r[2]+r[4]<=h]
        if len(images)!=1:
            return False
        child=images[0]
        _,cx,cy,cw,ch,*_=child
        if any(r[0] not in {parent[0],child[0]} and r[5] in {50004,50020,50000} and
               max(cx,r[1])<min(cx+cw,r[1]+r[3]) and max(cy,r[2])<min(cy+ch,r[2]+r[4])
               for r in rows):
            return False
        entries=_parent_entries(snapshot)
        later=[e for e in entries if e[0][1]>=parent[2]+parent[4]]
        if len(later)!=1 or later[0][1]!="outgoing" or later[0][2]!=TEST_TEXT or later[0][4]!="read":
            return False
        # One terminal target globally in the visible tree. Another wide
        # message row after the anchor is unknown, including another media.
        if sum(e[1]=="outgoing" and e[2]==TEST_TEXT and e[4]=="read" for e in entries)!=1:
            return False
        newrect=later[0][0]
        for r in rows:
            if r[5]!=50020 or r[3]<w*.8 or r[2]<parent[2]+parent[4] or r[2]+r[4]>h:
                continue
            rect=(r[1],r[2],r[1]+r[3],r[2]+r[4])
            if rect!=newrect:
                return False
        return True

    def send(self,session,ticket,request_id,authorize,confirmed=True,*,identity_confirmed=False,history_confirmed=False):
        with desktop_transaction(timeout=5):
            authorize()
            if confirmed is not True or (self.target=="heart" and identity_confirmed is not True):
                _fail("self_review_confirmation")
            fp=self._fingerprint("send")
            previous=self.ledger.read(request_id)
            if previous:
                if previous[0]!=fp:
                    _fail("self_review_invalid")
                return {"state":self.current.service._visible(previous[1])}
            sample,proof=self._consume(session,ticket,"send",authorize,confirmed)
            self._prior(session,sample.target)
            before=None
            try:
                before=self._tail(sample,authorize)
            except DesktopError as exc:
                if (str(exc)!="self_review_history" or self.target!="heart" or
                    proof.history_state!="visual_review" or history_confirmed is not True):
                    raise
            if self.target=="heart" and proof.tail is not None and before!=proof.tail:
                _fail("self_review_changed")
            if self.target=="heart" and proof.history_state=="visual_review" and history_confirmed is not True:
                _fail("self_review_confirmation")
            if before is not None and before.latest_outgoing_equal:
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
            before_media=fresh
            dispatch_state="dispatched_unconfirmed"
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
                dispatch_state="dispatch_unknown"
            except (DesktopError,OSError,ValueError):
                dispatch_state="dispatch_unknown"
            self.ledger.change(request_id,"dispatching",dispatch_state)
            print("KAKAO_REVIEWED_CARET",self.target,"send",dispatch_state,"media",len(before_media.media),flush=True)
            for index in range(3):
                try:
                    time.sleep(.25)
                    if before is None:
                        if (proof.history_state=="visual_review" and history_confirmed is True and
                            self._media_append(before_media,fresh.target,authorize)):
                            print("KAKAO_REVIEWED_CARET",self.target,"send","media_anchor_append",flush=True)
                            self.ledger.change(request_id,dispatch_state,"outgoing_bubble_verified")
                            return {"state":"outgoing_bubble_verified","outgoing_verified":True,"delivery_verified":False}
                        _fail("self_review_history")
                    after=self._tail(fresh,authorize)
                    # Independently prove a newly appended fixed outgoing
                    # row. Do not assert a provider-omitted composer is empty.
                    old,new=before.sequence,after.sequence
                    if (before.focus!=after.focus or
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
                    if index==0 and self._redraw(fresh.target,authorize):
                        try:
                            changed=self._target(authorize)
                            if changed.identity()!=fresh.target.identity():
                                break
                            fresh=Sample(changed,fresh.rect,fresh.footer,fresh.pixels,fresh.facts)
                        except (DesktopError,NamedChatError,OSError,ValueError):
                            break
                    continue
                self.ledger.change(request_id,dispatch_state,"outgoing_bubble_verified")
                return {"state":"outgoing_bubble_verified","outgoing_verified":True,"delivery_verified":False}
            return {"state":dispatch_state,"delivery_verified":False}
