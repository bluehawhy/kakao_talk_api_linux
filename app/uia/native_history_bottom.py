"""Read-only, fail-closed bottom-of-history evidence for strict sending."""
from __future__ import annotations

import time

from app.uia.accessibility_navigation import _hit
from app.handler.auto_self_room import _geometry
from app.handler.closed_room_target import Shell
from app.desktop.desktop_control import DesktopError, _run


_POSITIVE = {b"history_bottom "+s+end for s in (b"at_bottom",b"not_scrollable") for end in (b"\n",b"\r\n")}
_NEGATIVE = {b"history_bottom not_at_bottom\n", b"history_bottom not_at_bottom\r\n"}


def viewport_spec(data, composer, geometry):
    """Use only a freshly enumerated unique history List/Document above composer.

    Native mode re-enumerates and independently proves exact same geometry,
    ownership and ScrollPattern properties. Visual-only crops cannot qualify.
    """
    if composer is None:
        return None
    try:
        g = tuple(geometry)
        x,y,w,h = g
        if (tuple(data["bounds"]) != g or tuple(data["native_geometry"]) != g
                or any(type(v) is not int for v in g) or w<120 or h<220):
            return None
        if (len(composer)!=11 or composer[5]!=50004 or not _hit(composer)
                or composer[2]<h/2 or composer[2]>=h):
            return None
        top = composer[2]
        found=[]
        for row in data["rows"]:
            if len(row)!=11:
                return None
            _,rx,ry,rw,rh,role,*_ = row
            if role not in {50008,50030}:
                continue
            if (rx>=0 and rx+rw<=w and 40<=ry<=142 and rw*10>=w*7
                     and rh*100>=h*35 and ry+rh<=top):
                found.append(row)
        if len(found)!=1 or not _hit(found[0]):
            return None
        _,rx,ry,rw,rh,role,*_=found[0]
        fields=(x,y,x+w,y+h,x+rx,y+ry,x+rx+rw,y+ry+rh,role,y+top)
        if any(type(v) is not int or abs(v)>100000 for v in fields):
            return None
        return ",".join(map(str,fields))
    except (KeyError,TypeError,ValueError,IndexError):
        return None


def probe_history_bottom(hybrid, focus, geometry, data, composer, authorize, *, deadline):
    """Return True at newest view, False at non-newest, None if unproved.

    Never scroll/paste or inspect text; output parser accepts only fixed
    receipts. Must run inside the caller's desktop transaction.
    """
    spec=viewport_spec(data,composer,geometry)
    if spec is None:
        return None
    shell=Shell(focus.window,focus.pid,focus.process_start,focus.title,geometry[2],geometry[3])
    def guard():
        authorize()
        hybrid._guard_room(focus,authorize)
        return tuple(_geometry(shell))==tuple(geometry)
    if deadline-time.monotonic()<.3 or not guard():
        return None
    try:
        remaining=deadline-time.monotonic()
        if remaining<.2:
            return None
        receipt=_run("wine","/opt/kakao/kakao-accessibility.exe",
                     "probe_history_bottom",focus.title,spec,timeout=min(2.5,remaining-.1),expected_xid=focus.window)
    except (DesktopError,OSError):
        return None
    if deadline<=time.monotonic() or not guard():
        return None
    if receipt in _POSITIVE:
        return True
    if receipt in _NEGATIVE:
        return False
    return None
