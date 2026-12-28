"""Viewer Function: owns VNC settings/password and relays the Kakao desktop display."""
from __future__ import annotations

import asyncio
import hmac
import os
from pathlib import Path
import signal
import subprocess
import time

from fastapi import FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel, ConfigDict, StrictBool

from app.runtime.settings import InvalidSettings, load_settings, update_desktop
from app.viewer import screen_transport as screen
from app.viewer.rfb_server import BrowserBytes, authenticate_browser, authenticate_upstream, ensure_internal_password

PASSFILE = Path(os.environ.get("KAKAO_SETTINGS_DIR", "/data/settings")) / ".debug-vnc-pass"
STATE = Path("/tmp/kakao-debug-state")
NOVNC = Path("/usr/share/novnc").resolve()
DESKTOP_DISPLAY = os.environ.get("KAKAO_DESKTOP_DISPLAY", "fn-kakao-desktop:99")
DESKTOP_URL = os.environ.get("KAKAO_DESKTOP_URL", "http://fn-kakao-desktop:8100").rstrip("/")
started_at = time.monotonic()
restart_pending = False
app = FastAPI(title="KakaoTalk Viewer", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(
    CORSMiddleware, allow_origins=["https://app.bluewaikiki.top"],
    allow_methods=["GET", "PUT"], allow_headers=["*"],
)


class DesktopRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


def authorize(value: str | None) -> None:
    token = os.environ.get("KAKAO_CONTROL_TOKEN", "")
    if len(token) < 12:
        raise HTTPException(status_code=503, detail={"code": "control_token_not_configured"})
    if not hmac.compare_digest((value or "").encode(), ("Bearer " + token).encode()):
        raise HTTPException(status_code=401, detail={"code": "unauthorized"})


def display_state() -> str:
    try:
        return STATE.read_text(encoding="utf-8").strip()
    except OSError:
        return "unknown"


@app.on_event("startup")
async def start_supervisor() -> None:
    asyncio.create_task(supervise_viewer())


async def restart_viewer() -> None:
    await asyncio.sleep(max(1, 12 - (time.monotonic() - started_at)))
    os.kill(os.getpid(), signal.SIGTERM)


async def supervise_viewer() -> None:
    """Start/stop the VNC and WebSocket processes from persisted settings."""
    vnc: subprocess.Popen | None = None
    started_at = 0.0
    ready = False

    def stop(process: subprocess.Popen | None) -> None:
        if process is None:
            return
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    while True:
        try:
            enabled = load_settings()["desktop_enabled"]
            if enabled:
                ensure_internal_password(PASSFILE)
        except (OSError, InvalidSettings, screen.ScreenDenied):
            stop(vnc)
            vnc = None
            STATE.write_text("configuration_error\n")
            await asyncio.sleep(1)
            continue

        if enabled:
            if vnc is None:
                STATE.write_text("starting\n")
                vnc = subprocess.Popen(
                    ["x11vnc", "-display", DESKTOP_DISPLAY, "-localhost", "-rfbport", "5900",
                     "-rfbauth", str(PASSFILE), "-forever", "-shared", "-noxdamage", "-noshm"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                )
                started_at = time.monotonic()
                ready = False
            if vnc.poll() is not None:
                print(f"x11vnc exited with status {vnc.returncode}.", flush=True)
                STATE.write_text("failed\n")
                stop(vnc)
                vnc = None
            else:
                # Let x11vnc initialize before exposing the viewer state.
                if time.monotonic() - started_at > 1:
                    ready = True
                if ready:
                    STATE.write_text("enabled\n")
                elif time.monotonic() - started_at > 10:
                    STATE.write_text("failed\n")
        else:
            stop(vnc)
            vnc = None
            STATE.write_text("stopped\n")
        await asyncio.sleep(0.5)


@app.get("/v1/desktop")
def desktop_status(authorization: str | None = Header(default=None)) -> dict:
    authorize(authorization)
    try:
        settings = load_settings()
    except (OSError, InvalidSettings) as exc:
        raise HTTPException(status_code=503, detail={"code": "settings_unavailable"}) from exc
    return {
        "enabled": settings["desktop_enabled"],
        "revision": settings["revision"],
        "applied_revision": settings["revision"],
        "state": display_state(),
        "restart_pending": restart_pending,
    }


@app.put("/v1/desktop", status_code=202)
async def desktop_update(body: DesktopRequest, authorization: str | None = Header(default=None)) -> dict:
    global restart_pending
    authorize(authorization)
    if restart_pending:
        raise HTTPException(status_code=409, detail={"code": "restart_pending"})
    try:
        settings, changed = update_desktop(body.enabled)
    except (OSError, InvalidSettings) as exc:
        raise HTTPException(status_code=503, detail={"code": "settings_unavailable"}) from exc
    if changed:
        restart_pending = True
        asyncio.create_task(restart_viewer())
    return {
        "enabled": settings["desktop_enabled"],
        "revision": settings["revision"],
        "restart_pending": changed,
        "viewer_reconfigured": changed,
    }


@app.api_route("/v1/desktop/session", methods=["GET", "POST"])
@app.api_route("/v1/desktop/session/{retired:path}", methods=["GET", "POST", "PUT", "DELETE"])
def retired_legacy_session(retired: str = "") -> Response:
    """Legacy VNC-password exchange is removed on the viewer itself too."""
    return Response(b'{"detail":{"code":"legacy_viewer_session_removed"}}', status_code=410,
                    media_type="application/json", headers={"Cache-Control": "no-store"})


@app.get("/v1/desktop/viewer-status")
def viewer_status() -> dict:
    try:
        settings = load_settings()
    except (OSError, InvalidSettings) as exc:
        raise HTTPException(status_code=503, detail={"code": "settings_unavailable"}) from exc
    return {
        "enabled": settings["desktop_enabled"],
        "state": display_state(),
        "runtime": "viewer_separate",
        "installation": {"stage": "managed_by_kakao_desktop"},
    }


@app.get("/healthz")
def health() -> dict[str, str]:
    return {"status": "ok", "viewer": display_state()}


@app.get("/viewer/{asset_path:path}")
def viewer_asset(asset_path: str) -> Response:
    frame_headers = {"Cache-Control": "no-store", "Content-Security-Policy":
                     f"frame-ancestors {screen.APP_ORIGIN} {screen.API_ORIGIN}"}
    if asset_path == "managed.html":
        return HTMLResponse(_managed_viewer_html(), headers=frame_headers)
    if asset_path == "managed-client.js":
        return FileResponse(
            Path(__file__).parent / "viewer" / "viewer_client.js", media_type="text/javascript",
            headers={"Cache-Control": "no-store"},
        )
    if asset_path == "managed-vnc.html":
        # Keep the packaged UI and apply our bridge only to the managed view.
        html = (NOVNC / "vnc.html").read_text(encoding="utf-8")
        if "</head>" not in html:
            raise HTTPException(status_code=503, detail="viewer_client_unavailable")
        html = html.replace("</head>", '<style>#noVNC_connect_dlg,#noVNC_credentials_dlg,#noVNC_settings_button,#noVNC_settings{display:none!important}</style><script type="module" src="managed-client.js"></script></head>', 1)
        return HTMLResponse(html, headers=frame_headers)
    if asset_path.lower().endswith(".html"):
        raise HTTPException(status_code=404, detail="Not Found")
    asset = (NOVNC / asset_path).resolve()
    if not asset.is_relative_to(NOVNC) or not asset.is_file():
        raise HTTPException(status_code=404, detail="Not Found")
    return FileResponse(asset)


def _managed_viewer_html() -> str:
    return (Path(__file__).parent / "viewer" / "viewer_managed.html").read_text(encoding="utf-8")


@app.websocket("/websockify")
async def retired_websockify(websocket: WebSocket) -> None:
    await screen.close_socket(websocket, 1008)


@app.websocket("/internal/registered-websockify")
async def registered_websockify(websocket: WebSocket) -> None:
    """Private authenticated WS to strictly loopback, password-protected RFB."""
    writer = None
    code = 1011
    try:
        headers = screen.screen_headers(websocket, internal=True)
        async with screen.client() as checker:
            expires = await screen.check_live(checker, DESKTOP_URL, headers)
            if display_state() != "enabled":
                await screen.close_socket(websocket, 1013)
                return
            # The only TCP destination, after validation. No port/host supplied
            # by the browser, no unauthenticated listener.
            async with asyncio.timeout(3):
                reader, writer = await asyncio.open_connection("127.0.0.1", 5900)
            await authenticate_upstream(reader, writer, PASSFILE)
            expires = min(expires, await screen.check_live(checker, DESKTOP_URL, headers))
            if display_state() != "enabled":
                raise screen.ScreenDenied()
            await websocket.accept(subprotocol="binary")
            browser = BrowserBytes(websocket)

            async def relay():
                # Upstream RFB authenticated, waiting for ClientInit. Browser
                # sees a separate RFB None handshake only within this relay.
                await authenticate_browser(websocket, browser)

                async def to_vnc():
                    while True:
                        data = await browser.next()
                        if not data:
                            return
                        writer.write(data)
                        await writer.drain()

                async def to_browser():
                    while True:
                        data = await reader.read(65536)
                        if not data:
                            return
                        await websocket.send_bytes(data)

                await screen.first_finished(to_vnc(), to_browser())

            async def monitor():
                while True:
                    if display_state() != "enabled":
                        raise screen.ScreenDenied()
                    await asyncio.sleep(screen.CHECK_INTERVAL)

            await screen.first_finished(relay(), monitor(),
                                        screen.watch_live(checker, DESKTOP_URL, headers, expires))
            code = 1000
    except screen.ScreenDenied:
        code = 1008
    except (WebSocketDisconnect, OSError, asyncio.IncompleteReadError, asyncio.TimeoutError):
        code = 1011
    except Exception:
        # No credentials, VNC negotiation bytes, or arbitrary exception text in logs.
        code = 1011
    finally:
        if writer is not None:
            writer.close()
            try:
                async with asyncio.timeout(1):
                    await writer.wait_closed()
            except (OSError, asyncio.TimeoutError):
                pass
        await screen.close_socket(websocket, code)
