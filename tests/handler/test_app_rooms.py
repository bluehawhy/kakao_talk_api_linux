import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace
from app.handler.app_rooms import AppRooms, project
from app.handler.named_chat import NamedChatError
from app.desktop.desktop_control import DesktopError
from app.uia.automatic_navigation import ActiveMain


def frame(labels=("Alpha, text, yesterday","Beta, sample, now")):
    rows=[[1,70,70,300,25,50004,0,1,0,0,512]]
    names=[]
    for i,label in enumerate(labels,2):
        rows.append([i,70,110+(i-2)*60,300,60,50007,0,0,0,0,0])
        names.append({"id":i,"status":"read","source":"uia_current_name","name":label})
    return {"bounds":[0,0,400,640],"rows":rows,"names":names,"_native_view":"chats"}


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
        active.ensure_tab.assert_called_once_with("chats")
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
        data=frame(tuple(f"Title-{i}, preview" for i in range(6)))
        service,active=self._reveal_fixture(self._missing_search(),data,data)
        result=service.list("owner",Mock())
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
                service,active=self._reveal_fixture(self._missing_search(),after)
                result=service.list("owner",Mock())
                self.assertEqual(result["list_reason"],reason)
                self.assertEqual(result["rooms"],[])
                self.assertFalse(service._session("owner").ready)
                self.assertEqual(active.snapshot_names.call_count,2)
                active._request_search_focus.assert_called_once_with()
                self.assertEqual([call[0] for call in active.method_calls],
                                 ["snapshot_names","_request_search_focus","snapshot_names"])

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
                result=service.list("owner",Mock())
                self.assertEqual(result["list_reason"],reason)
                self.assertEqual(result["rooms"],[])
                active._request_search_focus.assert_not_called()

    @patch("app.handler.app_rooms.desktop_transaction")
    def test_reveal_identity_change_or_second_snapshot_mismatch_blocks(self,transaction):
        service,active=self._reveal_fixture(self._missing_search(),frame())
        active._request_search_focus.side_effect=lambda: setattr(active,"identity",("other","pid"))
        result=service.list("owner",Mock())
        self.assertEqual(result["list_reason"],"app_room_list_changed")
        self.assertEqual(result["rooms"],[])
        service,active=self._reveal_fixture(self._missing_search(),frame(),frame(("Other, preview",)))
        result=service.list("owner",Mock())
        self.assertEqual(result["list_reason"],"app_room_list_changed")
        self.assertEqual(result["rooms"],[])
        active._request_search_focus.assert_called_once_with()

    @patch("app.handler.app_rooms.desktop_transaction")
    @patch("app.uia.automatic_navigation.NativeSearch")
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
                result=service.list("owner",Mock())
                self.assertEqual(result["list_reason"],reason)
                self.assertEqual(result["rooms"],[])
                native.assert_not_called()

    @patch("app.handler.app_rooms.desktop_transaction")
    @patch("app.uia.automatic_navigation.NativeSearch")
    @patch("app.uia.automatic_navigation.time.sleep")
    def test_reveal_uses_existing_one_shot_public_shortcut_only(self,sleep,native,transaction):
        service,active=self._reveal_fixture(self._missing_search(),frame(),frame())
        active.query_input_attempted=False
        active.search_shortcut_used=False
        active.view.return_value="chats"
        active._request_search_focus.side_effect=lambda: ActiveMain._request_search_focus(active)
        result=service.list("owner",Mock())
        self.assertEqual(result["list_state"],"read")
        native.return_value.shortcut.assert_called_once_with("shell")
        self.assertTrue(active.search_shortcut_used)
        with self.assertRaisesRegex(DesktopError,"search_focus_unverified"):
            ActiveMain._request_search_focus(active)
        native.return_value.shortcut.assert_called_once_with("shell")

    @patch("app.handler.app_rooms.desktop_transaction")
    def test_recent_limit_session_favorites_and_stale(self,transaction):
        current=Mock()
        service=AppRooms(current,registry=Registry())
        active=SimpleNamespace(shell="shell",identity=("hwnd","pid"),geometry=(0,0,400,640),
                               snapshot_names=lambda *args:frame(tuple(f"Title-{i}, preview" for i in range(6))))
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
