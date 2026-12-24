"""Focus only an exact, independently bound Kakao main or verified room window.

No key, pointer, input, send, search, arbitrary browser-supplied HWND/XID,
or UIA operation. A room must have been compared in this viewer session.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
import time
from threading import Lock

from app.handler.auto_self_room import _geometry, _main_shell
from app.handler.closed_room_target import Shell
from app.desktop.desktop_control import DesktopControl, DesktopError, _run, desktop_transaction
from app.handler.internal_draft import Focus
from app.handler.internal_room_target import _unique_candidate, _validate_name

_STACK = re.compile(rb"_NET_CLIENT_LIST_STACKING\(WINDOW\): window id #(.*)\n?\Z")
_XID = re.compile(rb"0x[0-9a-fA-F]{1,8}\Z")
_ROOM_TTL = 3600


class WindowSwitchError(DesktopError):
    def __init__(self, code: str, *, attempted: bool = False):
        self.code=code
        self.attempted=attempted
        super().__init__(code)


@dataclass(frozen=True)
class Native:
    hwnd: int
    pid: int
    process_start: str
    rect: tuple[int,int,int,int]
    foreground: bool


@dataclass(frozen=True)
class Target:
    scope: str
    focus: Focus
    native: Native
    rect: tuple[int,int,int,int]

    def identity(self):
        # The Linux and Windows PID namespaces are independent. Same PID or
        # title alone never substitutes for the exact pinned XID/HWND.
        return (self.scope,self.focus,self.native.hwnd,self.native.pid,self.native.process_start)

    def public(self):
        return {"scope":self.scope,"title":self.focus.title,
                "x11_window":self.focus.window,"hwnd":self.native.hwnd}


@dataclass(frozen=True)
class RoomPin:
    target: Target
    expires: float


def _hash(authorization):
    if not authorization:
        raise WindowSwitchError("window_switch_source_unverified")
    return hashlib.sha256(authorization.encode("utf-8")).digest()


def _native_probe(focus):
    raw=_run("wine","/opt/kakao/kakao-accessibility.exe","probe_window_context",focus.title,
             expected_xid=focus.window,timeout=3)
    if len(raw)>1024:
        raise ValueError("invalid window probe")
    data=json.loads(raw)
    keys={"x11_window","hwnd","pid","process_start","rect","foreground"}
    if (not isinstance(data,dict) or set(data)!=keys or
            type(data["x11_window"]) is not int or data["x11_window"]!=focus.window or
            type(data["hwnd"]) is not int or not 0<data["hwnd"]<=9007199254740991 or
            type(data["pid"]) is not int or not 0<data["pid"]<=0xffffffff or
            type(data["process_start"]) is not str or
            not re.fullmatch(r"[1-9][0-9]{0,19}",data["process_start"]) or
            int(data["process_start"])>=2**64 or type(data["foreground"]) is not bool):
        raise ValueError("invalid window probe")
    rect=data["rect"]
    if (not isinstance(rect,list) or len(rect)!=4 or any(type(x) is not int for x in rect) or
            not (-32768<=rect[0]<=32768 and -32768<=rect[1]<=32768 and
                 1<=rect[2]<=4096 and 1<=rect[3]<=4096)):
        raise ValueError("invalid window probe geometry")
    return Native(data["hwnd"],data["pid"],data["process_start"],tuple(rect),data["foreground"])


def _x11_foreground():
    active=int(_run("xdotool","getactivewindow",timeout=1))
    keyboard=int(_run("xdotool","getwindowfocus",timeout=1))
    if active<=0 or active!=keyboard:
        raise WindowSwitchError("window_switch_source_unverified")
    return active


def _stacking():
    raw=_run("xprop","-root","_NET_CLIENT_LIST_STACKING",timeout=1)
    m=_STACK.fullmatch(raw)
    if not m:
        raise ValueError("window stack unavailable")
    parts=tuple(x.strip() for x in m[1].strip().split(b","))
    if not parts or len(parts)>64 or any(not _XID.fullmatch(x) for x in parts):
        raise ValueError("window stack unavailable")
    ids=tuple(int(x,16) for x in parts)
    if any(not v for v in ids) or len(ids)!=len(set(ids)):
        raise ValueError("window stack unavailable")
    return ids


def _resolve(scope,title,control):
    if scope=="main":
        shell=_main_shell(adaptive=True)
        focus=Focus(shell.id,shell.id,shell.title,shell.pid,shell.process_start)
        return focus,shell
    if scope!="room" or title is None:
        raise WindowSwitchError("window_switch_room_unknown")
    _validate_name(title)
    focus=_unique_candidate(title)
    size=control.window_geometry(focus.window)
    return focus,Shell(focus.window,focus.pid,focus.process_start,focus.title,size["width"],size["height"])


def _measure(scope,title,control):
    """Fresh independent cross-namespace proof, even for an inactive window.

    No image or tree is fetched for a background target. Allow only agreeing
    rectangles (Wine decorations can extend past the X11 client rectangle).
    """
    active=_x11_foreground()
    focus,shell=_resolve(scope,title,control)
    rect=_geometry(shell)
    native=_native_probe(focus)
    if native.foreground!=(active==focus.window):
        raise WindowSwitchError("window_switch_foreground_mismatch")
    x,y,w,h=rect
    nx,ny,nw,nh=native.rect
    if max(abs(a-b) for a,b in zip((x,y,x+w,y+h),(nx,ny,nx+nw,ny+nh)))>48:
        raise WindowSwitchError("window_switch_geometry_unverified")
    if (_resolve(scope,title,control)!=(focus,shell) or _geometry(shell)!=rect or
            _x11_foreground()!=active):
        raise WindowSwitchError("window_switch_target_changed")
    return Target(scope,focus,native,tuple(rect))


class WindowSwitch:
    def __init__(self, *, desktop=None, clock=time.monotonic):
        self.desktop=desktop or DesktopControl()
        self.clock=clock
        self._lock=Lock()
        self._rooms={}

    def _pin(self,authorization):
        key=_hash(authorization)
        with self._lock:
            now=self.clock()
            self._rooms={k:v for k,v in self._rooms.items() if v.expires>now}
            pin=self._rooms.get(key)
            return None if pin is None else pin.target

    def room_title(self,authorization):
        pin=self._pin(authorization)
        return pin.focus.title if pin else None

    def remember_snapshot(self,data,authorization,authorize,*,verified_open):
        """Bind a session's exact active room from a successful scoped UIA read.

        Separate from display evidence: an unavailable probe can't authorize
        a future activation. No raw titles or credentials are logged or stored
        persistently, and the list stays bounded.
        """
        binding=data.get("context_binding")
        title=data.get("_native_scope_title")
        if not binding or binding["scope"]!="room" or not title:
            return self.room_title(authorization)
        key=_hash(authorization)
        with self._lock:
            self._rooms.pop(key,None)
        try:
            # A nonreserved Kakao popup may otherwise have an arbitrary
            # title and its own UIA tree. Only pin an exact room the service
            # actually opened and subsequently compared in this session.
            if (data.get("name_scope")!="verified_chat_room" or data.get("actionable")!=[] or
                    not isinstance(verified_open,Focus) or verified_open!=data.get("_native_room_focus")):
                raise WindowSwitchError("window_switch_room_unverified")
            authorize()
            target=_measure("room",title,self.desktop)
            expected=data["window_identity"]["x11"]
            if (not target.native.foreground or target.focus.window!=binding["x11_window"] or
                    target.focus.pid!=expected["pid"] or target.native.hwnd!=binding["hwnd"] or
                    target.native.pid!=binding["win32_pid"] or list(target.rect)!=expected["rect"] or
                    target.focus!=data.get("_native_room_focus")):
                raise WindowSwitchError("window_switch_target_changed")
            authorize()
        except (DesktopError,ValueError,OSError,KeyError):
            print("KAKAO_WINDOW_SWITCH room_pin_unverified",flush=True)
            return None
        with self._lock:
            now=self.clock()
            self._rooms={k:v for k,v in self._rooms.items() if v.expires>now}
            while len(self._rooms)>=8:
                del self._rooms[next(iter(self._rooms))]
            self._rooms[key]=RoomPin(target,now+_ROOM_TTL)
        print("KAKAO_WINDOW_SWITCH room_pin_verified",target.focus.window,target.native.hwnd,flush=True)
        return title

    def _source(self,pin):
        active=_x11_foreground()
        # Main and known room are resolved by distinct paths. No generic
        # foreground-to-arbitrary-room fallback.
        if pin and active==pin.focus.window:
            source=_measure("room",pin.focus.title,self.desktop)
            if source.identity()!=pin.identity() or not source.native.foreground:
                raise WindowSwitchError("window_switch_source_unverified")
            return source
        source=_measure("main",None,self.desktop)
        if not source.native.foreground or source.focus.window!=active:
            raise WindowSwitchError("window_switch_source_unverified")
        return source

    def activate(self,scope,room_title,authorization,authorize,invalidate):
        if scope not in {"main","room"} or (scope=="main" and room_title is not None):
            raise WindowSwitchError("window_switch_scope_invalid")
        attempted=False
        with desktop_transaction(timeout=3):
            authorize()
            # All viewers share this desktop; none may reuse a pre-switch
            # numbered action ticket. Inspection issues under the same lock.
            invalidate()
            pin=self._pin(authorization)
            if scope=="room":
                if pin is None or room_title is None:
                    raise WindowSwitchError("window_switch_room_unknown")
                if room_title!=pin.focus.title:
                    raise WindowSwitchError("window_switch_room_changed")
                title=pin.focus.title
            else:
                title=None
            try:
                source=self._source(pin)
            except (DesktopError,ValueError,OSError):
                raise WindowSwitchError("window_switch_source_unverified") from None
            try:
                target=_measure(scope,title,self.desktop)
                if scope=="room" and target.identity()!=pin.identity():
                    raise WindowSwitchError("window_switch_room_changed")
                if target.native.foreground!=(target.focus.window==source.focus.window):
                    raise WindowSwitchError("window_switch_foreground_mismatch")
                if source.focus.window!=target.focus.window and source.native.hwnd==target.native.hwnd:
                    raise WindowSwitchError("window_switch_target_changed")
                # Never dispatch through stale authorization, a changed
                # keyboard focus, or a changed native target.
                authorize()
                if _measure(scope,title,self.desktop)!=target or _x11_foreground()!=source.focus.window:
                    raise WindowSwitchError("window_switch_target_changed")
                if _native_probe(source.focus)!=source.native or _x11_foreground()!=source.focus.window:
                    raise WindowSwitchError("window_switch_source_unverified")
                already=source.focus.window==target.focus.window
                if not already:
                    attempted=True
                    try:
                        # One exact EWMH activation, not an Alt+Tab loop. A
                        # timeout might have succeeded; only inspect afterwards.
                        _run("xdotool","windowactivate","--sync",str(target.focus.window),timeout=3)
                    except DesktopError:
                        pass
                active=_measure(scope,title,self.desktop)
                if active.identity()!=target.identity() or not active.native.foreground:
                    raise WindowSwitchError("window_switch_unconfirmed",attempted=attempted)
                # Explicit bounded raise of that exact verified client/frame,
                # not always-on-top, minimization, or moving a different app.
                def guard():
                    authorize()
                    focus,shell=_resolve(scope,title,self.desktop)
                    if (focus!=active.focus or _x11_foreground()!=active.focus.window or
                            tuple(_geometry(shell))!=active.rect or
                            _native_probe(focus)!=active.native or _x11_foreground()!=active.focus.window):
                        raise WindowSwitchError("window_switch_target_changed",attempted=True)
                authorize()
                attempted=True
                raised=self.desktop.raise_active_window(active.focus.window,guard=guard)
                final=_measure(scope,title,self.desktop)
                if final.identity()!=target.identity() or not final.native.foreground:
                    raise WindowSwitchError("window_switch_unconfirmed",attempted=True)
                # A successful raise command is not itself a stacking proof.
                # Check the exact counterpart when it was the original source.
                stack_verified=None
                if source.focus.window!=final.focus.window:
                    try:
                        stack=_stacking()
                        stack_verified=(stack.index(final.focus.window)>stack.index(source.focus.window))
                    except (DesktopError,ValueError,OSError):
                        stack_verified=None
                active=final
                guard()
                result={"state":"already_active" if already else "activated","scope":scope,
                        "active_window":final.public(),"switch_room_title":self.room_title(authorization),
                        "raise_requested":bool(raised),"above_previous_window":stack_verified}
                print("KAKAO_WINDOW_SWITCH",result["state"],scope,final.focus.window,
                      final.native.hwnd,"raise",bool(raised),"above_previous",stack_verified,flush=True)
                return result
            except WindowSwitchError as exc:
                if not attempted:
                    raise
                raise WindowSwitchError("window_switch_unconfirmed",attempted=True) from None
            except (DesktopError,ValueError,OSError,KeyError):
                raise WindowSwitchError("window_switch_unconfirmed" if attempted else "window_switch_target_unverified",
                                        attempted=attempted) from None
