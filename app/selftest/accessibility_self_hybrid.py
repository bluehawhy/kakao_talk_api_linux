"""Scoped self-chat smoke test: accessible selection, existing server input.

This separate endpoint cannot send to arbitrary rooms or messages. A fresh
one-use visual proof complements Windows accessibility when Wine lacks actions
or value patterns; it never overrides a known different room or draft.
"""
from __future__ import annotations

import base64
import hashlib
from io import BytesIO
import os
from pathlib import Path
import secrets
from threading import Lock
import time

from PIL import ImageChops

from app.uia import accessibility_navigation as nav
from app.uia.accessibility_overlay import _crop, parse, same_frame
from app.handler.auto_self_room import _geometry
from app.handler.closed_room_target import NativeSearch, Shell, shell_identity, verified_new_foreground
from app.desktop.desktop_control import DesktopControl, DesktopError, _run, desktop_transaction
from app.handler.internal_draft import current_focus, paste_draft
from app.handler.internal_room_target import RoomTargetError, _unique_candidate, assert_unique_room
from app.selftest.internal_self_test import TEST_MESSAGE
from app.handler.named_chat import Ledger
from app.handler.web_chat_send import WebChatSend


def _owner():
    name=os.environ.get("KAKAO_WEB_AUTO_SELF_CHAT_NAME","")
    if not NativeSearch.unicode_keys(name):
        raise DesktopError("self_not_configured")
    return name


def _hash(session):
    return hashlib.sha256(session.encode()).digest()


def _candidate(data):
    rows=[r for r in data["rows"] if r[8]==4 and r[5] in {50007,50029}
          and r[10]&2048 and nav._hit(r)]
    if len(rows)==1:
        return rows[0]
    if rows:
        return None
    # Only unnamed accessible results can use the visual self-badge proof,
    # and only if the whole visible result list contains exactly one row.
    width=data["bounds"][2]
    visible=[r for r in data["rows"] if r[5] in {50007,50029} and
             r[1]>=width/7 and r[2]>=110 and r[3]>=width/3 and r[4]<=110]
    if len(visible)==1 and visible[0][8]==5 and visible[0][10]&8192 and nav._hit(visible[0]):
        return visible[0]
    return None


def _area(data,row):
    x,y,w,h=data["bounds"]
    frame=_crop(base64.b64decode(data["png"]),[0,0,w,h])
    return frame.crop((row[1],row[2],row[1]+row[3],row[2]+row[4]))


def _same_crop(first,second):
    if first.size!=second.size:
        return False
    delta=ImageChops.difference(first,second).getbbox()
    return delta is None or (delta[2]-delta[0]<=3 and 6<=delta[3]-delta[1]<=32)


class HybridSelf:
    def __init__(self, ledger=None):
        self.ledger=ledger if ledger is not None else Ledger(Path("/data/wine/.kakao-hybrid-self-v1.sqlite3"))
        self.lock=Lock()
        self.tickets={}
        self.opened=None

    def _issue(self,session,stage,identity,data,row):
        token=secrets.token_urlsafe(24)
        now=time.monotonic()
        with self.lock:
            for key,value in list(self.tickets.items()):
                if value[0]<=now:
                    del self.tickets[key]
            while len(self.tickets)>=8:
                del self.tickets[next(iter(self.tickets))]
            self.tickets[token]=(now+60,_hash(session),stage,identity,
                                 tuple(data["bounds"]),tuple(row[1:6]),_area(data,row))
        return token

    def _consume(self,session,token,stage,identity,data,row):
        with self.lock:
            entry=self.tickets.pop(token,None)
        if entry is None:
            raise DesktopError("self_ticket_invalid")
        expires,owner,kind,pinned,bounds,rect,crop=entry
        if (expires<=time.monotonic() or owner!=_hash(session) or kind!=stage or
                pinned!=identity or bounds!=tuple(data["bounds"]) or rect!=tuple(row[1:6]) or
                not _same_crop(crop,_area(data,row))):
            raise DesktopError("self_ticket_invalid")

    def preview_open(self,session,data):
        # Only a single exact configured owner name is even a candidate.
        # Operator must also verify the '나' badge on the current screenshot.
        row=_candidate(data)
        if not row or not nav._header(data) or not nav._search_edit(data):
            return None
        name=_owner()
        if not row[10]&(2048|8192) or not name:
            return None
        xid=int(_run("xdotool","getactivewindow",timeout=1))
        shell=shell_identity(xid,focused=True)
        return self._issue(session,"open",shell,data,row)

    def open(self,session,token,authorize):
        name=_owner()
        with desktop_transaction(timeout=5):
            authorize()
            xid=int(_run("xdotool","getactivewindow",timeout=1))
            shell=shell_identity(xid,focused=True)
            try:
                _unique_candidate(name)
            except RoomTargetError as exc:
                if exc.code!="room_not_found":
                    raise
            else:
                raise DesktopError("close_existing_self_room")
            control=DesktopControl()
            data=nav._observe(authorize,control)
            row=_candidate(data)
            if not row or not nav._header(data) or not nav._search_edit(data):
                raise DesktopError("self_result_unverified")
            self._consume(session,token,"open",shell,data,row)
            x,y,w,h=data["bounds"]
            point=(x+row[1]+row[3]//2,y+row[2]+row[4]//2)
            authorize()
            if shell_identity(xid,focused=True)!=shell:
                raise DesktopError("self_result_unverified")
            first=_crop(base64.b64decode(data["png"]),[0,0,w,h])
            latest=_crop(control.screenshot_png(),data["bounds"])
            if not same_frame(first,latest,data):
                raise DesktopError("self_result_unverified")
            native=NativeSearch()
            native.choose(shell,point,2)
            deadline=time.monotonic()+4
            while time.monotonic()<deadline:
                try:
                    focus=verified_new_foreground(name)
                except RoomTargetError as exc:
                    if exc.code!="room_not_found":
                        raise
                else:
                    if focus.window==shell.id or (focus.pid,focus.process_start)!=(shell.pid,shell.process_start):
                        raise DesktopError("self_window_unverified")
                    assert_unique_room(name,focus)
                    self.opened=(_hash(session),focus,time.monotonic()+600)
                    return {"state":"self_opened"}
                time.sleep(.15)
            raise DesktopError("self_window_unverified")

    def _focus(self,session):
        name=_owner()
        opened=self.opened
        if not opened or opened[0]!=_hash(session) or opened[2]<=time.monotonic():
            raise DesktopError("self_open_proof_required")
        focus=opened[1]
        if current_focus()!=focus or focus.title!=name:
            raise DesktopError("self_window_unverified")
        assert_unique_room(name,focus)
        return focus

    def repaint_room(self,session,authorize):
        """Recover white content only; never minimize or activate another window."""
        from app.handler.hybrid_room import HybridRoom
        from app.handler.named_chat import NamedChatError
        from app.desktop.window_render import recover_room
        authorize()
        focus=self._focus(session)
        try:
            evidence,_=recover_room(HybridRoom(),focus,authorize)
        except NamedChatError:
            raise DesktopError("self_window_unverified") from None
        if evidence in {"white_blank","window_unverified"} or self._focus(session)!=focus:
            raise DesktopError("self_window_unverified")

    def _room_snapshot(self,session,authorize,*,allow_repaint=True):
        authorize()
        focus=self._focus(session)
        control=DesktopControl()
        geo=control.window_geometry(focus.window)
        shell=Shell(focus.window,focus.pid,focus.process_start,focus.title,geo["width"],geo["height"])
        g1=_geometry(shell)
        before=control.screenshot_png()
        data=parse(_run("wine","/opt/kakao/kakao-accessibility.exe","inspect_room",focus.title,timeout=16,expected_xid=focus.window))
        rect=data["bounds"]
        if self._focus(session)!=focus or _geometry(shell)!=g1 or any(abs(a-b)>16 for a,b in zip(rect,g1)):
            raise DesktopError("self_window_unverified")
        height=rect[3]
        rows=[r for r in data["rows"] if r[5]==50004 and r[7] and r[2]>=height*.65
              and r[3]>=rect[2]/3 and nav._hit(r)]
        if len(rows)!=1:
            raise DesktopError("self_composer_unverified")
        row=rows[0]
        first=_crop(before,rect)
        from app.desktop.window_render import room_surface_state
        if room_surface_state(first)=="white_blank":
            if not allow_repaint:
                raise DesktopError("self_window_unverified")
            self.repaint_room(session,authorize)
            return self._room_snapshot(session,authorize,allow_repaint=False)
        second=_crop(control.screenshot_png(),rect)
        box=(row[1],row[2],row[1]+row[3],row[2]+row[4])
        if self._focus(session)!=focus or _geometry(shell)!=g1 or not _same_crop(first.crop(box),second.crop(box)):
            raise DesktopError("self_composer_changed")
        stream=BytesIO()
        second.save(stream,format="PNG")
        data["png"]=base64.b64encode(stream.getvalue()).decode()
        return focus,data,row

    def preview_composer(self,session,authorize,stage):
        if stage not in {"draft","send"}:
            raise DesktopError("invalid_self_stage")
        with desktop_transaction(timeout=4):
            focus,data,row=self._room_snapshot(session,authorize)
            if stage=="draft" and row[10]&1024:
                raise DesktopError("self_composer_not_empty")
            if stage=="send" and row[10]&512:
                raise DesktopError("self_composer_empty")
            # Send proof only after our own paste has been attempted in this
            # exactly verified window. No pre-existing drafts can be sent.
            if stage=="send" and getattr(self,"drafted",None)!=(_hash(session),focus):
                raise DesktopError("self_draft_proof_required")
            ticket=self._issue(session,stage,focus,data,row)
            out=BytesIO()
            _area(data,row).save(out,format="PNG")
            return {"png":base64.b64encode(out.getvalue()).decode(),"ticket":ticket,"stage":stage}

    def draft(self,session,token,authorize):
        with desktop_transaction(timeout=5):
            focus,data,row=self._room_snapshot(session,authorize)
            if row[10]&1024:
                raise DesktopError("self_composer_not_empty")
            self._consume(session,token,"draft",focus,data,row)
            if getattr(self,"drafted",None)==(_hash(session),focus):
                raise DesktopError("self_draft_already_attempted")
            x,y,w,h=data["bounds"]
            authorize()
            self._focus(session)
            DesktopControl().click(x+row[1]+row[3]//2,y+row[2]+row[4]//2)
            self._focus(session)
            self.drafted=(_hash(session),focus)
            paste_draft(TEST_MESSAGE,window_id=focus.window,expected_title=focus.title)
            # The prior self-search proved Wine can update its internal state
            # while retaining stale pixels. Repaint the exact room before visual
            # readback; never issue a second paste.
            try:
                self.repaint_room(session,authorize)
            except DesktopError:
                return {"state":"draft_render_unconfirmed"}
            return {"state":"draft_dispatched"}

    def send(self,session,token,request_id,authorize):
        name=_owner()
        fingerprint=WebChatSend._fingerprint(name,TEST_MESSAGE)
        with desktop_transaction(timeout=5):
            authorize()
            previous=self.ledger.read(request_id)
            if previous:
                if previous[0]!=fingerprint:
                    raise DesktopError("self_request_conflict")
                return {"state":WebChatSend._visible(previous[1])}
            focus,data,row=self._room_snapshot(session,authorize)
            if getattr(self,"drafted",None)!=(_hash(session),focus) or row[10]&512:
                raise DesktopError("self_draft_proof_required")
            # The operator has confirmed the exact fixed text in the accessible
            # composer preview. The one-use token proves the same pixels now.
            self._consume(session,token,"send",focus,data,row)
            self.drafted=None
            self.ledger.begin(request_id,fingerprint)
            authorize()
            self._focus(session)
            # Recheck freshly captured composer pixels once more before send.
            first=_area(data,row)
            x,y,w,h=data["bounds"]
            latest=_crop(DesktopControl().screenshot_png(),data["bounds"]).crop(
                (row[1],row[2],row[1]+row[3],row[2]+row[4]))
            if not _same_crop(first,latest):
                self.ledger.change(request_id,"prepared","blocked")
                raise DesktopError("self_composer_changed")
            # Refocus the resolved composer, not a generic active chat.
            control=DesktopControl()
            control.click(x+row[1]+row[3]//2,y+row[2]+row[4]//2)
            self._focus(session)
            current=_crop(control.screenshot_png(),data["bounds"]).crop(
                (row[1],row[2],row[1]+row[3],row[2]+row[4]))
            if not _same_crop(first,current):
                self.ledger.change(request_id,"prepared","blocked")
                raise DesktopError("self_composer_changed")
            authorize()
            self.ledger.change(request_id,"prepared","dispatching")
            try:
                self._focus(session)
                control.press("Return")
            except DesktopError:
                self.ledger.change(request_id,"dispatching","dispatch_unknown")
                return {"state":"dispatch_unknown"}
            self.ledger.change(request_id,"dispatching","dispatched_unconfirmed")
            # Rendering is only for delivery verification; never retry Enter.
            try:
                self.repaint_room(session,authorize)
            except DesktopError:
                pass
            return {"state":"dispatched_unconfirmed"}
