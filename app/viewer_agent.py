"""Viewer Function: owns VNC settings/password and relays the Kakao desktop display."""
from __future__ import annotations

import asyncio
import hmac
import os
from pathlib import Path
import secrets
import signal
import subprocess
import tempfile
import time

from fastapi import FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr

from app.runtime.settings import InvalidSettings, load_settings, update_desktop

PASSFILE = Path(os.environ.get("KAKAO_SETTINGS_DIR", "/data/settings")) / ".debug-vnc-pass"
STATE = Path("/tmp/kakao-debug-state")
NOVNC = Path("/usr/share/novnc").resolve()
DESKTOP_DISPLAY = os.environ.get("KAKAO_DESKTOP_DISPLAY", "fn-kakao-desktop:99")
started_at = time.monotonic()
restart_pending = False
SESSION_TTL_SECONDS = 3600
SESSIONS: dict[str, dict[str, object]] = {}
LOGIN_FAILURES: dict[str, list[float]] = {}
app = FastAPI(title="KakaoTalk Viewer", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(
    CORSMiddleware, allow_origins=["https://app.bluewaikiki.top"],
    allow_methods=["GET", "PUT"], allow_headers=["*"],
)


class DesktopRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


class ViewerLoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: StrictStr


def session_for(token: str | None) -> dict[str, object] | None:
    if not token:
        return None
    record = SESSIONS.get(token)
    if not record or float(record["expires_at"]) <= time.time():
        SESSIONS.pop(token, None)
        return None
    return record


def validate_vnc_password(password: str) -> bool:
    if not PASSFILE.is_file() or not password or len(password) > 128:
        return False
    temp_path = Path(tempfile.gettempdir()) / f"kakao-vnc-check-{secrets.token_hex(16)}"
    try:
        result = subprocess.run(
            ["x11vnc", "-storepasswd", password, str(temp_path)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
        if result.returncode != 0 or not temp_path.is_file():
            return False
        return hmac.compare_digest(temp_path.read_bytes(), PASSFILE.read_bytes())
    except (OSError, subprocess.TimeoutExpired):
        return False
    finally:
        temp_path.unlink(missing_ok=True)


def _vnc_session_token(authorization: str | None) -> str | None:
    prefix = "Bearer "
    value = authorization or ""
    return value[len(prefix):] if value.startswith(prefix) else None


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
            has_password = PASSFILE.is_file() and PASSFILE.stat().st_size > 0
        except (OSError, InvalidSettings):
            STATE.write_text("configuration_error\n")
            await asyncio.sleep(1)
            continue

        if enabled and has_password:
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
            STATE.write_text("password_required\n" if enabled else "stopped\n")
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


@app.post("/v1/desktop/session")
def create_viewer_session(
    body: ViewerLoginRequest,
    request: Request,
    response: Response,
) -> dict[str, object]:
    """Exchange the VNC password for a one-hour, memory-only web session."""
    now = time.time()
    peer = request.client.host if request.client else "unknown"
    failures = [stamp for stamp in LOGIN_FAILURES.get(peer, []) if now - stamp < 300]
    LOGIN_FAILURES[peer] = failures
    if len(failures) >= 12:
        raise HTTPException(status_code=429, detail={"code": "login_rate_limited"})
    if display_state() != "enabled":
        raise HTTPException(status_code=409, detail={"code": "viewer_not_ready"})
    if not validate_vnc_password(body.password):
        failures.append(now)
        LOGIN_FAILURES[peer] = failures
        raise HTTPException(status_code=401, detail={"code": "invalid_vnc_password"})

    for token in [key for key, value in SESSIONS.items() if float(value["expires_at"]) <= now]:
        SESSIONS.pop(token, None)
    token = secrets.token_urlsafe(32)
    expires_at = int(now + SESSION_TTL_SECONDS)
    SESSIONS[token] = {"password": body.password, "expires_at": expires_at}
    response.headers["Cache-Control"] = "no-store"
    return {"session_token": token, "expires_at": expires_at, "expires_in": SESSION_TTL_SECONDS}


@app.get("/v1/desktop/session/validate")
def validate_viewer_session(authorization: str | None = Header(default=None)) -> dict[str, object]:
    record = session_for(_vnc_session_token(authorization))
    if record is None:
        raise HTTPException(status_code=401, detail={"code": "viewer_session_expired"})
    return {"valid": True, "expires_at": int(record["expires_at"])}


@app.get("/v1/desktop/session/credentials")
def viewer_session_credentials(
    response: Response,
    authorization: str | None = Header(default=None),
) -> dict[str, object]:
    record = session_for(_vnc_session_token(authorization))
    if record is None:
        raise HTTPException(status_code=401, detail={"code": "viewer_session_expired"})
    if display_state() != "enabled":
        raise HTTPException(status_code=409, detail={"code": "viewer_not_ready"})
    response.headers["Cache-Control"] = "no-store"
    return {"vnc_password": record["password"], "expires_at": int(record["expires_at"])}


@app.post("/v1/desktop/session/logout")
def delete_viewer_session(authorization: str | None = Header(default=None)) -> dict[str, bool]:
    token = _vnc_session_token(authorization)
    if not token or SESSIONS.pop(token, None) is None:
        raise HTTPException(status_code=401, detail={"code": "viewer_session_expired"})
    return {"logged_out": True}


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
    if asset_path == "managed.html":
        return HTMLResponse(_managed_viewer_html(), headers={"Cache-Control": "no-store"})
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
        html = html.replace("</head>", '<script type="module" src="managed-client.js"></script></head>', 1)
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})
    asset = (NOVNC / asset_path).resolve()
    if not asset.is_relative_to(NOVNC) or not asset.is_file():
        raise HTTPException(status_code=404, detail="Not Found")
    return FileResponse(asset)


def _managed_viewer_html() -> str:
    return (Path(__file__).parent / "viewer" / "viewer_managed.html").read_text(encoding="utf-8")


@app.websocket("/websockify")
async def websockify(websocket: WebSocket) -> None:
    """Bridge noVNC WebSocket frames to the local VNC TCP listener."""
    protocols = [item.strip() for item in websocket.headers.get("sec-websocket-protocol", "").split(",") if item.strip()]
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", 5900)
    except OSError:
        await websocket.close(code=1013, reason="화면 연결이 준비되지 않았습니다.")
        return
    await websocket.accept(subprotocol="binary" if "binary" in protocols else (protocols[0] if protocols else None))

    async def browser_to_vnc() -> None:
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                return
            data = message.get("bytes")
            if data is None and message.get("text") is not None:
                data = message["text"].encode("utf-8")
            if data:
                writer.write(data)
                await writer.drain()

    async def vnc_to_browser() -> None:
        while True:
            data = await reader.read(65536)
            if not data:
                return
            await websocket.send_bytes(data)

    try:
        tasks = {asyncio.create_task(browser_to_vnc()), asyncio.create_task(vnc_to_browser())}
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            task.result()
    except (WebSocketDisconnect, OSError):
        pass
    finally:
        writer.close()
        await writer.wait_closed()
