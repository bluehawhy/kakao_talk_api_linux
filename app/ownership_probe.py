"""Read-only cross-layer hit diagnosis for an explicitly reviewed self row.

The pointer is positioned exactly as in the blocked click path, but no click,
wheel, keyboard input, room opening or message read is dispatched. Window
captions, accessible names and pixels are never included in the receipt.
"""
from __future__ import annotations

import json
import re
import time

from app.auto_self_room import _pointer_path
from app.desktop_control import DesktopError, _run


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
                           "채팅",spec,timeout=8),point)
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
