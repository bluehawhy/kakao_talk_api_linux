"""Synthetic receipts; no actual native helper or live search is executed."""
from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from pathlib import Path
from app.uia import favorite_search as f


class FavoriteSearchTests(unittest.TestCase):
    def setUp(self):
        self.active=Mock(); self.active.shell=SimpleNamespace(id=12,pid=20,title='KakaoTalk',process_start='42')
        self.active.identity=(100,200); self.active.geometry=(0,0,800,600)
        self.native=SimpleNamespace(hwnd=100,pid=200,foreground=True)
        self.edit=[1,80,65,250,25,50004,0,1,0,0,512]
        self.row=[2,80,110,300,65,50007,0,1,0,0,65536]
        self.frame={'bounds':[0,0,800,600],'rows':[self.edit,self.row],'_native_view':'chats','name_scope':'signed_in_main',
                    'names':[{'id':2,'status':'read','source':'uia_current_name','name':'Alpha, synthetic preview, 10:20'}]}
        self.active.snapshot_names.return_value=self.frame
        self.active._structural_search_edit.return_value=self.edit
        self.entries=((tuple(self.row[1:6]),'exact'),)
        self.before=((tuple(self.row[1:6]),'different'),)
        self.active._named_search.return_value=(self.frame,self.edit,self.before)
        self.receipt=f.SearchReceipt(self.active.shell,self.active.identity,self.native,self.active.geometry,'Alpha',None,'Alpha',tuple(self.edit[1:6]))

    def test_delayed_closed_search_reveal_uses_one_action_and_bounded_reads(self):
        self.active._structural_search_edit.side_effect=[None,None,None,None,self.edit]
        with patch.object(f,'_native',return_value=self.native),patch.object(f,'_write') as write,patch.object(f,'_result',return_value=(self.frame,self.row,self.entries,'Alpha, verified')),patch.object(f.time,'sleep'):
            receipt=f.begin_search(self.active,None,'Alpha')
        self.assertEqual(receipt.label,'Alpha, verified')
        self.active._request_search_focus.assert_called_once_with()
        write.assert_called_once()

    def test_delayed_reveal_still_missing_or_nonempty_never_writes_or_replays(self):
        for after in (None,[*self.edit[:10],1024]):
            with self.subTest(after=after):
                self.active._request_search_focus.reset_mock()
                self.active.snapshot_names.reset_mock()
                self.active._structural_search_edit.side_effect=[None,None,None,None,after]
                with patch.object(f,'_write') as write,patch.object(f.time,'sleep'):
                    with self.assertRaises(f.SearchBlocked):
                        f.begin_search(self.active,None,'Alpha')
                self.active._request_search_focus.assert_called_once_with()
                self.assertEqual(self.active.snapshot_names.call_count,5)
                write.assert_not_called()

    def test_reveal_aborts_immediately_on_changed_root_view_or_nonempty(self):
        for condition in ("root","view","nonempty"):
            with self.subTest(condition=condition):
                self.active.identity=(100,200)
                self.active._request_search_focus.reset_mock(side_effect=True)
                self.active.snapshot_names.reset_mock(side_effect=True)
                self.active.snapshot_names.return_value=self.frame
                self.active._structural_search_edit.side_effect=[None,None,[*self.edit[:10],1024]]
                if condition=="root":
                    self.active._request_search_focus.side_effect=lambda:setattr(self.active,"identity",(111,222))
                elif condition=="view":
                    self.active.snapshot_names.side_effect=[self.frame,self.frame,{**self.frame,"_native_view":"friends"}]
                with patch.object(f,'_write') as write,patch.object(f.time,'sleep') as sleep:
                    with self.assertRaises(f.SearchBlocked):
                        f.begin_search(self.active,None,'Alpha')
                self.active._request_search_focus.assert_called_once_with()
                self.assertEqual(self.active.snapshot_names.call_count,2 if condition=="root" else 3)
                write.assert_not_called()
                sleep.assert_not_called()

    def test_nonempty_never_writes(self):
        self.edit[10]=1024
        with patch.object(f,'_write') as write,self.assertRaisesRegex(f.SearchBlocked,'empty_unverified'):
            f.begin_search(self.active,None,'Alpha')
        write.assert_not_called()

    def test_exact_write_but_incomplete_result_is_cancel_only(self):
        with patch.object(f,'_native',return_value=self.native),patch.object(f,'_write') as write,patch.object(f,'_result',side_effect=f.SearchBlocked('favorite_search_complete_unverified')),patch.object(f.time,'sleep'):
            with self.assertRaises(f.SearchBlocked) as exc:
                f.begin_search(self.active,None,'Alpha')
        self.assertIsNone(exc.exception.receipt.candidate)
        write.assert_called_once()

    def test_uncertain_write_has_no_cancel_token(self):
        with patch.object(f,'_native',return_value=self.native),patch.object(f,'_write',side_effect=f.SearchBlocked('favorite_search_native_unconfirmed')):
            with self.assertRaises(f.SearchBlocked) as exc: f.begin_search(self.active,None,'Alpha')
        self.assertIsNone(exc.exception.receipt)

    def test_actual_label_and_exact_reverification(self):
        self.edit[10]=1024
        with patch.object(f,'_filtered_list_observation',return_value=self.entries):
            _,_,entries,label=f._named(self.active,self.receipt)
        self.assertEqual(label,'Alpha, synthetic preview, 10:20')
        self.assertEqual(entries,self.entries)
        proven=replace(self.receipt,candidate=tuple(self.row[1:6]),entries=self.entries,label=label)
        with patch.object(f,'_result',return_value=({},self.row,self.entries,'Alpha, changed, 10:20')):
            with self.assertRaisesRegex(f.SearchBlocked,'results_changed'): f.verify_search(self.active,None,proven)

    def test_stale_value_only_is_not_a_filtered_result(self):
        # A successful UIA Value setter may leave the old recent list
        # visible. No semantic transition => even a complete pane cannot open.
        stale=replace(self.receipt,baseline=self.entries)
        with patch.object(f,'_own_value'),patch.object(f,'_named',return_value=(self.frame,self.edit,self.entries,'Alpha, synthetic')),patch.object(f,'_complete') as complete:
            with self.assertRaisesRegex(f.SearchBlocked,'filter_unverified'):
                f._result(self.active,None,stale)
            complete.assert_not_called()

    def test_baseline_requires_two_stable_known_empty_frames(self):
        with patch.object(f,'_native',return_value=self.native):
            self.assertEqual(f._baseline(self.active,self.receipt),self.before)
            self.active._named_search.side_effect=[(self.frame,self.edit,self.before),(self.frame,self.edit,self.entries)]
            with self.assertRaisesRegex(f.SearchBlocked,'baseline_unverified'):
                f._baseline(self.active,self.receipt)

    def test_native_complete_requires_exact_all_geometry(self):
        with patch.object(f,'_command',return_value=b'favorite_search_complete_verified\n80,110,300,65,50007'):
            f._complete(self.active,self.receipt,self.frame,self.edit,self.entries)
        for bad in [b'favorite_search_unverified',b'favorite_search_complete_verified\n80,110,300,65,50007\n80,200,300,65,50007',b'favorite_search_complete_verified\n81,110,300,65,50007']:
            with patch.object(f,'_command',return_value=bad),self.assertRaisesRegex(f.SearchBlocked,'complete_unverified'):
                f._complete(self.active,self.receipt,self.frame,self.edit,self.entries)

    def test_clear_requires_owned_query_and_exact_empty_post(self):
        self.edit[10]=1024
        with patch.object(f,'_bind'),patch.object(f,'_own_value',side_effect=f.SearchBlocked('favorite_search_query_changed')),patch.object(f,'_write') as write:
            with self.assertRaises(f.SearchBlocked): f.clear_search(self.active,None,self.receipt)
        write.assert_not_called()
        self.edit[10]=1024
        with patch.object(f,'_bind'),patch.object(f,'_own_value',return_value=(self.frame,self.edit)),patch.object(f,'_write') as write:
            with self.assertRaisesRegex(f.SearchBlocked,'clear_unconfirmed'): f.clear_search(self.active,None,self.receipt)
        write.assert_called_once()

    def test_already_empty_requires_native_explicit_empty_and_stable_panel_no_write(self):
        relocated=[1,120,83,164,19,50004,0,1,0,0,512]
        for row in (self.edit,relocated):
            self.active._structural_search_edit.return_value=row
            with patch.object(f,'_bind'),patch.object(f,'_command',return_value=b'favorite_search_empty_verified') as command,patch.object(f,'_write') as write:
                f.clear_search(self.active,None,self.receipt)
            command.assert_called_once_with(self.active,'favorite_search_empty','Alpha',self.frame,row)
            write.assert_not_called()
        for reply in (b'favorite_search_query_unverified',b'favorite_search_value_verified',b''):
            with patch.object(f,'_bind'),patch.object(f,'_command',return_value=reply),patch.object(f,'_write') as write,self.assertRaises(f.SearchBlocked):
                f.clear_search(self.active,None,self.receipt)
            write.assert_not_called()
        self.active._structural_search_edit.side_effect=[relocated,[*relocated[:10],1024]]
        with patch.object(f,'_bind'),patch.object(f,'_command',return_value=b'favorite_search_empty_verified'),patch.object(f,'_write') as write,self.assertRaises(f.SearchBlocked):
            f.clear_search(self.active,None,self.receipt)
        write.assert_not_called()

    def test_relocated_query_must_match_explicitly_before_exact_slot_clear(self):
        relocated=[1,120,83,164,19,50004,0,1,0,0,1024]
        empty=[*relocated[:10],512]
        self.active._structural_search_edit.side_effect=[relocated,relocated,empty]
        with patch.object(f,'_bind'),patch.object(f,'_command',return_value=b'favorite_search_value_verified') as command,patch.object(f,'_write') as write:
            f.clear_search(self.active,None,self.receipt)
        command.assert_called_once_with(self.active,'favorite_search_relocated_read','Alpha',self.frame,relocated)
        write.assert_called_once_with(self.active,'favorite_search_relocated_clear',
            replace(self.receipt,edit=tuple(relocated[1:6])),self.frame,relocated)
        for reply in (b'favorite_search_query_unverified',b'favorite_search_relocated_edit_unverified',b''):
            self.active._structural_search_edit.side_effect=[relocated]
            with patch.object(f,'_bind'),patch.object(f,'_command',return_value=reply),patch.object(f,'_write') as write,self.assertRaises(f.SearchBlocked):
                f.clear_search(self.active,None,self.receipt)
            write.assert_not_called()
        for changed in (empty,[1,122,83,164,19,50004,0,1,0,0,1024]):
            self.active._structural_search_edit.side_effect=[relocated,changed]
            with patch.object(f,'_bind'),patch.object(f,'_command',return_value=b'favorite_search_value_verified'),patch.object(f,'_write') as write,self.assertRaises(f.SearchBlocked):
                f.clear_search(self.active,None,self.receipt)
            write.assert_not_called()

    def test_native_relocated_and_empty_probes_are_read_only_before_any_writer(self):
        source=(Path(__file__).resolve().parents[2]/'native/kakao-accessibility.cpp').read_text()
        native=source.split('static int favorite_search_operation(',1)[1].split('static int act(',1)[0]
        self.assertIn('relocated && !public_search_label(edit.get())',native)
        self.assertIn('relocated && !public_search_label(item)',native)
        self.assertIn('!wcscmp(mode,L"favorite_search_relocated_clear")',native)
        reads=native.split('if(!wcscmp(mode,L"favorite_search_relocated_read")) {',1)[1].split('if(!result_mode)',1)[0]
        self.assertEqual(reads.count('!fresh_unique(false)'),4)
        self.assertEqual(reads.count('!exact_value(query)'),2)
        self.assertEqual(reads.count('!exact_value(L"")'),2)
        for action in ('SendInput','SetValue','SetFocus','getchar','VK_DELETE','click_room_native_point'):
            self.assertNotIn(action,reads)

    def test_native_categorical_receipts_are_allowlisted_and_never_raw(self):
        self.assertEqual(f._native_reason(b"favorite_search_focus_unverified","fallback"),"favorite_search_focus_unverified")
        for raw in (b"private message",b"favorite_search_focus_unverified\nextra",b"\xff",None):
            self.assertEqual(f._native_reason(raw,"fallback"),"fallback")
        with patch.object(f,'_bind'),patch.object(f,'_command',return_value=b'favorite_search_edit_unverified'):
            self.edit[10]=1024
            with self.assertRaisesRegex(f.SearchBlocked,'favorite_search_edit_unverified'):
                f._own_value(self.active,None,self.receipt)

    def test_one_native_focus_point_handshake_and_uncertain_dispatch_never_replay(self):
        child=Mock(); child.stdin.write.return_value=1
        for result,expected in (("favorite_search_value_verified",None),
                                ("favorite_search_native_point_dispatch_unconfirmed","favorite_search_native_point_dispatch_unconfirmed"),
                                ("favorite_search_native_point_postfocus_unverified","favorite_search_native_point_postfocus_unverified")):
            child.reset_mock()
            with patch.object(f,'_bind'),patch.object(f.subprocess,'Popen',return_value=child) as launch, \
                 patch.object(f,'_line',side_effect=["wine_native_search_point","ready",result]):
                if expected:
                    with self.assertRaisesRegex(f.SearchBlocked,expected):
                        f._write(self.active,'favorite_search_write',self.receipt,self.frame,self.edit)
                else:
                    f._write(self.active,'favorite_search_write',self.receipt,self.frame,self.edit)
            child.stdin.write.assert_called_once_with(b'1')
            launch.assert_called_once()
            self.assertEqual(launch.call_args.args[0][-3:],['favorite_search_write','Alpha','80,65,330,90'])

    def test_focus_point_provider_conflict_and_overlap_never_ack(self):
        child=Mock(); child.stdin.write.return_value=1
        for reason in ('favorite_search_native_point_provider_conflict',
                       'favorite_search_native_point_overlap',
                       'favorite_search_native_point_msaa_conflict',
                       'favorite_search_native_point_host_unverified',
                       'favorite_search_native_point_state_unverified'):
            child.reset_mock()
            with patch.object(f,'_bind'),patch.object(f.subprocess,'Popen',return_value=child) as launch, \
                 patch.object(f,'_line',return_value=reason),self.assertRaisesRegex(f.SearchBlocked,reason):
                f._write(self.active,'favorite_search_write',self.receipt,self.frame,self.edit)
            launch.assert_called_once()
            child.stdin.write.assert_not_called()

    def test_native_focus_point_requires_unique_owned_slot_and_vetoes_conflicts(self):
        source=(Path(__file__).resolve().parents[2]/'native/kakao-accessibility.cpp').read_text()
        native=source.split('static int favorite_search_operation(',1)[1].split('static int act(',1)[0]
        proof=native.split('const auto point_proof=',1)[1].split('auto standard_edit=',1)[0]
        for token in ('fresh_unique(true)','exact_value(previous)','room_owns_hwnd(c,host)',
                      'WindowFromPoint(focus_point)','ScreenToClient(host','ElementFromPoint(focus_point',
                      'same_slot(under.get(),r)','passive_point(under.get(),role,r)',
                      'same_semantic_main_scope(scope,semantic_main_name_scope',
                      '++targets!=1','favorite_search_native_point_overlap',
                      'AccessibleObjectFromPoint','msaa_conflict','targets!=1'):
            self.assertIn(token,proof)
        self.assertIn('if(!exact_point && !semantic_point)',proof)
        decision=native.split('const bool acquire_focus=',1)[1].split('typed_control_reply("ready")',1)[0]
        self.assertIn('native_point=point_proof(false)',decision)
        self.assertIn('if(!native_point && semantic_point) return blocked(point_reason)',decision)
        self.assertIn('wine_native_search_point',decision)
        focus=native.split('if(acquire_focus) {',2)[2].split('if(setter) {',1)[0]
        self.assertIn('point_proof(true)',focus)
        self.assertIn('click_room_native_point(c,focus_point',focus)
        self.assertEqual(focus.count('click_room_native_point('),1)
        self.assertLess(native.index("std::getchar()!='1'"),native.index('click_room_native_point(c,focus_point'))
        self.assertIn('if(clicked!=0) return blocked',focus)
        self.assertIn('!focused || !fresh_unique(true) || !exact_value(previous)',focus)
        self.assertLess(native.index('click_room_native_point(c,focus_point'),native.index('direct_unicode_keys(query,false'))
        writer=native.split('if(!result_mode) {',1)[1].split('if(!pane)',1)[0]
        for forbidden in ('SetCursorPos(', 'mouse_event(', 'VK_RETURN'):
            self.assertNotIn(forbidden,writer)

    def test_stale_caret_recovery_is_native_click_only_and_foreign_caret_still_vetoes(self):
        source=(Path(__file__).resolve().parents[2]/'native/kakao-accessibility.cpp').read_text()
        native=source.split('static int favorite_search_operation(',1)[1].split('static int act(',1)[0]
        stale=native.split('auto same_root_stale_caret=',1)[1].split('auto focus_request_safe=',1)[0]
        for proof in ('clear || !public_focus_slot || !exact_value(L"")',
                      'room_owns_hwnd(c,gui.hwndCaret)','native_composer_control_safe(gui.hwndCaret)',
                      'GetClassNameW(gui.hwndCaret','RichEdit','ComboBox','#32770',
                      'same_semantic_main_scope(scope,semantic_main_name_scope',
                      '++edits!=1 || !same_slot(item.get(),r)','login_password_kind(item.get())',
                      'stable_caret_source(current,gui)'):
            self.assertIn(proof,stale)
        for forbidden in ('SendInput','SetCursorPos','SetValue','VK_RETURN','direct_unicode_keys','SetFocus('):
            self.assertNotIn(forbidden,stale)
        request=native.split('auto focus_request_safe=',1)[1].split('const POINT focus_point',1)[0]
        self.assertIn('const bool old_room=stale && !room_owns_hwnd(c,gui.hwndCaret)',request)
        self.assertIn('old_room && !departed_owns(gui.hwndCaret)',request)
        self.assertIn('favorite_search_focus_foreign_caret',request)
        self.assertIn('native_class',request)
        self.assertIn('requested_caret!=gui.hwndCaret',request)
        self.assertIn('EqualRect(&requested_caret_rect,&gui.rcCaret)',request)
        self.assertIn('!scoped || !same_slot(reported.get(),r)',request)
        self.assertIn('favorite_search_focus_foreign_edit',request)
        self.assertIn('gui.hwndCapture || gui.hwndMenuOwner || gui.hwndMoveSize',request)
        decision=native.split('const bool acquire_focus=',1)[1].split('typed_control_reply("ready")',1)[0]
        self.assertIn('requested_stale_caret && !native_point',decision)
        self.assertIn('wine_native_search_recover_point',decision)
        after=native.split("if(std::getchar()!='1'",1)[1].split('if(setter)',1)[0]
        self.assertIn('favorite_search_focus_click(c,focus_point,point_host',after)
        self.assertIn('focus_request_safe() && requested_stale_caret',after)
        self.assertIn('point_proof(false) && composer_gui_focus(c)==requested_from',after)
        self.assertIn('!focused || !fresh_unique(true) || !exact_value(previous)',after)
        self.assertIn('!typed_input_idle() || !keyboard_guard()',after)
        self.assertLess(after.index('favorite_search_focus_click('),after.index('if(keyboard_guard())'))
        helper=source.split('static FavoriteFocusClickResult favorite_search_focus_click(',1)[1].split('static int favorite_search_operation',1)[0]
        for proof in ('room_owns_hwnd(c,host)','ScreenToClient(host,&p)','WindowFromPoint(point)==host',
                      'GetClipCursor','GetCursorPos','SetCursorPos','typed_input_idle()',
                      'if(delivered==1) SendInput(1,&inputs[1],sizeof(INPUT))',
                      'favorite_focus_click(prove,move,'):
            self.assertIn(proof,helper)
        for forbidden in ('WM_LBUTTON','VK_RETURN','direct_unicode_keys'):
            self.assertNotIn(forbidden,helper)

    def departure_fixture(self):
        from app.desktop.window_switch import Target,Native
        from app.handler.internal_draft import Focus
        main=Native(100,200,"1001",(0,0,800,600),True)
        departed=Target("room",Focus(33,33,"synthetic prior room",20,"42"),
                        Native(101,200,"1001",(213,100,853,600),True),(213,100,853,600))
        receipt=replace(self.receipt,native=main,departed_room=departed)
        return receipt,departed

    def test_departed_receipt_rebound_at_ack_numeric_native_identity_only(self):
        receipt,departed=self.departure_fixture()
        actual=replace(departed,native=replace(departed.native,foreground=False))
        child=Mock();child.stdin.write.return_value=1
        with patch.object(f,'_bind'),patch.object(f,'_measure',return_value=actual) as measure, \
             patch.object(f,'_installed_main_mapping',return_value=True), \
             patch.object(f.subprocess,'Popen',return_value=child) as launch, \
             patch.object(f,'_line',side_effect=["wine_native_search_departed_point","ready","favorite_search_value_verified"]):
            f._write(self.active,'favorite_search_write',receipt,self.frame,self.edit)
        self.assertEqual(measure.call_count,2)
        args=launch.call_args.args[0]
        self.assertTrue(args[-1].startswith("80,65,330,90;33,101,200,1001,213,100,1066,700;"))
        self.assertNotIn(departed.focus.title,args[-1])
        self.assertEqual(len(args[-1].split(";")[-1]),64)
        child.stdin.write.assert_called_once_with(b'1')

    def test_departed_source_changed_or_foreground_after_native_preflight_never_ack(self):
        receipt,departed=self.departure_fixture()
        actual=replace(departed,native=replace(departed.native,foreground=False))
        child=Mock();child.stdin.write.return_value=1
        for changed in (departed,replace(actual,native=replace(actual.native,hwnd=888)),
                        replace(actual,native=replace(actual.native,process_start="2000"))):
            child.reset_mock()
            with patch.object(f,"_bind"),patch.object(f,"_measure",side_effect=[actual,changed]), \
                 patch.object(f,"_installed_main_mapping",return_value=True), \
                 patch.object(f.subprocess,"Popen",return_value=child), \
                 patch.object(f,"_line",side_effect=["wine_native_search_departed_point","ready"]), \
                 self.assertRaisesRegex(f.SearchBlocked,"favorite_search_departed_room_unverified"):
                f._write(self.active,"favorite_search_write",receipt,self.frame,self.edit)
            child.stdin.write.assert_not_called()

    def test_prior_departure_not_forwarded_to_clear_or_retained_candidate(self):
        receipt,departed=self.departure_fixture()
        child=Mock();child.stdin.write.return_value=1
        with patch.object(f,"_bind"),patch.object(f,"_departed_spec") as spec, \
             patch.object(f.subprocess,"Popen",return_value=child) as launch, \
             patch.object(f,"_line",side_effect=["wine_uia_caret","ready","favorite_search_value_verified"]):
            f._write(self.active,"favorite_search_clear",receipt,self.frame,self.edit)
        spec.assert_not_called()
        self.assertEqual(launch.call_args.args[0][-1],"80,65,330,90")
        with patch.object(f,"_native",return_value=receipt.native),patch.object(f,"_bind"), \
             patch.object(f,"_baseline",return_value=self.before),patch.object(f,"_write") as write, \
             patch.object(f,"_result",return_value=(self.frame,self.row,self.entries,"synthetic")),patch.object(f.time,"sleep"):
            result=f.begin_search(self.active,None,"Alpha",departed_room=departed)
        self.assertIs(write.call_args.args[2].departed_room,departed)
        self.assertIsNone(result.departed_room)

    def test_native_departed_caret_only_exact_prior_root_and_current_main_pointer(self):
        source=(Path(__file__).resolve().parents[2]/'native/kakao-accessibility.cpp').read_text()
        native=source.split('static int favorite_search_operation(',1)[1].split('static int act(',1)[0]
        self.assertIn('!wcscmp(mode,L"favorite_search_write") && wcschr(encoded,L',native)
        check=native.split('auto departed_owns=',1)[1].split('auto value=pattern',1)[0]
        for proof in ('departed_receipt && child && c.guard()', 'GetAncestor(child,GA_ROOT)==departed_root',
                      'GetForegroundWindow()!=departed_root','whole_window_xid(departed_root)==departed_xid',
                      'root_pid==departed_pid && root_pid==c.pid','child_pid==root_pid',
                      'now==departed_start && now==started','EqualRect(&live,&departed_rect)',
                      'favorite_departed_title_matches','IsWindowEnabled(departed_root)'):
            self.assertIn(proof,check)
        request=native.split('auto focus_request_safe=',1)[1].split('const POINT focus_point',1)[0]
        self.assertIn('old_room && !departed_owns(gui.hwndCaret)',request)
        self.assertIn('favorite_search_focus_departed_caret_other_root',request)
        self.assertIn('requested_departed_caret!=old_room',request)
        self.assertIn('old_room && safe_role && departed_owns',request)
        self.assertIn('wine_native_search_departed_point',native)
        writer=native.split('if(!result_mode) {',1)[1].split('if(!pane)',1)[0]
        keyboard=writer.split('auto keyboard_guard=',1)[1].split('auto focus_request_safe=',1)[0]
        self.assertIn('!win32_owned_search_hit(c,focus,rect)',keyboard)
        self.assertIn('composer_hit(c,edit.get(),rect)',keyboard)
        self.assertIn('!focused || !fresh_unique(true) || !exact_value(previous)',writer)
        self.assertIn('favorite_search_focus_click(c,focus_point,point_host',writer)
        self.assertNotIn('SendMessageTimeoutW(departed_root',writer)
        self.assertNotIn('SetFocus(departed_root',writer)

    def test_stale_caret_native_method_once_and_failure_never_replays(self):
        child=Mock();child.stdin.write.return_value=1
        for code in ("favorite_search_value_verified","favorite_search_focus_recovery_dispatch_unconfirmed",
                     "favorite_search_focus_recovery_postfocus_unverified",
                     "favorite_search_focus_recovery_pointer_unverified"):
            child.reset_mock()
            with patch.object(f,'_bind'),patch.object(f.subprocess,'Popen',return_value=child) as launch, \
                 patch.object(f,'_line',side_effect=["wine_native_search_recover_point","ready",code]):
                if code=="favorite_search_value_verified":
                    f._write(self.active,'favorite_search_write',self.receipt,self.frame,self.edit)
                else:
                    with self.assertRaisesRegex(f.SearchBlocked,code):
                        f._write(self.active,'favorite_search_write',self.receipt,self.frame,self.edit)
            child.stdin.write.assert_called_once_with(b'1')
            launch.assert_called_once()
        for code in ("favorite_search_focus_foreign_caret","favorite_search_focus_caret_scope_unverified",
                     "favorite_search_focus_caret_native_editor","favorite_search_focus_caret_slot_conflict"):
            child.reset_mock()
            with patch.object(f,'_bind'),patch.object(f.subprocess,'Popen',return_value=child) as launch, \
                 patch.object(f,'_line',return_value=code),self.assertRaisesRegex(f.SearchBlocked,code):
                f._write(self.active,'favorite_search_write',self.receipt,self.frame,self.edit)
            child.stdin.write.assert_not_called()
            launch.assert_called_once()

    def test_visible_partial_requires_one_exact_row_and_independent_native_receipt(self):
        with patch.object(f,'_command',return_value=b'favorite_search_visible_verified\n80,110,300,65,50007'):
            f._visible(self.active,self.receipt,self.frame,self.edit,self.entries)
        for bad in ((),self.before,self.entries+self.before):
            with patch.object(f,'_command') as command,self.assertRaises(f.SearchBlocked):
                f._visible(self.active,self.receipt,self.frame,self.edit,bad)
            command.assert_not_called()

    def _two_visible_rows(self):
        other=[3,80,180,300,65,50007,0,1,0,0,0]
        entries=(*self.entries,(tuple(other[1:6]),'different'))
        frame={**self.frame,'rows':[*self.frame['rows'],other],'names':[*self.frame['names'],
            {'id':3,'status':'read','source':'uia_current_name','name':'Different, synthetic preview, 10:21'}]}
        digests=f._visible_row_digests(frame,entries)
        self.assertEqual(len(digests),2)
        return entries,{**frame,'_favorite_visible_row_digests':digests}

    def test_multi_visible_requires_every_row_positive_and_native_all_geometry(self):
        entries,data=self._two_visible_rows()
        native=b'favorite_search_visible_verified\n80,110,300,65,50007\n80,180,300,65,50007'
        with patch.object(f,'_command',return_value=native) as command:
            f._visible(self.active,self.receipt,data,self.edit,entries)
            command.assert_called_once()
        for bad in (entries+(entries[0],),((entries[0][0],"exact"),(entries[1][0],"exact")),
                    (entries[0],(entries[1][0],"unknown")),((entries[0][0],"different"),entries[1])):
            with patch.object(f,'_command') as command,self.assertRaises(f.SearchBlocked):
                f._visible(self.active,self.receipt,data,self.edit,bad)
            command.assert_not_called()
        for witnesses in (None,(),data['_favorite_visible_row_digests'][:1],
                          tuple(reversed(data['_favorite_visible_row_digests'])),
                          ((entries[0][0],'a'*64),(entries[1][0],'a'*64))):
            with patch.object(f,'_command') as command,self.assertRaisesRegex(f.SearchBlocked,'visible_labels_unverified'):
                f._visible(self.active,self.receipt,{**data,'_favorite_visible_row_digests':witnesses},self.edit,entries)
            command.assert_not_called()
        for bad_native in (native.rsplit(b'\n',1)[0],native.replace(b'80,180',b'80,181'),
                           native+b'\n80,240,300,65,50007'):
            with patch.object(f,'_command',return_value=bad_native),self.assertRaisesRegex(f.SearchBlocked,'visible_unverified'):
                f._visible(self.active,self.receipt,data,self.edit,entries)

    def test_named_multi_visible_requires_raw_name_witness_from_each_row(self):
        entries,data=self._two_visible_rows();self.edit[10]=1024
        self.active.snapshot_names.return_value=data
        with patch.object(f,'_filtered_list_observation',return_value=entries):
            named,_,classified,label=f._named(self.active,self.receipt)
        self.assertEqual(classified,entries)
        self.assertEqual(label,data['names'][0]['name'])
        self.assertEqual(named['_favorite_visible_row_digests'],data['_favorite_visible_row_digests'])
        self.assertNotIn('names',named)
        for alternate in ({**data['names'][1],'status':'unavailable'},
                          {**data['names'][1],'source':'unverified'},
                          {**data['names'][1],'name':label},
                          {**data['names'][1],'name':'x'*4097}):
            bad={**data,'names':[data['names'][0],alternate]}
            self.assertEqual(f._visible_row_digests(bad,entries),())

    def test_multi_visible_result_requires_fresh_matching_labels_for_every_row(self):
        from app.uia.automatic_navigation import FilteredListProof
        entries,data=self._two_visible_rows()
        data['_query_list_proof']=FilteredListProof(self.active.shell,self.active.identity,self.active.geometry,
            'Alpha','Alpha',self.receipt.edit,entries)
        self.active.existing_result.return_value=data
        receipt=replace(self.receipt,baseline=self.before)
        label=data['names'][0]['name']
        with patch.object(f,'_own_value'),patch.object(f,'_named',return_value=(data,self.edit,entries,label)), \
             patch.object(f,'_complete',side_effect=f.SearchBlocked('favorite_search_complete_scroll_unverified')), \
             patch.object(f,'_command',return_value=b'favorite_search_visible_verified\n80,110,300,65,50007\n80,180,300,65,50007'), \
             patch.object(f,'_uia_result_choice',return_value=self.row):
            result,selected,classified,raw=f._result(self.active,None,receipt)
        self.assertEqual((result['_favorite_result_visibility'],selected,classified,raw),('visible_only',self.row,entries,label))
        changed={**data,'_favorite_visible_row_digests':(data['_favorite_visible_row_digests'][0],(entries[1][0],'f'*64))}
        with patch.object(f,'_own_value'),patch.object(f,'_named',side_effect=[(data,self.edit,entries,label),(changed,self.edit,entries,label)]), \
             patch.object(f,'_complete',side_effect=f.SearchBlocked('favorite_search_complete_scroll_unverified')), \
             patch.object(f,'_command',return_value=b'favorite_search_visible_verified\n80,110,300,65,50007\n80,180,300,65,50007'), \
             self.assertRaisesRegex(f.SearchBlocked,'results_changed'):
            f._result(self.active,None,receipt)

    def test_multi_visible_open_binds_every_raw_row_before_single_ack(self):
        from app.uia.automatic_navigation import FilteredListProof
        entries,data=self._two_visible_rows()
        proof=FilteredListProof(self.active.shell,self.active.identity,self.active.geometry,'Alpha','Alpha',
            self.receipt.edit,entries,favorite_filtered=True)
        witness=data['_favorite_visible_row_digests']
        data.update(_query_list_proof=proof,_uia_exact_result=tuple(self.row[1:6]),_favorite_result_visibility='visible_only',
                    _favorite_row_digest=witness[0][1])
        child=Mock();child.stdin.write.return_value=1;guard=Mock()
        with patch.object(f.subprocess,'Popen',return_value=child) as launch, \
             patch.object(f,'_line',side_effect=['ready','favorite_search_open_double_click_dispatched']):
            f.dispatch_open(self.active.shell,data,self.row,guard)
        self.assertTrue(launch.call_args.args[0][-1].endswith(
            ';80,110,380,175,50007,'+witness[0][1]+'|80,180,380,245,50007,'+witness[1][1]))
        child.stdin.write.assert_called_once_with(b'1')
        for altered in ({**data,'_favorite_row_digest':'a'*64},
                        {**data,'_favorite_visible_row_digests':witness[:1]},
                        {**data,'_query_list_proof':replace(proof,entries=(entries[0],(entries[1][0],'unknown')))},
                        {**data,'_query_list_proof':replace(proof,entries=(entries[0],(entries[1][0],'exact')))}):
            with patch.object(f.subprocess,'Popen') as launch,self.assertRaises(f.SearchBlocked):
                f.dispatch_open(self.active.shell,altered,self.row,guard)
            launch.assert_not_called()
        for before in (True,False):
            child.reset_mock()
            with patch.object(f.subprocess,'Popen',return_value=child) as launch, \
                 patch.object(f,'_line',side_effect=(['favorite_search_open_visible_rows_changed'] if before else
                    ['ready','favorite_search_open_visible_rows_changed'])),self.assertRaisesRegex(f.SearchBlocked,'visible_rows_changed'):
                f.dispatch_open(self.active.shell,data,self.row,guard)
            if before: child.stdin.write.assert_not_called()
            else: child.stdin.write.assert_called_once_with(b'1')
            launch.assert_called_once()

    def test_complete_provider_limit_can_return_visible_candidate_but_not_other_error(self):
        from app.uia.automatic_navigation import FilteredListProof
        data={**self.frame,'_query_list_proof':FilteredListProof(self.active.shell,self.active.identity,self.active.geometry,
            'Alpha','Alpha',self.receipt.edit,self.entries)}
        self.active.existing_result.return_value=data
        receipt=replace(self.receipt,baseline=self.before)
        for cause in ('favorite_search_complete_scroll_unverified','favorite_search_complete_count_unverified',
                      'favorite_search_complete_walker_unavailable'):
            with patch.object(f,'_own_value'),patch.object(f,'_named',return_value=(data,self.edit,self.entries,'Alpha, raw')), \
                 patch.object(f,'_complete',side_effect=f.SearchBlocked(cause)),patch.object(f,'_visible') as visible, \
                 patch.object(f,'_uia_result_choice',return_value=self.row):
                result,selected,entries,label=f._result(self.active,None,receipt)
            self.assertEqual(result['_favorite_result_visibility'],'visible_only')
            self.assertEqual(selected,self.row)
            self.assertEqual(label,'Alpha, raw')
            self.assertEqual(len(result['_favorite_row_digest']),64)
            visible.assert_called_once()
        with patch.object(f,'_own_value'),patch.object(f,'_named',return_value=(data,self.edit,self.entries,'Alpha, raw')), \
             patch.object(f,'_complete',side_effect=f.SearchBlocked('favorite_search_complete_rows_unverified')), \
             patch.object(f,'_visible') as visible,self.assertRaises(f.SearchBlocked):
            f._result(self.active,None,receipt)
        visible.assert_not_called()

    def test_confirmation_visibility_change_requires_new_ticket(self):
        proven=replace(self.receipt,candidate=tuple(self.row[1:6]),entries=self.entries,label='Alpha, raw')
        with patch.object(f,'_result',return_value=({'_favorite_result_visibility':'visible_only'},self.row,self.entries,'Alpha, raw')), \
             self.assertRaisesRegex(f.SearchBlocked,'results_changed'):
            f.verify_search(self.active,None,proven)

    def test_exact_native_row_open_uses_one_ack_no_replay_no_unverified_candidate(self):
        from app.uia.automatic_navigation import FilteredListProof
        proof=FilteredListProof(self.active.shell,self.active.identity,self.active.geometry,'Alpha','Alpha',
            self.receipt.edit,self.entries,favorite_filtered=True)
        data={**self.frame,'_query_list_proof':proof,'_uia_exact_result':tuple(self.row[1:6]),
              '_favorite_result_visibility':'visible_only','_favorite_row_digest':'a'*64}
        child=Mock();child.stdin.write.return_value=1;guard=Mock()
        with patch.object(f.subprocess,'Popen',return_value=child) as launch, \
             patch.object(f,'_line',side_effect=['ready','favorite_search_open_double_click_dispatched']):
            f.dispatch_open(self.active.shell,data,self.row,guard)
        self.assertEqual(launch.call_args.args[0][2:4],['favorite_search_open','Alpha'])
        self.assertTrue(launch.call_args.args[0][-1].endswith(';'+'a'*64))
        child.stdin.write.assert_called_once_with(b'1');launch.assert_called_once()
        self.assertEqual(guard.call_count,2)
        with patch.object(f.subprocess,'Popen') as launch,self.assertRaises(f.SearchBlocked):
            f.dispatch_open(self.active.shell,{**data,'_favorite_row_digest':'not-a-digest'},self.row,guard)
        launch.assert_not_called()
        child.reset_mock()
        with patch.object(f.subprocess,'Popen',return_value=child) as launch, \
             patch.object(f,'_line',side_effect=['ready','favorite_search_open_dispatch_unconfirmed']),self.assertRaises(f.SearchBlocked):
            f.dispatch_open(self.active.shell,data,self.row,guard)
        child.stdin.write.assert_called_once_with(b'1');launch.assert_called_once()

    def test_native_open_preflight_conflicts_do_not_ack_and_post_ack_no_retry(self):
        from app.uia.automatic_navigation import FilteredListProof
        proof=FilteredListProof(self.active.shell,self.active.identity,self.active.geometry,'Alpha','Alpha',
            self.receipt.edit,self.entries,favorite_filtered=True)
        data={**self.frame,'_query_list_proof':proof,'_uia_exact_result':tuple(self.row[1:6]),
              '_favorite_result_visibility':'visible_only','_favorite_row_digest':'a'*64}
        child=Mock();child.stdin.write.return_value=1
        for reason in ('favorite_search_open_point_scope_conflict','favorite_search_open_point_row_conflict',
                       'favorite_search_open_point_action_conflict','favorite_search_open_point_container_conflict',
                       'favorite_search_open_point_gui_state','favorite_search_open_point_host_unverified',
                       'favorite_search_open_point_client_geometry','favorite_search_open_point_msaa_conflict'):
            child.reset_mock()
            with patch.object(f.subprocess,'Popen',return_value=child) as launch, \
                 patch.object(f,'_line',return_value=reason),self.assertRaisesRegex(f.SearchBlocked,reason):
                f.dispatch_open(self.active.shell,data,self.row,Mock())
            child.stdin.write.assert_not_called();launch.assert_called_once()
        for reason in ('favorite_search_open_cursor_clip_unverified',
                       'favorite_search_open_cursor_move_unconfirmed',
                       'favorite_search_open_cursor_position_unverified',
                       'favorite_search_open_cursor_root_changed',
                       'favorite_search_open_cursor_host_changed',
                       'favorite_search_open_cursor_hit_changed',
                       'favorite_search_open_cursor_input_busy',
                       'favorite_search_open_cursor_read_unverified',
                       'favorite_search_open_first_click_unconfirmed',
                       'favorite_search_open_after_first_changed',
                       'favorite_search_open_interclick_root_changed',
                       'favorite_search_open_interclick_host_changed',
                       'favorite_search_open_interclick_clip_changed',
                       'favorite_search_open_interclick_cursor_changed',
                       'favorite_search_open_interclick_hit_changed',
                       'favorite_search_open_interclick_input_busy',
                       'favorite_search_open_interclick_gui_changed',
                       'favorite_search_open_interclick_capture_conflict',
                       'favorite_search_open_interclick_release_unconfirmed',
                       'favorite_search_open_interclick_popup_conflict',
                       'favorite_search_open_double_window_unverified',
                       'favorite_search_open_double_window_elapsed',
                       'favorite_search_open_double_click_unconfirmed'):
            child.reset_mock()
            with patch.object(f.subprocess,'Popen',return_value=child) as launch, \
                 patch.object(f,'_line',side_effect=['ready',reason]),self.assertRaisesRegex(f.SearchBlocked,reason):
                f.dispatch_open(self.active.shell,data,self.row,Mock())
            child.stdin.write.assert_called_once_with(b'1');launch.assert_called_once()
        child.reset_mock()
        with patch.object(f.subprocess,'Popen',return_value=child) as launch, \
             patch.object(f,'_line',side_effect=['ready','favorite_search_open_first_click_dispatched']):
            f.dispatch_open(self.active.shell,data,self.row,Mock())
        child.stdin.write.assert_called_once_with(b'1');launch.assert_called_once()

    def test_native_visible_and_open_proof_distinct_from_full_list(self):
        source=(Path(__file__).resolve().parents[2]/'native/kakao-accessibility.cpp').read_text()
        native=source.split('static int favorite_search_operation(',1)[1].split('static int act(',1)[0]
        self.assertIn('favorite_search_visible_verified',native)
        self.assertNotIn('if(rows.size()!=1)',native)
        self.assertIn('visible_witnesses.size()!=rows.size()',native)
        self.assertIn('label_matches_digest(member_label.text.get(),witness->digest.c_str())',native)
        self.assertIn('standard_list_count()',native)
        self.assertIn('GetScrollInfo(hwnd,bar,&info)',native)
        self.assertIn('get_CurrentVerticalScrollPercent',native)
        self.assertIn('get_accChildCount',native)
        opener=native.split('auto label_equal=',1)[1].split('// The visual/provider tree alone',1)[0]
        self.assertIn('label_equal(label.text.get())',opener)
        self.assertIn('at_selected_point',opener)
        self.assertIn('ElementFromPoint(point',opener)
        ack=opener.index("std::getchar()!='1'")
        move=opener.index('SetCursorPos(point.x,point.y)')
        hover=opener.index('if(!prove()) return blocked(reason)',move)
        self.assertLess(ack,move)
        self.assertLess(move,hover)
        self.assertLess(hover,opener.index('const UINT sent=SendInput(ARRAYSIZE(click),click,sizeof(INPUT))'))
        self.assertEqual(opener.count('SetCursorPos('),1)
        self.assertIn('GetCursorPos(&cursor)',opener)
        self.assertIn('GetClipCursor(&clip)',opener)
        self.assertIn('GetDoubleClickTime()',opener)
        self.assertIn('GetTickCount64()',opener)
        self.assertIn('same_pointer,main_left,interclick,dispatch_pair',opener)
        inter=opener.split('const auto interclick=[&]()',1)[1].split('if(!gui_safe()) return blocked(reason);',1)[0]
        # Exact raw row/query and all overlapping controls are checked in
        # the full preflight, but the two presses are one native gesture.
        # A normal search Edit -> row focus change cannot veto the second.
        self.assertIn('exact_value(expected_filter)',opener.split('const auto interclick=[&]()',1)[0])
        for witness in ('c.guard()', 'same_host()', 'GetCursorPos(&cursor)',
                        'WindowFromPoint(point)!=target', 'GetGUIThreadInfo(thread,&gui)',
                        'gui.hwndMenuOwner', 'gui.hwndCapture', 'Post::release_pending',
                        'physical_modifiers_idle()'):
            self.assertIn(witness,inter)
        for forbidden in ('exact_value(', 'all_controls(', 'c.uia', 'c.find(',
                          'GetFocusedElement(', 'read_scoped_list_name(', 'SetFocus(', 'SetCursorPos('):
            self.assertNotIn(forbidden,inter)
        self.assertIn('ScreenToClient(target,&local)',opener)
        self.assertIn('room_owns_hwnd(c,target)',opener)
        self.assertIn('window_process_start(c.pid,now)',opener)
        self.assertIn('GetGUIThreadInfo(thread,&gui)',opener)
        self.assertIn('if(sent==1) SendInput(1,&click[1],sizeof(INPUT))',opener)
        for forbidden in ('SendMessageTimeoutW(', 'WM_LBUTTONDBLCLK','search_key(', 'VK_RETURN','ClipCursor(nullptr'):
            self.assertNotIn(forbidden,opener)

    def test_native_mouse_gesture_timing_and_stop_fixtures(self):
        import shutil,subprocess,tempfile
        compiler=shutil.which('c++')
        if compiler is None:
            self.skipTest('C++ compiler unavailable')
        source=Path(__file__).resolve().parents[1]/'native/favorite_mouse_gesture_test.cpp'
        with tempfile.TemporaryDirectory() as path:
            exe=Path(path)/'favorite-mouse-gesture-test'
            subprocess.run([compiler,'-std=c++17','-Wall','-Wextra','-Werror',str(source),'-o',str(exe)],
                           check=True,timeout=20)
            subprocess.run([str(exe)],check=True,timeout=3)

    def test_fresh_search_slot_rebinds_provider_before_focus_and_observes_value(self):
        source=(Path(__file__).resolve().parents[2]/'native/kakao-accessibility.cpp').read_text()
        native=source.split('static int favorite_search_operation(',1)[1].split('static int act(',1)[0]
        slot=native.split('auto same_slot=',1)[1].split('auto same_edit=',1)[0]
        for proof in ('EqualRect(&r,&rect)','named_panel_search_safe','writable_composer',
                      'room_owns_hwnd','handle!=original_hwnd','original_name'):
            self.assertIn(proof,slot)
        fresh=native.split('auto fresh_unique=',1)[1].split('auto exact_value=',1)[0]
        self.assertIn('same_semantic_main_scope(scope,latest)',fresh)
        self.assertIn('++candidates!=1 || !same_slot',fresh)
        self.assertIn('edit=std::move(replacement)',fresh)
        self.assertIn('value=std::move(fresh_value)',fresh)
        self.assertNotIn('CompareElements',fresh)
        focus=native.split('if(acquire_focus) {',1)[1].split('if(setter) {',1)[0]
        self.assertLess(focus.index('exact_value(previous)'),focus.index('edit->SetFocus()'))
        self.assertIn('!focused || !fresh_unique(true) || !exact_value(previous)',focus)
        self.assertIn('direct_unicode_keys(query,false,guarded_search_keys,true,&complete_units)',native)
        self.assertIn('fresh_unique(false,false)',native)
        self.assertIn('value_observation(next,query)',native)

    def test_native_contract_no_retry_and_complete_provider(self):
        source=(Path(__file__).resolve().parents[2]/'native/kakao-accessibility.cpp').read_text()
        native=source.split('static int favorite_search_operation(',1)[1].split('static int act(',1)[0]
        self.assertIn('clear?query:L""',native)
        self.assertLess(native.index('typed_control_reply("ready")'),native.index('std::getchar()'))
        self.assertLess(native.index('std::getchar()'),native.index('value->SetValue('))
        self.assertEqual(native.count('value->SetValue('),1)
        self.assertIn('get_CurrentVerticalScrollPercent',native)
        self.assertIn('get_CurrentRowCount',native)
        self.assertIn('get_accChildCount',native)
        self.assertIn('accLocation',native)
        for prohibited in ('Clipboard', 'Invoke(', 'VK_RETURN', "search_key('A')"): self.assertNotIn(prohibited,native)
        self.assertIn('named_panel_search_safe(c,e.get(),r)',native)
        self.assertIn('edit_document(edit.get())',native)
        self.assertIn('msaa_read_at(c,rect,false)',native)
        self.assertIn('matched && !conflict',native)
        self.assertIn('direct_unicode_keys(query,false,guarded_search_keys,true,&complete_units)',native)
        self.assertIn('win32_owned_search_hit(c,focus,rect)',native)
        self.assertIn('selection_exact(query)',native)
        self.assertLess(native.index('selection_exact(query)'),native.index('send_pair(VK_DELETE)'))
        self.assertLess(native.index('std::getchar()'),native.index('direct_unicode_keys(query,false'))
        self.assertIn('WM_SETTEXT',native)
        self.assertEqual(native.count('edit->SetFocus()'),1)
        focus=native.split('if(acquire_focus) {',1)[1].split('if(setter) {',1)[0]
        self.assertIn('focus_request_safe()',focus)
        self.assertIn('exact_value(previous)',focus)
        self.assertIn('keyboard_guard()',focus)
        self.assertIn('fresh_unique(true)',focus)
        self.assertLess(native.index('std::getchar()'),native.index('edit->SetFocus()'))
        self.assertIn('gui.hwndCaret && !own_caret',native)
        self.assertIn('CompareElements(edit.get(),reported.get()',native)
        request=native.split('auto focus_request_safe=',1)[1].split('auto standard_edit=',1)[0]
        for required in ('GetLastActivePopup(c.hwnd)', 'gui.hwndActive!=c.hwnd',
                         'RichEdit','ComboBox','#32770','login_password_kind(reported.get())',
                         'get_CurrentIsPassword','UIA_IsTextEditPatternAvailablePropertyId',
                         'GetCurrentPattern(UIA_TextEditPatternId','matches!=1',
                         'favorite_search_focusability_unverified','favorite_search_focus_membership_unverified'):
            self.assertIn(required,request)
        self.assertIn('focused_status==E_NOTIMPL',focus)
        self.assertIn('favorite_search_postfocus_unverified',focus)
        prefix=native.split('else if(clear && prefix_clear)',1)[1].split('} else {',1)[0]
        self.assertIn('single_key(VK_END',prefix)
        self.assertIn('GetTickCount64()+5000',prefix)
        self.assertIn('single_key(VK_BACK,0)',prefix)
        self.assertLess(prefix.index('prefix.pop_back()'),prefix.index('single_key(VK_BACK,0)'))
        self.assertIn('exact_value(prefix.c_str()) || !keyboard_guard()',prefix)
        self.assertIn('wcslen(query)<=32',native)
