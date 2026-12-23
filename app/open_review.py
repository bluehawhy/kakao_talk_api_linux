"""Authenticated Open-only review; never draft, send, read or save messages."""
from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import hmac
import os
from io import BytesIO
import secrets
from threading import Lock
import time

from app import accessibility_navigation as nav, tab_timeline
from app.desktop_control import DesktopCommandError, desktop_transaction
from app.hybrid_room import _image, _rect, _reject, result_rows, title_rect
from app.room_title import emoji_review_query, emoji_review_title_matches


_TTL = 120
_LIMIT = 6


@dataclass(frozen=True)
class Evidence:
    bounds: tuple[int, ...]
    edit: tuple[int, ...]
    query_image: bytes
    heading_image: bytes
    rows: tuple[tuple[int, ...], ...]
    image_digests: tuple[bytes, ...]


@dataclass(frozen=True)
class Ticket:
    viewer: bytes
    name: str
    query_name: str
    ignore_emoji: bool
    expires: float
    shell: object
    evidence: Evidence
    existing_only: bool = False


def _digest(value):
    return hashlib.sha256(value).digest()


def _pixels(image):
    return _digest(image.width.to_bytes(4,"big")+image.height.to_bytes(4,"big")+image.tobytes())


def _png(image):
    stream=BytesIO()
    image.save(stream,format="PNG")
    return base64.b64encode(stream.getvalue()).decode("ascii")


def _snapshot_evidence(data,*,authorized_recheck=False):
    rows=result_rows(data)
    if len(rows)>_LIMIT or sum(bool(row[10]&65536) for row in rows)>1:
        _reject("room_ambiguous")
    # Don't offer an apparently unique visible subset of a scrolling list.
    # The full final candidate must leave room for another row below it.
    if max(r[2]+r[4] for r in rows)+max(row[4] for row in rows)>data["bounds"][3]:
        _reject("open_review_results_incomplete")
    if not nav._header(data) and not authorized_recheck:
        _reject("open_review_query_unverified")
    owned_edits=nav._search_edits(data)
    edit=owned_edits[0] if len(owned_edits)==1 else nav._keyboard_search_edit(data)
    if edit is None:
        _reject("open_review_query_unverified")
    screenshot=_image(data)
    # The preparatory path already verified the public Chats title. Verify
    # those same pixels again so a temporary missing Wine heading node cannot
    # force another OCR pass or switch to a different tab.
    _,_,rail,_,_=nav._layout(data)
    left=int(rail)
    heading=screenshot.crop((left,20,min(left+110,screenshot.width),min(74,screenshot.height)))
    result=[]
    for row in rows:
        x,y,w,h=row[1:5]
        _,_,right,_=title_rect(row)
        # Show the avatar and complete rendered title, including emoji/count,
        # but stop above the second line (message preview).
        top=y+max(3,int(h*.12))
        bottom=y+int(h*.57)
        if not (0<=x<right<=screenshot.width and 0<=top<bottom<=screenshot.height):
            _reject("open_review_frame_changed")
        result.append(screenshot.crop((x,top,right,bottom)))
    query=screenshot.crop(_rect(edit))
    evidence=Evidence(tuple(data["bounds"]),tuple(edit[1:6]),_pixels(query),_pixels(heading),
                      tuple(tuple(r) for r in rows),tuple(_pixels(img) for img in result))
    return evidence,query,result,rows


def _same_evidence(before,after):
    # UIA field focus/readback flags can change with caret blink, but its
    # bounds and the exact clipped pixels of every visible title must agree.
    # An accessibility exact-name flag on a candidate must not change.
    def identity(rows):
        return tuple((row[1:6],bool(row[10]&65536)) for row in rows)
    return (before.bounds==after.bounds and before.edit==after.edit and
            before.query_image==after.query_image and before.heading_image==after.heading_image and
            identity(before.rows)==identity(after.rows) and
            before.image_digests==after.image_digests)


class OpenReview:
    def __init__(self,current):
        self.current=current
        self.hybrid=current.hybrid
        self.lock=Lock()
        self.pending={}

    @staticmethod
    def _existing_edit(data):
        edits=nav._search_edits(data)
        if len(edits)!=1 or not 12<=edits[0][4]<=48:
            _reject("open_review_query_unverified")
        edit=edits[0]
        if edit[10]&512 or (edit[10]&1024 and not edit[10]&16384):
            # A positive native empty/mismatch isn't OCR unavailable.
            _reject("open_review_existing_query_conflict")
        if not edit[10]&16384:
            caret=nav._keyboard_search_edit(data)
            if caret is None or caret[1:6]!=edit[1:6]:
                _reject("open_review_query_unverified")
        return edit

    def _existing(self,name,authorize):
        """Observe the open filter; never click, resize, copy or retype it."""
        h=self.hybrid
        shell=None
        last=None
        for _ in range(3):
            try:
                data=nav.inspect(authorize,h.desktop,target_name=name,native_context=True,native_timeout=4)
            except DesktopCommandError:
                _reject("open_review_existing_observation_unavailable")
            current=data.get("_native_shell")
            if current is None or (shell is not None and shell!=current):
                _reject("open_review_frame_changed")
            shell=current
            h._guard_shell(shell,data)
            if not nav._header(data):
                # Only the fixed, public Chats heading corroborates which
                # view this is. OCR never supplies result coordinates.
                if tab_timeline.rendered_baseline(_image(data))!="chats":
                    _reject("open_review_query_unverified")
                data["_verified_visual_chat"]=True
            edit=self._existing_edit(data)
            frame=_snapshot_evidence(data)
            if last is not None and _same_evidence(last[0],frame[0]):
                return shell,data,bool(edit[10]&16384),frame
            if last is not None and (
                    last[0].bounds!=frame[0].bounds or last[0].edit!=frame[0].edit or
                    last[0].heading_image!=frame[0].heading_image or
                    last[0].image_digests!=frame[0].image_digests):
                _reject("open_review_frame_changed")
            last=frame
            time.sleep(.18)
        _reject("open_review_frame_changed")

    def start(self,session,name,authorize,*,ignore_emoji=False,existing_only=False):
        if existing_only and ignore_emoji:
            _reject("invalid_chat_request")
        if ignore_emoji:
            query_name=emoji_review_query(name)
            if query_name is None:
                _reject("invalid_chat_request")
        else:
            if not isinstance(name,str) or not name or name.strip()!=name or len(name)>120 or not name.isprintable():
                _reject("invalid_chat_request")
            query_name=name
        with desktop_transaction(timeout=5):
            authorize()
            h=self.hybrid
            if existing_only:
                shell,data,query_verified,frame=self._existing(query_name,authorize)
                evidence,query,images,rows=frame
            else:
                shell,data,query_verified=h.prepare_search(
                    query_name,authorize=authorize,require_exact_query=True,recover_query_paint=True)
                h._guard_shell(shell,data)
                evidence,query,images,rows=_snapshot_evidence(data)
            if ignore_emoji and len(rows)!=1:
                _reject("open_review_emoji_ambiguous")
            authorize()
            h._guard_shell(shell,data)
            candidates=[{"index":i,"title_png":_png(image),"uia_exact":bool(rows[i][10]&65536)}
                        for i,image in enumerate(images)]
            viewer=_digest(session.encode())
            token=secrets.token_urlsafe(24)
            now=time.monotonic()
            with self.lock:
                # A newer review for this viewer invalidates the former one.
                for key,value in list(self.pending.items()):
                    if value.expires<=now or secrets.compare_digest(value.viewer,viewer):
                        del self.pending[key]
                while len(self.pending)>=6:
                    del self.pending[next(iter(self.pending))]
                self.pending[token]=Ticket(viewer,name,query_name,ignore_emoji,now+_TTL,shell,evidence,existing_only)
            print("KAKAO_OPEN_REVIEW prepared candidates",len(rows),"query_exact",query_verified,
                  "existing_only",existing_only,flush=True)
            return {"state":"review_required","ticket":token,"expires_in":_TTL,
                    "query_png":_png(query),"query_exact":query_verified,"candidates":candidates,
                    **({"existing_only":True} if existing_only else {}),
                    **({"direct_uia_available":True} if not ignore_emoji and len(rows)==1 and
                       name==os.environ.get("KAKAO_WEB_AUTO_SELF_CHAT_NAME") else {}),
                    **({"ignore_emoji":True,"query_name":query_name} if ignore_emoji else {})}

    def _take(self,session,token,name,index,confirmed,query_confirmed,ignore_emoji):
        viewer=_digest(session.encode())
        with self.lock:
            item=self.pending.get(token)
            if item is None or item.expires<=time.monotonic() or not hmac.compare_digest(item.viewer,viewer):
                _reject("open_review_expired")
            # Consume even if this same viewer supplies stale or mismatched
            # input; a failed confirmation never enables a second click.
            del self.pending[token]
        if (name!=item.name or ignore_emoji is not item.ignore_emoji or type(index) is not int or not 0<=index<len(item.evidence.rows) or
                confirmed is not True or query_confirmed is not True):
            _reject("open_review_confirmation_required")
        exact=[i for i,row in enumerate(item.evidence.rows) if row[10]&65536]
        if exact and exact!=[index]:
            _reject("open_review_confirmation_required")
        return item

    def open(self,session,token,name,index,confirmed,query_confirmed,authorize,*,ignore_emoji=False,direct_only=False,diagnose_only=False):
        with desktop_transaction(timeout=5):
            authorize()
            item=self._take(session,token,name,index,confirmed,query_confirmed,ignore_emoji)
            if (direct_only and diagnose_only) or ((direct_only or diagnose_only) and (item.ignore_emoji or len(item.evidence.rows)!=1 or
                    name!=os.environ.get("KAKAO_WEB_AUTO_SELF_CHAT_NAME"))):
                _reject("direct_uia_row_unverified")
            h=self.hybrid
            for attempt in range(3):
                if item.existing_only:
                    try:
                        data=nav.inspect(authorize,h.desktop,target_name=item.query_name,
                                         native_context=True,native_timeout=4)
                    except DesktopCommandError:
                        _reject("open_review_existing_observation_unavailable")
                    self._existing_edit(data)
                else:
                    data=h._observe(authorize,item.query_name)
                h._guard_shell(item.shell,data)
                after,_,_,rows=_snapshot_evidence(data,authorized_recheck=True)
                if _same_evidence(item.evidence,after):
                    break
                # A blinking input caret can alter only the search field
                # pixels. Reobserve twice; never ignore a changed string.
                if (item.evidence.image_digests!=after.image_digests or
                        item.evidence.heading_image!=after.heading_image or item.evidence.bounds!=after.bounds or item.evidence.edit!=after.edit or attempt==2):
                    _reject("open_review_frame_changed")
                time.sleep(.22)
            authorize()
            h._guard_shell(item.shell,data)
            if diagnose_only:
                if len(rows)!=1:
                    _reject("direct_uia_row_unverified")
                from app.ownership_probe import inspect
                row=rows[index]
                x,y,w,height=row[1:5]
                ox,oy,_,_=data["bounds"]
                point=(ox+x+min(w//4,81),oy+y+min(height//3,22))
                spec=f"{ox+x},{oy+y},{w},{height},{row[5]}"
                def guard():
                    authorize()
                    h._guard_shell(item.shell,data)
                evidence=inspect(item.shell.id,point,spec,guard)
                return {"state":"ownership_diagnosed",
                        "x11_owned":evidence["x11"]["target_in_path"],
                        "win32_owned":bool(evidence["win32"]["title_hit_owned"]),
                        "uia_owned":bool(evidence["win32"]["uia_owned"])}
            if item.ignore_emoji:
                if len(rows)!=1:
                    _reject("open_review_emoji_ambiguous")
                focus=h.select_open_for_emoji_review(item.shell,data,rows[index],item.name,authorize=authorize)
                if not emoji_review_title_matches(item.name,focus.title):
                    _reject("open_review_title_unverified")
                print("KAKAO_OPEN_REVIEW exact_native_name_text_verified",flush=True)
                return {**self.current._finish_open(focus,authorize),"ignore_emoji":True}
            if direct_only and len(rows)!=1:
                _reject("direct_uia_row_unverified")
            focus=h.select_open(item.shell,data,rows[index],item.name,authorize=authorize,
                                **({"direct_only":True} if direct_only else {}))
            if focus.title!=item.name:
                _reject("open_review_title_unverified")
            print("KAKAO_OPEN_REVIEW exact_native_title_verified",flush=True)
            return self.current._finish_open(focus,authorize)
