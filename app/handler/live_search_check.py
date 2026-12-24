"""Independent, authenticated LIVE-03 checks. Never select a search result."""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import secrets
import subprocess
import time

from PIL import ImageChops, ImageDraw

from app.uia import tab_keyboard, tab_timeline
from app.uia import accessibility_navigation as nav, keyboard_focus, search_result_evidence
from app.desktop import window_maximize
from app.uia.accessibility_overlay import _crop, same_frame
from app.handler.auto_self_room import AutoSelfRoom, Frame, _geometry, _main_shell, _ocr, _pointer_path, confirm_pointer, settle_pointer
from app.handler.closed_room_target import NativeSearch, copy_guarded_search, shell_identity
from app.desktop.desktop_control import DesktopCommandError, DesktopControl, DesktopError, _run, desktop_transaction, native_context_env
from app.handler.hybrid_room import HybridRoom, _image, _result_hit, candidate_result_rows, title_rect
from app.uia.ownership_probe import ClipRecovery
from app.uia.automatic_navigation import ActiveMain
from app.uia.search_row_names import result_name_states
from app.handler.named_chat import NamedChatError


_OPTIONAL_COPY_CUTOFF=22.0  # seconds; leave headroom below the 30s gateway read timeout
_CLIPBOARD_GATEWAY_CUTOFF=24.0
_CLIPBOARD_OPEN_FIELD_TIMEOUT=13.0
_CLIPBOARD_ACTIVATED_FIELD_TIMEOUT=7.0
_CLIPBOARD_MINIMUM_BUDGET=2.0
_POST_WRITE_REPAINT_START_CUTOFF=10.0  # preserve measured resize and readback headroom
_POST_WRITE_FINAL_PROOF_CUTOFF=26.0


_CLIPBOARD_PROGRESS=frozenset((
    b"foreground",b"initialize_com",b"create_uia",b"acquire_uia_root",b"initial_target",b"find_edit",
    b"verify_edit",b"verify_native_focus",b"ready_for_lease",b"create_owner",b"publish_open",
    b"publish_empty",b"publish_unicode",b"publish_close",b"publish_sequence",b"verify_open",
    b"verify_owner",b"verify_unicode",b"verify_close",b"guard_select",b"dispatch_select",
    b"verify_after_select",b"guard_paste",b"dispatch_paste",b"focus_after_paste",b"cleanup_open",
    b"cleanup_empty",b"cleanup_close",b"destroy_owner",b"finish_com",
    b"preflight_foreground",b"preflight_uia_composer_hit",b"preflight_enabled",
    b"preflight_password",b"preflight_readonly",b"preflight_win32_focus_hit",
    b"preflight_modifier",b"lease_released",
)) | frozenset(
    b"guard_"+action+b"_"+check
    for action in (b"select",b"paste")
    for check in (b"foreground",b"uia_geometry",b"enabled",b"password",
                  b"clipboard_owner",b"clipboard_owner_final",b"win32_focus_hit",b"modifier")
)


def _clipboard_progress_line(line):
    prefix=b"search_clip_step "
    marker=line[len(prefix):] if line.startswith(prefix) else b""
    return marker if marker in _CLIPBOARD_PROGRESS else None


def _clipboard_last_progress(raw):
    # Wine stdout is never returned or logged. Only a known complete line
    # can report a stage, including when the subprocess is killed on timeout.
    for line in reversed((raw or b"")[-8192:].splitlines(keepends=True)):
        if line.endswith(b"\n"):
            marker=_clipboard_progress_line(line.rstrip(b"\r\n"))
            if marker is not None:
                return marker.decode("ascii")
    return "unavailable"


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
    native_identity: tuple | None = None


@dataclass
class QueryProof:
    key: str
    query: str
    edit: tuple
    pixels: object
    caret: tuple | None
    before: bytes
    expiry: float


@dataclass
class NativeQueryProof:
    key: str
    query: str
    edit: tuple
    expiry: float



def _search_edits(data):
    # A Wine placeholder Edit with y~=33 can overlap the tab heading even
    # when UIA says owner matches. Never treat it as the displayed filter.
    return [r for r in nav._search_edits(data) if 58<=r[2]<=125 and 12<=r[4]<=48]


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


def _painted_edit(pixels,caret):
    # A provider-verified value can precede repaint. A blank field with
    # only a caret does not corroborate a newly rendered string.
    gray=pixels.convert("L")
    if caret is not None:
        ImageDraw.Draw(gray).rectangle(caret,fill=255)
    w,h=gray.size
    interior=gray.crop((3,2,min(w-4,max(80,w*3//4)),h-2))
    return sum(interior.histogram()[:125])>=6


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


def _has_empty_label(data, *, deadline=None):
    """Public empty-state text only, in the result pane; never OCR candidate names."""
    img=_image(data)
    w,h=img.size
    rail=int(nav._layout(data)[2])
    cx=(rail+w)//2
    half=min(172,(w-rail)//2)
    # Kakao versions center the public label near the upper list or midpane.
    for center in (142,(110+h-45)//2):
        # One public label check can run both bounded OCR modes (1.7s each).
        if deadline is not None and time.monotonic()+3.5>=deadline:
            return False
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
        self.hybrid=HybridRoom(desktop=self.desktop,native=self.native)
        self.clock=clock
        # Serialization uses the same desktop lock as other Kakao actions.
        # A worker restart intentionally invalidates all transient proofs.
        self.tabs={}
        self.keyboard_tab_requests={}

    def _guard(self,shell,geometry,authorize):
        authorize()
        if shell_identity(shell.id,focused=True)!=shell or _geometry(shell)!=geometry:
            raise LiveSearchError("kakao_main_changed")

    def _snapshot(self,shell,geometry,authorize,query=None,*,title_key=None,native_timeout=None):
        options={"result_title_key":title_key} if title_key is not None else {}
        if native_timeout is not None:
            options["native_timeout"]=native_timeout
        frame=nav._observe(authorize,self.desktop,target_name=query,native_context=True,**options)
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

    def _click(self,shell,geometry,data,row,authorize,*,before_dispatch=None):
        self._guard(shell,geometry,authorize)
        x,y,w,h=data["bounds"]
        rx,ry,rw,rh=row[1:5]
        gx,gy,gw,gh=geometry
        if (row not in data["rows"] or not nav._hit(row) or
                not (0<=rx<rx+rw<=w and 0<=ry<ry+rh<=h) or
                not (gx<=x+rx<x+rx+rw<=gx+gw and gy<=y+ry<y+ry+rh<=gy+gh)):
            raise LiveSearchError("control_rectangle_unverified")
        point=(x+rx+rw//2,y+ry+rh//2)
        def frame_guard():
            self._guard(shell,geometry,authorize)
            if not same_frame(_image(data),_crop(self.desktop.screenshot_png(),data["bounds"]),data):
                raise LiveSearchError("control_frame_changed")
            self._guard(shell,geometry,authorize)
        reason=settle_pointer(point,shell.id,move=_run,observe=_pointer_path)
        if reason=="owner":
            ClipRecovery().attempt(shell.id,point,frame_guard)
        frame_guard()
        if before_dispatch is not None:
            before_dispatch()
            frame_guard()
        reason=confirm_pointer(point,shell.id,observe=_pointer_path)
        if reason:
            error=LiveSearchError("control_pointer_unverified")
            error.pointer=reason
            raise error
        try:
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
            _run("wine","/opt/kakao/kakao-accessibility.exe",mode,"가",rect,timeout=8,expected_xid=shell.id)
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
        owned=_search_edits(data)
        if owned and (len(owned)!=1 or not _same_field(owned[0],edit)):
            raise LiveSearchError("search_focus_unverified")
        return edit

    def _owned_search_focus(self,frame,row=None):
        caret=self._focus(frame,row)
        edits=_search_edits(frame)
        if len(edits)!=1 or not _same_field(edits[0],caret):
            raise LiveSearchError("clipboard_search_owner_unverified")
        return caret

    def _existing_search(self,session,shell,geometry,frame,authorize):
        if nav._keyboard_search_edit(frame) is None:
            return None
        # An already active search is not a Friends→Chats transition.
        # Suppress navigation when its public view/owner is in doubt.
        self._guard(shell,geometry,authorize)
        if frame.get("_native_shell")!=shell or tuple(frame.get("_native_geometry",()))!=geometry:
            raise LiveSearchError("kakao_main_changed")
        if self._view(frame)!="chats":
            raise LiveSearchError("open_search_chat_view_unconfirmed")
        self._owned_search_focus(frame)
        return {"state":"already_on_chats","after":"chats","transport":"owned_search_observation",
                "navigation_receipt":"already_open_search","initial_view":"chats",
                "client_size":list(geometry[2:]),"search_caret_verified":True,
                "tab_ticket":self._tab_receipt(session,shell,geometry)}

    def _tab_receipt(self,session,shell,geometry):
        token=secrets.token_urlsafe(24)
        while len(self.tabs)>=8:
            del self.tabs[next(iter(self.tabs))]
        self.tabs[token]=TabProof(session,shell,geometry,self.clock()+900)
        return token

    @staticmethod
    def _tab_identity(shell):
        return (shell.id,shell.pid,shell.process_start,shell.title)

    def _measured_resize(self,shell,geometry,authorize,action,reason,query=None):
        self._guard(shell,geometry,authorize)
        expected=window_maximize.Window(*self._tab_identity(shell))
        try:
            receipt=window_maximize.display_mode(authorize,action,expected=expected)
        except (DesktopError,NamedChatError,ValueError,OSError) as exc:
            raise LiveSearchError(reason) from exc
        sizes=receipt.get("geometry",{})
        mode="maximized" if action=="maximize" else "normal"
        if (receipt.get("state")!="changed" or receipt.get("mode")!=mode or
                sizes.get("before")!=list(geometry[2:]) or sizes.get("after")==sizes.get("before")):
            raise LiveSearchError(reason)
        fresh=shell_identity(shell.id,focused=True)
        if self._tab_identity(fresh)!=self._tab_identity(shell):
            raise LiveSearchError("kakao_main_changed")
        after=_geometry(fresh)
        if sizes.get("after")!=list(after[2:]):
            raise LiveSearchError(reason)
        # Re-observe; the application's previously blank contents, its new
        # dynamic UIA targets and the actual position must all be fresh.
        time.sleep(.28)
        return fresh,after,self._snapshot(fresh,after,authorize,query)

    def _query_repaint(self,shell,geo,authorize,query,steps):
        def field_state(frame):
            view=self._view(frame)
            if view!="chats":
                if view in {"blank","friends"}:
                    return "blank" if view=="blank" else "different_view"
                return ("caret_view_unconfirmed" if nav._keyboard_search_edit(frame) is not None
                        else "view_unconfirmed")
            try:
                self._focus(frame)
            except LiveSearchError:
                return "focus_missing"
            return "focused"

        try:
            return nav.recover_activated_search(
                shell,geo,authorize,lambda fresh,size:self._snapshot(fresh,size,authorize,query),
                field_state,steps.append)
        except (DesktopError,NamedChatError,OSError,ValueError) as exc:
            raise LiveSearchError("search_repaint_unconfirmed") from exc

    def _post_write_repaint(self,shell,geo,edit,query,authorize,steps):
        # Resize only. The helper ends at the same maximum geometry or
        # refuses; none of its observers can dispatch search keys or clicks.
        receipts=set()

        def report(code):
            receipts.add(code)
            steps.append("post_write_"+code)

        def field_state(data):
            view=self._view(data)
            if view!="chats":
                return {"friends":"different_view","blank":"blank"}.get(view,"view_unconfirmed")
            restored=tuple(data["_native_geometry"])!=geo
            try:
                candidate=self._owned_search_focus(data,None if restored else edit)
            except LiveSearchError:
                return "focus_missing"
            if restored and candidate[10]&16384:
                report("restored_exact_value_observed")
            return "focused"

        try:
            fresh,actual,frame,state=nav.recover_activated_search(
                shell,geo,authorize,lambda fresh,size:self._snapshot(fresh,size,authorize,query),
                field_state,report,require_maximized=True)
        except (DesktopError,NamedChatError,OSError,ValueError) as exc:
            raise LiveSearchError("search_post_write_repaint_unconfirmed",True) from exc
        if state!="focused" or "repaint_restored_focused" not in receipts:
            raise LiveSearchError("search_post_write_focus_unconfirmed",True)
        field=self._owned_search_focus(frame,edit)
        return fresh,actual,frame,field

    def _tab(self,session,authorize,*,started):
        attempted=False
        captured={}
        trace={"transport":"shared_tab_navigation"}
        dispatch_ns=None
        before_native=({"state":"unavailable"},None)
        before_image=None
        before_heading="unavailable"
        request_ns=int(started*tab_timeline.NSEC)

        def capture(when,shell,geometry,frame,row):
            # Preserve the regular verified navigation readback separately
            # from the new post-click timing observations.
            captured[when]=(shell,geometry,frame,row)

        def prepare_blank(shell,geometry):
            trace.update(initial_view="blank",initial_client_size=list(geometry[2:]),
                         recovery="maximize_requested")
            fresh,actual,frame=self._measured_resize(
                shell,geometry,authorize,"maximize","main_blank_recovery_unconfirmed")
            state=self._view(frame)
            trace.update(recovery="maximized",view_after_recovery=state,
                         client_size=list(actual[2:]))
            if state not in {"friends","chats"}:
                raise LiveSearchError("main_render_blank")
            return {"state":"repaint_ready","after":state,**trace}

        def mark_dispatch():
            nonlocal attempted,dispatch_ns
            attempted=True
            dispatch_ns=time.monotonic_ns()
            trace["dispatch_monotonic_ns"]=dispatch_ns

        def measure(stage,shell,geometry,frame,returned_ns):
            nonlocal before_native,before_image,before_heading
            def guard():
                self._guard(shell,geometry,authorize)
            if stage=="baseline":
                before_image=_image(frame)
                before_heading=tab_timeline.rendered_baseline(before_image)
                before_native=tab_timeline.baseline(guard,geometry,expected_xid=shell.id)
                return
            if dispatch_ns is not None and stage=="unconfirmed":
                trace["input_timeline"]={"dispatch_monotonic_ns":dispatch_ns,
                    "x11_command_result":"unconfirmed",
                    "x11_command_return_ms":tab_timeline._ms(returned_ns-dispatch_ns)}
            elif dispatch_ns is not None:
                trace["input_timeline"]=tab_timeline.observe(
                    self.desktop,guard,geometry,frame["bounds"],before_image,before_heading,
                    before_native,dispatch_ns,returned_ns,request_ns,expected_xid=shell.id)
                trace["input_timeline"]["x11_command_result"]="returned"
            if "input_timeline" in trace:
                print("KAKAO_CHAT_TAB_TIMELINE",trace["input_timeline"],flush=True)

        try:
            landed=nav.navigate("chat_tab",authorize,self.desktop,blank_setup=prepare_blank,
                                observe_frame=capture,dispatch_started=mark_dispatch,diagnose_tab=measure,
                                existing_search=lambda shell,geo,frame:self._existing_search(
                                    session,shell,geo,frame,authorize))
            if landed["state"] in {"repaint_ready","already_on_chats"}:
                return landed
            trace["navigation_receipt"]=landed["state"]
            if "attempt_count" in landed:
                trace["attempt_count"]=landed["attempt_count"]
            record=captured.get("before_click") or captured.get("initial")
            if record is None:
                raise LiveSearchError("tab_window_observation_unavailable")
            shell,geometry,frame,row=record
            before=self._view(frame)
            trace.update(initial_view=before,initial_client_size=list(geometry[2:]))
            if row is not None:
                trace["target_rect"]=row[1:5]

            evidence=captured.get("after_click" if attempted else "already")
            if evidence is None:
                raise LiveSearchError("chat_view_unconfirmed_after_click" if attempted else
                                      "tab_navigation_not_dispatched")
            fresh,actual,after,_=evidence
            size=list(actual[2:])
            self._guard(fresh,actual,authorize)
            if self._tab_identity(shell)!=self._tab_identity(fresh):
                raise LiveSearchError("kakao_main_changed")
            state=self._view(after)
            trace.update(client_size=size,readbacks=[state])
            if attempted and dispatch_ns is not None:
                trace["normal_readback_ms"]=tab_timeline._ms(time.monotonic_ns()-dispatch_ns)
                trace["normal_readback_geometry_changed"]=geometry!=actual
            if not attempted:
                if landed["state"]!="already_verified" or state!="chats":
                    raise LiveSearchError("chat_view_unconfirmed")
                return {"state":"already_on_chats","after":"chats",
                        "tab_ticket":self._tab_receipt(session,fresh,actual),**trace}
            if geometry!=actual:
                # Rendering recovery inside the legacy action cannot make
                # the pre-reflow tab proof transferable to a resized pane.
                raise LiveSearchError("tab_geometry_changed_during_action")
            if before!="friends":
                raise LiveSearchError("friends_view_not_observed_before_tab")
            if landed["state"]!="navigation_verified" or state!="chats":
                raise LiveSearchError("chat_view_unconfirmed_after_click")
            if not any(r[5]==50008 and r[1]>=nav._layout(after)[2] and r[3]>=size[0]//3
                       and r[4]>=size[1]//4 and r[2]>=65 for r in after["rows"]):
                raise LiveSearchError("chat_list_unconfirmed_after_click")
            return {"state":"tab_verified","before":"friends","after":"chats",
                    "tab_ticket":self._tab_receipt(session,fresh,actual),**trace}
        except (ValueError,DesktopError,OSError) as exc:
            reason=(exc.reason if isinstance(exc,LiveSearchError) else str(exc)
                    if str(exc)=="navigation_pointer_unverified" else "chat_tab_readback_failed")
            error=LiveSearchError(reason,attempted or getattr(exc,"attempted",False))
            error.tab_trace=trace
            raise error from exc

    def _keyboard_tab(self,session,target,request,authorize,*,started):
        # This diagnostic cannot issue any search ticket, even on a visible
        # transition. Invalidate this browser's old ticket's authority too.
        now=self.clock()
        self.keyboard_tab_requests={k:v for k,v in self.keyboard_tab_requests.items() if v>=now}
        key=(session,request)
        if not request or key in self.keyboard_tab_requests or len(self.keyboard_tab_requests)>=64:
            raise LiveSearchError("keyboard_tab_request_already_used")
        self.keyboard_tab_requests[key]=now+300
        for token in list(self.tabs):
            if secrets.compare_digest(self.tabs[token].session,session):
                del self.tabs[token]

        trace={"transport":"native_tab_space","target":target,"key_attempted":False}
        request_ns=int(started*tab_timeline.NSEC)
        try:
            shell=shell_identity(int(_run("xdotool","getactivewindow",timeout=1)),focused=True)
            geo=_geometry(shell)
            def guard():
                self._guard(shell,geo,authorize)
            frame=self._snapshot(shell,geo,authorize,native_timeout=4)
            source=self._view(frame)
            trace.update(initial_view=source,client_size=list(geo[2:]))
            if source==target:
                return {"state":"keyboard_tab_already_selected","before":source,"after":source,
                        "action_attempted":False,**trace}
            if source not in {"friends","chats"}:
                raise LiveSearchError("keyboard_tab_source_unverified")
            reference=_image(frame)
            initial_focus=keyboard_focus.raw_x11_focus(shell.id)
            before_native=tab_timeline.baseline(guard,geo,target=target,expected_xid=shell.id)
            trace["native_baseline"]=before_native[0]
            if tab_timeline._selected(before_native[0],target):
                raise LiveSearchError("keyboard_tab_baseline_conflict")

            def approve():
                guard()
                if keyboard_focus.raw_x11_focus(shell.id)!=initial_focus:
                    raise LiveSearchError("keyboard_tab_x11_focus_changed")
                image=_crop(self.desktop.screenshot_png(timeout=.36),frame["bounds"])
                if not tab_timeline.same_public_heading(reference,image):
                    raise LiveSearchError("keyboard_tab_source_changed_before_key")
                guard()
                if keyboard_focus.raw_x11_focus(shell.id)!=initial_focus:
                    raise LiveSearchError("keyboard_tab_x11_focus_changed")
            outcome,ack,returned=tab_keyboard.press(
                target,geo,approve,min(time.monotonic_ns()+6*tab_timeline.NSEC,
                                       request_ns+16*tab_timeline.NSEC),expected_xid=shell.id)
            trace.update(key_receipt=outcome,key_attempted=ack is not None and outcome!="prekey_focus_changed")
            if not trace["key_attempted"]:
                raise LiveSearchError("keyboard_tab_prekey_refused")
            timeline=tab_timeline.observe(
                self.desktop,guard,geo,frame["bounds"],reference,source,before_native,
                ack,returned,request_ns,target=target,transport="native_tab_space",expected_xid=shell.id)
            trace["input_timeline"]=timeline
            print("KAKAO_KEYBOARD_TAB_TIMELINE",target,timeline,flush=True)
            if timeline["stop"]=="capture_or_context_unverified":
                raise LiveSearchError("keyboard_tab_context_changed",True)
            observed=timeline["first_rendered_target_capture_ms"]
            positive=observed is not None
            settled=source
            list_ready=False
            # Ordinary readback is distinct from the timing observation. It
            # may see a late heading; its timing is not part of the 5s lane.
            try:
                if time.monotonic_ns()<request_ns+22*tab_timeline.NSEC:
                    after=self._snapshot(shell,geo,authorize,native_timeout=2.2)
                    settled=self._view(after)
                    trace["normal_readback_ms"]=tab_timeline._ms(time.monotonic_ns()-ack)
                    layout=nav._layout(after)
                    list_ready=settled=="chats" and nav._header(after) and any(
                        r[5]==50008 and r[1]>=layout[2] and r[3]>=geo[2]//3 and
                        r[4]>=geo[3]//4 and r[2]>=65 and nav._hit(r) for r in after["rows"])
                else:
                    settled="unavailable"
            except (DesktopError,ValueError,OSError) as exc:
                if isinstance(exc,LiveSearchError) and exc.reason=="kakao_main_changed":
                    raise
                settled="unavailable"
            guard()
            trace.update(normal_view=settled,chat_list_ready=list_ready)
            if positive and settled in {"friends","chats"} and settled!=target:
                raise LiveSearchError("keyboard_tab_readback_conflict",True)
            if outcome!="space_sent":
                raise LiveSearchError("keyboard_tab_dispatch_unconfirmed",True)
            if not positive and settled!=target:
                raise LiveSearchError("keyboard_tab_transition_unconfirmed",True)
            return {"state":"keyboard_tab_verified","before":source,"after":target,
                    "action_attempted":True,**trace}
        except (DesktopError,ValueError,OSError) as exc:
            reason=exc.reason if isinstance(exc,LiveSearchError) else "keyboard_tab_observation_failed"
            error=LiveSearchError(reason,trace["key_attempted"] or getattr(exc,"attempted",False))
            error.tab_trace=trace
            raise error from exc

    @staticmethod
    def _edit_rect(data,edit):
        x,y,_,_=data["bounds"]
        left,top,w,h=edit[1:5]
        return ",".join(map(str,(x+left,y+top,x+left+w,y+top+h)))

    def _native_clipboard(self,shell,geo,data,edit,query,authorize,*,timeout):
        # X11 foreground/keyboard window and geometry must still match the
        # freshly checked owned Edit; Wine independently proves Win32 focus.
        self._guard(shell,geo,authorize)
        rect=self._edit_rect(data,edit)
        try:
            proc=subprocess.run(
                ["wine","/opt/kakao/kakao-accessibility.exe","staged_search_clipboard",query,rect],
                stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                timeout=timeout,check=False,env=native_context_env(shell.id))
        except subprocess.TimeoutExpired as exc:
            error=LiveSearchError("native_search_clipboard_unconfirmed",True)
            error.clipboard_progress=_clipboard_last_progress(exc.output)
            raise error from None
        except OSError:
            raise LiveSearchError("native_search_clipboard_unconfirmed",True) from None
        if proc.returncode in {30,31,32,90,91,92,93,94,95,96}:
            return "prekey","native_target_refused"
        if proc.returncode or len(proc.stdout)>8192:
            raise LiveSearchError("native_search_clipboard_unconfirmed",True)
        lines=proc.stdout.splitlines()
        receipts=[(i,line) for i,line in enumerate(lines)
                  if line and _clipboard_progress_line(line) is None]
        stages={
            b"prekey":{b"focus_unverified",b"clipboard_publish_failed",b"clipboard_payload_unverified",
                       b"focus_or_lease_changed",b"provider_changed"},
            b"attempted":{b"selection_unconfirmed",b"clipboard_payload_unverified_after_select",
                          b"focus_or_lease_changed_after_select",b"paste_unconfirmed",
                          b"focus_changed_after_paste",b"paste_sent"},
        }
        parts=receipts[0][1].split() if len(receipts)==1 else []
        if len(parts)!=3 or parts[0]!=b"search_clipboard" or parts[2] not in stages.get(parts[1],set()):
            raise LiveSearchError("native_search_clipboard_unconfirmed",True)
        if (parts[2]==b"paste_sent" and not any(
                _clipboard_progress_line(line)==b"lease_released" for line in lines[receipts[0][0]+1:])):
            # A paste receipt printed before native cleanup is not a safe
            # point at which to resume querying the active UIA provider.
            raise LiveSearchError("native_search_clipboard_unconfirmed",True)
        return parts[1].decode("ascii"),parts[2].decode("ascii")

    @staticmethod
    def _claim_request(book,request):
        if request in book.requests or len(book.requests)>=32:
            raise LiveSearchError("search_request_already_used")
        # Even a focus-only action makes previous result proof stale.
        book.requests.add(request)
        book.result=None

    def _motion(self,book,request,authorize):
        self._claim_request(book,request)
        shell,geo=book.shell,book.geometry
        frame=self._snapshot(shell,geo,authorize)
        if self._view(frame)!="chats":
            raise LiveSearchError("chat_view_unconfirmed")
        edit=self._owned_search_focus(frame)
        rect=self._edit_rect(frame,edit)
        self._guard(shell,geo,authorize)
        try:
            receipt=_run("wine","/opt/kakao/kakao-accessibility.exe","staged_search_motion",
                         "가",rect,timeout=6,expected_xid=shell.id).split()
        except DesktopCommandError as exc:
            refused=exc.kind=="exit" and exc.returncode in {30,31,32,90,91,92,93,94,95,96}
            raise LiveSearchError("search_motion_unconfirmed",not refused) from exc
        if receipt==[b"search_motion",b"prekey",b"focus_unverified"]:
            raise LiveSearchError("search_focus_unverified")
        evidence={b"win32_focus_moved":"win32_focus_moved",b"uia_focus_moved":"uia_focus_moved"}
        if len(receipt)!=3 or receipt[:2]!=[b"search_motion",b"verified"] or receipt[2] not in evidence:
            raise LiveSearchError("search_motion_unconfirmed",True)
        try:
            self._guard(shell,geo,authorize)
        except LiveSearchError as exc:
            raise LiveSearchError(exc.reason,True) from exc
        return {"state":"keyboard_motion_verified","evidence":evidence[receipt[2]],
                "action_attempted":True,"focus_restored":False}

    def _key_sample(self,shell,geo,rect,authorize,*,attempted=False,require_verified_edit=False):
        def guard():
            try:
                self._guard(shell,geo,authorize)
            except (DesktopError,OSError,ValueError) as exc:
                raise LiveSearchError("server_keyboard_window_changed",attempted) from exc
        guard()
        try:
            native=(keyboard_focus.native_sample(rect,require_verified_edit=True,expected_xid=shell.id)
                    if require_verified_edit else keyboard_focus.native_sample(rect,expected_xid=shell.id))
        except (DesktopError,OSError,ValueError) as exc:
            reason=("server_public_search_edit_unverified" if require_verified_edit else
                    "server_win32_focus_probe_unconfirmed")
            raise LiveSearchError(reason,attempted) from exc
        try:
            raw=keyboard_focus.raw_x11_focus(shell.id)
        except (DesktopError,OSError,ValueError) as exc:
            raise LiveSearchError("x11_keyboard_focus_unverified",attempted) from exc
        guard()
        return native,raw

    def _key_edit(self,shell,geo,authorize,query=None,expected=None,*,attempted=False,title_key=None):
        try:
            data=self._snapshot(shell,geo,authorize,query,title_key=title_key)
            if self._view(data)!="chats":
                raise LiveSearchError("chat_view_unconfirmed")
            field=self._owned_search_focus(data,expected)
            return data,field
        except (DesktopError,OSError,ValueError) as exc:
            if isinstance(exc,LiveSearchError):
                reason=exc.reason
            elif title_key is not None and isinstance(exc,ValueError):
                reason="search_title_receipt_invalid"
            elif title_key is not None and isinstance(exc,DesktopCommandError):
                reason="search_title_native_probe_unconfirmed"
            elif title_key is not None and str(exc) in {"accessibility_frame_changed",
                    "accessibility_window_changed","accessibility_geometry_mismatch"}:
                reason=str(exc)
            else:
                reason="server_keyboard_observation_failed"
            raise LiveSearchError(reason,attempted) from exc

    def _ready_x11_key(self,shell,geo,rect,authorize,*,owner=None,require_verified_edit=False):
        native,raw=self._key_sample(shell,geo,rect,authorize,require_verified_edit=require_verified_edit)
        if owner is not None and owner!=(native["root"],native["pid"]):
            raise LiveSearchError("server_keyboard_window_changed")
        if not native["search_focus"]:
            raise LiveSearchError("server_win32_search_caret_unverified")
        if not native["modifiers_idle"]:
            raise LiveSearchError("server_keyboard_modifiers_active")
        return native,raw

    def _one_x11_key(self,shell,geo,rect,key,authorize,*,owner=None,require_verified_edit=False):
        native,raw=self._ready_x11_key(shell,geo,rect,authorize,owner=owner,
                                     require_verified_edit=require_verified_edit)
        # One XTEST key, no focus/click, no fallback after a possible dispatch.
        try:
            self.desktop.press(key)
        except (DesktopError,OSError):
            raise LiveSearchError("server_keyboard_dispatch_unconfirmed",True) from None
        return native,raw

    def _x11_motion(self,book,request,authorize):
        self._claim_request(book,request)
        shell,geo=book.shell,book.geometry
        frame,edit=self._key_edit(shell,geo,authorize)
        rect=self._edit_rect(frame,edit)
        before,raw_before=self._one_x11_key(shell,geo,rect,"Tab",authorize)
        time.sleep(.24)
        after,raw_after=self._key_sample(shell,geo,rect,authorize,attempted=True)
        if (before["root"],before["pid"])!=(after["root"],after["pid"]):
            raise LiveSearchError("server_keyboard_window_changed",True)
        evidence=keyboard_focus.movement(before,after,edit)
        return {"state":"keyboard_motion_verified" if evidence else "keyboard_motion_inconclusive",
                "transport":"x11","evidence":evidence or "no_positive_focus_change",
                "action_attempted":True,"focus_restored":False,
                "keyboard_focus":{"before":keyboard_focus.public_sample(before),
                                  "after":keyboard_focus.public_sample(after),
                                  "x11_raw_focus_changed":raw_before!=raw_after,
                                  "win32_focus_changed":before["focus"]!=after["focus"],
                                  "win32_caret_changed":before["caret"]!=after["caret"]}}

    @staticmethod
    def _without_caret(pixels,caret):
        if caret is None:
            return pixels
        cleaned=pixels.copy()
        # Ignore precisely the independently reported caret pixels, not a
        # whole character cell or arbitrary ink in the narrow input crop.
        ImageDraw.Draw(cleaned).rectangle(caret,fill=pixels.getpixel((0,0)))
        return cleaned

    @staticmethod
    def _native_empty(edit):
        flags=edit[10]
        if flags&(1024|16384):
            return False
        return True if flags&512 else None

    @staticmethod
    def _empty_key_field(data,edit):
        native=LiveSearchCheck._native_empty(edit)
        if native is not None:
            return native  # Never override native evidence of an existing value.
        pixels=LiveSearchCheck._without_caret(nav._edit_crop(data,edit),_caret_crop(data,edit))
        w,h=pixels.size
        label,_=AutoSelfRoom._search_label(Frame(pixels,0,0),(0,0,w,h))
        return label in {"채팅방참여자검색","참여자검색"}

    @staticmethod
    def _ascii_a_visible(pixels):
        w,h=pixels.size
        rows=_ocr(pixels,(0,0,w,h),psm=10,language="eng")
        return len(rows)==1 and len(rows[0])==1 and rows[0][0].text=="a" and rows[0][0].confidence>=68

    def _prepare_ascii_key(self,shell,geo,authorize,query,checks,*,refocus,allow_existing,title_key):
        def empty_status(data,edit):
            return self._native_empty(edit) if allow_existing else self._empty_key_field(data,edit)

        first,edit=self._key_edit(shell,geo,authorize,query,title_key=title_key)
        checks["initial_empty"]=empty_status(first,edit)
        if not allow_existing and not checks["initial_empty"]:
            raise LiveSearchError("server_keyboard_search_not_empty")
        time.sleep(.15)
        prior,row=self._key_edit(shell,geo,authorize,query,edit,title_key=title_key)
        checks["same_edit"]=True
        checks["prior_empty"]=empty_status(prior,row)
        baseline=nav._edit_crop(prior,row)
        marker=_caret_crop(prior,row)
        result_before=_viewport(prior)[1]
        checks["viewport_changed"]=_viewport(first)[1]!=result_before
        checks["caret_rect_stable"]=_caret_crop(first,edit)==marker
        checks["edit_pixels_stable"]=_matching_edit(nav._edit_crop(first,edit),baseline,
                                                     _caret_crop(first,edit),marker)
        # The result list refreshes independently of the search field. Both
        # fresh observations have the same independently owned Edit/caret;
        # their explicit empty proofs, not list/caret/blink equality, gate
        # the empty-only mode. The explicit edit mode checks non-password
        # identity immediately before key dispatch instead of checking value.
        if not allow_existing and not checks["prior_empty"]:
            raise LiveSearchError("server_keyboard_empty_proof_changed")
        owner=None
        initial_proof=first
        if refocus:
            # Both pre-key frames must agree even across the optional focus
            # click; do not attribute a focus-driven list change to the key.
            initial_proof=prior
            rect=self._edit_rect(prior,row)
            def ready():
                nonlocal owner
                native,_=self._ready_x11_key(shell,geo,rect,authorize,require_verified_edit=allow_existing)
                owner=(native["root"],native["pid"])
            try:
                # Deliberate alternative chosen by the operator, not a
                # fallback. No native click, shortcut, reflow or retry.
                self._click(shell,geo,prior,row,authorize,before_dispatch=ready)
            except LiveSearchError as exc:
                checks["focus_click_attempted"]=exc.attempted
                raise
            checks["focus_click_attempted"]=True
            time.sleep(.24)
            prior,row=self._key_edit(shell,geo,authorize,query,row,attempted=True,title_key=title_key)
            checks["post_click_empty"]=empty_status(prior,row)
            if not allow_existing and not checks["post_click_empty"]:
                raise LiveSearchError("server_keyboard_post_click_empty_unverified",True)
            baseline=nav._edit_crop(prior,row)
            marker=_caret_crop(prior,row)
            result_before=_viewport(prior)[1]
        if refocus and owner is None:
            raise LiveSearchError("server_keyboard_window_changed",True)
        try:
            self._one_x11_key(shell,geo,self._edit_rect(prior,row),"a",authorize,owner=owner,
                              require_verified_edit=allow_existing)
        except LiveSearchError as exc:
            checks["key_attempted"]=exc.attempted
            raise
        checks["key_attempted"]=True
        return row,baseline,marker,result_before,(initial_proof,prior)

    def _x11_ascii(self,book,request,authorize,*,started,refocus=False,allow_existing=False):
        self._claim_request(book,request)
        diagnostic={"initial_empty":None,"prior_empty":None,"same_edit":False,
                    "viewport_changed":None,"caret_rect_stable":None,"edit_pixels_stable":None,
                    "focus_click_attempted":False,"post_click_empty":None,"key_attempted":False}
        try:
            return self._read_x11_ascii(book,authorize,diagnostic,started=started,
                                        refocus=refocus,allow_existing=allow_existing)
        except (DesktopError,NamedChatError,OSError,ValueError) as exc:
            attempted=diagnostic["focus_click_attempted"] or diagnostic["key_attempted"]
            if isinstance(exc,LiveSearchError):
                exc.attempted=exc.attempted or attempted
                exc.keyboard_preflight=diagnostic
                raise
            error=LiveSearchError("server_keyboard_observation_failed",attempted)
            error.keyboard_preflight=diagnostic
            raise error from exc

    def _read_x11_ascii(self,book,authorize,diagnostic,*,started,refocus,allow_existing):
        shell,geo=book.shell,book.geometry
        query="a"  # constant; this diagnostic never accepts an input string
        title_key=secrets.token_hex(16) if allow_existing else None
        row,baseline,marker,result_before,before_pair=self._prepare_ascii_key(
            shell,geo,authorize,query,diagnostic,refocus=refocus,allow_existing=allow_existing,title_key=title_key)
        time.sleep(.42)
        observed,seen=self._key_edit(shell,geo,authorize,query,row,attempted=True,title_key=title_key)
        time.sleep(.24)
        final,confirmed=self._key_edit(shell,geo,authorize,query,row,attempted=True,title_key=title_key)
        pixels=nav._edit_crop(final,confirmed)
        caret=_caret_crop(final,confirmed)
        pixels_changed=not _matching_edit(baseline,pixels,marker,caret)
        stable_input=_matching_edit(nav._edit_crop(observed,seen),pixels,_caret_crop(observed,seen),caret)
        observed_view,final_view=_viewport(observed)[1],_viewport(final)[1]
        result_changed=observed_view==final_view and final_view!=result_before
        conflict=bool((seen[10]&1024 and not seen[10]&16384) or
                      (confirmed[10]&1536 and not confirmed[10]&16384))
        native="mismatch" if conflict else "uia_value" if confirmed[10]&16384 else "unavailable"
        if native=="unavailable":
            try:
                native=self.hybrid._native_read_search_value(
                    shell,{**final,"_verified_visual_chat":True},confirmed,query,authorize)
            except (DesktopError,NamedChatError,OSError,ValueError) as exc:
                raise LiveSearchError("server_keyboard_observation_failed",True) from exc
        exact_native=native in {"uia_value","msaa_value","win32_value"}
        new_generation=stable_input and pixels_changed and result_changed
        result_proof=None
        if allow_existing:
            result_proof=search_result_evidence.compare(before_pair,(observed,final),
                explicit_empty=lambda frame:_has_empty_label(frame,deadline=started+27.0))
            # Read-only OCR/crop computation cannot extend a stale desktop
            # authorization. The helper never selects a result or types again.
            self._guard(shell,geo,authorize)
            # This diagnostic may edit an existing filter at the caret or
            # replace its selection. A persisted letter a is not a new input
            # receipt; list/field change without an exact a is only partial.
            before_exact=bool(row[10]&16384) if row[10]&(512|1024|16384) else None
            diagnostic["exact_a_before_key"]=before_exact
            independently_changed=result_proof["basis"] in search_result_evidence.VERIFIED
            result_proof["native_input_value"]=native
            if exact_native and (before_exact is False or before_exact is None and stable_input and pixels_changed):
                state="keyboard_ascii_verified" if stable_input and pixels_changed else "keyboard_ascii_received_unpainted"
                evidence=native
            elif (before_exact is not True and independently_changed and stable_input and pixels_changed and
                  native=="unavailable" and self._ascii_a_visible(self._without_caret(pixels,caret)) and
                  not self._ascii_a_visible(self._without_caret(baseline,marker))):
                state,evidence="keyboard_ascii_verified","exact_edit_crop_and_new_results"
            elif independently_changed and native!="blocked":
                state,evidence="keyboard_search_results_changed",result_proof["basis"]
            elif new_generation and native!="blocked":
                state,evidence="keyboard_ascii_partial","edit_and_results_changed_without_new_exact_value"
            else:
                state="keyboard_ascii_inconclusive"
                evidence=("existing_a_not_newly_verified" if exact_native else native)
        elif exact_native:
            state="keyboard_ascii_verified" if stable_input and pixels_changed else "keyboard_ascii_received_unpainted"
            evidence=native
        elif (native=="unavailable" and new_generation and
              self._ascii_a_visible(self._without_caret(pixels,caret))):
            state,evidence="keyboard_ascii_verified","exact_edit_crop_and_new_results"
        else:
            state,evidence="keyboard_ascii_inconclusive",native
        return {"state":state,"transport":"x11_focus_click" if refocus else "x11",
                "evidence":evidence,"action_attempted":True,"keyboard_preflight":diagnostic,
                "edit_pixels_changed":pixels_changed,"edit_pixels_stable":stable_input,
                "result_view_changed":result_changed,
                **({"search_results_probe":result_proof} if result_proof is not None else {})}

    def _title_scan(self,book,query,authorize,*,started):
        # Compare with a reference supplied by the operator; do not write it
        # into KakaoTalk, select a row, or issue an action/result ticket.
        shell,geo=book.shell,book.geometry
        digest_key=secrets.token_hex(16)
        first,edit=self._key_edit(shell,geo,authorize,query,title_key=digest_key)
        time.sleep(.18)
        second,_=self._key_edit(shell,geo,authorize,query,edit,title_key=digest_key)
        proof=search_result_evidence.scan_titles(first,second,query,bytes.fromhex(digest_key),
                                               deadline=started+24.0)
        self._guard(shell,geo,authorize)
        return {"state":"visible_result_title_scan","action_attempted":False,**proof}

    def _query(self,book,query,request,authorize,*,started,focused_only=False):
        self._claim_request(book,request)
        shell,geo=book.shell,book.geometry
        phase_ms={}
        def timing(stage):
            phase_ms[stage]=int((time.monotonic()-started)*1000)
        before=self._snapshot(shell,geo,authorize,query)
        timing("initial_snapshot")
        if self._view(before)!="chats":
            raise LiveSearchError("chat_view_unconfirmed")
        attempted=False
        focus_method="native_caret"
        steps=["chats_painted"]
        initial_size=list(geo[2:])
        try:
            try:
                edit=self._owned_search_focus(before) if focused_only else self._focus(before)
            except LiveSearchError:
                if focused_only:
                    raise LiveSearchError("search_focus_unverified") from None
                edits=_search_edits(before)
                if len(edits)>1 or nav._keyboard_search_edit(before) is not None:
                    raise LiveSearchError("search_edit_ambiguous")
                if edits:
                    focus_method="owned_edit"
                    try:
                        self._click(shell,geo,before,edits[0],authorize)
                    except LiveSearchError as exc:
                        if (exc.reason!="control_pointer_unverified" or exc.attempted or
                                getattr(exc,"pointer",None)=="owner"):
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
                        try:
                            self._click(shell,geo,before,button,authorize)
                        except LiveSearchError as exc:
                            if (exc.reason!="control_pointer_unverified" or exc.attempted or
                                    getattr(exc,"pointer",None)=="owner"):
                                raise
                            steps.append("magnifier_pointer_refused_preclick")
                            button=None
                        else:
                            steps.append("magnifier_click_sent")
                    else:
                        button=None
                    if button is None:
                        focus_method="guarded_shortcut"
                        self._guard(shell,geo,authorize)
                        attempted=True
                        self.native.shortcut(shell)
                        steps.append("search_shortcut_sent")
                attempted=True
                for delay in (.45,.36):
                    time.sleep(delay)
                    before=self._snapshot(shell,geo,authorize,query)
                    after_view=self._view(before)
                    if after_view=="blank":
                        continue  # A pending repaint is not evidence to type.
                    if after_view!="chats":
                        raise LiveSearchError("chat_view_unconfirmed")
                    try:
                        edit=self._focus(before,edits[0] if edits else None)
                        break
                    except LiveSearchError:
                        pass
                else:
                    activated=focus_method in {"owned_magnifier","guarded_shortcut"}
                    if activated and (after_view=="blank" or nav.search_activation_needs_redraw(before)):
                        steps.append("repaint_activated_search_field_not_observed")
                        shell,geo,before,field_state=self._query_repaint(shell,geo,authorize,query,steps)
                        timing("repaint")
                        # Old tab/result proofs cannot be reused at old bounds.
                        book.shell,book.geometry=shell,geo
                        if field_state in {"blank","different_view","view_unconfirmed","caret_view_unconfirmed"}:
                            raise LiveSearchError("search_view_unconfirmed_after_repaint")
                        if field_state!="focused":
                            raise LiveSearchError("search_focus_missing_after_repaint")
                        edit=self._focus(before)
                    elif _search_edits(before):
                        raise LiveSearchError("search_focus_missing_after_activation")
                    elif any(r[5]==50004 and r[7] for r in before["rows"]):
                        raise LiveSearchError("search_edit_not_in_search_band")
                    else:
                        raise LiveSearchError("search_edit_missing_after_activation")
            steps.append("focus_ok")
            timing("focus")
            first=nav._edit_crop(before,edit)
            caret_before=_caret_crop(before,edit)
            baseline=_viewport(before)[1]
            if edit[10]&16384:
                return {"state":"query_already_exact","client_size":list(geo[2:])}

            def focused():
                frame=self._snapshot(shell,geo,authorize,query)
                current=self._owned_search_focus(frame,edit) if focused_only else self._focus(frame,edit)
                if focused_only and self._view(frame)!="chats":
                    raise LiveSearchError("search_focus_unverified")
                # Public title pixels from the confirmed Chats frame must
                # remain unchanged. Capture only above the guarded Edit.
                rail=int(nav._layout(before)[2])
                title=(rail,12,min(before["bounds"][2],rail+105),max(25,min(68,edit[2])))
                if (_image(before).crop(title).tobytes()!=_image(frame).crop(title).tobytes()):
                    raise LiveSearchError("chat_view_changed_during_search")
                return frame,current

            # A native one-shot input requires its exact Edit and actual
            # caret again. Clipboard can replace it only on the native
            # helper's explicit *pre-key* refusal; ambiguous native writes
            # are never followed by another write.
            checked,current=focused()
            refusal=[]
            sources=[]
            try:
                native_exact=self.hybrid._native_replace_search(
                    shell,{**checked,"_verified_visual_chat":True},current,query,authorize,
                    prekey_refusal=refusal.append,staged=True,value_source=sources.append)
                timing("native_provider")
            except (NamedChatError,DesktopError,OSError,ValueError) as exc:
                attempted=True
                steps.append("native_input_outcome_unknown")
                raise LiveSearchError("native_search_input_unconfirmed",True) from exc
            def owned_focus():
                frame,caret=focused()
                return frame,self._owned_search_focus(frame,caret)

            if native_exact is None:
                steps.append("native_prekey_refusal")
                if len(refusal)!=1:
                    raise LiveSearchError("native_search_input_unconfirmed",True)
                reason=refusal[0]
                steps.append("native_"+reason)
                if reason=="value_pattern_already_exact":
                    return {"state":"query_already_exact","client_size":list(geo[2:]),"query_steps":steps}
                if reason!="value_pattern_native_edit_class_unverified":
                    blocked=("search_value_pattern_unavailable" if reason.startswith("value_pattern_") or
                             reason=="virtual_pane_rect_mismatch" else "search_native_focus_unverified")
                    raise LiveSearchError(blocked)

                # A proven pre-key refusal allows selection of one other
                # transport, never a second input attempt. Use Win32's own
                # clipboard/physical keys instead of the X11 xclip bridge.
                checked,current=owned_focus()
                transport="native_clipboard"
                limit=(_CLIPBOARD_OPEN_FIELD_TIMEOUT if focus_method=="native_caret" and not attempted
                       else _CLIPBOARD_ACTIVATED_FIELD_TIMEOUT)
                # Measure from request entry, including the desktop-lock wait.
                # A view that already had a proven caret can allow a slower
                # COM call. Activation/repaint never earns a longer budget.
                remaining=min(limit,_CLIPBOARD_GATEWAY_CUTOFF-(time.monotonic()-started))
                if remaining<_CLIPBOARD_MINIMUM_BUDGET:
                    steps.append("native_clipboard_budget_exhausted")
                    raise LiveSearchError("search_clipboard_budget_exhausted")
                phase_ms["native_clipboard_budget_ms"]=int(remaining*1000)
                try:
                    phase,reason=self._native_clipboard(shell,geo,checked,current,query,authorize,
                                                       timeout=remaining)
                except LiveSearchError as exc:
                    progress=getattr(exc,"clipboard_progress",None)
                    if progress is not None:
                        steps.append("native_clipboard_timeout_"+progress)
                    raise
                finally:
                    timing("native_clipboard")
                attempted=attempted or phase=="attempted"
                steps.append("native_clipboard_"+phase+"_"+reason)
                if phase!="attempted" or reason!="paste_sent":
                    raise LiveSearchError("native_search_clipboard_unconfirmed",attempted)
            else:
                transport="native"
                attempted=True
                steps.append("native_input_attempted")
                time.sleep(.32)
            steps.append("value_read_requested")
            # This is a separate guarded UIA observation after the helper
            # exited and its native clipboard lease was released.
            read_focused=owned_focus if transport=="native_clipboard" else focused
            try:
                after,field=read_focused()
            except DesktopError as exc:
                if isinstance(exc,LiveSearchError):
                    raise
                raise LiveSearchError("search_value_observation_failed",True) from exc
            steps.append("value_read")
            if transport=="native_clipboard":
                steps.append("native_clipboard_owned_edit_rechecked")
            timing("value_snapshot")
            method=(sources[0] if sources else "native_exact") if native_exact else "uia_value"

            def reject_mismatch(candidate):
                if candidate[10]&1536 and not candidate[10]&16384:
                    if candidate[10]&512 and not candidate[10]&1024:
                        steps.append("value_empty_after_dispatch")
                    raise LiveSearchError("search_value_mismatch")

            def read_native(frame,candidate):
                source=self.hybrid._native_read_search_value(
                    shell,{**frame,"_verified_visual_chat":True},candidate,query,authorize)
                timing("native_read")
                steps.append("native_read_"+source)
                if source=="mismatch":
                    raise LiveSearchError("search_value_mismatch")
                if source=="blocked":
                    raise LiveSearchError("search_value_observation_failed",True)
                return source

            post_write_repainted=False
            reject_mismatch(field)
            if not field[10]&16384 and not native_exact:
                if _matching_edit(first,nav._edit_crop(after,field),caret_before,_caret_crop(after,field)):
                    steps.append("input_pixels_unchanged")
                    time.sleep(.22)  # Permit one delayed paint, without regaining focus or typing.
                    after,field=read_focused()
                    timing("unchanged_resnapshot")
                    reject_mismatch(field)
                    if (not field[10]&16384 and _matching_edit(first,nav._edit_crop(after,field),
                                                              caret_before,_caret_crop(after,field))):
                        steps.append("input_pixels_still_unchanged")
                        # No paint doesn't mean no text. One independent native
                        # read may prove functionality without authorizing any
                        # result operation. Skip the expensive X11 read-copy.
                        if time.monotonic()-started<_OPTIONAL_COPY_CUTOFF:
                            observed=read_native(after,field)
                            if observed in {"uia_value","msaa_value","win32_value"}:
                                steps.append("provider_exact_but_pixels_unchanged")
                                raise LiveSearchError("search_rendered_value_unconfirmed",True)
                        else:
                            steps.append("native_read_budget_exhausted")
                        if (focused_only or transport!="native_clipboard" or focus_method!="native_caret" or
                                time.monotonic()-started>=_POST_WRITE_REPAINT_START_CUTOFF):
                            if transport=="native_clipboard" and focus_method=="native_caret":
                                steps.append("post_write_repaint_budget_exhausted")
                            raise LiveSearchError("search_input_not_rendered",True)

                        # One read-only resize cycle to test the repaint
                        # hypothesis. No search, selection, or paste is redone.
                        steps.append("post_write_repaint_requested")
                        try:
                            shell,geo,after,field=self._post_write_repaint(
                                shell,geo,edit,query,authorize,steps)
                        finally:
                            timing("post_write_repaint")
                        post_write_repainted=True
                        reject_mismatch(field)
                        if field[10]&16384:
                            method="uia_value"
                        elif time.monotonic()-started<_OPTIONAL_COPY_CUTOFF:
                            method=read_native(after,field)
                            if method=="unavailable":
                                raise LiveSearchError("search_value_unverified_after_repaint",True)
                        else:
                            steps.append("post_write_value_read_budget_exhausted")
                            raise LiveSearchError("search_value_unverified_after_repaint",True)
                if not field[10]&16384 and not post_write_repainted:
                    method=read_native(after,field)
                    if method=="unavailable":
                        # The public gateway uses a 30s upstream timeout.
                        # Do not start/continue an optional multi-snapshot
                        # readback near that deadline. Never re-enter text.
                        def copy_focus():
                            if time.monotonic()-started>=_OPTIONAL_COPY_CUTOFF:
                                steps.append("copy_read_budget_exhausted")
                                raise LiveSearchError("search_copy_read_budget_exhausted",True)
                            return owned_focus()
                        steps.append("copy_requested")
                        method=copy_guarded_search(self.desktop,copy_focus,query,
                                                   receipt=lambda code:steps.append("clipboard_"+code))
                        timing("copy_read")
                        steps.append("copy_"+method)
                        if method=="mismatch":
                            raise LiveSearchError("search_copy_mismatch")
                        if method=="blocked":
                            raise LiveSearchError("search_copy_selection_unconfirmed",True)
                        if method=="unavailable":
                            raise LiveSearchError("search_copy_unavailable",True)
                        after,field=read_focused()
                    reject_mismatch(field)
            pixels=nav._edit_crop(after,field)
            if _matching_edit(first,pixels,caret_before,_caret_crop(after,field)):
                steps.append("provider_exact_but_pixels_unchanged")
                raise LiveSearchError("search_rendered_value_unconfirmed",True)
            if post_write_repainted and time.monotonic()-started>=_POST_WRITE_FINAL_PROOF_CUTOFF:
                steps.append("post_write_final_proof_budget_exhausted")
                raise LiveSearchError("search_rendered_value_unconfirmed",True)
            time.sleep(.22)
            final,confirmed=read_focused()
            final_caret=_caret_crop(final,confirmed)
            final_pixels=nav._edit_crop(final,confirmed)
            if (native_exact is not None or post_write_repainted) and not _painted_edit(final_pixels,final_caret):
                raise LiveSearchError("search_rendered_value_unconfirmed")
            if (not _matching_edit(pixels,final_pixels,_caret_crop(after,field),final_caret) or
                    (confirmed[10]&1536 and not confirmed[10]&16384)):
                raise LiveSearchError("search_pixels_unconfirmed")
            key=secrets.token_urlsafe(24)
            book.result=QueryProof(key,query,tuple(confirmed[1:6]),final_pixels,
                                   final_caret,baseline,self.clock()+120)
            steps.append("render_verified")
            return {"state":"query_verified","evidence":method,"focus":focus_method,
                    "input_transport":transport,
                    "client_size":list(geo[2:]),"initial_client_size":initial_size,
                    "query_steps":steps,"query_ticket":key}
        except (ValueError,DesktopError,OSError) as exc:
            reason=exc.reason if isinstance(exc,LiveSearchError) else "search_input_unconfirmed"
            error=LiveSearchError(reason,attempted or getattr(exc,"attempted",False))
            error.focus=focus_method
            error.query_steps=steps
            raise error from exc
        finally:
            timing("total")
            print("KAKAO_LIVE_SEARCH_TIMING "+json.dumps(phase_ms,separators=(",",":")),flush=True)

    def _results(self,book,key,kind,authorize):
        proof=book.result
        if proof is None or not secrets.compare_digest(proof.key,key) or self.clock()>proof.expiry:
            raise LiveSearchError("search_ticket_invalid")
        # No activation, keyboard, pointer motion, or selection in this stage.
        def frame():
            data=self._snapshot(book.shell,book.geometry,authorize,proof.query)
            edits=_search_edits(data)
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

    def _number_active(self,shell,geometry,authorize,binding=None):
        active=ActiveMain(shell,authorize,self.desktop)
        if active.geometry!=geometry:
            raise DesktopError("window_changed")
        active.guard()
        if binding is not None:
            if (binding.get("scope")!="main" or binding.get("x11_window")!=shell.id or
                    binding.get("foreground") is not True or not binding.get("hwnd") or
                    not binding.get("win32_pid")):
                raise DesktopError("window_changed")
            active.identity=(binding["hwnd"],binding["win32_pid"])
        return active

    def _number_view(self,shell,geometry,authorize,*,binding=None,recover=False):
        active=self._number_active(shell,geometry,authorize,binding)
        return active.read(active.view) if recover else active.view()

    def _number_search_focus(self,shell,geometry,authorize,*,binding=None):
        self._number_active(shell,geometry,authorize,binding).focused_search()
        return True

    def _number_input(self,shell,geometry,authorize,text):
        active=self._number_active(shell,geometry,authorize)
        try:
            attempted=active.focused_query(self.hybrid,text)
            return {"state":"query_verified" if attempted else "query_already_exact"}
        except (NamedChatError,DesktopError,ValueError,OSError) as exc:
            raise LiveSearchError(getattr(exc,"code",str(exc)) if isinstance(exc,(NamedChatError,DesktopError))
                                  else "search_text_unverified",active.action_attempted) from None

    def _active_uia(self,book,authorize):
        active=ActiveMain(book.shell,authorize,self.desktop)
        if active.geometry!=book.geometry or book.native_identity is None:
            raise LiveSearchError("kakao_main_changed")
        active.identity=book.native_identity
        active.guard()
        return active

    def _tab_uia(self,session,authorize):
        shell=_main_shell(adaptive=True)
        active=ActiveMain(shell,authorize,self.desktop)
        try:
            attempts=active.ensure_tab("chats")
        except (DesktopError,NamedChatError,OSError,ValueError) as exc:
            raise LiveSearchError(getattr(exc,"code",str(exc)) if isinstance(exc,(DesktopError,NamedChatError)) else
                                  "chat_tab_readback_failed",active.action_attempted) from None
        token=self._tab_receipt(session,active.shell,active.geometry)
        self.tabs[token].native_identity=active.identity
        return {"state":"tab_verified" if attempts else "already_on_chats","after":"chats",
                **({"before":"friends"} if attempts else {}),"tab_ticket":token,
                "transport":"active_window_uia","attempt_count":attempts,
                "client_size":list(active.geometry[2:]),"readbacks":["chats"]}

    def _query_uia(self,book,query,request,authorize):
        self._claim_request(book,request)
        initial_geometry=book.geometry
        active=self._active_uia(book,authorize)
        try:
            if active.read(active.view)!="chats":
                raise LiveSearchError("chat_view_unconfirmed")
            frame=active.query(self.hybrid,query)
            rows=[r for r in frame["rows"] if r[5]==50004 and r[7] and
                  nav._layout(frame)[2]<=r[1] and 58<=r[2]<=nav._layout(frame)[4] and
                  12<=r[4]<=48 and r[3]>=min(frame["bounds"][2]/8,120)]
            if len(rows)!=1:
                raise LiveSearchError("search_edit_ambiguous")
            # A verified redraw may change the client size. Only publish this
            # view's newly measured shape, not coordinates from the old tab.
            book.shell,book.geometry=active.shell,active.geometry
            book.result=None
            # Exact preexisting query is not a new input test.
            if not active.query_input_attempted:
                return {"state":"query_already_exact","client_size":list(active.geometry[2:]),
                        "query_steps":["uia_value_exact"]}
            key=secrets.token_urlsafe(24)
            book.result=NativeQueryProof(key,query,tuple(rows[0][1:6]),self.clock()+120)
            return {"state":"query_verified","evidence":"active_window_uia_or_native_value",
                    "focus":"native_caret","input_transport":"guarded_native_search",
                    "client_size":list(active.geometry[2:]),"initial_client_size":list(initial_geometry[2:]),
                    "query_steps":["active_main","chats_uia_verified","exact_value_verified"],
                    "query_ticket":key}
        except (DesktopError,NamedChatError,OSError,ValueError) as exc:
            raise LiveSearchError(getattr(exc,"code",str(exc)) if isinstance(exc,(DesktopError,NamedChatError)) else
                                  "search_input_unconfirmed",active.action_attempted) from None

    def _named_results(self,active,query,*,proof=None):
        if proof is not None:
            frame=active.verify_query(self.hybrid,query,recover=False)
            if not any(r[5]==50004 and tuple(r[1:6])==proof.edit for r in frame["rows"]):
                raise LiveSearchError("search_query_changed")
        data=active.snapshot_names()
        if data["_native_view"]!="chats":
            raise LiveSearchError("chat_view_unconfirmed")
        named_rows=candidate_result_rows(data)
        rows=sorted(candidate_result_rows(frame) if proof is not None else named_rows,key=lambda r:(r[2],r[1]))
        states=result_name_states(rows,named_rows,data["names"],query)
        if states is None:
            raise LiveSearchError("results_unconfirmed")
        result=[states[tuple(row[1:6])] for row in rows]
        return tuple(tuple(row[1:6]) for row in rows),tuple(result)

    def _results_uia(self,book,key,kind,authorize,*,reference=None):
        proof=None if reference is not None else book.result
        if reference is None and (not isinstance(proof,NativeQueryProof) or not key or
                not secrets.compare_digest(proof.key,key) or self.clock()>proof.expiry):
            raise LiveSearchError("search_ticket_invalid")
        active=self._active_uia(book,authorize)
        query=reference if reference is not None else proof.query
        try:
            before=self._named_results(active,query,proof=proof)
            time.sleep(.24)
            # Name/geometry stability of only candidate rows; no whole-screen
            # screenshots, pixel hashes, OCR or result selection.
            second=self._named_results(active,query,proof=proof)
        except (DesktopError,NamedChatError,OSError,ValueError) as exc:
            raise LiveSearchError(getattr(exc,"code",str(exc)) if isinstance(exc,(DesktopError,NamedChatError)) else
                                  "results_unconfirmed") from None
        if before!=second:
            raise LiveSearchError("results_still_changing")
        _,states=second
        exact=[i for i,state in enumerate(states,1) if state=="exact"]
        fields={"visible_rows":len(states),"exact_rows":exact,"client_size":list(book.geometry[2:])}
        complete=bool(states) and "unknown" not in states
        if reference is not None:
            return {"state":"visible_result_title_scan","action_attempted":False,
                    "verified_titles":sum(s!="unknown" for s in states),
                    "visible_titles_complete":complete,**fields}
        if len(exact)>1:
            return {"state":"results_duplicate",**fields}
        if len(exact)==1 and complete:
            return {"state":"results_exact" if kind is None else "result_kind_unconfirmed",**fields}
        # Empty UIA rows are not a verified zero-result label. No OCR fallback.
        return {"state":"results_unconfirmed",**fields}

    def run_uia(self,stage,authorization,authorize,*,tab=None,query=None,request=None,result=None,kind=None):
        """Production LIVE-03 stages 3-1/2/3. Legacy diagnostics stay explicit."""
        authorize()
        if stage not in {"tab","query","results","title_scan"}:
            # Retained legacy fixtures are explicitly offline; never dispatch
            # a diagnostic key or click before an OCR policy refusal.
            raise LiveSearchError("uia_only_ocr_disabled")
        session=hashlib.sha256(authorization.encode()).digest()
        with desktop_transaction(timeout=5):
            for key,item in tuple(self.tabs.items()):
                if item.expiry<self.clock():
                    del self.tabs[key]
                elif item.result is not None and item.result.expiry<self.clock():
                    item.result=None
            if stage=="tab":
                return self._tab_uia(session,authorize)
            book=self.tabs.get(tab)
            if not book or not secrets.compare_digest(book.session,session):
                raise LiveSearchError("search_ticket_invalid")
            if stage=="query":
                return self._query_uia(book,query,request,authorize)
            if stage=="title_scan":
                return self._results_uia(book,None,None,authorize,reference=query)
            return self._results_uia(book,result,kind,authorize)

    def run(self,stage,authorization,authorize,*,tab=None,query=None,request=None,result=None,kind=None):
        started=time.monotonic()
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
                return self._tab(session,authorize,started=started)
            if stage in {"keyboard_friends","keyboard_chats"}:
                return self._keyboard_tab(session,stage.removeprefix("keyboard_"),request,authorize,started=started)
            book=self.tabs.get(tab)
            if not book or not secrets.compare_digest(book.session,session):
                raise LiveSearchError("search_ticket_invalid")
            if stage=="query":
                return self._query(book,query,request,authorize,started=started)
            if stage=="title_scan":
                return self._title_scan(book,query,authorize,started=started)
            if stage=="motion":
                return self._motion(book,request,authorize)
            if stage=="motion_x11":
                return self._x11_motion(book,request,authorize)
            if stage in {"ascii_x11","ascii_focus_x11","ascii_append_x11","ascii_focus_append_x11"}:
                return self._x11_ascii(book,request,authorize,started=started,
                                       refocus=stage in {"ascii_focus_x11","ascii_focus_append_x11"},
                                       allow_existing=stage in {"ascii_append_x11","ascii_focus_append_x11"})
            return self._results(book,result,kind,authorize)
