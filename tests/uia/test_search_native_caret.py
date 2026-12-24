import json
from contextlib import contextmanager, nullcontext
from itertools import count
from unittest import TestCase
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from app.uia import accessibility_navigation as nav
from app.uia import accessibility_overlay as overlay
from app.desktop import desktop_control as desktop_api
from app.handler import hybrid_room as h
from app.handler.closed_room_target import ClosedRoomError, NativeSearch, Shell, copy_guarded_search
from app.desktop.desktop_control import DesktopCommandError


class NativeCaretTests(TestCase):
    def setUp(self):
        self.edit=[16,122,83,1044,19,50004,0,1,0,0,0]
        self.data={"bounds":[0,0,1280,800],"rows":[self.edit]}
        self.caret=[16,170,83,1,19]

    def test_guarded_copy_refuses_moved_focus_before_copy(self):
        # 목적/방법: 실제 Ctrl+C를 보내기 직전에 Edit가 바뀌면
        # 이전 검색값을 읽지도, 다른 필드에서 선택을 정리하지도 않는다.
        control=Mock()
        checked=Mock(side_effect=[None,None,None,h.DesktopError("search_copy_owner_changed")])
        def copy(*,guard,timeout):
            guard()
            self.fail("다른 Edit로 Ctrl+C 전송")
        control.copy_selection.side_effect=copy
        with self.assertRaisesRegex(h.DesktopError,"search_copy_owner_changed"):
            copy_guarded_search(control,checked,"편집칸")
        self.assertEqual([c.args[0] for c in control.press.call_args_list],["Home","shift+End"])

    def test_guarded_copy_rejects_stale_value_even_with_matching_name_prefix(self):
        # 목적/방법: 클립보드 과거 값이나 이모지 빠진 이름을 정확 일치로 처리하지 않는다.
        control=Mock()
        control.copy_selection.return_value="합성 이름"
        self.assertEqual(copy_guarded_search(control,Mock(),"합성 이름🩷"),"mismatch")
        self.assertEqual([c.args[0] for c in control.press.call_args_list],["Home","shift+End","Right"])

    def test_clipboard_marker_does_not_count_as_copy_and_moved_focus_blocks_ctrl_c(self):
        # 목적/방법: 검사 마커가 그대로면 실제 선택 복사가 없었다.
        # 마커 설정 직후 창이 바뀐 경우에는 Ctrl+C 자체를 보내지 않는다.
        desktop=desktop_api.DesktopControl()
        marker=[]
        with patch.object(desktop_api,"desktop_transaction",return_value=nullcontext()), \
             patch.object(desktop,"set_clipboard",side_effect=marker.append), \
             patch.object(desktop,"get_clipboard",side_effect=lambda **_:marker[-1]), \
             patch.object(desktop,"press") as keys:
            with self.assertRaisesRegex(h.DesktopError,"copy could not be confirmed"):
                desktop.copy_selection(timeout=.01,guard=Mock())
            keys.assert_called_once_with("ctrl+c")
            keys.reset_mock()
            guard=Mock(side_effect=[None,h.DesktopError("verified_focus_changed")])
            with self.assertRaisesRegex(h.DesktopError,"verified_focus_changed"):
                desktop.copy_selection(timeout=.01,guard=guard)
            keys.assert_not_called()

    def test_clipboard_failure_receipts_distinguish_marker_key_read_and_timeout(self):
        # 목적/방법: 쓰기·마커 검증·Ctrl+C·응답 단계별로 실패를 주입해
        # 고정 코드만 남기고 과거 클립보드 값을 반환하지 않는지 확인.
        desktop=desktop_api.DesktopControl()
        scenarios=(
            ("marker_write_failed",False),("marker_read_failed",False),
            ("marker_unverified",False),("copy_key_unconfirmed",True),
            ("copy_read_failed",True),("copy_marker_unchanged_timeout",True),
        )
        for reason,dispatch in scenarios:
            marker=[]
            sent=[]
            def write(value):
                if reason=="marker_write_failed":
                    raise h.DesktopError("clipboard data not for logs")
                marker.append(value)
            def read(**_):
                if reason=="marker_read_failed" or (sent and reason=="copy_read_failed"):
                    raise h.DesktopError("clipboard read did not yield a value")
                if reason=="marker_unverified":
                    return "stale clipboard value"
                return marker[-1]
            def press(key):
                sent.append(key)
                if reason=="copy_key_unconfirmed":
                    raise h.DesktopError("clipboard key outcome unknown")
            clock=count(0,.05)
            with self.subTest(reason=reason),patch.object(desktop_api,"desktop_transaction",return_value=nullcontext()), \
                 patch.object(desktop,"set_clipboard",side_effect=write), \
                 patch.object(desktop,"get_clipboard",side_effect=read), \
                 patch.object(desktop,"press",side_effect=press), \
                 patch.object(desktop_api.time,"monotonic",side_effect=lambda:next(clock)), \
                 patch.object(desktop_api.time,"sleep"):
                with self.assertRaises(desktop_api.ClipboardProofError) as failed:
                    desktop.copy_selection(timeout=.2,guard=Mock())
                self.assertEqual(failed.exception.reason,reason)
                self.assertNotIn("clipboard data not for logs",str(failed.exception))
            self.assertEqual(sent,["ctrl+c"] if dispatch else [])

    def test_search_copy_selection_failure_does_not_retry_or_read_clipboard(self):
        # 목적/방법: 선택 끝을 확인하지 못하면 Ctrl+C나 재입력을 시도하지 않는다.
        control=Mock()
        control.press.side_effect=[None,h.DesktopError("selection unconfirmed")]
        receipt=Mock()
        self.assertEqual(copy_guarded_search(control,Mock(),"확인할 값",receipt=receipt),"blocked")
        receipt.assert_called_once_with("selection_range_unconfirmed")
        control.copy_selection.assert_not_called()
        self.assertEqual([c.args[0] for c in control.press.call_args_list],["Home","shift+End"])

    def test_search_native_read_connects_exact_edit_to_fixed_provenance(self):
        # 목적/방법: 검색칸 전체 좌표를 넘기고 네이티브 고정 영수증만
        # 사용한다. 충돌 또는 소유권 없는 결과를 일치로 해석하지 않는다.
        shell=Shell(10,20,"start","카카오톡",1280,800)
        owned=[*self.edit[:-1],48]
        data={**self.data,"rows":[owned],"_native_search_caret":self.caret,"_verified_visual_chat":True}
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        values=((b"search_value_read msaa","msaa_value"),(b"search_value_read conflict","mismatch"),
                (b"search_value_read unexpected-value","blocked"))
        for evidence,expected in values:
            with self.subTest(expected=expected),patch.object(room,"_guard_shell"), \
                 patch.object(h,"_run",return_value=evidence) as native:
                self.assertEqual(room._native_read_search_value(shell,data,owned,"합성 이름🩷",Mock()),expected)
                native.assert_called_once_with("wine","/opt/kakao/kakao-accessibility.exe","read_search_value",
                                               "합성 이름🩷","122,83,1166,102",timeout=5,expected_xid=shell.id)
        room.desktop.press.assert_not_called()

    def test_readback_after_resize_does_not_repeat_an_attempted_copy(self):
        # 목적/방법: 첫 복사 실패 뒤 같은 창을 다시 관찰해도 쓰기와 복사
        # 키를 다시 보내지 않는다. 새 네이티브 증거 조회만 가능하다.
        shell=Shell(10,20,"start","카카오톡",1280,800)
        owned=[*self.edit[:-1],48]
        data={**self.data,"rows":[owned],"_native_search_caret":self.caret,"_verified_visual_chat":True}
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        used=[False]
        with patch.object(room,"_native_read_search_value",return_value="unavailable") as read, \
             patch.object(h,"copy_guarded_search",return_value="unavailable") as copy:
            for _ in range(2):
                self.assertEqual(room._owned_search_readback(
                    shell,data,owned,"합성 검색",Mock(),lambda:data,copy_used=used),"unavailable")
        self.assertEqual(read.call_count,2)
        copy.assert_called_once()
        room.desktop.press.assert_not_called()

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
                                        name,"162,103,1206,122",timeout=9,expected_xid=shell.id)
        room.desktop.press.assert_not_called()
        room.native.shortcut.assert_not_called()
        clipboard.assert_not_called()
        click.assert_not_called()
        repaint.assert_not_called()
        with self.assertRaises(nav.NavigationError):
            nav.target(data,"query_self")

    def test_owned_search_and_real_caret_choose_clipboard_before_win32(self):
        # 목적/방법: 독립된 두 증거가 같은 Edit를 가리키면 클릭이나 Win32 키 없이 X 붙여넣기만 한 번 한다.
        shell=Shell(10,20,"start","카카오톡",1280,800)
        owned=[*self.edit[:-1],48|16384]
        data={**self.data,"rows":[owned],"_native_search_caret":self.caret,"_verified_visual_chat":True}
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        with patch.object(room,"_observe",return_value=data),patch.object(room,"_guard_shell"), \
             patch.object(room,"_click_main") as click,patch.object(h.time,"sleep"), \
             patch.object(h,"temporary_clipboard",return_value=nullcontext()) as clip,patch.object(h,"_run") as write:
            self.assertTrue(room._prepare_search_once(shell,"합성방",authorize=Mock())[2])
        click.assert_not_called()
        write.assert_not_called()
        clip.assert_called_once_with("합성방".encode())
        self.assertEqual([call.args for call in room.desktop.press.call_args_list],[("ctrl+a",),("ctrl+v",)])

    def test_clipboard_owner_survives_delayed_wine_paste_until_exact_readback(self):
        # 목적/방법: Ctrl+V가 반환된 뒤 Wine이 X 선택을 읽는 상황을 재현한다.
        # xclip이 살아 있는 동안만 새 검색어가 반영되고, Ctrl+C는 해제 뒤 허용한다.
        shell=Shell(10,20,"start","카카오톡",1280,800)
        strong={**self.data,"rows":[[*self.edit[:-1],48]],"_native_search_caret":self.caret,
                "_verified_visual_chat":True}
        requested="합성 새 방"
        field="이전 검색어"
        owner=None
        pending=False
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

        def key(keys):
            nonlocal pending
            events.append(keys)
            if keys=="ctrl+v":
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
             patch.object(h,"_run") as native_write,patch.object(room,"_click_main") as click:
            self.assertEqual(room._prepare_search_once(shell,requested,authorize=Mock()),
                             (shell,strong,True))
        self.assertEqual(field,requested)
        self.assertEqual(events,["claim","ctrl+a","ctrl+v","consume","release",
                                 "Home","shift+End","copy","Right"])
        native_write.assert_not_called()
        click.assert_not_called()

    def test_clipboard_transport_never_pastes_after_either_search_proof_is_lost(self):
        # 목적/방법: 클립보드 준비 및 전체 선택 뒤 다시 소유권을 확인한다. 사라지면 입력 모드를 바꾸지 않는다.
        shell=Shell(10,20,"start","카카오톡",1280,800)
        weak={**self.data,"_native_search_caret":self.caret,"_verified_visual_chat":True}
        strong={**weak,"rows":[[*self.edit[:-1],48]]}
        for frames,key_count in (([strong,strong,weak],0),([strong,strong,strong,weak],1)):
            room=h.HybridRoom(desktop=Mock(),native=Mock())
            with self.subTest(key_count=key_count),patch.object(room,"_observe",side_effect=frames), \
                 patch.object(room,"_guard_shell"),patch.object(h,"temporary_clipboard",return_value=nullcontext()), \
                 patch.object(h,"_run") as native,patch.object(room,"_click_main") as click, \
                 self.assertRaisesRegex(h.NamedChatError,"search_text_unverified"):
                room._prepare_search_once(shell,"합성방",authorize=Mock())
            native.assert_not_called()
            click.assert_not_called()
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
                 patch.object(h,"temporary_clipboard",return_value=nullcontext()),patch.object(h,"_run") as native, \
                 patch.object(room,"select_open") as opener:
                if review:
                    self.assertFalse(room._prepare_search_once(shell,"합성방",authorize=Mock(),require_exact_query=True)[2])
                else:
                    with self.assertRaisesRegex(h.NamedChatError,"search_text_unverified"):
                        room._prepare_search_once(shell,"합성방",authorize=Mock())
            native.assert_not_called()
            opener.assert_not_called()
            self.assertEqual(room.desktop.press.call_count,2)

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
        with patch.object(room,"_observe",side_effect=[weak,weak,data,h.NamedChatError("hybrid_window_geometry_changed")]),patch.object(room,"_guard_shell"), \
             patch.object(room,"_click_main") as click,patch.object(h.time,"sleep"), \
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
        remap.assert_not_called()  # Reobserve ownership without touching a painted window.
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
            remap.assert_not_called()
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

    def test_stale_search_repaints_once_and_rechecks_without_second_paste(self):
        # 목적/방법: 첫 프레임은 오래된 모습이다. 같은 창 크기를 바꾼 후 새 정확한 접근성 값만 통과한다.
        window=Shell(10,20,"start","카카오톡",400,640)
        maximized=Shell(10,20,"start","카카오톡",1280,800)
        owned=[16,122,83,164,19,50004,0,1,0,0,48]
        normal={"bounds":[440,80,400,640],"rows":[owned],"_native_search_caret":self.caret,
                "_verified_visual_chat":True}
        fresh={**self.data,"rows":[[*self.edit[:-1],48|16384]],"_verified_visual_chat":True}
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        room.native.verify_query.side_effect=ClosedRoomError("search_text_unverified")
        receipts=[{"state":"observed","mode":"normal","geometry":{"after":[400,640]}},
                  {"state":"changed","mode":"maximized","geometry":{"before":[400,640],"after":[1280,800]}}]
        with patch.object(room,"_observe",side_effect=[normal]*6+[fresh]), \
             patch.object(room,"_guard_shell",return_value=(440,80,400,640)), \
             patch.object(room,"_owned_search_readback",return_value="unavailable"), \
             patch.object(h,"shell_identity",return_value=maximized),patch.object(h.time,"sleep"), \
             patch.object(h,"temporary_clipboard",return_value=nullcontext()) as clip, \
             patch.object(h.window_maximize,"display_mode",side_effect=receipts) as resize:
            self.assertEqual(room._prepare_search_once(window,"테스트방",authorize=Mock(),recover_query_paint=True),
                             (maximized,fresh,True))
        clip.assert_called_once()
        self.assertEqual([c.args for c in room.desktop.press.call_args_list],[("ctrl+a",),("ctrl+v",)])
        self.assertEqual(resize.call_count,2)
        self.assertEqual(resize.call_args.args[1],"maximize")

    def test_repaint_window_identity_change_never_confirms_or_repeats(self):
        # 목적/방법: 화면 조정 뒤 다른 프로세스/창이면 같은 쿼리를 관측하거나 다시 입력하지 않는다.
        window=Shell(10,20,"start","카카오톡",400,640)
        changed=Shell(11,21,"new","카카오톡",1280,800)
        receipts=[{"state":"observed","mode":"normal","geometry":{"after":[400,640]}},
                  {"state":"changed","mode":"maximized","geometry":{"before":[400,640],"after":[1280,800]}}]
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        observer=Mock()
        with patch.object(room,"_guard_shell",return_value=(440,80,400,640)), \
             patch.object(h,"shell_identity",return_value=changed),patch.object(h.time,"sleep"), \
             patch.object(h.window_maximize,"display_mode",side_effect=receipts), \
             self.assertRaisesRegex(h.NamedChatError,"search_text_unverified"):
            room._repaint_search_readback(window,{}, "테스트방",Mock(),observer)
        observer.assert_not_called()
        room.desktop.press.assert_not_called()

    def test_repaint_uses_only_exact_crop_and_does_not_override_provider_conflict(self):
        # 목적/방법: UIA 값이 없을 때만 현재 최대화 검색칸을 비교하며
        # 기존 크기를 복원하거나 공백·이모지 차이를 허용하지 않는다.
        window=Shell(10,20,"start","카카오톡",1280,800)
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        receipt={"state":"observed","mode":"maximized","geometry":{"after":[1280,800]}}
        for flags,reads,exact,uses_ocr in ((48,{"합성방"},False,True),
                                           (48,{"합성방🩷"},True,True),
                                           (48|1024,{"합성방🩷"},False,False)):
            frame={"bounds":[0,0,1280,800],"rows":[[16,122,83,164,19,50004,0,1,0,0,flags]],
                   "_verified_visual_chat":True}
            with self.subTest(flags=flags,exact=exact),patch.object(room,"_guard_shell",return_value=(0,0,1280,800)), \
                 patch.object(h,"shell_identity",return_value=window),patch.object(h.time,"sleep"), \
                 patch.object(h.window_maximize,"display_mode",return_value=receipt) as display, \
                 patch.object(h,"_image"),patch.object(room,"_late_query_readback",return_value=(frame,"late_crop_exact" if exact else "unavailable")) as ocr:
                if flags&1024:
                    with self.assertRaisesRegex(h.NamedChatError,"search_text_unverified"):
                        room._repaint_search_readback(window,{},"합성방🩷",Mock(),lambda:frame)
                else:
                    self.assertEqual(room._repaint_search_readback(window,{}, "합성방🩷",Mock(),lambda:frame),
                                     (window,frame,exact))
                self.assertEqual(ocr.called,uses_ocr)
                display.assert_called_once()
                self.assertEqual(len(display.call_args.args),1)
        room.desktop.press.assert_not_called()
        room.native.verify_query.assert_not_called()
