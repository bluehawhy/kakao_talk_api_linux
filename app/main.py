"""HTTP surface for the container; unsupported Kakao operations fail closed."""

from __future__ import annotations

from pathlib import Path
from fastapi import FastAPI, HTTPException


app = FastAPI(title="Kakao Talk Linux API", version="0.1.0", docs_url=None, redoc_url=None, openapi_url=None)
STATE_FILE = Path("/tmp/kakao-runtime-state")
VALID_STATES = {"starting", "initializing", "installer_missing", "installing", "install_failed", "launching", "process_running", "process_exited"}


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
