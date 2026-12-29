"""Explicit OS-loopback companion. Never mounted by the production Gateway."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
import hmac
import inspect
import json
from pathlib import Path
import re
import secrets
import time
from urllib.parse import urlencode

import httpx
import websockets
from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import HTMLResponse, JSONResponse, Response
from starlette.websockets import WebSocketDisconnect

from app.viewer.screen_transport import MAX_FRAME, close_socket, first_finished
from app.local_mode.web import render_local_web, bootstrap_page, screen_page
from app.handler.favorite_request import favorite_request,FAVORITE_PROXY_TIMEOUT

HOST = "127.0.0.1"
PORT = 8080
ORIGIN = "http://127.0.0.1:8080"
HOST_HEADER = "127.0.0.1:8080"
API_URL = "http://127.0.0.1:18000"
VIEWER_URL = "http://127.0.0.1:18080"
COOKIE = "kakao_local_lease"
LOCAL_HEADER = "X-Kakao-Local-Request"
BRIDGE_HEADER = "X-Kakao-Local-Bridge"
DEVICE_HEADER = "X-Kakao-Device-Authorization"
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}\Z", re.ASCII)
ID = re.compile(r"[A-Za-z0-9_-]{20,80}\Z", re.ASCII)
UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-4[0-9a-fA-F]{3}-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}\Z")
MEDIA_ID = re.compile(r"[0-9a-f]{32}\Z")
ASSET = re.compile(r"[A-Za-z0-9_.\-/]{1,300}\Z", re.ASCII)
JSON_LIMIT = 2 * 1024**2
REQUEST_JSON_LIMIT = 32 * 1024
MEDIA_LIMIT = 100 * 1024**2
PHOTO_LIMIT = 10 * 1024**2
SCREEN_TTL = 900
BOOTSTRAP_TTL = 120
FIXED_GET = {"device/check", "status", "rooms", "room", "favorites", "media", "lifecycle"}
FIXED_POST = {"session", "session/logout", "status", "rooms", "rooms/refresh", "action", "photo", "send-flow",
              "media", "lifecycle", "wine/install", "kakao/install"}
BINARY_TYPES = ("image/", "video/", "audio/", "application/octet-stream")


class LocalDenied(Exception):
    def __init__(self, code="local_access_denied", status=403):
        self.code, self.status = code, status


def failure(exc):
    return JSONResponse({"detail": {"code": exc.code}}, status_code=exc.status, headers={"Cache-Control":"no-store","Referrer-Policy":"no-referrer"})


def valid_token(value):
    return isinstance(value, str) and TOKEN.fullmatch(value) is not None


def same(a, b):
    return (isinstance(a,str) and isinstance(b,str) and len(a)<=512 and len(b)<=512
            and hmac.compare_digest(a.encode("utf-8"),b.encode("utf-8")))


def _forwarded(name):
    name = name.lower()
    return (name in {"forwarded", "x-real-ip", "via", "x-original-url",
                     "x-original-host", "x-rewrite-url"} or name.startswith("x-forwarded-"))


def _one(headers, key):
    values = headers.getlist(key)
    return values[0] if len(values) == 1 else None


def _csp(frame=False):
    return ("default-src 'self'; script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' blob: data:; "
            "media-src 'self' blob:; connect-src 'self' ws://127.0.0.1:8080; "
            "font-src 'self'; object-src 'none'; base-uri 'none'; "
            "form-action 'self'; frame-src 'self'; frame-ancestors " +
            ("'self'" if frame else "'none'"))


class LoopbackBoundary:
    """Actual accepted TCP peer, not a forwarded/proxy claim."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        from starlette.datastructures import Headers
        if scope["type"] not in {"http", "websocket"}:
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        peer = scope.get("client")
        raw = scope.get("raw_path", b"")
        path = scope.get("path", "")
        origins = headers.getlist("origin")
        fetch_site = headers.getlist("sec-fetch-site")
        is_ws = scope["type"] == "websocket"
        allowed = (
            peer is not None and peer[0] == HOST
            and headers.getlist("host") == [HOST_HEADER]
            and scope.get("scheme") == ("ws" if is_ws else "http")
            and not any(_forwarded(name) for name, _ in headers.items())
            and (origins == [ORIGIN] if is_ws else origins in ([], [ORIGIN]))
            and (fetch_site in ([], ["same-origin"], ["none"]))
            and "%" not in path and b"%" not in raw and b"\\" not in raw
            and "\\" not in path and "//" not in path
            and not any(part in {".", ".."} for part in path.split("/"))
        )
        if not allowed or (not is_ws and scope.get("method") == "OPTIONS"):
            if is_ws:
                await send({"type": "websocket.close", "code": 1008})
            else:
                await failure(LocalDenied())(scope, receive, send)
            return

        async def secured(message):
            if message["type"] == "http.response.start":
                frame = path == "/local/screen"
                extra = [(b"cache-control", b"no-store"),
                         (b"referrer-policy", b"no-referrer"),
                         (b"x-content-type-options", b"nosniff"),
                         (b"x-frame-options", b"SAMEORIGIN" if frame else b"DENY"),
                         (b"content-security-policy", _csp(frame).encode("ascii"))]
                drop = {k for k, _ in extra} | {b"access-control-allow-origin",
                                                  b"access-control-allow-credentials"}
                message["headers"] = [(k,v) for k,v in message.get("headers", [])
                                      if k.lower() not in drop] + extra
            await send(message)
        return await self.app(scope, receive, secured)


@dataclass(frozen=True)
class Grant:
    token: str
    device_id: str
    expires: int

    def __post_init__(self):
        if not valid_token(self.token) or not isinstance(self.device_id,str) or not MEDIA_ID.fullmatch(self.device_id):
            raise ValueError("invalid local grant")
        if type(self.expires) is not int:
            raise ValueError("invalid local expiry")


@dataclass(frozen=True)
class Reply:
    status: int
    data: bytes
    content_type: str = "application/json"
    disposition: str = ""

    def json(self):
        value = json.loads(self.data)
        if not isinstance(value, dict):
            raise ValueError("invalid response")
        return value


class LoopbackBackend:
    """Only fixed URLs, no user-selected upstream, no proxy/env/redirects."""
    def __init__(self, bridge):
        if not valid_token(bridge):
            raise ValueError("invalid local bridge")
        self.bridge = bridge

    async def _http(self, url, method, headers, body, limit, *, timeout=95.0):
        async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=4.0),
                                     trust_env=False, follow_redirects=False) as client:
            async with client.stream(method, url, headers=headers, content=body) as res:
                if 300 <= res.status_code < 400:
                    raise LocalDenied("local_upstream_redirect", 502)
                length = res.headers.get("content-length")
                if length is not None and (not length.isdecimal() or int(length) > limit):
                    raise LocalDenied("local_response_too_large", 502)
                data=bytearray()
                async for chunk in res.aiter_bytes():
                    if len(data)+len(chunk)>limit:
                        raise LocalDenied("local_response_too_large", 502)
                    data.extend(chunk)
                return Reply(res.status_code, bytes(data),
                             res.headers.get("content-type", ""),
                             res.headers.get("content-disposition", ""))

    async def api(self, method, path, headers, body, limit=JSON_LIMIT):
        full="v1/desktop-app/"+path
        return await self._http(API_URL + "/" + full,method,headers,body,limit,
                                timeout=FAVORITE_PROXY_TIMEOUT if favorite_request(method,full,body) else 95.0)

    async def asset(self, path):
        return await self._http(VIEWER_URL + "/local-internal/assets/" + path,
                                "GET", {BRIDGE_HEADER: self.bridge, "Origin": ORIGIN},
                                None, 8*1024**2)

    @asynccontextmanager
    async def screen(self, grant):
        kwargs = dict(origin=ORIGIN, additional_headers={
            BRIDGE_HEADER: self.bridge, DEVICE_HEADER: "Bearer " + grant.token},
            subprotocols=["binary"], max_size=MAX_FRAME, max_queue=8,
            open_timeout=8, close_timeout=1, compression=None)
        if "proxy" in inspect.signature(websockets.connect).parameters:
            kwargs["proxy"] = None
        async with websockets.connect("ws://127.0.0.1:18080/local-internal/screen", **kwargs) as remote:
            if remote.subprotocol != "binary":
                raise LocalDenied("local_screen_unavailable", 502)
            yield remote


class State:
    def __init__(self, grant, bootstrap, now):
        if not valid_token(bootstrap):
            raise ValueError("invalid bootstrap")
        self.grant=grant
        self.bootstrap=bootstrap
        self.boot_until=now()+BOOTSTRAP_TTL
        self.cookie=None
        self.local_token=None
        self.native_token=None
        self.app_expiry=0
        self.screen_id=None
        self.screen_until=0
        self.screen_socket=None
        self.flow_request=None
        self.now=now
        self.lock=asyncio.Lock()

    def active(self):
        return self.grant.expires > self.now()

    def cookie_ok(self, request):
        # Do not accept ambiguous host-cookie input.
        values=[]
        for line in request.headers.getlist("cookie"):
            for part in line.split(";"):
                name, sep, value=part.strip().partition("=")
                if name==COOKIE:
                    if not sep or not valid_token(value):
                        return False
                    values.append(value)
        return self.active() and len(values)==1 and same(values[0],self.cookie)

    def app_ok(self, request):
        return (self.cookie_ok(request) and self.app_expiry>self.now()
                and self.native_token is not None and
                same(_one(request.headers,"authorization"),
                     "Bearer "+(self.local_token or "")))

    def screen_active(self):
        if self.screen_id and (self.screen_until<=self.now() or not self.active()):
            self.close_screen()
        return self.screen_id is not None

    def screen_blocking(self):
        # Revocation/expiry does not equal transport closure. Do not allow
        # normal app automation or a second screen while an old relay drains.
        return self.screen_active() or self.screen_socket is not None

    def clear_app(self):
        self.local_token=self.native_token=None
        self.app_expiry=0

    def close_screen(self):
        self.screen_id=None
        self.screen_until=0
        self.clear_app()


def _client_header(request, state, *, app=False, mutate=False):
    if not state.cookie_ok(request):
        raise LocalDenied("local_session_required",401)
    if request.headers.getlist(LOCAL_HEADER)!=["1"]:
        raise LocalDenied("local_request_required")
    if mutate and request.headers.getlist("origin")!=[ORIGIN]:
        raise LocalDenied("local_origin_required")
    if app and not state.app_ok(request):
        raise LocalDenied("local_app_session_expired",401)


async def _read(request, limit):
    data=bytearray()
    async for chunk in request.stream():
        if len(data)+len(chunk)>limit:
            raise LocalDenied("local_body_too_large",413)
        data.extend(chunk)
    return bytes(data)


async def _empty_json(request):
    try:
        if (_one(request.headers,"content-type") or "").split(";")[0].strip().lower()!="application/json":
            raise ValueError
        if json.loads(await _read(request,1024))!={}: raise ValueError
    except (UnicodeError, ValueError):
        raise LocalDenied("invalid_app_request",422) from None


def _api_path(request, path):
    method=request.method
    binary=method=="GET" and path.startswith("media/") and MEDIA_ID.fullmatch(path[6:])
    send_lookup=method=="GET" and ((path.startswith("send/") and UUID.fullmatch(path[5:]))
            or (path.startswith("send-flow/") and UUID.fullmatch(path[10:])))
    if not ((method=="GET" and path in FIXED_GET) or binary or send_lookup
            or (method=="POST" and path in FIXED_POST)):
        raise LocalDenied("local_route_not_allowed",404)
    pairs=list(request.query_params.multi_items())
    if pairs:
        if len(pairs)!=1 or method!="GET":
            raise LocalDenied("invalid_app_request",422)
        key,val=pairs[0]
        if not ((path=="rooms" and key=="foreground_only" and val in {"true","false"})
                or (path=="room" and key=="room_id" and ID.fullmatch(val))
                or (path=="media" and key=="before" and re.fullmatch(r"[0-9]{1,19}",val)
                    and 1<=int(val)<=2**63-1)):
            raise LocalDenied("invalid_app_request",422)
        path+="?"+urlencode(pairs)
    elif path=="room":
        raise LocalDenied("invalid_app_request",422)
    return path,bool(binary)


def _native_headers(state,request,path):
    headers={DEVICE_HEADER:"Bearer "+state.grant.token}
    if state.native_token:
        headers["Authorization"]="Bearer "+state.native_token
    if request.method=="POST":
        content=_one(request.headers,"content-type")
        mime=(content or "").split(";")[0].strip().lower()
        if path=="photo":
            if mime not in {"image/png","image/jpeg","image/webp"}:
                raise LocalDenied("photo_invalid",422)
            headers["Content-Type"]=mime
        elif path=="media":
            # The media store determines display type from validated filename.
            headers["Content-Type"]="application/octet-stream"
        else:
            if mime!="application/json":
                raise LocalDenied("invalid_app_request",422)
            headers["Content-Type"]="application/json"
    bare=path.partition("?")[0]
    for key, pattern, required in (
        ("X-Kakao-Room-Id",ID,bare=="photo"),
        ("X-Kakao-Request-Id",UUID,bare=="photo"),
        ("X-Kakao-Filename",re.compile(r"[\x20-\x7e]{1,1900}"),False),
    ):
        allowed=(key=="X-Kakao-Room-Id" and (bare=="photo" or bare.startswith("media/"))
                 or key=="X-Kakao-Request-Id" and bare=="photo"
                 or key=="X-Kakao-Filename" and bare=="media" and request.method=="POST")
        values=request.headers.getlist(key)
        if values:
            if not allowed or len(values)!=1 or not pattern.fullmatch(values[0]):
                raise LocalDenied("invalid_app_request",422)
            headers[key]=values[0]
        elif required:
            raise LocalDenied("invalid_app_request",422)
    return headers


def _response(reply, *, binary=False):
    content=reply.content_type.split(";")[0].strip().lower()
    if binary and 200<=reply.status<300:
        if not any(content.startswith(prefix) for prefix in BINARY_TYPES):
            raise LocalDenied("local_response_invalid",502)
        headers={}
        if reply.disposition and "\r" not in reply.disposition and "\n" not in reply.disposition:
            headers["Content-Disposition"]=reply.disposition
        return Response(reply.data,status_code=reply.status,media_type=content,headers=headers)
    if content!="application/json":
        raise LocalDenied("local_response_invalid",502)
    try:
        value=reply.json()
    except (UnicodeError,ValueError):
        raise LocalDenied("local_response_invalid",502) from None
    return JSONResponse(value,status_code=reply.status)


def create_app(*, grant, bootstrap, backend, source=None, now=time.time):
    """No default production route: only explicit launcher constructs this app."""
    state=State(grant,bootstrap,now)
    rendered=render_local_web(source if source is not None else
                              (Path(__file__).resolve().parents[2]/"index.html").read_text(encoding="utf-8"))
    app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
    app.state.local=state
    app.add_middleware(LoopbackBoundary)

    @app.exception_handler(LocalDenied)
    async def denied(request,exc):
        return failure(exc)

    @app.exception_handler(httpx.HTTPError)
    async def unreachable(request,exc):
        return failure(LocalDenied("local_backend_unavailable",502))

    @app.get("/")
    async def home(request:Request):
        return HTMLResponse(rendered if state.cookie_ok(request) else bootstrap_page())

    @app.post("/local/bootstrap")
    async def boot(request:Request):
        if (request.headers.getlist(LOCAL_HEADER)!=["1"] or
                request.headers.getlist("origin")!=[ORIGIN] or
                (_one(request.headers,"content-type") or "").split(";")[0].strip().lower()!="application/json"):
            raise LocalDenied()
        try:
            d=json.loads(await _read(request,1024))
        except (UnicodeError,ValueError):
            raise LocalDenied() from None
        async with state.lock:
            if (not state.active() or state.now()>=state.boot_until or state.bootstrap is None
                    or not isinstance(d,dict) or set(d)!={"capability"}
                    or not same(d["capability"],state.bootstrap)):
                raise LocalDenied("local_bootstrap_invalid",401)
            state.bootstrap=None
            state.cookie=secrets.token_urlsafe(32)
            response=JSONResponse({"state":"ready"})
            # HTTP loopback only, host-only cookie. Auth secret lives server-side.
            response.set_cookie(COOKIE,state.cookie,httponly=True,samesite="strict",
                                max_age=max(0,int(state.grant.expires-state.now())),path="/")
            return response

    @app.api_route("/local/api/v1/desktop-app/{path:path}",methods=["GET","POST"])
    async def api(path:str,request:Request):
        full,binary=_api_path(request,path)
        _client_header(request,state,app=path not in {"device/check","session"},
                       mutate=request.method=="POST")
        if state.lock.locked():
            raise LocalDenied("local_desktop_busy",409)
        async with state.lock:
            screen_on=state.screen_blocking()
            _client_header(request,state,app=path not in {"device/check","session"},
                           mutate=request.method=="POST")
            if screen_on and path not in {"device/check","session/logout"}:
                raise LocalDenied("local_screen_active",409)
            headers=_native_headers(state,request,full)
            # A deferred native send outlives this HTTP lock. Until an exact
            # receipt proves the worker terminal, keep screen/manual mutations
            # fenced, including a lost response or failed result lookup.
            if state.flow_request is not None and request.method=="POST" and path not in {"send-flow","session/logout"}:
                if not (path=="session" and (state.native_token is None or state.app_expiry<=state.now())):
                    raise LocalDenied("local_send_flow_pending",409)
            if path=="device/check":
                reply=await backend.api("GET",full,{DEVICE_HEADER:"Bearer "+grant.token},None)
                if reply.status!=200:
                    return _response(reply)
                try: d=reply.json()
                except (UnicodeError,ValueError): raise LocalDenied("local_response_invalid",502) from None
                expiry=d.get("expires_at")
                if (d.get("registered") is not True or type(expiry) is not int
                        or not state.now()<expiry<=grant.expires):
                    raise LocalDenied("local_device_grant_invalid",401)
                return JSONResponse({"registered":True,"expires_at":expiry})
            if path=="session":
                await _empty_json(request)
                # A fresh native session invalidates the previous app binding.
                state.clear_app()
                reply=await backend.api("POST",full,{DEVICE_HEADER:"Bearer "+grant.token,
                                                    "Content-Type":"application/json"},b"{}")
                if reply.status!=200: return _response(reply)
                try: d=reply.json()
                except (UnicodeError,ValueError): raise LocalDenied("local_response_invalid",502) from None
                token,expiry=d.get("session_token"),d.get("expires_at")
                if not valid_token(token) or type(expiry) is not int or not state.now()<expiry<=grant.expires:
                    raise LocalDenied("local_response_invalid",502)
                state.native_token=token
                state.local_token=secrets.token_urlsafe(32)
                state.app_expiry=expiry
                return JSONResponse({"session_token":state.local_token,"expires_at":expiry})
            max_body=MEDIA_LIMIT if path=="media" else PHOTO_LIMIT if path=="photo" else REQUEST_JSON_LIMIT
            body=await _read(request,max_body) if request.method=="POST" else None
            if path=="lifecycle" and request.method=="POST":
                # Native app route itself permits only start; independently
                # reject stop/restart and malformed payloads at the local bridge.
                try:
                    args=json.loads(body)
                    if (not isinstance(args,dict) or set(args)!={"action","request_id","confirm"}
                            or args["action"]!="start" or args["confirm"]!="KAKAO_CLIENT_ONLY"
                            or not isinstance(args["request_id"],str) or not UUID.fullmatch(args["request_id"])):
                        raise ValueError
                except (UnicodeError,ValueError):
                    raise LocalDenied("invalid_app_request",422) from None
            flow_id=None
            new_flow=False
            if path=="send-flow":
                try:
                    args=json.loads(body)
                    if (not isinstance(args,dict) or set(args)!={"room_id","text","request_id"}
                            or not isinstance(args["room_id"],str) or not ID.fullmatch(args["room_id"])
                            or not isinstance(args["request_id"],str) or not UUID.fullmatch(args["request_id"])
                            or not isinstance(args["text"],str) or not 1<=len(args["text"].replace("\r\n","\n"))<=512):
                        raise ValueError
                    flow_id=args["request_id"].lower()
                except (UnicodeError,ValueError):
                    raise LocalDenied("invalid_app_request",422) from None
                if state.flow_request not in (None,flow_id):
                    raise LocalDenied("local_send_flow_pending",409)
                new_flow=state.flow_request is None
                state.flow_request=flow_id
            elif request.method=="GET" and path.startswith("send-flow/"):
                flow_id=path[10:].lower()
            try:
                reply=await backend.api(request.method,full,headers,body,
                                        MEDIA_LIMIT if binary else JSON_LIMIT)
                if flow_id is not None:
                    try:
                        receipt=reply.json()
                    except (ValueError,UnicodeError):
                        raise LocalDenied("local_response_invalid",502) from None
                    if reply.status in {200,202}:
                        stage=receipt.get("state")
                        active={"queued","running","verifying"}
                        terminal={"blocked","already_present","dispatched_unconfirmed","dispatch_unknown","outgoing_bubble_verified"}
                        if (stage not in active|terminal or not isinstance(receipt.get("stage"),str)
                                or type(receipt.get("composer_empty_verified")) is not bool
                                or type(receipt.get("outgoing_verified")) is not bool
                                or receipt.get("delivery_verified") is not False):
                            raise LocalDenied("local_response_invalid",502)
                        # An old request lookup must never unlock another job.
                        if stage in terminal and state.flow_request==flow_id:
                            state.flow_request=None
                        elif stage in active and state.flow_request is None:
                            state.flow_request=flow_id
                    elif new_flow and reply.status==409 and receipt.get("detail")=={"code":"server_send_busy"}:
                        # Explicit refusal before reservation; no native event.
                        state.flow_request=None
                    elif new_flow and reply.status==422:
                        # Request schema validation before native job creation.
                        state.flow_request=None
                return _response(reply,binary=binary)
            finally:
                if path=="session/logout":
                    state.close_screen()

    @app.post("/local/screen/start")
    async def start(request:Request):
        _client_header(request,state,app=True,mutate=True)
        await _empty_json(request)
        if state.lock.locked():
            raise LocalDenied("local_desktop_busy",409)
        async with state.lock:
            if state.screen_blocking():
                raise LocalDenied("local_screen_active",409)
            if state.flow_request is not None:
                raise LocalDenied("local_send_flow_pending",409)
            _client_header(request,state,app=True,mutate=True)
            # Read-only native authorization/status proves the actual app
            # binding; account unknown/login_required does not prevent login by screen.
            reply=await backend.api("GET","status",{
                DEVICE_HEADER:"Bearer "+grant.token,
                "Authorization":"Bearer "+state.native_token},None)
            if reply.status!=200:
                raise LocalDenied("local_app_session_expired",401)
            try: status=reply.json()
            except (UnicodeError,ValueError): raise LocalDenied("local_response_invalid",502) from None
            # Also fence a worker surviving a host launcher restart. Missing
            # status proof (older server release) cannot authorize screen.
            if status.get("server_send_active") is not False:
                raise LocalDenied("local_send_flow_pending",409)
            # Same local-only server owns the bounded favorite search
            # receipt. Missing proof or a pending owned query cannot grant
            # manual screen access until confirmation, cancellation or expiry.
            if status.get("favorite_search_active") is not False:
                raise LocalDenied("local_favorite_search_pending",409)
            state.screen_id=secrets.token_urlsafe(32)
            state.screen_until=min(int(state.now())+SCREEN_TTL,state.app_expiry,grant.expires)
            return JSONResponse({"state":"started","expires_at":state.screen_until})

    @app.post("/local/screen/stop")
    async def stop(request:Request):
        _client_header(request,state,mutate=True)
        await _empty_json(request)
        if state.lock.locked():
            raise LocalDenied("local_desktop_busy",409)
        async with state.lock:
            # Capture current backend binding, close local lease before touching
            # network; never resurrect a stale app selection after manual control.
            prior=state.native_token
            state.close_screen()
            if prior:
                try:
                    await backend.api("POST","session/logout",{
                        DEVICE_HEADER:"Bearer "+grant.token,"Authorization":"Bearer "+prior,
                        "Content-Type":"application/json"},b"{}")
                except (httpx.HTTPError,LocalDenied):
                    pass
            # Old WS may still be finishing its authenticated backend relay.
            # Keep the app locked until that relay is actually closed.
            until=time.monotonic()+4
            while state.screen_socket is not None and time.monotonic()<until:
                await asyncio.sleep(0.05)
            if state.screen_socket is not None:
                raise LocalDenied("local_screen_closing",409)
            return JSONResponse({"state":"stopped"})

    def screen_access(request):
        if not state.cookie_ok(request) or not state.screen_active():
            raise LocalDenied("local_screen_required",403)

    @app.get("/local/screen")
    async def screen_html(request:Request):
        screen_access(request)
        return HTMLResponse(screen_page())

    @app.get("/local/assets/{path:path}")
    async def asset(path:str,request:Request):
        screen_access(request)
        if (not ASSET.fullmatch(path) or path.lower().endswith(".html")
                or any(p in {"",".",".."} for p in path.split("/"))):
            raise LocalDenied("local_asset_missing",404)
        reply=await backend.asset(path)
        if reply.status!=200:
            raise LocalDenied("local_asset_missing",404)
        content=reply.content_type.split(";")[0].strip().lower()
        suffix=Path(path).suffix.lower()
        if (suffix in {".js",".mjs"} and content not in {"text/javascript","application/javascript"}
                or suffix==".css" and content!="text/css"
                or content in {"text/html","application/xhtml+xml"}):
            raise LocalDenied("local_asset_missing",404)
        return Response(reply.data,media_type=content)

    @app.websocket("/local/screen/ws")
    async def screen_ws(ws:WebSocket):
        code=1011
        socket_owned=False
        try:
            screen_access(ws)
            if ws.scope.get("query_string") or ws.headers.getlist("sec-websocket-protocol") not in ([],["binary"]):
                raise LocalDenied()
            lease=state.screen_id
            # one WS at a time across a lease; a failed/timed-out attempt
            # can reconnect only while this same lease is still valid.
            if state.screen_socket is not None:
                raise LocalDenied()
            state.screen_socket=lease
            socket_owned=True
            async with backend.screen(grant) as upstream:
                if not state.screen_active() or state.screen_id!=lease:
                    raise LocalDenied()
                await ws.accept(subprotocol="binary" if ws.headers.getlist("sec-websocket-protocol") else None)

                async def to_viewer():
                    while True:
                        message=await ws.receive()
                        if message["type"]=="websocket.disconnect": return
                        data=message.get("bytes")
                        if (not isinstance(data,bytes) or not 0<len(data)<=MAX_FRAME
                                or not state.screen_active() or state.screen_id!=lease):
                            raise LocalDenied()
                        await upstream.send(data)

                async def to_browser():
                    async for data in upstream:
                        if (not isinstance(data,bytes) or not 0<len(data)<=MAX_FRAME
                                or not state.screen_active() or state.screen_id!=lease):
                            raise LocalDenied()
                        await ws.send_bytes(data)

                async def watch():
                    while state.active() and state.screen_active() and state.screen_id==lease:
                        await asyncio.sleep(0.5)
                    raise LocalDenied()
                await first_finished(to_viewer(),to_browser(),watch())
                code=1000
        except LocalDenied:
            code=1008
        except (WebSocketDisconnect,OSError,websockets.exceptions.WebSocketException,asyncio.TimeoutError):
            code=1011
        except Exception:
            # No raw upstream exception or header can enter the server log.
            code=1011
        finally:
            try:
                await close_socket(ws,code)
            except WebSocketDisconnect:
                pass
            finally:
                if socket_owned and state.screen_socket==lease:
                    state.screen_socket=None

    return app
