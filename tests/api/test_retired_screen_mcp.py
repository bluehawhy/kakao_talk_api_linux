from pathlib import Path
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import gateway, main


class RetiredScreenshotMcpTests(unittest.TestCase):
    def test_old_mcp_and_token_routes_stop_at_gateway(self):
        # 목적: 구형 Desktop 컨테이너가 살아 있어도 외부 MCP 조회·재발급이 막힙니다.
        # 방법: 기존 경로와 하위 경로를 호출해 404 및 업스트림 호출 부재를 확인합니다.
        client = TestClient(gateway.app)
        with patch.object(gateway.httpx, "AsyncClient") as upstream:
            for method, path in (
                    ("GET", "/mcp"), ("POST", "/mcp"), ("DELETE", "/mcp"),
                    ("GET", "/mcp/"), ("POST", "/mcp/custom"),
                    ("POST", "/v1/desktop/dot-screen/token"),
                    ("POST", "/v1/desktop/dot-screen/revoke"),
                    ("POST", "/v1/desktop/dot-screen/token/")):
                with self.subTest(path=path, method=method):
                    self.assertEqual(client.request(method, path).status_code, 404)
            upstream.assert_not_called()

    def test_desktop_stops_issuing_and_existing_viewer_remains_private(self):
        # 목적: 내부 주소에서도 MCP를 쓸 수 없고 기존 뷰어 인증은 유지됩니다.
        # 방법: 테스트 키로 퇴역 경로와 기존 캡처·영역 OCR을 호출합니다.
        client = TestClient(main.app)
        headers = {"Authorization": "Bearer kmp_syntheticOldKey"}
        with patch.object(main, "DesktopControl") as desktop, patch.object(
                main.httpx, "get", return_value=type("Denied", (), {"status_code": 401})()) as validate:
            for path in ("/mcp", "/v1/desktop/dot-screen/token", "/v1/desktop/dot-screen/revoke"):
                self.assertEqual(client.post(path, headers=headers).status_code, 404)
            self.assertEqual(client.get("/v1/desktop/screenshot", headers=headers).status_code, 401)
            self.assertEqual(client.post("/v1/desktop/chat-ocr", headers=headers, json={
                "region": {"x": 0, "y": 0, "width": 320, "height": 200},
                "window_id": 1,
            }).status_code, 401)
            self.assertEqual(validate.call_count, 2)
            desktop.assert_not_called()

    def test_viewer_markup_no_longer_offer_screen_key_but_keep_chat_ocr(self):
        # 목적: 웹에 MCP 보안 키를 만드는 버튼은 없고 기존 캡처·말풍선 OCR은 남습니다.
        # 방법: HTML 소스의 퇴역 컨트롤과 남아 있는 API 경로를 확인합니다.
        html = (Path(__file__).resolve().parents[2] / "index.html").read_text(encoding="utf-8")
        for retired in ("dot-access", "dot-screen", "dot-issue"):
            self.assertNotIn(retired, html)
        for kept in ("/v1/desktop/screenshot", "/v1/desktop/chat-ocr", "/viewer/managed.html"):
            self.assertIn(kept, html)
