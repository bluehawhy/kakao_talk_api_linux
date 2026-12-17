from contextlib import nullcontext
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw
from app import auto_self_room as a
from app.closed_room_target import Shell
from app.internal_draft import Focus
from app.screen_ocr import Word


class AutoSelfRoomTests(unittest.TestCase):
    NAME="ㅁㅅㅋㅋ"
    shell=Shell(4,17,"100","카카오톡",400,640)
    frame=a.Frame(Image.new("RGB",(400,640),"white"),90,70)
    def row(self,t,x,y):
        return [Word(t,91,x,y,18,11)]

    def test_proof_requires_exact_query_badge_and_only_row(self):
        # 목적: 다른 검색어, 나 표시 없음, 추가 후보가 있으면 방 행을 클릭할 수 없음.
        # 방법: 합성 OCR과 여분의 행 픽셀을 각각 공급하여 정확한 단일 항목만 서명.
        f=a.Frame(self.frame.image.copy(),90,70)
        query=[self.row(self.NAME,130,80)]
        right=[self.row("나",130,127)+self.row(self.NAME,154,127)]
        with patch.object(a,"_ocr",side_effect=[query,right]):
            self.assertEqual(a.AutoSelfRoom.proven_result(f,self.NAME,80)[0],(247,201))
        with patch.object(a,"_ocr",return_value=[self.row("다른 방",130,80)]):
            self.assertIsNone(a.AutoSelfRoom.proven_result(f,self.NAME,80))
        with patch.object(a,"_ocr",side_effect=[query,[self.row(self.NAME,156,127)],[]]):
            self.assertIsNone(a.AutoSelfRoom.proven_result(f,self.NAME,80))
        ImageDraw.Draw(f.image).rectangle((80,220,280,245),fill="black")
        with patch.object(a,"_ocr",side_effect=[query,right]):
            self.assertIsNone(a.AutoSelfRoom.proven_result(f,self.NAME,80))

    def test_only_server_inputs_and_new_native_self_window_verified(self):
        # 목적: 서버가 검색어를 입력하고 새 창을 확인하지만 메시지 입력/전송은 하지 않음.
        # 방법: 합성 빈 검색칸·안정 결과·정확한 네이티브 새 창으로 클릭 1회 절차 검증.
        gui,desktop=Mock(),Mock()
        server=a.AutoSelfRoom(desktop=desktop,native=gui)
        target=Focus(8,8,self.NAME,17,"100")
        with patch.object(a,"desktop_transaction",return_value=nullcontext()),patch.object(a,"_main_shell",return_value=self.shell),patch.object(
                server,"frame",return_value=self.frame),patch.object(server,"header",return_value=("채팅",44)),patch.object(
                server,"search_box",return_value=((260,155),80)),patch.object(server,"proven_result",return_value=((247,201),b"panel")),patch.object(
                a,"temporary_clipboard",return_value=nullcontext()) as clipboard,patch.object(a.time,"sleep"),patch.object(
                a,"verified_new_foreground",return_value=target):
            self.assertEqual(server.open(self.NAME,authorize=Mock()),target)
        clipboard.assert_not_called()
        self.assertEqual([c.args[0] for c in desktop.press.call_args_list],["U3141","U3145","U314B","U314B"])
        gui.choose.assert_called_once_with(self.shell,(247,201),2)

    def test_changed_search_proof_stops_before_choosing(self):
        # 목적: 검색 결과가 클릭 직전에 바뀌면 일치했던 전 프레임을 재사용하지 않음.
        # 방법: 동일한 두 프레임과 마지막 불일치 프레임을 제공하고 클릭 여부를 검사.
        gui,desktop=Mock(),Mock()
        server=a.AutoSelfRoom(desktop=desktop,native=gui)
        with patch.object(a,"desktop_transaction",return_value=nullcontext()),patch.object(a,"_main_shell",return_value=self.shell),patch.object(
                server,"frame",return_value=self.frame),patch.object(server,"header",return_value=("채팅",44)),patch.object(
                server,"search_box",return_value=((260,155),80)),patch.object(server,"proven_result",side_effect=[((247,201),b"panel"),((247,201),b"panel"),None]),patch.object(
                a,"temporary_clipboard",return_value=nullcontext()),patch.object(a.time,"sleep"):
            with self.assertRaisesRegex(a.AutoSelfError,"self_chat_result_unverified"):
                server.open(self.NAME,authorize=Mock())
        gui.choose.assert_not_called()

    def test_chat_tab_late_frame_never_clicks_a_contact(self):
        # 목적: 안 읽음 배지 기준 채팅 탭만 클릭하고 오래된 화면은 다음 프레임에서 재확인.
        # 방법: 친구-친구-채팅 순서의 합성 헤더와 흐림을 주입해 원래의 좌표와 1회만 클릭하는지 검사.
        gui,desktop=Mock(),Mock()
        server=a.AutoSelfRoom(desktop=desktop,native=gui)
        image=self.frame.image.copy()
        ImageDraw.Draw(image).rectangle((28,99,34,105),fill=(140,140,140))
        ImageDraw.Draw(image).ellipse((35,84,56,102),fill=(248,92,45))
        frame=a.Frame(image,90,70)
        with patch.object(a,"desktop_transaction",return_value=nullcontext()),patch.object(a,"_main_shell",return_value=self.shell),patch.object(
                server,"frame",return_value=frame),patch.object(server,"header",side_effect=[("친구",40),("친구",40),("채팅",40)]),patch.object(
                server,"repaint",return_value=frame) as repaint,patch.object(server,"search_box",return_value=None),patch.object(a.time,"sleep"),patch.object(server,"click_chat_tab") as click:
            with self.assertRaisesRegex(a.AutoSelfError,"self_chat_empty_search_unverified"):
                server.open(self.NAME,authorize=Mock())
        click.assert_called_once()
        self.assertEqual(click.call_args.args[:3],(self.shell,frame,(121,172)))
        repaint.assert_not_called()
        gui.choose.assert_not_called()

    def test_native_wine_click_only_after_confirmed_friend_view(self):
        # 목적: 마우스 탭 전환 실패 후에도 검색이나 메시지 전송 대신 Wine 탭 전환 한 번만 시도.
        # 방법: 오래된 친구 프레임 뒤 Wine 입력이 채팅 헤더를 보여주는 상황을 모의.
        gui,desktop=Mock(),Mock()
        server=a.AutoSelfRoom(desktop=desktop,native=gui)
        with patch.object(a,"desktop_transaction",return_value=nullcontext()),patch.object(a,"_main_shell",return_value=self.shell),patch.object(
                server,"frame",return_value=self.frame),patch.object(server,"header",side_effect=[("친구",40),("친구",40),("친구",40),("채팅",40)]),patch.object(
                server,"repaint",return_value=self.frame),patch.object(server,"search_box",return_value=None),patch.object(a.time,"sleep"),patch.object(server,"click_chat_tab"),patch.object(server,"wine_chat_tab",return_value=True) as wine:
            with self.assertRaisesRegex(a.AutoSelfError,"self_chat_empty_search_unverified"):
                server.open(self.NAME,authorize=Mock())
        desktop.press.assert_not_called()
        wine.assert_called_once()
        gui.choose.assert_not_called()


    def test_click_holds_button_only_after_verified_root_position(self):
        # 목적: 창 테두리에 영향받지 않고 실제 마우스 위치를 확인한 다음 버튼을 누름.
        # 방법: X11 위치 일치/불일치를 모의하고 누름/해제 횟수 및 중단 확인.
        gui,desktop=Mock(),Mock()
        server=a.AutoSelfRoom(desktop=desktop,native=gui)
        point=(122,173)
        for y,window in ((173,4),(151,4),(173,7)):
            with self.subTest(y=y,window=window),patch.object(a,"_geometry",return_value=(90,70,400,640)),patch.object(a.time,"sleep"),patch.object(a,"_pointer_path",return_value=((122,y),(1,2,window,8))),patch.object(a,"_run",return_value=b"") as run:
                if (y,window)==(173,4):
                    server.click_chat_tab(self.shell,self.frame,point,Mock())
                    self.assertEqual([c.args[1] for c in run.call_args_list],["mousemove","mousedown","mouseup"])
                else:
                    with self.assertRaisesRegex(a.AutoSelfError,"self_chat_tab_unverified"):
                        server.click_chat_tab(self.shell,self.frame,point,Mock())
                    self.assertEqual(run.call_count,1)

    def test_geometry_is_client_root_not_relative_to_openbox_frame(self):
        # 목적: 재배치된 Wine 창도 X11 절대 좌표를 사용하고 보이지 않는 창은 거부.
        # 방법: 다른 부모 상대 좌표를 섞고 지도 상태를 바꾼 합성 xwininfo 검사.
        info=b"  Absolute upper-left X: 90\n  Absolute upper-left Y: 70\n  Relative upper-left X: 2\n  Relative upper-left Y: 22\n  Width: 400\n  Height: 640\n  Map State: IsViewable\n"
        with patch.object(a,"_run",return_value=info):
            self.assertEqual(a._geometry(self.shell),(90,70,400,640))
        with patch.object(a,"_run",return_value=info.replace(b"IsViewable",b"IsUnmapped")):
            with self.assertRaisesRegex(a.AutoSelfError,"self_chat_window_unverified"):
                a._geometry(self.shell)


    def test_click_uses_visible_icon_pixel_when_original_pixel_is_occluded(self):
        # 목적: 다른 창이 가린 좌표를 클릭하지 않고 같은 아이콘의 노출 부분만 선택.
        # 방법: 첫 점은 다른 창, 두 번째 회색 점은 카카오 창의 하위 경로를 돌려준다.
        image=self.frame.image.copy()
        image.putpixel((27,104),(145,145,145))
        frame=a.Frame(image,90,70)
        server=a.AutoSelfRoom(desktop=Mock(),native=Mock())
        with patch.object(a,"_geometry",return_value=(90,70,400,640)),patch.object(a.time,"sleep"),patch.object(a,"_pointer_path",side_effect=[((122,173),(1,2,7)),((117,174),(1,2,4,8))]),patch.object(a,"_run",return_value=b"") as run:
            server.click_chat_tab(self.shell,frame,(122,173),Mock())
        self.assertEqual([c.args[1] for c in run.call_args_list],["mousemove","mousemove","mousedown","mouseup"])


    def test_native_click_fails_closed_on_win32_hit_test_error(self):
        # 목적: Wine 프로세스/창/클릭 위치가 다르면 후속 입력을 하지 않음.
        # 방법: Wine 도우미의 hit-test 오류를 강제하고 실패 여부와 명령 인자 확인.
        gui=Mock()
        server=a.AutoSelfRoom(desktop=Mock(),native=gui)
        with patch.object(a,"_geometry",return_value=(90,70,400,640)),patch.object(a,"_run",side_effect=a.DesktopError("wine /helper failed with exit code 12")) as cmd:
            self.assertFalse(server.wine_chat_tab(self.shell,self.frame,(122,175),Mock()))
        gui.guard.assert_called_once_with(self.shell)
        cmd.assert_called_once_with("wine","/opt/kakao/kakao-chat-tab.exe","122","175","90","70","400","640",timeout=3.0)


    def test_header_reads_only_korean_glyphs_before_dropdown(self):
        # 목적: 채팅 제목 옆의 삼각형이 OCR 문자가 되어도 채팅 탭을 구분.
        # 방법: 실제 배치에 맞춰 좁은 두 글자 영역과 한국어 OCR 호출을 확인.
        with patch.object(a,"_ocr",return_value=[self.row("채 팅 ▾",87,47)]) as ocr:
            self.assertEqual(a.AutoSelfRoom.header(self.frame),("채팅",47))
        self.assertEqual(ocr.call_args.args[1],(74,26,124,72))
        self.assertEqual(ocr.call_args.kwargs["language"],"kor")
        with patch.object(a,"_ocr",return_value=[self.row("채팅방",87,47)]):
            self.assertIsNone(a.AutoSelfRoom.header(self.frame))


    def test_search_icon_only_accepts_toolbar_magnifier(self):
        # 목적: 채팅방을 누르지 않고 채팅 헤더의 돋보기만 선택.
        # 방법: 확인된 화면 위치에 동일 크기의 테두리·손잡이를 그리고, 고리 없는 버튼과 구분.
        image=self.frame.image.copy()
        draw=ImageDraw.Draw(image)
        draw.ellipse((286,40,298,52),outline=(40,40,40),width=2)
        draw.line((296,50,302,56),fill=(40,40,40),width=2)
        position=a.AutoSelfRoom.search_icon(a.Frame(image,90,70))
        self.assertIsNotNone(position)
        self.assertTrue(379<=position[0]<=388 and 114<=position[1]<=120)
        draw.rectangle((287,41,301,55),fill=(40,40,40))
        self.assertIsNone(a.AutoSelfRoom.search_icon(a.Frame(image,90,70)))


    def test_empty_search_reads_placeholder_and_button_in_separate_regions(self):
        # 목적: 실제 통합검색 버튼, 닫기 X와 검색 입력칸을 혼동하지 않음.
        # 방법: 영역별 OCR을 공급하고 입력칸과 빈 문구가 모두 맞을 때만 허용.
        field=[self.row("채팅방,",123,86)+self.row("참여자 검색",167,87)]
        action=[self.row("통합 검색",294,86)]
        with patch.object(a,"_ocr",side_effect=[field,action]) as ocr:
            self.assertEqual(a.AutoSelfRoom.search_box(self.frame),((222,161),86))
        self.assertLess(ocr.call_args_list[0].args[1][2],ocr.call_args_list[1].args[1][0])
        with patch.object(a,"_ocr",side_effect=[[self.row("실제 검색어",123,86)]]):
            self.assertIsNone(a.AutoSelfRoom.search_box(self.frame))


    def test_wine_query_cannot_type_if_the_edit_is_not_proven_empty(self):
        # 목적: 이미 입력된 검색어 또는 다른 필드에는 Wine 문자 입력을 절대 추가하지 않음.
        # 방법: 빈 검색칸 확인 실패를 주입하고 Wine 도우미 미호출 검증.
        server=a.AutoSelfRoom(desktop=Mock(),native=Mock())
        with patch.object(server,"search_box",return_value=None),patch.object(a,"_run") as run:
            with self.assertRaisesRegex(a.AutoSelfError,"self_chat_empty_search_unverified"):
                server.wine_search_query(self.shell,self.frame,(205,160),self.NAME,Mock())
        run.assert_not_called()
