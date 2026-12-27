"""Authenticated, narrow numeric-draft QA. Never sends or uses clipboard.

The live gate requires positive empty and exact value observations from a
concrete, stable writer. OCR is independent evidence, not permission to type
or erase. If the provider cannot prove a transition, stop before uncertain
dispatch or leave the test draft for explicit operator review.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from io import BytesIO
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import time

from PIL import Image, ImageOps
from app.desktop.desktop_control import DesktopCommandError, DesktopError, _run, desktop_transaction
from app.handler.internal_draft import _rect_spec, composer_rect
from app.handler.named_chat import NamedChatError
from app.uia import composer_sources


class QaBlocked(DesktopError):
    def __init__(self, code, *, state=None):
        super().__init__(code)
        self.code = code
        self.state = state


class QaNoDispatch(QaBlocked):
    """A native pre-input result explicitly proves no key was attempted."""


class AttemptStore:
    """Private durable no-replay journal; no room names or draft text stored.

    A reserved/uncertain attempt globally blocks more QA until reviewed. This
    survives a container restart. Do not automatically reset uncertain rows.
    """
    def __init__(self, path):
        self.path = Path(path)

    def _connect(self):
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            s = os.fstat(fd)
            if not stat.S_ISREG(s.st_mode) or s.st_uid != os.geteuid() or stat.S_IMODE(s.st_mode) != 0o600:
                raise QaBlocked("qa_journal_unavailable")
        finally:
            os.close(fd)
        db = sqlite3.connect(self.path, timeout=2, isolation_level=None)
        try:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("CREATE TABLE IF NOT EXISTS attempts (id TEXT PRIMARY KEY, state TEXT NOT NULL)")
            return db
        except Exception:
            db.close()
            raise

    def reserve(self, request_id):
        try:
            with closing(self._connect()) as db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute("SELECT 1 FROM attempts WHERE id=?", (request_id,)).fetchone():
                    raise QaBlocked("qa_request_already_used")
                if db.execute("SELECT 1 FROM attempts WHERE state IN ('reserved','needs_review') LIMIT 1").fetchone():
                    raise QaBlocked("qa_prior_attempt_needs_review")
                db.execute("INSERT INTO attempts VALUES (?, 'reserved')", (request_id,))
                db.commit()
        except (OSError, sqlite3.Error):
            raise QaBlocked("qa_journal_unavailable") from None

    def finish(self, request_id, state):
        if state not in {"blocked", "complete", "needs_review"}:
            raise ValueError("invalid QA disposition")
        try:
            with closing(self._connect()) as db:
                if db.execute("UPDATE attempts SET state=? WHERE id=? AND state='reserved'",
                              (state, request_id)).rowcount != 1:
                    raise QaBlocked("qa_journal_unavailable")
        except (OSError, sqlite3.Error):
            raise QaBlocked("qa_journal_unavailable") from None


@dataclass(frozen=True)
class Proof:
    value: str
    uia: str
    send: bool | None
    writer: str | None


_WRITER = re.compile(r"(?:q:[1-9][0-9]{0,9},-?[1-9][0-9]{0,9}|n:[1-9][0-9]{0,19}|u:-?[0-9]{1,11}(?:,-?[0-9]{1,11}){0,31})\Z")
_STATES = {"empty", "exact", "different", "conflict", "unavailable"}
_PREKEY = {30, 31, 32, 90, 92, 95, 96}


def _parse_probe(raw):
    try:
        if len(raw) > 1024:
            raise ValueError
        x = json.loads(raw)
        if (not isinstance(x, dict) or set(x) != {"value_state", "uia_state", "send_button_count", "send_enabled", "writer"} or
            x["value_state"] not in _STATES or x["uia_state"] not in _STATES or type(x["send_button_count"]) is not int or
            not 0 <= x["send_button_count"] <= 64 or
            (x["send_enabled"] is not None and type(x["send_enabled"]) is not bool)):
            raise ValueError
        writer = x["writer"]
        if writer is not None and (not isinstance(writer, str) or not _WRITER.fullmatch(writer)):
            raise ValueError
        return Proof(x["value_state"], x["uia_state"], x["send_enabled"] if x["send_button_count"] == 1 else None, writer)
    except (ValueError, TypeError, KeyError):
        raise QaBlocked("qa_native_receipt_invalid") from None


def _ink(image):
    # Only the exact composer's first line (not history, button, or other Edit)
    # ever goes to this isolated numeric OCR. Gray placeholder is not a digit.
    mask = image.convert("L").point(lambda v: 0 if v < 95 else 255)
    bbox = ImageOps.invert(mask).getbbox()
    # Ignore an isolated caret (thin, taller than the normal number glyph).
    if bbox and bbox[2]-bbox[0] <= 2 and bbox[3]-bbox[1] >= 12:
        bbox = None
    return mask, bbox


def numeric_ocr(image, expected):
    """Compare only the synthetic number; never return or log recognized text."""
    try:
        _, region = _ink(image)
        if not region:
            return "empty"
        if region[2]-region[0] > 120 or region[3]-region[1] > 34:
            return "unverified"
        # Threshold only locates ink. OCR the original antialiased grayscale
        # with one pixel margin; hard binarization erased strokes of e.g. 9.
        l,t,r,b=region
        crop=image.convert("L").crop((max(0,l-1),max(0,t-1),min(image.width,r+1),min(image.height,b+1)))
        crop = ImageOps.expand(crop.resize((crop.width*5, crop.height*5),Image.Resampling.LANCZOS), border=20, fill=255)
        buf = BytesIO()
        crop.save(buf, format="PNG")
        observations = []
        for psm in ("7", "10", "13"):
            r = subprocess.run(["tesseract","stdin","stdout","--psm",psm,"-c",
                                "tessedit_char_whitelist=0123456789"], input=buf.getvalue(),
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3, check=False)
            if r.returncode:
                continue
            val = r.stdout.decode("ascii", "replace").strip()
            if val:
                observations.append(val)
        if observations and all(x == expected for x in observations):
            return "exact"
        return "unverified" if observations else "unavailable"
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return "unavailable"


class LiveBackend:
    def __init__(self, current, active_target, recheck, authorize, invalidate=lambda: None):
        self.current, self.active_target, self.recheck = current, active_target, recheck
        self.authorize, self.invalidate = authorize, invalidate
        self.target = None
        self.rect = None

    def pin(self, name):
        self.authorize()
        target = self.active_target()
        if (target is None or target.scope != "room" or not target.native.foreground or
            target.focus.title != name or self.current.focus(self.authorize) != target.focus):
            raise QaBlocked("qa_exact_room_unverified")
        # Restore only a displaced full-size Wine client, before binding any
        # coordinates. Never project a clipped Edit into a write target.
        from app.desktop.window_maximize import Window, fit_review_window
        f = target.focus
        fitted = fit_review_window(self.authorize, Window(f.window, f.pid, f.process_start, f.title),
                                   target.rect, native_rect=target.native.rect)
        if fitted != target.rect:
            fresh = self.active_target()
            if (fresh is None or fresh.scope != "room" or not fresh.native.foreground or
                    fresh.identity() != target.identity() or fresh.rect != fitted):
                raise QaBlocked("qa_target_changed")
            target = fresh
        self.target = target
        self.guard()
        # A diagnostic can observe unavailable value without using it as a
        # write precondition. No draft strings escape this call.
        diagnostic = composer_sources.inspect(target, self.authorize, self.recheck)
        state = diagnostic.get("value_state", "unavailable")
        if state != "empty":
            raise QaBlocked("qa_empty_value_unverified", state=state)
        if diagnostic.get("send_enabled") is not False or diagnostic.get("send_button_count") != 1:
            raise QaBlocked("qa_empty_button_unverified", state=state)
        rect = diagnostic.get("rect")
        if not isinstance(rect, list) or len(rect) != 4:
            raise QaBlocked("qa_composer_geometry_unverified", state=state)
        self.rect = tuple(rect)
        # Positive empty was proved; a focus change is allowed only through
        # the existing exact native-composer focus verifier, never coordinates.
        h = self.current.hybrid
        data,row,_ = h._snapshot_native_composer(target.focus,self.authorize,require="empty",max_attempts=1)
        if composer_rect(data,row) != self.rect:
            raise QaBlocked("qa_composer_geometry_unverified", state=state)
        h._focus_native_composer(target.focus,data,row,self.authorize)
        self.guard()

    def guard(self):
        if self.target is None:
            raise QaBlocked("qa_exact_room_unverified")
        self.authorize()
        if self.current.focus(self.authorize) != self.target.focus:
            raise QaBlocked("qa_target_changed")
        # Exact XID, native root HWND, native PID/process start, and geometry.
        self.recheck(self.target,self.authorize)
        self.authorize()

    def _native(self, command, number, writer=None, *, timeout=8):
        self.guard()
        payload = str(number) if writer is None else str(number)+"|"+writer
        resp = _run("wine","/opt/kakao/kakao-accessibility.exe", command,self.target.focus.title,
                    _rect_spec(self.rect),expected_xid=self.target.focus.window,
                    input_bytes=payload.encode("ascii"),capture_with_input=True,timeout=timeout)
        self.guard()
        return resp

    def probe(self, number):
        return _parse_probe(self._native("draft_qa_probe",number))

    def type_number(self, number, writer):
        # Prevent a stale ordinary-send receipt for this composer. Nothing
        # from this QA module can create a consumable send proof.
        self.invalidate()
        self.current._drafts[self.target.focus] = None
        try:
            response = self._native("draft_qa_type",number,writer,timeout=8)
        except DesktopCommandError as exc:
            if exc.kind == "exit" and exc.returncode in _PREKEY:
                raise QaNoDispatch("qa_native_input_blocked") from None
            raise QaBlocked("qa_input_dispatch_uncertain") from None
        if response.strip() != b"qa_keys_attempted":
            raise QaBlocked("qa_input_dispatch_uncertain")

    def clear(self, number, writer):
        response = self._native("draft_qa_clear",number,writer)
        if response.strip() != b"qa_clear_attempted":
            raise QaBlocked("qa_cleanup_uncertain")

    def redraw(self, number, writer):
        # No resize, global keys, or focus switch. If a paint cannot be
        # requested, independent capture still has to verify the observation.
        try:
            self._native("draft_qa_redraw",number,writer,timeout=4)
            return True
        except DesktopCommandError:
            self.guard()
            return False

    def capture(self):
        self.guard()
        l,t,r,b = self.rect
        # Small, fully visible first line, including text and caret; no other
        # message content or send control is captured.
        clip = (l+1,t+1,min(l+160,r),min(t+35,b))
        if clip[2]-clip[0] < 80 or clip[3]-clip[1] < 20:
            raise QaBlocked("qa_composer_crop_unverified")
        image,_ = self.current.hybrid.desktop.capture_foreground_region(
            clip,expected_window_id=self.target.focus.window)
        self.guard()
        return image


class DraftQa:
    def __init__(self, store, *, ocr=numeric_ocr, sleep=time.sleep):
        self.store, self.ocr, self.sleep = store, ocr, sleep

    def cycle(self, backend, room, number, request_id):
        if type(number) is not int or not 1 <= number <= 100:
            raise ValueError("invalid numeric QA request")
        result={"state":"blocked","number":number,"uia_before":"not_run","uia_after":"not_run",
                "value_before":"not_run","value_after":"not_run","cleanup_value":"not_run",
                "ocr":"not_run","cleanup_uia":"not_run","cleanup_ocr":"not_run",
                "input_dispatch":"not_attempted","cleanup_verified":False,"send_dispatched":False}
        reserved=False
        attempted=False
        started=time.monotonic()
        try:
            with desktop_transaction(timeout=5):
                backend.pin(room)
                before=backend.probe(number)
                result["uia_before"]=before.uia
                result["value_before"]=before.value
                if before.value!="empty" or before.send is not False or not before.writer:
                    raise QaBlocked("qa_empty_or_targeted_writer_unverified",state=before.value)
                writer=before.writer
                # Also require a current visible empty baseline, but it
                # cannot replace the native value/targeted writer proof.
                if _ink(backend.capture())[1] is not None:
                    raise QaBlocked("qa_initial_frame_not_empty")
                backend.guard()
                # Leave most of the 120-second job budget for exact readback
                # and cleanup; never begin a mutation near the deadline.
                if time.monotonic()-started>30:
                    raise QaBlocked("qa_preflight_budget_exceeded")
                self.store.reserve(request_id)
                reserved=True
                attempted=True
                backend.type_number(number,writer)
                result["input_dispatch"]="keys_attempted"
                after=backend.probe(number)
                result["uia_after"]=after.uia
                result["value_after"]=after.value
                if after.value!="exact" or after.send is not True or after.writer!=writer:
                    raise QaBlocked("qa_exact_test_value_unverified")
                # Independent OCR; failure does not authorize any write, and
                # does not prevent exact, targeted cleanup of our own draft.
                for _ in range(2):
                    backend.redraw(number,writer)
                    self.sleep(.15)
                    result["ocr"]=self.ocr(backend.capture(),str(number))
                    if result["ocr"]=="exact":
                        break
                # Re-prove exact test number and the same writer before
                # clearing. No generic deletion, Ctrl+A or VNC workaround.
                again=backend.probe(number)
                if (again.value!=after.value or again.send!=after.send or again.writer!=after.writer):
                    raise QaBlocked("qa_test_value_changed_before_cleanup")
                backend.clear(number,writer)
                empty=backend.probe(number)
                result["cleanup_uia"]=empty.uia
                result["cleanup_value"]=empty.value
                if empty.value!="empty" or empty.send is not False or empty.writer!=writer:
                    raise QaBlocked("qa_cleanup_value_unverified")
                result["cleanup_verified"]=True
                for _ in range(2):
                    backend.redraw(number,writer)
                    self.sleep(.15)
                    if _ink(backend.capture())[1] is None:
                        result["cleanup_ocr"]="empty"
                        break
                    result["cleanup_ocr"]="unverified"
                self.store.finish(request_id,"complete")
                reserved=False
                result["state"]="complete" if result["cleanup_ocr"]=="empty" else "stopped"
                if result["state"]=="stopped":
                    result["reason"]="qa_cleanup_frame_unverified"
                return result
        except QaNoDispatch as exc:
            attempted=False
            result["reason"]=exc.code
        except QaBlocked as exc:
            result["reason"]=exc.code
            if exc.state is not None and result["uia_before"]=="not_run":
                result["value_before"]=exc.state if exc.state in _STATES else "unavailable"
                result["uia_before"]="unavailable" if exc.state=="unavailable" else "not_run"
        except (DesktopError, NamedChatError, OSError, ValueError):
            result["reason"]="qa_target_or_provider_unavailable"
        except Exception:
            # Includes auth expiry/job deadline. Never replay after a request
            # whose native dispatch could have occurred.
            result["reason"]="qa_operation_unconfirmed"
        if attempted:
            result["state"]="needs_review" if not result["cleanup_verified"] else "stopped"
            if result["input_dispatch"]=="not_attempted":
                result["input_dispatch"]="uncertain"
        if reserved:
            try:
                self.store.finish(request_id,"needs_review" if attempted and not result["cleanup_verified"] else
                                  "complete" if result["cleanup_verified"] else "blocked")
            except QaBlocked:
                result["state"]="needs_review"
                result["reason"]="qa_journal_unavailable"
        return result
