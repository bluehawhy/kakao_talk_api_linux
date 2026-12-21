"""Independent, authenticated LIVE-03 checks. Never select a search result."""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import secrets
import time

from PIL import ImageChops, ImageDraw

from app import accessibility_navigation as nav
from app.accessibility_overlay import _crop, same_frame
from app.auto_self_room import AutoSelfRoom, Frame, _geometry, _pointer_path, confirm_pointer, settle_pointer
from app.closed_room_target import NativeSearch, shell_identity
from app.desktop_control import DesktopCommandError, DesktopControl, DesktopError, _run, desktop_transaction
from app.hybrid_room import _image, _result_hit, candidate_result_rows, title_rect
from app.internal_draft import temporary_clipboard


class LiveSearchError(DesktopError):
    def __init__(self, reason, attempted=False):
        super().__init__(reason)
        self.reason, self.attempted = reason, attempted


@dataclass
class TabProof:
    session: bytes
    shell: object
    geometry: tuple
    expiry: float
    requests: set[str] = field(default_factory=set)
    result: object = None


@dataclass
class QueryProof:
    key: str
    query: str
    edit: tuple
    pixels: object
    caret: tuple | None
    before: bytes
    expiry: float


def _same_field(a,b):
    return a[1:6]==b[1:6]


def _caret_crop(data,row):
    caret=data.get("_native_search_caret")
    if caret and caret[0]==row[0]:
        _,x,y,w,h=caret
        return (x-row[1],y-row[2],x-row[1]+w-1,y-row[2]+h-1)
    return None


def _matching_edit(first,second,first_caret,second_caret):
    if first.size!=second.size:
        return False
    diff=ImageChops.difference(first,second)
    # Ignore only a native witnessed caret, not a one-character search
    # change somewhere else in an otherwise identical Edit.
    for rect in (first_caret,second_caret):
        if rect is not None:
            ImageDraw.Draw(diff).rectangle(rect,fill=(0,0,0))
    return diff.getbbox() is None


def _viewport(data):
    """Use title-strip pixels + current UIA order. No persisted or exported screenshot."""
    image=_image(data)
    rows=sorted(candidate_result_rows(data),key=lambda r:(r[2],r[1]))
    digest=hashlib.sha256()
    digest.update(str(tuple(data["bounds"])).encode("ascii"))
    for row in rows:
        digest.update(str(tuple(row[1:6])).encode("ascii"))
        digest.update(image.crop(title_rect(row)).tobytes())
    if not rows:
        # Pixels merely distinguish generations. An explicitly recognized
        # public empty state is still required before certifying zero results.
        _,_,w,h=data["bounds"]
        digest.update(image.crop((int(nav._layout(data)[2]),110,w,h-45)).tobytes())
    return rows,digest.digest()


def _has_empty_label(data):
    """Public empty-state text only, in the result pane; never OCR candidate names."""
    img=_image(data)
    w,h=img.size
    rail=int(nav._layout(data)[2])
    cx=(rail+w)//2
    half=min(172,(w-rail)//2)
    # Kakao versions center the public label near the upper list or midpane.
    for center in (142,(110+h-45)//2):
        area=(cx-half,max(112,center-21),cx+half,min(h-45,center+21))
        label,_=AutoSelfRoom._search_label(Frame(img,0,0),area)
        if label.rstrip(".") not in {"검색결과가없습니다","검색결과가없어요","검색결과없음"}:
            continue
        # A row/message reading like the empty-state label doesn't count.
        # Verify the remainder of the result pane has no decorated rows.
        upper=img.crop((rail,108,w,area[1]))
        lower=img.crop((rail,area[3],w,h-45))
        if all(not part.height or sum(part.resize((40,48)).convert("L").histogram()[:211])<=10
               for part in (upper,lower)):
            return True
    return False


class LiveSearchCheck:
    def __init__(self,desktop=None,*,clock=time.monotonic):
        self.desktop=desktop or DesktopControl()
        self.native=NativeSearch()
        self.native.desktop=self.desktop
        self.clock=clock
        # Serialization uses the same desktop lock as other Kakao actions.
        # A worker restart intentionally invalidates all transient proofs.
        self.tabs={}

    def _guard(self,shell,geometry,authorize):
        authorize()
        if shell_identity(shell.id,focused=True)!=shell or _geometry(shell)!=geometry:
            raise LiveSearchError("kakao_main_changed")

    def _snapshot(self,shell,geometry,authorize,query=None):
        frame=nav._observe(authorize,self.desktop,target_name=query,native_context=True)
        self._guard(shell,geometry,authorize)
        if frame.get("_native_shell")!=shell or tuple(frame.get("_native_geometry",()))!=geometry:
            raise LiveSearchError("kakao_main_changed")
        return frame

    @staticmethod
    def _view(data):
        if nav.main_render_missing(data):
            return "blank"
        img=_image(data)
        # Accessibility supplies the scoped title rectangle. A visible public
        # title is mandatory (Wine can expose a stale selected tab in UIA).
        x,y,_,_=data["bounds"]
        heading=AutoSelfRoom.header(Frame(img,x,y))
        if heading:
            return "friends" if heading[0]=="친구" else "chats"
        return "chats" if nav.visually_chat(data,structural=True) else "unknown"

    def _click(self,shell,geometry,data,row,authorize):
        self._guard(shell,geometry,authorize)
        x,y,w,h=data["bounds"]
        rx,ry,rw,rh=row[1:5]
        gx,gy,gw,gh=geometry
        if (row not in data["rows"] or not nav._hit(row) or
                not (0<=rx<rx+rw<=w and 0<=ry<ry+rh<=h) or
                not (gx<=x+rx<x+rx+rw<=gx+gw and gy<=y+ry<y+ry+rh<=gy+gh)):
            raise LiveSearchError("control_rectangle_unverified")
        point=(x+rx+rw//2,y+ry+rh//2)
        if settle_pointer(point,shell.id,move=_run,observe=_pointer_path):
            raise LiveSearchError("control_pointer_unverified")
        if not same_frame(_image(data),_crop(self.desktop.screenshot_png(),data["bounds"]),data):
            raise LiveSearchError("control_frame_changed")
        self._guard(shell,geometry,authorize)
        if confirm_pointer(point,shell.id,observe=_pointer_path):
            raise LiveSearchError("control_pointer_unverified")
        try:
            # Keep the proven point; DesktopControl.click moves again.
            _run("xdotool","click","1",timeout=2)
        except DesktopError as exc:
            raise LiveSearchError("control_click_unconfirmed",True) from exc

    def _native_control(self,shell,geo,data,row,authorize,*,tab=False):
        # X11 pointer ancestry may fail even with a Wine-owned Edit. The
        # Win32 helper independently resolves that exact bounded UIA public
        # control and sends only one targeted click, never global pointer
        # input. Render/caret readback, not an acknowledgement, proves it.
        self._guard(shell,geo,authorize)
        if not same_frame(_image(data),_crop(self.desktop.screenshot_png(),data["bounds"]),data):
            raise LiveSearchError("control_frame_changed")
        x,y,_,_=data["bounds"]
        a,b,w,h=row[1:5]
        rect=",".join(map(str,(x+a,y+b,x+a+w,y+b+h)))
        self._guard(shell,geo,authorize)
        try:
            mode="click_main_chat_tab" if tab else "focus_main_search"
            _run("wine","/opt/kakao/kakao-accessibility.exe",mode,"가",rect,timeout=8)
        except DesktopCommandError as exc:
            if exc.kind=="exit" and exc.returncode in {32,63,67,69,70,75,76}:
                raise LiveSearchError("native_chat_tab_target_unverified" if tab else "native_search_focus_target_unverified") from exc
            raise LiveSearchError("native_chat_tab_unconfirmed" if tab else "native_search_focus_unconfirmed",True) from exc
        except DesktopError as exc:
            raise LiveSearchError("native_chat_tab_unconfirmed" if tab else "native_search_focus_unconfirmed",True) from exc

    def _focus(self,data,row=None):
        edit=nav._keyboard_search_edit(data)
        if edit is None or (row is not None and not _same_field(row,edit)):
            raise LiveSearchError("search_focus_unverified")
        # A stale title/toolbar Edit is excluded by the caret verifier. A
        # second distinct native-owned candidate is still a contradiction.
        owned=nav._search_edits(data)
        if owned and (len(owned)!=1 or not _same_field(owned[0],edit)):
            raise LiveSearchError("search_focus_unverified")
        return edit

    def _tab_receipt(self,session,shell,geometry):
        token=secrets.token_urlsafe(24)
        while len(self.tabs)>=8:
            del self.tabs[next(iter(self.tabs))]
        self.tabs[token]=TabProof(session,shell,geometry,self.clock()+900)
        return token

    def _tab(self,session,authorize):
        xid=int(_run("xdotool","getactivewindow",timeout=1))
        shell=shell_identity(xid,focused=True)
        geometry=_geometry(shell)
        frame=self._snapshot(shell,geometry,authorize)
        size=list(geometry[2:])
        state=self._view(frame)
        if state=="chats":
            return {"state":"already_on_chats","after":"chats","client_size":size,
                    "tab_ticket":self._tab_receipt(session,shell,geometry)}
        if state!="friends":
            raise LiveSearchError("friends_view_unconfirmed" if state!="blank" else "main_render_blank")
        try:
            row=nav.target(frame,"chat_tab")
        except nav.NavigationError as exc:
            raise LiveSearchError("chat_tab_target_unverified") from exc
        transport="owned_pointer"
        try:
            self._click(shell,geometry,frame,row,authorize)
        except LiveSearchError as exc:
            if exc.reason!="control_pointer_unverified" or exc.attempted:
                raise
            transport="native_chat_tab"
            self._native_control(shell,geometry,frame,row,authorize,tab=True)
        try:
            for delay in (.50,.40):
                time.sleep(delay)
                after=self._snapshot(shell,geometry,authorize)
                if self._view(after)=="chats":
                    # Positive rendered Chats heading plus visible list pane,
                    # not merely an accessibility state/accepted click.
                    if not any(r[5]==50008 and r[1]>=nav._layout(after)[2] and r[3]>=size[0]//3
                               and r[4]>=size[1]//4 and r[2]>=65 for r in after["rows"]):
                        continue
                    return {"state":"tab_verified","before":"friends","after":"chats","transport":transport,
                            "client_size":size,"tab_ticket":self._tab_receipt(session,shell,geometry)}
        except (ValueError,DesktopError,OSError) as exc:
            reason=exc.reason if isinstance(exc,LiveSearchError) else "chat_tab_readback_failed"
            raise LiveSearchError(reason,True) from exc
        raise LiveSearchError("chat_view_unconfirmed_after_click",True)

    def _query(self,book,query,request,authorize):
        if request in book.requests or len(book.requests)>=32:
            raise LiveSearchError("search_request_already_used")
        # A new attempt invalidates any older result, including a failed write.
        book.requests.add(request)
        book.result=None
        shell,geo=book.shell,book.geometry
        before=self._snapshot(shell,geo,authorize,query)
        if self._view(before)!="chats":
            raise LiveSearchError("chat_view_unconfirmed")
        attempted=False
        focus_method="native_caret"
        try:
            try:
                edit=self._focus(before)
            except LiveSearchError:
                edits=nav._search_edits(before)
                if len(edits)>1 or nav._keyboard_search_edit(before) is not None:
                    raise LiveSearchError("search_edit_ambiguous")
                if edits:
                    focus_method="owned_edit"
                    try:
                        self._click(shell,geo,before,edits[0],authorize)
                    except LiveSearchError as exc:
                        if exc.reason!="control_pointer_unverified" or exc.attempted:
                            raise
                        focus_method="native_edit_focus"
                        self._native_control(shell,geo,before,edits[0],authorize)
                else:
                    # A single existing server shortcut on confirmed Chats.
                    # Do not toggle a present weak/ambiguous search Edit.
                    if any(r[5]==50004 and r[7] and r[1]>=nav._layout(before)[2] and 58<=r[2]<=125
                           for r in before["rows"]):
                        raise LiveSearchError("search_edit_present_unverified")
                    try:
                        button=nav.target({**before,"_verified_visual_chat":True},"search_button")
                    except nav.NavigationError:
                        button=None
                    if button is not None and nav._visual_search(before,button):
                        # Use only a current, named/owned toolbar rectangle
                        # corroborated by the actual magnifier. Never press a
                        # shortcut after this click, even if readback fails.
                        focus_method="owned_magnifier"
                        self._click(shell,geo,before,button,authorize)
                    else:
                        focus_method="guarded_shortcut"
                        self._guard(shell,geo,authorize)
                        attempted=True
                        self.native.shortcut(shell)
                attempted=True
                for delay in (.45,.36):
                    time.sleep(delay)
                    before=self._snapshot(shell,geo,authorize,query)
                    if self._view(before)!="chats":
                        raise LiveSearchError("chat_view_unconfirmed")
                    try:
                        edit=self._focus(before,edits[0] if edits else None)
                        break
                    except LiveSearchError:
                        pass
                else:
                    if nav._search_edits(before):
                        reason="search_focus_missing_after_activation"
                    elif any(r[5]==50004 and r[7] for r in before["rows"]):
                        reason="search_edit_not_in_search_band"
                    else:
                        reason="search_edit_missing_after_activation"
                    raise LiveSearchError(reason)
            first=nav._edit_crop(before,edit)
            caret_before=_caret_crop(before,edit)
            baseline=_viewport(before)[1]
            if edit[10]&16384:
                return {"state":"query_already_exact","client_size":list(geo[2:])}

            def focused():
                frame=self._snapshot(shell,geo,authorize,query)
                current=self._focus(frame,edit)
                # Public title pixels from the confirmed Chats frame must
                # remain unchanged. Capture only above the guarded Edit.
                rail=int(nav._layout(before)[2])
                title=(rail,12,min(before["bounds"][2],rail+105),max(25,min(68,edit[2])))
                if (_image(before).crop(title).tobytes()!=_image(frame).crop(title).tobytes()):
                    raise LiveSearchError("chat_view_changed_during_search")
                return frame,current

            # Do not use a clipboard alone as proof: no new fetch reuses the
            # requested string as clipboard evidence. Only a guarded actual
            # UIA value or freshly copied focused field is accepted.
            with temporary_clipboard(query.encode("utf-8")):
                focused()
                attempted=True
                self.desktop.press("ctrl+a")
                focused()
                self.desktop.press("ctrl+v")
                time.sleep(.75)  # Keep the X selection owner alive for Wine.
            after,field=focused()
            method="uia_value"
            if not field[10]&16384:
                if field[10]&1024:
                    raise LiveSearchError("search_value_mismatch")
                method="focused_copy"
                self.desktop.press("Home")
                focused()
                self.desktop.press("shift+End")
                focused()
                copied=self.desktop.copy_selection(timeout=1.5)
                focused()
                self.desktop.press("Right")
                if copied!=query:
                    raise LiveSearchError("search_copy_mismatch")
                after,field=focused()
                if field[10]&1536 and not field[10]&16384:
                    raise LiveSearchError("search_value_mismatch")
            pixels=nav._edit_crop(after,field)
            if _matching_edit(first,pixels,caret_before,_caret_crop(after,field)):
                raise LiveSearchError("search_pixels_unconfirmed")
            time.sleep(.22)
            final,confirmed=focused()
            final_caret=_caret_crop(final,confirmed)
            if (not _matching_edit(pixels,nav._edit_crop(final,confirmed),_caret_crop(after,field),final_caret) or
                    (confirmed[10]&1536 and not confirmed[10]&16384)):
                raise LiveSearchError("search_pixels_unconfirmed")
            key=secrets.token_urlsafe(24)
            book.result=QueryProof(key,query,tuple(confirmed[1:6]),nav._edit_crop(final,confirmed),
                                   final_caret,baseline,self.clock()+120)
            return {"state":"query_verified","evidence":method,"focus":focus_method,
                    "client_size":list(geo[2:]),"query_ticket":key}
        except (ValueError,DesktopError,OSError) as exc:
            reason=exc.reason if isinstance(exc,LiveSearchError) else "search_input_unconfirmed"
            error=LiveSearchError(reason,attempted or getattr(exc,"attempted",False))
            error.focus=focus_method
            raise error from exc

    def _results(self,book,key,kind,authorize):
        proof=book.result
        if proof is None or not secrets.compare_digest(proof.key,key) or self.clock()>proof.expiry:
            raise LiveSearchError("search_ticket_invalid")
        # No activation, keyboard, pointer motion, or selection in this stage.
        def frame():
            data=self._snapshot(book.shell,book.geometry,authorize,proof.query)
            edits=nav._search_edits(data)
            caret=nav._keyboard_search_edit(data)
            edit=edits[0] if len(edits)==1 else caret if not edits else None
            if (edit is None or tuple(edit[1:6])!=proof.edit or
                    (edit[10]&1536 and not edit[10]&16384) or
                    not _matching_edit(proof.pixels,nav._edit_crop(data,edit),proof.caret,_caret_crop(data,edit))):
                raise LiveSearchError("search_query_changed")
            return data,_viewport(data)

        first,(before,stamp)=frame()
        time.sleep(.24)
        second,(rows,signature)=frame()
        comparable=lambda values:[(r[1:6],bool(r[10]&65536),_result_hit(r)) for r in values]
        if stamp!=signature or comparable(before)!=comparable(rows):
            raise LiveSearchError("results_still_changing")
        if signature==proof.before:
            raise LiveSearchError("results_freshness_unverified")
        matches=[i for i,r in enumerate(rows,1) if r[8]==4 and _result_hit(r) and r[10]&65536]
        fields={"visible_rows":len(rows),"exact_rows":matches,"client_size":list(book.geometry[2:])}
        if len(matches)>1:
            return {"state":"results_duplicate",**fields}
        if not rows and _has_empty_label(first) and _has_empty_label(second):
            return {"state":"results_empty",**fields}
        # Providers only expose positive exact or structural/prefix values.
        # Never declare an unresolved secondary row a verified mismatch.
        if len(matches)==len(rows)==1 and kind is None:
            return {"state":"results_exact",**fields}
        if len(matches)==1 and kind is not None:
            return {"state":"result_kind_unconfirmed",**fields}
        return {"state":"results_unconfirmed",**fields}

    def run(self,stage,authorization,authorize,*,tab=None,query=None,request=None,result=None,kind=None):
        authorize()
        session=hashlib.sha256(authorization.encode()).digest()
        with desktop_transaction(timeout=5):
            for key in tuple(self.tabs):
                item=self.tabs[key]
                if item.expiry<self.clock():
                    del self.tabs[key]
                elif item.result is not None and item.result.expiry<self.clock():
                    item.result=None
            if stage=="tab":
                return self._tab(session,authorize)
            book=self.tabs.get(tab)
            if not book or not secrets.compare_digest(book.session,session):
                raise LiveSearchError("search_ticket_invalid")
            if stage=="query":
                return self._query(book,query,request,authorize)
            return self._results(book,result,kind,authorize)
