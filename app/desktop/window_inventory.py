"""Read-only Kakao top-level inventory and explicit opaque-ID activation.

An inventory candidate is NOT a verified chat or an input capability. Window
titles/identifiers are never sufficient permission to send a message.
"""
from dataclasses import dataclass
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from collections import OrderedDict
from threading import Lock

from app.desktop.desktop_control import DesktopControl, DesktopError, _run, desktop_transaction
from app.desktop.window_switch import _native_probe, _x11_foreground, _stacking, _hash, WindowSwitchError, _require_control
from app.handler.internal_draft import Focus, _LOCAL_DISPLAY
from app.handler.auto_self_room import _geometry
from app.handler.closed_room_target import Shell
from app.handler.internal_room_target import _client_ids, _window_title, _window_identity

_TTL = 3600
_ID = re.compile(r"[0-9a-f]{64}\Z")
_MAIN = {"KakaoTalk", "카카오톡"}


class WindowInventoryError(WindowSwitchError):
    pass


@dataclass(frozen=True)
class Observed:
    focus: Focus
    native: object
    rect: tuple

    def identity(self):
        return (self.focus, self.native.hwnd, self.native.pid, self.native.process_start)


def _allowed_title(title):
    return (bool(title.strip()) and len(title) <= 120 and
            all(ch.isprintable() or ch == "\u200d" for ch in title) and
            not any(x in title.casefold() for x in ("setup","installer","login","설치","로그인")))


def _candidate(xid, active, deadline, desktop):
    if not _LOCAL_DISPLAY.fullmatch(os.environ.get("DISPLAY","")):
        raise WindowInventoryError("window_inventory_unavailable")
    title = _window_title(xid, deadline)
    if not _allowed_title(title):
        return None
    # Verify the Linux process first, so foreign windows are never passed to
    # the Wine probe. Native probe separately proves actual XID/HWND/PID.
    focus = _window_identity(xid,title,deadline)
    if time.monotonic()>=deadline:
        raise WindowInventoryError("window_inventory_unavailable")
    geo=desktop.window_geometry(xid)
    shell=Shell(xid,focus.pid,focus.process_start,title,geo["width"],geo["height"])
    rect=tuple(_geometry(shell))
    native = _native_probe(focus)
    x,y,w,h=rect
    nx,ny,nw,nh=native.rect
    if max(abs(a-b) for a,b in zip((x,y,x+w,y+h),(nx,ny,nx+nw,ny+nh)))>48:
        raise WindowInventoryError("window_inventory_geometry_unverified")
    if native.foreground != (xid==active):
        raise WindowInventoryError("window_inventory_changed")
    if (_window_title(xid,deadline)!=title or
            _window_identity(xid,title,deadline)!=focus or tuple(_geometry(shell))!=rect or
            _x11_foreground()!=active):
        raise WindowInventoryError("window_inventory_changed")
    return Observed(focus,native,rect)


class WindowInventory:
    def __init__(self, *, desktop=None, clock=time.monotonic,secret=None):
        self.desktop=desktop or DesktopControl()
        self.clock=clock
        self._secret=secret if secret is not None else secrets.token_bytes(32)
        self._lock=Lock()
        self._known=OrderedDict()

    def _id(self, key, item):
        f=item.focus
        payload=json.dumps([f.window,f.pid,f.process_start,f.title,
                            item.native.hwnd,item.native.pid,item.native.process_start],
                           ensure_ascii=True,separators=(",",":")).encode()
        return hmac.new(self._secret,key+payload,hashlib.sha256).hexdigest()

    def _scan(self, authorize, *, budget=12):
        authorize()
        deadline=time.monotonic()+budget
        active=_x11_foreground()
        ids=_client_ids(deadline)
        observations=[]
        complete=True
        for xid in ids:
            authorize()
            if time.monotonic()>=deadline-1:
                complete=False
                break
            try:
                candidate=_candidate(xid,active,deadline,self.desktop)
            except (DesktopError,ValueError,OSError,UnicodeError,KeyError):
                # Foreign, disappeared, or unprovable windows can't become
                # entries. A partial scan is never presented as exhaustive.
                complete=False
                continue
            if candidate is not None:
                observations.append(candidate)
        if (_x11_foreground()!=active or set(_client_ids(time.monotonic()+1))!=set(ids) or
                len({item.native.hwnd for item in observations})!=len(observations)):
            raise WindowInventoryError("window_inventory_changed")
        authorize()
        return observations,active,complete

    def _scope(self,key,item,verified_open,room_pin,*,remember=True):
        if item.focus.title in _MAIN:
            return "main"
        ident=item.identity()
        # A pin already records native HWND/PID/start. VerifiedOpen is valid
        # only for the exact currently active window observed in this scan.
        pinned=(room_pin is not None and getattr(room_pin,"scope",None)=="room" and
                getattr(room_pin,"focus",None)==item.focus and
                getattr(room_pin,"native",None) is not None and
                (room_pin.native.hwnd,room_pin.native.pid,room_pin.native.process_start)==ident[1:])
        now=self.clock()
        with self._lock:
            self._known=OrderedDict((k,v) for k,v in self._known.items() if v>now)
            pair=(key,ident)
            conflict=room_pin is not None and getattr(room_pin,"focus",None)==item.focus and not pinned
            if conflict:
                if remember:
                    self._known.pop(pair,None)
                return "popup_or_unverified"
            if pinned or (isinstance(verified_open,Focus) and verified_open==item.focus and item.native.foreground):
                if not remember:
                    return "room"
                self._known[pair]=now+_TTL
                self._known.move_to_end(pair)
                while len(self._known)>64:
                    self._known.popitem(last=False)
            return "room" if pair in self._known else "popup_or_unverified"

    def presence(self,authorization,authorize,*,verified_open=None,room_pin=None):
        """Status-only view of the switcher. Never issue IDs, pin rooms or activate."""
        key=_hash(authorization)
        with desktop_transaction(timeout=.3):
            rows,_,_=self._scan(authorize,budget=4)
            # A partial scan may prove presence but cannot prove absence.
            for row in rows:
                if row.focus.title in _MAIN:
                    return "main" if row.native.foreground else "background_main"
            if any(self._scope(key,row,verified_open,room_pin,remember=False)=="room" for row in rows):
                return "room"
            return "unknown"

    def _public(self,key,item,verified_open,room_pin):
        scope=self._scope(key,item,verified_open,room_pin)
        token=self._id(key,item)
        # Owner explicitly requested the authenticated inventory of actual
        # Kakao window titles. Login/installer and foreign windows were
        # excluded before native binding. Scope remains unverified for an
        # unclassified popup; its title is never a room or action proof.
        return {"id":token,"title":item.focus.title,"scope":scope,"active":item.native.foreground,
                "x11_window":item.focus.window,"hwnd":item.native.hwnd}

    def remember_active(self,authorization,target):
        """Carry a previously verified exact room identity into this viewer's list."""
        if (target is None or target.scope!="room" or not target.native.foreground or
                target.room_evidence=="previously_verified_exact"):
            return
        key=_hash(authorization)
        item=Observed(target.focus,target.native,target.rect)
        with self._lock:
            pair=(key,item.identity())
            self._known[pair]=self.clock()+_TTL
            self._known.move_to_end(pair)
            while len(self._known)>64:
                self._known.popitem(last=False)

    def previous_room(self,authorization,target):
        """Session-scoped historic hint for an already rebound read-only root.

        Both process lifetimes and handles are included; neither a title nor
        an inventory opaque ID suffices. Reading a hint never extends its TTL.
        """
        if target.scope!="room" or not target.native.foreground:
            return False
        key=_hash(authorization)
        item=Observed(target.focus,target.native,target.rect)
        pair=(key,item.identity())
        with self._lock:
            now=self.clock()
            self._known=OrderedDict((k,v) for k,v in self._known.items() if v>now)
            return pair in self._known

    def inventory(self,authorization,authorize,*,verified_open=None,room_pin=None):
        key=_hash(authorization)
        with desktop_transaction(timeout=3):
            try:
                rows,_,complete=self._scan(authorize)
            except (DesktopError,ValueError,OSError,KeyError):
                authorize()
                return {"state":"unverified","windows":[],"complete":False,"active_window_id":None}
            public=[self._public(key,row,verified_open,room_pin) for row in rows]
            return {"state":"verified" if public else "unverified","windows":public,"complete":complete,
                    "active_window_id":next((item["id"] for item in public if item["active"]),None)}

    def activate(self,window_id,authorization,authorize,invalidate,*,verified_open=None,room_pin=None):
        key=_hash(authorization)
        if not isinstance(window_id,str) or not _ID.fullmatch(window_id):
            raise WindowInventoryError("window_inventory_invalid_id")
        attempted=False
        with desktop_transaction(timeout=3):
            authorize()
            try:
                rows,source,_=self._scan(authorize)
                matches=[row for row in rows if hmac.compare_digest(self._id(key,row),window_id)]
                if len(matches)!=1:
                    raise WindowInventoryError("window_inventory_stale")
                selected=matches[0]
                xid=selected.focus.window
                # Rebind after listing and invalidation, before dispatch.
                def refresh(active):
                    authorize()
                    deadline=time.monotonic()+4
                    if xid not in _client_ids(deadline):
                        raise WindowInventoryError("window_inventory_stale")
                    current=_candidate(xid,active,deadline,self.desktop)
                    if current is None or current.identity()!=selected.identity():
                        raise WindowInventoryError("window_inventory_stale")
                    return current
                invalidate()
                fresh=refresh(source)
                if fresh!=selected or _x11_foreground()!=source:
                    raise WindowInventoryError("window_inventory_stale")
                already=source==xid
                if not already:
                    def preactivation():
                        authorize()
                        if refresh(source)!=selected or _x11_foreground()!=source:
                            raise WindowInventoryError("window_inventory_stale")
                    _require_control("activate",selected,source,preactivation)
                    attempted=True
                active=refresh(xid)
                if not active.native.foreground:
                    raise WindowInventoryError("window_inventory_unconfirmed")
                def guard():
                    if refresh(xid)!=active:
                        raise WindowInventoryError("window_inventory_unconfirmed")
                guard()
                raised=_require_control("raise",active,xid,guard)
                attempted=True
                final=refresh(xid)
                above=None
                try:
                    stack=_stacking()
                    if xid in stack:
                        above=(source==xid or source not in stack or stack.index(xid)>stack.index(source))
                        above=above and all(stack.index(xid)>=stack.index(row.focus.window)
                            for row in rows if row.focus.window in stack)
                except (DesktopError,ValueError,OSError):
                    pass
                if not final.native.foreground or above is False:
                    raise WindowInventoryError("window_inventory_unconfirmed",attempted=True)
                return {"state":"already_active" if already else "activated",
                        "active_window":self._public(key,final,verified_open,room_pin),
                        "active_window_id":window_id,
                        "raise_requested":bool(raised),"above_verified_windows":above}
            except (DesktopError,ValueError,OSError,KeyError) as exc:
                attempted=attempted or bool(getattr(exc,"attempted",False))
                raise WindowInventoryError("window_inventory_unconfirmed" if attempted else "window_inventory_stale",
                                           attempted=attempted) from None
