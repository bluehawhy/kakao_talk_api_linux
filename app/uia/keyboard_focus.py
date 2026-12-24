"""Read-only X11/Win32 keyboard facts for the staged Kakao key checks."""
from __future__ import annotations

import json
import re

from app.desktop.desktop_control import DesktopError, _run


def raw_x11_focus(expected):
    # xdotool normally maps a focused child back to its owning top-level
    # window. Check the *real* XInputFocus and its bounded ancestry too.
    try:
        raw=int(_run("xdotool","getwindowfocus","-f",timeout=1))
        current=raw
        visited=set()
        for _ in range(6):
            if current<=1 or current in visited:
                break
            if current==expected:
                return raw
            visited.add(current)
            output=_run("xwininfo","-id",hex(current),"-tree",timeout=1)
            parent=re.search(rb"^\s*Parent window id:\s*(0x[0-9a-fA-F]+)",output,re.M)
            if parent is None:
                break
            current=int(parent[1],16)
    except (DesktopError,OSError,ValueError):
        pass
    raise DesktopError("x11_keyboard_focus_unverified")


def native_sample(rect,*,require_verified_edit=False,expected_xid=None):
    mode="staged_public_search_edit_probe" if require_verified_edit else "staged_search_focus_probe"
    options={} if expected_xid is None else {"expected_xid":expected_xid}
    raw=_run("wine","/opt/kakao/kakao-accessibility.exe",mode,"가",rect,timeout=5,**options)
    if len(raw)>4096:
        raise ValueError("invalid keyboard sample")
    data=json.loads(raw)
    expected={"root","pid","focus","caret","uia_role","uia_rect","uia_owned",
              "search_focus","modifiers_idle"}
    if not isinstance(data,dict) or data.keys()!=expected:
        raise ValueError("invalid keyboard sample")
    for name in ("root","pid","focus"):
        if type(data[name]) is not int or not (0 if name=="focus" else 1)<=data[name]<2**64:
            raise ValueError("invalid keyboard sample")
    for name in ("uia_owned","search_focus","modifiers_idle"):
        if type(data[name]) is not int or data[name] not in (0,1):
            raise ValueError("invalid keyboard sample")
    if type(data["uia_role"]) is not int or not (data["uia_role"]==0 or 50000<=data["uia_role"]<=50100):
        raise ValueError("invalid keyboard sample")
    for name in ("caret","uia_rect"):
        coords=data[name]
        if not isinstance(coords,list) or len(coords)!=4 or any(
                type(x) is not int or not -100000<=x<=100000 for x in coords):
            raise ValueError("invalid keyboard sample")
    return data


def public_sample(data):
    # No handles/PIDs, query, UIA names, or pixels leave the internal probe.
    caret=data["caret"]
    return {"win32_caret":bool(any(caret)),"caret_rect":caret if any(caret) else None,
            "search_caret":bool(data["search_focus"]),"uia_role":data["uia_role"],
            "uia_rect":data["uia_rect"],"uia_owned":bool(data["uia_owned"])}


def movement(before,after,edit):
    if not after["search_focus"] and after["focus"] and after["focus"]!=before["focus"]:
        return "win32_focus_moved"
    x,y,w,h=edit[1:5]
    l,t,r,b=after["uia_rect"]
    disjoint=r<=x or l>=x+w or b<=y or t>=y+h
    if (not after["search_focus"] and after["uia_owned"] and disjoint and l<r and t<b and
            after["uia_role"] in {50000,50004,50005,50007,50011,50019} and
            (after["uia_role"],after["uia_rect"])!=(before["uia_role"],before["uia_rect"])):
        return "uia_focus_moved"
    return None
