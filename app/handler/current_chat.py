"""Independent operator actions scoped to the current native Kakao window."""
from __future__ import annotations

from dataclasses import dataclass
import hmac
import os
import re
import time

from app.history import visible_bubbles
from app.desktop import window_maximize
from app.handler.closed_room_target import shell_identity
from app.desktop.desktop_control import DesktopError, _run, desktop_transaction
from app.handler.internal_draft import DraftRejected, composer_rect, current_focus, paste_draft
from app.selftest.internal_self_test import read_focused_draft
from app.handler.internal_room_target import RoomTargetError, open_registered_room
from app.handler.current_named_search import open_verified_named
from app.handler.named_chat import NamedChatError
from app.handler.room_send_button import RoomSendButton
from app.handler import chat_actions
from app.handler.chat_text import normalize_line_endings
from app.handler.visual_composer import _digest
from app.desktop.window_render import recover_room, room_render_evidence


@dataclass(frozen=True)
class NativeDraft:
    viewer: bytes | None
    digest: bytes
    expires: float
    require_parent_guard: bool=False


def _viewer_digest(viewer):
    return None if viewer is None else _digest(viewer)


# Only fixed stage labels are emitted; never log text, hashes, room names,
# native exception strings or authorization tokens.
_DRAFT_SEND_REASONS=frozenset({
    "attempt_unresolved","expired","viewer_changed","empty","snapshot","value_unavailable",
    "edit_missing","edit_ambiguous","edit_edge_clipped","focus","read","invalid_text","mismatch","exact","target_changed",
})


def _reject_send_draft(reason):
    if reason not in _DRAFT_SEND_REASONS:
        raise ValueError("invalid draft rejection")
    print("KAKAO_CURRENT_SEND draft_blocked",reason,flush=True)
    raise NamedChatError("current_draft_unverified_"+reason) from None


_KIND_RECEIPTS = {
    b"one_to_one uia_type": ("one_to_one","uia_type"),
    b"group uia_type": ("group","uia_type"),
    b"group uia_member_count": ("group","uia_member_count"),
    b"group msaa_member_count": ("group","msaa_member_count"),
    b"self uia_type": ("self","uia_type"),
    b"one_to_one msaa_type": ("one_to_one","msaa_type"),
    b"group msaa_type": ("group","msaa_type"),
    b"self msaa_type": ("self","msaa_type"),
    b"unknown metadata_missing": ("unknown","metadata_missing"),
    b"unknown conflict": ("unknown","conflict"),
}


def _read_room_kind(focus):
    try:
        receipt=_run("wine","/opt/kakao/kakao-accessibility.exe","inspect_room_kind",
                     focus.title,timeout=3,expected_xid=focus.window)
    except (DesktopError,OSError,ValueError):
        return "unknown",None
    lines=receipt.strip().splitlines()
    meta=(len(lines)==2 and re.fullmatch(rb"room_kind_meta(?: [0-9]{1,5}){6}(?:(?: [0-9]{1,5}){2})?",lines[1]))
    if meta:
        print("KAKAO_ROOM_KIND_META",lines[1].decode("ascii"),flush=True)
    elif len(lines)!=1:
        return "unknown",None
    if lines[0] in {b"unknown metadata_missing",b"unknown conflict"} and (
            not meta or int(lines[1].split()[1])<1):
        # Missing/contradictory type is distinct from an incomplete or
        # malformed helper receipt. Never reinterpret a failed inspection
        # as positive evidence that metadata alone is unavailable.
        return "unknown",None
    return _KIND_RECEIPTS.get(lines[0],("unknown",None))


def _is_direct_kind(focus):
    kind,source=_read_room_kind(focus)
    return kind=="one_to_one" and source in {"uia_type","msaa_type"}


class CurrentChat:
    def __init__(self, service):
        self.service = service
        self.hybrid = service.hybrid
        self.send_button = RoomSendButton(self.hybrid)
        # Per exact native room/window identity. A None entry means a web
        # input or dispatch was attempted but there is no consumable proof.
        # Never treat that draft as a manually composed native draft.
        self._drafts = {}
        self._recovery_rooms=set()
        self._recovery_viewers={}
        self._last_open_kind = None
        self._last_verified_open_focus = None
        self._app_confirmations = {}

    def focus(self, authorize):
        authorize()
        try:
            focus = current_focus()
        except DraftRejected:
            raise NamedChatError("not_a_chat_window") from None
        self.hybrid._guard_room(focus, authorize)
        return focus

    def focus_for_work(self, authorize, *, expected_focus=None):
        focus = self.focus(authorize)
        if expected_focus is not None and focus!=expected_focus:
            raise NamedChatError("strict_direct_room_changed")
        evidence,_=recover_room(self.hybrid,focus,authorize,inspect=room_render_evidence)
        if evidence in {"white_blank","window_unverified"}:
            raise NamedChatError("room_render_unconfirmed")
        self.hybrid._guard_room(focus, authorize)
        return focus

    def kind_for(self,focus):
        observed=self._last_open_kind
        if observed is None or observed[0]!=focus:
            return {"room_kind":"unknown"}
        _,kind,source=observed
        return {"room_kind":kind,**({"room_kind_source":source} if source else {})}

    def verified_open_focus(self):
        """Private receipt of the exact separate room opened by this service."""
        return self._last_verified_open_focus

    def _finish_open(self, focus, authorize, *, allow_native_display=False):
        self.hybrid._guard_room(focus, authorize)
        # The exact title/unique foreground was proved by the existing Open
        # workflow before any redraw. UIA room Name alone cannot prove a
        # nonreserved Kakao popup is a real opened chat.
        self._last_verified_open_focus=focus
        self._last_open_kind=None
        redraw=visible_bubbles.redraw_after_open(self.hybrid,focus,authorize)
        if redraw["reason"]!="detected_shapes" or redraw.get("count",0)<=0:
            result={"state":"opened_render_unconfirmed","reason":redraw["reason"],
                    "room_kind":"unknown","redraw":redraw}
            if allow_native_display and redraw["reason"]!="render_window_changed":
                # An exact pinned/verified read-only consumer can distinguish
                # unavailable pixels from actual native history evidence.
                # Keep the ordinary opened/write gate strictly unchanged.
                witness=visible_bubbles.native_display_evidence(self.hybrid,focus,authorize)
                self.hybrid._guard_room(focus,authorize)
                kind,source=_read_room_kind(focus)
                self.hybrid._guard_room(focus,authorize)
                result.update(room_kind=kind)
                if source:
                    result["room_kind_source"]=source
                if witness in {"readable_native_item","repeated_scoped_parent"}:
                    result["native_display_verified"]=True
            return result
        authorize()
        kind,source=_read_room_kind(focus)
        # If focus changed during this optional read, keep the verified open
        # outcome but discard metadata rather than attaching it to another room.
        try:
            self.hybrid._guard_room(focus, authorize)
        except (NamedChatError,RoomTargetError,DesktopError,OSError,ValueError):
            kind,source="unknown",None
        self._last_open_kind=(focus,kind,source)
        print("KAKAO_ROOM_KIND",kind,source or "unverified",flush=True)
        return {"state":"opened",**self.kind_for(focus),"redraw":redraw,
                **({"render_recovered":True} if redraw["before_surface"]!="detected_shapes" else {})}

    def open_named(self, name, authorize):
        """Search/open one exact room name only for the explicit Open action."""
        chat_actions.validate_room_name(name)
        with desktop_transaction(timeout=5):
            authorize()
            try:
                focus=open_registered_room(name,authorize=authorize)
            except RoomTargetError as exc:
                if exc.code!="room_not_found":
                    raise
                # The explicit developer open alone uses the same current
                # native empty-Edit/row proof as the product favorites. No
                # fallback to the old repeated search-focus shortcut.
                focus,proof=open_verified_named(self.hybrid,name,authorize)
                result=self._finish_open(focus,authorize)
                if proof.get("self_search_verified") and result.get("state")=="opened":
                    kind,source=result.get("room_kind"),result.get("room_kind_source")
                    if not (kind=="self" and source in {"uia_type","msaa_type"} or
                            kind=="unknown" and source=="metadata_missing"):
                        raise NamedChatError("current_named_self_kind_unverified")
                return {**result,**proof}
            return self._finish_open(focus, authorize)

    def open_selected(self, authorize):
        """Activate the focused, selected Kakao list row; do not search by name."""
        with desktop_transaction(timeout=5):
            authorize()
            try:
                xid = int(_run("xdotool", "getactivewindow", timeout=2))
                shell = shell_identity(xid, focused=True)
                authorize()
                if shell_identity(xid, focused=True) != shell:
                    raise NamedChatError("selected_chat_unverified")
                # Opening a selected row shares the main-client render guard.
                from app.uia import accessibility_navigation as nav
                control=self.hybrid.desktop
                observe=lambda:nav._observe(authorize,control)
                frame=observe()
                if nav.main_render_missing(frame):
                    frame=nav.MainRenderRecovery(shell,authorize,observe)()
                    if frame is None or nav.main_render_missing(frame):
                        raise NamedChatError("main_render_unconfirmed")
                _run("wine", "/opt/kakao/kakao-accessibility.exe", "open_selected", "채팅", timeout=8,expected_xid=shell.id)
            except (DesktopError, ValueError, OSError):
                raise NamedChatError("selected_chat_unverified") from None
            for _ in range(12):
                authorize()
                try:
                    focus = current_focus()
                    if (focus.window != xid and
                            (focus.pid, focus.process_start) == (shell.pid, shell.process_start)):
                        return self._finish_open(focus, authorize)
                except DraftRejected:
                    pass
                time.sleep(.12)
            raise NamedChatError("selected_chat_open_unconfirmed")

    def draft(self, text, authorize, *, viewer=None, expected_focus=None):
        text=chat_actions.validate_text(text)
        with desktop_transaction(timeout=5):
            focus=self.focus(authorize)
            if expected_focus is not None and focus!=expected_focus:
                raise NamedChatError("strict_direct_room_changed")
            bound=self._recovery_viewers.get(_viewer_digest(viewer))
            if bound is not None and focus!=bound:
                raise NamedChatError("pending_recovery_room_changed")
            untracked=object()
            prior=self._drafts.get(focus,untracked)
            self._drafts[focus]=None
            try:
                self.hybrid.paste_accessibility(focus,text,authorize=authorize,allow_native_focus=True,
                                                **({"allow_review":True} if viewer is not None and expected_focus is None and "\n" not in text else {}))
            except NamedChatError as exc:
                print("KAKAO_CURRENT_DRAFT input_blocked",flush=True)
                if exc.code in {"hybrid_composer_not_empty","composer_multiline_writer_unavailable"}:
                    if prior is untracked:
                        del self._drafts[focus]
                    else:
                        self._drafts[focus]=prior
                raise
            try:
                self.hybrid.verify_accessibility(focus,text,authorize=authorize)
            except (NamedChatError,DesktopError,OSError,ValueError):
                print("KAKAO_CURRENT_DRAFT value_unverified",flush=True)
                raise
            self._drafts[focus]=NativeDraft(_viewer_digest(viewer),_digest(text),time.monotonic()+180,
                                            viewer is not None or focus in self._recovery_rooms)
            self._recovery_rooms.discard(focus)
            print("KAKAO_CURRENT_DRAFT exact_verified",flush=True)
            return {"state":"draft_verified"}

    def check_attachment(self,focus,authorize,viewer):
        """Photo attachments never overwrite or implicitly send a text draft."""
        if (focus in self._recovery_rooms or _viewer_digest(viewer) in self._recovery_viewers or
                self._drafts.get(focus) is not None):
            raise NamedChatError("photo_draft_pending")
        self.hybrid._snapshot_native_composer(focus,authorize,require="empty",
                                              max_attempts=1,allow_focus_recovery=True)

    def draft_focused(self,text,authorize,*,viewer,expected_focus):
        """Developer input only: never move focus, resize, select or send."""
        text=chat_actions.validate_text(text)
        with desktop_transaction(timeout=5):
            focus=self.focus(authorize)
            if focus!=expected_focus:
                raise NamedChatError("strict_direct_room_changed")
            h=self.hybrid
            try:
                data,row,_=h._snapshot_native_composer(focus,authorize,require="empty",max_attempts=1)
            except NamedChatError:
                raise
            except (DesktopError,OSError,ValueError):
                raise NamedChatError("input_composer_focus_unverified") from None
            def checked(*,refresh=False):
                try:
                    if refresh:
                        fresh,edit,_=h._snapshot_native_composer(focus,authorize,require="empty",max_attempts=1)
                        if not h._same_native_composer(data,row,fresh,edit):
                            raise NamedChatError("input_composer_focus_unverified")
                    else:
                        fresh,edit=data,row
                    h._native_composer_focus(focus,fresh,edit,authorize,native_timeout=3)
                    h._guard_composer_geometry(focus,fresh,authorize)
                except (NamedChatError,DesktopError,OSError,ValueError):
                    raise NamedChatError("input_composer_focus_unverified") from None
            checked()
            def reserve():
                # Fresh same native Edit and empty value immediately before
                # one direct Unicode sequence; no selection or clipboard.
                checked(refresh=True)
                self._drafts[focus]=None
            untracked=object()
            prior=self._drafts.get(focus,untracked)
            try:
                paste_draft(text,window_id=focus.window,expected_title=focus.title,
                            rect=composer_rect(data,row),before_dispatch=reserve)
            except DraftRejected as exc:
                # Native prekey decline preserves the existing draft proof;
                # an uncertain sequence leaves the ledger blocked.
                if prior is untracked:
                    self._drafts.pop(focus,None)
                else:
                    self._drafts[focus]=prior
                code=("composer_multiline_writer_unavailable" if str(exc)=="composer_multiline_writer_unavailable"
                      else "input_composer_focus_unverified")
                raise NamedChatError(code) from None
            try:
                after,edit,_=h.verify_accessibility(focus,text,authorize=authorize,max_attempts=1)
                if not h._same_native_composer(data,row,after,edit) or not edit[10]&16384:
                    raise NamedChatError("hybrid_draft_unverified")
                h._native_composer_focus(focus,after,edit,authorize,native_timeout=3)
                h._guard_composer_geometry(focus,after,authorize)
            except (NamedChatError,DesktopError,OSError,ValueError):
                raise NamedChatError("hybrid_draft_unverified") from None
            self._drafts[focus]=NativeDraft(_viewer_digest(viewer),_digest(text),time.monotonic()+180,
                                            viewer is not None or focus in self._recovery_rooms)
            self._recovery_rooms.discard(focus)
            return {"state":"draft_verified"}

    def _parent_duplicate(self,focus,data,text,authorize,*,anchor=None):
        """Compare the last visible outgoing UIA parent row, without OCR."""
        try:
            receipt=visible_bubbles.capture_parent_rows(
                self.hybrid,focus,authorize,tuple(data["native_geometry"]),time.monotonic()+7)
        except (DesktopError,NamedChatError,ValueError,OSError):
            receipt=None
        self.hybrid._guard_composer_geometry(focus,data,authorize)
        if (not isinstance(receipt,dict) or receipt.get("room_name")!=focus.title or
                receipt.get("state")!="read" or receipt.get("clipped_or_limited") or
                not isinstance(receipt.get("items"),list)):
            print("KAKAO_CURRENT_SEND parent_duplicate unavailable",flush=True)
            raise NamedChatError("send_history_text_unverified")
        last=next((item for item in reversed(receipt["items"]) if item.get("direction")=="outgoing"),None)
        if (last is None or last.get("status")!="read" or
                last.get("source") not in {"uia","msaa"} or not isinstance(last.get("text"),str)):
            print("KAKAO_CURRENT_SEND parent_duplicate no_outgoing",flush=True)
            raise NamedChatError("send_history_text_unverified")
        try:
            previous_text=normalize_line_endings(last["text"])
        except ValueError:
            raise NamedChatError("send_history_text_unverified") from None
        if anchor is not None:
            anchor[:]=[(_digest(previous_text),last.get("timestamp"))]
        equal=previous_text==text
        print("KAKAO_CURRENT_SEND parent_duplicate","same_visible" if equal else "different_visible",flush=True)
        return equal

    def _parent_duplicate_with_fit(self,focus,data,edit,text,authorize,*,anchor=None):
        """A small viewport may omit the last outgoing; enlarge once and
        prove the exact existing draft again, then repeat the same guard."""
        def compare(current):
            if anchor is None:
                return self._parent_duplicate(focus,current,text,authorize)
            return self._parent_duplicate(focus,current,text,authorize,anchor=anchor)
        try:
            return compare(data),data,edit
        except NamedChatError as first:
            if first.code!="send_history_text_unverified":
                raise
            geo=tuple(data["native_geometry"])
            if geo[2]<120 or geo[3]<220:
                raise
            h=self.hybrid
            h._guard_composer_geometry(focus,data,authorize)
            expected=window_maximize.Window(focus.window,focus.pid,focus.process_start,focus.title)
            changed=window_maximize.fit_large_room(authorize,expected,geo)
            if tuple(changed)==geo:
                raise first
            # All old geometry and control identities are invalid after
            # resize. Never reuse the old plan, or enter the message again.
            try:
                fresh,new_edit,_=h.verify_accessibility(focus,text,authorize=authorize,max_attempts=1)
                if tuple(fresh["native_geometry"])!=tuple(changed):
                    _reject_send_draft("target_changed")
                h._focus_native_composer(focus,fresh,new_edit,authorize)
                if read_focused_draft(focus,rect=composer_rect(fresh,new_edit))!=text:
                    _reject_send_draft("mismatch")
                final,final_edit,_=h.verify_accessibility(focus,text,authorize=authorize,max_attempts=1)
                if not h._same_native_composer(fresh,new_edit,final,final_edit):
                    _reject_send_draft("target_changed")
            except (DesktopError,NamedChatError,OSError,ValueError) as exc:
                if isinstance(exc,NamedChatError) and exc.code.startswith("current_draft_unverified_"):
                    raise
                _reject_send_draft("exact")
            print("KAKAO_CURRENT_SEND draft_exact after_viewport_fit",flush=True)
            return compare(final),final,final_edit

    def recover_pending(self,request_id,name,text,authorize,*,viewer,confirmed_before_dispatch):
        """Fence an old, explicitly reviewed pre-dispatch ID; never send or type."""
        chat_actions.validate_room_name(name)
        text=chat_actions.validate_text(text)
        if viewer is None or confirmed_before_dispatch is not True:
            raise NamedChatError("pending_recovery_confirmation_required",422)
        h=self.hybrid
        ledger=self.service.ledger
        with desktop_transaction(timeout=5):
            authorize()
            old=ledger.read(request_id,existing_only=True)
            if old is not None and old[1] not in {"prepared","blocked"}:
                raise NamedChatError("pending_send_outcome_unknown")
            focus=self.focus(authorize)
            if focus.title!=name:
                raise NamedChatError("pending_recovery_room_changed")
            proof=self._drafts.get(focus)
            if focus in self._drafts and not isinstance(proof,NativeDraft):
                raise NamedChatError("pending_recovery_draft_unresolved")
            if isinstance(proof,NativeDraft) and (
                    proof.viewer is None or not hmac.compare_digest(proof.viewer,_viewer_digest(viewer)) or
                    not hmac.compare_digest(proof.digest,_digest(text))):
                raise NamedChatError("pending_recovery_draft_changed")
            # Observe a fresh exact native Edit in the already active room.
            # No focus setting, click, input, OCR, resize or replay.
            try:
                data,row,_=h._snapshot_native_composer(focus,authorize,require="known",max_attempts=1)
                empty,nonempty=bool(row[10]&512),bool(row[10]&1024)
                if empty==nonempty:
                    raise NamedChatError("pending_recovery_draft_unverified")
                h._native_composer_focus(focus,data,row,authorize,native_timeout=3)
                observed=read_focused_draft(focus,rect=composer_rect(data,row))
                if empty and observed=="":
                    final,edit,_=h._snapshot_native_composer(focus,authorize,require="empty",max_attempts=1)
                    if not edit[10]&512 or edit[10]&(1024|16384):
                        raise NamedChatError("pending_recovery_draft_unverified")
                    draft_state="empty"
                elif nonempty and observed==text:
                    final,edit,_=h.verify_accessibility(focus,text,authorize=authorize,max_attempts=1)
                    if not edit[10]&16384 or edit[10]&512:
                        raise NamedChatError("pending_recovery_draft_unverified")
                    draft_state="exact"
                else:
                    raise NamedChatError("pending_recovery_draft_changed")
                if not h._same_native_composer(data,row,final,edit):
                    raise NamedChatError("pending_recovery_draft_changed")
                h._native_composer_focus(focus,final,edit,authorize,native_timeout=3)
                h._guard_composer_geometry(focus,final,authorize)
            except NamedChatError as exc:
                if exc.code in {"pending_recovery_draft_changed","pending_recovery_draft_unverified"}:
                    raise
                raise NamedChatError("pending_recovery_draft_unverified") from None
            except (DesktopError,OSError,ValueError):
                raise NamedChatError("pending_recovery_draft_unverified") from None
            # Do not infer a previous message from a missing ID. The operator
            # has explicitly confirmed the previous pre-dispatch refusal.
            # Fence that ID before exposing any new draft proof.
            authorize()
            ledger.block_unattempted(request_id)
            h._guard_composer_geometry(focus,final,authorize)
            if draft_state=="exact":
                self._drafts[focus]=NativeDraft(_viewer_digest(viewer),_digest(text),
                                                time.monotonic()+180,True)
                self._recovery_rooms.discard(focus)
            else:
                # Require the subsequent explicit input workflow (and the
                # same conservative duplicate guard) for this empty room.
                self._recovery_rooms.add(focus)
            self._recovery_viewers[_viewer_digest(viewer)]=focus
            print("KAKAO_PENDING_RECOVERY fenced current_draft",draft_state,flush=True)
            return {"state":"pending_recovered","draft_state":draft_state,"delivery_verified":False}

    def _prepare_send(self,request_id,authorize,viewer,ticket_binding,*,app_binding=None,server_reserved=False):
        """All checks before the ledger dispatch reservation; never Invoke."""
        h=self.hybrid
        ledger=self.service.ledger
        required_focus,required_digest,bound_fingerprint=(None,None,None) if ticket_binding is None else ticket_binding
        focus=self.focus(authorize)
        recovery_focus=self._recovery_viewers.get(_viewer_digest(viewer))
        if recovery_focus is not None and focus!=recovery_focus:
            _reject_send_draft("target_changed")
        if required_focus is not None and focus!=required_focus:
            raise NamedChatError("strict_direct_room_changed")
        proof=self._drafts.get(focus)
        # Native app requests must use the independently verified draft
        # from this exact room and app viewer; manual drafts are never
        # upgraded to an app send. Keep the usual content-based guard.
        if app_binding is not None:
            app_focus,app_digest=app_binding
            if (ticket_binding is not None or focus!=app_focus or viewer is None or
                    not isinstance(proof,NativeDraft) or not proof.require_parent_guard or
                    not hmac.compare_digest(proof.digest,app_digest)):
                raise NamedChatError("app_draft_binding_unverified")
        if focus in self._recovery_rooms:
            _reject_send_draft("attempt_unresolved")
        if recovery_focus is not None and (not isinstance(proof,NativeDraft) or not proof.require_parent_guard):
            _reject_send_draft("attempt_unresolved")
        if ticket_binding is not None and (
                required_focus is None or not isinstance(proof,NativeDraft) or
                not hmac.compare_digest(proof.digest,required_digest) or not _is_direct_kind(focus)):
            raise NamedChatError("strict_direct_draft_unverified")
        if focus in self._drafts and not isinstance(proof,NativeDraft):
            _reject_send_draft("attempt_unresolved")
        if isinstance(proof,NativeDraft):
            actual=_viewer_digest(viewer)
            if time.monotonic()>=proof.expires:
                _reject_send_draft("expired")
            if (((actual is None)!=(proof.viewer is None)) or
                    (actual is not None and not hmac.compare_digest(actual,proof.viewer))):
                _reject_send_draft("viewer_changed")
        try:
            data,row,_=h._snapshot_native_composer(focus,authorize)
        except NamedChatError as exc:
            if exc.code=="hybrid_composer_unverified":
                reason=getattr(exc,"reason",None)
                _reject_send_draft(reason if reason in {"value_unavailable","edit_missing","edit_ambiguous","edit_edge_clipped"} else "snapshot")
            # Keep specific target/ownership/geometry refusals intact.
            print("KAKAO_CURRENT_SEND draft_blocked snapshot_guard",flush=True)
            raise
        except (DesktopError,OSError,ValueError):
            _reject_send_draft("snapshot")
        empty,nonempty=bool(row[10]&512),bool(row[10]&1024)
        if empty and not nonempty:
            _reject_send_draft("empty")
        if empty or not nonempty:
            _reject_send_draft("value_unavailable")
        print("KAKAO_CURRENT_SEND draft_snapshot nonempty",flush=True)
        try:
            h._focus_native_composer(focus,data,row,authorize)
        except (DesktopError,NamedChatError,OSError,ValueError):
            _reject_send_draft("focus")
        print("KAKAO_CURRENT_SEND draft_focus verified",flush=True)
        # Read only the exact focused composer via native UIA/Win32.
        # A fresh exact UIA/MSAA value still independently matches it.
        try:
            observed=read_focused_draft(focus,rect=composer_rect(data,row))
        except (DesktopError,NamedChatError,OSError,ValueError):
            _reject_send_draft("read")
        if observed=="":
            _reject_send_draft("empty")
        try:
            observed=chat_actions.validate_text(observed)
        except NamedChatError:
            _reject_send_draft("invalid_text")
        if isinstance(proof,NativeDraft) and not hmac.compare_digest(_digest(observed),proof.digest):
            _reject_send_draft("mismatch")
        print("KAKAO_CURRENT_SEND draft_read verified",flush=True)
        try:
            verified,edit,_=h.verify_accessibility(focus,observed,authorize=authorize,max_attempts=1)
        except (DesktopError,NamedChatError,OSError,ValueError):
            _reject_send_draft("exact")
        if not h._same_native_composer(data, row, verified, edit):
            _reject_send_draft("target_changed")
        print("KAKAO_CURRENT_SEND draft_exact verified",flush=True)
        # Every web-staged exact draft (not just the keyboard fallback or
        # self-room) requires content-based duplicate evidence. A missing/
        # partial last outgoing is not proof of different content.
        # Strict-direct retains its independent bottom/direct-room guard.
        parent_guard=(ticket_binding is None and isinstance(proof,NativeDraft) and
                      (proof.require_parent_guard or verified.get("exact_focused_composer") is True or
                       focus.title==os.environ.get("KAKAO_WEB_AUTO_SELF_CHAT_NAME")))
        before=[] if app_binding is not None else None
        if parent_guard:
            fingerprint=self.service._fingerprint("\0parent-row-current:"+focus.title,observed)
            same,verified,edit=(self._parent_duplicate_with_fit(focus,verified,edit,observed,authorize)
                if before is None else self._parent_duplicate_with_fit(focus,verified,edit,observed,authorize,anchor=before))
            if same:
                if not server_reserved:
                    ledger.begin(request_id,fingerprint)
                ledger.change(request_id,"prepared","blocked")
                self._recovery_viewers.pop(_viewer_digest(viewer),None)
                return {"state":"already_present","delivery_verified":False}
            # A recovered draft is new and independently verified; don't
            # route around an unresolved identical message recorded under
            # another content-bound web/strict-direct fingerprint.
            fingerprints=[fingerprint]
            if proof.require_parent_guard:
                fingerprints.extend(self.service._fingerprint(scope+focus.title,observed)
                                    for scope in ("","\0strict-direct:"))
            if any(ledger.unresolved_fingerprint(value) for value in fingerprints):
                raise NamedChatError("strict_direct_previous_send_unknown")
        else:
            fingerprint=bound_fingerprint or self.service._fingerprint(focus.title,"current-composer:"+request_id)
        plan=self.send_button.plan(focus,verified,edit,authorize,uia_only=True)
        result=(focus,proof,observed,verified,edit,plan,fingerprint)
        if app_binding is not None:
            if not before:
                raise NamedChatError("app_send_tail_unverified")
            return (*result,before[-1])
        return result

    def _app_tail(self,focus,data,authorize):
        """Require actual exact ordered outgoing evidence, not a screen guess."""
        receipt=visible_bubbles.capture_parent_rows(self.hybrid,focus,authorize,
            tuple(data["native_geometry"]),time.monotonic()+6)
        if (not isinstance(receipt,dict) or receipt.get("room_name")!=focus.title or
            receipt.get("state")!="read" or receipt.get("clipped_or_limited")):
            return None
        self.hybrid._guard_room(focus,authorize)
        outgoing=[]
        for item in receipt.get("items",[]):
            if item.get("direction")=="outgoing":
                if item.get("status")!="read" or item.get("source") not in {"uia","msaa"} or not isinstance(item.get("text"),str):
                    return None
                try:
                    prior_text=normalize_line_endings(item["text"])
                except ValueError:
                    return None
                outgoing.append((_digest(prior_text),item.get("timestamp")))
        return outgoing

    def reconcile_app(self,request_id,authorize,*,viewer):
        """One later read-only check of an already known dispatched request."""
        with desktop_transaction(timeout=5):
            authorize()
            ledger=self.service.ledger
            previous=ledger.read(request_id,existing_only=True)
            if previous is None:
                raise NamedChatError("request_not_found",404)
            state=previous[1]
            if state!="dispatched_unconfirmed":
                return self.service._visible(state)
            now=time.monotonic()
            self._app_confirmations={key:value for key,value in self._app_confirmations.items() if value[-1]>now}
            proof=self._app_confirmations.get(request_id)
            if proof is not None:
                focus,bound,new_digest,anchor,geometry,_=proof
                try:
                    if not hmac.compare_digest(bound,_viewer_digest(viewer) or b"") or self.focus(authorize)!=focus:
                        return state
                    after=self._app_tail(focus,{"native_geometry":geometry},authorize)
                    if (after and len(after)>=2 and after[-2]==anchor and hmac.compare_digest(after[-1][0],new_digest)):
                        ledger.change(request_id,state,"outgoing_bubble_verified")
                        self._app_confirmations.pop(request_id,None)
                        return "outgoing_bubble_verified"
                except (NamedChatError,DesktopError,OSError,ValueError):
                    pass
            return state

    def send(self, request_id, authorize, *, viewer=None, ticket_binding=None,app_binding=None):
        """Dispatch an exact native composer once; no visual or OCR fallback."""
        h=self.hybrid
        ledger=self.service.ledger
        with desktop_transaction(timeout=5):
            authorize()
            previous=ledger.read(request_id)
            if previous is not None:
                return {"state":self.service._visible(previous[1]),"delivery_verified":False}
            try:
                prepared=(self._prepare_send(request_id,authorize,viewer,ticket_binding)
                          if app_binding is None else
                          self._prepare_send(request_id,authorize,viewer,ticket_binding,app_binding=app_binding))
            except (NamedChatError,DesktopError,OSError,ValueError):
                # The native action is unreachable before this boundary.
                # Preserve a durable terminal receipt even if the browser
                # never receives the rejection. Do not touch attempted IDs.
                try:
                    ledger.block_unattempted(request_id)
                    print("KAKAO_CURRENT_SEND pre_dispatch_blocked recorded",flush=True)
                except (NamedChatError,DesktopError,OSError,ValueError):
                    print("KAKAO_CURRENT_SEND pre_dispatch_receipt_unavailable",flush=True)
                raise
            if isinstance(prepared,dict):
                return prepared
            focus,proof,observed,verified,edit,plan,fingerprint=prepared[:7]
            # Reuse the already required preflight duplicate-check anchor;
            # do not add another expensive UIA scan or skip any safety gate.
            before=prepared[7] if app_binding is not None else None
            ledger.begin(request_id,fingerprint)
            ledger.change(request_id,"prepared","dispatching")
            self._drafts[focus]=None
            action_attempted=False
            final_stage="expiry"
            try:
                if isinstance(proof,NativeDraft) and time.monotonic()>=proof.expires:
                    raise NamedChatError("current_draft_unverified")
                # The current exact native value must still match immediately
                # before the one allowed Invoke. No unknown text or repeat Send.
                final_stage="exact"
                final,final_edit,_=h.verify_accessibility(focus,observed,authorize=authorize,max_attempts=1)
                final_stage="target"
                if not h._same_native_composer(verified, edit, final, final_edit):
                    raise NamedChatError("hybrid_frame_changed")
                final_stage="focus"
                h._native_composer_focus(focus,final,final_edit,authorize)
                action_attempted=True
                final_stage="button"
                self.send_button.dispatch(focus,final,final_edit,plan,authorize)
            except (NamedChatError,DesktopError,OSError,ValueError):
                print("KAKAO_CURRENT_SEND","action_unconfirmed" if action_attempted else "pre_action_blocked",
                      final_stage,flush=True)
                ledger.change(request_id,"dispatching","dispatch_unknown")
                return {"state":"dispatch_unknown","delivery_verified":False}
            ledger.change(request_id,"dispatching","dispatched_unconfirmed")
            self._recovery_viewers.pop(_viewer_digest(viewer),None)
            if app_binding is not None:
                # Never re-dispatch following an uncertain result. A fresh
                # parent row with exact new text plus the old tail anchor is
                # sufficient to record the visible local outgoing message.
                self._app_confirmations={key:value for key,value in self._app_confirmations.items()
                                         if value[-1]>time.monotonic()}
                if len(self._app_confirmations)<64:
                    self._app_confirmations[request_id]=(focus,_viewer_digest(viewer),_digest(observed),before,
                        tuple(final["native_geometry"]),time.monotonic()+180)
                else:
                    # The current dispatch is already recorded. A full
                    # confirmation cache cannot authorize a replay.
                    pass
                try:
                    time.sleep(.35)
                    after=self._app_tail(focus,final,authorize)
                    if (after and len(after)>=2 and after[-2]==before and
                            hmac.compare_digest(after[-1][0],_digest(observed))):
                        ledger.change(request_id,"dispatched_unconfirmed","outgoing_bubble_verified")
                        self._app_confirmations.pop(request_id,None)
                        return {"state":"outgoing_bubble_verified","delivery_verified":False}
                except (NamedChatError,DesktopError,OSError,ValueError):
                    pass
            return {"state":"dispatched_unconfirmed","delivery_verified":False}
