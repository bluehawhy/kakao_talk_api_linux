"""An explicit, volatile read of the already open KakaoTalk text bubbles."""
from __future__ import annotations

import hashlib
import re
from collections import Counter
from io import BytesIO
import json
import math
import time

from PIL import Image, ImageChops, ImageOps

from app import chat_ocr
from app.auto_self_room import _geometry
from app.closed_room_target import Shell
from app.desktop_control import DesktopCommandError, DesktopError, _run, desktop_transaction
from app.internal_draft import current_focus
from app.window_render import chat_surface_edge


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


def _native_text(name, bounds, origin, boxes, deadline):
    """Only send rectangles proved inside the visible conversation crop."""
    remaining = deadline - time.monotonic()
    if not boxes or remaining < 2.5:
        return {}, set(), "unavailable"
    ox, oy = origin
    rects = [bounds] + [(ox+l, oy+t, ox+r, oy+b) for l,t,r,b in (box.rect for box in boxes)]
    spec = ";".join(",".join(str(value) for value in rect) for rect in rects)
    try:
        raw = _run("wine", "/opt/kakao/kakao-accessibility.exe", "read_visible_bubbles", name, spec,
                   timeout=min(3.0, remaining-1.5))
    except DesktopCommandError as e:
        # A concrete Wine owner/geometry rejection is not 'no provider'.
        if e.returncode in (32, 39):
            raise BubbleReadError("visible_bubbles_window_changed") from None
        return {}, set(), "timeout" if e.kind == "timeout" else "unavailable"
    answers, conflicts = parse_native(raw, len(boxes))
    return answers, conflicts, "matched" if answers else ("conflict" if conflicts else "no_scoped_text")


def _profile(body, *, language, psm, scale, deadline, min_word, min_mean):
    """Read one exact in-memory bubble crop, returning a method-free decision."""
    if time.monotonic() >= deadline-.15:
        return None,"time_budget",None
    try:
        rows = chat_ocr._read(body,language=language,psm=psm,origin=(0,0),scale=(scale,scale),border=16,
                              deadline=min(deadline,time.monotonic()+1.2))
    except (DesktopError,OSError,ValueError):
        return None,"ocr_unavailable",None
    words = [w for row in rows or [] for w in row]
    if not words:
        return None,"ocr_no_text",None
    if any(not math.isfinite(w.confidence) or w.confidence < min_word for w in words):
        return None,"ocr_low_confidence",None
    score=sum(w.confidence for w in words)/len(words)
    text="\n".join(" ".join(w.text for w in row) for row in chat_ocr._reading_order(words))
    if score < min_mean or not _text_valid(text) or not any(c.isalnum() for c in text):
        return None,"ocr_low_confidence",None
    return text,"read",round(score,1)


def _ocr_text(crop, *, deadline):
    """Try Korean+English, then agreeing English passes only for short unreads."""
    if time.monotonic() >= deadline-.15:
        return None,"time_budget",None,None
    if min(crop.size) <= 6:
        return None,"unsupported",None,None
    # The pixels remain confined to the proven single bubble. Short English
    # text can be missed when Korean has priority; use two different English
    # segmentation/preprocessing profiles only after the bilingual attempt.
    raw=crop.crop((3,3,crop.width-3,crop.height-3)).convert("L")
    scale=3 if raw.width*raw.height < 100_000 else 2
    body=ImageOps.autocontrast(raw,cutoff=1).resize((raw.width*scale,raw.height*scale),Image.Resampling.LANCZOS)
    text,status,confidence=_profile(body,language="kor+eng",psm=7 if crop.height<=33 else 6,scale=scale,
                                    deadline=deadline,min_word=58,min_mean=72)
    if text is not None:
        return text,status,confidence,"bilingual"
    if crop.height>45 or time.monotonic()>=deadline-.65:
        return None,status,None,None
    a,_,score_a=_profile(body,language="eng",psm=7,scale=scale,deadline=deadline,min_word=72,min_mean=80)
    if not a or not re.fullmatch(r"[\x20-\x7e]+",a) or len(re.findall(r"[A-Za-z]",a))<2:
        return None,status,None,None
    # Distinct processing and segmentation reduce, but do not eliminate,
    # Latin lookalike errors; inconclusive/discordant readings stay unread.
    contrast=ImageOps.autocontrast(raw,cutoff=2)
    contrast=contrast.point(lambda c: 0 if c<146 else 255).resize(body.size,Image.Resampling.NEAREST)
    b,_,score_b=_profile(contrast,language="eng",psm=6,scale=scale,deadline=deadline,
                         min_word=72,min_mean=80)
    if a!=b:
        return None,"ocr_english_disagreement",None,None
    return a,"read",min(score_a,score_b),"english_confirmed"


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


def capture(hybrid, expected_room, authorize):
    """No navigation, focus changes, resize, scrolling, files, or DB writes."""
    deadline = time.monotonic()+MAX_SECONDS
    with desktop_transaction(timeout=3):
        authorize()
        focus = current_focus()
        if focus.title != expected_room:
            raise BubbleReadError("visible_bubbles_room_changed")
        hybrid._guard_room(focus,authorize)
        size = hybrid.desktop.window_geometry(focus.window)
        shell = Shell(focus.window,focus.pid,focus.process_start,focus.title,size["width"],size["height"])
        x,y,w,h = _geometry(shell)
        geo = (x,y,w,h)
        bounds = (x,y,x+w,y+h)
        title_hashes = {hashlib.sha256((focus.title+suffix).encode()).hexdigest() for suffix in ("","\n")}

        def frame():
            if time.monotonic() >= deadline:
                raise BubbleReadError("visible_bubbles_time_budget")
            authorize()
            hybrid._guard_room(focus,authorize)
            if _geometry(shell) != geo:
                raise BubbleReadError("visible_bubbles_window_changed")
            png, actual, context = hybrid.desktop.capture_foreground_png(expected_window_id=focus.window)
            if (context[0] != focus.window or context[1] not in title_hashes or tuple(context[2:]) != geo
                    or tuple(actual) != bounds or _geometry(shell) != geo):
                raise BubbleReadError("visible_bubbles_window_changed")
            hybrid._guard_room(focus,authorize)
            with Image.open(BytesIO(png)) as image:
                if not (0 <= x < x+w <= image.width and 0 <= y < y+h <= image.height):
                    raise BubbleReadError("visible_bubbles_window_changed")
                return image.crop(bounds).convert("RGB")

        first, second = frame(), frame()
        rect = _bounds(first)
        if _bounds(second) != rect:
            raise BubbleReadError("visible_bubbles_frame_changed")
        page = second.crop(rect)
        if not _same(first.crop(rect),page):
            raise BubbleReadError("visible_bubbles_frame_changed")
        # A uniformly blue view can mean Wine did not draw it; 'no detected
        # text bubbles' is deliberately not proof of an empty conversation.
        details={}
        boxes,_=chat_ocr._bubble_boxes(page,history=True,visible_only=True,details=details)
        clipped=details["clipped"]
        limited=details["found"]>MAX_ROWS
        boxes=boxes[-MAX_ROWS:]  # Keep the bottom-most visible rows, in display order.
        surface="detected_shapes" if boxes else _surface_without_boxes(page)
        if boxes:
            answers,conflicts,provider=_native_text(focus.title,bounds,(x+rect[0],y+rect[1]),boxes,deadline)
        else:
            answers,conflicts,provider={},set(),"not_run_no_boxes"
        items=[]
        counts=Counter()
        for i,box in enumerate(boxes):
            direction="incoming" if box.side=="left" else "outgoing"
            source,body=answers.get(i,(None,None))
            score=profile=None
            if source:
                status="read"
            elif i in conflicts:
                status="provider_conflict"
            else:
                # Give lower visible bubbles time even if early OCR rescans
                # stall; preserve display order in the returned list.
                remaining=max(0,deadline-2-time.monotonic())
                row_deadline=time.monotonic()+min(2.8,remaining/(len(boxes)-i))
                body,status,score,profile=_ocr_text(page.crop(box.rect),deadline=row_deadline)
                if body is not None:
                    source="ocr"
            counts[source or status]+=1
            if profile=="english_confirmed":
                counts["english_confirmed"]+=1
            items.append({"direction":direction,"source":source,"status":status,"text":body,
                          "ocr_score":score,"ocr_profile":profile})
        last = frame()
        if _bounds(last) != rect or not _same(last.crop(rect),page):
            raise BubbleReadError("visible_bubbles_frame_changed")
        authorize()
        read_count=sum(counts[s] for s in ("uia","msaa","ocr"))
        print("KAKAO_VISIBLE_BUBBLES",provider,"surface",surface,"count",len(items),
              "uia",counts["uia"],"msaa",counts["msaa"],"ocr",counts["ocr"],
              "english",counts["english_confirmed"],"unread",len(items)-read_count,
              "no_text",counts["ocr_no_text"],"low_score",counts["ocr_low_confidence"],
              "english_conflict",counts["ocr_english_disagreement"],"clipped",clipped,
              "limited",limited,"unanchored",details["unanchored"],flush=True)
        return {"room_name":focus.title,
                "state":"no_detected_text" if not items else
                    ("partial" if read_count<len(items) or clipped or limited else "read"),
                "items":items,"clipped":clipped,"limited":limited,"surface":surface,
                "clipped_or_limited":clipped or limited}
