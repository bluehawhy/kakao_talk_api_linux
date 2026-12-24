"""Bounded, authenticated comparison of Wine Notepad and Kakao's search Edit.

Only fixed, synthetic queries are accepted. A native keyboard/paste event is
not proof that Kakao or Notepad accepted the input; the native receipt reports
each independently observed provider. Raw UIA/clipboard/text data never leave
the helper. This intentionally does not open a chat or send a message.
"""
from __future__ import annotations

import json
from typing import Literal

from app.desktop.desktop_control import DesktopControl, DesktopError, _run, desktop_transaction
from app.handler.auto_self_room import _main_shell
from app.uia.automatic_navigation import ActiveMain

CompareCase = Literal["keys", "keys_korean", "paste_ascii", "paste_korean"]
_CASES = {"keys": "abc", "keys_korean": "ㅁㅅㅋㅋ", "paste_ascii": "xyz", "paste_korean": "ㅁㅅㅋㅋ"}
_OBSERVATION_BOOL = frozenset({"foreground", "win32_focus", "uia_focus", "standard_edit"})
_OBSERVATION_VALUE = frozenset({"value", "name", "text", "win32"})
_ATTEMPT_BOOL = frozenset({"select_sent", "input_sent", "clipboard_prepared",
                           "clipboard_exact", "clipboard_after_select", "attempted"})


def _receipt(raw):
    # Do not allow arbitrary native stdout (names, clips, or error text) into
    # authenticated responses or logs. Even a new field requires review.
    if len(raw) > 4096:
        raise DesktopError("input_compare_receipt_invalid")
    try:
        r = json.loads(raw)
    except (ValueError, UnicodeError):
        raise DesktopError("input_compare_receipt_invalid") from None

    def boolean_fields(obj, keys):
        return all(type(obj.get(k)) is bool for k in keys)

    def observation(obj):
        return (type(obj) is dict and set(obj) == _OBSERVATION_BOOL | _OBSERVATION_VALUE | {"uia_role"}
                and boolean_fields(obj, _OBSERVATION_BOOL)
                and all(type(obj[k]) is int and obj[k] in {-1, 0, 1} for k in _OBSERVATION_VALUE)
                and type(obj["uia_role"]) is int and 0 <= obj["uia_role"] <= 60000)

    def target(obj):
        return (type(obj) is dict and set(obj) == _ATTEMPT_BOOL | {"before", "after"}
                and boolean_fields(obj, _ATTEMPT_BOOL)
                and observation(obj["before"]) and observation(obj["after"]))

    if (type(r) is not dict or set(r) != {"notepad", "kakao", "restored", "cleanup"}
            or not boolean_fields(r, {"restored", "cleanup"})
            or not target(r["kakao"]) or not target(r["notepad"])):
        raise DesktopError("input_compare_receipt_invalid")
    return r


def compare_inputs(case: CompareCase, authorize, *, invalidate=lambda: None):
    if case not in _CASES:
        raise DesktopError("input_compare_case_invalid")
    authorize()
    with desktop_transaction(timeout=5):
        shell = _main_shell(adaptive=True)
        active = ActiveMain(shell, authorize, DesktopControl())
        # No opening, clicking, focusing, maximizing, or search results here.
        # An explicitly opened and focused search field is a precondition.
        data, row = active.focused_search(_CASES[case])
        x, y, _, _ = data["bounds"]
        left, top, width, height = row[1:5]
        rect = ",".join(map(str, (x+left, y+top, x+left+width, y+top+height)))
        active.guard()
        invalidate()  # Previous numbered UIA rows cannot survive a window change.
        active.guard()
        try:
            raw = _run("wine", "/opt/kakao/kakao-accessibility.exe",
                       "diagnose_input_compare", case, rect,
                       timeout=40, expected_xid=shell.id)
            result = _receipt(raw)
        finally:
            invalidate()
        authorize()
        try:
            active.guard()
            same_active_main = True
        except DesktopError:
            same_active_main = False
        return {"state": "input_comparison_observed", "case": case,
                "same_active_main": same_active_main, **result}
