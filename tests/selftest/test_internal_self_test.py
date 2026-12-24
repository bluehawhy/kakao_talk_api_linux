from unittest import TestCase
from unittest.mock import Mock, call, patch

from app.selftest import internal_self_test as test
from app.desktop.desktop_control import DesktopError
from app.handler.internal_draft import DraftRejected, Focus


class SelfChatSmokeTests(TestCase):
    focus = Focus(55, 55, "자기방", 83, "20")

    def send(self):
        test.send_confirmed_draft(window_id=55, expected_title="자기방")

    def test_only_exact_korean_draft_emits_one_send_key(self):
        # 목적: 정확한 초안만 검사 후 1회 전송 키를 누름.
        # 방법: 오류 없는 상태와 원문 되읽기를 재현하여 키 순서를 검증.
        control = Mock()
        control.copy_selection.return_value = "테스트 성공!"
        with patch.object(test, "current_focus", return_value=self.focus), \
             patch.object(test, "DesktopControl", return_value=control):
            self.send()
        self.assertEqual(control.mock_calls, [call.press("ctrl+a"), call.copy_selection(timeout=1.5),
                                             call.press("Right"), call.press("Return")])

    def test_wrong_draft_or_failed_copy_never_sends(self):
        # 목적: 다른 내용, 개행 추가, 원문 확인 실패는 전송을 막음.
        # 방법: 초안과 클립보드 결과를 바꾸고 전송 키 호출이 없는지 확인.
        for value in ("테스트 성공", "테스트 성공!\n", "테스트 성공! ", "", DesktopError("copy failed")):
            with self.subTest(value=value):
                control = Mock()
                if isinstance(value, Exception):
                    control.copy_selection.side_effect = value
                else:
                    control.copy_selection.return_value = value
                with patch.object(test, "current_focus", return_value=self.focus), \
                     patch.object(test, "DesktopControl", return_value=control):
                    with self.assertRaises(DraftRejected):
                        self.send()
                self.assertNotIn(call.press("Return"), control.mock_calls)

    def test_changed_focus_at_each_boundary_never_sends(self):
        # 목적: 복사 전후나 전송 직전에 포커스가 바뀌면 중단.
        # 방법: 각 포커스 조회에 다른 X11 창·PID를 끼워 넣고 Enter가 없는지 확인.
        wrong = Focus(56, 56, "다른 방", 90, "88")
        for step in range(4):
            with self.subTest(step=step):
                control = Mock()
                control.copy_selection.return_value = test.TEST_MESSAGE
                with patch.object(test, "current_focus", side_effect=[self.focus] * step + [wrong]), \
                     patch.object(test, "DesktopControl", return_value=control):
                    with self.assertRaises(DraftRejected):
                        self.send()
                self.assertNotIn(call.press("Return"), control.mock_calls)

    def test_ambiguous_delivery_is_never_retried(self):
        # 목적: 전송 키 전달 실패가 애매하면 중복 전송을 하지 않음.
        # 방법: Enter에서 타임아웃을 발생시키고 1회만 시도하는지 확인.
        control = Mock()
        control.copy_selection.return_value = test.TEST_MESSAGE
        control.press.side_effect = lambda key: (_ for _ in ()).throw(DesktopError("timeout")) if key == "Return" else None
        with patch.object(test, "current_focus", return_value=self.focus), \
             patch.object(test, "DesktopControl", return_value=control):
            with self.assertRaises(test.SendUnconfirmed):
                self.send()
        self.assertEqual(control.mock_calls.count(call.press("Return")), 1)
