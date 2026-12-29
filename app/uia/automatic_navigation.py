"""Automated public navigation: active native window, no OCR or image proofs."""
from __future__ import annotations

import time
from dataclasses import dataclass, replace

from PIL import ImageChops, ImageDraw

from app.desktop import window_maximize, native_control
from app.desktop.desktop_control import DesktopCommandError, DesktopError, _run
from app.handler.auto_self_room import _geometry, _pointer_path, confirm_pointer, settle_pointer
from app.handler.closed_room_target import shell_identity
from app.uia import tab_retry
from app.uia.accessibility_overlay import align_snapshot, parse, _crop
from app.uia.ownership_probe import ClipRecovery

_GOOD = {"uia_value", "msaa_value", "win32_value"}
# Existing exact public interface labels only; no guessed toolbar position.
_SEARCH_BUTTON_NAMES = frozenset({
    "검색","검색하기","검색 버튼","채팅 검색","채팅방 검색","채팅방검색","채팅방 검색하기",
    "채팅 검색하기","채팅방 찾기","대화 검색","채팅방 참여자 검색","Search","Search chats","Find chat",
    "통합검색 Ctrl+F",
})
# Registered app recent list only: permit a bounded taller viewport while
# still proving *all* visible rows, including rows after the displayed five.
RECENT_CANDIDATE_LIMIT=16


def content_view(data, nodes):
    """A public content heading and the list immediately below it, never rail text.

    A List may be empty or contain other Lists. Its row count is not evidence
    for or against either view. Wine need not implement SelectionItemPattern.
    """
    _,_,width,height=data["bounds"]
    rail=min(width//7,68)
    by_id={r[0]:r for r in data["rows"]}
    headings=[]
    lists=[]
    for idx,kind in nodes:
        r=by_id[idx]
        _,x,y,w,h,role=r[:6]
        if kind in (1,2) and role in {50019,50020,50034,50035} and rail<=x<width*3/5 and 0<=y<70 and 8<=h<=48:
            headings.append((kind,x,y,w,h))
        if kind==3 and role in {50008,50028} and rail<=x<width/2 and w>=width/3 and h>=14:
            lists.append((x,y,w,h))
    if len(headings)>1:
        raise DesktopError("tab_native_state_conflict")
    if not headings:
        return None
    kind,x,y,w,h=headings[0]
    # The list pane spans the header's left edge and begins just beneath the
    # title or search/filter strip (covers narrow and maximized windows).
    if any(left<=x+16 and left+lw>x and y+h<=top<=min(height,y+h+120)
           for left,top,lw,_ in lists):
        return "friends" if kind==1 else "chats"
    return None


@dataclass(frozen=True)
class FilteredListProof:
    """Transient exact filtered-list receipt. No raw Names or previews retained."""
    shell: object
    identity: tuple
    geometry: tuple
    name: str
    search_text: str
    edit: tuple
    entries: tuple
    existing: bool=False
    # Explicit Open only: actual unavailable/empty scoped Name evidence.
    # Never use this as verified search or send proof.
    unread_candidates: tuple=()
    # Private explicit recent/favorite open receipt ONLY. Its selected row
    # geometry + complete raw Name must remain exact through final dispatch.
    # Unrelated rows may change, but all current candidates must be read and
    # classified. Never use for a search write or a message/send proof.
    recent_target: tuple | None = None
    recent_panel: bool = False
    # Private favorite-only receipt, issued after actual query and complete list proof.
    favorite_filtered: bool = False


@dataclass(frozen=True)
class EditPaint:
    """Transient, same-scope non-OCR pixel witness; never text or dispatch proof."""
    rect: tuple
    image: object
    caret: tuple | None


def compare_edit_paint(before,after):
    if not before or not after:
        return "capture_unavailable"
    if max(hi-lo for lo,hi in after.image.getextrema())<12:
        return "blank"
    if before.rect!=after.rect or before.image.size!=after.image.size:
        # Different crop/scale after resize cannot prove a glyph changed.
        return "geometry_changed"
    delta=ImageChops.difference(before.image,after.image)
    draw=ImageDraw.Draw(delta)
    for frame in (before,after):
        if frame.caret is not None:
            l,t,r,b=frame.caret
            draw.rectangle((l,t,r-1,b-1),fill=(0,0,0))
    changed=delta.getbbox()
    if changed is None or (changed[2]-changed[0]<=3 and changed[3]-changed[1]<=32):
        # Be conservative even if the provider missed the blinking caret.
        return "unchanged"
    return "pixels_changed"  # Not proof the painted text is correct.


def search_text_for_room(name):
    """Strip recognized pictograph clusters from the typed query only.

    Keep the original full title for every UIA result and HWND comparison.
    No fuzzy replacement or emoji omission is permitted when selecting.
    """
    from app.handler.room_title import emoji_review_query
    literal=emoji_review_query(name)
    return literal if literal and literal!=name else name


def _without_literal_result_flags(data,name,search_text):
    """Native exact flags for typed literal never certify a full emoji title."""
    if search_text==name:
        return data
    rows=[]
    for row in data["rows"]:
        if row[5] in {50007,50029} and row[10]&65536:
            row=list(row)
            row[10]&=~65536
        rows.append(row)
    return {**data,"rows":rows}


def _filtered_list_observation(named,name,*,unresolved_composites=None,unread_candidates=None):
    """Classify raw Names from one exact-root list capture, not two trees."""
    from app.handler.hybrid_room import candidate_result_rows
    from app.uia.search_row_names import result_name_states
    if named["_native_view"]!="chats":
        raise DesktopError("search_client_changed")
    rows=sorted(candidate_result_rows(named),key=lambda r:(r[2],r[1]))
    states=result_name_states(rows,rows,named["names"],name,title_labels=named.get("title_labels"),
                              unresolved_composites=unresolved_composites,unread_candidates=unread_candidates,
                              list_name_provider=named.get("list_name_provider"))
    if states is None:
        print("KAKAO_SEARCH_NAMES ambiguous_structure",len(rows),flush=True)
        return None
    entries=tuple((tuple(row[1:6]),states[tuple(row[1:6])]) for row in rows)
    counts=tuple(state for _,state in entries)
    print("KAKAO_SEARCH_NAMES rows",len(entries),"exact",counts.count("exact"),
          "different",counts.count("different"),"unknown",counts.count("unknown"),flush=True)
    return entries


def _recent_panel_receipt(data,name,receipt=None):
    # Local import avoids circular module initialization. Use the exact same
    # registered-app projection: same pane, positively empty search, complete
    # nonoverlapping row Names. No guessed or provider-unread candidates.
    from app.handler.app_rooms import project, exact_recent_target, composite_row_receipt
    entries=project(data)
    if receipt is not None:
        geometry,label=receipt
        entry=exact_recent_target(entries,name,label,geometry)
        if not composite_row_receipt(entry):
            raise DesktopError("search_query_changed")


def _only_exact_recent(states,geometry):
    return (states is not None and 0<len(states)<=RECENT_CANDIDATE_LIMIT and
            states.count((geometry,"exact"))==1 and
            len({key for key,state in states})==len(states) and
            all(state=="exact" if key==geometry else state=="different" for key,state in states))


def _fresh_filtered_list(before,after,*,same_size=True):
    """No geometry-only or missing-name transition can prove a write."""
    if before is None or after is None:
        return False
    old=tuple(state for _,state in before)
    new=tuple(state for _,state in after)
    if new.count("exact")>1:
        raise DesktopError("room_ambiguous")
    # Visible list reduction or a newly matched target, not row IDs, motion,
    # changed previews, or provider names becoming readable.
    if new.count("exact")!=1 or "unknown" in new:
        return False
    return ((same_size and len(new)<len(old)) or
            (bool(old) and "unknown" not in old and "exact" not in old)) and old!=new


class ActiveMain:
    """One active, unchanged main window; every native probe is bound to XID."""
    def __init__(self, shell, authorize, control):
        self.shell = shell
        self.authorize = authorize
        self.control = control
        self.geometry = _geometry(shell)
        self.identity = None
        self.resizes = 0
        self.action_attempted = False
        self.query_input_attempted = False
        self.search_shortcut_used = False
        self.search_focus_recovery_used = False

    def guard(self):
        self.authorize()
        if shell_identity(self.shell.id, focused=True) != self.shell or _geometry(self.shell) != self.geometry:
            raise DesktopError("navigation_window_changed")

    def _check_identity(self, identity):
        if identity is not None:
            if self.identity is not None and self.identity != identity:
                raise DesktopError("navigation_window_changed")
            self.identity = identity

    def _frame(self, mode, argument, *, names=False):
        """Read one tree rooted at the active Kakao HWND, without OCR."""
        self.guard()
        try:
            raw=_run("wine","/opt/kakao/kakao-accessibility.exe",mode,argument,
                     timeout=8,expected_xid=self.shell.id)
        except DesktopCommandError as exc:
            # Keep the public mode and exit status, never the argument or output.
            print("KAKAO_UIA_PANEL_FAILURE",mode,exc.kind,"exit",exc.returncode,flush=True)
            if exc.kind=="exit":
                refusal=None
                if mode in {"inspect_names_panel","inspect_names_for_title_panel","inspect_recent_panel"} and exc.returncode==92:
                    refusal="navigation_uia_unavailable"
                elif mode=="inspect_recent_panel":
                    refusal={93:"initial_recent_not_chats",94:"initial_recent_search_unverified",
                             95:"app_clear_chat_search",96:"app_room_list_changed"}.get(exc.returncode)
                if refusal is not None:
                    self.guard()
                    raise DesktopError(refusal) from exc
            raise DesktopError("navigation_native_probe_failed") from exc
        try:
            data=parse(raw,include_names=names,include_panel=True)
        except ValueError as exc:
            print("KAKAO_UIA_PANEL_FAILURE",mode,"invalid_schema",flush=True)
            raise DesktopError("navigation_native_frame_invalid") from exc
        panel=data.pop("panel")
        if panel["xid"]!=self.shell.id:
            raise DesktopError("navigation_window_changed")
        self._check_identity((panel["hwnd"],panel["pid"]))
        if names:
            binding=data.get("context_binding",{})
            if (binding.get("scope")!="main" or binding.get("foreground") is not True or
                (binding.get("x11_window"),binding.get("hwnd"),binding.get("win32_pid"))!=
                    (self.shell.id,*self.identity)):
                raise DesktopError("navigation_window_changed")
        # Classify in the native root's coordinate system, before align_snapshot
        # clips rows against X11 decorations. Never use these IDs for dispatch.
        view=content_view(data,panel["nodes"])
        if mode=="observe_main_panel":
            print("KAKAO_UIA_CONTENT_VIEW",view or "unavailable","width",data["bounds"][2],
                  "headers",sum(k in (1,2) for _,k in panel["nodes"]),
                  "lists",sum(k==3 for _,k in panel["nodes"]),flush=True)
        data=align_snapshot(data,self.geometry)
        self.guard()
        data["_public_rail"]={idx:("friends" if kind==4 else "chats")
                              for idx,kind in panel["nodes"] if kind in (4,5)}
        data["_native_view"]=view
        return data

    def view(self):
        return self._frame("observe_main_panel","가")["_native_view"]

    def repaint(self):
        # One real size change, using the same verified operation as the web
        # maximize/restore buttons. Do not restore immediately: Wine may only
        # expose the pane at the new size. Discard all old geometry.
        self.guard()
        def key(shell):
            return window_maximize.Window(shell.id,shell.pid,shell.process_start,shell.title)
        target=key(self.shell)
        if not window_maximize.alternate_verified_mode(self.authorize,target):
            raise DesktopError("render_resize_unconfirmed")
        fresh=shell_identity(self.shell.id,focused=True)
        if key(fresh)!=target:
            raise DesktopError("navigation_window_changed")
        bounds=_geometry(fresh)
        if bounds[2:]==self.geometry[2:]:
            raise DesktopError("render_resize_unconfirmed")
        self.shell,self.geometry=fresh,bounds
        self.guard()

    def read(self, observe):
        for attempt in range(3):
            self.guard()
            value = observe()
            self.guard()
            if value is not None:
                return value
            if attempt==2 or self.resizes>=2:
                break
            self.resizes+=1
            self.repaint()
        raise DesktopError("navigation_uia_unavailable")

    def _bind_frame(self,data):
        data["_native_shell"]=self.shell
        data["_native_geometry"]=self.geometry
        data["_native_identity"]=self.identity
        data["_verified_native_chat"]=data["_native_view"]=="chats"
        if "search_caret" in data:
            data["_native_search_caret"]=data.pop("search_caret")
        return data

    def snapshot(self, name=None):
        mode="inspect_target_panel" if name is not None else "inspect_panel"
        return self._bind_frame(self._frame(mode,name if name is not None else "가"))

    def snapshot_names(self,name=None):
        """Private row Names remain local; header and list are from the SAME capture."""
        mode="inspect_names_for_title_panel" if name is not None else "inspect_names_panel"
        data=self._frame(mode,name if name is not None else "가",names=True)
        if data.get("name_scope")!="signed_in_main":
            print("KAKAO_SEARCH_NAMES scope_unavailable",data.get("_native_view"),flush=True)
            raise DesktopError("navigation_uia_unavailable")
        return self._bind_frame(data)

    def snapshot_recent_names(self):
        """Read Names only from this proven, currently unfiltered Chats panel."""
        data=self._frame("inspect_recent_panel","가",names=True)
        if data.get("name_scope")!="signed_in_main":
            raise DesktopError("navigation_uia_unavailable")
        if data.get("_native_view")!="chats":
            raise DesktopError("initial_recent_not_chats")
        return self._bind_frame(data)

    def tab_row(self, target, data):
        from app.uia import accessibility_navigation as nav
        _, _, rail, _, _ = nav._layout(data)
        # The narrow public projection carries actual Name classes plus roles
        # and rectangles, not legacy "navigation candidate"/generic label bits.
        rows=[r for r in data["rows"] if r[5] in (50000,50019)
              and r[1]<rail and 0<=r[2]<150 and 10<=r[3]<=68 and 10<=r[4]<=72
              and data["_public_rail"].get(r[0])==target]
        if len(rows)>1:
            raise DesktopError("navigation_target_ambiguous")
        return rows[0] if rows else None

    def click_tab(self, target, data, row):
        from app.uia.accessibility_actions import Diagnostics
        x, y, _, _ = data["bounds"]
        left, top, width, height = row[1:5]
        rect = (x+left, y+top, x+left+width, y+top+height)
        point = (rect[0]+width//2, rect[1]+height//2)
        gx, gy, gw, gh = self.geometry
        if not (gx <= point[0] < gx+gw and gy <= point[1] < gy+gh):
            raise DesktopError("navigation_target_unverified")
        def idle():
            return _pointer_path(require_idle=True)
        def prove():
            self.guard()
            Diagnostics._native_tab_hit(tab_retry.KINDS[target], rect, row[5], self.guard,
                                        expected_xid=self.shell.id)
        # Win32's public-tab hit proof requires the pointer already AT its
        # center. Asking for that proof before mousemove rejects every normal
        # request starting elsewhere. This move never presses a mouse button.
        def move(*args, **kwargs):
            self.guard()
            idle()
            _run(*args,**kwargs)
        self.guard()
        reason = settle_pointer(point, self.shell.id, move=move, observe=idle)
        if reason == "owner":
            ClipRecovery().attempt(self.shell.id, point, self.guard)
        if confirm_pointer(point, self.shell.id, observe=idle) is not None:
            raise DesktopError("navigation_pointer_unverified")
        def dispatch():
            self.guard()
            if self.view() != tab_retry.OPPOSITE[target]:
                raise DesktopError("tab_native_state_changed")
            prove()
            if confirm_pointer(point, self.shell.id, observe=idle) is not None:
                raise DesktopError("navigation_pointer_unverified")
            tab_retry.record_dispatch()
            self.action_attempted=True
        self.control.click_positioned(guard=dispatch)

    def ensure_tab(self, target):
        attempts = 0
        while True:
            def select():
                # Verify the active pane and resolve the public rail target
                # from ONE cheap same-HWND snapshot, not an all-control scan
                # with edit values and pattern/hit queries for unrelated rows.
                data=self._frame("observe_main_panel","가")
                state=data["_native_view"]
                if state is None:
                    return None
                if state==target:
                    return data,None
                if state!=tab_retry.OPPOSITE[target]:
                    raise DesktopError("tab_native_state_changed")
                row=self.tab_row(target,data)
                return (data,row) if row is not None else None
            data,row=self.read(select)
            if row is None:
                return attempts
            self.click_tab(target,data,row)
            attempts += 1
            returned = time.monotonic()
            time.sleep(.5)
            observed = self.read(self.view)
            if observed == target:
                return attempts
            if not tab_retry.wait_for_retry(target,attempts,returned,observed,self.guard):
                raise DesktopError("tab_native_transition_unconfirmed")

    def refresh_query_tabs(self):
        """Repaint the *existing* filter via two verified public tab moves.

        A Wine list may still describe the previous filter even after the
        Unicode keys have reached the Edit. Switching away and back is the
        observed recovery; it grants no search-value or room-title proof.
        Never enter text again, focus an arbitrary Edit, or replay a click.
        """
        self.guard()
        if self.read(self.view)!="chats":
            raise DesktopError("chat_view_unverified")
        print("KAKAO_SEARCH_REFRESH start",flush=True)
        # This recovery is one round trip, not a retry of either individual
        # click. The existing tab method still verifies the exact target,
        # active HWND, Win32/X11 dispatch ownership and opposite readback.
        with tab_retry.operation_policy(retry=False):
            friends=self.ensure_tab("friends")
            if friends!=1:
                raise DesktopError("tab_native_transition_unconfirmed")
            print("KAKAO_SEARCH_REFRESH friends_verified",flush=True)
            chats=self.ensure_tab("chats")
            if chats!=1:
                raise DesktopError("tab_native_transition_unconfirmed")
        self.guard()
        print("KAKAO_SEARCH_REFRESH chats_verified",flush=True)
        time.sleep(.35)

    def _search_observation(self,name=None):
        from app.uia import accessibility_navigation as nav
        data=self.snapshot(name)
        if data["_native_view"] is None:
            return None
        if not data["_verified_native_chat"]:
            raise DesktopError("chat_view_unverified")
        choices=nav._search_edits(data)
        caret=nav._keyboard_search_edit(data)
        if len(choices)>1 or (choices and caret is not None and choices[0][1:6]!=caret[1:6]):
            raise DesktopError("search_field_ambiguous")
        return data,self._structural_search_edit(data)

    @staticmethod
    def _structural_search_edit(data,*,recent=False):
        from app.uia import accessibility_navigation as nav
        # Structural candidates can be read without a point hit. Native
        # keyboard dispatch independently proves caret, ownership and focus.
        width,_,rail,_,search_top=nav._layout(data)
        # Only a signed-in Chats panel may use the compact header. The
        # native reader checks its public label and brackets the row reads
        # with two independent Edit samples. Never target it for input.
        compact=recent and data.get("name_scope")=="signed_in_main" and data.get("_native_view")=="chats"
        minimum=25 if compact else 58
        structural=[r for r in data["rows"] if r[5]==50004 and r[7] and
                    rail<=r[1] and minimum<=r[2]<=search_top and
                    12<=r[4]<=48 and r[3]>=min(width/8,120)]
        if len(structural)>1:
            raise DesktopError("search_field_ambiguous")
        return structural[0] if structural else None

    def search_edit(self,name=None):
        observation=self.read(lambda:self._search_observation(name))
        data,row=observation
        if row is None:
            # The confirmed Chats tab has no visible search Edit. One
            # application shortcut reveals it; never replay it on this frame.
            self._request_search_focus()
            def read_edit():
                observed=self._search_observation(name)
                return observed if observed is not None and observed[1] is not None else None
            return self.read(read_edit)
        return data,row

    def _approve_search_button_point(self,proposal):
        """ACK only a current public UIA action and independent X11 point.

        Native has proposed its exact semantic button, not a guessed header
        coordinate. Fresh public-action metadata must match it before and
        after any pointer move. The caller's native helper performs the only
        mouse button event after this approval; moving is not clicking.
        """
        if not isinstance(proposal,native_control.SearchButtonPoint):
            raise DesktopError("search_focus_unverified")
        baseline=(self.shell,self.identity,self.geometry)
        def observe():
            self.guard()
            data=self.snapshot_names()
            if ((self.shell,self.identity,self.geometry)!=baseline or
                data.get("name_scope")!="signed_in_main" or data.get("_native_view")!="chats" or
                self._structural_search_edit(data,recent=True) is not None):
                raise DesktopError("search_focus_unverified")
            candidates=[a["id"] for a in data.get("actionable",[]) if a.get("kind")=="search_button"]
            if len(candidates)!=1:
                raise DesktopError("navigation_target_unverified")
            idx=candidates[0]
            rows=[r for r in data["rows"] if r[0]==idx]
            labels=[n for n in data.get("names",[]) if n.get("id")==idx]
            if (len(rows)!=1 or len(labels)!=1 or rows[0][5]!=50000 or
                labels[0].get("status")!="read" or labels[0].get("name") not in _SEARCH_BUTTON_NAMES or
                labels[0].get("source") not in {"uia_current_name","uia_name_property"}):
                raise DesktopError("navigation_target_unverified")
            x,y,w,h=rows[0][1:5]
            ox,oy=data["bounds"][:2]
            if (ox+x,oy+y,ox+x+w,oy+y+h)!=proposal.rect:
                raise DesktopError("navigation_target_unverified")
            gx,gy,gw,gh=self.geometry
            px,py=proposal.point
            if not (gx<=px<gx+gw and gy<=py<gy+gh):
                raise DesktopError("navigation_target_unverified")
            return (tuple(rows[0][1:6]),labels[0]["name"],labels[0]["source"])
        proof=observe()
        def idle():
            self.guard()
            return _pointer_path(require_idle=True)
        def move(*args,**kwargs):
            self.guard()
            idle()
            _run(*args,**kwargs)
        if settle_pointer(proposal.point,self.shell.id,move=move,observe=idle) is not None:
            raise DesktopError("navigation_pointer_unverified")
        if observe()!=proof or confirm_pointer(proposal.point,self.shell.id,observe=idle) is not None:
            raise DesktopError("navigation_pointer_unverified")
        self.guard()

    def _request_search_focus(self,*,recovery=False):
        """Use the public Search shortcut, not stale native cursor geometry.

        Qt/Wine may retain the prior caret's rectangle after a tab transition.
        A new Ctrl+F request in the verified Chats panel is safer than a
        mouse click into that stale rectangle. One initial request; one
        additional request is allowed after a verified size change only when
        the new Chats tree contains the unique Edit but no confirmed caret.
        The caller must still positively observe the exact owned Edit/caret.
        """
        self.guard()
        if (self.query_input_attempted or
                (self.search_shortcut_used and not recovery) or
                (recovery and (not self.search_shortcut_used or self.search_focus_recovery_used)) or
                self.view()!="chats"):
            raise DesktopError("search_focus_unverified")
        if recovery:
            self.search_focus_recovery_used=True
        self.search_shortcut_used=True
        self.action_attempted=True
        def observation():
            self.guard()
            frame=self.snapshot_names()
            if frame["_native_view"]!="chats":
                raise DesktopError("search_focus_unverified")
            row=self._structural_search_edit(frame,recent=True)
            if row is None:
                if recovery:
                    raise DesktopError("search_focus_unverified")
                return None
            _,x,y,w,h=row[:5]
            left,top=frame["bounds"][:2]
            return (left+x,top+y,left+x+w,top+y+h)
        expected=observation()
        def approve(proposal=None):
            if observation()!=expected:
                raise DesktopError("search_focus_unverified")
            if proposal is not None:
                if expected is not None or recovery:
                    raise DesktopError("search_focus_unverified")
                self._approve_search_button_point(proposal)
            self.guard()
        print("KAKAO_SEARCH_FOCUS shortcut_requested",flush=True)
        try:
            receipt=native_control.main_search_shortcut(self.shell.id,expected,approve)
        except DesktopError as exc:
            # Python rejected the fresh session/window/panel approval. No
            # native ACK can have been sent through this path; emit only a
            # fixed reason, not native stdout, labels or coordinates.
            fixed={"navigation_target_unverified","navigation_pointer_unverified",
                   "search_focus_unverified","navigation_window_changed","navigation_uia_unavailable",
                   "pointer_button_held"}
            reason=str(exc) if str(exc) in fixed else "approval_unverified"
            print("KAKAO_SEARCH_FOCUS shortcut_approval_blocked",reason,flush=True)
            raise
        print("KAKAO_SEARCH_FOCUS native_receipt",receipt.outcome,
              "ack",int(receipt.attempted),"reason",receipt.reason or "none",flush=True)
        self.guard()
        if (not receipt.attempted or (receipt.outcome!="shortcut_sent" and
                not (expected is None and not recovery and receipt.outcome in {"search_button_invoked","search_button_clicked"}))):
            raise DesktopError("search_focus_unverified")
        # This is only an action receipt. The caller must still observe the
        # actual revealed Edit independently; never re-issue the gesture.
        time.sleep(.4)

    def _read_focused_search(self,observe,*,recover=None):
        """At most three fresh focus reads, no text or unverified pointer action.

        A recovery callback is available only before the read-only baseline.
        The final prekey read is read-only: it never invalidates that baseline.
        """
        for attempt in range(3):
            self.guard()
            result=observe()
            self.guard()
            if result is not None:
                print("KAKAO_SEARCH_FOCUS edit_caret_verified",attempt+1,flush=True)
                return result
            if attempt<2:
                if recover is not None:
                    recover(attempt)
                time.sleep(.25)
        print("KAKAO_SEARCH_FOCUS edit_caret_unconfirmed",flush=True)
        raise DesktopError("search_focus_unverified")

    def _value(self,room,data,row,name):
        if row[10]&1536:
            return "uia_value" if row[10]&16384 else "mismatch"
        return room._native_read_search_value(self.shell,data,row,name,self.authorize)

    def _edit_paint(self,data,row):
        self.guard()
        if (data.get("_native_geometry")!=self.geometry or data.get("_native_identity")!=self.identity or
                data.get("_native_shell")!=self.shell or data.get("_native_view")!="chats" or
                row is None or row not in data.get("rows",()) or row[5]!=50004):
            return None
        ox,oy,_,_=data["bounds"]
        x,y,w,h=row[1:5]
        rect=(ox+x,oy+y,w,h)
        gx,gy,gw,gh=self.geometry
        if not (gx<=rect[0]<rect[0]+w<=gx+gw and gy<=rect[1]<rect[1]+h<=gy+gh):
            return None
        caret=None
        c=data.get("_native_search_caret")
        if c and c[0]==row[0]:
            _,cx,cy,cw,ch=c
            if 1<=cw<=3 and 6<=ch<=32 and x<=cx<cx+cw<=x+w and y<=cy<cy+ch<=y+h:
                caret=(cx-x,cy-y,cx-x+cw,cy-y+ch)
        try:
            image=_crop(self.control.screenshot_png(timeout=3),rect)
        except (DesktopError,OSError,ValueError):
            self.guard()
            return None
        self.guard()
        return EditPaint(rect,image,caret)

    def _paint_evidence(self,before,data):
        if before is False:
            return "capture_unavailable"
        row=self._structural_search_edit(data)
        return compare_edit_paint(before,self._edit_paint(data,row))

    def _named_search(self,name,*,title_labels=True,recent=False,recent_target=None,recent_panel=False,favorite_filtered=False):
        """Read exact ListItem Names and the Edit geometry in one capture."""
        try:
            data=self.snapshot_names(name) if title_labels else self.snapshot_names()
        except DesktopError as exc:
            if str(exc)=="navigation_uia_unavailable":
                return None
            raise
        if data["_native_view"] is None:
            print("KAKAO_SEARCH_NAMES chat_view_unavailable",flush=True)
            return None
        if data["_native_view"]!="chats":
            raise DesktopError("chat_view_unverified")
        if favorite_filtered and (recent or recent_panel or recent_target is not None or not title_labels):
            raise DesktopError("search_query_changed")
        row=self._structural_search_edit(data,recent=recent or favorite_filtered)
        if favorite_filtered:
            if (data.get("name_scope")!="signed_in_main" or row is None or row[10]&1536!=1024):
                raise DesktopError("search_query_changed")
            data={**data,"_favorite_search_edit":tuple(row[1:6])}
        if recent and (row is None or row[10]&1536!=512):
            raise DesktopError("search_query_changed")
        if row is None:
            print("KAKAO_SEARCH_NAMES edit_structure_missing",flush=True)
            return None
        if recent_panel or recent_target is not None:
            if not recent or not title_labels:
                raise DesktopError("search_query_changed")
            _recent_panel_receipt(data,name,recent_target)
        data=_without_literal_result_flags(data,name,search_text_for_room(name))
        unread=set()
        entries=_filtered_list_observation(data,name,unread_candidates=unread)
        # Never forward private Names, previews or developer action receipts.
        data={k:v for k,v in data.items() if k not in {"names","actionable","action_notes","list_names_read_only","title_labels","list_name_provider"}}
        if unread:
            data["_provider_unread_candidates"]=tuple(sorted(unread))
        return data,row,entries

    def existing_result(self,name,observed=None,*,open_only=False,recent_target=None,recent_panel=False):
        """One current exact result, independent of actual filter Value."""
        recent_panel=recent_panel or recent_target is not None
        if recent_panel and (observed is None or open_only):
            raise DesktopError("search_query_changed")
        if observed is None:
            observed=self._named_search(name)
        if observed is None:
            return None
        data,row,entries=observed
        if recent_panel:
            _recent_panel_receipt(data,name,recent_target)
            if row is None or row[10]&1536!=512 or (recent_target is not None and
                    not _only_exact_recent(entries,recent_target[0])):
                raise DesktopError("search_query_changed")
        states=tuple(state for _,state in entries or ())
        if states.count("exact")>1:
            raise DesktopError("room_ambiguous")
        limit=RECENT_CANDIDATE_LIMIT if recent_panel else 12
        if self.identity is None or not 0<len(states)<=limit or states.count("exact")!=1:
            return None
        unknown=tuple(sorted(key for key,state in entries if state=="unknown"))
        unread=()
        if unknown:
            # One exact positive row plus only genuinely absent Names is
            # selectable for explicit Open. It is NOT a verified query or
            # send receipt. No unread or conflicting row itself is chosen.
            unread=data.get("_provider_unread_candidates",())
            if not open_only or unknown!=tuple(entry[0] for entry in unread):
                return None
            print("KAKAO_SEARCH_VERIFY open_only_exact_candidate",len(entries),
                  "provider_unread",len(unknown),flush=True)
        data["_query_list_proof"]=FilteredListProof(
            self.shell,self.identity,self.geometry,name,search_text_for_room(name),
            tuple(row[1:6]),entries,existing=True,unread_candidates=unread,recent_target=recent_target,recent_panel=recent_panel)
        data["_open_result_names"]=dict(entries)
        print("KAKAO_SEARCH_VERIFY existing_result_selected",len(entries),flush=True)
        return data

    def _baseline(self,data,row,name):
        from app.handler.hybrid_room import candidate_result_rows
        # A pre-key baseline needs list structure and known raw Name states,
        # not an expensive distinct-title scan of every unrelated old row.
        named=self._named_search(name,title_labels=False)
        entries=named[2] if named is not None else None
        if entries is None:
            # Read-only Name capability may be missing. An exact active root
            # structural count can prove only a subsequent same-size contraction.
            keys=[tuple(r[1:6]) for r in candidate_result_rows(data)]
            if len(set(keys))==len(keys):
                entries=tuple((key,"unknown") for key in keys)
        print("KAKAO_SEARCH_NAMES baseline",len(entries) if entries is not None else -1,
              "unknown",sum(state=="unknown" for _,state in entries or ()),flush=True)
        return self.geometry,entries

    def verify_query(self,room,name,*,recover=True,list_proof=None,before=None,allow_existing_result=False,open_only=False,render_before=None):
        """Verify one query, without repeating input or joining different list trees."""
        search_text=search_text_for_room(name)
        if list_proof is not None:
            # Final matching-window proof is bound to exact geometry and title.
            self._check_identity(list_proof.identity)
            if (list_proof.shell!=self.shell or list_proof.geometry!=self.geometry or
                    list_proof.name!=name or list_proof.search_text!=search_text):
                raise DesktopError("search_client_changed")
        missing=[True]
        reason=["scope_unavailable"]
        def verify(*,defer_stale=False):
            missing[0]=True
            reason[0]="scope_unavailable"
            # For a fresh-list or existing-list proof use ONE Name capture.
            # Exact Value-only legacy receipts still have a narrow Edit probe.
            if before is not None or list_proof is not None:
                target=list_proof.recent_target if list_proof is not None else None
                if list_proof is not None and list_proof.favorite_filtered:
                    if (not list_proof.existing or list_proof.recent_panel or target is not None or
                            list_proof.unread_candidates):
                        raise DesktopError("search_query_changed")
                    observed=self._named_search(name,favorite_filtered=True)
                elif list_proof is not None and list_proof.recent_panel:
                    if (not list_proof.existing or list_proof.unread_candidates or
                            (target is not None and not _only_exact_recent(list_proof.entries,target[0]))):
                        raise DesktopError("search_query_changed")
                    observed=self._named_search(name,recent=True,recent_target=target,recent_panel=True)
                else:
                    if target is not None:
                        raise DesktopError("search_query_changed")
                    # Keep the legacy compact empty-query observation for
                    # non-favorite receipts. Only favorite_filtered uses a
                    # compact NONEMPTY query and its extra selection guard.
                    compact=list_proof is not None and list_proof.existing and list_proof.edit[1]<58
                    observed=self._named_search(name,recent=True) if compact else self._named_search(name)
                if observed is None:
                    return None
                data,row,entries=observed
            else:
                observed=self._search_observation(search_text)
                if observed is None or observed[1] is None:
                    return None
                data,row=observed
                data=_without_literal_result_flags(data,name,search_text)
                entries=None
            existing=list_proof is not None and list_proof.existing
            result="unavailable" if existing else self._value(room,data,row,search_text)
            print("KAKAO_SEARCH_VERIFY",("existing_result" if existing else result)
                  if result in _GOOD|{"mismatch","blocked","unavailable"} else "unknown",
                  "field_value","present" if row[10]&1024 else "empty" if row[10]&512 else "unavailable",flush=True)
            if result not in _GOOD|{"unavailable"}:
                # Actual Open may independently select an exact current raw
                # result even when the requested search Value was not proved.
                # No caller gets this exception to the write-verification rule
                # except explicit open_uia, and no new input success is claimed.
                if allow_existing_result and result=="mismatch":
                    selected=self.existing_result(name,(data,row,entries),**({"open_only":True} if open_only else {}))
                    if selected is not None:
                        return selected
                if result=="mismatch" and defer_stale:
                    # The first post-key snapshot can expose the old value.
                    # A single public tab refresh may update it, but do not
                    # claim success or type again. Other security refusals
                    # (blocked/invalid/foreign) are not a recoverable stale UI.
                    missing[0]=False
                    reason[0]="value_mismatch"
                    return None
                raise DesktopError("search_value_mismatch" if result=="mismatch" else "search_text_unverified")
            if list_proof is not None:
                if list_proof.recent_target is not None:
                    # The full current live row set was independently projected
                    # above, but only the pinned selected row is compared
                    # across captures. No movement after pointer selection.
                    if (tuple(row[1:6])!=list_proof.edit or row[10]&1536!=512 or
                            not _only_exact_recent(entries,list_proof.recent_target[0])):
                        raise DesktopError("search_query_changed")
                    proof=replace(list_proof,entries=entries)
                else:
                    if (tuple(row[1:6])!=list_proof.edit or entries!=list_proof.entries or
                            (list_proof.unread_candidates and
                             data.get("_provider_unread_candidates")!=list_proof.unread_candidates)):
                        raise DesktopError("search_query_changed")
                    proof=list_proof
            elif before is not None and entries is not None:
                states=tuple(state for _,state in entries)
                missing[0]=not states or "unknown" in states
                reason[0]="name_unavailable" if missing[0] else "no_new_exact_filter"
                if states.count("exact")>1:
                    raise DesktopError("room_ambiguous")
                # Independent exact Edit Value remains sufficient for query
                # proof, but only a unique full raw Name enables room selection.
                # A count contraction cannot be explained by a viewport
                # which is unchanged or actually grows. On a smaller viewport
                # require known semantic different→exact, never geometry alone.
                nonshrinking=(self.geometry[2]>=before[0][2] and self.geometry[3]>=before[0][3])
                fresh=_fresh_filtered_list(before[1],entries,same_size=nonshrinking)
                if not fresh:
                    if allow_existing_result:
                        selected=self.existing_result(name,(data,row,entries),**({"open_only":True} if open_only else {}))
                        if selected is not None:
                            return selected
                    if result in _GOOD and not allow_existing_result and not defer_stale:
                        return data
                    print("KAKAO_SEARCH_NAMES no_new_exact_filter",len(entries),flush=True)
                    return None
                proof=FilteredListProof(self.shell,self.identity,self.geometry,name,search_text,
                                        tuple(row[1:6]),entries)
            else:
                if result in _GOOD and not (before is not None and (allow_existing_result or defer_stale)):
                    return data
                return None
            print("KAKAO_SEARCH_VERIFY existing_result_revalidated" if proof.existing else
                  "KAKAO_SEARCH_VERIFY fresh_filtered_list",len(entries),flush=True)
            data["_query_list_proof"]=proof
            data["_open_result_names"]=dict(entries)
            return data
        if recover and list_proof is None:
            for attempt in range(3):
                self.guard()
                # A write has a single baseline. Post-write evidence is read
                # at most three times, with one verified Friend→Chats cycle
                # ahead of the old resize fallback. A standalone read-only
                # verification (no baseline) must never navigate the UI.
                result=verify(defer_stale=before is not None and attempt==0)
                self.guard()
                if result is not None:
                    if render_before is not None:
                        # A correct semantic list/Value can coexist with the
                        # previous search Edit painting. Check its same-position
                        # pixels within the ORIGINAL three-observation budget.
                        paint=self._paint_evidence(render_before,result)
                        result["_search_render_state"]=paint
                        print("KAKAO_SEARCH_PAINT",attempt+1,paint,flush=True)
                        if paint in {"unchanged","blank"} and attempt<2 and (attempt==0 or self.resizes<2):
                            # The next loop iteration must freshly prove the
                            # query/list after tab refresh or resize. Never
                            # return this old snapshot or type another query.
                            missing[0]=True
                            reason[0]="paint_"+paint
                        else:
                            return result
                    else:
                        if before is not None:
                            print("KAKAO_SEARCH_REFRESH verified_read",attempt+1,flush=True)
                        return result
                if before is not None:
                    print("KAKAO_SEARCH_REFRESH read_unconfirmed",attempt+1,reason[0],flush=True)
                if attempt==2:
                    break
                if before is not None and attempt==0:
                    self.refresh_query_tabs()
                elif missing[0] and (before is None or attempt!=0):
                    if self.resizes>=2:
                        break
                    self.resizes+=1
                    self.repaint()
                else:
                    time.sleep(.35)
            raise DesktopError("navigation_uia_unavailable")
        result=verify()
        if result is None:
            raise DesktopError("navigation_uia_unavailable")
        return result

    def focused_search(self,name=None):
        """Read only the already focused unique owned search Edit."""
        from app.uia import accessibility_navigation as nav
        if self.view()!="chats":
            raise DesktopError("search_focus_unverified")
        observed=self._search_observation(name)
        if observed is None or observed[1] is None:
            raise DesktopError("search_focus_unverified")
        data,row=observed
        owned=nav._search_edits(data)
        caret=nav._keyboard_search_edit(data)
        if len(owned)!=1 or caret is None or row[1:6]!=owned[0][1:6] or row[1:6]!=caret[1:6]:
            raise DesktopError("search_focus_unverified")
        return data,caret

    def write_search_once(self,room,data,row,name):
        """One exact guarded Unicode key sequence; no clipboard or fallback."""
        return room._native_direct_search(self.shell,data,row,name,self.authorize)

    def focused_query(self,room,name):
        """One explicitly focused edit write; never activate/refocus/resize."""
        data,row=self.focused_search(name)
        initial=self._value(room,data,row,name)
        if initial in _GOOD:
            return False
        if initial=="blocked":
            raise DesktopError("search_text_unverified")
        expected=tuple(row[1:6])
        before=self._baseline(data,row,name)
        # Name inspection is independent of keyboard focus. Do not use a
        # caret receipt sampled before that potentially slow provider read.
        data,row=self.focused_search(name)
        if tuple(row[1:6])!=expected:
            raise DesktopError("search_field_changed")
        self.action_attempted=True
        self.query_input_attempted=True
        receipt=self.write_search_once(room,data,row,name)
        if receipt is None:
            self.action_attempted=False
            self.query_input_attempted=False
            raise DesktopError("search_text_unverified")
        time.sleep(.5)
        data,confirmed=self.focused_search(name)
        if tuple(confirmed[1:6])!=expected:
            raise DesktopError("search_field_changed")
        final=self._value(room,data,confirmed,name)
        if final not in _GOOD:
            named=self._named_search(name) if final=="unavailable" and before else None
            entries=named[2] if named is not None else None
            if not before or not _fresh_filtered_list(before[1],entries):
                raise DesktopError("search_text_unverified")
        return self.query_input_attempted

    def query(self,room,name,*,empty_only=False,allow_existing_result=False,open_only=False,observe_render=False):
        from app.uia import accessibility_navigation as nav
        search_text=search_text_for_room(name)
        data,row=self.search_edit(search_text)
        data=_without_literal_result_flags(data,name,search_text)
        if allow_existing_result:
            # Actual Open may select a currently observed exact raw title
            # without manufacturing a new search operation. The final click
            # rechecks the same active window's rows. Only standalone Open
            # may tolerate readable unresolved composites; this is not input proof.
            selected=self.existing_result(name,**({"open_only":True} if open_only else {}))
            if selected is not None:
                return selected
        # Current exact value is enough. Do not focus, type, redraw or copy.
        initial=self._value(room,data,row,search_text)
        if initial in _GOOD:
            if observe_render:
                data["_search_render_state"]="existing_value_unobserved"
            return data
        if initial=="blocked":
            raise DesktopError("search_text_unverified")
        if empty_only and not row[10]&512:
            raise DesktopError("search_empty_unverified")
        original_geometry=self.geometry
        signature=tuple(row[1:6])
        focus_candidate=[False]
        resized=[False]
        def focused():
            focus_candidate[0]=False
            observed=self._search_observation(search_text)
            if observed is None or observed[1] is None:
                return None
            data,current=observed
            data=_without_literal_result_flags(data,name,search_text)
            choices=nav._search_edits(data)
            caret=nav._keyboard_search_edit(data)
            if self.geometry==original_geometry and tuple(current[1:6])!=signature:
                raise DesktopError("search_field_changed")
            if (len(choices)==1 and caret is not None and
                    tuple(caret[1:6])==tuple(current[1:6])==tuple(choices[0][1:6])):
                return data,caret
            # Re-request is permitted only for a freshly observed unique
            # search Edit in the verified Chats panel, not a conflicting caret.
            focus_candidate[0]=caret is None
            return None
        def recover_focus(attempt):
            if self.query_input_attempted:
                return
            if attempt==0 and self.resizes<2:
                print("KAKAO_SEARCH_FOCUS resize_before_keys",flush=True)
                self.resizes+=1
                self.repaint()
                resized[0]=True
            elif attempt==1 and resized[0] and focus_candidate[0]:
                print("KAKAO_SEARCH_FOCUS refocus_after_resize",flush=True)
                self._request_search_focus(recovery=True)
        # Reassert search focus even if the provider reports an old caret.
        # The public Ctrl+F opens or focuses search; never click coordinates
        # from a stale pre-refresh capture. If search_edit used it to reveal
        # the field, that was the one request already.
        if not self.search_shortcut_used:
            self._request_search_focus()
        data,caret=self._read_focused_search(focused,recover=recover_focus)
        value=self._value(room,data,caret,search_text)
        if value in _GOOD:
            if observe_render:
                data["_search_render_state"]="existing_value_unobserved"
            return data
        if value=="blocked":
            raise DesktopError("search_text_unverified")
        # Native helper independently binds exact editable focus, selects and
        # writes once. Never issue another input on an uncertain result.
        before=self._baseline(data,caret,name)
        # Refresh the exact caret and owned Edit after the Name snapshot;
        # an independently lost focus is terminal, not a second shortcut.
        try:
            proof=self._read_focused_search(focused)
        except DesktopError as exc:
            if str(exc)=="search_focus_unverified":
                print("KAKAO_SEARCH_FOCUS prekey_lost",flush=True)
            raise
        if tuple(proof[1][1:6])!=tuple(caret[1:6]):
            print("KAKAO_SEARCH_FOCUS prekey_changed",flush=True)
            raise DesktopError("search_focus_unverified")
        data,caret=proof
        # Preserve a same-Edit screenshot before the only direct key action.
        # False is a requested but unavailable capture; None = not requested.
        render_before=(self._edit_paint(data,caret) or False) if observe_render else None
        self.action_attempted=True
        self.query_input_attempted=True
        receipt=self.write_search_once(room,data,caret,search_text)
        if receipt is None:
            self.query_input_attempted=False
            raise DesktopError("search_text_unverified")
        time.sleep(.5)
        return self.verify_query(room,name,before=before,
                                 **({"allow_existing_result":True} if allow_existing_result else {}),
                                 **({"open_only":True} if open_only else {}),
                                 **({"render_before":render_before} if observe_render else {}))
