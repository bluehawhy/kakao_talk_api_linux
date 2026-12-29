"""Named Open-only search: exact native target, one dispatch and owned cleanup."""
from dataclasses import replace
import unittest
from unittest.mock import Mock, patch

from app.desktop.desktop_control import DesktopError
from app.desktop.window_switch import Native, Target
from app.handler.closed_room_target import Shell
from app.handler.internal_draft import Focus
from app.handler.internal_room_target import RoomTargetError
from app.handler.named_chat import NamedChatError
from app.uia.favorite_search import SearchBlocked, SearchReceipt
from app.handler import current_named_search


class CurrentNamedSearchTests(unittest.TestCase):
    def setUp(self):
        self.name = "Synthetic Self"
        self.auth = Mock()
        self.hybrid = Mock()
        self.main_rect = (440, 80, 400, 640)
        self.room_rect = (213, 100, 853, 600)
        self.main = Target("main", Focus(100, 100, "KakaoTalk", 20, "42"),
                           Native(1000, 200, "1001", self.main_rect, True), self.main_rect)
        self.room = Target("room", Focus(11, 11, self.name, 20, "42"),
                           Native(1011, 200, "1001", self.room_rect, True), self.room_rect)
        self.shell = Shell(100, 20, "42", "KakaoTalk", 400, 640)
        self.foreground = 100
        self.room_exists = False
        self.active = Mock()
        self.active.shell = self.shell
        self.active.identity = (1000, 200)
        self.active.geometry = self.main_rect
        self.active.ensure_tab.return_value = 1
        self.active.view.return_value = "chats"
        self.row_shape = (70, 100, 300, 55, 50007)
        self.row = [1, *self.row_shape]
        self.receipt = SearchReceipt(
            self.shell, self.active.identity, self.main.native, self.main_rect,
            self.name, f"나와의 채팅, {self.name}, literal preview", self.name,
            (80, 30, 100, 22, 50004),
            entries=((self.row_shape, "exact"), ((70,155,300,55,50007), "different")),
            candidate=self.row_shape, visibility="complete")
        self.events = []
        self.dispatched = 0
        self.enterContext(patch.dict("os.environ", {
            "KAKAO_API_SELF_CHAT_NAME": self.name, "KAKAO_WEB_AUTO_SELF_CHAT_NAME": self.name,
        }))
        self.measure = self.enterContext(patch.object(current_named_search, "_measure", side_effect=self.measure_target))
        self.enterContext(patch.object(current_named_search, "_installed_main_mapping", return_value=True))
        self.enterContext(patch.object(current_named_search, "_x11_foreground", side_effect=lambda:self.foreground))
        self.enterContext(patch.object(current_named_search, "_main_shell", return_value=self.shell))
        self.active_factory = self.enterContext(patch.object(current_named_search, "ActiveMain", return_value=self.active))
        self.begin = self.enterContext(patch.object(current_named_search, "begin_search", side_effect=self.begin_search))
        self.verify = self.enterContext(patch.object(current_named_search, "verify_search", side_effect=self.verify_search))
        self.clear = self.enterContext(patch.object(current_named_search, "clear_search", side_effect=self.clear_search))
        self.bind = self.enterContext(patch.object(current_named_search, "_bind", create=True))
        self.open_existing = self.enterContext(patch.object(current_named_search, "open_registered_room", side_effect=self.open_room))
        self.hybrid.native.activate.side_effect = self.activate_main
        self.hybrid.select_open.side_effect = self.select_room

    def measure_target(self, scope, title, control):
        if scope == "main":
            target = self.main
        elif scope == "room" and title == self.name and self.room_exists:
            target = self.room
        else:
            raise RoomTargetError("room_not_found")
        return replace(target, native=replace(target.native, foreground=target.focus.window==self.foreground))

    def begin_search(self, active, hybrid, name, **kwargs):
        self.events.append("begin")
        if kwargs.get("selection") is not None:
            kwargs["selection"].append(({"_favorite_result_visibility": self.receipt.visibility}, self.row))
        return self.receipt

    def verify_search(self, active, hybrid, receipt):
        self.events.append("verify")
        return {"_favorite_result_visibility": receipt.visibility}, self.row

    def clear_search(self, active, hybrid, receipt):
        self.events.append("clear")
        self.assertEqual(receipt, self.receipt)
        self.assertEqual(self.foreground, self.main.focus.window)

    def activate_main(self, shell, *, authorize):
        authorize()
        self.assertEqual(shell, self.shell)
        self.events.append("activate-main")
        self.foreground = self.main.focus.window

    def select_room(self, shell, data, row, name, *, authorize, selection_guard):
        self.assertEqual(shell, self.shell)
        self.assertEqual(name, self.name)
        self.assertEqual(tuple(row[1:6]), self.row_shape)
        selection_guard()
        authorize()
        self.events.append("select")
        self.dispatched += 1
        self.room_exists = True
        self.foreground = self.room.focus.window
        return self.room.focus

    def open_room(self, name, *, expected=None, authorize=lambda:None):
        authorize()
        if not self.room_exists:
            raise RoomTargetError("room_not_found")
        if expected is not None and expected!=self.room.focus:
            raise RoomTargetError("focus_changed")
        self.events.append("return-room")
        self.foreground = self.room.focus.window
        authorize()
        return self.room.focus

    def run_open(self):
        return current_named_search.open_verified_named(self.hybrid,self.name,self.auth)

    def assert_no_message(self):
        self.hybrid.paste_accessibility.assert_not_called()
        self.hybrid.verify_accessibility.assert_not_called()
        self.hybrid.send_accessibility.assert_not_called()

    def test_complete_unique_generic_select_once_clears_owned_query_and_returns_exact_room(self):
        self.receipt=replace(self.receipt,label=f"{self.name}, literal preview")
        with patch.dict("os.environ", {"KAKAO_API_SELF_CHAT_NAME":"Other", "KAKAO_WEB_AUTO_SELF_CHAT_NAME":"Other"}):
            focus,proof=self.run_open()
        self.assertEqual(focus,self.room.focus)
        self.assertEqual(proof["search_verification"],"complete")
        self.assertIs(proof["search_cleanup_verified"],True)
        self.assertNotEqual(proof.get("self_search_verified"),True)
        self.assertEqual(self.dispatched,1)
        self.clear.assert_called_once()
        self.assertLess(self.events.index("select"), self.events.index("clear"))
        self.assertEqual(self.foreground,self.room.focus.window)
        self.begin.assert_called_once()
        self.hybrid.select_open.assert_called_once()
        self.assert_no_message()

    def test_visible_only_configured_exact_self_marker_selects_once(self):
        self.receipt=replace(self.receipt,visibility="visible_only",label=f"나와의 채팅, {self.name}, literal preview")
        focus,proof=self.run_open()
        self.assertEqual(focus,self.room.focus)
        self.assertEqual(proof["search_verification"],"visible_only")
        self.assertIs(proof["self_search_verified"],True)
        self.assertIs(proof["search_cleanup_verified"],True)
        self.assertEqual(self.dispatched,1)
        self.clear.assert_called_once()
        self.assert_no_message()

    def test_visible_only_generic_unconfigured_or_missing_self_marker_never_dispatch(self):
        for label,configured in ((f"{self.name}, preview",self.name),
                                 (f"나와의 채팅, {self.name}, preview","Other"),
                                 (f"나와의 채팅, {self.name} other, preview",self.name)):
            with self.subTest(label=label,configured=configured),patch.dict("os.environ",{
                "KAKAO_API_SELF_CHAT_NAME":configured,"KAKAO_WEB_AUTO_SELF_CHAT_NAME":configured
            }):
                self.receipt=replace(self.receipt,visibility="visible_only",label=label)
                self.clear.reset_mock()
                with self.assertRaises((NamedChatError,DesktopError)):
                    self.run_open()
                self.hybrid.select_open.assert_not_called()
                self.assertEqual(self.dispatched,0)
                self.clear.assert_called_once()
        self.assert_no_message()

    def test_duplicate_or_unknown_visible_rows_never_dispatch(self):
        for state in ("exact","unknown"):
            with self.subTest(state=state):
                self.receipt=replace(self.receipt,entries=((self.row_shape,"exact"),((70,155,300,55,50007),state)))
                self.clear.reset_mock()
                with self.assertRaises((NamedChatError,DesktopError)):
                    self.run_open()
                self.hybrid.select_open.assert_not_called()
                self.assertEqual(self.dispatched,0)
                self.clear.assert_called_once()
        self.assert_no_message()

    def test_uncertain_native_dispatch_never_clears_or_retries(self):
        def uncertain(*args,**kwargs):
            kwargs["selection_guard"]()
            self.dispatched+=1
            raise SearchBlocked("favorite_search_open_dispatch_unconfirmed")
        self.hybrid.select_open.side_effect=uncertain
        with self.assertRaises((NamedChatError,DesktopError)):
            self.run_open()
        self.hybrid.select_open.assert_called_once()
        self.assertEqual(self.dispatched,1)
        self.clear.assert_not_called()
        self.begin.assert_called_once()
        self.assert_no_message()

    def test_positive_owned_query_pre_dispatch_failure_never_selects_and_clears_at_most_once(self):
        self.verify.side_effect=SearchBlocked("favorite_search_results_changed",self.receipt)
        with self.assertRaises((NamedChatError,DesktopError)):
            self.run_open()
        self.hybrid.select_open.assert_not_called()
        self.clear.assert_called_once()
        self.assertEqual(self.dispatched,0)
        self.begin.assert_called_once()
        self.assert_no_message()

    def test_changed_main_after_selection_blocks_before_cleanup(self):
        original=self.hybrid.select_open.side_effect
        def changed(*args,**kwargs):
            focus=original(*args,**kwargs)
            self.main=replace(self.main,native=replace(self.main.native,hwnd=9999))
            return focus
        self.hybrid.select_open.side_effect=changed
        with self.assertRaises((NamedChatError,DesktopError)):
            self.run_open()
        self.hybrid.select_open.assert_called_once()
        self.clear.assert_not_called()
        self.assert_no_message()

    def test_changed_room_on_main_return_never_clears(self):
        original=self.hybrid.native.activate.side_effect
        def changed(*args,**kwargs):
            original(*args,**kwargs)
            if self.dispatched:
                self.room=replace(self.room,native=replace(self.room.native,hwnd=7777))
        self.hybrid.native.activate.side_effect=changed
        with self.assertRaises((NamedChatError,DesktopError)):
            self.run_open()
        self.hybrid.select_open.assert_called_once()
        self.clear.assert_not_called()
        self.open_existing.assert_not_called()
        self.assert_no_message()

    def test_changed_room_after_cleanup_never_returns_or_retries(self):
        original=self.clear.side_effect
        def changed(*args,**kwargs):
            original(*args,**kwargs)
            self.room=replace(self.room,native=replace(self.room.native,hwnd=7777))
        self.clear.side_effect=changed
        with self.assertRaises((NamedChatError,DesktopError)):
            self.run_open()
        self.hybrid.select_open.assert_called_once()
        self.clear.assert_called_once()
        self.assert_no_message()

    def test_owned_query_changed_cleanup_fails_once_no_return_or_retry(self):
        self.clear.side_effect=SearchBlocked("favorite_search_query_unverified")
        with self.assertRaises((NamedChatError,DesktopError)):
            self.run_open()
        self.hybrid.select_open.assert_called_once()
        self.clear.assert_called_once()
        self.begin.assert_called_once()
        self.assertEqual(self.dispatched,1)
        self.assert_no_message()


if __name__ == "__main__":
    unittest.main()
