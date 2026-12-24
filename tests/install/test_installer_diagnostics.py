"""Test production diagnostics against synthetic UI and secret-like strings."""

import asyncio
from contextlib import nullcontext, redirect_stdout
from io import BytesIO, StringIO
from itertools import count
import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from PIL import Image

from app.desktop import desktop_control as control
from app.install import installer_flow as flow
from app import main
from .test_installer_automation import fake_desktop


SECRET = "private-chat password=FAKE /home/private/ユーザー"


def events(output):
    return [
        {key: value for key, value in json.loads(line.removeprefix("KAKAO_INSTALLER_UI ")).items()
         if key not in {"flow", "trace_id", "seq", "elapsed_ms", "phase"}}
        for line in output.getvalue().splitlines()
        if line.startswith("KAKAO_INSTALLER_UI ")
    ]


class DiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.output = StringIO()
        self.enterContext(redirect_stdout(self.output))

    def assert_private(self):
        data = self.output.getvalue()
        for marker in ("private-chat", "password", "FAKE", "/home/", "ユーザー",
                       '"ocr_button_line"', '"window_title"', '"coordinates"'):
            self.assertNotIn(marker, data)

    def test_button_rank_diagnostics_report_counts_not_raw_labels(self):
        desktop = control.DesktopControl()
        png = BytesIO()
        Image.new("RGB", (100, 100), "white").save(png, format="PNG")

        def word(text="다음", confidence=90, x=85, y=85):
            return {
                "text": text, "confidence": confidence,
                "box": {"x": x, "y": y, "width": 8, "height": 8},
            }

        pages = [{"psm": 6, "words": [
            word(), word(SECRET), word(confidence=6), word(x=2, y=10),
            {"text": "다음"},
        ]}]
        window = {"id": 2, "title": "카카오톡 설치"}
        with (
            patch.object(control, "_run", return_value=png.getvalue()),
            patch.object(control, "desktop_transaction", return_value=nullcontext()),
            patch.object(control, "recognize_dialog", return_value=(pages, {}, (1, 1))),
            patch.object(desktop, "window_geometry", return_value={
                "x": 0, "y": 0, "width": 100, "height": 100,
            }),
            patch.object(desktop, "click") as click,
            patch.object(desktop, "press") as press,
        ):
            for other, error in ((None, None), ({"id": 3, "title": SECRET}, control.DesktopError)):
                with patch.object(desktop, "active_window", side_effect=[window, other or window]):
                    args = dict(window_title=window["title"], button_names=("다음",),
                                installer_step="installer_welcome")
                    if error:
                        with self.assertRaises(error):
                            desktop.click_named_button(**args)
                    else:
                        desktop.click_named_button(**args)
            with (
                patch.object(desktop, "active_window", return_value=window),
                patch.object(desktop, "click", side_effect=control.DesktopError(SECRET)),
                self.assertRaises(control.DesktopError),
            ):
                desktop.click_named_button(
                    window_title=window["title"], button_names=("다음",),
                    installer_step="installer_welcome",
                )
            click.assert_called_once()
            press.assert_not_called()

        logs = events(self.output)
        self.assertIn({
            "step": "installer_welcome", "event": "button_candidates",
            "accepted": 1, "rejected_label": 1, "rejected_invalid": 1,
            "rejected_confidence": 1, "rejected_position": 1,
        }, logs)
        self.assertIn({
            "step": "installer_welcome", "event": "input_not_dispatched",
            "reason": "focus_changed",
        }, logs)
        self.assertEqual([e["method"] for e in logs if e["event"] == "input_dispatched"], ["ocr_click"])
        self.assertEqual([e["method"] for e in logs if e["event"] == "input_dispatch_unconfirmed"], ["ocr_click"])
        self.assert_private()

    def test_transition_distinguishes_next_step_focus_change_and_timeout(self):
        setup = {"title": "카카오톡 설치", "id": 20}
        welcome = "카카오톡 설치를 시작합니다.\n다음"
        complete = "카카오톡 설치가 완료되었습니다.\n마침"

        for window, body, expected in (
            (setup, complete, "known_next_step"),
            ({"title": SECRET, "id": 3}, SECRET, "changed_title_unmapped"),
            (setup, welcome, "same_step"),
        ):
            with self.subTest(expected=expected):
                self.output.truncate(0)
                self.output.seek(0)
                desktop = fake_desktop(setup["title"], welcome)
                desktop.active_window.return_value = window
                clock = SimpleNamespace(monotonic=count().__next__, sleep=lambda _: None)
                with patch.object(flow, "_screen_text", return_value=body), patch.object(flow, "time", clock):
                    if expected == "same_step":
                        with self.assertRaises(flow.InstallerFlowError) as error:
                            self.advance(desktop)
                        self.assertTrue(error.exception.click_dispatched)
                    else:
                        self.advance(desktop)
                log = events(self.output)[-1]
                self.assertEqual(log["event"], "transition_timeout" if expected == "same_step" else "transition_observed")
                self.assertEqual(log["observation"], expected)
                self.assertEqual(log["focus_changed"], window["id"] != setup["id"])
                self.assertTrue(log["click_dispatched"])
                self.assert_private()

    @staticmethod
    def advance(desktop):
        return flow.click_and_confirm(
            desktop, window_title="카카오톡 설치", button_names=("다음",),
            step="installer_welcome", transition_timeout=10,
        )

    def test_unmatched_ocr_and_supervisor_errors_are_not_echoed(self):
        desktop = fake_desktop("카카오톡 설치", SECRET)
        with (
            patch.object(flow, "desktop_transaction", return_value=nullcontext()),
            self.assertRaises(flow.InstallerFlowError),
        ):
            flow.advance_installer(desktop)
        self.assertIn({
            "step": "kakao_installer", "event": "input_not_dispatched",
            "reason": "unmapped_dialog", "window_kind": "setup", "line_count": 2,
        }, events(self.output))

        for title, failure in (("카카오톡 설치", flow.InstallerFlowError(SECRET)), (SECRET, None)):
            with (
                patch.object(main, "install_progress", return_value={"stage": "kakao_installation"}),
                patch.object(main.DesktopControl, "active_window", return_value={"title": title}),
                patch.object(main, "advance_installer", side_effect=failure),
                patch.object(main.asyncio, "sleep", AsyncMock(side_effect=StopAsyncIteration)),
                self.assertRaises(StopAsyncIteration),
            ):
                asyncio.run(main.server_installer_automation())
        self.assert_private()
