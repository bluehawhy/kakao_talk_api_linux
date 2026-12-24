"""Synthetic captures and mocked window metadata only; no desktop access."""

import asyncio
from contextlib import nullcontext
from io import BytesIO
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from PIL import Image

from app.desktop import desktop_control as control
from app.install import installer_flow as flow
from app import main
from app.ocr import screen_ocr as ocr


def fake_desktop(title, *pages):
    desktop = MagicMock()
    desktop.recognize_screen.return_value = {
        "active_window": {"title": title, "id": 20},
        "ocr_selection": {"psm": 7},
        "ocr": [{"psm": psm, "text": body} for psm, body in zip((7, 6, 11, 12), pages)],
    }
    desktop.click_named_button.return_value = {
        "window_title": title, "button_name": "마침", "confidence": 96.8,
    }
    return desktop


class InstallerAutomationTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(flow, "desktop_transaction", return_value=nullcontext()))
        self.enterContext(patch.object(flow, "_step_log"))

    def test_korean_setup_never_uses_friends_ocr(self):
        page = [[ocr.Word("설치", 93, 10, 10, 40, 20)]]
        friends = [[ocr.Word("친구", 95, 10, 10, 40, 20)]]
        with (
            patch.object(ocr, "_read", return_value=page),
            patch.object(ocr, "_line_regions", return_value=[]),
            patch.object(ocr, "_button_band_words", return_value=[]),
            patch.object(ocr, "_kakao_friends_words", return_value=friends) as read_friends,
        ):
            for title in ("카카오톡 설치 ", "KakaoTalk Setup", "카카오톡"):
                _, best, _ = ocr.recognize_dialog(
                    Image.new("RGB", (240, 160), "white"), origin=(0, 0), language="kor",
                    window_title=title,
                )
                self.assertEqual(best["text"], "친구" if title == "카카오톡" else "설치")
            read_friends.assert_called_once()

    def test_complete_profile_rescues_missing_footer_and_confirms_transition(self):
        desktop = fake_desktop(
            "카카오톡 설치 ", "카카오톡 설치가 완료되었습니다.",
            "카카오톡 설치가 완료되었습니다.\n마침",
        )
        desktop.observe_kakao_windows.return_value = "client"
        with (
            patch.object(flow, "_screen_text", return_value="로그인") as read,
            patch.object(flow.time, "sleep"),
        ):
            result = flow.advance_installer(desktop)
        self.assertEqual(result["step"], "installer_complete")
        self.assertTrue(result["transition_verified"])
        read.assert_not_called()
        desktop.click_named_button.assert_called_once()

    def test_no_blind_click_on_split_conflicting_or_unknown_observations(self):
        complete = "설치가 완료되었습니다.\n마침"
        welcome = "카카오톡 설치를 시작합니다.\n다음"
        for title, pages in (
            ("카카오톡 설치", ("설치가 완료되었습니다.", "마침")),
            ("카카오톡 설치", (complete, welcome)),
            ("카카오톡", (complete,)),
            ("Other Setup", ("OK",)),
            ("Installer Language", ("Unknown\nOK",)),
        ):
            with self.subTest(title=title, pages=pages):
                desktop = fake_desktop(title, *pages)
                with self.assertRaises(flow.InstallerFlowError):
                    flow.advance_installer(desktop)
                desktop.click_named_button.assert_not_called()
                desktop.click.assert_not_called()
                desktop.press.assert_not_called()

    def test_supervisor_admits_known_titles_only(self):
        for title, expected in (
            ("Installer Language", True), ("KakaoTalk Setup", True),
            ("카카오톡 설치 ", True), ("카카오톡", False), ("Other Setup", False),
        ):
            with (
                self.subTest(title=title),
                patch.object(main, "install_progress", return_value={"stage": "kakao_installation"}),
                patch.object(main.DesktopControl, "active_window", return_value={"title": title}),
                patch.object(main, "advance_installer", return_value={}) as advance,
                patch.object(main.asyncio, "sleep", AsyncMock(side_effect=StopAsyncIteration)),
                patch("builtins.print"),
            ):
                with self.assertRaises(StopAsyncIteration):
                    asyncio.run(main.server_installer_automation())
                self.assertEqual(advance.call_count, int(expected))

    def test_focus_change_cancels_welcome_keyboard_fallback(self):
        desktop = control.DesktopControl()
        image = BytesIO()
        Image.new("RGB", (100, 100), "white").save(image, format="PNG")
        with (
            patch.object(control, "desktop_transaction", return_value=nullcontext()),
            patch.object(control, "_run", return_value=image.getvalue()),
            patch.object(control, "recognize_dialog", return_value=([], {}, (1, 1))),
            patch.object(desktop, "active_window", side_effect=[
                {"id": 20, "title": "카카오톡 설치"}, {"id": 21, "title": "카카오톡"},
            ]),
            patch.object(desktop, "window_geometry", return_value={
                "x": 0, "y": 0, "width": 100, "height": 100,
            }),
            patch.object(desktop, "press") as press,
            patch.object(desktop, "click") as click,
        ):
            with self.assertRaises(control.DesktopError):
                desktop.click_named_button(
                    window_title="카카오톡 설치", button_names=("다음",), fallback_key="Return",
                )
            press.assert_not_called()
            click.assert_not_called()
