"""Private-screen regressions on local fixtures only (no real viewer session)."""
import asyncio
from contextlib import contextmanager
from pathlib import Path
import os
import shutil
import socket
import struct
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import patch

from fastapi import FastAPI, Header, Response, WebSocket
from fastapi.responses import HTMLResponse
from fastapi.testclient import TestClient
import uvicorn

from app import viewer_agent as viewer


class ManagedAssetsTests(unittest.TestCase):
    def test_stock_ui_loads_same_origin_bridge_without_exposing_credentials(self):
        with TemporaryDirectory() as temp, patch.object(viewer, "NOVNC", Path(temp)):
            source = "<html><head></head><body>stock-ui</body></html>"
            (Path(temp) / "vnc.html").write_text(source)
            browser = TestClient(viewer.app)
            self.assertEqual(browser.get("/viewer/vnc.html").text, source)
            managed = browser.get("/viewer/managed-vnc.html")
            self.assertIn('src="managed-client.js"', managed.text)
            self.assertIn("stock-ui", managed.text)
            self.assertEqual(managed.headers["cache-control"], "no-store")
            script = browser.get("/viewer/managed-client.js")
            self.assertIn('import UI from "./app/ui.js"', script.text)
            self.assertNotIn("sendCredentials", script.text)
            self.assertNotIn("noVNC_credentials_button", browser.get("/viewer/managed.html").text)
            self.assertEqual(browser.get("/v1/desktop/session/credentials").status_code, 401)


@contextmanager
def listen(app):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(128)
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="off", access_log=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            end = time.monotonic() + 5
            while not server.started:
                if not thread.is_alive() or time.monotonic() > end:
                    raise RuntimeError("local viewer fixture did not start")
                time.sleep(.01)
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            thread.join(5)


class ManagedBrowserTests(unittest.TestCase):
    def test_real_novnc_auth_frames_idle_and_explicit_reconnect(self):
        novnc = os.environ.get("KAKAO_TEST_NOVNC_DIR")
        chromium = os.environ.get("KAKAO_TEST_CHROMIUM") or shutil.which("chromium") or shutil.which("google-chrome")
        if not novnc or not chromium:
            self.skipTest("requires KAKAO_TEST_NOVNC_DIR for v1.3.0 and Chromium")
        try:
            from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
            from cryptography.hazmat.primitives.ciphers import Cipher, modes
            from playwright.sync_api import expect, sync_playwright
        except ImportError:
            self.skipTest("optional Chromium fixture needs Playwright and cryptography")

        fixture_token = "synthetic-viewer-session"
        password = "fixture!"
        challenge = bytes(range(16))
        reverse = lambda byte: int(f"{byte:08b}"[::-1], 2)
        enc = Cipher(TripleDES(bytes(map(reverse, password.encode())) * 3), modes.ECB()).encryptor()
        expected = enc.update(challenge) + enc.finalize()
        connections = []
        auth = []
        frames = []
        key_events = []
        fixture = FastAPI()
        html = (Path(__file__).parents[2] / "index.html").read_text()

        @fixture.get("/")
        def index():
            return HTMLResponse(html)

        @fixture.get("/kakao_talk/v1/desktop/viewer-status")
        def status():
            return {"enabled": True, "state": "enabled", "installation": {}}

        @fixture.get("/kakao_talk/v1/desktop/session/validate")
        def validate(authorization: str | None = Header(default=None)):
            return viewer.validate_viewer_session(authorization)

        @fixture.get("/kakao_talk/v1/desktop/session/credentials")
        def credentials(response: Response, authorization: str | None = Header(default=None)):
            auth.append(authorization == "Bearer " + fixture_token)
            return viewer.viewer_session_credentials(response, authorization)

        @fixture.get("/kakao_talk/viewer/{asset_path:path}")
        def asset(asset_path: str):
            return viewer.viewer_asset(asset_path)

        @fixture.websocket("/kakao_talk/viewer/websockify")
        async def rfb(w: WebSocket):
            connections.append(w.url.path)
            attempt = len(connections)
            await w.accept(subprotocol="binary" if "binary" in w.headers.get("sec-websocket-protocol", "") else None)
            await w.send_bytes(b"RFB 003.008\n")
            if await w.receive_bytes() != b"RFB 003.008\n":
                return
            await w.send_bytes(b"\x01\x02")  # VNC password authentication, never None.
            if await w.receive_bytes() != b"\x02":
                return
            await w.send_bytes(challenge)
            response = await w.receive_bytes()
            if response != expected:
                await w.send_bytes(b"\x00\x00\x00\x01\x00\x00\x00\x00")
                return
            await w.send_bytes(b"\x00\x00\x00\x00")
            await w.receive_bytes()  # ClientInit
            name = b"Fixture"
            pixel_format = struct.pack("!BBBBHHHBBB3x", 32, 24, 0, 1, 255, 255, 255, 16, 8, 0)
            await w.send_bytes(struct.pack("!HH", 4, 4) + pixel_format + struct.pack("!I", len(name)) + name)
            await w.receive_bytes()  # First client update negotiation.
            # Give the browser time to surface a real connected/no-frame state.
            await asyncio.sleep(.2)
            if attempt != 2:  # Second connection authenticates but has no framebuffer.
                value = (80 + attempt) % 255
                frame = struct.pack("!BBHHHHHi", 0, 0, 1, 0, 0, 4, 4, 0) + bytes([value, 0, 0, 0]) * 16
                await w.send_bytes(frame)
                frames.append(value)
            while True:
                message = await w.receive()
                if message["type"] == "websocket.disconnect":
                    return
                binary = message.get("bytes") or b""
                if len(binary) == 8 and binary[0] == 4 and binary[1] in {0, 1}:
                    key_events.append((binary[1], int.from_bytes(binary[4:], "big")))

        with (
            patch.object(viewer, "NOVNC", Path(novnc)),
            patch.object(viewer, "SESSIONS", {fixture_token: {"password": password, "expires_at": time.time() + 1800}}),
            patch.object(viewer, "display_state", return_value="enabled"),
            listen(fixture) as origin,
            sync_playwright() as p,
        ):
            browser = p.chromium.launch(executable_path=chromium, headless=True, args=["--no-sandbox", "--disable-gpu"])
            try:
                page = browser.new_page()
                errors = []
                requests = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.on("request", lambda request: requests.append(request.url))
                page.add_init_script(
                    "if (window === window.top) {"
                    f"sessionStorage.setItem('kakaoViewerToken', '{fixture_token}');"
                    "sessionStorage.setItem('kakaoViewerExpiresAt', String(Math.floor(Date.now()/1000)+1800));"
                    "}"
                )
                page.goto(f"{origin}/?api={origin}/kakao_talk", wait_until="domcontentloaded")
                expect(page.locator("#status")).to_have_text("화면 연결됨 · 1시간 세션", timeout=9000)
                self.assertEqual(len(connections), 1)
                self.assertEqual(len(frames), 1)
                inner = next(f for f in page.frames if "/viewer/managed-vnc.html" in f.url)
                inner.locator("#noVNC_container canvas").click()
                page.keyboard.press("a")
                page.keyboard.press("Control+v")
                end = time.monotonic() + 2
                while time.monotonic() < end and not (1, ord("v")) in key_events:
                    page.wait_for_timeout(20)
                self.assertIn((1, ord("a")), key_events)
                self.assertIn((1, 0xffe3), key_events)  # Control_L
                self.assertIn((1, ord("v")), key_events)
                managed = next(f for f in page.frames if "/viewer/managed.html" in f.url)
                managed.evaluate("Date.now = (() => {const now = Date.now.bind(Date); return () => now() + 31000;})()")
                expect(page.locator("#status")).to_have_text("화면 연결됨 · 최근 갱신 없음")
                self.assertEqual(len(connections), 1)  # Quiet is not a reconnect.
                page.locator("#screen-refresh-button").click()
                expect(page.locator("#status")).to_have_text("연결됨 · 첫 화면 대기", timeout=9000)
                expect(page.locator("#status")).to_have_text("화면 연결됨 · 1시간 세션", timeout=24000)
                self.assertEqual(len(connections), 3)
                self.assertEqual(auth, [True, True, True])
                self.assertGreater(frames[1], frames[0])
                self.assertEqual(errors, [])
                self.assertTrue(all(password not in url and fixture_token not in url for url in requests))
                self.assertTrue(all(path == "/kakao_talk/viewer/websockify" for path in connections))
            finally:
                browser.close()
