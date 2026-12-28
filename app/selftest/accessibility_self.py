"""Strictly scoped UI Automation smoke test, without OCR or coordinate clicks."""

from __future__ import annotations

import json
import os
import time

from app.handler.auto_self_room import AutoSelfError, _main_shell
from app.handler.closed_room_target import NativeSearch, verified_new_foreground
from app.desktop.desktop_control import DesktopCommandError, DesktopControl, DesktopError, _run
from app.handler.internal_draft import current_focus
from app.selftest.internal_self_test import SendUnconfirmed, TEST_MESSAGE
from app.handler.internal_room_target import RoomTargetError, assert_unique_room
from app.runtime.operation_log import Event, Phase, Reason, Step, correlation, emit, phase, _write

_CODES = {
    30: Reason.UIA_INVALID,
    31: Reason.UIA_UNAVAILABLE,
    32: Reason.UIA_WINDOW,
    33: Reason.UIA_TAB,
    34: Reason.UIA_HEADER,
    35: Reason.UIA_SEARCH,
    36: Reason.UIA_EDIT,
    37: Reason.UIA_QUERY,
    38: Reason.UIA_SELF_ROW,
    39: Reason.UIA_INVOKE,
    40: Reason.UIA_COMPOSER,
    41: Reason.UIA_DRAFT,
}


def is_smoke_test(name, text):
    """Do not apply experimental navigation to ordinary chats or messages."""
    return (text == TEST_MESSAGE and name == os.environ.get("KAKAO_WEB_AUTO_SELF_CHAT_NAME")
            and NativeSearch.unicode_keys(name))


class AccessibilitySelf:
    def __init__(self, *, native=None, desktop=None):
        self.native = native if native is not None else NativeSearch()
        self.desktop = desktop if desktop is not None else DesktopControl()

    @staticmethod
    def _call(mode, name, *, expected_xid):
        # Native helper never returns raw UI values or screen pixels. No retry:
        # a timeout after an Invoke/SetValue may mean it has already occurred.
        if not is_smoke_test(name, TEST_MESSAGE):
            raise AutoSelfError("self_chat_accessibility_unverified")
        try:
            _run("wine", "/opt/kakao/kakao-accessibility.exe", mode, name, timeout=10,expected_xid=expected_xid)
        except DesktopError as exc:
            reason = Reason.UIA_UNAVAILABLE
            if isinstance(exc, DesktopCommandError):
                reason = (Reason.HELPER_TIMEOUT if exc.kind == "timeout" else
                          _CODES.get(exc.returncode, reason))
            emit(Step.SEARCH, Event.UIA_REJECTED, reason=reason)
            if mode in {"tab", "search", "query", "open"} and isinstance(exc, DesktopCommandError) and exc.returncode in range(33,40):
                AccessibilitySelf._probe(name,expected_xid=expected_xid)
            raise AutoSelfError("self_chat_accessibility_unverified") from None
        emit(Step.SEARCH, Event.UIA_VERIFIED)

    @staticmethod
    def _probe(name, *, expected_xid):
        """Read-only, numeric evidence; never pass native output directly to logs."""
        fields = {"uia_descendants", "uia_header", "uia_tab", "msaa_examined",
                  "msaa_header", "msaa_tab", "msaa_search"}
        if not is_smoke_test(name, TEST_MESSAGE):
            return
        try:
            raw = _run("wine", "/opt/kakao/kakao-accessibility.exe", "probe", name, timeout=15,expected_xid=expected_xid)
            if len(raw) > 4096:
                return
            data = json.loads(raw)
            if not isinstance(data, dict):
                return
            nav = data.pop("nav", [])
            counts = data.pop("counts", [])
            if set(data) != fields or not all(type(x) is int and -1 <= x <= 10000 for x in data.values()):
                return
            if not isinstance(nav, list) or len(nav) > 24 or not all(
                isinstance(row,list) and len(row)==8 and all(type(x) is int and 0 <= x <= 100000 for x in row)
                and row[5] <= 3 and row[6] <= 7 and row[7] <= 1 for row in nav
            ):
                return
            if counts:
                if not isinstance(counts,list) or len(counts)!=6 or not all(type(x) is int and 0<=x<=256 for x in counts):
                    return
                data["counts"] = counts
            if nav:
                data["nav"] = nav
            _write("KAKAO_UIA_PROBE", {**data, **correlation()})
        except (DesktopError, ValueError, TypeError):
            return

    def open(self, name, *, authorize):
        with phase(Phase.ACTIVATE_CLIENT):
            authorize()
            shell = _main_shell()
            self.native.activate(shell,authorize=authorize)
        # Each native operation revalidates the foreground owning process.
        for mode, stage in (
            ("tab", Phase.UIA_TAB),
            ("search", Phase.FIND_SEARCH_FIELD),
            ("query", Phase.ENTER_QUERY),
            ("open", Phase.SELECT_ROOM),
        ):
            with phase(stage):
                authorize()
                self.native.guard(shell)
                self._call(mode, name,expected_xid=shell.id)
                if mode != "open":
                    self.native.guard(shell)
                    time.sleep(.6)
        with phase(Phase.VERIFY_NEW_WINDOW):
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline:
                try:
                    focus = verified_new_foreground(name)
                except RoomTargetError as exc:
                    if exc.code != "room_not_found":
                        raise
                else:
                    if focus.window == shell.id or (focus.pid, focus.process_start) != (shell.pid, shell.process_start):
                        break
                    authorize()
                    self._call("composer", name,expected_xid=focus.window)  # Empty focused edit only.
                    actual = current_focus()
                    if (actual.window, actual.title, actual.pid, actual.process_start) == (
                        focus.window, name, focus.pid, focus.process_start
                    ):
                        assert_unique_room(name, actual)
                        return actual
                    break
                time.sleep(.2)
            raise AutoSelfError("self_chat_native_title_unverified")

    def verify_draft(self, name, focus):
        if current_focus() != focus:
            raise AutoSelfError("self_chat_accessibility_unverified")
        self._call("draft", name,expected_xid=focus.window)
        if current_focus() != focus:
            raise AutoSelfError("self_chat_accessibility_unverified")

    def send(self, name, focus, *, before_dispatch):
        # OCR and clipboard readback are deliberately absent. The native UIA
        # value must exactly match the fixed test message, twice.
        self.verify_draft(name, focus)
        before_dispatch()
        self.verify_draft(name, focus)
        try:
            self.desktop.press("Return")
        except DesktopError:
            raise SendUnconfirmed() from None
