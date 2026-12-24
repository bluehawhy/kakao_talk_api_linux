"""Synthetic deferred-job receipts: no desktop, keys, network or real account."""
import threading
import time
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from app import main
from app.handler.tab_jobs import TabJobs

PATH="/v1/desktop/chat-send"
A={"Authorization":"Bearer test-a"}
B={"Authorization":"Bearer test-b"}


def fake_auth(value):
    if value not in {A["Authorization"], B["Authorization"]}:
        raise HTTPException(401, detail={"code":"viewer_session_required"})


class TabJobTests(unittest.TestCase):
    def setUp(self):
        self.client=TestClient(main.app)
        self.jobs=TabJobs()
        self.manager=patch.object(main,"_tab_jobs",self.jobs)
        self.auth=patch.object(main,"authorize_viewer_session",side_effect=fake_auth)
        self.manager.start();self.auth.start()
        self.addCleanup(self.manager.stop);self.addCleanup(self.auth.stop)

    def wait(self, key, headers=A):
        for _ in range(150):
            response=self.client.get(PATH+"/tab-job/"+key,headers=headers)
            if response.status_code!=202:return response
            time.sleep(.01)
        self.fail("job did not finish")

    def test_single_worker_busy_auth_and_stable_terminal_status(self):
        entered=threading.Event();release=threading.Event();calls=[]
        def operation(body,auth,guard):
            guard();entered.set();calls.append(body.action);release.wait(2)
            return JSONResponse({"detail":{"code":"navigation_unconfirmed","attempt_count":3}},status_code=409)
        with patch.object(main,"_check_accessibility_navigation",side_effect=operation):
            start=self.client.post(PATH+"/navigation?deferred=true",headers=A,json={"action":"chat_tab"})
            self.assertEqual(start.status_code,202);key=start.json()["job_id"]
            self.assertTrue(entered.wait(1))
            try:
                self.assertEqual(self.client.get(PATH+"/tab-job/"+key,headers=B).status_code,404)
                self.assertEqual(self.client.get(PATH+"/tab-job/"+key).status_code,401)
                poll=self.client.get(PATH+"/tab-job/"+key,headers=A)
                self.assertEqual(poll.status_code,202)
                self.assertEqual(poll.headers["cache-control"],"no-store")
                busy=self.client.post(PATH+"/live-search?deferred=true",headers=B,json={"stage":"tab"})
                self.assertEqual(busy.status_code,409)
                self.assertEqual(busy.json()["detail"]["code"],"tab_job_busy")
            finally: release.set()
            final=self.wait(key)
            self.assertEqual(final.status_code,409)
            self.assertEqual(final.json()["detail"]["attempt_count"],3)
            self.assertEqual(self.wait(key).json(),final.json())
            self.assertEqual(calls,["chat_tab"])

    def test_deferred_whitelist_and_ordinary_behavior(self):
        for path,body in [
            ("/current-action",{"action":"draft","text":"synthetic"}),
            ("/current-action",{"action":"send","request_id":"a7ce1884-351b-45ba-a884-d28668e7542f"}),
            ("/navigation",{"action":"search_button"}),
            ("/live-search",{"stage":"keyboard_chats","request_id":"a7ce1884-351b-45ba-a884-d28668e7542f"}),
            ("/open-review/start",{"name":"synthetic","existing_only":True}),
        ]:
            result=self.client.post(PATH+path+"?deferred=true",headers=A,json=body)
            self.assertEqual(result.status_code,422,(path,result.text))
        self.assertFalse(self.jobs.jobs)
        with patch.object(main.uia_navigation,"navigate_uia",return_value={"state":"navigation_verified"}) as nav:
            r=self.client.post(PATH+"/navigation",headers=A,json={"action":"chat_tab"})
            self.assertEqual(r.status_code,200);nav.assert_called_once()
        self.assertFalse(self.jobs.jobs)

    def test_numeric_deferred_requires_server_ticket_kind(self):
        packet={"mode":"keyboard","id":2,"ticket":"synthetic_fixture_ticket_123"}
        with patch.object(main._uia_diagnostics,"is_mouse_tab_ticket",return_value=False,create=True) as kind:
            response=self.client.post(PATH+"/accessibility/by-number?deferred=true",headers=A,json=packet)
            self.assertEqual(response.status_code,422);kind.assert_called_once_with("keyboard",2,packet["ticket"],A["Authorization"])
        self.assertFalse(self.jobs.jobs)
        with patch.object(main._uia_diagnostics,"is_mouse_tab_ticket",return_value=True,create=True),patch.object(main._uia_diagnostics,"activate",return_value={"state":"verified","attempt_count":2}) as action:
            packet["mode"]="mouse"
            response=self.client.post(PATH+"/accessibility/by-number?deferred=true",headers=A,json=packet)
            self.assertEqual(response.status_code,202)
            self.assertEqual(self.wait(response.json()["job_id"]).json()["attempt_count"],2)
            action.assert_called_once()

    def test_only_deferred_job_enables_retry_and_reports_actual_tab_dispatches(self):
        # 목적/방법: 예전 HTTP 30초 경로 및 send와 무관한 동작을 늘리지
        # 않고, 명시 요청된 서버 worker만 대기/재시도 및 횟수 기록을 한다.
        from app.uia import tab_retry
        def nav(*args,**kwargs):
            tab_retry.record_dispatch()
            allows=tab_retry.wait_for_retry("chats",1,time.monotonic()-11,"friends",lambda:None)
            if allows:
                tab_retry.record_dispatch()
            return {"state":"navigation_unconfirmed","would_retry":allows}
        with patch.object(main.uia_navigation,"navigate_uia",side_effect=nav):
            sync=self.client.post(PATH+"/navigation",headers=A,json={"action":"chat_tab"})
            self.assertFalse(sync.json()["would_retry"])
            start=self.client.post(PATH+"/navigation?deferred=true",headers=A,json={"action":"chat_tab"})
            self.assertEqual(start.status_code,202)
            final=self.wait(start.json()["job_id"]).json()
            self.assertTrue(final["would_retry"])
            self.assertEqual(final["tab_attempt_count"],2)

    def test_deadline_blocks_worker_but_never_releases_busy_early(self):
        clock=[0];manager=TabJobs(clock=lambda:clock[0],runtime=5,retention=10)
        entered=threading.Event();release=threading.Event()
        def action(guard):
            entered.set();release.wait(2);guard()
        response=manager.start(A["Authorization"],action)
        self.assertTrue(entered.wait(1))
        clock[0]=6
        self.assertEqual(manager.start(B["Authorization"],lambda guard:{}).status_code,409)
        release.set()
        for _ in range(100):
            if manager.active is None:break
            time.sleep(.01)
        self.assertIsNone(manager.active)
        import json
        key=json.loads(response.body)["job_id"]
        self.assertEqual(manager.poll(key,A["Authorization"]).status_code,409)
        clock[0]=17
        self.assertEqual(manager.poll(key,A["Authorization"]).status_code,404)
