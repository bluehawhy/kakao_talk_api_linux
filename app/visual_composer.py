"""Guarded fallback for the visible Kakao composer when no Edit is exposed."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac
import time

from app.accessibility_overlay import _crop
from app.auto_self_room import _geometry, _pointer_path
from app.closed_room_target import Shell
from app.desktop_control import DesktopError, _run
from app.internal_draft import Focus, paste_draft
from app.internal_self_test import read_focused_draft
from app.named_chat import NamedChatError
from app.wine_list_previews import _ocr


@dataclass(frozen=True)
class VisualDraft:
    focus: Focus
    geometry: tuple
    local: tuple
    digest: bytes
    viewer: bytes
    expires: float


def _digest(value):
    return hashlib.sha256(value.encode("utf-8")).digest()


def _fail(code="hybrid_composer_unverified"):
    raise NamedChatError(code)


def _band(image,x,y):
    """A wide light composer with a distinct history boundary above it."""
    w,h=image.size
    if not (6<=x<=86 and int(h*.76)<=y<h-30 and w>=260):
        return False
    columns=(w//4,w//2,w*3//4)
    def light(pt):
        v=image.getpixel(pt)
        return min(v)>=232 and max(v)-min(v)<=20
    if not all(light((cx,yy)) for cx in columns for yy in (y,y+9,y+19)):
        return False
    return any(all(not light((cx,yy)) for cx in columns)
               for yy in range(max(0,y-44),max(0,y-5),3))


def _anchor(image):
    w,h=image.size
    area=(3,int(h*.76),min(158,w),h-18)
    if w<260 or h<360:
        return None
    for mode in (11,6,7):
        hits=[]
        for row in _ocr(image,area,psm=mode,language="kor"):
            words=sorted(row,key=lambda q:q.x)
            label="".join("".join(q.text.split()) for q in words)
            if not words or label!="메시지입력" or min(q.confidence for q in words)<45:
                continue
            q=words[0]
            if _band(image,q.x,q.y):
                hits.append((q.x,q.y))
        if len(hits)>1:
            return None
        if len(hits)==1:
            return hits[0]
    return None


class VisualComposer:
    def __init__(self,hybrid):
        self.hybrid=hybrid
        self.desktop=hybrid.desktop

    def _geometry(self,focus,authorize):
        self.hybrid._guard_room(focus,authorize)
        size=self.desktop.window_geometry(focus.window)
        shell=Shell(focus.window,focus.pid,focus.process_start,focus.title,size["width"],size["height"])
        return _geometry(shell)

    def _ensure(self,focus,geometry,local,authorize):
        if self._geometry(focus,authorize)!=geometry:
            _fail("hybrid_window_geometry_changed")
        if not _band(_crop(self.desktop.screenshot_png(),geometry),*local):
            _fail("hybrid_composer_unverified")
        self.hybrid._guard_room(focus,authorize)

    def _click(self,focus,geometry,local,authorize):
        self._ensure(focus,geometry,local,authorize)
        point=(geometry[0]+local[0]+4,geometry[1]+local[1]+7)
        _run("xdotool","mousemove",str(point[0]),str(point[1]),timeout=1)
        actual,path=_pointer_path()
        if actual!=point or focus.window not in path:
            _fail()
        self._ensure(focus,geometry,local,authorize)
        self.desktop.click(*point)
        self._ensure(focus,geometry,local,authorize)

    def draft(self,focus,text,viewer,authorize):
        geometry=self._geometry(focus,authorize)
        first=_anchor(_crop(self.desktop.screenshot_png(),geometry))
        if first is None or self._geometry(focus,authorize)!=geometry:
            _fail()
        second=_anchor(_crop(self.desktop.screenshot_png(),geometry))
        if second is None or max(abs(a-b) for a,b in zip(first,second))>3:
            _fail("hybrid_frame_changed")
        self._click(focus,geometry,second,authorize)
        paste_draft(text,window_id=focus.window,expected_title=focus.title)
        proof=VisualDraft(focus,geometry,second,_digest(text),_digest(viewer),time.monotonic()+180)
        self.verify(proof,focus,viewer,authorize)
        print("KAKAO_VISUAL_COMPOSER draft_verified",flush=True)
        return proof

    def verify(self,proof,focus,viewer,authorize):
        if (time.monotonic()>=proof.expires or proof.focus!=focus or
                not hmac.compare_digest(proof.viewer,_digest(viewer))):
            _fail("current_draft_unverified")
        self._click(focus,proof.geometry,proof.local,authorize)
        try:
            observed=read_focused_draft(focus)
        except DesktopError:
            _fail("current_draft_unverified")
        if not hmac.compare_digest(_digest(observed),proof.digest):
            _fail("current_draft_unverified")
        self._ensure(focus,proof.geometry,proof.local,authorize)

    def dispatch(self,proof,focus,authorize):
        self._ensure(focus,proof.geometry,proof.local,authorize)
        point=(proof.geometry[0]+proof.local[0]+4,proof.geometry[1]+proof.local[1]+7)
        actual,path=_pointer_path()
        if actual!=point or focus.window not in path:
            _fail("current_draft_unverified")
        self.hybrid._guard_room(focus,authorize)
        self.desktop.press("Return")
