"""Kakao project's standalone MCP endpoint, using a revocable read-only key."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
import threading
import time

from fastapi import Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response

VERSIONS = frozenset({"2025-03-26", "2025-06-18", "2025-11-25"})
CURRENT = "2025-11-25"
TOOL_SPECS = {
    "get_kakao_installation_state": ("Read the current installation state with the owner's authorized connection. Does not install or change anything.", {}),
    "capture_kakao_screen": ("Read one PNG of the current Kakao virtual desktop with the owner's authorized connection. Only call for an explicit request to inspect the screen.", {}),
}
NO_STORE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
ORIGINS = frozenset({"https://chatgpt.com"})
PNG_SIG = b"\x89PNG\r\n\x1a\n"


def text_result(value):
    return {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}]}


class ReadCredential:
    """Persist the digest only, outside the Wine prefix in its existing volume."""

    TTL = 7 * 24 * 3600

    def __init__(self, path: Path, clock=time.time):
        self.path = path
        self.clock = clock
        self.lock = threading.Lock()

    @staticmethod
    def digest(token):
        return hashlib.sha256(token.encode("ascii")).hexdigest()

    def issue(self):
        with self.lock:
            expires = int(self.clock()) + self.TTL
            token = "kmp_" + secrets.token_urlsafe(32)
            fd, temp = tempfile.mkstemp(dir=self.path.parent, prefix=".kakao-mcp-")
            try:
                with os.fdopen(fd, "w") as out:
                    json.dump({"digest": self.digest(token), "expires_at": expires}, out)
                    out.flush()
                    os.fsync(out.fileno())
                os.replace(temp, self.path)
            finally:
                Path(temp).unlink(missing_ok=True)
            return {"token": token, "expires_at": expires, "expires_in": self.TTL}

    def revoke(self):
        with self.lock:
            self.path.unlink(missing_ok=True)

    def remaining(self, token):
        if not re.fullmatch(r"kmp_[A-Za-z0-9_-]{43}", token):
            return 0
        try:
            with self.lock:
                fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, "rb") as incoming:
                    record = json.loads(incoming.read(512))
                if not hmac.compare_digest(record["digest"], self.digest(token)):
                    return 0
                return max(0, int(record["expires_at"] - self.clock()))
        except (OSError, ValueError, TypeError, KeyError):
            return 0


class KakaoMcp:
    """Stateless MCP transport. Every operation requires the same read-only credential."""

    def __init__(self, state, capture, credentials):
        self.state = state
        self.capture = capture
        self.credentials = credentials

    def call(self, token, params):
        if not isinstance(params, dict):
            raise ValueError("잘못된 도구 요청입니다.")
        name, args = params.get("name"), params.get("arguments", {})
        if not isinstance(name, str) or name not in TOOL_SPECS or not isinstance(args, dict):
            raise ValueError("지원하지 않는 카카오톡 도구입니다.")
        if set(args) != set(TOOL_SPECS[name][1]):
            raise ValueError("잘못된 도구 입력입니다.")
        left = self.credentials.remaining(token)
        if not left:
            raise ValueError("카카오톡 조회 토큰이 만료되거나 해제됐습니다.")
        if name == "get_kakao_installation_state":
            return text_result({**self.state(), "expires_in": left})
        data = self.capture()
        if not self.credentials.remaining(token):
            raise ValueError("화면 조회 권한이 만료되거나 해제됐습니다.")
        if not data.startswith(PNG_SIG) or len(data) > 2*1024*1024:
            raise ValueError("화면이 PNG가 아니거나 2 MiB 제한을 초과했습니다.")
        return {"content": [{"type":"image", "mimeType":"image/png",
                             "data":base64.b64encode(data).decode("ascii")}]}

    async def endpoint(self, request: Request):
        origin = request.headers.get("origin")
        if origin is not None and origin not in ORIGINS:
            return Response(status_code=403, headers=NO_STORE)
        authorization = request.headers.get("authorization", "")
        token = authorization[7:] if authorization.startswith("Bearer ") else ""
        if not self.credentials.remaining(token):
            return Response(status_code=401, headers={**NO_STORE, "WWW-Authenticate": 'Bearer realm="kakao-private-screen"'})
        if request.method != "POST":
            return Response(status_code=405, headers={**NO_STORE, "Allow":"POST"})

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
        if not self.credentials.remaining(token):
            return Response(status_code=401, headers={**NO_STORE, "WWW-Authenticate":"Bearer"})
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
            if "id" not in body or not isinstance(params, dict):
                return Response(status_code=400, headers=NO_STORE)
            version = params.get("protocolVersion")
            if not isinstance(version, str):
                return Response(status_code=400, headers=NO_STORE)
            return result({"protocolVersion":version if version in VERSIONS else CURRENT,
                           "serverInfo":{"name":"kakao-private-mcp","version":"1.1.0"},
                           "capabilities":{"tools":{}}})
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
