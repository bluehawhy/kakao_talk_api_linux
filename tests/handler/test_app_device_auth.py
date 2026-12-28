from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi import HTTPException
from app.handler import app_device_auth as auth


class AppDeviceAuthTests(TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.registry = auth.DeviceRegistry(Path(temp) / "registry")
        self.clock = self.enterContext(patch.object(auth.time, "time", return_value=1000))

    def test_single_use_hash_at_rest_and_revoke(self):
        code = self.registry.issue("Synthetic PC")["code"]
        data = self.registry.exchange(code, "synthetic-peer")
        token = "Bearer " + data["device_token"]
        principal = self.registry.authorize(token)
        self.assertEqual(principal.subject, data["device_id"])
        disk = self.registry.path.read_bytes()
        self.assertNotIn(code.replace("-", "").encode(), disk)
        self.assertNotIn(data["device_token"].encode(), disk)
        self.assertEqual(self.registry.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.registry.directory.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.registry.list_devices(), [
            {"device_id": data["device_id"], "label": "Synthetic PC", "created_at": 1000,
             "expires_at": data["expires_at"]}])
        with self.assertRaises(HTTPException) as denied:
            self.registry.exchange(code, "synthetic-peer")
        self.assertEqual(denied.exception.status_code, 401)
        self.registry.revoke(data["device_id"])
        with self.assertRaises(HTTPException):
            self.registry.authorize(token)

    def test_concurrent_consumption_once(self):
        code = self.registry.issue("Synthetic PC")["code"]
        def attempt(_):
            try:
                return self.registry.exchange(code, "same")
            except HTTPException:
                return None
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sum(result is not None for result in pool.map(attempt, range(4))), 1)

    def test_expiry_and_revalidation(self):
        code = self.registry.issue("Synthetic PC")["code"]
        self.clock.return_value = 1000 + auth.CODE_TTL
        with self.assertRaises(HTTPException):
            self.registry.exchange(code, "peer")
        code = self.registry.issue("Synthetic PC")["code"]
        enrolled = self.registry.exchange(code, "peer")
        token = "Bearer " + enrolled["device_token"]
        self.registry.authorize(token)
        self.clock.return_value = enrolled["expires_at"]
        with self.assertRaises(HTTPException):
            self.registry.authorize(token)
        with self.assertRaises(HTTPException) as failure:
            self.registry.revoke(enrolled["device_id"])
        self.assertEqual(failure.exception.status_code, 404)

    def test_rate_limit_and_global_bound(self):
        for i in range(auth.GLOBAL_ATTEMPTS):
            with self.assertRaises(HTTPException) as failure:
                self.registry.exchange("bad", str(i))
            self.assertEqual(failure.exception.status_code, 401)
        with self.assertRaises(HTTPException) as failure:
            self.registry.exchange("bad", "new")
        self.assertEqual(failure.exception.status_code, 429)
        self.clock.return_value += auth.RATE_WINDOW
        for _ in range(auth.PEER_ATTEMPTS):
            with self.assertRaises(HTTPException) as failure:
                self.registry.exchange("bad", "peer")
            self.assertEqual(failure.exception.status_code, 401)
        with self.assertRaises(HTTPException) as failure:
            self.registry.exchange("bad", "peer")
        self.assertEqual(failure.exception.status_code, 429)

    def test_no_admin_or_viewer_fallback_and_insecure_store(self):
        with self.assertRaises(HTTPException) as failure:
            self.registry.authorize("Bearer synthetic-viewer-token")
        self.assertEqual(failure.exception.status_code, 401)
        self.registry.directory.mkdir(mode=0o755)
        with self.assertRaises(HTTPException) as failure:
            self.registry.issue("Synthetic PC")
        self.assertEqual(failure.exception.status_code, 503)


    def test_viewer_binding_device_mismatch_restart_expiry_and_revocation(self):
        p1_data = self.registry.exchange(self.registry.issue("PC1")["code"], "peer")
        p2_data = self.registry.exchange(self.registry.issue("PC2")["code"], "peer")
        p1 = self.registry.authorize("Bearer "+p1_data["device_token"])
        p2 = self.registry.authorize("Bearer "+p2_data["device_token"])
        viewer = "Bearer " + "V"*43
        with self.assertRaises(HTTPException):
            self.registry.validate_viewer(p1, viewer)
        self.registry.bind_viewer(p1, viewer, 1100)
        with self.assertRaises(HTTPException):
            self.registry.bind_viewer(p2, viewer, 1100)
        with self.assertRaises(HTTPException):
            self.registry.validate_viewer(p2, viewer)
        reloaded = auth.DeviceRegistry(self.registry.directory)
        reloaded.validate_viewer(p1, viewer)
        self.assertNotIn(viewer[7:].encode(), reloaded.path.read_bytes())
        self.registry.unbind_viewer(p2, viewer)
        self.registry.validate_viewer(p1, viewer)
        self.clock.return_value = 1100
        with self.assertRaises(HTTPException):
            self.registry.validate_viewer(p1, viewer)
        self.registry.bind_viewer(p1, viewer, 1200)
        self.registry.revoke(p1.subject)
        with self.assertRaises(HTTPException):
            self.registry.validate_viewer(p1, viewer)

    def test_viewer_logout_and_rebinding_invalidates_prior(self):
        data = self.registry.exchange(self.registry.issue("PC")["code"], "peer")
        p = self.registry.authorize("Bearer "+data["device_token"])
        a, b = "Bearer " + "A"*43, "Bearer " + "B"*43
        self.registry.bind_viewer(p, a, 2000)
        self.registry.bind_viewer(p, b, 2000)
        with self.assertRaises(HTTPException):
            self.registry.validate_viewer(p, a)
        self.registry.validate_viewer(p, b)
        self.registry.unbind_viewer(p, b)
        with self.assertRaises(HTTPException):
            self.registry.validate_viewer(p, b)


class AppDeviceCliTests(TestCase):
    def test_terminal_issue_list_consume_revoke_and_safe_errors(self):
        import json
        import os
        import subprocess
        import sys

        with TemporaryDirectory() as temp:
            directory = Path(temp) / "registry"
            env = {**os.environ, "KAKAO_APP_DEVICES_DIR": str(directory),
                   "PYTHONDONTWRITEBYTECODE": "1"}

            def run(*args):
                return subprocess.run(
                    [sys.executable, "-m", "app.handler.app_device_auth", *args],
                    env=env, capture_output=True, text=True, timeout=10, check=False)

            issued = run("issue", "--name", "Synthetic terminal PC")
            self.assertEqual(issued.returncode, 0, issued.stderr)
            code = json.loads(issued.stdout)["code"]
            self.assertEqual(issued.stderr, "")
            self.assertEqual(json.loads(run("list").stdout), [])
            registry = auth.DeviceRegistry(directory)
            data = registry.exchange(code, "synthetic")
            with self.assertRaises(HTTPException):
                registry.exchange(code, "synthetic")
            listed = run("list")
            self.assertEqual(listed.returncode, 0)
            self.assertEqual(json.loads(listed.stdout)[0]["device_id"], data["device_id"])
            self.assertNotIn(data["device_token"], listed.stdout)
            self.assertNotIn(code, listed.stdout)
            self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
            self.assertEqual(registry.path.stat().st_mode & 0o777, 0o600)
            withdrawn = run("revoke", "--device-id", data["device_id"])
            self.assertEqual(withdrawn.returncode, 0, withdrawn.stderr)
            self.assertEqual(json.loads(withdrawn.stdout), {"revoked": True})
            self.assertEqual(json.loads(run("list").stdout), [])
            with self.assertRaises(HTTPException):
                registry.authorize("Bearer " + data["device_token"])
            invalid = run("revoke", "--device-id", data["device_token"])
            self.assertNotEqual(invalid.returncode, 0)
            self.assertNotIn(data["device_token"], invalid.stderr)
            self.assertEqual(invalid.stdout, "")
            unknown = run("list", data["device_token"])
            self.assertEqual(unknown.returncode, 2)
            self.assertNotIn(data["device_token"], unknown.stderr)
            self.assertEqual(unknown.stdout, "")


class AppDeviceConsoleTests(TestCase):
    def test_interactive_issue_list_delete_cancel_and_confirm(self):
        with TemporaryDirectory() as temp:
            registry = auth.DeviceRegistry(Path(temp) / "registry")
            enrolled = registry.exchange(registry.issue("Existing PC")["code"], "peer")
            output = []
            inputs = iter(["wrong", "1", "", "1", "New PC", "2", "3", "",
                           "3", "99", "3", "1", "", "3", enrolled["device_id"], "예", "4"])
            def read(_prompt):
                return next(inputs)
            self.assertEqual(auth.interactive_console(registry, read=read, write=output.append), 0)
            text = "\n".join(output)
            self.assertIn("Existing PC", text)
            self.assertIn("삭제 대상: Existing PC", text)
            self.assertIn("권한을 해제했습니다", text)
            self.assertEqual(text.count("등록코드: "), 1)
            self.assertNotIn(enrolled["device_token"], text)
            self.assertEqual(registry.list_devices(), [])

    def test_eof_interrupt_and_unconfirmed_selection_do_not_revoke(self):
        with TemporaryDirectory() as temp:
            registry = auth.DeviceRegistry(Path(temp) / "registry")
            enrolled = registry.exchange(registry.issue("Existing PC")["code"], "peer")
            for error_type in [EOFError, KeyboardInterrupt]:
                output = []
                inputs = iter(["3", "1"])
                def read(_prompt):
                    try:
                        return next(inputs)
                    except StopIteration:
                        raise error_type()
                self.assertEqual(auth.interactive_console(registry, read=read, write=output.append), 0)
                self.assertEqual(len(registry.list_devices()), 1)
                registry.authorize("Bearer " + enrolled["device_token"])


class AppDeviceFavoritesTests(TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.registry = auth.DeviceRegistry(Path(temp) / "registry")
        self.clock = self.enterContext(patch.object(auth.time, "time", return_value=1000))
        a = self.registry.exchange(self.registry.issue("Synthetic A")["code"], "peer")
        self.clock.return_value += 10
        b = self.registry.exchange(self.registry.issue("Synthetic B")["code"], "peer")
        self.a = self.registry.authorize("Bearer "+a["device_token"])
        self.b = self.registry.authorize("Bearer "+b["device_token"])

    def test_duplicate_names_separate_ids_restart_and_device_isolation(self):
        first = self.registry.add_favorite(self.a, "Synthetic room")
        second = self.registry.add_favorite(self.a, "Synthetic room", "group")
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(set(first), {"id", "name", "kind", "created_at"})
        self.assertEqual(first["kind"], "unknown")
        reloaded = auth.DeviceRegistry(self.registry.directory)
        self.assertEqual({x["id"] for x in reloaded.list_favorites(self.a)}, {first["id"], second["id"]})
        self.assertEqual(reloaded.list_favorites(self.b), [])
        with self.assertRaises(HTTPException) as failure:
            reloaded.delete_favorite(self.b, first["id"])
        self.assertEqual(failure.exception.status_code, 404)
        reloaded.delete_favorite(self.a, first["id"])
        self.assertEqual(reloaded.list_favorites(self.a), [second])

    def test_revoke_and_expiry_prune_favorites(self):
        first = self.registry.add_favorite(self.a, "Synthetic room")
        second = self.registry.add_favorite(self.b, "Synthetic room")
        self.clock.return_value = self.a.expiry
        with self.assertRaises(HTTPException):
            self.registry.list_favorites(self.a)
        self.assertEqual(self.registry.list_favorites(self.b), [second])
        with self.registry._database() as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM favorites WHERE id=?", (first["id"],)).fetchone())
        self.registry.revoke(self.b.subject)
        with self.registry._database() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM favorites").fetchone()[0], 0)
        with self.assertRaises(HTTPException):
            self.registry.add_favorite(self.b, "Synthetic room")

    def test_strict_input_and_limit(self):
        for name, kind in [("", "unknown"), ("Bad\nname", "unknown"), (" Room", "unknown"),
                           ("x"*121, "unknown"), ("Room", "invalid"), ("Room", [])]:
            with self.subTest(name=name, kind=kind), self.assertRaises(HTTPException) as failure:
                self.registry.add_favorite(self.a, name, kind)
            self.assertEqual(failure.exception.status_code, 400)
        for _ in range(auth.MAX_FAVORITES):
            self.registry.add_favorite(self.a, "Synthetic room")
        with self.assertRaises(HTTPException) as failure:
            self.registry.add_favorite(self.a, "Too many")
        self.assertEqual(failure.exception.status_code, 409)
        self.registry.add_favorite(self.b, "Other PC room")
        self.assertEqual(len(self.registry.list_favorites(self.b)), 1)


    def test_favorite_kind_once_verified_cas_and_isolation(self):
        favorite = self.registry.add_favorite(self.a, "Synthetic room")
        for principal, kind, expected in [(self.b, "group", 404),
                                          (self.a, "unknown", 400),
                                          (self.a, "", 400),
                                          (self.a, [], 400)]:
            with self.assertRaises(HTTPException) as failure:
                self.registry.update_favorite_kind(principal, favorite["id"], kind)
            self.assertEqual(failure.exception.status_code, expected)
        updated = self.registry.update_favorite_kind(self.a, favorite["id"], "group")
        self.assertEqual(updated, {**favorite, "kind": "group"})
        self.assertEqual(self.registry.update_favorite_kind(self.a, favorite["id"], "group"), updated)
        with self.assertRaises(HTTPException) as failure:
            self.registry.update_favorite_kind(self.a, favorite["id"], "one_to_one")
        self.assertEqual(failure.exception.detail, {"code": "app_favorite_kind_conflict"})
        self.assertEqual(self.registry.list_favorites(self.a), [updated])
        self.registry.revoke(self.a.subject)
        with self.assertRaises(HTTPException) as failure:
            self.registry.update_favorite_kind(self.a, favorite["id"], "group")
        self.assertEqual(failure.exception.status_code, 401)
