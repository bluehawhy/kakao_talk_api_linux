"""Synthetic final-window scenarios only. Do not launch Wine or touch live X11."""

import asyncio
from contextlib import nullcontext
from io import BytesIO
from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from fastapi import HTTPException
from PIL import Image
from app.desktop import desktop_control as control
from app.install import installer_flow as flow
from app import main
from app.install import reinstall
from .test_installer_automation import fake_desktop


NOTICE = (
    "KakaoTalk installation is for the current user only.\n"
    "Running the installer as administrator may install it for a different user "
    "or prevent updates from working properly.\n"
    "If possible, please run it normally. Click OK to continue the installation.\nOK"
)
FINISH = "카카오톡 설치가 완료되었습니다.\n마침"


class FinishAndNoticeTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(flow, "desktop_transaction", return_value=nullcontext()))
        self.enterContext(patch.object(flow, "_step_log"))

    def test_finish_never_accepts_another_setup_or_reads_client_pixels(self):
        desktop = fake_desktop("카카오톡 설치", FINISH)
        desktop.observe_kakao_windows.return_value = "setup"
        clock = SimpleNamespace(monotonic=count().__next__, sleep=lambda _: None)
        with patch.object(flow, "time", clock), patch.object(flow, "_screen_text") as pixels:
            with self.assertRaises(flow.InstallerFlowError) as error:
                flow.click_and_confirm(
                    desktop, window_title="카카오톡 설치", button_names=("마침",),
                    step="installer_complete", transition_timeout=10,
                )
        self.assertTrue(error.exception.click_dispatched)
        desktop.click_named_button.assert_called_once()
        pixels.assert_not_called()

    def test_transient_blank_then_setup_is_not_closure(self):
        desktop = fake_desktop("카카오톡 설치", FINISH)
        desktop.observe_kakao_windows.side_effect = ["none", "setup", "none", "none"]
        with patch.object(flow.time, "sleep"):
            result = flow.advance_installer(desktop)
        self.assertTrue(result["transition_verified"])
        self.assertEqual(result["next_window_title"], "")
        self.assertEqual(desktop.observe_kakao_windows.call_count, 4)

    def test_unknown_warning_choices_and_unrelated_window_do_not_claim_or_click(self):
        for title, body in (
            ("KakaoTalk Setup", "Installation failed. Click OK to continue.\nOK"),
            ("KakaoTalk Setup", NOTICE.replace("\nOK", "\nCancel\nOK")),
            ("KakaoTalk", NOTICE),
        ):
            desktop = fake_desktop(title, body)
            desktop.active_window.return_value = {"title": title, "id": 20}
            claim = MagicMock()
            self.assertFalse(flow.confirm_post_reinstall_notice(desktop, claim))
            claim.assert_not_called()
            desktop.click_named_button.assert_not_called()
            if title == "KakaoTalk":
                desktop.recognize_screen.assert_not_called()

    def test_known_notice_requires_claim_and_passes_same_window_to_ocr_click(self):
        desktop = fake_desktop("KakaoTalk Setup", NOTICE)
        window = {"title": "KakaoTalk Setup", "id": 20}
        desktop.active_window.return_value = window
        claim = MagicMock(side_effect=[True, False])

        def input_dispatch(**kwargs):
            if not kwargs["dispatch_guard"]():
                raise control.DesktopError("installer input was not authorized")

        desktop.click_named_button.side_effect = input_dispatch
        self.assertTrue(flow.confirm_post_reinstall_notice(desktop, claim))
        with self.assertRaises(control.DesktopError):
            flow.confirm_post_reinstall_notice(desktop, claim)
        self.assertEqual(desktop.click_named_button.call_count, 2)
        kwargs = desktop.click_named_button.call_args.kwargs
        self.assertEqual(kwargs["expected_window"], window)
        self.assertEqual(kwargs["button_names"], ("OK",))
        self.assertTrue(kwargs["ocr_condition"](NOTICE))
        self.assertNotIn("fallback_key", kwargs)
        self.assertNotIn("fallback_ratio", kwargs)

    def test_changed_body_in_same_window_prevents_click_at_dispatch(self):
        desktop = control.DesktopControl()
        png = BytesIO()
        Image.new("RGB", (350, 170), "white").save(png, format="PNG")
        window = {"id": 2, "title": "KakaoTalk Setup"}
        with (
            patch.object(control, "desktop_transaction", return_value=nullcontext()),
            patch.object(control, "_run", return_value=png.getvalue()),
            patch.object(control, "recognize_dialog", return_value=(
                [{"psm": 6, "text": "An unrelated setup error\nOK", "words": []}], {}, (1, 1),
            )),
            patch.object(desktop, "active_window", return_value=window),
            patch.object(desktop, "window_geometry", return_value={
                "x": 0, "y": 0, "width": 350, "height": 170,
            }),
            patch.object(desktop, "click") as click,
            patch.object(desktop, "press") as press,
        ):
            with self.assertRaises(control.DesktopError):
                desktop.click_named_button(
                    window_title="KakaoTalk Setup", expected_window=window, button_names=("OK",),
                    ocr_condition=flow._is_current_user_notice,
                )
            click.assert_not_called()
            press.assert_not_called()

    def test_post_install_followup_never_clicks_install_again(self):
        desktop = fake_desktop("카카오톡 설치", "설치 준비 완료\n설치")
        with self.assertRaisesRegex(flow.InstallerFlowError, "manual decision"):
            flow.advance_installer(desktop, follow_up_attempts=set())
        desktop.click_named_button.assert_not_called()

    def test_post_install_finish_attempt_is_bounded_per_window(self):
        desktop = fake_desktop("카카오톡 설치", FINISH)
        desktop.observe_kakao_windows.return_value = "client"
        attempts = set()
        with patch.object(flow.time, "sleep"):
            flow.advance_installer(desktop, follow_up_attempts=attempts)
        with self.assertRaisesRegex(flow.InstallerFlowError, "already attempted"):
            flow.advance_installer(desktop, follow_up_attempts=attempts)
        desktop.click_named_button.assert_called_once()

    @staticmethod
    def visible_windows(ids=b""):
        return SimpleNamespace(returncode=0 if ids else 1, stdout=ids, stderr=b"")

    def test_focused_login_wins_over_background_setup(self):
        desktop = control.DesktopControl()
        with (
            patch.object(control.subprocess, "run", side_effect=[
                self.visible_windows(b"100\n"), self.visible_windows(b"200\n"),
            ]) as search,
            patch.object(control, "_run", return_value=b"200\n") as focus,
            patch.object(desktop, "recognize_screen") as pixels,
        ):
            self.assertEqual(desktop.observe_kakao_windows(), "client")
            self.assertIn("카카오톡( 로그인)?", search.call_args.args[0][-1])
            focus.assert_called_once_with("xdotool", "getactivewindow", timeout=3)
            pixels.assert_not_called()

    def test_foreground_setup_and_unknown_focus_are_not_ready(self):
        for focused in (b"100", b"300", b"bad", control.DesktopError("focus unavailable")):
            desktop = control.DesktopControl()
            options = {"side_effect": focused} if isinstance(focused, Exception) else {"return_value": focused}
            with (
                patch.object(control.subprocess, "run", side_effect=[
                    self.visible_windows(b"100\n"), self.visible_windows(b"200\n"),
                ]),
                patch.object(control, "_run", **options),
            ):
                self.assertEqual(desktop.observe_kakao_windows(), "setup")

    def test_client_without_setup_needs_no_foreground_assumption(self):
        desktop = control.DesktopControl()
        with (
            patch.object(control.subprocess, "run", side_effect=[
                self.visible_windows(), self.visible_windows(b"200\n"),
            ]),
            patch.object(control, "_run") as focus,
        ):
            self.assertEqual(desktop.observe_kakao_windows(), "client")
            focus.assert_not_called()

    def test_bad_x_display_is_not_a_no_window_result(self):
        desktop = control.DesktopControl()
        with patch.object(control.subprocess, "run", return_value=SimpleNamespace(
            returncode=1, stdout=b"", stderr=b"Error: Can't open display",
        )):
            with self.assertRaises(control.DesktopError):
                desktop.observe_kakao_windows()


class PostInstallWorkerTests(unittest.TestCase):
    def run_worker(self, observations, *, confirmed=True, job_status="complete"):
        manager = MagicMock()
        manager.work.return_value = Path("/fixture/KakaoTalkUI.exe")
        manager.status.return_value = {"id": "fixture", "status": job_status}
        manager.claim_post_reinstall_notice.return_value = True
        process = MagicMock()
        process.wait = AsyncMock(return_value=0)

        def confirm(_, claim):
            return confirmed and claim()

        with (
            patch.object(main.reinstall, "instance", return_value=manager),
            patch.object(main, "wait_for_kakao_window", AsyncMock(side_effect=observations)),
            patch.object(main, "confirm_post_reinstall_notice", side_effect=confirm) as notice,
            patch.object(main, "mark_reinstall_window") as mark,
            patch.object(main.asyncio, "create_subprocess_exec", AsyncMock(return_value=process)) as launch,
        ):
            asyncio.run(main.run_kakao_reinstall())
        return notice, mark, launch

    def test_matching_setup_notice_can_be_acknowledged_without_second_launch(self):
        notice, mark, launch = self.run_worker(["setup", "client"])
        notice.assert_called_once()
        launch.assert_not_called()
        self.assertEqual(mark.call_args.args, ("complete", "process_running"))

    def test_unknown_or_repeated_setup_never_causes_another_launch(self):
        for observations, confirmed in ((["setup"], False), (["setup", "setup"], True)):
            notice, mark, launch = self.run_worker(observations, confirmed=confirmed)
            notice.assert_called_once()
            launch.assert_not_called()
            self.assertEqual(mark.call_args.args, ("reinstall_confirmation_required", "launch_unconfirmed"))

    def test_failed_reinstall_does_not_authorize_a_postinstall_click(self):
        notice, _, launch = self.run_worker(["setup"], job_status="failed")
        notice.assert_not_called()
        launch.assert_not_called()

    def test_verified_no_window_can_launch_once_and_wait_for_client(self):
        notice, mark, launch = self.run_worker(["none", "client"])
        notice.assert_not_called()
        launch.assert_awaited_once()
        self.assertEqual(mark.call_args.args, ("complete", "process_running"))

    def test_claim_is_persistent_and_only_for_completed_operation(self):
        with TemporaryDirectory() as temp:
            instance = reinstall.Reinstall(Path(temp) / "prefix")
            operation = str(uuid4())
            (instance.directory / operation).mkdir(parents=True)
            job = {"id": operation, "slot": 0}
            instance._save(job, "installing")
            self.assertFalse(instance.claim_post_reinstall_notice(operation))
            instance._save(job, "complete")
            self.assertFalse(instance.claim_post_reinstall_notice(str(uuid4())))
            self.assertTrue(instance.claim_post_reinstall_notice(operation))
            self.assertFalse(reinstall.Reinstall(instance.prefix).claim_post_reinstall_notice(operation))


class VerifyInstalledDesktopTests(unittest.TestCase):
    def verify(
        self, states, *, stage="complete", busy=False, job_id="fixture", runtime="process_exited", grace=False,
    ):
        with (
            patch.object(main, "read_install_mode", return_value="installed"),
            patch.object(main, "reinstall_active", return_value=busy),
            patch.object(main, "runtime_state", return_value=runtime),
            patch.object(main, "launch_grace_elapsed", return_value=grace),
            patch.object(main, "install_progress", return_value={"stage": stage}),
            patch.object(main, "wait_for_kakao_window", AsyncMock(side_effect=states)),
            patch.object(main, "confirm_post_reinstall_notice", return_value=True) as notice,
            patch.object(main, "advance_installer") as advance,
            patch.object(main, "mark_reinstall_window") as state,
        ):
            asyncio.run(main.reconcile_installed_desktop(stage, job_id, set()))
        return notice, advance, state

    def test_stage_deadline_belongs_to_the_current_stage_file(self):
        with TemporaryDirectory() as temp:
            stage = Path(temp) / "stage"
            stage.write_text("launching")
            with patch.object(main, "INSTALL_STAGE_FILE", stage):
                modified = stage.stat().st_mtime
                with patch.object(main.time, "time", return_value=modified + main.KAKAO_LAUNCH_GRACE_SECONDS - 1):
                    self.assertFalse(main.launch_grace_elapsed("launching"))
                with patch.object(main.time, "time", return_value=modified + main.KAKAO_LAUNCH_GRACE_SECONDS):
                    self.assertTrue(main.launch_grace_elapsed("launching"))
                    self.assertFalse(main.launch_grace_elapsed("reinstall_checking_window"))

    def test_timeout_retry_can_be_available_without_claiming_client_ready(self):
        with TemporaryDirectory() as temp:
            stage = Path(temp) / "stage"
            stage.write_text("installed_launch_timed_out")
            with (
                patch.object(main, "INSTALL_STAGE_FILE", stage),
                patch.object(main, "read_install_mode", return_value="installed"),
                patch.object(main, "reinstall_status", return_value={"status": "complete"}),
                patch.object(main, "restart_pending", False),
                patch.object(main, "runtime_state", return_value="launch_timed_out"),
            ):
                health = main.install_progress()
        self.assertTrue(health["reinstall_available"])
        self.assertTrue(health["package_installed"])
        self.assertFalse(health["client_ready"])
        self.assertFalse(health["success"])

    def test_blank_window_at_launch_deadline_allows_explicit_retry_without_claiming_exit(self):
        notice, advance, state = self.verify(["none"], stage="launching", runtime="launching", grace=True)
        notice.assert_not_called()
        advance.assert_not_called()
        state.assert_called_once_with("installed_launch_timed_out", "launch_timed_out")

    def test_no_premature_timeout_or_false_success_when_window_is_absent_or_unreadable(self):
        for observation in ("none", "unavailable"):
            _, _, state = self.verify([observation], stage="launching", runtime="launching", grace=False)
            state.assert_not_called()
        _, _, state = self.verify(["unavailable"], stage="launching", runtime="launching", grace=True)
        state.assert_called_once_with("reinstall_launch_unconfirmed", "launch_timed_out")
        _, _, state = self.verify(
            ["none"], stage="reinstall_launch_unconfirmed", runtime="launch_timed_out", grace=True,
        )
        state.assert_called_once_with("installed_launch_timed_out", "launch_timed_out")

    def test_late_setup_blocks_retry_and_does_not_auto_acknowledge(self):
        notice, advance, state = self.verify(
            ["setup"], stage="installed_launch_timed_out", runtime="launch_timed_out", grace=True,
        )
        notice.assert_not_called()
        advance.assert_not_called()
        state.assert_called_once_with("reinstall_confirmation_required", "launch_timed_out")

    def test_late_client_can_still_complete_without_reinstalling(self):
        notice, advance, state = self.verify(
            ["client"], stage="installed_launch_timed_out", runtime="launch_timed_out", grace=True,
        )
        notice.assert_not_called()
        advance.assert_not_called()
        state.assert_called_once_with("complete", "process_running")

    def test_timed_out_post_rechecks_window_and_keeps_process_identity_requirement(self):
        body = main.ReinstallRequest(confirm="REINSTALL_KAKAO", request_id=uuid4())
        manager = MagicMock()
        manager.enqueue.return_value = ({"status": "queued"}, True)
        for observed in ("setup", "client", "unavailable", "none"):
            with (
                self.subTest(observed=observed),
                patch.dict(main.os.environ, {"KAKAO_CONTAINER_MANAGED": "1"}),
                patch.object(main, "authorize_viewer_session") as authorize,
                patch.object(main, "reinstall_task", None),
                patch.object(main, "restart_pending", False),
                patch.object(main, "install_progress", return_value={"stage": "installed_launch_timed_out"}),
                patch.object(main, "reinstall_status", return_value=None),
                patch.object(main, "read_install_mode", return_value="installed"),
                patch.object(main.reinstall, "instance", return_value=manager),
                patch.object(main, "wait_for_kakao_window", AsyncMock(return_value=observed)) as probe,
                patch.object(main, "run_kakao_reinstall", AsyncMock()) as work,
            ):
                manager.enqueue.reset_mock()
                if observed != "none":
                    with self.assertRaises(HTTPException) as result:
                        asyncio.run(main.start_kakao_reinstall(body, "Bearer test"))
                    self.assertEqual(result.exception.detail["code"], "reinstall_window_unconfirmed")
                    manager.enqueue.assert_not_called()
                    work.assert_not_awaited()
                else:
                    self.assertEqual(asyncio.run(main.start_kakao_reinstall(body, "Bearer test"))["status"], "queued")
                    manager.enqueue.assert_called_once_with(str(body.request_id), "installed")
                    work.assert_awaited_once_with(require_running_identity=True)
                authorize.assert_called_once_with("Bearer test")
                probe.assert_awaited_once()

    def test_timed_out_retry_never_falls_back_to_weak_process_identity(self):
        manager = MagicMock()
        manager.work.return_value = None
        with (
            patch.object(main.reinstall, "instance", return_value=manager),
            patch.object(main, "runtime_state", return_value="process_exited"),
        ):
            asyncio.run(main.run_kakao_reinstall(require_running_identity=True))
        manager.work.assert_called_once_with(main.update_reinstall_status, recovery=False, expect_running=True)

    def test_already_installed_with_setup_still_visible_is_not_complete(self):
        notice, advance, state = self.verify(["setup", "setup", "setup"])
        notice.assert_called_once()
        advance.assert_called_once()
        self.assertEqual(state.call_args.args, ("reinstall_confirmation_required", "launch_unconfirmed"))

    def test_finish_is_not_complete_until_a_client_window_is_seen(self):
        notice, advance, state = self.verify(["setup", "setup", "client"])
        notice.assert_called_once()
        advance.assert_called_once()
        self.assertEqual(state.call_args.args, ("complete", "process_running"))

    def test_without_completed_reinstall_a_new_install_action_is_not_dispatched(self):
        notice, advance, state = self.verify(["setup"], job_id=None)
        notice.assert_not_called()
        advance.assert_not_called()
        self.assertEqual(state.call_args.args, ("reinstall_confirmation_required", "launch_unconfirmed"))

    def test_active_reinstall_is_never_interrupted(self):
        notice, advance, state = self.verify([], busy=True)
        notice.assert_not_called()
        advance.assert_not_called()
        state.assert_not_called()

    def test_package_commit_moves_to_window_check_not_completed(self):
        with (
            patch.object(main, "write_install_mode") as mode,
            patch.object(main.reinstall, "write_atomic") as write,
        ):
            main.update_reinstall_status("installed")
        mode.assert_called_once_with("installed")
        self.assertEqual(write.call_args_list[0].args, (main.INSTALL_STAGE_FILE, "reinstall_checking_window\n"))
        self.assertEqual(write.call_args_list[1].args, (main.STATE_FILE, "launching\n"))

    def test_file_installation_and_runtime_readiness_are_independent(self):
        with TemporaryDirectory() as temp:
            stage = Path(temp) / "stage"
            stage.write_text("complete")
            with (
                patch.object(main, "INSTALL_STAGE_FILE", stage),
                patch.object(main, "read_install_mode", return_value="installed"),
                patch.object(main, "reinstall_status", return_value={"status": "complete"}),
                patch.object(main, "runtime_state", return_value="process_exited"),
            ):
                result = main.install_progress()
        self.assertTrue(result["package_installed"])
        self.assertFalse(result["client_ready"])
        self.assertFalse(result["success"])
