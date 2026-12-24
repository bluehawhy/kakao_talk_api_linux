from unittest import TestCase
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from app.handler import visual_composer as v
from app.handler.internal_draft import Focus
from app.handler.named_chat import NamedChatError
from app.ocr.screen_ocr import Word
from app.handler.current_chat import CurrentChat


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
             patch.object(vcomposer,"_ensure"),patch.object(vcomposer,"_guard_pointer"), \
             patch.object(v,"read_focused_draft",return_value="다른 초안"):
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
        with patch("app.handler.current_chat.desktop_transaction",return_value=nullcontext()), \
             patch.object(qc,"focus_for_work",return_value=focus):
            self.assertEqual(qc.draft("합성 초안",auth,viewer="A"),{"state":"draft_verified"})
            qc.visual.dispatch.assert_not_called()
            self.assertEqual(qc.send("id",auth,viewer="A")["state"],"dispatched_unconfirmed")
            self.assertIsNone(qc._drafts[focus])
            service.ledger.read.return_value=("hashed","dispatched_unconfirmed")
            qc.send("id",auth,viewer="A")
        qc.visual.verify.assert_called_once_with(proof,focus,"A",auth)
        qc.visual.dispatch.assert_called_once_with(proof,focus,auth,reviewed=qc.visual.verify.return_value)


    def test_visual_draft_does_not_click_again_after_paste(self):
        # 목적/방법: 두 번 확인한 빈 입력칸에 한 번만 클릭/붙여넣기 하고
        # 이미 선택한 입력칸에서 원문을 읽는다. 전송 동작은 하지 않는다.
        chat=Mock()
        composer=v.VisualComposer(chat)
        focus=Focus(1,1,"본인 방",4,"start")
        geometry=(0,0,1280,800)
        page=Image.new("RGB",(1280,800),"white")
        with patch.object(composer,"_geometry",return_value=geometry), \
             patch.object(v,"_crop",return_value=page),patch.object(v,"_anchor",return_value=(13,720)), \
             patch.object(composer,"_click") as click,patch.object(v,"paste_draft") as paste, \
             patch.object(composer,"_read_exact") as read:
            proof=composer.draft(focus,"합성 초안","A",Mock())
        click.assert_called_once()
        paste.assert_called_once()
        read.assert_called_once()
        self.assertEqual(proof.digest,v._digest("합성 초안"))
        chat.desktop.press.assert_not_called()

    def test_visual_read_distinguishes_caret_move_from_changed_text(self):
        # 목적/방법: Ctrl+A 및 복사 후 두 위치에 걸친 커서 이동은 한 번 더
        # 원문과 화면을 읽어 확인한다. 원문이 달라지면 중단한다.
        composer=v.VisualComposer(Mock())
        focus=Focus(1,1,"본인 방",4,"start")
        proof=v.VisualDraft(focus,(0,0,1280,800),(13,730),v._digest("합성 초안"),v._digest("viewer A"),10)
        first=Image.new("RGB",(100,25),"white")
        second=first.copy()
        ImageDraw.Draw(first).line((8,4,8,16),fill="black")
        ImageDraw.Draw(second).line((50,4,50,16),fill="black")
        for last in ("합성 초안","다른 초안"):
            with self.subTest(matches=last=="합성 초안"),patch.object(composer,"_guard_pointer"), \
                 patch.object(composer,"_ensure",side_effect=[first,second,second,second]), \
                 patch.object(v,"read_focused_draft",side_effect=["합성 초안",last]) as read:
                if last=="합성 초안":
                    self.assertIs(composer._read_exact(proof,focus,Mock()),second)
                else:
                    with self.assertRaisesRegex(NamedChatError,"current_draft_unverified"):
                        composer._read_exact(proof,focus,Mock())
                self.assertEqual(read.call_count,2)

    def test_visual_dispatch_blocks_pointer_change_after_final_guard(self):
        # 목적/방법: DB 전송 준비 이후의 최종 프레임은 동일하지만 포인터가
        # 다른 창으로 이동한 경우 Enter 키를 보내지 않는다.
        chat=Mock()
        composer=v.VisualComposer(chat)
        focus=Focus(1,1,"본인 방",4,"start")
        proof=v.VisualDraft(focus,(0,0,1280,800),(13,730),b"d",b"viewer",10)
        view=Image.new("RGB",(100,25),"white")
        with patch.object(v.time,"monotonic",return_value=5), \
             patch.object(composer,"_ensure",return_value=view), \
             patch.object(v,"_pointer_path",return_value=((17,737),(99,))):
            with self.assertRaisesRegex(NamedChatError,"current_draft_unverified"):
                composer.dispatch(proof,focus,Mock(),reviewed=view)
        chat.desktop.press.assert_not_called()
