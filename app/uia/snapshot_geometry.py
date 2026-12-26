"""Project native XYWH rectangles into the X11 capture without scaling them."""
from app.desktop.desktop_control import DesktopError


def intersection(rect, viewport):
    """Return absolute XYWH, or None for an empty intersection."""
    x, y, w, h = rect
    vx, vy, vw, vh = viewport
    left, top = max(x, vx), max(y, vy)
    right, bottom = min(x + w, vx + vw), min(y + h, vy + vh)
    if left >= right or top >= bottom:
        return None
    return [left, top, right - left, bottom - top]


def aligned_bounds(data, geometry):
    x, y, w, h = data["bounds"]
    gx, gy, gw, gh = geometry
    edges = (x, y, x + w, y + h)
    x11 = (gx, gy, gx + gw, gy + gh)
    delta = max(abs(a - b) for a, b in zip(edges, x11))
    client = data.get("client_bounds")
    client_agrees = client is not None and all(abs(a - b) <= 16 for a, b in zip(client, geometry))
    if delta > 48 and not (client_agrees and delta <= 96):
        print("KAKAO_UIA bounds_mismatch", tuple(data["bounds"]), tuple(geometry),
              tuple(client) if client else None, flush=True)
        raise DesktopError("accessibility_geometry_mismatch")
    left, top = max(0, gx), max(0, gy)
    common = intersection(data["bounds"], (left, top, gx + gw - left, gy + gh - top))
    if common is None:
        raise DesktopError("accessibility_geometry_mismatch")
    return common


def validate_native_edit(data):
    """Optional geometry-only Win32 probe. It conveys no input or action proof."""
    if "room_native_edit_rect" not in data:
        return
    rect = data["room_native_edit_rect"]
    if (data["room_native_edit_probe"] != "unique_geometry" or
            not isinstance(rect, list) or len(rect) != 4 or any(type(v) is not int for v in rect)):
        raise ValueError("invalid UIA room native edit probe")
    _, top, width, height = data["bounds"]
    _, y, w, h = rect
    if (intersection(rect, data["bounds"]) != rect or w < width // 3 or h < 17 or
            y - top < height * 60 // 100 or y - top + h // 2 < height * 72 // 100):
        raise ValueError("invalid UIA room native edit probe")


def project_rows(data, viewport, *, room_comparison):
    """Actions and history require full containment. Only room previews may clip."""
    x, y = data["bounds"][:2]
    left, top = viewport[:2]
    rows, clipped = [], {}
    for row in data["rows"]:
        native = [x + row[1], y + row[2], row[3], row[4]]
        visible = intersection(native, viewport)
        if visible is None:
            continue
        if visible != native:
            if not room_comparison:
                continue
            clipped[row[0]] = native
        vx, vy, w, h = visible
        rows.append([row[0], vx - left, vy - top, w, h, *row[5:]])
    return rows, clipped


def include_native_edit(result, native):
    """Add a geometry-only display row if Wine omitted this exact Edit from UIA."""
    if native is None or result["total"] >= 256:
        return
    visible = intersection(native, result["bounds"])
    if visible is None:
        return
    left, top = result["bounds"][:2]
    clipped = result["_clipped_rows"]
    for row in result["rows"]:
        if row[5] == 50004 and clipped.get(row[0], [left + row[1], top + row[2], *row[3:5]]) == native:
            return
    idx = result["total"] + 1
    result["total"] = idx
    result["_native_edit_id"] = idx
    if visible != native:
        clipped[idx] = native
    x, y, w, h = visible
    result["rows"].append([idx, x - left, y - top, w, h, 50004, 1, 0, 0, 0, 0])
    result["names"].append({"id": idx, "status": "unavailable", "source": None, "name": None})
    result["room_edit_meta"].append([idx, -1, -1, -1])


def coordinate_context(data, geometry):
    ox, oy = geometry[:2]
    left, top = data["bounds"][:2]
    clipped = data.get("_clipped_rows", {})
    rows = []
    for idx, x, y, w, h, *_ in data["rows"]:
        ax, ay = left + x, top + y
        entry = {"id": idx, "window_relative": [ax - ox, ay - oy, w, h],
                 "absolute": [ax, ay, w, h]}
        if idx in clipped:
            entry.update(clipped=True, native_absolute=clipped[idx])
        if idx == data.get("_native_edit_id"):
            entry["source"] = "win32_edit_geometry"
        rows.append(entry)
    return {"x11_origin": [ox, oy], "aligned_origin": [left, top], "rows": rows}
