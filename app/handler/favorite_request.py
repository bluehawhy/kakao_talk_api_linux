"""Transport budget for the explicit fixed favorite operations only.

This shape check adjusts a timeout; authorization and schema validation still
belong to the Desktop API. No caller-controlled timeout or native parameters.
"""
import json
import re

FAVORITE_DEADLINE=30.0
FAVORITE_PROXY_TIMEOUT=35.0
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
    if action in ("favorite_open_recent","favorite_select_auto","favorite_cleanup_auto","favorite_confirm_write","favorite_confirm","favorite_confirm_visible","favorite_confirm_existing","favorite_cancel"):
        return (set(data)=={"action","id","favorite_id"} and isinstance(data.get("favorite_id"),str)
                and _ID.fullmatch(data["favorite_id"]) is not None)
    return False
