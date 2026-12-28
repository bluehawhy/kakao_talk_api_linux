"""Privacy-preserving evidence for a separately authorized, exact direct send.

This helper never scrolls, types, sends, stores or exports captured pixels or
OCR text. Integrators must supply independent, positive bottom-of-history and
direct-room probes; a stationary screenshot is NOT proof of the newest view.
"""
from __future__ import annotations

from dataclasses import dataclass
from difflib import SequenceMatcher
import hashlib
import hmac
import math
import secrets
import time
import unicodedata

from PIL import ImageChops, ImageOps

from app.ocr import chat_ocr
from app.uia.accessibility_overlay import _crop
from app.handler.auto_self_room import _geometry
from app.handler.closed_room_target import Shell
from app.handler.chat_text import normalize_line_endings
from app.desktop.desktop_control import DesktopError, desktop_transaction
from app.history.message_history import history_region, visual_history_region, MAX_HISTORY_VIEW_WIDTH
from app.uia.native_history_bottom import probe_history_bottom
from app.history.visible_bubbles import _scoped_edit_text, _native_text
from app.desktop.window_render import room_surface_state


class SendProofError(DesktopError):
    """Fixed error code, with no OCR content or recipient names."""


# Volatile, process-local key: fingerprints cannot be used as a persistent
# history archive or offline guesses against low-entropy message contents.
_KEY = secrets.token_bytes(32)


@dataclass(frozen=True, repr=False)
class TailProof:
    # Internal only. Never serialize this object in a route result or log.
    focus: object
    geometry: tuple
    sequence: tuple
    latest_outgoing_equal: bool


def _same(a, b):
    return a.size == b.size and ImageChops.difference(a, b).getbbox() is None


def _deadline(deadline):
    if time.monotonic() >= deadline - .10:
        raise SendProofError("send_proof_deadline")


def _frame_signature(page, *, deadline):
    _deadline(deadline)
    if not (chat_ocr.MIN_WIDTH <= page.width <= MAX_HISTORY_VIEW_WIDTH
            and chat_ocr.MIN_HEIGHT <= page.height <= chat_ocr.MAX_HEIGHT
            and page.width * page.height <= chat_ocr.MAX_AREA):
        raise SendProofError("send_history_region_unverified")
    pixels = list(page.resize((12, 16)).convert("RGB").getdata())
    if sum(b > r + 10 and g >= r + 3 and 90 <= r <= 215 for r,g,b in pixels) < 20:
        raise SendProofError("send_history_theme_unverified")
    boxes, incomplete = chat_ocr._bubble_boxes(page, history=True)
    if incomplete or not boxes:
        raise SendProofError("send_history_tail_unverified")
    sequence=[]
    outgoing=None
    for box in boxes:
        crop=page.crop(box.rect).convert("RGB")
        key=hmac.new(_KEY,f"{box.side}:{crop.width}:{crop.height}:".encode()+crop.tobytes(),hashlib.sha256).digest()
        sequence.append((box.side,key))
        if box.side == "right":
            outgoing=box
    if outgoing is None:
        # Earlier outgoing text could be above the visible viewport.
        raise SendProofError("send_history_outgoing_unavailable")
    return tuple(sequence),outgoing


def _read_latest(crop, expected, *, deadline):
    """Read just the newest complete outgoing bubble; no text leaves here."""
    if min(crop.size) <= 6 or not expected or "\n" in expected or "\r" in expected:
        raise SendProofError("send_history_text_unverified")
    expected=unicodedata.normalize("NFC",expected)
    body=crop.crop((3,3,crop.width-3,crop.height-3)).convert("L")
    body=ImageOps.autocontrast(body,cutoff=1).resize((body.width*3,body.height*3))
    reads=[]
    # Different segmentation passes are evidence, not permission to lower
    # OCR confidence or normalize away punctuation/inner whitespace.
    for psm in (6,7):
        _deadline(deadline)
        rows=chat_ocr._read(body,language="kor+eng",psm=psm,origin=(0,0),
                            scale=(3,3),border=16,deadline=min(deadline,time.monotonic()+2))
        words=[w for row in rows for w in row]
        if not words or any(not math.isfinite(w.confidence) or w.confidence<82 for w in words):
            raise SendProofError("send_history_text_unverified")
        text="\n".join(" ".join(w.text for w in row) for row in chat_ocr._reading_order(words))
        reads.append(unicodedata.normalize("NFC",text))
    if reads[0] != reads[1] or not reads[0].strip():
        raise SendProofError("send_history_text_unverified")
    if reads[0] == expected:
        return True
    # Even a unanimous near miss can be OCR noise. Do not send another copy.
    if SequenceMatcher(None,reads[0],expected,autojunk=False).ratio() >= .70:
        raise SendProofError("send_history_text_unverified")
    return False


def capture_tail(hybrid,focus,expected_title,expected_text,authorize,*,
                 direct_probe,deadline,bottom_probe=None):
    """Capture exact-room newest visible tail and compare its latest outbound.

    The room type callback must explicitly confirm a direct room. If no
    custom bottom evidence is provided, use the exact native viewport probe.
    No inferred directness from title, no inferred bottom from wheel no-op.
    """
    _deadline(deadline)
    with desktop_transaction(timeout=min(2,max(.1,deadline-time.monotonic()))):
        def bound():
            _deadline(deadline)
            authorize()
            if focus.title != expected_title:
                raise SendProofError("send_proof_room_changed")
            hybrid._guard_room(focus,authorize)
        bound()
        if direct_probe(focus) is not True:
            raise SendProofError("send_proof_direct_unverified")
        bound()
        data,composer,_=hybrid._snapshot_room(focus,authorize,
                         allow_equivalent=True,allow_missing_composer=True)
        geo=tuple(data["native_geometry"])
        shell=Shell(focus.window,focus.pid,focus.process_start,focus.title,geo[2],geo[3])
        def guard():
            bound()
            if tuple(_geometry(shell))!=geo:
                raise SendProofError("send_proof_geometry_changed")
        def require_bottom():
            guard()
            proved=(bottom_probe(focus,geo) if bottom_probe is not None else
                    probe_history_bottom(hybrid,focus,geo,data,composer,authorize,deadline=deadline))
            if proved is not True:
                raise SendProofError("send_history_bottom_unverified")
            guard()
        def capture():
            guard()
            image=_crop(hybrid.desktop.screenshot_png(timeout=min(1,max(.1,deadline-time.monotonic()))),geo)
            guard()
            if room_surface_state(image)!="rendered":
                raise SendProofError("send_history_surface_unverified")
            return image
        require_bottom()
        first=capture()
        time.sleep(.12)
        second=capture()
        if composer is not None:
            rect=history_region(data,composer)
        else:
            rect=visual_history_region(geo,first,second)
        area=(rect[0]-geo[0],rect[1]-geo[1],rect[2]-geo[0],rect[3]-geo[1])
        a,b=first.crop(area),second.crop(area)
        if not _same(a,b):
            raise SendProofError("send_history_changed")
        sequence,box=_frame_signature(b,deadline=deadline)
        origin=(rect[0],rect[1])
        answers,conflicts=_scoped_edit_text(hybrid,focus,authorize,geo,origin,[box],deadline,parent_rows=True)
        if not answers and not conflicts:
            answers,conflicts,_=_native_text(focus.title,(geo[0],geo[1],geo[0]+geo[2],geo[1]+geo[3]),origin,[box],deadline,expected_xid=focus.window)
        if conflicts or 0 not in answers:
            raise SendProofError("send_history_text_unverified")
        try:
            equal=normalize_line_endings(answers[0][1])==expected_text
        except ValueError:
            raise SendProofError("send_history_text_unverified") from None
        # Keep the proved view unchanged through native reading and final kind check.
        if not _same(b,capture().crop(area)):
            raise SendProofError("send_history_changed")
        if direct_probe(focus) is not True:
            raise SendProofError("send_proof_direct_unverified")
        require_bottom()
        return TailProof(focus,geo,sequence,equal)


def require_same_presend(before, now):
    """No new or swapped conversation after verified preflight."""
    if (before.focus != now.focus or before.geometry != now.geometry
            or before.sequence != now.sequence):
        raise SendProofError("send_history_changed")
    if before.latest_outgoing_equal or now.latest_outgoing_equal:
        return "already_sent"
    return "ready"


def prove_append(before, after, *, composer_empty):
    """Return local outgoing receipt only, not a recipient delivery/read ACK.

    Exactly one new final outgoing bubble, proven by a unique overlapping
    ordered suffix of at least two old bubbles. Former equal outgoing or any
    ambiguous overlap is rejected. Composer clear must be independently proven.
    """
    if (before.focus != after.focus or before.geometry != after.geometry
            or before.latest_outgoing_equal or not after.latest_outgoing_equal
            or composer_empty is not True or not after.sequence
            or after.sequence[-1][0]!="right"):
        raise SendProofError("send_dispatch_unconfirmed")
    old,new=before.sequence,after.sequence
    # A scroll at append can remove the oldest items from the viewport.
    overlaps=[k for k in range(2,min(len(old),len(new)-1)+1)
              if old[-k:]==new[:k]]
    if len(overlaps)!=1 or len(new)!=overlaps[0]+1:
        raise SendProofError("send_dispatch_unconfirmed")
    anchor=old[-overlaps[0]:]
    if sum(old[i:i+len(anchor)]==anchor for i in range(len(old)-len(anchor)+1))!=1:
        raise SendProofError("send_dispatch_unconfirmed")
    return "outgoing_bubble_verified"
