"""Bounded retries for an already authorized public tab transition only.

No keys, pointer moves, room actions, or text are dispatched here. A caller
may use the receipt of a CONFIRMED completed click and a positive opposite
view to wait for the next attempt, then re-observe and reauthorize the target.
"""
from __future__ import annotations

import time
from contextlib import contextmanager
from contextvars import ContextVar

from app.desktop.desktop_control import DesktopError
from app.desktop.pointer_neutral import _rail

MAX_ATTEMPTS = 3
INTERVAL = 10.0
OPPOSITE = {"friends": "chats", "chats": "friends"}
KINDS = {"friends": "friends_tab", "chats": "chats_tab"}
_retry_enabled=ContextVar("tab_retry_enabled",default=True)
_attempt_receipt=ContextVar("tab_retry_receipt",default=None)


@contextmanager
def operation_policy(*,retry,receipt=None):
    enabled=_retry_enabled.set(retry)
    tracked=_attempt_receipt.set(receipt)
    try:
        yield
    finally:
        _attempt_receipt.reset(tracked)
        _retry_enabled.reset(enabled)


def record_dispatch():
    # Called immediately before the public-tab transport only. Count an
    # uncertain delivery as a request, not as a confirmed transition.
    receipt=_attempt_receipt.get()
    if receipt is not None:
        if receipt[0]>=MAX_ATTEMPTS:
            raise DesktopError("tab_retry_attempt_limit")
        receipt[0]+=1


def wait_for_retry(target, attempts, returned_at, observed, guard):
    """Wait only after confirmed transport and exact opposite readback.

    The lock is held by the caller. Wait from the completed transport,
    not a stale screenshot or request start. A separate fresh proof after
    this wait is mandatory; the delay grants no authority to click.
    """
    if (not _retry_enabled.get() or target not in OPPOSITE or observed != OPPOSITE[target] or
            not 1 <= attempts < MAX_ATTEMPTS or returned_at is None):
        return False
    guard()
    remaining = max(0.0, INTERVAL - (time.monotonic() - returned_at))
    print("KAKAO_TAB_RETRY", target, "attempt", attempts, "opposite_confirmed",
          "wait_ms", round(remaining * 1000), flush=True)
    if remaining:
        time.sleep(remaining)
    guard()
    return True


def same_named_target(frame, target, signature, shell, geometry, bounds):
    """Fresh actual Name/role/geometry/ownership; no numeric ID persistence.

    The expected signature is the original public tab's relative rect+role.
    Fresh duplicates, changed window/geometry and a missing canonical pair
    always refuse. This cannot select any private control.
    """
    if (target not in KINDS or frame.get("name_scope") != "signed_in_main" or
            frame.get("_native_shell") != shell or
            tuple(frame.get("_native_geometry", ())) != tuple(geometry) or
            tuple(frame.get("bounds", ())) != tuple(bounds)):
        raise DesktopError("tab_retry_target_unverified")
    rail = _rail(frame)
    selected = [r for r in rail if r[8] == (3 if target == "friends" else 1)]
    choices = [a for a in frame.get("actionable", ()) if a["kind"] == KINDS[target]]
    if (len(rail) != 2 or len(selected) != 1 or len(choices) != 1 or
            choices[0]["id"] != selected[0][0] or tuple(selected[0][1:6]) != tuple(signature)):
        raise DesktopError("tab_retry_target_unverified")
    return selected[0]
