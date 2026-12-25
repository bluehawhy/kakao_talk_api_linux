"""Regression for the actual explicit Open workflow using scoped Name evidence."""
import unittest
from copy import deepcopy
from unittest.mock import Mock, patch
from app.handler import hybrid_room as h
from app.uia.automatic_navigation import ActiveMain, _filtered_list_observation
from .test_result_scope import fixture, png, updated


class ScopedOpenNamesTests(unittest.TestCase):
    def setUp(self):
        self.image,self.data=fixture()
        self.shell=h.Shell(42,9,"10","카카오톡",400,640)
        self.room=h.HybridRoom(desktop=Mock(),native=Mock())
        self.auth=Mock()
        self.target=self.data["rows"][3]
        # Both result rows are geometrically actionable but have no strict
        # UIA whole-Name equality, just as in the failing operational logs.
        self.target[8]=4
        self.target[10]=48|2048
        self.names=deepcopy(self.data)
        self.names["name_scope"]="signed_in_main"
        self.names["context_binding"]={"scope":"main","x11_window":42,
                                       "hwnd":71,"win32_pid":81,"foreground":True}
        self.names["names"]=[
            {"id":20,"status":"read","source":"uia_current_name",
             "name":"합성(친구), 비공개 합성 미리보기, 오전 6:56"},
            {"id":21,"status":"read","source":"legacy_iaccessible",
             "name":"합성 단체방, 합성(친구) 참여 메시지, 오전 7:05"}]
        self.names["actionable"]=[]
        self.enterContext(patch.object(self.room,"_guard_shell",return_value=(0,0,400,640)))
        self.read=self.enterContext(patch.object(h,"inspect",return_value=self.names))
        self.ocr=self.enterContext(patch.object(h,"_result_ocr_line",return_value=(None,"unread")))
        self.room.desktop.screenshot_png.return_value=png(self.image)
        self.enterContext(patch.object(h,"confirm_pointer",return_value=None))
        self.enterContext(patch("app.uia.automatic_navigation._geometry",return_value=(0,0,400,640)))
        def named(active,name):
            current=deepcopy(self.names)
            binding=current["context_binding"]
            if binding["x11_window"]!=active.shell.id:
                raise h.DesktopError("navigation_window_changed")
            active._check_identity((binding["hwnd"],binding["win32_pid"]))
            current.update(_native_view="chats",_native_shell=active.shell,
                           _native_geometry=active.geometry,_native_identity=active.identity)
            edits=[r for r in current["rows"] if r[5]==50004]
            entries=_filtered_list_observation(current,name)
            current.pop("names",None)
            current.pop("actionable",None)
            return current,edits[0],entries
        self.named=self.enterContext(patch.object(ActiveMain,"_named_search",autospec=True,side_effect=named))

    def evidence(self):
        return self.room._read_open_result_names(self.shell,self.data,"합성(친구)",self.auth)

    def test_direct_search_receipt_ack_is_not_value_proof_and_no_clipboard(self):
        edit=[16,122,83,164,19,50004,0,1,0,0,48]
        frame={**self.data,"_verified_native_chat":True}
        with patch.object(h.nav,"_keyboard_search_edit",return_value=edit), \
             patch.object(h,"_run",return_value=b"search_keys attempted sent") as native, \
             patch.object(h,"temporary_clipboard") as clipboard:
            self.assertIs(False,self.room._native_direct_search(self.shell,frame,edit,"합성",self.auth))
            native.assert_called_once_with("wine","/opt/kakao/kakao-accessibility.exe",
                "direct_search_keys","합성","122,83,286,102",timeout=15,expected_xid=42)
            clipboard.assert_not_called()
            native.return_value=b"search_keys prekey rejected"
            self.assertIsNone(self.room._native_direct_search(self.shell,frame,edit,"합성",self.auth))
            native.return_value=b"search_keys attempted uncertain"
            with self.assertRaisesRegex(h.NamedChatError,"search_text_unverified"):
                self.room._native_direct_search(self.shell,frame,edit,"합성",self.auth)
            self.assertEqual(3,native.call_count)
            clipboard.assert_not_called()

    def test_ui_name_result_selects_exact_title_without_ocr_or_raw_export(self):
        observed=self.evidence()
        self.read.assert_called_once_with(self.auth,self.room.desktop,include_names=True,
                                          native_context=True,scope="main",native_timeout=8)
        self.assertEqual(h._row(observed,"합성(친구)"),self.target)
        self.ocr.assert_not_called()
        self.assertNotIn("names",observed)
        self.assertNotIn("actionable",observed)
        self.assertNotIn("비공개 합성",str(observed))
        self.assertFalse(self.target[10]&65536)

    def test_explicit_open_uses_name_reader_and_existing_open_dispatch(self):
        with patch.object(self.room,"prepare_search",return_value=(self.shell,self.data,True)), \
             patch.object(self.room,"_park_exact_result",side_effect=lambda s,d,r,*a:(d,r)), \
             patch.object(self.room,"select_open",return_value="opened") as dispatch:
            self.assertEqual(self.room.open("합성(친구)",authorize=self.auth,recover_query_paint=True),"opened")
        dispatch.assert_called_once()
        selected=dispatch.call_args.args[2]
        self.assertEqual(selected,self.target)
        self.ocr.assert_not_called()
        self.room.desktop.press.assert_not_called()
        self.room.desktop.click_positioned.assert_not_called()

    def test_unknown_name_uses_local_ocr_and_remains_blocked_if_unread(self):
        self.names["names"][1].update(status="unavailable",source=None,name=None)
        observed=self.evidence()
        with self.assertRaisesRegex(h.NamedChatError,"hybrid_result_unverified"):
            h._row(observed,"합성(친구)")
        self.ocr.assert_called_once()

    def test_unowned_exact_name_is_not_click_permission(self):
        self.target[10]=2048
        self.names["rows"][3][10]=2048
        observed=self.evidence()
        self.assertEqual(observed["_open_result_names"][tuple(self.target[1:6])],"exact")
        with self.assertRaisesRegex(h.NamedChatError,"hybrid_result_unverified"):
            h._row(observed,"합성(친구)")
        self.ocr.assert_not_called()
        self.room.desktop.click_positioned.assert_not_called()

    def test_duplicate_name_or_unknown_composite_prevents_wrong_room(self):
        self.names["names"][1]["name"]="합성(친구), 다른 합성 내용, 오전 7:05"
        with self.assertRaisesRegex(h.NamedChatError,"room_ambiguous"):
            h._row(self.evidence(),"합성(친구)")
        # A comma-rich group composite now matches the same first literal
        # field too. It is a duplicate, not permission to choose one row.
        self.names["names"][1]["name"]="합성(친구), 다른 참가자, 내용, 오전 7:05"
        with self.assertRaisesRegex(h.NamedChatError,"room_ambiguous"):
            h._row(self.evidence(),"합성(친구)")
        self.names["names"][1].update(status="unavailable",source=None,name=None)
        with self.assertRaisesRegex(h.NamedChatError,"hybrid_result_unverified"):
            h._row(self.evidence(),"합성(친구)")
        self.room.desktop.click_positioned.assert_not_called()

    def test_foreign_window_or_changed_rows_never_supply_name_evidence(self):
        self.names["context_binding"]["x11_window"]=99
        self.assertNotIn("_open_result_names",self.evidence())
        self.names["context_binding"]["x11_window"]=42
        self.names["rows"][3][2]+=1
        self.assertNotIn("_open_result_names",self.evidence())

    def test_final_dispatch_requires_fresh_name_and_existing_native_hit(self):
        observed=self.evidence()
        self.read.reset_mock()
        self.read.side_effect=[self.data,self.names]
        guard=self.room._result_action_guard(self.shell,observed,self.target,self.auth,"합성(친구)")
        # True means existing _click_verified_result must reprove the Win32
        # row hit after this expensive final read. Not a click by itself.
        self.assertTrue(guard((158,136),final=True))
        self.assertEqual(self.read.call_count,2)
        self.room.desktop.click_positioned.assert_not_called()

    def test_final_name_change_blocks_before_click_even_with_same_pixels(self):
        observed=self.evidence()
        changed=deepcopy(self.names)
        changed["names"][0]["name"]="다른 사람, 합성 미리보기, 오전 6:56"
        self.read.side_effect=[self.data,changed]
        guard=self.room._result_action_guard(self.shell,observed,self.target,self.auth,"합성(친구)")
        with self.assertRaisesRegex(h.NamedChatError,"hybrid_result_unverified"):
            guard((158,136),final=True)
        self.room.desktop.click_positioned.assert_not_called()

    def test_uia_open_accepts_unpainted_native_scoped_names(self):
        # UIA Name is evidence for reading, not an action ticket.
        self.names.pop("png",None)
        self.names["frame_stable"]=False
        self.target[10]=2048
        self.names["rows"][3][10]=2048
        with patch.object(self.room,"prepare_search_uia",return_value=(self.shell,self.data,True)), \
             patch.object(self.room,"select_open",return_value="opened") as dispatch, \
             patch.object(h.window_maximize,"alternate_verified_mode") as resize:
            self.assertEqual(self.room.open_uia("합성(친구)",authorize=self.auth),"opened")
        self.assertEqual(dispatch.call_args.args[2],self.target)
        self.named.assert_called_once()
        self.read.assert_not_called()
        resize.assert_not_called()
        self.ocr.assert_not_called()

    def test_uia_missing_names_limit_three_reads_one_tab_refresh_one_resize(self):
        self.names["names"][1].update(status="unavailable",source=None,name=None)
        with patch.object(self.room,"prepare_search_uia",return_value=(self.shell,self.data,True)), \
             patch.object(self.room,"verify_search_uia",return_value=self.data) as verify, \
             patch.object(ActiveMain,"refresh_query_tabs") as refresh, \
             patch.object(ActiveMain,"repaint") as resize, \
             patch.object(self.room,"select_open") as dispatch:
            with self.assertRaisesRegex(h.NamedChatError,"hybrid_result_unverified"):
                self.room.open_uia("합성(친구)",authorize=self.auth)
        refresh.assert_called_once()
        resize.assert_called_once()
        self.assertEqual(self.named.call_count,3)
        self.read.assert_not_called()
        verify.assert_not_called()
        dispatch.assert_not_called()
        self.ocr.assert_not_called()

    def test_uia_exact_value_stale_result_refreshes_before_room_selection(self):
        actual=self.names["names"][0]["name"]
        self.names["names"][0]["name"]="다른 방, 가상 미리보기, 오전 6:56"
        def refreshed():
            self.names["names"][0]["name"]=actual
        with patch.object(self.room,"prepare_search_uia",return_value=(self.shell,self.data,True)), \
             patch.object(ActiveMain,"refresh_query_tabs",side_effect=refreshed) as refresh, \
             patch.object(ActiveMain,"repaint") as resize, \
             patch.object(self.room,"select_open",return_value="opened") as dispatch:
            self.assertEqual(self.room.open_uia("합성(친구)",authorize=self.auth),"opened")
        refresh.assert_called_once()
        resize.assert_not_called()
        self.assertEqual(self.named.call_count,2)
        dispatch.assert_called_once()
        self.assertEqual(dispatch.call_args.args[2],self.target)
        self.ocr.assert_not_called()

    def test_uia_duplicate_and_foreign_do_not_resize_or_dispatch(self):
        with patch.object(self.room,"prepare_search_uia",return_value=(self.shell,self.data,True)), \
             patch.object(h.window_maximize,"alternate_verified_mode") as resize, \
             patch.object(self.room,"select_open") as dispatch:
            self.names["names"][1]["name"]="합성(친구), 미리보기, 오전 7:05"
            with self.assertRaisesRegex(h.DesktopError,"room_ambiguous"):
                self.room.open_uia("합성(친구)",authorize=self.auth)
            self.names["context_binding"]["x11_window"]=99
            with self.assertRaisesRegex(h.DesktopError,"navigation_window_changed"):
                self.room.open_uia("합성(친구)",authorize=self.auth)
        resize.assert_not_called()
        dispatch.assert_not_called()
        self.ocr.assert_not_called()

    def test_uia_final_guard_reads_only_target_again_and_blocks_name_change(self):
        result=self.room._read_open_result_names(self.shell,self.data,"합성(친구)",self.auth,native_only=True)
        result["_uia_exact_result"]=tuple(self.target[1:6])
        guard=self.room._uia_result_action_guard(self.shell,result,self.target,self.auth,"합성(친구)")
        with patch.object(self.room,"verify_search_uia",return_value=self.data) as verify:
            self.assertTrue(guard((158,136),final=True))
            self.assertFalse(verify.call_args.kwargs["recover"])
            self.names["names"][0]["name"]="다른 이름, 미리보기, 오전 6:56"
            with self.assertRaisesRegex(h.NamedChatError,"hybrid_result_unverified"):
                guard((158,136),final=True)
        self.room.desktop.click_positioned.assert_not_called()
        self.ocr.assert_not_called()
