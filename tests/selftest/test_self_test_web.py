from contextlib import nullcontext
import unittest
from unittest.mock import Mock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from app import main
from app.handler.internal_draft import DraftRejected, Focus
from app.selftest.internal_self_test import SendUnconfirmed, TEST_MESSAGE
from app.selftest import self_test_control as test


class SelfTestWebTests(unittest.TestCase):
    def setUp(self):
        self.focus = Focus(19, 19, "합성 자기 채팅", 91, "23")
        self.clock = Mock(return_value=100)
        self.control = test.SelfChatCheck(self.clock)

    def test_token_bound_to_session_focus_and_one_use(self):
        # 목적: 다른 세션·오래된 창·중복 전송 차단.
        # 방법: 같은 티켓을 다른 세션과 원래 세션에서 사용하고 전송 대상을 확인.
        auth = Mock()
        with patch.object(test, "desktop_transaction", return_value=nullcontext()), \
             patch.object(test, "current_focus", return_value=self.focus), \
             patch.object(test, "paste_draft") as paste, patch.object(test, "verify_test_draft") as verify, \
             patch.object(test, "send_confirmed_draft") as send:
            ticket = self.control.prepare("a", auth)
            with self.assertRaises(DraftRejected):
                self.control.send("b", ticket, auth)
            send.assert_not_called()
            self.control.send("a", ticket, auth)
            with self.assertRaises(DraftRejected):
                self.control.send("a", ticket, auth)
        self.assertEqual(auth.call_count, 2)
        paste.assert_called_once_with(TEST_MESSAGE, window_id=19, expected_title=self.focus.title)
        verify.assert_called_once_with(self.focus)
        send.assert_called_once_with(window_id=19, expected_title=self.focus.title,
                                     expected_focus=self.focus, before_dispatch=auth)

    def test_expiry_and_uncertain_send_cannot_retry(self):
        # 목적: 만료되거나 전송 결과가 불확실한 티켓을 재사용하지 않음.
        # 방법: 가짜 시간과 실패 결과를 공급하고 실제 전송 호출을 한 번만 허용.
        with patch.object(test, "desktop_transaction", return_value=nullcontext()), \
             patch.object(test, "current_focus", return_value=self.focus), \
             patch.object(test, "paste_draft"), patch.object(test, "verify_test_draft"), \
             patch.object(test, "send_confirmed_draft", side_effect=SendUnconfirmed()) as send:
            token = self.control.prepare("a", Mock())
            self.clock.return_value += 91
            with self.assertRaises(DraftRejected):
                self.control.send("a", token, Mock())
            token = self.control.prepare("a", Mock())
            with self.assertRaises(SendUnconfirmed):
                self.control.send("a", token, Mock())
            with self.assertRaises(DraftRejected):
                self.control.send("a", token, Mock())
        self.assertEqual(send.call_count, 1)

    def test_http_requires_viewer_and_disallows_arbitrary_text(self):
        # 목적: 뷰어 인증 없는 호출, 숨은 메시지 입력 및 허위 동의를 거부.
        # 방법: 실제 ASGI 요청에서 기존 뷰어 토큰만 검증하도록 모의하고 스키마를 확인.
        client = TestClient(main.app)
        service = Mock()
        service.prepare.return_value = "x" * 35

        def auth(value):
            if value != "Bearer verified-session":
                raise HTTPException(401, detail={"code":"viewer_session_expired"})

        with patch.object(main, "authorize_viewer_session", side_effect=auth), patch.object(main, "_self_chat_check", service):
            route = "/v1/desktop/self-test/prepare"
            self.assertEqual(client.post(route, json={"confirm_self_chat": True}).status_code, 401)
            headers = {"Authorization":"Bearer verified-session"}
            for bad in ({"confirm_self_chat":False}, {"confirm_self_chat":True, "text":"arbitrary"}):
                self.assertEqual(client.post(route, json=bad, headers=headers).status_code, 422)
            res = client.post(route, json={"confirm_self_chat":True}, headers=headers)
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.headers["cache-control"], "no-store")
            self.assertEqual(res.json()["state"], "draft_verified")
            res = client.post("/v1/desktop/self-test/send", json={
                "confirm_self_chat": True, "ticket": res.json()["ticket"],
            }, headers=headers)
            self.assertEqual(res.json(), {"state":"send_dispatched"})
        self.assertEqual(service.prepare.call_count, 1)
        self.assertEqual(service.send.call_count, 1)

    def test_prepare_blocks_without_verified_search_room(self):
        # 목적: 검색으로 연 방을 증명하지 못하면 이전 수동 전송 시연 경로를 재사용하지 않음.
        # 방법: 인증과 확인 체크는 성공시켜도 검색 결과 검증 실패 때 붙여넣기 금지.
        from app.handler.closed_room_target import ClosedRoomError
        client=TestClient(main.app)
        with patch.object(main,"authorize_viewer_session"), patch.object(
                main._web_self_room,"assert_opened",
                side_effect=ClosedRoomError("closed_room_open_unconfirmed")), patch.object(test,"paste_draft") as paste, patch.object(
                test,"desktop_transaction",return_value=nullcontext()):
            route="/v1/desktop/self-test/prepare"
            result=client.post(route,json={"confirm_self_chat":True},headers={"Authorization":"Bearer fixture"})
            self.assertEqual(result.status_code,409)
            paste.assert_not_called()
