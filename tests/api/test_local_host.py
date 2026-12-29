"""Synthetic actual localhost ASGI entry point; no real Kakao or network."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
from unittest import TestCase, mock

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.local_mode.host import (Grant, Reply, create_app, ORIGIN, HOST,
                                 LOCAL_HEADER, DEVICE_HEADER, COOKIE)
from app import main, gateway

BOOT="B"*43
DEVICE="D"*43
NATIVE="N"*43
NOW=1_800_000_000
UUID="11111111-1111-4111-8111-111111111111"
ROOM="R"*24
P="/local/api/v1/desktop-app/"


class FakeRemote:
    subprotocol="binary"
    def __init__(self):
        self.sent=[]
        self.ready=True
    async def send(self,data):
        self.sent.append(data)
    async def __aiter__(self):
        yield b"rfb-fixture"
        await asyncio.Future()


class FakeBackend:
    def __init__(self,clock):
        self.clock=clock
        self.calls=[]
        self.assets=[]
        self.screens=0
        self.flow_state="queued"
        self.flow_fail=False
        self.send_active=False
        self.favorite_active=False
    async def api(self,method,path,headers,body,limit=0):
        self.calls.append((method,path,dict(headers),body))
        assert headers[DEVICE_HEADER]=="Bearer "+DEVICE
        assert not any(k.lower() in {"cookie","origin","x-forwarded-for",LOCAL_HEADER.lower()}
                       for k in headers)
        if path=="device/check":
            value={"registered":True,"expires_at":NOW+3600}
        elif path=="session":
            value={"session_token":NATIVE,"expires_at":NOW+3500}
        elif path=="session/logout":
            value={"logged_out":True}
        else:
            assert headers["Authorization"]=="Bearer "+NATIVE
            if path=="status":
                value={"state":"fixture","server_send_active":self.send_active,"favorite_search_active":self.favorite_active}
            elif path=="favorites":
                value={"state":"favorites","favorite_scope":"shared","favorites":[
                    {"id":"F"*32,"favorite_id":"F"*32,"name":"Synthetic favorite","label":"Synthetic favorite",
                     "kind":"unknown","favorite":True,"can_open":False}]}
            elif path=="send-flow" or path.startswith("send-flow/"):
                if self.flow_fail:
                    import httpx
                    raise httpx.ConnectError("synthetic transport failure")
                value={"state":self.flow_state,"stage":"queued","reason":None,
                       "composer_empty_verified":False,"outgoing_verified":False,"delivery_verified":False}
            else:
                value={"state":"fixture"}
        return Reply(200,json.dumps(value).encode())
    async def asset(self,path):
        self.assets.append(path)
        return Reply(200,b"export default class RFB {}","text/javascript")
    @asynccontextmanager
    async def screen(self,grant):
        assert grant.token==DEVICE
        self.screens+=1
        yield FakeRemote()


class HostTests(TestCase):
    def setUp(self):
        self.t=NOW
        self.backend=FakeBackend(lambda:self.t)
        self.app=create_app(grant=Grant(DEVICE,"a"*32,NOW+3600),bootstrap=BOOT,
                            backend=self.backend,now=lambda:self.t)
        self.client=TestClient(self.app,base_url=ORIGIN,client=(HOST,34567))
        self.h={LOCAL_HEADER:"1","Origin":ORIGIN}
    def boot(self):
        r=self.client.post("/local/bootstrap",headers=self.h,json={"capability":BOOT})
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(r.json(),{"state":"ready"})
        self.assertIn("HttpOnly",r.headers["set-cookie"])
        self.assertIn("SameSite=strict",r.headers["set-cookie"])
        self.assertNotIn(DEVICE,r.text+r.headers["set-cookie"])
        return r
    def connect(self):
        self.boot()
        r=self.client.get(P+"device/check",headers=self.h)
        self.assertEqual(r.json(),{"registered":True,"expires_at":NOW+3600})
        r=self.client.post(P+"session",headers=self.h,json={})
        self.assertEqual(r.status_code,200,r.text)
        self.token=r.json()["session_token"]
        self.assertNotIn(NATIVE,r.text);self.assertNotIn(DEVICE,r.text)
        self.auth={**self.h,"Authorization":"Bearer "+self.token}
    def test_true_loopback_host_origin_and_forwarding_before_bootstrap(self):
        for h in ({"Host":"example.invalid"},{"Host":"localhost:8080"},
                  {"Host":"127.0.0.1:8081"},{"Origin":"https://example.invalid"},
                  {"Origin":"https://127.0.0.1:8080"},
                  {"Forwarded":"for=127.0.0.1"},{"X-Forwarded-For":"127.0.0.1"},
                  {"X-Forwarded-Host":"127.0.0.1:8080"},{"X-Real-IP":"127.0.0.1"},
                  {"Sec-Fetch-Site":"cross-site"},{"Sec-Fetch-Site":"same-site"}):
            with self.subTest(h=h):
                self.assertEqual(self.client.get("/",headers=h).status_code,403)
        other=TestClient(self.app,base_url=ORIGIN,client=("192.0.2.3",1234))
        self.assertEqual(other.get("/",headers={"Host":"127.0.0.1:8080"}).status_code,403)
        other=TestClient(self.app,base_url=ORIGIN,client=("::1",1234))
        self.assertEqual(other.get("/").status_code,403)
        self.assertEqual(self.client.get("/",headers=[("Host","127.0.0.1:8080"),("Host","bad")]).status_code,403)
        self.assertEqual(self.client.options(P+"device/check",headers=self.h).status_code,403)
        self.assertFalse(self.backend.calls)

    def test_bootstrap_single_use_secret_and_cookie_required(self):
        self.assertEqual(self.client.get("/").status_code,200)
        self.assertEqual(self.client.get(P+"device/check",headers=self.h).status_code,401)
        self.assertEqual(self.client.post("/local/bootstrap",json={"capability":BOOT}).status_code,403)
        self.assertEqual(self.client.post("/local/bootstrap",headers=self.h,json={"capability":"X"*43}).status_code,401)
        self.assertEqual(self.client.post("/local/bootstrap",headers=self.h,json={"capability":"가"*43}).status_code,401)
        self.boot()
        self.assertEqual(self.client.post("/local/bootstrap",headers=self.h,json={"capability":BOOT}).status_code,401)
        self.assertEqual(self.client.get(P+"device/check").status_code,403)
        # Duplicate cookie must not be confused with a valid credential.
        value=self.client.cookies.get(COOKIE)
        self.assertEqual(self.client.get(P+"device/check",headers={**self.h,"Cookie":f"{COOKIE}={value}; {COOKIE}={value}"}).status_code,401)
        self.assertIn("로컬",self.client.get("/").text)
        self.assertFalse(self.backend.calls)

    def test_bootstrap_expiration(self):
        self.t=NOW+121
        self.assertEqual(self.client.post("/local/bootstrap",headers=self.h,json={"capability":BOOT}).status_code,401)
        self.assertFalse(self.backend.calls)

    def test_opaque_local_session_and_route_query_matrix(self):
        self.connect()
        self.assertEqual(self.client.get(P+"status",headers=self.auth).status_code,200)
        self.assertEqual(self.client.get(P+"rooms?foreground_only=true",headers=self.auth).status_code,200)
        self.assertEqual(self.client.post(P+"rooms/refresh",headers=self.auth,json={}).status_code,200)
        self.assertEqual(self.backend.calls[-1][:2],("POST","rooms/refresh"))
        self.assertEqual(self.client.get(P+"rooms/refresh",headers=self.auth).status_code,404)
        self.assertEqual(self.client.post(P+"rooms/refresh",headers={LOCAL_HEADER:"1","Authorization":"Bearer "+self.token},json={}).status_code,403)
        self.assertEqual(self.client.get(P+"room?room_id="+ROOM,headers=self.auth).status_code,200)
        self.assertEqual(self.client.get(P+"send/"+UUID,headers=self.auth).status_code,200)
        self.assertEqual(self.client.post(P+"action",headers=self.auth,json={
            "action":"draft","room_id":ROOM,"text":"synthetic"}).status_code,200)
        self.assertEqual(self.backend.calls[-1][2]["Authorization"],"Bearer "+NATIVE)
        before=len(self.backend.calls)
        for url in (P+"rooms?foreground_only=true&foreground_only=false",P+"room",
                    P+"room?room_id=x",P+"status?x=y",P+"rooms?name=bad"):
            self.assertEqual(self.client.get(url,headers=self.auth).status_code,422)
        for url in (P+"enroll",P+"device/forget",P+"privileged/session",
                    P+"windows-build",P+"kakao/login","/internal/v1/self-chat/send"):
            self.assertIn(self.client.post(url,headers=self.auth,json={}).status_code,{404,405})
        self.assertEqual(self.client.get(P+"status",headers={**self.h,"Authorization":"Bearer "+NATIVE}).status_code,401)
        self.assertEqual(self.client.get(P+"status",headers={**self.auth,"X-Forwarded-For":"127.0.0.1"}).status_code,403)
        self.assertEqual(self.client.post(P+"action",headers={LOCAL_HEADER:"1","Authorization":"Bearer "+self.token},json={}).status_code,403)
        self.assertEqual(len(self.backend.calls),before)

    def test_new_session_invalidates_old_and_expiry(self):
        self.connect()
        old=self.auth.copy()
        token=self.client.post(P+"session",headers=self.h,json={}).json()["session_token"]
        self.assertNotEqual(token,self.token)
        self.assertEqual(self.client.get(P+"status",headers=old).status_code,401)
        self.auth["Authorization"]="Bearer "+token
        self.assertEqual(self.client.get(P+"status",headers=self.auth).status_code,200)
        self.t=NOW+3601
        self.assertEqual(self.client.get(P+"status",headers=self.auth).status_code,401)

    def test_photo_and_media_headers_bounded_backend(self):
        self.connect()
        h={**self.auth,"Content-Type":"image/png","X-Kakao-Room-Id":ROOM,"X-Kakao-Request-Id":UUID}
        self.assertEqual(self.client.post(P+"photo",headers=h,content=b"synthetic-only").status_code,200)
        self.assertEqual(self.backend.calls[-1][2]["X-Kakao-Request-Id"],UUID)
        self.assertEqual(self.client.post(P+"photo",headers={**h,"Content-Type":"text/html"},content=b"x").status_code,422)
        self.assertEqual(self.client.post(P+"photo",headers=self.auth,content=b"x").status_code,422)
        h={**self.auth,"X-Kakao-Filename":"file.bin"}
        self.assertEqual(self.client.post(P+"media",headers=h,content=b"synthetic-only").status_code,200)

    def test_local_lifecycle_explicit_start_only(self):
        self.connect()
        body={"action":"start","request_id":UUID,"confirm":"KAKAO_CLIENT_ONLY"}
        self.assertEqual(self.client.post(P+"lifecycle",headers=self.auth,json=body).status_code,200)
        before=len(self.backend.calls)
        for bad in ({**body,"action":"stop"},{**body,"action":"restart"},
                    {**body,"confirm":""},{**body,"request_id":"x"},{**body,"extra":1}):
            self.assertEqual(self.client.post(P+"lifecycle",headers=self.auth,json=bad).status_code,422)
        self.assertEqual(len(self.backend.calls),before)

    def test_deferred_send_flow_exact_route_and_screen_fence(self):
        payload={"room_id":ROOM,"text":"합성\n본문","request_id":UUID}
        self.assertEqual(self.client.post(P+"send-flow",headers=self.h,json=payload).status_code,401)
        self.connect()
        self.assertEqual(self.client.post(P+"send-flow",headers=self.auth,json=payload).status_code,200)
        self.assertNotIn(NATIVE,self.client.get(P+"send-flow/"+UUID,headers=self.auth).text)
        self.assertEqual(self.client.get(P+"send-flow/not-a-uuid",headers=self.auth).status_code,404)
        self.assertEqual(self.client.post("/local/screen/start",headers=self.auth,json={}).status_code,409)
        self.assertEqual(self.client.post(P+"rooms/refresh",headers=self.auth,json={}).status_code,409)
        self.backend.flow_state="dispatched_unconfirmed"
        self.assertEqual(self.client.get(P+"send-flow/"+UUID,headers=self.auth).status_code,200)
        self.assertEqual(self.client.post("/local/screen/start",headers=self.auth,json={}).status_code,200)

    def test_lost_flow_response_only_known_terminal_clears_screen_fence(self):
        self.connect()
        self.backend.flow_fail=True
        payload={"room_id":ROOM,"text":"synthetic","request_id":UUID}
        self.assertEqual(self.client.post(P+"send-flow",headers=self.auth,json=payload).status_code,502)
        self.assertEqual(self.client.post("/local/screen/start",headers=self.auth,json={}).status_code,409)
        self.backend.flow_fail=False
        self.backend.flow_state="dispatch_unknown"
        other="22222222-2222-4222-8222-222222222222"
        self.assertEqual(self.client.get(P+"send-flow/"+other,headers=self.auth).status_code,200)
        self.assertEqual(self.client.post("/local/screen/start",headers=self.auth,json={}).status_code,409)
        self.assertEqual(self.client.get(P+"send-flow/"+UUID,headers=self.auth).status_code,200)
        self.backend.send_active=True
        self.assertEqual(self.client.post("/local/screen/start",headers=self.auth,json={}).status_code,409)
        self.backend.send_active=False
        self.assertEqual(self.client.post("/local/screen/start",headers=self.auth,json={}).status_code,200)

    def test_read_saved_favorites_only_after_local_session_and_no_native_list(self):
        self.assertEqual(self.client.get(P+"favorites",headers=self.h).status_code,401)
        self.connect()
        result=self.client.get(P+"favorites",headers=self.auth)
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json()["state"],"favorites")
        self.assertFalse(result.json()["favorites"][0]["can_open"])
        self.assertEqual(result.headers["Cache-Control"],"no-store")
        method,path,headers,raw=self.backend.calls[-1]
        self.assertEqual((method,path,raw),("GET","favorites",None))
        self.assertEqual(headers["Authorization"],"Bearer "+NATIVE)
        self.assertEqual([call[1] for call in self.backend.calls],["device/check","session","favorites"])
        self.assertEqual(self.client.get(P+"favorites",headers=self.h).status_code,401)
        self.assertEqual(self.client.post(P+"favorites",headers=self.auth,json={}).status_code,404)
        self.assertEqual(self.client.get(P+"favorites?foreground_only=true",headers=self.auth).status_code,422)
        self.assertEqual(len(self.backend.calls),3)

    def test_local_favorite_candidate_fences_screen_and_routes_only_explicit_action(self):
        self.connect()
        favorite="F"*32
        nonce="N"*32
        begin={"action":"favorite_open","id":favorite}
        confirm={"action":"favorite_confirm","id":nonce,"favorite_id":favorite}
        cancel={"action":"favorite_cancel","id":nonce,"favorite_id":favorite}
        for body in (begin,{**begin,"action":"favorite_open_auto"},{**begin,"action":"favorite_bind_search"},confirm,{**confirm,"action":"favorite_confirm_visible"},{**confirm,"action":"favorite_confirm_existing"},{**confirm,"action":"favorite_open_recent"},{**confirm,"action":"favorite_confirm_write"},cancel):
            response=self.client.post(P+"rooms",headers=self.auth,json=body)
            self.assertEqual(response.status_code,200)
            method,path,headers,raw=self.backend.calls[-1]
            self.assertEqual((method,path),("POST","rooms"))
            self.assertEqual(json.loads(raw),body)
        for value in (True,None,"false"):
            self.backend.favorite_active=value
            response=self.client.post("/local/screen/start",headers=self.auth,json={})
            self.assertEqual(response.status_code,409)
            self.assertEqual(response.json()["detail"]["code"],"local_favorite_search_pending")
        self.backend.favorite_active=False
        self.assertEqual(self.client.post("/local/screen/start",headers=self.auth,json={}).status_code,200)
        self.assertEqual(self.client.post(P+"rooms",headers=self.auth,json=begin).status_code,409)

    def test_screen_independent_lease_blocks_chat_and_restarts_session(self):
        self.connect()
        self.assertEqual(self.client.get("/local/screen").status_code,403)
        self.assertEqual(self.client.post("/local/screen/start",headers=self.h,json={}).status_code,401)
        r=self.client.post("/local/screen/start",headers=self.auth,json={})
        self.assertEqual(r.json(),{"state":"started","expires_at":NOW+900})
        self.assertEqual(self.client.get(P+"rooms",headers=self.auth).status_code,409)
        self.assertEqual(self.client.post(P+"rooms/refresh",headers=self.auth,json={}).status_code,409)
        self.assertEqual(self.client.post(P+"action",headers=self.auth,json={}).status_code,409)
        self.assertIn("frame-ancestors 'self'", self.client.get("/local/screen").headers["content-security-policy"])
        self.assertEqual(self.client.get("/local/assets/core/rfb.js").status_code,200)
        self.assertEqual(self.client.get("/local/assets/foo.html").status_code,404)
        self.assertIn(self.client.get("/local/assets/%2e%2e/test.js").status_code,{403,404})
        self.assertEqual(self.client.post("/local/screen/stop",headers=self.h,json={}).json(),{"state":"stopped"})
        self.assertEqual(self.client.get(P+"status",headers=self.auth).status_code,401)
        self.assertEqual(self.client.get("/local/screen").status_code,403)
        self.assertEqual(self.client.post(P+"session",headers=self.h,json={}).status_code,200)

    def test_expired_or_closed_screen_keeps_relay_fence_until_finalizer(self):
        self.connect()
        self.client.post("/local/screen/start",headers=self.auth,json={})
        state=self.app.state.local
        state.screen_socket=state.screen_id
        self.t=NOW+901
        # Lease expires but old relay has not returned/closed.
        self.assertEqual(self.client.post(P+"session",headers=self.h,json={}).status_code,409)
        self.assertIsNotNone(state.screen_socket)
        self.assertIsNone(state.screen_id)
        self.assertEqual(self.client.get(P+"rooms",headers=self.auth).status_code,401)
        # Simulate actual upstream context exit + browser close finalizer.
        state.screen_socket=None
        self.assertEqual(self.client.post(P+"session",headers=self.h,json={}).status_code,200)

    def test_screen_ws_wrong_origin_cookie_and_active_lease(self):
        self.connect()
        with self.assertRaises(WebSocketDisconnect) as cm:
            with self.client.websocket_connect("ws://127.0.0.1:8080/local/screen/ws",headers={"Origin":ORIGIN}): pass
        self.assertEqual(cm.exception.code,1008)
        self.client.post("/local/screen/start",headers=self.auth,json={})
        for h in ({"Origin":"http://localhost:8080"},{"Origin":ORIGIN,"X-Forwarded-For":"127.0.0.1"},{}):
            with self.subTest(h=h):
                with self.assertRaises(WebSocketDisconnect):
                    with self.client.websocket_connect("ws://127.0.0.1:8080/local/screen/ws",headers=h): pass
        self.assertEqual(self.backend.screens,0)
        with self.client.websocket_connect("ws://127.0.0.1:8080/local/screen/ws",headers={"Origin":ORIGIN},subprotocols=["binary"]) as ws:
            self.assertEqual(ws.receive_bytes(),b"rfb-fixture")
            # A second socket must not clear the first socket's ownership.
            for _ in range(2):
                with self.assertRaises(WebSocketDisconnect):
                    with self.client.websocket_connect("ws://127.0.0.1:8080/local/screen/ws",headers={"Origin":ORIGIN}): pass
            self.assertEqual(self.backend.screens,1)
            self.t=NOW+901
            with self.assertRaises(WebSocketDisconnect): ws.receive_bytes()
        self.assertEqual(self.client.get("/local/screen").status_code,403)

    def test_local_header_never_enables_production_auth(self):
        d=TestClient(main.app,base_url="http://127.0.0.1:8000")
        g=TestClient(gateway.app,base_url="http://127.0.0.1:8000")
        with mock.patch.dict("os.environ",{"KAKAO_LOCAL_INSTANCE":"isolated-v1",
                                            "KAKAO_LOCAL_BRIDGE_TOKEN":"B"*43}):
            h={LOCAL_HEADER:"1","Origin":ORIGIN,"X-Kakao-Local-Bridge":"B"*43}
            self.assertEqual(d.get("/v1/desktop-app/device/check",headers=h).status_code,401)
            self.assertEqual(d.get("/v1/desktop-app/device/check",headers={**h,"X-Kakao-App-Browser":"1"}).status_code,403)
            self.assertEqual(d.post("/local/bootstrap",headers=h,json={}).status_code,404)
            self.assertEqual(g.get("/internal/registered-screen/validate",headers=h).status_code,404)
            self.assertEqual(g.get("/v1/desktop/privileged/validate",headers=h).status_code,403)
