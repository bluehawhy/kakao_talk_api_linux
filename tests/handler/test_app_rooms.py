import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace
from app.handler.app_rooms import AppRooms, Entry, project, composite_row_receipt
from app.handler.named_chat import NamedChatError
from app.desktop.desktop_control import DesktopError
from app.desktop.native_control import ControlReceipt
from app.uia.automatic_navigation import ActiveMain


def frame(labels=("Alpha, text, yesterday","Beta, sample, now"),*,height=640,row_height=60):
    rows=[[1,70,70,300,25,50004,0,1,0,0,512]]
    names=[]
    for i,label in enumerate(labels,2):
        rows.append([i,70,110+(i-2)*row_height,300,row_height,50007,0,0,0,0,0])
        names.append({"id":i,"status":"read","source":"uia_current_name","name":label})
    return {"bounds":[0,0,400,height],"rows":rows,"names":names,"_native_view":"chats"}


class Registry:
    def __init__(self):
        self.entries={}
        self.shared={}
        self.next_id=0
    def list_favorites(self,principal):
        self.entries[principal]=self.shared
        return list(self.shared.values())
    def add_favorite(self,principal,name,kind):
        self.next_id+=1
        entry={"id":f"favorite-{self.next_id}","name":name,"kind":kind}
        self.entries[principal]=self.shared
        self.shared[entry["id"]]=entry
        return entry
    def delete_favorite(self,principal,id):
        del self.shared[id]
    def update_favorite_kind(self,principal,id,kind):
        assert self.entries[principal][id]["kind"] in ("unknown",kind)
        self.entries[principal][id]["kind"]=kind


class AppRoomsTests(unittest.TestCase):
    def test_one_tap_marker_blocks_other_operations_and_old_recovery(self):
        service=AppRooms(Mock(),registry=Registry())
        focus=object()
        session=service._session("owner")
        service.begin_server_send("owner","flow1",focus)
        self.assertTrue(session.draft_pending)
        self.assertEqual(session.pending_request,"flow1")
        with self.assertRaisesRegex(NamedChatError,"app_recent_send_pending"):
            service.begin_server_send("other","flow2",focus)
        service.note_server_send_result("owner","flow1","dispatched_unconfirmed")
        self.assertEqual(session.pending_request,"flow1")
        service.note_server_send_result("owner","flow1","outgoing_bubble_verified",cleared=True)
        self.assertFalse(session.draft_pending)
        self.assertIsNone(session.pending_request)
        service.begin_server_send("owner","flow3",focus)
        service.note_server_send_result("owner","flow3","blocked")
        self.assertTrue(session.draft_pending)
        self.assertIsNone(session.pending_request)
        service.note_draft_attempt("owner")  # a later explicitly staged draft
        service.note_server_send_result("owner","flow3","blocked",cleared=True)
        self.assertTrue(session.draft_pending)

    def test_project_order_and_duplicate(self):
        entries=project(frame(("Alpha, text, yesterday","Alpha, another, now")))
        self.assertEqual([e.name for e in entries],["Alpha","Alpha"])
        self.assertNotEqual(entries[0].geometry,entries[1].geometry)
        self.assertFalse(AppRooms._wire("t",entries[0],entries,False)["can_open"])

    def test_filter_and_missing_names_block(self):
        observed=frame()
        observed["rows"][0][10]=1024
        with self.assertRaisesRegex(NamedChatError,"app_clear_chat_search"):
            project(observed)
        observed=frame()
        observed["names"].pop()
        with self.assertRaisesRegex(NamedChatError,"app_recent_name_unverified"):
            project(observed)

    def test_distinct_search_and_row_failures(self):
        def checked(observed,reason):
            with self.assertRaisesRegex(NamedChatError,reason):
                project(observed)
        observed=frame()
        observed["rows"][0][10]=0  # previous real native Name mode
        checked(observed,"app_search_value_unverified")
        observed=frame()
        observed["rows"].pop(0)
        checked(observed,"app_search_edit_missing")
        observed=frame()
        observed["rows"].append([100,70,70,300,25,50004,0,1,0,0,0])
        checked(observed,"app_search_edit_ambiguous")
        observed=frame(())
        checked(observed,"app_recent_rows_unverified")
        observed=frame()
        observed["rows"][2][2]=115
        checked(observed,"app_recent_geometry_unverified")

    def _reveal_fixture(self, *observations):
        service=AppRooms(Mock(),registry=Registry())
        active=Mock()
        active.shell="shell"
        active.identity=("hwnd","pid")
        active.geometry=(0,0,400,640)
        active.snapshot_names.side_effect=observations
        service._main=Mock(return_value=active)
        service._refresh_main=Mock(return_value=active)
        return service,active

    @staticmethod
    def _missing_search():
        data=frame()
        data["rows"].pop(0)
        return data

    @patch("app.handler.app_rooms.desktop_transaction")
    def test_foreground_only_auto_recent_never_activates_background_main(self,transaction):
        service,active=self._reveal_fixture(frame(),frame())
        auth=Mock()
        result=service.list("owner",auth,foreground_only=True)
        service._main.assert_called_once_with(auth,activate=False)
        active.ensure_tab.assert_not_called()
        self.assertEqual(result["list_state"],"read")
        service._main.reset_mock();active.reset_mock()
        service._main.side_effect=DesktopError("search_client_changed")
        result=service.list("owner",auth,foreground_only=True)
        self.assertEqual(result["list_state"],"unverified")
        self.assertEqual(result["rooms"],[])
        service._main.assert_called_once_with(auth,activate=False)
        active.ensure_tab.assert_not_called()

    @patch("app.handler.app_rooms.desktop_transaction")
    def test_reveal_missing_search_once_and_require_two_fresh_empty_snapshots(self,transaction):
        data=frame(tuple(f"Title-{i}, preview" for i in range(13)),height=800,row_height=50)
        service,active=self._reveal_fixture(self._missing_search(),data,data)
        result=service.list("owner",Mock(),refresh=True)
        self.assertEqual(result["list_state"],"read")
        self.assertEqual([row["name"] for row in result["rooms"]],[f"Title-{i}" for i in range(5)])
        active._request_search_focus.assert_called_once_with()
        self.assertEqual(active.snapshot_names.call_count,3)
        self.assertEqual([call[0] for call in active.method_calls],
                         ["snapshot_names","_request_search_focus","snapshot_names","snapshot_names"])
        service.current.hybrid.select_open.assert_not_called()

    @patch("app.handler.app_rooms.desktop_transaction")
    def test_reveal_never_retries_or_clears_unproved_new_edit(self,transaction):
        filtered=frame()
        filtered["rows"][0][10]=1024
        unknown=frame()
        unknown["rows"][0][10]=0
        for after,reason in [(self._missing_search(),"app_search_edit_missing"),
                             (filtered,"app_clear_chat_search"),
                             (unknown,"app_search_value_unverified")]:
            with self.subTest(reason=reason):
                delayed=reason=="app_search_edit_missing"
                service,active=self._reveal_fixture(self._missing_search(),*([after]*3 if delayed else [after]))
                with patch("app.handler.app_rooms.time.sleep"):
                    result=service.list("owner",Mock(),refresh=True)
                self.assertEqual(result["list_reason"],reason)
                self.assertEqual(result["rooms"],[])
                self.assertFalse(service._session("owner").ready)
                self.assertEqual(active.snapshot_names.call_count,4 if delayed else 2)
                active._request_search_focus.assert_called_once_with()
                self.assertEqual([call[0] for call in active.method_calls],
                                 ["snapshot_names","_request_search_focus"]+["snapshot_names"]*(3 if delayed else 1))

    @patch("app.handler.app_rooms.desktop_transaction")
    def test_delayed_reveal_waits_read_only_and_preserves_two_fresh_list_proofs(self,transaction):
        missing=self._missing_search()
        service,active=self._reveal_fixture(missing,missing,missing,frame(),frame())
        with patch("app.handler.app_rooms.time.sleep") as sleep:
            result=service.list("owner",Mock(),refresh=True)
        self.assertEqual(result["list_state"],"read")
        active._request_search_focus.assert_called_once_with()
        self.assertEqual(active.snapshot_names.call_count,5)
        self.assertEqual(sleep.call_count,2)

    @patch("app.handler.app_rooms.desktop_transaction")
    def test_reveal_does_not_run_on_other_initial_failures(self,transaction):
        wrong=frame()
        wrong["_native_view"]="friends"
        unknown=frame()
        unknown["rows"][0][10]=0
        ambiguous=frame()
        ambiguous["rows"].append([100,70,70,300,25,50004,0,1,0,0,0])
        filtered=frame()
        filtered["rows"][0][10]=1024
        for observed,reason in [(wrong,"app_chat_list_required"),
                                (unknown,"app_search_value_unverified"),
                                (ambiguous,"app_search_edit_ambiguous"),
                                (filtered,"app_clear_chat_search"),
                                (DesktopError("navigation_window_changed"),"navigation_window_changed")]:
            with self.subTest(reason=reason):
                service,active=self._reveal_fixture(observed)
                result=service.list("owner",Mock(),refresh=True)
                self.assertEqual(result["list_reason"],reason)
                self.assertEqual(result["rooms"],[])
                active._request_search_focus.assert_not_called()

    @patch("app.handler.app_rooms.desktop_transaction")
    def test_reveal_identity_change_or_second_snapshot_mismatch_blocks(self,transaction):
        service,active=self._reveal_fixture(self._missing_search(),frame())
        active._request_search_focus.side_effect=lambda: setattr(active,"identity",("other","pid"))
        result=service.list("owner",Mock(),refresh=True)
        self.assertEqual(result["list_reason"],"app_room_list_changed")
        self.assertEqual(result["rooms"],[])
        service,active=self._reveal_fixture(self._missing_search(),frame(),frame(("Other, preview",)))
        result=service.list("owner",Mock(),refresh=True)
        self.assertEqual(result["list_reason"],"app_room_list_changed")
        self.assertEqual(result["rooms"],[])
        active._request_search_focus.assert_called_once_with()

    @patch("app.handler.app_rooms.desktop_transaction")
    @patch("app.uia.automatic_navigation.native_control.main_search_shortcut",return_value=ControlReceipt("shortcut_sent",True))
    @patch("app.uia.automatic_navigation.time.sleep")
    def test_reveal_existing_shortcut_rechecks_exact_panel_and_focus(self,sleep,native,transaction):
        for changed,reason in [("view","search_focus_unverified"),("focus","navigation_window_changed")]:
            with self.subTest(changed=changed):
                service,active=self._reveal_fixture(self._missing_search())
                active.query_input_attempted=False
                active.search_shortcut_used=False
                active.view.return_value="friends" if changed=="view" else "chats"
                if changed=="focus":
                    active.guard.side_effect=DesktopError("navigation_window_changed")
                active._request_search_focus.side_effect=lambda: ActiveMain._request_search_focus(active)
                result=service.list("owner",Mock(),refresh=True)
                self.assertEqual(result["list_reason"],reason)
                self.assertEqual(result["rooms"],[])
                native.assert_not_called()

    @patch("app.handler.app_rooms.desktop_transaction")
    @patch("app.uia.automatic_navigation.native_control.main_search_shortcut",return_value=ControlReceipt("shortcut_sent",True))
    @patch("app.uia.automatic_navigation.time.sleep")
    def test_reveal_uses_existing_one_shot_public_shortcut_only(self,sleep,native,transaction):
        service,active=self._reveal_fixture(self._missing_search(),self._missing_search(),frame(),frame())
        active.shell=SimpleNamespace(id=10)
        active._structural_search_edit.side_effect=ActiveMain._structural_search_edit
        active.query_input_attempted=False
        active.search_shortcut_used=False
        active.view.return_value="chats"
        active._request_search_focus.side_effect=lambda: ActiveMain._request_search_focus(active)
        result=service.list("owner",Mock(),refresh=True)
        self.assertEqual(result["list_state"],"read")
        self.assertEqual(native.call_count,1)
        self.assertEqual(native.call_args.args[:2],(10,None))
        self.assertTrue(active.search_shortcut_used)
        with self.assertRaisesRegex(DesktopError,"search_focus_unverified"):
            ActiveMain._request_search_focus(active)
        self.assertEqual(native.call_count,1)
        self.assertEqual(native.call_args.args[:2],(10,None))

    @patch("app.handler.app_rooms.desktop_transaction")
    def test_read_only_get_never_reveals_search_or_invalidates_active_room(self,transaction):
        service,active=self._reveal_fixture(self._missing_search())
        session=service._session("owner")
        session.active=("existing-room","focus")
        result=service.list("owner",Mock())
        self.assertEqual(result["list_reason"],"app_search_edit_missing")
        self.assertEqual(session.active,("existing-room","focus"))
        self.assertFalse(session.ready)
        active._request_search_focus.assert_not_called()
        active.ensure_tab.assert_not_called()
        service._refresh_main.assert_not_called()

    @patch("app.handler.app_rooms.desktop_transaction")
    def test_manual_refresh_pending_and_draft_guards_keep_active_room(self,transaction):
        service,active=self._reveal_fixture(frame(),frame())
        session=service._session("owner");session.active=("room","focus")
        service.note_draft_attempt("owner")
        service.note_send_state("owner","pending","dispatch_unknown")
        with self.assertRaisesRegex(NamedChatError,"app_recent_send_pending"):
            service.list("owner",Mock(),refresh=True)
        self.assertEqual(session.active,("room","focus"))
        service.note_send_state("owner","unrelated","outgoing_bubble_verified",attempt=False)
        self.assertEqual(session.pending_request,"pending")
        service.note_send_state("owner","pending","blocked",attempt=False)
        service.current.focus.return_value="other"
        with self.assertRaisesRegex(NamedChatError,"app_recent_draft_pending"):
            service.list("owner",Mock(),refresh=True)
        service.current.focus.return_value="focus"
        service.current.hybrid._snapshot_native_composer.side_effect=DesktopError("unavailable")
        with self.assertRaisesRegex(NamedChatError,"app_recent_draft_pending"):
            service.list("owner",Mock(),refresh=True)
        service._refresh_main.assert_not_called()
        self.assertEqual(session.active,("room","focus"))
        service.current.hybrid._snapshot_native_composer.side_effect=None
        result=service.list("owner",Mock(),refresh=True)
        self.assertEqual(result["list_state"],"read")
        self.assertFalse(session.draft_pending)
        self.assertIsNone(session.active)
        self.assertEqual(service.current.hybrid._snapshot_native_composer.call_args.kwargs,
                         {"require":"empty","max_attempts":1,"allow_focus_recovery":False})
        service.current.draft.assert_not_called();service.current.send.assert_not_called()

    @patch("app.handler.app_rooms.desktop_transaction")
    def test_other_session_navigation_pending_and_live_grant_block_before_activation(self,transaction):
        service,active=self._reveal_fixture(frame(),frame())
        other=service._session("other")
        service.note_send_state("other","prior","dispatch_unknown")
        with self.assertRaisesRegex(NamedChatError,"app_recent_send_pending"):
            service.list("owner",Mock(),refresh=True)
        service.note_send_state("new-owner","prior","outgoing_bubble_verified",attempt=False)
        self.assertIsNone(other.pending_request)
        other.active=("old-room",SimpleNamespace(window=77));other.draft_pending=True
        with patch("app.handler.app_rooms._x11_foreground",return_value=77):
            with self.assertRaisesRegex(NamedChatError,"app_recent_draft_pending"):
                service.list("owner",Mock(),refresh=True)
        with patch("app.handler.app_rooms._x11_foreground",side_effect=DesktopError("unknown")):
            with self.assertRaisesRegex(NamedChatError,"app_recent_draft_pending"):
                service.list("owner",Mock(),refresh=True)
        service.current.hybrid._snapshot_native_composer.assert_not_called()
        service.current.focus.assert_not_called()
        with self.assertRaisesRegex(NamedChatError,"app_recent_manual_active"):
            service.list("owner",Mock(),refresh=True,refresh_guard=Mock(side_effect=NamedChatError("app_recent_manual_active")))
        service._refresh_main.assert_not_called()

    def test_manual_main_activation_requires_exact_native_and_mapped_identity(self):
        from dataclasses import replace
        from app.desktop.window_switch import Native,Target
        from app.handler.internal_draft import Focus
        from app.handler.closed_room_target import Shell
        service=AppRooms(Mock(),registry=Registry())
        focus=Focus(10,10,"KakaoTalk",20,"start")
        native=Native(30,40,"win-start",(0,0,400,640),False)
        chosen=Target("main",focus,native,(0,0,400,640))
        foreground=replace(chosen,native=replace(native,foreground=True))
        auth=Mock()
        state=[99]
        calls=[]
        def control(action,target,source,guard):
            guard()
            calls.append((action,target.focus.window,source))
            if action=="activate":
                state[0]=target.focus.window
            return True
        with patch("app.handler.app_rooms._measure",side_effect=lambda *_:foreground if state[0]==10 else chosen), \
             patch("app.handler.app_rooms._x11_foreground",side_effect=lambda:state[0]), \
             patch("app.handler.app_rooms._installed_main_mapping",return_value=True), \
             patch("app.handler.app_rooms._stacking",return_value=(99,10)), \
             patch("app.handler.app_rooms.shell_identity",return_value=Shell(10,20,"start","KakaoTalk",400,640)), \
             patch("app.handler.app_rooms.ActiveMain") as active, patch("app.handler.app_rooms._require_control",side_effect=control):
            active.return_value.view.return_value="chats"
            self.assertEqual(service._refresh_main(auth),active.return_value)
            self.assertEqual(calls,[("activate",10,99),("raise",10,10)])
            active.return_value._check_identity.assert_called_once_with((30,40))
            active.return_value.ensure_tab.assert_called_once_with("chats")
        with patch("app.handler.app_rooms._measure",return_value=chosen), \
             patch("app.handler.app_rooms._x11_foreground",return_value=99), \
             patch("app.handler.app_rooms._installed_main_mapping",return_value=False), \
             patch("app.handler.app_rooms._run") as run:
            with self.assertRaisesRegex(NamedChatError,"app_main_activation_unverified"):
                service._refresh_main(auth)
            run.assert_not_called()

    @patch("app.handler.app_rooms.desktop_transaction")
    def test_recent_limit_session_favorites_and_stale(self,transaction):
        current=Mock()
        service=AppRooms(current,registry=Registry())
        active=SimpleNamespace(shell="shell",identity=("hwnd","pid"),geometry=(0,0,400,640),
                               snapshot_names=lambda *args:frame(tuple(f"Title-{i}, preview" for i in range(13)),height=800,row_height=50))
        service._main=Mock(return_value=active)
        auth=Mock()
        result=service.list("Bearer one",auth)
        self.assertEqual(len(result["rooms"]),5)
        ticket=result["rooms"][0]["id"]
        saved=service.action("Bearer one","favorite",ticket,auth,principal="device-one")
        favorites=service.list("Bearer one",auth,principal="device-one")
        self.assertTrue(favorites["favorites"][0]["can_open"])
        self.assertEqual(favorites["rooms"][0]["favorite_id"],saved["favorite_id"])
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            service.action("Bearer other","open",ticket,auth)
        active.snapshot_names=lambda *args:frame(("Changed, preview",))
        new=service.list("Bearer one",auth,principal="device-one")
        self.assertFalse(new["favorites"][0]["can_open"])
        self.assertEqual(new["favorites"][0]["label"],"Title-0")
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            service.action("Bearer one","open",ticket,auth)

    @patch("app.handler.app_rooms.desktop_transaction")
    @patch("app.handler.app_rooms._filtered_list_observation")
    def test_open_consumes_receipt_and_rejects_changed_preview_at_dispatch(self, classify, transaction):
        current=Mock()
        service=AppRooms(current,registry=Registry())
        data=frame()
        entries=project(data)
        classify.return_value=tuple((e.geometry,"exact" if i==0 else "different")
                                    for i,e in enumerate(entries))
        active=Mock()
        active.shell="shell"
        active.identity=("hwnd","pid")
        active.geometry=(0,0,400,640)
        active.snapshot_names.return_value=data
        active.existing_result.return_value=data.copy()
        service._main=Mock(return_value=active)
        auth=Mock()
        result=service.list("Bearer one",auth)
        ticket=result["rooms"][0]["id"]
        def attempt(*args,selection_guard,**kwargs):
            active.snapshot_names.return_value=frame(("Alpha, new text","Beta, sample, now"))
            selection_guard()
            self.fail("a changed row must not dispatch")
        current.hybrid.select_open.side_effect=attempt
        with self.assertRaisesRegex(NamedChatError,"app_room_list_changed"):
            service.action("Bearer one","open",ticket,auth)
        current._finish_open.assert_not_called()
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            service.action("Bearer one","open",ticket,auth)

    @patch("app.handler.app_rooms.desktop_transaction")
    @patch("app.handler.app_rooms._filtered_list_observation")
    def test_durable_favorite_requires_explicit_exact_rebind_after_restart(self,classify,transaction):
        registry=Registry()
        current=Mock()
        auth=Mock()
        active=SimpleNamespace(shell="shell",identity=("hwnd","pid"),geometry=(0,0,400,640),
                              snapshot_names=lambda *args:frame())
        first=AppRooms(current,registry=registry)
        first._main=Mock(return_value=active)
        initial=first.list("first session",auth,principal="device-one")
        ticket=initial["rooms"][0]["id"]
        durable=first.action("first session","favorite",ticket,auth,principal="device-one")["favorite_id"]
        self.assertEqual(registry.entries["device-one"][durable],{"id":durable,"name":"Alpha","kind":"unknown"})
        restart=AppRooms(current,registry=registry)
        restart._main=Mock(return_value=active)
        new=restart.list("new session",auth,principal="device-one")
        self.assertEqual(new["favorite_scope"],"shared")
        self.assertFalse(new["favorites"][0]["can_open"])
        self.assertFalse(new["rooms"][0]["favorite"])
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            restart.action("new session","open",durable,auth,principal="device-one")
        duplicate=frame(("Alpha, one","Alpha, two"))
        active.snapshot_names=lambda *args:duplicate
        dup=restart.list("new session",auth,principal="device-one")
        with self.assertRaisesRegex(NamedChatError,"app_favorite_rebind_unverified"):
            restart.action("new session","rebind",dup["rooms"][0]["id"],auth,
                           principal="device-one",favorite_id=durable)
        active.snapshot_names=lambda *args:frame()
        next_list=restart.list("new session",auth,principal="device-one")
        entries=project(frame())
        classify.return_value=tuple((e.geometry,"exact" if e.name=="Alpha" else "different") for e in entries)
        restart.action("new session","rebind",next_list["rooms"][0]["id"],auth,
                       principal="device-one",favorite_id=durable)
        confirmed=restart.list("new session",auth,principal="device-one")
        self.assertTrue(confirmed["favorites"][0]["can_open"])
        self.assertEqual(confirmed["rooms"][0]["favorite_id"],durable)
        other=restart.list("other session",auth,principal="device-two")
        self.assertEqual(other["favorites"][0]["id"],durable)
        self.assertFalse(other["favorites"][0]["can_open"])
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            restart.action("other session","open",durable,auth,principal="device-two")
        restart.action("other session","unfavorite",durable,auth,principal="device-two")
        self.assertEqual(restart.list("new session",auth,principal="device-one")["favorites"],[])

    @patch("app.handler.app_rooms.desktop_transaction")
    @patch("app.handler.app_rooms._filtered_list_observation")
    def test_successful_open_allows_next_exact_row_and_stale_list_blocks(self,classify,transaction):
        current=Mock()
        service=AppRooms(current,registry=Registry())
        data=frame()
        entries=project(data)
        classify.side_effect=lambda named,name:tuple((e.geometry,"exact" if e.name==name else "different")
                                                    for e in entries)
        active=Mock()
        active.shell="shell"
        active.identity=("hwnd","pid")
        active.geometry=(0,0,400,640)
        active.snapshot_names.return_value=data
        active.existing_result.side_effect=lambda *args,**kwargs:data.copy()
        service._main=Mock(return_value=active)
        auth=Mock()
        current.hybrid.select_open.side_effect=lambda shell,frame,row,name,**kwargs:SimpleNamespace(title=name)
        current._finish_open.return_value={"state":"opened","room_kind":"group","room_kind_source":"uia_member_count"}
        initial=service.list("owner",auth,principal="device")
        a,b=[r["id"] for r in initial["rooms"]]
        saved=service.action("owner","favorite",a,auth,principal="device")["favorite_id"]
        first=service.action("owner","open",saved,auth,principal="device")
        self.assertTrue(service._session("owner").ready)
        self.assertEqual(service.registry.entries["device"][saved]["kind"],"group")
        second=service.action("owner","open",b,auth,principal="device")
        self.assertNotEqual(first["room_id"],second["room_id"])
        self.assertEqual(second["name"],"Beta")
        # Favorite added after successful open can persist the proved kind.
        other=service.action("owner","favorite",b,auth,principal="device")["favorite_id"]
        self.assertEqual(service.registry.entries["device"][other]["kind"],"group")
        active.snapshot_names.return_value=frame(("Alpha, changed","Beta, sample, now"))
        with self.assertRaisesRegex(NamedChatError,"app_room_list_changed"):
            service.action("owner","open",a,auth,principal="device")
        self.assertEqual(current.hybrid.select_open.call_count,2)

    def test_composite_relocation_never_uses_title_or_member_count_only(self):
        geometry=(70,110,300,60,50007)
        for label,valid in (("Alpha",False),("Alpha, ",False),("Alpha, 12명",False),
                            ("오픈채팅, Alpha, 12명",False),("오픈채팅, Alpha, 12명, preview",True),
                            ("나와의 채팅, Alpha, preview",True),("Alpha, synthetic preview, now",True)):
            with self.subTest(label=label):
                self.assertEqual(composite_row_receipt(Entry(geometry,"Alpha",label)),valid)

    @patch("app.handler.app_rooms.desktop_transaction")
    def test_ambiguous_counted_row_preserves_other_recent_but_cannot_open_or_star(self,transaction):
        labels=("Synthetic, comma, ambiguous, 8명, preview","Other, preview, now")
        current=Mock()
        service=AppRooms(current,registry=Registry())
        active=Mock(shell="synthetic shell",identity=("hwnd","pid"),geometry=(0,0,400,640))
        active.snapshot_names.return_value=frame(labels)
        active.existing_result.side_effect=lambda name,observed,**kw:observed[0].copy()
        service._main=Mock(return_value=active)
        auth=Mock()
        listed=service.list("owner",auth,principal="device-one")
        self.assertEqual(len(listed["rooms"]),2)
        ambiguous,other=listed["rooms"]
        self.assertFalse(ambiguous["can_open"])
        self.assertTrue(other["can_open"])
        for action in ("open","favorite"):
            with self.assertRaises(NamedChatError):
                service.action("owner",action,ambiguous["id"],auth,principal="device-one")
        current.hybrid.select_open.assert_not_called()
        current.hybrid.select_open.return_value=Mock(title="Other")
        current._finish_open.return_value={"state":"opened","room_kind":"group","room_kind_source":"uia_type"}
        self.assertEqual(service.action("owner","open",other["id"],auth,principal="device-one")["name"],"Other")
        current.hybrid.select_open.assert_called_once()

    @patch("app.handler.app_rooms.desktop_transaction")
    def test_registered_recent_projection_and_open_preserve_counted_group_name(self,transaction):
        title="Synthetic A, Synthetic B, Synthetic C"
        label=title+", 4명, synthetic preview, now"
        current=Mock()
        registry=Registry()
        service=AppRooms(current,registry=registry)
        recent=frame((label,"Other room, preview, now","Third room, preview, now"))
        active=Mock(shell="synthetic shell",identity=("hwnd","pid"),geometry=(0,0,400,640))
        active.snapshot_names.return_value=recent
        active.existing_result.side_effect=lambda name,observed,**kw:observed[0].copy()
        service._main=Mock(return_value=active)
        auth=Mock()
        listed=service.list("owner",auth,principal="device-one")
        self.assertEqual((listed["rooms"][0]["name"],listed["rooms"][0]["label"]),(title,label))
        self.assertTrue(composite_row_receipt(project(recent)[0]))
        self.assertFalse(composite_row_receipt(Entry(project(recent)[0].geometry,title,title+", 4명, ")))
        focus=Mock(title=title)
        def select(shell,data,row,name,*,authorize,selection_guard):
            self.assertEqual(name,title)
            selection_guard()
            return focus
        current.hybrid.select_open.side_effect=select
        current._finish_open.return_value={"state":"opened","room_kind":"group","room_kind_source":"uia_member_count"}
        result=service.action("owner","open",listed["rooms"][0]["id"],auth,principal="device-one")
        self.assertEqual((result["state"],result["name"],result["room_kind"]),("opened",title,"group"))
        current.hybrid.select_open.assert_called_once()
        current.send.assert_not_called();current.draft.assert_not_called()

    def _target_open_fixture(self,labels=("Alpha, same preview, yesterday","Beta, old preview, now","Gamma, old preview, now"),*,height=640):
        current=Mock()
        registry=Registry()
        service=AppRooms(current,registry=registry)
        data=frame(labels,height=height)
        active=Mock(shell="synthetic shell",identity=("synthetic hwnd","synthetic pid"),geometry=(0,0,400,height))
        active.snapshot_names.return_value=data
        active.existing_result.side_effect=lambda name,observed,**kw:observed[0].copy()
        service._main=Mock(return_value=active)
        auth=Mock()
        initial=service.list("first session",auth,principal="device-one")
        row=initial["rooms"][0]["id"]
        favorite=service.action("first session","favorite",row,auth,principal="device-one")["favorite_id"]
        current._finish_open.return_value={"state":"opened","room_kind":"group","room_kind_source":"uia_member_count"}
        return service,current,active,auth,row,favorite

    @patch("app.handler.app_rooms.desktop_transaction")
    def test_favorite_and_recent_open_relocate_exact_target_before_pointer_only(self,transaction):
        for favorite_open in (True,False):
            with self.subTest(favorite_open=favorite_open):
                service,current,active,auth,row,favorite=self._target_open_fixture()
                # Other room moves ahead and updates. Candidate count and
                # order change from old displayed list; chosen Name is exact.
                first=frame(("Beta, changed","Alpha, same preview, yesterday"))
                second=frame(("Gamma, changed again","Alpha, same preview, yesterday","Beta, other preview"))
                last=frame(("Other, another preview","Alpha, same preview, yesterday"))
                active.snapshot_names.side_effect=[first,second,last]
                dispatch=[]
                def attempt(shell,data,selected,name,*,authorize,selection_guard):
                    self.assertEqual(name,"Alpha")
                    self.assertEqual(tuple(selected[1:6]),(70,170,300,60,50007))
                    selection_guard()
                    dispatch.append(name)
                    return SimpleNamespace(title=name)
                current.hybrid.select_open.side_effect=attempt
                reply=service.action("first session","open",favorite if favorite_open else row,auth,principal="device-one")
                self.assertEqual(reply["state"],"opened")
                self.assertEqual(reply["name"],"Alpha")
                self.assertEqual(dispatch,["Alpha"])
                self.assertEqual(active.existing_result.call_args.kwargs["recent_target"],
                                 ((70,170,300,60,50007),"Alpha, same preview, yesterday"))
                self.assertIsNotNone(service._session("first session").active)
                current.draft.assert_not_called();current.send.assert_not_called()

    @patch("app.handler.app_rooms.desktop_transaction")
    def test_changed_target_label_missing_duplicate_root_or_shape_no_dispatch(self,transaction):
        for condition in ("preview","missing","duplicate","root","shape","title_only","unread_other"):
            with self.subTest(condition=condition):
                labels=("Alpha","Beta, old preview") if condition=="title_only" else (
                    "Alpha, same preview, yesterday","Beta, old preview","Gamma, old preview")
                service,current,active,auth,row,favorite=self._target_open_fixture(labels)
                service._session("first session").active=("old room token","old focus")
                fresh=frame(labels)
                code="app_room_list_changed"
                if condition=="preview":fresh=frame(("Alpha, NEW preview, yesterday","Beta, changed"))
                if condition=="missing":fresh=frame(("Beta, changed","Gamma, changed"))
                if condition=="duplicate":fresh=frame(("Alpha, same preview, yesterday","Alpha, different"));code="room_ambiguous"
                if condition=="root":active.identity=("replacement","pid")
                if condition=="shape":fresh["rows"][1][3]-=1
                if condition=="title_only":fresh=frame(("Alpha","Beta, changed"))
                if condition=="unread_other":fresh["names"].pop();code="app_recent_name_unverified"
                active.snapshot_names.return_value=fresh
                with self.assertRaisesRegex(NamedChatError,code):
                    service.action("first session","open",favorite,auth,principal="device-one")
                current.hybrid.select_open.assert_not_called();current._finish_open.assert_not_called()
                self.assertIsNone(service._session("first session").active)
                current.draft.assert_not_called();current.send.assert_not_called()

    @patch("app.handler.app_rooms.desktop_transaction")
    def test_selected_row_cannot_move_or_change_during_pre_dispatch_recheck(self,transaction):
        for moved in (True,False):
            for stage in ("name_capture","final_guard"):
                with self.subTest(moved=moved,stage=stage):
                    service,current,active,auth,row,favorite=self._target_open_fixture()
                    first=frame(("Beta, changed","Alpha, same preview, yesterday"))
                    changed=frame(("Alpha, same preview, yesterday","Beta, changed")) if moved else frame(("Beta, changed","Alpha, changed preview"))
                    active.snapshot_names.side_effect=[first,changed] if stage=="name_capture" else [first,first,changed]
                    dispatched=[]
                    def attempt(*args,selection_guard,**kw):
                        selection_guard()
                        dispatched.append(True)
                    current.hybrid.select_open.side_effect=attempt
                    with self.assertRaisesRegex(NamedChatError,"app_room_list_changed"):
                        service.action("first session","open",favorite,auth,principal="device-one")
                    self.assertEqual(dispatched,[])
                    current._finish_open.assert_not_called()
                    current.draft.assert_not_called();current.send.assert_not_called()

    @patch("app.handler.app_rooms.desktop_transaction")
    def test_refresh_preserves_bound_favorite_visible_outside_five_without_cross_device_binding(self,transaction):
        service,current,active,auth,row,favorite=self._target_open_fixture(height=900)
        moved=frame(tuple(f"Other-{i}, preview, now" for i in range(5))+("Alpha, same preview, yesterday",),height=900)
        active.snapshot_names.return_value=moved
        latest=service.list("first session",auth,principal="device-one")
        self.assertEqual(len(latest["rooms"]),5)
        self.assertTrue(latest["favorites"][0]["can_open"])
        self.assertNotIn("Alpha",[r["name"] for r in latest["rooms"]])
        other=service.list("other session",auth,principal="device-two")
        self.assertFalse(other["favorites"][0]["can_open"])
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            service.action("other session","open",favorite,auth,principal="device-two")
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            service.action("other session","open",row,auth,principal="device-two")
        current.hybrid.select_open.assert_not_called()
        def attempt(shell,data,selected,name,*,authorize,selection_guard):
            selection_guard()
            self.assertEqual(selected[2],410)
            return SimpleNamespace(title=name)
        current.hybrid.select_open.side_effect=attempt
        self.assertEqual(service.action("first session","open",favorite,auth,principal="device-one")["name"],"Alpha")
        active.snapshot_names.return_value=frame(tuple(f"Other-{i}, preview, now" for i in range(5)),height=900)
        self.assertFalse(service.list("first session",auth,principal="device-one")["favorites"][0]["can_open"])
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            service.action("first session","open",favorite,auth,principal="device-one")
        current.hybrid.select_open.assert_called_once()
        current.draft.assert_not_called();current.send.assert_not_called()

    @patch("app.handler.app_rooms.desktop_transaction")
    def test_removed_shared_favorite_does_not_preserve_ticket_outside_five(self,transaction):
        service,current,active,auth,row,favorite=self._target_open_fixture(height=900)
        service.registry.list_favorites("device-two")
        service.registry.delete_favorite("device-two",favorite)
        active.snapshot_names.return_value=frame(tuple(f"Other-{i}, preview, now" for i in range(5))+("Alpha, same preview, yesterday",),height=900)
        result=service.list("first session",auth,principal="device-one")
        self.assertEqual(result["favorites"],[])
        self.assertNotIn(row,service._session("first session").tickets)
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            service.action("first session","open",row,auth,principal="device-one")
        current.hybrid.select_open.assert_not_called()

    @patch("app.handler.app_rooms.desktop_transaction")
    def test_refreshed_relocated_target_still_requires_exact_verified_favorite_kind(self,transaction):
        service,current,active,auth,row,favorite=self._target_open_fixture()
        service.registry.update_favorite_kind("device-one",favorite,"group")
        active.snapshot_names.return_value=frame(("Beta, changed","Alpha, same preview, yesterday"))
        def attempt(*args,selection_guard,**kw):
            selection_guard()
            return SimpleNamespace(title="Alpha")
        current.hybrid.select_open.side_effect=attempt
        current._finish_open.return_value={"state":"opened","room_kind":"one_to_one","room_kind_source":"uia_type"}
        with self.assertRaisesRegex(NamedChatError,"app_favorite_rebind_unverified"):
            service.action("first session","open",favorite,auth,principal="device-one")
        self.assertIsNone(service._session("first session").active)
        current.draft.assert_not_called();current.send.assert_not_called()

    @patch("app.handler.app_rooms.desktop_transaction")
    def test_current_verified_count_max_five_and_all_other_rows_must_be_read(self,transaction):
        for count in (3,10,13,16,17):
            with self.subTest(count=count):
                data=frame(tuple(f"Room-{i}, synthetic preview, now" for i in range(count)),height=1000,row_height=50)
                service,active=self._reveal_fixture(data,data)
                result=service.list("owner",Mock(),foreground_only=True)
                active.ensure_tab.assert_not_called()
                service._main.assert_called_once()
                self.assertEqual(service._main.call_args.kwargs["activate"],False)
                self.assertEqual(len(result["rooms"]),min(5,count) if count<=16 else 0)
                self.assertEqual(result["list_state"],"read" if count<=16 else "unverified")
        clipped=frame(tuple(f"Room-{i}, synthetic preview" for i in range(13)),height=640,row_height=50)
        service,active=self._reveal_fixture(clipped,clipped)
        self.assertEqual(service.list("owner",Mock())["list_reason"],"app_recent_geometry_unverified")
        bad=frame(tuple(f"Room-{i}, synthetic preview" for i in range(13)),height=1000,row_height=50)
        bad["names"].pop() # even a row after five cannot be silently skipped
        service,active=self._reveal_fixture(bad,bad)
        result=service.list("owner",Mock())
        self.assertEqual(result["rooms"],[])
        self.assertEqual(result["list_reason"],"app_recent_name_unverified")

    @patch("app.handler.app_rooms.desktop_transaction")
    def test_explicit_rebind_of_fresh_reviewed_row_survives_unrelated_changes(self,transaction):
        service,current,active,auth,row,favorite=self._target_open_fixture()
        other=service.list("new session",auth,principal="device-two")
        stale=other["favorites"][0]
        self.assertFalse(stale["can_open"])
        first=frame(("Beta, changed","Alpha, same preview, yesterday"))
        second=frame(("Gamma, changed again","Alpha, same preview, yesterday"))
        active.snapshot_names.side_effect=[first,second]
        receipt=service.action("new session","rebind",other["rooms"][0]["id"],auth,principal="device-two",favorite_id=favorite)
        self.assertEqual(receipt["state"],"rebind")
        self.assertIsNone(service._session("new session").active)
        current.hybrid.select_open.assert_not_called()
        current.draft.assert_not_called();current.send.assert_not_called()

    @patch("app.handler.app_rooms.desktop_transaction")
    def test_unrelated_preview_refresh_keeps_only_same_unique_exact_row(self,transaction):
        current=Mock()
        service=AppRooms(current,registry=Registry())
        active=SimpleNamespace(shell="shell",identity=("hwnd","pid"),geometry=(0,0,400,640),
                               snapshot_names=lambda *args:frame())
        service._main=Mock(return_value=active)
        auth=Mock()
        initial=service.list("owner",auth,principal="device")
        a,b=[r["id"] for r in initial["rooms"]]
        fid=service.action("owner","favorite",a,auth,principal="device")["favorite_id"]
        active.snapshot_names=lambda *args:frame(("Alpha, text, yesterday","Beta, changed"))
        changed=service.list("owner",auth,principal="device")
        self.assertEqual(changed["rooms"][0]["id"],a)
        self.assertNotEqual(changed["rooms"][1]["id"],b)
        self.assertEqual(changed["rooms"][0]["favorite_id"],fid)
        self.assertTrue(changed["favorites"][0]["can_open"])
        active.snapshot_names=lambda *args:frame(("Alpha, text, yesterday","Alpha, another"))
        ambiguous=service.list("owner",auth,principal="device")
        self.assertFalse(ambiguous["favorites"][0]["can_open"])
        self.assertNotEqual(ambiguous["rooms"][0]["id"],a)

    @patch("app.handler.app_rooms.desktop_transaction")
    @patch("app.handler.app_rooms._filtered_list_observation")
    def test_rebind_known_type_requires_actual_selected_room_type(self,classify,transaction):
        current=Mock()
        registry=Registry()
        fid=registry.add_favorite("device","Alpha","group")["id"]
        service=AppRooms(current,registry=registry)
        data=frame()
        entries=project(data)
        classify.return_value=tuple((e.geometry,"exact" if e.name=="Alpha" else "different") for e in entries)
        active=Mock()
        active.shell="shell"
        active.identity=("hwnd","pid")
        active.geometry=(0,0,400,640)
        active.snapshot_names.return_value=data
        active.existing_result.side_effect=lambda *args,**kwargs:data.copy()
        service._main=Mock(return_value=active)
        auth=Mock()
        current.hybrid.select_open.return_value=SimpleNamespace(title="Alpha")
        current._finish_open.return_value={"state":"opened","room_kind":"one_to_one","room_kind_source":"uia_type"}
        row=service.list("owner",auth,principal="device")["rooms"][0]["id"]
        with self.assertRaisesRegex(NamedChatError,"app_favorite_rebind_unverified"):
            service.action("owner","rebind",row,auth,principal="device",favorite_id=fid)
        self.assertFalse(service._session("owner").ready)
        self.assertIsNone(service._session("owner").active)
        self.assertNotIn(fid,service._session("owner").favorites)
        row=service.list("owner",auth,principal="device")["rooms"][0]["id"]
        current._finish_open.return_value={"state":"opened","room_kind":"group","room_kind_source":"uia_member_count"}
        reply=service.action("owner","rebind",row,auth,principal="device",favorite_id=fid)
        self.assertEqual(reply,{"state":"rebind","favorite_id":fid})
        self.assertIsNone(service._session("owner").active)
        self.assertTrue(service.list("owner",auth,principal="device")["favorites"][0]["can_open"])

    def test_room_guard_requires_exact_focus_and_session(self):
        current=Mock()
        service=AppRooms(current,registry=Registry())
        session=service._session("Bearer one")
        session.active=("a"*24,"expected")
        auth=Mock()
        current.focus.return_value="expected"
        self.assertEqual(service.guard_room("Bearer one","a"*24,auth),"expected")
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            service.guard_room("Bearer two","a"*24,auth)
        current.focus.return_value="wrong"
        with self.assertRaisesRegex(NamedChatError,"app_room_changed"):
            service.guard_room("Bearer one","a"*24,auth)
        self.assertIsNone(session.active)


    @patch("app.handler.app_rooms.desktop_transaction")
    def test_unverified_native_list_preserves_stale_durable_favorites(self,transaction):
        registry=Registry()
        fid=registry.add_favorite("device","Alpha","unknown")["id"]
        service=AppRooms(Mock(),registry=registry)
        service._main=Mock(side_effect=NamedChatError("app_recent_unverified"))
        auth=Mock()
        result=service.list("owner",auth,principal="device")
        self.assertEqual(result["list_state"],"unverified")
        self.assertEqual(result["list_reason"],"app_recent_unverified")
        self.assertEqual(result["rooms"],[])
        self.assertEqual(result["favorites"][0]["id"],fid)
        self.assertFalse(result["favorites"][0]["can_open"])
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            service.action("owner","open",fid,auth,principal="device")
        self.assertEqual(service.action("owner","unfavorite",fid,auth,principal="device")["state"],"unfavorite")


    @patch("app.handler.app_rooms.desktop_transaction")
    @patch("app.handler.app_rooms._filtered_list_observation")
    def test_shared_favorite_kind_verified_and_other_session_cannot_use_ticket(self,classify,transaction):
        current=Mock()
        registry=Registry()
        service=AppRooms(current,registry=registry)
        data=frame()
        entries=project(data)
        classify.return_value=tuple((e.geometry,"exact" if i==0 else "different")
                                    for i,e in enumerate(entries))
        active=Mock(shell="shell",identity=("hwnd","pid"),geometry=(0,0,400,640))
        active.snapshot_names.return_value=data
        active.existing_result.side_effect=lambda *args,**kwargs:data.copy()
        service._main=Mock(return_value=active)
        auth=Mock()
        current.hybrid.select_open.side_effect=lambda shell,frame,row,name,**kwargs:SimpleNamespace(title=name)
        current._finish_open.return_value={"state":"opened","room_kind":"group","room_kind_source":"uia_member_count"}
        before=service.list("owner",auth,principal="device")
        ticket=before["rooms"][0]["id"]
        legacy=service.action("owner","favorite",ticket,auth,principal="device")["favorite_id"]
        self.assertEqual(registry.entries["device"][legacy]["kind"],"unknown")
        other=service.list("other-owner",auth,principal="other-device")
        self.assertEqual(other["favorites"][0]["id"],legacy)
        self.assertFalse(other["favorites"][0]["can_open"])
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            service.action("other-owner","open",legacy,auth,principal="other-device")
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            service.action("other-owner","open",ticket,auth,principal="other-device")
        current.hybrid.select_open.assert_not_called()
        result=service.action("owner","open",legacy,auth,principal="device")
        self.assertEqual(result["room_kind"],"group")
        self.assertEqual(registry.entries["device"][legacy]["kind"],"group")
        current.hybrid.select_open.assert_called_once()
        # A contradictory/missing kind never creates an action-capable room
        # token, including a favorite-bound recent row.
        current._finish_open.return_value={"state":"opened","room_kind":"unknown"}
        with self.assertRaisesRegex(NamedChatError,"app_favorite_rebind_unverified"):
            service.action("owner","open",ticket,auth,principal="device")
        self.assertIsNone(service._session("owner").active)
