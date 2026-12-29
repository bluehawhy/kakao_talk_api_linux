"""HTTP surface for the container; unsupported Kakao operations fail closed."""

from __future__ import annotations
from dataclasses import replace
from contextvars import ContextVar
import secrets
import sqlite3

import asyncio
import base64
import hmac
import hashlib
import httpx
import json
import os
from pathlib import Path
import signal
import shutil
import subprocess
import time
from threading import Lock
from urllib.parse import urlsplit

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from typing import Annotated, Literal
import websockets
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, UUID4, BeforeValidator

from app.uia import accessibility_overlay as uia_overlay
from app.uia import active_window_read, composer_sources
from app.uia.accessibility_actions import Diagnostics as AccessibilityDiagnostics, number_notes
from app.uia import accessibility_navigation as uia_navigation
from app.selftest.accessibility_self_hybrid import HybridSelf
from app.ocr import chat_ocr
from app.history import message_history, notice_archive
from app.install import reinstall
from app.history import reviewed_history, wine_list_previews
from app.desktop import client_lifecycle
from app.runtime.operation_log import Event, Outcome, Phase, Reason, Step, conclude, emit, phase, traced
from app.selftest.api_self_chat_check import ApiSelfChatCheck
from app.handler.closed_room_target import ClosedRoomError, ClosedRoomLauncher
from app.handler.internal_draft import DraftUnconfirmed
from app.selftest.internal_self_chat_api import InternalSelfChat
from app.handler.internal_room_target import RoomTargetError, assert_unique_room, open_registered_room
from app.handler.named_chat import Ledger as NamedChatLedger, NamedChat, NamedChatError
from app.selftest.internal_self_test import SendUnconfirmed
from app.selftest.self_test_control import SelfChatCheck
from app.handler.web_self_room import WebSelfRoom
from app.handler.web_chat_send import WebChatSend
from app.handler.web_steps import ChatSteps, LoginProbe, LoginSteps
from app.handler.current_chat import CurrentChat
from app.handler.app_device_auth import authorize_app_device, device_registry
from app.handler.app_viewer_session import app_viewers
from app.handler.privileged_viewer import privileged_viewers, DEVICE_COOKIE, SCREEN_COOKIE, APP_ORIGIN, SCREEN_ORIGIN
from app.handler.manual_viewer_policy import manual_request, app_route, retired_legacy_session, browser_developer_headers, browser_device_cookie
from app.viewer.screen_transport import service_header_valid, screen_cookie_header, ScreenDenied
from app.handler.draft_qa import DraftQa, AttemptStore, LiveBackend
from app.handler.chat_actions import validate_room_name
from app.handler.tab_jobs import TabJobs
from app.uia import tab_retry
from app.handler.strict_direct_send import StrictDirectSend
from app.history import bubble_preview
from app.uia import chat_tree
from app.history import visible_bubbles
from app.desktop import window_maximize
from app.desktop.window_switch import WindowSwitch, WindowSwitchError
from app.desktop.window_inventory import WindowInventory, WindowInventoryError
from app.handler.hybrid_review import HybridReview
from app.handler.open_review import OpenReview
from app.handler.live_search_check import LiveSearchCheck, LiveSearchError
from app.handler.input_compare import CompareCase, compare_inputs
from app.handler.hybrid_room import candidate_result_rows
from app.runtime.settings import InvalidSettings, load_settings, update_desktop
from app.desktop.desktop_control import DesktopCommandError, DesktopControl, DesktopError, DesktopLockTimeout, _run, desktop_transaction
from app.install.installer_diagnostics import installer_log
from app.runtime.ocr_policy import automated_uia_only, ocr_disabled, require_legacy_ocr, OcrDisabled
from app.install.installer_flow import (
    InstallerFlowError,
    advance_installer,
    click_and_confirm,
    click_wine_mono_install,
    confirm_kakao_setup_warning,
    confirm_post_reinstall_notice,
    is_installer_window,
    installer_window_kind,
)


_app_viewer_context = ContextVar("app_viewer_context", default=None)
_privileged_viewer_context = ContextVar("privileged_viewer_context", default=None)

from app.handler.chat_text import room_message_field

# Canonical CRLF→LF happens before the existing scalar-length Field bounds;
# the StrictStr type still rejects non-string request values.
RoomMessageText = Annotated[StrictStr, BeforeValidator(room_message_field)]

app = FastAPI(title="Kakao Talk Linux API", version="0.1.0", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["https://app.bluewaikiki.top"],
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
    allow_credentials=True,
    expose_headers=["X-Kakao-Window-Id", "X-Kakao-Window-Region"],
)

# Fair lock across registered browser sessions in this desktop process.
# Keep it until the synchronous handler returns, even after a browser abort.
_room_queue = asyncio.Lock()
from app.handler.favorite_request import ROOM_DEADLINE as _room_deadline
_ROOM_REQUESTS = {"/v1/desktop-app/"+route for route in ("rooms", "rooms/refresh", "room", "status")}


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
    # Legacy synchronous APIs retain their single-attempt deadline. Only
    # explicitly requested, whitelisted background jobs may wait and retry.
    # This also keeps old message-send flows from receiving longer retries.
    path=request.scope.get("path","")
    # Retire direct Kakao credential submission at the HTTP boundary, even
    # from an authenticated device or developer viewer. Manual input inside
    # the existing native screen remains independent.
    if path.rstrip("/") in {"/v1/session/login","/v1/session/login/step","/v1/desktop-app/kakao/login"}:
        return JSONResponse({"detail":{"code":"direct_kakao_login_removed"}},status_code=410,
                            headers={"Cache-Control":"no-store"})
    if retired_legacy_session(path):
        return JSONResponse({"detail":{"code":"legacy_viewer_session_removed"}},status_code=410,
                            headers={"Cache-Control":"no-store"})
    is_app=app_route(path)
    manual=manual_request(request.method,path)
    browser=request.headers.get("X-Kakao-App-Browser")=="1"
    context=None
    privilege=None
    if manual and browser:
        if request.headers.get("Origin")!=APP_ORIGIN or request.headers.get("X-Kakao-Device-Authorization"):
            return JSONResponse({"detail":{"code":"privileged_browser_required"}},status_code=403,
                                headers={"Cache-Control":"no-store"})
        try:
            cookie,bearer=browser_developer_headers(request.headers)
            principal=await asyncio.to_thread(authorize_app_device,"Bearer "+cookie)
            privilege=await asyncio.to_thread(privileged_viewers.developer,principal,bearer)
        except ValueError:
            return JSONResponse({"detail":{"code":"privileged_viewer_session_expired"}},status_code=401,
                                headers={"Cache-Control":"no-store"})
        except HTTPException as exc:
            return JSONResponse({"detail":exc.detail},status_code=exc.status_code,headers={"Cache-Control":"no-store"})
    elif path.startswith("/v1/desktop/privileged/"):
        return JSONResponse({"detail":{"code":"privileged_browser_required"}},status_code=403,
                            headers={"Cache-Control":"no-store"})
    if is_app:
        browser=request.headers.get("X-Kakao-App-Browser")=="1"
        if browser and request.headers.get("Origin")!="https://app.bluewaikiki.top":
            return JSONResponse({"detail":{"code":"app_browser_origin_invalid"}},status_code=403,
                                headers={"Cache-Control":"no-store"})
        request.state.app_browser=browser
    public_bootstrap=(request.method=="GET" and path in {"/v1/desktop-app/windows-download/default/status",
                                                         "/v1/desktop-app/windows-download/default"})
    if is_app and path!="/v1/desktop-app/enroll" and not public_bootstrap:
        try:
            # Browser cookie credentials are accepted only from the trusted
            # app origin with an explicit CORS preflight-triggering header.
            cookie=request.cookies.get("__Host-kakao_app_device") if browser else None
            device=("Bearer "+cookie if cookie else None) if browser else request.headers.get("X-Kakao-Device-Authorization")
            principal=await asyncio.to_thread(authorize_app_device,device)
            request.state.app_principal=principal
            if path not in {"/v1/desktop-app/session","/v1/desktop-app/device/check","/v1/desktop-app/device/forget"}:
                context=await asyncio.to_thread(app_viewers.get,principal,request.headers.get("Authorization"))
                request.state.app_owner=context.owner
                # An app authorization never becomes a generic viewer
                # credential. Only explicitly allowed app routes set this
                # context. Existing native UIA guards use it when rechecking
                # the authorized app session before each operation.
        except HTTPException as exc:
            return JSONResponse({"detail":exc.detail},status_code=exc.status_code,headers={"Cache-Control":"no-store"})
    token=_app_viewer_context.set(context)
    privileged_token=_privileged_viewer_context.set(privilege)
    try:
        with automated_uia_only(), tab_retry.operation_policy(retry=False):
            if path in _ROOM_REQUESTS and context is not None:
                deadline=time.monotonic()+FAVORITE_DEADLINE
                try:
                    await asyncio.wait_for(_room_queue.acquire(),timeout=FAVORITE_DEADLINE)
                except asyncio.TimeoutError:
                    return JSONResponse({"detail":{"code":"room_queue_timeout"}},status_code=504,headers=NO_STORE)
                budget=_room_deadline.set(deadline)
                try:
                    response=await call_next(request)
                finally:
                    _room_deadline.reset(budget)
                    _room_queue.release()
            else:
                response=await call_next(request)
            if is_app or privilege is not None:
                response.headers["Cache-Control"]="no-store"
            return response
    finally:
        _privileged_viewer_context.reset(privileged_token)
        _app_viewer_context.reset(token)

@app.exception_handler(OcrDisabled)
async def _ocr_disabled_response(request, exc):
    return JSONResponse({"detail":{"code":exc.code}}, status_code=409,
                        headers={"Cache-Control":"no-store","X-Content-Type-Options":"nosniff"})

PUBLIC_API_PREFIX = urlsplit(os.environ.get("PUBLIC_API_URL", "")).path.rstrip("/")
STATE_FILE = Path("/tmp/kakao-runtime-state")
INSTALL_STAGE_FILE = Path("/tmp/kakao-install-stage")
INSTALL_MODE_FILE = Path("/data/wine/.kakao-install-mode")
WINE_TRACE_LOG_FILE = Path("/tmp/kakao-wineboot.log")
WINE_TRACE_PREFIX = Path("/tmp/kakao-wineboot.strace")
WINE_TRACE_ACTIVE_STATES = {"initializing"}
INSTALL_MODES = {"auto", "install_required", "install_requested", "wine_requested", "wine_ready", "kakao_requested", "installing", "install_failed", "installed", "reinstalling"}
INSTALL_STAGES = {
    "wine_initialization": (1, "Wine 초기화"),
    "wine_dependencies": (2, "Wine 의존성 설치"),
    "wine_ready": (3, "Wine 준비 완료"),
    "installer_download": (4, "카카오톡 설치 파일 다운로드"),
    "kakao_installation": (5, "카카오톡 설치"),
    "launching": (6, "카카오톡 실행"),
    "complete": (6, "카카오톡 실행 확인"),
    "installed_launch_timed_out": (6, "설치 파일 확인 · 카카오톡 창 대기 시간 초과"),
    "installed_client_stopped": (6, "설치 파일 있음 · 카카오톡 실행 안 됨"),
    "installed_client_unverified": (6, "설치 파일 있음 · 카카오톡 실행/창 확인 필요"),
    "install_required": (0, "설치 대기"),
    "install_failed": (0, "설치 실패"),
    "failed_wine_initialization": (1, "Wine 초기화 실패"),
    "failed_wine_dependencies": (2, "Wine 의존성 설치 실패"),
    "failed_installer_download": (4, "카카오톡 설치 파일 다운로드 실패"),
    "failed_kakao_installation": (5, "카카오톡 설치 실패"),
    "reinstall_stopping": (4, "기존 카카오톡 종료 및 설치 파일 준비"),
    "reinstall_recovery_required": (5, "재설치 중단 · 기존 설치 파일 보관 중"),
    "reinstall_checking_window": (6, "프로그램 설치됨 · 카카오톡 창 확인 중"),
    "reinstall_confirmation_required": (6, "프로그램 설치됨 · 남은 설치 창을 확인해 주세요"),
    "reinstall_launch_unconfirmed": (6, "프로그램 설치됨 · 카카오톡 실행 화면 확인 불가"),
}
KAKAO_LAUNCH_GRACE_SECONDS = 60
REINSTALL_WINDOW_STAGES = {
    "reinstall_checking_window", "reinstall_confirmation_required", "reinstall_launch_unconfirmed",
}
VALID_STATES = {"starting", "initializing", "installing_dependencies", "wine_ready", "installer_missing", "downloading_installer", "installer_download_failed", "installing", "install_failed", "launching", "launch_timed_out", "process_running", "process_exited", "launch_unconfirmed", "resetting", "reset_failed", "install_required"}
DESKTOP_STATE_FILE = Path("/tmp/kakao-debug-state")
DESKTOP_STATES = {"starting", "enabled", "stopped", "password_required", "failed", "configuration_error"}
VIEWER_URL = os.environ.get("KAKAO_VIEWER_URL", "http://fn-kakao-viewer:6080").rstrip("/")
VIEWER_WS_URL = VIEWER_URL.replace("http://", "ws://", 1).replace("https://", "wss://", 1)
applied_revision: str | None = None
restart_pending = False
started_at = time.monotonic()
installer_automation_task: asyncio.Task | None = None
reinstall_task: asyncio.Task | None = None
lifecycle_task: asyncio.Task | None = None
lifecycle_result: dict | None = None


class DesktopRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


class WineDataResetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: Literal["DELETE_WINE_DATA"]


class ReinstallRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: Literal["REINSTALL_KAKAO"]
    request_id: UUID4


class LifecycleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["start", "stop", "restart"]
    request_id: UUID4
    confirm: Literal["KAKAO_CLIENT_ONLY"]


class ScreenButtonClickRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: StrictStr
    x: StrictInt
    y: StrictInt


class KakaoLoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: StrictStr
    password: StrictStr


def authorize_viewer_session(authorization: str | None) -> None:
    """Validate the browser's short-lived viewer session with the viewer service."""
    privilege=_privileged_viewer_context.get()
    if privilege is not None:
        privileged_viewers.check_developer(privilege,authorization)
        return
    context=_app_viewer_context.get()
    if context is not None:
        deadline=_room_deadline.get()
        if deadline is not None and time.monotonic()>=deadline:
            raise HTTPException(504,detail={"code":"room_queue_timeout"})
        app_viewers.check(context,authorization)
        return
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


_notice_db = notice_archive.Archive()
_notice_task = None
_notice_watch = None
_notice_watch_task = None
_notice_list = None
_notice_list_task = None


def _notice_config():
    try:
        return notice_archive.Config.from_env()
    except (TypeError, ValueError):
        return None


@app.on_event("startup")
async def start_notice_archive():
    global _notice_task, _notice_watch, _notice_watch_task, _notice_list, _notice_list_task
    if os.environ.get("KAKAO_CONTAINER_MANAGED") == "1":
        # Preserve retention and structural notification detection, pause both
        # OCR preview collectors. Previously stored previews remain readable.
        with automated_uia_only():
            _notice_task = asyncio.create_task(notice_archive.collect(None, _notice_db))
        if os.environ.get("KAKAO_NOTICE_WATCH_ENABLED") == "1":
            _notice_watch = notice_archive.DetectionWatch(
                diagnostic=notice_archive.popup_diagnostics, path=notice_archive._DIAG_FILE)
            _notice_watch_task = asyncio.create_task(_notice_watch.run())


@app.on_event("shutdown")
async def stop_notice_archive():
    global _notice_task, _notice_watch, _notice_watch_task, _notice_list, _notice_list_task
    tasks = [task for task in (_notice_task, _notice_watch_task, _notice_list_task) if task is not None]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    _notice_task = _notice_watch_task = _notice_watch = _notice_list_task = _notice_list = None


@app.on_event("startup")
async def startup() -> None:
    global applied_revision, installer_automation_task, reinstall_task
    try:
        applied_revision = load_settings()["revision"]
    except (OSError, InvalidSettings):
        applied_revision = None
    with automated_uia_only():
        installer_automation_task = asyncio.create_task(server_installer_automation())
        if os.environ.get("KAKAO_CONTAINER_MANAGED") == "1" and reinstall_in_progress():
            reinstall_task = asyncio.create_task(run_kakao_reinstall(recovery=True))


@app.on_event("shutdown")
async def stop_server_installer_automation() -> None:
    global installer_automation_task
    if installer_automation_task is None:
        return
    installer_automation_task.cancel()
    try:
        await installer_automation_task
    except asyncio.CancelledError:
        pass
    installer_automation_task = None


async def server_installer_automation() -> None:
    """Advance Wine and KakaoTalk setup from server state without a browser."""
    interval = 60
    try:
        interval = max(10, min(300, int(os.environ.get("KAKAO_INSTALLER_CHECK_INTERVAL_SECONDS", "60"))))
    except ValueError:
        pass
    wine_mono_click_sent = False
    follow_up_attempts: set[tuple[int, str]] = set()
    prior_reinstall_id: str | None = None
    installer_log("worker", "started", ocr_interval_seconds=interval)
    emit(Step.INSTALL, Event.WORKER_READY)
    if ocr_disabled():
        print("KAKAO_INSTALLER_UI ocr_automation_paused", flush=True)
    while True:
        tick_started = time.monotonic()
        stage = install_progress()["stage"]
        if stage in {"wine_initialization", "wine_dependencies"} and not ocr_disabled():
            if not wine_mono_click_sent:
                try:
                    await asyncio.to_thread(click_wine_mono_install)
                    wine_mono_click_sent = True
                except InstallerFlowError:
                    installer_log("wine_mono_install", "check_failed", reason="dialog_not_ready")
                except DesktopError:
                    installer_log("wine_mono_install", "check_failed", reason="desktop_error")
                except Exception:
                    installer_log("wine_mono_install", "check_failed", reason="unexpected_error")
        else:
            wine_mono_click_sent = False

        if stage == "kakao_installation" and not ocr_disabled():
            try:
                window = await asyncio.to_thread(DesktopControl().active_window)
                window_title = str(window.get("title", "")).strip()
                if not is_installer_window(window_title):
                    installer_log(
                        "kakao_installer", "waiting_for_window",
                        window_kind=installer_window_kind(window_title),
                    )
                else:
                    await asyncio.to_thread(advance_installer)
            except InstallerFlowError as exc:
                installer_log(
                    "kakao_installer", "check_failed", reason="installer_flow",
                    click_dispatched=exc.click_dispatched,
                )
            except DesktopError:
                installer_log("kakao_installer", "check_failed", reason="desktop_error")
            except Exception:
                installer_log("kakao_installer", "check_failed", reason="unexpected_error")
        if stage in (REINSTALL_WINDOW_STAGES - {"reinstall_checking_window"}) | {
            "complete", "launching", "installed_client_stopped", "installed_launch_timed_out",
            "installed_client_unverified",
        }:
            try:
                job = reinstall_status()
                job_id = job["id"] if job and job["status"] == "complete" else None
                if prior_reinstall_id != job_id:
                    follow_up_attempts.clear()
                    prior_reinstall_id = job_id
                await reconcile_installed_desktop(stage, job_id, follow_up_attempts)
            except (DesktopError, OSError, reinstall.ReinstallError):
                installer_log("installer_complete", "desktop_reconcile_unavailable", stage=stage)
        await asyncio.sleep(max(1, interval - (time.monotonic() - tick_started)))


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
    authorize_viewer_session(authorization)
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
    if lifecycle_busy():
        raise HTTPException(status_code=409, detail={"code": "client_lifecycle_busy"})
    if reinstall_in_progress():
        raise HTTPException(status_code=409, detail={"code": "reinstall_busy"})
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
    """Clear Wine/Kakao data and let the restarted server reinstall automatically."""
    global restart_pending
    authorize_viewer_session(authorization)
    if os.environ.get("KAKAO_CONTAINER_MANAGED") != "1":
        raise HTTPException(status_code=503, detail={"code": "restart_not_managed"})
    if lifecycle_busy():
        raise HTTPException(status_code=409, detail={"code": "client_lifecycle_busy"})
    if reinstall_in_progress():
        raise HTTPException(status_code=409, detail={"code": "reinstall_busy"})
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
        "installation_scheduled": True,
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
@traced(Step.INSTALL)
async def start_wine_install(authorization: str | None = Header(default=None)) -> dict[str, object]:
    """Start Wine environment setup; KakaoTalk installation is separate."""
    global restart_pending
    with phase(Phase.AUTHORIZE):
        authorize_viewer_session(authorization)
    if _server_send_flow.busy():
        raise HTTPException(409,detail={"code":"server_send_busy"})
    if os.environ.get("KAKAO_CONTAINER_MANAGED") != "1":
        raise HTTPException(status_code=503, detail={"code": "restart_not_managed"})
    if lifecycle_busy():
        raise HTTPException(status_code=409, detail={"code": "client_lifecycle_busy"})
    if reinstall_in_progress():
        raise HTTPException(status_code=409, detail={"code": "reinstall_busy"})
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
        with phase(Phase.SAVE_INSTALL_STATE):
            trace_cleanup = clear_wine_trace_files()
            write_install_mode("wine_requested")
    except OSError as exc:
        raise HTTPException(status_code=503, detail={"code": "installation_state_unavailable"}) from exc
    restart_pending = True
    asyncio.create_task(restart_api_process())
    emit(Step.INSTALL, Event.WINE_QUEUED)
    conclude(Outcome.QUEUED)
    return {
        "accepted": True,
        "operation": "wine_install",
        "trace_files_deleted": trace_cleanup["deleted_files"],
        "trace_bytes_deleted": trace_cleanup["deleted_bytes"],
        "restart_pending": True,
    }


@app.post("/v1/kakao/install", status_code=202)
@traced(Step.INSTALL)
def start_kakao_install(authorization: str | None = Header(default=None)) -> dict[str, object]:
    """Continue with KakaoTalk only after Wine is ready."""
    with phase(Phase.AUTHORIZE):
        authorize_viewer_session(authorization)
    if _server_send_flow.busy():
        raise HTTPException(409,detail={"code":"server_send_busy"})
    if lifecycle_busy():
        raise HTTPException(status_code=409, detail={"code": "client_lifecycle_busy"})
    if reinstall_in_progress():
        raise HTTPException(status_code=409, detail={"code": "reinstall_busy"})
    if read_install_mode() != "wine_ready":
        raise HTTPException(
            status_code=409,
            detail={"code": "wine_environment_not_ready", "installation": install_progress()},
        )
    try:
        with phase(Phase.SAVE_INSTALL_STATE):
            write_install_mode("kakao_requested")
    except OSError as exc:
        raise HTTPException(status_code=503, detail={"code": "installation_state_unavailable"}) from exc
    emit(Step.INSTALL, Event.KAKAO_QUEUED)
    conclude(Outcome.QUEUED)
    return {"accepted": True, "operation": "kakao_install", "restart_pending": False}


def reinstall_status() -> dict | None:
    try:
        return reinstall.instance().status()
    except (OSError, reinstall.ReinstallError):
        return {"status": "recovery_required", "reason": "invalid_reinstall_journal"}


def reinstall_in_progress() -> bool:
    value = reinstall_status()
    return bool(value and value["status"] in reinstall.ACTIVE | {"recovery_required"})


def update_reinstall_status(phase: str) -> None:
    mode, stage, state = {
        "stopping": ("reinstalling", "reinstall_stopping", "installing"),
        "installing": ("reinstalling", "kakao_installation", "installing"),
        "installed": ("installed", "reinstall_checking_window", "launching"),
        "recovery_required": ("install_failed", "reinstall_recovery_required", "install_failed"),
    }[phase]
    write_install_mode(mode)
    reinstall.write_atomic(INSTALL_STAGE_FILE, stage + "\n")
    reinstall.write_atomic(STATE_FILE, state + "\n")


def mark_reinstall_window(stage: str, state: str) -> None:
    reinstall.write_atomic(INSTALL_STAGE_FILE, stage + "\n")
    reinstall.write_atomic(STATE_FILE, state + "\n")
    installer_log("installer_complete", "post_install_window_status", stage=stage)


async def wait_for_kakao_window(*, samples: int, delay: float = 1) -> str:
    last = "unavailable"
    stable = 0
    for index in range(samples):
        if index:
            await asyncio.sleep(delay)
        try:
            observed = await asyncio.to_thread(DesktopControl().observe_kakao_windows)
            if observed=="none" and await asyncio.to_thread(_app_main_window_ready):
                observed="client"
        except DesktopError:
            observed = "unavailable"
        stable = stable + 1 if observed == last else 1
        last = observed
        if observed == "client" and stable >= 2:
            return observed
    # A single no-window observation right after the setup closed is not
    # enough for a separate Wine launch.
    if stable < 2 and last in {"none", "client"}:
        return "unavailable"
    return last


def reinstall_active() -> bool:
    if reinstall_task is not None and not reinstall_task.done():
        return True
    return reinstall_in_progress()


def launch_grace_elapsed(stage: str) -> bool:
    """The temporary stage file belongs to this container/launch, not the volume."""
    try:
        with INSTALL_STAGE_FILE.open(encoding="utf-8") as current:
            if current.read().strip() != stage:
                return False
            modified_at = os.fstat(current.fileno()).st_mtime
    except OSError:
        return False
    return time.time() - modified_at >= KAKAO_LAUNCH_GRACE_SECONDS


async def reconcile_installed_desktop(
    stage: str, completed_job_id: str | None, follow_up_attempts: set[tuple[int, str]],
) -> None:
    # Installation on disk is not evidence that an installer window is closed.
    # Never own the desktop while a package job is still active.
    if read_install_mode() != "installed" or reinstall_active() or lifecycle_busy():
        return
    previous_state = runtime_state()
    observed = await wait_for_kakao_window(samples=2, delay=0.75)
    # Another user action or the launch worker can change state during a sample.
    if install_progress()["stage"] != stage or read_install_mode() != "installed" or reinstall_active() or lifecycle_busy():
        return
    if observed == "client":
        if stage != "complete" or previous_state != "process_running":
            mark_reinstall_window("complete", "process_running")
        return
    if observed == "none" and stage in {"complete", "installed_client_stopped", "installed_client_unverified"}:
        # A missing visible main title is not proof of process termination.
        # Require two stable installed-executable mapping observations before
        # reporting stopped; tray/minimized/occluded clients remain running.
        first = await asyncio.to_thread(_app_client_process_state)
        await asyncio.sleep(.15)
        second = await asyncio.to_thread(_app_client_process_state)
        if (install_progress()["stage"] != stage or read_install_mode() != "installed"
                or reinstall_active() or lifecycle_busy() or runtime_state() != previous_state):
            return
        desired = (("installed_client_stopped", "process_exited") if first == second == "stopped"
                   else ("installed_client_unverified", "process_running" if first == second == "running"
                         else "launch_unconfirmed"))
        if desired != (stage, previous_state):
            mark_reinstall_window(*desired)
        return
    bounded_launch = stage == "launching" or (
        previous_state == "launch_timed_out" and stage in REINSTALL_WINDOW_STAGES
    )
    if observed == "none" and bounded_launch and launch_grace_elapsed(stage):
        # Two observations saw neither a setup nor a client window. Do not
        # say Wine exited: a hidden client may still need verified shutdown.
        mark_reinstall_window("installed_launch_timed_out", "launch_timed_out")
        return
    if observed == "unavailable" and (
        stage == "installed_launch_timed_out" or (stage == "launching" and launch_grace_elapsed(stage))
    ):
        # A failed display probe is different from an empty desktop.
        mark_reinstall_window("reinstall_launch_unconfirmed", "launch_timed_out")
        return
    if observed != "setup":
        return
    if stage != "reinstall_confirmation_required":
        state = "launch_timed_out" if previous_state == "launch_timed_out" else "launch_unconfirmed"
        mark_reinstall_window("reinstall_confirmation_required", state)
    # A new setup window after the launch timed out is evidence to block
    # retry, not permission to click or start another program.
    if previous_state == "launch_timed_out" or not completed_job_id or ocr_disabled():
        return
    desktop = DesktopControl()
    manager = reinstall.instance()
    try:
        confirmed = await asyncio.to_thread(
            confirm_post_reinstall_notice, desktop,
            lambda: manager.claim_post_reinstall_notice(completed_job_id),
        )
        if confirmed:
            observed = await wait_for_kakao_window(samples=4, delay=0.75)
            if observed == "client":
                if not reinstall_active():
                    mark_reinstall_window("complete", "process_running")
                return
            if observed != "setup":
                return
    except DesktopError:
        # An already claimed or OCR-rejected notice isn't clicked through the
        # generic follow-up path; only welcome and Finish are allowed there.
        pass
    try:
        if not reinstall_active():
            await asyncio.to_thread(advance_installer, desktop, follow_up_attempts=follow_up_attempts)
    except (DesktopError, InstallerFlowError) as exc:
        installer_log("installer_complete", "post_install_step_paused",
                      click_dispatched=getattr(exc, "click_dispatched", False))
    if not reinstall_active() and await wait_for_kakao_window(samples=2, delay=0.75) == "client":
        if not reinstall_active():
            mark_reinstall_window("complete", "process_running")


@traced(Step.INSTALL)
async def run_kakao_reinstall(
    *, recovery: bool = False, require_running_identity: bool = False,
) -> None:
    try:
        with phase(Phase.REINSTALL_WORKER) as check:
            manager = reinstall.instance()
            executable = await asyncio.to_thread(
                manager.work, update_reinstall_status, recovery=recovery,
                expect_running=not recovery and (
                    require_running_identity or runtime_state() in {"launching", "launch_timed_out", "process_running"}
                ),
            )
            if executable is None:
                check.reject(Reason.INSTALL_EXECUTABLE)
                conclude(Outcome.INCOMPLETE)
                return
    except (OSError, RuntimeError, subprocess.SubprocessError):
        installer_log("reinstall", "worker_failed")
        conclude(Outcome.FAILED)
        return

    async def reconcile(samples: int) -> str:
        observed = await wait_for_kakao_window(samples=samples)
        if observed == "setup":
            job = manager.status()
            if job and job["status"] == "complete":
                try:
                    confirmed = await asyncio.to_thread(
                        confirm_post_reinstall_notice, DesktopControl(),
                        lambda: manager.claim_post_reinstall_notice(job["id"]),
                    )
                except DesktopError:
                    confirmed = False
                if confirmed:
                    return await wait_for_kakao_window(samples=10)
        return observed

    with phase(Phase.VERIFY_NEW_WINDOW) as check:
        mark_reinstall_window("reinstall_checking_window", "launching")
        try:
            # The wizard can launch KakaoTalk itself. Reconcile it for several
            # samples before considering a separate launch.
            observed = await reconcile(samples=9)
            if observed == "none":
                launched = await asyncio.create_subprocess_exec(
                    "wine", str(executable),
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                )
                asyncio.create_task(launched.wait())
                observed = await reconcile(samples=12)
        except (OSError, RuntimeError, subprocess.SubprocessError):
            observed = "unavailable"
        if observed == "client":
            mark_reinstall_window("complete", "process_running")
        elif observed == "setup":
            mark_reinstall_window("reinstall_confirmation_required", "launch_unconfirmed")
        else:
            mark_reinstall_window("reinstall_launch_unconfirmed", "launch_unconfirmed")

        if observed != "client":
            check.reject(Reason.INSTALL_CLIENT_WINDOW)
            conclude(Outcome.INCOMPLETE)

@app.post("/v1/kakao/reinstall", status_code=202)
@traced(Step.INSTALL)
async def start_kakao_reinstall(
    body: ReinstallRequest, authorization: str | None = Header(default=None),
) -> dict[str, object]:
    global reinstall_task
    with phase(Phase.AUTHORIZE):
        authorize_viewer_session(authorization)
    if _server_send_flow.busy():
        raise HTTPException(409,detail={"code":"server_send_busy"})
    if lifecycle_busy():
        raise HTTPException(status_code=409, detail={"code": "client_lifecycle_busy"})
    if os.environ.get("KAKAO_CONTAINER_MANAGED") != "1":
        raise HTTPException(status_code=503, detail={"code": "reinstall_not_managed"})
    if restart_pending:
        raise HTTPException(status_code=409, detail={"code": "restart_pending"})
    if reinstall_task is not None and not reinstall_task.done():
        active = reinstall_status()
        if active and active.get("id") == str(body.request_id):
            return {"accepted": True, "operation": "kakao_reinstall", "status": active["status"]}
        raise HTTPException(status_code=409, detail={"code": "reinstall_busy"})

    stage = install_progress()["stage"]
    if stage in REINSTALL_WINDOW_STAGES | {"launching"}:
        current = reinstall_status()
        if current and current.get("id") == str(body.request_id):
            return {"accepted": True, "operation": "kakao_reinstall", "status": current["status"]}
        raise HTTPException(status_code=409, detail={"code": "reinstall_window_unconfirmed"})

    # A timeout only allows the user to ask for a retry. If a fresh probe
    # finds any setup/client window or the display is unavailable, don't queue.
    timed_out = stage == "installed_launch_timed_out"
    if timed_out:
        current = reinstall_status()
        if current and current.get("id") == str(body.request_id):
            return {"accepted": True, "operation": "kakao_reinstall", "status": current["status"]}
        if await wait_for_kakao_window(samples=2, delay=0.75) != "none":
            raise HTTPException(status_code=409, detail={"code": "reinstall_window_unconfirmed"})
        if restart_pending or reinstall_active() or lifecycle_busy() or install_progress()["stage"] != stage:
            raise HTTPException(status_code=409, detail={"code": "reinstall_busy"})

    try:
        with phase(Phase.SAVE_INSTALL_STATE):
            job, queued = reinstall.instance().enqueue(str(body.request_id), read_install_mode())
    except reinstall.ReinstallError as exc:
        raise HTTPException(status_code=409, detail={"code": str(exc)}) from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=503, detail={"code": "reinstall_state_unavailable"}) from exc
    if queued:
        reinstall_task = asyncio.create_task(run_kakao_reinstall(require_running_identity=timed_out))
        conclude(Outcome.QUEUED)
    emit(Step.INSTALL, Event.REINSTALL_QUEUED if queued else Event.REINSTALL_REPLAY)
    return {"accepted": True, "operation": "kakao_reinstall", "status": job["status"]}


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
    install_mode = read_install_mode()
    job = reinstall_status()
    job_status = job["status"] if job else None
    busy = job_status in reinstall.ACTIVE | {"recovery_required"}
    installed = install_mode == "installed"
    client_ready = installed and not busy and stage == "complete" and runtime_state() == "process_running"
    return {
        "stage": stage,
        "step": step,
        "label": label,
        # `installed` is written only after the persistent Wine prefix contains
        # a validated bin/KakaoTalkUI.exe or legacy KakaoTalk.exe.
        "install_mode": install_mode,
        "package_installed": installed,
        "client_ready": client_ready,
        "success": client_ready,
        "reinstall_available": (
            install_mode == "installed" and not busy and not restart_pending and not lifecycle_busy() and stage not in REINSTALL_WINDOW_STAGES | {"launching", "installed_client_unverified"}
        ),
        "reinstall_status": job_status,
        "reinstall_reason": job.get("reason") if job else None,
        "result": ("failed" if job_status == "recovery_required" else "pending" if busy else
                   "success" if client_ready else "failed" if install_mode == "install_failed" else "pending"),
        "steps_total": 6,
        "phase": "wine" if stage in {"install_required", "install_failed", "wine_initialization", "wine_dependencies", "wine_ready", "failed_wine_initialization", "failed_wine_dependencies"} else "kakao",
        "phase_label": "Wine 환경 준비" if stage in {"install_required", "install_failed", "wine_initialization", "wine_dependencies", "wine_ready", "failed_wine_initialization", "failed_wine_dependencies"} else "카카오톡 설치",
        "wine_mono_action_available": stage in {"wine_initialization", "wine_dependencies"} and not ocr_disabled(),
        "ocr_automation_paused": ocr_disabled(),
        "wine_install_available": not busy and install_mode in {"install_required", "install_failed"},
        "kakao_install_available": not busy and install_mode == "wine_ready",
        "install_available": not busy and install_mode in {"install_required", "install_failed"},
    }


def unavailable() -> None:
    raise HTTPException(status_code=503, detail={"code": "automation_unavailable", "message": "카카오톡 화면 자동화가 아직 구현 및 검증되지 않았습니다."})


@app.get("/healthz")
def health() -> dict[str, object]:
    installation = install_progress()
    if installation["install_mode"] == "installed":
        installation["reinstall_package_supported"] = reinstall.package_supported(reinstall.instance().prefix)
    return {"status": "ok", "runtime": runtime_state(), "installation": installation}


def lifecycle_busy() -> bool:
    return lifecycle_task is not None and not lifecycle_task.done()


def lifecycle_allowed() -> bool:
    return (os.environ.get("KAKAO_CONTAINER_MANAGED") == "1"
            and read_install_mode() == "installed"
            and not restart_pending and not reinstall_active()
            and install_progress()["stage"] in {
                "complete", "installed_client_stopped", "installed_launch_timed_out",
                "reinstall_launch_unconfirmed", "installed_client_unverified",
            })


def lifecycle_guard(authorization):
    authorize_viewer_session(authorization)
    # After a successful stop during restart, the stage is stopped.
    if _server_send_flow.busy() or not lifecycle_allowed():
        raise reinstall.ReinstallError("client_lifecycle_unavailable")


@app.get("/v1/kakao/lifecycle")
def get_client_lifecycle(authorization: str | None = Header(default=None)):
    authorize_viewer_session(authorization)
    busy = lifecycle_busy()
    allowed = lifecycle_allowed() and not busy
    observed = (client_lifecycle.status(reinstall.instance().prefix) if allowed
                else {"state": "unknown", "window_ready": False})
    return JSONResponse({**observed, "available": allowed,
                         "busy": busy, "operation": lifecycle_result},
                        headers={"Cache-Control": "no-store"})


async def run_client_lifecycle(body, authorization):
    global lifecycle_result
    try:
        result = await asyncio.to_thread(
            client_lifecycle.operate, reinstall.instance().prefix, body.action,
            mark_reinstall_window, lambda: lifecycle_guard(authorization),
            _uia_diagnostics.invalidate_all,
        )
        lifecycle_result = {**lifecycle_result, "status": "complete", **result}
    except (reinstall.ReinstallError, DesktopError, OSError, HTTPException) as exc:
        reason = str(exc) if isinstance(exc, reinstall.ReinstallError) else "client_lifecycle_unconfirmed"
        lifecycle_result = {**lifecycle_result, "status": "failed", "reason": reason}
    except Exception:
        lifecycle_result = {**lifecycle_result, "status": "failed", "reason": "client_lifecycle_unconfirmed"}
    print("KAKAO_CLIENT_LIFECYCLE", body.action, lifecycle_result["status"],
          lifecycle_result.get("reason", "none"), flush=True)


@app.post("/v1/kakao/lifecycle", status_code=202)
async def client_lifecycle_action(body: LifecycleRequest, authorization: str | None = Header(default=None)):
    global lifecycle_task, lifecycle_result
    authorize_viewer_session(authorization)
    if lifecycle_result and lifecycle_result["request_id"] == str(body.request_id):
        if lifecycle_result["action"] != body.action:
            raise HTTPException(status_code=409, detail={"code": "client_lifecycle_conflict"})
        return lifecycle_result
    if lifecycle_busy() or _server_send_flow.busy():
        raise HTTPException(status_code=409, detail={"code": "client_lifecycle_busy"})
    if not lifecycle_allowed():
        raise HTTPException(status_code=409, detail={"code": "client_lifecycle_unavailable"})
    lifecycle_result = {"request_id": str(body.request_id), "action": body.action, "status": "queued"}
    lifecycle_task = asyncio.create_task(run_client_lifecycle(body, authorization))
    return lifecycle_result


@app.get("/v1/install")
def installation_status(authorization: str | None = Header(default=None)) -> dict[str, object]:
    authorize(authorization)
    return {"runtime": runtime_state(), **install_progress()}


@app.get("/v1/desktop/ocr")
def inspect_desktop_ocr(authorization: str | None = Header(default=None)) -> dict[str, object]:
    """Read OCR text and coordinates from the virtual screen without clicking."""
    authorize_viewer_session(authorization)
    require_legacy_ocr()
    try:
        return DesktopControl().recognize_screen()
    except DesktopError as exc:
        raise HTTPException(
            status_code=503,
            detail={"code": "screen_ocr_failed", "message": str(exc)},
        ) from exc


NO_STORE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}

_tab_jobs = TabJobs(capacity=16)


def _defer_tab(authorization, allowed, operation):
    authorize_viewer_session(authorization)
    if not allowed:
        return JSONResponse({"detail":{"code":"tab_job_action_not_allowed"}},status_code=422,headers=NO_STORE)
    # The worker is a new Thread; propagate only the authenticated session
    # contexts. Preserve the worker's independent deferred-retry/UIA policy.
    # Each existing guard rechecks the registered device and session.
    app_context = _app_viewer_context.get()
    privileged_context = _privileged_viewer_context.get()
    def bound(deadline_guard):
        app_token = _app_viewer_context.set(app_context)
        privilege_token = _privileged_viewer_context.set(privileged_context)
        try:
            def guard():
                deadline_guard()
                authorize_viewer_session(authorization)
            guard()
            return operation(guard)
        finally:
            _privileged_viewer_context.reset(privilege_token)
            _app_viewer_context.reset(app_token)
    return _tab_jobs.start(authorization, bound)


@app.get("/v1/desktop/chat-send/tab-job/{job_id}")
def poll_tab_job(job_id: str, authorization: str | None = Header(default=None)):
    try:
        authorize_viewer_session(authorization)
        return _tab_jobs.poll(job_id, authorization)
    except HTTPException as exc:
        return JSONResponse({"detail":exc.detail},status_code=exc.status_code,headers=NO_STORE)



class ChatRegion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    x: StrictInt = Field(ge=0, le=16384)
    y: StrictInt = Field(ge=0, le=16384)
    width: StrictInt = Field(ge=chat_ocr.MIN_WIDTH, le=chat_ocr.MAX_WIDTH)
    height: StrictInt = Field(ge=chat_ocr.MIN_HEIGHT, le=chat_ocr.MAX_HEIGHT)


class ChatObservationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    region: ChatRegion
    previous: StrictStr | None = Field(default=None, max_length=chat_ocr.TOKEN_LIMIT)
    window_id: StrictInt | None = Field(default=None, ge=1, le=2**32 - 1)
    review_save: StrictBool = False


@app.exception_handler(RequestValidationError)
async def _validate_chat_observation(request: Request, exc: RequestValidationError):
    path = request.scope.get("path", "")
    if path.startswith("/v1/desktop-app/"):
        return JSONResponse({"detail":{"code":"invalid_app_request"}},status_code=422,headers=NO_STORE)
    if path.rstrip("/") in {"/v1/session/login", "/v1/session/login/step"}:
        # FastAPI's default error payload can echo invalid credential inputs.
        return JSONResponse({"detail": {"code": "invalid_login_fields"}},
                            status_code=422, headers=NO_STORE)
    if path.startswith("/v1/desktop/chat-send/accessibility/"):
        return JSONResponse({"detail":{"code":"invalid_accessibility_request"}},status_code=422,headers=NO_STORE)
    if path.startswith(("/internal/v1/self-chat/", "/internal/v1/chat/", "/v1/desktop/self-room/", "/v1/desktop/chat-send", "/v1/desktop/chat-history")) or path in {"/v1/desktop/chat-ocr", "/v1/desktop/self-test/prepare", "/v1/desktop/self-test/send"}:
        # Do not echo bearer-adjacent tokens or unexpected strings from the body.
        return JSONResponse({"detail": {"code": "invalid_chat_request"}},
                            status_code=422, headers=NO_STORE)
    return await request_validation_exception_handler(request, exc)


_chat_observations = chat_ocr.Observations()
_reviewed_chat = reviewed_history.Reviews()
_chat_scan_lock = Lock()


@app.post("/v1/desktop/chat-ocr")
@traced(Step.READ)
def observe_chat(body: ChatObservationRequest, authorization: str | None = Header(default=None)):
    """Read candidates in an explicitly chosen foreground chat region.

    OCR may be incomplete. Diagnostics record only completeness, never the
    captured screen or any text returned to the authorized viewer.
    """
    try:
        with phase(Phase.AUTHORIZE):
            authorize_viewer_session(authorization)
    except HTTPException as exc:
        emit(Step.READ, Event.AUTH_REJECTED)
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=NO_STORE)
    region = body.region
    if body.review_save and (body.window_id is None or body.previous is not None):
        return JSONResponse({"detail":{"code":"invalid_chat_request"}},status_code=422,headers=NO_STORE)
    if region.width * region.height > chat_ocr.MAX_AREA:
        emit(Step.READ, Event.INVALID_INPUT)
        return JSONResponse({"detail": {"code": "invalid_chat_region"}}, status_code=422, headers=NO_STORE)
    require_legacy_ocr()
    if not _chat_scan_lock.acquire(blocking=False):
        emit(Step.READ, Event.BUSY)
        return JSONResponse({"detail": {"code": "chat_ocr_busy"}}, status_code=429, headers=NO_STORE)
    rect = (region.x, region.y, region.x + region.width, region.y + region.height)
    try:
        with phase(Phase.CAPTURE):
            selected=None
            if body.review_save:
                crop,selected=_reviewed_chat.capture(rect,body.window_id,
                    lambda:authorize_viewer_session(authorization))
                context=(selected.focus.window,selected.geometry,selected.rect)
            else:
                crop, context = DesktopControl().capture_foreground_region(
                    rect, expected_window_id=body.window_id,
                )
        with phase(Phase.OCR):
            candidates, complete = chat_ocr.read_bubbles(crop, origin=rect[:2])
        # Viewer access can expire or be revoked while OCR is in progress.
        authorize_viewer_session(authorization)
        result = _chat_observations.frame(
            viewer_key=authorization, context=context, candidates=candidates,
            complete=complete, previous=body.previous,
        )
        if selected is not None:
            # Offering a short-lived review does not write to SQLite.
            result["review"]=_reviewed_chat.issue(authorization,selected,crop,candidates,complete=complete)
        emit(Step.READ, Event.VALIDATED if complete else Event.INCOMPLETE)
        if not complete:
            conclude(Outcome.INCOMPLETE)
        return JSONResponse(result, headers=NO_STORE)
    except HTTPException as exc:
        emit(Step.READ, Event.AUTH_REJECTED)
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=NO_STORE)
    except message_history.HistoryError as exc:
        emit(Step.READ, Event.UNAVAILABLE)
        return _history_error(exc)
    except (DesktopError, ValueError, OSError):
        emit(Step.READ, Event.UNAVAILABLE)
        return JSONResponse({"detail": {"code": "chat_region_unavailable"}},
                            status_code=409, headers=NO_STORE)
    finally:
        _chat_scan_lock.release()


def inspect_login_accessibility(authorization: str | None = Header(default=None)) -> Response:
    """Return only authenticated, read-only login Edit metadata."""
    def authorize():
        authorize_viewer_session(authorization)

    authorize()
    try:
        return JSONResponse(uia_overlay.inspect_login(authorize), headers=NO_STORE)
    except (DesktopError, ValueError, OSError) as exc:
        expected = {"accessibility_window_changed", "accessibility_geometry_mismatch"}
        code = str(exc) if str(exc) in expected else "login_accessibility_unavailable"
        return JSONResponse({"detail": {"code": code}}, status_code=409, headers=NO_STORE)


_uia_diagnostics=AccessibilityDiagnostics()
_window_switch=WindowSwitch()
_window_inventory=WindowInventory()


class UiaWindowInventoryActivation(BaseModel):
    model_config=ConfigDict(extra="forbid")
    window_id:StrictStr=Field(pattern=r"^[0-9a-f]{64}$")


@app.get("/v1/desktop/chat-send/accessibility/windows")
def list_accessibility_windows(authorization: str | None = Header(default=None)) -> Response:
    """Read only independently verified Kakao top-level window identities."""
    def authorize():
        authorize_viewer_session(authorization)
    try:
        authorize()
        result=_window_inventory.inventory(authorization,authorize,
            verified_open=_current_chat.verified_open_focus(),room_pin=_window_switch._pin(authorization))
        return JSONResponse(result,headers=NO_STORE)
    except HTTPException as exc:
        return JSONResponse({"detail":exc.detail},status_code=exc.status_code,headers=NO_STORE)
    except DesktopLockTimeout:
        return JSONResponse({"state":"busy","windows":[],"complete":False,"active_window_id":None},
                            headers=NO_STORE)
    except (DesktopError,ValueError,OSError):
        return JSONResponse({"state":"unverified","windows":[],"complete":False,"active_window_id":None},
                            headers=NO_STORE)


@app.post("/v1/desktop/chat-send/accessibility/windows/activate")
def activate_inventory_window(body: UiaWindowInventoryActivation,
                              authorization: str | None = Header(default=None)) -> Response:
    """Explicitly focus one exact opaque inventory ID, no arbitrary title or XID."""
    def authorize():
        authorize_viewer_session(authorization)
    try:
        authorize()
        result=_window_inventory.activate(body.window_id,authorization,authorize,_uia_diagnostics.invalidate_all,
            verified_open=_current_chat.verified_open_focus(),room_pin=_window_switch._pin(authorization))
        return JSONResponse(result,headers=NO_STORE)
    except HTTPException as exc:
        return JSONResponse({"detail":exc.detail},status_code=exc.status_code,headers=NO_STORE)
    except WindowInventoryError as exc:
        print("KAKAO_WINDOW_INVENTORY blocked",exc.code,"attempted",exc.attempted,flush=True)
        return JSONResponse({"detail":{"code":exc.code,"action_attempted":exc.attempted}},
                            status_code=409,headers=NO_STORE)
    except (DesktopError,ValueError,OSError):
        return JSONResponse({"detail":{"code":"window_inventory_unverified","action_attempted":False}},
                            status_code=409,headers=NO_STORE)


@app.get("/v1/desktop/chat-send/accessibility/active")
def active_accessibility_scope(authorization: str | None = Header(default=None)) -> Response:
    """Discover the actual foreground scope, without activation or a UIA action."""
    def authorize():
        authorize_viewer_session(authorization)

    try:
        authorize()
        result=_window_switch.active_status(authorization,authorize,
            verified_open=_current_chat.verified_open_focus(),
            invalidate=_uia_diagnostics.invalidate_all,
            remember=lambda target:_window_inventory.remember_active(authorization,target),
            previous_room=lambda target:_window_inventory.previous_room(authorization,target))
        return JSONResponse(result,headers=NO_STORE)
    except HTTPException as exc:
        return JSONResponse({"detail":exc.detail},status_code=exc.status_code,headers=NO_STORE)
    except DesktopLockTimeout:
        # No foreground was observed. Keep the viewer's last comparison and
        # numbered ticket until a fresh actual identity proves a change.
        return JSONResponse({"state":"busy","active_window":None,"switch_room_title":None},
                            headers=NO_STORE)
    except (DesktopError,ValueError,OSError):
        return JSONResponse({"state":"unverified","active_window":None,"switch_room_title":None},
                            headers=NO_STORE)


@app.get("/v1/desktop/chat-send/accessibility/composer")
def inspect_accessibility_composer(authorization: str | None = Header(default=None)) -> Response:
    """Explicit read-only draft-provider diagnostic; no write or action token."""
    def authorize():
        authorize_viewer_session(authorization)
    try:
        with desktop_transaction(timeout=3):
            authorize()
            target = _window_switch.active_target(authorization, authorize,
                verified_open=_current_chat.verified_open_focus(),
                invalidate=_uia_diagnostics.invalidate_all,
                previous_room=lambda target:_window_inventory.previous_room(authorization,target))
            result = composer_sources.inspect(target, authorize, _window_switch.recheck_read_only_room)
            return JSONResponse(result, headers=NO_STORE)
    except HTTPException as exc:
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=NO_STORE)
    except (DesktopError, ValueError, OSError) as exc:
        allowed = {"composer_diagnostic_room_required", "composer_diagnostic_candidate_ambiguous",
                   "accessibility_window_changed", "accessibility_geometry_mismatch"}
        code = str(exc) if str(exc) in allowed else "composer_diagnostic_unavailable"
        if isinstance(exc, DesktopCommandError):
            code = "composer_diagnostic_native_timeout" if exc.kind == "timeout" else "composer_diagnostic_native_unavailable"
        print("KAKAO_COMPOSER_DIAGNOSTIC blocked", code, flush=True)
        return JSONResponse({"detail": {"code": code}}, status_code=409, headers=NO_STORE)


@app.post("/v1/desktop/chat-send/accessibility/names")
def inspect_accessibility_names(image: bool = False, scope: Literal["main","room","auto"] | None = None, bubbles: bool = True, authorization: str | None = Header(default=None)) -> Response:
    """Read-only snapshot; main-only action references, never input values."""
    def authorize():
        authorize_viewer_session(authorization)

    requested_scope=scope
    auto_target=None
    try:
        # Keep snapshot, optional room pin and action ticket issuance inside
        # the same desktop transaction as the activation endpoint.
        with desktop_transaction(timeout=3):
            authorize()
            if scope=="auto":
                auto_target=_window_switch.active_target(authorization,authorize,
                    verified_open=_current_chat.verified_open_focus(),
                    invalidate=_uia_diagnostics.invalidate_all,
                    previous_room=lambda target:_window_inventory.previous_room(authorization,target))
                if auto_target is None or auto_target.scope not in {"main","room","popup_or_unverified"}:
                    raise DesktopError("accessibility_active_scope_unverified")
                if auto_target.scope=="popup_or_unverified":
                    result=active_window_read.inspect(auto_target,authorize,_window_switch.recheck_read_only_target,image=image)
                    return JSONResponse(result,headers=NO_STORE)
                scope=auto_target.scope
                _window_inventory.remember_active(authorization,auto_target)
            read_bubbles=scope=="room" and bubbles
            try:
                data=uia_overlay.inspect(authorize,include_names=True,native_context=True,allow_current_room=True,
                                     scope=scope,read_bubbles=read_bubbles,
                                     allow_unpainted_read=scope is not None,
                                     provider_diagnostics=scope=="main" or read_bubbles,
                                     diagnostic_preview=image and scope is not None,
                                     room_comparison=scope == "room",
                                     **({"expected_room_focus":auto_target.focus}
                                        if auto_target is not None and scope=="room" else {}))
            except (DesktopError,ValueError,OSError) as exc:
                if (auto_target is None or auto_target.room_evidence!="previously_verified_exact" or
                        str(exc) in {"accessibility_window_changed","accessibility_geometry_mismatch",
                                     "accessibility_context_binding_unverified","accessibility_room_not_active"}):
                    raise
                # No room values or tickets from a partial attempt. Recheck
                # the exact root before making a separate generic read.
                _window_switch.recheck_read_only_room(auto_target,authorize)
                fallback=replace(auto_target,scope="popup_or_unverified")
                result=active_window_read.inspect(fallback,authorize,_window_switch.recheck_read_only_target,image=image)
                result["active_window"]=auto_target.public()
                result["room_read_fallback"]="room_provider_unavailable"
                return JSONResponse(result,headers=NO_STORE)
            keys=("bounds","total","rows","name_scope","names")
            result={key:data[key] for key in keys}
            for key in ("window_identity","context_binding","window_contexts","coordinate_context","list_names_read_only","frame_stable","raw_name_scope","list_name_provider"):
                if key in data:
                    result[key]=data[key]
            if scope is not None:
                binding=data["context_binding"]
                if (binding["scope"]!=scope or
                        (scope=="room" and (data["name_scope"]!="verified_chat_room" or data.get("actionable")!=[])) or
                        (scope=="main" and data["name_scope"]=="verified_chat_room")):
                    raise DesktopError("accessibility_context_binding_unverified")
                if auto_target is not None and (
                    (binding["x11_window"],binding["hwnd"],binding["win32_pid"])!=
                    (auto_target.focus.window,auto_target.native.hwnd,auto_target.native.pid) or
                    data["_native_scope_title"]!=auto_target.focus.title or
                    tuple(data["window_identity"]["x11"]["rect"])!=auto_target.rect):
                    raise DesktopError("accessibility_window_changed")
                if auto_target is not None and scope=="room":
                    _window_switch.recheck_read_only_room(auto_target,authorize)
                result["requested_scope"]=requested_scope
                result["active_window"]={"scope":scope,"title":data["_native_scope_title"],
                                        "x11_window":binding["x11_window"],"hwnd":binding["hwnd"]}
                if auto_target is not None and auto_target.room_evidence=="previously_verified_exact":
                    result["active_window"]["room_evidence"]=auto_target.room_evidence
                result["switch_room_title"]=(_window_switch.remember_snapshot(data,authorization,authorize,verified_open=_current_chat.verified_open_focus())
                                             if scope=="room" and data.get("frame_stable",True) and
                                             not (auto_target and auto_target.room_evidence=="previously_verified_exact")
                                             else _window_switch.room_title(authorization))
            if data["name_scope"]=="verified_chat_room":
                for key in ("room_edit_diagnostics","room_native_edit_probe","room_frame_stable",
                            "window_identity","room_edit_hits"):
                    result[key]=data[key]
                if read_bubbles:
                    # Explicit native-only receipt can retain valid read-only
                    # text without a pixel overlay. Legacy strict responses
                    # still suppress text when their image changed.
                    publish_values=data["room_frame_stable"] or data.get("frame_stable") is False
                    result["room_bubble_reads"]=data.get("room_bubble_reads",[]) if publish_values else []
                    if "room_text_reads" in data:
                        result["room_text_reads"]=data["room_text_reads"] if publish_values else []
                    for key in ("room_provider_diagnostics","room_provider_scope"):
                        if key in data:
                            result[key]=data[key]
                if image and data["room_frame_stable"] and data.get("frame_stable",True) and "png" in data:
                    result["png"]=uia_overlay.public_room_preview(data)
            else:
                for key in ("main_text_reads","main_provider_diagnostics","main_provider_scope"):
                    if key in data:
                        result[key]=data[key]
                # A native-only sample is not an action observation, even
                # if a provider offered a stale action hint.
                ticket=(_uia_diagnostics.issue(data,authorization)
                        if data.get("frame_stable",True) and "png" in data else None)
                if ticket:
                    result.update(action_ticket=ticket,actionable=data.get("actionable",[]),action_notes=number_notes(data))
                if image and data["name_scope"]=="signed_in_main" and data.get("frame_stable",True) and "png" in data:
                    result["png"]=uia_overlay.public_name_preview(data)
            if image and "diagnostic_preview_reason" in data:
                result["diagnostic_preview_reason"]=data["diagnostic_preview_reason"]
                if "diagnostic_png" in data and data.get("frame_stable") is False:
                    result["diagnostic_png"]=data["diagnostic_png"]
            return JSONResponse(result,headers=NO_STORE)
    except HTTPException as exc:
        return JSONResponse({"detail":exc.detail},status_code=exc.status_code,headers=NO_STORE)
    except (DesktopError,ValueError,OSError) as exc:
        fixed={"accessibility_window_changed","accessibility_geometry_mismatch","accessibility_frame_changed",
               "search_client_changed","accessibility_room_scope_unverified","accessibility_main_not_active",
               "accessibility_room_not_active","accessibility_room_context_unverified",
               "accessibility_main_context_unverified","accessibility_context_binding_unverified",
               "accessibility_active_scope_unverified","accessibility_provider_unavailable"}
        code=str(exc) if str(exc) in fixed else "accessibility_snapshot_unavailable"
        # These are fixed receipts. Never log the exception payload, native
        # stdout, Name strings, credentials, screenshot or bearer token.
        reason="unknown"
        if isinstance(exc,DesktopCommandError):
            stage="native" if str(exc).startswith("wine ") else "x11"
            kind=exc.kind if exc.kind in {"timeout","unavailable","exit"} else "unknown"
            native_rc={30:"arguments",31:"provider",32:"owner"}.get(exc.returncode,"other")
            reason=f"{stage}_{kind}_{native_rc}" if kind=="exit" else f"{stage}_{kind}"
        elif isinstance(exc,ValueError):
            reason={
              "oversized":"snapshot_oversized","invalid schema":"snapshot_schema","invalid bounds":"snapshot_bounds",
              "invalid row":"snapshot_row","invalid row values":"snapshot_row_values",
              "invalid UIA Name scope":"name_scope","invalid UIA Name metadata":"name_count",
              "invalid UIA Name evidence":"name_schema",
              "invalid ordinary Name scope":"ordinary_name_scope",
              "invalid list Name provider":"list_name_provider",
              "invalid list Name provider scope":"list_name_provider_scope",
              "invalid scoped list Name source":"list_name_source",
              "invalid list Name provider projection":"list_name_provider_projection",
              "invalid preview password metadata":"preview_password_metadata","UIA Name outside authorized scope":"name_out_of_scope",
              "invalid UIA Name state":"name_state","UIA Name scope unverified":"scope_not_verified",
              "invalid UIA action metadata":"action_metadata","invalid UIA action entry":"action_entry",
              "invalid scoped read-only list Name":"read_only_list_scope",
              "invalid UIA room scope":"room_scope","invalid UIA room native edit probe":"room_native_edit_probe",
              "invalid UIA room Edit metadata":"room_edit_metadata",
              "invalid room bubble evidence":"room_bubble_evidence",
              "invalid room provider diagnostics":"room_provider_diagnostics",
              "invalid room bubble scope":"room_bubble_scope",
              "invalid room bubble text":"room_bubble_text",
              "unexpected private or action evidence in room":"room_private_evidence",
              "invalid room window reference":"window_reference",
              "room window reference outside verified process":"foreign_window_metadata",
              "invalid room Win32 identity":"win32_identity",
              "room Win32 identity geometry mismatch":"win32_identity_geometry",
              "invalid room UIA root":"uia_root",
              "invalid room Edit hit metadata":"room_edit_hits",
              "room Edit evidence inconsistent":"room_edit_evidence_inconsistent",
              "invalid room Edit hit center":"room_edit_hit_center",
              "room Edit foreign ancestry not allowed":"foreign_ancestry",
              "unexpected room Edit hit probe":"unexpected_hit_probe",
             }.get(str(exc),"decode_or_geometry")
        elif code!="accessibility_snapshot_unavailable": reason=code
        # The requested scope is a public fixed enum, not a room name.
        # Capture it in each failure receipt so old main results are never
        # mistaken for a new room request or a successful fallback.
        print("KAKAO_UIA_NAME blocked",reason,"requested_scope",requested_scope or "legacy",flush=True)
        detail={"code":code,"reason":reason}
        if requested_scope is not None:
            detail["requested_scope"]=requested_scope
        return JSONResponse({"detail":detail},status_code=409,headers=NO_STORE)


class UiaWindowActivationRequest(BaseModel):
    model_config=ConfigDict(extra="forbid")
    room_title:StrictStr|None=Field(default=None,min_length=1,max_length=120)


@app.post("/v1/desktop/chat-send/accessibility/activate")
def activate_uia_scope(scope:Literal["main","room"],body:UiaWindowActivationRequest|None=None,
                       authorization:str|None=Header(default=None)):
    """Select one previously verified exact window; no input or UIA action.

    Keep private title in the authenticated JSON body, not the URL/logs.
    """
    def authorize():
        authorize_viewer_session(authorization)
    try:
        authorize()
        result=_window_switch.activate(scope,None if body is None else body.room_title,
                                       authorization,authorize,_uia_diagnostics.invalidate_all)
        return JSONResponse(result,headers=NO_STORE)
    except HTTPException as exc:
        return JSONResponse({"detail":exc.detail},status_code=exc.status_code,headers=NO_STORE)
    except WindowSwitchError as exc:
        print("KAKAO_WINDOW_SWITCH blocked",scope,exc.code,"attempted",exc.attempted,flush=True)
        return JSONResponse({"detail":{"code":exc.code,"action_attempted":exc.attempted}},
                            status_code=409,headers=NO_STORE)
    except (DesktopError,ValueError,OSError):
        return JSONResponse({"detail":{"code":"window_switch_target_unverified","action_attempted":False}},
                            status_code=409,headers=NO_STORE)


class UiaNumberActionRequest(BaseModel):
    model_config=ConfigDict(extra="forbid")
    mode:Literal["keyboard","mouse"]
    id:StrictInt=Field(ge=1,le=256)
    ticket:StrictStr=Field(pattern=r"^[A-Za-z0-9_-]{20,80}$")


class UiaDiagnosticInputRequest(BaseModel):
    model_config=ConfigDict(extra="forbid")
    text:StrictStr=Field(min_length=1,max_length=512)


@app.post("/v1/desktop/chat-send/accessibility/by-number")
def run_uia_number_action(body:UiaNumberActionRequest,authorization:str|None=Header(default=None),deferred:bool=False):
    if deferred:
        authorize_viewer_session(authorization)
        allowed=_uia_diagnostics.is_mouse_tab_ticket(body.mode,body.id,body.ticket,authorization)
        return _defer_tab(authorization,allowed,
                          lambda guard:_run_uia_number_action(body,authorization,guard))
    return _run_uia_number_action(body,authorization)


def _run_uia_number_action(body,authorization,guard=lambda:None):
    def authorize():
        guard()
        authorize_viewer_session(authorization)
        guard()
    try:
        authorize()
        result=_uia_diagnostics.activate(body.mode,body.id,body.ticket,authorization,authorize,_live_search)
        return JSONResponse(result,headers=NO_STORE)
    except HTTPException as exc:
        return JSONResponse({"detail":exc.detail},status_code=exc.status_code,headers=NO_STORE)
    except (DesktopError,ValueError,OSError):
        return JSONResponse({"detail":{"code":"accessibility_action_unavailable"}},status_code=409,headers=NO_STORE)


@app.post("/v1/desktop/chat-send/accessibility/input")
def run_uia_diagnostic_input(body:UiaDiagnosticInputRequest,authorization:str|None=Header(default=None)):
    def authorize():
        authorize_viewer_session(authorization)
    try:
        authorize()
        result=_uia_diagnostics.input(body.text,authorization,authorize,_current_chat,_live_search)
        return JSONResponse(result,headers=NO_STORE)
    except HTTPException as exc:
        return JSONResponse({"detail":exc.detail},status_code=exc.status_code,headers=NO_STORE)
    except (NamedChatError,RoomTargetError,DesktopError,ValueError,OSError):
        return JSONResponse({"detail":{"code":"accessibility_input_unavailable"}},status_code=409,headers=NO_STORE)


class InputCompareRequest(BaseModel):
    model_config=ConfigDict(extra="forbid")
    case:CompareCase


@app.post("/v1/desktop/chat-send/accessibility/input-compare")
def run_input_compare(body:InputCompareRequest,authorization:str|None=Header(default=None),deferred:bool=False):
    """Diagnostic only: one fixed synthetic input in search and temporary Notepad."""
    # Require the bounded async job: native UIA/Notepad startup may exceed the
    # public gateway's 30s timeout. The browser submits one POST; only polls.
    authorize_viewer_session(authorization)
    if not deferred:
        return JSONResponse({"detail":{"code":"input_compare_requires_job"}},status_code=422,headers=NO_STORE)
    return _defer_tab(authorization,True,lambda guard:_run_input_compare(body,authorization,guard))


def _run_input_compare(body,authorization,guard):
    def authorize():
        guard()
        authorize_viewer_session(authorization)
        guard()
    authorize()
    try:
        result=compare_inputs(body.case,authorize,invalidate=_uia_diagnostics.invalidate_all)
    except (DesktopError,OSError,ValueError) as exc:
        code=str(exc) if str(exc) in {"search_focus_unverified","navigation_window_changed",
                                     "search_field_ambiguous","chat_view_unverified",
                                     "input_compare_receipt_invalid"} else "input_compare_unconfirmed"
        # No raw provider output, query or command arguments in diagnostics.
        print("KAKAO_INPUT_COMPARE",body.case,"rejected",code,flush=True)
        return JSONResponse({"detail":{"code":code}},status_code=409,headers=NO_STORE)
    print("KAKAO_INPUT_COMPARE",result,flush=True)
    return JSONResponse(result,headers=NO_STORE)


@app.get("/v1/desktop/screenshot")
def capture_desktop_screenshot(authorization: str | None = Header(default=None),
                               bind_window: bool = False, accessibility_overlay: bool = False,
                               login_fields: bool = False) -> Response:
    """Capture the desktop or inspect login field metadata without saving it."""
    if login_fields:
        return inspect_login_accessibility(authorization)
    authorize_viewer_session(authorization)
    if accessibility_overlay:
        try:
            result = uia_overlay.inspect(lambda: authorize_viewer_session(authorization))
            ticket = uia_navigation.issue_visual_ticket(result, authorization)
            if ticket:
                result["visual_ticket"] = ticket
            try:
                open_ticket = _uia_self.preview_open(authorization,result)
            except (DesktopError,ValueError,OSError):
                open_ticket = None
            if open_ticket:
                result["self_open_ticket"] = open_ticket
            print("KAKAO_UIA_OVERLAY", {"total": result["total"], "visible_rects": len(result["rows"]),
                  "navigation": sum(row[7] for row in result["rows"]),
                  "owned": sum(bool(row[10] & 128) for row in result["rows"])}, flush=True)
            return JSONResponse(result, headers=NO_STORE)
        except (DesktopError, ValueError, OSError) as exc:
            fixed = {"accessibility_window_changed", "accessibility_geometry_mismatch", "accessibility_frame_changed"}
            code = str(exc) if str(exc) in fixed else "accessibility_snapshot_unavailable"
            print("KAKAO_UIA_OVERLAY rejected", code, flush=True)
            return JSONResponse({"detail": {"code": code}}, status_code=409, headers=NO_STORE)
    headers = {
        "Cache-Control": "no-store, no-cache, must-revalidate",
        "Pragma": "no-cache",
        "X-Content-Type-Options": "nosniff",
    }
    try:
        control = DesktopControl()
        if bind_window is True:
            image, (left, top, right, bottom), context = control.capture_foreground_png()
            authorize_viewer_session(authorization)
            headers["X-Kakao-Window-Id"] = str(context[0])
            headers["X-Kakao-Window-Region"] = f"{left},{top},{right - left},{bottom - top}"
        else:
            image = control.screenshot_png()
    except DesktopError as exc:
        if bind_window is True:
            return JSONResponse({"detail": {"code": "chat_region_unavailable"}}, status_code=409, headers=NO_STORE)
        raise HTTPException(
            status_code=503,
            detail={"code": "screen_capture_failed", "message": str(exc)},
        ) from exc
    return Response(content=image, media_type="image/png", headers=headers)


class HistoryRoomRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: StrictStr = Field(min_length=1, max_length=120)


class HistorySyncRequest(HistoryRoomRequest):
    request_id: UUID4
    confirm_read: StrictBool


class HistoryLatestRequest(HistoryRoomRequest):
    limit: StrictInt = Field(default=10, ge=1, le=100)


_message_history = message_history.Service()


def _history_room_name(name):
    if name.strip() != name or not name or not all(ch.isprintable() or ch == "\u200d" for ch in name):
        raise message_history.HistoryError("invalid_chat_request", 422)
    return name


def _history_error(exc):
    if isinstance(exc, message_history.HistoryError):
        return JSONResponse({"detail":{"code":exc.code}}, status_code=exc.status,headers=NO_STORE)
    return JSONResponse({"detail":{"code":"history_archive_unavailable"}},status_code=503,headers=NO_STORE)


@app.post("/v1/desktop/chat-history/sync", status_code=202)
def sync_received_history(body: HistorySyncRequest, background: BackgroundTasks,
                          authorization: str | None = Header(default=None)):
    """Only an explicit authenticated POST can open a room, scroll or save."""
    def auth():
        authorize_viewer_session(authorization)
    auth()
    if body.confirm_read is not True:
        return JSONResponse({"detail":{"code":"history_read_confirmation_required"}},status_code=422,headers=NO_STORE)
    require_legacy_ocr()
    try:
        room=_history_room_name(body.name)
        request_id=str(body.request_id)
        state,created=_message_history.archive.start(request_id,room)
        if created:
            background.add_task(_message_history.sync,request_id,room,auth)
        else:
            state=_message_history.archive.status(request_id)["state"]
        return JSONResponse({"state":state,"request_id":request_id},status_code=202,headers=NO_STORE)
    except (message_history.HistoryError,OSError,message_history.sqlite3.Error) as exc:
        return _history_error(exc)


@app.post("/v1/desktop/chat-history/latest")
def latest_received_history(body: HistoryLatestRequest, authorization: str | None = Header(default=None)):
    """Database-only result. No automatic capture or navigation."""
    authorize_viewer_session(authorization)
    try:
        room=_history_room_name(body.name)
        rows=_message_history.archive.latest(room,body.limit)
        authorize_viewer_session(authorization)
        return JSONResponse({"items":rows},headers=NO_STORE)
    except (message_history.HistoryError,OSError,message_history.sqlite3.Error) as exc:
        return _history_error(exc)


class HistoryReviewedSaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ticket: Annotated[StrictStr,Field(min_length=43,max_length=43,pattern=r"^[A-Za-z0-9_-]+$")]
    confirm: StrictBool
    texts: list[Annotated[StrictStr,Field(min_length=1,max_length=message_history.MAX_TEXT)]] = Field(min_length=1,max_length=chat_ocr.MAX_BUBBLES)


class HistoryReviewedPageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limit: StrictInt = Field(default=20,ge=1,le=100)
    before: StrictInt | None = Field(default=None,ge=1,le=2**63-1)


@app.post("/v1/desktop/chat-history/reviewed/save")
def save_reviewed_history(body:HistoryReviewedSaveRequest,authorization: str | None = Header(default=None)):
    def auth():
        authorize_viewer_session(authorization)
    auth()
    if body.confirm is not True:
        return JSONResponse({"detail":{"code":"history_review_confirmation_required"}},status_code=422,headers=NO_STORE)
    require_legacy_ocr()
    try:
        result=_reviewed_chat.save(authorization,body.ticket,body.texts,auth,_message_history.archive)
    except (message_history.HistoryError,DesktopError,OSError,message_history.sqlite3.Error) as exc:
        return _history_error(exc)
    print("KAKAO_REVIEW_HISTORY receipt",result["mode"],"count",result["saved"],flush=True)
    return JSONResponse(result,headers=NO_STORE)


@app.post("/v1/desktop/chat-history/reviewed/page")
def page_reviewed_history(body:HistoryReviewedPageRequest,authorization: str | None = Header(default=None)):
    # DB-only and self-scoped: never navigate or accept a caller-supplied room.
    authorize_viewer_session(authorization)
    try:
        result=_message_history.archive.page(reviewed_history.owner_name(),body.limit,body.before)
        authorize_viewer_session(authorization)
        return JSONResponse(result,headers=NO_STORE)
    except (message_history.HistoryError,DesktopError,OSError,message_history.sqlite3.Error) as exc:
        return _history_error(exc)


@app.get("/v1/desktop/chat-history/{request_id}")
def received_history_status(request_id: UUID4, authorization: str | None = Header(default=None)):
    authorize_viewer_session(authorization)
    try:
        result=_message_history.archive.status(str(request_id))
        authorize_viewer_session(authorization)
        return JSONResponse(result,headers=NO_STORE)
    except (message_history.HistoryError,OSError,message_history.sqlite3.Error) as exc:
        return _history_error(exc)


class PrepareSelfTest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm_self_chat: StrictBool


class SendSelfTest(PrepareSelfTest):
    ticket: StrictStr = Field(min_length=30, max_length=60)


_self_chat_check = SelfChatCheck()


def authorize_searched_self_chat(authorization):
    authorize_viewer_session(authorization)
    _web_self_room.assert_opened(authorization)


@app.post("/v1/desktop/self-test/prepare")
def prepare_self_test(body: PrepareSelfTest, authorization: str | None = Header(default=None)):
    authorize_viewer_session(authorization)
    if body.confirm_self_chat is not True:
        return JSONResponse({"detail": {"code": "self_chat_confirmation_required"}}, status_code=422, headers=NO_STORE)
    try:
        ticket = _self_chat_check.prepare(authorization, lambda: authorize_searched_self_chat(authorization))
        return JSONResponse({"state": "draft_verified", "ticket": ticket}, headers=NO_STORE)
    except DraftUnconfirmed:
        return JSONResponse({"detail": {"code": "draft_unconfirmed"}}, status_code=409, headers=NO_STORE)
    except (DesktopError, OSError, ValueError):
        return JSONResponse({"detail": {"code": "draft_not_ready"}}, status_code=409, headers=NO_STORE)


@app.post("/v1/desktop/self-test/send")
def send_self_test(body: SendSelfTest, authorization: str | None = Header(default=None)):
    authorize_viewer_session(authorization)
    if body.confirm_self_chat is not True:
        return JSONResponse({"detail": {"code": "self_chat_confirmation_required"}}, status_code=422, headers=NO_STORE)
    try:
        _self_chat_check.send(authorization, body.ticket, lambda: authorize_searched_self_chat(authorization))
        return JSONResponse({"state": "send_dispatched"}, headers=NO_STORE)
    except SendUnconfirmed:
        return JSONResponse({"detail": {"code": "send_unconfirmed"}}, status_code=409, headers=NO_STORE)
    except (DesktopError, OSError, ValueError):
        return JSONResponse({"detail": {"code": "send_blocked"}}, status_code=409, headers=NO_STORE)


_notice_probe_busy = asyncio.Lock()


@app.post("/v1/desktop/notification-previews/probe")
async def probe_notification_previews(authorization: str | None = Header(default=None)):
    await asyncio.to_thread(authorize_viewer_session, authorization)
    if _notice_probe_busy.locked():
        return JSONResponse({"detail":{"code":"notification_probe_busy"}}, status_code=409, headers=NO_STORE)
    async with _notice_probe_busy:
        end = time.monotonic() + 19
        while time.monotonic() < end:
            try:
                def scan():
                    with desktop_transaction(timeout=.15):
                        return notice_archive.probe_native_windows()
                result = await asyncio.to_thread(scan)
            except (DesktopError, OSError, ValueError):
                result = []
            if result:
                await asyncio.to_thread(authorize_viewer_session, authorization)
                return JSONResponse({"state":"observed","profiles":result},headers=NO_STORE)
            await asyncio.sleep(.30)
        await asyncio.to_thread(authorize_viewer_session, authorization)
        return JSONResponse({"state":"not_observed","profiles":[]},headers=NO_STORE)


@app.get("/v1/desktop/notification-previews")
def notification_previews(authorization: str | None = Header(default=None)):
    authorize_viewer_session(authorization)
    config = _notice_config()
    status = {"watch": _notice_watch.status()} if _notice_watch is not None else {}
    collector = _notice_list
    list_enabled = os.environ.get("KAKAO_NOTICE_LIST_ENABLED") == "1"
    status["collector"] = {"state":"paused","reason":OcrDisabled.code,"body_state":"uia_unavailable","stored_new_preview":False}
    if config is None and collector is None and not list_enabled:
        return JSONResponse({"enabled":False,"items":[], **status}, headers=NO_STORE)
    try:
        items = _notice_db.latest(None if collector is not None or list_enabled else config.rooms)
    except (OSError, notice_archive.sqlite3.Error):
        return JSONResponse({"detail":{"code":"notification_archive_unavailable"}}, status_code=503, headers=NO_STORE)
    authorize_viewer_session(authorization)
    return JSONResponse({"enabled":True,"items":items, **status}, headers=NO_STORE)


class SelfRoomPreview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stage: Literal["entry", "result", "visible"]


class SelfRoomEnrollment(SelfRoomPreview):
    name: StrictStr = Field(min_length=1, max_length=120)
    ticket: StrictStr = Field(min_length=32, max_length=32)
    rect: tuple[StrictInt, StrictInt, StrictInt, StrictInt]
    point: tuple[StrictInt, StrictInt]
    clicks: Literal[1, 2]
    confirm: StrictBool


_web_self_room = WebSelfRoom()


@app.post("/v1/desktop/self-room/preview")
def preview_web_self_room(body: SelfRoomPreview, authorization: str | None = Header(default=None)):
    authorize_viewer_session(authorization)
    try:
        ticket, png = _web_self_room.preview(authorization, body.stage, lambda: authorize_viewer_session(authorization))
        return JSONResponse({"ticket": ticket, "png": base64.b64encode(png).decode("ascii")}, headers=NO_STORE)
    except (DesktopError, OSError, ValueError) as exc:
        return _named_chat_error(exc)


@app.post("/v1/desktop/self-room/enroll")
def enroll_web_self_room(body: SelfRoomEnrollment, authorization: str | None = Header(default=None)):
    authorize_viewer_session(authorization)
    if not body.confirm or any(not 0 <= n <= 8192 for n in (*body.rect, *body.point)):
        return JSONResponse({"detail":{"code":"invalid_chat_request"}}, status_code=422, headers=NO_STORE)
    try:
        _web_self_room.enroll(authorization, body, lambda: authorize_viewer_session(authorization))
        return JSONResponse({"state":"enrolled"}, headers=NO_STORE)
    except (DesktopError, OSError, ValueError) as exc:
        return _named_chat_error(exc)


@app.post("/v1/desktop/self-room/open")
def open_web_self_room(authorization: str | None = Header(default=None)):
    authorize_viewer_session(authorization)
    try:
        _web_self_room.open(authorization, lambda: authorize_viewer_session(authorization))
        return JSONResponse({"state":"foreground_verified"}, headers=NO_STORE)
    except (DesktopError, OSError, ValueError) as exc:
        return _named_chat_error(exc)


class InternalSelfChatPrepare(BaseModel):
    model_config = ConfigDict(extra="forbid")
    arm: StrictStr = Field(min_length=32, max_length=64)
    text: StrictStr = Field(min_length=1, max_length=512)


class InternalSelfChatSend(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ticket: StrictStr = Field(min_length=32, max_length=64)
    text: StrictStr = Field(min_length=1, max_length=512)


_internal_self_chat = InternalSelfChat()


def _require_self_chat_loopback(request: Request, authorization: str | None) -> None:
    if request.client is None or request.client.host not in {"127.0.0.1", "::1"}:
        raise HTTPException(404, detail={"code": "not_found"}, headers=NO_STORE)
    authorize(authorization)


class ApiSelfChatRun(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID4


class ApiSelfChatStep(ApiSelfChatRun):
    phase: Literal["chat-tab", "search", "select-room", "send-and-close"]


_api_self_chat_check = ApiSelfChatCheck()


@app.post("/internal/v1/self-chat/step")
def step_api_self_chat(body: ApiSelfChatStep, request: Request, authorization: str | None = Header(default=None)):
    def auth():
        _require_self_chat_loopback(request, authorization)
    auth()
    try:
        result = _api_self_chat_check.step(str(body.request_id), body.phase, auth)
        return JSONResponse(result, headers=NO_STORE)
    except (NamedChatError, DesktopError, OSError, ValueError) as exc:
        return _named_chat_error(exc)



@app.post("/internal/v1/self-chat/run", status_code=202)
def run_api_self_chat(body: ApiSelfChatRun, request: Request, authorization: str | None = Header(default=None)):
    def auth():
        _require_self_chat_loopback(request, authorization)
    auth()
    try:
        return JSONResponse(_api_self_chat_check.run(str(body.request_id), auth), status_code=202, headers=NO_STORE)
    except (NamedChatError, DesktopError, OSError, ValueError) as exc:
        return _named_chat_error(exc)


@app.get("/v1/desktop/api-self-test/status")
def status_api_self_chat(authorization: str | None = Header(default=None)):
    authorize_viewer_session(authorization)
    try:
        state = {**_api_self_chat_check.ledger.latest(),"readiness":_api_self_chat_check.readiness()}
    except (NamedChatError, OSError, notice_archive.sqlite3.Error):
        return JSONResponse({"detail":{"code":"api_self_chat_status_unavailable"}}, status_code=503, headers=NO_STORE)
    authorize_viewer_session(authorization)
    return JSONResponse(state, headers=NO_STORE)


@app.post("/internal/v1/self-chat/prepare")
def prepare_internal_self_chat(body: InternalSelfChatPrepare, request: Request,
                               authorization: str | None = Header(default=None)):
    _require_self_chat_loopback(request, authorization)
    try:
        ticket = _internal_self_chat.prepare(body.arm, body.text)
        return JSONResponse({"state": "draft_verified", "ticket": ticket}, headers=NO_STORE)
    except (DesktopError, OSError, ValueError):
        return JSONResponse({"detail": {"code": "prep_blocked_or_unconfirmed"}}, status_code=409, headers=NO_STORE)


@app.post("/internal/v1/self-chat/send", status_code=202)
def send_internal_self_chat(body: InternalSelfChatSend, request: Request,
                            authorization: str | None = Header(default=None)):
    _require_self_chat_loopback(request, authorization)
    try:
        _internal_self_chat.send(body.ticket, body.text)
        return JSONResponse({"state": "send_dispatched", "delivery_verified": False},
                            status_code=202, headers=NO_STORE)
    except SendUnconfirmed:
        return JSONResponse({"detail": {"code": "send_unconfirmed_do_not_retry"}}, status_code=409, headers=NO_STORE)
    except (DesktopError, OSError, ValueError):
        return JSONResponse({"detail": {"code": "send_blocked"}}, status_code=409, headers=NO_STORE)


class InternalNamedRoom(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: StrictStr = Field(min_length=1, max_length=120)


class InternalNamedPrepare(InternalNamedRoom):
    request_id: UUID4
    text: StrictStr = Field(min_length=1, max_length=512)
    arm: StrictStr = Field(min_length=32, max_length=64)


class InternalNamedSend(InternalNamedRoom):
    request_id: UUID4
    text: StrictStr = Field(min_length=1, max_length=512)
    ticket: StrictStr = Field(min_length=32, max_length=64)


_named_chat = NamedChat(
    ledger=NamedChatLedger(Path("/data/wine/.kakao-named-send-v1.sqlite3")),
    navigate=open_registered_room, assert_unique=assert_unique_room,
    open_closed=ClosedRoomLauncher().open,
)


def _named_chat_error(exc) -> JSONResponse:
    if isinstance(exc, (NamedChatError, RoomTargetError, ClosedRoomError)):
        return JSONResponse({"detail": {"code": exc.code}}, status_code=exc.status, headers=NO_STORE)
    if isinstance(exc, DesktopError) and str(exc) in {"neutral_pointer_unavailable","neutral_pointer_changed",
            "neutral_pointer_unverified","neutral_pointer_unstable","pointer_button_held",
            "navigation_uia_unavailable","navigation_window_changed","navigation_target_unverified",
            "navigation_target_ambiguous","navigation_pointer_unverified","tab_native_context_unverified",
            "tab_native_state_conflict","tab_native_state_changed","tab_native_transition_unconfirmed",
            "chat_view_unverified","search_field_ambiguous","search_field_changed","search_focus_unverified",
            "search_value_mismatch","search_text_unverified","search_query_changed","search_client_changed",
            "search_result_conflict","room_ambiguous","navigation_native_probe_failed",
            "navigation_native_frame_invalid","render_resize_unconfirmed","render_restore_unconfirmed"}:
        return JSONResponse({"detail":{"code":str(exc)}},status_code=409,headers=NO_STORE)
    return JSONResponse({"detail": {"code": "desktop_blocked"}}, status_code=409, headers=NO_STORE)


class WebChatSendRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID4
    name: StrictStr = Field(min_length=1,max_length=120)
    text: RoomMessageText = Field(min_length=1,max_length=512)
    uia_only: bool = False


_web_chat_send = WebChatSend()


@app.post("/v1/desktop/chat-send", status_code=202)
@traced(Step.SEND)
def send_web_named_chat(body: WebChatSendRequest, authorization: str | None = Header(default=None)):
    def auth():
        authorize_viewer_session(authorization)
    with phase(Phase.AUTHORIZE):
        auth()
    try:
        state = _web_chat_send.run(str(body.request_id),body.name,body.text,auth,uia_only=body.uia_only)
        return JSONResponse({"state":state,"delivery_verified":False}, status_code=202, headers=NO_STORE)
    except (NamedChatError, DesktopError, OSError, ValueError) as exc:
        return _named_chat_error(exc)


_chat_steps = ChatSteps(_web_chat_send)
_current_chat = CurrentChat(_web_chat_send)
# Separate from the ordinary draft/send request journal. A restart never
# replays an uncertain test mutation; no room names or draft text persisted.
_draft_qa = DraftQa(AttemptStore(Path("/data/wine/.kakao-draft-qa.sqlite3")))


class DraftQaRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    room: StrictStr = Field(min_length=1, max_length=120)
    number: StrictInt = Field(ge=1, le=100)
    request_id: UUID4
    confirmed: StrictBool


@app.post("/v1/desktop/chat-send/draft-qa")
def run_draft_qa(body: DraftQaRequest, authorization: str | None = Header(default=None), deferred: bool = False):
    """One numeric draft test on the exact already-open foreground; never send."""
    authorize_viewer_session(authorization)
    if body.confirmed is not True or not deferred:
        return JSONResponse({"detail":{"code":"qa_confirmation_and_deferred_required"}},status_code=422,headers=NO_STORE)
    try:
        validate_room_name(body.room)
    except (NamedChatError,ValueError):
        return JSONResponse({"detail":{"code":"qa_invalid_room"}},status_code=422,headers=NO_STORE)
    def work(job_guard):
        # Authorization and the bounded job lease are rechecked by every
        # native guard, including before/after typing and targeted cleanup.
        def authorize():
            job_guard()
            authorize_viewer_session(authorization)
            job_guard()
        def active():
            return _window_switch.active_target(authorization,authorize,
                verified_open=_current_chat.verified_open_focus(),
                invalidate=_uia_diagnostics.invalidate_all)
        backend = LiveBackend(_current_chat,active,_window_switch.recheck_read_only_room,
                              authorize,_uia_diagnostics.invalidate_all)
        authorize()
        result=_draft_qa.cycle(backend,body.room,body.number,str(body.request_id))
        print("KAKAO_DRAFT_QA",result["state"],result.get("reason","none"),
              "uia",result["uia_after"],"ocr",result["ocr"],"cleanup",result["cleanup_verified"],flush=True)
        return JSONResponse(result,headers=NO_STORE)
    return _defer_tab(authorization,True,work)

_open_review = OpenReview(_current_chat)
_strict_direct = StrictDirectSend(_current_chat)


class ChatStepRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["open", "attach", "read", "archive", "draft", "send", "maximize"]
    name: StrictStr | None = Field(default=None,min_length=1,max_length=120)
    text: RoomMessageText | None = Field(default=None,min_length=1,max_length=512)
    ticket: StrictStr | None = Field(default=None,min_length=20,max_length=80)
    request_id: UUID4 | None = None
    uia_only: StrictBool = False
    confirm_read: StrictBool = False


@app.get("/v1/desktop/chat-send/uia-tree")
def inspect_owner_chat_tree(authorization: str | None = Header(default=None)):
    def auth():
        authorize_viewer_session(authorization)
    auth()
    try:
        return JSONResponse(chat_tree.inspect(_web_chat_send.hybrid,auth),headers=NO_STORE)
    except (NamedChatError,RoomTargetError,DesktopError,OSError,ValueError) as exc:
        code=getattr(exc,"code",str(exc))
        if code not in {"self_room_required_for_tree","not_a_chat_window",
                        "accessibility_window_changed","accessibility_geometry_mismatch"}:
            code="chat_tree_unavailable"
        return JSONResponse({"detail":{"code":code}},status_code=409,headers=NO_STORE)


@app.get("/v1/desktop/chat-send/bubble-preview")
def preview_visible_chat_bubbles(authorization: str | None = Header(default=None)):
    def auth():
        authorize_viewer_session(authorization)
    auth()
    try:
        data=bubble_preview.capture(_web_chat_send.hybrid,auth)
        return Response(data,media_type="image/png",headers=NO_STORE)
    except (NamedChatError,RoomTargetError,DesktopError,OSError,ValueError) as exc:
        code=(exc.code if isinstance(exc,(NamedChatError,RoomTargetError,message_history.HistoryError))
              else str(exc))
        allowed={"history_region_unverified","history_region_ambiguous","hybrid_window_unverified",
                 "hybrid_composer_unverified","hybrid_frame_changed","bubble_preview_window_changed",
                 "bubble_preview_too_large","not_a_chat_window","room_render_unconfirmed",
                 "render_window_changed","render_resize_unconfirmed","render_restore_unconfirmed"}
        if code not in allowed:
            code="bubble_preview_unavailable"
        print("KAKAO_BUBBLE_PREVIEW blocked",code,flush=True)
        return JSONResponse({"detail":{"code":code}},status_code=409,headers=NO_STORE)


class VisibleBubbleReadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    room_name: StrictStr = Field(min_length=1,max_length=120)


@app.post("/v1/desktop/chat-send/visible-bubbles")
def read_visible_chat_bubbles(body: VisibleBubbleReadRequest, authorization: str | None = Header(default=None)):
    def auth():
        authorize_viewer_session(authorization)
    auth()
    try:
        return JSONResponse(visible_bubbles.capture(_web_chat_send.hybrid,body.room_name,auth),headers=NO_STORE)
    except (NamedChatError,RoomTargetError,DesktopError,OSError,ValueError) as exc:
        code=getattr(exc,"code",str(exc))
        allowed={"not_a_chat_window","visible_bubbles_room_changed","visible_bubbles_boundary_unverified",
                 "visible_bubbles_region_too_large","visible_bubbles_window_changed","visible_bubbles_frame_changed",
                 "visible_bubbles_native_invalid","visible_bubbles_time_budget"}
        if code not in allowed:
            code="visible_bubbles_unavailable"
        print("KAKAO_VISIBLE_BUBBLES blocked",code,flush=True)
        return JSONResponse({"detail":{"code":code}},status_code=409,headers=NO_STORE)


@app.post("/v1/desktop/chat-send/maximize-active")
def maximize_active_kakao_window(authorization: str | None = Header(default=None)):
    def auth():
        authorize_viewer_session(authorization)
    auth()
    try:
        result=window_maximize.maximize(auth)
        print("KAKAO_WINDOW_MAXIMIZE",result["state"],flush=True)
        return JSONResponse(result,headers=NO_STORE)
    except (NamedChatError,RoomTargetError,DesktopError,OSError,ValueError) as exc:
        return _named_chat_error(exc)


class KakaoWindowModeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["maximize", "restore"]


def _kakao_window_mode(action, authorization):
    def auth():
        authorize_viewer_session(authorization)
    auth()
    try:
        result = window_maximize.display_mode(auth, action)
        return JSONResponse(result, headers=NO_STORE)
    except (NamedChatError, DesktopError, OSError, ValueError) as exc:
        return _named_chat_error(exc)


@app.get("/v1/desktop/chat-send/window-mode")
def get_kakao_window_mode(authorization: str | None = Header(default=None)):
    return _kakao_window_mode(None, authorization)


@app.post("/v1/desktop/chat-send/window-mode")
def change_kakao_window_mode(body: KakaoWindowModeRequest,
                             authorization: str | None = Header(default=None)):
    return _kakao_window_mode(body.action, authorization)


@app.post("/v1/desktop/chat-send/close-active")
def close_active_kakao_window(authorization: str | None = Header(default=None)):
    def auth():
        authorize_viewer_session(authorization)
    auth()
    try:
        return JSONResponse(window_maximize.close_active(auth), headers=NO_STORE)
    except (NamedChatError, DesktopError, OSError, ValueError) as exc:
        return _named_chat_error(exc)


class OpenReviewName(BaseModel):
    model_config=ConfigDict(extra="forbid")
    name: StrictStr = Field(min_length=1,max_length=120)
    ignore_emoji: StrictBool = False


class OpenReviewStartRequest(OpenReviewName):
    existing_only: StrictBool = False


class OpenReviewRetryInputRequest(BaseModel):
    model_config=ConfigDict(extra="forbid")
    name: StrictStr = Field(min_length=1,max_length=120)
    request_id: UUID4


class OpenReviewConfirmRequest(OpenReviewName):
    ticket: StrictStr = Field(min_length=32,max_length=64)
    index: StrictInt = Field(ge=0,lt=6)
    confirmed: StrictBool
    query_confirmed: StrictBool
    direct_only: StrictBool = False
    diagnose_only: StrictBool = False


@app.post("/v1/desktop/chat-send/open-review/start")
def start_open_review(body: OpenReviewStartRequest, authorization: str | None = Header(default=None),deferred:bool=False):
    if deferred:
        return _defer_tab(authorization,not body.existing_only,
                          lambda guard:_start_open_review(body,authorization,guard))
    return _start_open_review(body,authorization)


def _start_open_review(body,authorization,guard=lambda:None):
    def auth():
        guard()
        authorize_viewer_session(authorization)
        guard()
    auth()
    require_legacy_ocr()
    try:
        return JSONResponse(_open_review.start(authorization,body.name,auth,ignore_emoji=body.ignore_emoji,
                                               **({"existing_only":True} if body.existing_only else {})),headers=NO_STORE)
    except (NamedChatError,RoomTargetError,DesktopError,OSError,ValueError) as exc:
        return _named_chat_error(exc)


@app.post("/v1/desktop/chat-send/open-review/retry-input")
def retry_open_review_input(body: OpenReviewRetryInputRequest,authorization: str | None=Header(default=None)):
    def auth():
        authorize_viewer_session(authorization)
    auth()
    require_legacy_ocr()
    try:
        result=_open_review.retry_input(authorization,body.name,str(body.request_id),auth)
        return JSONResponse(result,headers=NO_STORE)
    except (NamedChatError,RoomTargetError,DesktopError,OSError,ValueError) as exc:
        return _named_chat_error(exc)


@app.post("/v1/desktop/chat-send/open-review/confirm")
def confirm_open_review(body: OpenReviewConfirmRequest, authorization: str | None = Header(default=None)):
    def auth():
        authorize_viewer_session(authorization)
    auth()
    require_legacy_ocr()
    try:
        return JSONResponse(_open_review.open(authorization,body.ticket,body.name,body.index,
                                               body.confirmed,body.query_confirmed,auth,ignore_emoji=body.ignore_emoji,
                                               **({"direct_only":True} if body.direct_only else {}),
                                               **({"diagnose_only":True} if body.diagnose_only else {})),headers=NO_STORE)
    except (NamedChatError,RoomTargetError,DesktopError,OSError,ValueError) as exc:
        return _named_chat_error(exc)


class CurrentChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["open", "read", "archive", "draft", "send", "maximize"]
    name: StrictStr | None = Field(default=None, min_length=1, max_length=120)
    text: RoomMessageText | None = Field(default=None, min_length=1, max_length=512)
    request_id: UUID4 | None = None


class PendingRecoveryRequest(BaseModel):
    model_config=ConfigDict(extra="forbid")
    request_id: UUID4
    name: StrictStr=Field(min_length=1,max_length=120)
    text: RoomMessageText=Field(min_length=1,max_length=512)
    confirmed_before_dispatch: StrictBool


@app.post("/v1/desktop/chat-send/recover-pending")
def recover_pending_web_send(body: PendingRecoveryRequest,authorization: str | None=Header(default=None)):
    """Explicit operator-confirmed old-ID fencing; no typing or transmission."""
    def auth():
        authorize_viewer_session(authorization)
    auth()
    try:
        result=_current_chat.recover_pending(str(body.request_id),body.name,body.text,auth,
            viewer=authorization,confirmed_before_dispatch=body.confirmed_before_dispatch)
    except (NamedChatError,DesktopError,OSError,ValueError) as exc:
        response=_named_chat_error(exc)
        print("KAKAO_PENDING_RECOVERY blocked",json.loads(response.body)["detail"]["code"],flush=True)
        return response
    return JSONResponse(result,headers=NO_STORE)


class StrictDirectRequest(BaseModel):
    model_config=ConfigDict(extra="forbid")
    stage: Literal["check","draft","send"]
    name: StrictStr=Field(min_length=1,max_length=120)
    text: RoomMessageText=Field(min_length=1,max_length=512)
    request_id: UUID4
    ticket: StrictStr | None=Field(default=None,pattern=r"^[A-Za-z0-9_-]{32,64}$")


@app.post("/v1/desktop/chat-send/strict-direct")
def strict_direct_send(body: StrictDirectRequest,authorization: str | None=Header(default=None)):
    """Separate explicit stages; never fall back to the generic current-room send."""
    def auth():
        authorize_viewer_session(authorization)
    auth()
    if (body.ticket is None)!=(body.stage=="check"):
        return _named_chat_error(NamedChatError("invalid_chat_request",422))
    try:
        result=_strict_direct.run(body.stage,authorization,body.name,body.text,
                                  str(body.request_id),auth,ticket=body.ticket)
        print("KAKAO_STRICT_DIRECT",body.stage,result["state"],flush=True)
        return JSONResponse(result,headers=NO_STORE)
    except (NamedChatError,RoomTargetError,DesktopError,OSError,ValueError) as exc:
        error=_named_chat_error(exc)
        reason=exc.code if isinstance(exc,NamedChatError) else "desktop_blocked"
        print("KAKAO_STRICT_DIRECT",body.stage,"blocked",reason,flush=True)
        return error


class StrictDirectDiagnosticRequest(BaseModel):
    model_config=ConfigDict(extra="forbid")
    name: StrictStr=Field(min_length=1,max_length=120)


@app.post("/v1/desktop/chat-send/strict-direct/diagnose")
def strict_direct_diagnose(body: StrictDirectDiagnosticRequest,authorization: str | None=Header(default=None)):
    def auth():
        authorize_viewer_session(authorization)
    auth()
    try:
        data=_strict_direct.diagnose_room(body.name,auth)
        print("KAKAO_STRICT_DIRECT diagnose",data,flush=True)
        return JSONResponse(data,headers=NO_STORE)
    except (NamedChatError,RoomTargetError,DesktopError,OSError,ValueError) as exc:
        return _named_chat_error(exc)


from app.handler.app_rooms import AppRooms
from app.handler.favorite_request import FAVORITE_DEADLINE
_favorite_clock=time.monotonic
from app.handler import app_media
from app.handler.app_photos import AppPhotos, MAX_BYTES as PHOTO_LIMIT
_app_rooms = AppRooms(_current_chat)
_app_photos = AppPhotos(_app_rooms,_current_chat)


class AppRoomRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["open", "favorite", "unfavorite", "rebind", "favorite_open_recent", "favorite_open", "favorite_open_auto","favorite_prepare_auto", "favorite_bind_search", "favorite_select_auto","favorite_cleanup_auto","favorite_select_write","favorite_cleanup_write","favorite_confirm_write", "favorite_confirm", "favorite_confirm_visible", "favorite_confirm_existing", "favorite_cancel"]
    id: StrictStr = Field(pattern=r"^[A-Za-z0-9_-]{20,80}$")
    favorite_id: StrictStr|None=Field(default=None,pattern=r"^[A-Za-z0-9_-]{20,80}$")


@app.get("/v1/desktop/chat-send/app-rooms")
def app_recent_rooms(request: Request, authorization: str | None = Header(default=None), foreground_only: bool=False):
    def auth():
        authorize_viewer_session(authorization)
    auth()
    try:
        owner=getattr(request.state,"app_owner",None)
        if not isinstance(owner,str) or not owner:
            raise HTTPException(status_code=401,detail={"code":"app_device_grant_required"})
        return JSONResponse(_app_rooms.list(owner,auth,principal=request.state.app_principal,foreground_only=foreground_only),headers=NO_STORE)
    except (NamedChatError, RoomTargetError, DesktopError, OSError, ValueError) as exc:
        return _named_chat_error(exc)


@app.post("/v1/desktop/chat-send/app-rooms")
def app_room_action(body: AppRoomRequest, request: Request, authorization: str | None = Header(default=None)):
    def auth():
        authorize_viewer_session(authorization)
    auth()
    try:
        owner=getattr(request.state,"app_owner",None)
        if not isinstance(owner,str) or not owner:
            raise HTTPException(status_code=401,detail={"code":"app_device_grant_required"})
        if (body.action in {"rebind","favorite_open_recent","favorite_select_auto","favorite_cleanup_auto","favorite_select_write","favorite_cleanup_write","favorite_confirm_write","favorite_confirm","favorite_confirm_visible","favorite_confirm_existing","favorite_cancel"})!=(body.favorite_id is not None):
            raise NamedChatError("invalid_chat_request",422)
        # The new explicit favorite workflow can move multiple windows. A
        # valid device/session alone does not authorize moving the desktop
        # while another screen/developer lease, send worker or lifecycle
        # operation is active. Repeat this check at each native proof/ACK,
        # not only at HTTP entry.
        if body.action in {"favorite_open_recent","favorite_open","favorite_open_auto","favorite_prepare_auto","favorite_bind_search","favorite_select_auto","favorite_cleanup_auto","favorite_select_write","favorite_cleanup_write","favorite_confirm_write","favorite_confirm","favorite_confirm_visible","favorite_confirm_existing","favorite_cancel"}:
            deadline=_favorite_clock()+FAVORITE_DEADLINE
            def guard():
                if _favorite_clock()>=deadline:
                    raise NamedChatError("app_favorite_deadline")
                _explicit_room_navigation_guard(auth)
            guard()
            return JSONResponse(_app_rooms.action(owner,body.action,body.id,guard,
                                                  principal=request.state.app_principal,
                                                  favorite_id=body.favorite_id,
                                                  refresh_guard=guard),headers=NO_STORE)
        if body.action=="open":
            # A retained recent display receipt may only perform a fresh
            # explicit exact-row open under current navigation permissions.
            def guard():
                _explicit_room_navigation_guard(auth)
            guard()
            return JSONResponse(_app_rooms.action(owner,body.action,body.id,guard,
                                                  principal=request.state.app_principal,
                                                  refresh_guard=guard),headers=NO_STORE)
        return JSONResponse(_app_rooms.action(owner,body.action,body.id,auth,
                                              principal=request.state.app_principal,
                                              favorite_id=body.favorite_id),headers=NO_STORE)
    except (NamedChatError, RoomTargetError, DesktopError, OSError, ValueError) as exc:
        return _named_chat_error(exc)


def _explicit_room_navigation_guard(auth):
    auth()
    if _server_send_flow.busy():
        raise NamedChatError("app_recent_send_pending")
    if privileged_viewers.has_live():
        raise NamedChatError("app_recent_manual_active")
    if lifecycle_busy() or reinstall_in_progress() or restart_pending:
        raise NamedChatError("app_recent_lifecycle_busy")


class AppRoomRefreshRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


@app.post("/v1/desktop-app/rooms/refresh")
def app_refresh_rooms(body: AppRoomRefreshRequest,request: Request,authorization: str|None=Header(default=None)):
    def auth():
        authorize_viewer_session(authorization)
    auth()
    # Browser mutations require the exact app origin (also checked by the
    # app-route middleware); native/localhost use their independent grant.
    def manual_guard():
        _explicit_room_navigation_guard(auth)
    try:
        owner=getattr(request.state,"app_owner",None)
        if not isinstance(owner,str) or not owner:
            raise HTTPException(401,detail={"code":"app_device_grant_required"})
        return JSONResponse(_app_rooms.list(owner,auth,principal=request.state.app_principal,
                            refresh=True,refresh_guard=manual_guard),headers=NO_STORE)
    except (NamedChatError,RoomTargetError,DesktopError,OSError,ValueError) as exc:
        return _named_chat_error(exc)


@app.get("/v1/desktop/chat-send/current-room")
def current_chat_room(authorization: str | None = Header(default=None)):
    """Report the active title and last verified type; never open, read or send."""
    def auth():
        authorize_viewer_session(authorization)
    auth()
    try:
        with desktop_transaction(timeout=.3):
            focus = _current_chat.focus(auth)
            return JSONResponse({"state":"open","room_name":focus.title,**_current_chat.kind_for(focus)},
                                headers=NO_STORE)
    except NamedChatError as exc:
        if exc.code == "not_a_chat_window":
            return JSONResponse({"state": "none"}, headers=NO_STORE)
        return _named_chat_error(exc)
    except (RoomTargetError, DesktopError, OSError, ValueError) as exc:
        return _named_chat_error(exc)


@app.post("/v1/desktop/chat-send/current-action")
def current_chat_action(body: CurrentChatRequest, background: BackgroundTasks,
                        authorization: str | None = Header(default=None),deferred:bool=False):
    if deferred:
        allowed=body.action=="open" and body.text is None and body.request_id is None
        return _defer_tab(authorization,allowed,
                          lambda guard:_current_chat_action(body,BackgroundTasks(),authorization,guard))
    return _current_chat_action(body,background,authorization)


def _current_review_code(exc):
    # Both preview entry points expose only fixed codes, never provider text.
    code=getattr(exc,"code",str(exc))
    if code in {"maximize_target_changed","maximize_target_unverified","window_switch_target_changed",
                "window_switch_source_unverified"}:
        return "self_review_target"
    if code in {"window_geometry_changed","accessibility_window_changed","accessibility_frame_changed"}:
        return "self_review_changed"
    if code in {"window_state_unverified","window_switch_geometry_unverified","accessibility_geometry_mismatch"}:
        return "self_review_geometry_unverified"
    allowed={"invalid_chat_request","self_review_target","self_review_composer","self_review_value",
             "self_review_button","self_review_changed","self_review_ticket","self_review_confirmation",
             "self_review_prior_attempt","self_review_history","self_review_invalid","request_store_unavailable",
             "self_review_out_of_bounds","self_review_restore_unconfirmed","self_review_geometry_unverified",
             "self_review_capture_unavailable"}
    return code if code in allowed else "self_review_unavailable"


def _current_chat_action(body,background,authorization,guard=lambda:None):
    def auth():
        guard()
        authorize_viewer_session(authorization)
        guard()
    auth()
    try:
        action = body.action
        if _privileged_viewer_context.get() is not None and action in {"read","archive"}:
            # The approved manual controls do not include historical
            # persistence or browsing the unrelated stored-message archive.
            raise NamedChatError("privileged_route_not_allowed",403)
        if (body.text is not None) != (action == "draft") or (
                (body.request_id is not None) != (action in {"read", "send"})):
            raise NamedChatError("invalid_chat_request", 422)
        if body.name is not None and action != "open":
            raise NamedChatError("invalid_chat_request", 422)
        if action == "open":
            result = _current_chat.open_named(body.name, auth) if body.name is not None else _current_chat.open_selected(auth)
        elif action == "maximize":
            result = window_maximize.maximize(auth)
        elif action == "draft":
            try:
                result = _current_chat.draft(body.text, auth, viewer=authorization)
            except NamedChatError as exc:
                if exc.code!="current_caret_review_required":
                    raise
                try:
                    result = _current_caret_review.run(authorization,"preview_draft",auth,text=body.text)
                except (NamedChatError,DesktopError,ValueError,OSError) as review_error:
                    code=_current_review_code(review_error)
                    raise NamedChatError(code,422 if code=="invalid_chat_request" else 409) from None
        elif action == "send":
            result = _current_chat.send(str(body.request_id), auth, viewer=authorization)
        else:
            with desktop_transaction(timeout=5):
                if action == "archive":
                    focus = _current_chat.focus(auth)
                    items = _message_history.archive.latest(focus.title, 10)
                    _current_chat.hybrid._guard_room(focus, auth)
                    result = {"state": "archive", "items": items}
                else:
                    require_legacy_ocr()
                    focus = _current_chat.focus_for_work(auth)
                    request_id = str(body.request_id)
                    state, created = _message_history.archive.start(request_id, focus.title)
                    if created:
                        background.add_task(_message_history.sync, request_id, focus.title, auth, focus=focus)
                    result = {"state": state, "request_id": request_id}
        print("KAKAO_CURRENT_CHAT_ACTION", action, result["state"], flush=True)
        return JSONResponse(result, headers=NO_STORE)
    except (NamedChatError, RoomTargetError, DesktopError, OSError, ValueError, message_history.sqlite3.Error) as exc:
        if isinstance(exc, message_history.HistoryError):
            response=_history_error(exc)
        elif isinstance(exc,DesktopError) and str(exc) in {
                "accessibility_geometry_mismatch","accessibility_window_changed","accessibility_frame_changed",
                "self_chat_window_unverified","search_client_changed"}:
            response=_named_chat_error(NamedChatError(str(exc)))
        else:
            response=_named_chat_error(exc)
        # Only fixed, already-sanitized public error codes; no raw exception
        # text, room name, search string or provider contents.
        error_code=json.loads(response.body)["detail"]["code"]
        print("KAKAO_CURRENT_CHAT_ACTION",body.action,"blocked",error_code,flush=True)
        return response


@app.post("/v1/desktop/chat-send/step")
def run_chat_step(body: ChatStepRequest, background: BackgroundTasks,
                  authorization: str | None = Header(default=None)):
    def auth():
        authorize_viewer_session(authorization)
    auth()
    try:
        if body.action=="open" and body.name and not (body.text or body.ticket or body.request_id or body.confirm_read):
            result=_chat_steps.open(authorization,body.name,body.uia_only,auth)
        elif body.action=="attach" and not (body.name or body.text or body.ticket or body.request_id or body.confirm_read):
            result=_chat_steps.attach(authorization,body.uia_only,auth)
        elif body.action=="archive" and body.ticket and not (body.name or body.text or body.request_id or body.confirm_read or body.uia_only):
            room,_=_chat_steps.read_context(authorization,body.ticket,auth)
            items=_message_history.archive.latest(room,10)
            auth()
            result={"state":"archive","items":items}
        elif body.action=="maximize" and body.ticket and not (body.name or body.text or body.request_id or body.confirm_read or body.uia_only):
            _,focus=_chat_steps.read_context(authorization,body.ticket,auth)
            result=window_maximize.maximize(auth,expected=focus)
        elif body.action=="read" and body.ticket and body.request_id and body.confirm_read and not (body.name or body.text or body.uia_only):
            require_legacy_ocr()
            room,focus=_chat_steps.read_context(authorization,body.ticket,auth)
            request_id=str(body.request_id)
            state,created=_message_history.archive.start(request_id,room)
            if created:
                background.add_task(_message_history.sync,request_id,room,auth,focus=focus)
            result={"state":state,"request_id":request_id}
        elif body.action in {"draft","send"} and body.ticket and body.request_id and body.text and not (body.name or body.uia_only or body.confirm_read):
            run=_chat_steps.draft if body.action=="draft" else _chat_steps.send
            result=run(authorization,body.ticket,str(body.request_id),body.text,auth)
        else:
            raise NamedChatError("invalid_chat_request",422)
        print("KAKAO_WEB_CHAT_STEP",body.action,result["state"],flush=True)
        return JSONResponse(result,headers=NO_STORE)
    except (NamedChatError,RoomTargetError,DesktopError,OSError,ValueError,message_history.sqlite3.Error) as exc:
        if isinstance(exc,message_history.HistoryError):
            return _history_error(exc)
        return _named_chat_error(exc)


class NavigationCheckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["chat_tab", "search_button", "query_self"]
    visual_ticket: StrictStr | None = Field(default=None,min_length=20,max_length=80)


@app.post("/v1/desktop/chat-send/navigation")
def check_accessibility_navigation(body: NavigationCheckRequest,
                                   authorization: str | None = Header(default=None),deferred:bool=False):
    """Fixed public-menu operations only; no target coordinates, rooms or messages."""
    if deferred:
        return _defer_tab(authorization,body.action=="chat_tab" and body.visual_ticket is None,
                          lambda guard:_check_accessibility_navigation(body,authorization,guard))
    return _check_accessibility_navigation(body,authorization)


def _check_accessibility_navigation(body,authorization,guard=lambda:None):
    def auth():
        guard()
        authorize_viewer_session(authorization)
        guard()
    auth()
    try:
        if body.visual_ticket is not None and body.action!="query_self":
            return JSONResponse({"detail":{"code":"visual_ticket_invalid"}}, status_code=422, headers=NO_STORE)
        result = uia_navigation.navigate_uia(body.action, auth, visual_ticket=body.visual_ticket, authorization=authorization)
        print("KAKAO_UIA_NAVIGATION", result, flush=True)
        return JSONResponse(result, headers=NO_STORE)
    except (DesktopError, NamedChatError, ValueError, OSError) as exc:
        allowed={"navigation_native_probe_failed","navigation_native_frame_invalid","tab_target_unverified","pointer_button_held","tab_retry_attempt_limit","chat_view_unverified","navigation_target_unverified","navigation_pointer_unverified","navigation_window_changed","navigation_frame_changed","self_search_not_configured","search_empty_unverified","accessibility_frame_changed","accessibility_geometry_mismatch","accessibility_window_changed","visual_ticket_invalid","neutral_pointer_unavailable","neutral_pointer_changed","neutral_pointer_unverified","neutral_pointer_unstable","pointer_button_held","tab_native_state_conflict","tab_native_context_unverified","tab_native_state_changed","tab_native_transition_unconfirmed","search_value_mismatch","search_text_unverified","search_query_changed","search_client_changed","search_result_conflict","room_ambiguous","search_field_ambiguous","search_field_changed","search_focus_unverified","navigation_uia_unavailable","navigation_target_ambiguous","render_resize_unconfirmed","render_restore_unconfirmed"}
        code=getattr(exc,"code",str(exc)) if getattr(exc,"code",str(exc)) in allowed else "navigation_unavailable"
        print("KAKAO_UIA_NAVIGATION rejected", body.action, code, flush=True)
        return JSONResponse({"detail":{"code":code}}, status_code=409, headers=NO_STORE)


_live_search=LiveSearchCheck()


class LiveSearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stage: Literal["tab","query","results","motion","motion_x11","ascii_x11","ascii_focus_x11",
                   "ascii_append_x11","ascii_focus_append_x11","title_scan","keyboard_friends","keyboard_chats"]
    tab_ticket: StrictStr | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{20,80}$")
    query_ticket: StrictStr | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{20,80}$")
    query: StrictStr | None = Field(default=None,min_length=1,max_length=32)
    request_id: UUID4 | None = None
    expected_kind: Literal["direct","group"] | None = None


@app.post("/v1/desktop/chat-send/live-search")
def live_search_check(body: LiveSearchRequest,authorization: str | None=Header(default=None),deferred:bool=False):
    """Run one explicit LIVE-03 stage; never open a room or read/send messages."""
    if deferred:
        return _defer_tab(authorization,body.stage=="tab" and body.model_fields_set=={"stage"},
                          lambda guard:_live_search_check(body,authorization,guard))
    return _live_search_check(body,authorization)


def _live_search_check(body,authorization,guard=lambda:None):
    def auth():
        guard()
        authorize_viewer_session(authorization)
        guard()
    auth()
    present=body.model_fields_set-{"stage"}
    required={"tab":set(),"query":{"tab_ticket","query","request_id"},
              "results":{"tab_ticket","query_ticket"},"title_scan":{"tab_ticket","query"},
              "keyboard_friends":{"request_id"},"keyboard_chats":{"request_id"}}.get(
                  body.stage,{"tab_ticket","request_id"})
    allowed=required|({"expected_kind"} if body.stage=="results" else set())
    if (not required<=present<=allowed or any(getattr(body,k) is None for k in present) or
            body.query is not None and (not body.query.isprintable() or not body.query.strip())):
        return JSONResponse({"detail":{"code":"invalid_live_search_request"}},status_code=422,headers=NO_STORE)
    try:
        result=_live_search.run_uia(body.stage,authorization,auth,tab=body.tab_ticket,query=body.query,
                                request=str(body.request_id) if body.request_id else None,
                                result=body.query_ticket,kind=body.expected_kind)
    except (DesktopError,OSError,ValueError) as exc:
        code=(exc.reason if isinstance(exc,LiveSearchError) else
              str(exc) if str(exc) in {"search_client_changed","accessibility_frame_changed",
                                     "accessibility_window_changed","accessibility_geometry_mismatch"} else
              "live_search_unavailable")
        reason={"code":code,"action_attempted":getattr(exc,"attempted",False)}
        focus=getattr(exc,"focus",None)
        if focus:
            reason["focus"]=focus
        tab_trace=getattr(exc,"tab_trace",None)
        if tab_trace:
            reason["tab_trace"]=tab_trace
        query_steps=getattr(exc,"query_steps",None)
        if query_steps:
            reason["query_steps"]=query_steps
        keyboard_preflight=getattr(exc,"keyboard_preflight",None)
        if keyboard_preflight is not None:
            reason["keyboard_preflight"]=keyboard_preflight
        print("KAKAO_LIVE_SEARCH",body.stage,reason,flush=True)
        return JSONResponse({"detail":reason},status_code=409,headers=NO_STORE)
    # Anonymous QA receipt. Only the authenticated response receives tickets.
    print("KAKAO_LIVE_SEARCH",body.stage,{k:v for k,v in result.items() if not k.endswith("_ticket")},flush=True)
    return JSONResponse(result,headers=NO_STORE)


class UiaSearchCountRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: StrictStr = Field(min_length=1,max_length=120)
    observe_only: StrictBool = False


@app.post("/v1/desktop/chat-send/search-count")
def check_uia_search_count(body: UiaSearchCountRequest, authorization: str | None = Header(default=None),
                           deferred: bool=False):
    """Search only (or inspect the current list); never open a room or send."""
    if deferred:
        return _defer_tab(authorization,not body.observe_only,
                          lambda guard:_check_uia_search_count(body,authorization,guard,summary_only=True))
    return _check_uia_search_count(body,authorization)


def _check_uia_search_count(body,authorization,guard=lambda:None,*,summary_only=False):
    def auth():
        guard()
        authorize_viewer_session(authorization)
        guard()
    auth()
    if not body.query.isprintable() or not body.query.strip():
        return JSONResponse({"detail":{"code":"invalid_search_query"}},status_code=422,headers=NO_STORE)
    stage="acquire"
    mode="observe" if body.observe_only else "search"
    try:
        with desktop_transaction(timeout=5):
            hybrid=_web_chat_send.hybrid
            if body.observe_only:
                stage="result_read"
                data=hybrid.observe_search_uia(body.query,authorize=auth)
                query_verified=False
                query_evidence="not_rechecked"
                render_state="not_rechecked"
            else:
                stage="query"
                shell,data,query_verified=hybrid.prepare_search_uia(body.query,authorize=auth,observe_render=True)
                query_evidence=("fresh_uia_filtered_results" if data.get("_query_list_proof") is not None else
                                "active_window_uia_or_native_value" if query_verified else "unconfirmed")
                stage="result_read"
                # A subsequent Name read may replace the UIA data dict. Keep
                # the earlier same-Edit render receipt independent of that read.
                render_state=data.get("_search_render_state","capture_unavailable")
                if "_open_result_names" not in data:
                    data=hybrid._read_open_result_names(shell,data,body.query,auth,native_only=True)
            # An absent provider result is not a complete list containing zero matches.
            candidates=candidate_result_rows(data)
            names=data.get("_open_result_names")
            full_match_ids=[]
            prefix_only_ids=[]
            unknown=0
            for row in candidates:
                rid,flags=row[0],row[10]
                named=names.get(tuple(row[1:6])) if names is not None else None
                if named=="exact" or flags&65536 and named is None:
                    full_match_ids.append(rid)
                else:
                    if named!="different" or flags&65536:
                        unknown+=1
                    if flags&2048: prefix_only_ids.append(rid)
            count=len(candidates)
            state=("names_unavailable" if names is None and not full_match_ids else
                   "no_visible_rows" if not count else
                   "incomplete_names" if unknown else
                   "exact_matches" if full_match_ids else "no_exact_match")
            auth()
            result={"count":count,"candidate_rows":count,"query_uia_verified":query_verified,"query_evidence":query_evidence,
                    "full_match_ids":full_match_ids,"candidate_only_ids":prefix_only_ids,"unknown_name_count":unknown,
                    "result_state":state,"query_render_state":render_state,
                    "query_render_text_verified":False}
            if not (body.observe_only or summary_only):
                result["tree"]={k:data[k] for k in ("bounds","total","rows","name_evidence") if k in data}
            print("KAKAO_UIA_SEARCH_COUNT",mode,stage,state,"rows",count,"exact",len(full_match_ids),
                  "unknown",unknown,"query_evidence",query_evidence,"query_render_state",render_state,flush=True)
            return JSONResponse(result,headers=NO_STORE)
    except (NamedChatError,DesktopError,OSError,ValueError) as exc:
        response=_named_chat_error(exc)
        code=json.loads(response.body)["detail"]["code"]
        print("KAKAO_UIA_SEARCH_COUNT",mode,stage,"failed",code,flush=True)
        return JSONResponse({"detail":{"code":code,"search_stage":stage}},status_code=response.status_code,headers=NO_STORE)


_uia_self=HybridSelf()


class HybridSelfRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["open","preview_draft","draft","preview_send","send"]
    ticket: StrictStr | None = Field(default=None,min_length=20,max_length=80)
    request_id: UUID4 | None = None


@app.post("/v1/desktop/chat-send/hybrid-self")
def hybrid_self_test(body: HybridSelfRequest, authorization: str | None = Header(default=None)):
    def auth():
        authorize_viewer_session(authorization)
    auth()
    try:
        if body.action=="open" and body.ticket:
            result=_uia_self.open(authorization,body.ticket,auth)
        elif body.action in {"preview_draft","preview_send"} and body.ticket is None:
            result=_uia_self.preview_composer(authorization,auth,body.action.removeprefix("preview_"))
        elif body.action=="draft" and body.ticket:
            result=_uia_self.draft(authorization,body.ticket,auth)
        elif body.action=="send" and body.ticket and body.request_id:
            result=_uia_self.send(authorization,body.ticket,str(body.request_id),auth)
        else:
            return JSONResponse({"detail":{"code":"invalid_self_stage"}},status_code=422,headers=NO_STORE)
        print("KAKAO_UIA_SELF",body.action,result.get("state","preview"),flush=True)
        return JSONResponse(result,headers=NO_STORE)
    except (DesktopError,ValueError,OSError) as exc:
        code=str(exc)
        if code not in {"self_ticket_invalid","self_result_unverified","close_existing_self_room",
                        "self_window_unverified","self_open_proof_required","self_composer_unverified",
                        "self_composer_changed","self_composer_not_empty","self_composer_empty",
                        "self_draft_already_attempted","self_draft_proof_required","self_not_configured"}:
            code="self_operation_unavailable"
        print("KAKAO_UIA_SELF rejected",body.action,code,flush=True)
        return JSONResponse({"detail":{"code":code}},status_code=409,headers=NO_STORE)


from app.selftest.caret_review import ReviewedSelfCaret

_self_caret_review=ReviewedSelfCaret(_current_chat)
_heart_caret_review=ReviewedSelfCaret(_current_chat,target="heart")


class SelfCaretReviewRequest(BaseModel):
    model_config=ConfigDict(extra="forbid")
    action: Literal["preview_draft","draft","preview_send","send","preview_reconcile","reconcile"]
    ticket: StrictStr | None=Field(default=None,pattern=r"^[A-Za-z0-9_-]{20,80}$")
    confirmed: StrictBool | None=None
    request_id: UUID4 | None=None
    target: Literal["heart"] | None=None
    identity_confirmed: StrictBool | None=None
    history_confirmed: StrictBool | None=None


@app.post("/v1/desktop/chat-send/self-caret-review")
def self_caret_review(body: SelfCaretReviewRequest, authorization: str | None=Header(default=None)):
    """Explicit review for the configured self room or the fixed heart test only."""
    def auth():
        authorize_viewer_session(authorization)
    auth()
    try:
        heart=body.target=="heart"
        service=_heart_caret_review if heart else _self_caret_review
        target_fields={"target"} if heart else set()
        if body.action.startswith("preview_"):
            if body.model_fields_set!={"action"} | target_fields:
                return JSONResponse({"detail":{"code":"invalid_self_review_stage"}},status_code=422,headers=NO_STORE)
            if body.action=="preview_reconcile":
                result=service.preview_reconcile(authorization,auth)
            else:
                result=service.preview(authorization,body.action.removeprefix("preview_"),auth)
        else:
            expected={"action","ticket","confirmed"} | target_fields | ({"request_id"} if body.action=="send" else set())
            kwargs={"confirmed":True}
            if heart:
                expected.add("identity_confirmed")
                if body.identity_confirmed is not True:
                    return JSONResponse({"detail":{"code":"invalid_self_review_stage"}},status_code=422,headers=NO_STORE)
                kwargs["identity_confirmed"]=True
                if body.action=="send":
                    if "history_confirmed" in body.model_fields_set:
                        expected.add("history_confirmed")
                        if body.history_confirmed is not True:
                            return JSONResponse({"detail":{"code":"invalid_self_review_stage"}},status_code=422,headers=NO_STORE)
                    kwargs["history_confirmed"]=body.history_confirmed is True
            if body.model_fields_set!=expected or not body.ticket or body.confirmed is not True or (body.action=="send" and body.request_id is None):
                return JSONResponse({"detail":{"code":"invalid_self_review_stage"}},status_code=422,headers=NO_STORE)
            if body.action=="draft":
                result=service.draft(authorization,body.ticket,auth,**kwargs)
            elif body.action=="reconcile":
                result=service.reconcile(authorization,body.ticket,auth,**kwargs)
            else:
                result=service.send(authorization,body.ticket,str(body.request_id),auth,**kwargs)
        return JSONResponse({**result,"target":"heart"} if heart else result,headers=NO_STORE)
    except (DesktopError,NamedChatError,ValueError,OSError) as exc:
        code=str(exc)
        allowed={
            "self_not_configured","self_window_unverified","self_composer_unverified",
            "self_composer_changed","self_composer_not_empty","self_composer_empty",
            "self_ticket_invalid","self_draft_already_attempted","self_draft_proof_required",
            "send_history_text_unverified","strict_direct_previous_send_unknown",
            "current_send_button_unverified","invalid_self_review_stage",
            "self_review_target","self_review_composer","self_review_value","self_review_button",
            "self_review_changed","self_review_ticket","self_review_confirmation",
            "self_review_prior_attempt","self_review_history","self_review_invalid",
            "self_review_identity","self_review_room_kind","self_review_history_confirmation",
            "self_review_reconcile_unavailable","self_review_reconcile_changed","self_review_reconcile_missing",
            "self_review_reconcile_ambiguous","self_review_reconcile_history","self_review_reconcile_record",
        }
        return JSONResponse({"detail":{"code":code if code in allowed else "self_review_unavailable"}},status_code=409,headers=NO_STORE)


from app.handler.current_caret_review import CurrentCaretReview

_current_caret_review = CurrentCaretReview(_current_chat)


class CurrentCaretReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["preview_draft","draft","preview_send","send"]
    text: StrictStr | None = Field(default=None,min_length=1,max_length=512)
    ticket: StrictStr | None = Field(default=None,pattern=r"^[A-Za-z0-9_-]{20,80}$")
    confirmed: StrictBool | None = None
    identity_confirmed: StrictBool | None = None
    history_confirmed: StrictBool | None = None
    request_id: UUID4 | None = None


@app.post("/v1/desktop/chat-send/current-caret-review")
def current_caret_review(body: CurrentCaretReviewRequest, authorization: str | None=Header(default=None),
                         deferred: bool=False):
    """Use the same reviewed caret path for arbitrary user-entered text.

    Preview is read-only. An opaque, single-use ticket binds text and active
    room to the confirmed screenshot; neither action accepts replacement text.
    """
    authorize_viewer_session(authorization)
    fields=body.model_fields_set
    expected={
        "preview_draft":{"action","text"},
        "draft":{"action","ticket","confirmed","identity_confirmed"},
        "preview_send":{"action"},
        "send":{"action","ticket","confirmed","identity_confirmed","request_id"},
    }[body.action]
    if body.action=="send" and body.history_confirmed is True:
        expected=expected|{"history_confirmed"}
    if fields!=expected or any(getattr(body,k) is None for k in fields) or (
        body.action in {"draft","send"} and (body.confirmed is not True or body.identity_confirmed is not True)
    ):
        return JSONResponse({"detail":{"code":"invalid_chat_request"}},status_code=422,headers=NO_STORE)
    # Confirming one draft may need more than the gateway's 30s request
    # budget even before any keys. Poll a single session-bound job; do not
    # permit send or preview to be queued through this new route.
    if deferred:
        return _defer_tab(authorization,body.action=="draft",
                          lambda guard:_run_current_caret_review(body,authorization,guard))
    return _run_current_caret_review(body,authorization)


def _run_current_caret_review(body,authorization,guard=lambda:None):
    def auth():
        guard()
        authorize_viewer_session(authorization)
        guard()
    auth()
    try:
        result=_current_caret_review.run(authorization,body.action,auth,text=body.text,
            ticket=body.ticket,request_id=str(body.request_id) if body.request_id else None,
            history_confirmed=body.history_confirmed is True)
        return JSONResponse(result,headers=NO_STORE)
    except (NamedChatError,DesktopError,ValueError,OSError) as exc:
        code=_current_review_code(exc)
        print("KAKAO_CURRENT_CARET",body.action,"blocked",code,flush=True)
        return JSONResponse({"detail":{"code":code}},status_code=422 if code=="invalid_chat_request" else 409,headers=NO_STORE)


_hybrid_review=HybridReview(_web_chat_send)


class HybridReviewRequest(BaseModel):
    model_config=ConfigDict(extra="forbid")
    action: Literal["start","open","draft","existing","send"]
    request_id: UUID4 | None = None
    name: StrictStr | None = Field(default=None,min_length=1,max_length=120)
    text: StrictStr | None = Field(default=None,min_length=1,max_length=512)
    ticket: StrictStr | None = Field(default=None,min_length=20,max_length=80)
    index: int | None = Field(default=None,ge=0,le=11)


@app.post("/v1/desktop/chat-send/review")
def review_hybrid_named_chat(body: HybridReviewRequest, authorization: str | None = Header(default=None)):
    def auth():
        authorize_viewer_session(authorization)
    auth()
    require_legacy_ocr()
    try:
        if body.action=="start" and body.request_id and body.name and body.text and not body.ticket:
            result=_hybrid_review.start(authorization,str(body.request_id),body.name,body.text,auth)
        elif body.action=="open" and body.ticket and body.index is not None:
            result=_hybrid_review.open(authorization,body.ticket,body.index,auth)
        elif body.action=="draft" and body.ticket:
            result=_hybrid_review.draft(authorization,body.ticket,auth)
        elif body.action=="existing" and body.ticket:
            result=_hybrid_review.existing(authorization,body.ticket,auth)
        elif body.action=="send" and body.ticket:
            result=_hybrid_review.send(authorization,body.ticket,auth)
        else:
            raise NamedChatError("invalid_chat_request",422)
        print("KAKAO_HYBRID_REVIEW",body.action,result.get("state"),flush=True)
        return JSONResponse(result,headers=NO_STORE)
    except (NamedChatError,DesktopError,OSError,ValueError) as exc:
        return _named_chat_error(exc)


@app.get("/v1/desktop/chat-send/{request_id}")
def status_web_named_chat(request_id: UUID4, authorization: str | None = Header(default=None)):
    authorize_viewer_session(authorization)
    try:
        # A prepared row must not be reported as terminal while a live
        # sender still owns the desktop transaction and can reserve Invoke.
        with desktop_transaction(timeout=3):
            authorize_viewer_session(authorization)
            state = _web_chat_send.status(str(request_id))
    except (NamedChatError,DesktopError,OSError,ValueError) as exc:
        return _named_chat_error(exc)
    return JSONResponse({"state":state,"delivery_verified":False},headers=NO_STORE)


@app.post("/internal/v1/chat/open")
def open_internal_named_chat(body: InternalNamedRoom, request: Request,
                             authorization: str | None = Header(default=None)):
    _require_self_chat_loopback(request, authorization)
    try:
        _named_chat.open(body.name)
        return JSONResponse({"state": "foreground_verified"}, headers=NO_STORE)
    except (NamedChatError, RoomTargetError, DesktopError, OSError, ValueError) as exc:
        return _named_chat_error(exc)


@app.post("/internal/v1/chat/prepare")
def prepare_internal_named_chat(body: InternalNamedPrepare, request: Request,
                                authorization: str | None = Header(default=None)):
    _require_self_chat_loopback(request, authorization)
    try:
        ticket = _named_chat.prepare(str(body.request_id), body.name, body.text, body.arm)
        return JSONResponse({"state": "draft_verified", "ticket": ticket}, headers=NO_STORE)
    except (NamedChatError, RoomTargetError, DesktopError, OSError, ValueError) as exc:
        return _named_chat_error(exc)


@app.post("/internal/v1/chat/send")
def send_internal_named_chat(body: InternalNamedSend, request: Request,
                             authorization: str | None = Header(default=None)):
    _require_self_chat_loopback(request, authorization)
    try:
        state = _named_chat.send(str(body.request_id), body.name, body.text, body.ticket)
        code = 202 if state in {"dispatched_unconfirmed", "dispatch_unknown"} else 409
        return JSONResponse({"state": state, "delivery_verified": False}, status_code=code, headers=NO_STORE)
    except (NamedChatError, RoomTargetError, DesktopError, OSError, ValueError) as exc:
        return _named_chat_error(exc)


@app.get("/internal/v1/chat/requests/{request_id}")
def status_internal_named_chat(request_id: UUID4, request: Request,
                               authorization: str | None = Header(default=None)):
    _require_self_chat_loopback(request, authorization)
    try:
        state = _named_chat.status(str(request_id))
        return JSONResponse({"state": state, "delivery_verified": False}, headers=NO_STORE)
    except (NamedChatError, RoomTargetError, DesktopError, OSError, ValueError) as exc:
        return _named_chat_error(exc)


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
    require_legacy_ocr()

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


def _wine_mono_install_action() -> dict[str, object]:
    require_legacy_ocr()
    progress = install_progress()
    if not progress["wine_mono_action_available"]:
        raise HTTPException(status_code=409, detail={"code": "wrong_installation_step", **progress})

    try:
        result = click_wine_mono_install()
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
        "click_dispatched": result["click_dispatched"],
        "transition_verified": result["transition_verified"],
        "installation": install_progress(),
    }


@app.post("/v1/install/advance")
def advance_kakao_installer(authorization: str | None = Header(default=None)) -> dict[str, object]:
    """Advance one recognized KakaoTalk installer dialog."""
    authorize(authorization)
    require_legacy_ocr()
    progress = install_progress()
    if progress["stage"] != "kakao_installation":
        raise HTTPException(status_code=409, detail={"code": "wrong_installation_step", **progress})
    try:
        result = advance_installer()
    except InstallerFlowError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "installer_step_not_advanced",
                "message": str(exc),
                "click_dispatched": exc.click_dispatched,
                **progress,
            },
        ) from exc
    except DesktopError as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "installer_step_not_advanced", "message": str(exc), "click_dispatched": False, **progress},
        ) from exc
    return {**result, "installation": install_progress()}


@app.post("/v1/install/confirm-kakao-warning")
def confirm_kakao_setup_warning_step(authorization: str | None = Header(default=None)) -> dict[str, object]:
    """Click OK only on KakaoTalk's recognized current-user warning dialog."""
    authorize(authorization)
    require_legacy_ocr()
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
    # The legacy raw transport is retired; only the registered gateway's
    # new authenticated viewer bridge may reach the Viewer Function.
    await websocket.close(code=1008)


@app.websocket("/viewer/websockify")
async def desktop_viewer_websocket(websocket: WebSocket) -> None:
    await relay_viewer(websocket)


if PUBLIC_API_PREFIX:
    app.add_api_websocket_route(
        f"{PUBLIC_API_PREFIX}/viewer/websockify",
        relay_viewer,
        name="desktop-viewer-websocket-prefixed",
    )


def _native_login(mode: str, *, expected_xid: int, account: str | None = None,
                  value: str | None = None) -> int:
    """Native UIA status/verification and direct login keys, never argv secrets."""
    direct=mode in {"direct_login_account","direct_login_password"}
    if direct:
        if (account is not None or not isinstance(value,str) or not value or len(value)>256 or
                any(ord(ch)<32 or ord(ch)==127 for ch in value)):
            raise DesktopError("kakao_login_input_failed")
        payload=value.encode("utf-8")
    else:
        if value is not None or (account is not None and mode!="login_verify_account"):
            raise DesktopError("kakao_login_input_failed")
        payload=None if account is None else (account+"\n").encode("utf-8")
    try:
        _run("wine", "/opt/kakao/kakao-accessibility.exe", mode, "가",
             timeout=12 if direct else 8, expected_xid=expected_xid,input_bytes=payload)
    except DesktopCommandError as exc:
        # These modes are static literals; command output and input are never logged.
        print("KAKAO_LOGIN_UIA", {"stage": mode, "kind": exc.kind,
                                 "returncode": exc.returncode}, flush=True)
        if exc.returncode in {50, 51, 52, 53, 54, 55} or (direct and exc.returncode in range(90,100)):
            return exc.returncode
        raise
    return 0


@app.get("/v1/session")
def session() -> dict[str, object]:
    # A running process does not prove that the user is signed in.
    return {"runtime": runtime_state(), "installation": install_progress(), "login": "unknown"}


_login_steps = LoginSteps(lambda:DesktopControl(),lambda *args,**kwargs:_native_login(*args,**kwargs))


class LoginStepRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["account", "password", "submit"]
    username: StrictStr | None = Field(default=None,min_length=1,max_length=254)
    password: StrictStr | None = Field(default=None,min_length=1,max_length=256)
    ticket: StrictStr | None = Field(default=None,min_length=20,max_length=80)


def run_login_step(body: LoginStepRequest, authorization: str | None = Header(default=None)):
    def auth():
        authorize_viewer_session(authorization)
    auth()
    valid=(body.action=="account" and body.username and not (body.ticket or body.password) or
           body.action=="password" and body.ticket and body.password and not body.username or
           body.action=="submit" and body.ticket and body.username and not body.password)
    if not valid:
        return JSONResponse({"detail":{"code":"invalid_login_fields"}},status_code=422,headers=NO_STORE)
    try:
        result=_login_steps.run(body.action,authorization,auth,ticket=body.ticket,
                                account=body.username,password=body.password)
    except NamedChatError as exc:
        print("KAKAO_WEB_LOGIN_STEP",body.action,exc.code,flush=True)
        return _named_chat_error(exc)
    except (DesktopError,ValueError,OSError):
        return JSONResponse({"detail":{"code":"kakao_login_input_failed"}},status_code=503,headers=NO_STORE)
    print("KAKAO_WEB_LOGIN_STEP",body.action,result["state"],flush=True)
    return JSONResponse(result,headers=NO_STORE)


@traced(Step.LOGIN)
def login(
    body: KakaoLoginRequest,
    authorization: str | None = Header(default=None),
) -> dict[str, object]:
    """Submit Kakao credentials to the visible login form without persisting them."""
    try:
        with phase(Phase.AUTHORIZE):
            authorize_viewer_session(authorization)
    except HTTPException:
        emit(Step.LOGIN, Event.AUTH_REJECTED)
        raise
    emit(Step.LOGIN, Event.STARTED)
    username, password = body.username.strip(), body.password
    if (not username or len(username) > 254 or not password or len(password) > 256 or
            any(ord(ch) < 32 or ord(ch) == 127 for ch in username + password)):
        emit(Step.LOGIN, Event.INVALID_INPUT)
        raise HTTPException(status_code=400, detail={"code": "invalid_login_fields"})

    control = DesktopControl()
    try:
        with desktop_transaction(timeout=45.0):
            with phase(Phase.VERIFY_LOGIN_FORM):
                window = control.active_window()
                if window.get("title") not in {"KakaoTalk", "카카오톡"}:
                    emit(Step.LOGIN, Event.WINDOW_REJECTED)
                    raise HTTPException(status_code=409, detail={"code":"kakao_login_window_not_active"})
                emit(Step.LOGIN, Event.WINDOW_VERIFIED)

                probe = LoginProbe(control, window, _native_login,
                                   lambda: authorize_viewer_session(authorization))
                guarded = probe.run
                if guarded("login_form"):
                    emit(Step.LOGIN, Event.FIELDS_UNVERIFIED)
                    raise HTTPException(status_code=409, detail={"code":"kakao_login_fields_not_detected"})

            def enter(value: str, mode: str, step: Event):
                result=probe.enter(mode,value,before_dispatch=lambda:emit(Step.LOGIN,step))
                if result:
                    code=("kakao_login_account_unverified" if mode=="account" and result==52 else
                          "kakao_login_focus_unverified" if result in {50,51,54,55} else
                          "kakao_login_input_failed")
                    raise HTTPException(status_code=409,detail={"code":code})

            with phase(Phase.ENTER_ACCOUNT):
                enter(username,"account",Event.ACCOUNT_INPUT_REQUESTED)
            with phase(Phase.ENTER_PASSWORD):
                enter(password,"password",Event.PASSWORD_INPUT_REQUESTED)
            with phase(Phase.LOGIN_BUTTON):
                if guarded("login_check_password") or guarded("login_submit"):
                    raise HTTPException(status_code=409, detail={"code":"kakao_login_submit_unverified"})
                emit(Step.LOGIN, Event.BUTTON_DISPATCHED)
                conclude(Outcome.LOGIN_SUBMITTED)

            # Do not assume authentication succeeded just because Invoke returned.
            # Observe only the owned foreground app and never return its raw text.
            for _ in range(3):
                try:
                    if guarded("login_status") == 53:
                        raise HTTPException(status_code=422, detail={"code":"kakao_credentials_rejected"})
                except DesktopError:
                    break
                time.sleep(0.35)
    except DesktopError:
        emit(Step.LOGIN, Event.INPUT_FAILED)
        raise HTTPException(status_code=503, detail={"code":"kakao_login_input_failed"}) from None

    return {
        "submitted": True,
        "button_name": "로그인",
        "state": "submitted_unconfirmed",
        "message": "로그인 버튼을 눌렀지만 결과는 확인되지 않았습니다. 카카오톡 화면에서 확인하세요.",
    }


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


# Native Qt surface. No generic viewer credential is returned to an app.
# The regular web API retains its independent viewer authorization policy.
from uuid import UUID, uuid5
from app.handler.visual_composer import _digest as _app_text_digest


class AppEnrollmentRequest(BaseModel):
    model_config=ConfigDict(extra="forbid")
    code: StrictStr=Field(min_length=1,max_length=64)


class AppSessionRequest(BaseModel):
    model_config=ConfigDict(extra="forbid")


def _favorite_scope_id(device_id: str) -> str:
    # A storage namespace only: domain-separated from the random device
    # identifier, not from a credential. Never accepted for authorization.
    return hashlib.sha256(b"kakao-browser-local-favorites-v1\0"+device_id.encode("ascii")).hexdigest()


class AppFavoriteMigrationItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: StrictStr = Field(pattern=r"^[A-Za-z0-9_-]{20,80}$")
    name: StrictStr = Field(min_length=1,max_length=120)
    kind: Literal["unknown","one_to_one","group","self"]


class AppFavoriteMigrationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope_id: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")
    items: list[AppFavoriteMigrationItem] = Field(max_length=20)


@app.get("/v1/desktop-app/favorites")
def list_saved_app_favorites(request: Request,authorization: str | None=Header(default=None)):
    """Read only the registered user's shared saved preferences.

    No desktop transaction or native UIA, focus, room selection, recent
    snapshot, ticket, preview, input, send or screen grant. The durable
    favorite IDs are preferences, not verified currently visible rooms.
    """
    authorize_viewer_session(authorization)
    principal=request.state.app_principal
    records=device_registry.list_favorites(principal)
    authorize_viewer_session(authorization)
    favorites=[{"id":record["id"],"favorite_id":record["id"],"name":record["name"],
                "label":record["name"],"kind":record["kind"],"favorite":True,
                "can_open":False} for record in records]
    return JSONResponse({"state":"favorites","favorite_scope":"shared","favorites":favorites},headers=NO_STORE)


@app.post("/v1/desktop-app/favorites/migrate")
def migrate_app_browser_favorites(body: AppFavoriteMigrationRequest,request: Request,
                                  authorization: str | None=Header(default=None)):
    # A scope id is a non-secret namespace, never an authorization mechanism.
    # The authenticated browser session and revocable device grant must both
    # belong to it. Local IDs are import receipts, never actionable room IDs.
    authorize_viewer_session(authorization)
    principal=request.state.app_principal
    if not request.state.app_browser:
        raise HTTPException(status_code=403,detail={"code":"app_browser_required"})
    if not hmac.compare_digest(body.scope_id,_favorite_scope_id(principal.subject)):
        raise HTTPException(status_code=409,detail={"code":"app_favorite_scope_mismatch"})
    result=device_registry.import_favorites(principal,[item.model_dump() for item in body.items])
    return JSONResponse({"state":"migrated",**result},headers=NO_STORE)


@app.post("/v1/desktop-app/enroll")
def enroll_app_device(body: AppEnrollmentRequest,request: Request):
    data=device_registry.exchange(body.code,request.client.host if request.client else "unknown")
    if request.state.app_browser:
        token=data.pop("device_token")
        response=JSONResponse({"registered":True,"expires_at":data["expires_at"],
                               "favorite_scope_id":_favorite_scope_id(data["device_id"])},headers=NO_STORE)
        response.set_cookie("__Host-kakao_app_device",token,max_age=max(0,data["expires_at"]-int(time.time())),
                            secure=True,httponly=True,samesite="strict",path="/")
        return response
    return JSONResponse(data,headers=NO_STORE)


@app.get("/v1/desktop-app/device/check")
def check_app_device(request: Request):
    principal=request.state.app_principal
    receipt={"registered":True,"expires_at":principal.expiry}
    if request.state.app_browser:
        receipt["favorite_scope_id"]=_favorite_scope_id(principal.subject)
    return JSONResponse(receipt,headers=NO_STORE)


@app.post("/v1/desktop-app/device/forget")
def forget_app_device(request: Request):
    if not request.state.app_browser:
        raise HTTPException(status_code=422,detail={"code":"app_browser_required"})
    app_viewers.forget(request.state.app_principal)
    response=JSONResponse({"state":"device_forgotten"},headers=NO_STORE)
    response.delete_cookie(DEVICE_COOKIE,secure=True,httponly=True,samesite="strict",path="/")
    response.delete_cookie(SCREEN_COOKIE,secure=True,httponly=True,samesite="strict",path="/")
    return response


@app.post("/v1/desktop-app/session")
def create_app_viewer(body: AppSessionRequest,request: Request):
    principal=request.state.app_principal
    receipt=app_viewers.create(principal,browser=request.state.app_browser)
    if request.state.app_browser:
        receipt["favorite_scope_id"]=_favorite_scope_id(principal.subject)
    return JSONResponse(receipt,headers=NO_STORE)


@app.post("/v1/desktop-app/privileged/session")
def create_privileged_viewer(body: AppSessionRequest,request: Request):
    if (not request.state.app_browser or request.headers.getlist("origin")!=[APP_ORIGIN]
            or request.headers.getlist("x-kakao-app-browser")!=["1"]
            or request.headers.getlist("X-Kakao-Device-Authorization")):
        raise HTTPException(status_code=403,detail={"code":"privileged_browser_required"})
    context=_app_viewer_context.get()
    if context is None:
        raise HTTPException(status_code=401,detail={"code":"app_viewer_session_expired"})
    try:
        cookie=browser_device_cookie(request.headers)
    except ValueError:
        raise HTTPException(status_code=401,detail={"code":"app_device_grant_required"}) from None
    if (authorize_app_device("Bearer "+cookie)!=context.principal
            or request.headers.getlist("authorization")!=[context.app_authorization]):
        raise HTTPException(status_code=401,detail={"code":"app_viewer_session_expired"})
    # Do not create a manual-control grant during an explicit desktop
    # transaction. Refresh checks existing grants under the same lock.
    try:
        with desktop_transaction(timeout=3):
            if _server_send_flow.busy():
                raise HTTPException(409,detail={"code":"server_send_busy"})
            # A favorite candidate retains only the operation-owned search
            # query until a bounded confirmation/cancel. Do not grant manual
            # control during that receipt's lifetime.
            if _app_rooms.favorite_search_active(include_owned=True):
                raise HTTPException(409,detail={"code":"app_favorite_search_pending"})
            receipt,screen=privileged_viewers.create(context)
    except DesktopError:
        raise HTTPException(409,detail={"code":"desktop_blocked"}) from None
    response=JSONResponse(receipt,headers=NO_STORE)
    response.set_cookie(SCREEN_COOKIE,screen,max_age=max(0,receipt["expires_at"]-int(time.time())),
                        secure=True,httponly=True,samesite="strict",path="/")
    return response


@app.get("/internal/registered-developer/validate")
def internal_registered_developer(request: Request):
    # Gateway rolling-release preflight: never forward a legacy viewer
    # credential to an old Desktop merely because the caller supplied a cookie.
    if not service_header_valid(request.headers):
        raise HTTPException(status_code=403,detail={"code":"privileged_service_required"})
    try:
        cookie,bearer=browser_developer_headers(request.headers)
    except ValueError:
        raise HTTPException(status_code=401,detail={"code":"privileged_viewer_session_expired"}) from None
    principal=authorize_app_device("Bearer "+cookie)
    record=privileged_viewers.developer(principal,bearer)
    return JSONResponse({"valid":True,"expires_at":record.expires},headers=NO_STORE)


@app.get("/internal/registered-screen/validate")
def internal_registered_screen(request: Request):
    if not service_header_valid(request.headers) or request.headers.getlist("origin")!=[SCREEN_ORIGIN]:
        raise HTTPException(status_code=403,detail={"code":"privileged_service_required"})
    try:
        # Reject duplicate or malformed cookies before selecting auth values.
        screen_cookie_header(request.headers)
    except ScreenDenied:
        raise HTTPException(status_code=401,detail={"code":"privileged_viewer_session_expired"}) from None
    record=privileged_viewers.screen(request.cookies.get(DEVICE_COOKIE),request.cookies.get(SCREEN_COOKIE))
    return JSONResponse({"valid":True,"expires_at":record.expires},headers=NO_STORE)


@app.get("/v1/desktop/privileged/validate")
def validate_privileged_viewer(authorization: str | None = Header(default=None)):
    record=_privileged_viewer_context.get()
    if record is None:
        raise HTTPException(status_code=401,detail={"code":"privileged_viewer_session_expired"})
    privileged_viewers.check_developer(record,authorization)
    return JSONResponse({"valid":True,"expires_at":record.expires},headers=NO_STORE)


@app.post("/v1/desktop/privileged/logout")
def logout_privileged_viewer(authorization: str | None = Header(default=None)):
    record=_privileged_viewer_context.get()
    if record is None:
        raise HTTPException(status_code=401,detail={"code":"privileged_viewer_session_expired"})
    privileged_viewers.logout(record,authorization)
    response=JSONResponse({"logged_out":True},headers=NO_STORE)
    response.delete_cookie(SCREEN_COOKIE,secure=True,httponly=True,samesite="strict",path="/")
    return response


@app.post("/v1/desktop-app/session/logout")
def logout_app_viewer():
    context=_app_viewer_context.get()
    if context is None:
        raise HTTPException(status_code=401,detail={"code":"app_viewer_session_expired"})
    app_viewers.logout(context)
    response=JSONResponse({"logged_out":True},headers=NO_STORE)
    response.delete_cookie(SCREEN_COOKIE,secure=True,httponly=True,samesite="strict",path="/")
    return response


# Alias only the narrow non-destructive install/login/start and room APIs.
# The app-specific middleware validates registered device and purpose-limited
# session. Generic Viewer/VNC routes retain their existing policy.
from app.handler.app_account import account_state, logout_account


_APP_ACCOUNT_IDLE_STAGES = frozenset({
    "complete", "installed_client_stopped", "installed_launch_timed_out",
    "reinstall_launch_unconfirmed", "installed_client_unverified",
})
_APP_ACCOUNT_IDLE_RUNTIME = frozenset({
    "process_running", "process_exited", "launch_timed_out", "launch_unconfirmed", "unknown",
})


class _AppStatusChanged(DesktopError):
    """A status sample cannot complete after the lifecycle gate changes."""


def _app_account_probe_reason(data):
    installation=data.get("installation",{})
    if (restart_pending or lifecycle_busy() or reinstall_active() or
            installation.get("reinstall_status") in reinstall.ACTIVE | {"recovery_required"}):
        return "lifecycle_busy"
    if (installation.get("install_mode")!="installed" or
            installation.get("package_installed") is not True):
        return "package_not_installed"
    if (installation.get("stage") not in _APP_ACCOUNT_IDLE_STAGES or
            data.get("runtime") not in _APP_ACCOUNT_IDLE_RUNTIME):
        return "lifecycle_unverified"
    return None


def _app_account_source(data):
    installation=data.get("installation",{})
    return (data.get("runtime"),installation.get("stage"),
            installation.get("install_mode"),installation.get("package_installed"),
            installation.get("reinstall_status"))



def _app_main_window_ready():
    """Independent mapped main-window fact, never account/login evidence."""
    try:
        client=reinstall.installed_package(reinstall.instance().prefix).client
        return client_lifecycle.mapped_main_window(client,DesktopControl())
    except (OSError,ValueError,reinstall.ReinstallError):
        return False


def _app_client_process_state():
    """Supplemental exact installed PE mapping fact; never account evidence."""
    try:
        client=reinstall.installed_package(reinstall.instance().prefix).client
        state=client_lifecycle.process_state(client)
        return state if state in {"running","stopped","unknown"} else "unknown"
    except (OSError,ValueError,reinstall.ReinstallError):
        return "unknown"


def _app_window_presence(authorization,authorize):
    """Use the same live window identities as the picker, without exposing titles."""
    try:
        return _window_inventory.presence(authorization,authorize,
            verified_open=_current_chat.verified_open_focus(),room_pin=_window_switch._pin(authorization))
    except _AppStatusChanged:
        raise
    except (DesktopError,ValueError,OSError,KeyError):
        return "unknown"


@app.get("/v1/desktop-app/status")
def native_app_status(authorization: str|None=Header(default=None)):
    return _native_app_status(authorization)


@app.post("/v1/desktop-app/status")
def native_app_initial_status(body: AppRoomRefreshRequest,request: Request,authorization: str|None=Header(default=None)):
    owner=getattr(request.state,"app_owner",None)
    if not isinstance(owner,str) or not owner:
        raise HTTPException(401,detail={"code":"app_device_grant_required"})
    return _native_app_status(authorization,initial_context=(owner,request.state.app_principal))


def _native_app_status(authorization,*,initial_context=None):
    started=time.monotonic()
    initial_recent=None
    def auth():
        authorize_viewer_session(authorization)
    auth()
    data=health()
    initial=_app_account_source(data)
    reason=_app_account_probe_reason(data)
    observed="unknown"
    process="unknown"
    window="unknown"
    account_source=None
    if reason is None:
        changed=False
        def guarded_auth():
            auth()
            # Check again before each native read. This is a read-only
            # snapshot, not a lifecycle task or a permission to launch.
            live={"runtime":runtime_state(),"installation":install_progress()}
            if _app_account_probe_reason(live) is not None or _app_account_source(live)!=initial:
                raise _AppStatusChanged()
        try:
            guarded_auth()
            def source(value):
                nonlocal account_source
                account_source=value
            def capture(target):
                nonlocal initial_recent
                owner,principal=initial_context
                initial_recent=_app_rooms.capture_initial_recent(owner,target,guarded_auth,principal=principal,
                    refresh_guard=lambda:_explicit_room_navigation_guard(guarded_auth))
                return initial_recent.get("initial_recent_state")=="ready"
            observed=account_state(_current_chat,guarded_auth,report_source=source,
                                   **({"initial_recent":capture} if initial_context is not None else {}))
            guarded_auth()
            if (initial_context is not None and observed=="logged_in" and
                    (initial_recent is None or initial_recent.get("initial_recent_state") not in {"ready","consumed"})):
                try:
                    initial_recent=_app_rooms.complete_initial_status(initial_context[0],guarded_auth,result=initial_recent,
                        refresh_guard=lambda:_explicit_room_navigation_guard(guarded_auth))
                except (NamedChatError,DesktopError,OSError,ValueError):
                    guarded_auth()
                    initial_recent={"initial_recent_state":"blocked","initial_recent_reason":"app_recent_unverified"}
            # Process mapping is a diagnostic only. Do not infer sign-in or
            # readiness from a live executable without the exact UIA proof.
            if observed=="unknown":
                window=_app_window_presence(authorization,guarded_auth)
                guarded_auth()
                process="running" if window!="unknown" else _app_client_process_state()
            guarded_auth()
        except _AppStatusChanged:
            observed="unknown"
            changed=True
        data=health()
        reason=_app_account_probe_reason(data)
        if reason is None and (changed or _app_account_source(data)!=initial):
            reason="lifecycle_changed"
        if reason is None and observed not in {"logged_in","login_required"}:
            reason="uia_unverified"
        if reason is not None:
            observed="unknown"
            if reason!="uia_unverified":
                process="unknown"
                window="unknown"
    auth()
    # Do not mutate the health/lifecycle data or any stage files. A current
    # positive UIA proof can correct ONLY this authenticated app response.
    data={**data,"installation":dict(data.get("installation",{}))}
    if observed in {"logged_in","login_required"}:
        window={"foreground_main":"main","background_main":"background_main",
                "foreground_room":"room"}.get(account_source,"unknown")
        data["installation"].update(reported_label=data["installation"].get("label"),
                                    readiness_source="uia_account",client_ready=True,
                                    success=True,result="success",
                                    label="카카오톡 창 UIA 확인" if account_source!="background_main"
                                          else "카카오톡 뒤쪽 창 UIA 확인")
        reason="uia_verified"
    elif reason=="uia_unverified":
        # Preserve historical stage/runtime as diagnostics, but never display a
        # stale stopped/ready claim in place of the current process sample.
        label={"running":"설치 파일 있음 · 카카오톡 실행 중",
               "stopped":"설치 파일 있음 · 카카오톡 실행 안 됨",
               "unknown":"설치 파일 있음 · 카카오톡 실행 상태 미확인"}[process]
        if window!="unknown":
            label="카카오톡 실행 중 · "+{"main":"메인 창 확인","background_main":"뒤쪽 메인 창 확인",
                                       "room":"열린 대화창 확인"}[window]
        print("KAKAO_APP_STATUS uia_unverified",process,window,flush=True)
        data["installation"].update(reported_label=data["installation"].get("label"),
                                    client_ready=False,success=False,result="pending",label=label)
        account_source=None
    else:
        account_source=None
        if data["installation"].get("stage")=="installed_client_stopped":
            data["installation"].update(reported_label=data["installation"].get("label"),
                                        label="설치 파일 있음 · 카카오톡 실행 상태 미확인")
    data.update(account_state=observed,account_state_reason=reason,
                account_state_source=account_source,client_process_state=process,
                client_window_state=window,server_send_active=_server_send_flow.busy(),
                favorite_search_active=_app_rooms.favorite_search_active(include_owned=True))
    if initial_context is not None:
        if observed=="logged_in" and reason=="uia_verified" and initial_recent is not None:
            data.update(initial_recent)
        print("KAKAO_APP_BOOTSTRAP_LATENCY","status_total",int((time.monotonic()-started)*1000),
              data.get("initial_recent_state","waiting"),flush=True)
    return JSONResponse(data,headers=NO_STORE)


class AppKakaoLogoutRequest(BaseModel):
    model_config=ConfigDict(extra="forbid")
    confirm: StrictBool


@app.post("/v1/desktop-app/kakao/logout")
def native_kakao_logout(body: AppKakaoLogoutRequest,authorization: str|None=Header(default=None)):
    def auth():
        authorize_viewer_session(authorization)
    try:
        return JSONResponse(logout_account(_current_chat,auth,confirmed=body.confirm),headers=NO_STORE)
    except (NamedChatError,RoomTargetError,DesktopError,OSError,ValueError) as exc:
        return _named_chat_error(exc)

app.add_api_route("/v1/desktop-app/lifecycle",get_client_lifecycle,methods=["GET"])
app.add_api_route("/v1/desktop-app/wine/install",start_wine_install,methods=["POST"],status_code=202)
app.add_api_route("/v1/desktop-app/kakao/install",start_kakao_install,methods=["POST"],status_code=202)
app.add_api_route("/v1/desktop-app/rooms",app_recent_rooms,methods=["GET"])
app.add_api_route("/v1/desktop-app/rooms",app_room_action,methods=["POST"])


@app.post("/v1/desktop-app/lifecycle",status_code=202)
async def start_app_client(body: LifecycleRequest,authorization: str|None=Header(default=None)):
    if body.action!="start":
        raise HTTPException(status_code=422,detail={"code":"app_lifecycle_start_only"})
    return await client_lifecycle_action(body,authorization)


class AppChatActionRequest(BaseModel):
    model_config=ConfigDict(extra="forbid")
    action: Literal["draft","send"]
    room_id: StrictStr=Field(pattern=r"^[A-Za-z0-9_-]{20,80}$")
    text: RoomMessageText=Field(min_length=1,max_length=512)
    request_id: UUID4|None=None


def _app_request_id(principal,user_id):
    # Same app-request ID can only address that registered device's receipt.
    return str(uuid5(UUID("cf9bf3d2-f38b-40f0-9175-0f513604efc9"),principal.subject+":"+str(user_id)))


@app.get("/v1/desktop-app/room")
def read_app_room(request: Request,room_id: str=Query(pattern=r"^[A-Za-z0-9_-]{20,80}$"),authorization: str|None=Header(default=None)):
    def auth():
        authorize_viewer_session(authorization)
    try:
        with desktop_transaction(timeout=5):
            focus=_app_rooms.guard_room(request.state.app_owner,room_id,auth,allow_read_only=True)
            access=_app_rooms.room_access(request.state.app_owner,room_id)
            result=visible_bubbles.capture(_current_chat.hybrid,focus.title,auth,expected_focus=focus,include_photos=True)
            items=[]
            previews=[]
            for item in result["items"]:
                public={k:item[k] for k in ("direction","text","status","timestamp","date","raw_parent_name") if k in item}
                if item.get("status")=="photo" and item.get("preview_png"):
                    try:
                        media=app_media.save(base64.b64decode(item["preview_png"],validate=True),"preview.png","preview")
                        public["preview_id"]=media["id"]
                        previews.append(media["id"])
                    except (HTTPException,OSError,sqlite3.Error,ValueError):
                        public["preview_unavailable"]=True
                items.append(public)
            auth()
            _app_rooms.bind_previews(request.state.app_owner,room_id,previews)
        return JSONResponse({"state":"room","room_id":room_id,"name":focus.title,
                             "messages":items,"read_state":result["state"],
                             "media_count":result.get("media_count",0),
                             **({"room_access":"read_only"} if access=="read_only" else {})},headers=NO_STORE)
    except (NamedChatError,RoomTargetError,DesktopError,OSError,ValueError) as exc:
        return _named_chat_error(exc)


_media_watch=None


@app.on_event("startup")
async def watch_media():
    global _media_watch
    if os.environ.get("KAKAO_CONTAINER_MANAGED")=="1":
        _media_watch=asyncio.create_task(app_media.watch())


@app.on_event("shutdown")
async def stop_media():
    if _media_watch:
        _media_watch.cancel()
        await asyncio.gather(_media_watch,return_exceptions=True)


@app.get("/v1/desktop-app/media")
def media_list(before:int=Query(default=2**63-1,ge=1,le=2**63-1),authorization:str|None=Header(default=None)):
    authorize_viewer_session(authorization)
    try:
        return app_media.catalog(before)
    except (OSError,sqlite3.Error):
        raise HTTPException(503,{"code":"media_storage_unavailable"}) from None


@app.post("/v1/desktop-app/media")
async def media_upload(request:Request,authorization:str|None=Header(default=None)):
    def auth():
        authorize_viewer_session(authorization)
    auth()
    try:
        return await app_media.upload(request,auth)
    except (OSError,sqlite3.Error):
        raise HTTPException(503,{"code":"media_storage_unavailable"}) from None


@app.get("/v1/desktop-app/media/{media_id}")
def media_file(media_id:str,request:Request,x_kakao_room_id:str|None=Header(default=None,pattern=r"^[A-Za-z0-9_-]{20,80}$"),
               authorization:str|None=Header(default=None)):
    def auth():
        authorize_viewer_session(authorization)
    auth()
    try:
        if x_kakao_room_id is not None:
            with desktop_transaction(timeout=4):
                _app_rooms.guard_preview(request.state.app_owner,x_kakao_room_id,media_id,auth)
        return app_media.download(media_id,preview=x_kakao_room_id is not None)
    except (NamedChatError,RoomTargetError,DesktopError,ValueError) as exc:
        return _named_chat_error(exc)
    except (OSError,sqlite3.Error):
        raise HTTPException(503,{"code":"media_storage_unavailable"}) from None


@app.post("/v1/desktop-app/photo")
async def native_app_photo(request: Request, x_kakao_request_id: UUID4=Header(),
                           x_kakao_room_id: str=Header(pattern=r"^[A-Za-z0-9_-]{20,80}$"),
                           authorization: str|None=Header(default=None)):
    def auth():
        authorize_viewer_session(authorization)
    try:
        auth()
        payload=bytearray()
        async for block in request.stream():
            if len(payload)+len(block)>PHOTO_LIMIT:
                raise NamedChatError("photo_too_large",413)
            payload.extend(block)
        internal_id=_app_request_id(request.state.app_principal,x_kakao_request_id)
        def send_photo():
            with desktop_transaction(timeout=4):
                owner=request.state.app_owner
                # Existing IDs are lookup only, never a new navigation block.
                prior=_web_chat_send.ledger.read(internal_id)
                if prior is None:
                    _app_rooms.guard_room(owner,x_kakao_room_id,auth)
                    _app_rooms.note_send_state(owner,internal_id,"dispatching")
                try:
                    state=_app_photos.send(owner,x_kakao_room_id,internal_id,payload,request.headers.get("content-type"),auth)
                except (NamedChatError,RoomTargetError,DesktopError,OSError,ValueError):
                    # Only an independent durable refusal clears this receipt.
                    try:
                        observed=_web_chat_send.ledger.read(internal_id)
                        if observed:
                            _app_rooms.note_send_state(owner,internal_id,_web_chat_send._visible(observed[1]),attempt=False)
                    except (NamedChatError,DesktopError,OSError,ValueError):
                        pass
                    raise
                _app_rooms.note_send_state(owner,internal_id,state,attempt=prior is None)
                return state
        state=await asyncio.to_thread(send_photo)
        return JSONResponse({"state":state,"delivery_verified":False},headers=NO_STORE)
    except (NamedChatError,RoomTargetError,DesktopError,OSError,ValueError) as exc:
        return _named_chat_error(exc)


@app.post("/v1/desktop-app/action")
def native_app_chat_action(body: AppChatActionRequest,request: Request,authorization: str|None=Header(default=None)):
    def auth():
        authorize_viewer_session(authorization)
    if (body.action=="send")!=(body.request_id is not None):
        return _named_chat_error(NamedChatError("invalid_chat_request",422))
    try:
        from app.handler.chat_actions import validate_text
        owner=request.state.app_owner
        with desktop_transaction(timeout=5):
            internal_id=None
            if body.action=="send":
                internal_id=_app_request_id(request.state.app_principal,body.request_id)
                # Initialize the durable ledger before any new dispatch can
                # be attempted. Existing IDs are status-only, never replay.
                prior=_web_chat_send.ledger.read(internal_id)
                if prior is not None:
                    state=_web_chat_send._visible(prior[1])
                    _app_rooms.note_send_state(owner,internal_id,state,attempt=False)
                    return JSONResponse({"state":state,"delivery_verified":False},headers=NO_STORE)
            try:
                text=validate_text(body.text)
                focus=_app_rooms.guard_room(owner,body.room_id,auth)
                if body.action=="draft":
                    _app_rooms.note_draft_attempt(owner)
                    result=_current_chat.draft(text,auth,viewer=owner,expected_focus=focus)
                else:
                    _app_rooms.note_send_state(owner,internal_id,"dispatching")
                    result=_current_chat.send(internal_id,auth,viewer=owner,
                                              app_binding=(focus,_app_text_digest(text)))
                    _app_rooms.note_send_state(owner,internal_id,result["state"])
            except (NamedChatError,RoomTargetError,DesktopError,OSError,ValueError):
                if internal_id is not None:
                    # Include failures before CurrentChat.send (room token,
                    # text validation). Never modify attempted/unknown IDs.
                    try:
                        previous=_web_chat_send.ledger.read(internal_id)
                        if previous is None or previous[1] in {"prepared","blocked"}:
                            _web_chat_send.ledger.block_unattempted(internal_id)
                        observed=_web_chat_send.ledger.read(internal_id)
                        if observed:
                            _app_rooms.note_send_state(owner,internal_id,_web_chat_send._visible(observed[1]),attempt=False)
                    except (NamedChatError,DesktopError,OSError,ValueError):
                        pass
                raise
        return JSONResponse(result,headers=NO_STORE)
    except (NamedChatError,RoomTargetError,DesktopError,OSError,ValueError) as exc:
        return _named_chat_error(exc)


@app.get("/v1/desktop-app/send/{request_id}")
def native_app_send_status(request: Request,request_id: UUID4,authorization: str|None=Header(default=None)):
    try:
        def auth():
            authorize_viewer_session(authorization)
        with desktop_transaction(timeout=3):
            auth()
            internal_id=_app_request_id(request.state.app_principal,request_id)
            state=_web_chat_send.status(internal_id)
            state=_app_photos.reconcile(internal_id,auth,request.state.app_owner,state)
            if state=="dispatched_unconfirmed":
                state=_current_chat.reconcile_app(internal_id,auth,viewer=request.state.app_owner)
            _app_rooms.note_send_state(request.state.app_owner,internal_id,state,attempt=False)
        return JSONResponse({"state":state,"delivery_verified":False},headers=NO_STORE)
    except (NamedChatError,DesktopError,OSError,ValueError) as exc:
        return _named_chat_error(exc)


# One-tap web send has a separate authenticated asynchronous receipt. Legacy
# staged app/action, photo and /send remain unchanged; the underlying UUID
# ledger namespace is shared to prevent cross-route replay.
from app.handler.server_send_flow import ServerSendFlow

def _server_send_work_guard():
    if privileged_viewers.has_live():
        raise NamedChatError("server_send_manual_active")
    if lifecycle_busy() or reinstall_in_progress() or restart_pending:
        raise NamedChatError("server_send_lifecycle_busy")


_server_send_flow=ServerSendFlow(_current_chat,_app_rooms,work_guard=_server_send_work_guard)


class AppSendFlowRequest(BaseModel):
    model_config=ConfigDict(extra="forbid")
    room_id: StrictStr=Field(pattern=r"^[A-Za-z0-9_-]{20,80}$")
    text: RoomMessageText=Field(min_length=1,max_length=512)
    request_id: UUID4


@app.post("/v1/desktop-app/send-flow",status_code=202)
def start_app_send_flow(body: AppSendFlowRequest,request: Request,authorization: str|None=Header(default=None)):
    context=_app_viewer_context.get()
    if context is None:
        raise HTTPException(status_code=401,detail={"code":"app_viewer_session_expired"})
    def auth():
        # Explicit immutable authenticated context, not the request thread's
        # ContextVar (the deferred desktop operation runs in a new thread).
        app_viewers.check(context,authorization)
    try:
        internal_id=_app_request_id(context.principal,body.request_id)
        receipt=_server_send_flow.submit(internal_id,context.owner,body.room_id,body.text,auth)
        return JSONResponse(receipt,status_code=202,headers=NO_STORE)
    except (NamedChatError,RoomTargetError,DesktopError,OSError,ValueError) as exc:
        return _named_chat_error(exc)


@app.get("/v1/desktop-app/send-flow/{request_id}")
def app_send_flow_status(request: Request,request_id: UUID4,authorization: str|None=Header(default=None)):
    context=_app_viewer_context.get()
    if context is None:
        raise HTTPException(status_code=401,detail={"code":"app_viewer_session_expired"})
    def auth():
        app_viewers.check(context,authorization)
    try:
        internal_id=_app_request_id(context.principal,request_id)
        return JSONResponse(_server_send_flow.status(internal_id,context.owner,auth),headers=NO_STORE)
    except (NamedChatError,RoomTargetError,DesktopError,OSError,ValueError) as exc:
        return _named_chat_error(exc)


# Narrow Windows build API. The registered app session is independently
# validated before each operation; CI dispatch also requires a terminal grant.
# Public bootstrap only reads one server-administrator-installed verified ZIP.
from starlette.background import BackgroundTask
from app.handler.app_windows_build import WindowsBuildService
from app.handler.windows_bootstrap import bootstrap_store

_windows_builds=WindowsBuildService()


class WindowsBuildRequest(BaseModel):
    model_config=ConfigDict(extra="forbid")
    request_id: UUID4
    basename: StrictStr=Field(min_length=1,max_length=40)


@app.get("/v1/desktop-app/windows-download/default/status")
def windows_default_status():
    return JSONResponse(bootstrap_store.info(),headers=NO_STORE)


@app.get("/v1/desktop-app/windows-download/default")
def windows_default_download():
    package=bootstrap_store.download()
    return FileResponse(package.path,filename="KakaoDesktop-win-x64.zip",media_type="application/zip",
                        headers=NO_STORE)


@app.get("/v1/desktop-app/windows-build/availability")
def windows_build_availability(request: Request,authorization: str|None=Header(default=None)):
    authorize_viewer_session(authorization)
    return JSONResponse(_windows_builds.availability(request.state.app_principal),headers=NO_STORE)


@app.post("/v1/desktop-app/windows-build",status_code=202)
def windows_build_start(body: WindowsBuildRequest,request: Request,authorization: str|None=Header(default=None)):
    authorize_viewer_session(authorization)
    result=_windows_builds.start(request.state.app_principal,str(body.request_id),body.basename)
    return JSONResponse(result,status_code=202,headers=NO_STORE)


@app.get("/v1/desktop-app/windows-build/{request_id}")
def windows_build_status(request: Request,request_id: UUID4,authorization: str|None=Header(default=None)):
    authorize_viewer_session(authorization)
    result=_windows_builds.status(request.state.app_principal,str(request_id))
    authorize_viewer_session(authorization)
    return JSONResponse(result,headers=NO_STORE)


@app.get("/v1/desktop-app/windows-build/{request_id}/download")
def windows_build_download(request: Request,request_id: UUID4,authorization: str|None=Header(default=None)):
    authorize_viewer_session(authorization)
    result=_windows_builds.download(request.state.app_principal,str(request_id))
    try:
        # Check the app session again after potentially long artifact
        # retrieval/verification, not merely at the start of the request.
        authorize_viewer_session(authorization)
        return FileResponse(result.path,filename=result.filename,media_type="application/zip",
                            headers=NO_STORE,background=BackgroundTask(result.cleanup))
    except BaseException:
        result.cleanup()
        raise
