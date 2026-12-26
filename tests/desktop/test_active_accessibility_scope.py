"""Foreground status and auto-scope diagnostics never activate a window."""
from contextlib import nullcontext
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import main
from app.desktop import window_switch as s
from app.handler.internal_draft import Focus
from app.desktop.desktop_control import DesktopError, DesktopLockTimeout

MAIN=s.Target("main",Focus(10,10,"카카오톡",69,"123"),
    s.Native(101,32,"123456",(0,0,400,640),True),(0,0,400,640))
ROOM=s.Target("room",Focus(20,20,"합성 대화창",69,"123"),
    s.Native(202,32,"123456",(410,0,400,640),True),(410,0,400,640))


class ActiveScopeTests(TestCase):
    def setUp(self):
        self.service=s.WindowSwitch(desktop=Mock(),clock=lambda:100.)
        self.auth=Mock()
        self.enterContext(patch.object(s,"desktop_transaction",return_value=nullcontext()))
        self.active=self.enterContext(patch.object(s,"_x11_foreground",return_value=20))
        self.focus=self.enterContext(patch.object(s,"current_focus",return_value=ROOM.focus))
        self.measure=self.enterContext(patch.object(s,"_measure",side_effect=lambda scope,title,control:
            replace(MAIN,native=replace(MAIN.native,foreground=False)) if scope=="main" else ROOM))
        self.run=self.enterContext(patch.object(s,"_run",return_value=b"room_structure unverified\n"))
        self.read_focus=self.enterContext(patch.object(s,"_measure_focus",return_value=ROOM))
    def status(self,opened=None):
        return self.service.active_status("Bearer synthetic",self.auth,verified_open=opened)

    def test_main_status_native_identity_no_action(self):
        self.active.return_value=10
        self.measure.side_effect=None;self.measure.return_value=MAIN
        result=self.status()
        self.assertEqual(result["active_window"],MAIN.public())
        self.assertEqual(result["state"],"verified")
        self.focus.assert_not_called();self.run.assert_not_called()

    def test_pinned_or_structurally_verified_room_and_unknown_popup(self):
        result=self.status()
        self.assertEqual(result["state"],"unverified")
        self.assertEqual(result["active_window"]["scope"],"popup_or_unverified")
        self.assertEqual(self.status(ROOM.focus)["active_window"],ROOM.public())
        # Independent semantic proof of manually opened room, no pin/ticket.
        self.service._structural_rooms.clear()
        self.run.return_value=b"room_structure verified\n"
        self.assertEqual(self.status()["active_window"],ROOM.public())
        self.assertEqual(self.status()["active_window"],ROOM.public())
        self.assertEqual(self.run.call_count,2)
        self.service.desktop.raise_active_window.assert_not_called()
        self.assertTrue(all(call.args[:3]==("wine","/opt/kakao/kakao-accessibility.exe","probe_room_structure")
                            for call in self.run.call_args_list))

    def test_duplicate_title_status_uses_exact_current_focus_not_unique_title(self):
        self.measure.side_effect=DesktopError("room_ambiguous")
        self.assertEqual(self.status(ROOM.focus)["active_window"],ROOM.public())
        self.read_focus.assert_called_once_with(ROOM.focus,self.service.desktop)
        self.assertTrue(all(call.args[0]=="main" for call in self.measure.call_args_list))

    def test_foreground_moves_or_foreign_window_no_identity_disclosed(self):
        self.active.side_effect=[20,999]
        self.assertIsNone(self.status(ROOM.focus)["active_window"])
        self.active.side_effect=None;self.active.return_value=999
        self.focus.side_effect=DesktopError("foreign")
        self.assertIsNone(self.status()["active_window"])

    def test_auto_route_exact_scope_and_unchanged_xid(self):
        client=TestClient(main.app)
        path="/v1/desktop/chat-send/accessibility/names?scope=auto"
        data={"bounds":[0,0,400,640],"total":0,"rows":[],"names":[],"name_scope":"signed_in_main",
              "context_binding":{"scope":"main","x11_window":10,"hwnd":101,"win32_pid":32},
              "window_identity":{"x11":{"rect":[0,0,400,640]}},"_native_scope_title":"카카오톡"}
        with patch.object(main,"authorize_viewer_session"), \
             patch.object(main._window_switch,"active_target",return_value=MAIN) as target, \
             patch.object(main.uia_overlay,"inspect",return_value=data) as inspect:
            result=client.post(path,headers={"Authorization":"Bearer test"})
            self.assertEqual(result.status_code,200)
            self.assertEqual(result.json()["requested_scope"],"auto")
            self.assertEqual(result.json()["active_window"],MAIN.public())
            self.assertEqual(inspect.call_args.kwargs["scope"],"main")
            data["context_binding"]["hwnd"]=999
            self.assertEqual(client.post(path,headers={"Authorization":"Bearer test"}).status_code,409)
            target.return_value=replace(ROOM,scope="popup_or_unverified")
            inspect.reset_mock()
            with patch.object(main.active_window_read,"inspect",return_value={"name_scope":"verified_kakao_window"}) as generic:
                response=client.post(path,headers={"Authorization":"Bearer test"})
                self.assertEqual(response.status_code,200)
                self.assertEqual(response.json()["name_scope"],"verified_kakao_window")
                self.assertEqual(generic.call_args.args[0],target.return_value)
            inspect.assert_not_called()
            target.return_value=None
            response=client.post(path,headers={"Authorization":"Bearer test"})
            self.assertEqual(response.status_code,409)
            self.assertEqual(response.json()["detail"]["code"],"accessibility_active_scope_unverified")

    def test_foreground_change_invalidates_only_on_identity_transition(self):
        invalidate=Mock()
        def active():
            return self.service.active_target("Bearer synthetic",self.auth,
                verified_open=ROOM.focus,invalidate=invalidate)
        self.active.return_value=10
        self.measure.side_effect=lambda scope,title,control: replace(MAIN,native=replace(MAIN.native,foreground=self.active.return_value==10)) if scope=="main" else ROOM
        self.assertEqual(active(),MAIN);self.assertEqual(active(),MAIN)
        self.assertEqual(invalidate.call_count,1)
        self.active.return_value=20
        self.assertEqual(active(),ROOM);self.assertEqual(invalidate.call_count,2)
        self.active.return_value=999;self.focus.side_effect=DesktopError("foreign")
        self.assertIsNone(active());self.assertIsNone(active())
        self.assertEqual(invalidate.call_count,3)
        self.active.return_value=10
        self.assertEqual(active(),MAIN)
        self.assertEqual(invalidate.call_count,4)

    def test_inventory_routes_are_authenticated_and_opaque_id_only(self):
        client=TestClient(main.app)
        path="/v1/desktop/chat-send/accessibility/windows"
        headers={"Authorization":"Bearer fixture"}
        ident="a"*64
        result={"state":"verified","windows":[],"complete":True,"active_window_id":None}
        with patch.object(main,"authorize_viewer_session"), \
             patch.object(main._window_inventory,"inventory",return_value=result) as inventory, \
             patch.object(main._window_inventory,"activate",return_value={"state":"activated"}) as activate:
            reply=client.get(path,headers=headers)
            self.assertEqual(reply.json(),result)
            self.assertEqual(reply.headers["Cache-Control"],"no-store")
            inventory.assert_called_once()
            for body in ({"window_id":"10"},{"window_id":ident,"hwnd":101},{"title":"카카오톡"}):
                self.assertEqual(client.post(path+"/activate",headers=headers,json=body).status_code,422)
            activate.assert_not_called()
            self.assertEqual(client.post(path+"/activate",headers=headers,json={"window_id":ident}).status_code,200)
            self.assertEqual(activate.call_args.args[0],ident)
        with patch.object(main,"authorize_viewer_session",side_effect=HTTPException(401)), \
             patch.object(main._window_inventory,"inventory") as inventory, \
             patch.object(main._window_inventory,"activate") as activate:
            self.assertEqual(client.get(path,headers=headers).status_code,401)
            self.assertEqual(client.post(path+"/activate",headers=headers,json={"window_id":ident}).status_code,401)
            inventory.assert_not_called();activate.assert_not_called()

    def test_busy_poll_not_actual_foreground_observation_or_invalidation(self):
        invalidate=Mock()
        self.active.return_value=10
        self.measure.side_effect=None;self.measure.return_value=MAIN
        self.service.active_status("Bearer synthetic",self.auth,invalidate=invalidate)
        invalidate.assert_called_once()
        self.active.reset_mock()
        with patch.object(s,"desktop_transaction",side_effect=DesktopLockTimeout("desktop is busy")), \
             patch.object(main,"_window_switch",self.service), \
             patch.object(main,"authorize_viewer_session"), \
             patch.object(main._uia_diagnostics,"invalidate_all") as endpoint_invalidate, \
             patch.object(main._window_inventory,"remember_active") as remember:
            response=TestClient(main.app).get("/v1/desktop/chat-send/accessibility/active",
                                              headers={"Authorization":"Bearer synthetic"})
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.headers["Cache-Control"],"no-store")
            self.assertEqual(response.json(),{"state":"busy","active_window":None,"switch_room_title":None})
            self.active.assert_not_called();endpoint_invalidate.assert_not_called();remember.assert_not_called()
        self.service.active_status("Bearer synthetic",self.auth,invalidate=invalidate)
        invalidate.assert_called_once()  # unchanged actual foreground
        with patch.object(main,"authorize_viewer_session"), \
             patch.object(main._window_inventory,"inventory",side_effect=DesktopLockTimeout("busy")):
            response=TestClient(main.app).get("/v1/desktop/chat-send/accessibility/windows",
                                              headers={"Authorization":"Bearer synthetic"})
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.json()["state"],"busy")

    def test_status_authenticated_before_probe(self):
        with patch.object(main,"authorize_viewer_session",side_effect=HTTPException(401)), \
             patch.object(main._window_switch,"active_status") as status:
            response=TestClient(main.app).get("/v1/desktop/chat-send/accessibility/active")
            self.assertEqual(response.status_code,401)
            self.assertEqual(response.headers["Cache-Control"],"no-store")
            status.assert_not_called()

    def test_earlier_exact_room_is_consistently_readable_after_new_room_and_missing_structure(self):
        from app.desktop.window_inventory import WindowInventory,Observed
        now=[100.]
        inventory=WindowInventory(desktop=Mock(),clock=lambda:now[0])
        viewer="Bearer synthetic"
        inventory.remember_active(viewer,ROOM)
        other=replace(ROOM,focus=replace(ROOM.focus,window=21,keyboard_window=21),native=replace(ROOM.native,hwnd=203))
        # The latest Open records another room; the old header/composer probe
        # can temporarily report unverified when Wine has not repainted it.
        self.assertEqual(inventory._scope(s._hash(viewer),Observed(ROOM.focus,ROOM.native,ROOM.rect),other.focus,None),"room")
        status=self.service.active_status(viewer,self.auth,verified_open=other.focus,
             previous_room=lambda t:inventory.previous_room(viewer,t),
             remember=lambda t:inventory.remember_active(viewer,t))
        self.assertEqual(status["active_window"]["scope"],"room")
        self.assertEqual(status["active_window"]["room_evidence"],"previously_verified_exact")
        self.assertEqual(status["state"],"unverified")  # historical hint, not current structural proof
        self.assertTrue(status["readable"])
        self.assertEqual(self.run.call_count,1)
        self.assertIsNone(self.service._pin(viewer))
        # Cache-only reads do not become fresh verified observations.
        now[0]=100.+3601.
        status=self.service.active_status(viewer,self.auth,verified_open=other.focus,
             previous_room=lambda t:inventory.previous_room(viewer,t))
        self.assertEqual(status["active_window"]["scope"],"popup_or_unverified")
        self.service.desktop.raise_active_window.assert_not_called()

    def test_previous_room_receipt_cannot_override_conflicting_native_pin(self):
        viewer="Bearer synthetic"
        old=replace(ROOM,native=replace(ROOM.native,hwnd=99))
        self.service._rooms[s._hash(viewer)]=s.RoomPin(old,200.)
        previous=Mock(return_value=True)
        self.assertEqual(self.service.active_status(viewer,self.auth,
            verified_open=ROOM.focus,previous_room=previous)["active_window"]["scope"],"popup_or_unverified")
        previous.assert_not_called()

    def test_previous_room_still_runs_fresh_room_reader_and_never_promotes_pin_or_actions(self):
        client=TestClient(main.app);path="/v1/desktop/chat-send/accessibility/names?scope=auto"
        target=replace(ROOM,room_evidence="previously_verified_exact")
        bubble={"id":1,"proof":"value_readonly","name":"","value":"합성 본문","text":None}
        data={"bounds":list(ROOM.rect),"total":1,"rows":[],"names":[],"name_scope":"verified_chat_room",
            "context_binding":{"scope":"room","x11_window":ROOM.focus.window,"hwnd":ROOM.native.hwnd,"win32_pid":ROOM.native.pid},
            "window_identity":{"x11":{"rect":list(ROOM.rect)}},"_native_scope_title":ROOM.focus.title,
            "actionable":[],"room_frame_stable":True,"room_edit_diagnostics":[],"room_native_edit_probe":"missing",
            "room_edit_hits":[],"room_bubble_reads":[bubble]}
        with patch.object(main,"authorize_viewer_session"),patch.object(main,"desktop_transaction",return_value=nullcontext()),              patch.object(main._window_switch,"active_target",return_value=target),              patch.object(main._window_switch,"remember_snapshot") as pin,              patch.object(main._window_switch,"recheck_read_only_room") as recheck,              patch.object(main._uia_diagnostics,"issue") as issue,              patch.object(main.uia_overlay,"inspect",return_value=data) as inspect:
            response=client.post(path,headers={"Authorization":"Bearer synthetic"})
            self.assertEqual(response.status_code,200)
            body=response.json();self.assertEqual(body["room_bubble_reads"],[bubble])
            self.assertTrue(inspect.call_args.kwargs["read_bubbles"])
            self.assertEqual(inspect.call_args.kwargs["expected_room_focus"],ROOM.focus)
            self.assertEqual(body["active_window"]["room_evidence"],"previously_verified_exact")
            self.assertNotIn("action_ticket",body);issue.assert_not_called();pin.assert_not_called()
            recheck.assert_called_once()

    def test_previous_room_provider_failure_uses_new_same_root_generic_read_only(self):
        client=TestClient(main.app);path="/v1/desktop/chat-send/accessibility/names?scope=auto"
        target=replace(ROOM,room_evidence="previously_verified_exact")
        with patch.object(main,"authorize_viewer_session"),patch.object(main,"desktop_transaction",return_value=nullcontext()),              patch.object(main._window_switch,"active_target",return_value=target),              patch.object(main._window_switch,"recheck_read_only_room") as guard,              patch.object(main._window_switch,"remember_snapshot") as pin,              patch.object(main._uia_diagnostics,"issue") as issue,              patch.object(main.uia_overlay,"inspect",side_effect=DesktopError("accessibility_provider_unavailable")) as inspect,              patch.object(main.active_window_read,"inspect",return_value={"name_scope":"verified_kakao_window"}) as generic:
            response=client.post(path,headers={"Authorization":"Bearer synthetic"})
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.json()["room_read_fallback"],"room_provider_unavailable")
            self.assertEqual(response.json()["active_window"],target.public())
            self.assertEqual(generic.call_args.args[0].scope,"popup_or_unverified")
            self.assertEqual(generic.call_args.args[0].native,target.native)
            self.assertNotIn("room_bubble_reads",response.json())
            self.assertNotIn("action_ticket",response.json())
            guard.assert_called_once();issue.assert_not_called();pin.assert_not_called()
            generic.reset_mock();guard.side_effect=DesktopError("accessibility_window_changed")
            response=client.post(path,headers={"Authorization":"Bearer synthetic"})
            self.assertEqual(response.status_code,409);generic.assert_not_called()
            guard.reset_mock();guard.side_effect=None
            inspect.side_effect=DesktopError("accessibility_window_changed")
            response=client.post(path,headers={"Authorization":"Bearer synthetic"})
            self.assertEqual(response.status_code,409);generic.assert_not_called();guard.assert_not_called()
