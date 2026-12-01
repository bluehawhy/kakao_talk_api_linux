"""Viewer Function: owns VNC settings/password and relays the Kakao desktop display."""
from __future__ import annotations

import asyncio
import hmac
import os
from pathlib import Path
import signal
import subprocess
import time
from typing import Literal

from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, StrictBool

from app.settings import InvalidSettings, load_settings, update_desktop

PASSFILE = Path(os.environ.get("KAKAO_SETTINGS_DIR", "/data/settings")) / ".debug-vnc-pass"
STATE = Path("/tmp/kakao-debug-state")
NOVNC = Path("/usr/share/novnc").resolve()
DESKTOP_DISPLAY = os.environ.get("KAKAO_DESKTOP_DISPLAY", "fn-kakao-desktop:99")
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


async def supervise_viewer() -> None:
    """Start/stop the VNC and WebSocket processes from persisted settings."""
    vnc: subprocess.Popen | None = None
    web: subprocess.Popen | None = None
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
                    ["x11vnc", "-display", DESKTOP_DISPLAY, "-rfbport", "5900",
                     "-rfbauth", str(PASSFILE), "-forever", "-shared", "-noxdamage"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                web = subprocess.Popen(
                    ["websockify", "--web", "/usr/share/novnc", "0.0.0.0:6080", "127.0.0.1:5900"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                started_at = time.monotonic()
                ready = False
            if vnc.poll() is not None or web is None or web.poll() is not None:
                STATE.write_text("failed\n")
                stop(web)
                stop(vnc)
                vnc = web = None
            else:
                # Let listeners initialize, then expose enabled state.
                if time.monotonic() - started_at > 1:
                    ready = True
                if ready:
                    STATE.write_text("enabled\n")
                elif time.monotonic() - started_at > 10:
                    STATE.write_text("failed\n")
        else:
            stop(web)
            stop(vnc)
            vnc = web = None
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
        "restart_pending": False,
    }


@app.put("/v1/desktop", status_code=202)
def desktop_update(body: DesktopRequest, authorization: str | None = Header(default=None)) -> dict:
    authorize(authorization)
    try:
        settings, changed = update_desktop(body.enabled)
    except (OSError, InvalidSettings) as exc:
        raise HTTPException(status_code=503, detail={"code": "settings_unavailable"}) from exc
    return {
        "enabled": settings["desktop_enabled"],
        "revision": settings["revision"],
        "restart_pending": False,
        "viewer_reconfigured": changed,
    }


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
def viewer_asset(asset_path: str) -> FileResponse:
    asset = (NOVNC / asset_path).resolve()
    if not asset.is_relative_to(NOVNC) or not asset.is_file():
        raise HTTPException(status_code=404, detail="Not Found")
    return FileResponse(asset)
