"""Resolve a registered, already opened KakaoTalk chat by its exact native title.

No room search, clipboard, pointer or keyboard input. The API caller must separately
authorize a room and bind the resulting Focus to an operator-verified recipient:
a mutable display title is not a Kakao room ID and is never sufficient for sending.
"""
from __future__ import annotations

import os
import re
import time

from app.desktop.desktop_control import DesktopError, _run, desktop_transaction
from app.handler.internal_draft import DraftRejected, Focus, _LOCAL_DISPLAY, _proc_identity, current_focus

_CLIENT_LIST = re.compile(rb"_NET_CLIENT_LIST\(WINDOW\): window id #(.*)\n?\Z")
_XID = re.compile(rb"0x[0-9a-fA-F]{1,8}\Z")
_MAX_WINDOWS = 64
_SCAN_SECS = 3.0


class RoomTargetError(DesktopError):
    _STATUSES = {
        "invalid_room_name": 422,
        "room_not_found": 404,
        "room_ambiguous": 409,
        "room_unverified": 409,
        "focus_changed": 409,
        "room_lookup_unavailable": 503,
    }

    def __init__(self, code: str) -> None:
        self.code = code
        self.status = self._STATUSES[code]
        super().__init__(code)


def _validate_name(name: str) -> None:
    if (type(name) is not str or not name.strip() or len(name) > 160 or
            not all(ch.isprintable() or ch == "\u200d" for ch in name)):
        raise RoomTargetError("invalid_room_name")
    label = name.casefold().strip()
    # Same reserved-window rules as internal_draft.current_focus(), before any
    # window activation. Conservatively exclude installer, home and login labels.
    if label in {"카카오톡", "kakaotalk"} or any(
            mark in label for mark in ("setup", "installer", "login", "설치", "로그인")):
        raise RoomTargetError("room_unverified")
    if not _LOCAL_DISPLAY.fullmatch(os.environ.get("DISPLAY", "")):
        raise RoomTargetError("room_lookup_unavailable")


def _lookup(deadline: float, *args: str) -> bytes:
    remaining = min(1.0, deadline - time.monotonic())
    if remaining <= 0:
        raise RoomTargetError("room_lookup_unavailable")
    try:
        return _run(*args, timeout=remaining)
    except DesktopError:
        raise RoomTargetError("room_lookup_unavailable") from None


def _client_ids(deadline: float) -> tuple[int, ...]:
    # Unlike visible-window regex search, Openbox's EWMH inventory lists only
    # managed top-level windows, including minimized same-title rooms.
    output = _lookup(deadline, "xprop", "-root", "_NET_CLIENT_LIST")
    match = _CLIENT_LIST.fullmatch(output)
    if match is None:
        raise RoomTargetError("room_lookup_unavailable")
    members = match[1].strip()
    parts = tuple(x.strip() for x in members.split(b",")) if members else ()
    if len(parts) > _MAX_WINDOWS or not all(_XID.fullmatch(item) for item in parts):
        raise RoomTargetError("room_lookup_unavailable")
    ids = tuple(int(item, 16) for item in parts)
    if any(not item for item in ids) or len(ids) != len(set(ids)):
        raise RoomTargetError("room_lookup_unavailable")
    return ids


def _window_title(window: int, deadline: float) -> str:
    try:
        return _lookup(deadline, "xdotool", "getwindowname", str(window)).decode("utf-8").removesuffix("\n")
    except UnicodeError:
        raise RoomTargetError("room_lookup_unavailable") from None


def _window_identity(window: int, name: str, deadline: float) -> Focus:
    try:
        pid = int(_lookup(deadline, "xdotool", "getwindowpid", str(window)))
        if pid <= 0:
            raise RoomTargetError("room_unverified")
        start = _proc_identity(pid)
        if not start.isascii() or not start.isdecimal():
            raise RoomTargetError("room_unverified")
    except (DraftRejected, OSError, ValueError, IndexError):
        raise RoomTargetError("room_unverified") from None
    # This Focus is a candidate identity; keyboard/foreground are checked later.
    return Focus(window, window, name, pid, start)


def _unique_candidate(name: str) -> Focus:
    deadline = time.monotonic() + _SCAN_SECS
    ids = _client_ids(deadline)
    matches = tuple(window for window in ids if _window_title(window, deadline) == name)
    # A creation/destruction during enumeration can mask a same-title duplicate.
    if set(ids) != set(_client_ids(deadline)):
        raise RoomTargetError("room_lookup_unavailable")
    if not matches:
        raise RoomTargetError("room_not_found")
    if len(matches) != 1:
        raise RoomTargetError("room_ambiguous")
    (window,) = matches
    if _window_title(window, deadline) != name:
        raise RoomTargetError("focus_changed")
    return _window_identity(window, name, deadline)


def _assert_foreground(candidate: Focus) -> None:
    # current_focus() verifies active top-level AND X11 keyboard focus, title,
    # same UID Kakao executable name, PID and PID start time without fallback.
    try:
        focused = current_focus()
    except DesktopError:
        raise RoomTargetError("focus_changed") from None
    if focused != candidate:
        raise RoomTargetError("focus_changed")


def assert_unique_room(name: str, focus: Focus) -> None:
    """Recheck exact uniqueness and foreground identity. Never moves focus."""
    _validate_name(name)
    with desktop_transaction(timeout=4):
        if focus.title != name:
            raise RoomTargetError("focus_changed")
        if _unique_candidate(name) != focus:
            raise RoomTargetError("focus_changed")
        _assert_foreground(focus)


def open_registered_room(name: str, *, expected: Focus | None = None, authorize=lambda:None) -> Focus:
    """Focus exactly one separately opened window for an authorized room name.

    Pass the operator-pinned native identity as expected when available. If the
    API keeps a digest instead, verify it before any input and recheck with
    assert_unique_room. Hold one desktop transaction over the send workflow.
    """
    _validate_name(name)
    with desktop_transaction(timeout=4):
        authorize()
        candidate = _unique_candidate(name)
        if expected is not None and candidate != expected:
            raise RoomTargetError("focus_changed")
        # Only this exact native activation can mutate desktop state. Do not use Enter,
        # click, clipboard, mouse coordinates, OCR or an unverified room picker.
        try:
            _assert_foreground(candidate)
        except RoomTargetError:
            try:
                from app.desktop.window_switch import _measure, _require_control, _x11_foreground
                from app.desktop.desktop_control import DesktopControl
                control=DesktopControl()
                source=_x11_foreground()
                target=_measure("room",name,control)
                if target.focus!=candidate:
                    raise RoomTargetError("focus_changed")
                def approve():
                    authorize()
                    if _unique_candidate(name)!=candidate or _measure("room",name,control)!=target or _x11_foreground()!=source:
                        raise RoomTargetError("focus_changed")
                _require_control("activate",target,source,approve)
            except DesktopError:
                raise RoomTargetError("focus_changed") from None
        authorize()
        assert_unique_room(name, candidate)
        return candidate
