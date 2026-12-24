"""Passive archival of explicitly enrolled PC notification previews only."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from io import BytesIO
import json
import os
import re
import sqlite3
import stat
import tempfile
from app.runtime.ocr_policy import ocr_disabled
import time
from pathlib import Path

from PIL import Image, ImageOps

from app.desktop.desktop_control import DesktopControl, DesktopError, _run, desktop_transaction
from app.handler.internal_draft import _LOCAL_DISPLAY, _proc_identity
from app.ocr.screen_ocr import _read

DIRECTORY = Path("/data/wine/.kakao-notices-v1")
RETENTION = 7 * 86400
MAX_ROWS = 5000
MAX_CANDIDATES = 8
_RESERVED = ("로그인", "login", "보안", "인증", "verification", "설치", "setup", "업데이트", "update")


def line(value: str) -> str:
    return " ".join(value.split())


@dataclass(frozen=True)
class Config:
    title: str
    wm_class: tuple[str, str]
    size: tuple[int, int]
    rooms: frozenset[str] | None

    def accepts(self, heading: str) -> bool:
        return bool(heading and len(heading) <= 80 and heading.isprintable()
                    and not any(word in heading.casefold() for word in _RESERVED)
                    and (self.rooms is None or heading in self.rooms))

    @classmethod
    def from_env(cls, env=None):
        env = os.environ if env is None else env
        if env.get("KAKAO_NOTICE_ARCHIVE_ENABLED") != "1":
            return None
        data = json.loads(env.get("KAKAO_NOTICE_PROFILE", "null"))
        if not isinstance(data, dict) or set(data) != {"title", "wm_class", "size", "rooms"}:
            raise ValueError("notification profile required")
        title, wc, size, rooms = (data[k] for k in ("title", "wm_class", "size", "rooms"))
        def text(s, max_len):
            return isinstance(s, str) and bool(s) and len(s) <= max_len and s.isprintable()
        if (not isinstance(title, str) or len(title) > 100 or (title and not title.isprintable()) or
                not isinstance(wc, list) or len(wc) != 2 or not all(text(x, 80) and re.fullmatch(r"[A-Za-z0-9_. -]+",x) for x in wc) or
                not isinstance(size, list) or len(size) != 2 or not all(type(v) is int for v in size) or
                not 120 <= size[0] <= 560 or not 36 <= size[1] <= 220 or
                not isinstance(rooms, list) or len(rooms) > 10 or
                (not rooms and env.get("KAKAO_NOTICE_ALL_CHATS") != "1") or
                not all(text(x, 80) and line(x) == x for x in rooms) or
                title.casefold() in {"카카오톡", "kakaotalk"} or
                any(word in value.casefold() for word in _RESERVED for value in [title,*rooms])):
            raise ValueError("invalid notification profile")
        return cls(title, tuple(wc), tuple(size), frozenset(rooms) if rooms else None)


@dataclass(frozen=True)
class Window:
    xid: int
    pid: int
    birth: str
    w: int
    h: int


def windows(config: Config) -> list[Window]:
    if not _LOCAL_DISPLAY.fullmatch(os.environ.get("DISPLAY", "")):
        raise DesktopError("local display unavailable")
    # Search read-only; do not activate or send any event. Escaped exact title,
    # followed by exact window metadata and the same-UID Kakao executable.
    query = "^" + re.escape(config.title) + "$"
    try:
        raw = _run("xdotool", "search", "--onlyvisible", "--limit", str(MAX_CANDIDATES + 1),
                   "--all", "--name", query, "--class", "^" + re.escape(config.wm_class[1]) + "$", timeout=.5)
    except DesktopError:
        return []
    ids = raw.decode("ascii").split()
    if len(ids) > MAX_CANDIDATES or not all(v.isascii() and v.isdecimal() for v in ids):
        return []
    return [w for v in dict.fromkeys(ids) if (w := identify(int(v), config)) is not None]


def identify(xid: int, config: Config) -> Window | None:
    try:
        args = ("-id", hex(xid))
        title = _run("xdotool", "getwindowname", str(xid), timeout=.4).decode().removesuffix("\n")
        props = _run("xprop", *args, "WM_CLASS", "_NET_WM_PID", "_NET_WM_WINDOW_TYPE", timeout=.4).decode()
        cl = re.search(r'^WM_CLASS\(STRING\) = "([^"\\]+)", "([^"\\]+)"$', props, re.M)
        pid = re.search(r"^_NET_WM_PID\(CARDINAL\) = ([1-9][0-9]*)$", props, re.M)
        if (title != config.title or not cl or cl.groups() != config.wm_class or not pid or
                not re.search(r"^_NET_WM_WINDOW_TYPE\(ATOM\) = _NET_WM_WINDOW_TYPE_NOTIFICATION$", props, re.M)):
            return None
        proc = int(pid[1])
        begin = _proc_identity(proc)
        state = _run("xwininfo", *args, timeout=.4).decode("ascii", errors="replace")
        if not re.search(r"^\s*Map State: IsViewable\s*$", state, re.M):
            return None
        geo = DesktopControl().window_geometry(xid)
        if (geo["width"],geo["height"]) != config.size:
            return None
        return Window(xid, proc, begin, geo["width"],geo["height"])
    except (DesktopError, OSError, UnicodeError, ValueError, IndexError):
        return None


def probe_native_windows():
    """Read metadata only. No pixels, OCR, activation, or persistent writes."""
    if not _LOCAL_DISPLAY.fullmatch(os.environ.get("DISPLAY","")):
        return []
    # Windows tagged as notifications by the X11 window manager only. Search
    # visible top-level candidates; verify owner, process, type and geometry.
    try:
        ids = _run("xdotool","search","--onlyvisible","--maxdepth","3","--limit","65","--name",".*",timeout=.6).decode("ascii").split()
    except (DesktopError, UnicodeError):
        return []
    if len(ids) > 64 or not all(v.isascii() and v.isdecimal() for v in ids):
        return []
    found = []
    deadline = time.monotonic() + .7
    for xid in dict.fromkeys(ids):
        if time.monotonic() > deadline:
            break
        try:
            win = int(xid)
            props = _run("xprop","-id",hex(win),"WM_CLASS","_NET_WM_WINDOW_TYPE",timeout=.18).decode()
            if not re.search(r"^_NET_WM_WINDOW_TYPE\(ATOM\) = _NET_WM_WINDOW_TYPE_NOTIFICATION$",props,re.M):
                continue
            match = re.search(r'^WM_CLASS\(STRING\) = "([A-Za-z0-9_. -]{1,80})", "([A-Za-z0-9_. -]{1,80})"$',props,re.M)
            if not match:
                continue
            title = _run("xdotool","getwindowname",xid,timeout=.25).decode().removesuffix("\n")
            if (len(title)>100 or (title and not title.isprintable()) or
                title.casefold() in {"카카오톡","kakaotalk"} or
                any(term in title.casefold() for term in _RESERVED)):
                continue
            geo = DesktopControl().window_geometry(win)
            size = geo["width"],geo["height"]
            if not (120<=size[0]<=560 and 36<=size[1]<=220):
                continue
            candidate = Config(title,match.groups(),size,frozenset())
            if identify(win,candidate) is not None:
                found.append({"title":title,"wm_class":list(candidate.wm_class),"size":list(size)})
        except (DesktopError,OSError,ValueError,UnicodeError):
            continue
    return found[:4]


def capture(window: Window, config: Config) -> Image.Image:
    # Capture this window ID only, never a whole desktop or a foreground chat.
    # ImageMagick is invoked without a shell, with a bounded verified XID.
    with desktop_transaction(timeout=.3):
        if identify(window.xid, config) != window:
            raise DesktopError("notification changed")
        png = _run("import", "-silent", "-window", hex(window.xid), "png:-", timeout=.7)
        if identify(window.xid, config) != window or len(png) > 900_000:
            raise DesktopError("notification changed")
        with Image.open(BytesIO(png)) as image:
            if image.size != (window.w, window.h):
                raise DesktopError("notification capture size changed")
            return image.convert("RGB")


def recognize(image: Image.Image, config: Config):
    # Line 1 must match the exact opted-in heading; store only visible preview
    # lines, never reconstruct missing characters or use fuzzy room matching.
    enlarged = ImageOps.autocontrast(ImageOps.grayscale(image)).resize((image.width * 2,image.height * 2))
    rows = _read(enlarged,language="kor+eng",psm=6,origin=(0,0),scale=(2,2),border=16,
                 deadline=time.monotonic()+2.5)
    if not rows or len(rows) < 2 or len(rows) > 6:
        return None
    words = [sorted(r,key=lambda w:w.x) for r in rows]
    words.sort(key=lambda r:min(w.y for w in r))
    heading = line(" ".join(w.text for w in words[0]))
    if not config.accepts(heading) or min(w.confidence for w in words[0]) < 82:
        return None
    parts = [line(" ".join(w.text for w in row)) for row in words[1:]]
    preview = "\n".join(parts)
    if not preview.strip() or len(preview) > 400 or any(not ch.isprintable() and ch != "\n" for ch in preview):
        return None
    return heading, preview


class Archive:
    def __init__(self, directory=DIRECTORY, clock=time.time):
        self.directory, self.clock = Path(directory), clock
        self.path = self.directory / "previews.sqlite3"

    def connect(self):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        st = self.directory.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) != 0o700:
            raise OSError("invalid archive directory")
        fd = os.open(self.path, os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_RDWR, 0o600)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) != 0o600:
                raise OSError("invalid archive file")
        finally:
            os.close(fd)
        db = sqlite3.connect(self.path, timeout=1.0)
        try:
            db.execute("PRAGMA secure_delete=ON")
            db.execute("CREATE TABLE IF NOT EXISTS previews (id INTEGER PRIMARY KEY, observed_at INTEGER NOT NULL, label TEXT NOT NULL, preview TEXT NOT NULL)")
            return db
        except Exception:
            db.close()
            raise

    def put(self, heading, text):
        db = self.connect()
        try:
            with db:
                db.execute("INSERT INTO previews(observed_at,label,preview) VALUES(?,?,?)", (int(self.clock()),heading,text))
                self._purge(db)
        finally:
            db.close()

    def _purge(self, db):
        db.execute("DELETE FROM previews WHERE observed_at <= ?", (int(self.clock()-RETENTION),))
        db.execute("DELETE FROM previews WHERE id IN (SELECT id FROM previews ORDER BY id DESC LIMIT -1 OFFSET ?)", (MAX_ROWS,))

    def prune(self):
        if not self.path.is_file():
            return
        db = self.connect()
        try:
            with db:
                self._purge(db)
        finally:
            db.close()

    def same_latest(self, label, preview):
        if not self.path.is_file():
            return False
        db = self.connect()
        try:
            with db:
                row = db.execute(
                    "SELECT preview FROM previews WHERE label=? AND observed_at>? ORDER BY id DESC LIMIT 1",
                    (label,int(self.clock()-RETENTION)),
                ).fetchone()
            return bool(row and row[0] == preview)
        finally:
            db.close()

    def latest(self, rooms):
        if rooms == frozenset() or not self.path.is_file():
            return []
        db = self.connect()
        try:
            with db:
                self._purge(db)
                where = "" if rooms is None else " WHERE label IN (" + ",".join("?" for _ in rooms) + ")"
                return [{"observed_at":ts,"label":name,"preview":body} for ts,name,body in db.execute(
                    "SELECT observed_at,label,preview FROM previews" + where + " ORDER BY id DESC LIMIT 30",
                    () if rooms is None else tuple(rooms))]
        finally:
            db.close()


class Collector:
    def __init__(self, config, store, list_windows=windows, snapshot=capture, ocr=recognize):
        self.config,self.store = config,store
        self.list_windows,self.snapshot,self.ocr = list_windows,snapshot,ocr
        self.last = {}
        self.misses = {}

    def tick(self):
        with desktop_transaction(timeout=.2):
            active = self.list_windows(self.config)
        next_visible = {}
        for item in active[:MAX_CANDIDATES]:
            pixels, previous = self.last.get(item, (None,None))
            try:
                image = self.snapshot(item,self.config)
                data = image.tobytes()
                if data != pixels:
                    candidate = self.ocr(image,self.config)
                    if candidate and self.config.accepts(candidate[0]) and candidate != previous:
                        self.store.put(*candidate)
                        previous = candidate
                    pixels = data
            except (DesktopError, OSError, sqlite3.Error, ValueError):
                pass
            next_visible[item] = (pixels,previous)
        # A single missed poll (for example a compositor transition) is not
        # enough to count the same still-visible toast as a second event.
        for item in self.last.keys() - next_visible.keys():
            if self.misses.get(item, 0) == 0:
                next_visible[item] = self.last[item]
                self.misses[item] = 1
            else:
                self.misses.pop(item, None)
        for item in active:
            self.misses.pop(item, None)
        self.last = next_visible


async def collect(config, archive):
    worker = Collector(config,archive) if config and not ocr_disabled() else None
    next_prune = 0
    while True:
        try:
            if time.monotonic() >= next_prune:
                await asyncio.to_thread(archive.prune)
                next_prune = time.monotonic() + 600
            if worker:
                await asyncio.to_thread(worker.tick)
        except (DesktopError, OSError, sqlite3.Error, ValueError):
            # Do not log OCR, preview text, display metadata or room names.
            pass
        await asyncio.sleep(.65 if worker else 60)


_POPUP_GEOMETRY = re.compile(r"^ {5,16}(0x[0-9a-f]+) .*? (\d+)x(\d+)[+-]\d+[+-]\d+", re.M)
_POPUP_OWNER = re.compile(r"^_NET_WM_PID\(CARDINAL\) = ([1-9][0-9]*)$", re.M)
_POPUP_TYPE = re.compile(r"^_NET_WM_WINDOW_TYPE\(ATOM\) = ([A-Z0-9_ ,]+)$", re.M)
_POPUP_UID_CLASSES = {"kakaotalk", "kakaotalk.exe", "kakaotalkui", "kakaotalkui.exe"}
_DIAG_STATUS = {"verified", "wine_type_missing", "wine_type_other", "owner_unverified", "native_gate_rejected"}
_DIAG_FILE = DIRECTORY / "watch-diagnostics.json"


def popup_diagnostics():
    """Classify small visible Wine windows without saving a title or pixels."""
    if not _LOCAL_DISPLAY.fullmatch(os.environ.get("DISPLAY","")):
        return []
    tree = _run("xwininfo", "-root", "-tree", timeout=.65).decode("utf-8", errors="replace")
    if len(tree) > 240_000:
        return []
    results = []
    deadline = time.monotonic() + .8
    seen = set()
    for xid, w, h in _POPUP_GEOMETRY.findall(tree):
        if time.monotonic() >= deadline or len(seen) >= 16:
            break
        if not (112 <= int(w) <= 560 and 18 <= int(h) <= 220) or xid in seen:
            continue
        seen.add(xid)
        try:
            props = _run("xprop","-id",xid,"WM_CLASS","_NET_WM_PID","_NET_WM_WINDOW_TYPE",timeout=.2).decode()
            pid = _POPUP_OWNER.search(props)
            cls = re.search(r'^WM_CLASS\(STRING\) = "([^"\\]+)", "([^"\\]+)"$', props, re.M)
            kind = _POPUP_TYPE.search(props)
            if not pid and not (cls and any(label.casefold() in _POPUP_UID_CLASSES for label in cls.groups())):
                continue
            if pid:
                try:
                    _proc_identity(int(pid[1]))
                except (DesktopError, OSError, ValueError, IndexError):
                    continue
            details = _run("xwininfo","-id",xid,timeout=.2).decode("ascii",errors="replace")
            if not re.search(r"^\s*Map State: IsViewable\s*$",details,re.M):
                continue
            override = bool(re.search(r"^\s*Override Redirect State: yes\s*$",details,re.M|re.I))
            if not pid:
                reason = "owner_unverified"
            elif not kind:
                reason = "wine_type_missing"
            elif kind[1] != "_NET_WM_WINDOW_TYPE_NOTIFICATION":
                reason = "wine_type_other"
            else:
                # This path must not turn a candidate into a verified
                # notification. The existing native probe owns that decision.
                reason = "native_gate_rejected"
            results.append({"reason":reason,"size":[int(w),int(h)],"override_redirect":override,
                            "owned":bool(pid)})
        except (DesktopError, OSError, ValueError, UnicodeError):
            continue
    return results[:6]


def _diag_read(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd,"rb") as source:
            st = os.fstat(source.fileno())
            if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid()
                    or stat.S_IMODE(st.st_mode) != 0o600 or st.st_size > 4096):
                return None
            item = json.load(source)
        if (type(item) is not dict or type(item.get("at")) is not int
                or not 0 <= time.time() - item["at"] <= RETENTION
                or type(item.get("candidates")) is not list):
            return None
        rows = []
        for row in item["candidates"][:6]:
            if not isinstance(row,dict):
                continue
            size = row.get("size")
            if (row.get("reason") in _DIAG_STATUS and isinstance(size,list)
                    and len(size) == 2 and all(type(v) is int and 0 < v <= 600 for v in size)):
                rows.append({"reason":row["reason"],"size":size,
                             "owned":row.get("owned") is True,"override_redirect":row.get("override_redirect") is True})
        return {"at":item["at"],"candidates":rows}
    except (OSError,TypeError,ValueError):
        return None


def _diag_write(path, safe):
    parent = path.parent
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = parent.lstat()
    if (not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) != 0o700):
        raise OSError("invalid diagnostic directory")
    name = None
    try:
        with tempfile.NamedTemporaryFile(mode="w",dir=parent,delete=False) as stream:
            name = stream.name
            json.dump(safe,stream,separators=(",",":"))
        os.replace(name,path)
    finally:
        if name:
            Path(name).unlink(missing_ok=True)


class DetectionWatch:
    """Monitor window metadata; never capture pixels or persist titles."""
    def __init__(self, scanner=probe_native_windows, clock=time.time, *, diagnostic=None, path=None):
        self.scanner, self.clock = scanner, clock
        self.diagnostic, self.path = diagnostic, path
        self.last = None
        self.last_diagnostic = _diag_read(path) if path is not None else None
        self.next_diagnostic = 0
        self.last_written = 0

    def scan(self):
        with desktop_transaction(timeout=.15):
            profiles = self.scanner()
        now = int(self.clock())
        if profiles:
            self.last = (now, profiles[:4])
        if self.diagnostic is None or now < self.next_diagnostic:
            return
        self.next_diagnostic = now + 2
        rows = self.diagnostic()
        if profiles:
            rows = [{"reason":"verified","size":p["size"],"override_redirect":False,"owned":True}
                    for p in profiles[:4]] + rows
        if not rows:
            return
        rows = rows[:6]
        prior = self.last_diagnostic
        self.last_diagnostic = {"at":now,"candidates":rows}
        if self.path is not None and (not prior or prior["candidates"] != rows or now-self.last_written >= 30):
            _diag_write(self.path,self.last_diagnostic)
            self.last_written = now

    def status(self):
        last = self.last
        result = {"last_observed_at": last[0] if last else None, "profiles": last[1] if last else []}
        if self.diagnostic is not None:
            result["diagnostic"] = self.last_diagnostic
        return result

    async def run(self):
        while True:
            try:
                await asyncio.to_thread(self.scan)
            except (DesktopError, OSError, ValueError):
                pass
            await asyncio.sleep(.5)
