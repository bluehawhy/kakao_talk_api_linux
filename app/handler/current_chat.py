"""Independent operator actions scoped to the current native Kakao window."""
from __future__ import annotations

from dataclasses import dataclass
import hmac
import re
import time

from app.history import visible_bubbles
from app.desktop import window_maximize
from app.handler.closed_room_target import shell_identity
from app.desktop.desktop_control import DesktopError, _run, desktop_transaction
from app.handler.hybrid_room import _crop, _rect, _same_pixels
from app.handler.internal_draft import DraftRejected, current_focus, paste_draft
from app.selftest.internal_self_test import read_focused_draft
from app.handler.internal_room_target import RoomTargetError, open_registered_room
from app.handler.named_chat import NamedChatError
from app.handler.room_send_button import RoomSendButton
from app.handler.web_steps import ChatSteps
from app.handler.visual_composer import _digest
from app.desktop.window_render import recover_room, room_render_evidence


@dataclass(frozen=True)
class NativeDraft:
    viewer: bytes | None
    digest: bytes
    expires: float


def _viewer_digest(viewer):
    return None if viewer is None else _digest(viewer)


_KIND_RECEIPTS = {
    b"one_to_one uia_type": ("one_to_one","uia_type"),
    b"group uia_type": ("group","uia_type"),
    b"group uia_member_count": ("group","uia_member_count"),
    b"self uia_type": ("self","uia_type"),
    b"one_to_one msaa_type": ("one_to_one","msaa_type"),
    b"group msaa_type": ("group","msaa_type"),
    b"self msaa_type": ("self","msaa_type"),
}


def _read_room_kind(focus):
    try:
        receipt=_run("wine","/opt/kakao/kakao-accessibility.exe","inspect_room_kind",
                     focus.title,timeout=3,expected_xid=focus.window)
    except (DesktopError,OSError,ValueError):
        return "unknown",None
    lines=receipt.strip().splitlines()
    if len(lines)==2 and re.fullmatch(rb"room_kind_meta(?: [0-9]{1,5}){6}(?:(?: [0-9]{1,5}){2})?",lines[1]):
        print("KAKAO_ROOM_KIND_META",lines[1].decode("ascii"),flush=True)
    elif len(lines)!=1:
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
        # paste or dispatch was attempted but there is no consumable proof.
        # Never treat that draft as a manually composed native draft.
        self._drafts = {}
        self._last_open_kind = None
        self._last_verified_open_focus = None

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

    def _finish_open(self, focus, authorize):
        self.hybrid._guard_room(focus, authorize)
        # The exact title/unique foreground was proved by the existing Open
        # workflow before any redraw. UIA room Name alone cannot prove a
        # nonreserved Kakao popup is a real opened chat.
        self._last_verified_open_focus=focus
        self._last_open_kind=None
        redraw=visible_bubbles.redraw_after_open(self.hybrid,focus,authorize)
        if redraw["reason"]!="detected_shapes" or redraw.get("count",0)<=0:
            return {"state":"opened_render_unconfirmed","reason":redraw["reason"],
                    "room_kind":"unknown","redraw":redraw}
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
        if not name or len(name) > 120 or name.strip() != name or not name.isprintable():
            raise NamedChatError("invalid_chat_request", 422)
        with desktop_transaction(timeout=5):
            authorize()
            try:
                focus = open_registered_room(name)
            except RoomTargetError as exc:
                if exc.code != "room_not_found":
                    raise
                focus = self.hybrid.open_uia(name, authorize=authorize)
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
        ChatSteps.valid_text(text)
        with desktop_transaction(timeout=5):
            focus=self.focus(authorize)
            if expected_focus is not None and focus!=expected_focus:
                raise NamedChatError("strict_direct_room_changed")
            untracked=object()
            prior=self._drafts.get(focus,untracked)
            self._drafts[focus]=None
            try:
                self.hybrid.paste_accessibility(focus,text,authorize=authorize,allow_native_focus=True)
            except NamedChatError as exc:
                if exc.code=="hybrid_composer_not_empty":
                    if prior is untracked:
                        del self._drafts[focus]
                    else:
                        self._drafts[focus]=prior
                raise
            self.hybrid.verify_accessibility(focus,text,authorize=authorize)
            self._drafts[focus]=NativeDraft(_viewer_digest(viewer),_digest(text),time.monotonic()+180)
            return {"state":"draft_verified"}

    def draft_focused(self,text,authorize,*,viewer,expected_focus):
        """Developer input only: never move focus, resize, select or send."""
        ChatSteps.valid_text(text)
        with desktop_transaction(timeout=5):
            focus=self.focus(authorize)
            if focus!=expected_focus:
                raise NamedChatError("strict_direct_room_changed")
            h=self.hybrid
            data,row,image=h._snapshot_room(focus,authorize,allow_render_recovery=False,native_timeout=4)
            if row[10]&1024:
                raise NamedChatError("hybrid_composer_not_empty")
            if not row[10]&512:
                raise NamedChatError("hybrid_composer_unverified")
            def checked():
                try:
                    h._native_composer_focus(focus,data,row,authorize,native_timeout=3)
                    now=_crop(h.desktop.screenshot_png(),data["bounds"]).crop(_rect(row))
                    if not _same_pixels(image,now):
                        raise NamedChatError("input_composer_focus_unverified")
                    h._guard_composer_geometry(focus,data,authorize)
                except (NamedChatError,DesktopError,OSError,ValueError):
                    raise NamedChatError("input_composer_focus_unverified") from None
            checked()
            def reserve():
                # Reprove same exact native composer immediately before the
                # single paste. A rejected guard leaves prior draft intact.
                checked()
                self._drafts[focus]=None
            untracked=object()
            prior=self._drafts.get(focus,untracked)
            try:
                paste_draft(text,window_id=focus.window,expected_title=focus.title,before_dispatch=reserve)
            except DraftRejected:
                # A lease/focus rejection before key dispatch preserves the
                # existing draft ledger; ambiguous key errors use another type.
                if prior is untracked:
                    self._drafts.pop(focus,None)
                else:
                    self._drafts[focus]=prior
                raise NamedChatError("input_clipboard_unverified") from None
            try:
                after,edit,pixels=h._snapshot_room(focus,authorize,text,allow_render_recovery=False,native_timeout=4)
            except (NamedChatError,DesktopError,OSError,ValueError):
                raise NamedChatError("hybrid_draft_unverified") from None
            if (tuple(after["bounds"])!=tuple(data["bounds"]) or
                    tuple(after["native_geometry"])!=tuple(data["native_geometry"]) or
                    tuple(edit[1:6])!=tuple(row[1:6])):
                raise NamedChatError("hybrid_draft_unverified")
            try:
                h._native_composer_focus(focus,after,edit,authorize,native_timeout=3)
            except (NamedChatError,DesktopError,OSError,ValueError):
                raise NamedChatError("hybrid_draft_unverified") from None
            if not edit[10]&16384:
                raise NamedChatError("hybrid_draft_unverified")
            try:
                h._guard_composer_geometry(focus,after,authorize)
            except (NamedChatError,DesktopError,OSError,ValueError):
                raise NamedChatError("hybrid_draft_unverified") from None
            self._drafts[focus]=NativeDraft(_viewer_digest(viewer),_digest(text),time.monotonic()+180)
            return {"state":"draft_verified"}

    def send(self, request_id, authorize, *, viewer=None, ticket_binding=None):
        """Dispatch an exact native composer once; no visual or OCR fallback."""
        h=self.hybrid
        ledger=self.service.ledger
        with desktop_transaction(timeout=5):
            authorize()
            previous=ledger.read(request_id)
            if previous is not None:
                return {"state":self.service._visible(previous[1]),"delivery_verified":False}
            required_focus,required_digest,bound_fingerprint=(None,None,None) if ticket_binding is None else ticket_binding
            focus=self.focus(authorize)
            if required_focus is not None and focus!=required_focus:
                raise NamedChatError("strict_direct_room_changed")
            proof=self._drafts.get(focus)
            if ticket_binding is not None and (
                    required_focus is None or not isinstance(proof,NativeDraft) or
                    not hmac.compare_digest(proof.digest,required_digest) or not _is_direct_kind(focus)):
                raise NamedChatError("strict_direct_draft_unverified")
            if focus in self._drafts and not isinstance(proof,NativeDraft):
                raise NamedChatError("current_draft_unverified")
            if isinstance(proof,NativeDraft):
                actual=_viewer_digest(viewer)
                if (time.monotonic()>=proof.expires or ((actual is None)!=(proof.viewer is None)) or
                        (actual is not None and not hmac.compare_digest(actual,proof.viewer))):
                    raise NamedChatError("current_draft_unverified")
            data,row,_=h._snapshot_native_composer(focus,authorize)
            if row[10]&512 or (not row[10]&1024 and not isinstance(proof,NativeDraft)):
                raise NamedChatError("current_draft_unverified")
            try:
                h._focus_native_composer(focus,data,row,authorize)
                # Clipboard retrieves a candidate string; it is not proof.
                # Fresh exact UIA/MSAA value must independently match it.
                observed=read_focused_draft(focus)
                ChatSteps.valid_text(observed)
                if isinstance(proof,NativeDraft) and not hmac.compare_digest(_digest(observed),proof.digest):
                    raise NamedChatError("current_draft_unverified")
                verified,edit,_=h.verify_accessibility(focus,observed,authorize=authorize,max_attempts=1)
            except (DesktopError,NamedChatError):
                raise NamedChatError("current_draft_unverified") from None
            if (edit[1:6]!=row[1:6] or verified["bounds"]!=data["bounds"] or
                    verified["native_geometry"]!=data["native_geometry"]):
                raise NamedChatError("current_draft_unverified")
            plan=self.send_button.plan(focus,verified,edit,authorize,uia_only=True)
            fingerprint=bound_fingerprint or self.service._fingerprint(focus.title,"current-composer:"+request_id)
            ledger.begin(request_id,fingerprint)
            ledger.change(request_id,"prepared","dispatching")
            self._drafts[focus]=None
            action_attempted=False
            try:
                if isinstance(proof,NativeDraft) and time.monotonic()>=proof.expires:
                    raise NamedChatError("current_draft_unverified")
                # The current exact native value must still match immediately
                # before the one allowed Invoke. No unknown text or repeat Send.
                final,final_edit,_=h.verify_accessibility(focus,observed,authorize=authorize,max_attempts=1)
                if (final_edit[1:6]!=edit[1:6] or final["bounds"]!=verified["bounds"] or
                        final["native_geometry"]!=verified["native_geometry"]):
                    raise NamedChatError("hybrid_frame_changed")
                h._native_composer_focus(focus,final,final_edit,authorize)
                action_attempted=True
                self.send_button.dispatch(focus,final,final_edit,plan,authorize)
            except (NamedChatError,DesktopError,OSError,ValueError):
                print("KAKAO_CURRENT_SEND","action_unconfirmed" if action_attempted else "pre_action_blocked",flush=True)
                ledger.change(request_id,"dispatching","dispatch_unknown")
                return {"state":"dispatch_unknown","delivery_verified":False}
            ledger.change(request_id,"dispatching","dispatched_unconfirmed")
            return {"state":"dispatched_unconfirmed","delivery_verified":False}
