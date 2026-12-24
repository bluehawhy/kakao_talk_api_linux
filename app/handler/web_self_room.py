"""Viewer-only enrollment of one operator-confirmed self-chat, never a send API."""
from dataclasses import dataclass
import hashlib
import hmac
from io import BytesIO
from pathlib import Path
import secrets
from threading import Timer
import time

from PIL import Image

from app.handler.closed_room_target import Anchor, ClosedRoomError, ClosedRoomLauncher, Shell, _validated_rect, shell_identity
from app.desktop.desktop_control import DesktopControl, DesktopError, desktop_transaction
from app.handler.internal_room_target import RoomTargetError, _unique_candidate, assert_unique_room


@dataclass(frozen=True)
class Preview:
    owner: bytes
    ticket: bytes
    stage: str
    shell: Shell
    pixels: Image.Image
    until: float
    visual_readback: bool = False


def _hash(text):
    return hashlib.sha256(text.encode()).digest()


class WebSelfRoom:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.launcher = ClosedRoomLauncher(Path("/data/wine/.kakao-web-self-room-v1"))
        self.pending = self.entry = self.ready = self.expiry = self.opened = self.visible = None

    def _drop(self, expected):
        # Discard the only in-memory capture even if the browser walks away.
        try:
            with desktop_transaction(timeout=30):
                if self.pending and self.pending.ticket == expected:
                    self.pending = None
        except DesktopError:
            # Expired evidence is still rejected on its next access.
            pass

    def preview(self, owner, stage, authorize):
        with desktop_transaction(timeout=3):
            authorize()
            png, bounds, context = DesktopControl().capture_foreground_png()
            shell = shell_identity(context[0], focused=True)
            _, _, x, y, w, h = context
            if bounds != (x, y, x + w, y + h) or min(w, h) <= 0 or w * h > 2_500_000:
                raise DesktopError("main window must be fully visible")
            if stage == "result" and (not self.entry or self.entry[0] != _hash(owner) or self.entry[2] != shell):
                raise ClosedRoomError("closed_room_not_enrolled")
            visual_readback = False
            if stage == "result":
                visual_readback = self.launcher.prepare_query(self.entry[1], shell, authorize, visual_preview=True) is True
                # Read the final rendered result, not the pre-input frame.
                time.sleep(.37)
                png, result_bounds, result_context = DesktopControl().capture_foreground_png(expected_window_id=shell.id)
                if result_bounds != bounds or result_context != context:
                    raise ClosedRoomError("search_client_changed")
            with Image.open(BytesIO(png)) as screenshot:
                display = screenshot.crop(bounds).convert("RGB")
            result = BytesIO()
            display.save(result, format="PNG")
            authorize()
            ticket = secrets.token_urlsafe(24)
            self.pending = Preview(_hash(owner), _hash(ticket), stage, shell, display, self.clock() + 180, visual_readback)
            if self.expiry:
                self.expiry.cancel()
            expiry = self.expiry = Timer(180, self._drop, args=(self.pending.ticket,))
            expiry.daemon = True
            expiry.start()
            return ticket, result.getvalue()

    def enroll(self, owner, body, authorize):
        with desktop_transaction(timeout=3):
            authorize()
            pending = self.pending
            if (not pending or pending.stage != body.stage or pending.until <= self.clock() or
                    not hmac.compare_digest(pending.owner, _hash(owner)) or
                    not hmac.compare_digest(pending.ticket, _hash(body.ticket))):
                raise ClosedRoomError("search_control_unverified")
            self.pending = None
            if self.expiry:
                self.expiry.cancel()
            if body.stage == "result" and self.entry != (pending.owner, body.name, pending.shell):
                raise ClosedRoomError("closed_room_not_enrolled")
            x, y, w, h = body.rect
            if min(w, h) <= 0 or x + w > pending.shell.width or y + h > pending.shell.height:
                raise ValueError("area outside capture")
            expected = hashlib.sha256(pending.pixels.crop((x, y, x + w, y + h)).tobytes()).hexdigest()
            if body.stage == "visible":
                _validated_rect(pending.shell, body.rect, body.point, result=True)
                anchor = Anchor(body.rect, body.point, expected)
                actual, _ = self.launcher.gui.snapshot(pending.shell, anchor)
                if actual != expected:
                    raise ClosedRoomError("search_results_changed")
                self.ready = self.opened = None
                self.visible = (pending.owner, body.name, pending.shell, anchor, self.clock() + 180)
                return
            self.launcher.enroll(body.stage, body.name, pending.shell, body.rect, body.point, body.clicks,
                                 expected_digest=expected, visual_readback=pending.visual_readback)
            if body.stage == "entry":
                self.ready = self.opened = self.visible = None
                self.entry = pending.owner, body.name, pending.shell
            else:
                self.ready = self.entry
                self.entry = None

    def open(self, owner, authorize):
        with desktop_transaction(timeout=3):
            authorize()
            target = self.visible or self.ready
            if not target or not hmac.compare_digest(target[0], _hash(owner)):
                raise ClosedRoomError("closed_room_not_enrolled")
            if self.visible and self.visible[4] <= self.clock():
                self.visible = None
                raise ClosedRoomError("closed_room_not_enrolled")
            _, name, shell = target[:3]
            self.launcher.gui.guard(shell, focused=False)
            self.opened = None
            try:
                _unique_candidate(name)
            except RoomTargetError as exc:
                if exc.code != "room_not_found":
                    raise
            else:
                raise ClosedRoomError("close_self_chat_first")
            if self.visible:
                # The independently approved visible panel is one-use.
                anchor = self.visible[3]
                self.visible = None
                focus = self.launcher.open_visible(name, shell, anchor, authorize=authorize)
            else:
                focus = self.launcher.open(name, authorize=authorize)
            if (focus.pid, focus.process_start) != (shell.pid, shell.process_start):
                raise ClosedRoomError("closed_room_open_unconfirmed")
            authorize()
            self.opened = _hash(owner), name, focus

    def assert_opened(self, owner):
        with desktop_transaction(timeout=3):
            if not self.opened or not hmac.compare_digest(self.opened[0], _hash(owner)):
                raise ClosedRoomError("closed_room_open_unconfirmed")
            _, name, focus = self.opened
            assert_unique_room(name, focus)
