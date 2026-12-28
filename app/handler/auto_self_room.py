"""Conservative one-session self-room search without replaying stale coordinates."""
from __future__ import annotations

from dataclasses import dataclass
import ctypes
import os
from io import BytesIO
import re
import time
import unicodedata

from PIL import Image, ImageOps

from app.handler.closed_room_target import ClosedRoomError, NativeSearch, shell_identity, verified_new_foreground
from app.desktop.desktop_control import DesktopCommandError, DesktopControl, DesktopError, _run, desktop_transaction
from app.handler.internal_draft import _LOCAL_DISPLAY, temporary_clipboard
from app.handler.internal_room_target import _client_ids, _window_title
from app.handler.named_chat import NamedChatError
from app.runtime.operation_log import Event, Phase, Reason, Step, emit, legacy_line, phase, traced
from app.history.wine_list_previews import _ocr


# Keep the helper's Win32 rejection categories aligned with kakao-chat-tab.c.
_NATIVE_READ_FAILURES = {
    10: Reason.HELPER_ARGUMENTS, 11: Reason.HELPER_FOREGROUND,
    12: Reason.HELPER_FOCUS, 15: Reason.HELPER_COM,
    16: Reason.HELPER_VALUE_MISMATCH, 17: Reason.HELPER_OBJECT,
    18: Reason.HELPER_ROLE, 19: Reason.HELPER_STATE,
    20: Reason.HELPER_BOUNDS, 21: Reason.HELPER_VALUE,
}


def _native_read_reason(exc: DesktopError) -> Reason:
    if isinstance(exc, DesktopCommandError):
        if exc.kind == "timeout":
            return Reason.HELPER_TIMEOUT
        return _NATIVE_READ_FAILURES.get(exc.returncode, Reason.HELPER_UNAVAILABLE)
    return Reason.HELPER_UNAVAILABLE


class AutoSelfError(DesktopError):
    def __init__(self, code):
        self.code = code
        self.status = 409
        super().__init__(code)


def _query(text):
    # Canonically equivalent Unicode is allowed only in visual OCR evidence.
    # Keep spacing, case, punctuation and compatibility forms distinct; the
    # newly opened native title is still compared with the exact original.
    return unicodedata.normalize("NFC",text)


def _text(row):
    return " ".join(w.text for w in sorted(row,key=lambda w:w.x))


@dataclass(frozen=True)
class Frame:
    image: Image.Image
    x: int
    y: int


def _geometry(shell):
    # Openbox reparents Wine windows; use xwininfo's root-relative *client*
    # coordinates, not the parent-relative offsets of an X11 decoration.
    output = _run("xwininfo", "-id", hex(shell.id), "-stats", timeout=.85).decode("ascii", errors="replace")
    values = []
    for field in ("Absolute upper-left X", "Absolute upper-left Y", "Width", "Height"):
        found = re.findall(r"^\s*" + field + r":\s*(-?\d+)\s*$", output, re.M)
        if len(found) != 1:
            raise AutoSelfError("self_chat_window_unverified")
        values.append(int(found[0]))
    if values[2:] != [shell.width, shell.height] or not re.search(r"^\s*Map State: IsViewable\s*$", output, re.M):
        raise AutoSelfError("self_chat_window_unverified")
    return tuple(values)


def _pointer_path(*, require_idle=False):
    """Follow the actual root->child pointer path, including WM decorations.

    An operator can still be holding a mouse button via another viewer. The
    numbered mouse test must not move that pointer (which could drag a list).
    """

    display=os.environ.get("DISPLAY","")
    if not _LOCAL_DISPLAY.fullmatch(display):
        raise AutoSelfError("self_chat_window_unverified")
    try:
        lib=ctypes.CDLL("libX11.so.6")
    except OSError:
        raise AutoSelfError("self_chat_window_unverified") from None
    dpy=ctypes.c_void_p
    xid=ctypes.c_ulong
    integer=ctypes.c_int
    out_xid=ctypes.POINTER(xid)
    out_int=ctypes.POINTER(integer)
    lib.XOpenDisplay.argtypes=[ctypes.c_char_p]
    lib.XOpenDisplay.restype=dpy
    lib.XCloseDisplay.argtypes=[dpy]
    lib.XGrabServer.argtypes=[dpy]
    lib.XUngrabServer.argtypes=[dpy]
    lib.XDefaultRootWindow.argtypes=[dpy]
    lib.XDefaultRootWindow.restype=xid
    lib.XQueryPointer.argtypes=[dpy,xid,out_xid,out_xid,out_int,out_int,out_int,out_int,
                               ctypes.POINTER(ctypes.c_uint)]
    lib.XQueryPointer.restype=integer
    with desktop_transaction(timeout=1):
        connection=lib.XOpenDisplay(display.encode("ascii"))
        if not connection:
            raise AutoSelfError("self_chat_window_unverified")
        try:
            lib.XGrabServer(connection)
            window=lib.XDefaultRootWindow(connection)
            path=[]
            point=None
            for _ in range(16):
                root,child=xid(),xid()
                x,y,wx,wy=(integer() for _ in range(4))
                state=ctypes.c_uint()
                # A disappearing child can raise a default Xlib protocol error
                # and terminate the hosting Python process. Only query windows
                # under the server grab; always ungrab before returning.
                if not lib.XQueryPointer(connection,window,ctypes.byref(root),ctypes.byref(child),
                                         ctypes.byref(x),ctypes.byref(y),ctypes.byref(wx),ctypes.byref(wy),ctypes.byref(state)):
                    break
                if require_idle and state.value&0x1f00:
                    raise AutoSelfError("pointer_button_held")
                if point not in (None,(x.value,y.value)):
                    break
                point=(x.value,y.value)
                path.append(window)
                if not child.value:
                    return point,tuple(path)
                if child.value in path:
                    break
                window=child.value
        finally:
            lib.XUngrabServer(connection)
            lib.XCloseDisplay(connection)
    raise AutoSelfError("self_chat_tab_unverified")


def confirm_pointer(point, window, *, observe):
    """Require the exact point and the exact native window in its X11 path."""
    actual,path=observe()
    if actual!=point:
        return "position"
    return None if window in path else "owner"


def settle_pointer(point, window, *, move, observe):
    """Wait only for queued motion, never send input or relax ownership."""
    reason=confirm_pointer(point,window,observe=observe)
    if reason!="position":
        return reason
    move("xdotool","mousemove",str(point[0]),str(point[1]),timeout=1)
    for attempt in range(4):
        reason=confirm_pointer(point,window,observe=observe)
        if reason!="position":
            return reason
        if attempt<3:
            time.sleep(.05)
    return reason


def _main_shell(*,adaptive=False):
    cutoff = time.monotonic() + 2.2
    candidates=[]
    for xid in _client_ids(cutoff):
        if _window_title(xid,cutoff) in {"카카오톡","KakaoTalk"}:
            try:
                candidates.append(shell_identity(xid))
            except ClosedRoomError:
                continue
    if len(candidates)!=1:
        raise AutoSelfError("self_chat_window_unverified")
    shell,=candidates
    # Actual geometry is verified again for every input. Permit a resized
    # Kakao pane inside the virtual desktop, not only the original 400x640.
    legal=(300<=shell.width<=1600 and 460<=shell.height<=1600
           and .25<=shell.width/shell.height<=2.5) if adaptive else (
           300<=shell.width<=500 and 460<=shell.height<=900)
    if not legal:
        raise AutoSelfError("self_chat_window_unverified")
    return shell


class AutoSelfRoom:
    def __init__(self, *, desktop=None, native=None):
        self.desktop=desktop if desktop is not None else DesktopControl()
        self.native=native if native is not None else NativeSearch()

    def frame(self, shell):
        self.native.guard(shell)
        x,y,w,h=_geometry(shell)
        png=self.desktop.screenshot_png()
        if _geometry(shell)!=(x,y,w,h):
            raise AutoSelfError("self_chat_window_unverified")
        with Image.open(BytesIO(png)) as pic:
            if not (0<=x<x+w<=pic.width and 0<=y<y+h<=pic.height):
                raise AutoSelfError("self_chat_window_unverified")
            pixels=pic.crop((x,y,x+w,y+h)).convert("RGB")
        self.native.guard(shell)
        return Frame(pixels,x,y)

    def click_chat_tab(self,shell,frame,point,authorize,*,search=False):
        gx,gy,_,_=_geometry(shell)
        if (gx,gy)!=(frame.x,frame.y):
            raise AutoSelfError("self_chat_window_unverified")
        px,py=point
        candidates=[point]
        # A small overlay can cover part of the icon. Moving is safe; any
        # alternate click still needs a gray icon pixel and the same X window.
        for dx,dy in (() if search else ((-5,1),(4,3),(-2,5))):
            cx,cy=px+dx-gx,py+dy-gy
            if int(shell.width*.047)<=cx<int(shell.width*.13) and 77<=cy<=128:
                sample=frame.image.getpixel((cx,cy))
                if 75<=min(sample)<=183 and max(sample)-min(sample)<=20:
                    candidates.append((gx+cx,gy+cy))
        phase="search" if search else "tab"
        for x,y in candidates:
            _run("xdotool","mousemove",str(x),str(y),timeout=.85)
            time.sleep(.13)  # Let Qt receive the motion before button-down.
            pointer,path=_pointer_path()
            if pointer!=(x,y) or _geometry(shell)[:2]!=(gx,gy):
                legacy_line(f"KAKAO_AUTO_SELF phase={phase} state=pointer_unconfirmed")
                raise AutoSelfError("self_chat_tab_unverified")
            if shell.id in path:
                break
        else:
            legacy_line(f"KAKAO_AUTO_SELF phase={phase} state=pointer_window_mismatch depth={len(path)} relative_x={x-gx} relative_y={y-gy}")
            raise AutoSelfError("self_chat_tab_unverified")
        authorize()
        self.native.guard(shell)
        try:
            _run("xdotool","mousedown","1",timeout=.8)
            time.sleep(.095)
        finally:
            _run("xdotool","mouseup","1",timeout=.8)
        legacy_line(f"KAKAO_AUTO_SELF phase={phase} state=pointer_clicked relative_x={x-gx} relative_y={y-gy}")

    @staticmethod
    def header(frame):
        w,_=frame.image.size
        # In the actual Chats view the dropdown triangle sits just after
        # 채팅; OCR of the full heading often includes it in the same word.
        # Read the two glyphs on their own; never infer Chats from a badge.
        regions=((int(w*.185),26,int(w*.310),72),(int(w*.17),10,int(w*.56),77))
        probes=[(regions[0],7,"kor"),(regions[0],8,"kor"),(regions[1],11,"kor+eng")]
        if w>=720:
            # The Chats text stays immediately after the sidebar. It does not
            # move to 18.5% of the desktop width on a maximized Kakao window.
            wide=(64,24,min(225,w),82)
            probes=[(wide,7,"kor"),(wide,11,"kor")]+probes
        for area,mode,language in probes:
            rows=_ocr(frame.image,area,psm=mode,language=language)
            for row in rows:
                label=_text(row).strip(" ▼▾▸▿▴-–").replace(" ","")
                if label in {"친구","채팅"} and min(x.confidence for x in row)>=60:
                    return label, min(x.y for x in row)
        return None

    @staticmethod
    def chat_button(frame, heading_y):
        # A visible unread counter distinguishes the second sidebar button.
        # It narrows the point to the icon just below/left of the badge.
        image=frame.image
        w,_=image.size
        top,bottom=max(70,heading_y+40),min(136,heading_y+87)
        colored=[]
        for y in range(top,bottom):
            for x in range(int(w*.065),int(w*.156)):
                r,g,b=image.getpixel((x,y))
                if r>=204 and 35<=g<=170 and b<=112 and r-g>=62 and r-b>=90:
                    colored.append((x,y))
        if len(colored)>=24:
            left=min(x for x,_ in colored)
            badge_bottom=max(y for _,y in colored)
            # An unread badge alone isn't the interactive target. Locate the
            # actual gray bubble pixels just below/left of that overlay.
            bubble=[]
            for y in range(badge_bottom-8,badge_bottom+14):
                for x in range(max(int(w*.047),left-15),min(int(w*.13),left+8)):
                    r,g,b=image.getpixel((x,y))
                    if 75<=min(r,g,b)<=183 and max(r,g,b)-min(r,g,b)<=20:
                        bubble.append((x,y))
            if len(bubble)<20:
                raise AutoSelfError("self_chat_tab_unverified")
            px=sum(x for x,_ in bubble)//len(bubble)
            py=sum(y for _,y in bubble)//len(bubble)
            # If the color-weighted center lands on the count, use the nearest
            # real gray pixel rather than firing into the overlapping badge.
            point=min(bubble,key=lambda p:(p[0]-px)**2+(p[1]-py)**2)
        else:
            point=(int(w*.086),heading_y+64)
        if not (int(w*.047)<=point[0]<int(w*.13) and 77<=point[1]<=128):
            raise AutoSelfError("self_chat_tab_unverified")
        return frame.x+point[0],frame.y+point[1]

    def wine_chat_tab(self,shell,frame,point,authorize,*,search=False):
        # The X11 pointer can be on the correct surface without the Wine
        # application acting on XTest. Deliver only a guarded tab click
        # through the authenticated client's native Win32 message loop.
        if _geometry(shell)[:2]!=(frame.x,frame.y):
            raise AutoSelfError("self_chat_window_unverified")
        authorize()
        self.native.guard(shell)
        phase="search" if search else "tab"
        mode=("search",) if search else ()
        try:
            _run("wine","/opt/kakao/kakao-chat-tab.exe",*map(str,(*point,frame.x,frame.y,shell.width,shell.height)),*mode,timeout=3.0)
        except DesktopError as exc:
            # Only emit a fixed return code; never include raw Wine output.
            match=re.search(r"exit code (1[0-4])$",str(exc))
            result=match[1] if match else "unavailable"
            legacy_line(f"KAKAO_AUTO_SELF phase={phase} state=wine_input_unverified reason={result}")
            return False
        legacy_line(f"KAKAO_AUTO_SELF phase={phase} state=wine_input_delivered")
        return True

    def wine_search_query(self,shell,frame,point,name,authorize):
        if not NativeSearch.unicode_keys(name) or self.search_box(frame) is None:
            raise AutoSelfError("self_chat_empty_search_unverified")
        if _geometry(shell)[:2]!=(frame.x,frame.y):
            raise AutoSelfError("self_chat_window_unverified")
        authorize()
        self.native.guard(shell)
        try:
            _run("wine","/opt/kakao/kakao-chat-tab.exe",*map(str,(*point,frame.x,frame.y,shell.width,shell.height)),
                 "query",name,timeout=4.5)
        except DesktopError as exc:
            match=re.search(r"exit code (1[0-4])$",str(exc))
            result=match[1] if match else "unavailable"
            legacy_line(f"KAKAO_AUTO_SELF phase=search state=wine_unicode_unverified reason={result}")
            raise AutoSelfError("self_chat_result_unverified") from None
        legacy_line("KAKAO_AUTO_SELF phase=search state=wine_unicode_delivered")

    def repaint(self,shell,frame,authorize):
        from app.uia import accessibility_navigation as nav
        from app.desktop import window_maximize
        from base64 import b64encode
        payload=BytesIO()
        frame.image.save(payload,format="PNG")
        if not nav.main_render_missing({"bounds":[0,0,*frame.image.size],"png":b64encode(payload.getvalue())}):
            return self.frame(shell)
        self.native.guard(shell)
        try:
            window_maximize.repaint_shortcut(authorize,
                window_maximize.Window(shell.id,shell.pid,shell.process_start,shell.title))
        except NamedChatError as exc:
            raise AutoSelfError("self_chat_window_unverified") from exc
        time.sleep(.30)
        return self.frame(shell)

    @staticmethod
    def search_icon(frame):
        """Recognize the first toolbar icon, a ring with a southeast handle."""
        image=frame.image
        w,_=image.size
        # Confirm a dark icon near the observed search slot; the other
        # toolbar buttons are well outside it. Avoid assuming the thin
        # antialiased circle has its darkest pixels at any exact endpoint.
        left,right=int(w*.703),int(w*.785)
        points=[(x,y) for y in range(32,69) for x in range(left,right)
                if max(image.getpixel((x,y)))<=173]
        if not 20<=len(points)<=190:
            return None
        lx,rx=min(x for x,_ in points),max(x for x,_ in points)
        ly,ry=min(y for _,y in points),max(y for _,y in points)
        if not (9<=rx-lx<=25 and 9<=ry-ly<=25):
            return None
        cx,cy=(lx+rx-3)//2,(ly+ry-3)//2
        if not (int(w*.718)<=cx<=int(w*.770) and 39<=cy<=57):
            return None
        if min(image.getpixel((cx,cy)))<200:
            return None
        return frame.x+cx,frame.y+cy

    @staticmethod
    def _search_label(frame, area):
        for mode in (7,11):
            rows=_ocr(frame.image,area,psm=mode,language="kor")
            if len(rows)!=1:
                continue
            row=sorted(rows[0],key=lambda q:q.x)
            if row and min(q.confidence for q in row)>=48:
                txt="".join(q.text for q in row)
                return re.sub(r"[\s,·/]", "", txt),row[0]
        return "",None

    @staticmethod
    def search_action(frame):
        w,_=frame.image.size
        action,button=AutoSelfRoom._search_label(frame,(int(w*.721),79,int(w*.871),105))
        return button.y if action=="통합검색" and button is not None else None

    @staticmethod
    def search_box(frame):
        w,_=frame.image.size
        # Read the placeholder and search action separately, not as a row.
        hint,field=AutoSelfRoom._search_label(frame,(int(w*.292),79,int(w*.660),105))
        if hint not in {"채팅방참여자검색","채팅방참여자","참여자검색"}:
            return None
        action_y=AutoSelfRoom.search_action(frame)
        if action_y is None or abs(field.y-action_y)>9:
            return None
        return (frame.x+field.x+9,frame.y+field.y+max(2,field.height//2)),field.y

    @staticmethod
    def proven_result(frame, name, field_y, *, diagnose=False, native_query=False):
        def reject(reason):
            if diagnose:
                # Fixed phase markers only: never log the query, chat or screen.
                legacy_line(f"KAKAO_AUTO_SELF phase=search state=proof_rejected reason={reason}")
            return None

        w,h=frame.image.size
        if type(field_y) is not int or not 75<=field_y<=104:
            return reject("query_geometry")
        query_area=(int(w*.25),field_y-7,int(w*.68),field_y+22)
        if not (0<=query_area[0]<query_area[2]<=w and 0<=query_area[1]<query_area[3]<=h):
            return reject("query_geometry")
        top,bottom=field_y+23,min(h-112,field_y+122)
        if bottom-top<46:
            return reject("result_geometry")

        expected=_query(name)
        korean=NativeSearch.unicode_keys(name)
        def read_query(psm,language):
            rows=[row for row in _ocr(frame.image,query_area,psm=psm,language=language) if row]
            if len(rows)!=1:
                return "query_not_readable"
            if min(x.confidence for x in rows[0])<59:
                return "query_low_confidence"
            return None if _query(_text(rows[0]))==expected else "query_mismatch"

        query_error=None if native_query else read_query(7,"kor+eng")
        # A single raw Korean word is an alternate layout, not a relaxed
        # matcher. A confident non-matching query always stops this frame.
        if korean and query_error in {"query_not_readable","query_low_confidence"}:
            query_error=read_query(8,"kor")
        if query_error:
            return reject(query_error)

        results_area=(int(w*.31),top,int(w*.92),bottom)
        def exact_rows(language):
            detected=[]
            for row in _ocr(frame.image,results_area,psm=11,language=language):
                if not row:
                    continue
                words=sorted(row,key=lambda x:x.x)
                if _query(_text(words))==expected:
                    detected.append((words,None))
                elif (len(words)>1 and words[0].text=="나" and
                      _query(_text(words[1:]))==expected):
                    detected.append((words[1:],words[0]))
            return detected
        matches=exact_rows("kor+eng")
        if not matches and korean:
            matches=exact_rows("kor")
        if not matches:
            return reject("exact_row_not_readable")
        # A second identical label is ambiguous even if only one badge read
        # succeeds. In particular, do not let a low-confidence peer vanish.
        if len(matches)!=1:
            return reject("ambiguous_exact_rows")
        (line,inline),=matches
        if min(x.confidence for x in line)<59:
            return reject("exact_row_low_confidence")
        row_y=min(x.y for x in line)
        x,y=line[0].x,line[0].y
        if (not top+2<=row_y<=top+50 or
                not int(w*.32)<=x<int(w*.80) or
                any(abs(word.y-row_y)>10 for word in line)):
            return reject("result_row_geometry")

        def isolated_badge(word):
            # The badge must be a standalone glyph immediately before the
            # label, in the same line, with no overlap or embedded title text.
            return (word.text=="나" and word.confidence>=55 and
                    abs(word.y-y)<=7 and 3<=word.width<=22 and
                    4<=word.height<=23 and 0<=x-word.x-word.width<=17)

        badge_verified=inline is not None and isolated_badge(inline)
        if not badge_verified and x-24>=int(w*.27):
            # A partly recognized tiny badge gets one independent, tightly
            # cropped read. Try the observed light-on-dark glyph, not a
            # pixel-color shortcut or an unlabelled avatar.
            badge=ImageOps.invert(frame.image.convert("RGB"))
            proof=_ocr(badge,(x-24,max(top,y-4),x-4,min(bottom,y+16)),psm=10,language="kor")
            badge_verified=(len(proof)==1 and len(proof[0])==1 and
                            isolated_badge(proof[0][0]))
        if not badge_verified:
            return reject("self_badge_unverified")
        # Reject additional rows even if their text didn't OCR. Search has a
        # blank list below the only self row; potential other rows fail closed.
        blank=frame.image.crop((int(w*.2),row_y+53,w-6,h-111)).convert("L")
        total=blank.width*blank.height
        if total<1500 or sum(blank.histogram()[:184])/total>.006:
            return reject("extra_pixels_or_rows")
        proof=frame.image.crop((int(w*.19),top,w-6,min(h-110,row_y+53))).tobytes()
        return (frame.x+line[0].x+3,frame.y+row_y+4),proof

    def native_query_matches(self,shell,frame,point,field_y,name,authorize):
        """Prove the exact text of the current focused search field, read-only."""
        action_y=self.search_action(frame)
        if (not NativeSearch.unicode_keys(name) or action_y is None or
                abs(field_y-action_y)>9 or not 78<=point[1]-frame.y<=108):
            emit(Step.SEARCH, Event.NATIVE_REJECTED, reason=Reason.SEARCH_LAYOUT)
            return False
        if _geometry(shell)!=(frame.x,frame.y,*frame.image.size):
            emit(Step.SEARCH, Event.NATIVE_REJECTED, reason=Reason.SEARCH_WINDOW)
            return False
        authorize()
        self.native.guard(shell)
        try:
            _run("wine","/opt/kakao/kakao-chat-tab.exe",*map(str,(*point,frame.x,frame.y,shell.width,shell.height)),
                 "verify",name,timeout=2.0)
        except DesktopError as exc:
            emit(Step.SEARCH, Event.NATIVE_REJECTED, reason=_native_read_reason(exc))
            return False
        self.native.guard(shell)
        emit(Step.SEARCH, Event.NATIVE_MATCH)
        return True

    def guard_result_point(self,shell,frame,point,authorize):
        """Viewport ownership immediately before the guarded room click."""
        x,y=point
        geometry=(frame.x,frame.y,*frame.image.size)
        if (not (frame.x<=x<frame.x+frame.image.width and
                 frame.y<=y<frame.y+frame.image.height) or _geometry(shell)!=geometry):
            raise AutoSelfError("self_chat_result_unverified")
        authorize()
        self.native.guard(shell)
        _run("xdotool","mousemove",str(x),str(y),timeout=.85)
        pointer,path=_pointer_path()
        if pointer!=point or shell.id not in path or _geometry(shell)!=geometry:
            legacy_line("KAKAO_AUTO_SELF phase=search state=proof_rejected reason=result_pointer_unverified")
            raise AutoSelfError("self_chat_result_unverified")
        authorize()
        self.native.guard(shell)

    def _active_search_box(self, shell, authorize):
        """Return the search position only after confirming the field is empty."""
        before=self.frame(shell)
        heading=self.header(before)
        if heading is None:
            before=self.repaint(shell,before,authorize)
            heading=self.header(before)
        if heading is None:
            legacy_line("KAKAO_AUTO_SELF phase=tab state=unrecognized_header")
            raise AutoSelfError("self_chat_tab_unverified")
        if heading[0]!="채팅":
            # One click on the verified sidebar only. Repaint if the
            # post-click frame still looks like the preceding tab.
            point=self.chat_button(before,heading[1])
            authorize()
            self.native.guard(shell)
            self.click_chat_tab(shell,before,point,authorize)
            time.sleep(.54)
            before=self.frame(shell)
            heading=self.header(before)
            if not heading or heading[0]!="채팅":
                # Wine may expose the new view on a later frame; give it
                # a second capture before considering shortcut recovery.
                time.sleep(.34)
                late=self.frame(shell)
                label=self.header(late)
                if label:
                    before,heading=late,label
                elif not heading:
                    before=self.repaint(shell,late,authorize)
                    heading=self.header(before)
            if heading and heading[0]=="친구":
                # Use a different input mechanism only on a fresh
                # confirmed Friends view with the same verified icon.
                point=self.chat_button(before,heading[1])
                if self.wine_chat_tab(shell,before,point,authorize):
                    time.sleep(.55)
                    before=self.frame(shell)
                    heading=self.header(before)
            if not heading or heading[0]!="채팅":
                if self.search_box(before) is None:
                    legacy_line("KAKAO_AUTO_SELF phase=tab state=switch_unconfirmed")
                    raise AutoSelfError("self_chat_tab_unverified")
        legacy_line("KAKAO_AUTO_SELF phase=tab state=chat_verified")
        box=self.search_box(before)
        if box is None:
            icon=self.search_icon(before)
            if icon is not None:
                self.click_chat_tab(shell,before,icon,authorize,search=True)
                time.sleep(.63)
                before=self.frame(shell)
                box=self.search_box(before)
                if box is None and self.header(before) and self.search_icon(before)==icon:
                    if self.wine_chat_tab(shell,before,icon,authorize,search=True):
                        time.sleep(.55)
                        before=self.frame(shell)
                        box=self.search_box(before)
            else:
                legacy_line("KAKAO_AUTO_SELF phase=search state=icon_unverified")
                authorize()
                self.native.shortcut(shell)
                time.sleep(.43)
                before=self.frame(shell)
                box=self.search_box(before)
        if box is None:
            # The search bar's contents can appear after Wine finishes
            # drawing the outline. Confirm a fresh frame without another click.
            for _ in range(2):
                time.sleep(.32)
                before=self.frame(shell)
                box=self.search_box(before)
                if box is not None:
                    break
        if box is None:
            legacy_line("KAKAO_AUTO_SELF phase=search state=empty_field_unverified")
            raise AutoSelfError("self_chat_empty_search_unverified")
        legacy_line("KAKAO_AUTO_SELF phase=search state=empty_field_verified")
        return box

    def _enter_search_query(self, shell, point, name, authorize):
        """Send the query once. Repeated input must prove the field is still empty."""
        authorize()
        self.native.guard(shell)
        self.desktop.click(*point)
        self.native.guard(shell)
        if NativeSearch.unicode_keys(name):
            # Wine's Qt search edit can retain focus yet ignore Ctrl+V.
            # Unicode keysyms avoid clipboard/IME timing for Korean-only
            # names. Never repeat typing into an unverified edit.
            for ch in name:
                authorize()
                self.native.guard(shell)
                self.desktop.press(f"U{ord(ch):04X}")
                time.sleep(.04)
            legacy_line("KAKAO_AUTO_SELF phase=search state=unicode_keys_sent")
        else:
            with temporary_clipboard(name.encode("utf-8")):
                self.native.guard(shell)
                self.desktop.press("ctrl+v")
                time.sleep(.30)

    def _stable_search_result(self, shell, point, field_y, name, authorize):
        """Require three matching result frames and any native proof again at click time."""
        time.sleep(.95)
        after=self.frame(shell)
        first=self.proven_result(after,name,field_y)
        # Only retry using Win32 if the first input demonstrably left the
        # same empty field. Never append on an unknown or wrong query.
        if first is None and NativeSearch.unicode_keys(name):
            empty_now=self.search_box(after)
            if empty_now is not None:
                point,field_y=empty_now
                self.wine_search_query(shell,after,point,name,authorize)
                time.sleep(.85)
                first=self.proven_result(self.frame(shell),name,field_y)
        if first is None:
            # Let the native result list repaint once more, without
            # typing again or opening anything on a partial OCR match.
            time.sleep(.32)
            first=self.proven_result(self.frame(shell),name,field_y,diagnose=True)
        native_proof={}
        if first is None:
            fresh=self.frame(shell)
            if self.native_query_matches(shell,fresh,point,field_y,name,authorize):
                native_proof={"native_query":True}
                first=self.proven_result(fresh,name,field_y,diagnose=True,**native_proof)
        if first is None:
            legacy_line("KAKAO_AUTO_SELF phase=search state=result_unverified")
            raise AutoSelfError("self_chat_result_unverified")
        second=self.proven_result(self.frame(shell),name,field_y,**native_proof)
        if first!=second:
            legacy_line("KAKAO_AUTO_SELF phase=search state=proof_rejected reason=unstable_result")
            raise AutoSelfError("self_chat_result_unverified")
        authorize()
        # Recheck exactly the same pixels and client under the last focus
        # guard before dispatch. A redraw is a stop, not permission to guess.
        last=self.frame(shell)
        if (self.proven_result(last,name,field_y,**native_proof)!=first or
                native_proof and not self.native_query_matches(shell,last,point,field_y,name,authorize)):
            legacy_line("KAKAO_AUTO_SELF phase=search state=proof_rejected reason=stale_result")
            raise AutoSelfError("self_chat_result_unverified")
        return last, first[0]

    @traced(Step.SEARCH)
    def open(self, name, *, authorize):
        """Open only the sole visible verified self result; never send here."""
        with desktop_transaction(timeout=5):
            with phase(Phase.ACTIVATE_CLIENT):
                authorize()
                shell = _main_shell()
                self.native.activate(shell,authorize=authorize)
            with phase(Phase.FIND_SEARCH_FIELD):
                point, field_y = self._active_search_box(shell, authorize)
            with phase(Phase.ENTER_QUERY):
                self._enter_search_query(shell, point, name, authorize)
            with phase(Phase.VERIFY_QUERY_AND_RESULT):
                frame, result_point = self._stable_search_result(shell, point, field_y, name, authorize)
            with phase(Phase.SELECT_ROOM):
                self.guard_result_point(shell, frame, result_point, authorize)
                emit(Step.SEARCH, Event.ROOM_SELECTION_REQUESTED)
                self.native.choose(shell, result_point, 2)
            with phase(Phase.VERIFY_NEW_WINDOW):
                return self._verify_opened_room(shell, name)

    def _verify_opened_room(self, shell, name):
        """Confirm a new window with the exact title and same native process."""
        finish=time.monotonic()+3
        while time.monotonic()<finish:
            try:
                focus=verified_new_foreground(name)
            except DesktopError as exc:
                if getattr(exc,"code","")!="room_not_found":
                    raise
            else:
                if focus.window==shell.id or (focus.pid,focus.process_start)!=(shell.pid,shell.process_start):
                    break
                emit(Step.SEARCH, Event.TARGET_VERIFIED)
                return focus
            time.sleep(.20)
        emit(Step.SEARCH, Event.ROOM_SELECTION_UNVERIFIED)
        raise AutoSelfError("self_chat_native_title_unverified")
