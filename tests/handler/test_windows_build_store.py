from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException

from app.handler.app_device_auth import DeviceRegistry
from app.handler.windows_build_store import (
    WindowsBuildStore, MAX_ACTIVE_SECONDS, DEVICE_MAX_PER_DAY, GLOBAL_MAX_PER_DAY
)


class WindowsBuildStoreTests(TestCase):
    def setUp(self):
        temp=self.enterContext(TemporaryDirectory())
        self.registry=DeviceRegistry(Path(temp)/"registry")
        self.clock=self.enterContext(patch("app.handler.app_device_auth.time.time",return_value=1000))
        self.store=WindowsBuildStore(self.registry,clock=lambda: self.clock.return_value)
        self.a=self.device("Synthetic A")
        self.b=self.device("Synthetic B")
        self.sha="a"*40

    def device(self,name):
        result=self.registry.exchange(self.registry.issue(name)["code"],"peer")
        return self.registry.authorize("Bearer "+result["device_token"])

    def assert_code(self,status,code,call,*args,**kwargs):
        with self.assertRaises(HTTPException) as exc:
            call(*args,**kwargs)
        self.assertEqual(exc.exception.status_code,status)
        self.assertEqual(exc.exception.detail,{"code":code})

    def test_grant_not_inherited_revoke_expiry_and_device_revocation(self):
        identifier=str(uuid4())
        self.assert_code(403,"windows_build_grant_required",self.store.reserve,
                         self.a,identifier,"Build",self.sha)
        grant=self.store.grant(self.a.subject,1)
        self.assertEqual(grant["expires_at"],4600)
        self.store.reserve(self.a,identifier,"Build",self.sha)
        self.assert_code(403,"windows_build_grant_required",self.store.get,self.b,identifier)
        self.store.grant(self.b.subject)
        self.assert_code(404,"windows_build_job_not_found",self.store.get,self.b,identifier)
        self.assert_code(409,"windows_build_request_conflict",self.store.reserve,self.b,identifier,"Build",self.sha)
        self.store.revoke(self.a.subject)
        self.assert_code(403,"windows_build_grant_required",self.store.get,self.a,identifier)
        self.store.grant(self.a.subject,1)
        self.clock.return_value=4600
        self.assert_code(403,"windows_build_grant_required",self.store.get,self.a,identifier)
        self.store.grant(self.a.subject)
        self.registry.revoke(self.a.subject)
        self.assert_code(401,"app_device_grant_invalid",self.store.get,self.a,identifier)

    def test_atomic_reservation_and_restart_idempotency(self):
        self.store.grant(self.a.subject)
        same=str(uuid4())
        def reserve_same(_):
            return self.store.reserve(self.a,same,"카카오 Desktop",self.sha)
        with ThreadPoolExecutor(max_workers=4) as pool:
            results=list(pool.map(reserve_same,range(4)))
        self.assertEqual(sum(created for _,created in results),1)
        self.assertTrue(all(job["request_id"]==same for job,_ in results))
        other=str(uuid4())
        reload=WindowsBuildStore(self.registry,clock=lambda:self.clock.return_value)
        self.assertEqual(reload.get(self.a,same)["state"],"reserved")
        self.assert_code(409,"windows_build_busy",reload.reserve,self.a,other,"App",self.sha)
        self.assert_code(409,"windows_build_request_conflict",reload.reserve,self.a,same,"Different",self.sha)

    def test_state_cas_run_artifact_ids_and_terminal_no_redispatch(self):
        self.store.grant(self.a.subject)
        identifier=str(uuid4())
        self.store.reserve(self.a,identifier,"KakaoApp",self.sha)
        self.store.transition(self.a,identifier,"reserved",state="dispatch_unknown",reason="dispatch_transport_unknown")
        self.assert_code(409,"windows_build_state_conflict",self.store.transition,self.a,identifier,
                         "reserved",state="dispatch_unknown")
        self.store.transition(self.a,identifier,"dispatch_unknown",state="queued",run_id=42)
        self.assert_code(409,"windows_build_state_conflict",self.store.transition,self.a,identifier,
                         "queued",state="in_progress",run_id=43)
        self.store.transition(self.a,identifier,"queued",state="in_progress",run_id=42)
        self.assert_code(400,"windows_build_transition_invalid",self.store.transition,self.a,identifier,
                         "in_progress",state="succeeded",run_id=42)
        success=self.store.transition(self.a,identifier,"in_progress",state="succeeded",run_id=42,artifact_id=99)
        self.assertEqual(success["artifact_id"],99)
        self.assert_code(409,"windows_build_state_conflict",self.store.transition,self.a,identifier,
                         "in_progress",state="failed")
        self.assertEqual(self.store.reserve(self.a,identifier,"KakaoApp",self.sha),(success,False))

    def test_unknown_timeout_never_reuses_id_and_unlocks_global(self):
        self.store.grant(self.a.subject)
        self.store.grant(self.b.subject)
        identifier=str(uuid4())
        self.store.reserve(self.a,identifier,"KakaoApp",self.sha)
        self.store.transition(self.a,identifier,"reserved",state="dispatch_unknown")
        self.clock.return_value+=MAX_ACTIVE_SECONDS
        other,created=self.store.reserve(self.b,str(uuid4()),"KakaoApp",self.sha)
        self.assertTrue(created)
        old=self.store.get(self.a,identifier)
        self.assertEqual(old["state"],"timed_out")
        self.assertEqual(old["reason"],"timed_out_unconfirmed")
        self.assertEqual(self.store.reserve(self.a,identifier,"KakaoApp",self.sha),(old,False))

    def test_rate_limits_and_name_validation(self):
        for principal in (self.a,self.b):
            self.store.grant(principal.subject)
        for bad in ("/path","../path","hello world ","x;cmd.exe","CON","a.","b\\c", "x"*41):
            self.assert_code(400,"windows_build_request_invalid",self.store.reserve,
                             self.a,str(uuid4()),bad,self.sha)
        for principal in (self.a,self.b):
            for _ in range(DEVICE_MAX_PER_DAY):
                identifier=str(uuid4())
                self.store.reserve(principal,identifier,"KakaoApp",self.sha)
                self.store.transition(principal,identifier,"reserved",state="failed",reason="dispatch_rejected")
            self.assert_code(429,"windows_build_rate_limited",self.store.reserve,
                             principal,str(uuid4()),"KakaoApp",self.sha)
        c=self.device("Synthetic C")
        self.store.grant(c.subject)
        self.assertEqual(GLOBAL_MAX_PER_DAY,DEVICE_MAX_PER_DAY*2)
        self.assert_code(429,"windows_build_rate_limited",self.store.reserve,c,str(uuid4()),"App",self.sha)
        self.assert_code(400,"windows_build_transition_invalid",self.store.transition,c,str(uuid4()),
                         "reserved",state="failed",reason="arbitrary command or raw error")


class WindowsBuildCliTests(TestCase):
    def test_terminal_only_grant_list_revoke_with_real_subprocess(self):
        import json
        import os
        import subprocess
        import sys
        with TemporaryDirectory() as temp:
            directory=Path(temp)/"registry"
            registry=DeviceRegistry(directory)
            data=registry.exchange(registry.issue("Synthetic PC")["code"],"synthetic")
            env={**os.environ,"KAKAO_APP_DEVICES_DIR":str(directory),"PYTHONDONTWRITEBYTECODE":"1"}
            def run(*args):
                return subprocess.run([sys.executable,"-m","app.handler.windows_build_store",*args],
                                      env=env,capture_output=True,text=True,timeout=10)
            self.assertEqual(json.loads(run("list").stdout),[])
            granted=run("grant","--device-id",data["device_id"],"--hours","1")
            self.assertEqual(granted.returncode,0,granted.stderr)
            self.assertEqual(json.loads(granted.stdout)["device_id"],data["device_id"])
            listed=run("list","--device-id",data["device_id"])
            self.assertEqual(listed.returncode,0)
            self.assertNotIn(data["device_token"],listed.stdout)
            self.assertEqual(len(json.loads(listed.stdout)),1)
            withdrawn=run("revoke","--device-id",data["device_id"])
            self.assertEqual(withdrawn.returncode,0,withdrawn.stderr)
            self.assertEqual(json.loads(run("list").stdout),[])
            invalid=run("list",data["device_token"])
            self.assertEqual(invalid.returncode,2)
            self.assertNotIn(data["device_token"],invalid.stderr)
