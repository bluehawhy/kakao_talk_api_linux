"""Explicit, read-only provider diagnostics of the current room's writable Edit.

Unlike history reads this samples the draft. It never issues an action ticket,
changes focus, resizes, types, reads the clipboard, or logs the draft string.
"""
from __future__ import annotations

import json

from app.desktop.desktop_control import DesktopError, _run
from app.handler.internal_draft import composer_rect, _rect_spec
from app.selftest.caret_review import _parse_facts
from app.uia.accessibility_overlay import align_snapshot, parse



CONTAINER_SOURCES = {"uia_current_name", "uia_name_property", "uia_value_property",
                     "uia_value_pattern", "uia_text", "legacy_name", "legacy_value"}
CONTAINER_STATES = {"read", "missing", "ambiguous", "unavailable", "protected_or_changed"}


def _container_reads(raw, data, edit_rect):
    if not isinstance(raw, list) or len(raw) != 2:
        raise DesktopError("composer_diagnostic_unavailable")
    result = []
    seen = set()
    for node in raw:
        if (not isinstance(node, dict) or set(node) != {"role", "state", "rect", "sources"} or
                type(node["role"]) is not int or node["role"] not in (50033, 50026) or
                node["role"] in seen or not isinstance(node["state"], str) or node["state"] not in CONTAINER_STATES):
            raise DesktopError("composer_diagnostic_unavailable")
        role = node["role"]
        seen.add(role)
        if node["state"] != "read":
            if node["rect"] is not None or node["sources"] != []:
                raise DesktopError("composer_diagnostic_unavailable")
            result.append({**node, "row_id": None, "relation": None})
            continue
        rect = node["rect"]
        if (not isinstance(rect, list) or len(rect) != 4 or any(type(v) is not int for v in rect) or
                not (rect[0] <= edit_rect[0] < edit_rect[2] <= rect[2] and
                     rect[1] <= edit_rect[1] < edit_rect[3] <= rect[3])):
            raise DesktopError("composer_diagnostic_unavailable")
        candidates = [row[0] for row in data["rows"] if row[5] == role and
                      list(composer_rect(data, row)) == rect]
        if len(candidates) != 1:
            # The selector is not a durable UIA ID. Do not attach old values
            # to a newly changed or ambiguous row number.
            result.append({"role": role, "state": "unavailable", "rect": None,
                           "sources": [], "row_id": None, "relation": None})
            continue
        sources = node["sources"]
        if not isinstance(sources, list) or len(sources) != len(CONTAINER_SOURCES):
            raise DesktopError("composer_diagnostic_unavailable")
        names = set()
        for item in sources:
            if (not isinstance(item, dict) or set(item) != {"source", "status", "length", "text"} or
                    not isinstance(item["source"], str) or item["source"] not in CONTAINER_SOURCES or item["source"] in names or
                    not isinstance(item["status"], str) or item["status"] not in {"read", "empty", "unavailable", "conflict", "rejected"} or
                    type(item["length"]) is not int):
                raise DesktopError("composer_diagnostic_unavailable")
            names.add(item["source"])
            length = item["length"]
            text = item["text"]
            if item["status"] in {"read", "empty"}:
                if (not isinstance(text, str) or not 0 <= length <= 2048 or
                        len(text.encode("utf-16-le")) // 2 != length or (item["status"] == "empty") != (not text)):
                    raise DesktopError("composer_diagnostic_unavailable")
            elif text is not None or not -1 <= length <= 2147483647:
                raise DesktopError("composer_diagnostic_unavailable")
        result.append({**node, "row_id": candidates[0], "relation": "geometry_contains_edit"})
    return result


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
    native = _run("wine", "/opt/kakao/kakao-accessibility.exe",
                  "inspect_room_composer_sources", title, _rect_spec(rect),
                  expected_xid=window, timeout=18)
    if len(native) > 262144:
        raise DesktopError("composer_diagnostic_unavailable")
    payload = json.loads(native)
    if not isinstance(payload, dict):
        raise DesktopError("composer_diagnostic_unavailable")
    containers = _container_reads(payload.pop("containers", None), data, rect)
    facts = _parse_facts(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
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
              "send_enabled": facts["send_enabled"], "containers": containers}
    # Only receipt statuses, not any draft, name, text or credentials.
    print("KAKAO_COMPOSER_DIAGNOSTIC", state, "sources",
          {item["source"]: item["status"] for item in facts["sources"]},
          "containers", {node["role"]: {"state": node["state"],
              "sources": {item["source"]: item["status"] for item in node["sources"]}} for node in containers}, flush=True)
    return result
