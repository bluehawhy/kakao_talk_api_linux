"""HTTP surface for the container; unsupported Kakao operations fail closed."""

from __future__ import annotations

import asyncio
import hmac
import os
from pathlib import Path
import signal
import time
from urllib.parse import urlsplit

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict, StrictBool

from app.settings import InvalidSettings, load_settings, update_desktop


app = FastAPI(title="Kakao Talk Linux API", version="0.1.0", docs_url=None, redoc_url=None, openapi_url=None)

@app.middleware("http")
async def strip_public_api_prefix(request, call_next):
    """Accept project-slug-prefixed requests from the dashboard's pass-through proxy."""
    prefix = PUBLIC_API_PREFIX
    request_path = request.scope.get("path", "")
    if prefix and (request_path == prefix or request_path.startswith(prefix + "/")):
        stripped_path = request_path[len(prefix):] or "/"
        request.scope["path"] = stripped_path
        raw_path = request.scope.get("raw_path")
        if isinstance(raw_path, bytes):
            encoded_prefix = prefix.encode("utf-8")
            if raw_path.startswith(encoded_prefix):
                request.scope["raw_path"] = raw_path[len(encoded_prefix):] or b"/"
        request.scope["root_path"] = prefix
    return await call_next(request)

PUBLIC_API_PREFIX = urlsplit(os.environ.get("PUBLIC_API_URL", "")).path.rstrip("/")
STATE_FILE = Path("/tmp/kakao-runtime-state")
VALID_STATES = {"starting", "initializing", "installer_missing", "downloading_installer", "installer_download_failed", "installing", "install_failed", "launching", "process_running", "process_exited"}
DESKTOP_STATE_FILE = Path("/tmp/kakao-debug-state")
DESKTOP_STATES = {"starting", "enabled", "stopped", "password_required", "failed", "configuration_error"}
applied_revision: str | None = None
restart_pending = False
started_at = time.monotonic()


class DesktopRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


@app.on_event("startup")
def startup() -> None:
    global applied_revision
    try:
        applied_revision = load_settings()["revision"]
    except (OSError, InvalidSettings):
        applied_revision = None


def authorize(authorization: str | None) -> None:
    token = os.environ.get("KAKAO_CONTROL_TOKEN", "")
    if len(token) < 16:
        raise HTTPException(status_code=503, detail={"code": "control_token_not_configured"})
    supplied = authorization or ""
    if not hmac.compare_digest(supplied.encode("utf-8"), ("Bearer " + token).encode("utf-8")):
        raise HTTPException(status_code=401, detail={"code": "unauthorized"}, headers={"WWW-Authenticate": "Bearer"})


def desktop_state() -> str:
    try:
        value = DESKTOP_STATE_FILE.read_text(encoding="utf-8").strip()
        return value if value in DESKTOP_STATES else "unknown"
    except OSError:
        return "unknown"


def read_settings() -> dict:
    try:
        return load_settings()
    except (OSError, InvalidSettings) as exc:
        raise HTTPException(status_code=503, detail={"code": "settings_unavailable"}) from exc


async def restart_api_process() -> None:
    # Uvicorn exits gracefully; the container entrypoint observes it and exits.
    # The Compose restart policy then starts the container with saved settings.
    # Docker documents that its restart policy is active after 10 seconds.
    await asyncio.sleep(max(1, 12 - (time.monotonic() - started_at)))
    os.kill(os.getpid(), signal.SIGTERM)


@app.get("/v1/desktop")
def desktop_status(authorization: str | None = Header(default=None)) -> dict:
    authorize(authorization)
    settings = read_settings()
    return {
        "enabled": settings["desktop_enabled"],
        "revision": settings["revision"],
        "applied_revision": applied_revision,
        "state": desktop_state(),
        "restart_pending": restart_pending or settings["revision"] != applied_revision,
    }


@app.put("/v1/desktop", status_code=202)
async def desktop_update(body: DesktopRequest, authorization: str | None = Header(default=None)) -> dict:
    global restart_pending
    authorize(authorization)
    if os.environ.get("KAKAO_CONTAINER_MANAGED") != "1":
        raise HTTPException(status_code=503, detail={"code": "restart_not_managed"})
    if restart_pending:
        raise HTTPException(status_code=409, detail={"code": "restart_pending"})
    try:
        settings, _ = update_desktop(body.enabled)
    except (OSError, InvalidSettings) as exc:
        raise HTTPException(status_code=503, detail={"code": "settings_unavailable"}) from exc
    restart_pending = True
    asyncio.create_task(restart_api_process())
    return {"enabled": settings["desktop_enabled"], "revision": settings["revision"], "restart_pending": True}


def runtime_state() -> str:
    try:
        value = STATE_FILE.read_text(encoding="utf-8").strip()
        return value if value in VALID_STATES else "unknown"
    except OSError:
        return "unknown"


def unavailable() -> None:
    raise HTTPException(status_code=503, detail={"code": "automation_unavailable", "message": "카카오톡 화면 자동화가 아직 구현 및 검증되지 않았습니다."})


@app.get("/healthz")
def health() -> dict[str, str]:
    return {"status": "ok", "runtime": runtime_state()}


@app.get("/v1/session")
def session() -> dict[str, str]:
    # A running process does not prove that the user is signed in.
    return {"runtime": runtime_state(), "login": "unknown"}


@app.post("/v1/session/login", status_code=503)
def login() -> None:
    unavailable()


@app.get("/v1/chats", status_code=503)
def chats() -> None:
    unavailable()


@app.post("/v1/chats/open", status_code=503)
def open_chat() -> None:
    unavailable()


@app.post("/v1/messages", status_code=503)
def send_message() -> None:
    # No click or message is sent without a verified GUI adapter.
    unavailable()
