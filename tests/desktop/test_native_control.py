"""Typed native command receipts never authorize arbitrary key/second action."""
import unittest
from unittest.mock import Mock,patch

from app.desktop import native_control as control
from app.desktop.desktop_control import DesktopError
from app.desktop.window_switch import Native,Target,_control_exact
from app.handler.internal_draft import Focus


class NativeControlTests(unittest.TestCase):
    def setUp(self):
        self.child=Mock()
        self.child.stdin.write.return_value=1
        self.launch=self.enterContext(patch.object(control.subprocess,"Popen",return_value=self.child))
        self.line=self.enterContext(patch.object(control,"_line"))
        self.auth=Mock()
        self.target=Target("room",Focus(20,20,"합성 방",30,"400"),
                           Native(500,600,"700",(8,9,400,640),False),(8,9,400,640))

    def test_closed_and_refocus_commands_are_bounded_and_ack_once(self):
        for rect,spec in [(None,"closed"),((70,80,330,110),"refocus,70,80,330,110")]:
            self.child.reset_mock()
            self.line.side_effect=["ready","shortcut_sent"]
            result=control.main_search_shortcut(20,rect,self.auth)
            self.assertEqual(result,control.ControlReceipt("shortcut_sent",True))
            self.assertEqual(self.launch.call_args.args[0],["wine","/opt/kakao/kakao-accessibility.exe","main_search_shortcut","채팅",spec])
            self.assertEqual(self.launch.call_args.kwargs["env"]["KAKAO_EXPECTED_XID"],"20")
            self.child.stdin.write.assert_called_once_with(b"1")
        self.assertEqual(self.auth.call_count,2)

    def test_guard_refusal_does_not_ack(self):
        self.line.return_value="ready"
        self.auth.side_effect=DesktopError("scope_changed")
        with self.assertRaisesRegex(DesktopError,"scope_changed"):
            control.main_search_shortcut(20,None,self.auth)
        self.child.stdin.write.assert_not_called()

    def test_no_ack_until_ready_and_no_replay_after_ack(self):
        for result in ["precondition_unverified","garbage","timeout","unavailable"]:
            self.child.reset_mock()
            self.line.side_effect=[result]
            self.assertEqual(control.main_search_shortcut(20,None,self.auth).attempted,False)
            self.child.stdin.write.assert_not_called()
        self.line.side_effect=["ready","timeout"]
        self.assertEqual(control.main_search_shortcut(20,None,self.auth),control.ControlReceipt("dispatch_unconfirmed",True,"timeout"))
        self.child.stdin.write.assert_called_once_with(b"1")
        self.line.side_effect=["ready","predispatch_changed"]
        self.assertEqual(control.main_search_shortcut(20,None,self.auth),control.ControlReceipt("predispatch_changed",True))

    def test_search_reason_and_button_single_ack_are_bounded(self):
        self.line.side_effect=["precondition_unverified:uia_focus_conflict"]
        self.assertEqual(control.main_search_shortcut(20,None,self.auth),
                         control.ControlReceipt("precondition_unverified",False,"uia_focus_conflict"))
        self.child.stdin.write.assert_not_called()
        self.line.side_effect=["ready","predispatch_changed:focus_changed"]
        self.assertEqual(control.main_search_shortcut(20,None,self.auth),
                         control.ControlReceipt("predispatch_changed",True,"focus_changed"))
        self.child.stdin.write.assert_called_once_with(b"1")
        self.child.reset_mock()
        self.line.side_effect=["ready","shortcut_sent:root_focus_verified"]
        self.assertEqual(control.main_search_shortcut(20,None,self.auth),
                         control.ControlReceipt("shortcut_sent",True,"root_focus_verified"))
        self.child.stdin.write.assert_called_once_with(b"1")
        self.child.reset_mock()
        self.line.side_effect=["ready","search_button_invoked"]
        self.assertEqual(control.main_search_shortcut(20,None,self.auth),
                         control.ControlReceipt("search_button_invoked",True))
        self.child.stdin.write.assert_called_once_with(b"1")
        self.child.reset_mock()
        self.line.side_effect=["precondition_unverified:synthetic private string"]
        self.assertEqual(control.main_search_shortcut(20,None,self.auth),
                         control.ControlReceipt("precondition_unverified",False,"invalid_receipt"))
        self.child.stdin.write.assert_not_called()

    def test_exact_main_accelerator_receipt_does_not_request_pointer_action(self):
        self.line.side_effect=["ready","shortcut_sent:root_accelerator_verified"]
        self.assertEqual(control.main_search_shortcut(20,None,self.auth),
                         control.ControlReceipt("shortcut_sent",True,"root_accelerator_verified"))
        self.auth.assert_called_once_with()
        self.child.stdin.write.assert_called_once_with(b"1")
        self.launch.assert_called_once()

    def test_activation_reason_is_fixed_and_no_replay_after_ack(self):
        for native,reason in (("dispatch_unconfirmed:window_foreground_unconfirmed","window_foreground_unconfirmed"),
                              ("dispatch_unconfirmed:private message",None)):
            self.child.reset_mock()
            self.launch.reset_mock()
            self.line.side_effect=["ready",native]
            self.assertEqual(control.window_action("activate",self.target,99,self.auth),
                             control.ControlReceipt("dispatch_unconfirmed",True,reason))
            self.child.stdin.write.assert_called_once_with(b"1")
            self.launch.assert_called_once()

    def test_same_owner_activation_context_and_outcome_receipts(self):
        self.line.side_effect=["precondition_unverified:window_same_owner_context_unverified"]
        self.assertEqual(control.window_action("activate",self.target,99,self.auth),
                         control.ControlReceipt("precondition_unverified",False,"window_same_owner_context_unverified"))
        self.child.stdin.write.assert_not_called()
        for outcome,reason in (("window_action_sent","window_same_owner_activation_verified"),
                               ("dispatch_unconfirmed","window_same_owner_windowpos_rejected"),
                               ("dispatch_unconfirmed","window_same_owner_foreground_unconfirmed"),
                               ("dispatch_unconfirmed","window_same_owner_source_changed"),
                               ("predispatch_changed","window_same_owner_context_unverified")):
            self.child.reset_mock();self.launch.reset_mock()
            self.line.side_effect=["ready",outcome+":"+reason]
            self.assertEqual(control.window_action("activate",self.target,99,self.auth),
                             control.ControlReceipt(outcome,True,reason))
            self.child.stdin.write.assert_called_once_with(b"1")
            self.launch.assert_called_once()

    def test_native_button_point_approval_only_closed_and_one_ack(self):
        ready="ready_button_point,290,50,274,34,306,66"
        self.line.side_effect=[ready,"search_button_clicked"]
        result=control.main_search_shortcut(20,None,self.auth)
        self.assertEqual(result,control.ControlReceipt("search_button_clicked",True))
        self.auth.assert_called_once_with(control.SearchButtonPoint((290,50),(274,34,306,66)))
        self.child.stdin.write.assert_called_once_with(b"1")
        for bad in ("ready_button_point,291,50,274,34,306,66",ready+",x",
                    "ready_button_point,0,0,-400,-400,400,400"):
            self.child.reset_mock();self.auth.reset_mock();self.line.side_effect=[bad]
            self.assertFalse(control.main_search_shortcut(20,None,self.auth).attempted)
            self.auth.assert_not_called();self.child.stdin.write.assert_not_called()
        self.child.reset_mock();self.auth.reset_mock();self.line.side_effect=[ready]
        self.assertFalse(control.main_search_shortcut(20,(70,80,330,110),self.auth).attempted)
        self.auth.assert_not_called();self.child.stdin.write.assert_not_called()

    def test_native_point_guard_rejection_and_mismatched_success_never_replay(self):
        ready="ready_button_point,290,50,274,34,306,66"
        self.line.side_effect=[ready]
        self.auth.side_effect=DesktopError("navigation_pointer_unverified")
        with self.assertRaises(DesktopError):
            control.main_search_shortcut(20,None,self.auth)
        self.child.stdin.write.assert_not_called()
        self.auth.side_effect=None
        for first,last in [(ready,"shortcut_sent"),("ready","search_button_clicked"),(ready,"timeout")]:
            self.child.reset_mock();self.line.side_effect=[first,last]
            result=control.main_search_shortcut(20,None,self.auth)
            self.assertEqual(result.outcome,"dispatch_unconfirmed")
            self.assertTrue(result.attempted)
            self.child.stdin.write.assert_called_once_with(b"1")

    def test_independent_search_point_reasons_are_fixed_and_no_ack_on_unproven_target(self):
        for cause in ("focus_scope_multiple","focus_scope_missing","focus_scope_member",
                      "focus_scope_foreign_geometry","focus_scope_native_focus",
                      "button_enabled_unverified","button_visible_unverified",
                      "button_point_identity","button_integrated_name"):
            with self.subTest(cause=cause):
                self.child.reset_mock()
                self.auth.reset_mock()
                self.line.side_effect=[f"precondition_unverified:{cause}"]
                self.assertEqual(control.main_search_shortcut(20,None,self.auth),
                                 control.ControlReceipt("precondition_unverified",False,cause))
                self.auth.assert_not_called()
                self.child.stdin.write.assert_not_called()
        self.child.reset_mock()
        self.auth.reset_mock()
        self.line.side_effect=["ready_button_point,290,50,274,34,306,66",
                               "predispatch_changed:button_point_identity"]
        self.assertEqual(control.main_search_shortcut(20,None,self.auth),
                         control.ControlReceipt("predispatch_changed",True,"button_point_identity"))
        self.auth.assert_called_once_with(control.SearchButtonPoint((290,50),(274,34,306,66)))
        self.child.stdin.write.assert_called_once_with(b"1")

    def test_search_pointer_approval_deadline_cannot_send_ack(self):
        self.line.side_effect=["ready_button_point,290,50,274,34,306,66"]
        clock=Mock(side_effect=[0,1,22_000_000_001])
        result=control._dispatch("main_search_shortcut","채팅","closed",20,self.auth,clock=clock)
        self.assertEqual(result,control.ControlReceipt("precondition_unverified",False,"approval_deadline"))
        self.auth.assert_called_once()
        self.child.stdin.write.assert_not_called()

    def test_window_command_receipt_exact_and_no_generic_native_key(self):
        self.line.side_effect=["ready","window_action_sent"]
        self.assertEqual(control.window_action("activate",self.target,99,self.auth),control.ControlReceipt("window_action_sent",True))
        self.assertEqual(self.launch.call_args.args[0][-3:],["window_activate_exact","합성 방","500,600,700,8,9,400,640,99"])
        self.launch.reset_mock()
        for action,source in [("Return",20),("minimize",20),("raise",99),("activate",0)]:
            with self.subTest(action=action):
                with self.assertRaises(DesktopError):
                    control.window_action(action,self.target,source,self.auth)
        self.launch.assert_not_called()

    def test_installed_pe_foreground_and_root_checked_before_ack(self):
        with patch("app.desktop.window_switch._x11_foreground",return_value=99), \
             patch("app.desktop.window_switch._native_probe",return_value=self.target.native), \
             patch("app.handler.app_account._installed_main_mapping",return_value=False):
            with self.assertRaisesRegex(DesktopError,"native_window_context_unverified"):
                _control_exact("activate",self.target,99,self.auth)
        self.launch.assert_not_called()
