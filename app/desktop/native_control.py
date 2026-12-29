"""Private, typed Win32 controls with one authenticated pre-dispatch ACK.

X11 observations remain independent evidence. No command/key string can come
from a browser, and an ambiguous dispatch is never retried through XTEST.
"""
from __future__ import annotations

import re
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
_WINDOW_CAUSES = frozenset({"window_activation_rejected","window_foreground_unconfirmed",
                            "window_foreground_modal_or_busy","window_geometry_changed",
                            "window_same_owner_windowpos_rejected","window_same_owner_foreground_unconfirmed",
                            "window_same_owner_source_changed","window_same_owner_activation_verified",
                            "window_same_owner_context_unverified"})
_SEARCH_CAUSES = frozenset({
    "invalid_context","invalid_spec","process_identity","member_tree","chat_scope",
    "edit_role","edit_password","edit_visibility","edit_conflict","edit_missing",
    "gui_focus","uia_focus_unavailable","uia_focus_conflict","search_button_unverified",
    "focus_changed","identity_changed","input_busy","ack_missing","key_transport",
    "invoke_transport","post_identity","timeout","unavailable","invalid_receipt",
    "approval_deadline","transport_error","root_focus_verified","root_accelerator_verified","com_unavailable","root_unavailable",
    "focus_role_unavailable","focus_password","focus_editable","focus_foreign","focus_offscreen",
    "focus_geometry","focus_scope","focus_property_missing","focus_modal","focus_nonedit",
    "search_button_missing","search_button_ambiguous","search_button_name_conflict",
    "search_button_owner","search_button_disabled","search_button_provider","search_button_hit",
    "search_button_pointer_unverified","search_button_invoke_unavailable","pointer_transport",
    "focus_edit","focus_role","button_provider","button_ambiguous","button_missing",
    "focus_scope_multiple","focus_scope_missing","focus_scope_member","focus_scope_foreign_geometry","focus_scope_native_focus",
    "button_name_unverified","button_password","button_role","button_geometry","button_name_conflict",
    "button_disabled","button_enabled_unverified","button_offscreen","button_visible_unverified",
    "button_owner","button_point_provider","button_point_identity","button_integrated_name",
    "button_hit","button_pointer","button_point_transport","button_invoke_unavailable",
})



@dataclass(frozen=True)
class ControlReceipt:
    outcome: str
    attempted: bool
    reason: str | None = None


@dataclass(frozen=True)
class SearchButtonPoint:
    point: tuple[int,int]
    rect: tuple[int,int,int,int]


def _point_ready(raw):
    """Native internal proposed button, never a browser-selected point."""
    if not re.fullmatch(r"ready_button_point,-?\d{1,5},-?\d{1,5},-?\d{1,5},-?\d{1,5},-?\d{1,5},-?\d{1,5}",raw):
        return None
    x,y,left,top,right,bottom=map(int,raw.split(",")[1:])
    if (not all(-32768<=v<=32768 for v in (x,y,left,top,right,bottom)) or
            not 12<=right-left<=72 or not 12<=bottom-top<=64 or
            (x,y)!=(left+(right-left)//2,top+(bottom-top)//2)):
        return None
    return SearchButtonPoint((x,y),(left,top,right,bottom))


def _search_receipt(raw,attempted,*,point=False):
    """Bounded fixed native protocol; never relay arbitrary stdout."""
    allowed=({"search_button_clicked","predispatch_changed","dispatch_unconfirmed"} if point else
             {"shortcut_sent","search_button_invoked","predispatch_changed","dispatch_unconfirmed"}) if attempted else _PREKEY
    outcome,separator,reason=raw.partition(":")
    if outcome in allowed and (not separator or reason in _SEARCH_CAUSES):
        return ControlReceipt(outcome,attempted,reason if separator else None)
    return ControlReceipt("dispatch_unconfirmed" if attempted else "precondition_unverified",
                          attempted,raw if raw in {"timeout","unavailable","invalid_receipt"} else "invalid_receipt")


def _dispatch(mode, title, spec, xid, approve, *, clock=time.monotonic_ns):
    # Native readiness, fresh server proof and the single post-action
    # receipt share a bounded handshake. No ACK after the deadline.
    search=mode=="main_search_shortcut"
    # A semantic pointer proposal adds two fresh UIA reads and independent
    # X11 settling to approval. Bound it separately; all window actions
    # retain their existing deadline and no late ACK is sent.
    deadline=clock()+(22_000_000_000 if search else 12_000_000_000)
    child=None
    attempted=False
    try:
        child=subprocess.Popen(
            ["wine","/opt/kakao/kakao-accessibility.exe",mode,title,spec],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            bufsize=0, env=native_context_env(xid),
        )
        ready=_line(child.stdout,deadline,clock)
        point=_point_ready(ready) if search and spec=="closed" else None
        if ready!="ready" and point is None:
            if search:
                return _search_receipt(ready,False)
            outcome,separator,reason=ready.partition(":")
            if outcome in _PREKEY and (not separator or reason in _WINDOW_CAUSES):
                return ControlReceipt(outcome,False,reason if separator else None)
            return ControlReceipt("precondition_unverified",False)
        if clock()>=deadline:
            return ControlReceipt("precondition_unverified",False,"approval_deadline" if search else None)
        if point is not None:
            # Approval explicitly performs fresh independent X11 ownership
            # and live exact UIA actionable-button proof before one ACK.
            approve(point)
        else:
            approve()
        if clock()>=deadline:
            return ControlReceipt("precondition_unverified",False,"approval_deadline" if search else None)
        attempted=True
        if child.stdin.write(b"1")!=1:
            return ControlReceipt("dispatch_unconfirmed",True,"transport_error" if search else None)
        child.stdin.close()
        result=_line(child.stdout,deadline,clock)
        if search:
            return _search_receipt(result,True,point=point is not None)
        outcome,separator,reason=result.partition(":")
        if outcome in _POSTKEY and (not separator or reason in _WINDOW_CAUSES):
            return ControlReceipt(outcome,True,reason if separator else None)
        return ControlReceipt("dispatch_unconfirmed",True)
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
    receipt=_dispatch(_WINDOW_MODES[action],target.focus.title,spec,target.focus.window,approve)
    # Include mode requests as well as activation/raise. Fixed fields
    # only; no title/spec/HWND or private message data in these logs.
    print("KAKAO_WINE_WINDOW",action,receipt.outcome,"ack",int(receipt.attempted),
          "reason",receipt.reason or "none",flush=True)
    return receipt
