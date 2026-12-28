from contextlib import nullcontext
from unittest import TestCase
from unittest.mock import Mock,patch

from app.desktop import window_maximize as wm
from app.handler.named_chat import NamedChatError


class LargeRoomFitTests(TestCase):
    AREA=(0,0,1280,800)
    TARGET=wm.Window(17,25,"fixture-start","synthetic-room")
    MAX=wm.Geometry(AREA,(0,0,1280,800),(1280,800),(0,0))
    NORMAL=wm.Geometry(AREA,(210,70,1069,703),(853,600),(213,100))
    FITTED=wm.Geometry(AREA,(8,8,1272,792),(1258,751),(11,38))

    def setUp(self):
        self.enterContext(patch.object(wm,"desktop_transaction",return_value=nullcontext()))
        self.active=self.enterContext(patch.object(wm,"foreground_kakao",return_value=self.TARGET))
        self.enterContext(patch.object(wm,"_window_atoms",return_value=frozenset()))
        self.enterContext(patch.object(wm,"_native_zoomed",return_value=False))
        self.enterContext(patch.object(wm.time,"sleep"))

    def test_max_to_near_full_normal_uses_verified_restore_then_one_geometry_request(self):
        receipt={"state":"changed","mode":"normal","geometry":{"after":[853,600]}}
        with patch.object(wm,"_safe_geometry",side_effect=[self.MAX,self.NORMAL,self.NORMAL,self.FITTED,self.FITTED]), \
             patch.object(wm,"display_mode",return_value=receipt) as restore,patch.object(wm,"_run") as run:
            actual=wm.fit_large_room(Mock(),self.TARGET,(0,0,1280,800))
        self.assertEqual(actual,(11,38,1258,751))
        self.assertEqual(restore.call_args.kwargs["expected_geometry"],self.MAX)
        run.assert_called_once_with("wmctrl","-i","-r",hex(17),"-e","0,8,8,1258,751",timeout=2)

    def test_already_large_is_not_repeated_and_geometry_drift_cannot_resize(self):
        with patch.object(wm,"_safe_geometry",return_value=self.FITTED),patch.object(wm,"_run") as run:
            self.assertEqual(wm.fit_large_room(Mock(),self.TARGET,(11,38,1258,751)),(11,38,1258,751))
            with self.assertRaisesRegex(NamedChatError,"window_geometry_changed"):
                wm.fit_large_room(Mock(),self.TARGET,(0,0,1280,800))
        run.assert_not_called()

    def test_offscreen_or_unchanged_receipt_never_returns_success(self):
        outside=wm.Geometry(self.AREA,(8,8,1300,820),(1286,779),(11,38))
        for after in (self.NORMAL,outside):
            with self.subTest(after=after), \
                 patch.object(wm,"_safe_geometry",side_effect=[self.NORMAL,self.NORMAL]+[after]*8), \
                 patch.object(wm,"_run") as run:
                with self.assertRaisesRegex(NamedChatError,"composer_fit_unconfirmed"):
                    wm.fit_large_room(Mock(),self.TARGET,(213,100,853,600))
            run.assert_called_once()
