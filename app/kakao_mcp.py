"""Kakao project's standalone MCP endpoint. Discovery does not grant access."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import threading
import time

from fastapi import Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response

VERSIONS = frozenset({"2025-03-26", "2025-06-18", "2025-11-25"})
CURRENT = "2025-11-25"
TOOL_SPECS = {
    "request_kakao_screen_access": ("Request a private two-hour Kakao desktop session. Give the owner the request ID to enter in the authenticated Kakao desktop page.", {}),
    "verify_kakao_screen_otp": ("Use only the one-time code issued by the Kakao desktop's Dot approval panel. Never use Kakao login, SMS, or dashboard OTPs.", {"otp": {"type": "string", "pattern": "^[0-9a-fA-F]{10}$"}}),
    "get_kakao_installation_state": ("Read the current installation state after owner approval. Does not install or change anything.", {}),
    "capture_kakao_screen": ("Read one PNG of the current Kakao virtual desktop after owner approval. Only call for an explicit request to inspect the screen.", {}),
}
NO_STORE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
ORIGINS = frozenset({"https://chatgpt.com"})
PNG_SIG = b"\x89PNG\r\n\x1a\n"


def text_result(value):
    return {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}]}


class KakaoMcp:
    """Server-issued transport session is never returned by a tool or pasted in chat."""

    def __init__(self, state, capture, clock=time.monotonic):
        self.state = state
        self.capture = capture
        self.clock = clock
        self.key = secrets.token_bytes(32)
        self.lock = threading.Lock()
        self.approval = None
        self.grant = None
        self.terminated = {}  # bounded tombstones, never contains a grant or screen

    def sign(self, tag, data):
        return hmac.new(self.key, (tag + ":" + data).encode(), hashlib.sha256).hexdigest()

    def session(self, token):
        if not token or not re.fullmatch(r"[0-9]{1,14}\.[a-f0-9]{32}\.[a-f0-9]{64}", token):
            return False
        part, sig = token.rsplit(".", 1)
        if not hmac.compare_digest(sig, self.sign("session", part)):
            return False
        with self.lock:
            return int(part.split(".")[0]) > self.clock() and token not in self.terminated

    def mint(self):
        # Transport can outlive the privileged grant; expire independently.
        part = str(int(self.clock()) + 8 * 3600) + "." + secrets.token_hex(16)
        return part + "." + self.sign("session", part)

    def request_id(self, token):
        return self.sign("pairing", token)[:16]

    def approve(self, request_id):
        with self.lock:
            now = self.clock()
            if self.approval and self.approval[0] == request_id and self.approval[2] > now:
                raise ValueError("screen_approval_already_issued")
            otp = secrets.token_hex(5)
            self.approval = [request_id, self.sign("otp", otp), now+180, 0]
            return {"otp": otp, "expires_in": 180}

    def verify(self, session, otp):
        with self.lock:
            now = self.clock()
            entry = self.approval
            if not entry or entry[2] <= now or not hmac.compare_digest(entry[0], self.request_id(session)):
                raise ValueError("이 MCP 요청에 대한 승인 코드가 없거나 만료됐습니다.")
            if not hmac.compare_digest(entry[1], self.sign("otp", otp)):
                entry[3] += 1
                if entry[3] >= 3:
                    self.approval = None
                raise ValueError("화면 조회 승인 코드가 일치하지 않습니다.")
            self.approval = None
            self.grant = (self.sign("owner", session), now+7200)
            return {"verified": True, "expires_in": 7200, "permissions": ["status", "screenshot"]}

    def revoke(self):
        with self.lock:
            self.approval = self.grant = None

    def remaining(self, session):
        with self.lock:
            if not self.grant or not hmac.compare_digest(self.grant[0], self.sign("owner", session)):
                return 0
            return max(0, int(self.grant[1]-self.clock()))

    def delete(self, token):
        with self.lock:
            if self.approval and hmac.compare_digest(self.approval[0], self.request_id(token)):
                self.approval = None
            if self.grant and hmac.compare_digest(self.grant[0], self.sign("owner", token)):
                self.grant = None
            now = self.clock()
            self.terminated = {k: v for k, v in self.terminated.items() if v > now}
            if len(self.terminated) >= 128:
                self.terminated.pop(next(iter(self.terminated)))
            self.terminated[token] = int(token.split(".")[0])

    def call(self, token, params):
        if not isinstance(params, dict):
            raise ValueError("잘못된 도구 요청입니다.")
        name, args = params.get("name"), params.get("arguments", {})
        if not isinstance(name, str) or name not in TOOL_SPECS or not isinstance(args, dict):
            raise ValueError("지원하지 않는 카카오톡 도구입니다.")
        if set(args) != set(TOOL_SPECS[name][1]):
            raise ValueError("잘못된 도구 입력입니다.")
        if name == "request_kakao_screen_access":
            return text_result({"request_id": self.request_id(token),
                                "approval_url": "https://app.bluewaikiki.top/kakao_talk/"})
        if name == "verify_kakao_screen_otp":
            code = args["otp"]
            if not isinstance(code, str) or not re.fullmatch(r"[a-fA-F0-9]{10}", code):
                raise ValueError("화면 조회 전용 코드 10자리가 필요합니다.")
            return text_result(self.verify(token, code.lower()))
        left = self.remaining(token)
        if not left:
            raise ValueError("이 연결에서 먼저 화면 조회를 승인해 주세요.")
        if name == "get_kakao_installation_state":
            return text_result({**self.state(), "expires_in": left})
        data = self.capture()
        if not self.remaining(token):
            raise ValueError("화면 조회 권한이 만료되거나 해제됐습니다.")
        if not data.startswith(PNG_SIG) or len(data) > 2*1024*1024:
            raise ValueError("화면이 PNG가 아니거나 2 MiB 제한을 초과했습니다.")
        return {"content": [{"type":"image", "mimeType":"image/png",
                             "data":base64.b64encode(data).decode("ascii")}]}

    async def endpoint(self, request: Request):
        origin = request.headers.get("origin")
        if origin is not None and origin not in ORIGINS:
            return Response(status_code=403, headers=NO_STORE)
        token = request.headers.get("mcp-session-id", "")
        if request.method == "GET":
            return Response(status_code=405, headers={**NO_STORE, "Allow":"POST, DELETE"})
        if request.method == "DELETE":
            if not self.session(token):
                return Response(status_code=404, headers=NO_STORE)
            self.delete(token)
            return Response(status_code=204, headers=NO_STORE)

        if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
            return Response(status_code=415, headers=NO_STORE)
        protocol = request.headers.get("mcp-protocol-version", "")
        if protocol and protocol not in VERSIONS:
            return Response(status_code=400, headers=NO_STORE)
        payload = bytearray()
        async for chunk in request.stream():
            if len(payload)+len(chunk) > 16384:
                return Response(status_code=413, headers=NO_STORE)
            payload.extend(chunk)
        try:
            body = json.loads(payload)
        except (ValueError, UnicodeError):
            body = None

        def result(value, headers=None):
            return JSONResponse({"jsonrpc":"2.0", "id":body["id"], "result":value},
                                headers={**NO_STORE, **(headers or {})})

        if (not isinstance(body, dict) or body.get("jsonrpc") != "2.0"
                or not isinstance(body.get("method"), str)):
            return JSONResponse({"jsonrpc":"2.0","id":None,"error":{"code":-32600,"message":"Invalid request"}},
                                status_code=400, headers=NO_STORE)
        method = body["method"]
        if "id" in body and (not isinstance(body["id"], (str,int)) or isinstance(body["id"], bool)):
            return Response(status_code=400, headers=NO_STORE)
        if method == "initialize":
            params = body.get("params")
            if "id" not in body or token or not isinstance(params, dict):
                return Response(status_code=400, headers=NO_STORE)
            version = params.get("protocolVersion")
            if not isinstance(version, str):
                return Response(status_code=400, headers=NO_STORE)
            return result({"protocolVersion":version if version in VERSIONS else CURRENT,
                           "serverInfo":{"name":"kakao-private-mcp","version":"1.0.0"},
                           "capabilities":{"tools":{}}}, {"Mcp-Session-Id":self.mint()})
        if not self.session(token):
            return Response(status_code=404 if token else 400, headers=NO_STORE)
        if "id" not in body:
            return Response(status_code=202, headers=NO_STORE)
        if method == "tools/list":
            return result({"tools":[{"name":name,"description":desc,"inputSchema":{
                "type":"object","properties":fields,"required":list(fields),"additionalProperties":False},
                "annotations":{"readOnlyHint": name.startswith(("get_", "capture_")),
                               "destructiveHint":False,"openWorldHint":False}}
                for name,(desc,fields) in TOOL_SPECS.items()]})
        if method == "ping":
            return result({})
        if method == "tools/call":
            try:
                return result(await run_in_threadpool(self.call, token, body.get("params")))
            except (ValueError, OSError) as exc:
                return result({"isError":True, **text_result({"error":str(exc) if isinstance(exc,ValueError) else
                                                             "카카오톡 화면을 조회하지 못했습니다."})})
        return JSONResponse({"jsonrpc":"2.0","id":body["id"],"error":{"code":-32601,"message":"Method not found"}},
                            headers=NO_STORE)
