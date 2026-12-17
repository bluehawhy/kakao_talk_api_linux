"""Stable desktop diagnostics: no arbitrary text, identifiers, or raw exceptions."""

from __future__ import annotations

from enum import StrEnum
import json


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
    BUTTON_DISPATCHED = "button_dispatched"
    INPUT_FAILED = "input_failed"
    REPLAY = "request_replay"
    TARGET_SEARCH = "target_search"
    AUTO_SEARCH = "auto_search"
    TARGET_VERIFIED = "target_verified"
    DRAFT_PASTE_REQUESTED = "draft_paste_requested"
    DRAFT_VERIFIED = "draft_verified"
    DISPATCH_RESERVED = "dispatch_reserved"
    DISPATCHED_UNCONFIRMED = "dispatched_unconfirmed"
    DISPATCH_UNKNOWN = "dispatch_unknown"
    BLOCKED = "blocked_before_dispatch"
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


def emit(step: Step, event: Event, *, reason: Reason | None = None) -> None:
    """Only compile-time categories may cross the logging boundary."""
    if not isinstance(step, Step) or not isinstance(event, Event):
        return
    if reason is not None and not isinstance(reason, Reason):
        return
    payload = {"step": step.value, "event": event.value}
    if reason is not None:
        payload["reason"] = reason.value
    try:
        print("KAKAO_OP " + json.dumps(payload, separators=(",", ":")), flush=True)
    except OSError:
        # A broken output pipe must not affect a desktop transaction.
        pass
