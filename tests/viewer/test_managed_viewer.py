"""Private-screen regressions on local/fully intercepted fixtures only."""
import asyncio
from contextlib import contextmanager
from pathlib import Path
import os
import shutil
import struct
import time
import socket
import subprocess
import threading
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi import FastAPI, WebSocket, Response
from fastapi.responses import HTMLResponse, FileResponse
from fastapi.testclient import TestClient
import uvicorn

from app import viewer_agent as viewer
from app.viewer import screen_transport as screen


class ManagedAssetsTests(unittest.TestCase):
    def test_stock_ui_loads_bridge_without_any_legacy_credentials(self):
        with TemporaryDirectory() as temp, patch.object(viewer, "NOVNC", Path(temp)):
            source = "<html><head></head><body>stock-ui</body></html>"
            (Path(temp) / "vnc.html").write_text(source)
            (Path(temp) / "vnc_auto.html").symlink_to("vnc.html")
            browser = TestClient(viewer.app)
            self.assertEqual(browser.get("/viewer/vnc.html").status_code, 404)
            self.assertEqual(browser.get("/viewer/vnc_auto.html").status_code, 404)
            managed = browser.get("/viewer/managed-vnc.html")
            self.assertIn('src="managed-client.js"', managed.text)
            self.assertIn("stock-ui", managed.text)
            self.assertEqual(managed.headers["cache-control"], "no-store")
            self.assertIn("frame-ancestors", managed.headers["content-security-policy"])
            script = browser.get("/viewer/managed-client.js")
            self.assertIn('import UI from "./app/ui.js"', script.text)
            self.assertIn("UI.connect(null, null)", script.text)
            self.assertNotIn("sendCredentials", script.text)
            wrapper = browser.get("/viewer/managed.html")
            self.assertIn("/viewer/registered-websockify", wrapper.text)
            self.assertNotIn("/v1/desktop/session/credentials", wrapper.text)
            self.assertNotIn("vnc_password", wrapper.text)
            for path in ("/v1/desktop/session", "/v1/desktop/session/validate",
                         "/v1/desktop/session/credentials", "/v1/desktop/session/logout"):
                for method in ("GET", "POST"):
                    result = browser.request(method, path)
                    self.assertEqual(result.status_code, 410)
                    self.assertNotIn("password", result.text)


@contextmanager
def listen_tls(app, cert, key):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1",0));sock.listen(128)
        port=sock.getsockname()[1]
        server=uvicorn.Server(uvicorn.Config(app,lifespan="off",log_level="critical",access_log=False,
                                             ssl_certfile=str(cert),ssl_keyfile=str(key)))
        thread=threading.Thread(target=server.run,kwargs={"sockets":[sock]},daemon=True)
        thread.start()
        try:
            end=time.monotonic()+5
            while not server.started:
                if not thread.is_alive() or time.monotonic()>end:raise RuntimeError("fixture startup failed")
                time.sleep(.01)
            yield f"https://127.0.0.1:{port}"
        finally:
            server.should_exit=True;thread.join(5)


class ManagedBrowserTests(unittest.TestCase):
    def test_real_novnc_cookie_only_frames_idle_and_explicit_reconnect(self):
        novnc=os.environ.get("KAKAO_TEST_NOVNC_DIR")
        chromium=os.environ.get("KAKAO_TEST_CHROMIUM") or shutil.which("chromium") or shutil.which("google-chrome")
        if not novnc or not chromium or not shutil.which("openssl"):
            self.skipTest("requires stock noVNC, Chromium and OpenSSL for loopback TLS fixture")
        try:
            from playwright.sync_api import expect,sync_playwright
        except ImportError:
            self.skipTest("optional Chromium fixture needs Playwright")
        # The exact production origins are already exercised by ASGI and JS
        # unit regressions. In this real browser fixture alter only those two
        # literal origins in managed assets to two isolated loopback TLS ports.
        # Stock noVNC is unmodified and the WebSocket is real, with mock RFB.
        fixture=FastAPI();parent=FastAPI()
        origins={}
        connections=[];key_events=[];auth_messages=[];frames=[];failures=[]

        @parent.get("/")
        def page_html():
            frame_url=origins["api"]+"/kakao_talk/viewer/managed.html"
            return HTMLResponse(f"""<!doctype html><html><body><div id="status"></div>
              <iframe id="screen" width="640" height="480" src="{frame_url}"></iframe><script>
              let frame=document.querySelector('#screen');
              addEventListener('message',e=>{{if(e.origin==='{origins["api"]}'&&
              e.source===frame.contentWindow&&e.data?.type==='kakao-viewer-state')
              document.querySelector('#status').textContent=e.data.phase;}});
              </script></body></html>""")

        @fixture.get("/kakao_talk/viewer/{asset_path:path}")
        def asset(asset_path: str):
            response=viewer.viewer_asset(asset_path)
            if asset_path in {"managed.html","managed-client.js","managed-vnc.html"}:
                raw=Path(response.path).read_bytes() if isinstance(response,FileResponse) else response.body
                raw=raw.replace(screen.API_ORIGIN.encode(),origins["api"].encode()).replace(
                    screen.APP_ORIGIN.encode(),origins["app"].encode())
                headers={k:v.replace(screen.API_ORIGIN,origins["api"]).replace(screen.APP_ORIGIN,origins["app"])
                         for k,v in response.headers.items() if k.lower() not in {"content-length","content-type"}}
                return Response(raw,media_type=response.media_type,headers=headers)
            return response

        @fixture.websocket("/kakao_talk/viewer/registered-websockify")
        async def rfb(ws: WebSocket):
            connections.append((ws.url.path,ws.headers.get("origin"),ws.headers.get("sec-websocket-protocol")))
            try:
                await ws.accept(subprotocol="binary" if ws.headers.get("sec-websocket-protocol")=="binary" else None)
                await ws.send_bytes(b"RFB 003.008\n")
                self.assertEqual(await ws.receive_bytes(),b"RFB 003.008\n")
                await ws.send_bytes(b"\x01\x01")
                self.assertEqual(await ws.receive_bytes(),b"\x01")
                auth_messages.append(b"\x01")
                await ws.send_bytes(b"\0"*4)
                self.assertEqual(await ws.receive_bytes(),b"\x01")
                name=b"Synthetic"
                pixel_format=struct.pack("!BBBBHHHBBB3x",32,24,0,1,255,255,255,16,8,0)
                await ws.send_bytes(struct.pack("!HH",4,4)+pixel_format+struct.pack("!I",len(name))+name)
                await ws.receive_bytes()
                await asyncio.sleep(.2)
                value=90+len(connections)
                await ws.send_bytes(struct.pack("!BBHHHHHi",0,0,1,0,0,4,4,0)+bytes([value,0,0,0])*16)
                frames.append(value)
                while True:
                    message=await ws.receive()
                    if message["type"]=="websocket.disconnect":return
                    binary=message.get("bytes") or b""
                    if len(binary)==8 and binary[0]==4 and binary[1] in (0,1):
                        key_events.append((binary[1],int.from_bytes(binary[4:],"big")))
            except Exception as exc:
                failures.append(type(exc).__name__+":"+str(exc))

        with TemporaryDirectory() as tmp,patch.object(viewer,"NOVNC",Path(novnc)):
            cert,key=Path(tmp)/"cert.pem",Path(tmp)/"key.pem"
            subprocess.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","1",
                "-keyout",str(key),"-out",str(cert),"-subj","/CN=localhost",
                "-addext","subjectAltName=IP:127.0.0.1"],check=True,
                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            with listen_tls(fixture,cert,key) as api_origin,listen_tls(parent,cert,key) as app_origin,sync_playwright() as p:
                origins.update(api=api_origin,app=app_origin)
                browser=p.chromium.launch(executable_path=chromium,headless=True,
                    args=["--no-sandbox","--disable-gpu","--disable-background-networking","--no-proxy-server",
                          "--ignore-certificate-errors","--host-resolver-rules=MAP * ~NOTFOUND,EXCLUDE 127.0.0.1"])
                try:
                    page=browser.new_page(ignore_https_errors=True)
                    errors=[];requests=[];console=[]
                    page.on("pageerror",lambda e:errors.append(str(e)))
                    page.on("request",lambda r:requests.append(r.url))
                    page.on("console",lambda m:console.append(m.text))
                    page.goto(app_origin+"/",wait_until="domcontentloaded")
                    try:
                        expect(page.locator("#status")).to_have_text("ready",timeout=12000)
                    except AssertionError as exc:
                        self.fail(f"{exc}\nerrors={errors} console={console[-25:]} connections={connections} failures={failures}")
                    self.assertEqual(len(connections),1)
                    inner=page.frame_locator("iframe").frame_locator("iframe")
                    self.assertFalse(inner.locator("#noVNC_credentials_dlg").is_visible())
                    inner.locator("#noVNC_container canvas").click()
                    page.keyboard.press("a")
                    page.wait_for_timeout(100)
                    self.assertIn((1,ord("a")),key_events)
                    managed=next(f for f in page.frames if "/viewer/managed.html" in f.url)
                    managed.evaluate("Date.now=(()=>{const now=Date.now.bind(Date);return ()=>now()+31000;})()")
                    expect(page.locator("#status")).to_have_text("quiet",timeout=3000)
                    self.assertEqual(len(connections),1)
                    page.locator("#screen").evaluate("(f) => {f.src=f.src;}")
                    expect(page.locator("#status")).to_have_text("ready",timeout=12000)
                    self.assertEqual(len(connections),2)
                    self.assertEqual(auth_messages,[b"\x01",b"\x01"])
                    self.assertEqual(errors,[])
                    self.assertEqual(failures,[])
                    self.assertTrue(all(path=="/kakao_talk/viewer/registered-websockify" and origin==api_origin
                                        and protocols in (None,"binary") for path,origin,protocols in connections))
                    self.assertTrue(all(url.startswith((api_origin,app_origin)) for url in requests))
                    self.assertTrue(all("password" not in url and "token=" not in url for url in requests))
                finally:
                    browser.close()
