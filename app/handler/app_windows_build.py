"""Device-authorized GitHub Actions builds and verified Windows packages.

Only fixed repo/ref/workflow are supported. Never forward server token to
artifact storage. A durable pre-dispatch transition fences ambiguous requests.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import stat
import struct
import tempfile
import time
from threading import BoundedSemaphore
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException
from app.handler.desktop_build_contract import validate_basename, validate_request_id

REPO = "bluehawhy/kakao_talk_api_linux"
REF = "main"
WORKFLOW = "desktop-app-windows.yml"
API = "https://api.github.com/repos/" + REPO
TOKEN_ENV = "KAKAO_WINDOWS_BUILD_GITHUB_TOKEN"
MAX_ARCHIVE = 128 * 1024 * 1024
MAX_EXPANDED = 300 * 1024 * 1024
MAX_FILE = 96 * 1024 * 1024
MAX_ENTRIES = 1024
MAX_JSON = 2 * 1024 * 1024
ACTIVE = frozenset({"reserved","dispatch_unknown","queued","in_progress"})
SHA = re.compile(r"[a-f0-9]{40}", re.ASCII)
HASH = re.compile(r"[a-f0-9]{64}", re.ASCII)
RESERVED = re.compile(r"^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", re.I)


def fault(status, code):
    return HTTPException(status_code=status,detail={"code":code})


def checked_request(request_id, basename=None):
    try:
        validate_request_id(request_id)
    except (ValueError,TypeError,AttributeError):
        raise fault(422,"windows_build_request_invalid") from None
    if basename is not None:
        try:
            validate_basename(basename)
        except (ValueError,TypeError):
            raise fault(422,"windows_build_basename_invalid") from None


def _numeric(value):
    return type(value) is int and value>0


def _json(data):
    if len(data)>MAX_JSON:
        raise fault(502,"windows_build_github_invalid")
    try:
        result=json.loads(data)
    except (ValueError,UnicodeError):
        raise fault(502,"windows_build_github_invalid") from None
    if not isinstance(result,dict):
        raise fault(502,"windows_build_github_invalid")
    return result


class Github:
    def __init__(self, token=None, *, client=None):
        self._token=os.environ.get(TOKEN_ENV,"") if token is None else token
        self._client=client
        if not self._token or len(self._token)>1024 or any(ord(c)<33 or ord(c)>126 for c in self._token):
            raise fault(503,"windows_build_github_unconfigured")

    def _http(self):
        return self._client or httpx.Client(timeout=httpx.Timeout(20,connect=5),follow_redirects=False,
                                            verify=True,trust_env=False)

    @property
    def _headers(self):
        return {"Authorization":"Bearer "+self._token,"Accept":"application/vnd.github+json",
                "X-GitHub-Api-Version":"2022-11-28","User-Agent":"KakaoDesktop-build"}

    def _api(self, method, path, *, params=None, data=None):
        client=self._http()
        try:
            with client.stream(method,API+path,headers=self._headers,params=params,json=data,
                               follow_redirects=False,timeout=10) as reply:
                if reply.status_code not in (200,201,204):
                    raise fault(502,"windows_build_github_unavailable")
                raw=bytearray()
                for part in reply.iter_bytes():
                    raw.extend(part)
                    if len(raw)>MAX_JSON:
                        raise fault(502,"windows_build_github_invalid")
                return _json(raw)
        except httpx.HTTPError:
            raise fault(502,"windows_build_github_unavailable") from None
        finally:
            if self._client is None:
                client.close()

    def head(self):
        data=self._api("GET","/git/ref/heads/"+REF)
        obj=data.get("object")
        sha=obj.get("sha") if isinstance(obj,dict) else None
        if data.get("ref")!="refs/heads/"+REF or not isinstance(sha,str) or not SHA.fullmatch(sha) or obj.get("type")!="commit":
            raise fault(502,"windows_build_github_invalid")
        return sha

    def dispatch(self,request_id,basename):
        """Return: accepted, rejected (definite 4xx), unknown (never retry)."""
        client=self._http()
        try:
            with client.stream("POST",API+"/actions/workflows/"+WORKFLOW+"/dispatches",
                               headers=self._headers,json={"ref":REF,"inputs":{
                                   "request_id":request_id,"basename":basename}},follow_redirects=False) as reply:
                if reply.status_code in (200,201,204):
                    return "accepted"
                if reply.status_code in (400,401,403,404,405,422,429):
                    return "rejected"
                return "unknown"
        except httpx.HTTPError:
            return "unknown"
        finally:
            if self._client is None:
                client.close()

    def runs(self,created_at):
        since=datetime.fromtimestamp(max(0,created_at-60),timezone.utc).isoformat().replace("+00:00","Z")
        data=self._api("GET","/actions/workflows/"+WORKFLOW+"/runs",
                       params={"branch":REF,"event":"workflow_dispatch","created":">="+since,"per_page":100})
        return _items(data,"workflow_runs")

    def artifacts(self,run_id):
        if not _numeric(run_id):
            raise fault(502,"windows_build_github_invalid")
        return _items(self._api("GET",f"/actions/runs/{run_id}/artifacts",params={"per_page":100}),"artifacts")

    @staticmethod
    def _storage_location(location):
        try:
            url=urlsplit(location)
            host=url.hostname or ""
            # GitHub Actions artifact service issues HTTPS signed URLs on
            # GitHub-owned Actions endpoints or Azure blob storage.
            trusted=(host.endswith(".actions.githubusercontent.com") or
                     host.endswith(".blob.core.windows.net"))
            return (url.scheme=="https" and trusted and url.username is None and
                    url.password is None and url.port in (None,443) and bool(url.path) and
                    bool(url.query) and not url.fragment and
                    not any(c.isspace() or ord(c)<32 for c in location))
        except (ValueError,TypeError,AttributeError):
            return False

    def artifact(self,artifact_id,destination):
        if not _numeric(artifact_id):
            raise fault(502,"windows_build_github_invalid")
        client=self._http()
        try:
            with client.stream("GET",API+f"/actions/artifacts/{artifact_id}/zip",
                               headers=self._headers,follow_redirects=False) as reply:
                if reply.status_code!=302:
                    raise fault(502,"windows_build_artifact_unavailable")
                location=reply.headers.get("location","")
                if not self._storage_location(location):
                    raise fault(502,"windows_build_artifact_redirect_invalid")
            # Build an explicit request rather than inheriting any API
            # client's auth/cookies/default headers. No redirects.
            request=httpx.Request("GET",location,headers={"Accept":"application/octet-stream"})
            reply=client.send(request,stream=True,auth=None,follow_redirects=False)
            deadline=time.monotonic()+60
            try:
                if reply.status_code!=200:
                    raise fault(502,"windows_build_artifact_unavailable")
                length=reply.headers.get("content-length")
                if length is not None and (not length.isdecimal() or int(length)>MAX_ARCHIVE):
                    raise fault(502,"windows_build_artifact_too_large")
                total=0
                with open(destination,"xb") as out:
                    for part in reply.iter_bytes():
                        if time.monotonic()>deadline:
                            raise fault(502,"windows_build_artifact_unavailable")
                        total+=len(part)
                        if total>MAX_ARCHIVE:
                            raise fault(502,"windows_build_artifact_too_large")
                        out.write(part)
                if not total or length is not None and total!=int(length):
                    raise fault(502,"windows_build_artifact_unavailable")
            finally:
                reply.close()
        except httpx.HTTPError:
            raise fault(502,"windows_build_artifact_unavailable") from None
        finally:
            if self._client is None:
                client.close()


def _items(data,key):
    items=data.get(key)
    count=data.get("total_count")
    if not isinstance(items,list) or type(count) is not int or count<0 or count>100 or len(items)!=count or any(not isinstance(i,dict) for i in items):
        raise fault(502,"windows_build_github_invalid")
    return items


def _safe_zip(z, *, expanded=MAX_EXPANDED):
    entries=z.infolist()
    if not entries or len(entries)>MAX_ENTRIES:
        raise ValueError
    seen=set()
    files={}
    total=0
    for info in entries:
        name=info.filename
        parts=name.rstrip("/").split("/")
        if (not name or name!=info.orig_filename or name.startswith("/") or "\\" in name or
                any(not part or part in {".",".."} or part.endswith((".", " ")) or
                    RESERVED.match(part) or not re.fullmatch(r"[A-Za-z0-9가-힣_ .-]+",part)
                    for part in parts)):
            raise ValueError
        normalized="/".join(parts).casefold()
        if normalized in seen or info.flag_bits&1:
            raise ValueError
        seen.add(normalized)
        mode=stat.S_IFMT(info.external_attr>>16)
        if mode not in (0,stat.S_IFREG,stat.S_IFDIR) or (mode==stat.S_IFDIR)!=info.is_dir() and mode!=0:
            raise ValueError
        if info.is_dir():
            if info.file_size: raise ValueError
            continue
        if info.file_size<=0 or info.file_size>MAX_FILE:
            raise ValueError
        total+=info.file_size
        if total>expanded:
            raise ValueError
        files[name]=info
    # Also reject a file occupying a directory prefix (Win extraction ambiguity).
    lower={n.casefold() for n in files}
    if any("/".join(n.split("/")[:i]) in lower for n in lower for i in range(1,len(n.split("/")))):
        raise ValueError
    return files


def _pe64(z,info):
    with z.open(info) as f:
        dos=f.read(64)
        if len(dos)!=64 or dos[:2]!=b"MZ":
            raise ValueError
        offset=struct.unpack_from("<I",dos,0x3c)[0]
        if not 64<=offset<=4096:
            raise ValueError
        f.read(offset-64)
        header=f.read(26)
        if len(header)!=26 or header[:4]!=b"PE\0\0" or struct.unpack_from("<H",header,4)[0]!=0x8664 or struct.unpack_from("<H",header,24)[0]!=0x20b:
            raise ValueError


def verify_package(outer,destination,job):
    """Check strict service artifact and inner portable executable archive."""
    basename=job["basename"]
    expected=basename+"-win-x64.zip"
    exe=basename+".exe"
    try:
        with zipfile.ZipFile(outer) as archive:
            contents=_safe_zip(archive,expanded=MAX_ARCHIVE+8192)
            if set(contents)!={"manifest.json",expected} or contents["manifest.json"].file_size>8192:
                raise ValueError
            manifest=json.loads(archive.read("manifest.json"))
            if (not isinstance(manifest,dict) or set(manifest)!={"basename","request_id","commit_sha","zip_sha256","exe_name","zip_name"}
                    or any(manifest.get(k)!=v for k,v in {"basename":basename,"request_id":job["request_id"],
                        "commit_sha":job["commit_sha"],"exe_name":exe,"zip_name":expected}.items())
                    or not isinstance(manifest["zip_sha256"],str) or not HASH.fullmatch(manifest["zip_sha256"])):
                raise ValueError
            digest=hashlib.sha256()
            with archive.open(expected) as src,open(destination,"xb") as dst:
                total=0
                while chunk:=src.read(128*1024):
                    total+=len(chunk)
                    if total>MAX_ARCHIVE:
                        raise ValueError
                    dst.write(chunk)
                    digest.update(chunk)
            if digest.hexdigest()!=manifest["zip_sha256"]:
                raise ValueError
        verify_inner_zip(destination,basename)
        return digest.hexdigest()
    except (OSError,ValueError,KeyError,TypeError,UnicodeError,zipfile.BadZipFile,RuntimeError,NotImplementedError):
        raise fault(502,"windows_build_artifact_verification_failed") from None


def verify_inner_zip(path_or_bytes,basename):
    """Validate portable Windows package (for artifact and bootstrap CLI)."""
    try:
        validate_basename(basename)
        if isinstance(path_or_bytes,bytes):
            if len(path_or_bytes)>MAX_ARCHIVE:
                raise ValueError
            source=io.BytesIO(path_or_bytes)
        else:
            source=Path(path_or_bytes)
            if source.stat().st_size>MAX_ARCHIVE:
                raise ValueError
        with zipfile.ZipFile(source) as package:
            files=_safe_zip(package)
            root=basename+"/"
            exe=basename+".exe"
            required={root+x for x in (exe,"Qt6Core.dll","Qt6Gui.dll","Qt6Widgets.dll","Qt6Network.dll",
                                     "platforms/qwindows.dll","qt-desktop-build.md")}
            if not required<=files.keys() or any(not n.startswith(root) for n in files):
                raise ValueError
            if any(Path(n).suffix.lower() not in {".dll",".exe",".md",".txt",".json",".qm"} for n in files):
                raise ValueError
            if {n for n in files if n.lower().endswith(".exe")}!={root+exe}:
                raise ValueError
            if not any(n in files for n in (root+"tls/qschannelbackend.dll",root+"tls/qopensslbackend.dll")):
                raise ValueError
            if package.testzip() is not None:
                raise ValueError
            for name,info in files.items():
                if name.lower().endswith((".exe",".dll")):
                    _pe64(package,info)
        return True
    except (OSError,ValueError,KeyError,TypeError,UnicodeError,zipfile.BadZipFile,RuntimeError,NotImplementedError):
        raise fault(502,"windows_build_artifact_verification_failed") from None


@dataclass(frozen=True)
class VerifiedDownload:
    path: Path
    filename: str
    directory: Path

    def cleanup(self):
        shutil.rmtree(self.directory,ignore_errors=True)


class WindowsBuildService:
    def __init__(self,store=None,github=None,*,clock=time.time):
        if store is None:
            from app.handler.windows_build_store import windows_build_store
            store=windows_build_store
        self.store=store
        self._github=github
        self.clock=clock
        self._download_gate=BoundedSemaphore(1)

    def availability(self,principal):
        try:
            self.store.authorize(principal)
            allowed=True
        except HTTPException as exc:
            if exc.status_code not in (401,403):
                raise
            allowed=False
        try:
            self.github
            configured=True
        except HTTPException as exc:
            if exc.status_code!=503:
                raise
            configured=False
        result={"configured":configured,"allowed":allowed}
        if not configured:
            result["reason"]="windows_build_github_unconfigured"
        elif not allowed:
            result["reason"]="windows_build_grant_required"
        return result

    @property
    def github(self):
        return self._github if self._github is not None else Github()

    def start(self,principal,request_id,basename):
        checked_request(request_id,basename)
        self.store.authorize(principal)
        try:
            prior=self.store.get(principal,request_id)
        except HTTPException as exc:
            if exc.status_code!=404:
                raise
        else:
            if prior["basename"]!=basename:
                raise fault(409,"windows_build_request_conflict")
            return prior
        sha=self.github.head()
        job,created=self.store.reserve(principal,request_id,basename,sha)
        if not created:
            return job
        # Durable fence BEFORE contacting POST; crashed/ambiguous requests
        # are inspected by unique run name only, never dispatched again.
        job=self.store.transition(principal,request_id,{"reserved"},state="dispatch_unknown")
        self.store.authorize(principal)
        verdict=self.github.dispatch(request_id,basename)
        if verdict=="accepted":
            # Github accepted the request but does not yet identify the run.
            # The next poll still must prove exact name/ref/SHA and run ID.
            return self._transition_poll(principal,request_id,{"dispatch_unknown"},state="dispatch_unknown",
                                         reason="dispatch_accepted_waiting_run")
        if verdict=="rejected":
            return self._transition_poll(principal,request_id,{"dispatch_unknown"},state="failed",reason="dispatch_rejected")
        return self._transition_poll(principal,request_id,{"dispatch_unknown"},state="dispatch_unknown",
                                     reason="dispatch_transport_unknown")

    def _transition_poll(self,principal,request_id,expected_states,**fields):
        try:
            return self.store.transition(principal,request_id,expected_states,**fields)
        except HTTPException as exc:
            if exc.status_code!=409 or exc.detail.get("code")!="windows_build_state_conflict":
                raise
            return self.store.get(principal,request_id)

    def status(self,principal,request_id):
        checked_request(request_id)
        job=self.store.get(principal,request_id)
        state=job["state"]
        if state not in ACTIVE:
            return job
        if self.clock()-job["created_at"]>45*60:
            return self._transition_poll(principal,request_id,{state},state="timed_out",reason="build_timed_out")
        # Reserved means process died before the durable dispatch fence.
        # It still cannot be redispatched through an idempotent retry.
        if state=="reserved":
            return job
        runs=self.github.runs(job["created_at"])
        exact=[r for r in runs if r.get("display_title")=="KakaoDesktop build "+request_id]
        if not exact:
            return job
        if len(exact)!=1:
            return self._transition_poll(principal,request_id,{state},state="failed",reason="github_run_ambiguous")
        run=exact[0]
        rid=run.get("id")
        repo=run.get("head_repository")
        if (not _numeric(rid) or run.get("head_branch")!=REF or run.get("head_sha")!=job["commit_sha"]
                or run.get("event")!="workflow_dispatch" or run.get("run_attempt")!=1 or
                not isinstance(repo,dict) or repo.get("full_name")!=REPO or
                job.get("run_id") not in (None,rid)):
            return self._transition_poll(principal,request_id,{state},state="failed",reason="github_run_mismatch")
        run_state=run.get("status")
        if run_state!="completed":
            if run_state not in {"queued","in_progress","requested","waiting","pending"}:
                raise fault(502,"windows_build_github_invalid")
            target="in_progress" if run_state=="in_progress" or state=="in_progress" else "queued"
            return self._transition_poll(principal,request_id,{state},state=target,run_id=rid)
        conclusion=run.get("conclusion")
        if conclusion!="success":
            target={"cancelled":"cancelled","timed_out":"timed_out"}.get(conclusion,"failed")
            reason={"cancelled":"github_run_cancelled","timed_out":"github_run_timed_out"}.get(conclusion,"github_run_failed")
            return self._transition_poll(principal,request_id,{state},state=target,run_id=rid,reason=reason)
        matches=[a for a in self.github.artifacts(rid) if a.get("name")=="KakaoDesktop-"+request_id]
        if not matches:
            return self._transition_poll(principal,request_id,{state},state="failed",run_id=rid,reason="github_artifact_missing")
        if len(matches)!=1:
            return self._transition_poll(principal,request_id,{state},state="failed",run_id=rid,reason="github_artifact_ambiguous")
        artifact=matches[0]
        aid=artifact.get("id")
        if (not _numeric(aid) or artifact.get("expired") is not False or
                not _numeric(artifact.get("size_in_bytes")) or artifact["size_in_bytes"]>MAX_ARCHIVE
                or not isinstance(artifact.get("workflow_run"),dict) or artifact["workflow_run"].get("id")!=rid
                or artifact["workflow_run"].get("head_branch")!=REF
                or artifact["workflow_run"].get("head_sha")!=job["commit_sha"]):
            return self._transition_poll(principal,request_id,{state},state="failed",run_id=rid,reason="github_artifact_missing")
        return self._transition_poll(principal,request_id,{state},state="succeeded",run_id=rid,artifact_id=aid)

    def download(self,principal,request_id):
        checked_request(request_id)
        job=self.store.get(principal,request_id)
        if job["state"]!="succeeded" or not _numeric(job.get("artifact_id")):
            raise fault(409,"windows_build_not_ready")
        if not self._download_gate.acquire(blocking=False):
            raise fault(429,"windows_build_download_busy")
        directory=None
        try:
            directory=Path(tempfile.mkdtemp(prefix="kakao-windows-"))
        except BaseException:
            self._download_gate.release()
            raise
        final=directory/(job["basename"]+"-win-x64.zip")
        outer=directory/"outer.zip"
        try:
            self.github.artifact(job["artifact_id"],outer)
            verify_package(outer,final,job)
            outer.unlink()
            self.store.authorize(principal)
            return VerifiedDownload(final,final.name,directory)
        except BaseException:
            shutil.rmtree(directory,ignore_errors=True)
            raise
        finally:
            self._download_gate.release()
