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
        control=Mock()
        with patch.object(test,"current_focus",return_value=self.focus), \
             patch.object(test,"read_native_draft",return_value=test.TEST_MESSAGE) as read, \
             patch.object(test,"DesktopControl",return_value=control):
            self.send()
        read.assert_called_once_with(self.focus,rect=None)
        self.assertEqual(control.mock_calls,[call.press("Return")])

    def test_wrong_draft_or_unreadable_value_never_sends(self):
        for value in ("테스트 성공","테스트 성공!\n","테스트 성공! ","",DraftRejected("native read failed")):
            with self.subTest(value=value):
                control=Mock()
                native=Mock(side_effect=value if isinstance(value,Exception) else None,return_value=value)
                with patch.object(test,"current_focus",return_value=self.focus), \
                     patch.object(test,"read_native_draft",native),patch.object(test,"DesktopControl",return_value=control):
                    with self.assertRaises(DraftRejected):
                        self.send()
                control.press.assert_not_called()

    def test_changed_focus_at_each_boundary_never_sends(self):
        wrong=Focus(56,56,"다른 방",90,"88")
        for step in range(2):
            with self.subTest(step=step):
                control=Mock()
                with patch.object(test,"current_focus",side_effect=[self.focus]*step+[wrong]), \
                     patch.object(test,"read_native_draft",return_value=test.TEST_MESSAGE), \
                     patch.object(test,"DesktopControl",return_value=control):
                    with self.assertRaises(DraftRejected):
                        self.send()
                control.press.assert_not_called()

    def test_ambiguous_delivery_is_never_retried(self):
        control=Mock();control.press.side_effect=DesktopError("timeout")
        with patch.object(test,"current_focus",return_value=self.focus), \
             patch.object(test,"read_native_draft",return_value=test.TEST_MESSAGE), \
             patch.object(test,"DesktopControl",return_value=control):
            with self.assertRaises(test.SendUnconfirmed):
                self.send()
        control.press.assert_called_once_with("Return")
