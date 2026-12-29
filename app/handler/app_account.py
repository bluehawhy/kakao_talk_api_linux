"""Account state is fresh, exact-window UIA evidence, never process presence.

The desktop application's connection/logout is independent of the Kakao account.
No existing native action recognizes the account logout menu or confirmation;
do not approximate it by application exit, process stop, coordinate clicks,
or a provider Name seen outside an independently verified action scope.
"""
import json

from app.desktop.desktop_control import DesktopError, DesktopCommandError, desktop_transaction, _run
from app.desktop.window_switch import _measure, _measure_focus, _x11_foreground
from app.handler.closed_room_target import shell_identity
from app.handler.internal_draft import current_focus
from app.desktop import client_lifecycle
from app.install import reinstall
from app.handler.named_chat import NamedChatError
from app.uia.automatic_navigation import ActiveMain


def _main_state(target, desktop, authorize, *, initial_recent=None):
    focus=target.focus
    shell=shell_identity(focus.window,focused=True)
    authorize()
    try:
        # This native mode verifies two enabled/focusable visible Edits
        # (one protected), their order, and an exact Login button. It does
        # not read a credential value or dispatch a key or button.
        _run("wine","/opt/kakao/kakao-accessibility.exe","login_form","가",
             timeout=4,expected_xid=focus.window)
        form=True
    except DesktopCommandError as exc:
        if exc.kind!="exit" or exc.returncode!=50:
            return _main_list_state(target,desktop,authorize)
        form=False
    authorize()
    if _measure("main",None,desktop)!=target:
        return "unknown"
    # An explicit first-session bootstrap may substitute a freshly verified
    # signed-in Chats Name capture for the public-only panel observation.
    # The independent login-form exclusion above still runs. The callback
    # can only succeed with two identical exact-root recent snapshots.
    if not form and initial_recent is not None and initial_recent(target):
        authorize()
        return "logged_in"
    # Keep the normal header/list path. Some Wine providers expose only
    # a named List or DataGrid, which is sufficient for status, not actions.
    try:
        view=ActiveMain(shell,authorize,desktop).view()
    except (DesktopError,ValueError,OSError,KeyError):
        view=None
    authorize()
    if _measure("main",None,desktop)!=target:
        return "unknown"
    if form:
        return "login_required" if view is None else "unknown"
    if view in {"friends","chats"}:
        return "logged_in"
    return _main_list_state(target,desktop,authorize)


def _installed_main_mapping(target):
    """Bind the status-only probe to the installed PE in this X11 PID."""
    try:
        client=reinstall.installed_package(reinstall.instance().prefix).client
        return client_lifecycle.mapped_client_pid(client,target.focus.pid)
    except (OSError,ValueError,reinstall.ReinstallError):
        return False


def _main_list_state(target,desktop,authorize):
    if not _installed_main_mapping(target):
        return "unknown"
    authorize()
    mode="probe_foreground_main_account" if target.native.foreground else "probe_background_main_account"
    raw=_run("wine","/opt/kakao/kakao-accessibility.exe",mode,
             target.focus.title,timeout=5,expected_xid=target.focus.window)
    if len(raw)>1024:
        return "unknown"
    receipt=json.loads(raw)
    expected={"hwnd":target.native.hwnd,"pid":target.native.pid,
              "process_start":target.native.process_start,"rect":list(target.native.rect)}
    if (not isinstance(receipt,dict) or set(receipt)!=set(expected)|{"state"} or
            any(type(receipt[k]) is not type(v) or receipt[k]!=v for k,v in expected.items()) or
            not isinstance(receipt["rect"],list) or any(type(v) is not int for v in receipt["rect"])):
        return "unknown"
    authorize()
    if _measure("main",None,desktop)!=target or not _installed_main_mapping(target):
        return "unknown"
    return receipt["state"] if receipt["state"] in {"logged_in","login_required"} else "unknown"


def account_state(current,authorize,*,report_source=lambda source:None,initial_recent=None):
    """Fresh foreground or exact mapped background-main UIA; never activate.

    A hidden/minimized main, popup, ambiguous owner, or unavailable provider
    remains unknown. Running process presence alone is not account evidence.
    """
    authorize()
    def verified(state,source):
        if state in {"logged_in","login_required"}:
            report_source(source)
        return state
    try:
        with desktop_transaction(timeout=.3):
            authorize()
            desktop=current.hybrid.desktop
            active=_x11_foreground()
            try:
                main=_measure("main",None,desktop)
            except (DesktopError,ValueError,OSError,KeyError):
                main=None
            if main is not None and main.native.foreground and main.focus.window==active:
                return verified(_main_state(main,desktop,authorize,initial_recent=initial_recent),"foreground_main")
            try:
                focus=current_focus()
                if focus.window==active:
                    room=_measure_focus(focus,desktop)
                    if room.native.foreground:
                        authorize()
                        result=_run("wine","/opt/kakao/kakao-accessibility.exe","probe_room_structure",
                                    focus.title,timeout=3,expected_xid=focus.window)
                        authorize()
                        if _measure_focus(focus,desktop)==room and result.strip()==b"room_structure verified":
                            return verified("logged_in","foreground_room")
            except (DesktopError,NamedChatError,ValueError,OSError,KeyError):
                # An unrelated foreground app is not a Kakao room. Do not
                # inspect its UIA or focus it. The independent main may exist.
                authorize()
            if main is not None and not main.native.foreground and main.focus.window!=active:
                return verified(_main_list_state(main,desktop,authorize),"background_main")
    except (DesktopError,NamedChatError,ValueError,OSError,KeyError,TypeError):
        # UIA is unavailable or changed while observing. Do not cache a
        # historical success or infer login from the installed/running flag.
        authorize()
    return "unknown"


def logout_account(current,authorize,*,confirmed=False):
    authorize()
    if confirmed is not True:
        raise NamedChatError("app_kakao_logout_confirmation_required",422)
    # A signed-in main/room proves account state, not a logout action.
    # No verified menu + exact item + confirmation native workflow presently
    # exists. Fail closed, preserving the user's running client and drafts.
    raise NamedChatError("app_kakao_logout_unverified")
