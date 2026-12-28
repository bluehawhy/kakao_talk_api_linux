import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from app.handler.app_account import account_state, logout_account
from app.handler.named_chat import NamedChatError
from app.desktop.desktop_control import DesktopCommandError, DesktopError


class AppAccountTests(unittest.TestCase):
    def setUp(self):
        self.current=Mock()
        self.auth=Mock()
        self.focus=SimpleNamespace(window=8,title="Synthetic room")
        self.target=SimpleNamespace(focus=self.focus,native=SimpleNamespace(foreground=True))

    @patch("app.handler.app_account.desktop_transaction")
    @patch("app.handler.app_account._x11_foreground",return_value=8)
    @patch("app.handler.app_account._measure")
    @patch("app.handler.app_account.shell_identity")
    @patch("app.handler.app_account.ActiveMain")
    @patch("app.handler.app_account._run")
    def test_login_and_main_proofs(self,run,active,shell,measure,*unused):
        measure.return_value=self.target
        active.return_value.view.return_value=None
        self.assertEqual(account_state(self.current,self.auth),"login_required")
        run.side_effect=DesktopCommandError("read",kind="exit",returncode=50)
        active.return_value.view.return_value="chats"
        self.assertEqual(account_state(self.current,self.auth),"logged_in")
        active.return_value.view.return_value=None
        self.assertEqual(account_state(self.current,self.auth),"unknown")
        run.side_effect=None
        active.return_value.view.return_value="friends"
        self.assertEqual(account_state(self.current,self.auth),"unknown")
        self.assertTrue(all(call.kwargs["expected_xid"]==8 for call in run.call_args_list))
        self.assertTrue(all(call.args[2]=="login_form" for call in run.call_args_list))

    @patch("app.handler.app_account.desktop_transaction")
    @patch("app.handler.app_account._x11_foreground",return_value=8)
    @patch("app.handler.app_account._measure")
    @patch("app.handler.app_account.shell_identity")
    @patch("app.handler.app_account._run")
    def test_main_replaced_after_probe_is_unknown(self,run,shell,measure,*unused):
        measure.side_effect=[self.target,SimpleNamespace(focus=self.focus,native=None)]
        self.assertEqual(account_state(self.current,self.auth),"unknown")

    @patch("app.handler.app_account.desktop_transaction")
    @patch("app.handler.app_account._x11_foreground",return_value=8)
    @patch("app.handler.app_account._measure",side_effect=DesktopError("not main"))
    @patch("app.handler.app_account.current_focus")
    @patch("app.handler.app_account._measure_focus")
    @patch("app.handler.app_account._run")
    def test_room_requires_exact_foreground_and_structure(self,run,measure,focus,*unused):
        focus.return_value=self.focus
        measure.return_value=self.target
        run.return_value=b"room_structure verified"
        self.assertEqual(account_state(self.current,self.auth),"logged_in")
        run.return_value=b"room_structure unverified"
        self.assertEqual(account_state(self.current,self.auth),"unknown")
        run.return_value=b"room_structure verified"
        measure.side_effect=[self.target,SimpleNamespace(focus=self.focus,native=None)]
        self.assertEqual(account_state(self.current,self.auth),"unknown")

    @patch("app.handler.app_account._run")
    def test_logout_must_not_click_or_stop_client(self,run):
        with self.assertRaisesRegex(NamedChatError,"app_kakao_logout_confirmation_required"):
            logout_account(self.current,self.auth)
        with self.assertRaisesRegex(NamedChatError,"app_kakao_logout_unverified"):
            logout_account(self.current,self.auth,confirmed=True)
        run.assert_not_called()
        self.current.assert_not_called()
