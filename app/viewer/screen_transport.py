"""Shared, private authorization boundary for registered browser screen transport."""
from __future__ import annotations

import asyncio
import hmac
import os
import re
import time

import httpx

API_ORIGIN = "https://api.bluewaikiki.top"
APP_ORIGIN = "https://app.bluewaikiki.top"
DEVICE_COOKIE = "__Host-kakao_app_device"
SCREEN_COOKIE = "__Host-kakao_screen_session"
SERVICE_HEADER = "X-Kakao-Viewer-Service"
CHECK_PATH = "/internal/registered-screen/validate"
MAX_FRAME = 1024 * 1024
CHECK_INTERVAL = 1.0
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
_SERVICE_TOKEN = re.compile(r"[!-~]{32,512}")


class ScreenDenied(Exception):
    """Missing, revoked, expired or unverified screen scope."""


def service_token() -> str:
    value = os.environ.get("KAKAO_CONTROL_TOKEN", "")
    if _SERVICE_TOKEN.fullmatch(value) is None:
        raise ScreenDenied()
    return value


def service_header_valid(headers) -> bool:
    try:
        values = headers.getlist(SERVICE_HEADER)
        return len(values) == 1 and hmac.compare_digest(values[0].encode(), service_token().encode())
    except (ScreenDenied, AttributeError, UnicodeError):
        return False


def exact_origin(headers) -> bool:
    return headers.getlist("origin") == [API_ORIGIN]


def screen_cookie_header(headers) -> str:
    # Reject duplicate values and malformed credentials instead of allowing a
    # cookie parser to pick a first/last value. Forward no other cookies.
    values = {DEVICE_COOKIE: [], SCREEN_COOKIE: []}
    for line in headers.getlist("cookie"):
        for part in line.split(";"):
            name, separator, value = part.strip().partition("=")
            if name in values:
                if not separator or _TOKEN.fullmatch(value) is None:
                    raise ScreenDenied()
                values[name].append(value)
    if any(len(items) != 1 for items in values.values()):
        raise ScreenDenied()
    return "; ".join(f"{name}={items[0]}" for name, items in values.items())


def screen_headers(websocket, *, internal: bool) -> dict[str, str]:
    protocols = websocket.headers.getlist("sec-websocket-protocol")
    # Debian Bookworm stock noVNC 1.3 does not offer a subprotocol.
    # Newer clients may explicitly offer binary. Both use binary frames;
    # the private gateway-to-viewer hop always negotiates binary.
    allowed_protocols = (["binary"],) if internal else ([], ["binary"])
    if (not exact_origin(websocket.headers) or websocket.scope.get("query_string", b"") or
            protocols not in allowed_protocols):
        raise ScreenDenied()
    if internal and not service_header_valid(websocket.headers):
        raise ScreenDenied()
    return {
        "Cookie": screen_cookie_header(websocket.headers),
        "Origin": API_ORIGIN,
        SERVICE_HEADER: service_token(),
    }


def client() -> httpx.AsyncClient:
    # No redirect or proxy/environment-based network escape; private endpoint
    # is configured by the server, never derived from browser input.
    return httpx.AsyncClient(timeout=httpx.Timeout(2.0, connect=1.0), follow_redirects=False,
                             trust_env=False)


async def check_live(client: httpx.AsyncClient, desktop_url: str, headers: dict[str, str]) -> int:
    try:
        async with client.stream("GET", desktop_url + CHECK_PATH, headers=headers) as response:
            if response.status_code != 200:
                raise ScreenDenied()
            raw = bytearray()
            async for chunk in response.aiter_bytes():
                raw.extend(chunk)
                if len(raw) > 512:
                    raise ScreenDenied()
            import json
            record = json.loads(raw)
        expires = record.get("expires_at") if isinstance(record, dict) else None
        if (not isinstance(record, dict) or record.get("valid") is not True or
                type(expires) is not int or expires <= time.time()):
            raise ScreenDenied()
        return expires
    except (httpx.HTTPError, ValueError, OSError):
        raise ScreenDenied() from None


async def watch_live(client, desktop_url, headers, expires: int) -> None:
    while True:
        remaining = expires - time.time()
        if remaining <= 0:
            raise ScreenDenied()
        await asyncio.sleep(min(CHECK_INTERVAL, remaining))
        if expires <= time.time():
            raise ScreenDenied()
        expires = min(expires, await check_live(client, desktop_url, headers))


async def first_finished(*coroutines) -> None:
    tasks = [asyncio.create_task(coroutine) for coroutine in coroutines]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def close_socket(websocket, code: int) -> None:
    try:
        await websocket.close(code=code)
    except (RuntimeError, OSError):
        pass
