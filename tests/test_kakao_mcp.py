import base64
import json
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from app import main
from app.kakao_mcp import KakaoMcp, ReadCredential


class KakaoMcpTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "grant.json"
        self.now = 1000.0
        self.credential = ReadCredential(self.path, lambda: self.now)
        self.raw = self.credential.issue()["token"]
        self.capture = Mock(return_value=b"\x89PNG\r\n\x1a\ntest frame")
        self.server = KakaoMcp(lambda: {"runtime": "process_running"}, self.capture, self.credential)
        api = FastAPI()

        @api.post("/mcp")
        async def endpoint(request: Request):
            return await self.server.endpoint(request)

        self.client = TestClient(api)

    def rpc(self, method, params=None, credential=True, origin=None):
        headers = {"Authorization": "Bearer " + self.raw} if credential else {}
        if origin:
            headers["Origin"] = origin
        return self.client.post("/mcp", json={"jsonrpc":"2.0","id":1,"method":method,"params":params or {}},
                                headers=headers)

    def call(self, name):
        return self.rpc("tools/call", {"name":name}).json()["result"]

    def test_private_token_required_and_tools_are_read_only(self):
        # 목적: 헤더가 없는 연결에는 도구나 화면이 노출되지 않아야 합니다.
        # 방법: 인증 전후로 동일한 요청을 보내고 인증 후 읽기 전용 도구만 제공하는지 확인합니다.
        self.assertEqual(self.rpc("initialize", {"protocolVersion":"2025-06-18"},False).status_code,401)
        self.assertEqual(self.rpc("tools/list",credential=False).status_code,401)
        self.assertEqual(self.rpc("initialize", {"protocolVersion":"2025-06-18"}).json()["result"]["protocolVersion"],"2025-06-18")
        tools=self.rpc("tools/list").json()["result"]["tools"]
        self.assertEqual({t["name"] for t in tools},{"get_kakao_installation_state","capture_kakao_screen"})
        self.assertTrue(all(t["annotations"]["readOnlyHint"] for t in tools))
        self.assertTrue(self.call("send_message")["isError"])
        self.assertEqual(json.loads(self.call("get_kakao_installation_state")["content"][0]["text"])["runtime"],"process_running")
        self.capture.assert_not_called()
        image=self.call("capture_kakao_screen")["content"][0]
        self.assertEqual(base64.b64decode(image["data"]),self.capture.return_value)

    def test_duration_and_restart_keep_only_the_digest(self):
        # 목적: 7일 제한과 재시작 유지가 모두 작동하고 서버에 원문 토큰을 남기지 않습니다.
        # 방법: 저장 파일과 권한을 점검하고 새 객체에서 만료 직전과 만료 시각을 검사합니다.
        self.assertNotIn(self.raw,self.path.read_text())
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode),0o600)
        restarted=ReadCredential(self.path,lambda:self.now)
        self.assertEqual(restarted.remaining(self.raw),604800)
        self.now += 604799
        self.assertEqual(restarted.remaining(self.raw),1)
        self.now += 1
        self.assertEqual(self.rpc("tools/list").status_code,401)

    def test_replacement_revocation_and_corrupt_store_fail_closed(self):
        # 목적: 재발급이나 철회 후 이전 토큰을 쓸 수 없고, 저장소 장애도 인증이 거부됩니다.
        # 방법: 재발급, 철회, 손상된 파일을 순서대로 만든 뒤 이전 토큰으로 도구를 조회합니다.
        renewed=self.credential.issue()["token"]
        self.assertEqual(self.rpc("tools/list").status_code,401)
        self.raw=renewed
        self.assertEqual(self.rpc("tools/list").status_code,200)
        self.credential.revoke()
        self.assertEqual(self.rpc("tools/list").status_code,401)
        self.path.write_text("broken")
        self.assertEqual(self.rpc("tools/list").status_code,401)

    def test_no_frame_if_token_revoked_while_capture_is_running(self):
        # 목적: 캡처 도중 권한을 끄는 경우 프레임이 전송되지 않아야 합니다.
        # 방법: 프레임 생성 함수 내부에서 철회하고 도구 결과에 이미지가 없는지 확인합니다.
        self.capture.side_effect=lambda: (self.credential.revoke() or b"\x89PNG\r\n\x1a\nsecret")
        result=self.call("capture_kakao_screen")
        self.assertTrue(result["isError"])
        self.assertEqual(result["content"][0]["type"],"text")

    def test_web_mints_only_for_viewer_and_mcp_key_cannot_reuse_viewer_api(self):
        # 목적: 기존 로그인으로만 토큰을 발급하고 토큰으로 실제 카카오톡을 조작하지 못하게 합니다.
        # 방법: 발급/철회/기존 화면 API에 세션 토큰과 MCP 토큰을 바꿔 넣어 서로 분리되는지 검사합니다.
        def viewer(auth):
            if auth != "Bearer example-viewer":
                raise HTTPException(401)
        web=TestClient(main.app)
        with patch.object(main,"authorize_viewer_session",side_effect=viewer),patch.object(main,"dot_credential",self.credential):
            self.assertEqual(web.post("/v1/desktop/dot-screen/token").status_code,401)
            self.assertEqual(web.post("/v1/desktop/dot-screen/revoke",headers={"Authorization":"Bearer "+self.raw}).status_code,401)
            self.assertEqual(web.get("/v1/desktop/screenshot",headers={"Authorization":"Bearer "+self.raw}).status_code,401)
            issued=web.post("/v1/desktop/dot-screen/token",headers={"Authorization":"Bearer example-viewer"})
            self.assertEqual(issued.status_code,200)
            self.assertEqual(issued.headers["cache-control"],"no-store")
            self.assertEqual(issued.json()["expires_in"],604800)
        self.assertEqual(self.rpc("tools/list",origin="https://other.example").status_code,403)
