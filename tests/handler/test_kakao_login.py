"""Synthetic API regression tests; no viewer, OCR, Wine or Kakao authentication."""
from contextlib import nullcontext, redirect_stdout
from io import StringIO
import unittest
from unittest.mock import MagicMock, call, patch

from fastapi.testclient import TestClient
import httpx
from app import main
from app.desktop.desktop_control import DesktopCommandError
from app.main import _native_login as native_login_runner

class KakaoLoginTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(main.app)
        self.payload = {"username":"fixture@example.invalid", "password":"fixture-only"}
        self.headers = {"Authorization":"Bearer viewer-fixture-token"}
        self.validate = self.enterContext(patch.object(main.httpx,"get",return_value=httpx.Response(200)))
        self.desktop = MagicMock()
        self.desktop.active_window.return_value = {"id":18,"title":"카카오톡"}
        self.make = self.enterContext(patch.object(main,"DesktopControl",return_value=self.desktop))
        self.native = self.enterContext(patch.object(main,"_native_login",return_value=0))
        self.enterContext(patch.object(main,"desktop_transaction",return_value=nullcontext()))
        self.enterContext(patch.object(main.time,"sleep"))

    def submit(self):
        return self.client.post("/v1/session/login",json=self.payload,headers=self.headers)

    def test_viewer_session_required(self):
        # 목적/방법: 무인증 또는 만료된 세션에서 네이티브 작업이 없는지 검사한다.
        self.assertEqual(self.client.post("/v1/session/login",json=self.payload).status_code,401)
        self.validate.return_value = httpx.Response(401)
        self.assertEqual(self.submit().status_code,401)
        self.make.assert_not_called()
        self.native.assert_not_called()

    def test_does_not_paste_if_form_is_missing(self):
        # 목적/방법: 설치기 또는 미확정 입력칸에서는 OCR과 붙여넣기가 실행되지 않는다.
        self.desktop.active_window.return_value = {"id":18,"title":"KakaoTalk Setup"}
        self.assertEqual(self.submit().status_code,409)
        self.native.assert_not_called()
        self.desktop.active_window.return_value = {"id":18,"title":"카카오톡"}
        self.native.return_value=50
        self.assertEqual(self.submit().json()["detail"]["code"],"kakao_login_fields_not_detected")
        self.desktop.set_clipboard.assert_not_called()
        self.desktop.recognize_screen.assert_not_called()

    def test_rejection_requires_native_evidence_and_never_logs_values(self):
        # 목적/방법: UIA로 폼·포커스·아이디 값을 확인하고 네이티브 오류 53만 거부로 표시한다.
        self.native.side_effect=lambda mode, **kw: 53 if mode=="login_status" else 0
        with redirect_stdout(StringIO()) as trace:
            response=self.submit()
        self.assertEqual(response.status_code,422)
        self.assertEqual(response.json()["detail"]["code"],"kakao_credentials_rejected")
        self.assertEqual(self.native.call_args_list,[
            call("login_form",account=None),call("login_account",account=None),
            call("login_check_account",account=None),call("login_verify_account",account=self.payload["username"]),
            call("login_password",account=None),call("login_check_password",account=None),
            call("login_check_password",account=None),call("login_submit",account=None),call("login_status")
        ])
        self.desktop.set_clipboard.assert_has_calls([call(self.payload["username"]),call(self.payload["password"]),call("")])
        self.desktop.recognize_screen.assert_not_called()
        self.desktop.click.assert_not_called()
        self.desktop.click_named_button.assert_not_called()
        for value in (*self.payload.values(),self.headers["Authorization"]):
            self.assertNotIn(value,trace.getvalue()+response.text)

    def test_unread_account_never_gets_password_or_submit(self):
        # 목적/방법: 아이디 값 검증이 실패하면 비밀번호 입력과 제출을 차단하고 클립보드를 비운다.
        self.native.side_effect=lambda mode, **kw: 52 if mode=="login_verify_account" else 0
        self.assertEqual(self.submit().json()["detail"]["code"],"kakao_login_account_unverified")
        self.desktop.set_clipboard.assert_has_calls([call(self.payload["username"]),call("")])
        self.assertNotIn("login_submit",[c.args[0] for c in self.native.call_args_list])

    def test_window_swap_prevents_paste(self):
        # 목적/방법: 폼 확인 뒤 다른 창으로 바뀌면 키 입력이 없는지 검사한다.
        first={"id":18,"title":"카카오톡"}
        self.desktop.active_window.side_effect=[first,first,{"id":19,"title":"카카오톡"}]
        self.assertEqual(self.submit().json()["detail"]["code"],"kakao_login_focus_unverified")
        self.desktop.press.assert_not_called()

    def test_dispatch_does_not_imply_login_success(self):
        # 목적/방법: 제출됐지만 오류 팝업을 확인하지 못했으면 미확정 상태를 반환한다.
        self.native.side_effect=lambda mode, **kw: 54 if mode=="login_status" else 0
        response=self.submit()
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json()["state"],"submitted_unconfirmed")

    def test_account_comparison_is_not_process_argument(self):
        # 목적/방법: 비교할 아이디는 명령행 대신 표준입력으로 전달하고 반환은 숫자만 받는다.
        with patch.object(main,"_run",side_effect=DesktopCommandError("fixture",kind="exit",returncode=52)) as run:
            self.assertEqual(native_login_runner("login_verify_account",account=self.payload["username"]),52)
        self.assertNotIn(self.payload["username"],run.call_args.args)
        self.assertEqual(run.call_args.kwargs["input_bytes"],b"fixture@example.invalid\n")
