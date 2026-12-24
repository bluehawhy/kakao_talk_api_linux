"""UIA-only automation never falls back to rendered text or stale input."""
import json
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

from app.desktop.desktop_control import DesktopCommandError, DesktopError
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

    def frame(self, kind=2, *, bounds=None, heading=True, list_present=True, identity=(12,34),xid=123):
        # Shape from the actual Wine provider. Its visibility/selection/action
        # columns may all be zero; neither rail Name is the active view.
        bounds=list(bounds or self.geo)
        width,height=bounds[2:]
        rows=[[3,6,22,56,56,50019,0,1,3,0,48],[4,6,82,56,56,50019,0,1,1,0,48],
              [6,6,142,56,44,50019,0,1,3,0,48]]
        nodes=[[3,4],[4,5]]
        if heading:
            if kind==2:
                rows.append([11,88,36,50,25,50019,0,1,1,0,48])
            else:
                rows.append([11,68,36,width-156,25,50020,0,0,0,0,0])
            nodes.append([11,kind])
        if list_present:
            y=114 if kind==2 else 70
            rows.append([22,68,y,width-68,height-y-90,50008,0,0,0,0,0])
            nodes.append([22,3])
        return {"bounds":bounds,"total":70,"rows":rows,
                "panel":{"xid":xid,"hwnd":identity[0],"pid":identity[1],"nodes":nodes}}

    def probe(self,*frames):
        return patch("app.uia.automatic_navigation._run",
                     side_effect=[json.dumps(frame).encode() for frame in frames])

    def test_both_views_normal_and_maximized_do_not_require_selection(self):
        for size in [(0,0,400,640),(0,0,1280,800)]:
            self.active.geometry=size
            self.stack.return_value=size
            for kind,wanted in [(1,"friends"),(2,"chats")]:
                with self.probe(self.frame(kind,bounds=size)) as query, patch.object(self.active,"repaint") as resize:
                    self.assertEqual(wanted,self.active.read(self.active.view))
                    query.assert_called_once_with("wine","/opt/kakao/kakao-accessibility.exe",
                                                  "observe_main_panel","가",timeout=8,expected_xid=123)
                    resize.assert_not_called()

    def test_header_without_list_static_rail_alone_and_distant_list_are_not_proof(self):
        for data in [self.frame(list_present=False),self.frame(heading=False),self.frame()]:
            if len(data["rows"])==5:
                data["rows"][-1][2:5]=[330,332,180]
            with self.probe(data):
                self.assertIsNone(self.active.view())

    def test_only_the_read_only_panel_metadata_identifies_friends_rail(self):
        with self.probe(self.frame(1)):
            frame=self.active.snapshot()
        self.assertEqual(3,self.active.tab_row("friends",frame)[0])
        self.assertEqual(4,self.active.tab_row("chats",frame)[0])
        frame["_public_rail"].pop(3)
        self.assertIsNone(self.active.tab_row("friends",frame))

    def test_duplicate_or_conflicting_public_headings_are_not_retried(self):
        for other in (1,2):
            frame=self.frame()
            frame["rows"].append([12,150,36,50,25,50019,0,1,3,0,48])
            frame["panel"]["nodes"].append([12,other])
            with self.probe(frame), patch.object(self.active,"repaint") as repaint:
                with self.assertRaisesRegex(DesktopError,"tab_native_state_conflict"):
                    self.active.read(self.active.view)
                repaint.assert_not_called()

    def test_native_identity_or_active_xid_changed(self):
        with self.probe(self.frame(),self.frame(identity=(13,34)),self.frame(xid=99)):
            self.assertEqual("chats",self.active.view())
            for _ in range(2):
                with self.assertRaisesRegex(DesktopError,"navigation_window_changed"):
                    self.active.view()

    def test_resize_reads_new_bounds_once_no_dispatch(self):
        maximized=replace(self.shell,width=1280,height=800)
        bounds=(0,0,1280,800)
        def resize(_approve,target):
            self.assertEqual((123,456,789,"카카오톡"),(target.xid,target.pid,target.started,target.title))
            identity.return_value=maximized
            self.stack.return_value=bounds
            return True
        with patch("app.uia.automatic_navigation.shell_identity",return_value=self.shell) as identity, \
             patch("app.uia.automatic_navigation.window_maximize.alternate_verified_mode",side_effect=resize) as toggle, \
             self.probe(self.frame(heading=False),self.frame(bounds=bounds)) as native:
            self.assertEqual("chats",self.active.read(self.active.view))
            self.assertEqual(maximized,self.active.shell)
            self.assertEqual(bounds,self.active.geometry)
            self.assertEqual(2,native.call_count)
            toggle.assert_called_once()
            self.assertFalse(self.control.mock_calls)

    def test_resize_without_real_dimension_change_blocks(self):
        for ok in (False,True):
            with self.probe(self.frame(heading=False)) as native, \
                 patch("app.uia.automatic_navigation.window_maximize.alternate_verified_mode",return_value=ok):
                with self.assertRaisesRegex(DesktopError,"render_resize_unconfirmed"):
                    self.active.read(self.active.view)
                native.assert_called_once()

    def test_changed_process_during_resize_is_not_adopted(self):
        switched=replace(self.shell,pid=self.shell.pid+1,width=1280,height=800)
        def resize(_approve,_target):
            identity.return_value=switched
            return True
        with patch("app.uia.automatic_navigation.shell_identity",return_value=self.shell) as identity, \
             patch("app.uia.automatic_navigation.window_maximize.alternate_verified_mode",side_effect=resize):
            with self.assertRaisesRegex(DesktopError,"navigation_window_changed"):
                self.active.repaint()
            self.assertEqual(self.shell,self.active.shell)
    def test_unknown_maximum_three_samples(self):
        with patch.object(self.active,"repaint") as repaint:
            reader=Mock(side_effect=[None,None,None])
            with self.assertRaisesRegex(DesktopError,"navigation_uia_unavailable"):
                self.active.read(reader)
            self.assertEqual(3,reader.call_count)
            self.assertEqual(2,repaint.call_count)

    def test_two_resizes_shared_across_one_automatic_operation(self):
        with patch.object(self.active,"repaint") as repaint:
            self.assertEqual("ok",self.active.read(Mock(side_effect=[None,"ok"])))
            remaining=Mock(side_effect=[None,None,"would_overrun"])
            with self.assertRaisesRegex(DesktopError,"navigation_uia_unavailable"):
                self.active.read(remaining)
            self.assertEqual(2,repaint.call_count)
            self.assertEqual(2,remaining.call_count)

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

    def test_release_tab_motion_from_elsewhere_then_hit_then_one_click(self):
        # Wine requires GetCursorPos()==target center, including on first click.
        cursor=[(190,300)]
        events=[]
        def mousemove(*args,**kwargs):
            self.assertEqual(("xdotool","mousemove","34","110"),args)
            cursor[0]=(34,110)
            events.append("move")
        def hit(kind,rect,role,guard,*,expected_xid):
            self.assertEqual(("chats_tab",(6,82,62,138),50019,123),(kind,rect,role,expected_xid))
            if cursor[0]!=(34,110):
                raise DesktopError("tab_target_unverified")
            events.append("hit")
        def dispatch(*,guard):
            guard()
            events.append("click")
        self.control.click_positioned.side_effect=dispatch
        with patch("app.uia.automatic_navigation._run",side_effect=mousemove), \
             patch("app.uia.automatic_navigation._pointer_path",side_effect=lambda **k:(cursor[0],(1,123))), \
             patch("app.uia.accessibility_actions.Diagnostics._native_tab_hit",side_effect=hit), \
             patch.object(self.active,"view",return_value="friends"):
            self.active.click_tab("chats",{"bounds":self.geo},self.frame(1)["rows"][1])
        self.assertEqual(["move","hit","click"],events)
        self.assertTrue(self.active.action_attempted)

    def test_unverified_x11_owner_or_native_hit_never_dispatches(self):
        for path in [(1,9),(1,123)]:
            with self.subTest(path=path), \
                 patch("app.uia.automatic_navigation._pointer_path",return_value=((34,110),path)), \
                 patch("app.uia.automatic_navigation.ClipRecovery"), \
                 patch("app.uia.accessibility_actions.Diagnostics._native_tab_hit",side_effect=DesktopError("tab_target_unverified")) as hit, \
                 patch.object(self.active,"view",return_value="friends"):
                self.control.click_positioned.side_effect=lambda *,guard:guard()
                with self.assertRaisesRegex(DesktopError,"tab_target_unverified|navigation_pointer_unverified"):
                    self.active.click_tab("chats",{"bounds":self.geo},self.frame(1)["rows"][1])
                self.assertEqual(path==(1,123),hit.called)
                self.assertFalse(self.active.action_attempted)

    def test_rail_only_capture_and_independent_readback(self):
        friends=self.frame(1)
        # observe_main_panel returns no legacy nav flag, label or ownership bits.
        for row in friends["rows"]: row[6:]=[0]*5
        friends["rows"][1][5]=50000
        with self.probe(friends,self.frame(2)) as query, \
             patch.object(self.active,"click_tab") as click, patch("app.uia.automatic_navigation.time.sleep"):
            self.assertEqual(1,self.active.ensure_tab("chats"))
        self.assertEqual(["observe_main_panel","observe_main_panel"],[c.args[2] for c in query.call_args_list])
        self.assertEqual((4,50000),(click.call_args.args[2][0],click.call_args.args[2][5]))

    def test_already_active_panel_skips_full_tree_hits_and_moves(self):
        with self.probe(self.frame(2)) as query,patch.object(self.active,"click_tab") as click:
            self.assertEqual(0,self.active.ensure_tab("chats"))
        self.assertEqual(1,query.call_count)
        click.assert_not_called()

    def test_native_probe_error_does_not_leak_native_args_or_hide_stage(self):
        for outcome,reason in [(DesktopCommandError("private",kind="exit",returncode=32),"navigation_native_probe_failed"),(b"not a json frame","navigation_native_frame_invalid")]:
            method=({"side_effect":outcome} if isinstance(outcome,Exception) else {"return_value":outcome})
            with patch("app.uia.automatic_navigation._run",**method),patch("builtins.print") as logged:
                with self.assertRaisesRegex(DesktopError,reason):
                    self.active.view()
                self.assertIn("observe_main_panel",logged.call_args.args)
                self.assertNotIn("private",str(logged.call_args))

    def test_staged_writer_uncertain_never_attempts_another_transport(self):
        room=Mock()
        row=[3,122,83,164,19,50004,0,1,0,0,48]
        with patch("app.uia.automatic_navigation.paste_search_once") as paste:
            for result in (True,False,None):
                room._native_replace_search.return_value=result
                self.assertIs(result,self.active.write_search_once(room,{"bounds":self.geo},row,"검수"))
            self.assertTrue(room._native_replace_search.call_args.kwargs["staged"])
            paste.assert_not_called()

    def test_only_verified_no_write_uses_the_same_current_edit_once(self):
        data={"bounds":[440,80,400,640]}
        row=[3,122,83,164,19,50004,0,1,0,0,48]
        room=Mock()
        def no_native(*args,prekey_refusal,**kwargs):
            prekey_refusal("value_pattern_native_edit_class_unverified")
        room._native_replace_search.side_effect=no_native
        with patch.object(self.active,"focused_search",return_value=(data,row)) as recheck, \
             patch("app.uia.automatic_navigation.paste_search_once",return_value=("attempted","paste_sent")) as paste:
            self.assertIs(False,self.active.write_search_once(room,data,row,"검수"))
            recheck.assert_called_once_with("검수")
            paste.assert_called_once_with(123,"562,163,726,182","검수",timeout=9)
        with patch.object(self.active,"focused_search",return_value=(data,[3,123,*row[2:]])), \
             patch("app.uia.automatic_navigation.paste_search_once") as paste:
            with self.assertRaisesRegex(DesktopError,"search_field_changed"):
                self.active.write_search_once(room,data,row,"검수")
            paste.assert_not_called()

    def test_explicit_prekey_refusal_or_changed_transport_is_not_a_retry(self):
        room=Mock()
        row=[3,122,83,164,19,50004,0,1,0,0,48]
        data={"bounds":self.geo}
        for reason,expected in [("distinct_edit",None),("value_pattern_unsupported",None),
                                ("value_pattern_native_edit_owner_unverified",None),("value_pattern_already_exact",True)]:
            def prekey(*args,prekey_refusal,**kwargs):
                prekey_refusal(reason)
            room._native_replace_search.side_effect=prekey
            with patch("app.uia.automatic_navigation.paste_search_once") as paste:
                self.assertIs(expected,self.active.write_search_once(room,data,row,"검수"))
                paste.assert_not_called()

    def test_tab_retry_only_observed_opposite(self):
        frame={"_native_view":"friends"}
        row=[4,6,82,56,56,50019,0,1,1,0,48]
        with patch.object(self.active,"view",side_effect=["friends","chats"]), \
             patch.object(self.active,"_frame",return_value=frame), \
             patch.object(self.active,"tab_row",return_value=row), \
             patch.object(self.active,"click_tab") as click, \
             patch("app.uia.automatic_navigation.time.sleep"), \
             patch("app.uia.automatic_navigation.tab_retry.wait_for_retry",return_value=True) as wait:
            self.assertEqual(2,self.active.ensure_tab("chats"))
        self.assertEqual(2,click.call_count)
        self.assertEqual("friends",wait.call_args.args[3])
