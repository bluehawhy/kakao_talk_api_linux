"""Read-only structure and sample evidence for the already-open owner chat."""
import json
import os

from app.auto_self_room import _geometry
from app.closed_room_target import Shell
from app.desktop_control import DesktopError, _run, desktop_transaction
from app.internal_draft import current_focus


def parse(raw, geometry):
    if len(raw) > 40_000:
        raise ValueError("oversized")
    data = json.loads(raw)
    if not isinstance(data, dict) or set(data) != {"bounds", "complete", "rows"}:
        raise ValueError("invalid tree")
    bounds, complete, rows = (data[k] for k in ("bounds", "complete", "rows"))
    if not (isinstance(bounds, list) and len(bounds) == 4 and all(type(v) is int for v in bounds)
            and all(abs(a-b) <= 4 for a,b in zip(bounds, geometry))):
        raise DesktopError("accessibility_geometry_mismatch")
    if type(complete) is not bool or not isinstance(rows, list) or not 1 <= len(rows) <= 256:
        raise ValueError("invalid tree")
    for i, row in enumerate(rows):
        if (not isinstance(row, list) or len(row) != 11 or any(type(v) is not int for v in row)
                or (row[0] != -1 if i == 0 else not 0 <= row[0] < i)
                or any(v not in (0,1) for v in row[6:10]) or not 0 <= row[10] <= 15):
            raise ValueError("invalid node")
    return {"view":"ControlView","bounds":bounds,"complete":complete,
            "columns":["parent","control_type","x","y","width","height","visible","has_name",
                       "has_text_pattern","has_document_text","sample_bits"],"rows":rows}


def inspect(hybrid, authorize):
    with desktop_transaction(timeout=5):
        authorize()
        room = current_focus()
        if room.title != os.environ.get("KAKAO_WEB_AUTO_SELF_CHAT_NAME") or not room.title:
            raise DesktopError("self_room_required_for_tree")
        hybrid._guard_room(room, authorize)
        size = hybrid.desktop.window_geometry(room.window)
        shell = Shell(room.window, room.pid, room.process_start, room.title, size["width"], size["height"])
        before = _geometry(shell)
        data = parse(_run("wine","/opt/kakao/kakao-accessibility.exe","inspect_chat_tree",room.title,timeout=16), before)
        hybrid._guard_room(room, authorize)
        if _geometry(shell) != before:
            raise DesktopError("accessibility_window_changed")
        authorize()
        return data
