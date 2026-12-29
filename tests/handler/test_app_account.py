import json
import unittest
from pathlib import Path
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch
from app.handler.app_account import account_state, logout_account
from app.handler.named_chat import NamedChatError
from app.desktop.desktop_control import DesktopCommandError, DesktopError
from app.desktop.window_switch import Native, Target
from app.handler.internal_draft import Focus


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

    def background(self,*,state="logged_in",other_active=9,changed=False,owner=True,room=False):
        main=Target("main",Focus(8,8,"카카오톡",10,"100"),
                    Native(80,20,"200",(10,10,400,640),False),(10,10,400,640))
        receipt={"state":state,"hwnd":80,"pid":20,"process_start":"200","rect":[10,10,400,640]}
        stack=self.enterContext(__import__("contextlib").ExitStack())
        stack.enter_context(patch("app.handler.app_account.desktop_transaction",return_value=nullcontext()))
        stack.enter_context(patch("app.handler.app_account._x11_foreground",return_value=other_active))
        measure=stack.enter_context(patch("app.handler.app_account._measure",side_effect=[main,None] if changed else None,return_value=main))
        mapping=stack.enter_context(patch("app.handler.app_account._installed_main_mapping",return_value=owner))
        focus=stack.enter_context(patch("app.handler.app_account.current_focus"))
        if room:
            focus.return_value=Focus(other_active,other_active,"Synthetic room",10,"100")
            target=Target("room",focus.return_value,Native(90,20,"200",(0,0,500,640),True),(0,0,500,640))
            stack.enter_context(patch("app.handler.app_account._measure_focus",return_value=target))
        else:
            focus.side_effect=DesktopError("unrelated foreground")
        run=stack.enter_context(patch("app.handler.app_account._run",return_value=json.dumps(receipt).encode()))
        return main,receipt,measure,mapping,run

    def test_exact_background_main_read_recognizes_without_activation(self):
        main,receipt,measure,mapping,run=self.background()
        source=Mock()
        self.assertEqual(account_state(self.current,self.auth,report_source=source),"logged_in")
        source.assert_called_once_with("background_main")
        run.assert_called_once_with("wine","/opt/kakao/kakao-accessibility.exe",
                                    "probe_background_main_account","카카오톡",timeout=5,expected_xid=8)
        self.assertEqual(measure.call_count,2)
        self.assertEqual(mapping.call_count,2)
        receipt["state"]="login_required";run.return_value=json.dumps(receipt).encode()
        self.assertEqual(account_state(self.current,self.auth),"login_required")

    def test_background_unknown_mismatch_or_nonmatching_binary_does_not_infer_account(self):
        _,receipt,measure,mapping,run=self.background()
        for changes in ({"state":"unknown"},{"hwnd":81},{"pid":21},{"process_start":"201"},
                        {"rect":[10,10,400,639]},{"rect":[True,10,400,640]},
                        {"secret":"synthetic-invalid-field"},{"state":[]},{}):
            with self.subTest(changes=changes):
                wrong={**receipt,**changes}
                if not changes:wrong.pop("state")
                run.return_value=json.dumps(wrong).encode()
                source=Mock()
                self.assertEqual(account_state(self.current,self.auth,report_source=source),"unknown")
                source.assert_not_called()
        run.reset_mock();mapping.return_value=False
        self.assertEqual(account_state(self.current,self.auth),"unknown")
        run.assert_not_called()

    def test_background_identity_changed_after_native_probe_is_unknown(self):
        self.background(changed=True)
        source=Mock()
        self.assertEqual(account_state(self.current,self.auth,report_source=source),"unknown")
        source.assert_not_called()

    def test_foreground_chat_uses_its_own_structure_before_background_main(self):
        _,_,_,mapping,run=self.background(room=True)
        run.return_value=b"room_structure verified"
        source=Mock()
        self.assertEqual(account_state(self.current,self.auth,report_source=source),"logged_in")
        source.assert_called_once_with("foreground_room")
        self.assertEqual(run.call_args.args[2],"probe_room_structure")
        mapping.assert_not_called()

    @patch("app.handler.app_account.desktop_transaction",return_value=nullcontext())
    @patch("app.handler.app_account._x11_foreground",return_value=9)
    @patch("app.handler.app_account._measure",side_effect=DesktopError("unmapped or ambiguous"))
    @patch("app.handler.app_account.current_focus",side_effect=DesktopError("unrelated"))
    @patch("app.handler.app_account._run")
    def test_minimized_tray_or_ambiguous_main_stays_unknown_without_native_query(self,run,*unused):
        self.assertEqual(account_state(self.current,self.auth),"unknown")
        run.assert_not_called()

    def test_native_background_mode_is_separate_and_read_only(self):
        text=(Path(__file__).resolve().parents[2]/"native/kakao-accessibility.cpp").read_text()
        source=text[text.index("static bool same_window_context("):text.index("static int run_command(")]
        for forbidden in ("Client c{","SetFocus(","GetFocusedElement(","ElementFromPoint(",
                          "WindowFromPoint(","SendInput(","ShowWindow(","Invoke(","DoDefaultAction(",
                          "get_CurrentValue(","GetText(","SetValue(","GetWindowText("):
            self.assertNotIn(forbidden,source)
        for required in ("read_window_context(","ElementFromHandle(w.hwnd","TreeScope_Descendants",
                         "GetAncestor(hwnd,GA_ROOT)==w.hwnd","login_password_kind(e.get())",
                         "IsIconic(","same_window_context(before,after)","first.state==second.state"):
            self.assertIn(required,source)

    @patch("app.handler.app_account._run")
    def test_logout_must_not_click_or_stop_client(self,run):
        with self.assertRaisesRegex(NamedChatError,"app_kakao_logout_confirmation_required"):
            logout_account(self.current,self.auth)
        with self.assertRaisesRegex(NamedChatError,"app_kakao_logout_unverified"):
            logout_account(self.current,self.auth,confirmed=True)
        run.assert_not_called()
        self.current.assert_not_called()
