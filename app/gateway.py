"""Public API gateway for independently deployed project Functions."""
from __future__ import annotations

import asyncio
import os
from urllib.parse import urlsplit

import httpx
import websockets
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response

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
    if path.startswith("v1/desktop-app/"):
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


@app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"])
async def proxy_http(path: str, request: Request) -> Response:
    # Retired standalone endpoints must not reach an older Desktop worker
    # during a rolling release. Browser viewer sessions remain independent.
    if any(path == prefix or path.startswith(prefix + "/")
           for prefix in ("internal", "mcp", "v1/desktop/dot-screen", "v1/desktop/chat-send/app-device-admin")):
        return Response(status_code=404)
    base = upstream_for(path)
    suffix = "/" + path if path else "/"
    query = request.url.query
    url = base + suffix + (("?" + query) if query else "")
    headers = {key: value for key, value in request.headers.items()
               if key.lower() not in HOP_HEADERS}
    try:
        async with httpx.AsyncClient(follow_redirects=False, timeout=30.0) as client:
            upstream = await client.request(
                request.method, url, content=await request.body(), headers=headers,
            )
    except httpx.HTTPError:
        return Response(
            content=b'{"detail":{"code":"service_unavailable"}}',
            status_code=502,
            media_type="application/json",
        )
    response_headers = {
        key: value for key, value in upstream.headers.items()
        if key.lower() not in HOP_HEADERS and key.lower() not in {"content-encoding", "content-length"}
    }
    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        headers=response_headers,
    )


async def relay_viewer(websocket: WebSocket) -> None:
    if PUBLIC_API_PREFIX and websocket.url.path != PUBLIC_API_PREFIX + "/viewer/websockify":
        await websocket.close(code=1008)
        return
    protocols = [
        item.strip() for item in websocket.headers.get("sec-websocket-protocol", "").split(",")
        if item.strip()
    ]
    query = websocket.url.query
    target = VIEWER_WS_URL + "/websockify" + (("?" + query) if query else "")
    try:
        async with websockets.connect(
            target,
            subprotocols=protocols or None,
            max_size=None,
        ) as upstream:
            await websocket.accept(subprotocol=upstream.subprotocol)
            async def browser_to_viewer() -> None:
                while True:
                    message = await websocket.receive()
                    if message["type"] == "websocket.disconnect":
                        return
                    if message.get("bytes") is not None:
                        await upstream.send(message["bytes"])
                    elif message.get("text") is not None:
                        await upstream.send(message["text"])

            async def viewer_to_browser() -> None:
                async for message in upstream:
                    if isinstance(message, bytes):
                        await websocket.send_bytes(message)
                    else:
                        await websocket.send_text(message)

            tasks = {
                asyncio.create_task(browser_to_viewer()),
                asyncio.create_task(viewer_to_browser()),
            }
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                task.result()
    except WebSocketDisconnect:
        return
    except Exception:
        try:
            await websocket.close(code=1011, reason="화면 연결이 종료되었습니다.")
        except Exception:
            pass


@app.websocket("/viewer/websockify")
async def viewer_websocket(websocket: WebSocket) -> None:
    await relay_viewer(websocket)


if PUBLIC_API_PREFIX:
    app.add_api_websocket_route(
        f"{PUBLIC_API_PREFIX}/viewer/websockify",
        relay_viewer,
        name="viewer-websocket-public-prefix",
    )
