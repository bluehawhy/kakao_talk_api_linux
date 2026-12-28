"""Synthetic regressions for the native name-to-focus staging."""
from contextlib import nullcontext
import unittest
from unittest.mock import patch

from app.handler import internal_room_target as room
from app.desktop.desktop_control import DesktopError
from app.desktop.window_switch import Native,Target
from app.handler.internal_draft import DraftRejected, Focus


class ExactRoomTests(unittest.TestCase):
    name = "직장 [테스트]+"
    focus = Focus(43, 43, name, 209, "73109")

    def setUp(self):
        self.windows = {21: "직장 테스트", 43: self.name, 65: "카카오톡"}
        self.current = Focus(21, 21, self.windows[21], 209, "73109")
        self.activate = []
        self.x_requests = []
        self.snapshots = []

        def run(*args, timeout):
            self.x_requests.append(args)
            if args == ("xprop", "-root", "_NET_CLIENT_LIST"):
                ids = self.snapshots.pop(0) if self.snapshots else self.windows.keys()
                return ("_NET_CLIENT_LIST(WINDOW): window id # " + ", ".join(map(hex, ids)) + "\n").encode()
            if args[:2] == ("xdotool", "getwindowname"):
                return (self.windows[int(args[2])] + "\n").encode()
            if args[:2] == ("xdotool", "getwindowpid"):
                return b"209\n"
            raise AssertionError(args)

        self.enterContext(patch.dict(room.os.environ, DISPLAY=":99"))
        self.enterContext(patch.object(room, "desktop_transaction", side_effect=lambda **_: nullcontext()))
        self.enterContext(patch.object(room, "_run", side_effect=run))
        self.enterContext(patch.object(room, "_proc_identity", return_value="73109"))
        self.enterContext(patch.object(room, "current_focus", side_effect=lambda: self.current))
        native=Native(111,222,"333",(5,6,400,640),False)
        target=Target("room",self.focus,native,native.rect)
        self.enterContext(patch("app.desktop.window_switch._measure",return_value=target))
        self.enterContext(patch("app.desktop.window_switch._x11_foreground",side_effect=lambda:self.current.window))
        def activate(action,target,source,guard):
            guard()
            self.assertEqual(action,"activate")
            self.activate.append(target.focus.window)
            self.current=self.focus
            return True
        self.enterContext(patch("app.desktop.window_switch._require_control",side_effect=activate))

    def blocked(self, code, call, *args, **kwargs):
        with self.assertRaises(room.RoomTargetError) as ctx:
            call(*args, **kwargs)
        self.assertEqual(ctx.exception.code, code)
        self.assertEqual(str(ctx.exception), code)

    def test_exact_punctuation_and_korean_active_after_single_activation(self):
        self.assertEqual(room.open_registered_room(self.name, expected=self.focus), self.focus)
        self.assertEqual(self.activate, [43])
        self.assertNotIn(self.name, repr(self.x_requests))
        allowed = {"-root", "getwindowname", "getwindowpid"}
        self.assertTrue(all(request[1] in allowed for request in self.x_requests))
        room.assert_unique_room(self.name, self.focus)
        self.assertEqual(self.activate, [43])

    def test_foreground_needs_no_activation(self):
        self.current = self.focus
        self.assertEqual(room.open_registered_room(self.name), self.focus)
        self.assertEqual(self.activate, [])

    def test_partial_case_unicode_and_whitespace_are_never_equivalent(self):
        self.windows.update({51: "Neo", 57: "Cafe\u0301", 60: " 다른 채팅 "})
        for requested in ("직장", "neo", "Café", "다른 채팅"):
            with self.subTest(requested=requested):
                self.blocked("room_not_found", room.open_registered_room, requested)
        self.assertEqual(self.activate, [])

    def test_second_managed_exact_title_is_ambiguous_even_if_minimized(self):
        self.windows[81] = self.name
        self.blocked("room_ambiguous", room.open_registered_room, self.name)
        self.assertEqual(self.activate, [])

    def test_closed_room_and_inventory_race_are_not_opened(self):
        del self.windows[43]
        self.blocked("room_not_found", room.open_registered_room, self.name)
        self.snapshots = [[21], [21, 65]]
        self.blocked("room_lookup_unavailable", room.open_registered_room, self.name)
        self.assertEqual(self.activate, [])

    def test_reserved_bad_remote_display_and_untrusted_process_block(self):
        self.blocked("invalid_room_name", room.open_registered_room, "Bad\nname")
        self.blocked("room_unverified", room.open_registered_room, "카카오톡")
        self.blocked("room_unverified", room.open_registered_room, "KakaoTalk Setup")
        with patch.dict(room.os.environ, DISPLAY="elsewhere:99"):
            self.blocked("room_lookup_unavailable", room.open_registered_room, self.name)
        self.assertEqual(self.x_requests, [])
        with patch.object(room, "_proc_identity", side_effect=DraftRejected("unexpected_process_image")):
            self.blocked("room_unverified", room.open_registered_room, self.name)
        self.assertEqual(self.activate, [])

    def test_unavailable_or_malformed_inventory_fail_closed(self):
        for result in (
                b"_NET_CLIENT_LIST: not found.\n", b"_NET_CLIENT_LIST(WINDOW): window id # 0x0\n",
                b"_NET_CLIENT_LIST(WINDOW): window id # 0x43, 0x43\n",
                b"_NET_CLIENT_LIST(WINDOW): window id # " +
                b", ".join(hex(i).encode() for i in range(1, 66)) + b"\n"):
            with self.subTest(result=result), patch.object(room, "_run", return_value=result):
                self.blocked("room_lookup_unavailable", room.open_registered_room, self.name)
        with patch.object(room, "_run", side_effect=DesktopError("xprop unavailable")):
            self.blocked("room_lookup_unavailable", room.open_registered_room, self.name)
        self.assertEqual(self.activate, [])

    def test_pin_mismatch_and_wrong_focus_do_not_return_identity(self):
        wrong = Focus(41, 41, self.name, 209, "73109")
        self.blocked("focus_changed", room.open_registered_room, self.name, expected=wrong)
        self.blocked("focus_changed", room.assert_unique_room, self.name, self.focus)
        self.assertEqual(self.activate, [])
        with patch.object(room, "current_focus", return_value=Focus(43, 44, self.name, 209, "73109")):
            self.blocked("focus_changed", room.open_registered_room, self.name)
        self.assertEqual(self.activate, [43])

    def test_rechecks_reject_later_duplicate_changed_process_and_title(self):
        self.current = self.focus
        room.assert_unique_room(self.name, self.focus)
        self.windows[81] = self.name
        self.blocked("room_ambiguous", room.assert_unique_room, self.name, self.focus)
        del self.windows[81]
        with patch.object(room, "_proc_identity", return_value="80101"):
            self.blocked("focus_changed", room.assert_unique_room, self.name, self.focus)
        self.windows[43] = "직장 [테스트]+ (2)"
        self.blocked("room_not_found", room.assert_unique_room, self.name, self.focus)
        self.assertEqual(self.activate, [])


if __name__ == "__main__":
    unittest.main()
