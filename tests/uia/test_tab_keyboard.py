"""Exercise the two-phase native wire protocol without an installed Kakao client."""
import subprocess
import sys
import time
from unittest import TestCase
from unittest.mock import Mock, patch

from app.uia import tab_keyboard
from app.desktop.desktop_control import DesktopError


class TabKeyboardWireTests(TestCase):
    def invoke(self,script,approve,*,budget=2):
        launch=subprocess.Popen
        children=[]
        def helper(command,**kwargs):
            self.assertEqual(command,["wine","/opt/kakao/kakao-accessibility.exe","keyboard_main_tab",
                                      "채팅","440,80,840,720"])
            proc=launch([sys.executable,"-c",script],**kwargs)
            children.append(proc)
            return proc
        try:
            with patch.object(tab_keyboard.subprocess,"Popen",side_effect=helper):
                return tab_keyboard.press("chats",(440,80,400,640),approve,
                                          time.monotonic_ns()+int(budget*1e9))
        finally:
            self.assertEqual(len(children),1)
            self.assertIsNotNone(children[0].poll())
            self.assertTrue(children[0].stdout.closed)
            self.assertTrue(children[0].stdin.closed)

    def test_key_acknowledges_one_byte_after_focus_guard(self):
        # 실제 파이프로 사전 준비, 권한 재검증, 1바이트 키 실행 순서를 확인.
        approve=Mock()
        receipt,ack,returned=self.invoke(
            'import sys; print("ready",flush=True); assert sys.stdin.read()== "1"; print("space_sent",flush=True)',approve)
        self.assertEqual(receipt,"space_sent")
        self.assertLessEqual(ack,returned)
        approve.assert_called_once()

    def test_missing_focus_does_not_enter_dispatch(self):
        approve=Mock()
        code,ack,_=self.invoke('print("tab_role_not_keyboard_actionable",flush=True)',approve)
        self.assertEqual(code,"tab_role_not_keyboard_actionable")
        self.assertIsNone(ack)
        approve.assert_not_called()

    def test_x11_focus_changed_after_native_ready_does_not_send_ack(self):
        approve=Mock(side_effect=DesktopError("lost owner"))
        with self.assertRaisesRegex(DesktopError,"lost owner"):
            self.invoke('import sys; print("ready",flush=True); assert sys.stdin.read()==""',approve)
        approve.assert_called_once()

    def test_lost_after_ack_is_ambiguous_not_safe_retry(self):
        receipt,ack,_=self.invoke('import sys,time; print("ready",flush=True); sys.stdin.read(); time.sleep(5)',
                                  Mock(),budget=.7)
        self.assertEqual(receipt,"dispatch_unconfirmed")
        self.assertIsNotNone(ack)

    def test_unknown_prekey_output_is_never_exported(self):
        receipt,ack,_=self.invoke('print("synthetic-private-test-value",flush=True)',Mock())
        self.assertEqual(receipt,"invalid_receipt")
        self.assertIsNone(ack)
