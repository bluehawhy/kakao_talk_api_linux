import base64
import json
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI, Request, HTTPException
from fastapi.testclient import TestClient

from app import main
from app.kakao_mcp import KakaoMcp


class KakaoMcpTests(unittest.TestCase):
    def setUp(self):
        self.now = 123.0
        self.capture = Mock(return_value=b"\x89PNG\r\n\x1a\ntest frame")
        self.mcp = KakaoMcp(lambda: {"runtime": "process_running"}, self.capture, lambda: self.now)
        api = FastAPI()

        @api.api_route("/mcp", methods=["GET", "POST", "DELETE"])
        async def endpoint(request: Request):
            return await self.mcp.endpoint(request)

        self.client = TestClient(api)
        self.sid = self.session()

    def session(self):
        resp = self.rpc("initialize", {"protocolVersion":"2025-06-18"})
        self.assertEqual(resp.json()["result"]["protocolVersion"], "2025-06-18")
        return resp.headers["mcp-session-id"]

    def rpc(self, method, params=None, sid=None):
        return self.client.post("/mcp", json={"jsonrpc":"2.0","id":1,"method":method,"params":params or {}},
                                headers={"mcp-session-id":sid} if sid else {})

    def call(self, name, arguments=None, sid=None):
        return self.rpc("tools/call", {"name":name,"arguments":arguments or {}},
                        sid=sid or self.sid).json()["result"]

    def grant(self):
        req = json.loads(self.call("request_kakao_screen_access")["content"][0]["text"])
        code = self.mcp.approve(req["request_id"])["otp"]
        return code

    def test_metadata_is_safe_and_tools_do_not_act_without_owner(self):
        # 목적: 도구 목록을 읽거나 세션을 만드는 것만으로 화면을 볼 수 없어야 합니다.
        # 방법: 미승인 세션으로 세 도구를 호출하고 프레임 함수가 미실행인지 확인합니다.
        self.assertEqual(len(self.rpc("tools/list", sid=self.sid).json()["result"]["tools"]), 4)
        self.assertEqual(self.rpc("tools/list").status_code, 400)
        self.assertTrue(self.call("capture_kakao_screen")["isError"])
        self.assertTrue(self.call("get_kakao_installation_state")["isError"])
        self.assertTrue(self.call("send_message")["isError"])
        self.capture.assert_not_called()

    def test_approval_binds_to_the_session_and_code_is_one_use(self):
        # 목적: 승인 코드는 다른 세션에서 쓸 수 없고 승인 직후 재사용할 수 없어야 합니다.
        # 방법: 두 세션에서 같은 코드를 보내고 최초 승인 세션만 PNG를 받는지 확인합니다.
        code = self.grant()
        other = self.session()
        self.assertTrue(self.call("verify_kakao_screen_otp", {"otp":code}, sid=other)["isError"])
        self.assertNotIn("isError", self.call("verify_kakao_screen_otp", {"otp":code}))
        self.assertTrue(self.call("verify_kakao_screen_otp", {"otp":code})["isError"])
        self.assertTrue(self.call("capture_kakao_screen", sid=other)["isError"])
        png = self.call("capture_kakao_screen")["content"][0]
        self.assertEqual(base64.b64decode(png["data"]), self.capture.return_value)
        self.assertEqual(png["mimeType"], "image/png")

    def test_code_expiry_grant_expiry_delete_and_revoke(self):
        # 목적: 코드와 조회 권한의 만료가 실제 조회를 막고, 중간 종료가 즉시 반영돼야 합니다.
        # 방법: 가짜 시간을 전진시키고 웹의 권한 해제 및 MCP DELETE 뒤 조회를 반복합니다.
        code = self.grant()
        self.now += 180
        self.assertTrue(self.call("verify_kakao_screen_otp", {"otp":code})["isError"])
        self.call("verify_kakao_screen_otp", {"otp":self.grant()})
        self.now += 7200
        self.assertTrue(self.call("capture_kakao_screen")["isError"])
        self.call("verify_kakao_screen_otp", {"otp":self.grant()})
        self.mcp.revoke()
        self.assertTrue(self.call("capture_kakao_screen")["isError"])
        self.call("verify_kakao_screen_otp", {"otp":self.grant()})
        self.assertEqual(self.client.delete("/mcp",headers={"mcp-session-id":self.sid}).status_code,204)
        self.assertEqual(self.rpc("tools/list",sid=self.sid).status_code,404)
        self.capture.assert_not_called()

    def test_wrong_codes_and_public_browser_origins(self):
        # 목적: 무차별 코드 대입과 공개 웹 출처에서의 직접 MCP 호출을 막습니다.
        # 방법: 오답 3회 뒤 정답을 보내고 임의 Origin으로 초기화 요청을 보냅니다.
        code = self.grant()
        wrong = ("0" if code[0] != "0" else "1")+code[1:]
        for _ in range(3):
            self.assertTrue(self.call("verify_kakao_screen_otp",{"otp":wrong})["isError"])
        self.assertTrue(self.call("verify_kakao_screen_otp",{"otp":code})["isError"])
        self.assertEqual(self.client.post("/mcp",json={},headers={"origin":"https://unrelated.example"}).status_code,403)

    def test_web_approval_requires_existing_viewer_session(self):
        # 목적: 웹 화면 승인은 기존에 로그인한 가상 데스크톱 사용자만 수행합니다.
        # 방법: 기존 인증 함수만 모의 처리하고, 비인증 승인/철회와 인증된 승인 결과를 비교합니다.
        def viewer(auth):
            if auth != "Bearer example-viewer":
                raise HTTPException(401)
        web = TestClient(main.app)
        req = {"request_id":"0011223344556677"}
        with patch.object(main,"authorize_viewer_session",side_effect=viewer),patch.object(main,"dot_mcp",self.mcp):
            self.assertEqual(web.post("/v1/desktop/dot-screen/approve",json=req).status_code,401)
            self.assertEqual(web.post("/v1/desktop/dot-screen/revoke").status_code,401)
            approved=web.post("/v1/desktop/dot-screen/approve",json=req,headers={"Authorization":"Bearer example-viewer"})
            self.assertEqual(approved.status_code,200)
            self.assertEqual(approved.headers["cache-control"],"no-store")
            self.assertEqual(set(approved.json()),{"otp","expires_in"})
