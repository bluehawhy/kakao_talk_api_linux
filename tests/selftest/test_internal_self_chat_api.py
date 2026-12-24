from contextlib import nullcontext
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from app import gateway, main
from app.handler.internal_draft import DraftRejected, Focus
from app.selftest.internal_self_chat_api import InternalSelfChat, LocalArm
from app.selftest.internal_self_test import SendUnconfirmed


class InternalSelfChatApiTests(unittest.TestCase):
    focus = Focus(19, 19, "Synthetic self chat", 91, "23")

    def test_arm_is_private_bound_expiring_and_consumed(self):
        # 목적: 운영자가 확인한 활성 창의 일회용 권한만 사용하며 본문/창 이름을 저장하지 않음.
        # 방법: 디스크의 권한 모드, 다른 창과 만료 검사, 재사용 거부를 확인.
        clock = Mock(return_value=100)
        with TemporaryDirectory() as path:
            record = Path(path) / "arm.json"
            arm = LocalArm(record, clock)
            with patch("app.selftest.internal_self_chat_api.current_focus", return_value=self.focus):
                code = arm.issue(19, self.focus.title)
                self.assertEqual(record.stat().st_mode & 0o777, 0o600)
                self.assertNotIn(code, record.read_text())
                self.assertNotIn(self.focus.title, record.read_text())
                with self.assertRaises(DraftRejected):
                    arm.consume(code, Focus(18, 18, self.focus.title, 91, "23"))
                arm.consume(code, self.focus)
                with self.assertRaises(DraftRejected):
                    arm.consume(code, self.focus)
                code = arm.issue(19, self.focus.title)
                clock.return_value += 181
                with self.assertRaises(DraftRejected):
                    arm.consume(code, self.focus)

    def test_changed_text_rejected_and_uncertain_send_never_retried(self):
        # 목적: 승인한 문구와 같은 문자열만 전송하며 모호한 전송을 재실행하지 않음.
        # 방법: 다른 문구를 거부하고 유효 요청의 전송 실패 이후 티켓 재사용을 검사.
        arm = Mock()
        api = InternalSelfChat(arm)
        base = "app.selftest.internal_self_chat_api."
        with patch(base + "current_focus", return_value=self.focus), \
             patch(base + "desktop_transaction", return_value=nullcontext()), \
             patch(base + "paste_draft") as paste, patch(base + "verify_test_draft") as verify, \
             patch(base + "send_confirmed_draft", side_effect=SendUnconfirmed()) as submit:
            ticket = api.prepare("grant", "한글 테스트")
            with self.assertRaises(DraftRejected):
                api.send(ticket, "다른 내용")
            submit.assert_not_called()
            with self.assertRaises(SendUnconfirmed):
                api.send(ticket, "한글 테스트")
            with self.assertRaises(DraftRejected):
                api.send(ticket, "한글 테스트")
        arm.consume.assert_called_once_with("grant", self.focus)
        paste.assert_called_once_with("한글 테스트", window_id=19, expected_title=self.focus.title)
        verify.assert_called_once_with(self.focus, "한글 테스트")
        submit.assert_called_once_with(window_id=19, expected_title=self.focus.title,
                                       expected_focus=self.focus, expected_text="한글 테스트")

    def test_gateway_and_non_loopback_block_and_receipt_is_not_delivery(self):
        # 목적: 외부 경로/웹 토큰 거부; 내부 승인의 결과는 전송 키 전달로만 표현.
        # 방법: 실제 ASGI 요청을 게이트웨이·원격·로컬 주소와 자격증명별로 비교.
        prefix = "/internal/v1/self-chat"
        remote = TestClient(main.app, client=("172.30.1.2", 10000))
        loopback = TestClient(main.app, client=("127.0.0.1", 10000))
        expected_auth = {"Authorization":"Bearer local-control-example"}
        service = Mock()
        service.prepare.return_value = "t" * 43
        with patch.dict(os.environ, {"KAKAO_CONTROL_TOKEN":"local-control-example"}), \
             patch.object(main, "_internal_self_chat", service), patch.object(gateway.httpx, "AsyncClient") as upstream:
            packet = {"arm":"a" * 43, "text":"한글 성공!"}
            self.assertEqual(TestClient(gateway.app).post(prefix+"/prepare", json=packet).status_code, 404)
            upstream.assert_not_called()
            self.assertEqual(remote.post(prefix+"/prepare", headers=expected_auth, json=packet).status_code, 404)
            self.assertEqual(loopback.post(prefix+"/prepare", json=packet).status_code, 401)
            res = loopback.post(prefix+"/prepare", headers=expected_auth, json=packet)
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.headers["cache-control"], "no-store")
            res = loopback.post(prefix+"/send", headers=expected_auth,
                                json={"ticket":res.json()["ticket"],"text":packet["text"]})
            self.assertEqual(res.status_code, 202)
            self.assertEqual(res.json(), {"state":"send_dispatched","delivery_verified":False})
