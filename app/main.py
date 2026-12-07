"""HTTP surface for the container; unsupported Kakao operations fail closed."""

from __future__ import annotations

import asyncio
import hmac
import json
import httpx
import os
import re
from pathlib import Path
import signal
import shutil
import subprocess
import threading
import time
from typing import Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
import websockets
from pydantic import BaseModel, ConfigDict, StrictBool, StrictInt, StrictStr

from app.settings import InvalidSettings, load_settings, update_desktop
from app.desktop_control import DesktopControl, DesktopError, desktop_transaction
from app.installer_flow import (
    InstallerFlowError,
    advance_installer,
    click_and_confirm,
    click_wine_mono_install,
    confirm_kakao_setup_warning,
    select_kakao_installer_language,
)


app = FastAPI(title="Kakao Talk Linux API", version="0.1.0", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["https://app.bluewaikiki.top"],
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["*"],
)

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
INSTALL_STAGE_FILE = Path("/tmp/kakao-install-stage")
INSTALL_MODE_FILE = Path("/data/wine/.kakao-install-mode")
WINE_TRACE_LOG_FILE = Path("/tmp/kakao-wineboot.log")
WINE_TRACE_PREFIX = Path("/tmp/kakao-wineboot.strace")
WINE_TRACE_ACTIVE_STATES = {"initializing"}
INSTALL_MODES = {"auto", "install_required", "install_requested", "wine_requested", "wine_ready", "kakao_requested", "installing", "install_failed", "installed"}
INSTALL_STAGES = {
    "wine_initialization": (1, "Wine 초기화"),
    "wine_dependencies": (2, "Wine 의존성 설치"),
    "wine_ready": (3, "Wine 준비 완료"),
    "installer_download": (4, "카카오톡 설치 파일 다운로드"),
    "kakao_installation": (5, "카카오톡 설치"),
    "launching": (6, "카카오톡 실행"),
    "complete": (6, "설치 완료"),
    "install_required": (0, "설치 대기"),
    "install_failed": (0, "설치 실패"),
    "failed_wine_initialization": (1, "Wine 초기화 실패"),
    "failed_wine_dependencies": (2, "Wine 의존성 설치 실패"),
    "failed_installer_download": (4, "카카오톡 설치 파일 다운로드 실패"),
    "failed_kakao_installation": (5, "카카오톡 설치 실패"),
}
VALID_STATES = {"starting", "initializing", "installing_dependencies", "wine_ready", "installer_missing", "downloading_installer", "installer_download_failed", "installing", "install_failed", "launching", "process_running", "process_exited", "resetting", "reset_failed", "install_required"}
DESKTOP_STATE_FILE = Path("/tmp/kakao-debug-state")
DESKTOP_STATES = {"starting", "enabled", "stopped", "password_required", "failed", "configuration_error"}
VIEWER_URL = os.environ.get("KAKAO_VIEWER_URL", "http://fn-kakao-viewer:6080").rstrip("/")
VIEWER_WS_URL = VIEWER_URL.replace("http://", "ws://", 1).replace("https://", "wss://", 1)
applied_revision: str | None = None
restart_pending = False
started_at = time.monotonic()
_wine_mono_click_lock = threading.Lock()


class DesktopRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


class WineDataResetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: Literal["DELETE_WINE_DATA"]


class ScreenButtonClickRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: StrictStr
    x: StrictInt
    y: StrictInt


def authorize_viewer_session(authorization: str | None) -> None:
    """Validate the browser's short-lived viewer session with the viewer service."""
    token = (authorization or "")
    if not token.startswith("Bearer ") or len(token) > 512:
        raise HTTPException(status_code=401, detail={"code": "viewer_session_required"})
    try:
        response = httpx.get(
            VIEWER_URL + "/v1/desktop/session/validate",
            headers={"Authorization": token},
            timeout=5.0,
        )
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail={"code": "viewer_session_validation_unavailable"}) from exc
    if response.status_code != 200:
        raise HTTPException(status_code=401, detail={"code": "viewer_session_expired"})


@app.on_event("startup")
async def startup() -> None:
    global applied_revision
    try:
        applied_revision = load_settings()["revision"]
    except (OSError, InvalidSettings):
        applied_revision = None
    # Installation UI must progress without a browser or viewer session.
    asyncio.create_task(_watch_wine_mono_dialog())
    asyncio.create_task(_watch_kakao_setup_warning())


async def _watch_wine_mono_dialog() -> None:
    """Repeatedly inspect Wine Mono with OCR and click only an OCR-matched Install button."""
    attempted_window_id: int | None = None
    while True:
        try:
            progress = install_progress()
            if progress["stage"] not in {"wine_initialization", "wine_dependencies"}:
                attempted_window_id = None
                await asyncio.sleep(5)
                continue

            desktop = DesktopControl()
            windows = await asyncio.to_thread(desktop.visible_windows, "Wine Mono")
            if not windows:
                attempted_window_id = None
                print(
                    f"Installer UI watcher: scan stage={progress['stage']!r} "
                    "visible_wine_mono_windows=0",
                    flush=True,
                )
                await asyncio.sleep(5)
                continue

            for window in windows:
                window_id = int(window["id"])
                title = str(window["title"])
                print(
                    f"Installer UI watcher: scan stage={progress['stage']!r} "
                    f"visible_wine_mono_window id={window_id} title={title!r} "
                    f"geometry={window.get('x')},{window.get('y')},"
                    f"{window.get('width')}x{window.get('height')}",
                    flush=True,
                )
                try:
                    await asyncio.to_thread(desktop.activate_window, window_id)
                    screen = await asyncio.to_thread(desktop.recognize_screen)
                    screen_title = str((screen.get("active_window") or {}).get("title", ""))
                    pages = screen.get("ocr", [])
                    selected_psm = (screen.get("ocr_selection") or {}).get("psm")
                    selected_page = next((page for page in pages if page.get("psm") == selected_psm), None)
                    recognized_text = str((selected_page or {}).get("text", ""))
                    words = [
                        word
                        for page in pages
                        for word in page.get("words", [])
                        if isinstance(word, dict)
                    ]
                    button_words = [
                        {
                            "text": word.get("text"),
                            "confidence": word.get("confidence"),
                            "box": word.get("box"),
                            "psm": page.get("psm"),
                        }
                        for page in pages
                        for word in page.get("words", [])
                        if re.sub(r"[^0-9a-z]", "", str(word.get("text", "")).casefold())
                        in {"install", "installi", "install1"}
                    ]
                    print(
                        f"Installer UI watcher: OCR scan id={window_id} "
                        f"active_title={screen_title!r} psm={selected_psm!r} "
                        f"language={screen.get('language')!r} words={len(words)} "
                        f"text={recognized_text[:1200]!r} install_candidates={button_words!r}",
                        flush=True,
                    )
                    if "wine mono" not in screen_title.casefold():
                        print(
                            f"Installer UI watcher: OCR active window mismatch "
                            f"expected={title!r} actual={screen_title!r}",
                            flush=True,
                        )
                        continue
                    if attempted_window_id == window_id:
                        print(
                            f"Installer UI watcher: dialog still visible after previous click; "
                            f"no repeat click id={window_id}",
                            flush=True,
                        )
                        continue

                    try:
                        result = await asyncio.to_thread(
                            _wine_mono_install_action,
                            screen,
                        )
                    except HTTPException as exc:
                        detail = exc.detail if isinstance(exc.detail, dict) else {"message": str(exc.detail)}
                        print(
                            f"Installer UI watcher: click not dispatched "
                            f"code={detail.get('code')!r} message={detail.get('message')!r}; "
                            "will OCR again on next scan",
                            flush=True,
                        )
                    else:
                        attempted_window_id = window_id
                        print(
                            f"Installer UI watcher: OCR-matched Install click dispatched "
                            f"button={result.get('button_name')!r} "
                            f"x={result.get('x')} y={result.get('y')} "
                            f"ocr_confidence={result.get('ocr_confidence')}",
                            flush=True,
                        )
                except (DesktopError, InstallerFlowError) as exc:
                    print(
                        f"Installer UI watcher: window/OCR scan failed "
                        f"id={window_id} error={type(exc).__name__}: {exc}; "
                        "will retry on next scan",
                        flush=True,
                    )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(
                f"Installer UI watcher: scan failed error={type(exc).__name__}: {exc}; "
                "will retry on next scan",
                flush=True,
            )
        await asyncio.sleep(5)


_kakao_warning_click_lock = threading.Lock()


async def _watch_kakao_setup_warning() -> None:
    """Continuously OCR KakaoTalk installer pages and advance verified buttons server-side."""
    attempted_page: tuple[int, str] | None = None
    while True:
        try:
            progress = install_progress()
            if progress["stage"] != "kakao_installation":
                attempted_page = None
                await asyncio.sleep(5)
                continue

            desktop = DesktopControl()
            language_windows = await asyncio.to_thread(desktop.visible_windows, "Installer Language")
            if language_windows:
                for language_window in language_windows:
                    language_window_id = int(language_window["id"])
                    language_title = str(language_window.get("title", ""))
                    try:
                        await asyncio.to_thread(desktop.activate_window, language_window_id)
                        language_screen = await asyncio.to_thread(desktop.recognize_screen)
                        visible_title = str((language_screen.get("active_window") or {}).get("title", ""))
                        pages = language_screen.get("ocr", [])
                        psm = (language_screen.get("ocr_selection") or {}).get("psm")
                        selected_page = next((item for item in pages if item.get("psm") == psm), None)
                        visible_text = str((selected_page or {}).get("text", ""))
                        print(
                            f"Kakao installer UI watcher: language dialog detected "
                            f"id={language_window_id} title={visible_title!r} "
                            f"psm={psm!r} language={language_screen.get('language')!r} "
                            f"text={visible_text[:1000]!r}",
                            flush=True,
                        )
                        with _kakao_warning_click_lock:
                            result = await asyncio.to_thread(
                                select_kakao_installer_language,
                                desktop,
                                screen=language_screen,
                            )
                        attempted_page = None
                        print(
                            "Kakao installer UI watcher: Korean language selected and "
                            f"OK click dispatched down_steps={result.get('down_steps')} "
                            f"x={result.get('x')} y={result.get('y')} "
                            f"ocr_confidence={result.get('ocr_confidence')}",
                            flush=True,
                        )
                    except (InstallerFlowError, DesktopError) as exc:
                        print(
                            f"Kakao installer UI watcher: language selection not completed "
                            f"id={language_window_id} title={language_title!r} "
                            f"error={type(exc).__name__}: {exc}; will OCR again",
                            flush=True,
                        )
                await asyncio.sleep(5)
                continue

            windows_by_id: dict[str, dict[str, object]] = {}
            for title_pattern in ("KakaoTalk Setup", "카카오톡 설치"):
                found_windows = await asyncio.to_thread(desktop.visible_windows, title_pattern)
                for item in found_windows:
                    windows_by_id[str(item.get("id"))] = item
            windows = list(windows_by_id.values())
            if not windows:
                # xdotool title matching can miss Wine child windows after a locale change.
                # Prefer the focused window (the installer is the visible active dialog),
                # then consider only matching titles from the all-window fallback.
                active_window = await asyncio.to_thread(desktop.active_window)
                active_title = str(active_window.get("title", ""))
                if "kakaotalk setup" in active_title.casefold() or "카카오톡 설치" in active_title:
                    windows = [active_window]
                    print(
                        "Kakao installer UI watcher: using focused installer window "
                        f"id={active_window.get('id')} title={active_title!r}",
                        flush=True,
                    )
                else:
                    all_visible = await asyncio.to_thread(desktop.visible_windows, ".*")
                    windows = [
                        item for item in all_visible
                        if "kakaotalk setup" in str(item.get("title", "")).casefold()
                        or "카카오톡 설치" in str(item.get("title", ""))
                    ]
                    print(
                        "Kakao installer UI watcher: focused window was not the installer; "
                        f"matching visible windows {[item.get('title') for item in windows]!r}",
                        flush=True,
                    )
            if not windows:
                attempted_page = None
                print(
                    "Kakao installer UI watcher: scan stage='kakao_installation' "
                    "visible_setup_windows=0",
                    flush=True,
                )
                await asyncio.sleep(5)
                continue

            for window in windows:
                window_id = int(window["id"])
                title = str(window.get("title", ""))
                try:
                    await asyncio.to_thread(desktop.activate_window, window_id)
                    screen = await asyncio.to_thread(desktop.recognize_screen)
                    active_title = str((screen.get("active_window") or {}).get("title", ""))
                    pages = screen.get("ocr", [])
                    selected_psm = (screen.get("ocr_selection") or {}).get("psm")
                    page = next((item for item in pages if item.get("psm") == selected_psm), None)
                    visible_text = str((page or {}).get("text", ""))
                    fingerprint = re.sub(r"[^0-9a-z가-힣]", "", visible_text.casefold())
                    words = [
                        word for item in pages for word in item.get("words", [])
                        if isinstance(word, dict)
                    ]
                    button_candidates = [
                        {
                            "text": word.get("text"),
                            "confidence": word.get("confidence"),
                            "box": word.get("box"),
                            "psm": item.get("psm"),
                        }
                        for item in pages
                        for word in item.get("words", [])
                        if re.sub(r"[^0-9a-z가-힣]", "", str(word.get("text", "")).casefold())
                        in {"ok", "0k", "next", "다음", "install", "설치", "finish", "마침"}
                    ]
                    print(
                        f"Kakao installer UI watcher: server OCR scan id={window_id} "
                        f"active_title={active_title!r} psm={selected_psm!r} "
                        f"language={screen.get('language')!r} words={len(words)} "
                        f"text={visible_text[:1400]!r} button_candidates={button_candidates!r}",
                        flush=True,
                    )
                    normalized_active_title = active_title.casefold()
                    if (
                        "kakaotalk setup" not in normalized_active_title
                        and "카카오톡 설치" not in active_title
                    ):
                        print(
                            f"Kakao installer UI watcher: active window mismatch "
                            f"expected={title!r} actual={active_title!r}",
                            flush=True,
                        )
                        continue

                    page_key = (window_id, fingerprint)
                    if fingerprint and attempted_page == page_key:
                        print(
                            "Kakao installer UI watcher: same page remained after "
                            f"previous action; waiting for a visual change id={window_id} "
                            f"fingerprint={fingerprint!r}",
                            flush=True,
                        )
                        continue

                    compact_text = re.sub(r"[^a-z0-9]", "", visible_text.casefold())
                    is_current_user_warning = (
                        "currentuseronly" in compact_text
                        and "clickoktocontinue" in compact_text
                    ) or (
                        "runningtheinstallerasadministrator" in compact_text
                        and "differentuser" in compact_text
                        and "continue" in compact_text
                    )
                    try:
                        with _kakao_warning_click_lock:
                            if is_current_user_warning:
                                result = await asyncio.to_thread(
                                    confirm_kakao_setup_warning, desktop, screen=screen
                                )
                                action = "warning_ok"
                            else:
                                result = await asyncio.to_thread(advance_installer, desktop)
                                action = str(result.get("action", "installer_button"))
                    except (InstallerFlowError, DesktopError) as exc:
                        if "button click was issued but the next installer screen was not observed" in str(exc):
                            attempted_page = page_key
                        print(
                            f"Kakao installer UI watcher: server action skipped "
                            f"reason={type(exc).__name__}: {exc}; will OCR again",
                            flush=True,
                        )
                    else:
                        attempted_page = page_key
                        print(
                            f"Kakao installer UI watcher: server OCR click dispatched "
                            f"action={action!r} button={result.get('button_name')!r} "
                            f"x={result.get('x')} y={result.get('y')} "
                            f"ocr_confidence={result.get('ocr_confidence', result.get('confidence'))} "
                            f"next_window={result.get('next_window_title')!r}",
                            flush=True,
                        )
                        if action == "installer_finished":
                            print(
                                "Kakao installer UI watcher: Finish was recognized and clicked; "
                                "waiting for the installer process to exit.",
                                flush=True,
                            )
                except (DesktopError, InstallerFlowError) as exc:
                    print(
                        f"Kakao installer UI watcher: window/OCR scan failed "
                        f"id={window_id} error={type(exc).__name__}: {exc}; will retry",
                        flush=True,
                    )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(
                f"Kakao installer UI watcher: scan failed "
                f"error={type(exc).__name__}: {exc}; will retry",
                flush=True,
            )
        await asyncio.sleep(5)

def authorize(authorization: str | None) -> None:
    token = os.environ.get("KAKAO_CONTROL_TOKEN", "")
    if len(token) < 12:
        raise HTTPException(status_code=503, detail={"code": "control_token_not_configured"})
    supplied = authorization or ""
    if not hmac.compare_digest(supplied.encode("utf-8"), ("Bearer " + token).encode("utf-8")):
        raise HTTPException(status_code=401, detail={"code": "unauthorized"}, headers={"WWW-Authenticate": "Bearer"})


def viewer_state() -> str:
    """Read readiness from the separate viewer Function over the project network."""
    try:
        response = httpx.get(VIEWER_URL + "/healthz", timeout=2.0)
        response.raise_for_status()
        state = response.json().get("viewer")
        return state if isinstance(state, str) and state in DESKTOP_STATES else "unknown"
    except (httpx.HTTPError, ValueError, AttributeError):
        return "unavailable"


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


def clear_wine_data() -> None:
    """Clear Wine prefix contents while retaining the mounted volume."""
    prefix = Path(os.environ.get("WINEPREFIX", "/data/wine/win64"))
    wine_root = Path("/data/wine")
    if (
        not prefix.is_absolute()
        or not prefix.is_relative_to(wine_root)
        or prefix.is_symlink()
    ):
        raise RuntimeError("wine_prefix_path_invalid")

    # Stop Wine processes before deleting files in the mounted prefix.
    # wineserver -k returns 1 when no server is running; the subsequent -w
    # determines whether any Wine clients are still active before clearing data.
    stop_result = subprocess.run(
        ["wineserver", "-k"], check=False, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15,
    )
    wait_result = subprocess.run(
        ["wineserver", "-w"], check=False, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30,
    )
    if wait_result.returncode != 0:
        raise subprocess.CalledProcessError(wait_result.returncode, wait_result.args)
    if stop_result.returncode not in (0, 1):
        raise subprocess.CalledProcessError(stop_result.returncode, stop_result.args)
    prefix.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not prefix.is_dir():
        raise RuntimeError("wine_prefix_not_directory")
    for child in prefix.iterdir():
        if child.is_symlink() or not child.is_dir():
            child.unlink()
        else:
            shutil.rmtree(child)


def read_install_mode() -> str:
    try:
        value = INSTALL_MODE_FILE.read_text(encoding="utf-8").strip()
        return value if value in INSTALL_MODES else "auto"
    except OSError:
        return "auto"


def write_install_mode(value: str) -> None:
    if value not in INSTALL_MODES:
        raise ValueError("invalid_install_mode")
    INSTALL_MODE_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary = INSTALL_MODE_FILE.with_name(INSTALL_MODE_FILE.name + ".tmp")
    temporary.write_text(value + "\n", encoding="utf-8")
    os.replace(temporary, INSTALL_MODE_FILE)


def wine_trace_active() -> bool:
    try:
        stage = INSTALL_STAGE_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        stage = ""
    return runtime_state() in WINE_TRACE_ACTIVE_STATES or stage == "wine_initialization"


def clear_wine_trace_files() -> dict[str, int]:
    """Remove only Wine initialization diagnostic files from this container's /tmp."""
    targets = [
        WINE_TRACE_LOG_FILE,
        *WINE_TRACE_PREFIX.parent.glob(WINE_TRACE_PREFIX.name + ".*"),
    ]
    deleted_files = 0
    deleted_bytes = 0
    for path in targets:
        try:
            details = path.lstat()
        except FileNotFoundError:
            continue
        if not (path.is_file() or path.is_symlink()):
            continue
        deleted_bytes += details.st_size
        path.unlink()
        deleted_files += 1
    return {"deleted_files": deleted_files, "deleted_bytes": deleted_bytes}


async def reset_wine_data_and_restart() -> None:
    global restart_pending
    try:
        STATE_FILE.write_text("resetting\n", encoding="utf-8")
        await asyncio.to_thread(clear_wine_data)
        write_install_mode("install_required")
        INSTALL_STAGE_FILE.write_text("install_required\n", encoding="utf-8")
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError) as exc:
        STATE_FILE.write_text("reset_failed\n", encoding="utf-8")
        print(f"Wine data deletion failed: {type(exc).__name__}", flush=True)
        restart_pending = False
        return
    await restart_api_process()


@app.get("/v1/desktop")
def desktop_status(authorization: str | None = Header(default=None)) -> dict:
    authorize(authorization)
    settings = read_settings()
    return {
        "enabled": settings["desktop_enabled"],
        "revision": settings["revision"],
        "applied_revision": applied_revision,
        "state": viewer_state(),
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


@app.delete("/v1/wine/data", status_code=202)
async def delete_wine_data(
    body: WineDataResetRequest,
    authorization: str | None = Header(default=None),
) -> dict[str, object]:
    """Clear Wine/Kakao data and leave installation waiting for an explicit start."""
    global restart_pending
    authorize_viewer_session(authorization)
    if os.environ.get("KAKAO_CONTAINER_MANAGED") != "1":
        raise HTTPException(status_code=503, detail={"code": "restart_not_managed"})
    if restart_pending:
        raise HTTPException(status_code=409, detail={"code": "restart_pending"})
    restart_pending = True
    asyncio.create_task(reset_wine_data_and_restart())
    return {
        "accepted": True,
        "operation": "delete",
        "data_path": os.environ.get("WINEPREFIX", "/data/wine/win64"),
        "volume_deleted": False,
        "volume_clear_pending": True,
        "settings_preserved": True,
        "installation_started": False,
        "restart_pending": True,
    }


@app.delete("/v1/wine/traces")
def delete_wine_traces(authorization: str | None = Header(default=None)) -> dict[str, int | bool]:
    """Delete completed Wine initialization traces without touching the Wine prefix."""
    authorize(authorization)
    if wine_trace_active():
        raise HTTPException(status_code=409, detail={"code": "wine_trace_active"})
    try:
        result = clear_wine_trace_files()
    except OSError as exc:
        raise HTTPException(status_code=503, detail={"code": "wine_trace_cleanup_failed"}) from exc
    return {"deleted": True, **result}


@app.post("/v1/wine/install", status_code=202)
async def start_wine_install(authorization: str | None = Header(default=None)) -> dict[str, object]:
    """Start Wine environment setup; KakaoTalk installation is separate."""
    global restart_pending
    authorize_viewer_session(authorization)
    if os.environ.get("KAKAO_CONTAINER_MANAGED") != "1":
        raise HTTPException(status_code=503, detail={"code": "restart_not_managed"})
    if restart_pending:
        raise HTTPException(status_code=409, detail={"code": "restart_pending"})
    if read_install_mode() not in {"install_required", "install_failed"}:
        raise HTTPException(
            status_code=409,
            detail={"code": "install_not_available", "installation": install_progress()},
        )
    if wine_trace_active():
        raise HTTPException(status_code=409, detail={"code": "wine_trace_active"})
    try:
        trace_cleanup = clear_wine_trace_files()
        write_install_mode("wine_requested")
    except OSError as exc:
        raise HTTPException(status_code=503, detail={"code": "installation_state_unavailable"}) from exc
    restart_pending = True
    asyncio.create_task(restart_api_process())
    return {
        "accepted": True,
        "operation": "wine_install",
        "trace_files_deleted": trace_cleanup["deleted_files"],
        "trace_bytes_deleted": trace_cleanup["deleted_bytes"],
        "restart_pending": True,
    }


@app.post("/v1/kakao/install", status_code=202)
def start_kakao_install(authorization: str | None = Header(default=None)) -> dict[str, object]:
    """Continue with KakaoTalk only after Wine is ready."""
    authorize_viewer_session(authorization)
    if read_install_mode() != "wine_ready":
        raise HTTPException(
            status_code=409,
            detail={"code": "wine_environment_not_ready", "installation": install_progress()},
        )
    try:
        write_install_mode("kakao_requested")
    except OSError as exc:
        raise HTTPException(status_code=503, detail={"code": "installation_state_unavailable"}) from exc
    return {"accepted": True, "operation": "kakao_install", "restart_pending": False}


def runtime_state() -> str:
    try:
        value = STATE_FILE.read_text(encoding="utf-8").strip()
        return value if value in VALID_STATES else "unknown"
    except OSError:
        return "unknown"


def install_progress() -> dict[str, object]:
    try:
        stage = INSTALL_STAGE_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        stage = "unknown"
    step, label = INSTALL_STAGES.get(stage, (0, "단계 확인 불가"))
    return {
        "stage": stage,
        "step": step,
        "label": label,
        "steps_total": 6,
        "phase": "wine" if stage in {"install_required", "install_failed", "wine_initialization", "wine_dependencies", "wine_ready", "failed_wine_initialization", "failed_wine_dependencies"} else "kakao",
        "phase_label": "Wine 환경 준비" if stage in {"install_required", "install_failed", "wine_initialization", "wine_dependencies", "wine_ready", "failed_wine_initialization", "failed_wine_dependencies"} else "카카오톡 설치",
        "wine_mono_action_available": stage in {"wine_initialization", "wine_dependencies"},
        "wine_install_available": read_install_mode() in {"install_required", "install_failed"},
        "kakao_install_available": read_install_mode() == "wine_ready",
        "install_available": read_install_mode() in {"install_required", "install_failed"},
    }


def unavailable() -> None:
    raise HTTPException(status_code=503, detail={"code": "automation_unavailable", "message": "카카오톡 화면 자동화가 아직 구현 및 검증되지 않았습니다."})


@app.get("/healthz")
def health() -> dict[str, object]:
    return {"status": "ok", "runtime": runtime_state(), "installation": install_progress()}


@app.get("/v1/install")
def installation_status(authorization: str | None = Header(default=None)) -> dict[str, object]:
    authorize(authorization)
    return {"runtime": runtime_state(), **install_progress()}


@app.get("/v1/desktop/ocr")
def inspect_desktop_ocr(authorization: str | None = Header(default=None)) -> dict[str, object]:
    """Read OCR text and coordinates from the virtual screen without clicking."""
    authorize_viewer_session(authorization)
    try:
        return DesktopControl().recognize_screen()
    except DesktopError as exc:
        raise HTTPException(
            status_code=503,
            detail={"code": "screen_ocr_failed", "message": str(exc)},
        ) from exc


@app.post("/v1/kakao/login")
async def submit_kakao_login(
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict[str, object]:
    """Type transient credentials into the verified KakaoTalk login window."""
    authorize_viewer_session(authorization)
    try:
        content_length = int(request.headers.get("content-length", "0") or "0")
    except ValueError:
        content_length = 0
    if content_length > 4096:
        raise HTTPException(status_code=413, detail={"code": "login_request_too_large"})

    raw_body = await request.body()
    if len(raw_body) > 4096:
        raise HTTPException(status_code=413, detail={"code": "login_request_too_large"})
    try:
        payload = json.loads(raw_body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(status_code=400, detail={"code": "invalid_login_request"})
    if not isinstance(payload, dict) or set(payload) != {"account", "password"}:
        raise HTTPException(status_code=400, detail={"code": "invalid_login_request"})

    account = payload.get("account")
    password = payload.get("password")
    if (
        not isinstance(account, str)
        or not isinstance(password, str)
        or not account.strip()
        or not password
        or len(account) > 320
        or len(password) > 256
        or any(ord(char) < 32 or ord(char) == 127 for char in account + password)
    ):
        raise HTTPException(status_code=422, detail={"code": "invalid_login_credentials"})
    account = account.strip()

    control = DesktopControl()
    try:
        with desktop_transaction(timeout=45.0):
            window = control.active_window()
            title = str(window.get("title", ""))
            normalized_title = title.casefold()
            if not any(name in normalized_title for name in ("kakaotalk", "카카오톡")):
                raise HTTPException(
                    status_code=409,
                    detail={"code": "kakao_login_window_not_active"},
                )
            if any(name in normalized_title for name in ("setup", "installer", "설치")):
                raise HTTPException(
                    status_code=409,
                    detail={"code": "kakao_login_window_not_active"},
                )

            screen = control.recognize_screen()
            screen_window = screen.get("active_window")
            if not isinstance(screen_window, dict) or screen_window.get("id") != window.get("id"):
                raise HTTPException(
                    status_code=409,
                    detail={"code": "kakao_login_window_changed"},
                )
            ocr_text = " ".join(
                str(page.get("text", ""))
                for page in screen.get("ocr", [])
                if isinstance(page, dict)
            )
            normalized_text = re.sub(r"[^0-9a-z가-힣]", "", ocr_text.casefold())
            has_login = "로그인" in normalized_text or "login" in normalized_text
            has_account = any(marker in normalized_text for marker in ("카카오계정", "qrcode", "qr코드"))
            has_password = "비밀번호" in normalized_text or "password" in normalized_text
            if not (has_login and has_account and has_password):
                raise HTTPException(
                    status_code=409,
                    detail={"code": "kakao_login_screen_not_recognized"},
                )

            geometry = screen.get("window_geometry")
            if not isinstance(geometry, dict):
                raise HTTPException(
                    status_code=409,
                    detail={"code": "kakao_login_window_geometry_unavailable"},
                )
            # These window-relative points match the stacked account/password fields and login button.
            center_x = int(geometry["x"]) + int(geometry["width"]) // 2
            id_y = int(geometry["y"]) + round(int(geometry["height"]) * 0.385)
            password_y = int(geometry["y"]) + round(int(geometry["height"]) * 0.44)
            login_y = int(geometry["y"]) + round(int(geometry["height"]) * 0.51)

            try:
                control.click(center_x, id_y)
                control.press("ctrl+a")
                control.paste_text(account)
                control.set_clipboard("")
                control.click(center_x, password_y)
                control.press("ctrl+a")
                control.paste_text(password)
                control.set_clipboard("")
                control.click(center_x, login_y)
            except DesktopError as exc:
                raise HTTPException(
                    status_code=503,
                    detail={"code": "kakao_login_input_failed"},
                ) from exc
            finally:
                try:
                    control.set_clipboard("")
                except DesktopError:
                    pass
    except DesktopError as exc:
        raise HTTPException(status_code=503, detail={"code": "kakao_login_desktop_unavailable"}) from exc

    return {"submitted": True, "active_window": title}


@app.post("/v1/desktop/click")
def click_ocr_button(
    body: ScreenButtonClickRequest,
    authorization: str | None = Header(default=None),
) -> dict[str, object]:
    """Click a button only if fresh OCR still finds the selected supported label."""
    authorize_viewer_session(authorization)
    normalize = lambda value: "".join(char for char in value.casefold() if char.isalnum() or "가" <= char <= "힣")
    allowed_labels = {
        "install", "installi", "install1", "next", "nextn", "back", "backb", "cancel", "cancelc", "finish", "ok", "yes", "no",
        "설치", "설치i", "다음", "다음n", "뒤로", "뒤로b", "취소", "취소c", "마침", "확인", "예", "아니오",
    }
    selected = normalize(body.text)
    if selected not in allowed_labels:
        raise HTTPException(status_code=400, detail={"code": "unsupported_button_label"})

    control = DesktopControl()
    try:
        with desktop_transaction(timeout=45.0):
            window = control.active_window()
            title = str(window.get("title", ""))
            if not any(name in title.casefold() for name in ("wine mono", "kakaotalk setup", "kakaotalk")):
                raise HTTPException(status_code=409, detail={"code": "unsupported_active_window", "window_title": title})
            screen = control.recognize_screen()
            match = None
            for page in screen["ocr"]:
                for word in page["words"]:
                    box = word["box"]
                    center_x = int(box["x"]) + int(box["width"]) // 2
                    center_y = int(box["y"]) + int(box["height"]) // 2
                    if normalize(str(word["text"])) == selected and center_x == body.x and center_y == body.y:
                        match = word
                        break
                if match:
                    break
            if match is None:
                raise HTTPException(status_code=409, detail={"code": "selected_ocr_button_is_stale"})
            if float(match["confidence"]) < 20:
                raise HTTPException(status_code=409, detail={"code": "ocr_confidence_too_low"})
            control.click(body.x, body.y)
    except DesktopError as exc:
        raise HTTPException(status_code=503, detail={"code": "screen_click_failed", "message": str(exc)}) from exc
    return {
        "click_dispatched": True,
        "active_window": title,
        "button_text": str(match["text"]),
        "x": body.x,
        "y": body.y,
    }


@app.post("/v1/install/wine-mono")
def confirm_wine_mono_install(authorization: str | None = Header(default=None)) -> dict[str, object]:
    authorize(authorization)
    return _wine_mono_install_action()


@app.post("/v1/desktop/wine-mono/install")
def browser_wine_mono_install(authorization: str | None = Header(default=None)) -> dict[str, object]:
    """Click Wine Mono Install from the logged-in desktop page."""
    authorize_viewer_session(authorization)
    return _wine_mono_install_action()


def _wine_mono_install_action(screen: dict[str, object] | None = None) -> dict[str, object]:
    progress = install_progress()
    if not progress["wine_mono_action_available"]:
        raise HTTPException(status_code=409, detail={"code": "wrong_installation_step", **progress})

    try:
        # Keep manual requests and the server watcher from issuing simultaneous clicks.
        with _wine_mono_click_lock:
            result = click_wine_mono_install(screen=screen)
    except DesktopError as exc:
        raise HTTPException(status_code=409, detail={"code": "install_button_not_found", "message": str(exc), **progress}) from exc
    except InstallerFlowError as exc:
        raise HTTPException(status_code=409, detail={"code": "install_step_not_advanced", "message": str(exc), **progress}) from exc
    return {
        "action": "button_clicked",
        "button_name": result["button_name"],
        "x": result["x"],
        "y": result["y"],
        "selector": {"window_title": "Wine Mono", "button_name": result["button_name"]},
        "window_title": result["window_title"],
        "ocr_confidence": result["confidence"],
        "ocr_text_found": result["ocr_text_found"],
        "wine_mono_body_found": result["wine_mono_body_found"],
        "ocr_text": result["ocr_text"],
        "ocr_selection": result["ocr_selection"],
        "click_dispatched": result["click_dispatched"],
        "transition_verified": result["transition_verified"],
        "installation": install_progress(),
    }


@app.post("/v1/install/advance")
def advance_kakao_installer(authorization: str | None = Header(default=None)) -> dict[str, object]:
    """Advance one recognized KakaoTalk installer dialog."""
    authorize(authorization)
    progress = install_progress()
    if progress["stage"] != "kakao_installation":
        raise HTTPException(status_code=409, detail={"code": "wrong_installation_step", **progress})
    try:
        result = advance_installer()
    except (InstallerFlowError, DesktopError) as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "installer_step_not_advanced", "message": str(exc), **progress},
        ) from exc
    return {**result, "installation": install_progress()}


@app.post("/v1/install/confirm-kakao-warning")
def confirm_kakao_setup_warning_step(authorization: str | None = Header(default=None)) -> dict[str, object]:
    """Click OK only on KakaoTalk's recognized current-user warning dialog."""
    authorize(authorization)
    progress = install_progress()
    if progress["stage"] != "kakao_installation":
        raise HTTPException(status_code=409, detail={"code": "wrong_installation_step", **progress})
    try:
        result = confirm_kakao_setup_warning()
    except (InstallerFlowError, DesktopError) as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "kakao_warning_not_confirmed", "message": str(exc), **progress},
        ) from exc
    return {**result, "installation": install_progress()}


@app.get("/v1/desktop/viewer-status")
def desktop_viewer_status() -> dict[str, object]:
    """Public, non-sensitive status used by the read-only desktop viewer page."""
    try:
        settings = load_settings()
    except (OSError, InvalidSettings) as exc:
        raise HTTPException(status_code=503, detail={"code": "settings_unavailable"}) from exc
    return {
        "enabled": settings["desktop_enabled"],
        "state": viewer_state(),
        "runtime": runtime_state(),
        "installation": install_progress(),
    }


async def relay_viewer(websocket: WebSocket) -> None:
    try:
        enabled = load_settings()["desktop_enabled"]
    except (OSError, InvalidSettings):
        enabled = False
    state = await asyncio.to_thread(viewer_state)
    if not enabled or state != "enabled":
        await websocket.close(code=1013, reason="가상 화면이 켜져 있지 않습니다.")
        return

    client_protocol = websocket.headers.get("sec-websocket-protocol", "")
    protocol = next((item.strip() for item in client_protocol.split(",") if item.strip()), None)
    await websocket.accept(subprotocol=protocol)
    try:
        async with websockets.connect(
            VIEWER_WS_URL + "/websockify",
            subprotocols=[protocol] if protocol else None,
            max_size=None,
        ) as upstream:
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
async def desktop_viewer_websocket(websocket: WebSocket) -> None:
    await relay_viewer(websocket)


if PUBLIC_API_PREFIX:
    app.add_api_websocket_route(
        f"{PUBLIC_API_PREFIX}/viewer/websockify",
        relay_viewer,
        name="desktop-viewer-websocket-prefixed",
    )


@app.get("/v1/session")
def session() -> dict[str, object]:
    # A running process does not prove that the user is signed in.
    return {"runtime": runtime_state(), "installation": install_progress(), "login": "unknown"}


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

# noVNC static client files are installed by the system package in the image.
NOVNC_DIR = Path("/usr/share/novnc").resolve()


@app.get("/viewer/{asset_path:path}")
def viewer_asset(asset_path: str) -> FileResponse:
    asset = (NOVNC_DIR / asset_path).resolve()
    if not asset.is_relative_to(NOVNC_DIR) or not asset.is_file():
        raise HTTPException(status_code=404, detail="Not Found")
    return FileResponse(asset)
