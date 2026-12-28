from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi import HTTPException

from app.handler import app_device_auth as auth
from app.handler import local_app_grant as local

ROOT = Path(__file__).resolve().parents[2]
SYNTHETIC_BRIDGE = "b" * 43


class LocalGrantTests(TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.registry = auth.DeviceRegistry(Path(temp) / "registry")
        self.env = self.enterContext(patch.dict(os.environ, {
            "KAKAO_LOCAL_INSTANCE": "isolated-v1",
            "KAKAO_LOCAL_BRIDGE_TOKEN": SYNTHETIC_BRIDGE,
            "KAKAO_APP_DEVICES_DIR": str(self.registry.directory),
        }))
        self.clock = self.enterContext(patch.object(auth.time, "time", return_value=1000))

    def test_disabled_default_and_wrong_instance_or_secret(self):
        for instance in (None, "", "production", "isolated-v1 "):
            with self.subTest(instance=instance), patch.dict(os.environ):
                if instance is None:
                    os.environ.pop("KAKAO_LOCAL_INSTANCE")
                else:
                    os.environ["KAKAO_LOCAL_INSTANCE"] = instance
                with self.assertRaisesRegex(local.LocalGrantDenied, "^local_grant_denied$"):
                    local.issue(SYNTHETIC_BRIDGE, registry=self.registry)
        for secret in (None, "", "B" * 43, SYNTHETIC_BRIDGE + " ", "é" * 43):
            with self.subTest(secret=secret), self.assertRaises(local.LocalGrantDenied):
                local.issue(secret, registry=self.registry)
        self.assertFalse(self.registry.path.exists())

    def test_registry_compatible_one_hour_hash_and_expiry(self):
        grant = local.issue(SYNTHETIC_BRIDGE, registry=self.registry)
        principal = self.registry.authorize("Bearer " + grant["device_token"])
        self.assertEqual(principal.subject, grant["device_id"])
        self.assertEqual(grant["expires_at"], 4600)
        self.assertEqual(principal.expiry, 4600)
        self.assertNotIn(grant["device_token"].encode(), self.registry.path.read_bytes())
        self.assertNotIn(SYNTHETIC_BRIDGE.encode(), self.registry.path.read_bytes())
        self.assertEqual(self.registry.list_devices()[0]["label"], "LOCAL")
        self.clock.return_value = 4600
        with self.assertRaises(HTTPException):
            self.registry.authorize("Bearer " + grant["device_token"])
        self.assertEqual(self.registry.list_devices(), [])

    def test_revoke_only_cli_issued_grant_and_binding(self):
        old = self.registry.exchange(self.registry.issue("PC")["code"], "fixture")
        same_label = self.registry.exchange(self.registry.issue("LOCAL")["code"], "fixture")
        grant = local.issue(SYNTHETIC_BRIDGE, registry=self.registry)
        principal = self.registry.authorize("Bearer " + grant["device_token"])
        self.registry.bind_viewer(principal, "Bearer " + "v" * 43, 1200)
        for other in (old, same_label):
            with self.assertRaisesRegex(local.LocalGrantDenied, "^local_grant_not_found$"):
                local.revoke(SYNTHETIC_BRIDGE, other["device_id"], other["device_token"], registry=self.registry)
            self.registry.authorize("Bearer " + other["device_token"])
        with self.assertRaises(local.LocalGrantDenied):
            local.revoke("x" * 43, grant["device_id"], grant["device_token"], registry=self.registry)
        self.assertEqual(local.revoke(SYNTHETIC_BRIDGE, grant["device_id"], grant["device_token"], registry=self.registry), {"revoked": True})
        with self.registry._database() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM viewer_bindings WHERE device_id=?", (grant["device_id"],)).fetchone()[0], 0)
        with self.assertRaises(HTTPException):
            self.registry.authorize("Bearer " + grant["device_token"])
        self.assertEqual(len(self.registry.list_devices()), 2)

    def test_registry_limit_and_pruning(self):
        first = local.issue(SYNTHETIC_BRIDGE, registry=self.registry)
        principal=self.registry.authorize("Bearer "+first["device_token"])
        self.registry.bind_viewer(principal,"Bearer "+"v"*43,1200)
        with patch.object(local, "MAX_DEVICES", 1):
            second = local.issue(SYNTHETIC_BRIDGE, registry=self.registry)
            self.assertEqual(first["device_id"],second["device_id"])
            self.assertNotEqual(first["device_token"],second["device_token"])
            with self.assertRaises(HTTPException):
                self.registry.authorize("Bearer "+first["device_token"])
            with self.assertRaises(local.LocalGrantDenied):
                local.revoke(SYNTHETIC_BRIDGE,first["device_id"],first["device_token"],registry=self.registry)
            self.assertEqual(self.registry.authorize("Bearer "+second["device_token"]).subject,second["device_id"])
            with self.assertRaises(HTTPException):
                self.registry.validate_viewer(principal,"Bearer "+"v"*43)
            self.clock.return_value=second["expires_at"]
            third=local.issue(SYNTHETIC_BRIDGE,registry=self.registry)
        self.assertEqual(first["device_id"],third["device_id"])
        self.assertNotEqual(second["device_token"],third["device_token"])
        with self.registry._database() as conn:
            self.assertEqual(conn.execute("SELECT device_id FROM local_issued_grants").fetchall()[0][0], third["device_id"])

    def test_fresh_local_grant_respects_registry_limit(self):
        prior=self.registry.exchange(self.registry.issue("fixture")["code"],"fixture")
        with patch.object(local,"MAX_DEVICES",1):
            with self.assertRaisesRegex(local.LocalGrantDenied,"^local_grant_limit$"):
                local.issue(SYNTHETIC_BRIDGE,registry=self.registry)
        self.assertEqual(self.registry.authorize("Bearer "+prior["device_token"]).subject,prior["device_id"])
        self.assertEqual(len(self.registry.list_devices()),1)

    def test_real_cli_pipes_fixed_errors_and_receipt(self):
        def run(*args, secret=SYNTHETIC_BRIDGE + "\n"):
            return subprocess.run([sys.executable, "-m", "app.handler.local_app_grant", *args],
                                  cwd=ROOT, input=secret, text=True, capture_output=True,
                                  env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}, timeout=10)
        for bad in (SYNTHETIC_BRIDGE + "\nx", SYNTHETIC_BRIDGE + " ", ""):
            denied = run("issue", secret=bad)
            self.assertEqual((denied.returncode, denied.stdout, denied.stderr), (1, "", "local_grant_denied\n"))
        denied = run("issue", "unexpected-test-argument")
        self.assertEqual(denied.returncode, 2)
        self.assertNotIn("unexpected-test-argument", denied.stderr)
        receipt = run("issue")
        self.assertEqual((receipt.returncode, receipt.stderr), (0, ""), receipt.stderr)
        grant = json.loads(receipt.stdout)
        self.assertEqual(set(grant), {"device_token", "device_id", "expires_at"})
        self.assertEqual(len(grant["device_token"]), 43)
        self.assertEqual(len(grant["device_id"]), 32)
        revoked = run("revoke", "--device-id", grant["device_id"], secret=SYNTHETIC_BRIDGE+"\n"+grant["device_token"]+"\n")
        self.assertEqual((revoked.returncode, json.loads(revoked.stdout), revoked.stderr), (0, {"revoked": True}, ""))


class LocalComposeTests(TestCase):
    def test_standalone_configuration_never_reuses_deployed_stack(self):
        text = (ROOT / "compose.local.yaml").read_text()
        normal = (ROOT / "compose.yaml").read_text()
        self.assertIn("name: kakao-local\n", text)
        self.assertNotIn("KAKAO_LOCAL_INSTANCE:", normal)
        self.assertNotIn("KAKAO_LOCAL_BRIDGE_TOKEN:", normal)
        self.assertNotIn("7a05c19cb2eec3e4_kakao-wine", text)
        self.assertNotIn("external:", text)
        self.assertNotIn("network_mode:", text)
        self.assertNotIn("com.bluewaikiki.project.slug", text)
        self.assertNotIn("docker.sock", text)
        api, rest = text.split("\n  kakao-desktop:\n", 1)
        desktop, viewer = rest.split("\n  kakao-viewer:\n", 1)
        self.assertIn('"127.0.0.1:18000:8000"', api)
        self.assertIn('"127.0.0.1:18080:6080"', viewer)
        self.assertNotIn("ports:", desktop)
        self.assertIn("kakao-local-wine:/data/wine", desktop)
        self.assertIn("kakao-local-settings:/data/settings", viewer)
        self.assertIn("name: kakao-local-network", text)
        self.assertIn("name: kakao-local-wine", text)
        self.assertIn("name: kakao-local-settings", text)
        self.assertEqual(text.count("KAKAO_CONTROL_TOKEN: ${KAKAO_CONTROL_TOKEN:?"), 3)
        self.assertEqual(text.count("KAKAO_LOCAL_BRIDGE_TOKEN: ${KAKAO_LOCAL_BRIDGE_TOKEN:?"), 2)
        self.assertEqual(text.count("io.bluewaikiki.kakao.local: isolated-v1"), 6)
