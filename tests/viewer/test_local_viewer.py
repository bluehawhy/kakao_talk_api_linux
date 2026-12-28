"""Synthetic local Viewer tests: never touch production or real RFB sockets."""
import asyncio
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, Mock, patch

import httpx
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.local_mode import viewer
from app.viewer.screen_transport import ScreenDenied

SECRET="A"*43
DEVICE="Bearer "+"B"*43
ENV={"KAKAO_LOCAL_INSTANCE":"isolated-v1","KAKAO_LOCAL_BRIDGE_TOKEN":SECRET}
HEADERS={"Origin":viewer.LOCAL_ORIGIN,viewer.BRIDGE_HEADER:SECRET,viewer.DEVICE_HEADER:DEVICE}


class LocalViewerHttpTests(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ,ENV,clear=False))
        temp=self.enterContext(TemporaryDirectory())
        self.root=Path(temp)/"novnc"
        self.root.mkdir()
        (self.root/"core").mkdir()
        (self.root/"core"/"rfb.js").write_text("export default true;")
        (self.root/"index.html").write_text("private HTML")
        (Path(temp)/"secret.js").write_text("private")
        (self.root/"escape.js").symlink_to(Path(temp)/"secret.js")
        self.enterContext(patch.object(viewer.viewer_agent,"NOVNC",self.root))
        self.client=TestClient(viewer.app)
        self.addCleanup(self.client.close)

    def test_asset_auth_traversal_and_html_denial(self):
        path="/local-internal/assets/core/rfb.js"
        accepted=self.client.get(path,headers=HEADERS)
        self.assertEqual(accepted.status_code,200)
        self.assertEqual(accepted.text,"export default true;")
        self.assertIn("no-store",accepted.headers["cache-control"])
        for headers in ({},{**HEADERS,"Origin":"https://app.bluewaikiki.top"},
                        {**HEADERS,viewer.BRIDGE_HEADER:"C"*43},
                        {**HEADERS,"X-Forwarded-For":"127.0.0.1"},
                        {**HEADERS,"Forwarded":"for=127.0.0.1"},
                        list(HEADERS.items())+[(viewer.BRIDGE_HEADER,SECRET)]):
            self.assertEqual(self.client.get(path,headers=headers).status_code,403)
        for asset in ("index.html","escape.js","%2e%2e/secret.js","core/rfb.js?raw=1","core%5crfb.js"):
            self.assertEqual(self.client.get("/local-internal/assets/"+asset,headers=HEADERS).status_code,404)

    def test_local_opt_in_off_no_assets_or_rfb(self):
        with patch.dict(os.environ,{"KAKAO_LOCAL_INSTANCE":"production"}), \
                patch.object(viewer.asyncio,"open_connection",new_callable=AsyncMock) as tcp:
            self.assertEqual(self.client.get("/healthz").status_code,503)
            self.assertEqual(self.client.get("/local-internal/assets/core/rfb.js",headers=HEADERS).status_code,403)
            with self.assertRaises(WebSocketDisconnect) as denied:
                with self.client.websocket_connect("/local-internal/screen",headers=HEADERS,subprotocols=["binary"]):
                    self.fail("unauthorized WS")
            self.assertEqual(denied.exception.code,1008)
            tcp.assert_not_called()

    def test_startup_denies_unconfigured_and_health_no_secret(self):
        with patch.dict(os.environ,{"KAKAO_LOCAL_BRIDGE_TOKEN":"wrong"}), \
                patch.object(viewer.viewer_agent,"supervise_viewer",new_callable=AsyncMock) as supervise:
            with self.assertRaisesRegex(RuntimeError,"local_viewer_not_configured"):
                with TestClient(viewer.app):
                    pass
            supervise.assert_not_called()
        with patch.object(viewer.viewer_agent,"display_state",return_value="enabled"):
            result=self.client.get("/healthz")
        self.assertEqual(result.json(),{"status":"ok","viewer":"enabled"})
        self.assertNotIn(SECRET,result.text)


class LocalViewerDeviceTests(IsolatedAsyncioTestCase):
    async def test_fixed_private_check_and_expired_or_bad_receipts(self):
        observed=[]
        replies=[httpx.Response(200,json={"registered":True,"expires_at":int(time.time())+600}),
                 httpx.Response(200,json={"registered":True,"expires_at":int(time.time())-1}),
                 httpx.Response(200,json={"registered":1,"expires_at":int(time.time())+600}),
                 httpx.Response(302,headers={"Location":"https://example.invalid"}),
                 httpx.Response(200,content=b"x"*513)]
        def serve(request):
            observed.append(request)
            return replies.pop(0)
        async with httpx.AsyncClient(transport=httpx.MockTransport(serve),follow_redirects=False,trust_env=False) as client:
            self.assertGreater(await viewer.check_device(client,DEVICE),time.time())
            for _ in range(4):
                with self.assertRaises(ScreenDenied):
                    await viewer.check_device(client,DEVICE)
        self.assertEqual({str(request.url) for request in observed},{viewer.CHECK_URL})
        self.assertTrue(all(request.headers[viewer.DEVICE_HEADER]==DEVICE for request in observed))
        self.assertTrue(all("origin" not in request.headers for request in observed))

    async def test_expiry_during_idle_watch(self):
        with patch.dict(os.environ,ENV),patch.object(viewer.viewer_agent,"display_state",return_value="enabled"):
            with self.assertRaises(ScreenDenied):
                await viewer.watch_device(Mock(),DEVICE,time.time()+.02)


class LocalViewerWsTests(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ,ENV,clear=False))
        self.client=TestClient(viewer.app)
        self.addCleanup(self.client.close)

    def test_bad_credentials_or_grant_denied_before_tcp(self):
        with patch.object(viewer.asyncio,"open_connection",new_callable=AsyncMock) as tcp, \
                patch.object(viewer,"check_device",new_callable=AsyncMock,side_effect=ScreenDenied) as check:
            for headers in ({},{**HEADERS,viewer.DEVICE_HEADER:"Bearer invalid"},
                            {**HEADERS,"X-Forwarded-Proto":"https"},HEADERS):
                with self.assertRaises(WebSocketDisconnect) as denied:
                    with self.client.websocket_connect("/local-internal/screen",headers=headers,subprotocols=["binary"]):
                        self.fail("unauthorized WS")
                self.assertEqual(denied.exception.code,1008)
            check.assert_awaited_once()
            tcp.assert_not_called()

    def test_active_grant_mock_rfb_then_revoked_closes_stream(self):
        async def never(_size):
            await asyncio.Event().wait()
        reader=Mock(read=never)
        writer=Mock()
        writer.wait_closed=AsyncMock()
        expiry=int(time.time())+600
        with patch.object(viewer.viewer_agent,"display_state",return_value="enabled"), \
                patch.object(viewer.asyncio,"open_connection",new_callable=AsyncMock,return_value=(reader,writer)) as tcp, \
                patch.object(viewer,"check_device",new_callable=AsyncMock,side_effect=[expiry,expiry,ScreenDenied()]) as check, \
                patch.object(viewer,"authenticate_upstream",new_callable=AsyncMock) as upstream, \
                patch.object(viewer,"authenticate_browser",new_callable=AsyncMock) as browser:
            with self.client.websocket_connect("/local-internal/screen",headers=HEADERS,subprotocols=["binary"]) as ws:
                self.assertEqual(ws.accepted_subprotocol,"binary")
                result=ws.receive()
                self.assertEqual(result["type"],"websocket.close")
                self.assertEqual(result["code"],1008)
            tcp.assert_awaited_once_with("127.0.0.1",5900)
            upstream.assert_awaited_once_with(reader,writer,viewer.viewer_agent.PASSFILE)
            browser.assert_awaited_once()
            self.assertEqual(check.await_count,3)
            writer.close.assert_called_once()
