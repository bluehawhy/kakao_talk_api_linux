"""Explicit public diagnostic allowlist for a registered browser.

The registered browser capability is limited to the explicitly approved
developer window controls, search/UIA, input/send, lifecycle/install, and
screen operations. Existing general-chat flows remain separate. Data
deletion, Wine reset and control-token routes cannot acquire this context.
"""
import re

_MANUAL_GET = frozenset({
    "/v1/desktop/privileged/validate",
    "/v1/desktop/viewer-status",
    "/v1/kakao/lifecycle",
    "/v1/desktop/ocr",
    "/v1/desktop/screenshot",
    "/v1/desktop/chat-send/accessibility/windows",
    "/v1/desktop/chat-send/accessibility/active",
    "/v1/desktop/chat-send/accessibility/composer",
    "/v1/desktop/chat-send/accessibility/names",
    "/v1/desktop/chat-send/uia-tree",
    "/v1/desktop/chat-send/bubble-preview",
    "/v1/desktop/chat-send/window-mode",
    "/v1/desktop/chat-send/current-room",
    "/v1/desktop/notification-previews",
    "/v1/desktop/api-self-test/status",
})
_MANUAL_POST = frozenset({
    "/v1/desktop/privileged/logout",
    "/v1/desktop/chat-send/accessibility/names",
    "/v1/desktop/chat-send/visible-bubbles",
    "/v1/kakao/lifecycle",
    "/v1/wine/install",
    "/v1/kakao/install",
    "/v1/kakao/reinstall",
    "/v1/desktop/click",
    "/v1/desktop/chat-send/draft-qa",
    "/v1/desktop/chat-send/accessibility/windows/activate",
    "/v1/desktop/chat-send/accessibility/activate",
    "/v1/desktop/chat-send/accessibility/by-number",
    "/v1/desktop/chat-send/accessibility/input",
    "/v1/desktop/chat-send/accessibility/input-compare",
    "/v1/desktop/chat-send/maximize-active",
    "/v1/desktop/chat-send/window-mode",
    "/v1/desktop/chat-send/close-active",
    "/v1/desktop/chat-send/open-review/start",
    "/v1/desktop/chat-send/open-review/retry-input",
    "/v1/desktop/chat-send/open-review/confirm",
    "/v1/desktop/chat-send/recover-pending",
    "/v1/desktop/chat-send/strict-direct",
    "/v1/desktop/chat-send/strict-direct/diagnose",
    "/v1/desktop/chat-send/current-action",
    "/v1/desktop/chat-send/navigation",
    "/v1/desktop/chat-send/live-search",
    "/v1/desktop/chat-send/search-count",
    "/v1/desktop/chat-send/hybrid-self",
    "/v1/desktop/chat-send/self-caret-review",
    "/v1/desktop/chat-send/current-caret-review",
    "/v1/desktop/self-test/prepare",
    "/v1/desktop/self-test/send",
    "/v1/desktop/self-room/preview",
    "/v1/desktop/self-room/enroll",
    "/v1/desktop/self-room/open",
    "/v1/desktop/wine-mono/install",
})
_UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"


def manual_request(method, path):
    if method == "GET":
        return (path in _MANUAL_GET or
                re.fullmatch("/v1/desktop/chat-send/tab-job/[A-Za-z0-9_-]{32}",path) is not None or
                re.fullmatch("/v1/desktop/chat-send/"+_UUID,path) is not None)
    return method == "POST" and path in _MANUAL_POST


def manual_route(path):
    return manual_request("GET",path) or manual_request("POST",path)


def app_route(path):
    return path.startswith("/v1/desktop-app/") or path in {
        "/v1/desktop/chat-send/app-rooms","/v1/desktop/chat-send/app-room","/v1/desktop/chat-send/app-action"}


def retired_legacy_session(path):
    normalized=path.rstrip("/")
    return normalized=="/v1/desktop/session" or normalized.startswith("/v1/desktop/session/")


def browser_device_cookie(headers):
    """One canonical device cookie; reject duplicate/malformed credentials."""
    values=[]
    for line in headers.getlist("cookie"):
        for part in line.split(";"):
            name,separator,value=part.strip().partition("=")
            if name=="__Host-kakao_app_device":
                if not separator or re.fullmatch(r"[A-Za-z0-9_-]{43}",value) is None:
                    raise ValueError("invalid_device_cookie")
                values.append(value)
    if len(values)!=1:
        raise ValueError("invalid_device_cookie")
    return values[0]


def browser_developer_headers(headers):
    if (headers.getlist("origin")!=["https://app.bluewaikiki.top"]
            or headers.getlist("x-kakao-app-browser")!=["1"]
            or headers.getlist("x-kakao-device-authorization")):
        raise ValueError("invalid_browser_headers")
    authorization=headers.getlist("authorization")
    if len(authorization)!=1 or re.fullmatch(r"Bearer [A-Za-z0-9_-]{43}",authorization[0]) is None:
        raise ValueError("invalid_developer_authorization")
    return browser_device_cookie(headers),authorization[0]
