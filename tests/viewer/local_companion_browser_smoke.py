"""Optional actual loopback Chromium + real FastAPI, synthetic desktop only.

Run only with an unused loopback 8080 port and a local Playwright Chromium.
No Docker, real VNC, account, room, input or send. External HTTP blocked.
"""
import argparse
from contextlib import ExitStack, asynccontextmanager
import sys
import threading
import time
from unittest.mock import patch

import httpx
import uvicorn

from tests.api.test_native_app_http import NativeAppHttpTests
from tests.api.test_local_host import FakeRemote
from app import main
from app.handler.local_app_grant import issue, revoke
from app.handler.internal_draft import Focus
from app.local_mode.host import Grant, Reply, create_app, ORIGIN
from app.local_mode.launcher import listener

BOOT="B"*43
BRIDGE="L"*43
MOCK_RFB=b"""export default class RFB extends EventTarget {
  constructor(node,url){super();this.s=new WebSocket(url);this.s.binaryType='arraybuffer';
  this.s.onmessage=()=>this.dispatchEvent(new Event('connect'));
  this.s.onclose=()=>this.dispatchEvent(new Event('disconnect'));}
  disconnect(){this.s.close();}
}"""


def smoke(executable):
    from playwright.sync_api import sync_playwright,expect
    case=NativeAppHttpTests();case.setUp()
    sock=server=thread=None
    calls=[];errors=[];offsite=[];ws_count=[]
    class AsgiBackend:
        async def api(self,method,path,headers,body,limit=2*1024**2):
            calls.append((method,path))
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                         base_url="http://synthetic.local",trust_env=False,
                                         follow_redirects=False) as client:
                r=await client.request(method,"/v1/desktop-app/"+path,headers=headers,content=body)
            assert len(r.content)<=limit
            return Reply(r.status_code,r.content,r.headers.get("content-type",""),r.headers.get("content-disposition",""))
        async def asset(self,path):
            assert path=="core/rfb.js"
            return Reply(200,MOCK_RFB,"text/javascript")
        @asynccontextmanager
        async def screen(self,grant):
            ws_count.append(True)
            yield FakeRemote()
    try:
        with ExitStack() as es:
            es.enter_context(patch.dict("os.environ",{"KAKAO_LOCAL_INSTANCE":"isolated-v1","KAKAO_LOCAL_BRIDGE_TOKEN":BRIDGE}))
            es.enter_context(case.status_fixture())
            es.enter_context(patch.object(main,"reinstall_in_progress",return_value=False))
            def logged(*args,report_source,initial_recent=None):
                report_source("foreground_main")
                if initial_recent is not None:initial_recent("synthetic-main")
                return "logged_in"
            es.enter_context(patch.object(main,"account_state",side_effect=logged))
            case.rooms.list.return_value={
                "state":"recent","list_state":"read","favorite_scope":"shared",
                "rooms":[{"id":f"{i:032d}","name":"synthetic room" if i==1 else f"synthetic {i}",
                          "label":"synthetic room, preview" if i==1 else f"synthetic {i}, preview",
                          "can_open":True,"favorite":False} for i in range(1,6)],
                "favorites":[{"id":"F"*32,"name":"synthetic favorite","label":"synthetic favorite",
                              "favorite":True,"kind":"one_to_one","can_open":False},
                             {"id":"G"*32,"name":"synthetic room","label":"synthetic room",
                              "favorite":True,"kind":"unknown","can_open":False}]}
            case.rooms.capture_initial_recent.side_effect=[
                {"initial_recent_state":"ready","initial_recent":case.rooms.list.return_value},
                {"initial_recent_state":"fallback"}]
            case.rooms.complete_initial_status.return_value={"initial_recent_state":"fallback"}
            favorite_calls=[];recent_opens=[];blocked=False
            def action(owner,kind,token,auth,**kw):
                auth()
                nonlocal blocked
                if kind=="open":
                    assert token==f"{1:032d}" and kw.get("favorite_id") is None
                    recent_opens.append(token)
                    case.rooms.guard_room.return_value=case.focus
                    return {"state":"opened","room_id":"R"*32,"name":"synthetic room",
                            **({"recent_revalidate":True} if blocked else {})}
                kw["refresh_guard"]()
                favorite_calls.append((kind,token,kw["favorite_id"]))
                assert kind in {"favorite_prepare_auto","favorite_select_auto","favorite_cleanup_auto","favorite_bind_search","favorite_select_write","favorite_cleanup_write","favorite_confirm_write"}
                if kind=="favorite_confirm_write":
                    assert (token,kw["favorite_id"])==("E"*32,"G"*32)
                    case.rooms.guard_room.return_value=case.focus
                    return {"state":"favorite_reactivated","room_id":"L"*32,"favorite_id":"G"*32,
                            "name":"synthetic room","room_kind":"unknown","bound_kind":"unknown",
                            "write_evidence":"exact_recent_row","recent_revalidate":True}
                if kind=="favorite_prepare_auto":
                    if token=="G"*32:
                        if blocked:
                            return {"state":"favorite_existing_candidate","favorite_id":token,"name":"synthetic room",
                                    "verification":"existing_window","confirmation_id":"E"*32,"recent_match":"synthetic room, preview"}
                        blocked=True
                        return {"state":"favorite_blocked","stage":"search","favorite_id":token,
                                "reason":"app_favorite_search_unverified","recent_revalidate":True}
                    assert token=="F"*32 and kw["favorite_id"] is None
                    return {"state":"favorite_ready","favorite_id":"F"*32,"confirmation_id":"A"*32}
                if kind=="favorite_select_auto":
                    assert token=="A"*32 and kw["favorite_id"]=="F"*32
                    case.rooms.guard_room.return_value=Focus(11,11,"synthetic favorite",20,"synthetic start")
                    return {"state":"favorite_reactivated","room_id":"Q"*32,"favorite_id":"F"*32,
                            "name":"synthetic favorite","room_kind":"one_to_one","room_access":"read_only","cleanup":True}
                if kind=="favorite_cleanup_auto":
                    assert token=="Q"*32 and kw["favorite_id"]=="F"*32
                    return {"state":"favorite_cleaned","favorite_id":"F"*32}
                if kind=="favorite_bind_search":
                    assert token=="F"*32 and kw["favorite_id"] is None
                    return {"state":"favorite_write_candidate","favorite_id":"F"*32,"name":"synthetic favorite",
                            "confirmation_id":"C"*32,"verification":"visible_only","label":"synthetic favorite, literal <b> preview"}
                case.rooms.guard_room.return_value=Focus(11,11,"synthetic favorite",20,"synthetic start")
                if kind=="favorite_select_write":
                    assert (token,kw["favorite_id"])==("C"*32,"F"*32)
                    return {"state":"favorite_reactivated","room_id":"I"*32,"favorite_id":"F"*32,
                            "name":"synthetic favorite","room_kind":"one_to_one","room_access":"read_only",
                            "verification":"visible_only","cleanup_write":True}
                assert kind=="favorite_cleanup_write" and (token,kw["favorite_id"])==("I"*32,"F"*32)
                return {"state":"favorite_reactivated","room_id":"W"*32,"favorite_id":"F"*32,
                        "name":"synthetic favorite","room_kind":"one_to_one","verification":"visible_only",
                        "write_evidence":"exact_search_row","bound_kind":"one_to_one"}
            case.rooms.action.side_effect=action
            case.rooms.room_access.side_effect=lambda owner,room_id:"read_only" if room_id in {"Q"*32,"I"*32} else None
            es.enter_context(patch.object(main.visible_bubbles,"capture",return_value={
                "items":[{"direction":"incoming","text":"synthetic UIA body","status":"read",
                          "timestamp":"오전 9:00"}],"state":"read"}))
            data=issue(BRIDGE,registry=case.registry)
            grant=Grant(data["device_token"],data["device_id"],data["expires_at"])
            app=create_app(grant=grant,bootstrap=BOOT,backend=AsgiBackend())
            sock=listener()
            server=uvicorn.Server(uvicorn.Config(app,host="127.0.0.1",port=8080,
                                                  proxy_headers=False,access_log=False,log_level="error"))
            thread=threading.Thread(target=server.run,kwargs={"sockets":[sock]},daemon=True);thread.start()
            deadline=time.monotonic()+10
            while not server.started and time.monotonic()<deadline:time.sleep(.05)
            assert server.started
            with sync_playwright() as p:
                kwargs={"args":["--no-sandbox","--disable-dev-shm-usage"]}
                if executable:kwargs["executable_path"]=executable
                b=p.chromium.launch(**kwargs)
                try:
                    page=b.new_page(viewport={"width":1440,"height":900})
                    def intercept(r):
                        if r.request.url.startswith(ORIGIN+"/"):r.continue_()
                        else:offsite.append(True);r.abort()
                    page.route("**/*",intercept)
                    page.on("pageerror",lambda e:errors.append(str(e)))
                    page.goto(ORIGIN+"/#"+BOOT,wait_until="domcontentloaded")
                    expect(page.locator("#app-connection-badge")).to_have_text("로컬 연결 완료",timeout=12000)
                    expect(page.locator("#app-recent > li")).to_have_count(5,timeout=12000)
                    assert calls.count(("POST","status"))==1 and calls.count(("POST","rooms/refresh"))==0,calls
                    assert page.url==ORIGIN+"/"
                    assert not page.locator("#app-register-code").is_visible()
                    expect(page.locator("#app-connection-badge")).to_have_text("로컬 연결 완료")
                    page.locator("#app-recent button[title='synthetic room']").click()
                    expect(page.locator("#app-messages")).to_contain_text("synthetic UIA body",timeout=10000)
                    expect(page.locator("#app-compose")).to_be_enabled()
                    expect(page.locator("#app-send")).to_be_disabled()
                    assert calls.count(("POST","session"))==1
                    received=[]
                    def reject_dialog(dialog):
                        received.append(dialog.message)
                        dialog.dismiss()
                    page.on("dialog",reject_dialog)
                    page.locator("#app-favorites button[title='synthetic favorite']").click()
                    expect(page.locator("#app-room-title")).to_have_text("synthetic favorite",timeout=12000)
                    expect(page.locator("#app-messages")).to_contain_text("synthetic UIA body",timeout=12000)
                    expect(page.locator("#app-recent > li")).to_have_count(5)
                    expect(page.locator("#app-recent button[title='synthetic room']")).to_have_count(1)
                    assert not received,received
                    expect(page.locator("#app-favorite-choice")).to_be_hidden()
                    expect(page.locator("#app-compose")).to_be_disabled()
                    expect(page.locator("#app-status")).to_contain_text("검색어 정리 완료")
                    assert favorite_calls==[("favorite_prepare_auto","F"*32,None),("favorite_select_auto","A"*32,"F"*32),("favorite_cleanup_auto","Q"*32,"F"*32)]
                    page.locator("#app-favorite-bind-write").click()
                    expect(page.locator("#app-favorite-choice")).to_be_visible(timeout=12000)
                    expect(page.locator("#app-favorite-choice-text")).to_contain_text("literal <b> preview")
                    expect(page.locator("#app-favorite-choice-text b")).to_have_count(0)
                    page.locator("#app-favorite-choice-actions button").filter(has_text="작성 연결").click()
                    expect(page.locator("#app-compose")).to_be_enabled(timeout=12000)
                    expect(page.locator("#app-send")).to_be_disabled()
                    expect(page.locator("#app-favorite-choice")).to_be_hidden()
                    assert not received,received
                    assert favorite_calls==[("favorite_prepare_auto","F"*32,None),("favorite_select_auto","A"*32,"F"*32),("favorite_cleanup_auto","Q"*32,"F"*32),("favorite_bind_search","F"*32,None),("favorite_select_write","C"*32,"F"*32),("favorite_cleanup_write","I"*32,"F"*32)]
                    assert calls.count(("POST","rooms/refresh"))==0
                    page.locator("#local-screen-start").click()
                    expect(page.locator("#local-screen-frame iframe")).to_have_count(1,timeout=10000)
                    frame=page.frame_locator("#local-screen-frame iframe")
                    frame.locator("#display").wait_for(state="visible",timeout=10000)
                    frame.locator("#state").wait_for(state="attached",timeout=10000)
                    expect(frame.locator("#state")).to_be_hidden(timeout=10000)
                    assert len(ws_count)==1, (len(ws_count),len(errors))
                    expect(page.locator("#general-app")).to_have_attribute("inert","")
                    with page.expect_navigation(wait_until="domcontentloaded"):
                        page.locator("#local-screen-stop").click()
                    expect(page.locator("#app-connection-badge")).to_have_text("로컬 연결 완료",timeout=12000)
                    expect(page.locator("#app-recent > li")).to_have_count(5,timeout=12000)
                    expect(page.locator("#local-screen-frame iframe")).to_have_count(0)
                    assert calls.count(("POST","session"))==2,calls
                    assert calls.count(("POST","status"))==2 and calls.count(("POST","rooms/refresh"))==1,calls
                    # An unlinked, same-title favorite fails before selection.
                    # Plain recent click should not enter a 90s link prompt,
                    # and must send one exact ticket after fresh validation.
                    page.locator("#app-favorites button[title='synthetic room']").click()
                    expect(page.locator("#app-recent")).to_have_attribute("data-list-state","revalidate",timeout=10000)
                    expect(page.locator("#app-compose")).to_be_disabled()
                    expect(page.locator("#app-favorite-choice")).to_be_hidden()
                    page.locator("#app-recent button[title='synthetic room']").click(timeout=5000)
                    expect(page.locator("#app-messages")).to_contain_text("synthetic UIA body",timeout=10000)
                    expect(page.locator("#app-compose")).to_be_enabled()
                    expect(page.locator("#app-favorite-choice")).to_be_hidden()
                    assert recent_opens==[f"{1:032d}"]*2 and favorite_calls[-1]==("favorite_prepare_auto","G"*32,None)
                    assert calls.count(("POST","rooms/refresh"))==1 and not received
                    page.locator("#app-favorites button[title='synthetic room']").click()
                    expect(page.locator("#app-favorite-choice-text")).to_contain_text("synthetic room, preview")
                    page.locator("#app-favorite-choice-actions button").filter(has_text="연결해 열기").click()
                    expect(page.locator("#app-compose")).to_be_enabled()
                    expect(page.locator("#app-messages")).to_contain_text("synthetic UIA body")
                    page.locator("#app-compose").fill("가상 입력\n123")
                    expect(page.locator("#app-compose")).to_have_value("가상 입력\n123")
                    page.locator("#app-compose").fill("")
                    expect(page.locator("#app-send")).to_be_disabled()
                    assert favorite_calls[-2:]==[("favorite_prepare_auto","G"*32,None),("favorite_confirm_write","E"*32,"G"*32)]
                    assert calls.count(("POST","rooms/refresh"))==1 and not received
                    assert not any(method=="GET" and path.startswith("rooms") for method,path in calls)
                    assert not offsite and not errors,(len(offsite),errors)
                    assert case.current.draft.call_count==0 and case.current.send.call_count==0
                    assert not any(path in {"enroll","action","photo"} for method,path in calls)
                    print("actual loopback + Chromium + native FastAPI fixture: PASS; recent=5; initial_fast=1; initial_fallback=1; recent_direct_same_name=2; blocked_favorite_revalidated=1; auto_favorite_search=1; explicit_write_link=1; exact_existing_recent_write=1; screen_ws=1; fresh_app_session=1; device_code_input=0; draft_send=0; external_requests=0")
                finally:b.close()
            revoke(BRIDGE,data["device_id"],data["device_token"],registry=case.registry)
    finally:
        if server:server.should_exit=True
        if thread:thread.join(5)
        if sock:sock.close()
        case.doCleanups()


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--chromium",help="optional existing Chromium executable")
    smoke(p.parse_args().chromium)
