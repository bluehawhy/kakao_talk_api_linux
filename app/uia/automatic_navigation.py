"""Automated public navigation: active native window, no OCR or image proofs."""
from __future__ import annotations

import time

from app.desktop import window_maximize
from app.desktop.desktop_control import DesktopError, _run
from app.handler.auto_self_room import _geometry, _pointer_path, confirm_pointer, settle_pointer
from app.handler.closed_room_target import NativeSearch, shell_identity
from app.uia import tab_retry
from app.uia.accessibility_overlay import align_snapshot, parse
from app.uia.ownership_probe import ClipRecovery

_PUBLIC = {"friends": 3, "chats": 1}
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
        raw=_run("wine","/opt/kakao/kakao-accessibility.exe",mode,argument,
                 timeout=8,expected_xid=self.shell.id)
        data=parse(raw,include_names=names,include_panel=True)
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
        width, height, rail, _, _ = nav._layout(data)
        rows=[r for r in data["rows"] if r[7] and r[5]==50019 and r[8]==_PUBLIC[target]
              and r[1]<rail and 0<=r[2]<150 and r[3]<=width/3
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
        prove()
        reason = settle_pointer(point, self.shell.id, move=_run, observe=idle)
        if reason == "owner":
            ClipRecovery().attempt(self.shell.id, point, self.guard)
        def dispatch():
            prove()
            if confirm_pointer(point, self.shell.id, observe=idle) is not None:
                raise DesktopError("navigation_pointer_unverified")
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
            state = self.read(self.view)
            if state == target:
                return attempts
            if state != tab_retry.OPPOSITE[target]:
                raise DesktopError("tab_native_state_unverified")
            def select():
                data = self.snapshot()
                if data["_native_view"] is None:
                    return None
                if data["_native_view"] != tab_retry.OPPOSITE[target]:
                    raise DesktopError("tab_native_state_changed")
                row = self.tab_row(target,data)
                return (data,row) if row is not None else None
            data,row = self.read(select)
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

    def verify_query(self,room,name,*,recover=True):
        # A verifier never opens Search, types, or dispatches anything except
        # at most two verified, reversible resizes for unavailable evidence.
        if self.identity is None:
            # An exact final-action recheck may not resize or retry.
            if (self.read(self.view) if recover else self.view())!="chats":
                raise DesktopError("chat_view_unverified")
        def verify():
            observed=self._search_observation(name)
            if observed is None or observed[1] is None:
                return None
            data,row=observed
            result=self._value(room,data,row,name)
            if result in _GOOD:
                return data
            if result != "unavailable":
                raise DesktopError("search_value_mismatch" if result=="mismatch" else "search_text_unverified")
            return None
        if recover:
            return self.read(verify)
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

    def focused_query(self,room,name):
        """One explicitly focused edit write; never activate/refocus/resize."""
        data,row=self.focused_search(name)
        initial=self._value(room,data,row,name)
        if initial in _GOOD:
            return False
        if initial=="blocked":
            raise DesktopError("search_text_unverified")
        expected=tuple(row[1:6])
        self.action_attempted=True
        self.query_input_attempted=True
        receipt=room._native_replace_search(self.shell,data,row,name,self.authorize)
        if receipt is None:
            self.action_attempted=False
            self.query_input_attempted=False
            raise DesktopError("search_text_unverified")
        time.sleep(.5)
        data,confirmed=self.focused_search(name)
        if tuple(confirmed[1:6])!=expected or self._value(room,data,confirmed,name) not in _GOOD:
            raise DesktopError("search_text_unverified")
        return True

    def query(self,room,name,*,empty_only=False):
        from app.uia import accessibility_navigation as nav
        data,row=self.search_edit(name)
        # Current exact value is enough. Do not focus, type, redraw or copy.
        initial=self._value(room,data,row,name)
        if initial in _GOOD:
            return data
        if initial=="blocked":
            raise DesktopError("search_text_unverified")
        if empty_only and not row[10]&512:
            raise DesktopError("search_empty_unverified")
        original_geometry=self.geometry
        signature=tuple(row[1:6])
        def focused():
            observed=self._search_observation(name)
            if observed is None or observed[1] is None:
                return None
            data,current=observed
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
        value=self._value(room,data,caret,name)
        if value in _GOOD:
            return data
        if value=="blocked":
            raise DesktopError("search_text_unverified")
        # Native helper independently binds exact editable focus, selects and
        # writes once. Never issue another input on an uncertain result.
        self.action_attempted=True
        self.query_input_attempted=True
        receipt=room._native_replace_search(self.shell,data,caret,name,self.authorize)
        if receipt is None:
            self.query_input_attempted=False
            raise DesktopError("search_text_unverified")
        time.sleep(.5)
        return self.verify_query(room,name)
