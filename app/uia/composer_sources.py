"""Explicit, read-only provider diagnostics of the current room's writable Edit.

Unlike history reads this samples the draft. It never issues an action ticket,
changes focus, resizes, types, reads the clipboard, or logs the draft string.
"""
from __future__ import annotations

from app.desktop.desktop_control import DesktopError, _run
from app.handler.internal_draft import composer_rect, _rect_spec
from app.selftest.caret_review import _parse_facts
from app.uia.accessibility_overlay import align_snapshot, parse


def inspect(target, authorize, recheck):
    if target is None or target.scope != "room" or not target.native.foreground:
        raise DesktopError("composer_diagnostic_room_required")
    authorize()
    recheck(target, authorize)
    window = target.focus.window
    title = target.focus.title
    raw = _run("wine", "/opt/kakao/kakao-accessibility.exe", "inspect_room", title,
               expected_xid=window, timeout=8)
    data = align_snapshot(parse(raw, room=True), target.rect)
    _, _, width, height = data["bounds"]
    # Reading does not require the old UIA navigation/point-ownership flag.
    # The second native call independently checks exact root, unique writable
    # Edit, positive non-password state, and unchanged rectangle.
    rows = [row for row in data["rows"] if row[5] == 50004 and
            row[2] >= height * .65 and row[3] >= width / 3 and row[4] >= 17]
    if len(rows) != 1:
        raise DesktopError("composer_diagnostic_candidate_ambiguous")
    row = rows[0]
    rect = composer_rect(data, row)
    recheck(target, authorize)
    facts = _parse_facts(_run("wine", "/opt/kakao/kakao-accessibility.exe",
                            "inspect_room_composer_sources", title, _rect_spec(rect),
                            expected_xid=window, timeout=12))
    if not facts["eligible"] or facts["candidate_count"] not in (0, 1):
        raise DesktopError("composer_diagnostic_candidate_ambiguous")
    recheck(target, authorize)
    # Native diagnostic compares to the empty string only to distinguish a
    # known nonempty provider from an unavailable one; not a send verdict.
    state = facts["value_state"]
    if state == "different":
        state = "nonempty"
    elif state == "exact":
        state = "empty"
    result = {"state": "read", "active_window": target.public(), "row_id": row[0],
              "rect": list(rect), "value_state": state,
              "sources": facts["sources"], "focus_proof": facts["focus_proof"],
              "pointer": facts["pointer"], "send_button_count": facts["send_button_count"],
              "send_enabled": facts["send_enabled"]}
    # Only receipt statuses, not any draft, name, text or credentials.
    print("KAKAO_COMPOSER_DIAGNOSTIC", state, "sources",
          {item["source"]: item["status"] for item in facts["sources"]}, flush=True)
    return result
