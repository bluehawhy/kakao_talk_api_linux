"""Read-only, viewer-authenticated UIA geometry compared to a stable X11 frame.

No user text or native handles are returned. The numbered rows are diagnostic
and must never become click targets. Existing send ownership guards are unchanged.
"""
from __future__ import annotations

import base64
from io import BytesIO
import json
import os

from PIL import Image, ImageChops

from app.auto_self_room import _geometry
from app.closed_room_target import NativeSearch, shell_identity
from app.desktop_control import DesktopError, DesktopControl, _run, desktop_transaction


def parse(raw):
    if len(raw) > 65536:
        raise ValueError("oversized")
    data = json.loads(raw)
    if not isinstance(data, dict) or not {"bounds", "total", "rows"} <= set(data) <= {"bounds", "total", "rows", "name_evidence"}:
        raise ValueError("invalid schema")
    bounds, total, rows = data["bounds"], data["total"], data["rows"]
    if (not isinstance(bounds, list) or len(bounds) != 4 or
            not all(type(x) is int for x in bounds) or
            not (0 <= bounds[0] <= 10000 and 0 <= bounds[1] <= 10000 and
                 1 <= bounds[2] <= 4096 and 1 <= bounds[3] <= 4096) or
            type(total) is not int or not 0 <= total <= 256 or
            not isinstance(rows, list) or len(rows) > total):
        raise ValueError("invalid bounds")
    ids = set()
    for row in rows:
        if (not isinstance(row, list) or len(row) != 11 or
                not all(type(x) is int and x >= 0 for x in row)):
            raise ValueError("invalid row")
        idx,x,y,w,h,role,visible,nav,label,actions,flags = row
        if (idx in ids or not 1 <= idx <= total or w < 1 or h < 1 or
                x+w > bounds[2] or y+h > bounds[3] or role > 100000 or
                visible > 1 or nav > 1 or label > 5 or actions > 7 or flags > 131071 or
                (not nav and (label or actions or flags & 130800)) or
                (label==4)!=(bool(flags&2048)) or (label==5)!=(bool(flags&8192)) or
                (flags&8192 and role not in {50007,50029}) or
                (flags&6144 and (role not in {50007,50029} or label!=4)) or
                (flags&65536 and (not flags&2048 or role not in {50007,50029} or label!=4)) or
                (flags & 1536 and (role != 50004 or flags & 1536 == 1536))):
            raise ValueError("invalid row values")
        ids.add(idx)
    evidence=data.get("name_evidence",[])
    candidates={r[0] for r in rows if r[10]&2048 and r[10]&48==48}
    seen=set()
    if not isinstance(evidence,list) or len(evidence)>len(candidates):
        raise ValueError("invalid name evidence")
    for ev in evidence:
        if (not isinstance(ev,list) or len(ev)!=7 or not all(type(v) is int for v in ev)):
            raise ValueError("invalid name evidence")
        idx,direct,msaa,children,title,badge,legacy_badge=ev
        if (idx not in candidates or idx in seen or not 0<=direct<=12 or not 0<=msaa<=12 or
                not -1<=children<=256 or any(v not in (0,1) for v in (title,badge,legacy_badge))):
            raise ValueError("invalid name evidence")
        seen.add(idx)
    return data


def _crop(png, rect):
    x,y,w,h = rect
    with Image.open(BytesIO(png)) as image:
        if not (0 <= x < x+w <= image.width and 0 <= y < y+h <= image.height):
            raise ValueError("out of screen")
        return image.crop((x,y,x+w,y+h)).convert("RGB")


def same_frame(first, second, data):
    """Allow only a cursor-sized change within a verified top Edit rectangle.

    Never ignore a general layout change, unread count, list row, or dialog.
    A blinking caret can otherwise prevent every search-field observation.
    """
    if first.size!=second.size:
        return False
    delta=ImageChops.difference(first,second).getbbox()
    if delta is None:
        return True
    left,top,right,bottom=delta
    if right-left>3 or bottom-top>32 or bottom-top<6:
        return False
    search_top=max(108,min(156,data["bounds"][3]*.18))
    edits=[r for r in data["rows"] if r[5]==50004 and r[7]
           and (r[10]&48)==48 and (not r[10]&1 or (r[10]&6)==6) and 25<=r[2]<=search_top
           and r[1]<=left<right<=r[1]+r[3] and r[2]<=top<bottom<=r[2]+r[4]]
    return len(edits)==1


def inspect(authorize, control=None, *, target_name=None, native_context=False):
    control = control or DesktopControl()
    # Never activate any window; the owner chooses the visible Kakao main screen.
    # Two screenshots and independent Win32/X11 geometry prevent stale overlays.
    with desktop_transaction(timeout=2):
        authorize()
        xid = int(_run("xdotool", "getactivewindow", timeout=1))
        shell = shell_identity(xid, focused=True)
        g1 = _geometry(shell)
        before = control.screenshot_png()
        owner=os.environ.get("KAKAO_WEB_AUTO_SELF_CHAT_NAME","")
        args=(("inspect_target",target_name) if target_name is not None else
              ("inspect_owner",owner) if NativeSearch.unicode_keys(owner) else ("inspect","가"))
        data = parse(_run("wine", "/opt/kakao/kakao-accessibility.exe", *args, timeout=16))
        g2 = _geometry(shell)
        if shell_identity(xid, focused=True) != shell or g1 != g2:
            raise DesktopError("accessibility_window_changed")
        rect = data["bounds"]
        # Wine and X11 can disagree by small non-client border dimensions.
        # Never stretch/scale coordinates to force a match.
        if any(abs(a-b) > 16 for a,b in zip(rect,g1)):
            raise DesktopError("accessibility_geometry_mismatch")
        first = _crop(before, rect)
        second = _crop(control.screenshot_png(), rect)
        if (shell_identity(xid, focused=True) != shell or _geometry(shell) != g1 or
                not same_frame(first,second,data)):
            delta=ImageChops.difference(first,second).getbbox() if first.size==second.size else None
            print("KAKAO_UIA_OVERLAY frame_changed", {"delta": delta, "edit_candidates":sum(r[5]==50004 for r in data["rows"])}, flush=True)
            raise DesktopError("accessibility_frame_changed")
        authorize()
        stream = BytesIO()
        second.save(stream, format="PNG")
        data["png"] = base64.b64encode(stream.getvalue()).decode("ascii")
        if native_context:
            # Internal action proof only. The public diagnostic never receives
            # native window handles, process identifiers or internal geometry.
            data["_native_shell"]=shell
            data["_native_geometry"]=g1
        return data


def inspect_login(authorize):
    """Metadata only; never capture or return a screenshot or issue action tickets."""
    with desktop_transaction(timeout=2):
        authorize()
        xid = int(_run("xdotool", "getactivewindow", timeout=1))
        shell = shell_identity(xid, focused=True)
        geometry = _geometry(shell)
        raw = _run("wine", "/opt/kakao/kakao-accessibility.exe", "inspect_login", "가", timeout=16)
        if len(raw) > 16384:
            raise ValueError("oversized login metadata")
        data = json.loads(raw)
        if not isinstance(data, dict) or set(data) != {"bounds", "edits"}:
            raise ValueError("invalid login metadata")
        bounds, edits = data["bounds"], data["edits"]
        if (not isinstance(bounds, list) or len(bounds) != 4 or
                any(type(v) is not int for v in bounds) or
                not (0 <= bounds[0] <= 10000 and 0 <= bounds[1] <= 10000 and
                     1 <= bounds[2] <= 4096 and 1 <= bounds[3] <= 4096) or
                not isinstance(edits, list) or len(edits) > 256):
            raise ValueError("invalid login geometry")
        for row in edits:
            if (not isinstance(row, list) or len(row) != 8 or
                    any(type(v) is not int for v in row)):
                raise ValueError("invalid login field")
            x, y, w, h, password, enabled, focusable, focused = row
            if (not (x >= 0 and y >= 0 and w > 0 and h > 0 and
                     x + w <= bounds[2] and y + h <= bounds[3]) or
                    password not in (-1, 0, 1) or
                    any(v not in (0, 1) for v in (enabled, focusable, focused))):
                raise ValueError("invalid login field")
        if shell_identity(xid, focused=True) != shell or _geometry(shell) != geometry:
            raise DesktopError("accessibility_window_changed")
        if any(abs(a - b) > 16 for a, b in zip(bounds, geometry)):
            raise DesktopError("accessibility_geometry_mismatch")
        authorize()
        eligible = [r for r in edits if r[5] and r[6]]
        verified = False
        if len(eligible) == 2 and sorted(r[4] for r in eligible) == [0, 1]:
            first, second = sorted(eligible, key=lambda r: r[1])
            # Duplicate or overlapping provider rectangles are not distinct fields.
            verified = first[1] + first[3] <= second[1]
        return {"bounds": bounds, "fields_verified": verified, "edits": [
            {"bounds": r[:4], "is_password": None if r[4] < 0 else bool(r[4]),
             "enabled": bool(r[5]), "focusable": bool(r[6]), "focused": bool(r[7])}
            for r in edits
        ]}
