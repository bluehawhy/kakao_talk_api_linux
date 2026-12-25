"""Exact foreground ownership is independent of conversation classification."""
from contextlib import nullcontext
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, patch

from app.desktop import window_switch as s
from app.desktop.desktop_control import DesktopError
from app.handler.internal_draft import Focus

ROOM=s.Target("room",Focus(20,20,"합성 대화창",69,"123"),
              s.Native(202,32,"123456",(410,0,400,640),True),(410,0,400,640))
UNKNOWN=replace(ROOM,scope="popup_or_unverified")


class ForegroundReadRecheckTests(TestCase):
    def setUp(self):
        self.service=s.WindowSwitch(desktop=Mock())
        self.auth=Mock()

    def test_exact_unknown_status_is_readable_not_classified_as_room(self):
        with patch.object(self.service,"active_target",return_value=UNKNOWN):
            actual=self.service.active_status("Bearer synthetic",self.auth)
        self.assertTrue(actual["readable"])
        self.assertEqual(actual["state"],"unverified")
        self.assertEqual(actual["active_window"],UNKNOWN.public())
        self.assertIsNone(actual["switch_room_title"])

    def test_missing_foreground_cannot_grant_readiness(self):
        with patch.object(self.service,"active_target",return_value=None):
            actual=self.service.active_status("Bearer synthetic",self.auth)
        self.assertFalse(actual["readable"])
        self.assertIsNone(actual["active_window"])

    def test_unclassified_read_rebinds_exact_native_root_without_structural_or_pin_check(self):
        with patch.object(s,"_measure_focus",return_value=ROOM) as fresh, \
             patch.object(s,"_x11_foreground",return_value=20), \
             patch.object(self.service,"_structural_room") as structural, \
             patch.object(self.service,"_pin") as pin:
            self.service.recheck_read_only_target(UNKNOWN,self.auth)
            fresh.assert_called_once_with(UNKNOWN.focus,self.service.desktop)
            structural.assert_not_called();pin.assert_not_called()
            self.service.desktop.raise_active_window.assert_not_called()

    def test_read_only_recheck_refuses_stale_identity_or_foreground(self):
        for changed in (replace(ROOM,focus=replace(ROOM.focus,window=21)),
                        replace(ROOM,native=replace(ROOM.native,hwnd=999)),
                        replace(ROOM,native=replace(ROOM.native,pid=99)),
                        replace(ROOM,native=replace(ROOM.native,process_start="654321")),
                        replace(ROOM,native=replace(ROOM.native,foreground=False)),
                        replace(ROOM,rect=(410,1,400,640))):
            with self.subTest(changed=changed), \
                 patch.object(s,"_measure_focus",return_value=changed), \
                 patch.object(s,"_x11_foreground",return_value=20):
                with self.assertRaises(DesktopError):
                    self.service.recheck_read_only_target(UNKNOWN,self.auth)
        with patch.object(s,"_measure_focus",side_effect=DesktopError("window_switch_source_unverified")):
            with self.assertRaises(DesktopError):
                self.service.recheck_read_only_target(UNKNOWN,self.auth)

    def test_unknown_recheck_remains_invalid_for_room_specific_action(self):
        with patch.object(s,"_measure_focus",return_value=ROOM) as fresh:
            with self.assertRaises(DesktopError):
                self.service.recheck_read_only_room(UNKNOWN,self.auth)
            fresh.assert_not_called()
