"""Explicit, owner-authenticated one-room received-message synchronization.

Never run as a notification watcher. Read only bounded, stable conversation
viewports. Persist only incoming text and non-content fingerprints in the
private Wine data volume; never screenshots, outgoing text or auth tokens.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import hashlib
import math
import os
from pathlib import Path
import sqlite3
import stat
import time
import unicodedata
from threading import Lock
from contextlib import contextmanager

from PIL import Image, ImageChops, ImageOps
from fastapi import HTTPException

from app.runtime.ocr_policy import ocr_disabled, OcrDisabled
from app.ocr import chat_ocr
from app.desktop import window_maximize
from app.uia.accessibility_overlay import _crop
from app.handler.auto_self_room import _geometry, _pointer_path
from app.uia.ownership_probe import ClipRecovery
from app.handler.closed_room_target import Shell
from app.desktop.desktop_control import DesktopCommandError, DesktopError, DesktopLockTimeout, desktop_transaction, _run
from app.handler.hybrid_room import HybridRoom
from app.handler.internal_room_target import RoomTargetError, open_registered_room
from app.handler.named_chat import NamedChatError
from app.handler.visual_composer import _boundary
from app.runtime.operation_log import Step, Event, Outcome, Phase, conclude, emit, phase, traced

# The packaged virtual display defaults to 1280×800. Use the conversation
# capture budget for segmentation; OCR still runs on each selected bubble.
MAX_HISTORY_VIEW_WIDTH = 1280
MAX_PAGES = 16
MAX_BUBBLES = 160
FALLBACK_COUNT = 10
ANCHOR_COUNT = 4
MAX_SECONDS = 110
DESKTOP_WAIT_SECONDS = 30
MAX_TEXT = 4000


class HistoryError(DesktopError):
    def __init__(self, code, status=409):
        self.code, self.status = code, status
        super().__init__(code)


@dataclass(frozen=True)
class BubbleFrame:
    side: str
    key: str
    y: int
    crop: Image.Image | None = None


def view_bubbles(image, *, scrolling=False):
    """Collect crop fingerprints without OCR. Outgoing bubbles are only
    volatile overlap evidence, not persisted or converted to text.
    """
    if not (chat_ocr.MIN_WIDTH <= image.width <= MAX_HISTORY_VIEW_WIDTH
            and chat_ocr.MIN_HEIGHT <= image.height <= chat_ocr.MAX_HEIGHT
            and image.width * image.height <= chat_ocr.MAX_AREA):
        print("KAKAO_HISTORY viewport_size_rejected", image.width, image.height, flush=True)
        raise HistoryError("history_region_unverified")
    # The supported Kakao light-theme conversation background is blue-gray.
    # Refuse dialogs, generic white panes and unverified alternate themes.
    pixels = list(image.resize((12, 16)).convert("RGB").getdata())
    blue = sum(1 for r,g,b in pixels if b > r + 10 and g >= r + 3 and 90 <= r <= 215)
    if blue < 20:
        raise HistoryError("history_theme_unverified")
    boxes, incomplete = chat_ocr._bubble_boxes(image, scrolling=scrolling, history=True)
    if incomplete:
        raise HistoryError("history_visible_bubbles_incomplete")
    if not boxes:
        raise HistoryError("history_no_text_bubbles")
    result = []
    for box in boxes:
        crop = image.crop(box.rect).convert("RGB")
        digest = hashlib.sha256(f"{box.side}:{crop.width}:{crop.height}:".encode() + crop.tobytes()).hexdigest()
        result.append(BubbleFrame(box.side, digest, box.rect[1], crop if box.side=="left" else None))
    return result


def _flat_blue_history(image):
    """Conservative repaint hint, not proof that a room has no messages."""
    w,h=image.size
    # Ignore the scrollbar and the border. Keep the left/right bubble lanes.
    margin=max(2,w//100)
    pixels=list(image.crop((margin,2,w-margin,h-2)).resize((96,64),Image.Resampling.NEAREST).convert("RGB").getdata())
    r,g,b=Counter(pixels).most_common(1)[0][0]
    if not (130<=r<=215 and r+7<=g<=240 and g+5<=b<=255):
        return False
    uniform=sum(abs(pr-r)<=2 and abs(pg-g)<=2 and abs(pb-b)<=2 for pr,pg,pb in pixels)
    return uniform*1000>=len(pixels)*998


def _restore_blank_history(hybrid,focus,authorize):
    """Only restore a confirmed maximized instance of the exact same room."""
    target=window_maximize.Window(focus.window,focus.pid,focus.process_start,focus.title)
    hybrid._guard_room(focus,authorize)
    mode=window_maximize.display_mode(authorize,expected=target)
    if mode["mode"]!="maximized":
        return False
    hybrid._guard_room(focus,authorize)
    print("KAKAO_HISTORY blue_restore_attempt",flush=True)
    result=window_maximize.display_mode(authorize,"restore",expected=target)
    hybrid._guard_room(focus,authorize)
    if result["state"]!="changed" or result["mode"]!="normal":
        raise HistoryError("history_blue_render_unverified")
    print("KAKAO_HISTORY blue_restore_applied",flush=True)
    return True


def merge_older(older, newer_page, all_newer):
    """Require a unique overlapping segment and consistent upward scrolling.
    Two identical texts are separate messages, never set-deduplicated.
    """
    old_keys = [(x.side,x.key) for x in older]
    new_keys = [(x.side,x.key) for x in newer_page]
    candidates = []
    for k in range(2, min(len(older),len(newer_page))+1):
        if old_keys[-k:] != new_keys[:k]:
            continue
        shifts = [a.y-b.y for a,b in zip(older[-k:],newer_page[:k])]
        if min(shifts)>0 and max(shifts)-min(shifts)<=2:
            candidates.append(k)
    if len(candidates)!=1:
        raise HistoryError("history_scroll_overlap_unverified")
    k=candidates[0]
    return older[:-k]+all_newer


def received(items):
    return [x for x in items if x.side=="left"]


def anchor_index(items, tail):
    """Return the unique end position of the saved chronological tail.
    A repeated sequence is ambiguous, never guessed from text alone.
    """
    if not tail:
        return None
    keys=[x.key for x in items]
    pattern=tail[-ANCHOR_COUNT:]
    matches=[i+len(pattern) for i in range(len(keys)-len(pattern)+1) if keys[i:i+len(pattern)]==pattern]
    return matches[0] if len(matches)==1 else None


def select_new(items, tail, known, *, exhausted):
    incoming=received(items)
    pos=anchor_index(incoming,tail)
    if pos is not None:
        return "incremental",incoming[pos:]
    # Initial sync or a missing anchor has an explicit latest-10 fallback.
    # If the observed fallback intersects previously saved fingerprints,
    # its ordering is uncertain; do not silently duplicate or discard.
    if not exhausted:
        return None
    if tail and (set(known)&{x.key for x in incoming[-FALLBACK_COUNT:]}):
        raise HistoryError("history_anchor_ambiguous")
    return ("fallback_gap" if tail else "initial"),incoming[-FALLBACK_COUNT:]


def decode_received(item, deadline):
    """OCR only selected received bubbles; a bad read blocks the commit."""
    if item.side!="left" or item.crop is None:
        raise HistoryError("history_content_unverified")
    crop=item.crop
    if min(crop.size)<=6 or time.monotonic() >= deadline-.1:
        raise HistoryError("history_content_unverified")
    body=crop.crop((3,3,crop.width-3,crop.height-3)).convert("L")
    body=ImageOps.autocontrast(body,cutoff=1).resize((body.width*3,body.height*3),Image.Resampling.LANCZOS)
    rows=chat_ocr._read(body,language="kor+eng",psm=6,origin=(0,0),scale=(3,3),border=16,deadline=min(deadline,time.monotonic()+5))
    words=[w for row in rows for w in row]
    if not words:
        raise HistoryError("history_content_unverified")
    confidence=sum(w.confidence for w in words)/len(words)
    text="\n".join(" ".join(w.text for w in row) for row in chat_ocr._reading_order(words))
    if not math.isfinite(confidence) or confidence<65 or not text.strip() or len(text)>MAX_TEXT:
        raise HistoryError("history_content_unverified")
    return item.key,text,round(confidence,1)


class Archive:
    """Private local SQLite archive. A sync and its receipt commit atomically."""
    def __init__(self,directory=Path("/data/wine/.kakao-received-history-v1"),clock=time.time):
        self.directory=Path(directory)
        self.path=self.directory/"received.sqlite3"
        self.clock=clock

    @contextmanager
    def connect(self):
        self.directory.mkdir(mode=0o700,parents=True,exist_ok=True)
        st=self.directory.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid!=os.geteuid() or stat.S_IMODE(st.st_mode)!=0o700:
            raise HistoryError("history_archive_permissions",503)
        fd=os.open(self.path,os.O_CREAT|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_RDWR,0o600)
        try:
            st=os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.geteuid() or stat.S_IMODE(st.st_mode)!=0o600:
                raise HistoryError("history_archive_permissions",503)
        finally:
            os.close(fd)
        db=sqlite3.connect(self.path,timeout=2)
        try:
            db.execute("PRAGMA secure_delete=ON")
            db.execute("CREATE TABLE IF NOT EXISTS syncs (request_id TEXT PRIMARY KEY, room TEXT NOT NULL, status TEXT NOT NULL, mode TEXT, reason TEXT, saved INTEGER NOT NULL DEFAULT 0, started_at INTEGER NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY, room TEXT NOT NULL, request_id TEXT NOT NULL, fingerprint TEXT NOT NULL, body TEXT NOT NULL, confidence REAL NOT NULL, observed_at INTEGER NOT NULL, source TEXT NOT NULL DEFAULT 'received', direction TEXT NOT NULL DEFAULT 'incoming')")
            columns={r[1] for r in db.execute("PRAGMA table_info(messages)")}
            if not {"source","direction"}<=columns:
                db.execute("BEGIN IMMEDIATE")
                columns={r[1] for r in db.execute("PRAGMA table_info(messages)")}
                if "source" not in columns:
                    db.execute("ALTER TABLE messages ADD COLUMN source TEXT NOT NULL DEFAULT 'received'")
                if "direction" not in columns:
                    db.execute("ALTER TABLE messages ADD COLUMN direction TEXT NOT NULL DEFAULT 'incoming'")
                db.commit()
            db.execute("CREATE INDEX IF NOT EXISTS messages_room ON messages(room,id)")
            db.execute("CREATE INDEX IF NOT EXISTS messages_source_room ON messages(room,source,id)")
            db.execute("CREATE INDEX IF NOT EXISTS messages_review_anchor ON messages(room,source,fingerprint,id)")
            db.execute("CREATE TABLE IF NOT EXISTS reviewed_saves (ticket TEXT PRIMARY KEY, viewer TEXT NOT NULL, room TEXT NOT NULL, body_hash TEXT NOT NULL, frame_hash TEXT NOT NULL, mode TEXT NOT NULL, saved INTEGER NOT NULL)")
            db.execute("CREATE INDEX IF NOT EXISTS reviewed_saves_frame ON reviewed_saves(room,frame_hash)")
            db.commit()
            yield db
        finally:
            db.close()

    def start(self,request_id,room):
        with self.connect() as db,db:
            row=db.execute("SELECT room,status FROM syncs WHERE request_id=?",(request_id,)).fetchone()
            if row:
                if row[0]!=room:
                    raise HistoryError("history_request_conflict")
                return row[1],False
            db.execute("INSERT INTO syncs(request_id,room,status,started_at) VALUES(?,?,?,?)",(request_id,room,"running",int(self.clock())))
            return "running",True

    def tail(self,room):
        with self.connect() as db:
            rows=db.execute("SELECT fingerprint FROM messages WHERE room=? AND source='received' ORDER BY id DESC LIMIT 200",(room,)).fetchall()
            # A fallback gap is a new segment; context across the gap did not
            # appear consecutively in Kakao, so never require it as an anchor.
            gap=db.execute("SELECT MAX(m.id) FROM messages m JOIN syncs s ON s.request_id=m.request_id WHERE m.room=? AND m.source='received' AND s.mode='fallback_gap'",(room,)).fetchone()[0]
            start=0
            if gap is not None:
                start=db.execute("SELECT MIN(id) FROM messages WHERE request_id=(SELECT request_id FROM messages WHERE id=?)",(gap,)).fetchone()[0]
            tail=db.execute("SELECT fingerprint FROM messages WHERE room=? AND source='received' AND id>=? ORDER BY id DESC LIMIT ?",(room,start,ANCHOR_COUNT)).fetchall()
        return [r[0] for r in reversed(tail)],[r[0] for r in rows]

    def finish(self,request_id,room,mode,rows,authorize):
        with self.connect() as db,db:
            # Auth can expire during OCR; no message is written unless still valid.
            authorize()
            row=db.execute("SELECT room,status FROM syncs WHERE request_id=?",(request_id,)).fetchone()
            if row!=(room,"running"):
                raise HistoryError("history_request_conflict")
            if mode=="fallback_gap":
                previous=db.execute("SELECT body FROM messages WHERE room=? AND source='received' ORDER BY id DESC LIMIT 200",(room,)).fetchall()
                normalized=lambda text: "".join(unicodedata.normalize("NFC",text).split())
                if {normalized(t) for (t,) in previous} & {normalized(t) for _,t,_ in rows}:
                    raise HistoryError("history_anchor_ambiguous")
            now=int(self.clock())
            db.executemany("INSERT INTO messages(room,request_id,fingerprint,body,confidence,observed_at) VALUES(?,?,?,?,?,?)",
                           [(room,request_id,k,t,c,now) for k,t,c in rows])
            db.execute("UPDATE syncs SET status='complete',mode=?,saved=? WHERE request_id=?",(mode,len(rows),request_id))

    def fail(self,request_id,reason):
        with self.connect() as db,db:
            db.execute("UPDATE syncs SET status='blocked',reason=? WHERE request_id=? AND status='running'",(reason,request_id))

    def status(self,request_id):
        with self.connect() as db:
            row=db.execute("SELECT status,mode,reason,saved,started_at FROM syncs WHERE request_id=?",(request_id,)).fetchone()
            if row is None:
                raise HistoryError("history_request_not_found",404)
            if row[0]=="running" and self.clock()-row[4]>MAX_SECONDS+DESKTOP_WAIT_SECONDS+60:
                with db:
                    db.execute("UPDATE syncs SET status='blocked',reason='history_interrupted' WHERE request_id=? AND status='running'",(request_id,))
                return {"state":"blocked","mode":None,"reason":"history_interrupted","saved":0}
            return {"state":row[0],"mode":row[1],"reason":row[2],"saved":row[3]}

    def latest(self,room,limit=10):
        with self.connect() as db:
            rows=db.execute("SELECT id,body,confidence,observed_at FROM messages WHERE room=? AND source='received' ORDER BY id DESC LIMIT ?",(room,limit)).fetchall()
        return [{"id":i,"text":t,"ocr_confidence":c,"observed_at":a} for i,t,c,a in reversed(rows)]


    @staticmethod
    def _review_receipt(db,ticket,viewer,room,body_hash):
        row=db.execute("SELECT viewer,room,body_hash,mode,saved FROM reviewed_saves WHERE ticket=?",(ticket,)).fetchone()
        if row is None:
            return None
        if row[:2]!=(viewer,room):
            raise HistoryError("history_review_expired")
        if row[2]!=body_hash:
            raise HistoryError("history_review_conflict")
        return {"state":"complete","mode":row[3],"saved":row[4]}

    def reviewed_receipt(self,ticket,viewer,room,body_hash):
        with self.connect() as db:
            return self._review_receipt(db,ticket,viewer,room,body_hash)

    def save_reviewed(self,ticket,viewer,room,frame_hash,body_hash,rows,authorize,*,verify=None):
        # Receipts and rows share the same transaction and global archive ID.
        # Neither the incoming tail nor the incoming gap heuristic sees these.
        with self.connect() as db,db:
            db.execute("BEGIN IMMEDIATE")
            authorize()
            existing=self._review_receipt(db,ticket,viewer,room,body_hash)
            if existing is not None:
                return existing
            saved_frame=db.execute("SELECT body_hash FROM reviewed_saves WHERE room=? AND frame_hash=? LIMIT 1",
                                   (room,frame_hash)).fetchone()
            if saved_frame:
                if saved_frame[0]!=body_hash:
                    raise HistoryError("history_review_conflict")
                if len({key for key,_,_ in rows})<2:
                    # The same all-identical viewport is not an independent
                    # disambiguator across tickets. An exact ticket replay is.
                    raise HistoryError("history_review_anchor_unverified")
                mode,new="unchanged",[]
            else:
                mode,new=self._review_merge(db,room,rows)
            authorize()
            if verify is not None:
                verify()
            now=int(self.clock())
            db.executemany("INSERT INTO messages(room,request_id,fingerprint,body,confidence,observed_at,source,direction) VALUES(?,?,?,?,?,?,'reviewed_self','outgoing')",
                           [(room,ticket,key,body,confidence,now) for key,body,confidence in new])
            result={"state":"complete","mode":mode,"saved":len(new)}
            db.execute("INSERT INTO reviewed_saves(ticket,viewer,room,body_hash,frame_hash,mode,saved) VALUES(?,?,?,?,?,?,?)",
                       (ticket,viewer,room,body_hash,frame_hash,mode,len(new)))
            return result

    @staticmethod
    def _review_merge(db,room,rows):
        old=list(reversed(db.execute("SELECT id,fingerprint,body FROM messages WHERE room=? AND source='reviewed_self' ORDER BY id DESC LIMIT ?",
                                     (room,len(rows))).fetchall()))
        if not old:
            return "initial",rows
        before=[key for _,key,_ in old]
        new=[key for key,_,_ in rows]
        lengths=[k for k in range(1,min(len(before),len(new))+1) if before[-k:]==new[:k]]
        if len(lengths)!=1 or lengths[0]<2 or len(set(new[:lengths[0]]))<2:
            raise HistoryError("history_review_anchor_unverified")
        n,=lengths
        anchor=new[:n]
        if any(new[i:i+n]==anchor for i in range(1,len(new)-n+1)):
            raise HistoryError("history_review_anchor_unverified")
        # Bound the search for another identical anchor in the saved stream.
        # Too many possible first-bubble occurrences is uncertainty, not proof.
        earlier=db.execute("SELECT id FROM messages WHERE room=? AND source='reviewed_self' AND fingerprint=? AND id<? ORDER BY id DESC LIMIT 65",
                           (room,anchor[0],old[-n][0])).fetchall()
        if len(earlier)==65:
            raise HistoryError("history_review_anchor_unverified")
        for (pivot,) in earlier:
            keys=db.execute("SELECT fingerprint FROM messages WHERE room=? AND source='reviewed_self' AND id>=? ORDER BY id LIMIT ?",
                            (room,pivot,n)).fetchall()
            if [k for (k,) in keys]==anchor:
                raise HistoryError("history_review_anchor_unverified")
        if [body for _,_,body in old[-n:]] != [body for _,body,_ in rows[:n]]:
            raise HistoryError("history_review_conflict")
        return ("incremental" if n<len(rows) else "unchanged"),rows[n:]

    def page(self,room,limit,before=None):
        with self.connect() as db:
            clause,params=("",[]) if before is None else (" AND id<?",[before])
            rows=db.execute("SELECT id,body,confidence,observed_at,source,direction FROM messages WHERE room=?"+clause+" ORDER BY id DESC LIMIT ?",
                            (room,*params,limit+1)).fetchall()
        items=[{"id":i,"text":t,"ocr_confidence":c if src=="received" else None,
                "observed_at":a,"source":src,"direction":side} for i,t,c,a,src,side in reversed(rows[:limit])]
        return {"items":items,"next_before":items[0]["id"] if len(rows)>limit else None,
                "order":"archive_id"}


def history_region(data,composer):
    """Derive a conversation-only crop from live UIA composer geometry.
    Never use absolute screen coordinates, the search list or the composer.
    """
    x,y,w,h=data["bounds"]
    actual=data["native_geometry"]
    if any(abs(a-b)>4 for a,b in zip(data["bounds"],actual)):
        raise HistoryError("history_region_unverified")
    bottom=composer[2]-5
    top=max(72,min(112,int(h*.13)))
    # Prefer a list/document viewport wholly above the verified composer.
    candidates=[]
    for row in data["rows"]:
        _,rx,ry,rw,rh,role,visible,*_=row
        if role in {50008,50030} and visible and rw>=w*.7 and ry>=40 and ry<=top+30 and ry+rh<=composer[2]+3 and rh>=h*.35:
            candidates.append((rx,ry,rx+rw,ry+rh))
    unique=set(candidates)
    if len(unique)>1:
        raise HistoryError("history_region_ambiguous")
    if unique:
        l,t,r,b=unique.pop()
        rect=(x+l,y+max(t,top),x+r,y+min(b,bottom))
    else:
        # Some Wine providers expose the Edit but not the list. The bounded
        # crop is checked against the actual conversation palette before OCR.
        rect=(x+2,y+top,x+w-2,y+bottom)
    if rect[2]-rect[0]<120 or rect[3]-rect[1]<80:
        raise HistoryError("history_region_unverified")
    return rect



def visual_history_region(geometry,first,second):
    """Read-only fallback when Wine does not expose a usable composer Edit."""
    x,y,w,h=geometry
    top=max(72,min(112,int(h*.13)))
    edges=[]
    for frame in (first,second):
        if frame.size!=(w,h):
            raise HistoryError("history_region_unverified")
        edge=_boundary(frame)
        if edge is None or edge-5-top<80:
            raise HistoryError("history_region_unverified")
        # Verify that the band actually follows Kakao's blue-gray chat pane,
        # not a similarly placed light strip in a dialog or another view.
        points=[frame.getpixel((cx,edge-d)) for cx in (w//4,w//2,w*3//4)
                for d in (4,8,12,16,20,24)]
        blue=sum(b>r+10 and g>=r+3 and 90<=r<=215 for r,g,b in points)
        if blue<12:
            raise HistoryError("history_region_unverified")
        edges.append(edge)
    if edges[0]!=edges[1]:
        raise HistoryError("history_region_unverified")
    return x+2,y+top,x+w-2,y+edges[0]-5


def _position_history_wheel(rect, room_window, guard, *, recovery=None, clip_guard=None):
    """Settle the pointer at an exact, verified X11 room point before scrolling."""
    left,top,right,bottom=rect
    # Search a 3×3 grid: a popup or another window can cover an entire
    # horizontal band. The exact room XID must still own the chosen point,
    # both before and after the geometry/focus guard. No click occurs.
    xs=(left+(right-left)//2,left+(right-left)//4,left+3*(right-left)//4)
    ys=(top+(bottom-top)//2,top+(bottom-top)//4,top+3*(bottom-top)//4)
    points=tuple(dict.fromkeys((x,y) for y in ys for x in xs))
    failures={"position":0,"owner":0}
    rejected_paths=set()
    for i,point in enumerate(points):
        guard()
        actual,path=_pointer_path()
        if actual!=point:
            # XTest motion can be queued by xdotool. Poll the actual pointer
            # without reissuing motion or waiting in an unbounded --sync.
            _run("xdotool","mousemove",str(point[0]),str(point[1]),timeout=1)
            for attempt in range(4):
                actual,path=_pointer_path()
                if actual==point:
                    break
                if attempt<3:
                    time.sleep(.05)
        if actual!=point:
            failures["position"]+=1
            continue
        if room_window not in path and recovery is not None and not recovery.attempted:
            recovery.attempt(room_window,point,clip_guard or guard)
            guard()
            actual,path=_pointer_path()
            if actual!=point:
                failures["position"]+=1
                continue
        if room_window not in path:
            failures["owner"]+=1
            rejected_paths.add(tuple(path))
            continue
        # Focus and exact room geometry may change while the pointer settles.
        # Recheck after that guard so any last movement cannot pass as verified.
        guard()
        actual,path=_pointer_path()
        if actual!=point:
            failures["position"]+=1
            continue
        if room_window not in path:
            failures["owner"]+=1
            rejected_paths.add(tuple(path))
            continue
        if i:
            print("KAKAO_HISTORY wheel pointer_verified",i+1,len(points),
                  "position_rejected",failures["position"],"owner_rejected",failures["owner"],flush=True)
        return point
    print("KAKAO_HISTORY wheel pointer_unverified",len(points),
          "position_rejected",failures["position"],"owner_rejected",failures["owner"],flush=True)
    if rejected_paths:
        # Numeric XIDs and crop coordinates only. Never log window titles,
        # pixels, OCR text, or any chat contents.
        print("KAKAO_HISTORY pointer_paths", "expected",room_window,
              "rect",rect,"paths",sorted(rejected_paths),flush=True)
    raise HistoryError("history_pointer_unverified")


class Reader:
    def __init__(self,hybrid=None):
        self.hybrid=hybrid or HybridRoom()
        self.desktop=self.hybrid.desktop

    def scan(self,room,tail,known,authorize,deadline,*,focus=None,_blue_restored=False,
             _wheel_resized=False,_clip_recovery=None):
        if ocr_disabled():
            raise HistoryError(OcrDisabled.code)
        # A send commonly needs 10–20 seconds. Wait for its exact desktop
        # transaction to finish; never race it or retry an executed read.
        with desktop_transaction(timeout=DESKTOP_WAIT_SECONDS):
            authorize()
            if deadline is None:
                deadline=time.monotonic()+MAX_SECONDS
            if focus is not None:
                self.hybrid._guard_room(focus,authorize)
                if focus.title!=room:
                    raise HistoryError("history_window_changed")
            else:
                try:
                    focus=open_registered_room(room,authorize=authorize)
                except RoomTargetError as exc:
                    if exc.code!="room_not_found":
                        raise
                    focus=self.hybrid.open(room,authorize=authorize)
            with phase(Phase.HISTORY_REGION):
                data,composer,_=self.hybrid._snapshot_room(
                    focus,authorize,allow_equivalent=True,allow_missing_composer=True)
            x,y,w,h=data["native_geometry"]
            shell=Shell(focus.window,focus.pid,focus.process_start,focus.title,w,h)
            def guard():
                if time.monotonic() >= deadline:
                    raise HistoryError("history_deadline")
                self.hybrid._guard_room(focus,authorize)
                if _geometry(shell)!=(x,y,w,h):
                    raise HistoryError("history_window_changed")
            with phase(Phase.HISTORY_REGION):
                if composer is not None:
                    rect=history_region(data,composer)
                else:
                    guard()
                    first=_crop(self.desktop.screenshot_png(),(x,y,w,h))
                    guard()
                    time.sleep(.12)
                    second=_crop(self.desktop.screenshot_png(),(x,y,w,h))
                    guard()
                    rect=visual_history_region((x,y,w,h),first,second)
                    print("KAKAO_HISTORY region visual_boundary",flush=True)

            recovered_during_scan=False
            def capture():
                nonlocal recovered_during_scan
                from app.desktop.window_render import recover_room, room_surface_state
                guard()
                png=self.desktop.screenshot_png()
                if room_surface_state(_crop(png,(x,y,w,h)))=="white_blank":
                    if recovered_during_scan:
                        raise HistoryError("room_render_unconfirmed")
                    recovered_during_scan=True
                    evidence,_=recover_room(self.hybrid,focus,authorize,evidence="white_blank")
                    if evidence!="rendered":
                        raise HistoryError("room_render_unconfirmed")
                    guard()
                    png=self.desktop.screenshot_png()
                    if room_surface_state(_crop(png,(x,y,w,h)))!="rendered":
                        raise HistoryError("room_render_unconfirmed")
                if composer is None:
                    frame=_crop(png,(x,y,w,h))
                    if _boundary(frame)!=rect[3]-y+5:
                        raise HistoryError("history_region_unverified")
                    crop=frame.crop((rect[0]-x,rect[1]-y,rect[2]-x,rect[3]-y))
                else:
                    crop=_crop(png,(rect[0],rect[1],rect[2]-rect[0],rect[3]-rect[1]))
                guard()
                return crop
            # If the first wheel point is covered by another window, raise
            # only the verified foreground room. Retry geometry and pointer
            # checks before any scroll; never replay an executed scroll.
            wheel_recovery_used=False
            wheel_started=False
            clip_recovery=_clip_recovery or ClipRecovery(room_title=focus.title)
            def clip_frame_guard():
                guard()
                frame=_crop(self.desktop.screenshot_png(),(x,y,w,h))
                from app.desktop.window_render import room_surface_state
                # A changed room frame may be new content, a popup or Wine
                # repainting. Recovery cannot re-use the stale wheel target.
                current=frame.crop((rect[0]-x,rect[1]-y,rect[2]-x,rect[3]-y))
                if room_surface_state(frame)!="rendered" or not same(current,page):
                    raise HistoryError("history_region_changed")
                guard()

            def scroll(direction,steps):
                nonlocal wheel_recovery_used,wheel_started
                try:
                    use_clip=None if wheel_started or _blue_restored else clip_recovery
                    point=_position_history_wheel(rect,focus.window,guard,
                                                  recovery=use_clip,clip_guard=clip_frame_guard)
                except HistoryError as exc:
                    if (exc.code!="history_pointer_unverified" or wheel_recovery_used or
                            wheel_started or _blue_restored):
                        raise
                    wheel_recovery_used=True
                    guard()
                    if not self.desktop.raise_active_window(focus.window,guard=guard):
                        raise
                    print("KAKAO_HISTORY window_raise_retry",flush=True)
                    time.sleep(.15)
                    guard()
                    point=_position_history_wheel(rect,focus.window,guard)
                if not wheel_started and clip_recovery.recovered:
                    clip_frame_guard()
                else:
                    guard()
                actual,path=_pointer_path()
                if actual!=point or focus.window not in path:
                    raise HistoryError("history_pointer_unverified")
                # A repeated wheel command may fail after its first event.
                # Once dispatched, do not retry, reflow, or save partial data.
                wheel_started=True
                try:
                    self.desktop.scroll(direction,steps=steps)
                except DesktopError as exc:
                    raise HistoryError("history_scroll_unconfirmed") from exc
                time.sleep(.25)
                return capture()
            def same(a,b):
                return a.size==b.size and ImageChops.difference(a,b).getbbox() is None
            # Settle at bottom, using scroll only; never issue keyboard or
            # clipboard input. Two stable down-scroll observations are required.
            page=capture(); steady=0
            for _ in range(8):
                try:
                    next_page=scroll("down",8)
                except HistoryError as exc:
                    # Once a wheel was dispatched, do not replay a scan after
                    # reflow: its scroll endpoint and old anchor are uncertain.
                    if exc.code!="history_pointer_unverified" or wheel_started or _wheel_resized or _blue_restored:
                        raise
                    guard()
                    target=window_maximize.Window(focus.window,focus.pid,focus.process_start,focus.title)
                    if not window_maximize.alternate_verified_mode(authorize,target):
                        raise
                    self.hybrid._guard_room(focus,authorize)
                    print("KAKAO_HISTORY wheel_resize_retry",flush=True)
                    time.sleep(.30)
                    return self.scan(room,tail,known,authorize,deadline,focus=focus,
                                     _blue_restored=_blue_restored,_wheel_resized=True,_clip_recovery=clip_recovery)
                steady=steady+1 if same(page,next_page) else 0
                page=next_page
                if steady>=2: break
            else: raise HistoryError("history_bottom_unverified")
            latest=page
            try:
                prior=view_bubbles(page)
            except HistoryError as exc:
                if exc.code!="history_no_text_bubbles" or not _flat_blue_history(page):
                    raise
                guard()
                if _blue_restored:
                    raise HistoryError("history_blue_render_unverified") from exc
                if not _restore_blank_history(self.hybrid,focus,authorize):
                    raise
                # Nothing was decoded or stored. Reacquire region and scroll
                # evidence under the same lock, using the original deadline.
                time.sleep(.30)
                return self.scan(room,tail,known,authorize,deadline,focus=focus,_blue_restored=True,
                                 _wheel_resized=_wheel_resized,_clip_recovery=clip_recovery)
            if _blue_restored:
                print("KAKAO_HISTORY blue_restore_bubbles_verified",flush=True)
            all_items=prior
            selection=None
            for index in range(MAX_PAGES):
                selection=select_new(all_items,tail,known,exhausted=not tail and len(received(all_items))>=FALLBACK_COUNT)
                if selection is not None: break
                if len(all_items)>=MAX_BUBBLES or index==MAX_PAGES-1:
                    selection=select_new(all_items,tail,known,exhausted=True)
                    break
                older_image=scroll("up",1)
                if same(page,older_image):
                    # Check the same endpoint once more; an unstable frame is not a top.
                    if not same(older_image,scroll("up",1)):
                        raise HistoryError("history_scroll_unstable")
                    selection=select_new(all_items,tail,known,exhausted=True)
                    break
                older=view_bubbles(older_image,scrolling=True)
                all_items=merge_older(older,prior,all_items)
                if len(all_items)>MAX_BUBBLES:
                    selection=select_new(all_items,tail,known,exhausted=True)
                    break
                page,prior=older_image,older
            if selection is None:
                raise HistoryError("history_anchor_unverified")
            mode,selected=selection
            if len(selected)>MAX_BUBBLES:
                raise HistoryError("history_limit")
            # Return to bottom before storage; verify exact room again and
            # reject any concurrent change to the captured newest viewport.
            for _ in range(MAX_PAGES+2):
                final=scroll("down",8)
                if same(final,latest):
                    break
            else: raise HistoryError("history_latest_changed")
            with phase(Phase.OCR):
                rows=[decode_received(item,deadline) for item in selected]
            if not same(capture(),latest):
                raise HistoryError("history_latest_changed")
            guard()
            return mode,rows


class Service:
    def __init__(self,archive=None,reader=None):
        self.archive=archive or Archive()
        self.reader=reader or Reader()
        self.lock=Lock()

    @traced(Step.READ)
    def sync(self,request_id,room,authorize,*,focus=None):
        """Called only from explicit authenticated POST. Serialize desktop use."""
        if not self.lock.acquire(blocking=False):
            self.archive.fail(request_id,"history_busy")
            emit(Step.READ,Event.BUSY)
            conclude(Outcome.REJECTED)
            return
        try:
            with phase(Phase.AUTHORIZE):
                authorize()
            if ocr_disabled():
                raise HistoryError(OcrDisabled.code)
            with phase(Phase.HISTORY_BASELINE):
                tail,known=self.archive.tail(room)
            with phase(Phase.HISTORY_SCAN):
                mode,rows=(self.reader.scan(room,tail,known,authorize,None,focus=focus) if focus is not None
                           else self.reader.scan(room,tail,known,authorize,None))
            with phase(Phase.HISTORY_STORE):
                self.archive.finish(request_id,room,mode,rows,authorize)
            emit(Step.READ,Event.SAVED)
            print("KAKAO_HISTORY saved",len(rows),"mode",mode,flush=True)
        except (HistoryError,NamedChatError,RoomTargetError) as exc:
            self.archive.fail(request_id,exc.code)
            conclude(Outcome.REJECTED)
            print("KAKAO_HISTORY blocked",exc.code,flush=True)
        except (DesktopLockTimeout, DesktopCommandError, DesktopError, HTTPException, sqlite3.Error, OSError, ValueError) as exc:
            if isinstance(exc,DesktopLockTimeout):
                reason="history_desktop_busy"
            elif isinstance(exc,HTTPException):
                reason="history_auth_expired" if exc.status_code in {401,403} else "history_auth_unavailable"
            elif isinstance(exc,DesktopCommandError):
                reason={"timeout":"history_desktop_command_timeout","exit":"history_desktop_command_failed","unavailable":"history_desktop_command_unavailable"}.get(exc.kind,"history_desktop_error")
            elif isinstance(exc,DesktopError):
                reason="history_desktop_error"
            elif isinstance(exc,ValueError):
                reason="history_geometry_or_data_invalid"
            else:
                reason="history_archive_unavailable"
            self.archive.fail(request_id,reason)
            conclude(Outcome.REJECTED)
            print("KAKAO_HISTORY blocked",reason,flush=True)
        except Exception:
            # No raw exceptions, room name, text or request identifiers in logs.
            self.archive.fail(request_id,"history_unavailable")
            conclude(Outcome.REJECTED)
            print("KAKAO_HISTORY blocked history_unavailable",flush=True)
        finally:
            self.lock.release()
