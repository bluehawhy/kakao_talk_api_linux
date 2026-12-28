import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace
from app.handler.app_rooms import AppRooms, project
from app.handler.named_chat import NamedChatError


def frame(labels=("Alpha, text, yesterday","Beta, sample, now")):
    rows=[[1,70,70,300,25,50004,0,1,0,0,512]]
    names=[]
    for i,label in enumerate(labels,2):
        rows.append([i,70,110+(i-2)*60,300,60,50007,0,0,0,0,0])
        names.append({"id":i,"status":"read","source":"uia_current_name","name":label})
    return {"bounds":[0,0,400,640],"rows":rows,"names":names,"_native_view":"chats"}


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
        with self.assertRaisesRegex(NamedChatError,"app_recent_unverified"):
            project(observed)

    @patch("app.handler.app_rooms.desktop_transaction")
    def test_recent_limit_session_favorites_and_stale(self,transaction):
        current=Mock()
        service=AppRooms(current)
        active=SimpleNamespace(shell="shell",identity=("hwnd","pid"),geometry=(0,0,400,640),
                               snapshot_names=lambda *args:frame(tuple(f"Title-{i}, preview" for i in range(6))))
        service._main=Mock(return_value=active)
        auth=Mock()
        result=service.list("Bearer one",auth)
        self.assertEqual(len(result["rooms"]),5)
        ticket=result["rooms"][0]["id"]
        service.action("Bearer one","favorite",ticket,auth)
        self.assertTrue(service.list("Bearer one",auth)["favorites"][0]["can_open"])
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            service.action("Bearer other","open",ticket,auth)
        active.snapshot_names=lambda *args:frame(("Changed, preview",))
        new=service.list("Bearer one",auth)
        self.assertFalse(new["favorites"][0]["can_open"])
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            service.action("Bearer one","open",ticket,auth)

    @patch("app.handler.app_rooms.desktop_transaction")
    @patch("app.handler.app_rooms._filtered_list_observation")
    def test_open_consumes_receipt_and_rejects_changed_preview_at_dispatch(self, classify, transaction):
        current=Mock()
        service=AppRooms(current)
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

    def test_room_guard_requires_exact_focus_and_session(self):
        current=Mock()
        service=AppRooms(current)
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
