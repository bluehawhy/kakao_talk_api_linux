"""Native Kakao window mode with independent Openbox geometry/state evidence."""
from collections import OrderedDict
from dataclasses import dataclass
import json
import time
import re

from app.handler.closed_room_target import ClosedRoomError, shell_identity
from app.desktop.desktop_control import DesktopCommandError, DesktopError, _run, desktop_transaction
from app.handler.internal_draft import current_focus
from app.handler.named_chat import NamedChatError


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
    client_origin: tuple[int, int] | None = None

    def client_visible(self):
        ax, ay, aw, ah = self.area
        if self.client_origin is None:
            left, top, right, bottom = self.outer
        else:
            left, top = self.client_origin
            width, height = self.client_size
            right, bottom = left + width, top + height
        return ax <= left < right <= ax + aw and ay <= top < bottom <= ay + ah

    def covers(self):
        x, y, w, h = self.area
        return all(abs(a - b) <= 3 for a, b in zip(self.outer, (x, y, x + w, y + h)))


@dataclass(frozen=True)
class _RenderResizeWitness:
    """Private read-only post-open proof; never a mode/action success receipt."""
    target: object
    geometry: Geometry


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
            _exact_native_mode(target,"maximize",approve)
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
    field, colon, tail=line.partition(":")
    if (colon and field.strip()=="_NET_WM_STATE"
            and " ".join(tail.split()) in {"not found.","no such atom on any window."}):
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
    return Geometry((ax, ay, aw, ah), outer, (w, h), (x, y))


def _covers_workarea(xid):
    geometry = _measure_geometry(xid)
    return None if geometry is None else geometry.covers()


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


def _client_resize(initial, changed, *, maximize):
    """Only a material client size change on the same work area counts."""
    if initial is None or changed is None or changed.area != initial.area:
        return False
    old_w,old_h=initial.client_size
    new_w,new_h=changed.client_size
    dw,dh=(new_w-old_w,new_h-old_h) if maximize else (old_w-new_w,old_h-new_h)
    return (changed.covers()==maximize and min(dw,dh)>=-3 and max(dw,dh)>=16)


def _shrunk(initial, changed):
    return _client_resize(initial,changed,maximize=False)


def _overlaps_workarea(geometry):
    x,y,w,h=geometry.area
    l,t,r,b=geometry.outer
    width=max(0,min(x+w,r)-max(x,l))
    height=max(0,min(y+h,b)-max(y,t))
    # A fullscreen exit can put the decorated shell back at its prior
    # normal position before its client size changes. Still require that
    # the substantial majority of the same native frame is on-screen.
    return width*5>=w*3 and height*10>=h*7


def _physically_full(geometry):
    if geometry is None:
        return False
    _,_,w,h=geometry.area
    cw,ch=geometry.client_size
    return geometry.covers() or (abs(cw-w)<=3 and abs(ch-h)<=3 and _overlaps_workarea(geometry))


def _near_native_cover(geometry):
    """X11 corroboration of a possible Wine covering-but-not-zoomed frame.

    The native window_state and exact restore contract both use 16px edge
    tolerance. The measured client must still be completely visible. A
    near-full size or position alone never authorizes a restore.
    """
    if geometry is None or not geometry.client_visible():
        return False
    x,y,w,h=geometry.area
    return all(abs(a-b)<=16 for a,b in zip(geometry.outer,(x,y,x+w,y+h)))


def _exact_native_mode(target,action,approve):
    """Verify the exact foreground Win32 receipt; native command once only."""
    from app.desktop.window_switch import Target, _native_probe, _x11_foreground, _require_control
    from app.handler.internal_draft import Focus
    focus=Focus(target.xid,target.xid,target.title,target.pid,target.started)
    approve()
    if foreground_kakao()!=target or _x11_foreground()!=target.xid:
        raise NamedChatError("maximize_target_changed")
    geometry=_safe_geometry(target.xid)
    native=_native_probe(focus)
    if geometry is None or geometry.client_origin is None or not native.foreground:
        raise NamedChatError("window_geometry_unverified")
    x,y=geometry.client_origin
    w,h=geometry.client_size
    nx,ny,nw,nh=native.rect
    if max(abs(a-b) for a,b in zip((x,y,x+w,y+h),(nx,ny,nx+nw,ny+nh)))>48:
        raise NamedChatError("window_geometry_unverified")
    bound=Target("main" if target.title in {"KakaoTalk","카카오톡"} else "room",focus,native,(x,y,w,h))
    def guard():
        approve()
        if foreground_kakao()!=target or _safe_geometry(target.xid)!=geometry or _native_probe(focus)!=native:
            raise NamedChatError("maximize_target_changed")
    _require_control(action,bound,target.xid,guard)
    # Preserve the exact pre-dispatch root for the private post-open
    # read-only normal-size observation. Public mode verification still
    # independently measures the requested maximize/restore state.
    return bound


def _render_resize_current(witness,approve):
    """Recheck the SAME foreground room and exact settled client bounds."""
    from app.desktop.window_switch import Target, _native_probe, _x11_foreground
    from app.handler.app_account import _installed_main_mapping
    if not isinstance(witness,_RenderResizeWitness) or not isinstance(witness.target,Target):
        return False
    target,g=witness.target,witness.geometry
    if target.scope!="room" or not target.native.foreground or g.client_origin is None or not g.client_visible():
        return False
    expected=Window(target.focus.window,target.focus.pid,target.focus.process_start,target.focus.title)
    if target.rect!=g.client_origin+g.client_size:
        return False
    try:
        approve()
        if (foreground_kakao()!=expected or _x11_foreground()!=expected.xid or
                _safe_geometry(expected.xid)!=g or _native_probe(target.focus)!=target.native or
                not _installed_main_mapping(target)):
            return False
        # Independent native/X11 receipts must describe the same fully
        # visible room; native GetWindowRect includes decorations in Wine.
        x,y,w,h=target.rect; nx,ny,nw,nh=target.native.rect
        if max(abs(a-b) for a,b in zip((x,y,x+w,y+h),(nx,ny,nx+nw,ny+nh)))>48:
            return False
        approve()
        return (foreground_kakao()==expected and _x11_foreground()==expected.xid and
                _safe_geometry(expected.xid)==g)
    except (DesktopError,NamedChatError,OSError,ValueError):
        return False


def _normal_render_resize_witness(target,before,after,bound,approve):
    """Observe a real settled normal client change after one native ACK.

    Only post-open rendering may use this. A maximize which was reverted
    by Wine/Openbox remains blocked as a mode operation; there is no retry,
    second resize, key, pointer, or alternate transport here.
    """
    from app.desktop.window_switch import Target, _native_probe
    if (not isinstance(bound,Target) or bound.scope!="room" or not bound.native.foreground or
            Window(bound.focus.window,bound.focus.pid,bound.focus.process_start,bound.focus.title)!=target or
            before is None or after is None or before.area!=after.area or
            before.client_origin is None or after.client_origin is None or
            bound.rect!=before.client_origin+before.client_size or
            not before.client_visible() or not after.client_visible() or
            _physically_full(after) or _near_native_cover(after)):
        return None
    dw,dh=(after.client_size[i]-before.client_size[i] for i in (0,1))
    if min(dw,dh)<-3 or max(dw,dh)<16:
        return None
    forbidden={"_NET_WM_STATE_MAXIMIZED_VERT","_NET_WM_STATE_MAXIMIZED_HORZ",
               "_NET_WM_STATE_FULLSCREEN","_NET_WM_STATE_HIDDEN","_NET_WM_STATE_SHADED"}
    try:
        approve()
        if _window_atoms(target.xid)&forbidden or _native_position(target)!="normal":
            return None
        approve()
        native=_native_probe(bound.focus)
        observed=Target("room",bound.focus,native,after.client_origin+after.client_size)
        witness=_RenderResizeWitness(observed,after)
        if observed.identity()!=bound.identity() or not _render_resize_current(witness,approve):
            return None
        # Confirm the same actual new normal frame on a second settled
        # sample. A momentary IsZoomed bit or decoration-only unchanged
        # X11 client is not a real visible resize witness.
        time.sleep(.1)
        if (_window_atoms(target.xid)&forbidden or _native_position(target)!="normal" or
                not _render_resize_current(witness,approve)):
            return None
        return witness
    except (DesktopError,NamedChatError,OSError,ValueError):
        return None


def _native_window(target, action):
    return _run("wine", "/opt/kakao/kakao-accessibility.exe",
                "window_" + action, target.title, timeout=3,expected_xid=target.xid).strip()


def _native_position(target):
    """Exact HWND state, without conflating covering with the IsZoomed bit."""
    try:
        value = _native_window(target, "state")
        return value.decode("ascii") if value in {b"zoomed",b"covering",b"normal"} else None
    except (DesktopError, OSError):
        return None


def _native_zoomed(target):
    state=_native_position(target)
    return True if state=="zoomed" else False if state in {"normal","covering"} else None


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


def display_mode(approve, action=None, *, expected=None, expected_geometry=None,
                 verify_render_resize=False):
    """Observe or change the exact foreground client.

    The opt-in private render witness never changes requested-mode success.
    Only redraw_after_open consumes it and never serializes the witness.
    """
    with desktop_transaction(timeout=5):
        approve()
        target=foreground_kakao()
        if expected is not None and target!=expected:
            raise NamedChatError("maximize_target_changed")

        def guard():
            approve()
            if foreground_kakao()!=target:
                raise NamedChatError("maximize_target_changed")

        def measure():
            guard()
            value=_safe_geometry(target.xid)
            guard()
            return value

        def native_cover(geometry):
            # Wine can report a fitted normal frame [8,8,1264,784] on a
            # [1280,800] workarea as "covering". The exact native maximize
            # action intentionally rejects that geometry; its counterpart
            # restore shrinks it. Positively corroborate both layers before
            # exposing its effective full-size mode to recovery callers.
            if _physically_full(geometry) or not _near_native_cover(geometry):
                return False
            guard()
            state=_native_position(target)
            guard()
            if measure()!=geometry:
                raise NamedChatError("window_geometry_changed")
            return state=="covering"

        def observe(geometry, covering=None):
            guard()
            try:
                axes=_window_axes(target.xid)
            except (DesktopError,OSError):
                axes=None
            except NamedChatError as exc:
                if exc.code!="window_state_unverified":
                    raise
                axes=None
            guard()
            if _physically_full(geometry) or (native_cover(geometry) if covering is None else covering):
                return _FULL_AXES
            if axes is not None:
                return axes
            zoomed=_native_zoomed(target)
            guard()
            if zoomed is True:
                return _FULL_AXES
            if geometry is not None or zoomed is False:
                return frozenset()
            raise NamedChatError("window_state_unverified")

        baseline=measure()
        if expected_geometry is not None and baseline != expected_geometry:
            raise NamedChatError("window_geometry_changed")
        baseline_covering=native_cover(baseline)
        before=observe(baseline,covering=baseline_covering)
        native_before=None
        if action!="maximize" or before!=_FULL_AXES:
            native_before=_native_zoomed(target)
            guard()
        if native_before:
            before=_FULL_AXES
        after,latest=before,baseline
        last_stage="observed"
        render_witness=None

        def result(state, axes, reason=None):
            guard()
            mode="maximized" if len(axes)==2 else "partial" if axes else "normal"
            evidence={"before":list(baseline.client_size) if baseline else None,
                      "after":list(latest.client_size) if latest else None,
                      "workarea":list(latest.area[2:]) if latest else None}
            receipt={"action":action or "observe","stage":last_stage,"state":state,
                     "mode":mode,**evidence,
                     **({"native_covering_before":True} if baseline_covering else {}),
                     **({"render_resize_verified":True} if render_witness is not None else {}),
                     **({"reason":reason} if reason else {})}
            print("KAKAO_WINDOW_MODE "+json.dumps(receipt,separators=(",",":")),flush=True)
            return {"state":state,"mode":mode,"stage":last_stage,"geometry":evidence,
                    **({"render_resize_verified":True,"_render_resize_witness":render_witness}
                       if render_witness is not None else {}),
                    **({"reason":reason} if reason else {})}

        if action is None:
            return result("observed",before)
        if baseline is None:
            last_stage="geometry_before"
            return result("blocked",before,"window_geometry_unverified")
        maximize=action=="maximize"
        wanted=_FULL_AXES if maximize else frozenset()
        if (maximize and (baseline.covers() or baseline_covering) and baseline.client_visible()) or (
                not maximize and not before and not baseline.covers()):
            last_stage="already_positioned"
            return result("unchanged",wanted)

        def wait(stage):
            nonlocal after,latest,last_stage
            last_stage=stage
            for _ in range(8):
                latest=measure()
                after=observe(latest)
                if (after==wanted and _client_resize(baseline,latest,maximize=maximize)
                        and latest.client_visible()):
                    if not maximize and (
                            (native_before is True and _native_zoomed(target) is not False) or
                            (baseline_covering and _native_position(target)!="normal")):
                        # A covering-but-not-zoomed restore must result in
                        # actual normal native mode as well as material
                        # X11 shrink; no atom/size-only success.
                        guard()
                        time.sleep(.1)
                        continue
                    guard()
                    if not maximize:
                        _remember_normal(target,latest)
                    return True
                time.sleep(.1)
            return False

        if maximize and not before:
            _remember_normal(target,baseline)
        # One typed Win32 request only. Even a refusal or timeout is not
        # authority to dispatch a different X11 maximize/restore operation.
        last_stage="native_maximize" if maximize else "native_restore"
        try:
            def approve_mode():
                guard()
                if measure()!=baseline:
                    raise NamedChatError("window_geometry_changed")
            bound=_exact_native_mode(target,action,approve_mode)
        except (DesktopError,OSError):
            latest=measure()
            after=observe(latest)
            return result("blocked",after,"window_native_action_unconfirmed")
        if wait(last_stage):
            return result("changed",wanted)
        latest=measure()
        after=observe(latest)
        if _native_zoomed(target) is True:
            after=_FULL_AXES
        guard()
        reason=("window_geometry_unverified" if latest is None else
                "window_maximize_not_applied" if maximize else "window_restore_not_applied")
        if (verify_render_resize and maximize and not before and not after and
                reason=="window_maximize_not_applied"):
            # The existing native command was acknowledged, but Wine may
            # settle back to a different *normal* client after repainting.
            # Keep public mode BLOCKED; only independently proven geometry
            # may reach the separate stable rendered-bubble check.
            render_witness=_normal_render_resize_witness(target,baseline,latest,bound,guard)
        return result("blocked",after,reason)


def fit_review_window(approve, expected, rect, *, native_rect=None):
    """Restore a full-size room when its X11 or Wine frame is clipped."""
    def measure():
        approve()
        if foreground_kakao() != expected:
            raise NamedChatError("self_review_target")
        geometry = _safe_geometry(expected.xid)
        if geometry is None or geometry.client_origin is None:
            raise NamedChatError("self_review_geometry_unverified")
        return geometry

    with desktop_transaction(timeout=5):
        before = measure()
        if before.client_origin + before.client_size != rect:
            raise NamedChatError("self_review_changed")
        full = _physically_full(before)
        # A visible 1280x800 X11 client may wrap a 1288x834 Wine frame.
        # In that case strict projection drops the entire full-width Edit.
        # Only use the native frame from the same pre-bound room. A normal
        # window's decoration alone never triggers a resize.
        if before.client_visible():
            if not full or native_rect is None:
                return rect
            x, y, width, height = rect
            nx, ny, nw, nh = native_rect
            if x <= nx and y <= ny and nx + nw <= x + width and ny + nh <= y + height:
                return rect
        if not full:
            raise NamedChatError("self_review_out_of_bounds")

        # Reuse the guarded Wine/Openbox restore. Never clip the room image:
        # that could remove the composer or send button from the proof.
        result = display_mode(approve, "restore", expected=expected, expected_geometry=before)
        if result["state"] != "changed" or result["mode"] != "normal":
            raise NamedChatError("self_review_restore_unconfirmed")
        after = measure()
        if (after.area != before.area or not after.client_visible()
                or list(after.client_size) != result["geometry"]["after"]):
            raise NamedChatError("self_review_restore_unconfirmed")
        return after.client_origin + after.client_size


def fit_large_room(approve,expected,rect):
    """One guarded large, normal client inside the real work area.

    A maximized Wine window can have a footer Edit a few pixels beyond
    the X11 client. Restoring to a remembered small window loses history.
    Restore, then fit the same verified normal window close to the available
    area with measured frame extents and an explicit edge margin. Never
    clip pixels, reuse a control rectangle, or maximize/restore again.
    """
    def guard():
        approve()
        if foreground_kakao()!=expected:
            raise NamedChatError("maximize_target_changed")
    def measure():
        guard()
        result=_safe_geometry(expected.xid)
        guard()
        if result is None or result.client_origin is None:
            raise NamedChatError("composer_fit_unconfirmed")
        return result
    def normal_state():
        guard()
        forbidden={"_NET_WM_STATE_MAXIMIZED_VERT","_NET_WM_STATE_MAXIMIZED_HORZ",
                   "_NET_WM_STATE_FULLSCREEN","_NET_WM_STATE_HIDDEN","_NET_WM_STATE_SHADED"}
        atoms=_window_atoms(expected.xid)
        guard()
        zoomed=_native_zoomed(expected)
        guard()
        return not atoms&forbidden and zoomed is not True
    def fit_visible(g):
        x,y,w,h=g.area
        l,t,r,b=g.outer
        return g.client_visible() and x<=l<r<=x+w and y<=t<b<=y+h
    with desktop_transaction(timeout=5):
        baseline=measure()
        if baseline.client_origin+baseline.client_size!=tuple(rect):
            raise NamedChatError("window_geometry_changed")
        if _physically_full(baseline) or _native_zoomed(expected) is True:
            restored=display_mode(approve,"restore",expected=expected,expected_geometry=baseline)
            normal=measure()
            if (restored.get("state")!="changed" or restored.get("mode")!="normal" or
                    restored.get("geometry",{}).get("after")!=list(normal.client_size)):
                raise NamedChatError("composer_fit_unconfirmed")
        else:
            normal=baseline
        try:
            if normal.area!=baseline.area or not fit_visible(normal) or not normal_state():
                raise NamedChatError("composer_fit_unconfirmed")
            x,y,w,h=normal.area
            cx,cy=normal.client_origin
            cw,ch=normal.client_size
            l,t,r,b=normal.outer
            extents=(cx-l,cy-t,r-cx-cw,b-cy-ch)
            if any(not 0<=n<=150 for n in extents):
                raise NamedChatError("composer_fit_unconfirmed")
            # Leave room for the actual WM frame, plus 8 px on each
            # edge. For a 1280x800 desktop this is a near-full normal
            # window, not the old 2/3-width restore.
            margin=8
            width=w-extents[0]-extents[2]-2*margin
            height=h-extents[1]-extents[3]-2*margin
            if width<max(120,w*85//100) or height<max(220,h*85//100):
                raise NamedChatError("composer_fit_unconfirmed")
            if cw>=width-12 and ch>=height-12:
                return normal.client_origin+normal.client_size
            if not normal_state() or measure()!=normal:
                raise NamedChatError("window_geometry_changed")
            guard()
            _run("wmctrl","-i","-r",hex(expected.xid),"-e",
                 f"0,{x+margin},{y+margin},{width},{height}",timeout=2)
            previous=None
            for _ in range(8):
                measured=measure()
                mw,mh=measured.client_size
                valid=(measured.area==baseline.area and fit_visible(measured) and
                       not _physically_full(measured) and mw>=width-12 and mh>=height-12 and
                       (mw>=cw+16 or mh>=ch+16) and normal_state())
                if valid and previous==measured:
                    guard()
                    print("KAKAO_COMPOSER_FIT verified","before",baseline.client_size,
                          "after",measured.client_size,"area",measured.area[2:],flush=True)
                    return measured.client_origin+measured.client_size
                previous=measured if valid else None
                time.sleep(.1)
        except (DesktopError,OSError):
            raise NamedChatError("composer_fit_unconfirmed") from None
        raise NamedChatError("composer_fit_unconfirmed")


def alternate_verified_mode(approve, expected):
    """Change the exact foreground window once; never guess or toggle twice.

    Wine may paint correctly at only one size. Unlike repaint_shortcut this
    deliberately stays at the verified alternate size, so callers must discard
    their old rectangles and acquire a fresh snapshot before any input.
    """
    old=display_mode(approve,expected=expected)
    action={"normal":"maximize","maximized":"restore"}.get(old["mode"])
    if action is None:
        return False
    wanted="maximized" if action=="maximize" else "normal"
    result=display_mode(approve,action,expected=expected)
    return (result["state"]=="changed" and result["mode"]==wanted and
            result.get("geometry",{}).get("before") is not None and
            result.get("geometry",{}).get("after") is not None and
            result["geometry"]["before"]!=result["geometry"]["after"])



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
