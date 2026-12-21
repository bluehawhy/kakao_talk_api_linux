"""Maximize only a verified foreground Kakao window via Openbox's EWMH API."""
from collections import OrderedDict
from dataclasses import dataclass
import time
import re

from app.closed_room_target import ClosedRoomError, shell_identity
from app.desktop_control import DesktopCommandError, DesktopError, _run, desktop_transaction
from app.internal_draft import current_focus
from app.named_chat import NamedChatError


@dataclass(frozen=True)
class Window:
    xid: int
    pid: int
    started: str
    title: str


@dataclass(frozen=True)
class Geometry:
    area: tuple[int, int, int, int]
    outer: tuple[int, int, int, int]
    client_size: tuple[int, int]

    def covers(self):
        x, y, w, h = self.area
        return all(abs(a - b) <= 3 for a, b in zip(self.outer, (x, y, x + w, y + h)))


# Bounded, process-local, keyed to the verified native window identity.
_RESTORE_BOUNDS = OrderedDict()


def foreground_kakao():
    try:
        xid = int(_run("xdotool","getactivewindow",timeout=2))
        try:
            shell = shell_identity(xid,focused=True)
            return Window(shell.id,shell.pid,shell.process_start,shell.title)
        except ClosedRoomError:
            focus=current_focus()
            if focus.window != xid:
                raise NamedChatError("maximize_target_changed")
            return Window(focus.window,focus.pid,focus.process_start,focus.title)
    except (DesktopError,ValueError,OSError):
        raise NamedChatError("maximize_target_unverified") from None


def _maximized(xid):
    raw=_run("xprop","-notype","-id",hex(xid),"_NET_WM_STATE",timeout=2)
    prefix, sep, values=raw.decode("ascii",errors="replace").partition("=")
    if not sep or prefix.strip()!="_NET_WM_STATE":
        return False
    atoms={v.strip() for v in values.split(",")}
    return {"_NET_WM_STATE_MAXIMIZED_VERT","_NET_WM_STATE_MAXIMIZED_HORZ"} <= atoms


def maximize(approve, *, expected=None):
    """Check the same process/window before dispatch and confirm both state atoms."""
    with desktop_transaction(timeout=5):
        approve()
        target=foreground_kakao()
        if expected is not None and target!=Window(expected.window,expected.pid,expected.process_start,expected.title):
            raise NamedChatError("maximize_target_changed")
        try:
            already=_maximized(target.xid)
            if foreground_kakao()!=target:
                raise NamedChatError("maximize_target_changed")
            if already:
                return {"state":"already_maximized"}
            approve()
            if foreground_kakao()!=target:
                raise NamedChatError("maximize_target_changed")
            _run("wmctrl","-i","-r",hex(target.xid),"-b",
                 "add,maximized_vert,maximized_horz",timeout=2)
            for _ in range(10):
                if foreground_kakao()!=target:
                    raise NamedChatError("maximize_target_changed")
                if _maximized(target.xid):
                    if foreground_kakao()!=target:
                        raise NamedChatError("maximize_target_changed")
                    return {"state":"maximized"}
                time.sleep(.1)
        except (DesktopError,OSError):
            raise NamedChatError("maximize_unavailable") from None
        raise NamedChatError("maximize_unconfirmed")


def _window_atoms(xid):
    """Distinguish normal/partial/full maximize from an unreadable X11 state."""
    raw = _run("xprop", "-notype", "-id", hex(xid), "_NET_WM_STATE", timeout=2)
    line = raw.decode("ascii", errors="replace").strip()
    if line in {"_NET_WM_STATE: not found.", "_NET_WM_STATE: no such atom on any window."}:
        return frozenset()
    prefix, sep, value = line.partition("=")
    if not sep or prefix.strip() != "_NET_WM_STATE":
        raise NamedChatError("window_state_unverified")
    return frozenset(a.strip() for a in value.split(",") if a.strip())


def _window_axes(xid):
    atoms = _window_atoms(xid)
    return frozenset(a for a in ("vert", "horz") if "_NET_WM_STATE_MAXIMIZED_" + a.upper() in atoms)


def _integers(raw, name):
    prefix, sep, value = raw.partition("=")
    if not sep or prefix.strip() != name:
        return ()
    try:
        return tuple(int(part.strip()) for part in value.split(","))
    except ValueError:
        return ()


def _measure_geometry(xid):
    """Return the current desktop work area and visible native frame."""
    # The project runs one Xvfb screen. EWMH workarea accounts for desktop panels.
    root = _run("xprop", "-root", "-notype", "_NET_CURRENT_DESKTOP", "_NET_WORKAREA",
                timeout=1.5).decode("ascii", errors="replace").splitlines()
    props = {line.partition("=")[0].strip(): line for line in root}
    current = _integers(props.get("_NET_CURRENT_DESKTOP", ""), "_NET_CURRENT_DESKTOP")
    all_areas = _integers(props.get("_NET_WORKAREA", ""), "_NET_WORKAREA")
    if len(current) != 1 or not 0 <= current[0] < len(all_areas) // 4 or len(all_areas) % 4:
        return None
    offset = current[0] * 4
    ax, ay, aw, ah = all_areas[offset:offset + 4]
    if aw < 100 or ah < 100:
        return None
    info = _run("env", "LC_ALL=C", "xwininfo", "-id", hex(xid), timeout=1.5).decode("ascii", errors="replace")
    fields = dict(re.findall(r"^\s*(Absolute upper-left X|Absolute upper-left Y|Width|Height):\s*(-?\d+)\s*$", info, re.M))
    if len(fields) != 4 or not re.search(r"^\s*Map State:\s*IsViewable\s*$", info, re.M):
        return None
    x, y, w, h = (int(fields[key]) for key in ("Absolute upper-left X", "Absolute upper-left Y", "Width", "Height"))
    if w <= 0 or h <= 0:
        return None
    extents = _run("xprop", "-notype", "-id", hex(xid), "_NET_FRAME_EXTENTS",
                   timeout=1.5).decode("ascii", errors="replace")
    frame = _integers(extents.strip(), "_NET_FRAME_EXTENTS")
    if len(frame) == 4 and all(0 <= n <= 150 for n in frame):
        left, right, top, bottom = frame
    else:
        left = right = top = bottom = 0
    outer = (x - left, y - top, x + w + right, y + h + bottom)
    return Geometry((ax, ay, aw, ah), outer, (w, h))


def _covers_workarea(xid):
    geometry = _measure_geometry(xid)
    return None if geometry is None else geometry.covers()


def _effective_axes(xid):
    try:
        axes = _window_axes(xid)
    except (NamedChatError, DesktopError, OSError):
        axes = None
    if axes is not None and len(axes) == 2:
        return axes, "window_manager"
    try:
        covers = _covers_workarea(xid)
    except (DesktopError, OSError):
        covers = None
    if covers is True:
        return frozenset({"vert", "horz"}), "window_geometry"
    if axes is not None:
        return axes, "window_manager"
    if covers is False:
        return frozenset(), "window_geometry"
    raise NamedChatError("window_state_unverified")


def _remember_normal(target, geometry):
    if geometry is None or geometry.covers():
        return
    ax, ay, aw, ah = geometry.area
    l, t, r, b = geometry.outer
    if ax <= l < r <= ax + aw and ay <= t < b <= ay + ah:
        _RESTORE_BOUNDS[target] = geometry
        _RESTORE_BOUNDS.move_to_end(target)
        if len(_RESTORE_BOUNDS) > 32:
            _RESTORE_BOUNDS.popitem(last=False)


def _safe_geometry(xid):
    try:
        return _measure_geometry(xid)
    except (DesktopError, OSError):
        return None


def _shrunk(initial, changed):
    if changed is None or changed.area != initial.area or changed.covers():
        return False
    l, t, r, b = initial.outer
    cl, ct, cr, cb = changed.outer
    return r - l - (cr - cl) >= 16 or b - t - (cb - ct) >= 16


def _resize_for_restore(target, guard, observe):
    """Restore real dimensions when clearing maximize atoms didn't move the window."""
    guard()
    initial = _safe_geometry(target.xid)
    guard()
    if initial is None or not initial.covers():
        return False

    # Native fullscreen suppresses normal resize requests. Clear it only
    # when the window manager explicitly reports that state.
    try:
        if "_NET_WM_STATE_FULLSCREEN" in _window_atoms(target.xid):
            guard()
            _run("wmctrl", "-i", "-r", hex(target.xid), "-b", "remove,fullscreen", timeout=2)
            for _ in range(6):
                if not observe():
                    changed = _safe_geometry(target.xid)
                    guard()
                    if _shrunk(initial, changed):
                        return True
                time.sleep(.1)
    except (DesktopError, OSError):
        pass
    except NamedChatError as exc:
        if exc.code != "window_state_unverified":
            raise

    # Before the one resize, re-check the precise window and work area.
    guard()
    current = _safe_geometry(target.xid)
    guard()
    if current is None or current.area != initial.area or not current.covers():
        return False
    old = _RESTORE_BOUNDS.get(target)
    if old is not None and old.area == current.area:
        left, top, _, _ = old.outer
        width, height = old.client_size
    else:
        x, y, w, h = current.area
        left, top, width, height = x + w // 6, y + h // 8, w * 2 // 3, h * 3 // 4
    guard()
    try:
        _run("wmctrl", "-i", "-r", hex(target.xid), "-e",
             f"0,{left},{top},{width},{height}", timeout=2)
    except (DesktopError, OSError):
        return False
    for _ in range(10):
        if not observe():
            changed = _safe_geometry(target.xid)
            guard()
            if _shrunk(initial, changed):
                _remember_normal(target, changed)
                print("KAKAO_WINDOW_MODE restored_by_geometry", flush=True)
                return True
        time.sleep(.1)
    return False



def _native_window(target, action):
    return _run("wine", "/opt/kakao/kakao-accessibility.exe",
                "window_" + action, target.title, timeout=3).strip()


def _native_zoomed(target):
    try:
        value = _native_window(target, "state")
        return True if value == b"maximized" else False if value == b"normal" else None
    except (DesktopError, OSError):
        return None


def _try_native_restore(target):
    try:
        return _native_window(target, "restore") == b"restored"
    except (DesktopError, OSError):
        return False


def close_active(approve):
    """Ask the verified foreground Kakao window to close once, without killing it."""
    with desktop_transaction(timeout=5):
        approve()
        target = foreground_kakao()
        approve()
        if foreground_kakao() != target:
            raise NamedChatError("close_target_changed")
        try:
            if _native_window(target, "close") == b"closed":
                return {"state": "closed"}
        except DesktopCommandError as exc:
            code = {32: "close_target_changed", 61: "close_unavailable",
                    62: "close_unconfirmed"}.get(exc.returncode, "close_unconfirmed")
            raise NamedChatError(code) from None
        except (DesktopError, OSError):
            raise NamedChatError("close_unavailable") from None
        raise NamedChatError("close_unconfirmed")


def display_mode(approve, action=None, *, expected=None):
    """Read or set the foreground Kakao window's real two-axis maximize state."""
    with desktop_transaction(timeout=5):
        approve()
        target = foreground_kakao()
        if expected is not None and target != expected:
            raise NamedChatError("maximize_target_changed")
        logged_geometry = False

        def guard():
            approve()
            if foreground_kakao() != target:
                raise NamedChatError("maximize_target_changed")

        def observe():
            nonlocal logged_geometry
            guard()
            axes, evidence = _effective_axes(target.xid)
            guard()
            if evidence == "window_geometry" and len(axes) == 2 and not logged_geometry:
                print("KAKAO_WINDOW_MODE verified_by_workarea", flush=True)
                logged_geometry = True
            return axes

        def result(state, axes, reason=None):
            mode = "maximized" if len(axes) == 2 else "partial" if axes else "normal"
            return {"state": state, "mode": mode, **({"reason": reason} if reason else {})}

        try:
            before = observe()
        except NamedChatError as exc:
            if exc.code != "window_state_unverified":
                raise
            guard()
            native = _native_zoomed(target)
            guard()
            if native is None:
                raise
            before = frozenset({"vert", "horz"}) if native else frozenset()
        if len(before) != 2 or action == "restore":
            native_before = _native_zoomed(target)
            guard()
        else:
            native_before = None
        if native_before:
            before = frozenset({"vert", "horz"})
        if action is None:
            return result("observed", before)
        wanted = frozenset({"vert", "horz"}) if action == "maximize" else frozenset()
        if before == wanted:
            return result("unchanged", before)
        if action == "restore" and native_before:
            guard()
            if _try_native_restore(target):
                guard()
                if not observe():
                    print("KAKAO_WINDOW_MODE restored_by_native", flush=True)
                    return result("changed", frozenset())
        if action == "maximize" and not before:
            normal = _safe_geometry(target.xid)
            guard()
            _remember_normal(target, normal)
        baseline = _safe_geometry(target.xid) if action == "restore" else None
        guard()
        operator = "add" if action == "maximize" else "remove"
        command_failed = False
        try:
            _run("wmctrl", "-i", "-r", hex(target.xid), "-b",
                 operator + ",maximized_vert,maximized_horz", timeout=2)
        except (DesktopError, OSError):
            command_failed = True
        after = before
        for _ in range(10):
            after = observe()
            if after == wanted:
                if native_before:
                    if _native_zoomed(target) is not False:
                        break
                    guard()
                if baseline is None or not baseline.covers():
                    return result("changed", after)
                smaller = _safe_geometry(target.xid)
                guard()
                if _shrunk(baseline, smaller):
                    return result("changed", after)
            time.sleep(.1)
        if action == "restore" and _resize_for_restore(target, guard, observe):
            if not native_before or _native_zoomed(target) is False:
                guard()
                return result("changed", frozenset())
        if action == "restore":
            after = observe()
            if _native_zoomed(target):
                guard()
                after = frozenset({"vert", "horz"})
        elif action == "maximize":
            guard()
            try:
                native_changed = _native_window(target, "maximize") == b"maximized"
            except (DesktopError, OSError):
                native_changed = False
            guard()
            if native_changed or _native_zoomed(target):
                guard()
                return result("changed", wanted)
        reason = "window_manager_command_failed" if command_failed else (
            "window_maximize_not_applied" if action == "maximize" else "window_restore_not_applied")
        return result("blocked", after, reason)



def ensure_for_work(approve, expected):
    """Never proceed with a chat action unless its exact window is maximized."""
    try:
        status = display_mode(approve, "maximize", expected=expected)
    except NamedChatError as exc:
        if exc.code in {"maximize_target_unverified", "maximize_target_changed"}:
            raise NamedChatError("task_window_changed") from None
        raise NamedChatError("task_maximize_unconfirmed") from None
    except (DesktopError, OSError):
        raise NamedChatError("task_maximize_unconfirmed") from None
    if status["mode"] != "maximized" or status["state"] not in {"changed", "unchanged"}:
        raise NamedChatError("task_maximize_unconfirmed")
    return status


REPAINT_SHORTCUT = "ctrl+alt+F10"
_FULL_AXES = frozenset({"vert", "horz"})


def repaint_shortcut(approve, expected):
    """Resize and return to the original bounds, without replaying UI actions."""
    with desktop_transaction(timeout=5):
        def guard():
            approve()
            if foreground_kakao() != expected:
                raise NamedChatError("render_window_changed")

        def measure():
            guard()
            atoms = _window_atoms(expected.xid)
            geometry = _safe_geometry(expected.xid)
            guard()
            if geometry is None or atoms & {"_NET_WM_STATE_FULLSCREEN", "_NET_WM_STATE_HIDDEN",
                                           "_NET_WM_STATE_SHADED"}:
                raise NamedChatError("render_resize_unconfirmed")
            axes = frozenset(a for a in _FULL_AXES if "_NET_WM_STATE_MAXIMIZED_" + a.upper() in atoms)
            return axes, geometry

        def toggle():
            guard()
            # This is a WM binding, not a click or an application shortcut.
            _run("xdotool", "key", "--clearmodifiers", REPAINT_SHORTCUT, timeout=2)

        try:
            original, before = measure()
            if (original not in (frozenset(), _FULL_AXES) or
                    before.covers() != (original == _FULL_AXES)):
                raise NamedChatError("render_resize_unconfirmed")
            opposite = frozenset() if original else _FULL_AXES
            toggle()
            for _ in range(10):
                axes, changed = measure()
                if axes == opposite and changed.area == before.area and changed.client_size != before.client_size:
                    break
                time.sleep(.1)
            else:
                # No proven resize; don't blindly send a second key.
                raise NamedChatError("render_resize_unconfirmed")
            time.sleep(.15)
            toggle()
            for _ in range(10):
                axes, final = measure()
                if axes == original and final == before:
                    print("KAKAO_RENDER shortcut_resize_restored", flush=True)
                    return
                time.sleep(.1)
            raise NamedChatError("render_restore_unconfirmed")
        except (DesktopError, OSError):
            raise NamedChatError("render_resize_unconfirmed") from None
