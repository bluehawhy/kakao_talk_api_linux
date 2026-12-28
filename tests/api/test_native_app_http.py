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
        self.rooms.list.return_value={"state":"recent","rooms":[],"favorites":[],"favorite_scope":"device"}
        self.rooms.action.return_value={"state":"rebind","favorite_id":"F"*32}
        self.ledger=self.stack.enter_context(patch.object(main._web_chat_send,"ledger"))
        self.ledger.read.return_value=None
        self.current.draft.return_value={"state":"draft_verified"}
        self.current.send.return_value={"state":"outgoing_bubble_verified","delivery_verified":False}
        self.client=TestClient(main.app,base_url="https://api.bluewaikiki.top")
        self.addCleanup(self.client.close)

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
        self.assertEqual(self.client.post(P+"/action",headers=headers,json={**payload,"text":"line\nbreak"}).status_code,422)

    def test_status_login_only_from_native_proof_and_logout_refused(self):
        headers=self.native()
        with patch.object(main,"health",return_value={"installation":{"client_ready":True}}), patch.object(main,"account_state",return_value="logged_in"):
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
