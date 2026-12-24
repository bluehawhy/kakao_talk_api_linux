"""Read only the already-visible, unread chat-list preview matching a Wine banner."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from io import BytesIO
import os
import re
import sqlite3
from app.runtime.ocr_policy import ocr_disabled
import time
from typing import Generic, TypeVar

from PIL import Image, ImageOps

from app.history import notice_archive as n
from app.desktop.desktop_control import DesktopControl, DesktopError, _run, desktop_transaction
from app.handler.internal_draft import _LOCAL_DISPLAY, _proc_identity
from app.handler.internal_room_target import _client_ids, _window_title
from app.runtime.operation_log import Event, Outcome, Phase, Reason, Step, conclude, emit, phase, traced
from app.ocr.screen_ocr import _read


@dataclass(frozen=True)
class Candidate:
    window: int
    pid: int
    birth: str
    size: tuple[int, int]
    x: int
    y: int


def _window(window):
    props = _run("xprop", "-id", hex(window), "_NET_WM_PID", timeout=.25).decode()
    owner = n._POPUP_OWNER.search(props)
    if not owner:
        raise DesktopError("missing Wine owner")
    pid = int(owner[1])
    birth = _proc_identity(pid)
    details = _run("xwininfo","-id",hex(window),timeout=.3).decode("ascii",errors="replace")
    if not re.search(r"^\s*Map State: IsViewable\s*$",details,re.M):
        raise DesktopError("window no longer visible")
    geometry = DesktopControl().window_geometry(window)
    return Candidate(window,pid,birth,(geometry["width"],geometry["height"]),geometry["x"],geometry["y"])


def _snapshot(target):
    if _window(target.window) != target:
        raise DesktopError("window changed")
    data = _run("import","-silent","-window",hex(target.window),"png:-",timeout=.65)
    if len(data) > 2_000_000 or _window(target.window) != target:
        raise DesktopError("window changed during capture")
    with Image.open(BytesIO(data)) as image:
        if image.size != target.size:
            raise DesktopError("window size changed")
        return image.convert("RGB")


def capture_banner():
    if not _LOCAL_DISPLAY.fullmatch(os.environ.get("DISPLAY","")):
        return None
    with desktop_transaction(timeout=.25):
        width,height = DesktopControl().screen_size()
        tree = _run("xwininfo","-root","-tree",timeout=.55).decode("utf-8",errors="replace")
        if len(tree)>240_000:
            return None
        ids = tuple(dict.fromkeys(int(xid,16) for xid,w,h in n._POPUP_GEOMETRY.findall(tree) if (w,h)==("200","40")))
        if not ids or len(ids)>8:
            return None
        found = []
        for xid in ids:
            try:
                c = _window(xid)
                if (c.size==(200,40) and abs((c.x+100)-width/2)<=100
                        and 0<=height-(c.y+40)<=50):
                    found.append(c)
            except (DesktopError,OSError,ValueError,UnicodeError,IndexError):
                continue
        if len(found)!=1:
            return None
        target, = found
        return target, _snapshot(target)


def capture_chat_list(banner):
    if not _LOCAL_DISPLAY.fullmatch(os.environ.get("DISPLAY","")):
        return None
    with desktop_transaction(timeout=.25):
        # Verify the banner again. Only a same-process, exact main-window title
        # may supply a list. We never activate it or change any tab.
        if _window(banner.window)!=banner:
            return None
        deadline = time.monotonic()+1.1
        found = []
        for xid in _client_ids(deadline):
            if _window_title(xid,deadline) not in {"카카오톡","KakaoTalk"}:
                continue
            try:
                c = _window(xid)
            except (DesktopError,OSError,ValueError,UnicodeError,IndexError):
                continue
            w,h = c.size
            if (c.pid,c.birth)==(banner.pid,banner.birth) and 280<=w<=620 and 365<=h<=1050:
                found.append(c)
        if len(found)!=1:
            return None
        owner, = found
        pixels = _snapshot(owner)
        if _window(banner.window)!=banner or _window_title(owner.window,time.monotonic()+.45) not in {"카카오톡","KakaoTalk"}:
            return None
        return pixels


def _ocr(image, rect, *, psm, language="kor+eng", seconds=1.7):
    part = ImageOps.autocontrast(ImageOps.grayscale(image.crop(rect)))
    scale = 3 if part.width <= 200 else 2
    part = part.resize((part.width*scale,part.height*scale))
    return _read(part,language=language,psm=psm,origin=rect[:2],scale=(scale,scale),border=10,
                 deadline=time.monotonic()+seconds) or []


def _text(row):
    return n.line(" ".join(w.text for w in sorted(row,key=lambda w:w.x)))


def _safe_label(label):
    return (0<len(label)<=80 and label.isprintable()
            and not any(x in label.casefold() for x in n._RESERVED)
            and "…" not in label and "..." not in label)


def _orange_patch(image, rect, minimum):
    # Mask white glyphs without interpreting or reconstructing the digits.
    # The mask is only a badge check; it must not identify a room or message.
    return sum(1 for r,g,b in image.crop(rect).getdata()
               if r>=185 and 35<=g<=175 and b<=125 and r-g>=55 and r-b>=90)>=minimum



T = TypeVar("T")


@dataclass(frozen=True)
class Observation(Generic[T]):
    """Sensitive OCR value stays in memory; only a fixed reason can be logged."""

    value: T | None = None
    reason: Reason | None = None

def banner_text(image) -> Observation[tuple[str, str]]:
    # The reported Wine 200x40 banner shows an avatar on the left and an
    # orange unread badge on the right; OCR only the intervening title.
    if not _orange_patch(image,(168,4,198,37),26):
        return Observation(reason=Reason.NOTICE_BANNER_BADGE)
    headings = _ocr(image,(40,6,170,34),psm=7)
    if len(headings)!=1 or min(w.confidence for w in headings[0])<70:
        headings = _ocr(image,(39,4,171,36),psm=7,language="eng+kor")
    if len(headings)!=1 or min(w.confidence for w in headings[0])<70:
        return Observation(reason=Reason.NOTICE_BANNER_TITLE)
    label = _text(headings[0])
    if not _safe_label(label):
        return Observation(reason=Reason.NOTICE_BANNER_LABEL)
    # The text of the count is not needed to find the row. Changed banner
    # pixels trigger a new comparison even if the number cannot be read.
    return Observation((label, "badge"))


def _badge(image,y):
    # Right edge of one row only: saturated red/orange unread badge. A
    # monochrome time/counter or the sidebar unread total cannot satisfy this.
    w,h = image.size
    lo,hi = max(0,y-3),min(h,y+49)
    return _orange_patch(image,(int(w*.91),lo,w-2,hi),20)


def list_preview(image, label) -> Observation[str]:
    """Match the existing unread row without selecting it or opening a room."""
    w,h = image.size
    headers = _ocr(image,(int(w*.17),0,int(w*.57),min(76,h)),psm=11)
    if not any(_text(row).rstrip("▼▾").strip()=="채팅" and min(x.confidence for x in row)>=73 for row in headers):
        return Observation(reason=Reason.NOTICE_LIST_HEADER)
    area = _ocr(image,(int(w*.29),min(90,int(h*.15)),int(w*.88),int(h*.88)),psm=11,seconds=3.3)
    rows = sorted((row for row in area if row),key=lambda r:min(x.y for x in r))
    exact = [i for i, row in enumerate(rows) if _text(row) == label]
    if not exact:
        return Observation(reason=Reason.NOTICE_ROOM_MISSING)
    matches = [i for i in exact if min(x.confidence for x in rows[i]) >= 80]
    if not matches:
        return Observation(reason=Reason.NOTICE_ROOM_CONFIDENCE)
    if len(matches) != 1:
        return Observation(reason=Reason.NOTICE_ROOM_AMBIGUOUS)
    i, = matches
    head = rows[i]
    if i+1>=len(rows):
        return Observation(reason=Reason.NOTICE_PREVIEW_MISSING)
    detail = rows[i+1]
    y, next_y = min(x.y for x in head),min(x.y for x in detail)
    if not 10<=next_y-y<=32:
        return Observation(reason=Reason.NOTICE_PREVIEW_LAYOUT)
    if min(x.confidence for x in detail)<70:
        return Observation(reason=Reason.NOTICE_PREVIEW_CONFIDENCE)
    if not _badge(image,y):
        return Observation(reason=Reason.NOTICE_LIST_BADGE)
    # Require the same text inset so the next row or a time label cannot be
    # mistaken for this unread room's preview.
    if abs(min(x.x for x in head)-min(x.x for x in detail))>int(w*.075):
        return Observation(reason=Reason.NOTICE_PREVIEW_LAYOUT)
    preview = _text(detail)
    if not preview or len(preview)>400 or not preview.isprintable() or preview==label:
        return Observation(reason=Reason.NOTICE_PREVIEW_INVALID)
    return Observation(preview)


class PreviewWatch:
    def __init__(self,archive,*,banner=capture_banner,chat_list=capture_chat_list,
                 read_banner=banner_text,read_list=list_preview,clock=time.time):
        self.archive,self.banner,self.chat_list = archive,banner,chat_list
        self.read_banner,self.read_list,self.clock = read_banner,read_list,clock
        self.last_event = None
        self.last_saved = None
        self.last_image = None
        self.last_attempt = None
        self.probe_state = "waiting_banner"
        self.last_reason = None
        self.last_rejected = None
        self.misses = 0

    def _record(self, state, reason: Reason | None = None):
        # Preserve the most recent failure across idle scans. Log state changes
        # only (no heartbeat spam, no recognized text, no per-room keys).
        if (state, reason) != (self.probe_state, self.last_reason):
            if reason is not None:
                emit(Step.NOTICE, Event.REJECTED, reason=reason)
            elif state == "preview_saved":
                emit(Step.NOTICE, Event.SAVED)
            elif state == "duplicate_preview":
                emit(Step.NOTICE, Event.DUPLICATE)
        if reason is not None:
            self.last_rejected = {"reason": reason.value, "at": int(self.clock())}
        self.probe_state, self.last_reason = state, reason

    def _list_observation(self, win, label) -> Observation[str]:
        image = self.chat_list(win)
        if image is None:
            return Observation(reason=Reason.NOTICE_LIST_MISSING)
        return self.read_list(image, label)

    def tick(self):
        if ocr_disabled():
            return
        sample = self.banner()
        if sample is None:
            self.misses += 1
            if self.misses>=2:
                self.last_image = self.last_event = self.last_attempt = None
            self._record("waiting_banner")
            return
        self.misses = 0
        win,pixels=sample
        key=(win,pixels.tobytes())
        # If a list is unavailable, the same banner may be retried later. Don't
        # OCR a repeatedly visible successful or undecodable frame.
        now=self.clock()
        if key==self.last_image or (self.last_attempt and self.last_attempt[0]==key and now-self.last_attempt[1]<7):
            return
        self.last_attempt=(key,now)
        self._process_banner(win, pixels, key)

    @traced(Step.NOTICE)
    def _process_banner(self, win, pixels, key):
        # Idle scans and throttled retries never allocate a trace. Once a
        # banner is attempted, each check explains why it was not archived.
        with phase(Phase.NOTICE_TITLE) as check:
            detected = self.read_banner(pixels)
            event = detected.value
            if event is None:
                self.last_image = key
                check.reject(detected.reason)
                conclude(Outcome.REJECTED)
                self._record("banner_text_unverified", detected.reason)
                return
        if event==self.last_event and event[1]!="badge":
            self.last_image = key
            return
        with phase(Phase.NOTICE_ROW) as check:
            first = self._list_observation(win, event[0])
            a = first.value
            if not a:
                check.reject(first.reason)
                conclude(Outcome.REJECTED)
                self._record("unread_preview_not_visible_or_unverified", first.reason)
                return
        with phase(Phase.NOTICE_RECHECK) as check:
            second = self._list_observation(win, event[0])
            if a != second.value:
                reason = second.reason or Reason.NOTICE_PREVIEW_CHANGED
                check.reject(reason)
                conclude(Outcome.REJECTED)
                self._record("unread_preview_changed", reason)
                return
            # Recheck both pixels and identity so a replaced toast cannot
            # pair a previous heading with the latest visible row.
            final=self.banner()
            if final is None or (final[0],final[1].tobytes())!=key:
                check.reject(Reason.NOTICE_BANNER_CHANGED)
                conclude(Outcome.REJECTED)
                self._record("banner_changed", Reason.NOTICE_BANNER_CHANGED)
                return
        with phase(Phase.NOTICE_STORE):
            # Identical successive previews without a visible new event
            # cannot be reliably distinguished, even across a restart.
            if not self.archive.same_latest(event[0],a):
                self.archive.put(event[0],a)
                self.last_saved=int(self.clock())
                self._record("preview_saved")
            else:
                self._record("duplicate_preview")
        self.last_image,self.last_event = key,event

    def status(self):
        return {"source": "wine_list", "state": self.probe_state,
                "last_saved_at": self.last_saved, "last_rejected": self.last_rejected}

    async def run(self):
        while True:
            try:
                await asyncio.to_thread(self.tick)
            except (DesktopError, OSError, ValueError, sqlite3.Error, IndexError):
                self._record("view_unavailable", Reason.NOTICE_WORKER)
            await asyncio.sleep(1.1)
