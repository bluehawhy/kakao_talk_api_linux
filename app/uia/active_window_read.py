"""Exact active Kakao read-only inspection, independent of room classification."""
import base64
from io import BytesIO
import json

from PIL import Image, ImageChops, ImageDraw

from app.desktop.desktop_control import DesktopControl, DesktopError, DesktopCommandError, _run
from app.uia.accessibility_overlay import _crop, _valid_list_name

_KEYS = {"bounds", "total", "rows", "names", "password_ids", "context_binding", "operation_facts"}
_SOURCES = {"uia_current_name", "uia_name_property", "legacy_iaccessible", "msaa_name"}
_STATES = {"read", "empty", "unavailable", "blocked_scope", "blocked_policy", "owner_unverified"}
_COUNTS = {"element_count", "visible_count", "header_count", "edit_count", "history_count", "button_count"}
_FACTS = _COUNTS | {"provider_available", "room_structure_verified", "native_edit_probe", "password_geometry_complete"}


def _require(condition):
    if not condition:
        raise ValueError("invalid active window diagnostic")


def parse(raw, target):
    """Check the native receipt against the independently verified root."""
    _require(len(raw) <= 2_000_000)
    data = json.loads(raw)
    _require(isinstance(data, dict) and set(data) == _KEYS)
    binding = data["context_binding"]
    expected = {"scope": "window", "x11_window": target.focus.window, "hwnd": target.native.hwnd,
                "win32_pid": target.native.pid, "foreground": True}
    _require(isinstance(binding, dict) and binding == expected and binding.get("foreground") is True and
             all(type(binding[k]) is int for k in ("x11_window", "hwnd", "win32_pid")))
    bounds = data["bounds"]
    _require(isinstance(bounds, list) and len(bounds) == 4 and all(type(v) is int for v in bounds)
             and tuple(bounds) == target.native.rect and 1 <= bounds[2] <= 4096 and 1 <= bounds[3] <= 4096)
    total, rows = data["total"], data["rows"]
    _require(type(total) is int and 0 <= total <= 256 and isinstance(rows, list) and len(rows) <= total)
    ids = set()
    for row in rows:
        _require(isinstance(row, list) and len(row) == 11 and all(type(v) is int for v in row))
        idx, x, y, w, h, role, visible, nav, label, actions, flags = row
        _require(1 <= idx <= total and idx not in ids and x >= 0 and y >= 0 and
                 1 <= w <= bounds[2] and 1 <= h <= bounds[3] and x+w <= bounds[2] and y+h <= bounds[3] and
                 0 <= role <= 100000 and visible in (0,1) and (nav,label,actions) == (0,0,0) and
                 0 <= flags <= 1048575)
        ids.add(idx)
    pwd = data["password_ids"]
    _require(isinstance(pwd, list) and all(type(v) is int and v in ids for v in pwd) and len(set(pwd)) == len(pwd))
    names, seen, units = data["names"], set(), 0
    _require(isinstance(names, list) and len(names) == len(ids))
    for entry in names:
        _require(isinstance(entry, dict) and set(entry) == {"id","status","source","name"})
        idx, status, source, name = (entry[k] for k in ("id","status","source","name"))
        _require(type(idx) is int and idx in ids and idx not in seen and isinstance(status,str) and status in _STATES
                 and (source is None or isinstance(source,str) and source in _SOURCES))
        seen.add(idx)
        if idx in pwd:
            entry.update(status="blocked_policy", source=None, name=None)
            continue
        if status == "read":
            _require(source is not None and _valid_list_name(name))
            units += len(name.encode("utf-16-le")) // 2
            _require(units <= 256*2048)
        elif status == "empty":
            _require(source is not None and name == "")
        else:
            _require(name is None and (source is None or status == "blocked_policy"))
    facts = data["operation_facts"]
    _require(isinstance(facts, dict) and set(facts) == _FACTS and facts["provider_available"] is True
             and type(facts["password_geometry_complete"]) is bool and type(facts["room_structure_verified"]) is bool and
             all(type(facts[k]) is int and 0 <= facts[k] <= total for k in _COUNTS) and
             facts["element_count"] == total and facts["visible_count"] <= len(rows)
             and facts["native_edit_probe"] in ("missing","ambiguous","unique_geometry"))
    return data


def inspect(target, authorize, recheck, *, image=False, control=None):
    """Read only: no action ticket, previous room pin, title uniqueness or structure requirement."""
    control = control or DesktopControl()
    if target.scope != "popup_or_unverified":
        raise DesktopError("accessibility_context_binding_unverified")
    def verify():
        authorize()
        recheck(target, authorize)
    def screenshot():
        if image:
            try:
                return control.screenshot_png()
            except (DesktopError, ValueError, OSError):
                return None
        return None
    verify()
    before = screenshot()
    try:
        raw = _run("wine", "/opt/kakao/kakao-accessibility.exe", "inspect_active_window_names",
                   target.focus.title, expected_xid=target.focus.window, timeout=16)
    except DesktopCommandError as exc:
        if exc.kind == "exit" and exc.returncode == 31:
            raise DesktopError("accessibility_provider_unavailable") from None
        raise
    data = parse(raw, target)
    verify()
    after = screenshot()
    verify()
    data.update(name_scope="verified_kakao_window", requested_scope="auto",
                active_window=target.public(), frame_stable=False)
    # Only pair stable pixels with the numeric tree as a normal preview.
    # Repainted pixels are still useful diagnostics, clearly separated from
    # proof, and the exact same HWND/XID/geometry is verified above.
    if not image:
        return data
    reason="capture_unavailable"
    if not data["operation_facts"]["password_geometry_complete"]:
        reason="password_geometry_unverified"
    else:
        try:
            x,y,w,h=data["bounds"]
            gx,gy,gw,gh=target.rect
            left,top=max(0,x,gx),max(0,y,gy)
            right,bottom=min(x+w,gx+gw),min(y+h,gy+gh)
            if left>=right or top>=bottom:
                reason="capture_geometry_unavailable"
            else:
                common=[left,top,right-left,bottom-top]
                def crop(frame):
                    try:
                        return _crop(frame,common) if frame is not None else None
                    except (ValueError,OSError):
                        return None
                first,last=crop(before),crop(after)
                sample=last if last is not None else first
                stable=(first is not None and last is not None and
                        ImageChops.difference(first,last).getbbox() is None)
                if sample is not None:
                    preview=Image.new("RGB",(w,h),"#dbe4ec")
                    preview.paste(sample,(left-x,top-y))
                    draw=ImageDraw.Draw(preview)
                    for idx,px,py,width,height,*_ in data["rows"]:
                        if idx in data["password_ids"]:
                            draw.rectangle((px,py,px+width-1,py+height-1),fill="#dbe4ec")
                    stream=BytesIO()
                    preview.save(stream,format="PNG")
                    data["frame_stable"]=stable
                    data["image_observed_rect"]=[left-x,top-y,right-left,bottom-top]
                    data["png" if stable else "diagnostic_png"]=base64.b64encode(stream.getvalue()).decode("ascii")
                    reason=("stable" if stable else "pixels_changed" if first is not None and last is not None
                            else "before_unavailable" if last is not None else "after_unavailable")
        except (ValueError,OSError):
            reason="capture_geometry_unavailable"
    if not data["frame_stable"]:
        data["diagnostic_preview_reason"]=reason
    print("KAKAO_UIA_DIAGNOSTIC_PREVIEW",reason,
          "image_present", "png" in data or "diagnostic_png" in data,flush=True)
    return data
