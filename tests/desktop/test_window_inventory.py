"""Exact ID inventory distinguishes duplicate title and cannot select foreign IDs."""
from contextlib import nullcontext
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, patch

from app.desktop import window_inventory as w, window_switch as s, native_control
from app.handler import app_account
from app.desktop.window_switch import Target, Native, WindowSwitchError
from app.handler.internal_draft import Focus

MAIN=Target("main",Focus(1,1,"카카오톡",10,"100"),Native(11,20,"200",(0,0,380,640),True),(0,0,380,640))
ROOM=Target("popup_or_unverified",Focus(2,2,"동일",10,"100"),Native(22,20,"200",(50,40,380,640),False),(50,40,380,640))
OTHER=replace(ROOM,focus=replace(ROOM.focus,window=3,keyboard_window=3),native=replace(ROOM.native,hwnd=33))


class WindowInventoryTests(TestCase):
    def setUp(self):
        self.desktop=Mock()
        self.inventory=w.WindowInventory(desktop=self.desktop,secret=b"test")
        self.auth=Mock()
        self.invalidate=Mock()
        self.viewer="Bearer fixture"
        self.active=1
        self.targets={1:MAIN,2:ROOM,3:OTHER}
        self.enterContext(patch.object(w,"desktop_transaction",return_value=nullcontext()))
        self.enterContext(patch.object(w,"_x11_foreground",side_effect=lambda:self.active))
        self.enterContext(patch.object(w,"_client_ids",side_effect=lambda d:tuple(self.targets)))
        self.measure=self.enterContext(patch.object(w,"_candidate",side_effect=self.sample))
        self.enterContext(patch.object(w,"_stacking",side_effect=lambda:tuple(x for x in self.targets if x!=self.active)+(self.active,)))
        self.run=self.enterContext(patch.object(w,"_run",side_effect=AssertionError("no X11 write fallback")))
        self.enterContext(patch.object(s,"_x11_foreground",side_effect=lambda:self.active))
        self.enterContext(patch.object(s,"_native_probe",side_effect=lambda focus:self.sample(focus.window,self.active,0,self.desktop).native))
        self.mapping=self.enterContext(patch.object(app_account,"_installed_main_mapping",return_value=True))
        self.ack_actions=[]
        self.native=self.enterContext(patch.object(native_control,"window_action",side_effect=self.dispatch))
        self.addCleanup(self.run.assert_not_called)
        self.addCleanup(self.desktop.raise_active_window.assert_not_called)

    def sample(self,xid,active,deadline,desktop):
        t=self.targets[xid]
        return w.Observed(t.focus,replace(t.native,foreground=xid==self.active),t.rect)

    def dispatch(self,action,target,source,approve):
        self.assertEqual(source,self.active)
        self.assertEqual(target,self.sample(target.focus.window,self.active,0,self.desktop))
        approve()
        self.ack_actions.append((action,target.focus.window,target.native.hwnd,source))
        if action=="activate":
            self.active=target.focus.window
        elif action=="raise":
            self.assertEqual(self.active,target.focus.window)
        else:
            self.fail("unexpected native action")
        return native_control.ControlReceipt("window_action_sent",True)

    def test_duplicate_title_exact_id_and_opaque_viewer_scoping(self):
        result=self.inventory.inventory(self.viewer,self.auth)
        same=[x for x in result["windows"] if x["x11_window"] in {2,3}]
        self.assertEqual(len(same),2)
        self.assertEqual([w["title"] for w in same],["동일","동일"])
        self.assertNotEqual(same[0]["id"],same[1]["id"])
        self.assertNotEqual(result["windows"][0]["id"],
            self.inventory.inventory("Bearer other",self.auth)["windows"][0]["id"])
        self.native.assert_not_called()
        out=self.inventory.activate(same[1]["id"],self.viewer,self.auth,self.invalidate)
        self.assertEqual(out["active_window"]["x11_window"],3)
        self.assertEqual(out["active_window"]["hwnd"],33)
        self.assertEqual(out["active_window_id"],same[1]["id"])
        self.assertEqual(self.native.call_count,2)
        self.assertEqual(self.ack_actions,[("activate",3,33,1),("raise",3,33,3)])
        self.invalidate.assert_called_once()

    def test_stale_and_foreign_ids_blocked(self):
        id=self.inventory.inventory(self.viewer,self.auth)["windows"][1]["id"]
        with self.assertRaisesRegex(WindowSwitchError,"window_inventory_stale"):
            self.inventory.activate(id,"Bearer other",self.auth,self.invalidate)
        self.targets[2]=replace(ROOM,native=replace(ROOM.native,hwnd=99))
        with self.assertRaisesRegex(WindowSwitchError,"window_inventory_stale"):
            self.inventory.activate(id,self.viewer,self.auth,self.invalidate)
        self.native.assert_not_called()
        self.invalidate.assert_not_called()

    def test_foreground_recheck_stops_and_never_replays(self):
        id=self.inventory.inventory(self.viewer,self.auth)["windows"][1]["id"]
        def no_change(action,target,source,approve):
            approve()
            return native_control.ControlReceipt("window_action_sent",True)
        self.native.side_effect=no_change
        with self.assertRaisesRegex(WindowSwitchError,"window_inventory_unconfirmed") as exc:
            self.inventory.activate(id,self.viewer,self.auth,self.invalidate)
        self.assertTrue(exc.exception.attempted)
        self.native.assert_called_once()

    def test_ambiguous_activation_receipt_no_raise_even_if_x11_focus_changed(self):
        id=self.inventory.inventory(self.viewer,self.auth)["windows"][1]["id"]
        def ambiguous(action,target,source,approve):
            self.dispatch(action,target,source,approve)
            return native_control.ControlReceipt("dispatch_unconfirmed",True)
        self.native.side_effect=ambiguous
        with self.assertRaisesRegex(WindowSwitchError,"window_inventory_unconfirmed") as exc:
            self.inventory.activate(id,self.viewer,self.auth,self.invalidate)
        self.assertTrue(exc.exception.attempted);self.assertEqual(self.active,2)
        self.native.assert_called_once();self.assertEqual(self.ack_actions,[("activate",2,22,1)])

    def test_ready_recheck_replaced_same_title_native_hwnd_prevents_ack(self):
        id=self.inventory.inventory(self.viewer,self.auth)["windows"][1]["id"]
        def changed_before_ack(action,target,source,approve):
            self.targets[2]=replace(ROOM,native=replace(ROOM.native,hwnd=99))
            approve()
            self.fail("must not ACK replaced window")
        self.native.side_effect=changed_before_ack
        with self.assertRaisesRegex(WindowSwitchError,"window_inventory_stale") as exc:
            self.inventory.activate(id,self.viewer,self.auth,self.invalidate)
        self.assertFalse(exc.exception.attempted);self.native.assert_called_once()
        self.assertEqual(self.ack_actions,[])

    def test_unverified_installed_mapping_blocks_activation_before_helper(self):
        id=self.inventory.inventory(self.viewer,self.auth)["windows"][1]["id"]
        self.mapping.return_value=False
        with self.assertRaisesRegex(WindowSwitchError,"window_inventory_stale"):
            self.inventory.activate(id,self.viewer,self.auth,self.invalidate)
        self.native.assert_not_called()

    def test_known_negative_stack_is_unconfirmed_without_replay(self):
        id=self.inventory.inventory(self.viewer,self.auth)["windows"][1]["id"]
        w._stacking.side_effect=None
        w._stacking.return_value=(2,1,3) # selected exact room below other verified clients
        with self.assertRaisesRegex(WindowSwitchError,"window_inventory_unconfirmed") as exc:
            self.inventory.activate(id,self.viewer,self.auth,self.invalidate)
        self.assertTrue(exc.exception.attempted)
        self.assertEqual(self.active,2)
        self.assertEqual(self.ack_actions,[("activate",2,22,1),("raise",2,22,2)])
        self.assertEqual(self.native.call_count,2)

    def test_unknown_stack_reports_no_above_claim(self):
        id=self.inventory.inventory(self.viewer,self.auth)["windows"][1]["id"]
        w._stacking.side_effect=ValueError("unknown stacking")
        result=self.inventory.activate(id,self.viewer,self.auth,self.invalidate)
        self.assertEqual(result["state"],"activated")
        self.assertIsNone(result["above_verified_windows"])
        self.assertEqual(self.ack_actions,[("activate",2,22,1),("raise",2,22,2)])

    def test_nonmain_scope_requires_room_receipt(self):
        self.active=2
        windows=self.inventory.inventory(self.viewer,self.auth,
                                         verified_open=ROOM.focus)["windows"]
        self.assertEqual([w["scope"] for w in windows],["main","room","popup_or_unverified"])

    def test_unverified_foreign_window_never_returned(self):
        self.targets[4]=OTHER
        def sample(xid,active,deadline,desktop):
            if xid==4: raise WindowSwitchError("window_inventory_unverified")
            return self.sample(xid,active,deadline,desktop)
        self.measure.side_effect=sample
        windows=self.inventory.inventory(self.viewer,self.auth)["windows"]
        self.assertEqual([w["x11_window"] for w in windows],[1,2,3])

    def test_historic_read_hint_requires_both_process_lifetimes_and_exact_window(self):
        original=replace(ROOM,scope="room",native=replace(ROOM.native,foreground=True))
        self.inventory.remember_active(self.viewer,original)
        self.assertTrue(self.inventory.previous_room(self.viewer,original))
        self.assertFalse(self.inventory.previous_room("Bearer other",original))
        for field in ("hwnd","pid","process_start"):
            value=getattr(original.native,field)
            changed=replace(original,native=replace(original.native,**{field:value+1 if isinstance(value,int) else value+"1"}))
            self.assertFalse(self.inventory.previous_room(self.viewer,changed))
        for field in ("window","pid","process_start","title"):
            value=getattr(original.focus,field)
            changed=replace(original,focus=replace(original.focus,**{field:value+1 if isinstance(value,int) else value+"1"}))
            self.assertFalse(self.inventory.previous_room(self.viewer,changed))
        self.assertFalse(self.inventory.previous_room(self.viewer,replace(original,scope="popup_or_unverified")))
        self.assertFalse(self.inventory.previous_room(self.viewer,replace(original,native=replace(original.native,foreground=False))))
