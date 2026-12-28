"""Real loopback ASGI + synthetic VNC; no operating screen or credentials."""
import asyncio
from contextlib import asynccontextmanager
from importlib import reload
import os
from pathlib import Path
import socket
import struct
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import time
import unittest
from unittest.mock import patch

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
import uvicorn
import websockets

from app import gateway, viewer_agent
from app.viewer import screen_transport as screen
from app.viewer.rfb_server import ensure_internal_password, password_from_file, challenge_response

RFB_GREETING = b"RFB 003.008\n"
# Independent fixture from x11vnc -storepasswd + libvncserver rfbEncryptBytes.
FIXTURE_PASSFILE = bytes.fromhex("98e10c54bea35de0")
FIXTURE_CHALLENGE = bytes(range(16))
FIXTURE_RESPONSE = bytes.fromhex("710390ce48140c529815d31611e70645")
SERVICE = "synthetic-service-" + "x" * 32
COOKIE = f"{screen.DEVICE_COOKIE}={'d'*43}; {screen.SCREEN_COOKIE}={'s'*43}"
KEY_EVENTS = b"".join(struct.pack("!BBHI", 4, down, 0, 0x01000000 | ord("달")) for down in (1, 0))


@asynccontextmanager
async def serve(app):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="critical", access_log=False))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    if task.done():
                        await task
                        raise AssertionError("test server stopped before binding")
                    await asyncio.sleep(.01)
            yield port
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, 5)


class ViewerTransportTests(unittest.IsolatedAsyncioTestCase):
    def test_x11vnc_password_file_fixture_and_new_file_are_internal(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "pass"
            path.write_bytes(FIXTURE_PASSFILE)
            path.chmod(0o600)
            self.assertEqual(password_from_file(path), b"testonly")
            self.assertEqual(challenge_response(password_from_file(path), FIXTURE_CHALLENGE), FIXTURE_RESPONSE)
            ensure_internal_password(path)
            self.assertEqual(path.read_bytes(), FIXTURE_PASSFILE)
            path.unlink()
            ensure_internal_password(path)
            self.assertEqual(len(path.read_bytes()), 8)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            first = path.read_bytes()
            ensure_internal_password(path)
            self.assertEqual(path.read_bytes(), first)
            path.chmod(0o644)
            with self.assertRaises(screen.ScreenDenied):
                password_from_file(path)

    async def test_registered_transport_rejects_wrong_scope_and_revokes_idle(self):
        state = {"valid": True, "expires_at": int(time.time()) + 45}
        verification = []
        desktop = FastAPI()

        @desktop.get(screen.CHECK_PATH)
        def verify(request: Request):
            verification.append(True)
            if (request.headers.get("origin") != screen.API_ORIGIN or
                    request.headers.get("cookie") != COOKIE or
                    request.headers.get(screen.SERVICE_HEADER) != SERVICE or not state["valid"]):
                return JSONResponse({"valid": False}, status_code=401)
            return {"valid": True, "expires_at": state["expires_at"]}

        connected = asyncio.Queue()
        closed = asyncio.Queue()
        payloads = asyncio.Queue()

        async def fake_rfb(reader, writer):
            await connected.put(True)
            try:
                writer.write(RFB_GREETING)
                await writer.drain()
                self.assertEqual(await reader.readexactly(12), RFB_GREETING)
                writer.write(b"\x01\x02")  # Type 2 VNC auth on private TCP.
                await writer.drain()
                self.assertEqual(await reader.readexactly(1), b"\x02")
                writer.write(FIXTURE_CHALLENGE)
                await writer.drain()
                self.assertEqual(await reader.readexactly(16), FIXTURE_RESPONSE)
                writer.write(b"\0" * 4)
                await writer.drain()
                self.assertEqual(await reader.readexactly(1), b"\x01")  # ClientInit
                name = b"Synthetic"
                pixel_format = struct.pack("!BBBBHHHBBB3x", 32, 24, 0, 1, 255, 255, 255, 16, 8, 0)
                writer.write(struct.pack("!HH", 4, 4) + pixel_format + struct.pack("!I", len(name)) + name)
                await writer.drain()
                keys = await reader.readexactly(len(KEY_EVENTS))
                await payloads.put(keys)
                await reader.read()
            except asyncio.IncompleteReadError:
                pass
            finally:
                writer.close()
                await writer.wait_closed()
                await closed.put(True)

        async def reject(url, origin=screen.API_ORIGIN, cookie=COOKIE, service=None):
            headers = {"Cookie": cookie}
            if service is not None:
                headers[screen.SERVICE_HEADER] = service
            with self.assertRaises(websockets.exceptions.WebSocketException):
                async with websockets.connect(url, origin=origin, additional_headers=headers,
                                              subprotocols=["binary"], open_timeout=3):
                    self.fail("unauthorized websocket accepted")

        async def authenticate_browser(ws):
            self.assertEqual(await asyncio.wait_for(ws.recv(), 2), RFB_GREETING)
            await ws.send(RFB_GREETING[:5])
            await ws.send(RFB_GREETING[5:])
            # Upstream challenge and type 2 never cross this boundary.
            self.assertEqual(await asyncio.wait_for(ws.recv(), 2), b"\x01\x01")
            await ws.send(b"\x01")
            self.assertEqual(await asyncio.wait_for(ws.recv(), 2), b"\0" * 4)
            await ws.send(b"\x01" + KEY_EVENTS)
            self.assertIn(b"Synthetic", await asyncio.wait_for(ws.recv(), 2))
            self.assertEqual(await asyncio.wait_for(payloads.get(), 2), KEY_EVENTS)

        with TemporaryDirectory() as tmp, patch.dict(os.environ, {"KAKAO_CONTROL_TOKEN": SERVICE}):
            path = Path(tmp) / "pass"
            path.write_bytes(FIXTURE_PASSFILE)
            path.chmod(0o600)
            async with await asyncio.start_server(fake_rfb, "127.0.0.1", 0) as rfb:
                rfb_port = rfb.sockets[0].getsockname()[1]

                async def open_fixture(host, port):
                    self.assertEqual((host, port), ("127.0.0.1", 5900))
                    return await asyncio.open_connection("127.0.0.1", rfb_port)

                hooks = SimpleNamespace(**{**vars(asyncio), "open_connection": open_fixture})
                async with serve(desktop) as desktop_port:
                    desktop_url = f"http://127.0.0.1:{desktop_port}"
                    with (patch.object(viewer_agent, "asyncio", hooks),
                          patch.object(viewer_agent, "PASSFILE", path),
                          patch.object(viewer_agent, "DESKTOP_URL", desktop_url),
                          patch.object(viewer_agent, "display_state", return_value="enabled"),
                          patch.object(screen, "CHECK_INTERVAL", .1)):
                        async with serve(viewer_agent.app) as viewer_port:
                            try:
                                with patch.dict(os.environ, {
                                    "PUBLIC_API_URL": "https://api.bluewaikiki.top/kakao_talk",
                                    "KAKAO_VIEWER_URL": f"http://127.0.0.1:{viewer_port}",
                                    "KAKAO_DESKTOP_URL": desktop_url,
                                }):
                                    app = reload(gateway).app
                                async with serve(app) as gateway_port:
                                    base = f"ws://127.0.0.1:{gateway_port}/kakao_talk"
                                    url = base + "/viewer/registered-websockify"
                                    # No upstream TCP for a missing/wrong origin,
                                    # malformed/missing/revoked cookies, old route,
                                    # query credential, or private hop lacking token.
                                    await reject(url, origin=None)
                                    await reject(url, origin="https://wrong.invalid")
                                    await reject(url, cookie="")
                                    await reject(url, cookie=COOKIE+"; "+COOKIE)
                                    await reject(base+"/viewer/websockify")
                                    await reject(url+"?password=fixture")
                                    await reject(f"ws://127.0.0.1:{viewer_port}/internal/registered-websockify")
                                    await reject(f"ws://127.0.0.1:{viewer_port}/websockify", service=SERVICE)
                                    state["valid"] = False
                                    await reject(url)
                                    state["valid"] = True
                                    state["expires_at"] = int(time.time())-1
                                    await reject(url)
                                    self.assertTrue(connected.empty())
                                    state["expires_at"] = int(time.time()) + 45
                                    for cause in ("revoked", "expired"):
                                        # Stock noVNC 1.3 omits the subprotocol, newer clients can offer binary.
                                        protocols = ["binary"] if cause=="revoked" else None
                                        async with websockets.connect(url, origin=screen.API_ORIGIN,
                                                                      additional_headers={"Cookie": COOKIE},
                                                                      subprotocols=protocols) as ws:
                                            self.assertEqual(ws.subprotocol, "binary" if protocols else None)
                                            await asyncio.wait_for(connected.get(), 2)
                                            await authenticate_browser(ws)
                                            checks_before = len(verification)
                                            if cause == "revoked":
                                                state["valid"] = False
                                            else:
                                                state["expires_at"] = int(time.time())-1
                                            # No browser frames during the revoke/expiry interval.
                                            await asyncio.wait_for(ws.wait_closed(), 3)
                                            await asyncio.wait_for(closed.get(), 3)
                                            self.assertGreater(len(verification), checks_before)
                                        state.update(valid=True, expires_at=int(time.time())+45)
                            finally:
                                reload(gateway)

    async def test_missing_service_token_fails_closed_before_tcp(self):
        from starlette.datastructures import Headers
        ws = SimpleNamespace(headers=Headers({"Origin":screen.API_ORIGIN,"Cookie":COOKIE,
                                    "Sec-WebSocket-Protocol":"binary"}), scope={"query_string":b""})
        for token in ("", "short"):
            with patch.dict(os.environ, {"KAKAO_CONTROL_TOKEN": token}):
                with self.assertRaises(screen.ScreenDenied):
                    screen.screen_headers(ws, internal=False)
