"""Only the verified active X11 client's direct window-manager frame is raised."""
from contextlib import nullcontext
import unittest
from unittest.mock import Mock, patch
from app.desktop import desktop_control as d


def tree(root,parent):
    return f"창 이름: 한글\n  Root window id: {hex(root)}\n  Parent window id: {hex(parent)}\n".encode()


class ActiveWindowRaiseTests(unittest.TestCase):
    def test_raise_parent_only_when_direct_child_of_root(self):
        # 목적/방법: 재부모화된 클라이언트의 실제 WM 프레임만 올리고 다른 창은 조작하지 않는다.
        for valid in (True,False):
            values=[tree(1,99),tree(1,1 if valid else 88)]
            if valid:
                values.extend([tree(1,99),b"",tree(1,99)])
            with patch.object(d,"desktop_transaction",return_value=nullcontext()), \
                 patch.object(d,"_run",side_effect=values) as run:
                self.assertEqual(d.DesktopControl().raise_active_window(42,guard=Mock()),valid)
                raises=[call.args for call in run.call_args_list if call.args[0]=="xdotool"]
                self.assertEqual(raises,[("xdotool","windowraise","99")] if valid else [])

    def test_reparented_between_checks_does_not_raise(self):
        # 목적/방법: 부모 창 변경을 감지하면 이전 프레임을 올리지 않는다.
        with patch.object(d,"desktop_transaction",return_value=nullcontext()), \
             patch.object(d,"_run",side_effect=[tree(1,99),tree(1,1),tree(1,100)]) as run:
            self.assertFalse(d.DesktopControl().raise_active_window(42,guard=Mock()))
            self.assertTrue(all(c.args[0]=="xwininfo" for c in run.call_args_list))
