"""Account state is fresh, exact-window UIA evidence, never process presence.

The desktop application's connection/logout is independent of the Kakao account.
No existing native action recognizes the account logout menu or confirmation;
do not approximate it by application exit, process stop, coordinate clicks,
or a provider Name seen outside an independently verified action scope.
"""
from app.desktop.desktop_control import DesktopError, DesktopCommandError, desktop_transaction, _run
from app.desktop.window_switch import _measure, _measure_focus, _x11_foreground
from app.handler.closed_room_target import shell_identity
from app.handler.internal_draft import current_focus
from app.handler.named_chat import NamedChatError
from app.uia.automatic_navigation import ActiveMain


def _main_state(target, desktop, authorize):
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
            return "unknown"
        form=False
    authorize()
    if _measure("main",None,desktop)!=target:
        return "unknown"
    # A missing login form or login_status's absence of credential rejection
    # is never proof of sign-in. Require exact-root public header/list roles.
    try:
        view=ActiveMain(shell,authorize,desktop).view()
    except (DesktopError,ValueError,OSError,KeyError):
        view=None
    authorize()
    if _measure("main",None,desktop)!=target:
        return "unknown"
    if form and view is None:
        return "login_required"
    if not form and view in {"friends","chats"}:
        return "logged_in"
    return "unknown"


def account_state(current,authorize):
    """Report logged_in/login_required only from a fresh read-only UIA probe.

    If another application, ambiguous popup, authentication challenge, or
    busy/unavailable desktop is foreground, uncertainty is explicit.
    The caller must still authenticate device and viewer on every request.
    """
    authorize()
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
                return _main_state(main,desktop,authorize)
            focus=current_focus()
            if focus.window!=active:
                return "unknown"
            room=_measure_focus(focus,desktop)
            if not room.native.foreground:
                return "unknown"
            authorize()
            result=_run("wine","/opt/kakao/kakao-accessibility.exe","probe_room_structure",
                        focus.title,timeout=3,expected_xid=focus.window)
            authorize()
            if _measure_focus(focus,desktop)!=room:
                return "unknown"
            return "logged_in" if result.strip()==b"room_structure verified" else "unknown"
    except (DesktopError,NamedChatError,ValueError,OSError,KeyError):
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
