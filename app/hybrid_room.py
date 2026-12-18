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
import os

from PIL import ImageChops

from app import accessibility_navigation as nav
from app.accessibility_overlay import inspect, parse, _crop, same_frame
from app.auto_self_room import AutoSelfRoom, _geometry, _main_shell, _pointer_path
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


def _ocr_names(image, rect):
    reads=set()
    for mode,lang in ((7,"kor+eng"),(7,"kor"),(6,"kor+eng")):
        rows=[r for r in _ocr(image,rect,psm=mode,language=lang,seconds=3.0) if r]
        if len(rows)==1 and min(w.confidence for w in rows[0])>=55:
            reads.add(_norm(" ".join(w.text for w in sorted(rows[0],key=lambda w:w.x))))
    return reads

def _name_match(observed, expected, *, self_badge=False):
    expected=_norm(expected)
    candidates={observed}
    # OCR splits Hangul/punctuation into artificial words. For a name with
    # no spaces, tolerate only spacing, never letter or punctuation changes.
    if not any(c.isspace() for c in expected):
        candidates.add("".join(observed.split()))
    if self_badge and observed.startswith("나 "):
        candidates.add(observed[2:])
        if not any(c.isspace() for c in expected):
            candidates.add("".join(observed[2:].split()))
    return expected in candidates

def _exact_ocr(image, rect, expected, *, self_badge=False):
    """Read only this accessible element. Never use OCR coordinates for input."""
    expected = _norm(expected)
    for mode,lang in ((7,"kor+eng"),(7,"kor"),(6,"kor+eng"),(11,"kor+eng")):
        rows = [row for row in _ocr(image, rect, psm=mode, language=lang, seconds=3.0) if row]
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


def result_rows(data):
    width=data["bounds"][2]
    rows=[r for r in data["rows"] if r[5] in {50007,50029}
          and r[1]>=width/7 and r[2]>=110 and r[3]>=width/3 and r[4]<=110]
    if not rows or len(rows)>12 or any(not nav._hit(r) or r[8] not in {4,5} for r in rows):
        _reject("hybrid_result_unverified")
    return rows


def title_rect(row):
    x,y,right,bottom=_rect(row)
    # Exclude avatar, message preview and right-aligned time/unread badge.
    return (x+min(45,(right-x)//5), y+4,
            right-min(55,(right-x)//6), min(bottom,y+max(30,(bottom-y)//2)))


def _row(data, name):
    rows=result_rows(data)
    img=_image(data)
    matched=[]
    unresolved=False
    print("KAKAO_HYBRID result_rows",len(rows),"uia_exact",sum(bool(r[10]&65536) for r in rows),flush=True)
    for row in rows:
        exact=bool(row[10]&65536)
        if exact:
            matched.append(row)
            continue
        reads=_ocr_names(img,title_rect(row))
        if not reads:
            unresolved=True
        elif any(read == _norm(name) or
                 (bool(row[10]&4096) and read == "나 " + _norm(name)) for read in reads):
            matched.append(row)
    if len(matched)>1:
        _reject("room_ambiguous")
    if len(matched)!=1 or unresolved:
        _reject("hybrid_result_unverified")
    return matched[0]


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

    def prepare_search(self,name,*,authorize,strict=False):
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
            if strict:
                rendered=nav._header(data)
            else:
                data,rendered=nav._refresh_logical_chat(data,shell,authorize,self.desktop)
            if not rendered or not nav._header(data):
                _reject("hybrid_control_unverified")
        with phase(Phase.FIND_SEARCH_FIELD):
            # Unlike a message composer, search text is a disposable filter.
            # The exact owned UIA Edit is sufficient to replace the old query.
            # No OCR of a pale placeholder is required. Never do this in a room.
            if not nav._search_edit(data):
                if strict:
                    # The toolbar button can be unnamed and shift when the
                    # chat pane changes width. The documented search shortcut
                    # only runs in the already verified native Chats window.
                    authorize()
                    self._guard_shell(shell)
                    self.native.shortcut(shell)
                else:
                    self._click_main(shell,data,nav.target(data,"search_button"),authorize)
                time.sleep(.45)
                data=self._observe(authorize,name)
            if not nav._search_edit(data):
                authorize()
                AutoSelfRoom(desktop=self.desktop,native=self.native).repaint(shell)
                data=self._observe(authorize,name)
            if not nav._header(data) or not nav._search_edit(data):
                _reject("strict_uia_search_unverified" if strict else "hybrid_control_unverified")
            row=nav.target(data,"query_self")
        with phase(Phase.ENTER_QUERY):
            self._click_main(shell,data,row,authorize)
            self._guard_shell(shell)
            self.desktop.press("ctrl+a")
            with temporary_clipboard(name.encode("utf-8")):
                self._guard_shell(shell)
                self.desktop.press("ctrl+v")
                time.sleep(.75)
            copied=False
            if not strict:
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
            query_uia=bool(nav.target(data,"query_self")[10]&16384)
            search_reads=set() if strict or query_uia or copied else _ocr_names(_image(data),_rect(nav.target(data,"query_self")))
            query_verified=query_uia or copied or any(_name_match(t,name) for t in search_reads)
            print("KAKAO_HYBRID query_verified",query_verified,"uia",query_uia,flush=True)
        return shell,data,query_verified

    def open(self,name,*,authorize):
        shell,data,query_verified=self.prepare_search(name,authorize=authorize)
        # The search string is a filter, not the identity. If OCR cannot
        # read it, independently verified unique result+native title suffices.
        row=_row(data,name)
        return self.select_open(shell,data,row,name,authorize=authorize)

    def open_accessibility(self,name,*,authorize):
        shell,data,query_verified=self.prepare_search(name,authorize=authorize,strict=True)
        candidates=result_rows(data)
        exact=[r for r in candidates if r[10]&65536]
        print("KAKAO_STRICT_UIA result_rows",len(candidates),"exact",len(exact),"query",query_verified,flush=True)
        # A unique UIA exact result and exact native title independently prove
        # the target, even when Wine does not expose the search input value.
        if len(candidates)!=1 or len(exact)!=1:
            _reject("strict_uia_room_unverified")
        return self.select_open(shell,data,exact[0],name,authorize=authorize)

    def select_open(self,shell,data,row,name,*,authorize):
        with phase(Phase.SELECT_ROOM):
            if row not in result_rows(data):
                _reject("hybrid_result_unverified")
            # A fresh, verified search selection is required even for an
            # existing window. Duplicate native titles remain a hard block.
            prior=None
            try:
                prior=_unique_candidate(name)
            except RoomTargetError as exc:
                if exc.code!="room_not_found":
                    raise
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
                    if prior is not None and prior!=focus:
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

    def _snapshot_room(self,focus,authorize,expected_text=None,*,fallback=None):
        self._guard_room(focus,authorize)
        geo=self.desktop.window_geometry(focus.window)
        shell=Shell(focus.window,focus.pid,focus.process_start,focus.title,geo["width"],geo["height"])
        g1=_geometry(shell)
        before=self.desktop.screenshot_png()
        args=("inspect_message",focus.title,expected_text) if expected_text is not None else ("inspect_room",focus.title)
        data=parse(_run("wine","/opt/kakao/kakao-accessibility.exe",*args,timeout=16))
        rect=data["bounds"]
        if any(abs(a-b)>16 for a,b in zip(rect,g1)) or _geometry(shell)!=g1:
            _reject("hybrid_window_unverified")
        def edits(snapshot):
            return [r for r in snapshot["rows"] if r[5]==50004 and r[7] and
                    r[2]>=rect[3]*.65 and r[3]>=rect[2]/3 and nav._hit(r)]
        rows=edits(data)
        # The diagnostic Text/Document tree can differ from the normal room
        # tree after Qt repaints. Retry a read-only ordinary UIA inspection.
        if len(rows)!=1 and expected_text is not None:
            ordinary=parse(_run("wine","/opt/kakao/kakao-accessibility.exe","inspect_room",focus.title,timeout=16))
            if ordinary["bounds"]==rect:
                rows=edits(ordinary)
                if len(rows)==1:
                    data["rows"] += rows
        if len(rows)>1:
            _reject("hybrid_composer_unverified")
        if not rows and fallback is not None:
            old,old_row,_=fallback
            # Only reuse the exact previous UIA Edit of this same request,
            # same foreground process/window and identical geometry. The
            # current cropped pixels must be reviewed again before input.
            if old["bounds"]!=rect or old_row[5]!=50004 or not nav._hit(old_row):
                _reject("hybrid_composer_unverified")
            row=list(old_row)
            row[10]&=~(512|1024|16384)
            data["prior_geometry"]=True
            print("KAKAO_HYBRID composer_prior_geometry",flush=True)
        elif len(rows)==1:
            row=rows[0]
        else:
            _reject("hybrid_composer_unverified")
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
        point=(x+a+w//2,y+b+h//2)
        if data.get("prior_geometry"):
            # The pinned UIA element is temporarily absent; recheck the real
            # pointer root and foreground before using its same rectangle.
            _run("xdotool","mousemove",str(point[0]),str(point[1]),timeout=1)
            actual,path=_pointer_path()
            if actual!=point or focus.window not in path:
                _reject("hybrid_composer_unverified")
            self._guard_room(focus,authorize)
            if not _same_pixels(image,_crop(self.desktop.screenshot_png(),data["bounds"]).crop(_rect(row))):
                _reject("hybrid_frame_changed")
        self.desktop.click(*point)
        self._guard_room(focus,authorize)
        if not _same_pixels(image,_crop(self.desktop.screenshot_png(),data["bounds"]).crop(_rect(row))):
            _reject("hybrid_frame_changed")

    def paste_accessibility(self,focus,text,*,authorize):
        data,row,image=self._snapshot_room(focus,authorize,text)
        print("KAKAO_STRICT_UIA empty_value",bool(row[10]&512),
              "name_values",sum(bool(x[10]&32768) for x in data["rows"]),flush=True)
        if not row[10]&512:
            _reject("strict_uia_empty_unverified")
        self._click_composer(focus,data,row,image,authorize)
        paste_draft(text,window_id=focus.window,expected_title=focus.title)
        self._repaint(focus,authorize)

    def verify_accessibility(self,focus,text,*,authorize):
        data,row,image=self._snapshot_room(focus,authorize,text)
        print("KAKAO_STRICT_UIA draft_exact",bool(row[10]&16384),flush=True)
        if not row[10]&16384:
            _reject("strict_uia_draft_unverified")
        return data,row,image

    def send_accessibility(self,focus,text,*,authorize,before_dispatch):
        data,row,image=self.verify_accessibility(focus,text,authorize=authorize)
        self._click_composer(focus,data,row,image,authorize)
        self.verify_accessibility(focus,text,authorize=authorize)
        before_dispatch()
        try:
            self._guard_room(focus,authorize)
            self.desktop.press("Return")
        except DesktopError:
            raise SendUnconfirmed() from None
        try:
            self._repaint(focus,authorize)
            after,_,_=self._snapshot_room(focus,authorize,text)
            print("KAKAO_STRICT_UIA chat_exact",sum(bool(x[10]&32768 and x[10]&16384) for x in after["rows"]),flush=True)
        except (DesktopError,NamedChatError,ValueError,OSError):
            pass

    def paste(self,focus,text,*,authorize):
        data,row,image=self._snapshot_room(focus,authorize)
        if row[10]&1024 or (not row[10]&512 and not _exact_ocr(image,(0,0,*image.size),"메시지 입력")):
            _reject("hybrid_composer_not_empty")
        self._click_composer(focus,data,row,image,authorize)
        paste_draft(text,window_id=focus.window,expected_title=focus.title)
        self._repaint(focus,authorize)

    def verify(self,focus,text,*,authorize):
        data,row,image=self._snapshot_room(focus,authorize,text)
        if row[10]&512:
            _reject("hybrid_draft_unverified")
        if row[10]&16384:
            print("KAKAO_HYBRID draft_uia_exact",flush=True)
            return data,row,image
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
