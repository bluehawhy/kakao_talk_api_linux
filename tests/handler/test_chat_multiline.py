import unittest
from pathlib import Path

from app.handler.chat_text import canonical_message, normalize_line_endings
from app.handler.chat_actions import validate_text
from app.handler.named_chat import NamedChatError


class ChatMultilineTests(unittest.TestCase):
    def test_exact_line_breaks_and_previous_printable_contract(self):
        self.assertEqual(validate_text("  A\r\n\r\nB \n"),"  A\n\nB \n")
        self.assertEqual(validate_text("👩\u200d💻\nhello"),"👩\u200d💻\nhello")
        self.assertEqual(len(validate_text("a\r\n"*256)),512)
        for value in ("a\rb","a\x00","a\t","a\x85","a\u2028","a\u2029",
                      "a\u200b","a\ud800","a\ue000","a\u00a0"," \n","a\n"*256+"x",123):
            with self.subTest(value=value),self.assertRaises(NamedChatError):
                validate_text(value)
        self.assertEqual(canonical_message("\r\n",allow_blank=True),"\n")
        with self.assertRaises(ValueError):
            normalize_line_endings("a\rb")

    def test_native_separate_targeted_route_and_no_keyboard_or_clipboard(self):
        cpp=(Path(__file__).resolve().parents[2]/"native"/"kakao-accessibility.cpp").read_text()
        body=cpp.split("static int direct_room_multiline(",1)[1].split("static int read_room_draft(",1)[0]
        for marker in ('payload.read(512,true)',"fresh.find(encoded)","CompareElements",
                       "fresh.native_edit!=editor.native_edit","editor.guard()","fresh.guard()",
                       "explicit_bool(fresh.uia_edit.get(),UIA_IsPasswordPropertyId)!=0",
                       "ES_MULTILINE","WM_GETTEXTLENGTH","WM_GETTEXT","WM_SETTEXT","writer->SetValue",
                       "room_text_matches(actual.get(),payload.text)","return 93","return 97","return 98"):
            self.assertIn(marker,body)
        for forbidden in ("SendInput","VK_RETURN","VK_SHIFT","direct_unicode_keys","clipboard","Invoke("):
            self.assertNotIn(forbidden,body)
        old=cpp.split("static int direct_room_keys(",1)[1].split("static int direct_room_multiline(",1)[0]
        self.assertIn("payload.read()",old)
        self.assertIn("direct_unicode_keys",old)
        self.assertNotIn("payload.read(512,true)",old)
        self.assertIn('!wcscmp(mode,L"direct_room_multiline")',cpp)
