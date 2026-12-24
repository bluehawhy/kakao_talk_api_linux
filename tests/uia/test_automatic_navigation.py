"""UIA-only automation never falls back to rendered text or stale input."""
import unittest
from unittest.mock import Mock, patch

from app.desktop.desktop_control import DesktopError
from app.handler.closed_room_target import Shell
from app.uia.automatic_navigation import ActiveMain


class AutomaticNavigationTests(unittest.TestCase):
    def setUp(self):
        self.shell=Shell(123,456,789,"카카오톡",400,640)
        self.geo=(0,0,400,640)
        self.control=Mock()
        self.authorize=Mock()
        self.stack=self.enterContext(patch("app.uia.automatic_navigation._geometry",return_value=self.geo))
        self.enterContext(patch("app.uia.automatic_navigation.shell_identity",return_value=self.shell))
        self.active=ActiveMain(self.shell,self.authorize,self.control)

    @staticmethod
    def state(selection,heading,identity=(12,34)):
        return {"state":"observed","selection":selection,"native_heading":heading},identity

    def test_requires_heading_and_selection(self):
        for selected,heading in [("selected","unavailable"),("unavailable","uia_chats")]:
            with patch("app.uia.automatic_navigation.tab_timeline.baseline",
                       side_effect=[self.state("not_selected","unavailable"),self.state(selected,heading)]):
                self.assertIsNone(self.active.view())
        with patch("app.uia.automatic_navigation.tab_timeline.baseline",
                   side_effect=[self.state("not_selected","unavailable"),self.state("selected","uia_chats")]):
            self.assertEqual("chats",self.active.view())

    def test_friends_named_rail_ignores_more_and_content_heading(self):
        frame={"bounds":[0,0,400,640],"rows":[
            [3,6,22,56,56,50019,0,1,3,0,48],
            [4,6,82,56,56,50019,0,1,1,0,48],
            [6,6,142,56,44,50019,0,1,3,0,48],
            [11,88,36,50,25,50019,0,1,3,0,48]]}
        names={**frame,"names":[{"id":i,"status":"read","source":"uia_current_name","name":name}
                          for i,name in [(3,"친구"),(4,"채팅"),(6,"더보기"),(11,"친구")]]}
        with patch.object(self.active,"snapshot_names",return_value=names):
            self.assertEqual(3,self.active.tab_row("friends",frame)[0])

    def test_conflicting_provider_no_recovery(self):
        with patch("app.uia.automatic_navigation.tab_timeline.baseline",
                   side_effect=[self.state("not_selected","uia_friends")]):
            with self.assertRaisesRegex(DesktopError,"tab_native_state_conflict"):
                self.active.read(self.active.view)

    def test_native_identity_changed(self):
        with patch("app.uia.automatic_navigation.tab_timeline.baseline",
                   side_effect=[self.state("not_selected","unavailable"),self.state("selected","uia_chats",(13,34))]):
            with self.assertRaisesRegex(DesktopError,"navigation_window_changed"):
                self.active.view()

    def test_unknown_maximum_three_samples(self):
        with patch.object(self.active,"repaint") as repaint:
            reader=Mock(side_effect=[None,None,None])
            with self.assertRaisesRegex(DesktopError,"navigation_uia_unavailable"):
                self.active.read(reader)
            self.assertEqual(3,reader.call_count)
            self.assertEqual(2,repaint.call_count)

    def test_exact_query_does_not_focus_paste_or_redraw(self):
        frame={}
        row=[3,90,85,200,19,50004,0,1,0,0,1024|16384]
        room=Mock()
        with patch.object(self.active,"search_edit",return_value=(frame,row)), patch.object(self.active,"repaint") as repaint:
            self.assertIs(frame,self.active.query(room,"tester"))
        room._native_replace_search.assert_not_called()
        room._native_read_search_value.assert_not_called()
        repaint.assert_not_called()

    def test_verifier_rejects_explicit_nonmatch_without_resize(self):
        frame={}
        row=[3,90,85,200,19,50004,0,1,0,0,1024]
        self.active.identity=(12,34)
        with patch.object(self.active,"_search_observation",return_value=(frame,row)), patch.object(self.active,"repaint") as repaint:
            with self.assertRaisesRegex(DesktopError,"search_value_mismatch"):
                self.active.verify_query(Mock(),"tester")
        repaint.assert_not_called()

    def test_verifier_only_retries_unavailable(self):
        frame={}
        row=[3,90,85,200,19,50004,0,1,0,0,0]
        room=Mock()
        room._native_read_search_value.side_effect=["unavailable","unavailable","win32_value"]
        self.active.identity=(12,34)
        with patch.object(self.active,"_search_observation",return_value=(frame,row)), patch.object(self.active,"repaint") as repaint:
            self.assertIs(frame,self.active.verify_query(room,"tester"))
        self.assertEqual(2,repaint.call_count)
        room._native_replace_search.assert_not_called()

    def test_numbered_focused_query_does_not_refocus_or_resize(self):
        row=[3,90,85,200,19,50004,0,1,0,0,1024]
        exact=[*row[:-1],1024|16384]
        room=Mock()
        room._native_replace_search.return_value=True
        with patch.object(self.active,"focused_search",side_effect=[({},row),({},exact)]), \
             patch.object(self.active,"repaint") as repaint, patch("app.uia.automatic_navigation.time.sleep"):
            self.assertTrue(self.active.focused_query(room,"tester"))
        room._native_replace_search.assert_called_once()
        repaint.assert_not_called()
        self.control.press.assert_not_called()

    def test_numbered_focused_query_prekey_refusal_is_not_dispatched(self):
        row=[3,90,85,200,19,50004,0,1,0,0,1024]
        room=Mock()
        room._native_replace_search.return_value=None
        with patch.object(self.active,"focused_search",return_value=({},row)) as focus:
            with self.assertRaisesRegex(DesktopError,"search_text_unverified"):
                self.active.focused_query(room,"tester")
        focus.assert_called_once()
        self.assertFalse(self.active.action_attempted)

    def test_final_verifier_does_not_resize_or_replay(self):
        frame={}
        row=[3,90,85,200,19,50004,0,1,0,0,0]
        room=Mock()
        room._native_read_search_value.return_value="unavailable"
        self.active.identity=(12,34)
        with patch.object(self.active,"_search_observation",return_value=(frame,row)), patch.object(self.active,"repaint") as repaint:
            with self.assertRaisesRegex(DesktopError,"navigation_uia_unavailable"):
                self.active.verify_query(room,"tester",recover=False)
        repaint.assert_not_called()
        room._native_read_search_value.assert_called_once()
        room._native_replace_search.assert_not_called()

    def test_tab_retry_only_observed_opposite(self):
        frame={"_native_view":"friends"}
        row=[4,6,82,56,56,50019,0,1,1,0,48]
        with patch.object(self.active,"view",side_effect=["friends","friends","friends","chats"]), \
             patch.object(self.active,"snapshot",return_value=frame), \
             patch.object(self.active,"tab_row",return_value=row), \
             patch.object(self.active,"click_tab") as click, \
             patch("app.uia.automatic_navigation.time.sleep"), \
             patch("app.uia.automatic_navigation.tab_retry.wait_for_retry",return_value=True) as wait:
            self.assertEqual(2,self.active.ensure_tab("chats"))
        self.assertEqual(2,click.call_count)
        self.assertEqual("friends",wait.call_args.args[3])
