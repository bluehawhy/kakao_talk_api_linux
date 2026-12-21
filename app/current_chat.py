"""Independent operator actions scoped to the current native Kakao window."""
from __future__ import annotations

from dataclasses import dataclass
import hmac
import time

from app import window_maximize
from app.closed_room_target import shell_identity
from app.desktop_control import DesktopError, _run, desktop_transaction
from app.hybrid_room import _crop, _rect, _same_pixels
from app.internal_draft import DraftRejected, current_focus
from app.internal_self_test import read_focused_draft
from app.internal_room_target import RoomTargetError, open_registered_room
from app.named_chat import NamedChatError
from app.room_send_button import RoomSendButton
from app.web_steps import ChatSteps
from app.visual_composer import VisualComposer, VisualDraft, _digest
from app.window_render import room_render_evidence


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
}


def _read_room_kind(focus):
    try:
        receipt=_run("wine","/opt/kakao/kakao-accessibility.exe","inspect_room_kind",
                     focus.title,timeout=3)
    except (DesktopError,OSError,ValueError):
        return "unknown",None
    return _KIND_RECEIPTS.get(receipt.strip(),("unknown",None))


class CurrentChat:
    def __init__(self, service):
        self.service = service
        self.hybrid = service.hybrid
        self.visual = VisualComposer(self.hybrid)
        self.send_button = RoomSendButton(self.hybrid)
        # Per exact native room/window identity. A None entry means a web
        # paste or dispatch was attempted but there is no consumable proof.
        # Never treat that draft as a manually composed native draft.
        self._drafts = {}
        self._last_open_kind = None

    def focus(self, authorize):
        authorize()
        try:
            focus = current_focus()
        except DraftRejected:
            raise NamedChatError("not_a_chat_window") from None
        self.hybrid._guard_room(focus, authorize)
        return focus

    def _maximize_focus(self, focus, authorize):
        expected = window_maximize.Window(focus.window, focus.pid, focus.process_start, focus.title)
        result=window_maximize.ensure_for_work(authorize, expected)
        self.hybrid._guard_room(focus, authorize)
        return result

    def focus_for_work(self, authorize):
        focus = self.focus(authorize)
        self._maximize_focus(focus, authorize)
        return focus

    @staticmethod
    def _maximize_shell(shell, authorize):
        expected = window_maximize.Window(shell.id, shell.pid, shell.process_start, shell.title)
        window_maximize.ensure_for_work(authorize, expected)

    def kind_for(self,focus):
        observed=self._last_open_kind
        if observed is None or observed[0]!=focus:
            return {"room_kind":"unknown"}
        _,kind,source=observed
        return {"room_kind":kind,**({"room_kind_source":source} if source else {})}

    def _finish_open(self, focus, authorize):
        self.hybrid._guard_room(focus, authorize)
        self._last_open_kind=None
        evidence=room_render_evidence(self.hybrid,focus,authorize)
        recovered=False
        action="not_needed"
        if evidence=="content_unverified":
            try:
                # Recovery only: the normal-size, already painted room does
                # not move. The WM action refuses any other exact window.
                result=self._maximize_focus(focus,authorize)
                action=result.get("state","unverified") if isinstance(result,dict) else "unverified"
            except NamedChatError as exc:
                if exc.code not in {"task_maximize_unconfirmed","task_window_changed"}:
                    raise
                print("KAKAO_RENDER room_maximize_unverified",exc.code,flush=True)
                return {"state":"opened_render_unconfirmed","reason":exc.code,"room_kind":"unknown"}
            time.sleep(.30)
            evidence=room_render_evidence(self.hybrid,focus,authorize)
            recovered=evidence=="rendered"
        print("KAKAO_RENDER room",evidence,"maximize",action,"recovered",recovered,flush=True)
        if evidence!="rendered":
            return {"state":"opened_render_unconfirmed","reason":evidence,"room_kind":"unknown"}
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
        return {"state":"opened",**self.kind_for(focus),
                **({"render_recovered":True} if recovered else {})}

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
                focus = self.hybrid.open(name, authorize=authorize)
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
                self._maximize_shell(shell, authorize)
                _run("wine", "/opt/kakao/kakao-accessibility.exe", "open_selected", "채팅", timeout=8)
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

    def draft(self, text, authorize, *, viewer=None):
        ChatSteps.valid_text(text)
        with desktop_transaction(timeout=5):
            focus = self.focus_for_work(authorize)
            untracked=object()
            prior=self._drafts.get(focus,untracked)
            self._drafts[focus] = None
            try:
                before = self.hybrid.paste(focus, text, authorize=authorize, allow_native_focus=True)
            except NamedChatError as exc:
                if exc.code=="hybrid_composer_not_empty":
                    # This code is emitted before any click or paste. Existing
                    # manual drafts must remain usable when this request did
                    # not attempt any write.
                    if prior is untracked:
                        del self._drafts[focus]
                    else:
                        self._drafts[focus]=prior
                if not viewer or exc.code != "hybrid_composer_unverified":
                    raise
                self._drafts[focus] = self.visual.draft(focus,text,viewer,authorize)
            else:
                self.hybrid.verify(focus, text, authorize=authorize, fallback=before, allow_native_focus=True)
                self._drafts[focus] = NativeDraft(_viewer_digest(viewer),_digest(text),time.monotonic()+180)
            return {"state": "draft_verified"}

    def send(self, request_id, authorize, *, viewer=None):
        """Dispatch once if the active native composer is proven nonempty.

        The web does not transmit draft text here. Compare the native composer
        before dispatch, and never treat a key event as delivery confirmation.
        """
        h = self.hybrid
        ledger = self.service.ledger
        with desktop_transaction(timeout=5):
            authorize()
            previous = ledger.read(request_id)
            if previous is not None:
                return {"state": self.service._visible(previous[1]), "delivery_verified": False}
            focus = self.focus_for_work(authorize)
            proof = self._drafts.get(focus)
            if focus in self._drafts and proof is None:
                print("KAKAO_CURRENT_SEND draft_attempt_unverified",flush=True)
                raise NamedChatError("current_draft_unverified")
            if isinstance(proof,VisualDraft):
                if not viewer:
                    raise NamedChatError("current_draft_unverified")
                reviewed=self.visual.verify(proof,focus,viewer,authorize)
                fingerprint = self.service._fingerprint(focus.title, "current-composer:" + request_id)
                ledger.begin(request_id,fingerprint)
                ledger.change(request_id,"prepared","dispatching")
                self._drafts[focus] = None
                try:
                    self.visual.dispatch(proof,focus,authorize,reviewed=reviewed)
                except (NamedChatError,DesktopError,OSError,ValueError):
                    ledger.change(request_id,"dispatching","dispatch_unknown")
                    return {"state":"dispatch_unknown","delivery_verified":False}
                ledger.change(request_id,"dispatching","dispatched_unconfirmed")
                return {"state":"dispatched_unconfirmed","delivery_verified":False}
            if isinstance(proof,NativeDraft):
                actual=_viewer_digest(viewer)
                if (time.monotonic()>=proof.expires or ((actual is None)!=(proof.viewer is None)) or
                        (actual is not None and not hmac.compare_digest(actual,proof.viewer))):
                    raise NamedChatError("current_draft_unverified")
            data, row, image = h._snapshot_room(focus, authorize, allow_equivalent=True)
            if row[10] & 512 or (not row[10] & 1024 and not isinstance(proof,NativeDraft)):
                raise NamedChatError("current_draft_unverified")
            method=h._click_composer(focus,data,row,image,authorize,allow_native_focus=True)
            focused, live_row, live_image = h._snapshot_room(focus, authorize)
            if ((method!="uia_focus" and not live_row[10] & 131072) or live_row[10]&512 or
                    live_row[1:6] != row[1:6] or
                    focused["bounds"] != data["bounds"] or
                    focused.get("native_geometry") != data.get("native_geometry") or
                    not _same_pixels(image, live_image)):
                raise NamedChatError("current_draft_unverified")
            plan=None
            if isinstance(proof,NativeDraft):
                # Kakao/Wine can expose only a nonempty flag for an otherwise
                # valid Edit. Confirm the exact requested text, not that flag,
                # and verify the same pixels again after clipboard comparison.
                h._guard_composer_geometry(focus,data,authorize)
                if method=="uia_focus":
                    h._native_composer_focus(focus,data,row,authorize)
                try:
                    observed=read_focused_draft(focus)
                except DesktopError:
                    raise NamedChatError("current_draft_unverified") from None
                if not hmac.compare_digest(_digest(observed),proof.digest):
                    raise NamedChatError("current_draft_unverified")
                latest=_crop(h.desktop.screenshot_png(),data["bounds"]).crop(_rect(row))
                if not _same_pixels(image,latest):
                    raise NamedChatError("hybrid_frame_changed")
                plan=self.send_button.plan(focus,data,row,authorize)
            fingerprint = self.service._fingerprint(focus.title, "current-composer:" + request_id)
            ledger.begin(request_id, fingerprint)
            ledger.change(request_id, "prepared", "dispatching")
            if isinstance(proof,NativeDraft):
                self._drafts[focus] = None
            action_attempted=False
            try:
                if isinstance(proof,NativeDraft) and time.monotonic()>=proof.expires:
                    raise NamedChatError("current_draft_unverified")
                h._guard_composer_geometry(focus, data, authorize)
                latest = _crop(h.desktop.screenshot_png(), data["bounds"]).crop(_rect(row))
                if not _same_pixels(image, latest):
                    raise NamedChatError("hybrid_frame_changed")
                h._guard_composer_geometry(focus, data, authorize)
                if plan is not None:
                    # The helper rechecks the exact composer and button in
                    # the same room. Never fall back to Return after trying.
                    action_attempted=True
                    self.send_button.dispatch(focus,data,row,plan,authorize)
                else:
                    if method=="uia_focus":
                        h._native_composer_focus(focus,data,row,authorize)
                    else:
                        h._guard_composer_pointer(focus,data,row)
                    action_attempted=True
                    print("KAKAO_CURRENT_SEND return_attempt",flush=True)
                    h.desktop.press("Return")
                    print("KAKAO_CURRENT_SEND return_dispatched",flush=True)
            except (NamedChatError, DesktopError, OSError, ValueError):
                print("KAKAO_CURRENT_SEND", "action_unconfirmed" if action_attempted else "pre_action_blocked",flush=True)
                ledger.change(request_id, "dispatching", "dispatch_unknown")
                return {"state": "dispatch_unknown", "delivery_verified": False}
            ledger.change(request_id, "dispatching", "dispatched_unconfirmed")
            return {"state": "dispatched_unconfirmed", "delivery_verified": False}
