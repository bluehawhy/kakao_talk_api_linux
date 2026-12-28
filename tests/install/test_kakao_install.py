"""Run the real bootstrap logic against an isolated prefix without Wine or X11."""

import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest


SOURCE = (Path(__file__).parents[2] / "docker/entrypoint.sh").read_text()
# Omit the top-level X server/API startup and production process monitor.
BOOTSTRAP = (
    SOURCE[SOURCE.index("set_state() {"):SOURCE.index("cleanup() {")]
    + SOURCE[SOURCE.index("log_wine_clock() {"):SOURCE.index("# Reconcile persistent")]
).replace("/opt/installer", "$TEST_ROOT/installer").replace("/tmp/kakao-", "$TEST_ROOT/kakao-")

STUBS = r"""
set -eu
WINEPREFIX="$TEST_ROOT/prefix"
INSTALL_MODE="$TEST_ROOT/mode"
INSTALL_STAGE="$TEST_ROOT/stage"
STATE="$TEST_ROOT/state"
WINEBOOT=mock
WINEARCH=win64
DISPLAY=:99
ln() { :; }
wine_process_snapshot() { :; }
sleep() { :; }
curl() { echo "unexpected download" >&2; return 1; }
timeout() {
  echo "wineboot"
  printf 'mock' > "$WINEPREFIX/drive_c/windows/syswow64/kernel32.dll"
}
winetricks() { echo "winetricks"; }
xdotool() { printf '%s\n' "$WINDOW" | grep -Ei -- "$4"; }
wine() {
  case "$1" in
    --version) echo mock ;;
    reg) : ;;
    "$TEST_ROOT/installer/KakaoTalk_Setup.exe")
      echo "run-setup"
      if [ "$INSTALL_CLIENT" = yes ]; then
        mkdir -p "$(dirname "$CLIENT")"
        printf 'MZmock' > "$CLIENT"
      fi ;;
    *) printf 'run-client=%s\n' "$1" ;;
  esac
}
"""


class InstallTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.prefix = self.root / "prefix"
        self.drive = self.prefix / "drive_c"
        self.client = self.drive / "Program Files/Kakao/KakaoTalk/bin/KakaoTalkUI.exe"
        self.legacy = self.drive / "Program Files (x86)/Kakao/KakaoTalk/KakaoTalk.exe"
        self.mode = self.root / "mode"
        self.write(self.root / "installer/KakaoTalk_Setup.exe")
        for folder in ("system32", "syswow64"):
            for dll in ("kernel32.dll", "ntdll.dll"):
                self.write(self.drive / "windows" / folder / dll)
        self.write(self.prefix / "system.reg")
        self.write(self.prefix / ".kakao-dependencies-ready")
        self.write(self.prefix / "keep.data", b"persist")

    def test_launcher_exit_cannot_mark_install_wizard_complete(self):
        self.mode.write_text("installed")
        self.write(self.client)
        self.run_bootstrap(window="KakaoTalk Setup")
        self.assertEqual((self.root / "state").read_text().strip(), "launch_unconfirmed")
        self.assertEqual((self.root / "stage").read_text().strip(), "reinstall_confirmation_required")

    def test_windowless_wine_launcher_exit_remains_unverified(self):
        self.mode.write_text("installed")
        self.write(self.client)
        self.run_bootstrap(window="")
        self.assertEqual((self.root/"state").read_text().strip(),"launch_unconfirmed")
        self.assertEqual((self.root/"stage").read_text().strip(),"installed_client_unverified")

    @staticmethod
    def write(path, data=b"MZmock"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def run_bootstrap(self, window="", install=False):
        result = subprocess.run(
            ["sh", "-c", STUBS + BOOTSTRAP + "\nbootstrap_wine\n"],
            env={
                "PATH": os.defpath, "LANG": "C.UTF-8", "WINDOW": window,
                "TEST_ROOT": str(self.root), "CLIENT": str(self.client),
                "INSTALL_CLIENT": "yes" if install else "no",
            },
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=8,
        )
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual((self.prefix / "keep.data").read_bytes(), b"persist")
        return result.stdout

    def test_redeploy_recovers_modern_client_without_reinitializing_or_reinstalling(self):
        self.mode.write_text("install_failed")
        self.write(self.legacy)
        self.write(self.client)
        for window in ("KakaoTalk Setup", "카카오톡 설치"):
            log = self.run_bootstrap(window)
            self.assertIn(f"run-client={self.client}", log)
            discovery = next(line for line in log.splitlines() if line.startswith("KAKAO_INSTALL_DISCOVERY"))
            self.assertIn("decision=reuse", discovery)
            self.assertIn("executable=KakaoTalkUI.exe", discovery)
            self.assertNotIn(str(self.prefix), discovery)
            self.assertNotIn("run-setup", log)
            self.assertNotIn("wineboot", log)
            self.assertEqual(self.mode.read_text().strip(), "installed")

    def test_legacy_client_still_launches(self):
        self.write(self.legacy)
        self.assertIn(f"run-client={self.legacy}", self.run_bootstrap())

    def test_client_window_skips_duplicate_launch(self):
        self.write(self.client)
        for title in ("KakaoTalk", "카카오톡 "):
            log = self.run_bootstrap(title)
            self.assertIn("skipping a duplicate launch", log)
            self.assertNotIn("run-client=", log)

    def test_try_next_candidate_after_empty_or_corrupt_file(self):
        self.write(self.client, b"")
        self.write(self.legacy, b"not an executable")
        valid = self.drive / "users/app/AppData/Local/Kakao/BiN/kakaotalkui.EXE"
        self.write(valid)
        self.assertIn(f"run-client={valid}", self.run_bootstrap())

    def test_invalid_or_untrusted_files_do_not_count_as_install(self):
        self.mode.write_text("installed")
        self.write(self.client.with_name("CrashReporter.exe"))
        self.write(self.client.parent.parent / "KakaoTalkUI.exe")
        self.write(self.drive / "users/app/Downloads/KakaoTalk.exe")
        self.write(self.drive / "users/app/AppData/Local/Temp/bin/KakaoTalkUI.exe")
        self.write(self.root / "outside/bin/KakaoTalkUI.exe")
        self.client.symlink_to(self.root / "outside/bin/KakaoTalkUI.exe")
        self.legacy.parent.mkdir(parents=True)
        self.legacy.mkdir()
        (self.legacy.parent / "bin").symlink_to(self.root / "outside/bin")
        log = self.run_bootstrap()
        self.assertIn("retry_suppressed=1", log)
        self.assertIn("KAKAO_INSTALL_DISCOVERY decision=retry_suppressed startup_mode=installed executable=missing", log)
        self.assertNotIn("run-setup", log)
        self.assertNotIn("run-client=", log)
        self.assertEqual(self.mode.read_text().strip(), "install_failed")

    def test_missing_dll_and_client_do_not_wipe_or_reinstall_on_restart(self):
        (self.drive / "windows/syswow64/kernel32.dll").unlink()
        self.assertNotIn('rm -rf -- "$WINEPREFIX"', SOURCE)
        self.assertIn("retry_suppressed=1", self.run_bootstrap())

    def test_explicit_install_finds_current_payload_after_setup(self):
        self.mode.write_text("wine_requested")
        log = self.run_bootstrap("KakaoTalk Setup", install=True)
        self.assertEqual(log.count("run-setup"), 1)
        self.assertIn("KAKAO_INSTALL_RESULT=success executable=KakaoTalkUI.exe", log)
        self.assertIn("KAKAO_INSTALL_DISCOVERY decision=verified_after_setup", log)
        self.assertIn(f"run-client={self.client}", log)

    def test_exit_zero_alone_is_not_success_or_permission_to_retry(self):
        self.mode.write_text("wine_requested")
        log = self.run_bootstrap("카카오톡")
        self.assertIn("reason=executable_not_found installer_exit=0 waited_seconds=30", log)
        self.assertEqual(self.mode.read_text().strip(), "install_failed")
        self.assertNotIn("run-setup", self.run_bootstrap())
