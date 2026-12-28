"""Private attachment storage on the persistent desktop volume."""
import asyncio
from contextlib import closing
import hashlib
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import stat
import tempfile
import time
from urllib.parse import unquote

from fastapi import HTTPException
from fastapi.responses import FileResponse

ROOT = Path("/data/wine/.kakao-media-v1")
MAX_MEDIA = 100 * 1024**2
MAX_TOTAL = 10 * 1024**3
RESERVE = 1024**3
PHOTO_TYPES = {".png":"image/png", ".jpg":"image/jpeg", ".jpeg":"image/jpeg",
               ".webp":"image/webp", ".gif":"image/gif"}
VIDEO_TYPES = {".mp4":"video/mp4", ".webm":"video/webm", ".mov":"video/quicktime"}


def _db():
    ROOT.mkdir(mode=0o700, exist_ok=True)
    if ROOT.is_symlink() or ROOT.stat().st_uid!=os.geteuid():
        raise OSError("invalid media directory")
    db = sqlite3.connect(ROOT/"index.sqlite", timeout=5)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS media(
        seq INTEGER PRIMARY KEY, id TEXT UNIQUE, digest TEXT, name TEXT,
        size INTEGER, origin TEXT, created INTEGER, UNIQUE(digest,origin,name))""")
    db.execute("CREATE TABLE IF NOT EXISTS imported (identity TEXT PRIMARY KEY)")
    return db


def _name(value):
    clean = "".join(c for c in value if c.isprintable() and c not in "/\\")
    return clean.strip(" .")[:160] or "attachment"


def _public(row):
    name = row["name"]
    suffix = Path(name).suffix.lower()
    kind = "photo" if suffix in PHOTO_TYPES else "video" if suffix in VIDEO_TYPES else "file"
    return {"id":row["id"], "kind":kind, "name":name, "size":row["size"],
            "origin":row["origin"], "created":row["created"]}


def _commit(tmp, digest, name, origin):
    size = tmp.stat().st_size
    if not 0<size<=MAX_MEDIA:
        raise HTTPException(413, {"code":"media_size_invalid"})
    with closing(_db()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        dest = ROOT/digest
        if not dest.exists():
            total = db.execute("SELECT COALESCE(SUM(size),0) FROM (SELECT size FROM media GROUP BY digest)").fetchone()[0]
            if total+size>MAX_TOTAL or shutil.disk_usage(ROOT).free<RESERVE:
                raise HTTPException(507, {"code":"media_storage_full"})
            os.replace(tmp, dest)
        if dest.is_symlink() or dest.stat().st_size!=size:
            raise OSError("inconsistent media")
        identity = (digest, origin, _name(name))
        db.execute("INSERT OR IGNORE INTO media(digest,origin,name,id,size,created) VALUES(?,?,?,?,?,?)",
                   (*identity,secrets.token_hex(16),size,int(time.time())))
        return _public(db.execute("SELECT * FROM media WHERE digest=? AND origin=? AND name=?",identity).fetchone())


def _temp():
    with closing(_db()):
        if shutil.disk_usage(ROOT).free < RESERVE+MAX_MEDIA:
            raise HTTPException(507, {"code":"media_storage_full"})
    return tempfile.NamedTemporaryFile(dir=ROOT, prefix=".partial-", delete=False)


def save(data, name, origin):
    with _temp() as stream:
        tmp = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            return _commit(tmp, hashlib.sha256(data).hexdigest(), name, origin)
        finally:
            tmp.unlink(missing_ok=True)


async def upload(request, authorize):
    name = unquote(request.headers.get("X-Kakao-Filename", "attachment")[:1900])
    total = 0
    digest = hashlib.sha256()
    with await asyncio.to_thread(_temp) as stream:
        tmp = Path(stream.name)
        try:
            async for chunk in request.stream():
                total += len(chunk)
                if total>MAX_MEDIA:
                    raise HTTPException(413, {"code":"media_size_invalid"})
                digest.update(chunk)
                await asyncio.to_thread(stream.write,chunk)
            await asyncio.to_thread(stream.flush)
            authorize()
            return await asyncio.to_thread(_commit,tmp,digest.hexdigest(),name,"upload")
        finally:
            tmp.unlink(missing_ok=True)


def catalog(before):
    with closing(_db()) as db:
        rows = db.execute("SELECT * FROM media WHERE origin!='preview' AND seq<? ORDER BY seq DESC LIMIT 41",
                          (before,)).fetchall()
        return {"items":[_public(r) for r in rows[:40]], "next":rows[39]["seq"] if len(rows)>40 else None}


def download(media_id, *, preview=False):
    with closing(_db()) as db:
        row = db.execute("SELECT * FROM media WHERE id=?", (media_id,)).fetchone()
    if not row or (row["origin"]=="preview")!=preview:
        raise HTTPException(404, {"code":"media_missing"})
    path = ROOT/row["digest"]
    if path.is_symlink() or not path.is_file() or path.stat().st_size!=row["size"]:
        raise HTTPException(404, {"code":"media_missing"})
    # No client-controlled content is served inline as active web content.
    suffix = Path(row["name"]).suffix.lower()
    mime = PHOTO_TYPES.get(suffix) or VIDEO_TYPES.get(suffix) or "application/octet-stream"
    return FileResponse(path, media_type=mime, filename=row["name"], headers={
        "Cache-Control":"private, no-store","X-Content-Type-Options":"nosniff",
        "Content-Security-Policy":"default-src 'none'; sandbox"})


def _source_key(s):
    return f"{s.st_dev}:{s.st_ino}:{s.st_size}:{s.st_mtime_ns}:{s.st_ctime_ns}"


def collect_downloads():
    """Only complete files from dedicated Kakao folders, never all Documents."""
    drive = Path(os.environ.get("WINEPREFIX","/data/wine/wine64"))/"drive_c"
    inbox = drive/"KakaoMedia"
    if drive.is_dir():
        inbox.mkdir(mode=0o700, exist_ok=True)
    roots = (inbox,drive/"users/app/Documents/카카오톡 받은 파일",Path.home()/"Documents/카카오톡 받은 파일")
    remaining = 20
    with closing(_db()) as db:
        for partial in ROOT.glob(".partial-*"):
            if time.time()-partial.stat(follow_symlinks=False).st_mtime>86400:
                partial.unlink(missing_ok=True)
        for folder in roots:
            if not folder.is_dir() or folder.is_symlink():
                continue
            real = folder.resolve()
            if not (real==folder or real==Path.home()/"Documents/카카오톡 받은 파일"):
                continue
            with os.scandir(real) as files:
                for entry in files:
                    if not remaining:
                        return
                    if entry.name.startswith(".") or entry.name.lower().endswith((".tmp",".part",".crdownload",".download",".partial")):
                        continue
                    info = entry.stat(follow_symlinks=False)
                    if (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_uid!=os.geteuid()
                            or not 0<info.st_size<=MAX_MEDIA or time.time()-info.st_mtime<10):
                        continue
                    key = _source_key(info)
                    if db.execute("SELECT 1 FROM imported WHERE identity=?", (key,)).fetchone():
                        continue
                    remaining -= 1
                    fd = os.open(entry.path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
                    with os.fdopen(fd,"rb") as source, _temp() as stream:
                        tmp = Path(stream.name)
                        try:
                            if _source_key(os.fstat(fd))!=key:
                                continue
                            digest = hashlib.sha256()
                            while chunk:=source.read(256*1024):
                                if stream.tell()+len(chunk)>info.st_size:
                                    break
                                digest.update(chunk)
                                stream.write(chunk)
                            if stream.tell()!=info.st_size or _source_key(os.fstat(fd))!=key:
                                continue
                            stream.flush()
                            _commit(tmp,digest.hexdigest(),entry.name,"kakao")
                            with db:
                                db.execute("INSERT OR IGNORE INTO imported VALUES(?)",(key,))
                        finally:
                            tmp.unlink(missing_ok=True)


async def watch():
    while True:
        try:
            await asyncio.to_thread(collect_downloads)
        except (OSError, sqlite3.Error, HTTPException):
            print("KAKAO_MEDIA collection_unavailable", flush=True)
        await asyncio.sleep(30)
