from unittest import TestCase
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from app import visual_composer as v
from app.internal_draft import Focus
from app.named_chat import NamedChatError
from app.screen_ocr import Word
from app.current_chat import CurrentChat


class VisualComposerTests(TestCase):
    def test_exact_placeholder_is_used_only_inside_a_wide_composer_band(self):
        page=Image.new("RGB",(1280,800),(170,198,220))
        ImageDraw.Draw(page).rectangle((0,716,1279,799),fill="white")
        words=[[Word("메시지",72,13,730,47,15),Word("입력",81,64,730,25,15)]]
        with patch.object(v,"_ocr",return_value=words):
            self.assertEqual(v._anchor(page),(13,730))
            page.paste((170,198,220),(430,716,1279,799))
            self.assertIsNone(v._anchor(page))

    def test_composer_uses_measured_boundary_for_gray_placeholder(self):
        # 목적/방법: 두 창 높이에서 경계 기반 작은 크롭과 대비 보강만으로
        # 흐린 기본 안내 문구를 찾는다. 좌표는 현재 창 안 좌표여야 한다.
        for h,edge in ((800,709),(690,591)):
            page=Image.new("RGB",(1280,h),(173,195,214))
            draw=ImageDraw.Draw(page)
            draw.rectangle((0,edge,1279,h-1),fill="white")
            draw.rectangle((13,edge+11,80,edge+25),fill=(218,218,218))
            def recognize(image,area,*,psm,language):
                self.assertEqual(area,(5,edge+3,125,edge+32))
                self.assertEqual(language,"kor")
                if image.getpixel((13,edge+11))==(0,0,0):
                    return [[Word("메시지",75,13,edge+11,33,13),
                             Word("입력",75,50,edge+11,30,13)]]
                return []
            with self.subTest(h=h),patch.object(v,"_ocr",side_effect=recognize) as ocr:
                self.assertEqual(v._anchor(page),(13,edge+11))
                self.assertEqual(ocr.call_count,2)

    def test_composer_rejects_out_of_band_or_inexact_placeholder_and_redacts_log(self):
        # 목적/방법: 정확한 기본 문구라도 경계 위면 선택하지 않는다. 이미 있는
        # 초안/모의 계정은 로그에 남기지 않고 단계 코드만 기록한다.
        page=Image.new("RGB",(1280,800),(173,195,214))
        ImageDraw.Draw(page).rectangle((0,709,1279,799),fill="white")
        for text,y in (("메시지 입력",700),("개인초안",720)):
            with patch.object(v,"_ocr",return_value=[[Word(text,90,13,y,55,13)]]), \
                 patch("builtins.print") as log:
                self.assertIsNone(v._anchor(page))
                log.assert_called_once_with("KAKAO_VISUAL_COMPOSER anchor text_unverified",flush=True)
                self.assertNotIn("개인초안",str(log.call_args_list))

    def test_fallback_checks_exact_text_and_viewer_before_dispatch(self):
        h=Mock()
        vcomposer=v.VisualComposer(h)
        focus=Focus(1,1,"본인 방",4,"start")
        proof=v.VisualDraft(focus,(0,0,1280,800),(13,730),v._digest("합성 초안"),v._digest("viewer A"),10)
        with patch.object(v.time,"monotonic",return_value=5), patch.object(vcomposer,"_click") as click, \
             patch.object(vcomposer,"_ensure"),patch.object(v,"read_focused_draft",return_value="다른 초안"):
            with self.assertRaisesRegex(NamedChatError,"current_draft_unverified"):
                vcomposer.verify(proof,focus,"viewer B",Mock())
            click.assert_not_called()
            with self.assertRaisesRegex(NamedChatError,"current_draft_unverified"):
                vcomposer.verify(proof,focus,"viewer A",Mock())
            click.assert_called_once()
        h.desktop.press.assert_not_called()

    def test_web_visual_draft_sends_at_most_once_after_full_validation(self):
        service=Mock()
        service.ledger.read.return_value=None
        qc=CurrentChat(service)
        qc.visual=Mock()
        focus=Focus(1,1,"본인 방",4,"start")
        proof=v.VisualDraft(focus,(0,0,1280,800),(13,730),b"digest",b"viewer",10)
        service.hybrid.paste.side_effect=NamedChatError("hybrid_composer_unverified")
        qc.visual.draft.return_value=proof
        auth=Mock()
        from contextlib import nullcontext
        with patch("app.current_chat.desktop_transaction",return_value=nullcontext()), \
             patch.object(qc,"focus_for_work",return_value=focus):
            self.assertEqual(qc.draft("합성 초안",auth,viewer="A"),{"state":"draft_verified"})
            qc.visual.dispatch.assert_not_called()
            self.assertEqual(qc.send("id",auth,viewer="A")["state"],"dispatched_unconfirmed")
            self.assertIsNone(qc._visual_draft)
            service.ledger.read.return_value=("hashed","dispatched_unconfirmed")
            qc.send("id",auth,viewer="A")
        qc.visual.verify.assert_called_once_with(proof,focus,"A",auth)
        qc.visual.dispatch.assert_called_once_with(proof,focus,auth)
