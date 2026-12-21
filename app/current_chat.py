"""Independent operator actions scoped to the current native Kakao window."""
from __future__ import annotations

import time

from app import window_maximize
from app.closed_room_target import shell_identity
from app.desktop_control import DesktopError, _run, desktop_transaction
from app.hybrid_room import _crop, _rect, _same_pixels
from app.internal_draft import DraftRejected, current_focus
from app.internal_room_target import RoomTargetError, open_registered_room
from app.named_chat import NamedChatError
from app.web_steps import ChatSteps
from app.visual_composer import VisualComposer


class CurrentChat:
    def __init__(self, service):
        self.service = service
        self.hybrid = service.hybrid
        self.visual = VisualComposer(self.hybrid)
        self._visual_draft = None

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
        window_maximize.ensure_for_work(authorize, expected)
        self.hybrid._guard_room(focus, authorize)

    def focus_for_work(self, authorize):
        focus = self.focus(authorize)
        self._maximize_focus(focus, authorize)
        return focus

    @staticmethod
    def _maximize_shell(shell, authorize):
        expected = window_maximize.Window(shell.id, shell.pid, shell.process_start, shell.title)
        window_maximize.ensure_for_work(authorize, expected)

    def _finish_open(self, focus, authorize):
        self.hybrid._guard_room(focus, authorize)
        try:
            self._maximize_focus(focus, authorize)
        except NamedChatError as exc:
            if exc.code not in {"task_maximize_unconfirmed", "task_window_changed"}:
                raise
            # The open already happened. Do not treat a later resize failure
            # as a reason to search or open the room a second time.
            return {"state": "opened_not_maximized", "reason": exc.code}
        return {"state": "opened"}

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
                focus = self.hybrid.open(name, authorize=authorize,
                                         before_search=lambda shell: self._maximize_shell(shell, authorize))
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
            self._visual_draft = None
            try:
                before = self.hybrid.paste(focus, text, authorize=authorize)
            except NamedChatError as exc:
                if not viewer or exc.code != "hybrid_composer_unverified":
                    raise
                self._visual_draft = self.visual.draft(focus,text,viewer,authorize)
            else:
                self.hybrid.verify(focus, text, authorize=authorize, fallback=before)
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
            proof = self._visual_draft
            if proof is not None and proof.focus == focus:
                if not viewer:
                    raise NamedChatError("current_draft_unverified")
                self.visual.verify(proof,focus,viewer,authorize)
                fingerprint = self.service._fingerprint(focus.title, "current-composer:" + request_id)
                ledger.begin(request_id,fingerprint)
                ledger.change(request_id,"prepared","dispatching")
                self._visual_draft = None
                try:
                    self.visual.dispatch(proof,focus,authorize)
                except (NamedChatError,DesktopError,OSError,ValueError):
                    ledger.change(request_id,"dispatching","dispatch_unknown")
                    return {"state":"dispatch_unknown","delivery_verified":False}
                ledger.change(request_id,"dispatching","dispatched_unconfirmed")
                return {"state":"dispatched_unconfirmed","delivery_verified":False}
            self._visual_draft = None
            data, row, image = h._snapshot_room(focus, authorize, allow_equivalent=True)
            if not row[10] & 1024 or row[10] & 512:
                raise NamedChatError("current_draft_unverified")
            h._click_composer(focus, data, row, image, authorize)
            focused, live_row, live_image = h._snapshot_room(focus, authorize)
            if (not live_row[10] & 131072 or live_row[1:6] != row[1:6] or
                    focused["bounds"] != data["bounds"] or
                    focused.get("native_geometry") != data.get("native_geometry") or
                    not _same_pixels(image, live_image)):
                raise NamedChatError("current_draft_unverified")
            fingerprint = self.service._fingerprint(focus.title, "current-composer:" + request_id)
            ledger.begin(request_id, fingerprint)
            ledger.change(request_id, "prepared", "dispatching")
            try:
                h._guard_composer_geometry(focus, data, authorize)
                latest = _crop(h.desktop.screenshot_png(), data["bounds"]).crop(_rect(row))
                if not _same_pixels(image, latest):
                    raise NamedChatError("hybrid_frame_changed")
                h._guard_composer_geometry(focus, data, authorize)
                h.desktop.press("Return")
            except (NamedChatError, DesktopError, OSError, ValueError):
                ledger.change(request_id, "dispatching", "dispatch_unknown")
                return {"state": "dispatch_unknown", "delivery_verified": False}
            ledger.change(request_id, "dispatching", "dispatched_unconfirmed")
            return {"state": "dispatched_unconfirmed", "delivery_verified": False}
