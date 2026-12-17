"""Accessibility-selected navigation with existing server X11 mouse input.

Only fixed public menu controls are allowed. Neither snapshot numbers nor
client coordinates can select an action. Room and message guards remain intact.
"""
from __future__ import annotations

import base64
import time

from app.accessibility_overlay import _crop, inspect
from app.auto_self_room import AutoSelfRoom, Frame, _geometry
from app.closed_room_target import shell_identity
from app.desktop_control import DesktopControl, DesktopError, _run, desktop_transaction


class NavigationError(DesktopError):
    pass


def _hit(row):
    flags=row[10]
    # Even when UIA cannot prove exact object identity, actual Win32 hit root
    # and PID must both agree. Contradictory concrete HWND evidence is fatal.
    return (flags & 48) == 48 and (not flags & 1 or (flags & 6)==6)


def _header(data):
    width=data["bounds"][2]
    return any(r[7] and r[8]==1 and _hit(r) and r[5] in {50018,50019,50020,50025,50033,50034,50035}
               and width/7<=r[1]<width*3/5 and 0<=r[2]<76 and r[4]<=48
               for r in data["rows"])


def visually_chat(data):
    """Verify only the public rendered heading, not OCR-based target selection."""
    x,y,w,h=data["bounds"]
    image=_crop(base64.b64decode(data["png"]),[0,0,w,h])
    heading=AutoSelfRoom.header(Frame(image,x,y))
    return bool(heading and heading[0]=="채팅")


def _refresh_logical_chat(data,shell,authorize,control):
    # A stale Friends surface may coexist with a valid Chats UIA tree in Wine.
    # Repaint once, never click the tab a second time and never assume success.
    if not _header(data):
        return data,False
    if visually_chat(data):
        return data,True
    print("KAKAO_UIA_NAVIGATION repaint: logical_chat_render_mismatch",flush=True)
    authorize()
    AutoSelfRoom(desktop=control).repaint(shell)
    refreshed=inspect(authorize,control)
    return refreshed,_header(refreshed) and visually_chat(refreshed)


def _search_edit(data):
    width=data["bounds"][2]
    return any(r[5]==50004 and r[7] and _hit(r) and r[1]>=width/7
               and 25<=r[2]<=108 and r[4]<=100 and r[3]>=width/8
               for r in data["rows"])


def target(data, action):
    width=data["bounds"][2]
    if action=="chat_tab":
        rows=[r for r in data["rows"] if r[7] and r[8]==1 and r[5]==50019 and
              r[1]<width/7 and 0<=r[2]<145 and r[3]<=width/3]
    elif action=="search_button":
        if not _header(data):
            raise NavigationError("chat_view_unverified")
        rows=[r for r in data["rows"] if r[7] and r[8]==2 and r[5]==50000 and
              r[1]>=width/7 and 26<=r[2]<76 and 12<=r[3]<=width/3]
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
    raise NavigationError("unknown_navigation")


def navigate(action, authorize, control=None):
    control=control or DesktopControl()
    with desktop_transaction(timeout=2):
        authorize()
        xid=int(_run("xdotool","getactivewindow",timeout=1))
        shell=shell_identity(xid,focused=True)
        geom=_geometry(shell)
        before=inspect(authorize,control)
        if _header(before):
            before,rendered=_refresh_logical_chat(before,shell,authorize,control)
            if not rendered:
                return {"state":"render_unconfirmed","action":action}
            if _state(before,action):
                return {"state":"already_verified","action":action}
        row=target(before,action)
        x,y,w,h=before["bounds"]
        px=x+row[1]+row[3]//2
        py=y+row[2]+row[4]//2
        gx,gy,gw,gh=geom
        if not (gx<=px<gx+gw and gy<=py<gy+gh):
            raise NavigationError("navigation_target_unverified")
        # Before any click, recheck both the main-window identity and the exact
        # same captured pixels. Authorization precedes the final read-only check.
        authorize()
        if shell_identity(xid,focused=True)!=shell or _geometry(shell)!=geom:
            raise NavigationError("navigation_window_changed")
        reference=_crop(base64.b64decode(before["png"]),[0,0,w,h])
        current=_crop(control.screenshot_png(),before["bounds"])
        if reference.tobytes()!=current.tobytes():
            raise NavigationError("navigation_frame_changed")
        if shell_identity(xid,focused=True)!=shell or _geometry(shell)!=geom:
            raise NavigationError("navigation_window_changed")
        print("KAKAO_UIA_NAVIGATION dispatch", action, flush=True)
        try:
            control.click(px,py)
        except DesktopError:
            return {"state":"navigation_unconfirmed","action":action}
        # Never repeat a click if the result cannot be verified.
        time.sleep(.5)
        try:
            after=inspect(authorize,control)
            if _header(after):
                after,rendered=_refresh_logical_chat(after,shell,authorize,control)
                if not rendered:
                    return {"state":"render_unconfirmed","action":action}
        except (DesktopError,ValueError,OSError):
            return {"state":"navigation_unconfirmed","action":action}
        if shell_identity(xid,focused=True)!=shell or _geometry(shell)!=geom:
            return {"state":"navigation_unconfirmed","action":action}
        if _state(after,action):
            return {"state":"navigation_verified","action":action}
        return {"state":"navigation_unconfirmed","action":action}
