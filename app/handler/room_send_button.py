"""Single, physically corroborated Kakao Send action for a proven native draft."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import re

from PIL import Image, ImageChops

from app.uia.accessibility_overlay import _crop
from app.desktop.desktop_control import DesktopCommandError, DesktopError, _run
from app.handler.hybrid_room import _rect
from app.handler.named_chat import NamedChatError
from app.history.wine_list_previews import _ocr


@dataclass(frozen=True)
class SendPlan:
    mode: str
    editor: tuple[int,int,int,int]
    button: tuple[int,int,int,int]
    geometry: tuple[int,int,int,int]
    pixels: Image.Image | None


_UIA_MODES={"uia":"invoke_room_send_button","uia_legacy":"legacy_room_send_button",
            "uia_point":"click_uia_room_send_button"}
_BUTTON_REASONS={"uia_button_name_unavailable","uia_button_enabled_unavailable",
                 "uia_button_name_conflict","uia_button_zone_missing","uia_point_unverified",
                 "uia_transport_changed","uia_point_root_unverified","uia_point_competing_button",
                 "uia_point_relation_unverified","uia_point_input_busy"}


def _reject(reason):
    print("KAKAO_CURRENT_SEND button_blocked",reason,flush=True)
    suffix="_"+reason if reason in _BUTTON_REASONS else ""
    raise NamedChatError("current_send_button_unverified"+suffix)


def _rect_at(data,row):
    x,y,_,_=data["bounds"]
    l,t,r,b=_rect(row)
    return x+l,y+t,x+r,y+b


def _encoded(bounds):
    return ",".join(map(str,bounds))


def _yellow_boxes(image,editor):
    # Restrict the search to the editor's lower-right corner, away from
    # yellow outgoing bubbles higher in the same Kakao chat. A disabled
    # gray button never passes the active-color check.
    w,h=image.size
    left=max(editor[0],w-156)
    top=max(editor[1]-4,h-88)
    pixels=image.load()
    targets=set()
    for y in range(max(0,top),h):
        for x in range(max(0,left),w):
            r,g,b=pixels[x,y]
            if r>=234 and g>=187 and r-b>=90 and g-b>=75:
                targets.add((x,y))
    boxes=[]
    while targets:
        first=targets.pop()
        queue=deque([first])
        l=t=r=b=None
        count=0
        while queue:
            x,y=queue.popleft()
            l=x if l is None else min(l,x)
            t=y if t is None else min(t,y)
            r=x+1 if r is None else max(r,x+1)
            b=y+1 if b is None else max(b,y+1)
            count+=1
            for pt in ((x-1,y),(x+1,y),(x,y-1),(x,y+1)):
                if pt in targets:
                    targets.remove(pt)
                    queue.append(pt)
        width,height=r-l,b-t
        if (28<=width<=104 and 17<=height<=52 and 0<=w-r<=36 and 0<=h-b<=38 and
                count*100>=width*height*65):
            boxes.append((l,t,r,b))
    return boxes


def _exact_label(image,button):
    l,t,r,b=button
    area=(l+3,t+2,r-3,b-2)
    for mode,lang in ((7,"kor"),(7,"eng"),(11,"kor")):
        rows=[row for row in _ocr(image,area,psm=mode,language=lang) if row]
        if len(rows)!=1 or min(q.confidence for q in rows[0])<55:
            continue
        label="".join("".join(q.text.split()) for q in sorted(rows[0],key=lambda q:q.x))
        if label in {"전송","Send"}:
            return True
    return False


def _local(box,geometry):
    x,y,_,_=geometry
    l,t,r,b=box
    return l-x,t-y,r-x,b-y


def _failure(exc):
    if exc.kind=="timeout":
        return "timeout"
    return {
        80:"uia_not_exposed",81:"ambiguous",82:"inactive",
        83:"target_changed",84:"action_unknown",85:"composer_focus",
        86:"uia_button_name_unavailable",87:"uia_button_enabled_unavailable",
        89:"uia_button_name_conflict",97:"uia_button_zone_missing",
        98:"uia_point_unverified",99:"uia_transport_changed",
        100:"uia_point_root_unverified",101:"uia_point_competing_button",
        102:"uia_point_relation_unverified",103:"uia_point_input_busy",
    }.get(exc.returncode,"helper")


class RoomSendButton:
    def __init__(self,hybrid):
        self.hybrid=hybrid

    def _capture(self,focus,data,authorize):
        self.hybrid._guard_composer_geometry(focus,data,authorize)
        frame=_crop(self.hybrid.desktop.screenshot_png(),data["native_geometry"])
        self.hybrid._guard_composer_geometry(focus,data,authorize)
        return frame

    @staticmethod
    def _call(focus,mode,*rects,expected_text=None):
        # One-tap mode supplies the canonical expected body through stdin
        # only. Existing legacy helper modes retain their original ABI.
        options={} if expected_text is None else {
            "input_bytes":expected_text.encode("utf-8"),"capture_with_input":True}
        return _run("wine","/opt/kakao/kakao-accessibility.exe",mode,
                    focus.title,";".join(_encoded(r) for r in rects),timeout=8,expected_xid=focus.window,**options).strip()

    def plan(self,focus,data,row,authorize,*,uia_only=False):
        editor=_rect_at(data,row)
        geometry=tuple(data["native_geometry"])
        self.hybrid._guard_composer_geometry(focus,data,authorize)
        try:
            receipt=self._call(focus,"probe_room_send_button",editor)
        except DesktopCommandError as exc:
            if exc.returncode!=80 or uia_only:
                _reject(_failure(exc))
        except (DesktopError,OSError):
            _reject("helper")
        else:
            matched=re.fullmatch(rb"(uia|uia_legacy|uia_point) (-?\d+,-?\d+,-?\d+,-?\d+)",receipt)
            if matched is None:
                _reject("receipt")
            mode=matched.group(1).decode("ascii")
            button=tuple(map(int,matched.group(2).split(b",")))
            l,t,r,b=_local(button,geometry)
            if not (0<=l<r<=geometry[2] and 0<=t<b<=geometry[3]):
                _reject("bounds")
            print("KAKAO_CURRENT_SEND button_plan",mode,flush=True)
            if uia_only:
                return SendPlan(mode,editor,button,geometry,None)
            frame=self._capture(focus,data,authorize)
            return SendPlan(mode,editor,button,geometry,frame.crop((l,t,r,b)))
        first=self._capture(focus,data,authorize)
        local_editor=_local(editor,geometry)
        boxes=_yellow_boxes(first,local_editor)
        if len(boxes)!=1:
            _reject("visual_missing_or_ambiguous")
        box=boxes[0]
        if not _exact_label(first,box):
            _reject("visual_label")
        second=self._capture(focus,data,authorize)
        if (_yellow_boxes(second,local_editor)!=boxes or
                ImageChops.difference(first.crop(box),second.crop(box)).getbbox() is not None or
                not _exact_label(second,box)):
            _reject("visual_changed")
        x,y,_,_=geometry
        l,t,r,b=box
        return SendPlan("visual",editor,(x+l,y+t,x+r,y+b),geometry,second.crop(box))

    def dispatch(self,focus,data,row,plan,authorize,*,expected_text=None):
        if plan.geometry!=tuple(data["native_geometry"]) or plan.editor!=_rect_at(data,row):
            _reject("bounds")
        self.hybrid._guard_composer_geometry(focus,data,authorize)
        local=_local(plan.button,plan.geometry)
        # Native Invoke revalidates fresh exact button Name, role, enabled,
        # composer focus and hit. No screenshot inference on UIA-only plan.
        if plan.pixels is None:
            if plan.mode not in _UIA_MODES:
                _reject("mode")
        else:
            frame=self._capture(focus,data,authorize)
            if ImageChops.difference(plan.pixels,frame.crop(local)).getbbox() is not None:
                _reject("pixels_changed")
        if plan.mode=="visual":
            if _yellow_boxes(frame,_local(plan.editor,plan.geometry))!=[local]:
                _reject("visual_changed")
            mode="click_room_send_button"
        elif plan.mode in _UIA_MODES:
            mode=_UIA_MODES[plan.mode]
        else:
            _reject("mode")
        if expected_text is not None:
            from app.handler.chat_actions import validate_text
            if plan.mode not in _UIA_MODES or validate_text(expected_text)!=expected_text:
                _reject("mode")
            mode+="_exact"
        print("KAKAO_CURRENT_SEND button_attempt",plan.mode,flush=True)
        try:
            receipt=(self._call(focus,mode,plan.editor,plan.button) if expected_text is None else
                     self._call(focus,mode,plan.editor,plan.button,expected_text=expected_text))
        except DesktopCommandError as exc:
            _reject(_failure(exc))
        except (DesktopError,OSError):
            _reject("helper")
        if receipt!=b"send_attempted":
            _reject("receipt")
        print("KAKAO_CURRENT_SEND button_dispatched",plan.mode,flush=True)
