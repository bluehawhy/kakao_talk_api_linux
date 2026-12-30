"""Registered recent-row selection uses one real native gesture, never X11 replay."""
from dataclasses import replace
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from app.handler import hybrid_room as h
from app.handler.app_rooms import project
from app.handler.closed_room_target import Shell
from app.handler.internal_draft import Focus
from app.handler.named_chat import NamedChatError
from app.uia import favorite_search as f
from app.uia.automatic_navigation import ActiveMain, _filtered_list_observation
from tests.handler.test_app_rooms import frame


class NativeRecentRowTests(unittest.TestCase):
    def fixture(self,labels=("Alpha, synthetic preview, now","Beta, synthetic preview, yesterday"),*,composite=True):
        shell=Shell(42,20,"5","카카오톡",400,640)
        geometry=(440,80,400,640)
        with patch("app.uia.automatic_navigation._geometry",return_value=geometry):
            active=ActiveMain(shell,Mock(),Mock())
        active.identity=(100,200)
        data={**frame(labels), "bounds":list(geometry),"name_scope":"signed_in_main",
              "_native_shell":shell,"_native_identity":active.identity,"_native_geometry":geometry}
        entry=project(data)[0]
        entries=_filtered_list_observation(data,entry.name)
        options={"recent_panel":True}
        if composite: options["recent_target"]=(entry.geometry,entry.label)
        selected=active.existing_result(entry.name,(data,ActiveMain._structural_search_edit(data,recent=True),entries),**options)
        self.assertIsNotNone(selected)
        row=h._uia_result_choice(selected)
        selected["_uia_exact_result"]=tuple(row[1:6])
        return shell,selected,row,entry

    def test_registered_recent_opens_with_exact_native_mouse_and_foreground_proof(self):
        shell,data,row,entry=self.fixture()
        choice=Focus(85,85,entry.name,shell.pid,shell.process_start)
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        guard=Mock(); authorize=Mock()
        child=Mock(); child.stdin.write.return_value=1
        with patch.object(h,"_unique_candidate",side_effect=h.RoomTargetError("room_not_found")), \
             patch.object(h,"verified_new_foreground",return_value=choice) as verify, \
             patch.object(room,"_guard_shell"),patch.object(room,"_guard_room") as check, \
             patch.object(room,"_click_verified_result") as x11, \
             patch.object(f.subprocess,"Popen",return_value=child) as native, \
             patch.object(f,"_line",side_effect=["ready","favorite_search_open_double_click_dispatched"]):
            self.assertEqual(room.select_open(shell,data,row,entry.name,authorize=authorize,selection_guard=guard),choice)
        argv=native.call_args.args[0]
        self.assertEqual(argv[2:4],["recent_row_open","채팅"])
        self.assertTrue(argv[-1].startswith("510,150,810,175;510,190,810,250,50007;"))
        for name in data["names"]:
            self.assertNotIn(name["name"],argv[-1])
            self.assertIn(f._row_digest(name["name"]),argv[-1])
        self.assertEqual(argv[-1].split(";")[-1].count("|"),1)
        native.assert_called_once();child.stdin.write.assert_called_once_with(b"1")
        verify.assert_called_once_with(entry.name);check.assert_called_once_with(choice,authorize)
        self.assertEqual(guard.call_count,2)
        x11.assert_not_called()
        room.desktop.click_positioned.assert_not_called()

    def test_counted_recent_requires_exact_full_window_title(self):
        title="Synthetic A, Synthetic B, Synthetic C"
        shell,data,row,entry=self.fixture((title+", 4명, synthetic preview, now",
                                           "Other, preview, now"))
        self.assertEqual(entry.name,title)
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        exact=Focus(85,85,title,shell.pid,shell.process_start)
        with patch.object(h,"_unique_candidate",side_effect=h.RoomTargetError("room_not_found")), \
             patch.object(h,"verified_new_foreground",return_value=exact) as verify, \
             patch.object(room,"_guard_shell"),patch.object(room,"_guard_room"), \
             patch.object(f,"dispatch_recent_open") as dispatch:
            self.assertEqual(room.select_open(shell,data,row,title,authorize=Mock(),selection_guard=Mock()),exact)
            verify.assert_called_once_with(title)
            dispatch.assert_called_once()
        with patch.object(f,"dispatch_recent_open") as dispatch:
            with self.assertRaisesRegex(NamedChatError,"hybrid_result_unverified"):
                room.select_open(shell,data,row,"Synthetic A",authorize=Mock(),selection_guard=Mock())
            dispatch.assert_not_called()

    def test_counted_recent_never_accepts_first_fragment_as_native_room(self):
        title="Synthetic A, Synthetic B, Synthetic C"
        shell,data,row,entry=self.fixture((title+", 4명, synthetic preview, now",
                                           "Other, preview, now"))
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        wrong=Focus(85,85,"Synthetic A",shell.pid,shell.process_start)
        with patch.object(h,"_unique_candidate",side_effect=h.RoomTargetError("room_not_found")), \
             patch.object(h,"verified_new_foreground",return_value=wrong), \
             patch.object(room,"_guard_shell"),patch.object(room,"_guard_room") as guard, \
             patch.object(f,"dispatch_recent_open") as dispatch, \
             self.assertRaisesRegex(NamedChatError,"hybrid_window_unverified"):
            room.select_open(shell,data,row,title,authorize=Mock(),selection_guard=Mock())
        dispatch.assert_called_once()
        guard.assert_not_called()

    def test_recent_open_single_and_legacy_noncomposite_receipts_still_require_all_hashes(self):
        shell,data,row,entry=self.fixture(("Alpha",),composite=False)
        self.assertIsNone(data["_query_list_proof"].recent_target)
        with patch.object(f,"_dispatch_native_row") as dispatch:
            f.dispatch_recent_open(shell,data,row,Mock())
        args=dispatch.call_args.args
        self.assertEqual(args[1:3],("recent_row_open","채팅"))
        fields=args[3].split(";")
        self.assertEqual(len(fields),4)
        self.assertEqual(fields[2],f._row_digest(entry.label))
        self.assertTrue(fields[3].endswith(","+fields[2]))

    def test_recent_invalid_context_and_unknown_duplicate_moved_or_nonempty_fail_before_launch(self):
        shell,data,row,entry=self.fixture()
        proof=data["_query_list_proof"]
        for modified in (
            {**data,"_native_identity":(101,200)},
            {**data,"_native_geometry":(440,81,400,640)},
            {**data,"_native_view":"friends"},
            {**data,"_query_list_proof":replace(proof,favorite_filtered=True)},
            {**data,"_query_list_proof":replace(proof,recent_panel=False)},
            {**data,"_query_list_proof":replace(proof,recent_target=(entry.geometry,"Alpha, changed"))},
            {**data,"_query_list_proof":replace(proof,entries=(proof.entries[0],(proof.entries[1][0],"exact")))},
            {**data,"_query_list_proof":replace(proof,entries=(proof.entries[0],(proof.entries[1][0],"unknown")))},
            {**data,"names":data["names"][:1]},
            {**data,"names":[data["names"][0],{**data["names"][1],"name":data["names"][0]["name"]}]},
            {**data,"rows":[[*data["rows"][0][:10],1024],*data["rows"][1:]]},
            {**data,"rows":[*data["rows"],[4,70,230,300,60,50007,0,0,0,0,0]]},
        ):
            with self.subTest(modified=tuple(modified)):
                with patch.object(f.subprocess,"Popen") as launch,self.assertRaises(f.SearchBlocked):
                    f.dispatch_recent_open(shell,modified,row,Mock())
                launch.assert_not_called()

    def test_native_preflight_and_post_ack_failures_no_x11_retry_or_foreground_claim(self):
        shell,data,row,entry=self.fixture()
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        for lines,acks in (
            (["favorite_search_query_unverified"],0),
            (["favorite_search_open_visible_rows_changed"],0),
            (["ready","favorite_search_open_visible_rows_changed"],1),
            (["ready","favorite_search_open_first_click_unconfirmed"],1),
        ):
            child=Mock();child.stdin.write.return_value=1
            with patch.object(h,"_unique_candidate",side_effect=h.RoomTargetError("room_not_found")), \
                 patch.object(h,"verified_new_foreground") as verify,patch.object(room,"_guard_shell"), \
                 patch.object(room,"_click_verified_result") as x11, \
                 patch.object(f.subprocess,"Popen",return_value=child) as native, \
                 patch.object(f,"_line",side_effect=lines),self.assertRaises(f.SearchBlocked):
                room.select_open(shell,data,row,entry.name,authorize=Mock(),selection_guard=Mock())
            native.assert_called_once()
            self.assertEqual(child.stdin.write.call_count,acks)
            x11.assert_not_called();verify.assert_not_called()
        room.desktop.click_positioned.assert_not_called()

    def test_recent_native_action_still_requires_current_selection_authority_and_exact_process(self):
        shell,data,row,entry=self.fixture()
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        with patch.object(f,"dispatch_recent_open") as dispatch:
            with self.assertRaisesRegex(NamedChatError,"hybrid_result_unverified"):
                room.select_open(shell,data,row,entry.name,authorize=Mock())
            with self.assertRaisesRegex(NamedChatError,"hybrid_result_unverified"):
                room.select_open(shell,data,row,"not the bound title",authorize=Mock(),selection_guard=Mock())
            dispatch.assert_not_called()
        child=Mock();child.stdin.write.return_value=1
        wrong=Focus(85,85,entry.name,999,"foreign")
        with patch.object(h,"_unique_candidate",side_effect=h.RoomTargetError("room_not_found")), \
             patch.object(h,"verified_new_foreground",return_value=wrong),patch.object(room,"_guard_shell"), \
             patch.object(room,"_guard_room") as checked,patch.object(f.subprocess,"Popen",return_value=child), \
             patch.object(f,"_line",side_effect=["ready","favorite_search_open_double_click_dispatched"]), \
             self.assertRaisesRegex(NamedChatError,"hybrid_window_unverified"):
            room.select_open(shell,data,row,entry.name,authorize=Mock(),selection_guard=Mock())
        child.stdin.write.assert_called_once_with(b"1");checked.assert_not_called()

    def test_recent_inventory_categorical_rejections_keep_public_failure_and_never_replay(self):
        shell,data,row,_=self.fixture()
        for category in sorted(f._RECENT_INVENTORY_REASONS):
            for preflight in (True,False):
                child=Mock();child.stdin.write.return_value=1
                lines=[category] if preflight else ["ready",category]
                with patch.object(f.subprocess,"Popen",return_value=child) as launch, \
                     patch.object(f,"_line",side_effect=lines),patch("builtins.print") as log, \
                     self.assertRaisesRegex(f.SearchBlocked,"favorite_search_visible_unverified"):
                    f.dispatch_recent_open(shell,data,row,Mock())
                launch.assert_called_once()
                self.assertEqual(child.stdin.write.call_count,0 if preflight else 1)
                log.assert_any_call("KAKAO_APP_RECENT_NATIVE",
                    "row_open_preflight_blocked ack 0" if preflight else "row_open_dispatched_unconfirmed ack 1",
                    category,flush=True)
            # Recent-only diagnostics cannot alter filtered favorites.
            self.assertEqual(f._native_row_reason("favorite_search_open",category,"fallback"),("fallback","fallback"))

    def test_native_mode_has_empty_filter_complete_witness_and_no_search_write(self):
        src=(Path(__file__).resolve().parents[2]/"native/kakao-accessibility.cpp").read_text()
        op=src.split("static int favorite_search_operation(",1)[1].split("static int act(",1)[0]
        for evidence in (
            'recent_open=!wcscmp(mode,L"recent_row_open")',
            'opening=recent_open || !wcscmp(mode,L"favorite_search_open")',
            'expected_filter=recent_open?L"":query',
            'row_limit=recent_open?16:12',
            'recent_open && wcscmp(query,L"채팅")',
            'recent_open && third==std::wstring::npos',
            'visible_witnesses.size()<(recent_open?1u:2u)',
            'favorite_recent_row_geometry(r,pane_rect)',
            'geometry==FavoriteRecentRowGeometry::not_visible',
            'geometry==FavoriteRecentRowGeometry::ambiguous',
            'recent_hidden(e.get(),offscreen)',
            'ordinary_name_member(c,e.get(),r,role,true)',
            'ordinary_name_member(c,item.get(),r,role,true)',
            '(!recent_open || is_selected_row(r,role))',
            'native_owned_point(c,result_title_point(r))',
            'WindowFromPoint(point)==host',
            'if(tail_seen)', 'item.first.bottom>tail_top',
            'if(actual_tail_seen)', 'item.first.bottom>actual_tail_top',
            'label_matches_digest(member_label.text.get(),witness->digest.c_str())',
            'if(!exact_value(expected_filter))',
            '!fresh_unique(false) || !exact_value(expected_filter) || !typed_input_idle()',
            'favorite_mouse_gesture(',
        ):
            self.assertIn(evidence,op)
        click=op.split('if(!pane)',1)[1].split('const auto gesture=',1)[0]
        self.assertNotIn('direct_unicode_keys(',click)
        self.assertNotIn('SetValue(',click)
        self.assertNotIn('SetFocus(',click)
