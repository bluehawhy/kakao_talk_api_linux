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

from PIL import ImageChops, ImageDraw

from app.uia import accessibility_navigation as nav, keyboard_focus, tab_timeline
from app.desktop.desktop_control import DesktopCommandError, DesktopError, _run, desktop_transaction
from app.handler.hybrid_room import _image, _rect, _reject, _norm, result_rows, title_rect
from app.handler.internal_draft import temporary_clipboard
from app.handler.named_chat import NamedChatError
from app.handler.room_title import emoji_review_query, emoji_review_title_matches
from app.desktop.pointer_neutral import park_from_rail
from app.handler.auto_self_room import _pointer_path, confirm_pointer
from app.history.wine_list_previews import _ocr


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
    query_caret: tuple[int, ...] | None = None
    query_masked: bytes | None = None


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
    rendered_query_required: bool = False


def _digest(value):
    return hashlib.sha256(value).digest()


def _pixels(image):
    return _digest(image.width.to_bytes(4,"big")+image.height.to_bytes(4,"big")+image.tobytes())


def _png(image):
    stream=BytesIO()
    image.save(stream,format="PNG")
    return base64.b64encode(stream.getvalue()).decode("ascii")


def _query_caret_digest(data,edit,query):
    # Bind a caret exception only to the exact measured native Edit/caret
    # rectangle. Never mask a guessed cursor, a glyph-width band or a changed
    # position. Original unmasked hash is always retained separately.
    caret=data.get("_native_search_caret")
    if (not caret or len(caret)!=5 or caret[0]!=edit[0] or
            not 1<=caret[3]<=3 or not 6<=caret[4]<=32):
        return None,None
    _,x,y,w,h=caret
    x-=edit[1];y-=edit[2]
    if not (0<=x<x+w<=query.width and 0<=y<y+h<=query.height):
        return None,None
    masked=query.copy()
    ImageDraw.Draw(masked).rectangle((x,y,x+w-1,y+h-1),fill=(0,0,0))
    return (x,y,w,h),_pixels(masked)


def _same_query(before,after):
    return (before.query_image==after.query_image or
            before.query_caret is not None and before.query_caret==after.query_caret and
            before.query_masked is not None and before.query_masked==after.query_masked)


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
    caret,masked=_query_caret_digest(data,edit,query)
    evidence=Evidence(tuple(data["bounds"]),tuple(edit[1:6]),_pixels(query),_pixels(heading),
                      tuple(tuple(r) for r in rows),tuple(_pixels(img) for img in result),caret,masked)
    return evidence,query,result,rows


def _same_evidence(before,after):
    # UIA field focus/readback flags can change with caret blink, but its
    # bounds and the exact clipped pixels of every visible title must agree.
    # An accessibility exact-name flag on a candidate must not change.
    def identity(rows):
        return tuple((row[1:6],bool(row[10]&65536)) for row in rows)
    return (before.bounds==after.bounds and before.edit==after.edit and
            _same_query(before,after) and before.heading_image==after.heading_image and
            identity(before.rows)==identity(after.rows) and
            before.image_digests==after.image_digests)


def _confirm_chats(data):
    """Use the normal search's public crop when the quicker timeline misses.

    No crop controls a click or authorizes a value. A positively observed
    Friends heading is a contradiction, not a reason to try another reader.
    """
    baseline=tab_timeline.rendered_baseline(_image(data))
    if baseline=="chats":
        return "timeline_heading"
    if baseline=="friends":
        return None
    return "public_heading_crop" if nav.visually_chat(data,structural=True) else None


def _visible_query_exact(data,edit,expected):
    """Read only the complete owned Edit; never derive a coordinate from OCR."""
    image=_image(data)
    rect=_rect(edit)
    for language in ("kor+eng","kor"):
        rows=[line for line in _ocr(image,rect,psm=7,language=language,seconds=1.1) if line]
        if len(rows)==1 and all(word.confidence>=60 for word in rows[0]):
            text=" ".join(word.text for word in sorted(rows[0],key=lambda word:word.x))
            if _norm(text)==_norm(expected):
                return True
    return False


def _equal_edit(before,before_row,before_pixels,after,after_row):
    after_pixels=nav._edit_crop(after,after_row)
    if before_pixels.size!=after_pixels.size:
        return False
    diff=ImageChops.difference(before_pixels,after_pixels)
    for data,row in ((before,before_row),(after,after_row)):
        caret=data.get("_native_search_caret")
        if caret is not None and caret[0]==row[0]:
            _,x,y,w,h=caret
            ImageDraw.Draw(diff).rectangle((x-row[1],y-row[2],x-row[1]+w-1,y-row[2]+h-1),fill=(0,0,0))
    return diff.getbbox() is None


class OpenReview:
    def __init__(self,current):
        self.current=current
        self.hybrid=current.hybrid
        self.lock=Lock()
        self.pending={}
        self.search_attempts={}

    @staticmethod
    def _existing_edit(data,name,*,rendered_required=False):
        edits=nav._search_edits(data)
        if len(edits)!=1 or not 12<=edits[0][4]<=48:
            _reject("open_review_query_unverified")
        edit=edits[0]
        if edit[10]&512 or (edit[10]&1024 and not edit[10]&16384):
            # A positive native empty/mismatch isn't OCR unavailable.
            _reject("open_review_existing_query_conflict")
        if edit[10]&16384:
            return edit,"native_exact"
        caret=nav._keyboard_search_edit(data)
        if caret is not None and caret[1:6]!=edit[1:6]:
            _reject("open_review_query_unverified")
        if caret is not None and not rendered_required:
            return edit,"caret_bound"
        # A click can repaint an earlier paste but momentarily remove the
        # caret. This is strictly a read path; the unique owned Edit and two
        # identical result snapshots still bind any resulting review.
        if _visible_query_exact(data,edit,name):
            return edit,"cropped_exact"
        _reject("open_review_query_unverified")

    def _existing(self,name,authorize):
        """Observe the open filter; never click, resize, copy or retype it."""
        h=self.hybrid
        shell=None
        last=None
        rendered_required=False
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
                if _confirm_chats(data) is None:
                    _reject("open_review_query_unverified")
                data["_verified_visual_chat"]=True
            _,source=self._existing_edit(data,name,rendered_required=rendered_required)
            rendered_required|=source=="cropped_exact"
            frame=_snapshot_evidence(data)
            if last is not None and _same_evidence(last[0],frame[0]):
                return shell,data,source,rendered_required,frame
            if last is not None and (
                    last[0].bounds!=frame[0].bounds or last[0].edit!=frame[0].edit or
                    last[0].heading_image!=frame[0].heading_image or
                    last[0].image_digests!=frame[0].image_digests):
                _reject("open_review_frame_changed")
            last=frame
            time.sleep(.18)
        _reject("open_review_frame_changed")

    def retry_input(self,session,name,request,authorize):
        """Explicitly refocus only the active Chats search Edit; no open/send."""
        if not isinstance(name,str) or not name or name.strip()!=name or len(name)>120 or not name.isprintable():
            _reject("invalid_chat_request")
        h=self.hybrid
        steps=[]
        started=time.monotonic()
        deadline=started+21

        def record(step):
            steps.append(step)

        def time_guard():
            authorize()
            if time.monotonic()>=deadline:
                _reject("focused_search_time_budget")

        def field(expected=None, before=None):
            time_guard()
            data=nav.inspect(authorize,h.desktop,target_name=name,native_context=True,native_timeout=3)
            shell=data.get("_native_shell")
            if shell is None or expected is not None and shell!=expected:
                _reject("focused_search_target_changed")
            h._guard_shell(shell,data)
            record("observed_same_shell")
            heading=_confirm_chats(data)
            if heading is None:
                record("public_heading_unverified")
                _reject("focused_search_field_unverified")
            record(heading)
            data["_verified_visual_chat"]=True
            available=nav._search_edits(data)
            caret=nav._keyboard_search_edit(data)
            if len(available)!=1:
                record("search_edit_missing" if not available else "search_edit_ambiguous")
                _reject("focused_search_field_unverified")
            if (caret is None or caret[1:6]!=available[0][1:6] or
                    not 58<=caret[2]<=125 or not 12<=caret[4]<=48):
                record("search_caret_unverified")
                _reject("focused_search_field_unverified")
            record("search_edit_and_caret_verified")
            if before is not None and (before[0]!=tuple(data["bounds"]) or before[1]!=tuple(caret[1:6])):
                _reject("focused_search_target_changed")
            return shell,data,caret

        def anchor(shell,data,edit,prior=None):
            time_guard()
            h._guard_shell(shell,data)
            ox,oy,_,_=data["bounds"]
            l,t,r,b=_rect(edit)
            coords=",".join(map(str,(ox+l,oy+t,ox+r,oy+b)))
            native=keyboard_focus.native_sample(coords,require_verified_edit=True,expected_xid=shell.id)
            raw=keyboard_focus.raw_x11_focus(shell.id)
            current=(native["root"],native["pid"],native["focus"],raw)
            h._guard_shell(shell,data)
            if (not native["search_focus"] or not native["modifiers_idle"] or
                    prior is not None and current!=prior):
                _reject("focused_search_target_changed")
            return current

        def press_once(shell,key,wanted,data,step):
            time_guard()
            h._guard_shell(shell,data)
            if keyboard_focus.raw_x11_focus(shell.id)!=wanted[3]:
                _reject("focused_search_target_changed")
            h._guard_shell(shell,data)
            record(step)
            _run("xdotool","key","--clearmodifiers",key,timeout=1.5)

        with desktop_transaction(timeout=4):
            time_guard()
            viewer=_digest(session.encode())
            with self.lock:
                for key,expiry in list(self.search_attempts.items()):
                    if expiry<=started:
                        del self.search_attempts[key]
                key=(viewer,request)
                if key in self.search_attempts or len(self.search_attempts)>=64:
                    _reject("focused_search_duplicate_request")
                self.search_attempts[key]=started+300
                # No earlier result ticket can survive a new input attempt.
                for token,item in list(self.pending.items()):
                    if hmac.compare_digest(item.viewer,viewer):
                        del self.pending[token]
            try:
                shell,first,row=field()
                record("owned_edit")
                if row[10]&16384:
                    record("already_exact")
                    return {"state":"search_input_verified","paste_attempted":False,"paint_changed":False}
                target=(tuple(first["bounds"]),tuple(row[1:6]))
                before=anchor(shell,first,row)
                record("before_click_owner_verified")
                def before_focus_click():
                    time_guard()
                    record("focus_click_attempted")
                h._click_main(shell,first,row,authorize,on_dispatch=before_focus_click)
                time.sleep(.23)
                _,prepared,current=field(shell,target)
                focused=anchor(shell,prepared,current)
                if focused[:2]!=before[:2]:
                    _reject("focused_search_target_changed")
                record("after_click_owner_verified")
                before_pixels=nav._edit_crop(prepared,current)
                with temporary_clipboard(name.encode("utf-8")) as verify_payload:
                    # No unrelated click or more than one selection/paste. The
                    # raw X11 focus and explicit native Edit are fresh at each step.
                    anchor(shell,prepared,current,focused)
                    verify_payload()
                    press_once(shell,"ctrl+a",focused,prepared,"select_attempted")
                    time.sleep(.08)
                    anchor(shell,prepared,current,focused)
                    verify_payload()
                    press_once(shell,"ctrl+v",focused,prepared,"paste_attempted")
                    time.sleep(.80)
                _,after,read_row=field(shell,target)
                record("after_paste_field_verified")
                verified=h._native_read_search_value(shell,after,read_row,name,authorize)
                if verified not in {"uia_value","msaa_value","win32_value","mismatch","blocked","unavailable"}:
                    _reject("focused_search_observation_unavailable")
                record("value_"+verified)
                paint_changed=not _equal_edit(prepared,current,before_pixels,after,read_row)
                exact=bool(read_row[10]&16384) or verified in {"uia_value","msaa_value","win32_value"}
                contradiction=verified in {"mismatch","blocked"} or (read_row[10]&1536 and not read_row[10]&16384)
                state=("search_input_verified" if exact and not contradiction else
                       "search_input_pixels_changed" if paint_changed and not contradiction else
                       "search_input_unconfirmed")
                record(state)
                return {"state":state,"paste_attempted":True,"paint_changed":paint_changed}
            except DesktopCommandError as exc:
                record("command_"+exc.kind)
                _reject("focused_search_outcome_unconfirmed" if "paste_attempted" in steps
                        else "focused_search_observation_unavailable")
            except (NamedChatError,DesktopError,OSError,ValueError):
                if "paste_attempted" in steps:
                    _reject("focused_search_outcome_unconfirmed")
                raise
            finally:
                print("KAKAO_FOCUSED_SEARCH","steps="+",".join(steps),
                      "elapsed_ms",round((time.monotonic()-started)*1000),flush=True)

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
            rendered_required=False
            if existing_only:
                shell,data,source,rendered_required,frame=self._existing(query_name,authorize)
                query_verified=source in {"native_exact","cropped_exact"}
                evidence,query,images,rows=frame
            else:
                source="normal_search"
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
                self.pending[token]=Ticket(viewer,name,query_name,ignore_emoji,now+_TTL,shell,evidence,
                                           existing_only,rendered_required)
            print("KAKAO_OPEN_REVIEW prepared candidates",len(rows),"query_exact",query_verified,
                  "existing_only",existing_only,"query_source",source,flush=True)
            return {"state":"review_required","ticket":token,"expires_in":_TTL,
                    "query_png":_png(query),"query_exact":query_verified,"candidates":candidates,
                    **({"existing_only":True,"query_source":source} if existing_only else {}),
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
                    self._existing_edit(data,item.query_name,rendered_required=item.rendered_query_required)
                else:
                    data=h._observe(authorize,item.query_name)
                h._guard_shell(item.shell,data)
                after,_,_,rows=_snapshot_evidence(data,authorized_recheck=True)
                if _same_evidence(item.evidence,after):
                    if item.evidence.query_image!=after.query_image:
                        print("KAKAO_OPEN_REVIEW measured_caret_only",flush=True)
                    break
                print("KAKAO_OPEN_REVIEW frame_recheck",attempt+1,
                      "bounds_same",item.evidence.bounds==after.bounds,
                      "edit_same",item.evidence.edit==after.edit,
                      "query_same",_same_query(item.evidence,after),
                      "header_same",item.evidence.heading_image==after.heading_image,
                      "titles_same",item.evidence.image_digests==after.image_digests,flush=True)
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
                from app.uia.ownership_probe import inspect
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
            if not direct_only:
                # The reviewed target is a title, not the old mouse position.
                # Park an earlier rail hover if present, then reprove every
                # immutable crop/row already authorized by the one-use ticket.
                # Only this explicit Open may move the pointer; existing-only
                # result discovery remains read-only.
                selected=rows[index]
                x,y,_,_=data["bounds"]
                point=(x+selected[1]+min(selected[3]//4,81),
                       y+selected[2]+min(selected[4]//3,22))
                def same_main():
                    authorize()
                    h._guard_shell(item.shell,data)
                def idle_pointer():
                    return _pointer_path(require_idle=True)
                parked=park_from_rail(data,item.shell.id,point,guard=same_main,observe=idle_pointer,
                                      move=_run,capture=h.desktop.screenshot_png)
                if parked is not None:
                    if item.existing_only:
                        data=nav.inspect(authorize,h.desktop,target_name=item.query_name,
                                         native_context=True,native_timeout=4)
                        self._existing_edit(data,item.query_name,rendered_required=item.rendered_query_required)
                    else:
                        data=h._observe(authorize,item.query_name)
                    same_main()
                    after,_,_,rows=_snapshot_evidence(data,authorized_recheck=True)
                    if (not _same_evidence(item.evidence,after) or
                            confirm_pointer(parked,item.shell.id,observe=idle_pointer) is not None):
                        _reject("open_review_frame_changed")
                    print("KAKAO_OPEN_REVIEW neutral_rechecked",len(rows),flush=True)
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
