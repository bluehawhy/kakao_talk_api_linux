"""Actual ASGI browser privilege entry points and gateway path isolation."""
from contextlib import ExitStack, nullcontext
from tempfile import TemporaryDirectory
from threading import Event
import time
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
import httpx

from app import main, gateway
from app.handler.app_device_auth import DeviceRegistry
from app.handler.app_viewer_session import AppViewerSessions
from app.handler.privileged_viewer import PrivilegedViewers, DEVICE_COOKIE, SCREEN_COOKIE
from app.handler.tab_jobs import TabJobs

APP="/v1/desktop-app"
DEV="/v1/desktop/privileged"
BROWSER={"Origin":"https://app.bluewaikiki.top","X-Kakao-App-Browser":"1"}
SERVICE="synthetic-private-service-token-0123456789"
SCREEN={"Origin":"https://api.bluewaikiki.top","X-Kakao-Viewer-Service":SERVICE}


class RegisteredPrivilegeHttpTests(TestCase):
    def setUp(self):
        self.stack=self.enterContext(ExitStack())
        folder=self.enterContext(TemporaryDirectory())
        self.registry=DeviceRegistry(folder+"/devices")
        self.views=AppViewerSessions(self.registry)
        self.privileged=PrivilegedViewers(self.registry,self.views)
        for name,value in [("device_registry",self.registry),("authorize_app_device",self.registry.authorize),
                           ("app_viewers",self.views),("privileged_viewers",self.privileged)]:
            self.stack.enter_context(patch.object(main,name,value))
        self.stack.enter_context(patch.dict("os.environ",{"KAKAO_CONTROL_TOKEN":SERVICE}))
        self.client=TestClient(main.app,base_url="https://api.bluewaikiki.top")
        self.addCleanup(self.client.close)
        self.generic=self.stack.enter_context(patch.object(main.httpx,"get",return_value=Mock(status_code=200)))

    def enroll(self,client=None):
        client=client or self.client
        result=client.post(APP+"/enroll",headers=BROWSER,json={"code":self.registry.issue("Synthetic PC")["code"]})
        self.assertEqual(result.status_code,200,result.text)
        session=client.post(APP+"/session",headers=BROWSER,json={})
        self.assertEqual(session.status_code,200,session.text)
        return {**BROWSER,"Authorization":"Bearer "+session.json()["session_token"]}

    def privilege(self,app_headers,client=None):
        client=client or self.client
        result=client.post(APP+"/privileged/session",headers=app_headers,json={})
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(set(result.json()),{"session_token","expires_at"})
        self.assertLessEqual(result.json()["expires_at"],time.time()+900)
        cookie=result.headers["set-cookie"].lower()
        for prop in (SCREEN_COOKIE.lower()+"=","httponly","secure","samesite=strict","path=/"):
            self.assertIn(prop,cookie)
        self.assertNotIn(client.cookies.get(SCREEN_COOKIE),result.text)
        return {**BROWSER,"Authorization":"Bearer "+result.json()["session_token"]}

    def test_browser_issue_scope_and_separate_screen_check(self):
        self.assertEqual(self.client.post(APP+"/privileged/session",headers=BROWSER,json={}).status_code,401)
        app_headers=self.enroll()
        self.assertEqual(self.client.get(DEV+"/validate",headers=app_headers).status_code,401)
        wrong={**app_headers,"Origin":"https://wrong.example"}
        self.assertEqual(self.client.post(APP+"/privileged/session",headers=wrong,json={}).status_code,403)
        developer=self.privilege(app_headers)
        self.assertEqual(self.client.get(DEV+"/validate",headers=developer).json()["valid"],True)
        self.assertEqual(self.client.get(APP+"/rooms",headers=developer).status_code,401)
        self.assertEqual(self.client.get("/internal/registered-screen/validate",headers=SCREEN).status_code,200)
        self.assertEqual(self.client.get("/internal/registered-screen/validate",headers={"Origin":SCREEN["Origin"]}).status_code,403)
        self.assertEqual(self.client.get("/internal/registered-screen/validate",headers={**SCREEN,"Origin":BROWSER["Origin"]}).status_code,403)
        checker={**developer,"X-Kakao-Viewer-Service":SERVICE}
        self.assertEqual(self.client.get("/internal/registered-developer/validate",headers=checker).status_code,200)
        self.assertEqual(self.client.get("/internal/registered-developer/validate",headers=developer).status_code,403)
        self.assertEqual(self.client.post(DEV+"/logout",headers=developer).status_code,200)
        self.assertEqual(self.client.get(DEV+"/validate",headers=developer).status_code,401)
        self.assertEqual(self.client.get("/internal/registered-screen/validate",headers=SCREEN).status_code,401)
        self.generic.assert_not_called()

    def test_owned_favorite_candidate_fences_privileged_screen_issue(self):
        headers=self.enroll()
        with patch.object(main._app_rooms,"favorite_search_active",return_value=True):
            result=self.client.post(APP+"/privileged/session",headers=headers,json={})
            self.assertEqual(result.status_code,409)
            self.assertEqual(result.json()["detail"]["code"],"app_favorite_search_pending")
            self.assertIsNone(self.client.cookies.get(SCREEN_COOKIE))
        with patch.object(main._app_rooms,"favorite_search_active",return_value=False):
            self.privilege(headers)

    def test_device_cross_session_replacement_revocation_and_native_rejected(self):
        first=self.enroll(); dev1=self.privilege(first)
        old_cookie=self.client.cookies.get(DEVICE_COOKIE)
        old_screen=self.client.cookies.get(SCREEN_COOKIE)
        client2=TestClient(main.app,base_url="https://api.bluewaikiki.top")
        self.addCleanup(client2.close)
        second=self.enroll(client2); dev2=self.privilege(second,client2)
        self.assertEqual(client2.get(DEV+"/validate",headers=dev1).status_code,401)
        self.assertEqual(client2.get(DEV+"/validate",headers=dev2).status_code,200)
        self.assertEqual(self.client.get("/internal/registered-screen/validate",
                         headers={**SCREEN,"Cookie":DEVICE_COOKIE+"="+old_cookie+"; "+SCREEN_COOKIE+"="+client2.cookies.get(SCREEN_COOKIE)}).status_code,401)
        self.privilege(first)
        self.assertEqual(self.client.get(DEV+"/validate",headers=dev1).status_code,401)
        self.assertEqual(self.client.get("/internal/registered-screen/validate",
                         headers={**SCREEN,"Cookie":DEVICE_COOKIE+"="+old_cookie+"; "+SCREEN_COOKIE+"="+old_screen}).status_code,401)
        principal=self.registry.authorize("Bearer "+client2.cookies.get(DEVICE_COOKIE))
        self.registry.revoke(principal.subject)
        self.assertEqual(client2.get(DEV+"/validate",headers=dev2).status_code,401)
        native=TestClient(main.app,base_url="https://api.bluewaikiki.top")
        self.addCleanup(native.close)
        data=native.post(APP+"/enroll",json={"code":self.registry.issue("Native PC")["code"]}).json()
        native_headers={"X-Kakao-Device-Authorization":"Bearer "+data["device_token"]}
        result=native.post(APP+"/session",headers=native_headers,json={})
        native_headers["Authorization"]="Bearer "+result.json()["session_token"]
        self.assertEqual(native.post(APP+"/privileged/session",headers=native_headers,json={}).status_code,403)
        self.assertEqual(native.post(APP+"/privileged/session",headers={**BROWSER,"Authorization":native_headers["Authorization"],
                         "Cookie":DEVICE_COOKIE+"="+data["device_token"]},json={}).status_code,403)

    def test_expiry_parent_logout_and_deferred_worker_rechecks(self):
        first=self.enroll(); developer=self.privilege(first)
        with patch("app.handler.privileged_viewer.time.time",return_value=time.time()+901):
            self.assertEqual(self.client.get(DEV+"/validate",headers=developer).status_code,401)
        developer=self.privilege(first)
        reached,release=Event(),Event()
        jobs=TabJobs()
        def navigate(action,auth,**kwargs):
            auth();reached.set()
            if not release.wait(3):
                raise AssertionError("synthetic worker timeout")
            auth()
            return {"state":"synthetic"}
        with patch.object(main,"_tab_jobs",jobs),patch.object(main.uia_navigation,"navigate_uia",side_effect=navigate):
            start=self.client.post("/v1/desktop/chat-send/navigation?deferred=true",
                                   headers=developer,json={"action":"chat_tab"})
            self.assertEqual(start.status_code,202,start.text)
            self.assertTrue(reached.wait(3))
            self.assertEqual(self.client.post(APP+"/session/logout",headers=first,json={}).status_code,200)
            release.set()
            deadline=time.monotonic()+3
            job=jobs.jobs[start.json()["job_id"]]
            while job.result is None and time.monotonic()<deadline: time.sleep(.01)
            self.assertIsNotNone(job.result)
            self.assertEqual(job.result.status_code,401)
        self.assertEqual(self.client.get(DEV+"/validate",headers=developer).status_code,401)
        self.assertEqual(self.client.get("/internal/registered-screen/validate",headers=SCREEN).status_code,401)
        self.generic.assert_not_called()

    def test_browser_forget_invalidates_existing_screen_even_if_original_cookies_retained(self):
        first=self.enroll();self.privilege(first)
        cookie=self.client.cookies.get(DEVICE_COOKIE)
        screen=self.client.cookies.get(SCREEN_COOKIE)
        response=self.client.post(APP+"/device/forget",headers=BROWSER,json={})
        self.assertEqual(response.status_code,200)
        raw=DEVICE_COOKIE+"="+cookie+"; "+SCREEN_COOKIE+"="+screen
        self.assertEqual(self.client.get("/internal/registered-screen/validate",
                                         headers={**SCREEN,"Cookie":raw}).status_code,401)

    def test_gateway_forget_preserves_both_cookie_deletions(self):
        proxy=TestClient(gateway.app,base_url="https://api.bluewaikiki.top")
        self.addCleanup(proxy.close)
        original=httpx.AsyncClient
        def local(*args,**kwargs):
            return original(transport=httpx.ASGITransport(app=main.app),base_url="http://desktop")
        with patch("app.viewer.screen_transport.client",side_effect=local),patch.object(gateway.httpx,"AsyncClient",side_effect=local):
            app_headers=self.enroll(proxy)
            developer=self.privilege(app_headers,proxy)
            raw=DEVICE_COOKIE+"="+proxy.cookies.get(DEVICE_COOKIE)+"; "+SCREEN_COOKIE+"="+proxy.cookies.get(SCREEN_COOKIE)
            self.assertEqual(proxy.get(DEV+"/validate",headers=developer).status_code,200)
            response=proxy.post(APP+"/device/forget",headers=BROWSER,json={})
            self.assertEqual(response.status_code,200)
            cookies=response.headers.get_list("set-cookie")
            self.assertEqual(len(cookies),2)
            self.assertEqual({value.split("=",1)[0] for value in cookies},{DEVICE_COOKIE,SCREEN_COOKIE})
            self.assertTrue(all("Max-Age=0" in value for value in cookies))
            self.assertIsNone(proxy.cookies.get(DEVICE_COOKIE))
            self.assertIsNone(proxy.cookies.get(SCREEN_COOKIE))
            self.assertEqual(proxy.get(APP+"/device/check",headers=BROWSER).status_code,401)
            self.assertEqual(proxy.get(DEV+"/validate",headers={**developer,"Cookie":raw}).status_code,401)
            self.assertEqual(self.client.get("/internal/registered-screen/validate",headers={**SCREEN,"Cookie":raw}).status_code,401)
        self.generic.assert_not_called()

    def test_gateway_private_preflight_and_unapproved_routes(self):
        app_headers=self.enroll(); developer=self.privilege(app_headers)
        cookie=self.client.cookies.get(DEVICE_COOKIE)
        external={**developer,"Cookie":DEVICE_COOKIE+"="+cookie}
        proxy=TestClient(gateway.app,base_url="https://api.bluewaikiki.top")
        self.addCleanup(proxy.close)
        original=httpx.AsyncClient
        def local(*args,**kwargs):
            return original(transport=httpx.ASGITransport(app=main.app),base_url="http://desktop")
        # Both the gateway preflight and actual forward cross synthetic ASGI,
        # never the network. The service marker supplied externally is stripped.
        with patch("app.viewer.screen_transport.client",side_effect=local),patch.object(gateway.httpx,"AsyncClient",side_effect=local):
            self.assertEqual(proxy.get(DEV+"/validate",headers=external).status_code,200)
            self.assertEqual(proxy.get(DEV+"/validate",headers=developer).status_code,401)
            self.assertEqual(proxy.get(DEV+"/validate",headers={**external,"Authorization":"Bearer "+"A"*43}).status_code,401)
            self.assertEqual(proxy.get(DEV+"/validate",headers={**external,"Origin":"https://wrong.example"}).status_code,403)
            self.assertEqual(proxy.get("/v1/desktop/session/credentials",headers=external).status_code,410)
            self.assertEqual(proxy.post("/v1/desktop/session",headers=external,json={}).status_code,410)
            self.assertEqual(proxy.get("/internal/registered-screen/validate",headers=external).status_code,404)
            self.assertEqual(proxy.get("/internal/registered-developer/validate",headers=external).status_code,404)
            self.assertEqual(proxy.request("DELETE","/v1/wine/data",headers=external,json={}).status_code,403)
            self.assertEqual(proxy.put("/v1/desktop",headers=external,json={}).status_code,403)
            self.assertEqual(proxy.post("/v1/desktop/chat-history/reviewed/save",headers=external,json={}).status_code,403)
        self.generic.assert_not_called()

    def test_verified_developer_action_invokes_existing_guard_not_native_bearer(self):
        app_headers=self.enroll(); developer=self.privilege(app_headers)
        calls=[]
        def draft(text,authorize,**kwargs):
            authorize();calls.append(text)
            return {"state":"draft_verified"}
        with patch.object(main._current_chat,"draft",side_effect=draft):
            denied=self.client.post("/v1/desktop/chat-send/current-action",headers=app_headers,
                                    json={"action":"draft","text":"Synthetic only"})
            self.assertEqual(denied.status_code,401)
            accepted=self.client.post("/v1/desktop/chat-send/current-action",headers=developer,
                                      json={"action":"draft","text":"Synthetic only"})
            self.assertEqual(accepted.status_code,200,accepted.text)
            self.assertEqual(calls,["Synthetic only"])
        proxy=TestClient(gateway.app,base_url="https://api.bluewaikiki.top")
        self.addCleanup(proxy.close)
        with patch.object(gateway,"_registered_developer_valid",return_value=None):
            result=proxy.get(DEV+"/validate",headers=developer)
            self.assertEqual(result.status_code,503)
            self.assertEqual(result.json()["detail"]["code"],"privileged_validation_unavailable")
        self.generic.assert_not_called()

    def test_gateway_favorite_only_receives_multiwindow_timeout(self):
        proxy=TestClient(gateway.app,base_url="https://api.bluewaikiki.top")
        self.addCleanup(proxy.close)
        original=httpx.AsyncClient
        seen=[]
        async def respond(request):
            return httpx.Response(200,json={"state":"fixture"})
        transport=httpx.MockTransport(respond)
        def client(**kw):
            seen.append(kw["timeout"])
            return original(transport=transport,**kw)
        with patch.object(gateway.httpx,"AsyncClient",side_effect=client):
            path=APP+"/rooms"
            for method,route,body,expected in [
                ("POST",path,{"action":"favorite_open","id":"F"*32},35.0),
                ("POST",path,{"action":"favorite_confirm","id":"C"*32,"favorite_id":"F"*32},35.0),
                ("POST",path,{"action":"favorite_confirm_visible","id":"C"*32,"favorite_id":"F"*32},35.0),
                ("POST",path,{"action":"favorite_confirm_existing","id":"C"*32,"favorite_id":"F"*32},35.0),
                ("POST",path,{"action":"favorite_open_recent","id":"R"*32,"favorite_id":"F"*32},35.0),
                ("POST",path,{"action":"favorite_open_auto","id":"F"*32},35.0),
                ("POST",path,{"action":"favorite_prepare_auto","id":"F"*32},35.0),
                ("POST",path,{"action":"favorite_select_auto","id":"C"*32,"favorite_id":"F"*32},35.0),
                ("POST",path,{"action":"favorite_cleanup_auto","id":"C"*32,"favorite_id":"F"*32},35.0),
                ("POST",path,{"action":"favorite_select_write","id":"C"*32,"favorite_id":"F"*32},35.0),
                ("POST",path,{"action":"favorite_cleanup_write","id":"C"*32,"favorite_id":"F"*32},35.0),
                ("POST",path,{"action":"favorite_bind_search","id":"F"*32},35.0),
                ("POST",path,{"action":"favorite_confirm_write","id":"C"*32,"favorite_id":"F"*32},35.0),
                ("POST",path,{"action":"favorite_cancel","id":"C"*32,"favorite_id":"F"*32},35.0),
                ("POST",path,{"action":"open","id":"F"*32},30.0),
                ("POST",path,{"action":"favorite_open","id":"F"*32,"query":"synthetic"},30.0),
                ("POST",APP+"/rooms/refresh",{},30.0),
                ("GET",path,None,30.0)
            ]:
                response=proxy.request(method,route,**({"json":body} if body is not None else {}))
                self.assertEqual(response.status_code,200)
                self.assertEqual(seen[-1],expected)

    def test_private_http_prefixes_never_proxy_even_with_service_header(self):
        proxy=TestClient(gateway.app,base_url="https://api.bluewaikiki.top")
        self.addCleanup(proxy.close)
        with patch.object(gateway.httpx,"AsyncClient") as upstream, \
                patch.object(gateway,"_registered_developer_valid") as checker:
            for path in ["/internal","/internal/","/internal/registered-screen/validate",
                         "/internal/registered-developer/validate","/viewer/internal",
                         "/viewer/internal/registered-websockify","/viewer/internal-registered-websockify",
                         "/%69nternal/registered-screen/validate"]:
                response=proxy.get(path,headers={**BROWSER,"X-Kakao-Viewer-Service":SERVICE})
                self.assertEqual(response.status_code,404,path)
            upstream.assert_not_called()
            checker.assert_not_called()

    def test_persisted_history_paths_and_typed_archive_action_denied(self):
        app_headers=self.enroll();developer=self.privilege(app_headers)
        proxy=TestClient(gateway.app,base_url="https://api.bluewaikiki.top")
        self.addCleanup(proxy.close)
        persisted={"/v1/desktop/chat-history/reviewed/save","/v1/desktop/chat-history/latest",
                   "/v1/desktop/chat-history/reviewed/page","/v1/desktop/chat-history/sync"}
        with patch.object(gateway.httpx,"AsyncClient") as upstream:
            for path in persisted:
                self.assertEqual(proxy.post(path,headers=developer,json={}).status_code,403,path)
            self.assertEqual(proxy.get("/v1/desktop/chat-history/12345678-1234-4123-8123-123456789abc",
                                       headers=developer).status_code,403)
            upstream.assert_not_called()
        with patch.object(main._message_history.archive,"latest") as archive:
            result=self.client.post("/v1/desktop/chat-send/current-action",headers=developer,json={"action":"archive"})
            self.assertEqual(result.status_code,403,result.text)
            result=self.client.post("/v1/desktop/chat-send/current-action",headers=developer,
                                    json={"action":"read","request_id":"12345678-1234-4123-8123-123456789abc"})
            self.assertEqual(result.status_code,403,result.text)
            archive.assert_not_called()
