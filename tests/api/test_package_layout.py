"""Regression checks for entrypoints preserved by the feature-package layout."""
from importlib import import_module
import os
from pathlib import Path
import runpy
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]


class PackageLayoutTests(unittest.TestCase):
    def test_existing_asgi_entrypoints_and_assets_are_available(self):
        for entrypoint, routes in (
            ("app.main", {"/healthz"}),
            ("app.gateway", {"/{path:path}"}),
            ("app.viewer_agent", {"/healthz", "/viewer/{asset_path:path}"}),
        ):
            with self.subTest(entrypoint=entrypoint):
                module = import_module(entrypoint)
                self.assertTrue(routes.issubset({route.path for route in module.app.routes}))
        from app import viewer_agent
        self.assertEqual(viewer_agent._managed_viewer_html(),
                         (ROOT / "app/viewer/viewer_managed.html").read_text(encoding="utf-8"))
        script = viewer_agent.viewer_asset("managed-client.js")
        self.assertEqual(Path(script.path), ROOT / "app/viewer/viewer_client.js")
        self.assertTrue(Path(script.path).is_file())

    def test_existing_cli_help_matches_new_feature_modules_without_gui(self):
        for old, new in (
            ("closed_room_target", "handler.closed_room_target"),
            ("named_chat", "handler.named_chat"),
            ("internal_draft", "handler.internal_draft"),
            ("internal_self_chat_api", "selftest.internal_self_chat_api"),
            ("internal_self_test", "selftest.internal_self_test"),
        ):
            with self.subTest(module=old):
                args = dict(cwd=ROOT, capture_output=True, text=True, timeout=10)
                legacy = subprocess.run([sys.executable, "-m", f"app.{old}", "--help"], **args)
                canonical = subprocess.run([sys.executable, "-m", f"app.{new}", "--help"], **args)
                self.assertEqual((legacy.returncode, legacy.stdout, legacy.stderr),
                                 (canonical.returncode, canonical.stdout, canonical.stderr))
                self.assertEqual(canonical.returncode, 0)
                self.assertIn("usage:", canonical.stdout)

    def test_reinstall_pending_bootstrap_check_retains_exit_code(self):
        with TemporaryDirectory() as tmp:
            env = {**os.environ, "WINEPREFIX": str(Path(tmp) / "wine64"),
                   "KAKAO_SETTINGS_DIR": str(Path(tmp) / "settings")}
            journal = Path(tmp) / ".kakao-reinstall" / "current.json"
            for status in (1, 0):
                if status == 0:
                    # Invalid journal must still suppress normal bootstrap.
                    journal.parent.mkdir()
                    journal.write_text("invalid", encoding="utf-8")
                for module in ("app.reinstall", "app.install.reinstall"):
                    with self.subTest(module=module, expected=status):
                        result = subprocess.run([sys.executable, "-m", module, "pending"],
                                                cwd=ROOT, env=env, capture_output=True, timeout=10)
                        self.assertEqual(result.returncode, status)

    def test_debug_supervisor_legacy_cli_delegates_without_starting_services(self):
        with patch("runpy.run_module") as delegate:
            runpy.run_path(str(ROOT / "app/debug_supervisor.py"), run_name="__main__")
        delegate.assert_called_once_with("app.runtime.debug_supervisor", run_name="__main__")

    def test_docker_copy_and_startup_paths_still_include_packages(self):
        for dockerfile in ("Dockerfile", "Dockerfile.desktop", "Dockerfile.viewer"):
            with self.subTest(dockerfile=dockerfile):
                self.assertIn("COPY app ./app", (ROOT / dockerfile).read_text())
        self.assertIn('"app.gateway:app"', (ROOT / "Dockerfile").read_text())
        self.assertIn('"app.viewer_agent:app"', (ROOT / "Dockerfile.viewer").read_text())
        entrypoint = (ROOT / "docker/entrypoint.sh").read_text()
        self.assertIn("uvicorn app.main:app", entrypoint)
        self.assertIn("python -m app.install.reinstall pending", entrypoint)
