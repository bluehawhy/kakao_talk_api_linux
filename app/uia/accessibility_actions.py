"""One-use, current-window diagnostics. No client-supplied coordinates or Send."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from dataclasses import dataclass
from threading import Lock

from PIL import ImageChops

from app.uia import accessibility_overlay as overlay, keyboard_focus, tab_keyboard, tab_retry
from app.handler.auto_self_room import _geometry, _pointer_path, confirm_pointer, settle_pointer
from app.handler.closed_room_target import shell_identity
from app.desktop.desktop_control import DesktopControl, DesktopError, _run, desktop_transaction
from app.handler.hybrid_room import _image
from app.handler.live_search_check import LiveSearchError, TabProof
from app.handler.named_chat import NamedChatError
from app.uia.ownership_probe import ClipRecovery
from app.desktop.pointer_neutral import park_from_rail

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

    def invalidate_all(self):
        """Window activation invalidates every viewer's old numbered rows."""
        with self._lock:
            self._tickets.clear()

    def is_mouse_tab_ticket(self,mode,idx,token,authorization):
        """Read-only whitelist for the asynchronous public tab operation."""
        if mode!="mouse" or not authorization:
            return False
        with self._lock:
            proof=self._tickets.get(token)
            return bool(proof and self.clock()<=proof.expires and
                        hmac.compare_digest(proof.session,_session(authorization)) and
                        proof.rows.get(idx,(None,))[0] in _TAB)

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
        try:
            measured=shell_identity(shell.id,focused=True)
            geometry=_geometry(measured)
        except DesktopError:
            # Window/focus guards can fail because the operator changed
            # windows, not due to wrong coordinates. Log IDs only, no title.
            owner=[]
            for key in ("getactivewindow","getwindowfocus"):
                try:
                    owner.append(int(_run("xdotool",key,timeout=.5)))
                except (DesktopError,ValueError,OSError):
                    owner.append(None)
            print("KAKAO_UIA_NUMBER_WINDOW","owner_unverified","expected",shell.id,
                  "observed_active_focus",owner,flush=True)
            raise DesktopError("window_changed") from None
        if measured!=shell or geometry!=proof.geometry:
            print("KAKAO_UIA_NUMBER_WINDOW","geometry_or_identity_changed","expected",proof.geometry,
                  "observed",geometry,"same_identity",measured==shell,flush=True)
            raise DesktopError("window_changed")

    def _observe(self,proof,idx,authorize,*,rail=False):
        self._guard(proof,authorize)
        options={"include_names":True,"native_context":True,"native_timeout":6}
        if rail:
            options["tab_target"]=idx
        frame=overlay.inspect(authorize,self.desktop,**options)
        if (frame["_native_shell"]!=proof.shell or tuple(frame["_native_geometry"])!=proof.geometry or
                tuple(frame["bounds"])!=proof.bounds):
            print("KAKAO_UIA_NUMBER_WINDOW","snapshot_identity_or_bounds_changed",
                  "expected",proof.geometry,proof.bounds,"observed",frame["_native_geometry"],frame["bounds"],
                  "same_identity",frame["_native_shell"]==proof.shell,flush=True)
            raise DesktopError("window_changed")
        if frame["name_scope"]!="signed_in_main":
            print("KAKAO_UIA_NUMBER_WINDOW","main_scope_unverified",flush=True)
            raise DesktopError("main_scope_unverified")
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

    @staticmethod
    def _log_target_frame(stage,frame,idx):
        row=next(r for r in frame["rows"] if r[0]==idx)
        print("KAKAO_UIA_NUMBER_OBSERVED",stage,"xid",frame["_native_shell"].id,
              "bounds",frame["bounds"],"relative_rect",row[1:5],"role",row[5],
              "visible",bool(row[6]),"ownership_flags",row[10],flush=True)

    @staticmethod
    def _log_pointer_reflow(before,after):
        # Pixel-delta rectangle and aggregate list geometry only. A changed
        # body can indicate a repaint/reflow, but is not proof of a wheel event.
        first,second=_image(before),_image(after)
        delta=ImageChops.difference(first,second).getbbox() if first.size==second.size else None
        def list_geometry(frame):
            return sorted(tuple(r[1:6]) for r in frame["rows"] if r[5] in {50007,50029})
        initial,current=list_geometry(before),list_geometry(after)
        print("KAKAO_UIA_NUMBER_POINTER","pre_post_motion","delta",delta,
              "list_rows_before_after",len(initial),len(current),
              "same_list_geometry",initial==current,flush=True)

    @staticmethod
    def _native_tab_hit(kind,rect,role,guard,*,expected_xid):
        """Read only the exact public target; broad private Name scope unchanged."""
        public={"friends_tab":"친구","chats_tab":"채팅"}.get(kind)
        if public is None:
            raise DesktopError("tab_target_unverified")
        guard()
        try:
            raw=_run("wine","/opt/kakao/kakao-accessibility.exe","probe_public_tab_hit",public,
                     ",".join(map(str,(*rect,role))),timeout=4,expected_xid=expected_xid).strip()
        except (DesktopError,OSError):
            raw=b"probe_unavailable"
        allowed={b"tab_target_verified",b"target_unverified",b"ambiguous_target",b"invalid_target",b"probe_unavailable"}
        verdict=raw if raw in allowed else b"probe_unavailable"
        print("KAKAO_UIA_NUMBER_FRAME","native_tab_hit",verdict.decode("ascii"),flush=True)
        guard()
        if verdict!=b"tab_target_verified":
            raise DesktopError("tab_target_unverified")

    def activate(self,mode,idx,token,authorization,authorize,live):
        # A retry belongs to the consumed original request and the exact same
        # public tab, never a fresh ticket or a different control. Hold the
        # desktop transaction through the bounded wait and all observations.
        with desktop_transaction(timeout=2):
            authorize()
            proof=self._consume(token,authorization)
            if proof is None:
                print("KAKAO_UIA_NUMBER_RESULT",mode,idx,"request","blocked","snapshot_expired",
                      "attempted",False,flush=True)
                return _result("blocked","snapshot_expired")
            target=_TAB.get(proof.rows.get(idx,(None,))[0]) if mode=="mouse" else None
            total=0
            retry=False
            while True:
                result=self._activate_once(mode,idx,proof,authorize,live,retry=retry)
                total+=int(result.get("action_attempted") is True)
                returned=result.pop("_tab_returned",None)
                observed=result.pop("_tab_observed",None)
                if target is None:
                    return result
                result.update(action_attempted=bool(total),attempt_count=total)
                if total and result["state"]=="blocked":
                    result["state"]="unconfirmed"
                try:
                    permitted=(self.clock()<=proof.expires and tab_retry.wait_for_retry(
                        target,total,returned,observed,lambda:self._guard(proof,authorize)))
                except (DesktopError,ValueError,OSError):
                    result.update(state="unconfirmed" if total else "blocked",reason="tab_retry_target_unverified")
                    permitted=False
                if not permitted:
                    print("KAKAO_TAB_RETRY",target,"finished",total,result["state"],flush=True)
                    return result
                if self.clock()>proof.expires:
                    result.update(state="unconfirmed",reason="tab_retry_expired")
                    return result
                retry=True

    def _activate_once(self,mode,idx,proof,authorize,live,*,retry=False):
        attempted=False
        returned_at=None
        observed=None
        stage="request"
        started=time.monotonic()
        def done(state,reason=None,attempted=False):
            # Fixed outcomes, transport stage and numeric geometry only.
            # This covers pre-key refusals formerly absent from the logs.
            print("KAKAO_UIA_NUMBER_RESULT",mode,idx,stage,state,reason or "none",
                  "attempted",attempted,"elapsed_ms",int((time.monotonic()-started)*1000),flush=True)
            result=_result(state,reason,attempted)
            if returned_at is not None:
                result["_tab_returned"]=returned_at
                result["_tab_observed"]=observed
            return result
        with desktop_transaction(timeout=2):
            authorize()
            if idx not in proof.rows:
                known=proof.inspected.get(idx)
                if known is None:
                    return done("blocked","row_not_actionable")
                # No cursor move, focus, click, selection, or typing for this
                # branch. A row that changed or gained eligibility is stale;
                # a fresh request must not silently switch to activating it.
                try:
                    frame=self._observe(proof,idx,authorize)
                    if not any(row[0]==idx for row in frame["rows"]):
                        return done("blocked","snapshot_row_changed")
                    reason=dict(number_notes(frame)).get(idx)
                    if (reason!=known[1] or _fingerprint(frame,idx,None)!=known[0]):
                        return done("blocked","snapshot_row_changed")
                    return done("blocked",reason)
                except (DesktopError,ValueError,OSError) as exc:
                    reason=str(exc)
                    if reason not in {"window_changed","main_scope_unverified","accessibility_frame_changed",
                                      "accessibility_geometry_mismatch","accessibility_window_changed"}:
                        reason="action_result_unavailable"
                    return done("blocked",reason)
            kind,(rx,ry,w,h,role),*_=proof.rows[idx]
            x,y,*_=proof.bounds
            rect=(x+rx,y+ry,x+rx+w,y+ry+h)
            point=(rect[0]+w//2,rect[1]+h//2)
            def guard():
                if retry and self.clock()>proof.expires:
                    raise DesktopError("tab_retry_expired")
                self._guard(proof,authorize)
            rail=mode=="mouse" and kind in _TAB
            print("KAKAO_UIA_NUMBER_TARGET",mode,idx,kind,"xid",proof.shell.id,
                  "client",proof.geometry,"uia_bounds",proof.bounds,"rect",rect,"point",point,flush=True)
            stage="before_pointer" if mode=="mouse" else "before_keyboard"
            try:
                frame=self._resolve(proof,idx,authorize,rail=rail)
                self._log_target_frame(stage,frame,idx)
                if retry:
                    # Re-resolve the original public Name/role/rect, prove the
                    # current opposite header at the new observation, and
                    # stop immediately if a late transition already landed.
                    tab_retry.same_named_target(frame,_TAB[kind],(rx,ry,w,h,role),
                                                proof.shell,proof.geometry,proof.bounds)
                    observed=live._view(frame)
                    print("KAKAO_TAB_RETRY",_TAB[kind],"fresh_view",observed,flush=True)
                    if observed==_TAB[kind]:
                        return done("tab_verified")
                    if observed!=tab_retry.OPPOSITE[_TAB[kind]]:
                        return done("blocked","tab_retry_view_unverified")
                if mode=="keyboard":
                    focus=keyboard_focus.raw_x11_focus(proof.shell.id)
                    print("KAKAO_UIA_NUMBER_KEYBOARD","x11_focus_verified","xid",focus,flush=True)
                    def ready():
                        guard()
                        current_focus=keyboard_focus.raw_x11_focus(proof.shell.id)
                        if current_focus!=focus:
                            print("KAKAO_UIA_NUMBER_KEYBOARD","x11_focus_changed","observed",current_focus,flush=True)
                            raise DesktopError("keyboard_focus_changed")
                        print("KAKAO_UIA_NUMBER_KEYBOARD","x11_focus_rechecked",flush=True)
                    ready()
                    if kind in _TAB:
                        stage="keyboard_native"
                        outcome,ack,_=tab_keyboard.press(_TAB[kind],proof.geometry,ready,
                                                         time.monotonic_ns()+6_000_000_000,
                                                         expected_rect=rect,expected_xid=proof.shell.id)
                        hresult={"tab_set_focus_unsupported":"0x80004001","tab_set_focus_access_denied":"0x80070005"}.get(outcome)
                        print("KAKAO_UIA_NUMBER_KEYBOARD",outcome,"ack",ack is not None,
                              "focus_hresult",hresult or "not_reported",flush=True)
                        attempted=ack is not None and outcome!="prekey_focus_changed"
                        if outcome=="target_already_selected":
                            stage="verify_already_selected"
                            try:
                                after=live._snapshot(proof.shell,proof.geometry,authorize,native_timeout=3)
                                observed=live._view(after)
                                print("KAKAO_UIA_NUMBER_KEYBOARD","post_view",observed,flush=True)
                                if observed==_TAB[kind]:
                                    return done("tab_already_selected")
                            except (DesktopError,ValueError,OSError):
                                pass
                            return done("blocked","tab_selection_unconfirmed")
                        if outcome!="space_sent":
                            return done("unconfirmed" if attempted else "blocked",outcome,attempted)
                        if attempted:
                            returned_at=time.monotonic()
                    else:
                        ready()
                        attempted=True
                        raw=_run("wine","/opt/kakao/kakao-accessibility.exe","diagnostic_uia_action","가",
                                 ",".join(map(str,(*rect,_NATIVE[kind]))),timeout=5,expected_xid=proof.shell.id)
                        allowed={b"invalid_target",b"main_scope_unverified",b"ambiguous_target",b"target_unverified",
                                 b"invoke_unavailable",b"selection_unavailable",b"focus_unavailable"}
                        raw=raw.strip()
                        if raw in allowed:
                            return done("blocked",raw.decode("ascii"))
                        if raw==b"selection_verified":
                            return done("selection_verified",attempted=True)
                        if raw==b"focus_verified":
                            return done("focus_verified",attempted=True)
                        if raw!=b"accessibility_activated":
                            return done("unconfirmed","keyboard_result_unconfirmed",True)
                else:
                    xid=proof.shell.id
                    before_motion=frame
                    stage="settle_pointer"
                    last_observation=None
                    def observe_idle():
                        nonlocal last_observation
                        observed,path=_pointer_path(require_idle=True)
                        current=(observed,path)
                        if current!=last_observation:
                            print("KAKAO_UIA_NUMBER_POINTER","observed",observed,
                                  "x11_hit",path[-1] if path else None,"target_in_path",xid in path,
                                  "buttons_idle",True,flush=True)
                            last_observation=current
                        return current
                    def observed_move(*args,**kwargs):
                        # Only idle pointer motion, never a wheel, drag, or click.
                        guard()
                        observe_idle()
                        _run(*args,**kwargs)
                    # Leave the *previous* rail hover before resolving the
                    # same ticket again. The ticket never changes, and no
                    # click is dispatched by parking.
                    stage="neutral_pointer"
                    clip=ClipRecovery()
                    parked=park_from_rail(frame,xid,point,guard=guard,observe=observe_idle,
                                          move=_run,capture=self.desktop.screenshot_png,
                                          exact_rail=rail,recovery=clip)
                    if parked is not None:
                        stage="neutral_reobserve"
                        try:
                            frame=self._resolve(proof,idx,authorize,rail=rail)
                        except DesktopError as exc:
                            if str(exc) not in {"main_scope_unverified","accessibility_frame_changed"} or time.monotonic()-started>=12:
                                raise
                            print("KAKAO_UIA_NUMBER_FRAME","neutral_read_only_reobserve",flush=True)
                            time.sleep(.15)
                            guard()
                            if confirm_pointer(parked,xid,observe=observe_idle) is not None:
                                raise DesktopError("neutral_pointer_unverified")
                            frame=self._resolve(proof,idx,authorize,rail=rail)
                        self._log_target_frame(stage,frame,idx)
                        if confirm_pointer(parked,xid,observe=observe_idle) is not None:
                            raise DesktopError("neutral_pointer_unverified")
                        before_motion=frame
                    stage="settle_pointer"
                    moved=settle_pointer(point,xid,move=observed_move,observe=observe_idle)
                    print("KAKAO_UIA_NUMBER_POINTER","settled",moved or "verified",flush=True)
                    if moved=="owner":
                        clip.attempt(xid,point,guard)
                    if confirm_pointer(point,xid,observe=observe_idle) is not None:
                        raise DesktopError("pointer_owner_unverified")
                    stage="after_pointer"
                    native_reproof=False
                    try:
                        try:
                            frame=self._resolve(proof,idx,authorize,rail=rail)
                        except DesktopError as exc:
                            if (not rail or str(exc)!="accessibility_frame_changed" or
                                    time.monotonic()-started>=12):
                                raise
                            stage="after_pointer_reobserve"
                            print("KAKAO_UIA_NUMBER_FRAME","bounded_read_only_reobserve",flush=True)
                            time.sleep(.15)
                            guard()
                            if confirm_pointer(point,xid,observe=observe_idle) is not None:
                                raise DesktopError("pointer_owner_unverified")
                            frame=self._resolve(proof,idx,authorize,rail=rail)
                            print("KAKAO_UIA_NUMBER_FRAME","fresh_target_verified",flush=True)
                    except DesktopError as exc:
                        # The old rail pair was verified immediately before
                        # pointer motion. The sibling's Win32 hit can disappear
                        # under its hover surface although THIS tab is intact.
                        # Do not authorize broader Name scope, a changed row,
                        # or an unknown window. Reprove the same exact public
                        # target separately, in the final guard, with no replay.
                        if not rail or str(exc) not in {"main_scope_unverified","accessibility_frame_changed"}:
                            raise
                        guard()
                        observed=overlay._crop(self.desktop.screenshot_png(),before_motion["bounds"])
                        if (not overlay.same_tab_target_frame(_image(before_motion),observed,before_motion,idx) or
                                confirm_pointer(point,xid,observe=observe_idle) is not None):
                            raise
                        native_reproof=True
                        frame=before_motion
                        print("KAKAO_UIA_NUMBER_FRAME","same_protected_tab_pending_native_reproof",flush=True)
                    self._log_target_frame(stage,frame,idx)
                    self._log_pointer_reflow(before_motion,frame)
                    if retry:
                        observed=live._view(frame)
                        if observed==_TAB[kind]:
                            return done("tab_verified")
                        if observed!=tab_retry.OPPOSITE[_TAB[kind]]:
                            return done("blocked","tab_retry_view_unverified")
                    image=_image(frame)
                    def final():
                        nonlocal attempted,stage
                        stage="before_click"
                        guard()
                        latest=overlay._crop(self.desktop.screenshot_png(),frame["bounds"])
                        same=(overlay.same_tab_action_frame(image,latest,frame,idx) if rail
                              else overlay.same_frame(image,latest,frame))
                        if native_reproof or not same:
                            delta=ImageChops.difference(image,latest).getbbox() if image.size==latest.size else None
                            protected=rail and overlay.same_tab_target_frame(image,latest,frame,idx)
                            print("KAKAO_UIA_NUMBER_FRAME","final_capture_delta",delta,"protected_tab_same",protected,flush=True)
                            if not protected:
                                raise DesktopError("snapshot_frame_changed")
                            if confirm_pointer(point,xid,observe=observe_idle) is not None:
                                raise DesktopError("pointer_owner_unverified")
                            self._native_tab_hit(kind,rect,role,guard,expected_xid=proof.shell.id)
                            # A read is not dispatch. Recheck the actual tab
                            # and heading pixels AND X11 receipt after native
                            # proof before sending just one click.
                            current=overlay._crop(self.desktop.screenshot_png(),frame["bounds"])
                            if not overlay.same_tab_target_frame(image,current,frame,idx):
                                raise DesktopError("snapshot_frame_changed")
                        guard()
                        if confirm_pointer(point,xid,observe=observe_idle) is not None:
                            raise DesktopError("pointer_owner_unverified")
                        if kind in _TAB:
                            tab_retry.record_dispatch()
                        attempted=True
                        print("KAKAO_UIA_NUMBER_POINTER","click_authorized","point",point,flush=True)
                    # One intentional single click (no heuristic double click,
                    # no alternative keyboard action after an uncertain dispatch).
                    self.desktop.click_positioned(guard=final)
                    if kind in _TAB:
                        returned_at=time.monotonic()
                    print("KAKAO_UIA_NUMBER_POINTER","single_click_returned",flush=True)

                stage="readback"
                if kind in _TAB or kind in {"search_button","search_edit"}:
                    # Only a confirmed returned tab action and positive opposite
                    # readback can qualify for the outer bounded retry.
                    try:
                        after=live._snapshot(proof.shell,proof.geometry,authorize,native_timeout=3)
                        if kind in _TAB:
                            observed=live._view(after)
                            print("KAKAO_UIA_NUMBER_READBACK","view",observed,"expected",_TAB[kind],flush=True)
                            if observed==_TAB[kind]:
                                return done("tab_verified",attempted=True)
                        if kind in {"search_button","search_edit"} and live._owned_search_focus(after):
                            return done("focus_verified",attempted=True)
                    except (DesktopError,ValueError,OSError):
                        observed=None
                return done("dispatched","result_unconfirmed",True)
            except (DesktopError,ValueError,OSError) as exc:
                codes={"window_changed","main_scope_unverified","snapshot_row_changed","ambiguous_target","keyboard_focus_changed",
                       "snapshot_frame_changed","tab_target_unverified","tab_retry_target_unverified","tab_retry_expired","pointer_owner_unverified","pointer_button_held","x11_keyboard_focus_unverified","accessibility_frame_changed",
                       "accessibility_geometry_mismatch","accessibility_window_changed",
                       "neutral_pointer_unavailable","neutral_pointer_changed","neutral_pointer_unverified","neutral_pointer_unstable"}
                reason=str(exc) if str(exc) in codes else "action_result_unavailable"
                print("KAKAO_UIA_NUMBER_BLOCKED",mode,stage,reason,flush=True)
                return done("unconfirmed" if attempted else "blocked",reason,attempted)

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
                    current.draft_focused(text,authorize,viewer=authorization,expected_focus=focus)
                    return _result("input_verified",attempted=True)
                except (NamedChatError,DesktopError,ValueError,OSError) as exc:
                    code=getattr(exc,"code","")
                    if code in {"hybrid_composer_not_empty","hybrid_composer_unverified","strict_direct_room_changed",
                                "not_a_chat_window","room_render_unconfirmed","input_composer_focus_unverified","input_clipboard_unverified"}:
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
                # Private per-request proof, never put into the public tab
                # ticket cache. _query re-observes the owned caret before each key.
                if frame.get("_native_shell")!=shell or tuple(frame.get("_native_geometry",()))!=geometry:
                    return _result("blocked","search_focus_unverified")
                book=TabProof(_session(authorization),shell,geometry,live.clock()+30)
                outcome=live._query(book,text,secrets.token_urlsafe(16),authorize,started=started,focused_only=True)
                if outcome["state"] in {"query_already_exact","query_verified"}:
                    return _result("input_verified",attempted=outcome["state"]=="query_verified")
                return _result("unconfirmed","input_result_unconfirmed",True)
            except LiveSearchError as exc:
                return _result("unconfirmed" if exc.attempted else "blocked",exc.reason,exc.attempted)
            except (DesktopError,ValueError,OSError):
                return _result("blocked","search_focus_unverified")
