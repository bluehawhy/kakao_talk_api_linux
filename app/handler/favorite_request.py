"""Transport budget for the explicit fixed favorite operations only.

This shape check adjusts a timeout; authorization and schema validation still
belong to the Desktop API. No caller-controlled timeout or native parameters.
"""
import json
import re
import time
from contextvars import ContextVar

FAVORITE_DEADLINE=30.0
FAVORITE_PROXY_TIMEOUT=35.0
ROOM_DEADLINE=ContextVar("room_deadline",default=None)


def bounded_room_timeout(timeout):
    # Browser waiting for a human choice does not own this context. Each
    # admitted HTTP desktop request carries only its own remaining budget.
    deadline=ROOM_DEADLINE.get()
    return timeout if deadline is None else max(0.,min(timeout,deadline-time.monotonic()))
_ID=re.compile(r"[A-Za-z0-9_-]{20,80}\Z",re.ASCII)


def favorite_request(method,path,body):
    if method!="POST" or path!="v1/desktop-app/rooms" or not isinstance(body,bytes) or len(body)>1024:
        return False
    try:
        data=json.loads(body)
    except (UnicodeError,ValueError):
        return False
    if not isinstance(data,dict) or not isinstance(data.get("id"),str) or not _ID.fullmatch(data["id"]):
        return False
    action=data.get("action")
    if action in ("favorite_open","favorite_open_auto","favorite_prepare_auto","favorite_bind_search"):
        return set(data)=={"action","id"}
    if action in ("favorite_open_recent","favorite_select_auto","favorite_cleanup_auto","favorite_select_write","favorite_cleanup_write","favorite_confirm_write","favorite_confirm","favorite_confirm_visible","favorite_confirm_existing","favorite_cancel"):
        return (set(data)=={"action","id","favorite_id"} and isinstance(data.get("favorite_id"),str)
                and _ID.fullmatch(data["favorite_id"]) is not None)
    return False
