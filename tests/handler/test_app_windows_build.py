import hashlib
import io
import json
import os
import struct
import tempfile
import unittest
import uuid
import zipfile
from pathlib import Path
from unittest.mock import Mock,patch

import httpx
from fastapi import HTTPException
from app.handler.app_windows_build import Github, WindowsBuildService, REPO, verify_package, verify_inner_zip
from app.handler.desktop_build_contract import artifact_names


RID="02ac9e28-ab91-46c0-a121-82ac853f8947"
SHA="a"*40
NAME="카카오 QA"
STAMP=1000000
PRINCIPAL="synthetic-device"


def pe(machine=0x8664):
    data=bytearray(128)
    data[:2]=b"MZ"
    struct.pack_into("<I",data,0x3c,64)
    data[64:68]=b"PE\0\0"
    struct.pack_into("<H",data,68,machine)
    struct.pack_into("<H",data,88,0x20b)
    return bytes(data)


def inner(*,extra=None,omit=None,wrong_arch=False):
    content=io.BytesIO()
    required=(NAME+".exe","Qt6Core.dll","Qt6Gui.dll","Qt6Widgets.dll","Qt6Network.dll",
              "platforms/qwindows.dll","tls/qschannelbackend.dll","qt-desktop-build.md")
    with zipfile.ZipFile(content,"w",compression=zipfile.ZIP_DEFLATED) as z:
        for name in required:
            if name==omit:
                continue
            z.writestr(NAME+"/"+name,b"test" if name.endswith(".md") else pe(0x14c if wrong_arch else 0x8664))
        if extra:
            z.writestr(*extra)
    return content.getvalue()


def outer(data,**override):
    names=artifact_names(NAME,RID)
    manifest={k:v for k,v in names.items() if k!="artifact_name"}
    manifest.update(commit_sha=SHA,zip_sha256=hashlib.sha256(data).hexdigest())
    manifest.update(override)
    content=io.BytesIO()
    with zipfile.ZipFile(content,"w") as z:
        z.writestr(names["zip_name"],data)
        z.writestr("manifest.json",json.dumps(manifest))
    return content.getvalue()


class Store:
    def __init__(self):
        self.job=None
        self.denied=False
    def authorize(self,principal):
        if principal!=PRINCIPAL or self.denied:
            raise HTTPException(status_code=403,detail={"code":"windows_build_grant_required"})
    def get(self,principal,rid):
        self.authorize(principal)
        if self.job is None:
            raise HTTPException(status_code=404,detail={"code":"windows_build_job_not_found"})
        return self.job.copy()
    def reserve(self,principal,rid,basename,sha):
        self.authorize(principal)
        self.job={"request_id":rid,"basename":basename,"commit_sha":sha,"state":"reserved",
                  "created_at":STAMP,"run_id":None,"artifact_id":None,"reason":None}
        return self.job.copy(),True
    def transition(self,principal,rid,expected,**fields):
        self.authorize(principal)
        if self.job["state"] not in expected:
            raise HTTPException(status_code=409,detail={"code":"windows_build_state_conflict"})
        self.job.update(fields)
        return self.job.copy()


def run(**override):
    result={"display_title":"KakaoDesktop build "+RID,"id":123,"head_branch":"main",
            "head_sha":SHA,"event":"workflow_dispatch","run_attempt":1,
            "head_repository":{"full_name":REPO},"status":"queued","conclusion":None}
    result.update(override)
    return result


def artifact(**override):
    result={"id":456,"name":"KakaoDesktop-"+RID,"expired":False,"size_in_bytes":123,
            "workflow_run":{"id":123,"head_branch":"main","head_sha":SHA}}
    result.update(override)
    return result


class BuildServiceTests(unittest.TestCase):
    def setUp(self):
        self.store=Store()
        self.github=Mock()
        self.github.head.return_value=SHA
        self.github.dispatch.return_value="accepted"
        self.service=WindowsBuildService(self.store,self.github,clock=lambda:STAMP)

    def start(self):
        return self.service.start(PRINCIPAL,RID,NAME)

    def test_dispatch_fenced_and_idempotent(self):
        def dispatch(*args):
            self.assertEqual(self.store.job["state"],"dispatch_unknown")
            return "accepted"
        self.github.dispatch.side_effect=dispatch
        self.assertEqual(self.start()["reason"],"dispatch_accepted_waiting_run")
        self.assertEqual(self.start()["state"],"dispatch_unknown")
        self.github.dispatch.assert_called_once_with(RID,NAME)
        self.github.head.assert_called_once_with()
        with self.assertRaises(HTTPException):
            self.service.start(PRINCIPAL,RID,"different")
        self.store.denied=True
        with self.assertRaises(HTTPException):
            self.start()
        self.github.dispatch.assert_called_once()

    def test_unknown_dispatch_never_replayed(self):
        self.github.dispatch.return_value="unknown"
        self.assertEqual(self.start()["state"],"dispatch_unknown")
        self.github.runs.return_value=[]
        self.service.status(PRINCIPAL,RID)
        self.start()
        self.github.dispatch.assert_called_once()

    def test_exact_run_and_artifact(self):
        self.start()
        self.github.runs.return_value=[run(),run(display_title="unrelated",id=999)]
        self.assertEqual(self.service.status(PRINCIPAL,RID)["state"],"queued")
        self.github.runs.return_value=[run(status="in_progress")]
        self.assertEqual(self.service.status(PRINCIPAL,RID)["state"],"in_progress")
        self.github.runs.return_value=[run(status="completed",conclusion="success")]
        self.github.artifacts.return_value=[artifact()]
        result=self.service.status(PRINCIPAL,RID)
        self.assertEqual(result["artifact_id"],456)
        self.assertEqual(result["state"],"succeeded")
        self.github.artifact.side_effect=lambda aid,path:path.write_bytes(outer(inner()))
        file=self.service.download(PRINCIPAL,RID)
        try:
            self.assertTrue(file.path.exists())
            self.assertEqual(file.path.read_bytes(),inner())
        finally:
            file.cleanup()
        self.assertFalse(file.path.exists())

    def test_wrong_commit_or_duplicate_run_blocks(self):
        for runs,reason in (([run(head_sha="b"*40)],"github_run_mismatch"),
                            ([run(),run(id=124)],"github_run_ambiguous"),
                            ([run(run_attempt=2)],"github_run_mismatch")):
            self.store.job=None
            self.start()
            self.github.runs.return_value=runs
            result=self.service.status(PRINCIPAL,RID)
            self.assertEqual(result["state"],"failed")
            self.assertEqual(result["reason"],reason)
        self.github.artifacts.assert_not_called()

    def test_wrong_artifact_blocks_success(self):
        self.start()
        self.github.runs.return_value=[run(status="completed",conclusion="success")]
        self.github.artifacts.return_value=[artifact(workflow_run={"id":999})]
        self.assertEqual(self.service.status(PRINCIPAL,RID)["state"],"failed")
        with self.assertRaises(HTTPException):
            self.service.download(PRINCIPAL,RID)

    def test_invalid_input_and_no_grant(self):
        for name in ("../outside","CON","name.","a\n","x"*41):
            with self.assertRaises(HTTPException):
                self.service.start(PRINCIPAL,RID,name)
        self.store.denied=True
        self.assertEqual(self.service.availability(PRINCIPAL)["allowed"],False)
        with self.assertRaises(HTTPException):
            self.start()
        self.github.head.assert_not_called()
        self.github.dispatch.assert_not_called()


class DurableIntegrationTests(unittest.TestCase):
    def test_real_store_fence_and_unique_success(self):
        from app.handler.app_device_auth import DeviceRegistry
        from app.handler.windows_build_store import WindowsBuildStore
        with tempfile.TemporaryDirectory() as temp,patch("app.handler.app_device_auth.time.time",return_value=STAMP):
            registry=DeviceRegistry(Path(temp)/"device")
            exchanged=registry.exchange(registry.issue("Synthetic CI")["code"],"peer")
            principal=registry.authorize("Bearer "+exchanged["device_token"])
            store=WindowsBuildStore(registry,clock=lambda:STAMP)
            store.grant(principal.subject)
            github=Mock()
            github.head.return_value=SHA
            github.dispatch.return_value="accepted"
            service=WindowsBuildService(store,github,clock=lambda:STAMP)
            self.assertEqual(service.start(principal,RID,NAME)["state"],"dispatch_unknown")
            service=WindowsBuildService(WindowsBuildStore(registry,clock=lambda:STAMP),github,clock=lambda:STAMP)
            self.assertEqual(service.start(principal,RID,NAME)["state"],"dispatch_unknown")
            github.dispatch.assert_called_once_with(RID,NAME)
            github.runs.return_value=[run(status="completed",conclusion="success")]
            github.artifacts.return_value=[artifact()]
            result=service.status(principal,RID)
            self.assertEqual(result["state"],"succeeded")
            self.assertEqual(result["artifact_id"],456)
            store.revoke(principal.subject)
            with self.assertRaises(HTTPException):
                service.download(principal,RID)
            github.artifact.assert_not_called()


class PackageTests(unittest.TestCase):
    def test_manifest_checksums_arch_and_required_plugins(self):
        good=inner()
        self.assertTrue(verify_inner_zip(good,NAME))
        job={"basename":NAME,"request_id":RID,"commit_sha":SHA}
        with tempfile.TemporaryDirectory() as temp:
            a,b=Path(temp)/"outer.zip",Path(temp)/"file.zip"
            a.write_bytes(outer(good))
            self.assertEqual(verify_package(a,b,job),hashlib.sha256(good).hexdigest())
            self.assertEqual(good,b.read_bytes())
        for invalid in (inner(omit="tls/qschannelbackend.dll"),inner(wrong_arch=True),
                        inner(extra=(NAME+"/../x",b"x")),inner(extra=(NAME+"/qt6core.dll",pe())),
                        inner(extra=(NAME+"/other.exe",pe())),inner(extra=(NAME+"/run.bat",b"echo wrong"))):
            with self.assertRaises(HTTPException):
                verify_inner_zip(invalid,NAME)
        for override in ({"zip_sha256":"b"*64},{"commit_sha":"b"*40},{"exe_name":"other.exe"}):
            with tempfile.TemporaryDirectory() as temp:
                a,b=Path(temp)/"outer.zip",Path(temp)/"file.zip"
                a.write_bytes(outer(good,**override))
                with self.assertRaises(HTTPException):
                    verify_package(a,b,job)

    def test_artifact_transport_never_leaks_bearer(self):
        seen=[]
        def respond(req):
            seen.append(req)
            if req.url.host=="api.github.com":
                return httpx.Response(302,headers={"Location":"https://example.blob.core.windows.net/a?sig=signed"})
            return httpx.Response(200,content=b"zip")
        with httpx.Client(transport=httpx.MockTransport(respond),headers={"Authorization":"Bearer default-secret"}) as client:
            api=Github("test-token",client=client)
            with tempfile.TemporaryDirectory() as temp:
                p=Path(temp)/"artifact.zip"
                api.artifact(456,p)
                self.assertEqual(p.read_bytes(),b"zip")
        self.assertEqual(seen[0].headers["authorization"],"Bearer test-token")
        self.assertNotIn("authorization",seen[1].headers)
        self.assertNotIn("cookie",seen[1].headers)

    def test_untrusted_artifact_redirect_and_size_denied(self):
        for location in ("http://example.blob.core.windows.net/a?sig=x",
                         "https://example.blob.core.windows.net.evil/a?sig=x",
                         "https://example.blob.core.windows.net@evil/a?sig=x",
                         "https://localhost/a?sig=x"):
            with httpx.Client(transport=httpx.MockTransport(lambda r:httpx.Response(302,headers={"Location":location}))) as client:
                with tempfile.TemporaryDirectory() as temp,self.assertRaises(HTTPException):
                    Github("test-token",client=client).artifact(456,Path(temp)/"x")

    def test_fixed_workflow_paths_and_input(self):
        seen=[]
        def respond(req):
            seen.append(req)
            if req.url.path.endswith("/git/ref/heads/main"):
                return httpx.Response(200,json={"ref":"refs/heads/main","object":{"type":"commit","sha":SHA}})
            return httpx.Response(204)
        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            api=Github("test-token",client=client)
            self.assertEqual(api.head(),SHA)
            self.assertEqual(api.dispatch(RID,NAME),"accepted")
        self.assertEqual(seen[-1].url.path,"/repos/"+REPO+"/actions/workflows/desktop-app-windows.yml/dispatches")
        self.assertEqual(json.loads(seen[-1].content),{"ref":"main","inputs":{"request_id":RID,"basename":NAME}})
