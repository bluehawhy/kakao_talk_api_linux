"""Exercise the public gateway and private viewer over a real loopback transport."""

import asyncio
from contextlib import asynccontextmanager
from importlib import reload
import os
import socket
import struct
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import uvicorn
import websockets
from app import gateway, viewer_agent

RFB_GREETING = b"RFB 003.008\n"
# Test-only RFB KeyEvent: down/up of the Hangul syllable 달 as a Unicode keysym.
# No Enter, coordinates, or payload from a real chat are used.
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
                    await asyncio.sleep(0.01)
            yield port
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, 5)


class ViewerTransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_public_prefix_relays_keyboard_and_fresh_frame_after_reconnect(self):
        # 목적: 실제 공개 경로에서 키 이벤트와 화면 갱신 데이터가 양방향 전달돼야 합니다.
        # 방법: 실제 ASGI 게이트웨이·뷰어를 모의 RFB TCP 서버에 연결하고 새 세션까지 검증합니다.
        received = asyncio.Queue()

        async def fake_rfb(reader, writer):
            try:
                writer.write(RFB_GREETING)
                await writer.drain()
                payload = await asyncio.wait_for(reader.readexactly(len(KEY_EVENTS)), 3)
                await received.put(payload)
                # A tiny 1x1 raw framebuffer-update message, different on each connection.
                pixel = bytes([payload[-1], 32, 64, 0])
                writer.write(struct.pack("!BBHHHHHi", 0, 0, 1, 0, 0, 1, 1, 0) + pixel)
                await writer.drain()
                await reader.read()
            finally:
                writer.close()
                await writer.wait_closed()

        async with await asyncio.start_server(fake_rfb, "127.0.0.1", 0) as rfb:
            rfb_port = rfb.sockets[0].getsockname()[1]

            async def open_fixture(host, port):
                self.assertEqual((host, port), ("127.0.0.1", 5900))
                return await asyncio.open_connection("127.0.0.1", rfb_port)

            hooks = SimpleNamespace(**{**vars(asyncio), "open_connection": open_fixture})
            with patch.object(viewer_agent, "asyncio", hooks):
                async with serve(viewer_agent.app) as viewer_port:
                    try:
                        with patch.dict(os.environ, {
                            "PUBLIC_API_URL": "https://viewer.example/kakao_talk",
                            "KAKAO_VIEWER_URL": f"http://127.0.0.1:{viewer_port}",
                        }):
                            app = reload(gateway).app
                        async with serve(app) as gateway_port:
                            url = f"ws://127.0.0.1:{gateway_port}/kakao_talk/viewer/websockify"
                            for keys in (KEY_EVENTS, KEY_EVENTS[:-1] + bytes([KEY_EVENTS[-1] ^ 1])):
                                async with websockets.connect(url, subprotocols=["binary"]) as ws:
                                    self.assertEqual(ws.subprotocol, "binary")
                                    self.assertEqual(await asyncio.wait_for(ws.recv(), 2), RFB_GREETING)
                                    await ws.send(keys)
                                    self.assertEqual(await asyncio.wait_for(received.get(), 2), keys)
                                    frame = await asyncio.wait_for(ws.recv(), 2)
                                    self.assertEqual(frame[-4:], bytes([keys[-1], 32, 64, 0]))
                    finally:
                        reload(gateway)
