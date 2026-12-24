"""Read-only cross-layer hit diagnosis for an explicitly reviewed self row.

The pointer is positioned exactly as in the blocked click path, but no click,
wheel, keyboard input, room opening or message read is dispatched. Window
captions, accessible names and pixels are never included in the receipt.
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import time

from app.handler.auto_self_room import _pointer_path
from app.handler.internal_draft import _LOCAL_DISPLAY
from app.desktop.desktop_control import DesktopError, _run


def _xid(text):
    vals=re.findall(r"0x[0-9a-fA-F]+",text)
    return int(vals[0],16) if vals else 0


def _class_family(line):
    lower=line.lower()
    for family in ("kakaotalk","kakao","openbox","wine","explorer","xvfb","novnc"):
        if family in lower:
            return family
    return "other" if "=" in line else "unknown"


def x11_window(xid):
    """Parse only numeric, enumerated or categorised metadata, never the title."""
    raw=_run("xwininfo","-id",hex(xid),"-stats","-tree",timeout=2).decode("utf-8",errors="replace")
    info={"xid":xid}
    for key,label in (("root","Root window id"),("parent","Parent window id")):
        found=re.search(r"^\s*"+label+r":\s*(0x[0-9a-fA-F]+)",raw,re.M)
        info[key]=int(found[1],16) if found else None
    fields=[]
    for label in ("Absolute upper-left X","Absolute upper-left Y","Width","Height"):
        found=re.search(r"^\s*"+label+r":\s*(-?\d+)\s*$",raw,re.M)
        fields.append(int(found[1]) if found else None)
    info["rect"]=fields
    for key,label,patt in (("class","Class","InputOutput|InputOnly"),
        ("map","Map State","IsViewable|IsUnviewable|IsUnMapped"),
        ("override","Override Redirect State","yes|no")):
        found=re.search(r"^\s*"+label+r":\s*("+patt+r")\s*$",raw,re.M)
        info[key]=found[1] if found else None
    props=_run("xprop","-id",hex(xid),"-notype","WM_CLASS","_NET_WM_PID","WM_TRANSIENT_FOR",
               "_NET_WM_WINDOW_TYPE",timeout=2).decode("utf-8",errors="replace")
    lines={line.partition("=")[0].strip():line for line in props.splitlines() if "=" in line}
    pid=re.search(r"=\s*(\d+)\s*$",lines.get("_NET_WM_PID",""))
    info["pid"]=int(pid[1]) if pid else None
    info["app_class"]=_class_family(lines.get("WM_CLASS",""))
    info["transient_for"]=_xid(lines.get("WM_TRANSIENT_FOR",""))
    info["types"]=re.findall(r"_NET_WM_WINDOW_TYPE_[A-Z_]+",lines.get("_NET_WM_WINDOW_TYPE",""))[:8]
    return info


def parse_win32(raw,point):
    if len(raw)>4096:
        raise ValueError("oversized")
    data=json.loads(raw)
    fields={"point","matches","foreground","hit","uia_native","uia_pid","uia_hit_role",
            "uia_hit_same","uia_owned","uia_enabled","uia_offscreen","title_hit_owned"}
    nodes=("foreground","hit","uia_native")
    if not isinstance(data,dict) or set(data)!=fields or data["point"]!=list(point):
        raise ValueError("invalid win32 evidence")
    for k in fields-set(nodes)-{"point"}:
        if type(data[k]) is not int or not 0<=data[k]<=2**32:
            raise ValueError("invalid numeric evidence")
    for k in nodes:
        d=data[k]
        if not isinstance(d,dict) or set(d)!={"hwnd","root","parent","pid","rect","visible","transparent"}:
            raise ValueError("invalid hwnd record")
        if any(type(d[key]) is not int or not 0<=d[key]<2**64 for key in d if key!="rect"):
            raise ValueError("invalid hwnd scalar")
        if not isinstance(d["rect"],list) or len(d["rect"])!=4 or any(
                type(x) is not int or not -100000<=x<=100000 for x in d["rect"]):
            raise ValueError("invalid hwnd rectangle")
    return data


def _recovered(observation, point, xid, overlay):
    actual,path=observation
    return actual==point and xid in path and overlay not in path


def _complete_cover(cover,desktop,root):
    rect=cover.get("rect")
    return (cover.get("root")==root and cover.get("parent")==root and
            cover.get("class")=="InputOnly" and cover.get("map")=="IsViewable" and
            cover.get("override")=="yes" and isinstance(rect,list) and len(rect)==4 and
            all(type(v) is int for v in rect) and rect[2]>0 and rect[3]>0 and
            rect==desktop.get("rect"))


class _XWindowAttributes(ctypes.Structure):
    # Xlib XWindowAttributes ABI. The server is grabbed only for the final
    # local X11 metadata/path recheck and unmap, never across a Wine call.
    _fields_=[
        *((k,ctypes.c_int) for k in ("x","y","width","height","border_width","depth")),
        ("visual",ctypes.c_void_p),("root",ctypes.c_ulong),("window_class",ctypes.c_int),
        *((k,ctypes.c_int) for k in ("bit_gravity","win_gravity","backing_store")),
        ("backing_planes",ctypes.c_ulong),("backing_pixel",ctypes.c_ulong),
        ("save_under",ctypes.c_int),("colormap",ctypes.c_ulong),
        ("map_installed",ctypes.c_int),("map_state",ctypes.c_int),
        *((k,ctypes.c_long) for k in ("all_event_masks","your_event_mask","do_not_propagate_mask")),
        ("override_redirect",ctypes.c_int),("screen",ctypes.c_void_p),
    ]


def _unmap_same_clip(root,overlay,point,rect):
    display=os.environ.get("DISPLAY","")
    if not _LOCAL_DISPLAY.fullmatch(display):
        return False
    lib=ctypes.CDLL("libX11.so.6")
    dpy,xid,integer=ctypes.c_void_p,ctypes.c_ulong,ctypes.c_int
    xp,ip=ctypes.POINTER(xid),ctypes.POINTER(integer)
    specs={
        "XOpenDisplay":([ctypes.c_char_p],dpy),"XCloseDisplay":([dpy],integer),
        "XGrabServer":([dpy],integer),"XUngrabServer":([dpy],integer),
        "XDefaultRootWindow":([dpy],xid),
        "XQueryPointer":([dpy,xid,xp,xp,ip,ip,ip,ip,ctypes.POINTER(ctypes.c_uint)],integer),
        "XGetWindowAttributes":([dpy,xid,ctypes.POINTER(_XWindowAttributes)],integer),
        "XUnmapWindow":([dpy,xid],integer),"XSync":([dpy,integer],integer),
    }
    for name,(args,result) in specs.items():
        method=getattr(lib,name)
        method.argtypes,method.restype=args,result
    connection=lib.XOpenDisplay(display.encode("ascii"))
    if not connection:
        return False
    try:
        lib.XGrabServer(connection)
        if lib.XDefaultRootWindow(connection)!=root:
            return False
        def child_at(window):
            seen,child=xid(),xid()
            x,y,wx,wy=(integer() for _ in range(4))
            mask=ctypes.c_uint()
            ok=lib.XQueryPointer(connection,window,ctypes.byref(seen),ctypes.byref(child),
                                 ctypes.byref(x),ctypes.byref(y),ctypes.byref(wx),ctypes.byref(wy),
                                 ctypes.byref(mask))
            if not ok or seen.value!=root or (x.value,y.value)!=point or mask.value&0x1f00:
                return None
            return child.value
        # Querying the root first proves the overlay exists and is its direct
        # child under this exact pointer; it cannot disappear under our grab.
        if child_at(root)!=overlay or child_at(overlay)!=0:
            return False
        cover,desktop=_XWindowAttributes(),_XWindowAttributes()
        if (not lib.XGetWindowAttributes(connection,overlay,ctypes.byref(cover)) or
                not lib.XGetWindowAttributes(connection,root,ctypes.byref(desktop))):
            return False
        if (cover.root!=root or cover.window_class!=2 or cover.map_state!=2 or
                not cover.override_redirect or cover.border_width or
                [cover.x,cover.y,cover.width,cover.height]!=rect or
                [desktop.x,desktop.y,desktop.width,desktop.height]!=rect or child_at(root)!=overlay):
            return False
        lib.XUnmapWindow(connection,overlay)
        lib.XSync(connection,0)
        return True
    finally:
        lib.XUngrabServer(connection)
        lib.XCloseDisplay(connection)


def release_matching_clip(xid, point, guard, *, room_title=None):
    """Recover only a proven, full-screen Wine clip at a guarded target point.

    A room title may come only from the server's verified foreground Focus.
    ClipCursor runs once. A separate read-only Wine check gates the one
    stale-window unmap, and late natural recovery requires no unmap.
    """
    guard()
    actual,path=_pointer_path()
    if actual!=point or len(path)!=2 or xid in path:
        return False
    root,overlay=path
    blocked=(point,(root,overlay))
    target=room_title if room_title is not None else "채팅"
    scope="_room_clip" if room_title is not None else "_clip"
    spec=f"{xid},{overlay},{point[0]},{point[1]}"
    evidence=f"clip_ids {xid} {overlay}"
    def native(mode):
        raw=_run("wine","/opt/kakao/kakao-accessibility.exe",mode+scope,target,spec,timeout=4,expected_xid=xid)
        lines=raw.decode("ascii",errors="replace").strip().splitlines()
        if (len(lines)!=2 or not re.fullmatch(r"clip_ids [0-9]+ [0-9]+",lines[0]) or
                lines[1] not in {"not_wine_clip","clip_state_unverified","clip_state_verified",
                                 "clip_release_requested","clip_release_failed"}):
            return None
        print("KAKAO_CLIP_RECOVERY",("room" if room_title is not None else "main"),*lines,flush=True)
        return lines[1] if lines[0]==evidence else None
    def observe():
        guard()
        return _pointer_path()
    def poll():
        for _ in range(5):
            current=observe()
            if _recovered(current,point,xid,overlay):
                return "recovered"
            if current!=blocked:
                return "changed"
            time.sleep(.10)
        return "blocked"
    try:
        cover,desktop=x11_window(overlay),x11_window(root)
        if not _complete_cover(cover,desktop,root):
            return False
        if observe()!=blocked:
            return False
        if native("release_verified")!="clip_release_requested":
            return False
        state=poll()
        if state=="recovered":
            print("KAKAO_CLIP_RECOVERY x11_recovered",flush=True)
            return True
        if state!="blocked":
            return False
        # The clip can release naturally immediately after the last poll or
        # while we collect the second (non-mutating) Wine observation.
        def after_reproof():
            current=observe()
            if _recovered(current,point,xid,overlay):
                print("KAKAO_CLIP_RECOVERY x11_recovered_late",flush=True)
                return "recovered"
            return "blocked" if current==blocked else "changed"
        state=after_reproof()
        if state!="blocked":
            return state=="recovered"
        if x11_window(overlay)!=cover or x11_window(root)!=desktop:
            return after_reproof()=="recovered"
        proof=native("probe_verified")
        state=after_reproof()
        if state!="blocked":
            return state=="recovered"
        if proof!="clip_state_verified":
            print("KAKAO_CLIP_RECOVERY reproof_rejected",flush=True)
            return False
        if not _unmap_same_clip(root,overlay,point,cover["rect"]):
            return after_reproof()=="recovered"
        print("KAKAO_CLIP_RECOVERY stale_clip_unmap_requested",overlay,flush=True)
        if poll()=="recovered" and x11_window(overlay).get("map")=="IsUnMapped":
            print("KAKAO_CLIP_RECOVERY stale_clip_unmapped",flush=True)
            return True
        print("KAKAO_CLIP_RECOVERY still_blocked",flush=True)
        return False
    except (DesktopError,OSError,ValueError):
        guard()
        print("KAKAO_CLIP_RECOVERY unavailable",flush=True)
        return False


class ClipRecovery:
    """One probe/release/reproof budget for a single guarded action."""
    def __init__(self, *, room_title=None):
        self.room_title=room_title
        self.attempted=False
        self.recovered=False

    def attempt(self,xid,point,guard):
        if self.attempted:
            return False
        self.attempted=True
        if self.room_title is None:
            self.recovered=release_matching_clip(xid,point,guard)
        else:
            self.recovered=release_matching_clip(xid,point,guard,room_title=self.room_title)
        return self.recovered


def inspect(xid,point,spec,guard):
    guard()
    old,_=_pointer_path()
    if old!=point:
        _run("xdotool","mousemove",str(point[0]),str(point[1]),timeout=1)
    actual,path=_pointer_path()
    for _ in range(4):
        if actual==point:
            break
        time.sleep(.05)
        actual,path=_pointer_path()
    if actual!=point or not path:
        raise DesktopError("ownership_probe_point_unverified")
    guard()
    win32=parse_win32(_run("wine","/opt/kakao/kakao-accessibility.exe","probe_reviewed_owner",
                           "채팅",spec,timeout=8,expected_xid=xid),point)
    guard()
    metadata=[]
    target=x11_window(xid)
    ids=list(dict.fromkeys([xid,target["parent"],*path]))[:20]
    for wid in ids:
        if not wid:
            continue
        try:
            metadata.append(target if wid==xid else x11_window(wid))
        except (DesktopError,OSError,ValueError):
            metadata.append({"xid":wid,"unavailable":True})
    stack=_run("xprop","-root","-notype","_NET_CLIENT_LIST_STACKING",timeout=2).decode("ascii",errors="replace")
    order=[int(v,16) for v in re.findall(r"0x[0-9a-fA-F]+",stack)][:256]
    guard()
    final,final_path=_pointer_path()
    if final!=point or final_path!=path:
        raise DesktopError("ownership_probe_path_changed")
    evidence={"x11":{"expected":xid,"point":list(point),"path":list(path),"target_in_path":xid in path,
                     "stack_count":len(order),"stack_positions":{str(w):order.index(w) for w in ids if w in order},
                     "windows":metadata},"win32":win32}
    print("KAKAO_OWNERSHIP_PROBE "+json.dumps(evidence,separators=(",",":")),flush=True)
    return evidence
