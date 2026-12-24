"""Single fixed native Space press, gated by an authenticated X11 prekey ACK."""
from __future__ import annotations

import os
import select
import subprocess

from app.desktop.desktop_control import native_context_env
import time


_PREKEY=frozenset({
    "invalid_bounds","geometry_unverified","tab_ambiguous","tab_role_not_keyboard_actionable",
    "tab_label_unavailable","tab_tree_unavailable","tab_owner_or_visibility_unverified",
    "target_already_selected","tab_keyboard_focusability_unverified","tab_set_focus_failed",
    "tab_owner_changed_before_focus","tab_set_focus_unsupported","tab_set_focus_access_denied",
    "tab_focused_element_unverified","modifiers_or_selection_changed",
})
_AFTER_ACK=frozenset({"prekey_focus_changed","space_sent","space_delivery_unconfirmed"})


def _line(pipe,deadline,clock):
    # No arbitrary native output gets into the API or logs. The helper's
    # own prekey protocol emits one short, fixed, flushed line at a time.
    line=bytearray()
    fd=pipe.fileno()
    while len(line)<96:
        remaining=deadline-clock()
        if remaining<=0 or not select.select([fd],[],[],remaining/1e9)[0]:
            return "timeout"
        ch=os.read(fd,1)
        if not ch:
            return "unavailable"
        if ch==b"\n":
            return line.rstrip(b"\r").decode("ascii","replace")
        line.extend(ch)
    return "invalid_receipt"


def press(target,geometry,approve,deadline,*,expected_rect=None,expected_xid=None,clock=time.monotonic_ns):
    """Native helper must acknowledge no action until our single ACK.

    An uncertain ACK is an attempted key. The caller never tries another
    transport after that point. close/kill only this child, never wineserver.
    """
    label={"friends":"친구","chats":"채팅"}[target]
    x,y,w,h=geometry
    geometry_arg=",".join(map(str,(x,y,x+w,y+h)))
    if expected_rect is not None:
        geometry_arg+=";"+",".join(map(str,expected_rect))
    command=["wine","/opt/kakao/kakao-accessibility.exe","keyboard_main_tab",label,geometry_arg]
    proc=None
    ack_ns=None
    try:
        if clock()>=deadline:
            return "timeout",None,clock()
        options={} if expected_xid is None else {"env":native_context_env(expected_xid)}
        proc=subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                              bufsize=0,**options)
        ready=_line(proc.stdout,deadline,clock)
        if ready!="ready":
            result=ready if ready in _PREKEY|{"timeout","unavailable","invalid_receipt"} else "invalid_receipt"
            return result,None,clock()
        if clock()>=deadline:
            return "timeout",None,clock()
        approve()
        if clock()>=deadline:
            return "timeout",None,clock()
        ack_ns=clock()
        if proc.stdin.write(b"1")!=1:
            return "dispatch_unconfirmed",ack_ns,clock()
        proc.stdin.close()
        outcome=_line(proc.stdout,deadline,clock)
        if outcome not in _AFTER_ACK:
            outcome="dispatch_unconfirmed"
        return outcome,ack_ns,clock()
    except OSError:
        return ("dispatch_unconfirmed" if ack_ns is not None else "unavailable"),ack_ns,clock()
    finally:
        if proc is not None:
            try:
                proc.stdin.close()
                try:
                    proc.wait(timeout=.10)
                except subprocess.TimeoutExpired:
                    if proc.poll() is None:
                        try:
                            proc.kill()
                        except ProcessLookupError:
                            pass
                    proc.wait()
            finally:
                proc.stdout.close()
