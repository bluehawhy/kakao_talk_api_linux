"""Private, typed Win32 controls with one authenticated pre-dispatch ACK.

X11 observations remain independent evidence. No command/key string can come
from a browser, and an ambiguous dispatch is never retried through XTEST.
"""
from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass

from app.desktop.desktop_control import DesktopError, native_context_env
from app.uia.tab_keyboard import _line

_WINDOW_MODES = {
    "maximize": "window_maximize_exact", "restore": "window_restore_exact",
    "activate": "window_activate_exact", "raise": "window_raise_exact",
}
_PREKEY = {"precondition_unverified", "predispatch_changed", "not_authorized"}
_POSTKEY = {"shortcut_sent", "window_action_sent", "predispatch_changed", "dispatch_unconfirmed"}
_SEARCH_CAUSES = frozenset({
    "invalid_context","invalid_spec","process_identity","member_tree","chat_scope",
    "edit_role","edit_password","edit_visibility","edit_conflict","edit_missing",
    "gui_focus","uia_focus_unavailable","uia_focus_conflict","search_button_unverified",
    "focus_changed","identity_changed","input_busy","ack_missing","key_transport",
    "invoke_transport","post_identity","timeout","unavailable","invalid_receipt",
    "approval_deadline","transport_error","root_focus_verified","com_unavailable","root_unavailable",
})



@dataclass(frozen=True)
class ControlReceipt:
    outcome: str
    attempted: bool
    reason: str | None = None


def _search_receipt(raw,attempted):
    """Bounded fixed native protocol; never relay arbitrary stdout."""
    allowed=({"shortcut_sent","search_button_invoked","predispatch_changed","dispatch_unconfirmed"}
             if attempted else _PREKEY)
    outcome,separator,reason=raw.partition(":")
    if outcome in allowed and (not separator or reason in _SEARCH_CAUSES):
        return ControlReceipt(outcome,attempted,reason if separator else None)
    return ControlReceipt("dispatch_unconfirmed" if attempted else "precondition_unverified",
                          attempted,raw if raw in {"timeout","unavailable","invalid_receipt"} else "invalid_receipt")


def _dispatch(mode, title, spec, xid, approve, *, clock=time.monotonic_ns):
    # Native readiness, fresh server proof and the single post-action
    # receipt share a bounded handshake. No ACK after the deadline.
    deadline=clock()+12_000_000_000
    child=None
    attempted=False
    search=mode=="main_search_shortcut"
    try:
        child=subprocess.Popen(
            ["wine","/opt/kakao/kakao-accessibility.exe",mode,title,spec],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            bufsize=0, env=native_context_env(xid),
        )
        ready=_line(child.stdout,deadline,clock)
        if ready!="ready":
            if search:
                return _search_receipt(ready,False)
            return ControlReceipt(ready if ready in _PREKEY else "precondition_unverified",False)
        if clock()>=deadline:
            return ControlReceipt("precondition_unverified",False,"approval_deadline" if search else None)
        approve()
        if clock()>=deadline:
            return ControlReceipt("precondition_unverified",False,"approval_deadline" if search else None)
        attempted=True
        if child.stdin.write(b"1")!=1:
            return ControlReceipt("dispatch_unconfirmed",True,"transport_error" if search else None)
        child.stdin.close()
        result=_line(child.stdout,deadline,clock)
        if search:
            return _search_receipt(result,True)
        return ControlReceipt(result if result in _POSTKEY else "dispatch_unconfirmed",True)
    except OSError:
        return ControlReceipt("dispatch_unconfirmed" if attempted else "precondition_unverified",attempted,
                              "transport_error" if search else None)
    finally:
        if child is not None:
            try:
                child.stdin.close()
                try:
                    child.wait(timeout=.1)
                except subprocess.TimeoutExpired:
                    if child.poll() is None:
                        try:
                            child.kill()
                        except ProcessLookupError:
                            pass
                    child.wait()
            finally:
                child.stdout.close()


def main_search_shortcut(xid, edit_rect, approve):
    if edit_rect is None:
        spec="closed"
    else:
        if (len(edit_rect)!=4 or any(type(v) is not int or not -32768<=v<=32768 for v in edit_rect)
                or not (edit_rect[0]<edit_rect[2] and edit_rect[1]<edit_rect[3])):
            raise DesktopError("search_focus_unverified")
        spec="refocus,"+",".join(map(str,edit_rect))
    return _dispatch("main_search_shortcut","채팅",spec,xid,approve)


def window_action(action, target, source_xid, approve):
    """target is a server-owned Target/Observed, never an API argument."""
    if action not in _WINDOW_MODES or type(source_xid) is not int or not 0<source_xid<=0xffffffff:
        raise DesktopError("native_window_context_unverified")
    native=target.native
    if action!="activate" and source_xid!=target.focus.window:
        raise DesktopError("native_window_context_unverified")
    spec=",".join(map(str,(native.hwnd,native.pid,native.process_start,*native.rect,source_xid)))
    return _dispatch(_WINDOW_MODES[action],target.focus.title,spec,target.focus.window,approve)
