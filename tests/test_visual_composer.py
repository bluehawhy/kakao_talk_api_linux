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
