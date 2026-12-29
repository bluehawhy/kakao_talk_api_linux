"""Exercise the real registered-app HTTP entry points without a live desktop."""
from contextlib import ExitStack, nullcontext
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi.testclient import TestClient
import app.main as main
from app.gateway import upstream_for, DESKTOP_URL
from app.handler.app_device_auth import DeviceRegistry
from app.handler.app_viewer_session import AppViewerSessions
from app.handler.internal_draft import Focus

P="/v1/desktop-app"
A="/v1/desktop/chat-send/app-device-admin"
ORIGIN="https://app.bluewaikiki.top"
BROWSER={"Origin":ORIGIN,"X-Kakao-App-Browser":"1"}
ADMIN={"Authorization":"Bearer synthetic-generic-viewer","X-Kakao-Control-Authorization":"Bearer synthetic-control-secret"}


class NativeAppHttpTests(TestCase):
    def setUp(self):
        self.stack=self.enterContext(ExitStack())
        directory=self.enterContext(TemporaryDirectory())
        self.registry=DeviceRegistry(directory+"/devices")
        self.views=AppViewerSessions(self.registry)
        self.stack.enter_context(patch.object(main,"device_registry",self.registry))
        self.stack.enter_context(patch.object(main,"authorize_app_device",self.registry.authorize))
        self.stack.enter_context(patch.object(main,"app_viewers",self.views))
        self.stack.enter_context(patch.dict("os.environ",{"KAKAO_CONTROL_TOKEN":"synthetic-control-secret"}))
        self.stack.enter_context(patch.object(main.httpx,"get",side_effect=self.generic_viewer))
        self.stack.enter_context(patch.object(main,"desktop_transaction",return_value=nullcontext()))
        self.rooms=self.stack.enter_context(patch.object(main,"_app_rooms"))
        self.current=self.stack.enter_context(patch.object(main,"_current_chat"))
        self.focus=Focus(10,10,"synthetic room",20,"synthetic start")
        self.rooms.guard_room.return_value=self.focus
        self.rooms.list.return_value={"state":"recent","rooms":[],"favorites":[],"favorite_scope":"shared"}
        self.rooms.action.return_value={"state":"rebind","favorite_id":"F"*32}
        self.rooms.favorite_search_active.return_value=False
        self.ledger=self.stack.enter_context(patch.object(main._web_chat_send,"ledger"))
        self.ledger.read.return_value=None
        self.current.draft.return_value={"state":"draft_verified"}
        self.current.send.return_value={"state":"outgoing_bubble_verified","delivery_verified":False}
        self.client=TestClient(main.app,base_url="https://api.bluewaikiki.top")
        self.addCleanup(self.client.close)

    def status_fixture(self,*,stage="installed_launch_timed_out",runtime="launch_timed_out",ready=False,
                       installed=True,reinstall_status=None,busy=False,reinstallation=False,restart=False):
        """Test actual HTTP entry without contacting Wine or touching state files."""
        from contextlib import contextmanager
        @contextmanager
        def fixture():
            installation={"stage":stage,"install_mode":"installed" if installed else "install_required",
                          "package_installed":installed,"client_ready":ready,"success":ready,
                          "label":"reported stage label","result":"success" if ready else "pending",
                          "reinstall_status":reinstall_status}
            data={"status":"ok","runtime":runtime,"installation":installation}
            with ExitStack() as stack:
                stack.enter_context(patch.object(main,"health",return_value=data))
                stack.enter_context(patch.object(main,"runtime_state",return_value=runtime))
                stack.enter_context(patch.object(main,"install_progress",return_value=installation))
                stack.enter_context(patch.object(main,"lifecycle_busy",return_value=busy))
                stack.enter_context(patch.object(main,"reinstall_active",return_value=reinstallation))
                stack.enter_context(patch.object(main,"restart_pending",restart))
                yield data
        return fixture()

    def test_status_stale_stage_reconciles_from_exact_uia_only(self):
        headers=self.native()
        for stage,runtime,state in (
            ("installed_launch_timed_out","launch_timed_out","logged_in"),
            ("installed_client_stopped","process_exited","login_required"),
            ("reinstall_launch_unconfirmed","launch_unconfirmed","logged_in")):
            with self.status_fixture(stage=stage,runtime=runtime) as raw, \
                    patch.object(main,"account_state",return_value=state) as observe, \
                    patch.object(main,"_app_client_process_state") as process, \
                    patch.object(main,"mark_reinstall_window") as write:
                res=self.client.get(P+"/status",headers=headers)
                self.assertEqual(res.status_code,200,res.text)
                body=res.json()
                self.assertEqual(body["account_state"],state)
                self.assertEqual(body["account_state_reason"],"uia_verified")
                self.assertTrue(body["installation"]["client_ready"])
                self.assertTrue(body["installation"]["success"])
                self.assertEqual(body["installation"]["result"],"success")
                self.assertEqual(body["installation"]["readiness_source"],"uia_account")
                self.assertEqual(body["installation"]["reported_label"],raw["installation"]["label"])
                self.assertEqual(body["runtime"],runtime)
                self.assertEqual(body["installation"]["stage"],stage)
                self.assertFalse(raw["installation"]["client_ready"])
                self.assertEqual(raw["installation"]["result"],"pending")
                observe.assert_called_once()
                process.assert_not_called()
                write.assert_not_called()

    def test_initial_status_http_auth_ready_and_ordinary_get_never_bootstraps(self):
        self.assertEqual(self.client.post(P+"/status",json={}).status_code,401)
        self.rooms.capture_initial_recent.assert_not_called()
        headers=self.native()
        recent={"state":"recent","list_state":"read","rooms":[],"favorites":[],"favorite_scope":"shared"}
        self.rooms.capture_initial_recent.return_value={"initial_recent_state":"ready","initial_recent":recent}
        def account(*args,report_source,initial_recent=None):
            report_source("foreground_main")
            if initial_recent is not None:initial_recent("synthetic-target")
            return "logged_in"
        with self.status_fixture(),patch.object(main,"account_state",side_effect=account) as observe:
            response=self.client.post(P+"/status",headers=headers,json={})
            self.assertEqual(response.status_code,200,response.text)
            self.assertEqual(response.headers["Cache-Control"],"no-store")
            data=response.json();self.assertEqual(data["account_state"],"logged_in")
            self.assertEqual(data["initial_recent_state"],"ready");self.assertEqual(data["initial_recent"],recent)
            self.assertEqual(self.rooms.capture_initial_recent.call_count,1)
            self.rooms.complete_initial_status.assert_not_called()
            self.assertIn("initial_recent",observe.call_args.kwargs)
            data=self.client.get(P+"/status",headers=headers).json()
            self.assertNotIn("initial_recent_state",data);self.assertNotIn("initial_recent",observe.call_args.kwargs)
            self.assertEqual(self.rooms.capture_initial_recent.call_count,1)
            self.assertEqual(self.client.post(P+"/status",headers=headers,json={"force":True}).status_code,422)
            self.rooms.list.assert_not_called();self.current.send.assert_not_called()

    def test_initial_status_non_login_does_not_consume_and_behind_main_falls_back(self):
        headers=self.native()
        self.rooms.complete_initial_status.return_value={"initial_recent_state":"fallback"}
        def positive(*args,report_source,**kwargs):
            report_source("background_main");return "logged_in"
        with self.status_fixture(),patch.object(main,"account_state",return_value="login_required") as observe:
            data=self.client.post(P+"/status",headers=headers,json={}).json()
            self.assertEqual(data["account_state"],"login_required");self.assertNotIn("initial_recent_state",data)
            self.rooms.complete_initial_status.assert_not_called()
            observe.side_effect=positive
            data=self.client.post(P+"/status",headers=headers,json={}).json()
            self.assertEqual(data["account_state_source"],"background_main")
            self.assertEqual(data["initial_recent_state"],"fallback");self.assertNotIn("initial_recent",data)
            self.rooms.complete_initial_status.assert_called_once()
            self.rooms.capture_initial_recent.assert_not_called();self.rooms.list.assert_not_called()

    def test_initial_status_lifecycle_change_drops_ready_receipt(self):
        headers=self.native()
        self.rooms.capture_initial_recent.return_value={"initial_recent_state":"ready","initial_recent":{"state":"recent"}}
        with self.status_fixture() as raw,patch.object(main,"account_state") as observe:
            def changes(*args,report_source,initial_recent=None):
                report_source("foreground_main");initial_recent("synthetic-target")
                raw["installation"]["stage"]="launching"
                return "logged_in"
            observe.side_effect=changes
            data=self.client.post(P+"/status",headers=headers,json={}).json()
            self.assertEqual(data["account_state"],"unknown")
            self.assertNotIn("initial_recent",data);self.assertNotIn("initial_recent_state",data)

    def test_status_unknown_never_infers_ready_from_process(self):
        headers=self.native()
        with self.status_fixture() as raw, patch.object(main,"account_state",return_value="unknown"), \
                patch.object(main,"_app_client_process_state",return_value="running"):
            body=self.client.get(P+"/status",headers=headers).json()
            self.assertEqual(body["account_state"],"unknown")
            self.assertEqual(body["account_state_reason"],"uia_unverified")
            self.assertEqual(body["client_process_state"],"running")
            self.assertFalse(body["installation"]["client_ready"])
            self.assertEqual(body["installation"]["label"],"설치 파일 있음 · 카카오톡 실행 중")
            self.assertEqual(body["installation"]["reported_label"],raw["installation"]["label"])
            self.assertEqual(body["installation"]["stage"],raw["installation"]["stage"])
            self.assertIsNone(body["account_state_source"])
            self.assertFalse(body["installation"]["success"])
            self.assertNotEqual(body["installation"],raw["installation"])

    def test_status_stale_stopped_label_corrected_only_from_fresh_mapping(self):
        headers=self.native()
        for process,label in (("running","설치 파일 있음 · 카카오톡 실행 중"),
                              ("stopped","설치 파일 있음 · 카카오톡 실행 안 됨"),
                              ("unknown","설치 파일 있음 · 카카오톡 실행 상태 미확인")):
            with self.subTest(process=process), self.status_fixture(stage="installed_client_stopped",runtime="process_exited") as raw, \
                    patch.object(main,"account_state",return_value="unknown"), \
                    patch.object(main,"_app_client_process_state",return_value=process):
                body=self.client.get(P+"/status",headers=headers).json()
                self.assertEqual(body["installation"]["label"],label)
                self.assertEqual(body["installation"]["reported_label"],raw["installation"]["label"])
                self.assertEqual(body["account_state"],"unknown")
                self.assertFalse(body["installation"]["client_ready"])
                self.assertEqual(body["client_process_state"],process)

    def test_status_background_ui_a_proof_marks_source_without_any_lifecycle_transition(self):
        headers=self.native()
        with self.status_fixture(stage="installed_client_unverified",runtime="process_running"), \
                patch.object(main,"account_state") as observe,patch.object(main,"mark_reinstall_window") as mark:
            def background(*args,report_source):
                report_source("background_main")
                return "logged_in"
            observe.side_effect=background
            body=self.client.get(P+"/status",headers=headers).json()
            self.assertEqual(body["account_state"],"logged_in")
            self.assertEqual(body["account_state_source"],"background_main")
            self.assertEqual(body["installation"]["label"],"카카오톡 뒤쪽 창 UIA 확인")
            mark.assert_not_called()

    def test_automatic_list_propagates_foreground_only(self):
        headers=self.native()
        response=self.client.get(P+"/rooms?foreground_only=true",headers=headers)
        self.assertEqual(response.status_code,200,response.text)
        self.assertTrue(self.rooms.list.call_args.kwargs["foreground_only"])
        self.assertEqual(self.client.get(P+"/rooms",headers=headers).status_code,200)
        self.assertFalse(self.rooms.list.call_args.kwargs["foreground_only"])

    def test_explicit_recent_refresh_is_authenticated_post_and_guarded(self):
        headers=self.native()
        path=P+"/rooms/refresh"
        self.assertEqual(upstream_for(path.lstrip("/")),DESKTOP_URL)
        self.assertEqual(self.client.post(path,json={}).status_code,401)
        self.assertEqual(self.client.post(path,headers=headers,json={"xid":10}).status_code,422)
        with patch.object(main.privileged_viewers,"has_live",return_value=False), \
             patch.object(main,"lifecycle_busy",return_value=False), \
             patch.object(main,"reinstall_in_progress",return_value=False), \
             patch.object(main,"restart_pending",False):
            self.rooms.list.side_effect=lambda *a,refresh_guard,**k:(refresh_guard() or {"state":"recent","list_state":"read"})
            res=self.client.post(path,headers=headers,json={})
            self.assertEqual(res.status_code,200,res.text)
            self.assertTrue(self.rooms.list.call_args.kwargs["refresh"])
        with patch.object(main.privileged_viewers,"has_live",return_value=True):
            res=self.client.post(path,headers=headers,json={})
            self.assertEqual(res.status_code,409,res.text)
            self.assertEqual(res.json()["detail"]["code"],"app_recent_manual_active")

    def test_status_never_probes_during_install_lifecycle_recovery_or_unauthenticated(self):
        headers=self.native()
        scenarios=(
            ({"installed":False},"package_not_installed"),
            ({"stage":"kakao_installation","runtime":"installing"},"lifecycle_unverified"),
            ({"stage":"launching","runtime":"launching"},"lifecycle_unverified"),
            ({"stage":"reinstall_confirmation_required"},"lifecycle_unverified"),
            ({"reinstall_status":"recovery_required"},"lifecycle_busy"),
            ({"busy":True},"lifecycle_busy"),
            ({"reinstallation":True},"lifecycle_busy"),
            ({"restart":True},"lifecycle_busy"),
            ({"runtime":"resetting"},"lifecycle_unverified"),
        )
        for options,reason in scenarios:
            with self.subTest(options=options), self.status_fixture(**options), \
                    patch.object(main,"account_state") as observe, \
                    patch.object(main,"_app_client_process_state") as process:
                body=self.client.get(P+"/status",headers=headers).json()
                self.assertEqual(body["account_state"],"unknown")
                self.assertEqual(body["account_state_reason"],reason)
                self.assertEqual(body["client_process_state"],"unknown")
                observe.assert_not_called()
                process.assert_not_called()
        with patch.object(main,"account_state") as observe:
            self.assertEqual(self.client.get(P+"/status").status_code,401)
            observe.assert_not_called()

    def test_status_drops_positive_proof_if_lifecycle_changes(self):
        headers=self.native()
        with self.status_fixture() as raw, patch.object(main,"account_state") as observe, \
                patch.object(main,"_app_client_process_state") as process:
            def changed(*args,**kwargs):
                raw["installation"]["stage"]="launching"
                return "logged_in"
            observe.side_effect=changed
            body=self.client.get(P+"/status",headers=headers).json()
            self.assertEqual(body["account_state"],"unknown")
            self.assertEqual(body["account_state_reason"],"lifecycle_unverified")
            self.assertFalse(body["installation"]["client_ready"])
            self.assertNotIn("readiness_source",body["installation"])
            process.assert_not_called()

    @staticmethod
    def generic_viewer(url,headers,timeout):
        return Mock(status_code=200 if headers.get("Authorization")==ADMIN["Authorization"] else 401)

    def issue(self,name="synthetic device"):
        # Exactly the same registry used by the server-only CLI, not an HTTP
        # issuance path. Synthetic private test directory; no actual device.
        return self.registry.issue(name)["code"]

    def native(self):
        code=self.issue()
        response=self.client.post(P+"/enroll",json={"code":code})
        self.assertEqual(response.status_code,200)
        device=response.json()["device_token"]
        headers={"X-Kakao-Device-Authorization":"Bearer "+device}
        self.assertEqual(self.client.post(P+"/enroll",json={"code":code}).status_code,401)
        session=self.client.post(P+"/session",json={},headers=headers)
        self.assertEqual(session.status_code,200,session.text)
        headers["Authorization"]="Bearer "+session.json()["session_token"]
        return headers

    def test_one_tap_send_flow_real_http_auth_and_device_namespace(self):
        route=P+"/send-flow"
        request_id=str(uuid4())
        payload={"room_id":"R"*32,"text":"합성\r\n내용","request_id":request_id}
        initial={"state":"queued","stage":"queued","reason":None,"composer_empty_verified":False,
                 "outgoing_verified":False,"delivery_verified":False}
        with patch.object(main,"_server_send_flow") as flow:
            self.assertEqual(self.client.post(route,json=payload).status_code,401)
            self.assertEqual(self.client.get(route+"/"+request_id).status_code,401)
            flow.submit.assert_not_called()
            flow.status.assert_not_called()
            headers=self.native()
            principal=self.registry.authorize(headers["X-Kakao-Device-Authorization"])
            context=self.views.get(principal,headers["Authorization"])
            flow.submit.return_value=initial
            flow.status.return_value=initial
            response=self.client.post(route,json=payload,headers=headers)
            self.assertEqual(response.status_code,202,response.text)
            self.assertEqual(response.json(),initial)
            self.assertEqual(response.headers["Cache-Control"],"no-store")
            args=flow.submit.call_args.args
            self.assertEqual(args[:4],(main._app_request_id(principal,request_id),context.owner,"R"*32,"합성\n내용"))
            args[4]()  # captured exact live app context, no native action
            response=self.client.get(route+"/"+request_id,headers=headers)
            self.assertEqual(response.status_code,200,response.text)
            self.assertEqual(flow.status.call_args.args[:2],args[:2])
            self.assertEqual(self.client.post(route,json={**payload,"unexpected":True},headers=headers).status_code,422)
            headers2=self.native()
            self.client.post(route,json=payload,headers=headers2)
            self.assertNotEqual(flow.submit.call_args.args[0],args[0])
            self.registry.revoke(principal.subject)
            with self.assertRaises(Exception):
                args[4]()
            self.assertEqual(self.client.get(route+"/"+request_id,headers=headers).status_code,401)

    def test_one_tap_http_drives_real_durable_worker_with_synthetic_native(self):
        from pathlib import Path
        import time
        from app.handler.current_chat import NativeDraft, _viewer_digest
        from app.handler.named_chat import Ledger
        from app.handler.server_send_flow import ServerSendFlow
        from app.handler.visual_composer import _digest
        from app.handler.web_chat_send import WebChatSend
        headers=self.native()
        principal=self.registry.authorize(headers["X-Kakao-Device-Authorization"])
        context=self.views.get(principal,headers["Authorization"])
        req=str(uuid4());internal=main._app_request_id(principal,req)
        text="합성\n\n본문\n";room="R"*32
        temp=self.enterContext(TemporaryDirectory())
        ledger=Ledger(Path(temp)/"receipt.sqlite")
        self.current.service=WebChatSend(ledger=ledger,hybrid=Mock())
        self.current._drafts={};self.current._recovery_viewers={}
        hybrid=self.current.hybrid
        data={"native_geometry":(0,0,1280,800),"bounds":(0,0,1280,800)}
        edit=[1,100,700,1000,760,50004,0,0,0,0,1024|16384]
        empty=list(edit);empty[10]=512
        hybrid._snapshot_native_composer.return_value=(data,empty,None)
        hybrid.verify_accessibility.return_value=(data,edit,None)
        hybrid._same_native_composer.side_effect=lambda a,b,c,d:a==c and b[1:6]==d[1:6]
        anchor=(_digest("synthetic previous"),"09:11")
        before=[anchor];after=before+[(_digest(text),"09:12")]
        self.current._app_tail.side_effect=lambda *a,**k: after if self.current.send_button.dispatch.called else before
        proof=NativeDraft(_viewer_digest(context.owner),_digest(text),time.monotonic()+180,True)
        self.current.draft.side_effect=lambda *a,**k:self.current._drafts.update({self.focus:proof})
        self.current._prepare_send.return_value=(self.focus,proof,text,data,edit,object(),"canonical",anchor)
        def dispatch(*args,**kw):
            self.assertEqual(ledger.read(internal),("canonical","dispatching"))
            self.assertEqual(kw["expected_text"],text)
            args[4]()  # actual live app registry authorization from worker
        self.current.send_button.dispatch.side_effect=dispatch
        flow=ServerSendFlow(self.current,self.rooms)
        route=P+"/send-flow"
        payload={"room_id":room,"text":text,"request_id":req}
        with patch.object(main,"_server_send_flow",flow), \
                patch("app.handler.server_send_flow.desktop_transaction",return_value=nullcontext()), \
                patch("app.handler.server_send_flow.read_native_draft",return_value=""):
            received=self.client.post(route,json=payload,headers=headers)
            self.assertEqual(received.status_code,202,received.text)
            self.assertTrue(ledger.read(internal))
            # Repeated submission is status-only during or after the worker.
            self.assertEqual(self.client.post(route,json=payload,headers=headers).status_code,202)
            deadline=time.monotonic()+5
            while time.monotonic()<deadline:
                response=self.client.get(route+"/"+req,headers=headers)
                self.assertEqual(response.status_code,200,response.text)
                body=response.json()
                if body["state"] not in {"queued","running","verifying"}: break
                time.sleep(.03)
            self.assertEqual(body["state"],"outgoing_bubble_verified",body)
            self.assertTrue(body["composer_empty_verified"] and body["outgoing_verified"])
            self.assertFalse(body["delivery_verified"])
        self.current.draft.assert_called_once()
        self.current.send_button.dispatch.assert_called_once()
        self.assertEqual(ledger.read(internal)[1],"outgoing_bubble_verified")
        self.assertNotIn(text.encode(),ledger.path.read_bytes())

    def test_recent_room_http_reports_exact_search_state_without_guessed_rooms(self):
        from types import SimpleNamespace
        from app.handler.app_rooms import AppRooms
        from tests.handler.test_app_rooms import frame
        headers=self.native()
        principal=self.registry.authorize(headers["X-Kakao-Device-Authorization"])
        durable=self.registry.add_favorite(principal,"Alpha")
        service=AppRooms(self.current,registry=self.registry)
        observed=frame()
        observed["rows"][0][10]=0
        active=SimpleNamespace(shell="shell",identity=("hwnd","pid"),geometry=(0,0,400,640),
                               snapshot_names=lambda *args:observed)
        service._main=Mock(return_value=active)
        with patch.object(main,"_app_rooms",service),patch("app.handler.app_rooms.desktop_transaction",return_value=nullcontext()):
            rejected=self.client.get(P+"/rooms",headers=headers)
            self.assertEqual(rejected.status_code,200,rejected.text)
            data=rejected.json()
            self.assertEqual(data["list_reason"],"app_search_value_unverified")
            self.assertEqual(data["rooms"],[])
            self.assertEqual(data["favorites"][0]["id"],durable["id"])
            self.assertFalse(data["favorites"][0]["can_open"])
            observed["rows"][0][10]=512
            result=self.client.get(P+"/rooms",headers=headers)
            self.assertEqual(result.status_code,200,result.text)
            self.assertEqual(result.json()["list_state"],"read")
            self.assertEqual(len(result.json()["rooms"]),2)
            self.assertFalse(result.json()["favorites"][0]["can_open"])

    def test_route_protection_and_generic_auth_separation(self):
        self.assertEqual(upstream_for("v1/desktop-app/rooms"),DESKTOP_URL)
        self.assertEqual(self.client.get(P+"/rooms").status_code,401)
        self.assertEqual(self.client.get("/v1/desktop/chat-send/app-rooms",headers=ADMIN).status_code,401)
        namespaced=self.native()
        self.assertEqual(self.client.get(P+"/rooms",headers=namespaced).status_code,200)
        self.assertEqual(self.client.get("/v1/desktop/chat-send/current-room",headers=namespaced).status_code,401)
        self.assertEqual(self.client.post(A+"/issue",headers=ADMIN,json={"name":"x"}).status_code,404)
        self.assertEqual(self.client.post(P+"/lifecycle",headers=namespaced,json={"action":"stop","request_id":str(uuid4()),"confirm":"KAKAO_CLIENT_ONLY"}).status_code,422)
        self.assertEqual(self.client.get(A+"/devices",headers=ADMIN).status_code,404)
        self.assertEqual(self.client.post(P+"/session/logout",headers=namespaced,json={}).status_code,200)
        self.assertEqual(self.client.get(P+"/rooms",headers=namespaced).status_code,401)
        self.assertEqual(self.client.post(P+"/session",headers={"X-Kakao-Device-Authorization":namespaced["X-Kakao-Device-Authorization"]},json={}).status_code,200)

    def test_device_binding_and_revoke(self):
        first=self.native(); second=self.native()
        self.assertEqual(self.client.get(P+"/rooms",headers={**first,"Authorization":second["Authorization"]}).status_code,401)
        principal=self.registry.authorize(first["X-Kakao-Device-Authorization"])
        self.registry.revoke(principal.subject)
        self.assertEqual(self.client.post(A+"/revoke",headers=ADMIN,json={"device_id":principal.subject}).status_code,404)
        self.assertEqual(self.client.get(P+"/rooms",headers=first).status_code,401)
        self.assertEqual(self.client.get(P+"/rooms",headers=second).status_code,200)

    def test_browser_http_only_cookie_exact_origin_and_forget(self):
        code=self.issue()
        wrong=self.client.post(P+"/enroll",json={"code":code},headers={**BROWSER,"Origin":"https://wrong.example"})
        self.assertEqual(wrong.status_code,403)
        response=self.client.post(P+"/enroll",json={"code":code},headers=BROWSER)
        self.assertEqual(response.status_code,200,response.text)
        self.assertNotIn("device_token",response.json())
        cookie=response.headers["set-cookie"]
        for prop in ("__Host-kakao_app_device=","HttpOnly","Secure","SameSite=strict","Path=/"):
            self.assertIn(prop.lower(),cookie.lower())
        self.assertEqual(response.headers["access-control-allow-credentials"],"true")
        self.assertEqual(self.client.get(P+"/device/check",headers=BROWSER).json()["registered"],True)
        self.assertEqual(self.client.get(P+"/device/check",headers={"Origin":ORIGIN}).status_code,401)
        response=self.client.post(P+"/session",headers=BROWSER,json={})
        self.assertEqual(response.status_code,200,response.text)
        headers={**BROWSER,"Authorization":"Bearer "+response.json()["session_token"]}
        self.assertEqual(self.client.get(P+"/rooms",headers=headers).status_code,200)
        self.assertEqual(self.client.get(P+"/rooms",headers={**headers,"Origin":"https://wrong.example"}).status_code,403)
        self.assertEqual(self.client.post(P+"/device/forget",headers=BROWSER,json={}).status_code,200)
        self.assertEqual(self.client.get(P+"/rooms",headers=headers).status_code,401)

    def test_browser_read_returns_separate_unparsed_original_without_send_proof(self):
        response=self.client.post(P+"/enroll",headers=BROWSER,json={"code":self.issue()})
        self.assertEqual(response.status_code,200)
        connected=self.client.post(P+"/session",headers=BROWSER,json={})
        self.assertEqual(connected.status_code,200)
        headers={**BROWSER,"Authorization":"Bearer "+connected.json()["session_token"]}
        literal="합성 발신자, 합성 본문, 오전 9:08"
        with patch.object(main.visible_bubbles,"capture",return_value={"items":[{"direction":"incoming","status":"provider_conflict","text":None,"raw_parent_name":literal,"source":None}],"state":"partial"}) as read:
            response=self.client.get(P+"/room?room_id="+"R"*32,headers=headers)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()["read_state"],"partial")
        self.assertEqual(response.json()["messages"],[{"direction":"incoming","status":"provider_conflict","text":None,"raw_parent_name":literal}])
        self.assertEqual(response.headers["cache-control"],"no-store")
        read.assert_called_once();self.current.draft.assert_not_called();self.current.send.assert_not_called()

    def test_read_only_favorite_token_http_read_only_rejects_text_and_photo_writes(self):
        from app.handler.app_rooms import AppRooms
        headers=self.native()
        principal=self.registry.authorize(headers["X-Kakao-Device-Authorization"])
        context=self.views.get(principal,headers["Authorization"])
        room="R"*32
        rooms=AppRooms(self.current,registry=self.registry)
        rooms._session(context.owner).active=(room,self.focus,"read_only")
        self.current.focus.return_value=self.focus
        synthetic={"state":"read","items":[{"direction":"incoming","status":"read","text":"synthetic"}]}
        with patch.object(main,"_app_rooms",rooms), \
             patch.object(main.visible_bubbles,"capture",return_value=synthetic) as read, \
             patch.object(main._app_photos,"send") as photo:
            r=self.client.get(P+"/room?room_id="+room,headers=headers)
            self.assertEqual(r.status_code,200,r.text)
            self.assertEqual(r.json()["room_access"],"read_only")
            self.assertEqual(r.json()["messages"],synthetic["items"])
            read.assert_called_once()
            for payload in ({"action":"draft","room_id":room,"text":"synthetic"},
                            {"action":"send","room_id":room,"text":"synthetic","request_id":str(uuid4())}):
                r=self.client.post(P+"/action",headers=headers,json=payload)
                self.assertEqual((r.status_code,r.json()["detail"]["code"]),(409,"app_room_read_only"))
            photo_headers={**headers,"Content-Type":"image/png","X-Kakao-Room-Id":room,
                           "X-Kakao-Request-Id":str(uuid4())}
            r=self.client.post(P+"/photo",headers=photo_headers,content=b"not-an-image")
            self.assertEqual((r.status_code,r.json()["detail"]["code"]),(409,"app_room_read_only"))
            photo.assert_not_called()
        self.current.draft.assert_not_called()
        self.current.send.assert_not_called()

    def test_exact_room_stage_send_and_status_namespace(self):
        headers=self.native()
        room="R"*32
        payload={"action":"draft","room_id":room,"text":"synthetic"}
        self.assertEqual(self.client.post(P+"/action",headers=headers,json=payload).json()["state"],"draft_verified")
        args,kwargs=self.current.draft.call_args
        self.assertEqual(args[0],"synthetic")
        self.assertEqual(kwargs["expected_focus"],self.focus)
        self.assertEqual(len(kwargs["viewer"]),64)
        request_id=str(uuid4())
        payload.update(action="send",request_id=request_id)
        response=self.client.post(P+"/action",headers=headers,json=payload)
        self.assertEqual(response.json()["state"],"outgoing_bubble_verified")
        sent_id=self.current.send.call_args.args[0]
        self.assertNotEqual(sent_id,request_id)
        self.assertEqual(self.current.send.call_args.kwargs["app_binding"][0],self.focus)
        self.assertEqual(len(self.current.send.call_args.kwargs["app_binding"][1]),32)
        with patch.object(main._web_chat_send,"status",return_value="outgoing_bubble_verified") as status:
            self.assertEqual(self.client.get(P+"/send/"+request_id,headers=headers).status_code,200)
            status.assert_called_once_with(sent_id)
        # Wrong/expired room evidence must not enter a new draft or send.
        self.rooms.guard_room.side_effect=main.NamedChatError("app_room_changed")
        self.assertEqual(self.client.post(P+"/action",headers=headers,json=payload).status_code,409)
        self.current.send.assert_called_once()
        self.ledger.block_unattempted.assert_called_with(sent_id)
        self.assertEqual(self.client.post(P+"/action",headers=headers,json={**payload,"text":"line\rbreak"}).status_code,422)

    def test_multiline_request_canonicalized_before_length_and_send_digest(self):
        import hashlib
        headers=self.native()
        raw="a\r\n"*256 # 768 wire characters, 512 canonical scalars
        canonical="a\n"*256
        payload={"action":"draft","room_id":"R"*32,"text":raw}
        draft=self.client.post(P+"/action",headers=headers,json=payload)
        self.assertEqual(draft.json()["state"],"draft_verified")
        self.current.draft.assert_called_once()
        self.assertEqual(self.current.draft.call_args.args[0],canonical)
        self.current.send.assert_not_called()
        send=self.client.post(P+"/action",headers=headers,json={**payload,"action":"send",
                              "request_id":str(uuid4())})
        self.assertEqual(send.status_code,200,send.text)
        self.assertEqual(self.current.send.call_args.kwargs["app_binding"][1],
                         hashlib.sha256(canonical.encode()).digest())
        for invalid in (raw+"a","line\rline","a\t","a\u2028","\n\n",123):
            self.assertEqual(self.client.post(P+"/action",headers=headers,json={**payload,"text":invalid}).status_code,422)
        self.current.draft.assert_called_once()
        self.current.send.assert_called_once()

    def test_status_login_only_from_native_proof_and_logout_refused(self):
        headers=self.native()
        with self.status_fixture(stage="complete",runtime="process_running",ready=True), patch.object(main,"account_state",return_value="logged_in"):
            self.assertEqual(self.client.get(P+"/status",headers=headers).json()["account_state"],"logged_in")
        self.assertEqual(self.client.post(P+"/kakao/logout",headers=headers,json={"confirm":True}).json()["detail"]["code"],"app_kakao_logout_unverified")
        self.assertEqual(self.client.post(P+"/kakao/login",headers=headers,json={"username":"sensitive-invalid-value","password":123}).json(),{"detail":{"code":"direct_kakao_login_removed"}})


    def test_exact_favorite_rebind_is_bound_to_device_principal(self):
        headers=self.native()
        room="R"*32
        favorite="F"*32
        self.assertEqual(self.client.post(P+"/rooms",headers=headers,json={"action":"rebind","id":room}).status_code,422)
        self.assertEqual(self.client.post(P+"/rooms",headers=headers,json={"action":"open","id":room,"favorite_id":favorite}).status_code,422)
        self.rooms.action.assert_not_called()
        result=self.client.post(P+"/rooms",headers=headers,json={"action":"rebind","id":room,"favorite_id":favorite})
        self.assertEqual(result.status_code,200)
        args,kwargs=self.rooms.action.call_args
        self.assertEqual(args[1:3],("rebind",room))
        self.assertEqual(kwargs["favorite_id"],favorite)
        self.assertEqual(kwargs["principal"],self.registry.authorize(headers["X-Kakao-Device-Authorization"]))



    def test_registered_room_requests_are_fifo_and_never_overlap(self):
        import asyncio,threading
        import httpx
        headers=[self.native(),self.native(),self.native()]
        events=[]
        entered=threading.Event()
        release=threading.Event()
        def stage(owner,action,ticket,auth,**kwargs):
            events.append(("start",ticket[0]))
            if ticket[0]=="A":
                entered.set()
                self.assertTrue(release.wait(3))
            auth()
            events.append(("end",ticket[0]))
            return {"state":"opened"}
        self.rooms.action.side_effect=stage
        async def check():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),base_url="https://api.bluewaikiki.top") as web:
                def request(i):
                    return web.post(P+"/rooms",headers=headers[i],json={"action":"open","id":chr(65+i)*32})
                first=asyncio.create_task(request(0))
                self.assertTrue(await asyncio.to_thread(entered.wait,2))
                second=asyncio.create_task(request(1))
                await asyncio.sleep(.08)
                third=asyncio.create_task(request(2))
                await asyncio.sleep(.08)
                self.assertEqual(events,[("start","A")])
                release.set()
                results=await asyncio.gather(first,second,third)
                self.assertEqual([r.status_code for r in results],[200,200,200])
                self.assertEqual(events,[("start","A"),("end","A"),("start","B"),("end","B"),("start","C"),("end","C")])
        with patch.object(main,"_room_queue",asyncio.Lock()),              patch.object(main,"_explicit_room_navigation_guard",side_effect=lambda auth:auth()):
            try: asyncio.run(check())
            finally: release.set()

    def test_queue_wait_expiry_never_dispatches_second_request(self):
        import asyncio,threading
        import httpx
        headers=[self.native(),self.native()]
        events=[];entered=threading.Event();release=threading.Event()
        def stage(owner,action,ticket,auth,**kwargs):
            events.append(ticket[0])
            if ticket[0]=="A":
                entered.set()
                self.assertTrue(release.wait(3))
            auth()
            return {"state":"opened"}
        self.rooms.action.side_effect=stage
        async def check():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),base_url="https://api.bluewaikiki.top") as web:
                def request(i):
                    return web.post(P+"/rooms",headers=headers[i],json={"action":"open","id":chr(65+i)*32})
                first=asyncio.create_task(request(0))
                self.assertTrue(await asyncio.to_thread(entered.wait,2))
                second=await request(1)
                self.assertEqual(second.status_code,504)
                self.assertEqual(second.json()["detail"]["code"],"room_queue_timeout")
                self.assertEqual(events,["A"])
                release.set()
                self.assertEqual((await first).status_code,504)
                self.assertEqual((await request(1)).status_code,200)
                self.assertEqual(events,["A","B"])
        with patch.object(main,"_room_queue",asyncio.Lock()),patch.object(main,"FAVORITE_DEADLINE",.4),              patch.object(main,"_explicit_room_navigation_guard",side_effect=lambda auth:auth()):
            try: asyncio.run(check())
            finally: release.set()

    def test_favorite_search_actions_binding_and_repeated_navigation_guards(self):
        headers=self.native()
        f="F"*32
        nonce="N"*32
        path=P+"/rooms"
        begin={"action":"favorite_open","id":f}
        confirm={"action":"favorite_confirm","id":nonce,"favorite_id":f}
        cancel={"action":"favorite_cancel","id":nonce,"favorite_id":f}
        self.assertEqual(self.client.post(path,json=begin).status_code,401)
        for bad in ({**begin,"favorite_id":f},
                    {"action":"favorite_confirm","id":nonce},
                    {"action":"favorite_cancel","id":nonce},
                    {**confirm,"query":"synthetic"},
                    {**confirm,"hwnd":99}):
            self.assertEqual(self.client.post(path,headers=headers,json=bad).status_code,422)
        self.rooms.action.assert_not_called()
        with patch.object(main.privileged_viewers,"has_live",return_value=False), \
                patch.object(main._server_send_flow,"busy",return_value=False), \
                patch.object(main,"lifecycle_busy",return_value=False), \
                patch.object(main,"reinstall_in_progress",return_value=False), \
                patch.object(main,"restart_pending",False):
            def stage(*args,refresh_guard,**kwargs):
                self.assertEqual(kwargs["principal"],self.registry.authorize(headers["X-Kakao-Device-Authorization"]))
                args[3]()
                refresh_guard()
                return {"state":"favorite_candidate","favorite_id":f,"confirmation_id":nonce}
            self.rooms.action.side_effect=stage
            for body in (begin,{**begin,"action":"favorite_open_auto"},{**begin,"action":"favorite_prepare_auto"},{**begin,"action":"favorite_bind_search"},confirm,{**confirm,"action":"favorite_confirm_visible"},{**confirm,"action":"favorite_confirm_existing"},{**confirm,"action":"favorite_open_recent"},{**confirm,"action":"favorite_confirm_write"},{**confirm,"action":"favorite_select_auto"},{**confirm,"action":"favorite_cleanup_auto"},{**confirm,"action":"favorite_select_write"},{**confirm,"action":"favorite_cleanup_write"},cancel):
                self.assertEqual(self.client.post(path,headers=headers,json=body).status_code,200)
                args,kwargs=self.rooms.action.call_args
                self.assertEqual(args[1:3],(body["action"],body["id"]))
                self.assertEqual(kwargs["favorite_id"],body.get("favorite_id"))
            self.rooms.action.reset_mock()
            # The guard rechecks after entry and is passed into every native
            # step. A new manual lease during action must stop native work.
            with patch.object(main.privileged_viewers,"has_live",side_effect=[False,True]):
                res=self.client.post(path,headers=headers,json=confirm)
                self.assertEqual(res.status_code,409)
                self.assertEqual(res.json()["detail"]["code"],"app_recent_manual_active")
            self.rooms.action.assert_called_once()
            self.rooms.action.reset_mock()
            with patch.object(main._server_send_flow,"busy",return_value=True):
                res=self.client.post(path,headers=headers,json=begin)
                self.assertEqual(res.status_code,409)
                self.assertEqual(res.json()["detail"]["code"],"app_recent_send_pending")
            self.rooms.action.assert_not_called()
            with patch.object(main,"_favorite_clock",side_effect=[0.,0.,106.]):
                res=self.client.post(path,headers=headers,json=confirm)
                self.assertEqual(res.status_code,409)
                self.assertEqual(res.json()["detail"]["code"],"app_favorite_deadline")
            self.rooms.action.reset_mock()
            with patch.object(main,"lifecycle_busy",return_value=True):
                res=self.client.post(path,headers=headers,json=begin)
                self.assertEqual(res.status_code,409)
                self.assertEqual(res.json()["detail"]["code"],"app_recent_lifecycle_busy")
            self.rooms.action.assert_not_called()

    def test_browser_favorite_scope_is_stable_noncredential_and_shared_mutations(self):
        enrolled=self.client.post(P+"/enroll",headers=BROWSER,json={"code":self.issue()})
        self.assertEqual(enrolled.status_code,200)
        scope=enrolled.json()["favorite_scope_id"]
        self.assertRegex(scope,r"^[0-9a-f]{64}$")
        token=self.client.cookies.get("__Host-kakao_app_device")
        principal=self.registry.authorize("Bearer "+token)
        self.assertNotIn("device_token",enrolled.json())
        self.assertNotIn("device_id",enrolled.json())
        self.assertNotIn(token,enrolled.text)
        self.assertNotEqual(scope,principal.subject)
        self.assertNotEqual(scope,principal.token_digest)
        self.assertEqual(self.client.get(P+"/device/check",headers=BROWSER).json()["favorite_scope_id"],scope)
        session=self.client.post(P+"/session",headers=BROWSER,json={})
        self.assertEqual(session.json()["favorite_scope_id"],scope)
        headers={**BROWSER,"Authorization":"Bearer "+session.json()["session_token"]}
        for payload in [{"action":"favorite","id":"R"*32},{"action":"unfavorite","id":"F"*32},
                        {"action":"rebind","id":"R"*32,"favorite_id":"F"*32}]:
            result=self.client.post(P+"/rooms",headers=headers,json=payload)
            self.assertEqual(result.status_code,200)
            self.assertEqual(self.rooms.action.call_args.kwargs["principal"],principal)
        self.client.post(P+"/rooms",headers=headers,json={"action":"open","id":"R"*32})
        self.assertNotIn("persist_favorites",self.rooms.action.call_args.kwargs)
        self.assertEqual(self.client.post(P+"/session",headers=BROWSER,json={}).json()["favorite_scope_id"],scope)
        self.registry.revoke(principal.subject)
        denied=self.client.get(P+"/device/check",headers=BROWSER)
        self.assertEqual(denied.status_code,401)
        self.assertNotIn("favorite_scope_id",denied.json())
        second=self.client.post(P+"/enroll",headers=BROWSER,json={"code":self.issue()})
        self.assertNotEqual(second.json()["favorite_scope_id"],scope)
        native=self.native()
        checked=self.client.get(P+"/device/check",headers=native)
        self.assertNotIn("favorite_scope_id",checked.json())
        receipt=self.client.post(P+"/session",headers={"X-Kakao-Device-Authorization":native["X-Kakao-Device-Authorization"]},json={})
        self.assertNotIn("favorite_scope_id",receipt.json())


    def test_initial_saved_favorites_metadata_only_requires_live_registered_viewer(self):
        path=P+"/favorites"
        self.assertEqual(upstream_for(path.lstrip("/")),DESKTOP_URL)
        with patch.object(main,"desktop_transaction",side_effect=AssertionError("no native transaction")), \
             patch.object(main,"account_state",side_effect=AssertionError("no account UIA")):
            self.assertEqual(self.client.get(path).status_code,401)
            headers=self.native()
            principal=self.registry.authorize(headers["X-Kakao-Device-Authorization"])
            a=self.registry.add_favorite(principal,"Synthetic A","unknown")
            b=self.registry.add_favorite(principal,"Synthetic B","group")
            expected={"state":"favorites","favorite_scope":"shared","favorites":[
                {"id":r["id"],"favorite_id":r["id"],"name":r["name"],"label":r["name"],
                 "kind":r["kind"],"favorite":True,"can_open":False}
                for r in self.registry.list_favorites(principal)]}
            self.assertEqual(self.client.get(path,headers={"X-Kakao-Device-Authorization":headers["X-Kakao-Device-Authorization"]}).status_code,401)
            reply=self.client.get(path,headers=headers)
            self.assertEqual(reply.status_code,200,reply.text)
            self.assertEqual(reply.json(),expected)
            self.assertEqual(reply.headers["Cache-Control"],"no-store")
            self.assertNotIn("room_id",reply.text)
            self.assertNotIn("created_at",reply.text)
            self.assertEqual(self.client.post(path,headers=headers,json={}).status_code,405)
            other=self.native()
            self.assertEqual(self.client.get(path,headers=other).json(),expected)
            bad={**headers,"Authorization":other["Authorization"]}
            self.assertEqual(self.client.get(path,headers=bad).status_code,401)
            self.registry.revoke(principal.subject)
            self.assertEqual(self.client.get(path,headers=headers).status_code,401)
            self.assertEqual(self.client.get(path,headers=other).json(),expected)
        self.rooms.list.assert_not_called()
        self.rooms.action.assert_not_called()
        self.current.assert_not_called()
        self.assertNotEqual(a["id"],b["id"])

    def test_initial_saved_favorites_browser_origin_cookie_and_session(self):
        path=P+"/favorites"
        response=self.client.post(P+"/enroll",headers=BROWSER,json={"code":self.issue()})
        self.assertEqual(response.status_code,200)
        principal=self.registry.authorize("Bearer "+self.client.cookies.get("__Host-kakao_app_device"))
        self.registry.add_favorite(principal,"Synthetic browser favorite","self")
        self.assertEqual(self.client.get(path,headers=BROWSER).status_code,401)
        viewer=self.client.post(P+"/session",headers=BROWSER,json={}).json()["session_token"]
        headers={**BROWSER,"Authorization":"Bearer "+viewer}
        self.assertEqual(self.client.get(path,headers={**headers,"Origin":"https://wrong.invalid"}).status_code,403)
        result=self.client.get(path,headers=headers)
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(len(result.json()["favorites"]),1)
        self.assertFalse(result.json()["favorites"][0]["can_open"])
        self.client.post(P+"/session",headers=BROWSER,json={})
        self.assertEqual(self.client.get(path,headers=headers).status_code,401)
        self.rooms.list.assert_not_called()
        self.rooms.action.assert_not_called()

    def test_browser_local_favorite_import_scope_receipt_cross_device_and_tombstone(self):
        enrolled=self.client.post(P+"/enroll",headers=BROWSER,json={"code":self.issue()})
        scope=enrolled.json()["favorite_scope_id"]
        principal=self.registry.authorize("Bearer "+self.client.cookies.get("__Host-kakao_app_device"))
        session=self.client.post(P+"/session",headers=BROWSER,json={}).json()["session_token"]
        headers={**BROWSER,"Authorization":"Bearer "+session}
        local_id=str(uuid4())
        body={"scope_id":scope,"items":[{"id":local_id,"name":"Synthetic metadata","kind":"group"}]}
        path=P+"/favorites/migrate"
        self.assertEqual(upstream_for(path.lstrip("/")),DESKTOP_URL)
        self.assertEqual(self.client.post(path,headers=BROWSER,json=body).status_code,401)
        self.assertEqual(self.client.post(path,headers={**headers,"Origin":"https://wrong.invalid"},json=body).status_code,403)
        self.assertEqual(self.client.post(path,headers=headers,json={**body,"scope_id":"f"*64}).status_code,409)
        result=self.client.post(path,headers=headers,json=body)
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json(),{"state":"migrated","imported":1,"already_handled":0})
        other=self.native()
        other_principal=self.registry.authorize(other["X-Kakao-Device-Authorization"])
        saved=self.registry.list_favorites(other_principal)
        self.assertEqual(len(saved),1)
        self.assertEqual(saved[0]["kind"],"unknown")
        self.assertNotEqual(saved[0]["id"],local_id)
        self.assertEqual(self.client.post(path,headers=other,json=body).status_code,403)
        self.registry.delete_favorite(other_principal,saved[0]["id"])
        again=self.client.post(path,headers=headers,json=body)
        self.assertEqual(again.status_code,200,again.text)
        self.assertEqual(again.json(),{"state":"migrated","imported":0,"already_handled":1})
        self.assertEqual(self.registry.list_favorites(other_principal),[])
        self.registry.revoke(principal.subject)
        self.assertEqual(self.client.post(path,headers=headers,json=body).status_code,401)
