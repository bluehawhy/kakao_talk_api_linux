"""Accessibility-selected navigation with existing server X11 mouse input.

Only fixed public menu controls are allowed. Neither snapshot numbers nor
client coordinates can select an action. Room and message guards remain intact.
"""
from __future__ import annotations

import base64
import os
import time
import hashlib
import secrets
from threading import Lock
from PIL import ImageChops

from app.desktop import window_maximize
from app.uia import tab_retry
from app.uia.accessibility_overlay import _crop, inspect, same_frame
from app.handler.auto_self_room import AutoSelfRoom, Frame, _geometry, _pointer_path, confirm_pointer, settle_pointer
from app.uia.ownership_probe import ClipRecovery
from app.desktop.pointer_neutral import park_from_rail
from app.handler.closed_room_target import NativeSearch, shell_identity
from app.desktop.desktop_control import DesktopControl, DesktopError, _run, desktop_transaction
from app.handler.named_chat import NamedChatError


class NavigationError(DesktopError):
    pass


def _hit(row):
    flags=row[10]
    # Even when UIA cannot prove exact object identity, actual Win32 hit root
    # and PID must both agree. Contradictory concrete HWND evidence is fatal.
    return (flags & 48) == 48 and (not flags & 1 or (flags & 6)==6)


def _layout(data):
    # Kakao controls have a fixed logical minimum size, while the list pane
    # grows with the window. Expand bounded relative bands on resize instead
    # of scaling the input coordinates (always take those from UIA).
    _,_,width,height=data["bounds"]
    return (width,height,min(width/7,68),max(76,min(112,height*.125)),
            max(108,min(156,height*.18)))


def _heading_candidates(data):
    width,height,rail,top,_=_layout(data)
    return [r for r in data["rows"] if r[7] and r[8]==1
            and r[5] in {50018,50019,50020,50025,50033,50034,50035}
            and rail<=r[1]<width*3/5 and 0<=r[2]<top
            and r[4]<=max(48,min(68,height*.08))]


def _header_rows(data):
    return [r for r in _heading_candidates(data) if _hit(r)]


def _header(data):
    return bool(_header_rows(data)) or data.get("_verified_visual_chat") is True or data.get("_verified_native_chat") is True


def record_chat_tab(trace, stage, data):
    """Record only fixed navigation metadata, never accessible names or images."""
    _,_,_,top,search_top=_layout(data)
    rows=[r for r in data["rows"] if r[7] and r[8] in {0,1,2} and
          (r[8] in {1,2} or r[5]==50004) and r[2]<max(top,search_top,200)]
    trace.append({
        "stage":stage,"bounds":data["bounds"],
        "native_bounds":data.get("_native_geometry"),
        "heading_count":len(_header_rows(data)),"search_edit_count":len(_search_edits(data)),
        "candidate_count":len(rows),"native_search_caret":_keyboard_search_edit(data) is not None,
        "controls":[{
            "row":r[0],"rect":r[1:5],"role":r[5],"visible":bool(r[6]),
            "label_code":r[8],"owned_hit":_hit(r),
            "uia_hit":bool(r[10]&64),"native_owned":bool(r[10]&128),
        } for r in rows[:16]],
    })


def _public_heading_areas(data,row,*,structural=False):
    """Crop only this public heading. A nested dropdown is not part of its text."""
    _,_,width,height=data["bounds"]
    x,y,w,h=row[1:5]
    whole=(max(0,x-2),max(0,y-2),min(width,x+w+2),min(height,y+h+2))
    # Wine exposes the small arrow as an unnamed Button at the right edge
    # of the Chats heading. Use its *current* rectangle, not a fixed offset.
    # Any ambiguous or unrelated button means the original crop is kept.
    buttons=[r for r in data["rows"] if r[5]==50000 and r[7] and (_hit(r) or structural)
             and r[8] in {0,3} and 0<r[3]<=h and 0<r[4]<=h
             and x+w/2<=r[1] and abs(r[1]+r[3]-(x+w))<=2
             and y<=r[2] and r[2]+r[4]<=y+h]
    if len(buttons)==1:
        yield "uia_heading_text",(whole[0],whole[1],buttons[0][1],whole[3])
    elif structural and 18<=h<=36 and 1.50*h<=w<=88:
        # Restrict the legacy header's two Hangul glyphs, excluding its
        # trailing dropdown. This crop has no authority to select a control.
        yield "public_heading_glyphs",(whole[0],whole[1],min(whole[2],x+int(h*1.36)),whole[3])
    yield "uia_heading_crop",whole


def _flat_owned_heading(data):
    """True only for a nearly uniform public heading; never proof of Chats."""
    rows=sorted(_header_rows(data),key=lambda r:r[3]*r[4])
    if not rows:
        return False
    x,y,w,h=data["bounds"]
    image=_crop(base64.b64decode(data["png"]),[0,0,w,h])
    _,area=next(_public_heading_areas(data,rows[0]))
    lo,hi=image.crop(area).convert("L").getextrema()
    return hi-lo<=12


def visually_chat(data, *, probes=None, structural=False):
    """Verify only the public rendered heading, not OCR-based target selection."""
    x,y,w,h=data["bounds"]
    image=_crop(base64.b64decode(data["png"]),[0,0,w,h])
    # The actual heading control maintains its own geometry when the pane
    # grows. Crop the smallest owned heading first, rather than assuming the
    # title moves proportionally with the width of the entire window.
    rows=sorted(_header_rows(data) or (_heading_candidates(data) if structural else []),
                key=lambda r:r[3]*r[4])
    for row in rows[:3]:
        for kind,area in _public_heading_areas(data,row,structural=structural and not _hit(row)):

            label,word=AutoSelfRoom._search_label(Frame(image,x,y),area)
            label=label.strip("▼▾▸▿▴-–")
            if probes is not None:
                probes.append({"probe":kind,"row":row[0],"rect_ltrb":area,
                               "result":label if label in {"친구","채팅"} else ("other" if label else "unread"),
                               "confidence":None if word is None else word.confidence})
            if label in {"채팅","친구"}:
                return label=="채팅"
    heading=AutoSelfRoom.header(Frame(image,x,y))
    if probes is not None:
        public=heading[0] if heading and heading[0] in {"친구","채팅"} else "unread"
        probes.append({"probe":"standard_heading","result":public,
                       "y":heading[1] if public!="unread" else None})
    return bool(heading and heading[0]=="채팅")


def main_render_missing(data):
    """Spot a white main pane without even a rendered public heading.

    A small Wallet chip or toolbar overlay is not meaningful main content.
    Conversely, a painted colorful or empty-but-labeled list is not 'white'.
    """
    encoded=data.get("png")
    if not encoded:
        return False
    _,_,w,h=data["bounds"]
    if w<260 or h<360:
        return False
    image=_crop(base64.b64decode(encoded),[0,0,w,h])
    _,_,rail,_,_=_layout(data)
    left=int(rail)+12
    heading=image.crop((left,25,min(w,left+76),min(h,68))).convert("L")
    if sum(heading.histogram()[:186])>=14:
        return False
    sample=image.crop((left,24,w-18,h-45)).resize((48,64)).convert("RGB")
    white=sum(min(pixel)>=235 and max(pixel)-min(pixel)<=17 for pixel in sample.getdata())
    return white>=sample.width*sample.height*.93


class MainRenderRecovery:
    """One exact shortcut resize/reobserve for a server-initiated action, never a remap."""
    def __init__(self,shell,authorize,observer):
        self.shell=shell
        self.authorize=authorize
        self.observer=observer
        self.geometry=None
        self.used=False
        self.failed=False

    def _identity(self,shell):
        return (shell.id,shell.pid,shell.process_start,shell.title)

    def __call__(self):
        if self.used:
            return None
        self.used=True
        old=self.shell
        self.authorize()
        try:
            if shell_identity(old.id,focused=True)!=old:
                raise NavigationError("navigation_window_changed")
            expected=window_maximize.Window(*self._identity(old))
            window_maximize.repaint_shortcut(self.authorize,expected)
            time.sleep(.30)
            fresh=shell_identity(old.id,focused=True)
            if self._identity(fresh)!=self._identity(old):
                raise NavigationError("navigation_window_changed")
            geometry=_geometry(fresh)
            observed=self.observer()
            if (shell_identity(old.id,focused=True)!=fresh or _geometry(fresh)!=geometry or
                    tuple(observed.get("_native_geometry",geometry))!=geometry):
                raise NavigationError("navigation_window_changed")
            self.shell=fresh
            self.geometry=geometry
            print("KAKAO_RENDER main_rechecked shortcut",
                  "state","blank" if main_render_missing(observed) else "surface_present",flush=True)
            return observed
        except (DesktopError,NamedChatError,OSError,ValueError):
            self.failed=True
            print("KAKAO_RENDER main_recovery_unverified",flush=True)
            return None


def search_activation_needs_redraw(data):
    """Missing filter evidence after dispatch; a title-overlap Edit never counts."""
    width,_,rail,_,search_top=_layout(data)
    return (main_render_missing(data) or
            (_keyboard_search_edit(data) is None and not any(
                r[5]==50004 and r[7] and r[1]>=rail and 58<=r[2]<=search_top and
                r[3]>=min(width/8,120) and 12<=r[4]<=48 for r in data["rows"])))


def recover_activated_search(shell,geometry,authorize,observe,field_state,record,*,require_maximized=False):
    """Read-only UI observations around one measured restore/re-maximize.

    Only a caller with a guarded search activation or completed search write
    may use this recovery. It sends no search controls or text. A normal
    observation is diagnostic; only the fresh maximum can be used.
    """
    expected=window_maximize.Window(shell.id,shell.pid,shell.process_start,shell.title)

    def fail(receipt):
        record(receipt)
        raise NavigationError("search_repaint_unconfirmed")

    def current():
        authorize()
        try:
            fresh=shell_identity(shell.id,focused=True)
            identity=(fresh.id,fresh.pid,fresh.process_start,fresh.title)
            if identity!=(shell.id,shell.pid,shell.process_start,shell.title):
                fail("repaint_window_changed")
            actual=_geometry(fresh)
        except (DesktopError,OSError,ValueError) as exc:
            if isinstance(exc,NavigationError):
                raise
            record("repaint_window_unconfirmed")
            raise NavigationError("search_repaint_unconfirmed") from exc
        if tuple(actual[2:])!=(fresh.width,fresh.height):
            fail("repaint_window_changed")
        return fresh,actual

    def guard(geo):
        if current()[1]!=geo:
            fail("repaint_window_changed")

    def size(action,previous,stage):
        guard(previous)
        record(f"repaint_{stage}_requested")
        try:
            receipt=window_maximize.display_mode(authorize,action,expected=expected)
        except (DesktopError,NamedChatError,OSError,ValueError) as exc:
            record(f"repaint_{stage}_unconfirmed")
            raise NavigationError("search_repaint_unconfirmed") from exc
        target_mode="normal" if action=="restore" else "maximized"
        measured=receipt.get("geometry",{})
        fresh,after=current()
        if (receipt.get("state")!="changed" or receipt.get("mode")!=target_mode or
                measured.get("before")!=list(previous[2:]) or measured.get("after")!=list(after[2:]) or
                previous[2:]==after[2:]):
            fail(f"repaint_{stage}_unconfirmed")
        record(f"repaint_{stage}_measured")
        time.sleep(.28)
        guard(after)
        return fresh,after

    def read(fresh,geo):
        guard(geo)
        frame=observe(fresh,geo)
        guard(geo)
        return frame,field_state(frame)

    guard(geometry)
    try:
        initial=window_maximize.display_mode(authorize,expected=expected)
    except (DesktopError,NamedChatError,OSError,ValueError) as exc:
        record("repaint_initial_mode_unconfirmed")
        raise NavigationError("search_repaint_unconfirmed") from exc
    guard(geometry)
    if (initial.get("state")!="observed" or
            initial.get("geometry",{}).get("after")!=list(geometry[2:]) or
            initial.get("mode") not in {"normal","maximized"}):
        fail("repaint_initial_mode_unconfirmed")

    if initial["mode"]=="normal":
        if require_maximized:
            fail("repaint_initial_not_maximized")
        fresh,maximum=size("maximize",geometry,"maximize")
        frame,state=read(fresh,maximum)
        record("repaint_maximum_"+state)
        if (state in {"focused","owned_unfocused","different_view","view_unconfirmed",
                      "caret_view_unconfirmed"} or not search_activation_needs_redraw(frame)):
            return fresh,maximum,frame,state
    else:
        maximum=geometry
        record("repaint_initial_maximized")

    restored,normal=size("restore",maximum,"restore")
    try:
        _,mid_state=read(restored,normal)
    except (DesktopError,NamedChatError,OSError,ValueError):
        # A lost intermediate owner/geometry might appear to recover before
        # a second check. Don't issue another resize after inconclusive proof.
        record("repaint_restored_observation_unavailable")
        raise
    record("repaint_restored_"+mid_state)

    fresh,after=size("maximize",normal,"remaximize")
    if after!=maximum:
        fail("repaint_final_geometry_changed")
    if mid_state=="different_view":
        fail("repaint_context_changed")
    frame,state=read(fresh,after)
    record("repaint_final_"+state)
    return fresh,after,frame,state


def _refresh_logical_chat(data,shell,authorize,control,*,observer=None,trace=None,recovery=None):
    # Only the public rendered Chats heading can resolve UIA/pixel mismatch.
    def rendered(snapshot,stage):
        if main_render_missing(snapshot):
            return False
        if snapshot.get("_verified_visual_chat") is True:
            return True
        if trace is None:
            return visually_chat(snapshot)
        record_chat_tab(trace,stage,snapshot)
        probes=trace[-1]["visual"]=[]
        return visually_chat(snapshot,probes=probes)

    if not _header(data):
        return data,False
    if rendered(data,"before_render_recovery"):
        print("KAKAO_RENDER chats rendered_before_recovery",flush=True)
        return data,True
    observe=observer or (lambda:_observe(authorize,control))
    if main_render_missing(data):
        recover=recovery or MainRenderRecovery(shell,authorize,observe)
        refreshed=recover()
    else:
        # A mismatched heading without a white frame merits only another read.
        geometry=_geometry(shell)
        refreshed=observe()
        if shell_identity(shell.id,focused=True)!=shell or _geometry(shell)!=geometry:
            return data,False
    if refreshed is None:
        return data,False
    confirmed=_header(refreshed) and rendered(refreshed,"after_render_recovery")
    print("KAKAO_RENDER chats after_recovery",
          "rendered" if confirmed else "content_unverified",flush=True)
    return refreshed,confirmed


def _search_edits(data):
    width,height,rail,top,search_top=_layout(data)
    # A second Edit can be exposed in the title/toolbar itself during a
    # Wine transition. The room-list filter belongs *below* the observed
    # Chats heading. Do not paste into an Edit overlaying the title, even
    # when its HWND hit root and process are correct.
    headings=_header_rows(data)
    # Even when only the public image proves Chats, a y~=33 title
    # overlap is not the room-list filter and must never receive input.
    bottom=max(58,max((r[2]+r[4] for r in headings),default=0))
    return [r for r in data["rows"] if r[5]==50004 and r[7] and _hit(r) and r[1]>=rail
            and bottom<=r[2]<=search_top and r[4]<=max(100,min(130,height*.16)) and r[3]>=min(width/8,120)]


def _keyboard_search_edit(data):
    """The exact search input under the native keyboard caret, not a click target."""
    caret=data.get("_native_search_caret")
    if caret is None:
        return None
    width,_,rail,_,search_top=_layout(data)
    row_id,x,y,w,h=caret
    rows=[r for r in data["rows"] if r[0]==row_id and r[5]==50004 and r[7]
          and (not r[10]&1 or (r[10]&6)==6) and rail<=r[1] and 58<=r[2]<=search_top
          and r[3]>=min(width/8,120) and 12<=r[4]<=48
          and r[1]<=x<x+w<=r[1]+r[3] and r[2]<=y<y+h<=r[2]+r[4]]
    return rows[0] if len(rows)==1 else None


def _search_edit(data):
    return len(_search_edits(data))==1


def visually_empty_search(data):
    x,y,w,h=data["bounds"]
    image=_crop(base64.b64decode(data["png"]),[0,0,w,h])
    edits=_search_edits(data)
    if len(edits)!=1:
        return False
    row=edits[0]
    if row[10]&1024:
        return False
    if row[10]&512:
        return True
    # The accessible input's own rectangle is more precise than the old
    # hard-coded OCR region. Verify the public placeholder only; never choose
    # the target from OCR or output any OCR text.
    left,top,width,height=row[1:5]
    area=(max(0,left-2),max(0,top-5),min(w,left+width+2),min(h,top+height+5))
    label,_=AutoSelfRoom._search_label(Frame(image,x,y),area)
    return label in {"채팅방참여자검색","채팅방참여자","참여자검색"} or bool(AutoSelfRoom.search_box(Frame(image,x,y)))


def _refresh_search(data,shell,authorize,control,*,recovery=None):
    if visually_empty_search(data):
        return data,True
    if not main_render_missing(data):
        return data,False
    recover=recovery or MainRenderRecovery(shell,authorize,lambda:_observe(authorize,control))
    refreshed=recover()
    if refreshed is None:
        return data,False
    return refreshed,(_header(refreshed) and not main_render_missing(refreshed) and
                      _search_edit(refreshed) and visually_empty_search(refreshed))


def _visual_search(data,row):
    # Inspect only the actual UIA-selected button's crop. At full width the
    # search button stays next to the right toolbar, not at 74% of the pane.
    _,_,w,h=data["bounds"]
    x,y,rw,rh=row[1:5]
    if x<w//2 or not (0<=x<x+rw<=w and 0<=y<y+rh<=h):
        return False
    image=_crop(base64.b64decode(data["png"]),[0,0,w,h])
    points=[(px,py) for py in range(y,y+rh) for px in range(x,x+rw)
            if max(image.getpixel((px,py)))<=173]
    if not 20<=len(points)<=190:
        return False
    left,right=min(p[0] for p in points),max(p[0] for p in points)
    top,bottom=min(p[1] for p in points),max(p[1] for p in points)
    if not (9<=right-left<=25 and 9<=bottom-top<=25):
        return False
    center=((left+right-3)//2,(top+bottom-3)//2)
    return min(image.getpixel(center))>=200


def _search_group(data, *, visual=True):
    # On the real Chats header the right-aligned toolbar exposes three same
    # size Button siblings. The first is the verified magnifying glass.
    # No row ID or absolute coordinates are reused from the inspection.
    width,height,rail,top,_=_layout(data)
    candidates=sorted([r for r in data["rows"] if r[7] and _hit(r) and r[5]==50000
                       and r[1]>=width/2 and 26<=r[2]<top and 24<=r[3]<=max(48,min(64,height*.08))
                       and abs(r[3]-r[4])<=2],key=lambda row:row[1])
    if len(candidates)!=3:
        return []
    a,b,c=candidates
    if (max(r[2] for r in candidates)-min(r[2] for r in candidates)>2 or
            max(r[3] for r in candidates)-min(r[3] for r in candidates)>2 or
            not (0<=b[1]-a[1]-a[3]<=a[3]/3 and 0<=c[1]-b[1]-b[3]<=b[3]/3) or
            width-c[1]-c[3] > width/8 or (visual and not _visual_search(data,a))):
        return []
    return [a]


def target(data, action, *, visual=True):
    width,height,rail,top,_=_layout(data)
    if action=="chat_tab":
        rows=[r for r in data["rows"] if r[7] and r[8]==1 and r[5]==50019 and
              r[1]<rail and 0<=r[2]<max(145,min(200,height*.23)) and r[3]<=width/3]
    elif action=="search_button":
        if not _header(data):
            raise NavigationError("chat_view_unverified")
        rows=[r for r in data["rows"] if r[7] and r[8]==2 and r[5]==50000 and
              r[1]>=rail and 26<=r[2]<top and 12<=r[3]<=width/3]
        if not rows:
            rows=_search_group(data,visual=visual)
    elif action=="query_self":
        if not _header(data):
            raise NavigationError("chat_view_unverified")
        rows=_search_edits(data)
    else:
        raise NavigationError("unknown_navigation")
    if len(rows)!=1 or not _hit(rows[0]):
        raise NavigationError("navigation_target_unverified")
    return rows[0]


def _state(data, action):
    if action=="chat_tab":
        return _header(data)
    if action=="search_button":
        return _header(data) and _search_edit(data)
    if action=="query_self":
        return False
    raise NavigationError("unknown_navigation")


# A one-use, viewer-session-bound proof lets the operator visually verify an
# empty search field when Wine supplies no Value property and OCR cannot read
# the placeholder. Store only the cropped edit pixels, never a chat list.
_tickets={}
_ticket_lock=Lock()


def _edit_crop(data,row):
    x,y,w,h=data["bounds"]
    image=_crop(base64.b64decode(data["png"]),[0,0,w,h])
    return image.crop((row[1],row[2],row[1]+row[3],row[2]+row[4]))


def issue_visual_ticket(data,authorization):
    edits=_search_edits(data)
    if not authorization or not _header(data) or len(edits)!=1 or edits[0][10]&1024:
        return None
    try:
        xid=int(_run("xdotool","getactivewindow",timeout=1))
        shell=shell_identity(xid,focused=True)
        crop=_edit_crop(data,edits[0])
    except (DesktopError,ValueError,OSError):
        return None
    token=secrets.token_urlsafe(24)
    now=time.monotonic()
    with _ticket_lock:
        for k,v in list(_tickets.items()):
            if v[0]<now:
                del _tickets[k]
        while len(_tickets)>=8:
            del _tickets[next(iter(_tickets))]
        _tickets[token]=(now+60,hashlib.sha256(authorization.encode()).digest(),
                         shell,tuple(data["bounds"]),tuple(edits[0][1:6]),crop)
    return token


def consume_visual_ticket(token,authorization,data,row,shell):
    with _ticket_lock:
        record=_tickets.pop(token,None)
    if record is None or not authorization:
        return False
    expiry,session,expected,rect,field,crop=record
    if (expiry<time.monotonic() or session!=hashlib.sha256(authorization.encode()).digest()
            or shell!=expected or tuple(data["bounds"])!=rect or tuple(row[1:6])!=field or row[10]&1024):
        return False
    current=_edit_crop(data,row)
    if current.size!=crop.size:
        return False
    delta=ImageChops.difference(crop,current).getbbox()
    # A caret is the only tolerated change in the confirmed exact field.
    return delta is None or (delta[2]-delta[0]<=3 and 6<=delta[3]-delta[1]<=32)


def _observe(authorize,control,**options):
    # Give the Wine tree time to settle, but retry reads only on a changing
    # frame. Do not retry clicks, key input, or unverified ownership.
    try:
        return inspect(authorize,control,**options)
    except DesktopError as exc:
        if str(exc)!="accessibility_frame_changed":
            raise
        time.sleep(.22)
        return inspect(authorize,control,**options)


def public_tab_view(data):
    """Positive rendered public heading only. Missing/blank is not Friends."""
    if not data.get("png") or main_render_missing(data):
        return "unknown"
    x,y,w,h=data["bounds"]
    frame=Frame(_crop(base64.b64decode(data["png"]),[0,0,w,h]),x,y)
    heading=AutoSelfRoom.header(frame)
    if heading and heading[0] in {"친구","채팅"}:
        return "friends" if heading[0]=="친구" else "chats"
    return "unknown"


def navigate(action, authorize, control=None, *, visual_ticket=None, authorization=None,
             blank_setup=None, observe_frame=None, dispatch_started=None, existing_search=None,
             diagnose_tab=None):
    """Shared navigation; only a confirmed public Chats click may retry."""
    control=control or DesktopControl()
    options=dict(visual_ticket=visual_ticket,authorization=authorization,blank_setup=blank_setup,
                 existing_search=existing_search,diagnose_tab=diagnose_tab)
    if action!="chat_tab":
        return _navigate_once(action,authorize,control,observe_frame=observe_frame,
                              dispatch_started=dispatch_started,**options)
    binding=None
    attempts=0
    returned_at=None
    captured={}
    def capture(when,shell,geometry,frame,row):
        captured[when]=(shell,geometry,frame,row)
        if observe_frame is not None:
            observe_frame(when,shell,geometry,frame,row)
    def dispatch():
        nonlocal attempts
        tab_retry.record_dispatch()
        attempts+=1
        if dispatch_started is not None:
            dispatch_started()
    def returned():
        nonlocal returned_at
        returned_at=time.monotonic()
    with desktop_transaction(timeout=2):
        while True:
            captured.clear()
            returned_at=None
            try:
                result=_navigate_once(action,authorize,control,observe_frame=capture,
                                      dispatch_started=dispatch,transport_returned=returned,
                                      retry_binding=binding,**options)
            except (DesktopError,ValueError,OSError):
                if not attempts:
                    raise
                return {"state":"navigation_unconfirmed","action":action,
                        "attempt_count":attempts,"reason":"tab_retry_target_unverified"}
            if attempts:
                result["attempt_count"]=attempts
            if binding is not None and result["state"]=="already_verified":
                # Late landing is success for the original, confirmed click;
                # the retry preflight itself has dispatched no action.
                result["state"]="navigation_verified"
            if result["state"]!="navigation_unconfirmed" or returned_at is None:
                return result
            original=captured.get("before_click")
            after=captured.get("after_click")
            if original is None or after is None:
                return result
            shell,geometry,frame,row=original
            if row is None or (after[0],after[1])!=(shell,geometry):
                return result
            observed=public_tab_view(after[2])
            def guard():
                authorize()
                if shell_identity(shell.id,focused=True)!=shell or _geometry(shell)!=geometry:
                    raise NavigationError("navigation_window_changed")
            try:
                if not tab_retry.wait_for_retry("chats",attempts,returned_at,observed,guard):
                    return result
            except (DesktopError,ValueError,OSError):
                return {**result,"reason":"tab_retry_target_unverified"}
            binding=(shell,geometry,tuple(frame["bounds"]),tuple(row[1:6]))


def _navigate_once(action, authorize, control, *, visual_ticket=None, authorization=None,
             blank_setup=None, observe_frame=None, dispatch_started=None, existing_search=None,
             diagnose_tab=None,transport_returned=None,retry_binding=None):
    """One transport attempt. Retries run through the same guards again."""
    with desktop_transaction(timeout=2):
        authorize()
        xid=int(_run("xdotool","getactivewindow",timeout=1))
        shell=shell_identity(xid,focused=True)
        geom=_geometry(shell)
        recovery=MainRenderRecovery(shell,authorize,lambda:_observe(authorize,control))
        if retry_binding is not None:
            expected,expected_geom,expected_bounds,signature=retry_binding
            if shell!=expected or geom!=expected_geom:
                return {"state":"navigation_unconfirmed","action":action,"reason":"tab_retry_target_unverified"}
            try:
                before=_observe(authorize,control,include_names=True,native_context=True,native_timeout=6)
                tab_retry.same_named_target(before,"chats",signature,shell,geom,expected_bounds)
                current=public_tab_view(before)
            except (DesktopError,ValueError,OSError):
                return {"state":"navigation_unconfirmed","action":action,"reason":"tab_retry_target_unverified"}
            print("KAKAO_TAB_RETRY","chats","fresh_view",current,flush=True)
            if current=="chats":
                if observe_frame is not None:
                    observe_frame("after_click",shell,geom,before,None)
                return {"state":"already_verified","action":action}
            if current!="friends":
                return {"state":"navigation_unconfirmed","action":action,"reason":"tab_retry_view_unverified"}
        else:
            before=(_observe(authorize,control,native_context=True) if existing_search is not None
                    else _observe(authorize,control))
        if observe_frame is not None:
            observe_frame("initial",shell,geom,before,None)
        if retry_binding is None and action=="chat_tab" and existing_search is not None:
            receipt=existing_search(shell,geom,before)
            if receipt is not None:
                return receipt
        if main_render_missing(before):
            if blank_setup is not None:
                return blank_setup(shell,geom)
            before=recovery()
            if before is None or main_render_missing(before):
                return {"state":"render_unconfirmed","action":action}
            shell=recovery.shell
            geom=recovery.geometry
        if retry_binding is None and _header(before):
            before,rendered=_refresh_logical_chat(before,shell,authorize,control,recovery=recovery)
            if not rendered:
                return {"state":"render_unconfirmed","action":action}
            shell=recovery.shell
            geom=recovery.geometry or geom
            if _state(before,action):
                if action=="search_button":
                    before,shown=_refresh_search(before,shell,authorize,control,recovery=recovery)
                    if not shown:
                        return {"state":"render_unconfirmed","action":action}
                if observe_frame is not None:
                    observe_frame("already",shell,geom,before,None)
                return {"state":"already_verified","action":action}
        row=target(before,action)
        x,y,w,h=before["bounds"]
        px=x+row[1]+row[3]//2
        py=y+row[2]+row[4]//2
        def same_main():
            authorize()
            if shell_identity(xid,focused=True)!=shell or _geometry(shell)!=geom:
                raise NavigationError("navigation_window_changed")
        def idle_pointer():
            return _pointer_path(require_idle=True)
        clip=ClipRecovery()
        park_frame={**before,"_native_shell":shell,"_native_geometry":geom}
        parked=park_from_rail(park_frame,xid,(px,py),guard=same_main,observe=idle_pointer,
                              move=_run,capture=control.screenshot_png,
                              exact_rail=action=="chat_tab",recovery=clip,
                              observe_rail=lambda:_observe(authorize,control,include_names=True,
                                                      native_context=True,native_timeout=6))
        if parked is not None:
            fresh=(_observe(authorize,control,include_names=True,native_context=True,native_timeout=6)
                   if retry_binding is not None else _observe(authorize,control))
            same_main()
            if retry_binding is not None:
                tab_retry.same_named_target(fresh,"chats",signature,shell,geom,expected_bounds)
                current=public_tab_view(fresh)
                if current=="chats":
                    if observe_frame is not None:
                        observe_frame("after_click",shell,geom,fresh,None)
                    return {"state":"already_verified","action":action}
                if current!="friends":
                    return {"state":"navigation_unconfirmed","action":action,"reason":"tab_retry_view_unverified"}
            # Same exact UIA control and current bounds; never transfer the
            # old selection to a different row or silently enter another tab.
            selected=target(fresh,action)
            if (tuple(fresh["bounds"])!=tuple(before["bounds"]) or
                    selected[1:6]!=row[1:6] or selected[8]!=row[8] or
                    confirm_pointer(parked,xid,observe=idle_pointer) is not None):
                raise NavigationError("navigation_target_unverified")
            before,row=fresh,selected
        gx,gy,gw,gh=geom
        if not (gx<=px<gx+gw and gy<=py<gy+gh):
            raise NavigationError("navigation_target_unverified")
        if observe_frame is not None:
            observe_frame("before_click",shell,geom,before,row)
        # Before any click, recheck both the main-window identity and the exact
        # same captured pixels. Authorization precedes the final read-only check.
        reference=_crop(base64.b64decode(before["png"]),[0,0,w,h])
        point=(px,py)
        def check_frame():
            authorize()
            if shell_identity(xid,focused=True)!=shell or _geometry(shell)!=geom:
                raise NavigationError("navigation_window_changed")
            if not same_frame(reference,_crop(control.screenshot_png(),before["bounds"]),before):
                raise NavigationError("navigation_frame_changed")
            if shell_identity(xid,focused=True)!=shell or _geometry(shell)!=geom:
                raise NavigationError("navigation_window_changed")

        def guard_pointer():
            check_frame()
            if confirm_pointer(point,xid,observe=idle_pointer) is not None:
                raise NavigationError("navigation_pointer_unverified")

        def prepare_pointer():
            check_frame()
            def move_idle(*args,**kwargs):
                check_frame()
                idle_pointer()
                _run(*args,**kwargs)
            reason=settle_pointer(point,xid,move=move_idle,observe=idle_pointer)
            if reason=="owner":
                clip.attempt(xid,point,check_frame)
            guard_pointer()
        if action=="query_self":
            name=os.environ.get("KAKAO_WEB_AUTO_SELF_CHAT_NAME","")
            if not NativeSearch.unicode_keys(name):
                raise NavigationError("self_search_not_configured")
            # Only the rendered empty search field can be used. The selected
            # coordinates come solely from the unique UIA Edit, never OCR.
            empty_verified=visually_empty_search(before)
            if visual_ticket is not None:
                visual_verified=consume_visual_ticket(visual_ticket,authorization,before,row,shell)
                if not visual_verified:
                    raise NavigationError("visual_ticket_invalid")
                empty_verified=True
            if not empty_verified:
                raise NavigationError("search_empty_unverified")
            prepare_pointer()
            native=NativeSearch()
            native.desktop=control
            print("KAKAO_UIA_NAVIGATION dispatch query_self",flush=True)
            try:
                native.enter_query(shell,point,name,force_clipboard=True,pointer_guard=guard_pointer)
            except DesktopError:
                return {"state":"navigation_unconfirmed","action":action}
            return {"state":"query_verified","action":action}
        if action=="chat_tab" and diagnose_tab is not None:
            # Do not leave a read-only Wine call between the already-settled
            # pointer and the final unchanged-frame check.
            diagnose_tab("baseline",shell,geom,before,None)
        prepare_pointer()
        def before_dispatch():
            guard_pointer()
            print("KAKAO_UIA_NAVIGATION dispatch", action, flush=True)
            if dispatch_started is not None:
                dispatch_started()
        try:
            control.click_positioned(guard=before_dispatch)
            if transport_returned is not None:
                transport_returned()
        except DesktopError:
            if action=="chat_tab" and diagnose_tab is not None:
                diagnose_tab("unconfirmed",shell,geom,before,time.monotonic_ns())
            return {"state":"navigation_unconfirmed","action":action}
        # The diagnostic window is read-only and precedes any legacy redraw.
        # It never makes an unverified click eligible for a navigation ticket.
        if action=="chat_tab" and diagnose_tab is not None:
            diagnose_tab("observing",shell,geom,before,time.monotonic_ns())
        else:
            time.sleep(.5)
        # Never repeat a click if the result cannot be verified.
        try:
            after=_observe(authorize,control)
            if main_render_missing(after):
                after=recovery()
                if after is None or main_render_missing(after):
                    return {"state":"render_unconfirmed","action":action}
            if _header(after):
                after,rendered=_refresh_logical_chat(after,shell,authorize,control,recovery=recovery)
                if not rendered:
                    return {"state":"render_unconfirmed","action":action}
            shell=recovery.shell
            geom=recovery.geometry or geom
        except (DesktopError,ValueError,OSError):
            return {"state":"navigation_unconfirmed","action":action}
        if shell_identity(xid,focused=True)!=shell or _geometry(shell)!=geom:
            return {"state":"navigation_unconfirmed","action":action}
        if observe_frame is not None:
            observe_frame("after_click",shell,geom,after,None)
        if _state(after,action):
            if action=="search_button":
                try:
                    after,shown=_refresh_search(after,shell,authorize,control,recovery=recovery)
                except (DesktopError,ValueError,OSError):
                    shown=False
                if not shown:
                    return {"state":"render_unconfirmed","action":action}
            return {"state":"navigation_verified","action":action}
        return {"state":"navigation_unconfirmed","action":action}


def navigate_uia(action, authorize, control=None, **legacy_options):
    """Automated menu API: exact active main, no OCR and no visual tickets."""
    from app.uia.automatic_navigation import ActiveMain
    from app.handler.hybrid_room import HybridRoom
    from app.handler.auto_self_room import _main_shell
    if legacy_options.get("visual_ticket") is not None:
        raise NavigationError("visual_ticket_invalid")
    if action not in {"chat_tab","friends_tab","search_button","query_self"}:
        raise NavigationError("unknown_navigation")
    control=control or DesktopControl()
    with desktop_transaction(timeout=2):
        authorize()
        shell=_main_shell(adaptive=True)
        active=ActiveMain(shell,authorize,control)
        active.guard()
        if action in {"chat_tab","friends_tab"}:
            attempts=active.ensure_tab("friends" if action=="friends_tab" else "chats")
            return {"state":"navigation_verified","action":action,"attempt_count":attempts} if attempts else {
                    "state":"already_verified","action":action}
        if active.read(active.view)!="chats":
            raise NavigationError("chat_view_unverified")
        if action=="search_button":
            active.search_edit()
            return {"state":"navigation_verified" if active.action_attempted else "already_verified","action":action}
        name=os.environ.get("KAKAO_WEB_AUTO_SELF_CHAT_NAME","")
        if not NativeSearch.unicode_keys(name):
            raise NavigationError("self_search_not_configured")
        # Explicit Search is disposable; Wine may not expose even its empty
        # Value. The guarded Edit and fresh filtered list prove this operation.
        active.query(HybridRoom(desktop=control),name)
        return {"state":"query_verified","action":action}
