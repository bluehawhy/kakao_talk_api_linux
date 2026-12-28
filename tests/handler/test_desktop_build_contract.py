import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from app.handler.desktop_build_contract import (
    artifact_names, package_artifact, prepare_environment, validate_basename,
    validate_request_id,
)


REQUEST = "12345678-1234-4123-8123-1234567890ab"
COMMIT = "a" * 40


class DesktopBuildContractTests(unittest.TestCase):
    def test_accepted_canonical_names(self):
        for basename in ("KakaoDesktop", "카카오톡", "내 채팅 1_테스트-2", "8", "가" * 40, "COM10"):
            with self.subTest(basename=basename):
                self.assertEqual(validate_basename(basename), basename)

    def test_unsafe_names_rejected(self):
        bad = ("", " ", " 테스트", "_test", "-test", "test ", "안녕.exe", ".", "..",
               "a/b", "a\\b", "c:drive", "a|b", "a;b", "a$b", 'a"b', "a\nb",
               "a\rb", "a\tb", "a%PATH%", "a&b", "a\x00b", "😀", "Ａ", "가",
               "가" * 41, "CON", "con", "PRN", "AUX", "NUL", "COM1", "LPT9", "CoM8")
        for basename in bad:
            with self.subTest(basename=repr(basename)):
                with self.assertRaises(ValueError):
                    validate_basename(basename)

    def test_request_id_requires_canonical_uuid4(self):
        self.assertEqual(validate_request_id(REQUEST), REQUEST)
        for candidate in ("", REQUEST.upper(), REQUEST.replace("-", ""),
                          "12345678-1234-1123-8123-1234567890ab",
                          "12345678-1234-4123-7123-1234567890ab", REQUEST + "\n"):
            with self.assertRaises(ValueError):
                validate_request_id(candidate)

    def test_workflow_inputs_and_default_event(self):
        named = prepare_environment({"GITHUB_EVENT_NAME": "workflow_dispatch",
                                     "RAW_BUILD_BASENAME": "내 채팅",
                                     "RAW_BUILD_REQUEST_ID": REQUEST})
        self.assertEqual(named["BUILD_EXE_NAME"], "내 채팅.exe")
        self.assertEqual(named["BUILD_ZIP_NAME"], "내 채팅-win-x64.zip")
        self.assertEqual(named["BUILD_ARTIFACT_NAME"], "KakaoDesktop-" + REQUEST)
        push = prepare_environment({"GITHUB_EVENT_NAME": "push",
                                    "RAW_BUILD_BASENAME": "evil\nBAD=1"})
        self.assertEqual(push["BUILD_BASENAME"], "KakaoDesktop")
        self.assertEqual(push["BUILD_ARTIFACT_NAME"], "KakaoDesktop-win-x64")
        with self.assertRaises(ValueError):
            prepare_environment({"GITHUB_EVENT_NAME": "workflow_dispatch",
                                 "RAW_BUILD_BASENAME": "bad\nEVIL=1",
                                 "RAW_BUILD_REQUEST_ID": REQUEST})
        with self.assertRaises(ValueError):
            prepare_environment({"GITHUB_EVENT_NAME": "workflow_dispatch",
                                 "RAW_BUILD_BASENAME": "OK", "RAW_BUILD_REQUEST_ID": ""})
        with self.assertRaises(ValueError):
            artifact_names("custom", "")

    def test_named_ci_proof_is_restricted_to_feature_branch_push(self):
        env = {"GITHUB_EVENT_NAME": "push", "GITHUB_REF_NAME": "feat/kakao-glass-windows",
               "CI_BUILD_MODE": "named-proof"}
        proof = prepare_environment(env)
        self.assertEqual(proof["BUILD_BASENAME"], "Glass 채팅 QA")
        self.assertEqual(proof["BUILD_ARTIFACT_NAME"], "KakaoDesktop-named-ci-proof")
        self.assertEqual(validate_request_id(proof["BUILD_REQUEST_ID"]), proof["BUILD_REQUEST_ID"])
        for event, branch in (("push", "main"), ("workflow_dispatch", "feat/kakao-glass-windows"),
                              ("pull_request", "feat/kakao-glass-windows")):
            with self.assertRaises(ValueError):
                prepare_environment(dict(env, GITHUB_EVENT_NAME=event, GITHUB_REF_NAME=branch))
        normal = prepare_environment(dict(env, CI_BUILD_MODE="default"))
        self.assertEqual(normal["BUILD_ARTIFACT_NAME"], "KakaoDesktop-win-x64")

    def _payload(self, root: Path, basename: str) -> Path:
        payload = root / basename
        for rel in (f"{basename}.exe", "Qt6Core.dll", "Qt6Gui.dll", "Qt6Widgets.dll",
                    "Qt6Network.dll", "platforms/qwindows.dll", "tls/qschannelbackend.dll",
                    "qt-desktop-build.md"):
            path = payload / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(("fixture-" + rel).encode("utf-8"))
        return payload

    def test_named_zip_manifest_unicode_and_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            basename = "카카오톡 채팅"
            payload_parent = root / "payload"
            self._payload(payload_parent, basename)
            output = root / "artifact"
            manifest = package_artifact(payload_parent, output, basename, REQUEST, COMMIT)
            self.assertEqual(set(manifest), {"basename", "request_id", "commit_sha",
                                             "zip_sha256", "exe_name", "zip_name"})
            self.assertEqual(manifest["request_id"], REQUEST)
            self.assertEqual(manifest["commit_sha"], COMMIT)
            self.assertEqual(manifest["exe_name"], basename + ".exe")
            self.assertEqual(manifest, json.loads((output / "manifest.json").read_text(encoding="utf-8")))
            zip_path = output / manifest["zip_name"]
            self.assertEqual(manifest["zip_sha256"], hashlib.sha256(zip_path.read_bytes()).hexdigest())
            self.assertEqual({p.name for p in output.iterdir()}, {manifest["zip_name"], "manifest.json"})
            with ZipFile(zip_path) as archive:
                self.assertIn(f"{basename}/{basename}.exe", archive.namelist())
                self.assertIn(f"{basename}/platforms/qwindows.dll", archive.namelist())
                self.assertTrue(all(name.startswith(basename + "/") for name in archive.namelist()))

    def test_missing_tls_and_extra_executable_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            payload = self._payload(root / "payload", "Custom")
            tls = payload / "tls/qschannelbackend.dll"
            tls.unlink()
            with self.assertRaisesRegex(ValueError, "tls_missing"):
                package_artifact(root / "payload", root / "artifact", "Custom", REQUEST, COMMIT)
            tls.write_bytes(b"fake TLS")
            exe = payload / "KakaoDesktop.exe"
            exe.write_bytes(b"unexpected")
            with self.assertRaisesRegex(ValueError, "unexpected_executable"):
                package_artifact(root / "payload", root / "artifact", "Custom", REQUEST, COMMIT)
            exe.unlink()
            out = root / "artifact"
            out.mkdir()
            (out / "old.zip").write_bytes(b"stale")
            with self.assertRaisesRegex(ValueError, "output_not_empty"):
                package_artifact(root / "payload", out, "Custom", REQUEST, COMMIT)


if __name__ == "__main__":
    unittest.main()
