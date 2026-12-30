"""An explicit, volatile read of the already open KakaoTalk text bubbles."""
from __future__ import annotations

import base64
import hashlib
import re
from collections import Counter, OrderedDict
from dataclasses import dataclass
from io import BytesIO
import json
import math
import time
from urllib.parse import urlsplit

from PIL import Image, ImageChops, ImageOps

from app.ocr import chat_ocr, screen_ocr
from app.desktop import window_maximize
from app.handler.auto_self_room import _geometry
from app.handler.closed_room_target import Shell
from app.desktop.desktop_control import DesktopCommandError, DesktopError, _run, desktop_transaction
from app.handler.internal_draft import current_focus
from app.handler.named_chat import NamedChatError
from app.uia import accessibility_overlay
from app.desktop.window_render import chat_surface_edge, room_surface_state


MAX_ROWS = 24
MAX_TEXT = 2048
MAX_NATIVE_BYTES = 72_000
MAX_SECONDS = 18


class BubbleReadError(DesktopError):
    """A fixed rejection reason; do not log names, images or message text."""


def _text_valid(s):
    return (isinstance(s, str) and 0 < len(s) <= MAX_TEXT and bool(s.strip())
            and all(c in "\r\n\t" or (ord(c) >= 32 and not 127 <= ord(c) <= 159
                                       and not 0xd800 <= ord(c) <= 0xdfff) for c in s))


def parse_native(raw, n):
    """Strict native schema. A contradictory provider result is not absence."""
    if len(raw) > MAX_NATIVE_BYTES:
        raise BubbleReadError("visible_bubbles_native_invalid")
    try:
        data = json.loads(raw)
        rows, conflicts = data["rows"], data["ambiguous"]
        if (set(data) != {"rows", "ambiguous"} or type(rows) is not list or type(conflicts) is not list
                or len(rows) + len(conflicts) > n
                or any(type(i) is not int or not 0 <= i < n for i in conflicts)
                or len(set(conflicts)) != len(conflicts)):
            raise ValueError
        answers = {}
        for row in rows:
            if type(row) is not list or len(row) != 3:
                raise ValueError
            i, source, text = row
            if (type(i) is not int or not 0 <= i < n or i in answers or i in conflicts
                    or source not in ("uia", "msaa") or not _text_valid(text)):
                raise ValueError
            answers[i] = (source, text)
        return answers, set(conflicts)
    except (KeyError, TypeError, ValueError, UnicodeError):
        raise BubbleReadError("visible_bubbles_native_invalid") from None


def _native_text(name, bounds, origin, boxes, deadline, *, expected_xid=None, history_only=False):
    """Only send rectangles proved inside the visible conversation crop."""
    remaining = deadline - time.monotonic()
    if not boxes or remaining < 2.5:
        return {}, set(), "unavailable"
    ox, oy = origin
    rects = [bounds] + [(ox+l, oy+t, ox+r, oy+b) for l,t,r,b in (box.rect for box in boxes)]
    spec = ";".join(",".join(str(value) for value in rect) for rect in rects)
    try:
        mode = "read_visible_bubbles_readonly" if history_only else "read_visible_bubbles"
        raw = _run("wine", "/opt/kakao/kakao-accessibility.exe", mode, name, spec,
                   timeout=min(3.0, remaining-1.5),expected_xid=expected_xid)
    except DesktopCommandError as e:
        # A concrete Wine owner/geometry rejection is not 'no provider'.
        if e.returncode in (32, 39):
            raise BubbleReadError("visible_bubbles_window_changed") from None
        return {}, set(), "timeout" if e.kind == "timeout" else "unavailable"
    answers, conflicts = parse_native(raw, len(boxes))
    return answers, conflicts, "matched" if answers else ("conflict" if conflicts else "no_scoped_text")


# Leave the existing language thresholds intact; the two recovery profiles
# must each also pass them on individual (unmerged) words.
_MIN_WORD, _MIN_MEAN = 58, 72
_HANGUL = re.compile(r"[가-힣ㄱ-ㅎㅏ-ㅣ]+")


@dataclass(frozen=True)
class _Profile:
    text: str | None
    status: str
    score: float | None = None
    layout_refined: bool = False
    korean_evidence: bool = False


def _tight_hangul_seam(left, right, gray):
    """Only remove a TSV delimiter when original ink confirms a tight seam."""
    if not (_HANGUL.fullmatch(left.text) and _HANGUL.fullmatch(right.text)):
        return False
    l, r = left.x+left.width, right.x
    top, bottom = max(left.y,right.y), min(left.y+left.height,right.y+right.height)
    # On a small UI font a legitimate space may measure only two pixels.
    # A conservative single source-pixel gap avoids treating it as a seam.
    close = 1
    if not (0 < left.x < l <= gray.width and 0 < r < r+right.width <= gray.width
            and 0 <= top < bottom <= gray.height and bottom-top >= min(left.height,right.height)*.65
            and -1 <= r-l <= close):
        return False
    # Windowed pixel votes, still at original resolution: a Tesseract box
    # that overlaps another word or extends into blank padding is not proof.
    pad = min(3,close+1)
    width = min(gray.width,r+pad)-max(0,l-pad)
    if width <= 0:
        return False
    x0 = max(0,l-pad)
    pixels = gray.crop((x0,top,x0+width,bottom)).tobytes()
    ink = {x0+x for x in range(width)
           if sum(pixels[y*width+x] < 135 for y in range(bottom-top)) >= max(1,(bottom-top)//7)}
    left_ink = [x for x in ink if l-pad <= x < l and x < r]
    right_ink = [x for x in ink if r <= x < r+pad and x >= l]
    return bool(left_ink and right_ink and min(right_ink)-max(left_ink)-1 <= close)


def _render_rows(rows, layout=None):
    rendered = []
    for row in rows:
        parts = [row[0].text]
        for left, right in zip(row,row[1:]):
            parts.append("" if layout is not None and _tight_hangul_seam(left,right,layout) else " ")
            parts.append(right.text)
        rendered.append("".join(parts))
    return "\n".join(rendered)


def _profile(body, *, language, psm, scale, deadline, min_word, min_mean, layout=None, strict=False):
    """Read one proven bubble, never returning a low-confidence candidate."""
    if time.monotonic() >= deadline-.15:
        return _Profile(None,"time_budget")
    try:
        raw_rows = chat_ocr._read(body,language=language,psm=psm,origin=(0,0),scale=(scale,scale),border=16,
                                  deadline=min(deadline,time.monotonic()+1.2),join_hangul=False)
    except (DesktopError,OSError,ValueError):
        return _Profile(None,"ocr_unavailable")
    raw_words=[word for row in raw_rows or [] for word in row]
    if not raw_words:
        return _Profile(None,"ocr_no_text")
    reliable = [word for word in raw_words if math.isfinite(word.confidence) and word.confidence >= min_word]
    korean = sum("가" <= char <= "힣" for word in reliable for char in word.text) >= 3
    # Keep the established baseline scoring/grouping. New refinements need
    # confidence in every unmerged TSV word, so an average cannot hide a weak one.
    words = [word for row in raw_rows for word in screen_ocr._join_hangul_fragments(row)]
    raw_score = sum(word.confidence for word in raw_words)/len(raw_words)
    raw_pass = len(reliable)==len(raw_words) and raw_score>=min_mean
    if ((strict and not raw_pass)
            or any(not math.isfinite(word.confidence) or word.confidence < min_word for word in words)):
        return _Profile(None,"ocr_low_confidence",korean_evidence=korean)
    score=sum(word.confidence for word in words)/len(words)
    ordered = chat_ocr._reading_order(words)
    baseline = _render_rows(ordered)
    if score < min_mean or not _text_valid(baseline) or not any(c.isalnum() for c in baseline):
        return _Profile(None,"ocr_low_confidence",korean_evidence=korean)
    text = _render_rows(ordered,layout) if layout is not None and raw_pass else baseline
    return _Profile(text,"read",round(min(score,raw_score) if strict else score,1),text!=baseline,korean)


def _bilingual_retry(raw, *, layout, deadline):
    """Recover only after two qualifying variants independently agree."""
    if raw.width*raw.height*16>1_600_000 or time.monotonic()>=deadline-.65:
        return None
    gray=ImageOps.autocontrast(raw,cutoff=0)
    single_line=raw.height<=32

    def attempt(raster, scale, resampling, psm):
        if time.monotonic()>=deadline-.25:
            return None
        reading=_profile(raster.resize((raw.width*scale,raw.height*scale),resampling),
                         language="kor+eng",psm=psm,scale=scale,deadline=deadline,
                         min_word=_MIN_WORD,min_mean=_MIN_MEAN,layout=layout,strict=True)
        return reading if reading.text is not None and reading.korean_evidence else None

    first=attempt(gray,4,Image.Resampling.BICUBIC,6)
    second=attempt(gray,2,Image.Resampling.LANCZOS,7 if single_line else 6)
    if first is None and second is None:
        return None
    if first is None or second is None:
        # A contrasting raster is only useful to corroborate a qualifying
        # reading. Never arbitrate between two contradictory valid results.
        sharp=gray.point(lambda pixel: 0 if pixel<169 else 255)
        first,second=first or second,attempt(sharp,3,Image.Resampling.LANCZOS,6)
        if second is None:
            return None
    if first.text!=second.text:
        return None,"ocr_bilingual_disagreement",None,None
    return first.text,"read",min(first.score,second.score),"bilingual_recovered"


def _ocr_text(crop, *, deadline):
    """Read an in-memory crop only; separate layout proof from character recovery."""
    if time.monotonic() >= deadline-.15:
        return None,"time_budget",None,None
    if min(crop.size) <= 6:
        return None,"unsupported",None,None
    raw=crop.crop((3,3,crop.width-3,crop.height-3)).convert("L")
    scale=3 if raw.width*raw.height < 100_000 else 2
    layout=ImageOps.autocontrast(raw,cutoff=1)
    body=layout.resize((raw.width*scale,raw.height*scale),Image.Resampling.LANCZOS)
    base=_profile(body,language="kor+eng",psm=7 if crop.height<=33 else 6,scale=scale,
                  deadline=deadline,min_word=_MIN_WORD,min_mean=_MIN_MEAN,layout=layout)
    if base.text is not None:
        return base.text,base.status,base.score,"bilingual_geometry" if base.layout_refined else "bilingual"
    if base.status=="ocr_low_confidence" and base.korean_evidence:
        recovery=_bilingual_retry(raw,layout=layout,deadline=deadline)
        if recovery is not None:
            return recovery
    if crop.height>45 or time.monotonic()>=deadline-.65:
        return None,base.status,None,None
    a=_profile(body,language="eng",psm=7,scale=scale,deadline=deadline,min_word=72,min_mean=80)
    if not a.text or not re.fullmatch(r"[\x20-\x7e]+",a.text) or len(re.findall(r"[A-Za-z]",a.text))<2:
        return None,base.status,None,None
    # Distinct English preprocessing and segmentation keep the existing
    # read-only short-Latin fallback separate from the bilingual retry.
    contrast=ImageOps.autocontrast(raw,cutoff=2)
    contrast=contrast.point(lambda c: 0 if c<146 else 255).resize(body.size,Image.Resampling.NEAREST)
    b=_profile(contrast,language="eng",psm=6,scale=scale,deadline=deadline,min_word=72,min_mean=80)
    if a.text!=b.text:
        return None,"ocr_english_disagreement",None,None
    return a.text,"read",min(a.score,b.score),"english_confirmed"


def _surface_without_boxes(page):
    """Observe palette, not content; 'flat blue' never proves an empty room."""
    sample=list(page.resize((48,32),Image.Resampling.NEAREST).convert("RGB").getdata())
    r,g,b=Counter(sample).most_common(1)[0][0]
    if 130<=r<=215 and r+7<=g<=240 and g+5<=b<=255:
        uniform=sum(abs(rr-r)<=2 and abs(gg-g)<=2 and abs(bb-b)<=2 for rr,gg,bb in sample)
        if uniform*1000>=len(sample)*998:
            return "flat_blue"
    return "no_qualified_shapes"


def _bounds(frame):
    """Independently check a real history-to-input separator, even at max size."""
    w,h = frame.size
    edge = chat_surface_edge(frame)
    top = max(72,min(112,int(h*.13)))
    if edge is None or edge-5-top < 80:
        raise BubbleReadError("visible_bubbles_boundary_unverified")
    rect = (2,top,w-2,edge-5)
    width,height = rect[2]-rect[0],rect[3]-rect[1]
    if (not chat_ocr.MIN_WIDTH <= width <= 1280 or not chat_ocr.MIN_HEIGHT <= height <= 1000
            or width*height > chat_ocr.MAX_AREA):
        raise BubbleReadError("visible_bubbles_region_too_large")
    return rect


def _same(a,b):
    return a.size == b.size and ImageChops.difference(a,b).getbbox() is None


def _owned_geometry(hybrid, focus, authorize):
    hybrid._guard_room(focus,authorize)
    size=hybrid.desktop.window_geometry(focus.window)
    shell=Shell(focus.window,focus.pid,focus.process_start,focus.title,size["width"],size["height"])
    geo=_geometry(shell)
    hybrid._guard_room(focus,authorize)
    return shell,geo


def _owned_frame(hybrid,focus,authorize,shell,geo):
    """Capture a fresh, completely visible frame of the exact native room."""
    x,y,w,h=geo
    bounds=(x,y,x+w,y+h)
    title_hashes={hashlib.sha256((focus.title+suffix).encode()).hexdigest() for suffix in ("","\n")}
    hybrid._guard_room(focus,authorize)
    if _geometry(shell)!=geo:
        raise BubbleReadError("visible_bubbles_window_changed")
    png,actual,context=hybrid.desktop.capture_foreground_png(expected_window_id=focus.window)
    if (context[0]!=focus.window or context[1] not in title_hashes or tuple(context[2:])!=geo
            or tuple(actual)!=bounds or _geometry(shell)!=geo):
        raise BubbleReadError("visible_bubbles_window_changed")
    hybrid._guard_room(focus,authorize)
    with Image.open(BytesIO(png)) as image:
        if not (0<=x<x+w<=image.width and 0<=y<y+h<=image.height):
            raise BubbleReadError("visible_bubbles_window_changed")
        return image.crop(bounds).convert("RGB")


def _render_surface(frame):
    """Classify structure only: do not query message text or run OCR."""
    try:
        rect=_bounds(frame)
    except BubbleReadError:
        state=room_surface_state(frame)
        return ("white_blank" if state=="white_blank" else "boundary_unverified"),0,None
    page=frame.crop(rect)
    details={}
    boxes,_=chat_ocr._bubble_boxes(page,history=True,visible_only=True,details=details)
    if boxes:
        return "detected_shapes",len(boxes),page
    # Positive clipped geometry is not absent paint, but it supplies no
    # parsed content or complete open/dispatch proof either.
    if details["clipped_top_outgoing"]:
        return "clipped_visible_shapes",len(details["clipped_top_outgoing"]),page
    return _surface_without_boxes(page),0,page


def _late_render_target(hybrid,focus,authorize):
    """Independently bind the exact unique native/X11 chat, without actions."""
    from app.desktop.window_switch import _measure,Target
    from app.handler.app_account import _installed_main_mapping
    try:
        authorize()
        target=_measure("room",focus.title,hybrid.desktop)
        if (not isinstance(target,Target) or target.focus!=focus or
                not target.native.foreground or not _installed_main_mapping(target)):
            return None
        hybrid._guard_room(focus,authorize)
        return target
    except (DesktopError,NamedChatError,OSError,ValueError,TypeError,KeyError):
        authorize()
        return None


def _late_paint_after_unconfirmed_resize(hybrid,focus,authorize,prior,measured,receipt):
    """An unconfirmed resize is NOT proof of failure to paint.

    Only read the same native incarnation at the independently observed
    post-command geometry. Never issue another resize, click, or key. Two
    consecutive unchanged positive conversation frames prove paint, not
    that the requested maximize/restore succeeded.
    """
    if (prior is None or prior.native.foreground is not True or
            measured.get("before")!=receipt["before"] or
            not isinstance(measured.get("after"),list) or len(measured["after"])!=2 or
            any(type(value) is not int or not 1<=value<=4096 for value in measured["after"])):
        return False
    baseline=None
    previous=None
    for _ in range(4):
        time.sleep(.30)
        actual=_late_render_target(hybrid,focus,authorize)
        if (actual is None or actual.native.foreground is not True or
                actual.identity()!=prior.identity() or actual.focus!=prior.focus or
                list(actual.rect[2:])!=measured["after"] or
                (baseline is not None and actual!=baseline)):
            return False
        if baseline is None:
            baseline=actual
        shell,geo=_owned_geometry(hybrid,focus,authorize)
        if geo!=actual.rect:
            return False
        frame=_owned_frame(hybrid,focus,authorize,shell,geo)
        if _late_render_target(hybrid,focus,authorize)!=actual:
            return False
        state,count,page=_render_surface(frame)
        if (state=="detected_shapes" and count>0 and previous is not None and
                state==previous[0] and count==previous[1] and page is not None and
                previous[2] is not None and _same(previous[2],page)):
            hybrid._guard_room(focus,authorize)
            receipt.update(after=list(actual.rect[2:]),surface=state,count=count,
                           requested_mode_confirmed=False,paint_after_unconfirmed_resize=True)
            # Never label this as a successful resize or maximized state.
            return True
        previous=(state,count,page)
    return False


# A mode request acknowledged by Wine can still return to a *different
# normal* client. Repeating it on subsequent reads would grow the client
# by its frame extents every time. This bounded in-memory fence remembers
# only a failed/unconfirmed automatic mode operation, never chat contents.
# The desktop transaction serializes access. An exact replacement native
# HWND incarnation can try afresh; unknown identity cannot clear the fence.
_RENDER_MODE_FENCE=OrderedDict()


def _reserve_render_mode(expected,action,prior):
    key=(expected,action)
    identity=prior.identity() if prior is not None else None
    if key in _RENDER_MODE_FENCE:
        previous=_RENDER_MODE_FENCE[key]
        if previous is None or identity is None or identity==previous:
            _RENDER_MODE_FENCE.move_to_end(key)
            return False
    # Reserve before the command: exceptions after possible dispatch also
    # leave it fenced. Only a positively confirmed mode clears this entry.
    _RENDER_MODE_FENCE[key]=identity
    _RENDER_MODE_FENCE.move_to_end(key)
    while len(_RENDER_MODE_FENCE)>64:
        _RENDER_MODE_FENCE.popitem(last=False)
    return True


def redraw_after_open(hybrid,focus,authorize):
    """After an explicit verified Open, resize only if paint is unverified.

    A blue history pane with a real composer edge isn't proof of drawn
    bubbles. Normal→maximize or maximized→restore requests use the existing
    measured foreground-window control, not a blind shortcut. If a native
    maximize is acknowledged but Wine settles at a *changed normal size*,
    independently prove that exact room and sample the fresh rendered pane.
    Never report the requested maximize as successful and never retry.
    No navigation, typing, scrolling, text extraction or history writes.
    """
    receipt={"resize_confirmed":False,"before":None,"after":None,
             "before_surface":"unverified","surface":"unverified","count":0}
    def finish(reason):
        receipt["reason"]=reason
        # The receipt contains dimensions, counts and fixed states only.
        print("KAKAO_ROOM_OPEN_REDRAW "+json.dumps(receipt,separators=(",",":")),flush=True)
        return receipt

    with desktop_transaction(timeout=3):
        authorize()
        expected=window_maximize.Window(focus.window,focus.pid,focus.process_start,focus.title)
        try:
            shell,geo=_owned_geometry(hybrid,focus,authorize)
            before=_owned_frame(hybrid,focus,authorize,shell,geo)
            receipt["before"]=list(geo[2:])
            state,count,_=_render_surface(before)
            receipt.update(before_surface=state,surface=state,count=count)
            if state in {"detected_shapes","clipped_visible_shapes"}:
                # The already visible conversation needs no cosmetic action.
                # A clipped shape does not upgrade the strict Open gate.
                # Readability is verified separately by the native reader.
                hybrid._guard_room(focus,authorize)
                receipt["after"]=receipt["before"]
                return finish(state)
            mode=window_maximize.display_mode(authorize,expected=expected)
            action={"normal":"maximize","maximized":"restore"}.get(mode["mode"])
            wanted={"maximize":"maximized","restore":"normal"}.get(action)
            if (mode["state"]!="observed" or action is None or
                    mode.get("geometry",{}).get("after")!=receipt["before"] or _geometry(shell)!=geo):
                return finish("render_resize_unconfirmed")
            hybrid._guard_room(focus,authorize)
            # Retain an independent cross-namespace target witness before
            # the native resize, including an initially missing boundary.
            # It can authorize a later *read only* if the command is
            # unconfirmed but the exact same room paints asynchronously.
            prior=_late_render_target(hybrid,focus,authorize)
            if prior is not None and prior.rect!=geo:
                return finish("render_window_changed")
            if not _reserve_render_mode(expected,action,prior):
                receipt.update(after=receipt["before"],requested_mode_confirmed=False,
                               resize_suppressed=True)
                return finish("render_resize_unconfirmed")
            # No later retry if the action or its effect is uncertain,
            # including on another HTTP request for this same exact window.
            result=window_maximize.display_mode(authorize,action,expected=expected,
                **({"verify_render_resize":True} if action=="maximize" else {}))
            measured=result.get("geometry",{})
            confirmed_mode=(result["state"]=="changed" and result["mode"]==wanted and
                            measured.get("before")==receipt["before"] and
                            measured.get("after") is not None and measured.get("after")!=receipt["before"])
            if confirmed_mode:
                _RENDER_MODE_FENCE.pop((expected,action),None)
            witness=result.get("_render_resize_witness")
            verified_normal=(action=="maximize" and result["state"]=="blocked" and result["mode"]=="normal" and
                result.get("reason")=="window_maximize_not_applied" and result.get("stage")=="native_maximize" and
                result.get("render_resize_verified") is True and isinstance(witness,window_maximize._RenderResizeWitness) and
                window_maximize._render_resize_current(witness,authorize))
            if ((not confirmed_mode and not verified_normal) or
                    measured.get("before")!=receipt["before"] or measured.get("after") is None or
                    measured["after"]==receipt["before"]):
                # A missing history/composer boundary before a resize is
                # not positive paint. The exact same foreground native
                # incarnation may expose a *new*, independently measured
                # geometry after Wine's uncertain ACK. Only a fresh pair
                # of stable detected_shapes frames can qualify; neither
                # the old absent boundary nor the ACK grants render proof.
                eligible_late_paint=(state=="flat_blue" or
                    (state=="boundary_unverified" and measured.get("after")!=receipt["before"]))
                if (eligible_late_paint and result.get("state")=="blocked" and
                        result.get("stage")=="native_"+action and
                        result.get("reason")=="window_native_action_unconfirmed" and
                        result.get("mode") in {"normal","maximized"} and
                        _late_paint_after_unconfirmed_resize(hybrid,focus,authorize,prior,measured,receipt)):
                    return finish("detected_shapes")
                return finish("render_resize_unconfirmed")
            receipt["resize_confirmed"]=True
            receipt["requested_mode_confirmed"]=confirmed_mode
            if verified_normal:
                receipt["resize_observation"]="same_room_changed_normal"
            receipt["after"]=measured["after"]
            shell,geo=_owned_geometry(hybrid,focus,authorize)
            if list(geo[2:])!=receipt["after"] or (verified_normal and witness.target.rect!=geo):
                return finish("render_window_changed")
            def same_render_owner():
                return not verified_normal or window_maximize._render_resize_current(witness,authorize)
            # The old frame/rectangle is discarded. Following a positively
            # confirmed restore, Wine can expose the exact normal room shell
            # before the history has painted. Allow at most four additional
            # passive captures, within a six-second settle window and the
            # caller's existing authorization/deadline. No further resize,
            # key or click. Two identical positive conversation crops are
            # still required; a stable blue pane is never successful.
            previous=None
            stable=False
            late_restore=confirmed_mode and action=="restore" and prior is not None
            settle_until=time.monotonic()+6.0
            passive_target=None
            for attempt in range(8 if late_restore else 4):
                if attempt>=4:
                    if state not in {"flat_blue","no_qualified_shapes","detected_shapes"} or time.monotonic()>=settle_until:
                        break
                    receipt["late_passive_frames"]=receipt.get("late_passive_frames",0)+1
                time.sleep(.35 if attempt<4 else .50)
                if not same_render_owner():
                    return finish("render_window_changed")
                if attempt>=4:
                    now=_late_render_target(hybrid,focus,authorize)
                    if (now is None or now.identity()!=prior.identity() or now.rect!=geo or
                            passive_target is not None and now!=passive_target):
                        return finish("render_window_changed")
                    passive_target=now
                frame=_owned_frame(hybrid,focus,authorize,shell,geo)
                if (not same_render_owner() or
                        passive_target is not None and _late_render_target(hybrid,focus,authorize)!=passive_target):
                    return finish("render_window_changed")
                state,count,page=_render_surface(frame)
                receipt.update(surface=state,count=count)
                stable=(previous is not None and state==previous[0] and count==previous[1] and
                        page is not None and previous[2] is not None and _same(previous[2],page))
                if stable and count>0:
                    hybrid._guard_room(focus,authorize)
                    return finish(state)
                previous=(state,count,page)
            hybrid._guard_room(focus,authorize)
            if state in {"white_blank","boundary_unverified"} or stable:
                return finish(state)
            return finish("render_frame_changed")
        except (DesktopError,NamedChatError,OSError,ValueError,TypeError,KeyError):
            # No replacement window, click, second resize or text attempt.
            return finish("render_window_changed" if receipt["resize_confirmed"] else "render_resize_unconfirmed")


# Qt exposes the *row* Name even when the individual bubble's Edit has
# no Value/TextPattern. Strip only the terminal provider timestamp delimiter;
# the message's other commas, spaces and line breaks are original content.
_PARENT_TIME = re.compile(r", (?:오전|오후) (?:[1-9]|1[0-2]):[0-5][0-9]\Z")
_DATE_SEPARATOR = re.compile(r"^날짜(?:\s|$)")


_UNREAD_SUFFIX = re.compile(r", 읽지 않음 ([1-9][0-9]{0,3})\Z")
_UNREAD_LABEL = re.compile(r"(?:읽지 않음 )?([1-9][0-9]{0,3})\Z")


def _unread_metadata(snapshot,parent,child,body,stamp,direction,observed,*,photo=False):
    """Separate a provider unread suffix only with independent evidence.

    The same words can be part of the sender's body. The actual Kakao badge
    is a distinct small Text node beside the outgoing Edit, with a separate
    timestamp in the same parent row. Never strip arbitrary comma fields.
    """
    match=_UNREAD_SUFFIX.search(body) if isinstance(body,str) else None
    if match is None or direction!="outgoing":
        return body,None,False
    stripped=body[:match.start()]
    if not _text_valid(stripped):
        return body,None,False
    expected=int(match.group(1))
    names={r["id"]:r for r in snapshot.get("names",[])}
    diagnostics={r["id"]:r.get("sources",{}) for r in snapshot.get("room_provider_diagnostics",[])}
    raw_scope=set(snapshot.get("raw_name_scope",[]))
    protected=set(snapshot.get("password_ids",[]))
    px,py,pw,ph=parent[1:5]
    cx,cy,cw,ch=child[1:5]
    badges=[];times=[]
    for r in snapshot.get("rows",[]):
        idx,x,y,w,h,role,*_=r
        if (idx in {parent[0],child[0]} or idx in protected or role!=50020 or
            not (px<=x<x+w<=px+pw and py<=y<y+h<=py+ph)):
            continue
        name=names.get(idx,{})
        label=name.get("name")
        if (name.get("status")!="read" or not isinstance(label,str) or
            name.get("source") not in {"uia_current_name","uia_name_property","legacy_iaccessible","msaa_name"} or
            ("raw_name_scope" in snapshot and idx not in raw_scope) or
            any(v.get("status")=="conflict" for v in diagnostics.get(idx,{}).values())):
            continue
        badge=_UNREAD_LABEL.fullmatch(label)
        # At the observed normal/maximized scale the unread count sits just
        # left of the Edit and shares its upper vertical band.
        if (badge and 0<=cx-(x+w)<=24 and 1<=w<=64 and 6<=h<=36 and
            (abs(y-cy)<=max(8,ch//3) or photo and cy+ch-54<=y<cy+ch) and min(y+h,cy+ch)>max(y,cy)):
            badges.append((idx,int(badge.group(1))))
        if (label==stamp and 0<=cx-(x+w)<=128 and 10<=w<=110 and 6<=h<=44 and
            cy-ch//2<=y<cy+ch and y+h>=cy+ch//2):
            times.append(idx)
    if len(badges)>1 or len(times)>1 or (badges and badges[0][1]!=expected):
        return body,None,True
    proven_badge=(len(badges)==1 and len(times)==1 and badges[0][0]!=times[0])
    # A complete independent child body can also corroborate exactly one
    # removal, even if a provider does not publish separate metadata nodes.
    proven_body=observed=={stripped}
    if proven_badge or proven_body:
        if observed and observed!={stripped}:
            return body,None,True
        return stripped,expected,False
    return body,None,False


def _parent_entries(snapshot,metadata=None):
    """Read independently scoped full-width message rows and contained Edits.

    Return no guessed sender/direction. A wide row with two child candidates,
    or two parents that claim one bubble, is a conflict, not duplicate text.
    All coordinates are from a single verified active-root tree.
    """
    bounds=snapshot.get("bounds")
    if not bounds or len(bounds)!=4:
        return []
    _,_,width,height=bounds
    rows=snapshot.get("rows",[])
    names={n["id"]:n for n in snapshot.get("names",[])}
    protected=set(snapshot.get("password_ids",[]))
    raw_scope=set(snapshot.get("raw_name_scope",[]))
    diagnostics={r["id"]:r.get("sources",{}) for r in snapshot.get("room_provider_diagnostics",[])}
    child_reads={r["id"]:r for r in snapshot.get("room_bubble_reads",[])}
    def rectangle(r):
        x,y,w,h=r[1:5]
        return x,y,x+w,y+h
    def contains(a,b):
        return a[0]<=b[0]<b[2]<=a[2] and a[1]<=b[1]<b[3]<=a[3]
    # The history row is wide; a message Edit is substantially narrower and
    # lies below the room title/header, not in the lower composer region.
    parents=[]
    row_metadata={}
    for p in rows:
        i,x,y,w,h,role,*_=p
        if role!=50020 or w<width*.80 or y<64 or h>height*.55 or i in protected:
            continue
        entry=names.get(i,{})
        text=entry.get("name") if entry.get("status")=="read" else None
        if isinstance(text,str) and _DATE_SEPARATOR.match(text) and not _PARENT_TIME.search(text):
            continue
        # No wide composer (or static timestamp) can serve as a bubble child.
        children=[r for r in rows if r[5]==50004 and r[0] not in protected and
                  8<=r[3]<=width*.75 and 8<=r[4] and r[2]>=64 and
                  contains(rectangle(p),rectangle(r))]
        if not children and not (isinstance(text,str) and _PARENT_TIME.search(text)):
            continue
        if len(children)!=1:
            parents.append((p,children,None,None,None,"provider_conflict"))
            continue
        child=children[0];left,_,right,_=rectangle(child)
        center=(left+right)/2
        direction=("incoming" if center<width*.45 and left<width*.25 else
                   "outgoing" if center>width*.55 and right>width*.75 else None)
        match=_PARENT_TIME.search(text) if isinstance(text,str) else None
        body=text[:match.start()] if match else None
        source=entry.get("source")
        contradictory=any(v.get("status")=="conflict" for idx in (i,child[0])
                          for v in diagnostics.get(idx,{}).values())
        observed={child_reads.get(child[0],{}).get(k) for k in ("name","value","text")}
        observed={v for v in observed if _text_valid(v)}
        stamp=text[match.start()+2:] if match else None
        body,unread,metadata_conflict=_unread_metadata(snapshot,p,child,body,stamp,direction,observed)
        if direction is None or contradictory or metadata_conflict or (body is not None and observed and observed!={body}):
            status="provider_conflict"
        elif (not _text_valid(body) or source not in
            {"uia_current_name","uia_name_property","legacy_iaccessible","msaa_name"}
            or ("raw_name_scope" in snapshot and i not in raw_scope)):
            status="provider_unavailable"
        else:
            status="read"
        if status=="read":
            row_metadata[rectangle(p)]={"timestamp":stamp}
            if unread is not None:
                row_metadata[rectangle(p)]["unread_count"]=unread
        parents.append((p,children,direction,body if status=="read" else None,
                        ("msaa" if source in {"legacy_iaccessible","msaa_name"} else "uia") if status=="read" else None,status))
    result=[]
    for p,children,direction,body,source,status in parents:
        if len(children)!=1 or any(other[0]!=p[0] and
           {r[0] for r in children}&{r[0] for r in others}
           for other,others,*_ in parents):
            # An ambiguous structural association cannot be represented as
            # an incoming/outgoing item without inventing its identity.
            result.append((rectangle(p),None,None,None,"provider_conflict",None))
        else:
            key=rectangle(p)
            result.append((key,direction,body,source,status,rectangle(children[0])))
            if metadata is not None and status=="read":
                metadata[key]=row_metadata[key]
    return sorted(result,key=lambda e:(e[0][1],e[0][0],e[0][3]))


_PARENT_SOURCES={"uia_current_name","uia_name_property","legacy_iaccessible","msaa_name"}
_MEDIA_FIELDS={"사진","동영상","파일","이모티콘","스티커","링크","카드"}
_READONLY_EDIT_PROOFS={"value_readonly","text_readonly","legacy_readonly"}
_LINK_DOMAIN=re.compile(r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+"
                        r"[A-Za-z]{2,63}\Z")
_LINK_PARENT_SUFFIX=re.compile(r" ([A-Za-z0-9.-]+) 링크\Z")
_LINK_URL=re.compile(r"https?://[^\s<>\"']+",re.IGNORECASE)


def _link_preview_metadata(body,preview_title,domain,parent_body,preview_description=None):
    """Corroborate the independently read body/card without reconstructing text."""
    if not (_text_valid(parent_body) and len(domain)<=253 and _LINK_DOMAIN.fullmatch(domain)
            and parent_body.startswith(body+" ")):
        return None
    urls=_LINK_URL.findall(body)
    if len(urls)!=1:
        return None
    try:
        url=urlsplit(urls[0])
        if url.hostname!=domain.lower() or url.username is not None or url.password is not None:
            return None
    except ValueError:
        return None
    card=parent_body[len(body)+1:]
    suffix=_LINK_PARENT_SUFFIX.search(card)
    if suffix is None or len(suffix.group(1))>253 or not _LINK_DOMAIN.fullmatch(suffix.group(1)):
        return None
    # The observed provider displays the clicked URL host in the card Edit,
    # but may use a www sibling in the aggregated Name (after a redirect).
    # Match that literal bounded variant, not arbitrary domain suffixes.
    parent_host=suffix.group(1).lower()
    host=domain.lower()
    if (parent_host!=host and not
            (host.count(".")>=2 and parent_host=="www."+host.split(".",1)[1])):
        return None
    description=card[:suffix.start()]
    marker="..." if preview_title.endswith("...") else "…" if preview_title.endswith("…") else ""
    exact=description==preview_title or description.startswith(preview_title+" ")
    truncated=not exact and bool(marker)
    if truncated:
        prefix=preview_title[:-len(marker)]
        if len(prefix)<3 or not description.startswith(prefix) or len(description)<=len(prefix):
            return None
    elif not exact:
        return None
    result={"title":preview_title,"domain":domain,"title_truncated":truncated}
    if preview_description is not None:
        # Three card Edits: title, description, domain. Require the complete
        # title as an exact boundary before comparing the independent
        # description. Never split a guessed truncated title or join Edits.
        if truncated or not description.startswith(preview_title+" "):
            return None
        suffix_text=description[len(preview_title)+1:]
        marker="..." if preview_description.endswith("...") else "…" if preview_description.endswith("…") else ""
        shortened=suffix_text!=preview_description and bool(marker)
        if shortened:
            prefix=preview_description[:-len(marker)]
            if len(prefix)<3 or not suffix_text.startswith(prefix) or len(suffix_text)<=len(prefix):
                return None
        elif suffix_text!=preview_description:
            return None
        result.update(description=preview_description,description_truncated=shortened)
    # Return only actual independent Edit values, not the aggregated label.
    return result


def read_current_visible_bubbles(snapshot,metadata):
    """Read a single visible provider row once, including a tall grouped row.

    This is ONLY a display projection. The strict parent reader used by send
    guards retains its single-Edit rule and original geometry/metadata tests.
    No descendant text is joined. An independently read link-message body
    can be returned separately from its corroborated card metadata.
    """
    return _resolve_parent_rows(snapshot,metadata,allow_composites=True)


def _resolve_parent_rows(snapshot,metadata,*,allow_composites):
    """Share verified incoming headers, never display-only bodies, with the send guard."""
    entries=_parent_entries(snapshot,metadata=metadata)
    if not allow_composites and not any(e[4]=="provider_conflict" for e in entries):
        return entries,0
    bounds=snapshot.get("bounds")
    if not bounds or len(bounds)!=4:
        return entries,0
    _,_,width,height=bounds
    rows=snapshot.get("rows",[])
    names={n["id"]:n for n in snapshot.get("names",[])}
    raw=set(snapshot.get("raw_name_scope",[]))
    protected=set(snapshot.get("password_ids",[]))
    diagnostic={r["id"]:r.get("sources",{}) for r in snapshot.get("room_provider_diagnostics",[])}
    scoped_text={r["id"]:r for r in snapshot.get("room_text_reads",[]) if r.get("proof")=="static_text"}
    scoped_edits={r["id"]:r for r in snapshot.get("room_bubble_reads",[])}
    def rect(row):
        x,y,w,h=row[1:5]
        return x,y,x+w,y+h
    def contains(outer,inner):
        return outer[0]<=inner[0]<inner[2]<=outer[2] and outer[1]<=inner[1]<inner[3]<=outer[3]
    def overlaps(a,b):
        return max(a[0],b[0])<min(a[2],b[2]) and max(a[1],b[1])<min(a[3],b[3])
    def direction_of(row):
        left,_,right,_=rect(row)
        center=(left+right)/2
        return ("incoming" if center<width*.45 and left<width*.25 else
                "outgoing" if center>width*.55 and right>width*.75 else None)
    def values(rec):
        return {rec.get(k) for k in ("name","value","text") if _text_valid(rec.get(k))}
    def provider_conflict(ids):
        return any(v.get("status")=="conflict" for i in ids for v in diagnostic.get(i,{}).values())

    def readonly_value(row):
        rec=scoped_edits.get(row[0],{})
        observed=values(rec)
        if (rec.get("proof") not in _READONLY_EDIT_PROOFS or len(observed)!=1 or
                not any(_text_valid(rec.get(k)) for k in ("value","text"))):
            return None
        return next(iter(observed))

    def split_link_preview(key,body,stamp,children,groups,parent_values,label):
        # One real text bubble above one card, with two or three
        # non-overlapping read-only card Edits (title, optional description,
        # displayed domain). All regions must share a side.
        if len(groups)!=1 or len(children) not in (3,4):
            return None
        group=groups[0]
        region=rect(group)
        inside=[c for c in children if contains(region,rect(c))]
        outside=[c for c in children if not overlaps(region,rect(c))]
        if len(inside) not in (2,3) or len(outside)!=1:
            return None
        edit=outside[0]
        inside=sorted(inside,key=lambda c:c[2])
        title_row,domain_row=inside[0],inside[-1]
        direction=direction_of(edit)
        if (direction is None or direction_of(group)!=direction or
                any(direction_of(c)!=direction or not 8<=c[3]<=width*.75 or c[4]<8 for c in children) or
                not 8<=group[3]<=width*.75 or group[4]<8 or
                rect(edit)[3]>region[1] or
                any(rect(a)[3]>rect(b)[1] for a,b in zip(inside,inside[1:])) or
                any(r[5] in {50004,50006,50026} and overlaps(key,rect(r)) and
                    not contains(key,rect(r)) for r in rows)):
            return None
        text,title,domain=map(readonly_value,(edit,title_row,domain_row))
        if any(value is None for value in (text,title,domain)):
            return None
        description=readonly_value(inside[1]) if len(inside)==3 else None
        if len(inside)==3 and description is None:
            return None
        # The exact parent label is additional evidence, never a substitute
        # for the independent body. For incoming rows require a real sender
        # header, not a guessed comma split.
        prefix=body
        sender=None
        if direction=="incoming":
            sender=incoming_sender(key,edit,stamp)
            if not sender or not prefix.startswith(sender+", "):
                return None
            prefix=prefix[len(sender)+2:]
        preview=_link_preview_metadata(text,title,domain,prefix,description)
        if preview is None or not parent_values<={label,body}:
            return None
        # One independent timestamp, beside the lower card edge, on the
        # correct side. A terminal string alone is not a card association.
        timestamps=[r for r in rows if r[5]==50020 and contains(key,rect(r)) and
                    names.get(r[0],{}).get("name")==stamp]
        if len(timestamps)!=1:
            return None
        time_row=timestamps[0]
        idx,x,y,w,h,*_=time_row
        time_entry=names.get(idx,{})
        gap=region[0]-(x+w) if direction=="outgoing" else x-region[2]
        if (idx in protected or idx not in raw or time_entry.get("status")!="read" or
                time_entry.get("source") not in _PARENT_SOURCES or provider_conflict([idx]) or
                not values(scoped_text.get(idx,{}))<={stamp} or
                not (0<=gap<=128 and 10<=w<=110 and 6<=h<=44 and region[1]<=y<region[3]
                     and region[3]-24<=y+h<=key[3])):
            return None
        return direction,text,rect(edit),preview,sender

    senders_by_bottom={}
    def incoming_sender(key,edit,stamp):
        """Prove the sender independently of the message's punctuation."""
        left,top,_,_=rect(edit)
        headers=[r for r in rows if r[5]==50020 and contains(key,rect(r))
                 and r[1]==left and r[2]+r[4]<=top]
        if not headers and top==key[1]:
            # Qt omits the header on a continuation. Only the immediately
            # adjoining, verified row in this snapshot can supply it.
            return senders_by_bottom.get((key[1],left,stamp))
        if len(headers)!=1:
            return None
        idx=headers[0][0]
        entry=names.get(idx,{})
        sender=entry.get("name")
        if (idx in raw and idx not in protected and entry.get("status")=="read"
                and entry.get("source") in _PARENT_SOURCES and _text_valid(sender)
                and not provider_conflict([idx]) and values(scoped_text.get(idx,{}))<={sender}):
            return sender
        return None

    # The extended native history probe can conservatively return its 65%
    # fallback if writable Edit Value properties are absent. Only the display
    # may extend that bound. Never resolve a row overlapping the footer.
    footer=[r for r in rows if r[5]==50004 and r[0] not in protected and
            r[3]>=width*.80 and r[2]>=height*.65 and r[2]+r[4]>=height*.80]
    boundary=snapshot.get("room_bubble_boundary")
    if len(footer)==1:
        footer_top=footer[0][2]
        if allow_composites and boundary in (None,height*65//100):
            boundary=footer_top
        elif type(boundary) is int:
            boundary=min(boundary,footer_top)
    if type(boundary) is not int or not height*.60<=boundary<=height:
        return entries,0
    table={e[0]:e for e in entries}
    if not allow_composites and len(table)!=len(entries):
        return entries,0  # Never collapse duplicate regions for a send decision.
    if not allow_composites:
        # A clipped card may expose only its title/domain Edits. Resolving
        # sender prefixes must not make an older outgoing row stand in for it.
        last=max((e[0][3] for e in entries if e[1]=="outgoing"),default=None)
        mapped={e[5] for e in entries if e[5] is not None}
        if last is not None and any(
                r[5]==50004 and r[0] in scoped_edits and r[2]>=last and
                direction_of(r)!="incoming" and rect(r) not in mapped for r in rows):
            return entries,0
    candidates=[]
    for p in rows:
        i,x,y,w,h,role,*_=p
        item=names.get(i,{})
        label=item.get("name") if item.get("status")=="read" else None
        match=_PARENT_TIME.search(label) if isinstance(label,str) else None
        if (role!=50020 or w<width*.80 or y<64 or i in protected or i not in raw or match is None or
                item.get("source") not in _PARENT_SOURCES):
            continue
        candidates.append((p,item,label,match))
    added=0
    # Native tree order can be newest first. Resolve headers top to bottom.
    for p,item,label,match in sorted(candidates,key=lambda c:c[0][2]):
        key=rect(p);i=p[0]
        old=table.get(key)
        if old and old[4]=="read":
            continue
        # All coordinates and text must come from this one verified root.
        # A partially visible row or row reused by another parent is not
        # evidence of a readable complete message.
        if not (0<=key[0]<key[2]<=width and 64<=key[1]<key[3]<=boundary):
            continue
        children=[r for r in rows if r[5]==50004 and r[0]!=i and contains(key,rect(r))]
        simple=len(children)==1 and p[4]<=height*.55
        if not allow_composites and not simple and (not old or old[4]!="provider_conflict"):
            continue
        if simple and (not old or old[1]!="incoming" or old[4]!="provider_conflict"
                       or old[5]!=rect(children[0])):
            continue
        groups=[r for r in rows if r[5]==50026 and contains(key,rect(r))]
        if not children:
            continue  # Media-only rows retain the separate media projection.
        if len(children)==1 and not groups:
            witness=children[0]
        else:
            witness=groups[0] if len(groups)==1 and all(contains(rect(groups[0]),rect(c)) for c in children) else None
        # One parent, one directional content group. Do not assemble several
        # distinct cards, images or different descendant texts into one body.
        ids={i,*[r[0] for r in children],*[r[0] for r in groups]}
        regions_unique=(len([q for q,*_ in candidates if overlaps(key,rect(q))])==1 and
                        all(other_key==key or not overlaps(key,other_key) for other_key in table))
        source="msaa" if item.get("source") in {"legacy_iaccessible","msaa_name"} else "uia"
        body=label[:match.start()]
        stamp=label[match.start()+2:]
        direction=direction_of(witness) if witness is not None else None
        child_values={v for c in children for v in values(scoped_edits.get(c[0],{}))}
        parent_values=values(scoped_text.get(i,{}))
        has_image=any(r[5]==50006 and contains(key,rect(r)) for r in rows)
        safe_region=regions_unique and not (ids&protected) and not has_image and not provider_conflict(ids)
        if simple:
            # Incoming Name is "sender, body, time", while the read-only
            # Edit exposes just the body. Never split on a guessed comma or
            # accept a suffix alone. Leave every other strict conflict intact.
            edit=children[0]
            text=readonly_value(edit)
            if groups or not safe_region or text is None:
                continue
            sender=incoming_sender(key,edit,stamp)
            if (not sender or body!=f"{sender}, {text}" or
                    not parent_values<={label,body,text}):
                continue
            table[key]=(key,"incoming",text,source,"read",rect(edit))
            metadata[key]={"timestamp":stamp}
            senders_by_bottom[key[3],edit[1],stamp]=sender
            continue
        # Strict duplicate callers may now resolve an independently proven
        # INCOMING link row below the latest outgoing. Never promote a
        # multi-Edit outgoing row into strict send evidence.
        if safe_region:
            split=split_link_preview(key,body,stamp,children,groups,parent_values,label)
            if split is not None and (allow_composites or split[0]=="incoming"):
                direction,text,body_rect,preview,sender=split
                table[key]=(key,direction,text,source,"read",body_rect)
                metadata[key]={"timestamp":stamp}
                if allow_composites:
                    metadata[key]["link_preview"]=preview
                if sender is not None:
                    senders_by_bottom[key[3],body_rect[0],stamp]=sender
                added+=1
                continue
        if not allow_composites:
            continue
        # A provider unread suffix can be kept literally unless an independent
        # badge/time or child observation proves precisely that suffix.
        unread=None
        contradiction=False
        if witness is not None:
            body,unread,contradiction=_unread_metadata(snapshot,p,witness,body,stamp,direction,child_values)
        mixed=any(field.strip() in _MEDIA_FIELDS for field in body.split(", "))
        valid_children=(all(c[0] not in protected and 8<=c[3]<=width*.75 and c[4]>=8 and
                            direction_of(c)==direction for c in children) and
                        all(g[0] not in protected and 8<=g[3]<=width*.75 for g in groups))
        proven=(witness is not None and direction is not None and len(groups)<=1 and valid_children and
                safe_region and not mixed and
                not contradiction and _text_valid(body) and
                (not child_values or child_values=={body}) and parent_values<={label,body})
        if proven:
            table[key]=(key,direction,body,source,"read",rect(witness))
            metadata[key]={"timestamp":stamp}
            if unread is not None:
                metadata[key]["unread_count"]=unread
        else:
            # An exact timestamp-bearing provider parent exists, but its
            # direction/body association is unresolved. Do not hide it as
            # an empty conversation or reuse it for dispatch proof.
            table[key]=(key,None,None,None,"provider_conflict",None)
            metadata.pop(key,None)
        added+=1
    return sorted(table.values(),key=lambda e:(e[0][1],e[0][0],e[0][3])),added


def _photo_entries(snapshot):
    return [(region,box,direction) for region,box,direction,kind,_ in _media_entries(snapshot) if kind=="photo"]


def _media_entries(snapshot):
    """Match a provider media label and a single contained visual group.

    The provider may expose an image/GIF as "사진". Count the provider's
    media row, not the file format or message text, and never return its Name.
    """
    bounds=snapshot.get("bounds")
    if not bounds or len(bounds)!=4:
        return []
    _,_,width,height=bounds
    rows=snapshot.get("rows",[])
    names={n["id"]:n for n in snapshot.get("names",[])}
    protected=set(snapshot.get("password_ids",[]))
    raw_scope=set(snapshot.get("raw_name_scope",[]))
    diagnostics={r["id"]:r.get("sources",{}) for r in snapshot.get("room_provider_diagnostics",[])}
    def rect(r):
        x,y,w,h=r[1:5]
        return x,y,x+w,y+h
    def contains(a,b):
        return a[0]<=b[0]<b[2]<=a[2] and a[1]<=b[1]<b[3]<=a[3]
    candidates=[]
    for p in rows:
        ident,x,y,w,h,role,*_=p
        if role!=50020 or w<width*.80 or y<64 or y+h>height or ident in protected:
            continue
        name=names.get(ident,{})
        label=name.get("name")
        if (name.get("status")!="read" or not _text_valid(label) or
            name.get("source") not in {"uia_current_name","uia_name_property","legacy_iaccessible","msaa_name"} or
            ("raw_name_scope" in snapshot and ident not in raw_scope)):
            continue
        stamp=_PARENT_TIME.search(label)
        if stamp is None:
            continue
        body=label[:stamp.start()]
        region=rect(p)
        children=[r for r in rows if r[5]==50026 and r[0] not in protected and
                  32<=r[3]<=width*.75 and r[4]>=32 and contains(region,rect(r))]
        # A real text Edit in this row makes the media-only association
        # ambiguous; do not interpret a photo mention as a media message.
        if len(children)!=1 or any(r[5]==50004 and contains(region,rect(r)) for r in rows):
            continue
        child=children[0]
        if any(v.get("status")=="conflict" for idx in (ident,child[0])
               for v in diagnostics.get(idx,{}).values()):
            continue
        left,_,right,_=rect(child)
        center=(left+right)/2
        direction=("incoming" if center<width*.45 and left<width*.25 else
                   "outgoing" if center>width*.55 and right>width*.75 else None)
        if direction is None:
            continue
        timestamp=stamp.group()[2:]
        body,_,conflict=_unread_metadata(snapshot,p,child,body,timestamp,direction,set(),photo=True)
        if conflict:
            continue
        # File/video labels only link to the shared archive. Neither a title
        # nor a timestamp proves that any particular saved file is this one.
        kind=None
        for marker,value in (("사진","photo"),("동영상","video"),("파일","file")):
            if body==marker or (body.endswith(", "+marker) and _text_valid(body[:-len(marker)-2])):
                kind=value
                break
        if kind:
            candidates.append((region,rect(child),direction,child[0],kind,timestamp))
    return sorted((p,c,d,k,t) for p,c,d,i,k,t in candidates
                  if sum(other[3]==i for other in candidates)==1)


def _photo_preview(snapshot,frames,box):
    """Only return identical, unobstructed pixels inside the provider image."""
    if len(frames)!=2 or snapshot.get("name_scope")!="verified_chat_room" or not _parent_native_binding(snapshot):
        return None
    x,y,right,bottom=box
    width,height=snapshot["bounds"][2:]
    if not (0<=x<right<=width and 64<=y<bottom<=height and
            frames[0].size==frames[1].size==(width,height)):
        return None
    protected=set(snapshot.get("password_ids",()))
    for idx,l,t,w,h,role,*_ in snapshot["rows"]:
        # A pinned banner or a footer can cover an otherwise valid image.
        if (role in (50033,50004) or idx in protected) and l<right and x<l+w and t<bottom and y<t+h:
            return None
    if any(l<right and x<l+w and t<bottom and y<t+h
           for l,t,w,h in snapshot.get("_room_preview_password_rects",())):
        return None
    first,second=(frame.crop(box).convert("RGB") for frame in frames)
    if ImageChops.difference(first,second).getbbox() is not None:
        return None
    second.thumbnail((640,640),Image.Resampling.LANCZOS)
    out=BytesIO()
    second.save(out,format="PNG")
    if out.tell()>1024*1024:
        return None
    return base64.b64encode(out.getvalue()).decode("ascii")


@dataclass
class _ParentObservation:
    result: dict
    regions: list
    raw_names: dict
    binding: tuple | None
    frame_stable: bool | None


def _parent_native_binding(snapshot):
    """Identity for two independent visible-room observations, not a click proof."""
    binding=snapshot.get("context_binding",{})
    values=tuple(binding.get(k) for k in ("x11_window","hwnd","win32_pid"))
    if (binding.get("scope")!="room" or binding.get("foreground") is not True or
            any(type(v) is not int or v<=0 for v in values)):
        return None
    win32=snapshot.get("window_identity",{}).get("win32",{})
    active=win32.get("active",win32) if isinstance(win32,dict) else {}
    rect=active.get("rect",[])
    return (*values,tuple(rect) if isinstance(rect,(list,tuple)) else ())


def _raw_display_candidates(snapshot,entries):
    """Verified original UIA parent Names only; never a parsed message body.

    Do not reconstruct sender, body or card fields. An unresolved row can be
    displayed as the provider's literal Name only after a second, independent
    observation of the same scoped region, identity and exact Name. This
    helper is never used by duplicate detection or other actions.
    """
    bounds=snapshot.get("bounds",[])
    if len(bounds)!=4:
        return {}
    _,_,width,height=bounds
    rows=snapshot.get("rows",[])
    names={n["id"]:n for n in snapshot.get("names",[])}
    raw=set(snapshot.get("raw_name_scope",[]))
    protected=set(snapshot.get("password_ids",[]))
    diagnostics={n["id"]:n.get("sources",{}) for n in snapshot.get("room_provider_diagnostics",[])}
    edits={n["id"]:n for n in snapshot.get("room_bubble_reads",[])}
    text_reads={n["id"]:n for n in snapshot.get("room_text_reads",[])}
    def rect(r):
        x,y,w,h=r[1:5]
        return x,y,x+w,y+h
    def contains(a,b):
        return a[0]<=b[0]<b[2]<=a[2] and a[1]<=b[1]<b[3]<=a[3]
    def overlaps(a,b):
        return max(a[0],b[0])<min(a[2],b[2]) and max(a[1],b[1])<min(a[3],b[3])
    def conflicted(idx):
        return any(v.get("status")=="conflict" for v in diagnostics.get(idx,{}).values())
    def values(rec):
        return {rec.get(k) for k in ("name","value","text") if _text_valid(rec.get(k))}
    # Same conservative visible history boundary as display projection. A
    # full-width verified footer may refine the native 65% fallback.
    boundary=snapshot.get("room_bubble_boundary")
    footer=[r for r in rows if r[5]==50004 and r[0] not in protected and
            r[3]>=width*.80 and r[2]>=height*.65 and r[2]+r[4]>=height*.80]
    if len(footer)==1:
        if boundary in (None,height*65//100):
            boundary=footer[0][2]
        elif type(boundary) is int:
            boundary=min(boundary,footer[0][2])
    parents=[p for p in rows if p[5]==50020 and p[3]>=width*.80 and p[2]>=64 and
             isinstance(names.get(p[0],{}).get("name"),str) and
             _PARENT_TIME.search(names[p[0]]["name"])]
    candidates={};summary=[]
    for region,direction,_,_,status,_ in entries[-MAX_ROWS:]:
        if status!="provider_conflict":
            continue
        matched=[p for p in parents if rect(p)==region]
        if len(matched)!=1:
            summary.append({"rect":region,"parent_count":len(matched)})
            continue
        parent=matched[0];idx=parent[0];entry=names[idx];label=entry.get("name")
        stamp=_PARENT_TIME.search(label)
        body=label[:stamp.start()] if stamp else ""
        children=[r for r in rows if r[5]==50004 and contains(region,rect(r))]
        groups=[r for r in rows if r[5]==50026 and contains(region,rect(r))]
        images=[r for r in rows if r[5]==50006 and contains(region,rect(r))]
        scope_ok=(idx in raw and entry.get("status")=="read" and entry.get("source") in
                  {"uia_current_name","uia_name_property"} and not conflicted(idx) and
                  _text_valid(label) and values(text_reads.get(idx,{}))<={label})
        visible=(type(boundary) is int and height*.60<=boundary<=height and
                 0<=region[0]<region[2]<=width and 64<=region[1]<region[3]<=boundary)
        unique=(sum(overlaps(region,rect(p)) for p in parents)==1 and
                sum(e[0]==region for e in entries)==1 and
                not any(r[0] in protected and overlaps(region,rect(r)) for r in rows) and
                not any(r[5] in {50004,50006,50026} and overlaps(region,rect(r)) and
                        not contains(region,rect(r)) for r in rows))
        # PII-free diagnostics distinguish structural conflicts from missing
        # scoped provider proof. Never log the Name, any raw values or sender.
        child_summary=[]
        for child in children:
            evidence=edits.get(child[0],{});observed=values(evidence)
            headers=[r for r in rows if r[5]==50020 and contains(region,rect(r)) and
                     r[1]==child[1] and r[2]+r[4]<=child[2]]
            child_summary.append({"rect":rect(child),"proof":evidence.get("proof") in _READONLY_EDIT_PROOFS,
                                  "value":_text_valid(evidence.get("value")),"text":_text_valid(evidence.get("text")),
                                  "values":len(observed),"conflict":conflicted(child[0]),"headers":len(headers),
                                  "matches_parent":observed=={body},
                                  "matches_suffix":len(observed)==1 and body.endswith(", "+next(iter(observed)))})
        times=[r for r in rows if r[5]==50020 and r[0]!=idx and contains(region,rect(r)) and
               stamp is not None and names.get(r[0],{}).get("name")==label[stamp.start()+2:]]
        time_evidence=[]
        for node in times:
            ti,_,ty,tw,th,*_=node
            time_entry=names[ti];literal_time=time_entry.get("name")
            time_scope=(ti in raw and ti not in protected and time_entry.get("status")=="read" and
                        time_entry.get("source") in {"uia_current_name","uia_name_property"})
            time_consistent=not conflicted(ti) and values(text_reads.get(ti,{}))<={literal_time}
            time_geometry=(10<=tw<=110 and 6<=th<=44 and 0<=region[3]-(ty+th)<=24)
            time_evidence.append({"rect":rect(node),"scope":time_scope,"consistent":time_consistent,"geometry":time_geometry})
        # Some visible Qt rows expose a complete parent Name and an actual
        # timestamp Text but no Edit at all. One independently scoped time
        # node beside the lower row edge can corroborate the row association
        # for literal display only, never identify a body or its direction.
        childless_time=(not children and not groups and not images and _text_valid(body) and
                        not _DATE_SEPARATOR.match(label) and len(time_evidence)==1 and
                        all(time_evidence[0][k] for k in ("scope","consistent","geometry")))
        summary.append({"rect":region,"direction":direction,"parent_scope":scope_ok,"visible":visible,
                        "unique":unique,"groups":len(groups),"images":len(images),"times":len(times),
                        "time_evidence":time_evidence,"childless_time_proof":childless_time,"children":child_summary})
        narrow_edit=any(8<=r[3]<=width*.75 and r[4]>=8 for r in children)
        if scope_ok and visible and unique and (narrow_edit or childless_time):
            candidates[region]=(label,entry.get("source"))
    if summary:
        print("KAKAO_VISIBLE_BUBBLES display_unresolved_structure",{"boundary":boundary,"rows":summary},flush=True)
    return candidates


def _capture_parent_observation(hybrid,focus,authorize,geo,deadline,*,read_only_composites=False,include_photos=False):
    """One exact native parent-row observation, without OCR or scrolling.

    This is a visible viewport receipt only. It cannot, by itself, prove
    that the scrollbar is at the newest message for sending.
    """
    if time.monotonic()>=deadline-2:
        return None
    frames=[]
    covered=[]
    def check_stack():
        # A foreground room may still be partially covered by a topmost
        # client. Avoid persisting even a stable overlay in a thumbnail.
        from app.desktop.window_switch import _stacking
        try:
            stack=_stacking()
            above=stack[stack.index(focus.window)+1:]
            if len(above)>8:
                return False
            for xid in above:
                g=hybrid.desktop.window_geometry(xid)
                covered.append((g["x"],g["y"],g["width"],g["height"]))
            return True
        except (DesktopError,ValueError,OSError,KeyError):
            return False
    collect=include_photos and read_only_composites and check_stack()
    try:
        snapshot=accessibility_overlay.inspect(authorize,hybrid.desktop,
          **({"room_frames":frames} if collect else {}),
          include_names=True,native_context=True,scope="room",read_bubbles=True,
          allow_unpainted_read=True,provider_diagnostics=True,
          native_timeout=min(5 if read_only_composites else 3,max(.1,deadline-time.monotonic()-1)))
    except DesktopCommandError as exc:
        if exc.returncode in (32,39):
            raise BubbleReadError("visible_bubbles_window_changed") from None
        if read_only_composites:
            print("KAKAO_VISIBLE_BUBBLES parent_read_unavailable",exc.kind,flush=True)
        return None
    except DesktopError as exc:
        if str(exc) in {"accessibility_window_changed","accessibility_room_not_active",
                        "accessibility_context_binding_unverified","accessibility_room_context_unverified"}:
            raise BubbleReadError("visible_bubbles_window_changed") from None
        if read_only_composites:
            print("KAKAO_VISIBLE_BUBBLES parent_read_unavailable scoped_provider",flush=True)
        return None
    except ValueError:
        # The legacy reader remains an independent, exact-window source.
        if read_only_composites:
            print("KAKAO_VISIBLE_BUBBLES parent_read_unavailable invalid_tree_schema",flush=True)
        return None
    hybrid._guard_room(focus,authorize)
    if (snapshot.get("_native_room_focus")!=focus or
        snapshot.get("context_binding",{}).get("x11_window")!=focus.window or
        tuple(snapshot.get("window_identity",{}).get("x11",{}).get("rect",()))!=geo):
        raise BubbleReadError("visible_bubbles_window_changed")
    media=_media_entries(snapshot)
    if frames and media and not check_stack():
        frames.clear()
    if not (include_photos and read_only_composites):
        media=[item for item in media if item[3]=="photo"]
    media_regions={item[0] for item in media}
    metadata={}
    if read_only_composites:
        entries,composite_count=read_current_visible_bubbles(snapshot,metadata)
    else:
        entries,composite_count=_resolve_parent_rows(snapshot,metadata,allow_composites=False)
    entries=[entry for entry in entries if entry[0] not in media_regions]
    display_conflict=read_only_composites and any(e[4]=="provider_conflict" for e in entries)
    raw_candidates=_raw_display_candidates(snapshot,entries) if display_conflict else {}
    if not media and not composite_count and not raw_candidates and (not entries or not any(e[4]=="read" for e in entries)):
        return None
    items=[];regions=[]
    conflict=False
    for region,direction,text,source,status,_ in entries:
        if direction is None:
            conflict=True
            if not read_only_composites:
                continue
        items.append({"direction":direction,"source":source,"status":status,"text":text,
                      "ocr_score":None,"ocr_profile":None,**metadata.get(region,{})})
        regions.append(region)
    if include_photos and read_only_composites:
        budget=4*1024*1024
        for region,box,direction,kind,stamp in reversed(media[-MAX_ROWS:]):
            photo={"direction":direction,"status":kind,"timestamp":stamp}
            ox,oy=snapshot["bounds"][:2]
            visible=not any(l<ox+box[2] and ox+box[0]<l+w and t<oy+box[3] and oy+box[1]<t+h
                            for l,t,w,h in covered)
            data=_photo_preview(snapshot,frames,box) if kind=="photo" and visible and budget>0 else None
            if data and len(data)<=budget:
                photo["preview_png"]=data
                budget-=len(data)
            regions.append(region)
            items.append(photo)
        ordered=sorted(zip(regions,items),key=lambda pair:pair[0][1])
        regions=[r for r,_ in ordered]
        items=[item for _,item in ordered]
    limited=len(items)>MAX_ROWS
    items=items[-MAX_ROWS:];regions=regions[-MAX_ROWS:]
    read_count=sum(i["status"]=="read" for i in items)
    # There may be clipped messages elsewhere on the viewport; the receipt
    # never asserts every conversation message has been read.
    authorize()
    hybrid._guard_room(focus,authorize)
    print("KAKAO_VISIBLE_BUBBLES parent_rows count",len(items),"read",read_count,
          "unresolved_text",len(items)-read_count,"statuses",dict(Counter(i["status"] for i in items)),
          "unresolved_by_direction",dict(Counter(i["direction"] for i in items if i["status"]!="read")),
          "media",len(media),"ambiguous",conflict,"limited",limited,
          "composite_candidates",composite_count,"frame_stable",snapshot.get("frame_stable"),flush=True)
    known_media_only=bool(media) and not entries
    result={"room_name":focus.title,
            "state":("no_detected_text" if known_media_only else
                      "read" if read_count==len(items) and not conflict and not limited and not media else "partial"),
            "items":items,"clipped":conflict,"limited":limited,
            "surface":"uia_media_rows" if known_media_only else "uia_parent_rows",
            "clipped_or_limited":conflict or limited}
    if media:
        result["media_count"]=len(media)
    if read_only_composites:
        result["unclassified_count"]=sum(i["direction"] is None for i in items)
    return _ParentObservation(result,regions,raw_candidates,_parent_native_binding(snapshot) if read_only_composites else None,snapshot.get("frame_stable"))


def capture_parent_rows(hybrid,focus,authorize,geo,deadline,*,read_only_composites=False,include_photos=False):
    """Strict action callers sample once. Explicit display may re-read once."""
    first=_capture_parent_observation(hybrid,focus,authorize,geo,deadline,read_only_composites=read_only_composites,include_photos=include_photos)
    if first is None:
        return None
    if (not read_only_composites or first.binding is None or
            not any(i["status"]=="provider_conflict" for i in first.result["items"]) or
            deadline-time.monotonic()<4):
        return first.result
    # A repaint does not invalidate an independent native Name/Value, but a
    # conflicting projection deserves a fresh measurement of exactly the
    # same active room. No resize, scroll, key or pixel/text guess here.
    authorize();hybrid._guard_room(focus,authorize)
    time.sleep(.25)
    second=_capture_parent_observation(hybrid,focus,authorize,geo,deadline,read_only_composites=True,include_photos=include_photos)
    if second is None:
        authorize();hybrid._guard_room(focus,authorize)
        return first.result
    if second.binding!=first.binding:
        raise BubbleReadError("visible_bubbles_window_changed")
    # Do not merge text from old rows. Only expose a literal, still unresolved
    # Name when the current scoped parent repeats exactly; it remains partial,
    # has no reconstructed body/time/sender and is never a send receipt.
    raw_count=0
    for item,region in zip(second.result["items"],second.regions):
        raw=second.raw_names.get(region)
        if item["status"]=="provider_conflict" and raw is not None and first.raw_names.get(region)==raw:
            item["raw_parent_name"]=raw[0]
            raw_count+=1
    print("KAKAO_VISIBLE_BUBBLES display_retry",{"first_frame_stable":first.frame_stable,
          "fresh_frame_stable":second.frame_stable,"fresh_read":sum(i["status"]=="read" for i in second.result["items"]),
          "raw_repeat":raw_count},flush=True)
    return second.result


def existing_room_structure_evidence(result,expected_room):
    """Classify a fresh internal capture as chat structure, never text proof.

    Used only after an exact existing-window candidate has been explicitly
    confirmed, activated and rebound through the server's native guard.
    A literal reread UIA parent Name or positively scoped media row can
    corroborate actual conversation *structure* even if no complete
    message body is known. Neither grants a write capability, converts
    a conflicted row into a parsed message, or bypasses later room/paint
    and kind checks. Do not accept arbitrary client-supplied results.
    """
    if (not isinstance(result,dict) or result.get("room_name")!=expected_room or
            result.get("state") not in {"read","partial","no_detected_text"}):
        return None
    items=result.get("items")
    if not isinstance(items,list) or len(items)>MAX_ROWS or any(not isinstance(i,dict) for i in items):
        return None
    surface=result.get("surface")
    for item in items:
        if item.get("direction") not in {"incoming","outgoing"}:
            continue
        if (item.get("status")=="read" and item.get("source") in {"uia","msaa"} and
                _text_valid(item.get("text"))):
            return "readable_native_item"
        if surface in {"uia_parent_rows","uia_media_rows"} and item.get("status") in {"photo","video","file"}:
            return "scoped_media_row"
    # Only the native parent-row display path issues this structural
    # projection. A visually detected box, unknown provider or arbitrary
    # conflicting Name without the independently repeated raw receipt is
    # not a valid identity witness for an unlinked existing window.
    unclassified=result.get("unclassified_count")
    if (surface not in {"uia_parent_rows","uia_media_rows"} or
            type(unclassified) is not int or unclassified!=sum(i.get("direction") is None for i in items)):
        return None
    if surface=="uia_parent_rows" and result["state"]=="partial":
        for item in items:
            literal=item.get("raw_parent_name")
            if (item.get("direction") not in {"incoming","outgoing"} or
                    item.get("status")!="provider_conflict" or item.get("text") is not None or
                    item.get("source") is not None or not _text_valid(literal)):
                continue
            stamp=_PARENT_TIME.search(literal)
            if stamp and _text_valid(literal[:stamp.start()]):
                # capture_parent_rows publishes this actual Name ONLY
                # when the same region/native binding and complete literal
                # repeat across independent scoped UIA observations.
                return "repeated_scoped_parent"
    media=result.get("media_count")
    if (type(media) is int and 1<=media<=MAX_ROWS and
            (surface=="uia_media_rows" and result["state"]=="no_detected_text" and not items or
             surface=="uia_parent_rows" and result["state"]=="partial" and items)):
        # _media_entries has independently checked the scoped media
        # Group, parent Name, terminal time, direction and nonambiguity.
        # In the no-photo capture, media_count need not imply returned
        # image data or a parsed text item.
        return "scoped_media_row"
    return None


def native_display_evidence(hybrid,focus,authorize):
    """Repeat exact native history evidence without changing or painting the room.

    This is a private positive display-only witness, not an opened/painted
    or writable-room receipt. Both snapshots must refer to the same active
    X11/HWND/process and geometry; one literally repeated, independently
    scoped native message region is sufficient. No pixel text recognition,
    resize, sender/body guessing, or retention/replay outside this call.
    """
    deadline=time.monotonic()+8
    try:
        with desktop_transaction(timeout=3):
            prior=_late_render_target(hybrid,focus,authorize)
            if prior is None:
                return None
            _,geo=_owned_geometry(hybrid,focus,authorize)
            if prior.rect!=geo:
                return None
            expected=(focus.window,prior.native.hwnd,prior.native.pid,prior.native.rect)
            def observe():
                if deadline-time.monotonic()<2 or _late_render_target(hybrid,focus,authorize)!=prior:
                    return None
                sample=_capture_parent_observation(hybrid,focus,authorize,geo,deadline,
                                                   read_only_composites=True,include_photos=False)
                if sample is None or sample.binding!=expected or _late_render_target(hybrid,focus,authorize)!=prior:
                    return None
                return sample
            first=observe()
            if first is None:
                return None
            time.sleep(.15)
            second=observe()
            if second is None:
                return None
            def evidence(sample):
                found={}
                for region,item in zip(sample.regions,sample.result["items"]):
                    if item.get("direction") not in {"incoming","outgoing"}:
                        continue
                    if (item.get("status")=="read" and item.get("source") in {"uia","msaa"}
                            and _text_valid(item.get("text"))):
                        key=("readable_native_item",region,item["direction"],item["source"],
                             item["text"],item.get("timestamp"))
                    elif (item.get("status")=="provider_conflict" and item.get("text") is None
                            and item.get("source") is None and region in sample.raw_names):
                        literal,source=sample.raw_names[region]
                        stamp=_PARENT_TIME.search(literal) if _text_valid(literal) else None
                        if stamp is None or not _text_valid(literal[:stamp.start()]):
                            continue
                        key=("repeated_scoped_parent",region,item["direction"],source,literal)
                    else:
                        continue
                    found[region]=key
                return found
            a,b=evidence(first),evidence(second)
            for region,key in a.items():
                if b.get(region)==key:
                    authorize()
                    hybrid._guard_room(focus,authorize)
                    print("KAKAO_ROOM_OPEN native_display_only",key[0],flush=True)
                    return key[0]
    except (DesktopError,NamedChatError,OSError,ValueError,TypeError,KeyError):
        authorize()
    return None


def _scoped_edit_text(hybrid,focus,authorize,geo,origin,boxes,deadline,*,history_only=False,parent_rows=False):
    """Match independently proved visible read-only Edit values to one box.

    Active-window probe is read-only. A rectangle and direction come only
    from the currently rendered conversation; no composer or masked node
    can become a bubble. Conflicting representations are not OCR candidates.
    """
    if time.monotonic()>=deadline-2:
        return {},set()
    try:
        snapshot=accessibility_overlay.inspect(authorize,hybrid.desktop,
            include_names=True,native_context=True,scope="room",read_bubbles=True,
            # The surrounding capture checks the exact history crop before
            # and after this read. A repaint elsewhere (e.g. caret/header)
            # must not discard independently bound read-only Edit values.
            allow_unpainted_read=True,
            **({"provider_diagnostics":True} if history_only or parent_rows else {}),
            native_timeout=min(3,max(.1,deadline-time.monotonic()-1)))
    except DesktopCommandError as exc:
        if exc.returncode in (32,39):
            raise BubbleReadError("visible_bubbles_window_changed") from None
        return {},set()
    except DesktopError as exc:
        if str(exc) in {"accessibility_window_changed","accessibility_room_not_active",
                        "accessibility_context_binding_unverified","accessibility_room_context_unverified"}:
            raise BubbleReadError("visible_bubbles_window_changed") from None
        return {},set()
    except ValueError:
        if not history_only:
            raise  # preserve strict send-proof error behavior
        # Malformed or contradictory native diagnostic data is neither provider
        # absence nor success. Preserve the explicit schema error and never
        # proceed to another source using this failed room snapshot.
        raise BubbleReadError("visible_bubbles_native_invalid") from None
    hybrid._guard_room(focus,authorize)
    if (snapshot.get("_native_room_focus")!=focus or
            snapshot.get("context_binding",{}).get("x11_window")!=focus.window or
            tuple(snapshot.get("window_identity",{}).get("x11",{}).get("rect",()))!=geo):
        raise BubbleReadError("visible_bubbles_window_changed")
    ox,oy=origin
    bounds=snapshot["bounds"]
    rows={r[0]:r for r in snapshot["rows"]}
    matched={}
    conflicts=set()
    reads=list(snapshot.get("room_bubble_reads",[]))
    diagnostics={}
    if history_only:
        reads.extend(snapshot.get("room_text_reads",[]))
        diagnostics={item["id"]:item["sources"] for item in snapshot.get("room_provider_diagnostics",[])}
    for read in reads:
        row=rows[read["id"]]
        x,y,w,h=row[1:5]
        l,t=x+bounds[0]-ox,y+bounds[1]-oy
        r,b=l+w,t+h
        candidates=[i for i,box in enumerate(boxes)
                    if box.rect[0]<=l<r<=box.rect[2] and box.rect[1]<=t<b<=box.rect[3]]
        if len(candidates)!=1:
            continue
        i=candidates[0]
        values={read[key] for key in ("name","value","text") if _text_valid(read[key])}
        sources=diagnostics.get(read["id"],{})
        provider_conflict=any(source["status"]=="conflict" for source in sources.values())
        if len(values)>1 or i in matched or provider_conflict:
            conflicts.add(i); matched.pop(i,None)
        elif len(values)==1 and i not in conflicts:
            source="uia"
            if history_only and sources and not any(key.startswith("uia_") and item["status"]=="read"
                                                      for key,item in sources.items()):
                if any(key.startswith(("legacy_","msaa_")) and item["status"]=="read"
                       for key,item in sources.items()):
                    source="msaa"
            matched[i]=(source,values.pop())
    # The same exact-root parent row can provide the text for a previously
    # proven bubble box even when its individual Edit has no getter.
    for _,direction,text,source,status,child in _parent_entries(snapshot):
        if child is None:
            continue
        l,t,r,b=(child[0]+bounds[0]-ox,child[1]+bounds[1]-oy,
                 child[2]+bounds[0]-ox,child[3]+bounds[1]-oy)
        hits=[i for i,box in enumerate(boxes) if box.rect[0]<=l<r<=box.rect[2] and
              box.rect[1]<=t<b<=box.rect[3] and
              direction==("incoming" if box.side=="left" else "outgoing")]
        if len(hits)!=1:
            continue
        i=hits[0]
        if status=="provider_conflict" or (status=="read" and i in matched and matched[i][1]!=text):
            conflicts.add(i);matched.pop(i,None)
        elif status=="read" and i not in matched and i not in conflicts:
            matched[i]=(source,text)
    return matched,conflicts


def _clipped_fragment_text(hybrid,focus,authorize,geo,origin,fragments,deadline):
    """Two exact native visible-range receipts; only within a rendered fragment."""
    def sample():
        if deadline-time.monotonic()<2:
            return None
        try:
            snapshot=accessibility_overlay.inspect(authorize,hybrid.desktop,include_names=True,
                    native_context=True,scope="room",read_bubbles=True,allow_unpainted_read=True,
                    provider_diagnostics=True,native_timeout=min(3,max(.1,deadline-time.monotonic()-1)))
        except (DesktopError,ValueError):
            return None
        hybrid._guard_room(focus,authorize)
        binding=_parent_native_binding(snapshot)
        if (snapshot.get("_native_room_focus")!=focus or binding is None or binding[0]!=focus.window or
                tuple(snapshot.get("window_identity",{}).get("x11",{}).get("rect",()))!=geo):
            raise BubbleReadError("visible_bubbles_window_changed")
        candidates={}
        for record in snapshot.get("_clipped_history",[]):
            if record.get("state")!="visible_text_range" or not _text_valid(record.get("text")):
                continue
            nx,ny,*_=record["native_bounds"]
            x,y,w,h=record["visible"]
            l,t,r,b=x+nx-origin[0],y+ny-origin[1],x+nx-origin[0]+w,y+ny-origin[1]+h
            # The portion above our conservative crop is not proof of a
            # different message. Require exact horizontal and lower body
            # containment in the *one* rendered clipped yellow fragment.
            hits=[i for i,(fl,ft,fr,fb) in enumerate(fragments)
                  if fl<=l<r<=fr and t<=ft<b<=fb and b-ft>=8]
            if len(hits)==1:
                candidates.setdefault(hits[0],[]).append(record)
        return binding,candidates
    first=sample()
    if first is None or not first[1]:
        return {}
    second=sample()
    if second is None:
        return {}
    if first[0]!=second[0]:
        raise BubbleReadError("visible_bubbles_window_changed")
    # A repeated exact visible-range literal may be shown as partial text;
    # no reconstruction of any missing prefix/suffix, no send verification.
    return {idx:records[0]["text"] for idx,records in second[1].items()
            if len(records)==1 and first[1].get(idx)==records}


def _capture_once(hybrid,focus,authorize,deadline,*,binding=None,include_photos=False):
    # A verified size change invalidates all old pixel/box coordinates.
    # The caller passes the newly sampled exact room and geometry after
    # each change; the capture itself still revalidates before every frame.
    shell,geo=_owned_geometry(hybrid,focus,authorize) if binding is None else binding
    x,y,w,h=geo
    bounds=(x,y,x+w,y+h)
    native_rows=capture_parent_rows(hybrid,focus,authorize,geo,deadline,read_only_composites=True,include_photos=include_photos)
    if native_rows is not None:
        return native_rows

    def frame():
        if time.monotonic() >= deadline:
            raise BubbleReadError("visible_bubbles_time_budget")
        return _owned_frame(hybrid,focus,authorize,shell,geo)

    first, second = frame(), frame()
    rect = _bounds(first)
    if _bounds(second) != rect:
        raise BubbleReadError("visible_bubbles_frame_changed")
    page = second.crop(rect)
    if not _same(first.crop(rect),page):
        raise BubbleReadError("visible_bubbles_frame_changed")
    # Segmentation establishes box coordinates and direction only. Text
    # recognition is exclusively the active native accessibility tree.
    details={}
    boxes,_=chat_ocr._bubble_boxes(page,history=True,visible_only=True,details=details)
    clipped=details["clipped"]
    fragments=details["clipped_top_outgoing"]
    limited=details["found"]+len(fragments)>MAX_ROWS
    boxes=boxes[-MAX_ROWS:]
    surface=("detected_shapes" if boxes else
             "clipped_visible_shapes" if fragments else _surface_without_boxes(page))
    origin=(x+rect[0],y+rect[1])
    answers,conflicts,provider={},set(),"not_run_no_boxes"
    if boxes:
        answers,conflicts=_scoped_edit_text(hybrid,focus,authorize,geo,origin,boxes,deadline,history_only=True)
        missing=[i for i in range(len(boxes)) if i not in answers and i not in conflicts]
        if missing:
            # Older provider exposes static Text UIA/MSAA Name instead of
            # read-only Edit. Query only still-unresolved scoped boxes.
            extra,ambiguous,provider=_native_text(focus.title,bounds,origin,[boxes[i] for i in missing],
                                                      deadline,expected_xid=focus.window,history_only=True)
            answers.update({missing[i]:value for i,value in extra.items()})
            conflicts.update(missing[i] for i in ambiguous)
        else:
            provider="scoped_edit"
    items=[]
    counts=Counter()
    for i,box in enumerate(boxes):
        direction="incoming" if box.side=="left" else "outgoing"
        source,body=answers.get(i,(None,None))
        status="read" if source else ("provider_conflict" if i in conflicts else "provider_unavailable")
        counts[source or status]+=1
        items.append({"direction":direction,"source":source,"status":status,"text":body,
                      "ocr_score":None,"ocr_profile":None})
    # Fragments are always top-clipped. A repeated exact native visible
    # range can be displayed literally, without claiming a full body.
    # Never associate independent link-card Edit values with missing text.
    if fragments:
        clipped_reads=_clipped_fragment_text(hybrid,focus,authorize,geo,origin,fragments,deadline)
        placeholders=[{"direction":"outgoing","source":None,
                       "status":"provider_conflict" if i in clipped_reads else "provider_unavailable",
                       "text":None,"ocr_score":None,"ocr_profile":None,
                       **({"raw_parent_name":clipped_reads[i]} if i in clipped_reads else {})}
                      for i,_ in enumerate(fragments)]
        items=(placeholders+items)[-MAX_ROWS:]
        counts=Counter(item["source"] or item["status"] for item in items)
    last = frame()
    if _bounds(last) != rect or not _same(last.crop(rect),page):
        raise BubbleReadError("visible_bubbles_frame_changed")
    authorize()
    read_count=sum(counts[s] for s in ("uia","msaa"))
    print("KAKAO_VISIBLE_BUBBLES",provider,"surface",surface,"count",len(items),
          "uia",counts["uia"],"msaa",counts["msaa"],"unread",len(items)-read_count,
          "clipped",clipped,"limited",limited,flush=True)
    return {"room_name":focus.title,
            "state":"no_detected_text" if not items else
                ("partial" if read_count<len(items) or clipped or limited else "read"),
            "items":items,"clipped":clipped,"limited":limited,"surface":surface,
            "clipped_or_limited":clipped or limited}


def capture(hybrid, expected_room, authorize, *, expected_focus=None,include_photos=False):
    """A read-only history request must not change the native window size.

    The explicit Open workflow owns its one guarded paint recovery. History
    GET/diagnostic reads already prefer exact scoped UIA parent text and use
    stable visible geometry only as a separate native-text fallback. A
    visible but unreadable box is a legitimate partial result, not authority
    to maximize a room. At most one passive same-incarnation retry is allowed
    for an unpainted/changed sample; no old text or geometry is reused.
    """
    deadline=time.monotonic()+MAX_SECONDS
    with desktop_transaction(timeout=3):
        authorize()
        focus=current_focus()
        if focus.title!=expected_room or (expected_focus is not None and focus!=expected_focus):
            raise BubbleReadError("visible_bubbles_room_changed")
        binding=_owned_geometry(hybrid,focus,authorize)
        _,geo=binding
        failure=None
        try:
            result=_capture_once(hybrid,focus,authorize,deadline,binding=binding,include_photos=include_photos)
        except BubbleReadError as exc:
            if str(exc) not in {"visible_bubbles_boundary_unverified","visible_bubbles_frame_changed"}:
                raise
            failure=exc
            result=None
        # Do not discard a positively observed unresolved visible bubble or
        # a known media-only row to chase a better count at a different size.
        known_media_only=(result is not None and result.get("surface")=="uia_media_rows" and
                          result.get("media_count",0)>0)
        if result is not None and (result["state"]!="no_detected_text" or known_media_only):
            return result
        prior=_late_render_target(hybrid,focus,authorize) if deadline-time.monotonic()>=4 else None
        if prior is None:
            if failure is not None:
                raise failure
            return result
        if prior.rect!=geo:
            raise BubbleReadError("visible_bubbles_window_changed")
        time.sleep(.25)
        if _late_render_target(hybrid,focus,authorize)!=prior:
            raise BubbleReadError("visible_bubbles_window_changed")
        if deadline-time.monotonic()<3:
            if failure is not None:
                raise failure
            return result
        fresh=_owned_geometry(hybrid,focus,authorize)
        if fresh[1]!=geo:
            raise BubbleReadError("visible_bubbles_window_changed")
        result=_capture_once(hybrid,focus,authorize,deadline,binding=fresh,include_photos=include_photos)
        if _late_render_target(hybrid,focus,authorize)!=prior:
            raise BubbleReadError("visible_bubbles_window_changed")
        print("KAKAO_VISIBLE_BUBBLES passive_retry",result.get("state"),result.get("surface"),
              "count",len(result.get("items",[])),flush=True)
        return result
