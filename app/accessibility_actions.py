"""One-use, current-window diagnostics. No client-supplied coordinates or Send."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from dataclasses import dataclass
from threading import Lock

from app import accessibility_overlay as overlay, keyboard_focus, tab_keyboard
from app.auto_self_room import _geometry, _pointer_path, confirm_pointer, settle_pointer
from app.closed_room_target import shell_identity
from app.desktop_control import DesktopControl, DesktopError, _run, desktop_transaction
from app.hybrid_room import _image
from app.live_search_check import LiveSearchError
from app.named_chat import NamedChatError
from app.ownership_probe import ClipRecovery

_TAB={"friends_tab":"friends","chats_tab":"chats"}
_NATIVE={"search_button":3,"search_edit":4,"list_item":5}
_SUPPORTED_ROLES=frozenset({50000,50004,50007,50019,50029})
_NAME_BLOCKS={
    "empty":"element_name_empty",
    "unavailable":"element_name_unavailable",
    "owner_unverified":"element_owner_unverified",
    "blocked_scope":"element_scope_unverified",
    "blocked_policy":"element_name_unavailable_in_diagnostics",
}


def number_notes(data):
    """Status only: no new target, raw Name, native handle, or value."""
    ready={a["id"] for a in data.get("actionable",[])}
    names={item["id"]:item["status"] for item in data["names"]}
    return [[row[0],("candidate" if row[0] in ready else
            "element_role_not_supported" if row[5] not in _SUPPORTED_ROLES else
            _NAME_BLOCKS.get(names.get(row[0]),"element_action_unverified"))] for row in data["rows"]]



@dataclass(frozen=True)
class ReadProof:
    session: bytes
    expires: float
    shell: object
    geometry: tuple
    bounds: tuple
    rows: dict
    inspected: dict


def _fingerprint(data, idx, kind):
    row=next(r for r in data["rows"] if r[0]==idx)
    name=next(n for n in data["names"] if n["id"]==idx)
    text=name["name"]
    digest=hashlib.sha256(text.encode("utf-8")).digest() if text is not None else None
    return (kind,tuple(row[1:6]),name["status"],name["source"],digest)


def _session(authorization):
    return hashlib.sha256(authorization.encode()).digest()


def _result(state,reason=None,attempted=False):
    return {"state":state,"reason":reason,"action_attempted":attempted}


class Diagnostics:
    def __init__(self,desktop=None,clock=time.monotonic):
        self.desktop=desktop or DesktopControl()
        self.clock=clock
        self._lock=Lock()
        self._tickets={}
        self._pace={}

    def issue(self,data,authorization):
        if data["name_scope"]!="signed_in_main" or not data["rows"]:
            return None
        choices={a["id"]:_fingerprint(data,a["id"],a["kind"]) for a in data.get("actionable",[])}
        # Other snapshot rows may only be examined read-only; they are not
        # capabilities. Store each row's fingerprint, not its raw Name.
        inspected={idx:(_fingerprint(data,idx,None),reason) for idx,reason in number_notes(data)
                   if idx not in choices}
        now=self.clock()
        session=_session(authorization)
        snap=ReadProof(session,now+90,data["_native_shell"],tuple(data["_native_geometry"]),
                       tuple(data["bounds"]),choices,inspected)
        token=secrets.token_urlsafe(24)
        with self._lock:
            self._tickets={key:proof for key,proof in self._tickets.items()
                           if now<=proof.expires and not hmac.compare_digest(proof.session,session)}
            while len(self._tickets)>=8:
                del self._tickets[next(iter(self._tickets))]
            self._tickets[token]=snap
        return token

    def _consume(self,token,authorization):
        with self._lock:
            proof=self._tickets.get(token)
            if not proof or not hmac.compare_digest(proof.session,_session(authorization)):
                return None
            self._tickets.pop(token,None)
            return proof if self.clock()<=proof.expires else None

    def _permit_input(self,authorization):
        now=self.clock()
        session=_session(authorization)
        with self._lock:
            self._pace={s:v for s,v in self._pace.items() if now-v<2}
            if session in self._pace or len(self._pace)>=32:
                return False
            self._pace[session]=now
            return True

    @staticmethod
    def _guard(proof,authorize):
        authorize()
        shell=proof.shell
        if shell_identity(shell.id,focused=True)!=shell or _geometry(shell)!=proof.geometry:
            raise DesktopError("window_changed")

    def _observe(self,proof,idx,authorize,*,rail=False):
        self._guard(proof,authorize)
        options={"include_names":True,"native_context":True,"native_timeout":6}
        if rail:
            options["tab_target"]=idx
        frame=overlay.inspect(authorize,self.desktop,**options)
        if (frame["name_scope"]!="signed_in_main" or frame["_native_shell"]!=proof.shell or
                tuple(frame["_native_geometry"])!=proof.geometry or tuple(frame["bounds"])!=proof.bounds):
            raise DesktopError("window_changed")
        return frame

    def _resolve(self,proof,idx,authorize,*,rail=False):
        frame=self._observe(proof,idx,authorize,rail=rail)
        candidates=[a["kind"] for a in frame.get("actionable",[]) if a["id"]==idx]
        if len(candidates)!=1 or _fingerprint(frame,idx,candidates[0])!=proof.rows[idx]:
            raise DesktopError("snapshot_row_changed")
        _,rect,*_=proof.rows[idx]
        if sum(a["kind"]==candidates[0] and _fingerprint(frame,a["id"],a["kind"])[1]==rect
               for a in frame["actionable"])!=1:
            raise DesktopError("ambiguous_target")
        return frame

    def activate(self,mode,idx,token,authorization,authorize,live):
        attempted=False
        with desktop_transaction(timeout=2):
            authorize()
            proof=self._consume(token,authorization)
            if proof is None:
                return _result("blocked","snapshot_expired")
            if idx not in proof.rows:
                known=proof.inspected.get(idx)
                if known is None:
                    return _result("blocked","row_not_actionable")
                # No cursor move, focus, click, selection, or typing for this
                # branch. A row that changed or gained eligibility is stale;
                # a fresh request must not silently switch to activating it.
                try:
                    frame=self._observe(proof,idx,authorize)
                    if not any(row[0]==idx for row in frame["rows"]):
                        return _result("blocked","snapshot_row_changed")
                    reason=dict(number_notes(frame)).get(idx)
                    if (reason!=known[1] or _fingerprint(frame,idx,None)!=known[0]):
                        return _result("blocked","snapshot_row_changed")
                    return _result("blocked",reason)
                except (DesktopError,ValueError,OSError) as exc:
                    reason=str(exc)
                    if reason not in {"window_changed","accessibility_frame_changed",
                                      "accessibility_geometry_mismatch","accessibility_window_changed"}:
                        reason="action_result_unavailable"
                    return _result("blocked",reason)
            kind,(rx,ry,w,h,role),*_=proof.rows[idx]
            x,y,*_=proof.bounds
            rect=(x+rx,y+ry,x+rx+w,y+ry+h)
            point=(rect[0]+w//2,rect[1]+h//2)
            guard=lambda:self._guard(proof,authorize)
            rail=mode=="mouse" and kind in _TAB
            stage="before_pointer" if mode=="mouse" else "before_keyboard"
            try:
                frame=self._resolve(proof,idx,authorize,rail=rail)
                if mode=="keyboard":
                    focus=keyboard_focus.raw_x11_focus(proof.shell.id)
                    def ready():
                        guard()
                        if keyboard_focus.raw_x11_focus(proof.shell.id)!=focus:
                            raise DesktopError("keyboard_focus_changed")
                    ready()
                    if kind in _TAB:
                        outcome,ack,_=tab_keyboard.press(_TAB[kind],proof.geometry,ready,
                                                         time.monotonic_ns()+6_000_000_000,
                                                         expected_rect=rect)
                        attempted=ack is not None and outcome!="prekey_focus_changed"
                        if outcome=="target_already_selected":
                            return _result("tab_already_selected")
                        if outcome!="space_sent":
                            return _result("unconfirmed" if attempted else "blocked",outcome,attempted)
                    else:
                        ready()
                        attempted=True
                        raw=_run("wine","/opt/kakao/kakao-accessibility.exe","diagnostic_uia_action","가",
                                 ",".join(map(str,(*rect,_NATIVE[kind]))),timeout=5)
                        allowed={b"invalid_target",b"main_scope_unverified",b"ambiguous_target",b"target_unverified",
                                 b"invoke_unavailable",b"selection_unavailable",b"focus_unavailable"}
                        raw=raw.strip()
                        if raw in allowed:
                            return _result("blocked",raw.decode("ascii"))
                        if raw==b"selection_verified":
                            return _result("selection_verified",attempted=True)
                        if raw==b"focus_verified":
                            return _result("focus_verified",attempted=True)
                        if raw!=b"accessibility_activated":
                            return _result("unconfirmed","keyboard_result_unconfirmed",True)
                else:
                    xid=proof.shell.id
                    moved=settle_pointer(point,xid,move=_run,observe=_pointer_path)
                    if moved=="owner":
                        ClipRecovery().attempt(xid,point,guard)
                    stage="after_pointer"
                    frame=self._resolve(proof,idx,authorize,rail=rail)
                    image=_image(frame)
                    def final():
                        nonlocal attempted,stage
                        stage="before_click"
                        guard()
                        latest=overlay._crop(self.desktop.screenshot_png(),frame["bounds"])
                        same=(overlay.same_tab_action_frame(image,latest,frame,idx) if rail
                              else overlay.same_frame(image,latest,frame))
                        if not same:
                            raise DesktopError("snapshot_frame_changed")
                        guard()
                        if confirm_pointer(point,xid,observe=_pointer_path) is not None:
                            raise DesktopError("pointer_owner_unverified")
                        attempted=True
                    # One intentional single click (no heuristic double click,
                    # no alternative keyboard action after an uncertain dispatch).
                    self.desktop.click_positioned(guard=final)

                if kind in _TAB or kind in {"search_button","search_edit"}:
                    # Read back the public heading/caret once; never click again.
                    try:
                        after=live._snapshot(proof.shell,proof.geometry,authorize,native_timeout=3)
                        if kind in _TAB and live._view(after)==_TAB[kind]:
                            return _result("tab_verified",attempted=True)
                        if kind in {"search_button","search_edit"} and live._owned_search_focus(after):
                            return _result("focus_verified",attempted=True)
                    except (DesktopError,ValueError,OSError):
                        pass
                return _result("dispatched","result_unconfirmed",True)
            except (DesktopError,ValueError,OSError) as exc:
                codes={"window_changed","snapshot_row_changed","ambiguous_target","keyboard_focus_changed",
                       "snapshot_frame_changed","pointer_owner_unverified","accessibility_frame_changed",
                       "accessibility_geometry_mismatch","accessibility_window_changed"}
                reason=str(exc) if str(exc) in codes else "action_result_unavailable"
                print("KAKAO_UIA_NUMBER_BLOCKED",mode,stage,reason,flush=True)
                return _result("unconfirmed" if attempted else "blocked",reason,attempted)

    def input(self,text,authorization,authorize,current,live):
        # Even a client-supplied newline can't become Return/Send.
        if not text.strip() or not all(c.isprintable() or c=="\u200d" for c in text):
            return _result("blocked","invalid_input")
        if not self._permit_input(authorization):
            return _result("blocked","rate_limited")
        with desktop_transaction(timeout=2):
            authorize()
            try:
                focus=current.focus(authorize)
            except NamedChatError as exc:
                if exc.code!="not_a_chat_window":
                    return _result("blocked","input_target_unverified")
            else:
                try:
                    # Existing exact room/composer proof, never opens a room or sends.
                    current.draft(text,authorize,viewer=authorization,expected_focus=focus)
                    return _result("input_verified",attempted=True)
                except (NamedChatError,DesktopError,ValueError,OSError) as exc:
                    code=getattr(exc,"code","")
                    if code in {"hybrid_composer_not_empty","hybrid_composer_unverified","strict_direct_room_changed",
                                "not_a_chat_window","room_render_unconfirmed"}:
                        return _result("blocked",code)
                    return _result("unconfirmed","input_result_unconfirmed",True)

            if len(text)>32:
                return _result("blocked","search_input_too_long")
            started=time.monotonic()
            try:
                shell=shell_identity(int(_run("xdotool","getactivewindow",timeout=1)),focused=True)
                geometry=_geometry(shell)
                frame=live._snapshot(shell,geometry,authorize,native_timeout=4)
                if live._view(frame)!="chats" or not live._owned_search_focus(frame):
                    return _result("blocked","search_focus_unverified")
                existing=live._existing_search(_session(authorization),shell,geometry,frame,authorize)
                if not existing:
                    return _result("blocked","search_focus_unverified")
                key=existing["tab_ticket"]
                book=live.tabs.pop(key)
                outcome=live._query(book,text,secrets.token_urlsafe(16),authorize,started=started,focused_only=True)
                if outcome["state"] in {"query_already_exact","query_verified"}:
                    return _result("input_verified",attempted=outcome["state"]=="query_verified")
                return _result("unconfirmed","input_result_unconfirmed",True)
            except LiveSearchError as exc:
                return _result("unconfirmed" if exc.attempted else "blocked",exc.reason,exc.attempted)
            except (DesktopError,ValueError,OSError):
                return _result("blocked","search_focus_unverified")
