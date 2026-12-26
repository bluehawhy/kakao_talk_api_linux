"""Exact ID inventory distinguishes duplicate title and cannot select foreign IDs."""
from contextlib import nullcontext
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, patch

from app.desktop import window_inventory as w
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
        self.run=self.enterContext(patch.object(w,"_run",side_effect=self.dispatch))
        self.desktop.raise_active_window.side_effect=lambda xid,guard:(guard(),True)[1]

    def sample(self,xid,active,deadline,desktop):
        t=self.targets[xid]
        return w.Observed(t.focus,replace(t.native,foreground=xid==self.active),t.rect)

    def dispatch(self,*args,**kwargs):
        self.assertEqual(args[:3],("xdotool","windowactivate","--sync"))
        self.active=int(args[3])
        return b""

    def test_duplicate_title_exact_id_and_opaque_viewer_scoping(self):
        result=self.inventory.inventory(self.viewer,self.auth)
        same=[x for x in result["windows"] if x["x11_window"] in {2,3}]
        self.assertEqual(len(same),2)
        self.assertEqual([w["title"] for w in same],["동일","동일"])
        self.assertNotEqual(same[0]["id"],same[1]["id"])
        self.assertNotEqual(result["windows"][0]["id"],
            self.inventory.inventory("Bearer other",self.auth)["windows"][0]["id"])
        self.run.assert_not_called()
        out=self.inventory.activate(same[1]["id"],self.viewer,self.auth,self.invalidate)
        self.assertEqual(out["active_window"]["x11_window"],3)
        self.assertEqual(out["active_window"]["hwnd"],33)
        self.assertEqual(out["active_window_id"],same[1]["id"])
        self.assertEqual(self.run.call_count,1)
        self.invalidate.assert_called_once()

    def test_stale_and_foreign_ids_blocked(self):
        id=self.inventory.inventory(self.viewer,self.auth)["windows"][1]["id"]
        with self.assertRaisesRegex(WindowSwitchError,"window_inventory_stale"):
            self.inventory.activate(id,"Bearer other",self.auth,self.invalidate)
        self.targets[2]=replace(ROOM,native=replace(ROOM.native,hwnd=99))
        with self.assertRaisesRegex(WindowSwitchError,"window_inventory_stale"):
            self.inventory.activate(id,self.viewer,self.auth,self.invalidate)
        self.run.assert_not_called()
        self.invalidate.assert_not_called()

    def test_foreground_recheck_stops_and_never_replays(self):
        id=self.inventory.inventory(self.viewer,self.auth)["windows"][1]["id"]
        self.run.side_effect=None
        self.run.return_value=b""
        with self.assertRaisesRegex(WindowSwitchError,"window_inventory_unconfirmed"):
            self.inventory.activate(id,self.viewer,self.auth,self.invalidate)
        self.run.assert_called_once()
        self.desktop.raise_active_window.assert_not_called()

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
