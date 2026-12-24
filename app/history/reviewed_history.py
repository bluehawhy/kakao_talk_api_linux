"""Explicitly reviewed outgoing self-chat snapshots in the existing private archive."""
from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import hmac
from io import BytesIO
import json
import math
import os
import secrets
from threading import Lock
import time

from PIL import Image

from app.ocr import chat_ocr
from app.history import message_history as history
from app.desktop import window_maximize
from app.handler.closed_room_target import NativeSearch
from app.handler.current_chat import _read_room_kind
from app.desktop.desktop_control import DesktopControl, DesktopError, desktop_transaction
from app.handler.internal_draft import Focus, current_focus
from app.handler.internal_room_target import assert_unique_room
from app.handler.named_chat import NamedChatError
from app.desktop.window_render import chat_surface_edge, room_surface_state


def owner_name():
    # This is the operator's configured self-chat identity, never a request name.
    name=os.environ.get("KAKAO_WEB_AUTO_SELF_CHAT_NAME","")
    if not NativeSearch.unicode_keys(name):
        raise history.HistoryError("history_review_self_unavailable")
    return name


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _image_key(image):
    return _hash(f"{image.width}:{image.height}:".encode()+image.tobytes())


def _payload_hash(texts):
    return _hash(json.dumps(texts,ensure_ascii=True,separators=(",",":")).encode())


def _png(image):
    out=BytesIO()
    image.save(out,format="PNG")
    return base64.b64encode(out.getvalue()).decode("ascii")


@dataclass(frozen=True)
class Selected:
    focus: Focus
    geometry: tuple
    rect: tuple
    pixel_hash: str
    frame_hash: str


@dataclass(frozen=True)
class Ticket:
    viewer: str
    expires: float
    selected: Selected
    rows: tuple


class Reviews:
    def __init__(self,*,clock=time.monotonic):
        self.clock=clock
        self.lock=Lock()
        self.pending={}

    @staticmethod
    def capture(rect,window_id,authorize,*,expected=None):
        """No navigation, no read receipt action: capture the already open self room."""
        authorize()
        name=owner_name()
        with desktop_transaction(timeout=3):
            try:
                focus=current_focus()
                if focus.title!=name or focus.window!=window_id:
                    raise history.HistoryError("history_review_wrong_room")
                if expected is not None and focus!=expected.focus:
                    raise history.HistoryError("history_review_frame_changed")
                assert_unique_room(name,focus)
                if _read_room_kind(focus)[0] in {"one_to_one","group"}:
                    raise history.HistoryError("history_review_wrong_room")
                desktop=DesktopControl()
                pictures=[]
                geometry=None
                retry=False
                while len(pictures)<2:
                    payload,bounds,context=desktop.capture_foreground_png(expected_window_id=focus.window)
                    xid,title,x,y,w,h=context
                    if (xid!=window_id or title not in {_hash(name.encode()),_hash((name+"\n").encode())}
                            or bounds!=(x,y,x+w,y+h)):
                        raise history.HistoryError("history_review_frame_changed")
                    measured=x,y,w,h
                    if geometry is not None and geometry!=measured:
                        raise history.HistoryError("history_review_frame_changed")
                    geometry=measured
                    with Image.open(BytesIO(payload)) as image:
                        frame=image.crop(bounds).convert("RGB")
                    if room_surface_state(frame)=="white_blank":
                        # Only the initial preview can recover. Never resize
                        # while validating a previously approved save ticket.
                        if expected is not None or retry:
                            raise history.HistoryError("history_review_region_unverified")
                        assert_unique_room(name,focus)
                        try:
                            window_maximize.repaint_shortcut(authorize,
                                window_maximize.Window(focus.window,focus.pid,focus.process_start,focus.title))
                        except NamedChatError as exc:
                            raise history.HistoryError(exc.code) from None
                        time.sleep(.30)
                        retry=True
                        pictures.clear()
                        continue
                    pictures.append(frame)
                x,y,w,h=geometry
                edges=[chat_surface_edge(frame) for frame in pictures]
                if edges[0] is None or edges[0]!=edges[1]:
                    raise history.HistoryError("history_review_region_unverified")
                # The independently verified visible history/composer edge,
                # not the automatic incoming Reader's UIA/scroll proof, bounds
                # this manual selection. Leave both title and composer out.
                l,t,r,b=rect
                if not (x+2<=l<r<=x+w-2 and y+max(72,min(112,int(h*.13)))<=t<b<=y+edges[0]-8):
                    raise history.HistoryError("history_review_region_unverified")
                area=l-x,t-y,r-x,b-y
                first,second=(frame.crop(area) for frame in pictures)
                assert_unique_room(name,focus)
                authorize()
                pixel_hash=_image_key(second)
                if _image_key(first)!=pixel_hash:
                    raise history.HistoryError("history_review_frame_changed")
                # Same selection pixels may recur in a different run of
                # identical bubbles. Also pin the wider history viewport
                # (which can include surrounding rows/time labels), without
                # persisting any screenshot or sampling the composer/title.
                witness=(2,max(72,min(112,int(h*.13))),w-2,edges[0]-8)
                pair=[_image_key(frame.crop(witness)) for frame in pictures]
                if pair[0]!=pair[1]:
                    raise history.HistoryError("history_review_frame_changed")
                frame_hash=_payload_hash([list(area),pixel_hash,pair[1]])
                selected=Selected(focus,geometry,rect,pixel_hash,frame_hash)
                if expected is not None and selected!=expected:
                    raise history.HistoryError("history_review_frame_changed")
                return second,selected
            except history.HistoryError:
                raise
            except (DesktopError,ValueError,OSError) as exc:
                raise history.HistoryError("history_review_frame_changed") from exc

    def issue(self,viewer,selected,image,candidates,*,complete):
        if not complete or not 1<=len(candidates)<=chat_ocr.MAX_BUBBLES:
            return None
        rows,images=[],[]
        ox,oy,_,_=selected.rect
        boxes,incomplete=chat_ocr._bubble_boxes(image)
        ordered=[(item["side"],tuple(item["box"][key] for key in ("x","y","width","height")))
                 for item in candidates]
        expected=[(box.side,(ox+l,oy+t,r-l,b-t)) for box in boxes for l,t,r,b in [box.rect]]
        if incomplete or ordered!=expected or any(side!="right" for side,_ in ordered):
            return None
        for candidate,box in zip(candidates,boxes):
            crop=image.crop(box.rect)
            score=candidate["confidence"]
            if not math.isfinite(score):
                return None
            rows.append((_image_key(crop),score))
            images.append(_png(crop))
        raw=secrets.token_urlsafe(32)
        key=_hash(raw.encode())
        viewer_key=_hash(viewer.encode())
        now=self.clock()
        with self.lock:
            for k,v in list(self.pending.items()):
                if v.expires<=now or hmac.compare_digest(v.viewer,viewer_key):
                    del self.pending[k]
            while len(self.pending)>=8:
                del self.pending[next(iter(self.pending))]
            self.pending[key]=Ticket(viewer_key,now+180,selected,tuple(rows))
        return {"ticket":raw,"images":images,"expires_in":180}

    def save(self,viewer,raw,texts,authorize,archive):
        authorize()
        name=owner_name()
        if not all(t.strip() and len(t)<=history.MAX_TEXT and all(c.isprintable() or c in "\n\u200d" for c in t) for t in texts):
            raise history.HistoryError("history_review_invalid_text",422)
        key,viewer_key=_hash(raw.encode()),_hash(viewer.encode())
        body_hash=_payload_hash(texts)
        with desktop_transaction(timeout=4):
            receipt=archive.reviewed_receipt(key,viewer_key,name,body_hash)
            if receipt is not None:
                authorize()
                return receipt
            with self.lock:
                proof=self.pending.get(key)
                if proof is None or proof.expires<=self.clock() or not hmac.compare_digest(proof.viewer,viewer_key):
                    raise history.HistoryError("history_review_expired")
                del self.pending[key]
            if proof.selected.focus.title!=name or len(texts)!=len(proof.rows):
                raise history.HistoryError("history_review_conflict")
            self.capture(proof.selected.rect,proof.selected.focus.window,authorize,expected=proof.selected)
            if proof.expires<=self.clock():
                raise history.HistoryError("history_review_expired")
            rows=[(pixel,text,score) for (pixel,score),text in zip(proof.rows,texts)]
            def verify_commit_frame():
                try:
                    assert_unique_room(name,proof.selected.focus)
                    image,context=DesktopControl().capture_foreground_region(
                        proof.selected.rect,expected_window_id=proof.selected.focus.window)
                except DesktopError as exc:
                    raise history.HistoryError("history_review_frame_changed") from exc
                if tuple(context[2:])!=proof.selected.geometry or _image_key(image)!=proof.selected.pixel_hash:
                    raise history.HistoryError("history_review_frame_changed")
                if proof.expires<=self.clock():
                    raise history.HistoryError("history_review_expired")
                authorize()
            return archive.save_reviewed(key,viewer_key,name,proof.selected.frame_hash,body_hash,rows,authorize,
                                         verify=verify_commit_frame)
