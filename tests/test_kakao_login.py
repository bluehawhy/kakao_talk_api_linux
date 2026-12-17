"""Test the public login API against synthetic OCR, without launching X11."""

from contextlib import nullcontext, redirect_stdout
from io import StringIO
import json
import unittest
from unittest.mock import MagicMock, call, patch

from fastapi.testclient import TestClient
import httpx

from app import main
from app.desktop_control import DesktopError


def word(text, y):
    return {"text": text, "confidence": 93, "box": {"x": 20, "y": y, "width": 80, "height": 18}}


class KakaoLoginTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(main.app)
        self.payload = {"username": "fixture@example.test", "password": "test-fixture-only"}
        self.headers = {"Authorization": "Bearer viewer-fixture-token"}
        self.validate = self.enterContext(
            patch.object(main.httpx, "get", return_value=httpx.Response(200)),
        )
        self.desktop = MagicMock()
        self.desktop.active_window.return_value = {"id": 18, "title": "카카오톡"}
        self.desktop.recognize_screen.return_value = {
            "ocr": [{"text": "카카오계정\n비밀번호\n로그인", "words": [
                word("카카오계정", 60), word("비밀번호", 100), word("로그인", 140),
            ]}],
        }
        self.desktop.click_named_button.return_value = {"button_name": "로그인", "confidence": 93}
        self.make_desktop = self.enterContext(patch.object(main, "DesktopControl", return_value=self.desktop))
        self.enterContext(patch.object(main, "desktop_transaction", return_value=nullcontext()))

    def test_requires_viewer_auth_before_touching_screen(self):
        # 목적: 무인증·만료된 뷰어 세션은 로그인 UI를 조작하지 못합니다.
        # 방법: 토큰 없이, 그리고 검증 서버의 401 응답을 모의해 각각 POST합니다.
        self.assertEqual(self.client.post("/v1/session/login", json=self.payload).status_code, 401)
        self.validate.assert_not_called()
        self.validate.return_value = httpx.Response(401)
        response = self.client.post("/v1/session/login", json=self.payload, headers=self.headers)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["detail"]["code"], "viewer_session_expired")
        self.make_desktop.assert_not_called()

    def test_setup_or_missing_form_never_receives_credentials(self):
        # 목적: 설치기나 로그인으로 식별할 수 없는 화면에 자격 정보가 입력되지 않습니다.
        # 방법: 설치기 제목과 빈 OCR을 순서대로 넣고 입력을 보내지 않는지 확인합니다.
        for title, code in (
            ("KakaoTalk Setup", "kakao_login_window_not_active"),
            ("카카오톡", "kakao_login_form_not_detected"),
        ):
            with self.subTest(title=title):
                self.desktop.active_window.return_value = {"id": 18, "title": title}
                self.desktop.recognize_screen.return_value = {"ocr": []}
                response = self.client.post(
                    "/v1/session/login", json=self.payload, headers=self.headers,
                )
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.json()["detail"]["code"], code)
                self.desktop.set_clipboard.assert_not_called()
                self.desktop.click.assert_not_called()
                self.desktop.click_named_button.assert_not_called()

    def test_passed_to_login_is_not_signed_in_or_logged(self):
        # 목적: 로그인 버튼 입력만으로 계정 인증을 성공 처리하거나 비밀번호를 노출하지 않습니다.
        # 방법: 유효한 로그인 폼을 모의하고 클립보드 청소 및 별도 세션 상태를 확인합니다.
        trace = StringIO()
        with redirect_stdout(trace):
            response = self.client.post("/v1/session/login", json=self.payload, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["submitted"])
        self.assertIn("추가 인증", response.json()["message"])
        self.validate.assert_called_once_with(
            main.VIEWER_URL + "/v1/desktop/session/validate", headers=self.headers, timeout=5.0,
        )
        self.desktop.set_clipboard.assert_has_calls([
            call(self.payload["username"]), call(self.payload["password"]), call(""),
        ])
        self.desktop.click_named_button.assert_called_once()
        for value in (*self.payload.values(), self.headers["Authorization"]):
            self.assertNotIn(value, trace.getvalue() + response.text)
        logs = [json.loads(row.removeprefix("KAKAO_OP ")) for row in trace.getvalue().splitlines()
                if row.startswith("KAKAO_OP ")]
        self.assertEqual([row["event"] for row in logs if row["step"] == "login"],
                         ["started", "window_verified", "account_paste_requested",
                          "password_paste_requested", "button_dispatched"])
        with (
            patch.object(main, "runtime_state", return_value="process_running"),
            patch.object(main, "install_progress", return_value={"client_ready": True}),
        ):
            state = self.client.get("/v1/session")
        self.assertEqual(state.json()["login"], "unknown")

    def test_click_failure_clears_temporary_clipboard(self):
        # 목적: 최종 버튼을 누르지 못해도 임시 클립보드를 비우고 성공을 반환하지 않습니다.
        # 방법: OCR에서 로그인 버튼을 찾지 못한 상황을 모의해 POST 응답과 청소를 확인합니다.
        self.desktop.click_named_button.side_effect = DesktopError("fixture: login control not found")
        with redirect_stdout(StringIO()) as trace:
            response = self.client.post("/v1/session/login", json=self.payload, headers=self.headers)
        self.assertIn('"event":"input_failed"', trace.getvalue())
        self.assertNotIn("fixture: login control not found", trace.getvalue())
        self.assertNotIn('"event":"button_dispatched"', trace.getvalue())
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["detail"]["code"], "kakao_login_input_failed")
        self.assertEqual(self.desktop.set_clipboard.call_args, call(""))
        self.assertNotIn(self.payload["password"], response.text)
