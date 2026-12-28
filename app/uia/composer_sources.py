"""Explicit, read-only provider diagnostics of the current room's writable Edit.

Unlike history reads this samples the draft. It never issues an action ticket,
changes focus, resizes, types, reads the clipboard, or logs the draft string.
"""
from __future__ import annotations

import json

from app.desktop.desktop_control import DesktopError, DesktopCommandError, _run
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



MAX_PROBES = 3
VALUE_SOURCES = {"uia_value_property", "uia_value_pattern", "uia_text",
                 "legacy_value", "msaa_value", "win32_value"}
READ_PATHS = {
    "msaa": {"focus", "no_focus", "root", "incomplete", "no_match", "ambiguous"},
    "win32": {"native", "no_handle", "exact_rect", "ambiguous"},
}
PLACEHOLDERS = {"메시지 입력", "Type a message"}


def _value_observation(facts):
    """Reconcile direct reads. An empty Name and a placeholder are never values."""
    sources = {s["source"]: s for s in facts["sources"]}
    direct = [s for s in facts["sources"] if s["source"] in VALUE_SOURCES]
    read = [s for s in direct if s["status"] in {"read", "empty"}]
    values = {s["text"] for s in read}
    if len(values) > 1 or any(s["status"] in {"conflict", "rejected"} for s in direct):
        state = "conflict"
    elif not values:
        state = "unavailable"
    else:
        state = "empty" if values == {""} else "nonempty"
    # The native diagnostic compares against the empty string. A disagreement
    # must not turn a missing receipt into a claim of a verified empty draft.
    reported = {"different": "nonempty", "exact": "empty"}.get(facts["value_state"], facts["value_state"])
    if state != reported:
        state = "conflict"

    hint = "none"
    if state == "unavailable":
        child = sources["child_name"]
        placeholder = child["status"] == "read" and child["text"] in PLACEHOLDERS
        enabled = facts["send_enabled"] if facts["send_button_count"] == 1 else None
        if placeholder:
            hint = ("contradictory" if enabled is True else
                    "likely_empty" if enabled is False else "placeholder")
        elif enabled is True:
            hint = "send_enabled"
    return {"value_state": state, "value_sources": [s["source"] for s in read], "draft_hint": hint}


# Private diagnostic stage codes in native/patches/wine-11.8-edit.patch. A second
# observation can explain missing text, but must never supply a value.
_PROBE_STAGES = ("not_observed", "guard_blocked", "pattern_failed", "no_pattern",
                 "interface_failed", "read_failed", "null_bstr", "oversize", "returned")


def _probe(target, authorize, recheck, data, rect):
    """Read a new exact geometry candidate. A rejected provider supplies no value."""
    recheck(target, authorize)
    try:
        native = _run("wine", "/opt/kakao/kakao-accessibility.exe",
                      "inspect_room_composer_sources", target.focus.title, _rect_spec(rect),
                      expected_xid=target.focus.window, timeout=18)
    except DesktopCommandError as exc:
        # No native stdout or exception messages leave this path.
        state = ("native_timeout" if exc.kind == "timeout" else
                 "native_candidate_rejected" if exc.kind == "exit" and exc.returncode == 92 else
                 "native_unavailable")
        recheck(target, authorize)
        return {"state":state,"sources":[]}
    except (DesktopError,ValueError,OSError):
        recheck(target, authorize)
        return {"state":"native_unavailable","sources":[]}
    try:
        if len(native) > 262144:
            raise ValueError
        payload = json.loads(native)
        if not isinstance(payload, dict):
            raise ValueError
        stages = payload.pop("probe_stages", [0, 0])
        if (not isinstance(stages, list) or len(stages) != 2 or
                any(type(code) is not int or not 0 <= code < len(_PROBE_STAGES) for code in stages)):
            raise ValueError
        probe_stages = dict(zip(("value", "document"), (_PROBE_STAGES[code] for code in stages)))
        calls = payload.pop("provider_calls", {})
        if (not isinstance(calls, dict) or (calls and (
                set(calls) != {"value_hr", "document_hr", "text_path"} or
                calls["text_path"] not in {"none", "text_pattern", "provider_document"} or
                any(type(calls[k]) is not int or not -(2**31) <= calls[k] < 2**31
                    for k in ("value_hr", "document_hr"))))):
            raise ValueError
        paths = payload.pop("read_paths", {})
        if not isinstance(paths, dict) or (paths and
                (paths.keys() != READ_PATHS.keys() or
                 any(value not in READ_PATHS[key] for key, value in paths.items()))):
            raise ValueError
        containers = _container_reads(payload.pop("containers", None), data, rect)
        facts = _parse_facts(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        if not facts["eligible"]:
            raise ValueError
    except (DesktopError,ValueError,TypeError,KeyError,UnicodeError):
        recheck(target, authorize)
        return {"state":"native_receipt_invalid","sources":[]}
    recheck(target, authorize)
    # Distinct, individually rebound rectangles may have several safe Edit
    # candidates. This is a provider observation, not a write authorization.
    observation = _value_observation(facts)
    result = {"state":"read","native_candidate_count":facts["candidate_count"], **observation,
              "read_paths":paths,"provider_calls":calls,"probe_stages":probe_stages,
              "sources":facts["sources"],"focus_proof":facts["focus_proof"],"pointer":facts["pointer"],
              "send_button_count":facts["send_button_count"],"send_enabled":facts["send_enabled"],
              "containers":containers}
    print("KAKAO_COMPOSER_DIAGNOSTIC", observation["value_state"], "paths", paths, "calls", calls, "stages", probe_stages,
          "hint", observation["draft_hint"], "sources",
          {item["source"]: item["status"] for item in facts["sources"]},
          "containers", {node["role"]: {"state": node["state"],
              "sources": {item["source"]: item["status"] for item in node["sources"]}} for node in containers}, flush=True)
    return result


def inspect(target, authorize, recheck):
    if target is None or target.scope != "room" or not target.native.foreground:
        raise DesktopError("composer_diagnostic_room_required")
    authorize()
    recheck(target, authorize)
    raw = _run("wine", "/opt/kakao/kakao-accessibility.exe", "inspect_room", target.focus.title,
               expected_xid=target.focus.window, timeout=8)
    data = parse(raw, room=True)
    # UIA/Win32 may include a decoration strip beyond the X11 maximum-size
    # client. Verify the original exact native bounds and the independently
    # aligned bounds, but do not discard a readable full-width Edit merely
    # because its border lies outside the aligned screenshot intersection.
    if tuple(data["bounds"])!=target.native.rect:
        raise DesktopError("accessibility_window_changed")
    aligned=align_snapshot(data,target.rect)
    aligned_ids={row[0] for row in aligned["rows"]}
    _, _, width, height = data["bounds"]
    # Show all Edit geometry, not just the heuristic candidates. A synthetic
    # native row and UIA row can occupy exactly the same rectangle; group
    # them without choosing a row ID or treating either as definitely writable.
    groups = {}
    for row in data["rows"]:
        if row[5] != 50004:
            continue
        rect = composer_rect(data,row)
        candidate = (row[2] >= height * .60 and row[3] >= width / 3 and row[4] >= 17 and
                     (row[2] >= height * .65 or row[2]+row[4]/2 >= height * .72))
        group = groups.setdefault(rect,{"rect":list(rect),"row_ids":[],"footer_geometry":candidate,
                                        "in_aligned_view":row[0] in aligned_ids,
                                        "state":"outside_footer_geometry","sources":[]})
        group["row_ids"].append(row[0])
    possible=[(rect,g) for rect,g in groups.items() if g["footer_geometry"]]
    # The order is provider order, not an arbitrary assertion of the actual
    # composer. Each eligible rectangle gets at most one diagnostic read.
    probes=0
    for rect,g in possible:
        if probes>=MAX_PROBES:
            g["state"]="probe_limit";continue
        probes+=1
        g.update(_probe(target,authorize,recheck,data,rect))
    if not probes:
        recheck(target,authorize)
    candidates=list(groups.values())
    print("KAKAO_COMPOSER_CANDIDATES","edit_rows",sum(len(g["row_ids"]) for g in candidates),
          "rectangles",len(candidates),"footer",len(possible),"probes",probes,
          "states",[g["state"] for g in candidates],flush=True)
    if len(possible)==1:
        rect,candidate=possible[0]
        # Extended geometry is a diagnostic observation, not an assertion
        # that the tall Edit is the unique current composer.
        if (rect[1]-data["bounds"][1]>=height*.65 and len(candidate["row_ids"])==1 and candidate["state"]=="read" and
                candidate["native_candidate_count"] in (0,1)):
            # Preserve the original unique provider response for callers.
            return {"active_window":target.public(),"row_id":candidate["row_ids"][0],
                    **{k:v for k,v in candidate.items() if k not in {"row_ids","footer_geometry","in_aligned_view","native_candidate_count"}},
                    "bounds":data["bounds"],"aligned_bounds":aligned["bounds"],
                    "edit_geometry":[{k:g[k] for k in ("rect","row_ids","footer_geometry","in_aligned_view","state")} for g in candidates]}
    # Incomplete or multiple results are observations rather than exceptions.
    # No aggregate draft value is asserted, no candidate auto-selected.
    return {"state":"candidates","active_window":target.public(),"bounds":data["bounds"],
            "aligned_bounds":aligned["bounds"],"footer_candidate_count":len(possible),"native_probe_count":probes,"candidates":candidates,
            "reason":"no_footer_geometry" if not possible else
                     "multiple_or_duplicate_geometry" if len(possible)>1 or len(possible[0][1]["row_ids"])>1 else
                     "extended_footer_geometry" if possible[0][0][1]-data["bounds"][1]<height*.65 else
                     "provider_unavailable_or_multiple"}
