"""Automated public navigation: active native window, no OCR or image proofs."""
from __future__ import annotations

import time
from dataclasses import dataclass

from app.desktop import window_maximize
from app.desktop.desktop_control import DesktopCommandError, DesktopError, _run
from app.handler.auto_self_room import _geometry, _pointer_path, confirm_pointer, settle_pointer
from app.handler.closed_room_target import NativeSearch, shell_identity
from app.uia import tab_retry
from app.uia.accessibility_overlay import align_snapshot, parse
from app.uia.ownership_probe import ClipRecovery

_GOOD = {"uia_value", "msaa_value", "win32_value"}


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
        if kind==3 and role in {50008,50028} and rail<=x<width/2 and w>=width/3 and h>=24:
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


def _filtered_list_observation(frame,named,name,edit):
    """Join fresh same-root structural rows to read-only Names by geometry."""
    from app.handler.hybrid_room import candidate_result_rows
    from app.uia.search_row_names import result_name_states
    if frame["bounds"]!=named["bounds"] or named["_native_view"]!="chats":
        raise DesktopError("search_client_changed")
    if not any(r[1:6]==edit[1:6] for r in named["rows"] if r[5]==50004):
        raise DesktopError("search_field_changed")
    rows=sorted(candidate_result_rows(frame),key=lambda r:(r[2],r[1]))
    named_rows=candidate_result_rows(named)
    states=result_name_states(rows,named_rows,named["names"],name)
    if states is None:
        return None
    entries=tuple((tuple(r[1:6]),states[tuple(r[1:6])]) for r in rows)
    if search_text_for_room(name)==name and any(
            r[10]&65536 and states[tuple(r[1:6])]=="different" for r in rows):
        raise DesktopError("search_result_conflict")
    return entries


def _fresh_filtered_list(before,after):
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
    return (len(new)<len(old) or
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

    def snapshot(self, name=None):
        mode="inspect_target_panel" if name is not None else "inspect_panel"
        data=self._frame(mode,name if name is not None else "가")
        data["_native_shell"]=self.shell
        data["_native_geometry"]=self.geometry
        data["_native_identity"]=self.identity
        data["_verified_native_chat"]=data["_native_view"]=="chats"
        if "search_caret" in data:
            data["_native_search_caret"]=data.pop("search_caret")
        return data

    def snapshot_names(self):
        """Private row Names remain local; header and list are from the SAME capture."""
        data=self._frame("inspect_names_panel","가",names=True)
        if data.get("name_scope")!="signed_in_main":
            raise DesktopError("navigation_uia_unavailable")
        return data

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
        # Structural candidates can be read without point hit; actual
        # input still needs exact native caret and owned edit below.
        width,_,rail,_,search_top=nav._layout(data)
        structural=[r for r in data["rows"] if r[5]==50004 and r[7] and
                    rail<=r[1] and 58<=r[2]<=search_top and
                    12<=r[4]<=48 and r[3]>=min(width/8,120)]
        if len(structural)>1:
            raise DesktopError("search_field_ambiguous")
        return data, structural[0] if structural else None

    def search_edit(self,name=None):
        observation=self.read(lambda:self._search_observation(name))
        data,row=observation
        if row is None:
            # The confirmed Chats tab has no visible search Edit. One
            # application shortcut reveals it; never replay that shortcut.
            self.guard()
            self.action_attempted=True
            NativeSearch().shortcut(self.shell)
            time.sleep(.4)
            def read_edit():
                observed=self._search_observation(name)
                return observed if observed is not None and observed[1] is not None else None
            return self.read(read_edit)
        return data,row

    def _value(self,room,data,row,name):
        if row[10]&1536:
            return "uia_value" if row[10]&16384 else "mismatch"
        return room._native_read_search_value(self.shell,data,row,name,self.authorize)

    def _list_entries(self,data,row,name):
        try:
            named=self.snapshot_names()
        except DesktopError as exc:
            if str(exc)=="navigation_uia_unavailable":
                return None
            raise
        return _filtered_list_observation(data,named,name,row)

    def _baseline(self,data,row,name):
        from app.handler.hybrid_room import candidate_result_rows
        entries=self._list_entries(data,row,name)
        if entries is None:
            # Before dispatch only, an exact active root can provide list
            # structure even without Names. It can support a subsequent
            # count contraction, never an unchanged-count Name transition.
            keys=[tuple(r[1:6]) for r in candidate_result_rows(data)]
            if len(set(keys))==len(keys):
                entries=tuple((key,"unknown") for key in keys)
        return self.geometry,entries

    def verify_query(self,room,name,*,recover=True,list_proof=None,before=None):
        # New post-write receipt requires real list change at the same size;
        # a later operation rechecks that exact receipt, never just a key ACK.
        # Missing Value alone allows at most three observations; never retype.
        search_text=search_text_for_room(name)
        if self.identity is None:
            if (self.read(self.view) if recover else self.view())!="chats":
                raise DesktopError("chat_view_unverified")
        if list_proof is not None and (list_proof.shell!=self.shell or
                list_proof.identity!=self.identity or list_proof.geometry!=self.geometry or
                list_proof.name!=name or list_proof.search_text!=search_text):
            raise DesktopError("search_client_changed")
        missing=[True]
        def verify():
            missing[0]=True
            observed=self._search_observation(search_text)
            if observed is None or observed[1] is None:
                return None
            data,row=observed
            data=_without_literal_result_flags(data,name,search_text)
            existing=list_proof is not None and list_proof.existing
            result="unavailable" if existing else self._value(room,data,row,search_text)
            print("KAKAO_SEARCH_VERIFY",("existing_result" if existing else result) if result in _GOOD|{"mismatch","blocked","unavailable"} else "unknown",
                  "field_value","present" if row[10]&1024 else "empty" if row[10]&512 else "unavailable",flush=True)
            if result in _GOOD:
                return data
            if result != "unavailable":
                raise DesktopError("search_value_mismatch" if result=="mismatch" else "search_text_unverified")
            if before is not None or list_proof is not None:
                entries=self._list_entries(data,row,name)
                if entries is not None:
                    states=tuple(state for _,state in entries)
                    missing[0]="unknown" in states
                    if states.count("exact")>1:
                        raise DesktopError("room_ambiguous")
                if list_proof is not None:
                    if (tuple(row[1:6])!=list_proof.edit or entries!=list_proof.entries):
                        raise DesktopError("search_query_changed")
                    proof=list_proof
                elif self.geometry==before[0] and _fresh_filtered_list(before[1],entries):
                    proof=FilteredListProof(self.shell,self.identity,self.geometry,name,search_text,
                                            tuple(row[1:6]),entries)
                else:
                    return None
                print("KAKAO_SEARCH_VERIFY existing_result_revalidated" if proof.existing else
                      "KAKAO_SEARCH_VERIFY fresh_filtered_list",len(entries),flush=True)
                data["_query_list_proof"]=proof
                data["_open_result_names"]=dict(entries)
                return data
            return None
        if recover and list_proof is None:
            for attempt in range(3):
                self.guard()
                result=verify()
                self.guard()
                if result is not None:
                    return result
                if attempt==2:
                    break
                # A complete, currently unchanged list can be settling; wait
                # on the same geometry so a resize never manufactures freshness.
                if missing[0] and (before is None or attempt!=0):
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
            entries=self._list_entries(data,confirmed,name) if final=="unavailable" and before else None
            if not before or not _fresh_filtered_list(before[1],entries):
                raise DesktopError("search_text_unverified")
        return self.query_input_attempted

    def query(self,room,name,*,empty_only=False,allow_existing_result=False):
        from app.uia import accessibility_navigation as nav
        search_text=search_text_for_room(name)
        data,row=self.search_edit(search_text)
        data=_without_literal_result_flags(data,name,search_text)
        if allow_existing_result:
            # Actual Open may select a currently observed exact raw title
            # without manufacturing a new search operation. All visible
            # titles must be distinguishable; the final click rechecks
            # exactly this active window's rows. Never count it as new input.
            entries=self._list_entries(data,row,name)
            states=tuple(state for _,state in entries or ())
            if states.count("exact")>1:
                raise DesktopError("room_ambiguous")
            if (self.identity is not None and 0<len(states)<=12 and
                    states.count("exact")==1 and "unknown" not in states):
                data["_query_list_proof"]=FilteredListProof(
                    self.shell,self.identity,self.geometry,name,search_text,
                    tuple(row[1:6]),entries,existing=True)
                data["_open_result_names"]=dict(entries)
                print("KAKAO_SEARCH_VERIFY existing_result_selected",len(entries),flush=True)
                return data
        # Current exact value is enough. Do not focus, type, redraw or copy.
        initial=self._value(room,data,row,search_text)
        if initial in _GOOD:
            return data
        if initial=="blocked":
            raise DesktopError("search_text_unverified")
        if empty_only and not row[10]&512:
            raise DesktopError("search_empty_unverified")
        original_geometry=self.geometry
        signature=tuple(row[1:6])
        def focused():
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
            return None
        proof=focused()
        if proof is None:
            x,y,_,_=data["bounds"]
            l,t,w,h=row[1:5]
            encoded=",".join(map(str,(x+l,y+t,x+l+w,y+t+h)))
            self.guard()
            self.action_attempted=True
            _run("wine","/opt/kakao/kakao-accessibility.exe","focus_main_search","가",encoded,
                 timeout=8,expected_xid=self.shell.id)
            self.guard()
            proof=self.read(focused)
        data,caret=proof
        value=self._value(room,data,caret,search_text)
        if value in _GOOD:
            return data
        if value=="blocked":
            raise DesktopError("search_text_unverified")
        # Native helper independently binds exact editable focus, selects and
        # writes once. Never issue another input on an uncertain result.
        before=self._baseline(data,caret,name)
        self.action_attempted=True
        self.query_input_attempted=True
        receipt=self.write_search_once(room,data,caret,search_text)
        if receipt is None:
            self.query_input_attempted=False
            raise DesktopError("search_text_unverified")
        time.sleep(.5)
        return self.verify_query(room,name,before=before)
