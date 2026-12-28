"""One authenticated photo, one verified room and at most one attachment attempt."""
from __future__ import annotations

import base64
import hashlib
import secrets
import sqlite3
import shutil
import time
from io import BytesIO
from pathlib import Path
from threading import Timer

from PIL import Image, ImageOps

from app.desktop.desktop_control import DesktopCommandError, DesktopError, _run, desktop_transaction
from app.handler.named_chat import NamedChatError
from app.handler import app_media
from app.handler.internal_room_target import RoomTargetError
from app.history import visible_bubbles

MAX_BYTES = 10 * 1024 * 1024
FORMATS = {"image/png": "PNG", "image/jpeg": "JPEG", "image/webp": "WEBP"}
_FAILURES = (NamedChatError, RoomTargetError, DesktopError, OSError, ValueError)


def decode_photo(payload, mime):
    """Never pass caller-supplied bytes, filenames or metadata to Wine."""
    if not 0 < len(payload) <= MAX_BYTES or mime not in FORMATS:
        raise NamedChatError("photo_invalid", 422)
    try:
        with Image.open(BytesIO(payload), formats=[FORMATS[mime]]) as photo:
            if photo.width * photo.height > 20_000_000 or getattr(photo, "is_animated", False):
                raise ValueError
            photo.thumbnail((2560, 2560), Image.Resampling.LANCZOS)
            pixels = ImageOps.exif_transpose(photo).convert("RGBA")
            clean = Image.new("RGB", pixels.size, "white")
            clean.paste(pixels, mask=pixels.getchannel("A"))
            return clean
    except (OSError, Image.DecompressionBombError, ValueError, SyntaxError, OverflowError):
        raise NamedChatError("photo_invalid", 422) from None


def _sample(image):
    # Only compare the interior; the client draws rounded corners.
    shape = image.width / image.height
    image = image.convert("RGB").resize((20, 20), Image.Resampling.BOX)
    return shape, image.crop((2, 2, 18, 18)).tobytes()


def _matches(item, sample):
    if item.get("status") != "photo" or not item.get("preview_png"):
        return False
    with Image.open(BytesIO(base64.b64decode(item["preview_png"], validate=True))) as image:
        ratio, pixels = _sample(image)
    return (abs(ratio / sample[0] - 1) < .04 and
            sum(abs(a-b) for a, b in zip(pixels, sample[1])) < 12 * len(pixels))


def _anchor(item):
    body = item.get("text") if item.get("status") == "read" else item.get("preview_png")
    if not body or not item.get("timestamp"):
        return None
    return item["status"], item["timestamp"], hashlib.sha256(body.encode()).digest()


class AppPhotos:
    def __init__(self, rooms, current):
        self.rooms = rooms
        self.current = current
        self.service = current.service
        self.ledger = self.service.ledger
        self.pending = {}

    def _tail(self, focus, authorize):
        hybrid = self.current.hybrid
        _, geo = visible_bubbles._owned_geometry(hybrid, focus, authorize)
        result = visible_bubbles.capture_parent_rows(
            hybrid, focus, authorize, geo, time.monotonic()+6,
            read_only_composites=True, include_photos=True)
        if not result:
            return []
        return [item for item in result["items"] if item.get("direction") == "outgoing"]

    def reconcile(self, request_id, authorize, viewer, state):
        # Called under desktop_transaction. A later read can confirm but never replay.
        self.pending = {k:v for k,v in self.pending.items() if v[-1] > time.monotonic()}
        proof = self.pending.get(request_id)
        if not proof or state not in {"dispatch_unknown", "dispatched_unconfirmed"}:
            return state
        owner, focus, anchor, sample, _ = proof
        if owner != viewer or not anchor:
            return state
        try:
            if self.current.focus(authorize) != focus:
                return state
            tail = self._tail(focus, authorize)
            if len(tail)<2 or _anchor(tail[-2])!=anchor or not _matches(tail[-1], sample):
                return state
        except _FAILURES:
            return state
        self.ledger.change(request_id, state, "outgoing_bubble_verified")
        self.pending.pop(request_id, None)
        return "outgoing_bubble_verified"

    def send(self, owner, room_id, request_id, payload, mime, authorize):
        with desktop_transaction(timeout=4):
            authorize()
            previous = self.ledger.read(request_id)
            if previous is not None:
                return self.service._visible(previous[1])
            try:
                focus = self.rooms.guard_room(owner, room_id, authorize)
                image = decode_photo(payload, mime)
                sample = _sample(image)
                fingerprint = self.service._fingerprint("photo:"+focus.title,
                    str(image.size)+":"+hashlib.sha256(image.tobytes()).hexdigest())
                if self.ledger.unresolved_fingerprint(fingerprint):
                    raise NamedChatError("photo_pending")
                before = self._tail(focus, authorize)
                if before and _matches(before[-1], sample):
                    raise NamedChatError("photo_duplicate")
                anchor = _anchor(before[-1]) if before else None
                try:
                    extension = {"image/jpeg":"jpg","image/webp":"webp","image/png":"png"}[mime]
                    app_media.save(payload,"photo."+extension,"upload")
                except (OSError, sqlite3.Error):
                    raise NamedChatError("media_storage_unavailable",503) from None
                self.current.check_attachment(focus, authorize, owner)
                if self.rooms.guard_room(owner, room_id, authorize) != focus:
                    raise NamedChatError("app_room_changed")
            except _FAILURES:
                self.ledger.block_unattempted(request_id)
                raise
            self.ledger.begin(request_id, fingerprint)
            token = secrets.token_hex(16)
            folder = Path("/tmp") / ("kakao-"+token)
            folder.mkdir(mode=0o700)
            # Kakao may read the file asynchronously or show a native confirmation.
            # Retain it only for the brief review window, including timeout cases.
            cleanup = Timer(300, shutil.rmtree, args=(folder,), kwargs={"ignore_errors":True})
            cleanup.daemon = True
            cleanup.start()
            image.save(folder/(token+".png"), format="PNG")
            self.current.hybrid._guard_room(focus, authorize)
            self.ledger.change(request_id, "prepared", "dispatching")
            review = False
            try:
                output = _run("wine", "/opt/kakao/kakao-accessibility.exe",
                              "attach_room_photo", focus.title, token,
                              expected_xid=focus.window, timeout=15).strip()
                review = output == b"photo review"
                state = "dispatched_unconfirmed" if output in {b"photo submitted", b"photo selected"} else "dispatch_unknown"
            except DesktopCommandError as exc:
                # 101/102 return before the file-open button can be touched.
                if exc.returncode in (30, 31, 32, 101, 102):
                    self.ledger.change(request_id, "dispatching", "blocked")
                    cleanup.cancel()
                    shutil.rmtree(folder, ignore_errors=True)
                    raise NamedChatError("photo_picker_unverified" if exc.returncode==102 else "photo_attach_unverified") from None
                state = "dispatch_unknown"
            self.ledger.change(request_id, "dispatching", state)
            self.pending = {k:v for k,v in self.pending.items() if v[-1] > time.monotonic()}
            if len(self.pending)<64:
                self.pending[request_id] = (owner, focus, anchor, sample, time.monotonic()+300)
            if review:
                return "photo_review"
            time.sleep(.45)
            return self.reconcile(request_id, authorize, owner, state)
