import shutil
from unittest import TestCase, skipUnless
from unittest.mock import patch
from subprocess import CompletedProcess, TimeoutExpired

from PIL import Image, ImageDraw, ImageFont

from app.ocr.composer import compare_draft


class ComposerOCRTests(TestCase):
    def setUp(self):
        self.image = Image.new("RGB", (320, 62), "white")
        ImageDraw.Draw(self.image).text((9, 8), "Test 42", fill="black",
                                        font=ImageFont.load_default(size=32))

    @skipUnless(shutil.which("tesseract"), "Tesseract not installed")
    def test_compare_rendered_text(self):
        self.assertEqual(compare_draft(self.image, "Test 42"), "match")
        self.assertEqual(compare_draft(self.image, "Test 43"), "unverified")

    @patch("app.ocr.composer.subprocess.run")
    def test_no_empty_proof_or_action_from_missing_text(self, run):
        self.assertEqual(compare_draft(self.image, ""), "unverified")
        self.assertEqual(compare_draft(Image.new("L", (300, 64), 255), "1"), "no_ink")
        run.assert_not_called()
        run.side_effect = TimeoutExpired("tesseract", 3)
        self.assertEqual(compare_draft(self.image, "1"), "unavailable")

    @patch("app.ocr.composer.subprocess.run")
    def test_exact_korean_comparison_and_no_message_argument(self, run):
        run.return_value = CompletedProcess([], 0, "한글 42!\n".encode())
        self.assertEqual(compare_draft(self.image, "한글 42!"), "match")
        self.assertNotIn("한글", str(run.call_args.args))
        self.assertIn("kor+eng", run.call_args.args[0])
        self.assertEqual(compare_draft(self.image, "한글 42"), "unverified")
        self.assertEqual(compare_draft(self.image, "한글  42!"), "unverified")
