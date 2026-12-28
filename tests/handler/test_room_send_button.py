from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from app.handler import room_send_button as b
from app.handler.named_chat import NamedChatError
from app.ocr.screen_ocr import Word


class RoomSendButtonTests(TestCase):
    def setUp(self):
        self.hybrid=Mock()
        self.button=b.RoomSendButton(self.hybrid)
        self.focus=SimpleNamespace(title="합성 방")
        self.auth=Mock()
        self.data={"bounds":[12,35,1280,800],"native_geometry":(12,35,1280,800)}
        self.row=[4,5,705,1260,90,50004,1,1,0,0,48]
        self.img=Image.new("RGB",(1280,800),"#b4c8d8")
        draw=ImageDraw.Draw(self.img)
        draw.rectangle((0,700,1279,799),fill="white")
        # Approximate actual focused room button at 7 px right/8 px bottom.
        draw.rectangle((1226,763,1272,791),fill="#fee500")
        # A yellow outgoing bubble must never qualify as a Send button.
        draw.rectangle((1110,625,1272,660),fill="#fee500")
        self.no_uia=b.DesktopCommandError("not exposed",kind="exit",returncode=80)

    def test_visual_active_button_proof_and_single_qualified_native_action(self):
        # 목적/방법: 밝은 전송 버튼, 정확한 라벨 2회, 영상 재확인 후
        # 절대 좌표가 확인된 네이티브 요청 한 번만 호출한다.
        with patch.object(self.button,"_call",side_effect=[self.no_uia,b"send_attempted"]) as bridge, \
             patch.object(self.button,"_capture",return_value=self.img), \
             patch.object(b,"_ocr",return_value=[[Word("전송",92,1240,770,19,13)]]) as ocr:
            plan=self.button.plan(self.focus,self.data,self.row,self.auth)
            self.assertEqual(plan.mode,"visual")
            self.assertEqual(plan.button,(1238,798,1285,827))
            bridge.assert_called_once()
            self.button.dispatch(self.focus,self.data,self.row,plan,self.auth)
        self.assertEqual(ocr.call_count,2)
        self.assertEqual([c.args[1] for c in bridge.call_args_list],[
            "probe_room_send_button","click_room_send_button"])
        self.hybrid.desktop.press.assert_not_called()
        self.hybrid.desktop.click.assert_not_called()

    def test_visual_changed_gray_or_inexact_label_is_never_eligible(self):
        # 목적/방법: 비활성 회색, 실제 버튼과 다른 글자, 검증 뒤 변경된
        # 픽셀을 공급하되 네이티브 전송 명령은 보내지 않는다.
        disabled=self.img.copy()
        ImageDraw.Draw(disabled).rectangle((1226,763,1272,791),fill="#d3d3d3")
        for frames,label in (([disabled],"전송"),([self.img],"전송하기"),
                             ([self.img,disabled],"전송")):
            with self.subTest(label=label,same=len(frames)==1), \
                 patch.object(self.button,"_call",side_effect=[self.no_uia]) as bridge, \
                 patch.object(self.button,"_capture",side_effect=frames), \
                 patch.object(b,"_ocr",return_value=[[Word(label,92,1240,770,19,13)]]), \
                 self.assertRaisesRegex(NamedChatError,"current_send_button_unverified"):
                self.button.plan(self.focus,self.data,self.row,self.auth)
            bridge.assert_called_once()

    def test_uia_disable_or_ambiguity_vetoes_even_a_yellow_button(self):
        # 목적/방법: 네이티브가 후보 중복 또는 비활성을 보고하면
        # 이미지에 노란 버튼이 남았더라도 OCR로 우회하지 않는다.
        for rc in (81,82,83,85):
            with self.subTest(rc=rc),patch.object(self.button,"_call",side_effect=b.DesktopCommandError(
                 "blocked",kind="exit",returncode=rc)) as bridge, \
                 patch.object(self.button,"_capture") as frame, \
                 self.assertRaisesRegex(NamedChatError,"current_send_button_unverified"):
                self.button.plan(self.focus,self.data,self.row,self.auth)
            bridge.assert_called_once()
            frame.assert_not_called()

    def test_uia_invoke_failure_does_not_trigger_visual_or_return(self):
        # 목적/방법: 버튼 호출 결과가 불확실해도 시각 클릭이나 Enter로
        # 재시도하지 않는다. HTTP 계층은 전송 여부를 미확인으로 보존한다.
        blocked=b.DesktopCommandError("unknown",kind="exit",returncode=84)
        with patch.object(self.button,"_call",side_effect=[b"uia 1238,798,1285,827",blocked]) as bridge, \
             patch.object(self.button,"_capture",return_value=self.img), \
             self.assertRaisesRegex(NamedChatError,"current_send_button_unverified"):
            plan=self.button.plan(self.focus,self.data,self.row,self.auth)
            self.button.dispatch(self.focus,self.data,self.row,plan,self.auth)
        self.assertEqual([c.args[1] for c in bridge.call_args_list],[
            "probe_room_send_button","invoke_room_send_button"])
        self.hybrid.desktop.press.assert_not_called()

    def test_uia_only_plan_can_select_explicit_legacy_or_exact_point_without_ocr(self):
        for transport,command in (("uia","invoke_room_send_button"),
                                  ("uia_legacy","legacy_room_send_button"),
                                  ("uia_point","click_uia_room_send_button")):
            with self.subTest(transport=transport),patch.object(self.button,"_call",
                 side_effect=[(transport+" 1238,798,1285,827").encode(),b"send_attempted"]) as bridge, \
                 patch.object(self.button,"_capture") as frame,patch.object(b,"_ocr") as ocr:
                plan=self.button.plan(self.focus,self.data,self.row,self.auth,uia_only=True)
                self.assertEqual(plan.mode,transport)
                self.assertIsNone(plan.pixels)
                self.button.dispatch(self.focus,self.data,self.row,plan,self.auth)
                self.assertEqual([c.args[1] for c in bridge.call_args_list],["probe_room_send_button",command])
                self.assertEqual(bridge.call_args.args[2:],(plan.editor,plan.button))
                frame.assert_not_called();ocr.assert_not_called()
        self.hybrid.desktop.press.assert_not_called()
        self.hybrid.desktop.click.assert_not_called()

    def test_server_flow_exact_body_is_stdin_only_and_no_legacy_fallback(self):
        self.focus.window=123
        text="합성\n본문\n"
        for transport,mode in (("uia","invoke_room_send_button_exact"),
                               ("uia_legacy","legacy_room_send_button_exact"),
                               ("uia_point","click_uia_room_send_button_exact")):
            with self.subTest(mode=mode),patch.object(b,"_run",side_effect=[
                (transport+" 1238,798,1285,827").encode(),b"send_attempted"]) as run:
                plan=self.button.plan(self.focus,self.data,self.row,self.auth,uia_only=True)
                self.button.dispatch(self.focus,self.data,self.row,plan,self.auth,expected_text=text)
                self.assertEqual(run.call_count,2)
                self.assertEqual(run.call_args.args[2],mode)
                self.assertNotIn(text,run.call_args.args)
                self.assertEqual(run.call_args.kwargs["input_bytes"],text.encode())
                self.assertTrue(run.call_args.kwargs["capture_with_input"])
            with patch.object(b,"_run",side_effect=b.DesktopCommandError("unknown",kind="exit",returncode=84)) as run:
                with self.assertRaises(NamedChatError):
                    self.button.dispatch(self.focus,self.data,self.row,plan,self.auth,expected_text=text)
                run.assert_called_once()
                self.assertEqual(run.call_args.args[2],mode)

    def test_exact_point_and_legacy_failures_never_trigger_second_action(self):
        for transport,command in (("uia_legacy","legacy_room_send_button"),("uia_point","click_uia_room_send_button")):
            with self.subTest(transport=transport),patch.object(self.button,"_call",side_effect=[
                 (transport+" 1238,798,1285,827").encode(),
                 b.DesktopCommandError("uncertain",kind="exit",returncode=84)]) as bridge, \
                 patch.object(b,"_ocr") as ocr:
                plan=self.button.plan(self.focus,self.data,self.row,self.auth,uia_only=True)
                with self.assertRaisesRegex(NamedChatError,"current_send_button_unverified"):
                    self.button.dispatch(self.focus,self.data,self.row,plan,self.auth)
                self.assertEqual([c.args[1] for c in bridge.call_args_list],["probe_room_send_button",command])
                ocr.assert_not_called()

    def test_distinct_native_refusals_and_invalid_receipts_never_bypass_verification(self):
        cases=((86,"uia_button_name_unavailable"),(87,"uia_button_enabled_unavailable"),
               (89,"uia_button_name_conflict"),(97,"uia_button_zone_missing"),
               (98,"uia_point_unverified"),(99,"uia_transport_changed"),
               (100,"uia_point_root_unverified"),(101,"uia_point_competing_button"),
               (102,"uia_point_relation_unverified"),(103,"uia_point_input_busy"))
        for rc,reason in cases:
            with self.subTest(rc=rc),patch.object(self.button,"_call",side_effect=b.DesktopCommandError(
                "fixture",kind="exit",returncode=rc)) as bridge,patch.object(self.button,"_capture") as frame, \
                self.assertRaises(NamedChatError) as caught:
                self.button.plan(self.focus,self.data,self.row,self.auth,uia_only=True)
            self.assertEqual(caught.exception.code,"current_send_button_unverified_"+reason)
            bridge.assert_called_once();frame.assert_not_called()
        for receipt in (b"uia_click 1238,798,1285,827",b"uia_point 1238,798,1295,827",b"uia 1238,798,1237,827"):
            with self.subTest(receipt=receipt),patch.object(self.button,"_call",return_value=receipt) as bridge, \
                 self.assertRaisesRegex(NamedChatError,"current_send_button_unverified"):
                self.button.plan(self.focus,self.data,self.row,self.auth,uia_only=True)
            bridge.assert_called_once()
