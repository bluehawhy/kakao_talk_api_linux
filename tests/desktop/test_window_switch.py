"""Typed native activation ACK, exact owner and independent foreground/stack evidence."""
from dataclasses import replace
from contextlib import nullcontext
import json
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import main
from app.desktop import window_switch as s, native_control
from app.handler import app_account
from app.uia.accessibility_actions import Diagnostics
from app.handler.closed_room_target import Shell
from app.desktop.desktop_control import DesktopError
from app.handler.internal_draft import Focus


MAIN=s.Target("main",Focus(10,10,"카카오톡",69,"123"),
    s.Native(101,32,"123456",(0,0,1288,834),True),(0,0,1280,800))
ROOM=s.Target("room",Focus(20,20,"합성 대화창",69,"123"),
    s.Native(202,32,"123456",(856,82,380,640),False),(856,82,380,640))
OTHER=replace(ROOM,focus=Focus(30,30,"합성 대화창",69,"123"),native=replace(ROOM.native,hwnd=303))


class WindowSwitchTests(TestCase):
    def setUp(self):
        self.control=Mock()
        self.service=s.WindowSwitch(desktop=self.control,clock=lambda:100.)
        self.auth=Mock()
        self.invalidate=Mock()
        self.viewer="Bearer synthetic"
        # Keep two overlapping windows in the same Linux and Win32 processes.
        self.active=20
        self.targets={"main":MAIN,"room":ROOM}
        self.enterContext(patch.object(s,"desktop_transaction",return_value=nullcontext()))
        self.enterContext(patch.object(s,"_x11_foreground",side_effect=lambda:self.active))
        self.measure=self.enterContext(patch.object(s,"_measure",side_effect=self.sample))
        self.probe=self.enterContext(patch.object(s,"_native_probe",side_effect=lambda focus: self.sample(
            "main" if focus.window==10 else "room",None if focus.window==10 else focus.title,self.control).native))
        self.enterContext(patch.object(s,"_resolve",side_effect=self.resolve))
        self.enterContext(patch.object(s,"_geometry",side_effect=lambda shell:
            self.targets["main" if shell.id==10 else "room"].rect))
        self.enterContext(patch.object(s,"_stacking",side_effect=lambda:(20,10) if self.active==10 else (10,20)))
        self.run=self.enterContext(patch.object(s,"_run",side_effect=AssertionError("no X11 write fallback")))
        self.mapping=self.enterContext(patch.object(app_account,"_installed_main_mapping",return_value=True))
        self.ack_actions=[]
        self.native=self.enterContext(patch.object(native_control,"window_action",side_effect=self.dispatch))
        self.addCleanup(self.run.assert_not_called)
        self.addCleanup(self.control.raise_active_window.assert_not_called)
        # A scope read, not an arbitrary user-supplied raw identifier, is
        # prerequisite to the room selection. Server remembers exact identity.
        self.data={"name_scope":"verified_chat_room","actionable":[],"context_binding":{"scope":"room","x11_window":20,"hwnd":202,"win32_pid":32},
                   "window_identity":{"x11":{"window_id":20,"pid":69,"rect":list(ROOM.rect)}},
                   "_native_scope_title":ROOM.focus.title,"_native_room_focus":ROOM.focus}
        self.assertEqual(self.service.remember_snapshot(self.data,self.viewer,self.auth,verified_open=ROOM.focus),ROOM.focus.title)

    def sample(self,scope,title,control):
        t=self.targets[scope]
        if scope=="room":
            self.assertEqual(title,t.focus.title)
        return replace(t,native=replace(t.native,foreground=self.active==t.focus.window))

    def resolve(self,scope,title,control):
        t=self.targets[scope]
        return t.focus,Shell(t.focus.window,t.focus.pid,t.focus.process_start,t.focus.title,*t.rect[2:])

    def dispatch(self,action,target,source,approve):
        self.assertEqual(source,self.active)
        self.assertEqual(target,self.sample(target.scope,target.focus.title if target.scope=="room" else None,self.control))
        approve() # READY -> independent exact context recheck -> one ACK
        self.ack_actions.append((action,target.focus.window,target.native.hwnd,source))
        if action=="activate":
            self.active=target.focus.window
        elif action=="raise":
            self.assertEqual(self.active,target.focus.window)
        else:
            self.fail("unexpected native action")
        return native_control.ControlReceipt("window_action_sent",True)

    def activate(self,scope,title=None,viewer=None):
        return self.service.activate(scope,title,viewer or self.viewer,self.auth,self.invalidate)

    def test_room_main_room_main_room_single_exact_activations(self):
        for scope,xid,hwnd in (("main",10,101),("room",20,202),("main",10,101),("room",20,202)):
            result=self.activate(scope,ROOM.focus.title if scope=="room" else None)
            self.assertEqual(result["state"],"activated")
            self.assertEqual(result["active_window"]["x11_window"],xid)
            self.assertEqual(result["active_window"]["hwnd"],hwnd)
            self.assertEqual(result["active_window"]["scope"],scope)
            self.assertTrue(result["raise_requested"])
            self.assertTrue(result["above_previous_window"])
            self.assertEqual(self.active,xid)
        self.assertEqual(self.ack_actions,[
            ("activate",10,101,20),("raise",10,101,10),
            ("activate",20,202,10),("raise",20,202,20),
            ("activate",10,101,20),("raise",10,101,10),
            ("activate",20,202,10),("raise",20,202,20)])
        self.assertEqual(self.native.call_count,8)
        self.assertEqual(self.invalidate.call_count,4)

    def test_already_active_raises_only_current_verified_window(self):
        reply=self.activate("room",ROOM.focus.title)
        self.assertEqual(reply["state"],"already_active")
        self.native.assert_called_once()
        self.assertEqual(self.ack_actions,[("raise",20,202,20)])

    def test_wrong_title_or_other_viewer_never_focuses(self):
        with self.assertRaisesRegex(s.WindowSwitchError,"window_switch_room_unknown"):
            self.activate("room")
        with self.assertRaisesRegex(s.WindowSwitchError,"window_switch_room_changed"):
            self.activate("room","다른 합성 대화창")
        with self.assertRaisesRegex(s.WindowSwitchError,"window_switch_room_unknown"):
            self.activate("room",ROOM.focus.title,viewer="Bearer different")
        self.native.assert_not_called()
        self.control.raise_active_window.assert_not_called()

    def test_same_title_same_process_recreated_hwnd_rejected(self):
        self.active=10
        self.targets["room"]=replace(ROOM,native=replace(ROOM.native,hwnd=303))
        with self.assertRaisesRegex(s.WindowSwitchError,"window_switch_room_changed"):
            self.activate("room",ROOM.focus.title)
        self.native.assert_not_called()

    def test_unrelated_keyboard_focus_and_unknown_room_source_rejected(self):
        self.active=999
        with self.assertRaisesRegex(s.WindowSwitchError,"window_switch_source_unverified"):
            self.activate("main")
        self.active=20
        with self.assertRaisesRegex(s.WindowSwitchError,"window_switch_source_unverified"):
            self.activate("main",viewer="Bearer different")
        self.native.assert_not_called()

    def test_duplicate_room_or_other_xid_rejected_before_dispatch(self):
        self.active=10
        def ambiguous(scope,title,control):
            if scope=="room":
                raise DesktopError("room_ambiguous")
            return self.sample(scope,title,control)
        self.measure.side_effect=ambiguous
        with self.assertRaisesRegex(s.WindowSwitchError,"window_switch_target_unverified"):
            self.activate("room",ROOM.focus.title)
        self.native.assert_not_called()
        self.measure.side_effect=self.sample
        self.targets["room"]=OTHER
        with self.assertRaisesRegex(s.WindowSwitchError,"window_switch_room_changed"):
            self.activate("room",ROOM.focus.title)
        self.native.assert_not_called()

    def test_ambiguous_dispatch_rechecks_never_repeats_or_raises_wrong_window(self):
        self.active=10
        def unknown(action,target,source,approve):
            approve()
            self.ack_actions.append((action,target.focus.window,target.native.hwnd,source))
            return native_control.ControlReceipt("dispatch_unconfirmed",True)
        self.native.side_effect=unknown
        with self.assertRaises(s.WindowSwitchError) as exc:
            self.activate("room",ROOM.focus.title)
        self.assertTrue(exc.exception.attempted)
        self.native.assert_called_once()
        self.assertEqual(self.ack_actions,[("activate",20,202,10)])

    def test_ambiguous_native_receipt_never_promotes_actual_x11_success_or_raises(self):
        self.active=10
        def changed_then_unknown(action,target,source,approve):
            self.dispatch(action,target,source,approve)
            return native_control.ControlReceipt("dispatch_unconfirmed",True)
        self.native.side_effect=changed_then_unknown
        with self.assertRaises(s.WindowSwitchError) as exc:
            self.activate("room",ROOM.focus.title)
        self.assertTrue(exc.exception.attempted)
        self.assertEqual(self.active,20)
        self.native.assert_called_once()
        self.assertEqual(self.ack_actions,[("activate",20,202,10)])

    def test_positive_receipt_without_x11_foreground_change_is_unconfirmed(self):
        self.active=10
        def no_change(action,target,source,approve):
            approve()
            return native_control.ControlReceipt("window_action_sent",True)
        self.native.side_effect=no_change
        with self.assertRaisesRegex(s.WindowSwitchError,"window_switch_unconfirmed") as exc:
            self.activate("room",ROOM.focus.title)
        self.assertTrue(exc.exception.attempted)
        self.native.assert_called_once()
        self.assertEqual(self.active,10)

    def test_foreign_installed_mapping_prevents_native_request(self):
        self.active=10
        self.mapping.return_value=False
        with self.assertRaises(s.WindowSwitchError) as exc:
            self.activate("room",ROOM.focus.title)
        self.assertFalse(exc.exception.attempted)
        self.native.assert_not_called()

    def test_ready_recheck_changed_target_prevents_ack(self):
        self.active=10
        def changed_before_ack(action,target,source,approve):
            self.targets["room"]=replace(ROOM,native=replace(ROOM.native,hwnd=909))
            approve()
            self.fail("must not reach ACK")
        self.native.side_effect=changed_before_ack
        with self.assertRaises(s.WindowSwitchError) as exc:
            self.activate("room",ROOM.focus.title)
        self.assertFalse(exc.exception.attempted)
        self.native.assert_called_once()
        self.assertEqual(self.ack_actions,[])
    def test_stack_unknown_does_not_claim_raised_above_other_window(self):
        self.active=10
        s._stacking.side_effect=ValueError("no stacking")
        result=self.activate("room",ROOM.focus.title)
        self.assertEqual(result["state"],"activated")
        self.assertIsNone(result["above_previous_window"])

    def test_known_negative_stack_is_unconfirmed_without_replay(self):
        self.active=10
        s._stacking.side_effect=None
        s._stacking.return_value=(20,10) # requested room remains below old main
        with self.assertRaisesRegex(s.WindowSwitchError,"window_switch_unconfirmed") as exc:
            self.activate("room",ROOM.focus.title)
        self.assertTrue(exc.exception.attempted)
        self.assertEqual(self.active,20)
        self.assertEqual(self.ack_actions,[("activate",20,202,10),("raise",20,202,20)])
        self.assertEqual(self.native.call_count,2)

    def test_secondary_popup_without_actual_open_receipt_not_pinned(self):
        self.assertIsNone(self.service.remember_snapshot(self.data,self.viewer,self.auth,verified_open=None))
        self.assertIsNone(self.service.room_title(self.viewer))
        with self.assertRaisesRegex(s.WindowSwitchError,"window_switch_room_unknown"):
            self.activate("room")
        self.native.assert_not_called()

    def test_native_source_changed_before_activation_stops(self):
        self.active=10
        self.probe.side_effect=None
        self.probe.return_value=replace(MAIN.native,hwnd=909)
        with self.assertRaisesRegex(s.WindowSwitchError,"window_switch_source_unverified"):
            self.activate("room",ROOM.focus.title)
        self.native.assert_not_called()

    def test_native_target_changes_before_raise_stops_without_retry(self):
        self.active=10
        def changed_after_ack(action,target,source,approve):
            receipt=self.dispatch(action,target,source,approve)
            self.targets["room"]=replace(ROOM,native=replace(ROOM.native,hwnd=999))
            return receipt
        self.native.side_effect=changed_after_ack
        with self.assertRaisesRegex(s.WindowSwitchError,"window_switch_unconfirmed") as exc:
            self.activate("room",ROOM.focus.title)
        self.assertTrue(exc.exception.attempted)
        self.native.assert_called_once()
        self.assertEqual(self.ack_actions,[("activate",20,202,10)])

    def test_bad_snapshot_pin_never_remembers_other_window(self):
        wrong={**self.data,"context_binding":{**self.data["context_binding"],"hwnd":999}}
        self.assertIsNone(self.service.remember_snapshot(wrong,self.viewer,self.auth,verified_open=ROOM.focus))
        self.assertIsNone(self.service.room_title(self.viewer))
        with self.assertRaisesRegex(s.WindowSwitchError,"window_switch_room_unknown"):
            self.activate("room")
        self.native.assert_not_called()


class NativeProbeTests(TestCase):
    def test_scope_probe_uses_exact_private_xid_and_valid_receipt(self):
        data={"x11_window":20,"hwnd":202,"pid":32,"rect":[856,82,380,640],
              "foreground":False,"process_start":"133123123123123123"}
        with patch.object(s,"_run",return_value=json.dumps(data).encode()) as run:
            native=s._native_probe(ROOM.focus)
            self.assertEqual(native.hwnd,202)
            self.assertFalse(native.foreground)
            run.assert_called_once_with("wine","/opt/kakao/kakao-accessibility.exe","probe_window_context",
                ROOM.focus.title,expected_xid=20,timeout=3)
        for field,bad in (("x11_window",10),("hwnd",True),("pid",0),("process_start","0"),
                          ("foreground",1),("rect",[0,0,99999,99999])):
            with patch.object(s,"_run",return_value=json.dumps({**data,field:bad}).encode()):
                with self.assertRaises(ValueError):
                    s._native_probe(ROOM.focus)

    def test_measure_fresh_native_foreground_must_match_x11(self):
        shell=Shell(20,69,"123",ROOM.focus.title,380,640)
        with patch.object(s,"_x11_foreground",return_value=10),patch.object(s,"_resolve",return_value=(ROOM.focus,shell)),                 patch.object(s,"_geometry",return_value=ROOM.rect),                 patch.object(s,"_native_probe",return_value=replace(ROOM.native,foreground=True)) as probe:
            with self.assertRaisesRegex(s.WindowSwitchError,"window_switch_foreground_mismatch"):
                s._measure("room",ROOM.focus.title,Mock())
            probe.assert_called_once_with(ROOM.focus)


class ActivationApiTests(TestCase):
    def test_authorized_endpoint_no_arbitrary_identity_fields_and_no_store(self):
        client=TestClient(main.app)
        path="/v1/desktop/chat-send/accessibility/activate?scope=room"
        headers={"Authorization":"Bearer fixture"}
        def authorize(value):
            if value!="Bearer fixture":
                raise HTTPException(401,detail={"code":"viewer_session_required"})
        result={"state":"activated","scope":"room","active_window":ROOM.public()}
        with patch.object(main,"authorize_viewer_session",side_effect=authorize),              patch.object(main._window_switch,"activate",return_value=result) as activate:
            self.assertEqual(client.post(path,json={"room_title":ROOM.focus.title}).status_code,401)
            self.assertEqual(client.post(path,headers=headers,json={"room_title":ROOM.focus.title,"hwnd":202}).status_code,422)
            activate.assert_not_called()
            reply=client.post(path,headers=headers,json={"room_title":ROOM.focus.title})
            self.assertEqual(reply.status_code,200)
            self.assertEqual(reply.headers["Cache-Control"],"no-store")
            self.assertEqual(reply.json(),result)
            self.assertEqual(activate.call_args.args[:3],("room",ROOM.focus.title,"Bearer fixture"))
            self.assertEqual(activate.call_args.args[-1],main._uia_diagnostics.invalidate_all)
            activate.side_effect=s.WindowSwitchError("window_switch_unconfirmed",attempted=True)
            reply=client.post(path,headers=headers,json={"room_title":ROOM.focus.title})
            self.assertEqual(reply.status_code,409)
            self.assertEqual(reply.json()["detail"],{"code":"window_switch_unconfirmed","action_attempted":True})

    def test_invalidation_clears_all_viewers_old_number_tickets(self):
        d=Diagnostics(desktop=Mock())
        # Tickets are acquired/consumed only via server-side snapshots; a
        # window switch invalidates even other authorized viewers' old reads.
        d._tickets={"one":object(),"two":object()}
        d.invalidate_all()
        self.assertEqual(d._tickets,{})
