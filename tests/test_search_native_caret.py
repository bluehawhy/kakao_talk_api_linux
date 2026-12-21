import json
from unittest import TestCase
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from app import accessibility_navigation as nav
from app import accessibility_overlay as overlay
from app import hybrid_room as h
from app.closed_room_target import ClosedRoomError, Shell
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

    def test_owned_search_with_real_caret_uses_same_native_replace(self):
        # 목적/방법: 접근성 소유 Edit를 다시 열어도 실제 커서가 이미 있으면 물리 클릭 없이 한 번 바꾼다.
        shell=Shell(10,20,"start","카카오톡",1280,800)
        owned=[*self.edit[:-1],48|16384]
        data={**self.data,"rows":[owned],"_native_search_caret":self.caret,"_verified_visual_chat":True}
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        with patch.object(room,"_observe",return_value=data),patch.object(room,"_guard_shell"), \
             patch.object(room,"_click_main") as click,patch.object(h.time,"sleep"), \
             patch.object(h,"_run",return_value=b"search_input_exact") as write:
            self.assertTrue(room._prepare_search_once(shell,"합성방",authorize=Mock())[2])
        click.assert_not_called()
        write.assert_called_once()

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
