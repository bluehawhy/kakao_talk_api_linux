from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from app.handler.internal_draft import Focus
from app.selftest.internal_self_test import SendUnconfirmed
from app.handler.named_chat import Ledger, NamedChat, NamedChatError


class NamedChatTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.file = Path(temp.name) / "requests.sqlite3"
        self.focus = Focus(12,12,"허용된 테스트방",200,"8")
        self.navigate = Mock(return_value=self.focus)
        self.unique = Mock()
        self.arm = Mock()
        self.clock = Mock(return_value=100)
        self.api = NamedChat(ledger=Ledger(self.file), navigate=self.navigate, assert_unique=self.unique,
                             arm=self.arm, clock=self.clock)
        config = patch.dict("os.environ", {"KAKAO_ALLOWED_CHAT_NAMES": '["허용된 테스트방"]',
                                           "KAKAO_CONTROL_TOKEN": "test-control-authority"})
        config.start()
        self.addCleanup(config.stop)
        for name in ("paste_draft", "verify_test_draft"):
            p = patch("app.handler.named_chat."+name)
            self.addCleanup(p.stop)
            setattr(self, name, p.start())

    def prep(self, id="request-1", name="허용된 테스트방", text="본문 한글"):
        return self.api.prepare(id,name,text,"one-off-arm")

    def test_allowlist_and_exact_target(self):
        # 목적: 비슷한 이름은 열지 않고 확인된 창과 입력된 본문을 묶어서 기록.
        # 방법: 접두어를 거부한 다음 정확한 이름·초안 호출 및 비밀 미저장 확인.
        with self.assertRaisesRegex(NamedChatError, "chat_not_allowed"):
            self.api.open("허용된 테스트")
        self.navigate.assert_not_called()
        ticket = self.prep()
        self.arm.consume.assert_called_once_with("one-off-arm", self.focus)
        self.paste_draft.assert_called_once_with("본문 한글",window_id=12,expected_title=self.focus.title)
        self.verify_test_draft.assert_called_once_with(self.focus,"본문 한글")
        for secret in ("본문 한글",self.focus.title,ticket,"one-off-arm"):
            self.assertNotIn(secret.encode(), self.file.read_bytes())

    def test_durable_single_send_even_after_service_restart(self):
        # 목적: 동일 요청 ID를 서비스 재시작 후 재전송해도 한 번만 키를 누름.
        # 방법: 동일 SQLite 저장소의 새 객체로 재요청하고 디스패치 함수 호출 수를 검사.
        ticket = self.prep()
        with patch("app.handler.named_chat.send_confirmed_draft",side_effect=lambda **kw: kw["before_dispatch"]()) as send:
            self.assertEqual(self.api.send("request-1",self.focus.title,"본문 한글",ticket),"dispatched_unconfirmed")
            again = NamedChat(ledger=Ledger(self.file),navigate=self.navigate,assert_unique=self.unique,arm=self.arm)
            self.assertEqual(again.send("request-1",self.focus.title,"본문 한글",ticket),"dispatched_unconfirmed")
            send.assert_called_once()
        self.assertEqual(self.api.status("request-1"),"dispatched_unconfirmed")

    def test_timeout_or_crash_is_reported_without_retry(self):
        # 목적: 전송 직후 불확실한 상태를 실패나 성공으로 바꿔 재전송하지 않음.
        # 방법: 예약 직후 타임아웃 또는 프로세스 종료 모의를 수행한 뒤 상태 조회.
        for rid, error in (("timeout",SendUnconfirmed()),("crash",SystemExit())):
            ticket = self.prep(id=rid)
            def run(**kw):
                kw["before_dispatch"]()
                raise error
            with patch("app.handler.named_chat.send_confirmed_draft",side_effect=run) as send:
                if isinstance(error, SystemExit):
                    with self.assertRaises(SystemExit):
                        self.api.send(rid,self.focus.title,"본문 한글",ticket)
                else:
                    self.assertEqual(self.api.send(rid,self.focus.title,"본문 한글",ticket),"dispatch_unknown")
                self.assertEqual(self.api.status(rid),"dispatch_unknown")
                self.assertEqual(self.api.send(rid,self.focus.title,"본문 한글",ticket),"dispatch_unknown")
                send.assert_called_once()

    def test_confirmation_text_expiry_and_changed_room(self):
        # 목적: 초안·표 변경, 대상 확인 실패, 만료가 전송으로 이어지지 않음.
        # 방법: 실제 디스패치 준비를 호출한 뒤 각 조건에서 거부를 검증.
        ticket = self.prep()
        with patch("app.handler.named_chat.send_confirmed_draft") as send:
            with self.assertRaisesRegex(NamedChatError,"request_id_payload_conflict"):
                self.api.send("request-1",self.focus.title,"다른 내용",ticket)
            with self.assertRaisesRegex(NamedChatError,"missing_or_expired_confirmation"):
                self.api.send("request-1",self.focus.title,"본문 한글","wrong")
            self.unique.side_effect = NamedChatError("room_ambiguous")
            with self.assertRaisesRegex(NamedChatError,"send_blocked"):
                self.api.send("request-1",self.focus.title,"본문 한글",ticket)
            send.assert_not_called()
        self.assertEqual(self.api.status("request-1"),"blocked")
        self.prep(id="expires")
        self.clock.return_value += 91
        self.assertEqual(self.api.status("expires"),"blocked")
