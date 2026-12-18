"""One recipient-independent send workflow: UIA geometry, OCR text, existing input.

All interactions remain in the authenticated desktop transaction. OCR never
chooses coordinates; an exact title, stable UIA row, and exact draft are required.
No enrollment coordinates, fuzzy name matching, or repeat send keys.
"""
from __future__ import annotations

import base64
import time
from io import BytesIO
import unicodedata

from PIL import ImageChops

from app import accessibility_navigation as nav
from app.accessibility_overlay import inspect, parse, _crop, same_frame
from app.auto_self_room import AutoSelfRoom, _geometry, _main_shell
from app.closed_room_target import NativeSearch, Shell, shell_identity, verified_new_foreground
from app.desktop_control import DesktopError, DesktopControl, _run
from app.internal_draft import current_focus, paste_draft, temporary_clipboard
from app.internal_room_target import RoomTargetError, _unique_candidate, assert_unique_room
from app.internal_self_test import SendUnconfirmed, verify_test_draft
from app.named_chat import NamedChatError
from app.operation_log import Phase, phase
from app.wine_list_previews import _ocr


def _reject(code):
    raise NamedChatError(code, 409)


def _norm(value):
    return unicodedata.normalize("NFC", value)


def _exact_ocr(image, rect, expected, *, self_badge=False):
    """Read only this accessible element. Never use OCR coordinates for input."""
    expected = _norm(expected)
    for mode in (7, 6, 11):
        rows = [row for row in _ocr(image, rect, psm=mode) if row]
        if not rows or min(word.confidence for row in rows for word in row) < 55:
            continue
        lines = [" ".join(w.text for w in sorted(row, key=lambda w: w.x)) for row in rows]
        actual = _norm(" ".join(lines))
        if actual == expected or (self_badge and actual == "나 " + expected):
            return True
    return False


def _image(data):
    return _crop(base64.b64decode(data["png"]), [0, 0, *data["bounds"][2:]])


def _rect(row):
    x,y,w,h = row[1:5]
    return x,y,x+w,y+h


def _same_pixels(first, second):
    if first.size != second.size:
        return False
    delta = ImageChops.difference(first, second).getbbox()
    return delta is None or (delta[2]-delta[0]<=3 and 6<=delta[3]-delta[1]<=32)


def _row(data, name):
    # Uniqueness uses all structural rows, not just successfully read labels.
    width=data["bounds"][2]
    rows=[r for r in data["rows"] if r[5] in {50007,50029}
          and r[1]>=width/7 and r[2]>=110 and r[3]>=width/3 and r[4]<=110]
    if len(rows)!=1:
        _reject("room_ambiguous" if rows else "hybrid_result_unverified")
    row=rows[0]
    if not nav._hit(row) or row[8] not in {4,5}:
        _reject("hybrid_result_unverified")
    x,y,right,bottom=_rect(row)
    # The title occupies the upper part of one ListItem (the lower line is
    # the preview). Read that area only, not a private message preview.
    img=_image(data)
    title=(x+min(45,(right-x)//5),y,right,min(bottom,y+max(26,(bottom-y)//2)))
    exact = bool(row[10]&2048)
    if not exact and not _exact_ocr(img,title,name,self_badge=True):
        _reject("hybrid_result_unverified")
    return row


class HybridRoom:
    def __init__(self, *, desktop=None, native=None):
        self.desktop=desktop or DesktopControl()
        self.native=native or NativeSearch()

    def _guard_shell(self,shell):
        self.native.guard(shell)
        return _geometry(shell)

    def _observe(self,authorize,name):
        for attempt in range(2):
            try:
                return inspect(authorize,self.desktop,target_name=name)
            except DesktopError as exc:
                if str(exc)!="accessibility_frame_changed" or attempt:
                    raise
                time.sleep(.25)

    def _click_main(self,shell,data,row,authorize):
        authorize()
        self._guard_shell(shell)
        if not nav._hit(row):
            _reject("hybrid_control_unverified")
        if not same_frame(_image(data),_crop(self.desktop.screenshot_png(),data["bounds"]),data):
            _reject("hybrid_frame_changed")
        x,y,_,_=data["bounds"]
        a,b,w,h=row[1:5]
        self.desktop.click(x+a+w//2,y+b+h//2)
        self._guard_shell(shell)

    def open(self,name,*,authorize):
        with phase(Phase.ACTIVATE_CLIENT):
            authorize()
            shell=_main_shell()
            self.native.activate(shell)
            data=self._observe(authorize,name)
        with phase(Phase.UIA_TAB):
            if not nav._header(data):
                r=nav.target(data,"chat_tab")
                self._click_main(shell,data,r,authorize)
                time.sleep(.5)
                data=self._observe(authorize,name)
            data,rendered=nav._refresh_logical_chat(data,shell,authorize,self.desktop)
            if not rendered or not nav._header(data):
                _reject("hybrid_control_unverified")
        with phase(Phase.FIND_SEARCH_FIELD):
            # A prior search can be closed via Esc only on the verified main
            # window. Do not overwrite a chat input or enter a second query.
            if nav._search_edit(data) and not nav.visually_empty_search(data):
                self._guard_shell(shell)
                self.desktop.press("Escape")
                time.sleep(.35)
                data=self._observe(authorize,name)
            if not nav._search_edit(data):
                self._click_main(shell,data,nav.target(data,"search_button"),authorize)
                time.sleep(.45)
                data=self._observe(authorize,name)
            data,empty=nav._refresh_search(data,shell,authorize,self.desktop)
            if not empty or not nav._search_edit(data):
                _reject("hybrid_search_empty_unverified")
            row=nav.target(data,"query_self")
        with phase(Phase.ENTER_QUERY):
            self._click_main(shell,data,row,authorize)
            with temporary_clipboard(name.encode("utf-8")):
                self._guard_shell(shell)
                self.desktop.press("ctrl+v")
                time.sleep(.75)
            copied=False
            try:
                self.native.verify_query(shell,name)
                copied=True
            except DesktopError:
                pass  # A fixed OCR check follows; never retype.
            authorize()
            AutoSelfRoom(desktop=self.desktop,native=self.native).repaint(shell)
            data=self._observe(authorize,name)
            if not nav._header(data) or not nav._search_edit(data):
                _reject("hybrid_control_unverified")
            if not copied and not _exact_ocr(_image(data),_rect(nav.target(data,"query_self")),name):
                _reject("hybrid_query_unverified")
        with phase(Phase.SELECT_ROOM):
            row=_row(data,name)
            # No pre-existing same-title window is treated as proof of identity.
            # If already open, fail closed; use the search result on a fresh room.
            try:
                _unique_candidate(name)
            except RoomTargetError as exc:
                if exc.code!="room_not_found":
                    raise
            else:
                _reject("close_self_chat_first")
            authorize()
            self._guard_shell(shell)
            if not same_frame(_image(data),_crop(self.desktop.screenshot_png(),data["bounds"]),data):
                _reject("hybrid_frame_changed")
            x,y,_,_=data["bounds"]
            a,b,w,h=row[1:5]
            self.native.choose(shell,(x+a+w//2,y+b+h//2),2)
        with phase(Phase.VERIFY_NEW_WINDOW):
            deadline=time.monotonic()+4
            while time.monotonic()<deadline:
                try:
                    focus=verified_new_foreground(name)
                except RoomTargetError as exc:
                    if exc.code!="room_not_found":
                        raise
                else:
                    if focus.window==shell.id or (focus.pid,focus.process_start)!=(shell.pid,shell.process_start):
                        _reject("hybrid_window_unverified")
                    self._guard_room(focus,authorize)
                    return focus
                time.sleep(.15)
            _reject("hybrid_window_unverified")

    def _guard_room(self,focus,authorize):
        authorize()
        if current_focus()!=focus:
            _reject("hybrid_window_unverified")
        assert_unique_room(focus.title,focus)

    def _snapshot_room(self,focus,authorize):
        self._guard_room(focus,authorize)
        geo=self.desktop.window_geometry(focus.window)
        shell=Shell(focus.window,focus.pid,focus.process_start,focus.title,geo["width"],geo["height"])
        g1=_geometry(shell)
        before=self.desktop.screenshot_png()
        data=parse(_run("wine","/opt/kakao/kakao-accessibility.exe","inspect_room",focus.title,timeout=16))
        rect=data["bounds"]
        if any(abs(a-b)>16 for a,b in zip(rect,g1)) or _geometry(shell)!=g1:
            _reject("hybrid_window_unverified")
        rows=[r for r in data["rows"] if r[5]==50004 and r[7] and
              r[2]>=rect[3]*.65 and r[3]>=rect[2]/3 and nav._hit(r)]
        if len(rows)!=1:
            _reject("hybrid_composer_unverified")
        row=rows[0]
        first=_crop(before,rect).crop(_rect(row))
        second=_crop(self.desktop.screenshot_png(),rect).crop(_rect(row))
        self._guard_room(focus,authorize)
        if _geometry(shell)!=g1 or not _same_pixels(first,second):
            _reject("hybrid_frame_changed")
        return data,row,second

    def _repaint(self,focus,authorize):
        self._guard_room(focus,authorize)
        _run("xdotool","windowminimize",str(focus.window),timeout=1)
        time.sleep(.22)
        if _unique_candidate(focus.title)!=focus:
            _reject("hybrid_window_unverified")
        self.desktop.activate_window(focus.window)
        time.sleep(.55)
        self._guard_room(focus,authorize)

    def _click_composer(self,focus,data,row,image,authorize):
        self._guard_room(focus,authorize)
        current=_crop(self.desktop.screenshot_png(),data["bounds"]).crop(_rect(row))
        if not _same_pixels(image,current):
            _reject("hybrid_frame_changed")
        x,y,_,_=data["bounds"]
        a,b,w,h=row[1:5]
        self.desktop.click(x+a+w//2,y+b+h//2)
        self._guard_room(focus,authorize)
        if not _same_pixels(image,_crop(self.desktop.screenshot_png(),data["bounds"]).crop(_rect(row))):
            _reject("hybrid_frame_changed")

    def paste(self,focus,text,*,authorize):
        data,row,image=self._snapshot_room(focus,authorize)
        if row[10]&1024 or (not row[10]&512 and not _exact_ocr(image,(0,0,*image.size),"메시지 입력")):
            _reject("hybrid_composer_not_empty")
        self._click_composer(focus,data,row,image,authorize)
        paste_draft(text,window_id=focus.window,expected_title=focus.title)
        self._repaint(focus,authorize)

    def verify(self,focus,text,*,authorize):
        data,row,image=self._snapshot_room(focus,authorize)
        if row[10]&512:
            _reject("hybrid_draft_unverified")
        # Exact clipboard readback is preferred. OCR independently proves the
        # actual rendered composer when Wine offers no text readback.
        self._click_composer(focus,data,row,image,authorize)
        try:
            verify_test_draft(focus,text)
        except DesktopError:
            data,row,image=self._snapshot_room(focus,authorize)
            if not _exact_ocr(image,(0,0,*image.size),text):
                _reject("hybrid_draft_unverified")
        self._guard_room(focus,authorize)
        return self._snapshot_room(focus,authorize)

    def send(self,focus,text,*,authorize,before_dispatch):
        data,row,image=self.verify(focus,text,authorize=authorize)
        self._click_composer(focus,data,row,image,authorize)
        before_dispatch()
        try:
            self._guard_room(focus,authorize)
            if not _same_pixels(image,_crop(self.desktop.screenshot_png(),data["bounds"]).crop(_rect(row))):
                raise SendUnconfirmed()
            self.desktop.press("Return")
        except DesktopError:
            raise SendUnconfirmed() from None
        # Cosmetic repaint cannot trigger another send.
        try:
            self._repaint(focus,authorize)
        except DesktopError:
            pass
