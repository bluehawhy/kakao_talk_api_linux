"""UIA-only automation never falls back to rendered text or stale input."""
import json
import unittest
from io import BytesIO
from PIL import Image, ImageDraw
from dataclasses import replace
from unittest.mock import Mock, patch

from app.desktop.desktop_control import DesktopCommandError, DesktopError
from app.desktop.native_control import ControlReceipt
from app.handler.closed_room_target import Shell
from app.uia.automatic_navigation import ActiveMain, EditPaint, compare_edit_paint, _filtered_list_observation, _fresh_filtered_list, search_text_for_room, _without_literal_result_flags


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
        room._native_direct_search.assert_not_called()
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
        room._native_direct_search.assert_not_called()

    def test_numbered_focused_query_does_not_refocus_or_resize(self):
        row=[3,90,85,200,19,50004,0,1,0,0,1024]
        exact=[*row[:-1],1024|16384]
        room=Mock()
        room._native_direct_search.return_value=False
        with patch.object(self.active,"_baseline",return_value=(self.geo,None)), patch.object(self.active,"focused_search",side_effect=[({},row),({},row),({},exact)]), \
             patch.object(self.active,"repaint") as repaint, patch("app.uia.automatic_navigation.time.sleep"):
            self.assertTrue(self.active.focused_query(room,"tester"))
        room._native_direct_search.assert_called_once()
        repaint.assert_not_called()
        self.control.press.assert_not_called()

    def test_numbered_focused_query_prekey_refusal_is_not_dispatched(self):
        row=[3,90,85,200,19,50004,0,1,0,0,1024]
        room=Mock()
        room._native_direct_search.return_value=None
        with patch.object(self.active,"_baseline",return_value=(self.geo,None)), patch.object(self.active,"focused_search",return_value=({},row)) as focus:
            with self.assertRaisesRegex(DesktopError,"search_text_unverified"):
                self.active.focused_query(room,"tester")
        self.assertEqual(2,focus.call_count)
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
        room._native_direct_search.assert_not_called()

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

    def test_direct_writer_never_attempts_clipboard_or_other_transport(self):
        room=Mock()
        row=[3,122,83,164,19,50004,0,1,0,0,48]
        for result in (False,None):
            room.reset_mock()
            room._native_direct_search.return_value=result
            data={"bounds":self.geo}
            self.assertIs(result,self.active.write_search_once(room,data,row,"검수"))
            room._native_direct_search.assert_called_once_with(self.shell,data,row,"검수",self.authorize)
            room._native_replace_search.assert_not_called()
        room._native_direct_search.side_effect=DesktopError("search_text_unverified")
        with self.assertRaisesRegex(DesktopError,"search_text_unverified"):
            self.active.write_search_once(room,data,row,"검수")
        room._native_replace_search.assert_not_called()

    def test_emoji_removed_only_from_typed_query_full_title_remains_target(self):
        name="내사랑🩷"
        self.assertEqual("내사랑",search_text_for_room(name))
        self.assertEqual("여행논의ㅋㅋㅋ",search_text_for_room("여행논의ㅋㅋㅋ"))
        self.assertEqual("권형주(나비스)",search_text_for_room("권형주(나비스)"))
        self.assertEqual("🩷",search_text_for_room("🩷"))
        edit=[16,122,83,164,19,50004,0,1,0,0,48]
        data={"bounds":list(self.geo),"rows":[edit]}
        room=Mock();room._native_read_search_value.return_value="unavailable"
        before=(self.geo,(((82,114,304,70,50007),"different"),))
        with patch.object(self.active,"search_edit",return_value=(data,edit)) as search, \
             patch.object(self.active,"_search_observation",return_value=(data,edit)) as observe, \
             patch("app.uia.accessibility_navigation._search_edits",return_value=[edit]), \
             patch("app.uia.accessibility_navigation._keyboard_search_edit",return_value=edit), \
             patch.object(self.active,"_request_search_focus") as focus, \
             patch.object(self.active,"_baseline",return_value=before) as baseline, \
             patch.object(self.active,"verify_query",return_value=data) as verify, \
             patch("app.uia.automatic_navigation.time.sleep"):
            room._native_direct_search.return_value=False
            self.assertIs(data,self.active.query(room,name))
            search.assert_called_once_with("내사랑")
            self.assertEqual([("내사랑",),("내사랑",)],[c.args for c in observe.call_args_list])
            focus.assert_called_once()
            baseline.assert_called_once_with(data,edit,name)
            room._native_direct_search.assert_called_once_with(self.shell,data,edit,"내사랑",self.authorize)
            verify.assert_called_once_with(room,name,before=before)

    def test_emoji_result_name_exact_only_with_literal_sibling_and_other_heart(self):
        edit=[16,122,83,164,19,50004,0,1,0,0,48]
        rows=[[20+i,82,114+70*i,304,70,50007,0,1,0,0,0] for i in range(3)]
        rows[0][10]=65536 # exact typed literal, NOT the requested emoji title
        frame={"bounds":list(self.geo),"rows":[edit,*rows]}
        named={**frame,"_native_view":"chats","names":[
            {"id":20+i,"status":"read","source":"uia_current_name","name":name}
            for i,name in enumerate(("내사랑","내사랑❤️","내사랑🩷"))]}
        after=_filtered_list_observation(named,"내사랑🩷")
        self.assertEqual(("different","different","exact"),tuple(s for _,s in after))
        from app.handler.hybrid_room import _uia_result_choice
        safe=_without_literal_result_flags(frame,"내사랑🩷","내사랑")
        safe["_open_result_names"]=dict(after)
        self.assertEqual(rows[2],_uia_result_choice(safe))
        self.assertEqual(0,safe["rows"][1][10]&65536)
        self.assertEqual(65536,rows[0][10]&65536)
        named["names"][0]["name"]="내사랑🩷"
        duplicate=_filtered_list_observation(named,"내사랑🩷")
        with self.assertRaisesRegex(DesktopError,"room_ambiguous"):
            _fresh_filtered_list(after,duplicate)

    def test_actual_open_reuses_existing_full_exact_list_without_retyping(self):
        name="내사랑🩷"
        edit=[16,122,83,164,19,50004,0,1,0,0,1024] # mismatched/other value
        rows=[[20+i,82,114+i*70,304,70,50007,0,1,0,0,0] for i in range(2)]
        data={"bounds":list(self.geo),"rows":[edit,*rows]}
        entries=((tuple(rows[0][1:6]),"different"),(tuple(rows[1][1:6]),"exact"))
        room=Mock()
        self.active.identity=(12,34)
        with patch.object(self.active,"search_edit",return_value=(data,edit)), \
             patch.object(self.active,"_search_observation",return_value=(data,edit)), \
             patch.object(self.active,"_named_search",return_value=(data,edit,entries)) as names, \
             patch.object(self.active,"repaint") as resize:
            result=self.active.query(room,name,allow_existing_result=True)
            proof=result["_query_list_proof"]
            self.assertTrue(proof.existing)
            self.assertEqual(name,proof.name)
            self.assertEqual("내사랑",proof.search_text)
            self.assertFalse(self.active.query_input_attempted)
            verified=self.active.verify_query(room,name,recover=False,list_proof=proof)
            self.assertEqual(entries,verified["_query_list_proof"].entries)
            self.assertEqual(2,names.call_count)
            room._native_direct_search.assert_not_called()
            room._native_read_search_value.assert_not_called()
            resize.assert_not_called()
        with patch.object(self.active,"_search_observation",return_value=(data,edit)), \
             patch.object(self.active,"_named_search",return_value=(data,edit,((tuple(rows[0][1:6]),"different"),))):
            with self.assertRaisesRegex(DesktopError,"search_query_changed"):
                self.active.verify_query(room,name,recover=False,list_proof=proof)
        with patch.object(self.active,"search_edit",return_value=(data,edit)), \
             patch.object(self.active,"_named_search",return_value=(data,edit,((tuple(rows[0][1:6]),"exact"),entries[1]))):
            with self.assertRaisesRegex(DesktopError,"room_ambiguous"):
                self.active.query(room,name,allow_existing_result=True)
        room._native_direct_search.assert_not_called()

    def test_recent_target_final_native_read_allows_only_unrelated_row_changes(self):
        from tests.handler.test_app_rooms import frame
        from app.handler.app_rooms import project
        from app.handler.hybrid_room import _uia_result_choice
        from app.handler.named_chat import NamedChatError
        self.active.identity=(12,34)
        initial=frame(("Alpha, exact preview, now","Beta, old preview","Gamma, old preview"))
        entry=project(initial)[0]
        observed=(initial,self.active._structural_search_edit(initial,recent=True),_filtered_list_observation(initial,"Alpha"))
        proof=self.active.existing_result("Alpha",observed,recent_target=(entry.geometry,entry.label))["_query_list_proof"]
        normal=self.active.existing_result("Alpha",observed)["_query_list_proof"]
        changed=frame(("Alpha, exact preview, now","Other, new preview"))
        room=Mock()
        with patch.object(self.active,"snapshot_names",return_value=changed) as read:
            verified=self.active.verify_query(room,"Alpha",recover=False,list_proof=proof)
            self.assertEqual(tuple(_uia_result_choice(verified)[1:6]),entry.geometry)
            self.assertEqual(len(verified["_open_result_names"]),2)
            self.assertNotIn("names",verified)
            read.assert_called_once_with("Alpha")
            with self.assertRaisesRegex(DesktopError,"search_query_changed"):
                self.active.verify_query(room,"Alpha",recover=False,list_proof=normal)
        for bad in (
            frame(("Alpha, different preview, now","Other, new preview")),
            frame(("Other, new preview","Alpha, exact preview, now")),
            frame(("Alpha, exact preview, now","Alpha, duplicate")),
            frame(("Other, new preview",))):
            with patch.object(self.active,"snapshot_names",return_value=bad):
                with self.assertRaises(NamedChatError):
                    self.active.verify_query(room,"Alpha",recover=False,list_proof=proof)
        filtered=frame(("Alpha, exact preview, now","Other, new preview"));filtered["rows"][0][10]=1024
        unknown=frame(("Alpha, exact preview, now","Other, new preview"));unknown["names"].pop()
        for bad in (filtered,unknown):
            with patch.object(self.active,"snapshot_names",return_value=bad):
                with self.assertRaises((DesktopError,NamedChatError)):
                    self.active.verify_query(room,"Alpha",recover=False,list_proof=proof)
        room._native_direct_search.assert_not_called();room._native_read_search_value.assert_not_called()

    def test_compact_nonempty_favorite_final_proof_and_recent_empty_separation(self):
        from tests.handler.test_app_rooms import frame
        from app.handler.hybrid_room import HybridRoom, _uia_result_choice, candidate_result_rows
        from app.handler.named_chat import NamedChatError
        self.active.identity=(12,34)
        data=frame(("Alpha, exact preview, now","Beta, synthetic, now"))
        data["name_scope"]="signed_in_main"
        data["rows"][0][2]=33;data["rows"][0][10]=1024
        data["rows"][1][2]=78;data["rows"][2][2]=138
        self.assertEqual(len(candidate_result_rows(data)),1)  # no generic compact relaxation
        with patch.object(self.active,"snapshot_names",return_value=data):
            with self.assertRaisesRegex(DesktopError,"search_query_changed"):
                self.active._named_search("Alpha",recent=True)
            observed=self.active._named_search("Alpha",favorite_filtered=True)
            selected=self.active.existing_result("Alpha",observed)
            proof=replace(selected["_query_list_proof"],favorite_filtered=True)
            selected["_query_list_proof"]=proof
            fresh=self.active.verify_query(Mock(),"Alpha",recover=False,list_proof=proof)
            row=_uia_result_choice(fresh)
            self.assertEqual(row[2],78)
            self.assertEqual(len(candidate_result_rows(fresh)),2)
            self.assertTrue(fresh["_query_list_proof"].favorite_filtered)
        # The private proof alone cannot authorize selection; only the owner
        # workflow supplies a separate exact-query+full-completeness guard.
        room=HybridRoom(desktop=Mock(),native=Mock())
        with patch.object(room,"_click_verified_result") as click:
            with self.assertRaisesRegex(NamedChatError,"hybrid_result_unverified"):
                room.select_open(self.shell,fresh,row,"Alpha",authorize=Mock())
            click.assert_not_called()
        from app.handler.internal_draft import Focus
        focus=Focus(4567,4567,"Alpha",self.shell.pid,self.shell.process_start)
        guard=Mock()
        action={**fresh,"_uia_exact_result":tuple(row[1:6])}
        def guarded_native(shell,data,row,authorize):
            authorize()
        with patch("app.handler.hybrid_room._unique_candidate",return_value=focus), \
                patch("app.handler.hybrid_room.verified_new_foreground",return_value=focus), \
                patch.object(room,"_guard_room"),patch.object(room,"_guard_shell"), \
                patch.object(room,"_click_verified_result") as x11_click, \
                patch("app.uia.favorite_search.dispatch_open",side_effect=guarded_native) as native:
            self.assertEqual(room.select_open(self.shell,action,row,"Alpha",authorize=Mock(),selection_guard=guard),focus)
        guard.assert_called_once();native.assert_called_once();x11_click.assert_not_called()
        for flags in (0,512,1536):
            bad={**data,"rows":[[*data["rows"][0][:10],flags],*data["rows"][1:]]}
            with patch.object(self.active,"snapshot_names",return_value=bad),self.assertRaisesRegex(DesktopError,"search_query_changed"):
                self.active.verify_query(Mock(),"Alpha",recover=False,list_proof=proof)

    def test_taller_verified_recent_panel_cap_is_not_general_search_cap(self):
        from tests.handler.test_app_rooms import frame
        from app.handler.app_rooms import project
        from app.handler.hybrid_room import _uia_result_choice
        from app.handler.named_chat import NamedChatError
        self.active.identity=(12,34)
        labels=tuple(f"Room-{i}, synthetic preview, now" for i in range(13))
        data=frame(labels,row_height=36)
        entry=project(data)[9]
        edit=self.active._structural_search_edit(data,recent=True)
        states=_filtered_list_observation(data,entry.name)
        observed=(data,edit,states)
        self.assertIsNone(self.active.existing_result(entry.name,observed))
        selected=self.active.existing_result(entry.name,observed,recent_panel=True,recent_target=(entry.geometry,entry.label))
        self.assertEqual(tuple(_uia_result_choice(selected)[1:6]),entry.geometry)
        with patch.object(self.active,"snapshot_names",return_value=data):
            fresh=self.active.verify_query(Mock(),entry.name,recover=False,list_proof=selected["_query_list_proof"])
            self.assertEqual(tuple(_uia_result_choice(fresh)[1:6]),entry.geometry)
        # A hidden duplicate beyond the five displayed items still vetoes.
        other=frame(labels[:-1]+(labels[9],),row_height=36)
        with patch.object(self.active,"snapshot_names",return_value=other):
            with self.assertRaisesRegex(NamedChatError,"room_ambiguous"):
                self.active.verify_query(Mock(),entry.name,recover=False,list_proof=selected["_query_list_proof"])
        regular={**selected,"_query_list_proof":None}
        with self.assertRaisesRegex(NamedChatError,"room_ambiguous"):
            _uia_result_choice(regular)

    def test_explicit_open_rejects_duplicate_literal_first_fields(self):
        from app.handler.hybrid_room import _uia_result_choice
        name="합성 친구"
        edit=[16,122,83,164,19,50004,0,1,0,0,48]
        target=[20,82,114,304,70,50007,0,1,0,0,0]
        other=[21,82,184,304,70,50007,0,1,0,0,0]
        frame={"bounds":list(self.geo),"rows":[edit,target,other]}
        named={**frame,"_native_view":"chats","names":[
            {"id":20,"status":"read","source":"uia_current_name","name":f"{name}, 미리보기, 오전 8:03"},
            {"id":21,"status":"read","source":"uia_current_name","name":f"{name}, 다른 참가자, 미리보기, 26. 12. 21."}]}
        unresolved=set()
        entries=_filtered_list_observation(named,name,unresolved_composites=unresolved)
        self.assertEqual(("exact","exact"),tuple(s for _,s in entries))
        self.assertEqual(set(),unresolved)
        self.active.identity=(12,34)
        room=Mock()
        with patch.object(self.active,"_named_search",return_value=(frame,edit,entries)):
            for open_only in (False,True):
                with self.assertRaisesRegex(DesktopError,"room_ambiguous"):
                    self.active.existing_result(name,open_only=open_only)
            room._native_direct_search.assert_not_called()
        # A conflicting independently read title also blocks the candidate.
        named["title_labels"]=[[20,1],[21,2]]
        conflict=_filtered_list_observation(named,name)
        self.assertEqual(("exact","unknown"),tuple(state for _,state in conflict))
        self.assertIsNone(self.active.existing_result(name,(frame,edit,conflict),open_only=True))
        # A different full first field containing the target only in preview
        # cannot become a candidate. Revalidation still binds the exact result.
        named.pop("title_labels")
        named["names"][1]["name"]=f"다른 방, {name}, 어제"
        distinct=_filtered_list_observation(named,name)
        with patch.object(self.active,"_named_search",return_value=(frame,edit,distinct)):
            selected=self.active.existing_result(name,open_only=True)
            self.assertEqual(target,_uia_result_choice(selected))
            self.assertEqual(target,_uia_result_choice(self.active.verify_query(
                room,name,recover=False,list_proof=selected["_query_list_proof"])))

    def test_open_only_exact_with_genuinely_unread_second_result_revalidates(self):
        from app.handler.hybrid_room import _uia_result_choice
        name="합성 친구"
        edit=[16,122,83,164,19,50004,0,1,0,0,48]
        target=[20,82,114,304,70,50007,0,1,0,0,0]
        other=[21,82,184,304,70,50007,0,1,0,0,0]
        frame={"bounds":list(self.geo),"rows":[edit,target,other]}
        named={**frame,"_native_view":"chats","names":[
            {"id":20,"status":"read","source":"uia_name_property","name":f"{name}, 미리보기, 어제"},
            {"id":21,"status":"unavailable","source":None,"name":None}]}
        unread=set()
        entries=_filtered_list_observation(named,name,unread_candidates=unread)
        self.assertEqual(("exact","unknown"),tuple(s for _,s in entries))
        self.assertEqual(len(unread),1)
        frame["_provider_unread_candidates"]=tuple(sorted(unread))
        self.active.identity=(12,34)
        room=Mock();room._native_read_search_value.return_value="unavailable"
        before=(self.geo,tuple(((82,114+70*i,304,70,50007),"different" if i<7 else "unknown") for i in range(9)))
        with patch.object(self.active,"_named_search",return_value=(frame,edit,entries)):
            self.assertIsNone(self.active.existing_result(name))
            self.assertFalse(_fresh_filtered_list(before[1],entries))
            selected=self.active.verify_query(room,name,recover=False,before=before,allow_existing_result=True,open_only=True)
            proof=selected["_query_list_proof"]
            self.assertTrue(proof.existing)
            self.assertEqual(proof.unread_candidates,tuple(sorted(unread)))
            self.assertEqual(target,_uia_result_choice(selected))
            self.assertEqual(target,_uia_result_choice(self.active.verify_query(room,name,recover=False,list_proof=proof)))
            room._native_direct_search.assert_not_called()
        # Same list geometry but changed provider state does not keep the receipt.
        changed={**frame,"_provider_unread_candidates":((tuple(other[1:6]),"empty","uia_current_name",()),)}
        with patch.object(self.active,"_named_search",return_value=(changed,edit,entries)):
            with self.assertRaisesRegex(DesktopError,"search_query_changed"):
                self.active.verify_query(room,name,recover=False,list_proof=proof)
        # The originally unread row later revealing the same exact title blocks.
        duplicate=((tuple(target[1:6]),"exact"),(tuple(other[1:6]),"exact"))
        with patch.object(self.active,"_named_search",return_value=(frame,edit,duplicate)):
            with self.assertRaisesRegex(DesktopError,"search_query_changed"):
                self.active.verify_query(room,name,recover=False,list_proof=proof)

    def test_fresh_filter_is_not_an_ack_and_cannot_be_manufactured_by_resize(self):
        edit=[16,122,83,164,19,50004,0,1,0,0,48]
        target=[20,82,114,304,70,50007,0,1,0,0,0]
        other=[21,82,184,304,70,50007,0,1,0,0,0]
        frame={"bounds":list(self.geo),"rows":[edit,target]}
        named={**frame,"_native_view":"chats","names":[
            {"id":20,"status":"read","source":"uia_current_name","name":"나와의 채팅, ㅁㅅㅋㅋ"}]}
        with patch.dict("os.environ",{"KAKAO_WEB_AUTO_SELF_CHAT_NAME":"ㅁㅅㅋㅋ"}):
            after=_filtered_list_observation(named,"ㅁㅅㅋㅋ")
        before=((tuple(target[1:6]),"different"),(tuple(other[1:6]),"unknown"))
        self.assertTrue(_fresh_filtered_list(before,after))
        self.assertFalse(_fresh_filtered_list(after,after))
        self.assertFalse(_fresh_filtered_list(None,after))
        self.assertFalse(_fresh_filtered_list(((tuple(target[1:6]),"unknown"),),after))
        with self.assertRaisesRegex(DesktopError,"room_ambiguous"):
            _fresh_filtered_list(before,after+((tuple(other[1:6]),"exact"),))
        room=Mock();room._native_read_search_value.return_value="unavailable"
        self.active.identity=(12,34)
        with patch.object(self.active,"_search_observation",return_value=(frame,edit)), \
             patch.object(self.active,"_named_search",return_value=(frame,edit,after)), patch.object(self.active,"repaint") as resize:
            result=self.active.verify_query(room,"ㅁㅅㅋㅋ",recover=False,before=(self.geo,before))
            proof=result["_query_list_proof"]
            self.assertEqual(dict(after),result["_open_result_names"])
            self.assertIs(result,self.active.verify_query(room,"ㅁㅅㅋㅋ",recover=False,list_proof=proof))
            resize.assert_not_called()
            room._native_direct_search.assert_not_called()
            with self.assertRaisesRegex(DesktopError,"navigation_uia_unavailable"):
                self.active.verify_query(room,"ㅁㅅㅋㅋ",recover=False,before=((0,0,1280,800),before))
        with patch.object(self.active,"_search_observation",return_value=(frame,edit)), \
             patch.object(self.active,"_named_search",return_value=(frame,edit,before)):
            with self.assertRaisesRegex(DesktopError,"search_query_changed"):
                self.active.verify_query(room,"ㅁㅅㅋㅋ",recover=False,list_proof=proof)

    def test_single_name_capture_verifies_navis_without_old_tree_geometry(self):
        name="권형주(나비스)"
        edit=[16,122,83,164,19,50004,0,1,0,0,48]
        result=[20,82,114,304,70,50007,0,1,0,0,0]
        named={"bounds":list(self.geo),"rows":[edit,result],"_native_view":"chats","names":[
            {"id":20,"status":"read","source":"uia_current_name",
             "name":"권형주(나비스), 뭐 말할수가 읍네, 오전 6:56"}]}
        old=(((88,150,300,68,50007),"different"),((88,218,300,68,50007),"unknown"))
        room=Mock();room._native_read_search_value.return_value="unavailable"
        self.active.identity=(12,34)
        with patch.object(self.active,"snapshot_names",return_value=named) as capture, \
             patch.object(self.active,"_search_observation",side_effect=AssertionError("old tree joined")):
            data=self.active.verify_query(room,name,recover=False,before=((0,0,380,600),old))
            self.assertEqual({tuple(result[1:6]):"exact"},data["_open_result_names"])
            self.assertNotIn("names",data)
            capture.assert_called_once()
            self.assertFalse(data["_query_list_proof"].existing)
            self.assertEqual(self.geo,data["_query_list_proof"].geometry)

    def test_name_scan_exit92_is_read_only_unavailable_after_exact_guard(self):
        with patch("app.uia.automatic_navigation._run",side_effect=DesktopCommandError("private",kind="exit",returncode=92)), \
             patch.object(self.active,"guard") as guard:
            self.assertIsNone(self.active._named_search("검수"))
            self.assertGreaterEqual(guard.call_count,2)
            with self.assertRaisesRegex(DesktopError,"navigation_native_probe_failed"):
                self.active.snapshot("검수")

    def test_missing_value_same_list_is_never_proof_or_retyped(self):
        edit=[16,122,83,164,19,50004,0,1,0,0,48]
        frame={}
        before=(((82,114,304,70,50007),"exact"),)
        room=Mock();room._native_read_search_value.return_value="unavailable"
        self.active.identity=(12,34)
        with patch.object(self.active,"_named_search",return_value=(frame,edit,before)) as observe, \
             patch.object(self.active,"_search_observation") as obsolete, patch.object(self.active,"repaint") as resize, \
             patch.object(self.active,"refresh_query_tabs") as refresh, \
             patch("app.uia.automatic_navigation.time.sleep"):
            with self.assertRaisesRegex(DesktopError,"navigation_uia_unavailable"):
                self.active.verify_query(room,"ㅁㅅㅋㅋ",before=(self.geo,before))
            self.assertEqual(3,observe.call_count)
            refresh.assert_called_once()
            resize.assert_not_called()
            room._native_direct_search.assert_not_called()

    def test_query_refresh_requires_verified_roundtrip_and_never_types(self):
        with patch.object(self.active,"view",return_value="chats"), \
             patch.object(self.active,"ensure_tab",side_effect=[1,1]) as tabs, \
             patch("app.uia.automatic_navigation.time.sleep"):
            self.active.refresh_query_tabs()
        self.assertEqual([("friends",),("chats",)],[c.args for c in tabs.call_args_list])
        self.control.press.assert_not_called()
        with patch.object(self.active,"view",return_value="chats"), \
             patch.object(self.active,"ensure_tab",return_value=0) as tabs:
            with self.assertRaisesRegex(DesktopError,"tab_native_transition_unconfirmed"):
                self.active.refresh_query_tabs()
        tabs.assert_called_once_with("friends")
        with patch.object(self.active,"view",return_value="friends"), \
             patch.object(self.active,"ensure_tab") as tabs:
            with self.assertRaisesRegex(DesktopError,"chat_view_unverified"):
                self.active.refresh_query_tabs()
        tabs.assert_not_called()

    def test_direct_input_stale_result_refreshes_tabs_then_exact_name_without_retyping(self):
        name="내사랑🩷"
        edit=[16,122,83,164,19,50004,0,1,0,0,48]
        rows=[[20+i,82,114+i*70,304,70,50007,0,1,0,0,0] for i in range(7)]
        data={"bounds":list(self.geo),"rows":[edit,*rows]}
        result_data={"bounds":list(self.geo),"rows":[edit,rows[0]]}
        before=(self.geo,tuple((tuple(row[1:6]),"different") for row in rows))
        stale=((tuple(rows[0][1:6]),"different"),)
        exact=((tuple(rows[0][1:6]),"exact"),)
        self.active.identity=(12,34)
        room=Mock();room._native_read_search_value.return_value="unavailable"
        room._native_direct_search.return_value=False
        events=[]
        def write(*_):
            events.append("keys")
            return False
        room._native_direct_search.side_effect=write
        snapshots=iter([(result_data,edit,stale),(result_data,edit,exact)])
        def observe(*_):
            events.append("name_read")
            return next(snapshots)
        with patch.object(self.active,"search_edit",return_value=(data,edit)), \
             patch.object(self.active,"_search_observation",return_value=(data,edit)), \
             patch("app.uia.accessibility_navigation._search_edits",return_value=[edit]), \
             patch("app.uia.accessibility_navigation._keyboard_search_edit",return_value=edit), \
             patch.object(self.active,"_request_search_focus",side_effect=lambda:events.append("focus")), \
             patch.object(self.active,"_baseline",return_value=before), \
             patch.object(self.active,"_named_search",side_effect=observe), \
             patch.object(self.active,"refresh_query_tabs",side_effect=lambda:events.append("refresh")) as refresh, \
             patch.object(self.active,"repaint") as resize, patch("app.uia.automatic_navigation.time.sleep"):
            result=self.active.query(room,name)
        self.assertEqual(["focus","keys","name_read","refresh","name_read"],events)
        self.assertEqual(dict(exact),result["_open_result_names"])
        self.assertEqual("내사랑",result["_query_list_proof"].search_text)
        self.assertEqual(name,result["_query_list_proof"].name)
        room._native_direct_search.assert_called_once_with(self.shell,data,edit,"내사랑",self.authorize)
        refresh.assert_called_once()
        resize.assert_not_called()

    def test_only_one_tab_refresh_and_at_most_three_postwrite_observations(self):
        edit=[16,122,83,164,19,50004,0,1,0,0,48]
        key=(82,114,304,70,50007)
        before=(self.geo,((key,"different"),))
        unknown=({},edit,((key,"unknown"),))
        self.active.identity=(12,34)
        room=Mock();room._native_read_search_value.return_value="unavailable"
        with patch.object(self.active,"_named_search",side_effect=[None,unknown,None]) as read, \
             patch.object(self.active,"refresh_query_tabs") as refresh, \
             patch.object(self.active,"repaint") as resize, patch("app.uia.automatic_navigation.time.sleep"):
            with self.assertRaisesRegex(DesktopError,"navigation_uia_unavailable"):
                self.active.verify_query(room,"검수",before=before)
        self.assertEqual(3,read.call_count)
        refresh.assert_called_once()
        resize.assert_called_once()
        room._native_direct_search.assert_not_called()

    def test_observed_four_row_family_search_has_ambiguous_literal_matches(self):
        from app.handler.hybrid_room import _uia_result_choice
        name="합성 가족"
        edit=[16,122,83,164,19,50004,0,1,0,0,48]
        rows=[[20+i,82,114+70*i,304,70,50007,0,1,0,0,0] for i in range(4)]
        texts=(f"{name}, 새로운 메시지 1개, 미리보기, 오후 8:30",
               f"{name}, 친구, 미리보기, 3명",
               f"{name}, 친구, 다른 친구, 미리보기, 26. 12. 21.",
               f"{name}, 친구, 다른 친구, 동료, 미리보기, 26. 12. 21.")
        frame={"bounds":list(self.geo),"rows":[edit,*rows]}
        named={**frame,"_native_view":"chats","names":[{"id":r[0],"status":"read","source":"uia_current_name","name":n}
                                                   for r,n in zip(rows,texts)]}
        unresolved=set()
        entries=_filtered_list_observation(named,name,unresolved_composites=unresolved)
        self.assertEqual(("exact",)*4,tuple(state for _,state in entries))
        self.assertEqual(unresolved,set())
        self.active.identity=(12,34)
        with patch.object(self.active,"_named_search",return_value=(frame,edit,entries)):
            with self.assertRaisesRegex(DesktopError,"room_ambiguous"):
                self.active.existing_result(name,open_only=True)

    def test_stale_caret_is_refocused_once_and_loss_after_baseline_blocks_keys(self):
        edit=[16,122,83,164,19,50004,0,1,0,0,48]
        frame={"bounds":list(self.geo),"rows":[edit]}
        room=Mock();room._native_read_search_value.return_value="unavailable"
        with patch.object(self.active,"search_edit",return_value=(frame,edit)), \
             patch.object(self.active,"view",return_value="chats"), \
             patch.object(self.active,"_search_observation",side_effect=[(frame,edit),(frame,None),(frame,None),(frame,None)]), \
             patch("app.uia.accessibility_navigation._search_edits",return_value=[edit]), \
             patch("app.uia.accessibility_navigation._keyboard_search_edit",return_value=edit), \
             patch.object(self.active,"_baseline",return_value=(self.geo,None)), \
             patch.object(self.active,"snapshot_names",return_value={**frame,"_native_view":"chats"}), \
             patch("app.uia.automatic_navigation.native_control.main_search_shortcut",return_value=ControlReceipt("shortcut_sent",True)) as native, \
             patch("app.uia.automatic_navigation._run") as coordinate, \
             patch.object(self.active,"repaint") as resize, patch("app.uia.automatic_navigation.time.sleep"):
            with self.assertRaisesRegex(DesktopError,"search_focus_unverified"):
                self.active.query(room,"검수")
        self.assertEqual(native.call_count,1)
        self.assertEqual(native.call_args.args[:2],(self.shell.id,(122,83,286,102)))
        coordinate.assert_not_called();resize.assert_not_called()
        room._native_direct_search.assert_not_called()
        self.assertFalse(self.active.query_input_attempted)

    def test_automatic_focus_resize_and_one_reassertion_only_if_caret_missing(self):
        edit=[16,122,83,164,19,50004,0,1,0,0,48]
        frame={"bounds":list(self.geo),"rows":[edit]}
        room=Mock(); room._native_read_search_value.return_value="unavailable"
        events=[]
        with patch.object(self.active,"search_edit",return_value=(frame,edit)), \
             patch.object(self.active,"view",return_value="chats"), \
             patch.object(self.active,"_search_observation",return_value=(frame,edit)) as observed, \
             patch("app.uia.accessibility_navigation._search_edits",return_value=[edit]), \
             patch("app.uia.accessibility_navigation._keyboard_search_edit",side_effect=[None,None,edit,edit]), \
             patch.object(self.active,"_baseline",return_value=(self.geo,None)), \
             patch.object(self.active,"snapshot_names",return_value={**frame,"_native_view":"chats"}), \
             patch("app.uia.automatic_navigation.native_control.main_search_shortcut",return_value=ControlReceipt("shortcut_sent",True)) as native, \
             patch.object(self.active,"repaint",side_effect=lambda:events.append("resize")) as resize, \
             patch.object(self.active,"verify_query",return_value=frame), \
             patch("app.uia.automatic_navigation.time.sleep"):
            native.side_effect=lambda *_:events.append("shortcut") or ControlReceipt("shortcut_sent",True)
            room._native_direct_search.side_effect=lambda *a: events.append("keys") or "sent"
            self.assertIs(frame,self.active.query(room,"검수"))
        self.assertEqual(["shortcut","resize","shortcut","keys"],events)
        self.assertEqual(4,observed.call_count)
        resize.assert_called_once()
        room._native_direct_search.assert_called_once()

    def test_automatic_focus_never_reasserts_when_resize_restores_caret(self):
        edit=[16,122,83,164,19,50004,0,1,0,0,48]
        frame={"bounds":list(self.geo),"rows":[edit]}
        room=Mock();room._native_read_search_value.return_value="unavailable"
        with patch.object(self.active,"search_edit",return_value=(frame,edit)), \
             patch.object(self.active,"view",return_value="chats"), \
             patch.object(self.active,"_search_observation",return_value=(frame,edit)), \
             patch("app.uia.accessibility_navigation._search_edits",return_value=[edit]), \
             patch("app.uia.accessibility_navigation._keyboard_search_edit",side_effect=[None,edit,edit]), \
             patch.object(self.active,"_baseline",return_value=(self.geo,None)), \
             patch.object(self.active,"snapshot_names",return_value={**frame,"_native_view":"chats"}), \
             patch("app.uia.automatic_navigation.native_control.main_search_shortcut",return_value=ControlReceipt("shortcut_sent",True)) as native, \
             patch.object(self.active,"repaint") as resize, \
             patch.object(self.active,"verify_query",return_value=frame), \
             patch("app.uia.automatic_navigation.time.sleep"):
            self.assertIs(frame,self.active.query(room,"검수"))
        self.assertEqual(native.call_count,1)
        self.assertEqual(native.call_args.args[:2],(self.shell.id,(122,83,286,102)))
        resize.assert_called_once()
        room._native_direct_search.assert_called_once()

    def test_missing_search_focus_only_three_reads_no_second_shortcut_or_resize(self):
        read=Mock(return_value=None)
        with patch.object(self.active,"view",return_value="chats"), \
             patch.object(self.active,"snapshot_names",return_value={"bounds":list(self.geo),"rows":[],"_native_view":"chats"}), \
             patch("app.uia.automatic_navigation.native_control.main_search_shortcut",return_value=ControlReceipt("shortcut_sent",True)) as native, \
             patch.object(self.active,"repaint") as resize, patch("app.uia.automatic_navigation.time.sleep"):
            self.active._request_search_focus()
            with self.assertRaisesRegex(DesktopError,"search_focus_unverified"):
                self.active._read_focused_search(read)
            with self.assertRaisesRegex(DesktopError,"search_focus_unverified"):
                self.active._request_search_focus()
        self.assertEqual(3,read.call_count)
        self.assertEqual(native.call_count,1)
        self.assertEqual(native.call_args.args[:2],(self.shell.id,None))
        resize.assert_not_called()

    def test_closed_named_button_receipt_is_one_action_not_verified_edit(self):
        frame={"bounds":list(self.geo),"rows":[],"_native_view":"chats"}
        with patch.object(self.active,"view",return_value="chats"), \
                patch.object(self.active,"snapshot_names",return_value=frame), \
                patch("app.uia.automatic_navigation.native_control.main_search_shortcut",
                      return_value=ControlReceipt("search_button_invoked",True)) as native, \
                patch("app.uia.automatic_navigation.time.sleep"),patch.object(self.active,"repaint") as repaint:
            self.active._request_search_focus()
            with self.assertRaisesRegex(DesktopError,"search_focus_unverified"):
                self.active._request_search_focus()
            native.assert_called_once()
            self.assertIsNone(native.call_args.args[1])
            repaint.assert_not_called()
            self.assertFalse(self.active.query_input_attempted)

    def test_named_button_receipt_cannot_authorize_existing_edit_refocus(self):
        edit=[16,122,83,164,19,50004,0,1,0,0,48]
        frame={"bounds":list(self.geo),"rows":[edit],"_native_view":"chats"}
        with patch.object(self.active,"view",return_value="chats"), \
                patch.object(self.active,"snapshot_names",return_value=frame), \
                patch("app.uia.automatic_navigation.native_control.main_search_shortcut",
                      return_value=ControlReceipt("search_button_invoked",True)) as native, \
                patch("app.uia.automatic_navigation.time.sleep"):
            with self.assertRaisesRegex(DesktopError,"search_focus_unverified"):
                self.active._request_search_focus()
            native.assert_called_once()
            self.assertIsNotNone(native.call_args.args[1])

    def test_search_button_point_public_exact_candidate_and_x11_owner(self):
        from app.desktop.native_control import SearchButtonPoint
        proposal=SearchButtonPoint((290,50),(274,34,306,66))
        frame={"bounds":list(self.geo),"rows":[[16,274,34,32,32,50000,0,1,0,0,48]],
               "_native_view":"chats","name_scope":"signed_in_main",
               "names":[{"id":16,"status":"read","source":"uia_current_name","name":"통합검색 Ctrl+F"}],
               "actionable":[{"kind":"search_button","id":16}]}
        with patch.object(self.active,"snapshot_names",return_value=frame), \
                patch("app.uia.automatic_navigation._pointer_path",
                      side_effect=[((0,0),(1,)),((0,0),(1,)),((290,50),(1,self.shell.id)),((290,50),(1,self.shell.id))]), \
                patch("app.uia.automatic_navigation._run") as move:
            self.active._approve_search_button_point(proposal)
        move.assert_called_once_with("xdotool","mousemove","290","50",timeout=1)

    def test_search_button_point_ambiguous_missing_or_foreign_aborts_no_click(self):
        from app.desktop.native_control import SearchButtonPoint
        proposal=SearchButtonPoint((290,50),(274,34,306,66))
        good={"bounds":list(self.geo),"rows":[[16,274,34,32,32,50000,0,1,0,0,48]],
              "_native_view":"chats","name_scope":"signed_in_main",
              "names":[{"id":16,"status":"read","source":"uia_current_name","name":"검색"}],
              "actionable":[{"kind":"search_button","id":16}]}
        for frame in ({**good,"actionable":[]},
                      {**good,"actionable":[{"kind":"search_button","id":16},{"kind":"search_button","id":17}]},
                      {**good,"names":[{"id":16,"status":"read","source":"uia_current_name","name":"새 채팅"}]},
                      {**good,"names":[{"id":16,"status":"read","source":"uia_current_name","name":"통합검색"}]},
                      {**good,"rows":[[16,275,34,32,32,50000,0,1,0,0,48]]}):
            with patch.object(self.active,"snapshot_names",return_value=frame), \
                    patch("app.uia.automatic_navigation.settle_pointer") as move:
                with self.assertRaises(DesktopError):
                    self.active._approve_search_button_point(proposal)
                move.assert_not_called()
        with patch.object(self.active,"snapshot_names",return_value=good), \
                patch("app.uia.automatic_navigation.settle_pointer",return_value="owner"), \
                patch("app.uia.automatic_navigation.confirm_pointer") as confirm:
            with self.assertRaisesRegex(DesktopError,"navigation_pointer_unverified"):
                self.active._approve_search_button_point(proposal)
            confirm.assert_not_called()

    def test_search_shortcut_uses_aligned_viewport_origin_for_native_rect(self):
        edit=[16,122,83,164,19,50004,0,1,0,0,48]
        frame={"bounds":[8,10,390,630],"rows":[edit],"_native_view":"chats"}
        with patch.object(self.active,"view",return_value="chats"), \
             patch.object(self.active,"snapshot_names",return_value=frame), \
             patch("app.uia.automatic_navigation.native_control.main_search_shortcut",
                   return_value=ControlReceipt("shortcut_sent",True)) as native, \
             patch("app.uia.automatic_navigation.time.sleep"):
            self.active._request_search_focus()
            self.assertEqual(native.call_args.args[:2],(123,(130,93,294,112)))

    def test_native_search_shortcut_uncertain_never_repeats_or_writes(self):
        empty={"bounds":list(self.geo),"rows":[],"_native_view":"chats"}
        with patch.object(self.active,"view",return_value="chats"), \
             patch.object(self.active,"snapshot_names",return_value=empty), \
             patch("app.uia.automatic_navigation.native_control.main_search_shortcut",
                   return_value=ControlReceipt("dispatch_unconfirmed",True)) as native, \
             patch("app.uia.automatic_navigation._run") as legacy:
            for _ in range(2):
                with self.assertRaisesRegex(DesktopError,"search_focus_unverified"):
                    self.active._request_search_focus()
            native.assert_called_once()
            legacy.assert_not_called()
        self.assertTrue(self.active.search_shortcut_used)
        self.assertFalse(self.active.query_input_attempted)

    def test_postwrite_stale_value_can_refresh_but_blocked_or_duplicate_never_does(self):
        edit=[16,122,83,164,19,50004,0,1,0,0,48]
        key=(82,114,304,70,50007)
        before=(self.geo,((key,"different"),))
        self.active.identity=(12,34)
        room=Mock();room._native_read_search_value.side_effect=["mismatch","unavailable"]
        with patch.object(self.active,"_named_search",side_effect=[({},edit,before[1]),({},edit,((key,"exact"),))]), \
             patch.object(self.active,"refresh_query_tabs") as refresh, patch("app.uia.automatic_navigation.time.sleep"):
            result=self.active.verify_query(room,"검수",before=before)
        self.assertEqual("exact",result["_open_result_names"][key]);refresh.assert_called_once()
        for verdict,entries,code in [("blocked",before[1],"search_text_unverified"),
            ("unavailable",((key,"exact"),((82,184,304,70,50007),"exact")),"room_ambiguous")]:
            room._native_read_search_value.side_effect=None
            room._native_read_search_value.return_value=verdict
            with patch.object(self.active,"_named_search",return_value=({},edit,entries)), \
                 patch.object(self.active,"refresh_query_tabs") as refresh, \
                 patch.object(self.active,"repaint") as resize:
                with self.assertRaisesRegex(DesktopError,code):
                    self.active.verify_query(room,"검수",before=before)
            refresh.assert_not_called();resize.assert_not_called()
        room._native_direct_search.assert_not_called()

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

    def test_same_edit_paint_discriminates_text_band_change_from_caret_and_resize(self):
        # 픽셀 차이는 이전 그림과의 차이일 뿐 텍스트의 의미·정확성을 제공하지 않는다.
        old=Image.new("RGB",(164,24),"white")
        ImageDraw.Draw(old).rectangle((6,7,24,14),fill=(0,0,0))
        before=EditPaint((122,83,164,24),old,None)
        caret=old.copy()
        ImageDraw.Draw(caret).rectangle((26,6,27,18),fill=(0,0,0))
        self.assertEqual(compare_edit_paint(before,EditPaint(before.rect,caret,(26,6,28,19))),"unchanged")
        moved=old.copy()
        ImageDraw.Draw(moved).rectangle((36,7,57,14),fill=(0,0,0))
        self.assertEqual(compare_edit_paint(before,EditPaint(before.rect,moved,None)),"pixels_changed")
        self.assertEqual(compare_edit_paint(before,EditPaint((30,83,164,24),moved,None)),"geometry_changed")
        self.assertEqual(compare_edit_paint(before,EditPaint(before.rect,Image.new("RGB",old.size,"white"),None)),"blank")
        self.assertEqual(compare_edit_paint(before,None),"capture_unavailable")

    def test_search_paint_crop_uses_fresh_scoped_same_window_coordinates(self):
        row=[3,122,83,164,24,50004,0,1,0,0,48]
        data={"_native_shell":self.shell,"_native_identity":(12,34),"_native_geometry":self.geo,
              "_native_view":"chats","bounds":self.geo,"rows":[row],"_native_search_caret":[3,124,89,2,16]}
        self.active.identity=(12,34)
        im=Image.new("RGB",self.geo[2:],"white")
        ImageDraw.Draw(im).rectangle((128,90,150,98),fill=(0,0,0))
        stream=BytesIO();im.save(stream,format="PNG")
        self.control.screenshot_png.return_value=stream.getvalue()
        capture=self.active._edit_paint(data,row)
        self.assertEqual(capture.rect,(122,83,164,24))
        self.assertEqual(capture.caret,(2,6,4,22))
        self.assertEqual(capture.image.getpixel((6,7)),(0,0,0))
        self.control.screenshot_png.assert_called_once_with(timeout=3)
        self.assertIsNone(self.active._edit_paint({**data,"_native_identity":(12,99)},row))
        self.control.screenshot_png.assert_called_once()

    def test_actual_search_only_rechecks_semantic_proof_after_stale_paint_and_never_retypes(self):
        edit=[3,122,83,164,24,50004,0,1,0,0,48]
        key=(82,114,304,70,50007)
        before=(self.geo,((key,"different"),))
        after=((key,"exact"),)
        data={"bounds":self.geo,"rows":[edit]}
        old=Image.new("RGB",(164,24),"white")
        ImageDraw.Draw(old).rectangle((6,5,20,14),fill="black")
        new=old.copy();ImageDraw.Draw(new).rectangle((32,5,45,15),fill="black")
        previous=EditPaint((122,83,164,24),old,None)
        painted=EditPaint(previous.rect,new,None)
        self.active.identity=(12,34)
        room=Mock();room._native_read_search_value.return_value="unavailable"
        room._native_direct_search.return_value=True
        # The first fresh filtered list is already exact; only the same
        # search Edit screenshot still describes the prior search.
        first={**data,"sample":1}
        second={**data,"sample":2}
        events=[]
        with patch.object(self.active,"search_edit",return_value=(data,edit)), \
             patch.object(self.active,"_search_observation",return_value=(data,edit)), \
             patch("app.uia.accessibility_navigation._search_edits",return_value=[edit]), \
             patch("app.uia.accessibility_navigation._keyboard_search_edit",return_value=edit), \
             patch.object(self.active,"_request_search_focus"),patch.object(self.active,"_baseline",return_value=before), \
             patch.object(self.active,"_named_search",side_effect=[(first,edit,after),(second,edit,after)]) as name_read, \
             patch.object(self.active,"_edit_paint",side_effect=[previous,previous,painted]) as captures, \
             patch.object(self.active,"refresh_query_tabs",side_effect=lambda:events.append("tab")) as refresh, \
             patch.object(self.active,"repaint") as resize,patch("app.uia.automatic_navigation.time.sleep"):
            result=self.active.query(room,"검수",observe_render=True)
        self.assertEqual(result["sample"],2)
        self.assertEqual(result["_search_render_state"],"pixels_changed")
        self.assertEqual(result["_open_result_names"],dict(after))
        self.assertEqual(name_read.call_count,2)
        self.assertEqual(captures.call_count,3)
        refresh.assert_called_once();resize.assert_not_called()
        room._native_direct_search.assert_called_once()

    def test_render_recovery_that_changes_query_cannot_reuse_old_semantic_receipt(self):
        edit=[3,122,83,164,24,50004,0,1,0,0,48]
        key=(82,114,304,70,50007)
        before=(self.geo,((key,"different"),))
        frame={"bounds":self.geo,"rows":[edit]}
        self.active.identity=(12,34)
        room=Mock();room._native_read_search_value.side_effect=["unavailable","mismatch"]
        with patch.object(self.active,"_named_search",side_effect=[(frame,edit,((key,"exact"),)),(frame,edit,before[1])]) as reads, \
             patch.object(self.active,"_paint_evidence",return_value="unchanged"), \
             patch.object(self.active,"refresh_query_tabs") as refresh,patch.object(self.active,"repaint") as resize, \
             patch("app.uia.automatic_navigation.time.sleep"):
            with self.assertRaisesRegex(DesktopError,"search_value_mismatch"):
                self.active.verify_query(room,"검수",before=before,render_before=object())
        self.assertEqual(reads.call_count,2)
        refresh.assert_called_once();resize.assert_not_called()
        room._native_direct_search.assert_not_called()

    def test_stale_paint_is_bounded_three_reads_and_reports_third_current_tree(self):
        edit=[3,122,83,164,24,50004,0,1,0,0,48]
        key=(82,114,304,70,50007)
        before=(self.geo,((key,"different"),))
        self.active.identity=(12,34)
        room=Mock();room._native_read_search_value.return_value="unavailable"
        frames=[({"sample":i},edit,((key,"exact"),)) for i in range(3)]
        with patch.object(self.active,"_named_search",side_effect=frames) as reads, \
             patch.object(self.active,"_paint_evidence",return_value="unchanged") as paint, \
             patch.object(self.active,"refresh_query_tabs") as refresh,patch.object(self.active,"repaint") as resize, \
             patch("app.uia.automatic_navigation.time.sleep"):
            result=self.active.verify_query(room,"검수",before=before,render_before=object())
        self.assertEqual((result["sample"],result["_search_render_state"]),(2,"unchanged"))
        self.assertEqual((reads.call_count,paint.call_count),(3,3))
        refresh.assert_called_once();resize.assert_called_once()
        room._native_direct_search.assert_not_called()
