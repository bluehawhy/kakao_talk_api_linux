"""Maximize only a verified foreground Kakao window via Openbox's EWMH API."""
from dataclasses import dataclass
import time

from app.closed_room_target import ClosedRoomError, shell_identity
from app.desktop_control import DesktopError, _run, desktop_transaction
from app.internal_draft import current_focus
from app.named_chat import NamedChatError


@dataclass(frozen=True)
class Window:
    xid: int
    pid: int
    started: str
    title: str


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


def _window_axes(xid):
    """Distinguish normal/partial/full maximize from an unreadable X11 state."""
    raw = _run("xprop", "-notype", "-id", hex(xid), "_NET_WM_STATE", timeout=2)
    line = raw.decode("ascii", errors="replace").strip()
    if line in {"_NET_WM_STATE: not found.", "_NET_WM_STATE: no such atom on any window."}:
        return frozenset()
    prefix, sep, value = line.partition("=")
    if not sep or prefix.strip() != "_NET_WM_STATE":
        raise NamedChatError("window_state_unverified")
    atoms = {a.strip() for a in value.split(",")}
    return frozenset(a for a in ("vert", "horz") if "_NET_WM_STATE_MAXIMIZED_" + a.upper() in atoms)


def display_mode(approve, action=None):
    """Read or set the foreground Kakao window's real two-axis maximize state."""
    with desktop_transaction(timeout=5):
        approve()
        target = foreground_kakao()

        def observe():
            approve()
            if foreground_kakao() != target:
                raise NamedChatError("maximize_target_changed")
            try:
                axes = _window_axes(target.xid)
            except (DesktopError, OSError):
                raise NamedChatError("window_state_unverified") from None
            if foreground_kakao() != target:
                raise NamedChatError("maximize_target_changed")
            return axes

        def result(state, axes, reason=None):
            mode = "maximized" if len(axes) == 2 else "partial" if axes else "normal"
            return {"state": state, "mode": mode, **({"reason": reason} if reason else {})}

        before = observe()
        if action is None:
            return result("observed", before)
        wanted = frozenset({"vert", "horz"}) if action == "maximize" else frozenset()
        if before == wanted:
            return result("unchanged", before)
        approve()
        if foreground_kakao() != target:
            raise NamedChatError("maximize_target_changed")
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
                return result("changed", after)
            time.sleep(.1)
        reason = "window_manager_command_failed" if command_failed else (
            "window_maximize_not_applied" if action == "maximize" else "window_restore_not_applied")
        return result("blocked", after, reason)
