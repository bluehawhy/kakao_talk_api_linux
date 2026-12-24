"""Stable desktop diagnostics: no arbitrary text, identifiers, or raw exceptions."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from enum import StrEnum
from functools import wraps
from inspect import iscoroutinefunction, signature
import json
from secrets import token_hex
from threading import Lock
import time


class Step(StrEnum):
    INSTALL = "install"
    LOGIN = "login"
    SEARCH = "search"
    SEND = "send"
    NOTICE = "notice"
    READ = "read"


class Event(StrEnum):
    WORKER_READY = "worker_ready"
    WINE_QUEUED = "wine_queued"
    KAKAO_QUEUED = "kakao_queued"
    REINSTALL_QUEUED = "reinstall_queued"
    REINSTALL_REPLAY = "reinstall_replay"
    STARTED = "started"
    AUTH_REJECTED = "auth_rejected"
    INVALID_INPUT = "invalid_input"
    WINDOW_VERIFIED = "window_verified"
    WINDOW_REJECTED = "window_rejected"
    FORM_UNVERIFIED = "form_unverified"
    FIELDS_UNVERIFIED = "fields_unverified"
    ACCOUNT_PASTE_REQUESTED = "account_paste_requested"
    PASSWORD_PASTE_REQUESTED = "password_paste_requested"
    ACCOUNT_INPUT_REQUESTED = "account_input_requested"
    PASSWORD_INPUT_REQUESTED = "password_input_requested"
    BUTTON_DISPATCHED = "button_dispatched"
    INPUT_FAILED = "input_failed"
    REPLAY = "request_replay"
    TARGET_SEARCH = "target_search"
    AUTO_SEARCH = "auto_search"
    TARGET_VERIFIED = "target_verified"
    DRAFT_PASTE_REQUESTED = "draft_paste_requested"
    DRAFT_INPUT_REQUESTED = "draft_input_requested"
    DRAFT_VERIFIED = "draft_verified"
    DISPATCH_RESERVED = "dispatch_reserved"
    DISPATCHED_UNCONFIRMED = "dispatched_unconfirmed"
    DISPATCH_UNKNOWN = "dispatch_unknown"
    BLOCKED = "blocked_before_dispatch"
    UIA_VERIFIED = "uia_stage_verified"
    UIA_REJECTED = "uia_stage_rejected"
    NATIVE_MATCH = "native_query_exact"
    NATIVE_REJECTED = "native_query_unverified"
    ROOM_SELECTION_REQUESTED = "room_selection_requested"
    ROOM_SELECTION_UNVERIFIED = "room_selection_unverified"
    REJECTED = "rejected"
    SAVED = "saved"
    DUPLICATE = "duplicate"
    VALIDATED = "validated"
    INCOMPLETE = "incomplete"
    BUSY = "busy"
    UNAVAILABLE = "unavailable"


class Reason(StrEnum):
    HELPER_ARGUMENTS = "helper_arguments_or_geometry"
    HELPER_FOREGROUND = "helper_foreground_mismatch"
    HELPER_FOCUS = "helper_focus_mismatch"
    HELPER_COM = "helper_accessibility_init_failed"
    HELPER_VALUE_MISMATCH = "helper_value_mismatch"
    HELPER_OBJECT = "helper_accessible_object_unavailable"
    HELPER_ROLE = "helper_edit_role_unverified"
    HELPER_STATE = "helper_edit_state_unverified"
    HELPER_BOUNDS = "helper_edit_bounds_unverified"
    HELPER_VALUE = "helper_edit_value_unavailable"
    HELPER_TIMEOUT = "helper_timeout"
    HELPER_UNAVAILABLE = "helper_unavailable"
    UIA_INVALID = "uia_invalid_operation"
    UIA_UNAVAILABLE = "uia_provider_unavailable"
    UIA_WINDOW = "uia_foreground_unverified"
    UIA_TAB = "uia_chat_tab_unverified"
    UIA_HEADER = "uia_chat_header_unverified"
    UIA_SEARCH = "uia_search_button_unverified"
    UIA_EDIT = "uia_empty_search_unverified"
    UIA_QUERY = "uia_exact_query_unverified"
    UIA_SELF_ROW = "uia_unique_self_row_unverified"
    UIA_INVOKE = "uia_room_invoke_unverified"
    UIA_COMPOSER = "uia_empty_composer_unverified"
    UIA_DRAFT = "uia_exact_draft_unverified"
    SEARCH_LAYOUT = "search_layout_unverified"
    SEARCH_WINDOW = "search_window_changed"
    SEND_TARGET = "target_unverified"
    SEND_FOCUS = "focus_unverified"
    SEND_DRAFT = "draft_unverified"
    SEND_GATE = "dispatch_guard_failed"
    SEND_ALLOWLIST = "room_not_allowed_or_not_configured"
    SEND_REPLAY_CONFLICT = "request_payload_conflict"
    NOTICE_BANNER_BADGE = "banner_badge_missing"
    NOTICE_BANNER_TITLE = "banner_title_unverified"
    NOTICE_BANNER_LABEL = "banner_title_rejected"
    NOTICE_LIST_MISSING = "chat_list_unavailable"
    NOTICE_LIST_HEADER = "chat_tab_unverified"
    NOTICE_ROOM_MISSING = "exact_room_not_found"
    NOTICE_ROOM_AMBIGUOUS = "exact_room_ambiguous"
    NOTICE_ROOM_CONFIDENCE = "room_title_low_confidence"
    NOTICE_PREVIEW_MISSING = "preview_missing"
    NOTICE_PREVIEW_CONFIDENCE = "preview_low_confidence"
    NOTICE_PREVIEW_LAYOUT = "preview_layout_unverified"
    NOTICE_PREVIEW_INVALID = "preview_rejected"
    NOTICE_LIST_BADGE = "row_unread_badge_missing"
    NOTICE_PREVIEW_CHANGED = "preview_changed"
    NOTICE_BANNER_CHANGED = "banner_changed"
    NOTICE_WORKER = "observer_unavailable"
    INSTALL_EXECUTABLE = "install_executable_unconfirmed"
    INSTALL_CLIENT_WINDOW = "install_client_window_unconfirmed"


def emit(step: Step, event: Event, *, reason: Reason | None = None) -> None:
    """Only compile-time categories may cross the logging boundary."""
    if not isinstance(step, Step) or not isinstance(event, Event):
        return
    if reason is not None and not isinstance(reason, Reason):
        return
    payload = {"step": step.value, "event": event.value}
    if reason is not None:
        payload["reason"] = reason.value
    _write("KAKAO_OP", {**payload, **correlation()})


_output_lock = Lock()


def _write(prefix: str, payload: dict) -> None:
    try:
        with _output_lock:
            print(prefix + " " + json.dumps(payload, separators=(",", ":")), flush=True)
    except OSError:
        # A broken output pipe must not affect a desktop transaction.
        pass


class Phase(StrEnum):
    AUTHORIZE = "authorize"
    VALIDATE = "validate"
    DESKTOP_LOCK = "desktop_lock"
    ACTIVATE_CLIENT = "activate_client"
    UIA_TAB = "uia_chat_tab"
    FIND_SEARCH_FIELD = "find_search_field"
    ENTER_QUERY = "enter_query"
    VERIFY_QUERY_AND_RESULT = "verify_query_and_result"
    SELECT_ROOM = "select_room"
    VERIFY_NEW_WINDOW = "verify_new_window"
    FIND_TARGET = "find_target"
    VERIFY_TARGET = "verify_target"
    PASTE_DRAFT = "paste_draft"
    ENTER_DRAFT = "enter_draft"
    VERIFY_DRAFT = "verify_draft"
    DISPATCH = "dispatch"
    VERIFY_LOGIN_FORM = "verify_login_form"
    ENTER_ACCOUNT = "enter_account"
    ENTER_PASSWORD = "enter_password"
    LOGIN_BUTTON = "login_button"
    SAVE_INSTALL_STATE = "save_install_state"
    INSTALL_DIALOG = "install_dialog"
    REINSTALL_WORKER = "reinstall_worker"
    CAPTURE = "capture"
    OCR = "ocr"
    HISTORY_BASELINE = "history_baseline"
    HISTORY_REGION = "history_region"
    HISTORY_SCAN = "history_scan"
    HISTORY_STORE = "history_store"
    NOTICE_TITLE = "notice_title"
    NOTICE_ROW = "notice_row"
    NOTICE_RECHECK = "notice_recheck"
    NOTICE_STORE = "notice_store"


@dataclass
class _Run:
    flow: Step
    trace_id: str
    started_ns: int
    seq: int = 0
    last_failed: Phase | None = None
    failed_at_seq: int = 0
    outcome: str | None = None
    closed: bool = False


_run_ctx = ContextVar("_kakao_operation", default=None)
_phase_ctx = ContextVar("_kakao_phase", default=None)


def correlation() -> dict:
    """Use only locally generated metadata, never the client's request ID."""
    run = _run_ctx.get()
    if run is None or run.closed:
        return {}
    run.seq += 1
    data = {"flow": run.flow.value, "trace_id": run.trace_id, "seq": run.seq,
            "elapsed_ms": _duration(run.started_ns)}
    if (current := _phase_ctx.get()) is not None:
        data["phase"] = current.value
    return data


def legacy_line(line: str) -> None:
    """Add correlation to a pre-classified legacy line without changing its prefix.

    The caller may provide only fixed categories and numeric diagnostics,
    as before. Never pass OCR or exception text to this adapter.
    """
    extra = correlation()
    if "phase" in extra:  # Legacy search entries already have a phase key.
        extra["trace_phase"] = extra.pop("phase")
    if extra:
        line += " " + " ".join(f"{key}={value}" for key, value in extra.items())
    try:
        with _output_lock:
            print(line, flush=True)
    except OSError:
        pass


def _duration(started_ns: int) -> int:
    return max(0, (time.monotonic_ns() - started_ns) // 1_000_000)


def _trace(event: str, *, took_ms: int | None = None, status=None, reason=None, outcome=None):
    run = _run_ctx.get()
    if run is None or run.closed:
        return
    data = {"event": event, **correlation()}
    if took_ms is not None:
        data["took_ms"] = took_ms
    if type(status) is int and 100 <= status <= 599:
        data["http_status"] = status
    if isinstance(reason, Reason):
        data["reason"] = reason.value
    if outcome is not None:
        data["outcome"] = outcome
    if event == "run_finished" and run.last_failed is not None and outcome != "completed":
        data["failed_phase"] = run.last_failed.value
    _write("KAKAO_TRACE", data)


@dataclass
class _Check:
    rejected: bool = False
    reason: Reason | None = None

    def reject(self, reason: Reason | None = None):
        self.rejected = True
        self.reason = reason


@contextmanager
def phase(name: Phase):
    """Log an attempted phase exactly once at entry and once at exit."""
    check = _Check()
    run = _run_ctx.get()
    if run is None or run.closed:
        yield check
        return
    token = _phase_ctx.set(name)
    started = time.monotonic_ns()
    try:
        _trace("phase_started")
        started_at_seq = run.seq
        try:
            yield check
        except BaseException:
            if run.failed_at_seq <= started_at_seq:
                run.last_failed, run.failed_at_seq = name, run.seq + 1
            _trace("phase_failed", took_ms=_duration(started))
            raise
        else:
            if check.rejected and run.failed_at_seq <= started_at_seq:
                run.last_failed, run.failed_at_seq = name, run.seq + 1
            _trace("phase_rejected" if check.rejected else "phase_completed",
                   took_ms=_duration(started), reason=check.reason)
    finally:
        _phase_ctx.reset(token)


class Outcome(StrEnum):
    COMPLETED = "completed"
    REJECTED = "rejected"
    FAILED = "failed"
    CANCELLED = "cancelled"
    QUEUED = "queued"
    LOGIN_SUBMITTED = "login_submitted_unconfirmed"
    INCOMPLETE = "incomplete"
    DISPATCH_UNCONFIRMED = "dispatched_unconfirmed"
    DISPATCH_UNKNOWN = "dispatch_unknown"


def conclude(outcome: Outcome):
    """Domain outcomes are separate from HTTP and phase completion."""
    if (run := _run_ctx.get()) is not None and not run.closed and isinstance(outcome, Outcome):
        run.outcome = outcome.value


@contextmanager
def _trace_run(step: Step):
    if (parent := _run_ctx.get()) is not None and not parent.closed:
        yield None
        return
    run = _Run(step, token_hex(8), time.monotonic_ns())
    token = _run_ctx.set(run)
    phase_token = _phase_ctx.set(None)
    response = {"status": None}
    try:
        _trace("run_started")
        try:
            yield response
        except Exception as exc:
            status = getattr(exc, "status_code", None)
            outcome = Outcome.REJECTED if type(status) is int and 400 <= status < 500 else Outcome.FAILED
            _trace("run_finished", status=status, outcome=outcome.value)
            raise
        except BaseException:
            _trace("run_finished", outcome=Outcome.CANCELLED.value)
            raise
        else:
            status = response["status"]
            if type(status) is int and 400 <= status <= 599:
                outcome = Outcome.REJECTED if status < 500 else Outcome.FAILED
            else:
                outcome = run.outcome or Outcome.COMPLETED
            _trace("run_finished", status=status, outcome=str(outcome))
    finally:
        # Background tasks may inherit a ContextVar before the handler returns.
        # A closed run must never absorb their later activity.
        run.closed = True
        _phase_ctx.reset(phase_token)
        _run_ctx.reset(token)


def traced(step: Step):
    """Start an execution trace, reusing it for nested desktop work."""
    def decorate(fn):
        if iscoroutinefunction(fn):
            @wraps(fn)
            async def async_run(*args, **kwargs):
                with _trace_run(step) as result:
                    value = await fn(*args, **kwargs)
                    if result is not None:
                        result["status"] = getattr(value, "status_code", None)
                    return value
            async_run.__signature__ = signature(fn, eval_str=True)
            return async_run

        @wraps(fn)
        def sync_run(*args, **kwargs):
            with _trace_run(step) as result:
                value = fn(*args, **kwargs)
                if result is not None:
                    result["status"] = getattr(value, "status_code", None)
                return value
        sync_run.__signature__ = signature(fn, eval_str=True)
        return sync_run
    return decorate


def phased(name: Phase):
    """Wrap one synchronous worker action so its legacy details join the run."""
    def decorate(fn):
        @wraps(fn)
        def run(*args, **kwargs):
            with phase(name):
                return fn(*args, **kwargs)
        return run
    return decorate
