"""Read-only, viewer-authenticated UIA geometry compared to a stable X11 frame.

No user text or native handles are returned. The numbered rows are diagnostic
and must never become click targets. Existing send ownership guards are unchanged.
"""
from __future__ import annotations

import base64
from io import BytesIO
import json

from PIL import Image

from app.auto_self_room import _geometry
from app.closed_room_target import shell_identity
from app.desktop_control import DesktopError, DesktopControl, _run, desktop_transaction


def parse(raw):
    if len(raw) > 65536:
        raise ValueError("oversized")
    data = json.loads(raw)
    if not isinstance(data, dict) or set(data) != {"bounds", "total", "rows"}:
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
                visible > 1 or nav > 1 or label > 3 or actions > 7 or flags > 511 or
                (not nav and (label or actions or flags & 240))):
            raise ValueError("invalid row values")
        ids.add(idx)
    return data


def _crop(png, rect):
    x,y,w,h = rect
    with Image.open(BytesIO(png)) as image:
        if not (0 <= x < x+w <= image.width and 0 <= y < y+h <= image.height):
            raise ValueError("out of screen")
        return image.crop((x,y,x+w,y+h)).convert("RGB")


def inspect(authorize, control=None):
    control = control or DesktopControl()
    # Never activate any window; the owner chooses the visible Kakao main screen.
    # Two screenshots and independent Win32/X11 geometry prevent stale overlays.
    with desktop_transaction(timeout=2):
        authorize()
        xid = int(_run("xdotool", "getactivewindow", timeout=1))
        shell = shell_identity(xid, focused=True)
        g1 = _geometry(shell)
        before = control.screenshot_png()
        data = parse(_run("wine", "/opt/kakao/kakao-accessibility.exe", "inspect", "가", timeout=16))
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
                first.tobytes() != second.tobytes()):
            raise DesktopError("accessibility_frame_changed")
        authorize()
        stream = BytesIO()
        second.save(stream, format="PNG")
        data["png"] = base64.b64encode(stream.getvalue()).decode("ascii")
        return data
