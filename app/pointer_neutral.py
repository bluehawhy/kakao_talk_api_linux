"""Bounded, button-up pointer parking before a verified main-window action.

The Wine rail can leave a stale hover surface at the old pointer position.
For an exact public rail action, park from any current owned point inside
the main client; if a proved Wine clip obscures that point, recover it first.
For other actions keep the previous narrower rail-leave rule. The destination
is an unoccupied, visibly blank title-strip patch in the same client. This is
preparatory motion, never click/drag/wheel or a replacement for fresh proof.
"""
from __future__ import annotations

import base64
import time
from io import BytesIO

from PIL import Image, ImageChops

from app.auto_self_room import confirm_pointer, settle_pointer
from app.desktop_control import DesktopError


def _overlaps(a,b):
    return max(a[0],b[0])<min(a[2],b[2]) and max(a[1],b[1])<min(a[3],b[3])


def _rect(row):
    x,y,w,h=row[1:5]
    return x,y,x+w,y+h


def _rail(frame):
    _,_,w,h=frame["bounds"]
    rows=[r for r in frame["rows"] if r[5]==50019 and r[7] and
          r[8] in {1,3} and 0<=r[1]<min(w//7,68) and 0<=r[2]<150 and
          10<=r[3]<=68 and 10<=r[4]<=72 and r[10]&48==48 and
          (not r[10]&1 or r[10]&6==6)]
    if len(rows)!=2 or sorted(r[8] for r in rows)!=[1,3] or _overlaps(*map(_rect,rows)):
        return []
    return rows


def _inside(point,rect):
    return rect[0]<=point[0]<rect[2] and rect[1]<=point[1]<rect[3]


def _image(png,bounds=None):
    with Image.open(BytesIO(png)) as im:
        if bounds is not None:
            x,y,w,h=bounds
            if not (0<=x<x+w<=im.width and 0<=y<y+h<=im.height):
                raise DesktopError("neutral_pointer_unavailable")
            im=im.crop((x,y,x+w,y+h))
        return im.convert("RGB")


def _blank(patch):
    return all(low>=205 and high-low<=8 for low,high in patch.getextrema())


def _neutral_patch(frame,rail,image):
    # The strip is above both actually enumerated rail items. Never use
    # arbitrary coordinates, a named control or even an offscreen UIA row.
    _,_,w,h=frame["bounds"]
    y=min(16,min(r[2] for r in rail))-7
    if y<6 or w<300 or image.size!=(w,h):
        return None
    exclusion=[]
    for r in frame["rows"]:
        # A whole-window Pane/Group is the container, not an interactive
        # control. Unknown/disabled/hidden leaf rectangles still exclude.
        if r[5] in {50018,50033} and r[3]>=w*.9 and r[4]>=h*.5:
            continue
        exclusion.append(_rect(r))
    for x in sorted(range(max(76,w//5),w-80,12),key=lambda p:abs(p-w//2)):
        box=(x-6,y-6,x+7,y+7)
        if not any(_overlaps(box,r) for r in exclusion) and _blank(image.crop(box)):
            return (x,y),box
    return None


def park_from_rail(frame,xid,point,*,guard,observe,move,capture,exact_rail=False,recovery=None):
    """Return the parked point, or None when the narrowly scoped path is inapplicable.

    The exact-rail caller has independently verified a public tab. Its same
    action ClipRecovery budget may clear a proved stale full-screen clip at
    the *existing* cursor point, not after motion to the next target.
    No click/key is dispatched here and the caller must re-enumerate its
    selected tab/geometry/ownership before any action.
    """
    rail=_rail(frame)
    if not rail:
        if exact_rail:
            print("KAKAO_POINTER_NEUTRAL","skip_rail_pair_unverified",flush=True)
        return None
    ox,oy,w,h=frame["bounds"]
    guard()
    old,path=observe()
    relative=(old[0]-ox,old[1]-oy)
    prior=[r for r in rail if _inside(relative,_rect(r))]
    if exact_rail:
        # The caller is not allowed to designate an arbitrary coordinate as
        # a public tab: require the center of one independently owned rail row.
        centers=[(ox+r[1]+r[3]//2,oy+r[2]+r[4]//2) for r in rail]
        if centers.count(point)!=1:
            raise DesktopError("neutral_pointer_unavailable")
        if not _inside(relative,(0,0,w,h)):
            # A different location outside the verified client is not a
            # previous owned cursor. Keep the existing guarded target path.
            print("KAKAO_POINTER_NEUTRAL","skip_source_outside_client",flush=True)
            return None
    elif len(prior)!=1 or _inside((point[0]-ox,point[1]-oy),_rect(prior[0])):
        return None
    if xid not in path:
        if not exact_rail:
            # Other actions retain the previous scoped behavior.
            return None
        if len(path)!=2 or recovery is None or recovery.attempted:
            raise DesktopError("neutral_pointer_unverified")
        blocked_path=path
        def same_old_point():
            guard()
            current,hit=observe()
            if current!=old or (hit!=blocked_path and xid not in hit):
                raise DesktopError("neutral_pointer_changed")
        # Require idle, exact old location and either the original overlay
        # or independently recovered owner throughout the existing native/
        # X11 reproof. Unknown overlays and changed points cannot be cleared.
        same_old_point()
        print("KAKAO_POINTER_NEUTRAL","old_clip_requested","point",old,"leaf",path[-1],flush=True)
        recovery.attempt(xid,old,same_old_point)
        guard()
        current,path=observe()
        if current!=old or xid not in path:
            raise DesktopError("neutral_pointer_unverified")
        print("KAKAO_POINTER_NEUTRAL","old_clip_owned","point",old,"xid",xid,flush=True)
    selected=_neutral_patch(frame,rail,_image(base64.b64decode(frame["png"])))
    if selected is None:
        raise DesktopError("neutral_pointer_unavailable")
    (x,y),box=selected
    neutral=(ox+x,oy+y)
    # Recheck the actual blank patch immediately before moving. No stale
    # title-strip layout can send the pointer into a new control.
    latest=_image(capture(),frame["bounds"])
    if not _blank(latest.crop(box)):
        raise DesktopError("neutral_pointer_unavailable")
    guard()
    if observe()!=(old,path):
        raise DesktopError("neutral_pointer_changed")
    def guarded_move(*args,**kwargs):
        guard()
        if observe()!=(old,path):
            raise DesktopError("neutral_pointer_changed")
        move(*args,**kwargs)
    if old==neutral:
        # Already parked: no further motion; still verify the rail's
        # stability and require a fresh target observation at the caller.
        if confirm_pointer(neutral,xid,observe=observe) is not None:
            raise DesktopError("neutral_pointer_unverified")
        print("KAKAO_POINTER_NEUTRAL","already_parked","point",neutral,"xid",xid,flush=True)
    else:
        if settle_pointer(neutral,xid,move=guarded_move,observe=observe) is not None:
            raise DesktopError("neutral_pointer_unverified")
        print("KAKAO_POINTER_NEUTRAL","moved","from",old,"to",neutral,"xid",xid,flush=True)
    left=min(r[1] for r in rail)
    top=max(0,min(r[2] for r in rail)-22)
    right=max(r[1]+r[3] for r in rail)
    bottom=max(r[2]+r[4] for r in rail)
    roi=(left,top,right,bottom)
    previous=None
    # 2 successive rail crops agree after motion; max 0.60 s plus captures.
    # Other dynamic list pixels cannot by themselves prevent parking.
    for _ in range(5):
        guard()
        if confirm_pointer(neutral,xid,observe=observe) is not None:
            raise DesktopError("neutral_pointer_unverified")
        image=_image(capture(),frame["bounds"])
        if not _blank(image.crop(box)):
            raise DesktopError("neutral_pointer_unavailable")
        sample=image.crop(roi)
        guard()
        if previous is not None and ImageChops.difference(previous,sample).getbbox() is None:
            if confirm_pointer(neutral,xid,observe=observe) is not None:
                raise DesktopError("neutral_pointer_unverified")
            print("KAKAO_POINTER_NEUTRAL","settled","xid",xid,flush=True)
            return neutral
        previous=sample
        time.sleep(.15)
    raise DesktopError("neutral_pointer_unstable")
