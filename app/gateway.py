"""Public API gateway for independently deployed project Functions."""
from __future__ import annotations

import asyncio
import os
import inspect
import re
from urllib.parse import urlsplit

import httpx
import websockets
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response, StreamingResponse

from app.viewer import screen_transport as screen
from app.handler.favorite_request import favorite_request,FAVORITE_PROXY_TIMEOUT

from app.handler.manual_viewer_policy import manual_request, manual_route, app_route, retired_legacy_session, browser_developer_headers

DESKTOP_URL = os.environ.get("KAKAO_DESKTOP_URL", "http://fn-kakao-desktop:8100").rstrip("/")
VIEWER_URL = os.environ.get("KAKAO_VIEWER_URL", "http://fn-kakao-viewer:6080").rstrip("/")
VIEWER_CONTROL_URL = os.environ.get("KAKAO_VIEWER_CONTROL_URL", "http://fn-kakao-viewer:6080").rstrip("/")
VIEWER_WS_URL = VIEWER_URL.replace("https://", "wss://").replace("http://", "ws://")
PUBLIC_API_PREFIX = urlsplit(os.environ.get("PUBLIC_API_URL", "")).path.rstrip("/")
HOP_HEADERS = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade", "host",
}
app = FastAPI(title="Kakao Talk API Gateway", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://app.bluewaikiki.top",
        "http://localhost:8080",
        "http://127.0.0.1:8080",
    ],
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["*"],
    allow_credentials=True,
    expose_headers=["X-Kakao-Window-Id", "X-Kakao-Window-Region"],
)


@app.middleware("http")
async def strip_public_api_prefix(request: Request, call_next):
    path = request.scope.get("path", "")
    if PUBLIC_API_PREFIX and (path == PUBLIC_API_PREFIX or path.startswith(PUBLIC_API_PREFIX + "/")):
        request.scope["path"] = path[len(PUBLIC_API_PREFIX):] or "/"
        raw_path = request.scope.get("raw_path")
        if isinstance(raw_path, bytes):
            encoded = PUBLIC_API_PREFIX.encode("utf-8")
            if raw_path.startswith(encoded):
                request.scope["raw_path"] = raw_path[len(encoded):] or b"/"
        request.scope["root_path"] = PUBLIC_API_PREFIX
    return await call_next(request)


def upstream_for(path: str) -> str:
    # All native app auth/session/action endpoints live in the desktop
    # service, where the revocable registration DB and desktop guard live.
    if app_route("/"+path) or manual_route("/"+path):
        return DESKTOP_URL
    if path in {"v1/desktop/chat-send", "v1/desktop/chat-history"} or path.startswith(("v1/desktop/chat-send/", "v1/desktop/chat-history/")):
        return DESKTOP_URL
    if path in {
        "v1/desktop/ocr", "v1/desktop/chat-ocr", "v1/desktop/screenshot", "v1/desktop/click", "v1/desktop/viewer-status",
        "v1/desktop/self-test/prepare", "v1/desktop/self-test/send", "v1/desktop/api-self-test/status",
        "v1/desktop/notification-previews", "v1/desktop/notification-previews/probe",
        "v1/desktop/self-room/preview", "v1/desktop/self-room/enroll", "v1/desktop/self-room/open",
        "v1/wine/install", "v1/kakao/install",
    }:
        return DESKTOP_URL
    if path.startswith("v1/desktop"):
        return VIEWER_CONTROL_URL
    if path == "viewer" or path.startswith("viewer/"):
        return VIEWER_URL
    return DESKTOP_URL


async def _registered_developer_valid(request: Request) -> bool | None:
    from app.viewer.screen_transport import service_token, ScreenDenied, client
    import json
    import time
    try:
        cookie,bearer=browser_developer_headers(request.headers)
    except ValueError:
        return False
    try:
        headers={"Cookie":"__Host-kakao_app_device="+cookie,
                 "Origin":"https://app.bluewaikiki.top","X-Kakao-App-Browser":"1",
                 "Authorization":bearer,"X-Kakao-Viewer-Service":service_token()}
        async with client() as conn:
            async with conn.stream("GET",DESKTOP_URL+"/internal/registered-developer/validate",headers=headers) as response:
                if response.status_code in {401,403}:
                    return False
                if response.status_code!=200:
                    return None
                raw=bytearray()
                async for chunk in response.aiter_bytes():
                    raw.extend(chunk)
                    if len(raw)>512:
                        return None
        data=json.loads(raw)
        expiry=data.get("expires_at") if isinstance(data,dict) else None
        if not isinstance(data,dict) or data.get("valid") is not True or type(expiry) is not int:
            return None
        return expiry>time.time()
    except (ScreenDenied,httpx.HTTPError,ValueError,OSError):
        return None

@app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"])
async def proxy_http(path: str, request: Request) -> Response:
    # Do not allow URL normalization to turn an allowed prefix into an
    # internal/legacy path. All public API route names are literal ASCII.
    if ("\\" in path or "%" in path or path.startswith("/") or "//" in path
            or any(part in {".",".."} for part in path.split("/"))):
        return Response(status_code=404)
    # Retired standalone endpoints must not reach an older Desktop worker
    # during a rolling release. Browser viewer sessions remain independent.
    canonical="/"+path
    if (canonical == "/internal" or canonical.startswith("/internal/")
            or canonical.startswith("/viewer/internal")):
        # Internal verifiers and private WS targets are never upstreamed
        # through the public HTTP wildcard, even with forged service headers.
        return Response(status_code=404)
    if any(path == prefix or path.startswith(prefix + "/")
           for prefix in ("mcp", "v1/desktop/dot-screen", "v1/desktop/chat-send/app-device-admin")):
        return Response(status_code=404)
    if path.rstrip("/") in {"v1/session/login","v1/session/login/step","v1/desktop-app/kakao/login"}:
        return Response(b'{"detail":{"code":"direct_kakao_login_removed"}}',status_code=410,
                        media_type="application/json",headers={"Cache-Control":"no-store"})
    if retired_legacy_session(canonical):
        return Response(b'{"detail":{"code":"legacy_viewer_session_removed"}}',status_code=410,
                        media_type="application/json",headers={"Cache-Control":"no-store"})
    if manual_request(request.method,canonical):
        if request.headers.get("X-Kakao-App-Browser")!="1" or request.headers.get("Origin")!="https://app.bluewaikiki.top":
            return Response(b'{"detail":{"code":"privileged_browser_required"}}',status_code=403,
                            media_type="application/json",headers={"Cache-Control":"no-store"})
        verified=await _registered_developer_valid(request)
        if verified is None:
            return Response(b'{"detail":{"code":"privileged_validation_unavailable"}}',status_code=503,
                            media_type="application/json",headers={"Cache-Control":"no-store"})
        if not verified:
            return Response(b'{"detail":{"code":"privileged_viewer_session_expired"}}',status_code=401,
                            media_type="application/json",headers={"Cache-Control":"no-store"})
    elif canonical.startswith("/v1/") and not app_route(canonical):
        # The old general-purpose viewer transport is not an authorization
        # path from the public gateway. Do not proxy unknown or destructive
        # driver operations to an older worker during rolling deployment.
        return Response(b'{"detail":{"code":"privileged_route_not_allowed"}}',status_code=403,
                        media_type="application/json",headers={"Cache-Control":"no-store"})
    base = upstream_for(path)
    suffix = "/" + path if path else "/"
    query = request.url.query
    url = base + suffix + (("?" + query) if query else "")
    headers = {key: value for key, value in request.headers.items()
               if key.lower() not in HOP_HEADERS and key.lower()!="x-kakao-viewer-service"}
    if request.method=="GET" and (re.fullmatch(r"v1/desktop-app/media/[0-9a-f]{32}",path) or
            path=="v1/desktop-app/windows-download/default" or
            re.fullmatch(r"v1/desktop-app/windows-build/[a-f0-9-]{36}/download",path)):
        # Stream packages and private media without buffering the entire file.
        client=httpx.AsyncClient(follow_redirects=False,timeout=httpx.Timeout(90.0,connect=5.0))
        try:
            upstream=await client.send(client.build_request("GET",url,headers=headers),stream=True)
            if upstream.status_code not in {200,206}:
                try:
                    if 300<=upstream.status_code<400:
                        return Response(b'{"detail":{"code":"service_unavailable"}}',status_code=502,media_type="application/json")
                    # Error bodies are always tiny fixed project errors.
                    chunks=bytearray()
                    async for chunk in upstream.aiter_bytes():
                        chunks.extend(chunk)
                        if len(chunks)>4096:
                            return Response(status_code=502)
                    return Response(bytes(chunks),status_code=upstream.status_code,media_type="application/json")
                finally:
                    await upstream.aclose()
                    await client.aclose()
            response_headers={key:value for key,value in upstream.headers.items() if key.lower() not in HOP_HEADERS}
            async def stream():
                try:
                    async for chunk in upstream.aiter_raw():
                        yield chunk
                finally:
                    await upstream.aclose()
                    await client.aclose()
            return StreamingResponse(stream(),status_code=upstream.status_code,headers=response_headers)
        except httpx.HTTPError:
            await client.aclose()
            return Response(b'{"detail":{"code":"service_unavailable"}}',status_code=502,media_type="application/json")
    photo = canonical.rstrip("/")=="/v1/desktop-app/photo"
    media_upload=request.method=="POST" and canonical.rstrip("/")=="/v1/desktop-app/media"
    if media_upload:
        length=request.headers.get("content-length","")
        if not length.isdigit() or len(length)>10 or not 0<int(length)<=100*1024**2:
            return Response(b'{"detail":{"code":"media_size_invalid"}}',status_code=413,media_type="application/json")
        body=request.stream()
    elif photo:
        upload=bytearray()
        async for block in request.stream():
            if len(upload)+len(block)>10*1024*1024:
                return Response(b'{"detail":{"code":"photo_too_large"}}',status_code=413,
                                media_type="application/json",headers={"Cache-Control":"no-store"})
            upload.extend(block)
        body=bytes(upload)
    else:
        body=await request.body()
    try:
        timeout=(FAVORITE_PROXY_TIMEOUT if favorite_request(request.method,path,body)
                 else 90.0 if photo or media_upload else 30.0)
        async with httpx.AsyncClient(follow_redirects=False, timeout=timeout) as client:
            upstream = await client.request(
                request.method, url, content=body, headers=headers,
            )
    except httpx.HTTPError:
        return Response(
            content=b'{"detail":{"code":"service_unavailable"}}',
            status_code=502,
            media_type="application/json",
        )
    response_headers = {
        key: value for key, value in upstream.headers.items()
        if key.lower() not in HOP_HEADERS and key.lower() not in {"content-encoding", "content-length", "set-cookie"}
    }
    response = Response(
        content=upstream.content,
        status_code=upstream.status_code,
        headers=response_headers,
    )
    # Set-Cookie is not comma-combinable (Expires itself contains a comma).
    # Device forget must independently expire both the device and screen cookies.
    response.raw_headers.extend((b"set-cookie", value) for key, value in upstream.headers.raw
                                if key.lower() == b"set-cookie")
    return response


async def relay_registered_viewer(websocket: WebSocket) -> None:
    """The public websocket never reaches the private viewer without a live grant."""
    expected_path = PUBLIC_API_PREFIX + "/viewer/registered-websockify"
    if websocket.url.path != expected_path:
        await screen.close_socket(websocket, 1008)
        return
    code = 1011
    try:
        headers = screen.screen_headers(websocket, internal=False)
        async with screen.client() as checker:
            expires = await screen.check_live(checker, DESKTOP_URL, headers)
            # Fixed internal destination; never pass browser URL parameters,
            # Authorization, unrelated cookies, or user-supplied headers.
            kwargs = {"origin": screen.API_ORIGIN,
                      "additional_headers": {k: v for k, v in headers.items() if k != "Origin"},
                      "subprotocols": ["binary"], "max_size": screen.MAX_FRAME,
                      "max_queue": 8, "open_timeout": 10, "close_timeout": 1,
                      "compression": None}
            if "proxy" in inspect.signature(websockets.connect).parameters:
                kwargs["proxy"] = None
            async with websockets.connect(VIEWER_WS_URL + "/internal/registered-websockify", **kwargs) as upstream:
                if upstream.subprotocol != "binary":
                    raise screen.ScreenDenied()
                expires = min(expires, await screen.check_live(checker, DESKTOP_URL, headers))
                await websocket.accept(subprotocol="binary" if websocket.headers.getlist("sec-websocket-protocol") else None)

                async def to_viewer():
                    while True:
                        message = await websocket.receive()
                        if message["type"] == "websocket.disconnect":
                            return
                        data = message.get("bytes")
                        if not isinstance(data, bytes) or not data or len(data) > screen.MAX_FRAME:
                            raise screen.ScreenDenied()
                        await upstream.send(data)

                async def to_browser():
                    async for data in upstream:
                        if not isinstance(data, bytes) or not data or len(data) > screen.MAX_FRAME:
                            raise screen.ScreenDenied()
                        await websocket.send_bytes(data)

                await screen.first_finished(to_viewer(), to_browser(),
                                            screen.watch_live(checker, DESKTOP_URL, headers, expires))
                code = 1000
    except screen.ScreenDenied:
        code = 1008
    except (WebSocketDisconnect, OSError, websockets.exceptions.WebSocketException, asyncio.TimeoutError):
        code = 1011
    except Exception:
        # Do not emit headers, URLs or arbitrary exception text containing credentials.
        code = 1011
    finally:
        await screen.close_socket(websocket, code)


@app.websocket("/viewer/registered-websockify")
async def registered_viewer_websocket(websocket: WebSocket) -> None:
    await relay_registered_viewer(websocket)


@app.websocket("/viewer/websockify")
async def retired_viewer_websocket(websocket: WebSocket) -> None:
    await screen.close_socket(websocket, 1008)


if PUBLIC_API_PREFIX:
    app.add_api_websocket_route(
        f"{PUBLIC_API_PREFIX}/viewer/registered-websockify",
        relay_registered_viewer, name="registered-viewer-websocket-public-prefix",
    )
    app.add_api_websocket_route(
        f"{PUBLIC_API_PREFIX}/viewer/websockify",
        retired_viewer_websocket, name="retired-viewer-websocket-public-prefix",
    )
