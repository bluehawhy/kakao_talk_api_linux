"""Isolated localhost-only screen companion; never loaded by production Viewer."""
from __future__ import annotations

import asyncio
import hmac
import json
import os
from pathlib import Path
import re
import time

import httpx
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse

from app import viewer_agent
from app.viewer import screen_transport as screen
from app.viewer.rfb_server import BrowserBytes, authenticate_browser, authenticate_upstream

LOCAL_ORIGIN = "http://127.0.0.1:8080"
BRIDGE_HEADER = "X-Kakao-Local-Bridge"
DEVICE_HEADER = "X-Kakao-Device-Authorization"
CHECK_URL = "http://fn-kakao-desktop:8100/v1/desktop-app/device/check"
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}", re.ASCII)
_PART = re.compile(r"[A-Za-z0-9_.-]{1,128}", re.ASCII)
_ASSET_SUFFIXES = frozenset({".js",".mjs",".css",".svg",".png",".jpg",".jpeg",
                             ".gif",".ico",".webp",".json",".woff",".woff2",
                             ".ttf",".wasm",".cur"})
NO_STORE = {"Cache-Control":"private, no-store","X-Content-Type-Options":"nosniff"}
app = FastAPI(title="Local Kakao Viewer",docs_url=None,redoc_url=None,openapi_url=None)
_supervisor = None


def configured():
    secret=os.environ.get("KAKAO_LOCAL_BRIDGE_TOKEN","")
    return os.environ.get("KAKAO_LOCAL_INSTANCE")=="isolated-v1" and _TOKEN.fullmatch(secret) is not None


def bridge_authorized(headers):
    if not configured() or headers.getlist("origin") != [LOCAL_ORIGIN]:
        return False
    if any(key.lower()=="forwarded" or key.lower().startswith("x-forwarded-")
           or key.lower()=="x-real-ip" for key in headers.keys()):
        return False
    supplied=headers.getlist(BRIDGE_HEADER)
    return (len(supplied)==1 and _TOKEN.fullmatch(supplied[0]) is not None
            and hmac.compare_digest(supplied[0],os.environ["KAKAO_LOCAL_BRIDGE_TOKEN"]))


def device_authorization(headers):
    values=headers.getlist(DEVICE_HEADER)
    if len(values)!=1 or re.fullmatch(r"Bearer [A-Za-z0-9_-]{43}",values[0]) is None:
        raise screen.ScreenDenied()
    return values[0]


@app.on_event("startup")
async def startup():
    global _supervisor
    if not configured():
        raise RuntimeError("local_viewer_not_configured")
    _supervisor=asyncio.create_task(viewer_agent.supervise_viewer())


@app.on_event("shutdown")
async def shutdown():
    if _supervisor:
        _supervisor.cancel()
        await asyncio.gather(_supervisor,return_exceptions=True)


@app.get("/healthz")
def health():
    ready=configured() and viewer_agent.display_state()=="enabled"
    return JSONResponse({"status":"ok" if ready else "unavailable","viewer":"enabled" if ready else "unavailable"},
                        status_code=200 if ready else 503,headers=NO_STORE)


@app.get("/local-internal/assets/{asset_path:path}")
def static_asset(asset_path:str,request:Request):
    if not bridge_authorized(request.headers):
        raise HTTPException(403,detail={"code":"local_viewer_denied"})
    parts=asset_path.split("/")
    if (request.url.query or len(asset_path)>1024 or not all(
            p not in {".",".."} and _PART.fullmatch(p) is not None for p in parts)):
        raise HTTPException(404,detail={"code":"local_viewer_asset_missing"})
    root=viewer_agent.NOVNC.resolve()
    try:
        source=root.joinpath(*parts)
        asset=source.resolve(strict=True)
        if (not asset.is_relative_to(root) or not asset.is_file()
                or asset.suffix.lower() not in _ASSET_SUFFIXES
                or source.suffix.lower() not in _ASSET_SUFFIXES):
            raise OSError("not asset")
    except (OSError,RuntimeError,ValueError):
        raise HTTPException(404,detail={"code":"local_viewer_asset_missing"}) from None
    return FileResponse(asset,headers=NO_STORE)


async def check_device(client,authorization):
    """Fixed private Desktop, bounded receipt and no redirects."""
    try:
        async with client.stream("GET",CHECK_URL,headers={DEVICE_HEADER:authorization,
                                  "Accept":"application/json","Cache-Control":"no-store"},
                                  follow_redirects=False) as response:
            if response.status_code!=200:
                raise screen.ScreenDenied()
            raw=bytearray()
            async for chunk in response.aiter_bytes():
                raw.extend(chunk)
                if len(raw)>512:
                    raise screen.ScreenDenied()
        data=json.loads(raw)
        expires=data.get("expires_at") if isinstance(data,dict) else None
        if (not isinstance(data,dict) or data.get("registered") is not True
                or type(expires) is not int or expires<=time.time()):
            raise screen.ScreenDenied()
        return expires
    except (httpx.HTTPError,OSError,ValueError):
        raise screen.ScreenDenied() from None


async def watch_device(client,authorization,expires):
    while True:
        remaining=expires-time.time()
        if not configured() or remaining<=0 or viewer_agent.display_state()!="enabled":
            raise screen.ScreenDenied()
        await asyncio.sleep(min(1.0,remaining))
        if expires<=time.time() or viewer_agent.display_state()!="enabled":
            raise screen.ScreenDenied()
        expires=min(expires,await check_device(client,authorization))


@app.websocket("/local-internal/screen")
async def local_screen(websocket:WebSocket):
    writer=None
    code=1011
    try:
        if (not bridge_authorized(websocket.headers) or websocket.scope.get("query_string",b"")
                or websocket.headers.getlist("sec-websocket-protocol")!=["binary"]):
            raise screen.ScreenDenied()
        authorization=device_authorization(websocket.headers)
        async with httpx.AsyncClient(timeout=httpx.Timeout(2.0,connect=1.0),
                                     follow_redirects=False,trust_env=False) as checker:
            expires=await check_device(checker,authorization)
            if viewer_agent.display_state()!="enabled":
                await screen.close_socket(websocket,1013)
                return
            async with asyncio.timeout(3):
                reader,writer=await asyncio.open_connection("127.0.0.1",5900)
            await authenticate_upstream(reader,writer,viewer_agent.PASSFILE)
            expires=min(expires,await check_device(checker,authorization))
            if not bridge_authorized(websocket.headers) or viewer_agent.display_state()!="enabled":
                raise screen.ScreenDenied()
            await websocket.accept(subprotocol="binary")
            browser=BrowserBytes(websocket)

            async def relay():
                await authenticate_browser(websocket,browser)
                async def to_vnc():
                    while True:
                        data=await browser.next()
                        if not data:
                            return
                        writer.write(data)
                        await writer.drain()
                async def to_browser():
                    while True:
                        data=await reader.read(65536)
                        if not data:
                            return
                        await websocket.send_bytes(data)
                await screen.first_finished(to_vnc(),to_browser())

            await screen.first_finished(relay(),watch_device(checker,authorization,expires))
            code=1000
    except screen.ScreenDenied:
        code=1008
    except (WebSocketDisconnect,OSError,asyncio.IncompleteReadError,asyncio.TimeoutError):
        code=1011
    except Exception:
        code=1011
    finally:
        if writer is not None:
            try:
                writer.close()
                await asyncio.wait_for(writer.wait_closed(),timeout=1)
            except (OSError,RuntimeError,asyncio.TimeoutError):
                pass
        try:
            await screen.close_socket(websocket,code)
        except WebSocketDisconnect:
            pass
