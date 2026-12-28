"""Public read-only Windows bootstrap package, installed solely by a server operator.

An unauthenticated browser can fetch a pre-approved fixed package; it cannot
dispatch a CI build, choose an artifact, or provide a filesystem path.
"""
from __future__ import annotations

import argparse
from collections import deque
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
from threading import Lock
import time

from fastapi import HTTPException

MAX_ZIP=128*1024*1024
MAX_UNPACKED=300*1024*1024
NAME="KakaoDesktop-win-x64.zip"
HASH=re.compile(r"[a-f0-9]{64}",re.ASCII)
COMMIT=re.compile(r"[a-f0-9]{40}",re.ASCII)



def _error(status,code):
    return HTTPException(status_code=status,detail={"code":code})


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def validate_default_zip(data):
    """Use the same strict package verifier as named Windows CI downloads."""
    from app.handler.app_windows_build import verify_inner_zip
    try:
        verify_inner_zip(data,"KakaoDesktop")
    except HTTPException:
        raise _error(422,"bootstrap_package_invalid") from None


@dataclass(frozen=True)
class Package:
    path: Path
    sha256: str
    size_bytes: int
    commit_sha: str

    def wire(self):
        return {"available":True,"filename":NAME,"sha256":self.sha256,
                "size_bytes":self.size_bytes,"commit_sha":self.commit_sha}


class BootstrapStore:
    def __init__(self,directory=None):
        self.directory=Path(directory if directory is not None else
                            os.environ.get("KAKAO_WINDOWS_BOOTSTRAP_DIR","/data/wine/kakao-app-bootstrap"))
        self._lock=Lock()
        self._verified=None
        self._downloads=deque()

    def _directory(self,create=False):
        if create:
            self.directory.mkdir(mode=0o700,parents=False,exist_ok=True)
        info=self.directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_mode&0o077 or info.st_uid!=os.geteuid():
            raise OSError("unsafe directory")

    def _read(self,path,limit):
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,"rb") as stream:
            info=os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_mode&0o077 or info.st_uid!=os.geteuid()
                    or info.st_nlink!=1 or not 1<=info.st_size<=limit):
                raise OSError("unsafe file")
            data=stream.read(limit+1)
            if len(data)!=info.st_size:
                raise OSError("changing file")
            return data

    def _atomic(self,path,data):
        fd,temp=tempfile.mkstemp(dir=self.directory,prefix=".tmp-")
        try:
            with os.fdopen(fd,"wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp,path)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)

    def install(self,archive,expected_sha,commit_sha):
        if not isinstance(expected_sha,str) or not HASH.fullmatch(expected_sha) or not isinstance(commit_sha,str) or not COMMIT.fullmatch(commit_sha):
            raise _error(422,"bootstrap_checksum_invalid")
        try:
            source=Path(archive)
            fd=os.open(source,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
            with os.fdopen(fd,"rb") as stream:
                info=os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or not 1<=info.st_size<=MAX_ZIP:
                    raise OSError("invalid source")
                data=stream.read(MAX_ZIP+1)
            if len(data)!=info.st_size or _sha(data)!=expected_sha:
                raise _error(422,"bootstrap_checksum_mismatch")
            validate_default_zip(data)
            with self._lock:
                self._directory(create=True)
                path=self.directory/(expected_sha+".zip")
                # Only the fixed package bytes validated above are installed;
                # the name is a SHA, not a user-provided pathname.
                self._atomic(path,data)
                record={"sha256":expected_sha,"size_bytes":len(data),"commit_sha":commit_sha}
                self._atomic(self.directory/"current.json",json.dumps(record,separators=(",",":")).encode())
                self._verified=None
            return Package(path,expected_sha,len(data),commit_sha).wire()
        except OSError:
            raise _error(503,"bootstrap_store_unavailable") from None

    def _current(self):
        self._directory()
        record=json.loads(self._read(self.directory/"current.json",2048))
        if (not isinstance(record,dict) or set(record)!={"sha256","size_bytes","commit_sha"} or
                not isinstance(record["sha256"],str) or not HASH.fullmatch(record["sha256"]) or
                not isinstance(record["commit_sha"],str) or not COMMIT.fullmatch(record["commit_sha"]) or
                type(record["size_bytes"]) is not int or not 1<=record["size_bytes"]<=MAX_ZIP):
            raise OSError("invalid manifest")
        path=self.directory/(record["sha256"]+".zip")
        info=path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_mode&0o077 or info.st_uid!=os.geteuid()
                or info.st_nlink!=1 or info.st_size!=record["size_bytes"]):
            raise OSError("invalid package")
        fingerprint=(info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns,record["sha256"])
        if fingerprint!=self._verified:
            if _sha(self._read(path,MAX_ZIP))!=record["sha256"]:
                raise OSError("checksum mismatch")
            self._verified=fingerprint
        return Package(path,record["sha256"],record["size_bytes"],record["commit_sha"])

    def info(self):
        with self._lock:
            try:
                return self._current().wire()
            except (OSError,ValueError,KeyError,TypeError):
                return {"available":False,"reason":"bootstrap_package_unavailable"}

    def download(self):
        # No network requests by anonymous users. Bound even local package
        # reads so a public endpoint cannot multiply CI/API work or memory.
        with self._lock:
            now=time.monotonic()
            while self._downloads and self._downloads[0]<=now-60:
                self._downloads.popleft()
            if len(self._downloads)>=16:
                raise _error(429,"bootstrap_download_rate_limited")
            try:
                package=self._current()
            except (OSError,ValueError,KeyError,TypeError):
                raise _error(404,"bootstrap_package_unavailable") from None
            self._downloads.append(now)
            return package


bootstrap_store=BootstrapStore()


def main(argv=None):
    import sys
    parser=argparse.ArgumentParser(description="서버 터미널 전용 기본 Windows 설치 ZIP 관리")
    subs=parser.add_subparsers(dest="action",required=True)
    install=subs.add_parser("install",help="검증한 기본 ZIP 설치")
    install.add_argument("--archive",required=True)
    install.add_argument("--sha256",required=True)
    install.add_argument("--commit",required=True)
    subs.add_parser("status")
    args=parser.parse_args(argv)
    try:
        result=(bootstrap_store.install(args.archive,args.sha256,args.commit) if args.action=="install" else bootstrap_store.info())
        print(json.dumps(result,ensure_ascii=False))
        return 0
    except HTTPException as exc:
        print(exc.detail["code"],file=sys.stderr)
        return 1


if __name__=="__main__":
    raise SystemExit(main())
