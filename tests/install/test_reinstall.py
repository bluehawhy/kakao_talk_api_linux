"""Package replacement and API tests; no Wine client or real user files."""

from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import os
import signal
from types import SimpleNamespace
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import main
from app.install import reinstall


def write_pe(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"MZ" + bytes(58) + (64).to_bytes(4, "little") + b"PE\x00\x00" + payload)


def write_qt(client: Path, payload: bytes) -> None:
    write_pe(client, payload)
    root = client.parent.parent
    for marker in reinstall.QT_MARKERS[:-1]:
        (root / marker).write_bytes(b"data")
    write_pe(root / reinstall.QT_MARKERS[-1], b"reporter")


class ReinstallTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.prefix = Path(directory.name) / "wine64"
        self.package = self.prefix / reinstall.PACKAGE_PATHS[0]
        self.client = self.package / reinstall.CLIENT_PATHS[0]
        self.profile = self.prefix / "drive_c/users/app/AppData/Roaming/Kakao/private.bin"
        write_qt(self.client, b"original")
        self.profile.parent.mkdir(parents=True)
        self.profile.write_bytes(b"keep me")
        self.reinstall = reinstall.Reinstall(self.prefix)
        self.operation_id = str(uuid4())
        self.states = []

    def tearDown(self):
        self.assertEqual(self.profile.read_bytes(), b"keep me")

    def queue(self):
        job, created = self.reinstall.enqueue(self.operation_id, "installed")
        self.assertTrue(created)
        return job

    def run_work(self, callback, **kwargs):
        with (
            patch.object(self.reinstall, "_installer", return_value=Path("/fake/setup.exe")),
            patch.object(self.reinstall, "_run_setup", side_effect=callback) as setup,
            patch.object(reinstall, "stop_client") as stop,
        ):
            result = self.reinstall.work(self.states.append, **kwargs)
            return result, setup, stop

    def test_success_stages_only_program_then_installs_and_deduplicates(self):
        self.queue()

        def setup(_):
            self.assertFalse(self.package.exists())
            self.assertTrue(self.profile.is_file())
            write_qt(self.client, b"fresh")

        result, setup_mock, stop = self.run_work(setup, expect_running=True)
        self.assertEqual(result, self.client)
        self.assertEqual(self.states, ["stopping", "installing", "installed"])
        stop.assert_called_once_with(self.client, expect_running=True)
        setup_mock.assert_called_once()
        backup = self.reinstall.directory / self.operation_id / "previous-package"
        self.assertFalse(backup.exists())
        self.assertTrue(self.client.read_bytes().endswith(b"fresh"))
        self.assertEqual(self.reinstall.status()["status"], "complete")
        self.assertEqual(self.reinstall.enqueue(self.operation_id, "installed")[1], False)
        self.reinstall.enqueue(str(uuid4()), "installed")
        self.assertEqual(self.reinstall.enqueue(self.operation_id, "installed")[1], False)

    def test_install_failure_restores_original_and_preserves_partial_separately(self):
        self.queue()

        def fail(_):
            self.client.parent.mkdir(parents=True)
            self.client.write_bytes(b"partial")
            raise reinstall.ReinstallError("installer_failed")

        path, _, _ = self.run_work(fail)
        self.assertEqual(path, self.client)
        self.assertTrue(self.client.read_bytes().endswith(b"original"))
        self.assertEqual(self.reinstall.status()["status"], "failed")
        partial = self.reinstall.directory / self.operation_id / "failed-new-package"
        self.assertTrue((partial / reinstall.CLIENT_PATHS[0]).exists())
        with self.assertRaisesRegex(reinstall.ReinstallError, "retained_packages_require_review"):
            self.reinstall.enqueue(str(uuid4()), "installed")

    def test_timeout_holds_backup_and_clean_start_recovers_without_reinstalling(self):
        self.queue()

        def timeout(_):
            raise reinstall.ReinstallError("installer_timeout")

        path, _, _ = self.run_work(timeout)
        self.assertIsNone(path)
        self.assertFalse(self.package.exists())
        self.assertEqual(self.reinstall.status()["status"], "recovery_required")
        path, setup, _ = self.run_work(timeout, recovery=True)
        setup.assert_not_called()
        self.assertEqual(path, self.client)
        self.assertEqual(self.reinstall.status()["status"], "failed")
        self.assertTrue(self.client.read_bytes().endswith(b"original"))

    def test_install_interruption_between_move_and_journal_check_skips_setup_on_boot(self):
        self.queue()
        work = self.reinstall.directory / self.operation_id
        work.mkdir()
        self.package.rename(work / "previous-package")
        path, setup, _ = self.run_work(None, recovery=True)
        setup.assert_not_called()
        self.assertEqual(path, self.client)
        self.assertEqual(self.reinstall.status()["reason"], "reinstall_interrupted")

    def test_unverified_client_prevents_any_package_move(self):
        self.queue()
        with (
            patch.object(self.reinstall, "_installer", return_value=Path("/fake/setup.exe")),
            patch.object(self.reinstall, "_run_setup") as setup,
            patch.object(reinstall, "stop_client", side_effect=reinstall.ReinstallError("client_identity_unverified")),
        ):
            self.assertIsNone(self.reinstall.work(self.states.append))
        setup.assert_not_called()
        self.assertTrue(self.client.read_bytes().endswith(b"original"))
        self.assertEqual(self.reinstall.status()["reason"], "client_identity_unverified")

    def test_unsupported_path_symlink_and_multiple_packages_fail_closed(self):
        other = self.prefix / reinstall.PACKAGE_PATHS[1] / reinstall.CLIENT_PATHS[1]
        write_pe(other, b"other")
        with self.assertRaisesRegex(reinstall.ReinstallError, "unsupported_package_path"):
            self.queue()
        other.unlink()
        self.client.unlink()
        self.client.symlink_to(self.profile)
        with self.assertRaisesRegex(reinstall.ReinstallError, "unsupported_package_path"):
            self.queue()
        self.assertIsNone(self.reinstall.status())

    def use_user_programs(self):
        self.package.rename(self.package.with_name("not-a-candidate"))
        self.package = self.prefix / "drive_c/users/Private Fixture/Appdata/LOCAL/programs/kakao/KakaoTalk"
        self.client = self.package / "bin" / "kakaotalkui.EXE"
        write_qt(self.client, b"original")

    def test_qt_local_programs_reinstalls_only_the_mixed_case_application_folder(self):
        self.use_user_programs()
        local = self.package.parents[2]
        private_data = local / "Kakao/KakaoTalk/do-not-delete.db"
        private_data.parent.mkdir(parents=True)
        private_data.write_bytes(b"private")
        output = StringIO()
        with redirect_stdout(output):
            queued = self.queue()
        self.assertIn("decision=accepted layout=local_programs_qt", output.getvalue())
        self.assertNotIn("Private Fixture", output.getvalue())
        self.assertNotIn(str(self.prefix), output.getvalue())
        self.assertEqual(queued["slot"], reinstall.LOCAL_PROGRAMS_SLOT)
        self.assertEqual(reinstall.journal_path(queued), self.package.relative_to(self.prefix))

        def setup(_):
            self.assertFalse(self.package.exists())
            self.assertEqual(private_data.read_bytes(), b"private")
            write_qt(self.client, b"fresh")

        path, setup_mock, _ = self.run_work(setup)
        self.assertEqual(path, self.client)
        setup_mock.assert_called_once()
        self.assertEqual(private_data.read_bytes(), b"private")
        self.assertFalse((self.reinstall.directory / self.operation_id / "previous-package").exists())

    def test_local_programs_rollback_case_variant_preserves_prior_package(self):
        self.use_user_programs()
        self.queue()
        different_case = self.package.with_name("KAKAOTALK")

        def fail(_):
            different_case.mkdir()
            (different_case / "partial.txt").write_bytes(b"failed")
            raise reinstall.ReinstallError("installer_failed")

        path, _, _ = self.run_work(fail)
        self.assertEqual(path, self.client)
        self.assertFalse(different_case.exists())
        self.assertTrue(self.client.read_bytes().endswith(b"original"))
        self.assertEqual(self.reinstall.status()["status"], "failed")

    def test_only_approved_program_root_can_be_used_even_if_other_payload_looks_valid(self):
        self.use_user_programs()
        self.package.rename(self.package.with_name("not-a-candidate"))
        local = self.package.parents[2]
        outside = local / "Kakao/KakaoTalk" / reinstall.CLIENT_PATHS[0]
        write_qt(outside, b"private data tree")
        with self.assertRaisesRegex(reinstall.PackagePathError, "unsupported_package_path") as error:
            self.queue()
        self.assertEqual(error.exception.reason, "no_approved_package")
        write_pe(self.client, b"standalone executable")
        with self.assertRaises(reinstall.PackagePathError) as error:
            self.queue()
        self.assertEqual(error.exception.reason, "qt_payload_incomplete")
        self.assertTrue(outside.exists())
        self.assertIsNone(self.reinstall.status())

    def test_case_collision_symlink_and_nested_mounts_are_rejected_before_queueing(self):
        self.use_user_programs()
        twin = self.package.with_name("KAKAOTALK")
        twin.mkdir()
        with self.assertRaises(reinstall.PackagePathError) as error:
            self.queue()
        self.assertEqual(error.exception.reason, "case_collision")

        twin.rmdir()
        with patch.object(reinstall, "mount_paths", return_value=(self.package / "bin",)):
            with self.assertRaises(reinstall.PackagePathError) as error:
                self.queue()
            self.assertEqual(error.exception.reason, "mount_boundary")
        with patch.object(reinstall, "mount_paths", return_value=(self.package.parents[2],)):
            with self.assertRaises(reinstall.PackagePathError) as error:
                self.queue()
            self.assertEqual(error.exception.reason, "mount_boundary")

        data = self.package.rename(self.package.with_name("outside"))
        self.package.symlink_to(data, target_is_directory=True)
        with self.assertRaises(reinstall.PackagePathError) as error:
            self.queue()
        self.assertEqual(error.exception.reason, "unsafe_component")
        self.assertIsNone(self.reinstall.status())

    def test_multiple_profile_programs_and_unsafe_journal_path_never_mutate_files(self):
        self.use_user_programs()
        other = self.prefix / "drive_c/users/Other Profile" / reinstall.LOCAL_PROGRAMS_TAIL / reinstall.CLIENT_PATHS[0]
        write_qt(other, b"second copy")
        with self.assertRaises(reinstall.PackagePathError) as error:
            self.queue()
        self.assertEqual(error.exception.reason, "multiple_packages")
        for relative in (
            "../../somewhere", "drive_c/users/app/AppData/Local/Kakao/KakaoTalk",
            "drive_c/users/../AppData/Local/Programs/Kakao/KakaoTalk",
        ):
            with self.assertRaises(ValueError):
                reinstall.journal_path({"slot": reinstall.LOCAL_PROGRAMS_SLOT, "package_relative": relative})
        self.assertIsNone(self.reinstall.status())

    def test_legacy_program_files_case_is_supported_without_user_programs_expansion(self):
        self.package.rename(self.package.with_name("not-a-candidate"))
        self.package = self.prefix / "drive_c" / "Program Files (X86)" / "KAKAO" / "kakaotalk"
        self.client = self.package / "kakaotalk.EXE"
        write_pe(self.client, b"legacy")
        pkg = reinstall.installed_package(self.prefix)
        self.assertEqual(pkg.client, self.client)
        self.assertEqual(pkg.slot, 1)
        self.assertEqual(reinstall.journal_path({"slot": 1}), reinstall.PACKAGE_PATHS[1])

    def test_health_support_probe_is_read_only_and_does_not_expose_profile(self):
        self.use_user_programs()
        with (
            patch.object(reinstall, "instance", return_value=self.reinstall),
            patch.object(main, "read_install_mode", return_value="installed"),
        ):
            body = TestClient(main.app).get("/healthz")
        self.assertIs(body.json()["installation"]["reinstall_package_supported"], True)
        self.assertNotIn("Private Fixture", body.text)
        self.assertNotIn(str(self.prefix), body.text)
        self.assertIsNone(self.reinstall.status())
        self.client.unlink()
        # The queue must revalidate even after a positive health result.
        with self.assertRaises(reinstall.PackagePathError):
            self.queue()

    def test_process_matching_signals_only_verified_binary_and_skips_unrelated_process(self):
        proc = self.prefix.parent / "mock-proc"
        target, unrelated = proc / "12001", proc / "12002"
        target.mkdir(parents=True)
        unrelated.mkdir()
        details = self.client.stat()
        dev = f"{os.major(details.st_dev):02x}:{os.minor(details.st_dev):02x}"
        (target / "comm").write_text("KakaoTalkUI.exe\n")
        (target / "maps").write_text(f"111-222 r--p 00000000 {dev} {details.st_ino} {self.client}\n")
        (unrelated / "comm").write_text("OtherClient.exe\n")
        with (
            patch.object(os, "pidfd_open", side_effect=lambda _: os.open("/dev/null", os.O_RDONLY)) as pid_open,
            patch.object(signal, "pidfd_send_signal") as send,
            patch.object(reinstall.subprocess, "run", return_value=SimpleNamespace(returncode=1, stdout=b"")),
        ):
            reinstall.stop_client(self.client, proc=proc, expect_running=True)
            pid_open.assert_called_once_with(12001)
            self.assertEqual(send.call_args.args[1], signal.SIGTERM)
            send.reset_mock()
            (target / "maps").write_text(f"111-222 r--p 00000000 {dev} 1 {self.client}\n")
            with self.assertRaisesRegex(reinstall.ReinstallError, "client_identity_unverified"):
                reinstall.stop_client(self.client, proc=proc, expect_running=True)
            send.assert_not_called()

    def test_api_requires_viewer_authorization_confirmation_and_deduplicates(self):
        def auth(value):
            if value != "Bearer fixture":
                raise HTTPException(status_code=401, detail={"code": "viewer_session_required"})

        async def worker(**_):
            return None

        payload = {"confirm": "REINSTALL_KAKAO", "request_id": self.operation_id}
        auth_headers = {"Authorization": "Bearer fixture"}
        with (
            patch.object(main, "authorize_viewer_session", side_effect=auth),
            patch.object(main, "run_kakao_reinstall", side_effect=worker) as launch,
            patch.object(main, "read_install_mode", return_value="installed"),
            patch.object(main, "reinstall_task", None),
            patch.object(reinstall, "instance", return_value=self.reinstall),
            patch.dict(main.os.environ, {"KAKAO_CONTAINER_MANAGED": "1"}),
        ):
            client = TestClient(main.app)
            self.assertEqual(client.post("/v1/kakao/reinstall", json=payload).status_code, 401)
            self.assertEqual(client.post("/v1/kakao/reinstall", headers=auth_headers,
                                         json={**payload, "confirm": "DELETE_WINE_DATA"}).status_code, 422)
            self.assertIsNone(self.reinstall.status())
            for _ in range(2):
                response = client.post("/v1/kakao/reinstall", headers=auth_headers, json=payload)
                self.assertEqual(response.status_code, 202, response.text)
                self.assertEqual(response.json()["status"], "queued")
            launch.assert_awaited_once()
            response = client.post("/v1/kakao/reinstall", headers=auth_headers,
                                   json={**payload, "request_id": str(uuid4())})
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json()["detail"]["code"], "reinstall_busy")


if __name__ == "__main__":
    unittest.main()
