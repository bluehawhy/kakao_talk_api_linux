"""Explicitly reviewed caret input: fixed regression cases and current-room messages."""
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
from app.handler.web_steps import ChatSteps
from app.ocr.composer import compare_draft
from app.desktop.window_maximize import Window, alternate_verified_mode, fit_review_window
from app.handler.strict_send_proof import TailProof
from app.history.visible_bubbles import capture_parent_rows, _parent_entries, _photo_entries
from app.uia.accessibility_overlay import ScreenBoundsError, align_snapshot, parse, _crop, inspect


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
    def __init__(self,current,ledger=None,*,target="self",room=None,text=None):
        if target not in {"self","heart","current"}:
            raise ValueError("invalid diagnostic target")
        self.target=target
        if target=="current":
            text=ChatSteps.valid_text(text)
            if "\n" in text:
                _fail("composer_multiline_writer_unavailable")
            if not room or not room.strip() or len(room)>120 or not room.isprintable():
                _fail("self_review_target")
        elif room is not None or text is not None:
            raise ValueError("fixed diagnostic target")
        self.room=room
        self.text=TEST_TEXT if target!="current" else text
        self.current=current
        self.hybrid=current.hybrid
        self.ledger=ledger if ledger is not None else Ledger(Path("/data/wine/.kakao-self-caret-review-v1.sqlite3"))
        self.tickets={}
        self.reconcile_tickets={}
        self.attempt=None

    def _owner(self):
        if self.target=="current":
            return self.room
        if self.target=="heart":
            return HEART_TITLE
        name=os.environ.get("KAKAO_WEB_AUTO_SELF_CHAT_NAME","")
        if not name or len(name)>120 or name.strip()!=name:
            _fail("self_review_target")
        return name

    def _fingerprint(self,kind):
        if self.target=="current":
            scope="\0parent-row-current:" if kind=="send" else "\0current-caret-draft:"
            return self.current.service._fingerprint(scope+self._owner(),self.text)
        return self.current.service._fingerprint("\0"+self.target+"-caret-review:"+kind+":"+self._owner(),self.text)

    def _target(self,authorize):
        authorize()
        focus=current_focus()
        if focus.title!=self._owner() or (self.target in {"heart","current"} and self.current.verified_open_focus()!=focus):
            _fail("self_review_target")
        self.hybrid._guard_room(focus,authorize)
        target=_measure_focus(focus,self.hybrid.desktop)
        if target.focus!=focus or not target.native.foreground:
            _fail("self_review_target")
        return target

    def _reconcile_observe(self,authorize):
        """One read-only native current-root observation; never focus the Edit."""
        target=self._target(authorize)
        view=inspect(authorize,self.hybrid.desktop,scope="room",include_names=True,
                     native_context=True,read_bubbles=True,allow_unpainted_read=True,
                     provider_diagnostics=True,native_timeout=3)
        self._check_target(target,authorize)
        if (view.get("_native_room_focus")!=target.focus or
            view.get("context_binding",{}).get("x11_window")!=target.focus.window or
            tuple(view.get("window_identity",{}).get("x11",{}).get("rect",()))!=target.rect):
            _fail("self_review_changed")
        w,h=view.get("bounds",(0,0,0,0))[2:]
        if w<=0 or h<=0:
            _fail("self_review_history")
        photos=_photo_entries(view)
        media={p for p,_,_ in photos}
        metadata={}
        entries=[e for e in _parent_entries(view,metadata=metadata) if e[0] not in media]
        # For reconciliation (not a send), an earlier clipped or unavailable
        # message is not evidence of the terminal row. Require every earlier
        # candidate to be wholly above the verified final outgoing row.
        if not entries:
            _fail("self_review_history")
        latest=entries[-1]
        rect=latest[0]
        if (latest[4]!="read" or latest[3] not in {"uia","msaa"} or
            latest[1]!="outgoing" or latest[2]!=self.text or
            not (0<=rect[0]<rect[2]<=w and 64<=rect[1]<rect[3]<=h) or
            any(e[0][3]>rect[1] for e in entries[:-1]) or
            any(p[3]>rect[1] for p in media)):
            _fail("self_review_history")
        rows=view.get("rows",[])
        names={n["id"]:n for n in view.get("names",[])}
        raw=set(view.get("raw_name_scope",[]))
        protected=set(view.get("password_ids",[]))
        # Require exact final row Name from the scoped tree, and reject other
        # wide rows later in the viewport (media, text, or unknown).
        matches=[]
        for r in rows:
            i,x,y,rw,rh,role,*_=r
            if role!=50020 or rw<w*.8 or y<64:
                continue
            rr=(x,y,x+rw,y+rh)
            if rr==rect:
                n=names.get(i,{})
                if (i in raw and i not in protected and n.get("status")=="read" and
                    isinstance(n.get("name"),str)):
                    matches.append(n["name"])
            elif y>=rect[1]:
                _fail("self_review_history")
        if len(matches)!=1:
            _fail("self_review_history")
        # No raw conversation text is persisted. Stable hashes of observed
        # row names and bodies bind the two observations to the same viewport.
        seq=tuple((e[0],e[1],e[4],hashlib.sha256(e[2].encode()).digest() if isinstance(e[2],str) else None) for e in entries)
        photo_seq=tuple(photos)
        name_digest=hashlib.sha256(matches[0].encode()).digest()
        latest_public={"text":self.text,"direction":"outgoing","source":latest[3]}
        final_metadata=metadata.get(rect,{})
        stamp=final_metadata.get("timestamp")
        unread=final_metadata.get("unread_count")
        if isinstance(stamp,str) and re.fullmatch(r"(?:오전|오후) (?:[1-9]|1[0-2]):[0-5][0-9]",stamp):
            latest_public["timestamp"]=stamp
        if type(unread) is int and unread>0:
            latest_public["unread_count"]=unread
        return (target,seq,photo_seq,name_digest),latest_public

    def _reconcile_public(self,latest,*,evidence="existing_outgoing_observed"):
        return {"target":self.target,"room_name":self._owner(),"test_text":self.text,
                "readback":latest,"observed_latest_outgoing":True,"evidence":evidence,
                "delivery_verified":False}

    def preview_reconcile(self,session,authorize):
        with desktop_transaction(timeout=5):
            authorize()
            session_hash=_session(session)
            fp=self._fingerprint("send")
            attempt=self.ledger.reviewed_attempt(fp)
            before,latest=self._reconcile_observe(authorize)
            after,again=self._reconcile_observe(authorize)
            if before!=after or latest!=again or self.ledger.reviewed_attempt(fp)!=attempt:
                _fail("self_review_changed")
            public=self._reconcile_public(latest)
            if attempt[1]=="outgoing_bubble_verified":
                return {"state":"already_verified","outgoing_verified":True,**self._reconcile_public(latest,evidence="existing_verified_record_and_current_outgoing")}
            self.reconcile_tickets.clear()
            ticket=secrets.token_urlsafe(24)
            self.reconcile_tickets[ticket]=(time.monotonic()+60,session_hash,attempt,before,latest)
            print("KAKAO_REVIEWED_CARET",self.target,"reconcile_preview","latest_outgoing_read",flush=True)
            return {"state":"reconcile_preview","stage":"reconcile","ticket":ticket,**public}

    def reconcile(self,session,ticket,authorize,confirmed=True,identity_confirmed=False):
        with desktop_transaction(timeout=5):
            authorize()
            if confirmed is not True or (self.target in {"heart","current"} and identity_confirmed is not True):
                _fail("self_review_confirmation")
            proof=self.reconcile_tickets.pop(ticket,None)
            if not proof or proof[0]<=time.monotonic() or proof[1]!=_session(session):
                _fail("self_review_ticket")
            _,_,attempt,before,latest=proof
            observed,latest_now=self._reconcile_observe(authorize)
            if observed!=before or latest_now!=latest:
                _fail("self_review_changed")
            fp=self._fingerprint("send")
            self.ledger.reconcile_reviewed(fp,*attempt)
            # Reconciliation is observation and operator confirmation, never
            # a native dispatch or proof of recipient delivery.
            self.attempt=None
            print("KAKAO_REVIEWED_CARET",self.target,"reconcile","existing_outgoing_verified",flush=True)
            return {"state":"outgoing_reconciled","outgoing_verified":True,**self._reconcile_public(latest,evidence="existing_outgoing_operator_confirmed_prior_send")}

    def _native(self,mode,target,rect,timeout=8):
        if self.target=="current":
            mode={"inspect_self_review_composer":"inspect_current_review_composer",
                  "self_review_keys":"current_review_keys","self_review_send":"current_review_send"}[mode]
            return _run("wine","/opt/kakao/kakao-accessibility.exe",mode,target.focus.title,
                        ",".join(map(str,rect)),expected_xid=target.focus.window,timeout=timeout,
                        input_bytes=self.text.encode("utf-8"),capture_with_input=True)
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

    def _snapshot(self,authorize,*,prepare_draft=False):
        target=self._target(authorize)
        focus=target.focus
        if prepare_draft and self.target=="current":
            expected=Window(focus.window,focus.pid,focus.process_start,focus.title)
            rect=fit_review_window(authorize,expected,target.rect,native_rect=target.native.rect)
            if rect!=target.rect:
                # Discard all pre-restore coordinates and rebind the same native room.
                fresh=self._target(authorize)
                if fresh.identity()!=target.identity() or fresh.rect!=rect:
                    _fail("self_review_changed")
                target=fresh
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
        footer=target.rect if self.target in {"heart","current"} else (x,t,gw,y+gh-t)
        facts=_parse_facts(self._native("inspect_self_review_composer",target,rect))
        if (facts["candidate_count"]!=1 or not facts["eligible"] or facts["focus_proof"]=="unavailable" or
            facts["pointer"] not in {"same_root","same_pid_background"}):
            _fail("self_review_composer")
        if (self.target=="heart" and facts["room_kind"] not in {"one_to_one","unknown"}) or (self.target=="current" and facts["room_kind"]=="conflict"):
            _fail("self_review_target")
        media=self._media(target,rect,authorize) if self.target in {"heart","current"} else ()
        def capture():
            try:
                image=_crop(desktop.screenshot_png(),footer)
            except ScreenBoundsError:
                _fail("self_review_out_of_bounds")
            except (DesktopError,OSError,ValueError):
                _fail("self_review_capture_unavailable")
            self._check_target(target,authorize)
            return image

        first=capture()
        second=capture()
        media_after=self._media(target,rect,authorize) if self.target in {"heart","current"} else ()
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
                "room_name":sample.target.focus.title,"test_text":self.text,"facts":sample.facts,
                **({"target":self.target,"room_kind":sample.facts["room_kind"],"media_count":len(sample.media)} if self.target in {"heart","current"} else {})}

    def _prior(self,session,target):
        if (self.attempt is None or self.attempt[:2]!=(_session(session),target.identity()) or
                self.attempt[3]):
            _fail("self_review_prior_attempt")
        if self.target=="current":
            attempted=self.ledger.read(self.attempt[2])
            if not attempted or attempted[1]!="dispatched_unconfirmed":
                _fail("self_review_prior_attempt")

    def _prior_send_exists(self):
        if self.target=="current":
            return self.ledger.unresolved_fingerprint(self._fingerprint("send"))
        return self.ledger.reviewed_fingerprint_exists(self._fingerprint("send")) is True

    def _finish_generic_draft(self):
        if self.target=="current" and self.attempt is not None:
            draft_id=self.attempt[2]
            existing=self.ledger.read(draft_id)
            if existing and existing[1]=="dispatched_unconfirmed":
                self.ledger.change(draft_id,"dispatched_unconfirmed","outgoing_bubble_verified")

    def preview(self,session,stage,authorize):
        if stage not in {"draft","send"}:
            _fail("self_review_invalid")
        with desktop_transaction(timeout=5):
            authorize()
            sample=self._snapshot(authorize,prepare_draft=stage=="draft")
            self._stage(sample,stage)
            if stage=="draft":
                if (self.attempt is not None or self.ledger.unresolved_fingerprint(self._fingerprint("draft")) or
                    self._prior_send_exists()):
                    _fail("self_review_prior_attempt")
            else:
                self._prior(session,sample.target)
            history_state="not_requested"
            tail=None
            if stage=="send" and self.target in {"heart","current"}:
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
            return {"state":"preview","stage":stage,"ticket":token,**self._public(sample),**({"history_state":history_state} if self.target in {"heart","current"} else {})}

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
            if self.target in {"heart","current"} and identity_confirmed is not True:
                _fail("self_review_confirmation")
            sample,_=self._consume(session,ticket,"draft",authorize,confirmed)
            fp=self._fingerprint("draft")
            if (self.attempt is not None or self.ledger.unresolved_fingerprint(fp) or
                self._prior_send_exists()):
                _fail("self_review_prior_attempt")
            draft_id=str(uuid4())
            self._check_target(sample.target,authorize)
            self.ledger.begin(draft_id,fp)
            self.ledger.change(draft_id,"prepared","dispatching")
            self.attempt=(_session(session),sample.target.identity(),draft_id,False)
            if self.target=="current":
                self.current._drafts[sample.target.focus]=None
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
            if self.target=="current":
                # The native command has completed and the attempt is durable.
                # A full room/media snapshot is costly. When the reviewed Edit
                # already provided no Value, do not repeatedly capture and
                # resize after writing. The send preview will obtain its own
                # fresh full proof independently before any dispatch.
                return self._current_draft_readback(sample,authorize)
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

    def _compare_visible_draft(self,before,authorize):
        """Rebind the exact Edit after typing. Never resize or repeat input."""
        target=before.target
        def observe():
            self._check_target(target,authorize)
            facts=_parse_facts(self._native("inspect_self_review_composer",target,before.rect,timeout=4))
            if (facts["candidate_count"]!=1 or not facts["eligible"] or
                    facts["focus_proof"]=="unavailable" or facts["room_kind"]=="conflict" or
                    facts["pointer"] not in {"same_root","same_pid_background"}):
                _fail("self_review_changed")
            return facts
        try:
            facts=observe()
            if facts["value_state"]!="unavailable":
                self._check_target(target,authorize)
                return facts["value_state"],"not_run"
            if facts["send_button_count"]!=1 or facts["send_enabled"] is not True:
                return "unavailable","unverified"
            image,_=self.hybrid.desktop.capture_foreground_region(
                before.rect,expected_window_id=target.focus.window)
            if observe()!=facts:
                return "target_changed","unverified"
            status=compare_draft(image,self.text)
            self._check_target(target,authorize)
            return "unavailable",status
        except (DesktopError,OSError,ValueError,NamedChatError):
            return "readback_unavailable","unavailable"

    def _current_draft_readback(self,before,authorize):
        """Report completed key dispatch separately from any verified draft."""
        started=time.monotonic()
        receipt={"state":"draft_attempted","input_dispatch":"keys_attempted",
                 "value_verification":"provider_unavailable_before_input","send_dispatched":False}
        if before.facts["value_state"]=="unavailable":
            receipt["value_verification"],receipt["composer_ocr"]=self._compare_visible_draft(before,authorize)
        else:
            # At most one read-only verification. No redraw or second write.
            # A changed or unavailable frame never establishes exact text.
            try:
                after=self._snapshot(authorize)
                if after.target.identity()!=before.target.identity() or after.rect!=before.rect:
                    receipt["value_verification"]="target_changed"
                else:
                    value=after.facts["value_state"]
                    receipt["value_verification"]=value
                    if value=="exact":
                        receipt["state"]="draft_verified"
                        receipt.update(self._public(after))
            except (DesktopError,OSError,ValueError,NamedChatError):
                receipt["value_verification"]="readback_unavailable"
        print("KAKAO_REVIEWED_CARET",self.target,"draft_receipt",receipt["input_dispatch"],
              "value",receipt["value_verification"],"ocr",receipt.get("composer_ocr","not_run"),"elapsed_ms",
              round((time.monotonic()-started)*1000),flush=True)
        return receipt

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
        return TailProof(sample.target.focus,sample.target.rect,tuple(seq),last==self.text)

    def _media_append(self, before, target, authorize):
        """Prove a unique prior photo anchor followed by one new terminal row.

        Only used after an explicit same-frame visual latest-history review.
        No prior empty conversation assumption or remote delivery claim.
        """
        if self.target not in {"heart","current"} or len(before.media)!=1:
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
        if len(later)!=1 or later[0][1]!="outgoing" or later[0][2]!=self.text or later[0][4]!="read":
            return False
        # One terminal target globally in the visible tree. Another wide
        # message row after the anchor is unknown, including another media.
        if sum(e[1]=="outgoing" and e[2]==self.text and e[4]=="read" for e in entries)!=1:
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
            if confirmed is not True or (self.target in {"heart","current"} and identity_confirmed is not True):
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
                if (str(exc)!="self_review_history" or self.target not in {"heart","current"} or
                    proof.history_state!="visual_review" or history_confirmed is not True):
                    raise
            if self.target in {"heart","current"} and proof.tail is not None and before!=proof.tail:
                _fail("self_review_changed")
            if self.target in {"heart","current"} and proof.history_state=="visual_review" and history_confirmed is not True:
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
                            self._finish_generic_draft()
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
                self._finish_generic_draft()
                return {"state":"outgoing_bubble_verified","outgoing_verified":True,"delivery_verified":False}
            return {"state":dispatch_state,"delivery_verified":False}
