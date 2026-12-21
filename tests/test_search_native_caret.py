import json
from contextlib import contextmanager, nullcontext
from unittest import TestCase
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from app import accessibility_navigation as nav
from app import accessibility_overlay as overlay
from app import hybrid_room as h
from app.closed_room_target import ClosedRoomError, NativeSearch, Shell
from app.desktop_control import DesktopCommandError


class NativeCaretTests(TestCase):
    def setUp(self):
        self.edit=[16,122,83,1044,19,50004,0,1,0,0,0]
        self.data={"bounds":[0,0,1280,800],"rows":[self.edit]}
        self.caret=[16,170,83,1,19]

    def test_observed_search_caret_needs_independent_native_proof(self):
        # 목적/방법: 실측 1×19 깜빡임은 약한 UIA Edit만으로는 거부.
        # 같은 Win32 커서 사각형과 행 증거일 때만 화면 오차를 허용한다.
        first=Image.new("RGB",(1280,800),"white")
        second=first.copy()
        ImageDraw.Draw(second).line((170,83,170,101),fill="black")
        self.assertFalse(overlay.same_frame(first,second,self.data))
        self.assertTrue(overlay.same_frame(first,second,{**self.data,"search_caret":self.caret}))
        self.assertFalse(overlay.same_frame(first,second,{**self.data,"search_caret":[16,195,83,1,19]}))
        ImageDraw.Draw(second).rectangle((175,83,180,101),fill="black")
        self.assertFalse(overlay.same_frame(first,second,{**self.data,"search_caret":self.caret}))

    def test_clipped_caret_keeps_correct_absolute_position_and_rejects_wrong_role(self):
        # 목적/방법: 창 프레임이 일부 잘려도 관측한 기존 Win32 좌표는 보존.
        # Edit가 아니거나 창이 다른 핸들을 보고하면 증거 자체를 거부한다.
        raw={**self.data,"bounds":[8,20,1280,800],"total":16,"search_caret":self.caret}
        checked=overlay.align_snapshot(overlay.parse(json.dumps(raw)),(10,24,1270,790))
        self.assertEqual(checked["search_caret"],[16,168,79,1,19])
        for edit in ([*self.edit[:5],50000,*self.edit[6:]],[*self.edit[:-1],1]):
            with self.subTest(role=edit[5],flags=edit[-1]),self.assertRaisesRegex(ValueError,"invalid search caret"):
                overlay.parse(json.dumps({**raw,"rows":[edit]}))

    def test_structural_heading_is_only_a_visual_crop(self):
        # 목적/방법: 중심 hit가 없는 제목/화살표는 읽기만 한다.
        # 제목 판독이 성공해도 채팅 탭 클릭은 허용하지 않는다.
        heading=[3,88,36,50,25,50019,0,1,1,0,0]
        arrow=[4,122,41,16,16,50000,0,1,3,0,0]
        tab=[5,6,82,56,56,50019,0,1,1,0,0]
        data={**self.data,"rows":[heading,arrow,tab],"png":""}
        blank=Image.new("RGB",(1280,800),"white")
        def read(_frame,area):
            return ("채팅",None) if area==(86,34,122,63) else ("",None)
        with patch.object(nav,"_crop",return_value=blank),patch.object(nav.AutoSelfRoom,"_search_label",side_effect=read), \
             patch.object(nav.AutoSelfRoom,"header",return_value=None):
            self.assertFalse(nav.visually_chat(data))
            self.assertTrue(nav.visually_chat(data,structural=True))
        with self.assertRaises(nav.NavigationError):
            nav.target(data,"chat_tab")

    def test_keyboard_only_replaces_verified_search_without_click_toggle_or_repaint(self):
        # 목적/방법: 원래 검색 결과가 열린 채로 유효한 실제 커서만 있다.
        # 사전·사후 동일 Edit를 검증하고 정확한 한글·이모지를 네이티브로
        # 한 번만 입력하며 X11 붙여넣기·검색창 토글은 호출하지 않는다.
        shell=Shell(10,20,"start","카카오톡",1280,800)
        data={**self.data,"bounds":[40,20,1280,800],"_native_search_caret":self.caret,"_verified_visual_chat":True}
        exact={**data,"rows":[[*self.edit[:-1],16384]]}
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        name="합성(이름)🩷"
        with patch.object(room,"_observe",side_effect=[data,data,exact]),patch.object(room,"_guard_shell"), \
             patch.object(room,"_click_main") as click,patch.object(h.AutoSelfRoom,"repaint") as repaint, \
             patch.object(h,"_run",return_value=b"search_input_exact\n") as command, \
             patch.object(h,"temporary_clipboard") as clipboard,patch.object(h.time,"sleep"):
            self.assertEqual(room._prepare_search_once(shell,name,authorize=Mock()),(shell,exact,True))
        command.assert_called_once_with("wine","/opt/kakao/kakao-accessibility.exe","replace_search_query",
                                        name,"162,103,1206,122",timeout=9)
        room.desktop.press.assert_not_called()
        room.native.shortcut.assert_not_called()
        clipboard.assert_not_called()
        click.assert_not_called()
        repaint.assert_not_called()
        with self.assertRaises(nav.NavigationError):
            nav.target(data,"query_self")

    def test_owned_search_and_real_caret_choose_clipboard_before_win32(self):
        # 목적/방법: 독립된 두 증거가 같은 Edit를 가리키면 확인된 같은 입력칸만
        # 한 번 클릭하고, Win32 입력을 병행하지 않고 X 붙여넣기한다.
        shell=Shell(10,20,"start","카카오톡",1280,800)
        owned=[*self.edit[:-1],48|16384]
        data={**self.data,"rows":[owned],"_native_search_caret":self.caret,"_verified_visual_chat":True}
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        with patch.object(room,"_observe",return_value=data),patch.object(room,"_guard_shell"), \
             patch.object(room,"_click_main") as click,patch.object(h.time,"sleep"), \
             patch.object(h,"temporary_clipboard",return_value=nullcontext()) as clip,patch.object(h,"_run") as write:
            self.assertTrue(room._prepare_search_once(shell,"합성방",authorize=Mock())[2])
        click.assert_called_once()
        self.assertEqual(click.call_args.args[:3],(shell,data,owned))
        write.assert_not_called()
        clip.assert_called_once_with("합성방".encode())
        self.assertEqual([call.args for call in room.desktop.press.call_args_list],[("ctrl+a",),("ctrl+v",)])

    def test_click_activates_search_before_delayed_wine_paste_and_exact_readback(self):
        # 목적/방법: Ctrl+V가 반환된 뒤 Wine이 X 선택을 읽는 상황을 재현한다.
        # 앱이 같은 Edit 클릭 후에만 X 키를 받으며, xclip이 살아 있는 동안에만
        # 새 검색어가 반영되는 상태를 재현한다. Ctrl+C는 해제 뒤에만 허용한다.
        shell=Shell(10,20,"start","카카오톡",1280,800)
        strong={**self.data,"rows":[[*self.edit[:-1],48]],"_native_search_caret":self.caret,
                "_verified_visual_chat":True}
        requested="합성 새 방"
        field="이전 검색어"
        owner=None
        pending=False
        activated=False
        events=[]
        desktop=Mock()
        native=NativeSearch()
        native.desktop=desktop
        room=h.HybridRoom(desktop=desktop,native=native)

        @contextmanager
        def xclip(payload):
            nonlocal owner
            owner=payload
            events.append("claim")
            try:
                yield
            finally:
                owner=None
                events.append("release")

        def activate(*_args):
            nonlocal activated
            activated=True
            events.append("activate")

        def key(keys):
            nonlocal pending
            events.append(keys)
            if keys=="ctrl+v" and activated:
                pending=True  # X key sent; Wine has not fetched the selection yet.

        def delayed_selection(_seconds):
            nonlocal pending,field
            if pending:
                if owner is not None:
                    field=owner.decode("utf-8")
                    events.append("consume")
                pending=False

        def copied(*,timeout):
            self.assertIsNone(owner, "copy would supersede the active paste selection")
            events.append("copy")
            return field

        desktop.press.side_effect=key
        desktop.copy_selection.side_effect=copied
        with patch.object(room,"_observe",return_value=strong),patch.object(room,"_guard_shell"), \
             patch.object(native,"guard"),patch.object(native,"activate"), \
             patch.object(h,"temporary_clipboard",side_effect=xclip), \
             patch.object(h.time,"sleep",side_effect=delayed_selection), \
             patch.object(h,"_run") as native_write,patch.object(room,"_click_main",side_effect=activate) as click:
            self.assertEqual(room._prepare_search_once(shell,requested,authorize=Mock()),
                             (shell,strong,True))
        self.assertEqual(field,requested)
        self.assertEqual(events,["activate","claim","ctrl+a","ctrl+v","consume","release",
                                 "Home","shift+End","copy","Right"])
        native_write.assert_not_called()
        click.assert_called_once()

    def test_clipboard_transport_never_pastes_after_either_search_proof_is_lost(self):
        # 목적/방법: 클릭, 클립보드 준비, 전체 선택 직후 각각 전체 소유권을 재확인한다.
        # 하나라도 사라지면 다른 입력 모드를 시도하지 않는다.
        shell=Shell(10,20,"start","카카오톡",1280,800)
        weak={**self.data,"_native_search_caret":self.caret,"_verified_visual_chat":True}
        strong={**weak,"rows":[[*self.edit[:-1],48]]}
        for frames,key_count in (([strong,strong,weak],0),([strong,strong,strong,weak],0),
                                 ([strong,strong,strong,strong,weak],1)):
            room=h.HybridRoom(desktop=Mock(),native=Mock())
            with self.subTest(key_count=key_count),patch.object(room,"_observe",side_effect=frames), \
                 patch.object(room,"_guard_shell"),patch.object(h,"temporary_clipboard",return_value=nullcontext()), \
                 patch.object(h,"_run") as native,patch.object(room,"_click_main") as click, \
                 self.assertRaisesRegex(h.NamedChatError,"search_text_unverified"):
                room._prepare_search_once(shell,"합성방",authorize=Mock())
            native.assert_not_called()
            click.assert_called_once()
            self.assertEqual([call.args for call in room.desktop.press.call_args_list],[("ctrl+a",)]*key_count)

    def test_clipboard_transport_requires_actual_query_readback(self):
        # 목적/방법: 붙여넣기 수행만으로는 검색 성공이 아니다. 읽기 실패 뒤 Win32 입력이나 열기를 하지 않는다.
        shell=Shell(10,20,"start","카카오톡",1280,800)
        strong={**self.data,"rows":[[*self.edit[:-1],48]],"_native_search_caret":self.caret,"_verified_visual_chat":True}
        for review in (True,False):
            room=h.HybridRoom(desktop=Mock(),native=Mock())
            room.native.verify_query.side_effect=ClosedRoomError("search_text_unverified")
            with self.subTest(review=review),patch.object(room,"_observe",return_value=strong), \
                 patch.object(room,"_guard_shell"),patch.object(h.time,"sleep"), \
                 patch.object(room,"_click_main") as click, \
                 patch.object(h,"temporary_clipboard",return_value=nullcontext()),patch.object(h,"_run") as native, \
                 patch.object(room,"select_open") as opener:
                if review:
                    self.assertFalse(room._prepare_search_once(shell,"합성방",authorize=Mock(),require_exact_query=True)[2])
                else:
                    with self.assertRaisesRegex(h.NamedChatError,"search_text_unverified"):
                        room._prepare_search_once(shell,"합성방",authorize=Mock())
            native.assert_not_called()
            click.assert_called_once()
            opener.assert_not_called()
            self.assertEqual(room.desktop.press.call_count,2)

    def test_unverified_search_click_cannot_stage_clipboard_or_try_another_transport(self):
        # 목적/방법: 확인된 Edit가 보이더라도, 클릭 단계의 현 포인터 소유권
        # 검사가 실패하면 키·클립보드·다른 네이티브 호출을 하지 않는다.
        shell=Shell(10,20,"start","카카오톡",1280,800)
        strong={**self.data,"rows":[[*self.edit[:-1],48]],"_native_search_caret":self.caret,
                "_verified_visual_chat":True}
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        with patch.object(room,"_observe",return_value=strong),patch.object(room,"_guard_shell"), \
             patch.object(room,"_click_main",side_effect=h.NamedChatError("hybrid_control_unverified",409)) as click, \
             patch.object(h,"temporary_clipboard") as clip,patch.object(h,"_run") as native, \
             self.assertRaisesRegex(h.NamedChatError,"search_text_unverified"):
            room._prepare_search_once(shell,"합성방",authorize=Mock())
        click.assert_called_once()
        clip.assert_not_called()
        native.assert_not_called()
        room.desktop.press.assert_not_called()
        room.native.verify_query.assert_not_called()

    def test_lost_native_caret_never_retypes_or_reuses_result(self):
        # 목적/방법: 입력 전후에 현재 검색 Edit를 못 찾으면 새 쓰기나 클릭 없이 거부한다.
        shell=Shell(10,20,"start","카카오톡",1280,800)
        data={**self.data,"_native_search_caret":self.caret,"_verified_visual_chat":True}
        lost={**self.data,"_verified_visual_chat":True}
        for frames,write_count in (([data,lost],0),([data,data,lost],1)):
            room=h.HybridRoom(desktop=Mock(),native=Mock())
            with self.subTest(write_count=write_count),patch.object(room,"_observe",side_effect=frames), \
                 patch.object(room,"_guard_shell"),patch.object(room,"_click_main") as click, \
                 patch.object(h,"_run",return_value=b"search_input_unconfirmed") as write,patch.object(h.time,"sleep"), \
                 self.assertRaisesRegex(h.NamedChatError,"hybrid_search_field_unverified"):
                room._prepare_search_once(shell,"합성 이름",authorize=Mock())
            click.assert_not_called()
            self.assertEqual(write.call_count,write_count)
            room.desktop.press.assert_not_called()

    def test_unconfirmed_native_replacement_never_automatically_opens_stale_query(self):
        # 목적/방법: 오래된 검색어에 대한 읽기 실패는 자동 열기를 막고,
        # 검토 경로에도 확인 값이 아니라 미확인 값으로만 넘긴다.
        shell=Shell(10,20,"start","카카오톡",1280,800)
        data={**self.data,"_native_search_caret":self.caret,"_verified_visual_chat":True}
        for review in (False,True):
            room=h.HybridRoom(desktop=Mock(),native=Mock())
            room.native.verify_query.side_effect=ClosedRoomError("search_text_unverified")
            with self.subTest(review=review),patch.object(room,"_observe",return_value=data), \
                 patch.object(room,"_guard_shell"),patch.object(h,"_run",return_value=b"search_input_unconfirmed") as write, \
                 patch.object(h.time,"sleep"),patch.object(room,"select_open") as opener:
                if review:
                    self.assertFalse(room._prepare_search_once(shell,"합성 이름",authorize=Mock(),require_exact_query=True)[2])
                else:
                    with self.assertRaisesRegex(h.NamedChatError,"search_text_unverified"):
                        room._prepare_search_once(shell,"합성 이름",authorize=Mock())
            opener.assert_not_called()
            write.assert_called_once()
            room.desktop.press.assert_not_called()

    def test_partial_native_write_error_does_not_retry_or_fall_back(self):
        # 목적/방법: Unicode 입력 일부의 결과를 확인하지 못하면 어떤 대체 경로로도 재입력하지 않는다.
        shell=Shell(10,20,"start","카카오톡",1280,800)
        data={**self.data,"_native_search_caret":self.caret,"_verified_visual_chat":True}
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        with patch.object(room,"_observe",return_value=data),patch.object(room,"_guard_shell"), \
             patch.object(h,"_run",side_effect=DesktopCommandError("partial",kind="exit",returncode=99)) as write, \
             patch.object(h,"temporary_clipboard") as clipboard, \
             self.assertRaisesRegex(h.NamedChatError,"search_text_unverified"):
            room._prepare_search_once(shell,"합성 이름",authorize=Mock(),require_exact_query=True)
        write.assert_called_once()
        clipboard.assert_not_called()
        room.desktop.press.assert_not_called()
        room.native.verify_query.assert_not_called()


    def test_definite_prekey_rejection_can_fall_back_to_fresh_owned_search(self):
        # 목적/방법: 키를 하나도 안 보낸 초점 실패 92/93일 때만 현재 같은 행을 클릭하고 클립보드로 한 번 바꾼다.
        shell=Shell(10,20,"start","카카오톡",1280,800)
        owned=[*self.edit[:-1],48]
        data={**self.data,"rows":[owned],"_native_search_caret":self.caret,"_verified_visual_chat":True}
        exact={**data,"rows":[[*owned[:-1],48|16384]]}
        weak={**data,"rows":[self.edit]}
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        for code in (92,93):
            with self.subTest(code=code),patch.object(room,"_observe",side_effect=[weak,weak,data,exact]), \
                 patch.object(room,"_guard_shell"),patch.object(room,"_click_main",return_value=(640,92)) as click, \
                 patch.object(h.AutoSelfRoom,"repaint"),patch.object(h.time,"sleep"), \
                 patch.object(h,"temporary_clipboard",return_value=nullcontext()) as clip, \
                 patch.object(h,"_run",side_effect=DesktopCommandError("pre-key",kind="exit",returncode=code)) as native:
                self.assertTrue(room._prepare_search_once(shell,"합성방",authorize=Mock())[2])
                self.assertEqual([call.args for call in room.desktop.press.call_args_list],
                                 [("ctrl+a",),("ctrl+v",)])
                room.desktop.press.reset_mock()
            native.assert_called_once()
            clip.assert_called_once_with("합성방".encode())
            click.assert_called_once()

    def test_prekey_rejection_never_falls_back_to_weak_or_changed_row(self):
        # 목적/방법: 사전 실패가 확실해도 새로 소유권/동일 좌표를 확인 못 하면 클릭하거나 입력하지 않는다.
        shell=Shell(10,20,"start","카카오톡",1280,800)
        owned=[*self.edit[:-1],48]
        data={**self.data,"rows":[owned],"_native_search_caret":self.caret,"_verified_visual_chat":True}
        weak={**data,"rows":[self.edit]}
        moved={**data,"rows":[[16,124,83,*owned[3:]]]}
        for fresh in (weak,moved):
            room=h.HybridRoom(desktop=Mock(),native=Mock())
            with self.subTest(fresh=fresh),patch.object(room,"_observe",side_effect=[weak,weak,fresh,fresh]), \
                 patch.object(room,"_guard_shell"),patch.object(room,"_click_main") as click, \
                 patch.object(h.AutoSelfRoom,"repaint"),patch.object(h,"temporary_clipboard") as clip, \
                 patch.object(h,"_run",side_effect=DesktopCommandError("pre-key",kind="exit",returncode=92)), \
                 self.assertRaisesRegex(h.NamedChatError,"search_text_unverified"):
                room._prepare_search_once(shell,"합성방",authorize=Mock(),require_exact_query=True)
            click.assert_not_called()
            clip.assert_not_called()
            room.desktop.press.assert_not_called()

    def test_unsafe_or_uncertain_native_result_blocks_fallback_even_when_edit_owned(self):
        # 목적/방법: 편집 권한·보조키가 안전하지 않거나 일부 입력이 의심되면 다시 넣지 않는다.
        shell=Shell(10,20,"start","카카오톡",1280,800)
        owned=[*self.edit[:-1],48]
        data={**self.data,"rows":[owned],"_native_search_caret":self.caret,"_verified_visual_chat":True}
        weak={**data,"rows":[self.edit]}
        errors=[DesktopCommandError("partial",kind="exit",returncode=code) for code in (90,91,94,95,96,97,98,99)]
        errors.append(DesktopCommandError("timeout",kind="timeout"))
        for error in errors:
            room=h.HybridRoom(desktop=Mock(),native=Mock())
            with self.subTest(code=error.returncode),patch.object(room,"_observe",side_effect=[weak,weak,data]), \
                 patch.object(room,"_guard_shell"),patch.object(room,"_click_main") as click, \
                 patch.object(h,"temporary_clipboard") as clip,patch.object(h,"_run",side_effect=error) as native, \
                 self.assertRaisesRegex(h.NamedChatError,"search_text_unverified"):
                room._prepare_search_once(shell,"합성방",authorize=Mock(),require_exact_query=True)
            native.assert_called_once()
            click.assert_not_called()
            clip.assert_not_called()
            room.desktop.press.assert_not_called()

    def test_geometry_failure_after_owned_fallback_does_not_offer_a_retryable_code(self):
        # 목적/방법: 안전한 대체 붙여넣기 직후 크기가 바뀌어도 준비 단계가 다시 입력하지 않도록 중단한다.
        shell=Shell(10,20,"start","카카오톡",1280,800)
        owned=[*self.edit[:-1],48]
        data={**self.data,"rows":[owned],"_native_search_caret":self.caret,"_verified_visual_chat":True}
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        weak={**data,"rows":[self.edit]}
        with patch.object(room,"_observe",side_effect=[weak,weak,data]),patch.object(room,"_guard_shell"), \
             patch.object(room,"_click_main") as click,patch.object(h.time,"sleep"), \
             patch.object(h.AutoSelfRoom,"repaint",side_effect=h.NamedChatError("hybrid_window_geometry_changed")), \
             patch.object(h,"temporary_clipboard",return_value=nullcontext()), \
             patch.object(h,"_run",side_effect=DesktopCommandError("pre-key",kind="exit",returncode=92)), \
             self.assertRaisesRegex(h.NamedChatError,"search_text_unverified"):
            room._prepare_search_once(shell,"합성방",authorize=Mock())
        click.assert_called_once()
        self.assertEqual(room.desktop.press.call_count,2)


    def test_verified_provider_alias_receipts_can_complete_without_pointer(self):
        # 목적/방법: 동일 Edit/검증된 네이티브 래퍼 증명은 실제 접근성 입력 한 번만 사용한다.
        shell=Shell(10,20,"start","카카오톡",1280,800)
        data={**self.data,"_native_search_caret":self.caret,"_verified_visual_chat":True}
        exact={**data,"rows":[[*self.edit[:-1],16384]]}
        for raw in (b"search_input_exact uia_edit_alias 50004",
                    b"search_input_exact uia_native_root_wrapper 50033",
                    b"search_input_exact uia_owned_virtual_pane 50033"):
            room=h.HybridRoom(desktop=Mock(),native=Mock())
            with self.subTest(raw=raw),patch.object(room,"_observe",side_effect=[data,data,exact]), \
                 patch.object(room,"_guard_shell"),patch.object(h.time,"sleep"), \
                 patch.object(room,"_click_main") as click,patch.object(h.AutoSelfRoom,"repaint") as remap, \
                 patch.object(h,"_run",return_value=raw) as write:
                self.assertTrue(room._prepare_search_once(shell,"합성방",authorize=Mock())[2])
            write.assert_called_once()
            click.assert_not_called()
            remap.assert_not_called()
            room.desktop.press.assert_not_called()

    def test_native_focus_receipt_allows_one_remap_then_only_new_owned_target(self):
        # 목적/방법: 독립적인 실제 창을 한 번 재표시한 뒤 같은 위치에서 소유권이 회복돼야 입력한다.
        shell=Shell(10,20,"start","카카오톡",1280,800)
        weak={**self.data,"_native_search_caret":self.caret,"_verified_visual_chat":True}
        owned={**weak,"rows":[[*self.edit[:-1],48]]}
        exact={**owned,"rows":[[*self.edit[:-1],48|16384]]}
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        with patch.object(room,"_observe",side_effect=[weak,weak,weak,owned,exact]), \
             patch.object(room,"_guard_shell"),patch.object(h.time,"sleep"), \
             patch.object(room,"_click_main") as click,patch.object(h.AutoSelfRoom,"repaint") as remap, \
             patch.object(h,"temporary_clipboard",return_value=nullcontext()), \
             patch.object(h,"_run",return_value=b"search_prekey_focus 50033 wrapper_rect_mismatch") as write:
            self.assertTrue(room._prepare_search_once(shell,"합성방",authorize=Mock())[2])
        write.assert_called_once()  # Never run native replace after remap.
        click.assert_called_once()
        self.assertEqual(click.call_args.args[1],owned)
        self.assertEqual(remap.call_count,2)  # Once before input, once legacy refresh after paste.
        self.assertEqual([call.args for call in room.desktop.press.call_args_list],[("ctrl+a",),("ctrl+v",)])

    def test_concrete_conflict_and_forged_receipts_are_not_recoverable(self):
        # 목적/방법: 다른 HWND, 안전하지 않은 Edit, 정의되지 않은 응답은 재표시나 입력을 하지 않는다.
        shell=Shell(10,20,"start","카카오톡",1280,800)
        data={**self.data,"_native_search_caret":self.caret,"_verified_visual_chat":True}
        for raw in (b"search_prekey_focus 50004 concrete_owner_conflict",
                    b"search_prekey_focus 50004 edit_alias_not_focused_or_writable",
                    b"search_prekey_focus 50033 unknown",
                    b"search_input_exact unknown_method 50004",
                    b"search_input_exact uia_owned_virtual_pane 50004",
                    b"search_prekey_focus 14 wrapper_rect_mismatch"):
            room=h.HybridRoom(desktop=Mock(),native=Mock())
            with self.subTest(raw=raw),patch.object(room,"_observe",return_value=data), \
                 patch.object(room,"_guard_shell"),patch.object(h.time,"sleep"), \
                 patch.object(room,"_click_main") as click,patch.object(h.AutoSelfRoom,"repaint") as remap, \
                 patch.object(h,"_run",return_value=raw), \
                 self.assertRaisesRegex(h.NamedChatError,"search_text_unverified"):
                room._prepare_search_once(shell,"합성방",authorize=Mock())
            click.assert_not_called()
            remap.assert_not_called()
            room.desktop.press.assert_not_called()


    def test_native_virtual_pane_overlay_refusal_cannot_type_after_bounded_remap(self):
        # 목적/방법: Pane 아래 실제 Edit의 소유 위치를 못 확인했고 재표시 후에도
        # 강하게 소유된 행이 없으면 마우스를 만지거나 키를 넣지 않는다.
        shell=Shell(10,20,"start","카카오톡",1280,800)
        weak={**self.data,"_native_search_caret":self.caret,"_verified_visual_chat":True}
        for receipt in (b"search_prekey_focus 50033 virtual_pane_rect_mismatch",
                        b"search_prekey_focus 50033 virtual_pane_edit_hit_unverified"):
            room=h.HybridRoom(desktop=Mock(),native=Mock())
            with self.subTest(receipt=receipt),patch.object(room,"_observe",return_value=weak), \
                 patch.object(room,"_guard_shell"),patch.object(room,"_click_main") as click, \
                 patch.object(h.AutoSelfRoom,"repaint") as remap,patch.object(h,"_run",return_value=receipt) as write, \
                 self.assertRaisesRegex(h.NamedChatError,"search_text_unverified"):
                room._prepare_search_once(shell,"합성방",authorize=Mock())
            write.assert_called_once()
            remap.assert_called_once()
            click.assert_not_called()
            room.desktop.press.assert_not_called()

    def test_owned_fallback_reports_pointer_failure_without_content(self):
        # 목적/방법: 강한 Edit 확인 후에도 실제 X11 클릭이 먼저 실패하면
        # 단계명만 기록하고 다음 클립보드/키 동작을 실행하지 않는다.
        shell=Shell(10,20,"start","카카오톡",1280,800)
        data={**self.data,"rows":[[*self.edit[:-1],48]],
              "_native_search_caret":self.caret,"_verified_visual_chat":True}
        weak={**data,"rows":[self.edit]}
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        with patch.object(room,"_observe",side_effect=[weak,weak,data]),patch.object(room,"_guard_shell"), \
             patch.object(room,"_click_main",side_effect=h.NamedChatError("hybrid_control_unverified")), \
             patch.object(h,"temporary_clipboard") as clip, \
             patch.object(h,"_run",return_value=b"search_prekey_focus 50033 virtual_pane_edit_hit_unverified"), \
             patch("builtins.print") as log, \
             self.assertRaisesRegex(h.NamedChatError,"search_text_unverified"):
            room._prepare_search_once(shell,"합성방",authorize=Mock())
        lines=[call.args for call in log.call_args_list]
        self.assertIn(("KAKAO_HYBRID native_search_fallback pointer_attempt",),lines)
        self.assertIn(("KAKAO_HYBRID native_search_fallback blocked","hybrid_control_unverified"),lines)
        self.assertNotIn(("KAKAO_HYBRID native_search_fallback paste_issued",),lines)
        self.assertFalse(any("합성방" in str(line) for line in lines))
        clip.assert_not_called()
        room.desktop.press.assert_not_called()
