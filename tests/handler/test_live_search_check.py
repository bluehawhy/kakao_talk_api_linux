"""Retained legacy manual diagnostic regressions (synthetic Wine/paint fixtures)."""
import base64
from dataclasses import replace
from io import BytesIO
from unittest import TestCase
from unittest.mock import ANY, Mock, call, patch
from uuid import uuid4

from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.uia import search_clipboard
from app.handler import live_search_check as checks
from app import main
from app.handler.closed_room_target import Shell
from app.desktop.desktop_control import ClipboardProofError, DesktopError


ROUTE="/v1/desktop/chat-send/live-search"
GEO=(0,0,400,640)
SHELL=Shell(8,15,"fixture-process","카카오톡",400,640)
TAB=[4,6,82,56,56,50019,0,1,1,0,48]
HEADER=[11,88,36,50,25,50019,0,1,1,0,48]
LIST=[19,68,114,332,425,50008,0,0,0,0,0]
EDIT=[16,122,83,164,19,50004,0,1,0,0,48|512]
STALE_EDIT=[16,102,33,219,19,50004,0,1,0,0,48]
CARET=[16,150,84,1,17]
ROW=[20,82,114,304,70,50007,0,1,4,0,48|2048|65536]
ALT=[21,82,184,304,70,50007,0,1,5,0,48|8192]


def frame(*,kind="chats",field=None,caret=False,results=(),ink=None,shell=SHELL,geo=GEO):
    img=Image.new("RGB",geo[2:],"white")
    draw=ImageDraw.Draw(img)
    draw.rectangle((88,38,110,55),fill="black")
    if field and ink:
        draw.rectangle((field[1]+9,field[2]+3,field[1]+45,field[2]+15),fill="black")
    for row in results:
        draw.rectangle((row[1]+70,row[2]+13,row[1]+105,row[2]+28),
                       fill="black" if row[10]&65536 else "gray")
    out=BytesIO()
    img.save(out,format="PNG")
    return {"bounds":list(geo),"total":28,"rows":[TAB,*([HEADER] if kind=="chats" else []),LIST,*([field] if field else []),*results],
            "png":base64.b64encode(out.getvalue()).decode(),"_native_geometry":geo,"_native_shell":shell,
            "_test_kind":kind,**({"_native_search_caret":CARET} if caret else {})}


def result_panel(entries=(),*,noise=False,unknown_field=True):
    """Synthetic room list pixels; no other panel pixels or result names."""
    field=[*EDIT[:-1],48] if unknown_field else EDIT
    result=frame(field=field,caret=True)
    img=checks._image(result)
    draw=ImageDraw.Draw(img)
    for i,(shape,flags) in enumerate(entries):
        y=114+i*70
        label=4 if flags&65536 else 5
        row=[25+i,82,y,304,70,50007,0,1,label,0,flags]
        result["rows"].append(row)
        # Only the first line is eligible. The lower preview and right
        # timestamp can differ without changing this visual identity.
        x=82+75
        draw.rectangle((x,y+13,x+17,y+24),fill="black")
        draw.rectangle((x+3,y+16,x+3+shape,y+19),fill="white")
        if noise:
            draw.rectangle((386-34,y+26,386-23,y+30),fill="black")
            draw.rectangle((x,y+50,x+44,y+54),fill="black")
    if noise:
        draw.rectangle((225,539,280,580),fill="black")
    out=BytesIO()
    img.save(out,format="PNG")
    result["png"]=base64.b64encode(out.getvalue()).decode()
    return result


class LiveSearchTests(TestCase):
    def setUp(self):
        self.desktop=Mock()
        self.desktop.click_positioned.side_effect=lambda *,guard:guard()
        self.worker=checks.LiveSearchCheck(self.desktop)
        # Keep the old manual diagnostic implementation covered, independently
        # of the production OCR-free route tested in test_live_search_uia.py.
        self.enterContext(patch.object(self.worker,"run_uia",side_effect=self.worker.run))
        self.enterContext(patch.object(self.worker.native,"guard"))
        self.native_write=self.enterContext(patch.object(self.worker.hybrid,"_native_replace_search",return_value=None))
        self.native_write.side_effect=self.native_write_result
        self.native_read=self.enterContext(patch.object(self.worker.hybrid,"_native_read_search_value",return_value="unavailable"))
        self.snap=self.enterContext(patch.object(checks.nav,"_observe"))
        self.enterContext(patch.object(checks.tab_timeline,"rendered_baseline",return_value="friends"))
        self.enterContext(patch.object(checks.tab_timeline,"baseline",return_value=({"state":"unavailable"},None)))
        self.timeline=self.enterContext(patch.object(checks.tab_timeline,"observe",return_value={"samples":[]}))
        self.current=[SHELL,GEO]
        for module in (checks,checks.nav):
            self.enterContext(patch.object(module,"shell_identity",side_effect=lambda *_a,**_k:self.current[0]))
            self.enterContext(patch.object(module,"_geometry",side_effect=lambda *_:self.current[1]))
        self.commands=self.enterContext(patch.object(checks,"_run",return_value=b"8"))
        self.enterContext(patch.object(checks.nav,"_run",self.commands))
        self.enterContext(patch.object(checks.nav,"visually_chat",side_effect=lambda f,**_k:f["_test_kind"]=="chats"))
        self.enterContext(patch.object(checks.nav,"public_tab_view",side_effect=lambda f:f["_test_kind"]))
        self.enterContext(patch.object(checks.nav,"main_render_missing",side_effect=lambda f:f["_test_kind"]=="blank"))
        self.enterContext(patch.object(checks,"settle_pointer",return_value=None))
        self.confirm_pointer=self.enterContext(patch.object(checks,"confirm_pointer",return_value=None))
        self.enterContext(patch.object(checks.nav,"confirm_pointer",return_value=None))
        self.enterContext(patch.object(checks.nav,"settle_pointer",return_value=None))
        self.enterContext(patch.object(checks.time,"sleep"))
        self.enterContext(patch.object(self.worker,"_view",side_effect=lambda f:f["_test_kind"]))
        self.native_paste=self.enterContext(patch.object(
            self.worker,"_native_clipboard",return_value=("attempted","paste_sent")))
        self.enterContext(patch.object(main,"_live_search",self.worker))
        self.enterContext(patch.object(main,"authorize_viewer_session",side_effect=self.authorize))
        self.client=TestClient(main.app)
        self.empty=frame(field=EDIT,caret=True)
        self.exact=frame(field=[*EDIT[:-1],48|1024|16384],caret=True,results=[ROW],ink=True)

    def native_write_result(self,*_args,prekey_refusal,**_kwargs):
        if self.native_write.return_value is None:
            prekey_refusal("value_pattern_native_edit_class_unverified")
        return self.native_write.return_value

    @staticmethod
    def authorize(header):
        if header not in {"Bearer owner","Bearer second"}:
            raise HTTPException(401,detail={"code":"viewer_session_required"})

    def post(self,stage,auth="Bearer owner",**fields):
        return self.client.post(ROUTE,headers={"Authorization":auth or ""},json={"stage":stage,**fields})

    def begin(self,view=None):
        self.snap.side_effect=None
        self.snap.return_value=frame() if view is None else view
        r=self.post("tab")
        self.assertEqual(r.json()["state"],"already_on_chats")
        return r.json()["tab_ticket"]

    def query(self,tab,request=None,frames=None):
        self.snap.side_effect=(frames if frames is not None else
                               [self.empty,self.empty,self.empty,self.exact,self.exact])
        return self.post("query",tab_ticket=tab,query="합성검색",request_id=str(request or uuid4()))

    def test_keyboard_directions_never_fall_back_to_click_or_grant_search_ticket(self):
        # 두 실제 API 경로 모두 포커스 재증명 1회 및 1회 키 디스패치만.
        self.timeline.return_value={"stop":"observation_budget","first_rendered_target_capture_ms":[155,180]}
        tab=self.begin()
        for source,target in (("friends","chats"),("chats","friends")):
            with self.subTest(target=target):
                before,after=frame(kind=source),frame(kind=target)
                self.desktop.screenshot_png.return_value=base64.b64decode(before["png"])
                self.snap.side_effect=[before,after]
                def send(goal,geometry,approve,_deadline,*,expected_xid):
                    self.assertEqual(expected_xid,SHELL.id)
                    self.assertEqual((goal,geometry),(target,GEO))
                    approve()
                    return "space_sent",100,150
                with (patch.object(checks.keyboard_focus,"raw_x11_focus",return_value=8),
                      patch.object(checks.tab_keyboard,"press",side_effect=send) as press):
                    data=self.post("keyboard_"+target,request_id=str(uuid4())).json()
                self.assertEqual(data["state"],"keyboard_tab_verified")
                self.assertEqual((data["before"],data["after"]),(source,target))
                self.assertNotIn("tab_ticket",data)
                self.assertFalse(data["chat_list_ready"])
                press.assert_called_once()
        self.assertNotIn(tab,self.worker.tabs)
        self.desktop.click_positioned.assert_not_called()
        self.desktop.press.assert_not_called()
        self.native_write.assert_not_called()
        self.assertFalse(any(i.args[:2]==("xdotool","click") for i in self.commands.call_args_list))

    def test_keyboard_prekey_failure_and_same_request_replay_do_not_send(self):
        self.snap.return_value=frame(kind="friends")
        request=str(uuid4())
        with (patch.object(checks.keyboard_focus,"raw_x11_focus",return_value=8),
              patch.object(checks.tab_keyboard,"press",
                           return_value=("tab_role_not_keyboard_actionable",None,100)) as press):
            rejected=self.post("keyboard_chats",request_id=request)
            self.assertEqual(rejected.status_code,409)
            detail=rejected.json()["detail"]
            self.assertFalse(detail["action_attempted"])
            self.assertEqual(detail["tab_trace"]["key_receipt"],"tab_role_not_keyboard_actionable")
            again=self.post("keyboard_chats",request_id=request)
            self.assertEqual(again.json()["detail"]["code"],"keyboard_tab_request_already_used")
            press.assert_called_once()
        self.timeline.assert_not_called()
        self.desktop.click_positioned.assert_not_called()

    def test_rail_pixel_change_or_key_receipt_alone_cannot_pass(self):
        before=frame(kind="friends")
        self.snap.return_value=before
        self.timeline.return_value={"stop":"observation_budget","first_rendered_target_capture_ms":None,
                                    "samples":[{"rail_pixels_changed":True}]}
        with (patch.object(checks.keyboard_focus,"raw_x11_focus",return_value=8),
              patch.object(checks.tab_keyboard,"press",return_value=("space_sent",100,150)) as press):
            detail=self.post("keyboard_chats",request_id=str(uuid4())).json()["detail"]
        self.assertTrue(detail["action_attempted"])
        self.assertEqual(detail["code"],"keyboard_tab_transition_unconfirmed")
        self.assertFalse(detail["tab_trace"]["chat_list_ready"])
        press.assert_called_once()
        self.desktop.click_positioned.assert_not_called()

    def test_keyboard_tab_rejects_anonymous_custom_keys_and_noop(self):
        self.snap.return_value=frame(kind="chats")
        with patch.object(checks.tab_keyboard,"press") as press:
            self.assertEqual(self.post("keyboard_chats",auth=None,request_id=str(uuid4())).status_code,401)
            self.assertEqual(self.post("keyboard_chats",request_id=str(uuid4()),key="Return").status_code,422)
            self.assertEqual(self.post("keyboard_chats",request_id=str(uuid4()),query="합성").status_code,422)
            data=self.post("keyboard_chats",request_id=str(uuid4())).json()
            self.assertEqual(data["state"],"keyboard_tab_already_selected")
            self.assertFalse(data["action_attempted"])
            press.assert_not_called()

    def test_real_route_three_independent_stages(self):
        # 목적/방법: 친구→채팅 전환은 클릭 한 번뿐이고, 검색 입력/결과가 뒤의 별도 요청에만 실행되는지 확인.
        before,after=frame(kind="friends"),frame()
        self.desktop.screenshot_png.return_value=base64.b64decode(before["png"])
        self.snap.side_effect=[before,after]
        tab=self.post("tab").json()
        self.assertEqual(tab["state"],"tab_verified")
        self.assertEqual((tab["before"],tab["after"]),("friends","chats"))
        self.desktop.click_positioned.assert_called_once_with(guard=ANY)
        self.assertFalse(any(i.args[:2]==("xdotool","click") for i in self.commands.call_args_list))
        self.desktop.press.assert_not_called()
        query=self.query(tab["tab_ticket"]).json()
        self.assertEqual(query["state"],"query_verified")
        self.assertEqual(query["evidence"],"uia_value")
        self.native_paste.assert_called_once()
        self.desktop.press.assert_not_called()
        n=self.commands.call_count
        self.snap.side_effect=[self.exact,self.exact]
        result=self.post("results",tab_ticket=tab["tab_ticket"],query_ticket=query["query_ticket"])
        self.assertEqual(result.json(),{"state":"results_exact","visible_rows":1,"exact_rows":[1],"client_size":[400,640]})
        self.assertEqual(self.commands.call_count,n)
        self.native_paste.assert_called_once()
        self.desktop.press.assert_not_called()
        self.assertNotIn("합성검색",result.text)

    def test_stage1_timeline_runs_after_one_click_and_is_not_a_tab_ticket(self):
        # 목적/방법: 접근성/캡처 타임라인이 채팅을 관측했다고 해도
        # 기존 최종 전환 검증에 실패하면 티켓이나 중복 클릭은 없어야 한다.
        before=frame(kind="friends")
        self.desktop.screenshot_png.return_value=base64.b64decode(before["png"])
        self.snap.side_effect=[before,before]
        clicks=[]
        self.desktop.click_positioned.side_effect=lambda *,guard:(guard(),clicks.append("one"))
        def read(*args,**kwargs):
            self.assertEqual(clicks,["one"])
            self.assertLessEqual(args[7],args[8])
            return {"samples":[],"first_rendered_chats_capture_ms":[20,25]}
        self.timeline.side_effect=read
        r=self.post("tab")
        self.assertEqual(r.status_code,409)
        result=r.json()["detail"]
        self.assertEqual(result["code"],"chat_view_unconfirmed_after_click")
        self.assertTrue(result["action_attempted"])
        self.assertNotIn("tab_ticket",result)
        self.assertEqual(clicks,["one"])
        self.timeline.assert_called_once()

    def test_stage1_calls_the_shared_transport_without_prewarming_pointer(self):
        # 목적/방법: 실기기에서 통과한 기존 탭 전환 API 동작을 그대로 사용하고 사전 포인터 이동이나 두 번째 입력을 추가하지 않는다.
        before,after=frame(kind="friends"),frame()
        self.desktop.screenshot_png.return_value=base64.b64decode(before["png"])
        self.snap.side_effect=[before,after]
        with patch.object(checks,"settle_pointer") as move:
            r=self.post("tab")
        self.assertEqual(r.json()["transport"],"shared_tab_navigation")
        self.assertEqual(r.json()["navigation_receipt"],"navigation_verified")
        move.assert_not_called()
        self.desktop.click_positioned.assert_called_once_with(guard=ANY)
        self.desktop.press.assert_not_called()

    def test_stage1_existing_owned_search_uses_one_native_read_without_transition(self):
        # 목적/방법: 이미 열린 검색 입력칸의 실제 커서로만 새 티켓을
        # 만든다. 기존 채팅 탭 전환·클릭·창 크기 변경은 실행하지 않는다.
        self.snap.return_value=self.empty
        with (patch.object(checks.nav,"_refresh_logical_chat") as legacy,
              patch.object(checks.window_maximize,"display_mode") as resize):
            r=self.post("tab")
        payload=r.json()
        self.assertEqual(payload["state"],"already_on_chats")
        self.assertEqual(payload["navigation_receipt"],"already_open_search")
        self.assertTrue(payload["search_caret_verified"])
        self.assertIn("tab_ticket",payload)
        self.assertNotIn("before",payload)
        self.snap.assert_called_once_with(ANY,self.desktop,native_context=True)
        legacy.assert_not_called()
        resize.assert_not_called()
        self.desktop.click_positioned.assert_not_called()
        self.desktop.press.assert_not_called()

    def test_stage1_existing_caret_without_owned_edit_never_clicks(self):
        # 목적/방법: 실제 커서가 있어도 UIA Edit에 독립적인 소유권이
        # 없으면 새 티켓이나 탭 클릭을 허용하지 않는다.
        self.snap.return_value=frame(field=[*EDIT[:-1],512],caret=True)
        r=self.post("tab")
        self.assertEqual(r.json()["detail"]["code"],"clipboard_search_owner_unverified")
        self.assertFalse(r.json()["detail"]["action_attempted"])
        self.assertNotIn("tab_ticket",r.json())
        self.desktop.click_positioned.assert_not_called()
        self.desktop.press.assert_not_called()

    def test_motion_only_one_native_tab_and_no_token_for_cross_session(self):
        # 목적/방법: 실제 검색칸을 확인한 뒤 Tab 1회와 긍정적 이동
        # 응답만 허용한다. 다른 세션·같은 요청의 재실행·리턴 키 모두 금지한다.
        self.snap.return_value=self.empty
        tab=self.post("tab").json()["tab_ticket"]
        self.commands.reset_mock()
        self.commands.return_value=b"search_motion verified win32_focus_moved"
        request=str(uuid4())
        payload={"tab_ticket":tab,"request_id":request}
        self.assertEqual(self.post("motion",auth="Bearer second",**payload).json()["detail"]["code"],
                         "search_ticket_invalid")
        self.commands.assert_not_called()
        result=self.post("motion",**payload).json()
        self.assertEqual(result,{"state":"keyboard_motion_verified","evidence":"win32_focus_moved",
                                 "action_attempted":True,"focus_restored":False})
        self.assertEqual(self.post("motion",**payload).json()["detail"]["code"],"search_request_already_used")
        self.commands.assert_called_once_with("wine","/opt/kakao/kakao-accessibility.exe","staged_search_motion",
                                              "가","122,83,286,102",timeout=6,expected_xid=SHELL.id)
        self.native_write.assert_not_called()
        self.desktop.press.assert_not_called()

    def test_ambiguous_motion_never_restores_or_accepts_text_payload(self):
        # 목적/방법: 모호한 이동 응답 이후 자동 복원, 재실행, 텍스트
        # 입력이 없도록 한다. 모션 요청에 검색어 자체가 들어오면 거절한다.
        self.snap.return_value=self.empty
        tab=self.post("tab").json()["tab_ticket"]
        self.commands.reset_mock()
        self.commands.return_value=b"search_motion attempted movement_unverified"
        payload={"tab_ticket":tab,"request_id":str(uuid4())}
        self.assertEqual(self.post("motion",query="보내지 않음",**payload).status_code,422)
        r=self.post("motion",**payload)
        self.assertEqual(r.json()["detail"],{"code":"search_motion_unconfirmed","action_attempted":True})
        self.commands.assert_called_once()
        self.native_write.assert_not_called()
        self.desktop.press.assert_not_called()

    @staticmethod
    def keyboard_sample(**overrides):
        return {"root":577,"pid":2027,"focus":578,"caret":[151,84,152,100],
                "search_focus":1,"modifiers_idle":1,"uia_role":50033,"uia_rect":[0,0,400,640],
                "uia_owned":0,**overrides}

    def test_x11_tab_compares_private_native_samples_without_text_or_replay(self):
        # 목적/방법: 같은 창의 실제 Win32 포커스가 Tab 한 번 뒤 이동하는
        # 상황을 만들고, 안전하게 익명화한 비교 결과만 제공하는지 검증한다.
        tab=self.begin(self.empty)
        after=self.keyboard_sample(focus=579,caret=[0,0,0,0],search_focus=0,uia_role=50000,
                                   uia_rect=[294,82,343,104],uia_owned=1)
        req=str(uuid4())
        with (patch.object(checks.keyboard_focus,"native_sample",
                           side_effect=[self.keyboard_sample(),after]) as native,
              patch.object(checks.keyboard_focus,"raw_x11_focus",side_effect=[81,82])):
            r=self.post("motion_x11",tab_ticket=tab,request_id=req)
        self.assertEqual(r.json()["state"],"keyboard_motion_verified")
        self.assertEqual(r.json()["evidence"],"win32_focus_moved")
        self.assertTrue(r.json()["keyboard_focus"]["x11_raw_focus_changed"])
        self.assertTrue(r.json()["keyboard_focus"]["win32_caret_changed"])
        self.assertIsNone(r.json()["keyboard_focus"]["after"]["caret_rect"])
        self.assertEqual(r.json()["keyboard_focus"]["after"]["uia_role"],50000)
        self.assertTrue(r.json()["keyboard_focus"]["before"]["search_caret"])
        self.assertNotIn("2027",r.text)
        self.assertNotIn("579",r.text)
        self.assertEqual(native.call_count,2)
        self.assertEqual(self.post("motion_x11",tab_ticket=tab,request_id=req).json()["detail"]["code"],
                         "search_request_already_used")
        self.desktop.press.assert_called_once_with("Tab")
        self.native_write.assert_not_called()
        self.desktop.click_positioned.assert_not_called()

    def test_x11_tab_with_same_ownership_reports_inconclusive_not_non_delivery(self):
        # 목적/방법: Tab 뒤 동일한 실제 창/커서일 때 입력 미수신이나
        # 성공이라고 추정하지 않고, 정해진 키 한 번만 실행하는지 확인한다.
        tab=self.begin(self.empty)
        with (patch.object(checks.keyboard_focus,"native_sample",return_value=self.keyboard_sample()),
              patch.object(checks.keyboard_focus,"raw_x11_focus",return_value=SHELL.id)):
            r=self.post("motion_x11",tab_ticket=tab,request_id=str(uuid4()))
        self.assertEqual(r.json()["state"],"keyboard_motion_inconclusive")
        self.assertEqual(r.json()["evidence"],"no_positive_focus_change")
        self.desktop.press.assert_called_once_with("Tab")
        self.native_write.assert_not_called()

    def test_x11_tab_rejects_unverified_raw_x_keyboard_focus_before_key(self):
        # 목적/방법: Wine 커서는 정상이나 X11 원본 키보드 포커스의
        # 부모를 입증할 수 없으면 키를 보낼 수 없어야 한다.
        tab=self.begin(self.empty)
        with (patch.object(checks.keyboard_focus,"native_sample",return_value=self.keyboard_sample()),
              patch.object(checks.keyboard_focus,"raw_x11_focus",
                           side_effect=DesktopError("unverified raw focus"))):
            r=self.post("motion_x11",tab_ticket=tab,request_id=str(uuid4()))
        self.assertEqual(r.json()["detail"],{"code":"x11_keyboard_focus_unverified","action_attempted":False})
        self.desktop.press.assert_not_called()

    def test_x11_ascii_authoritative_empty_then_exact_native_value_only_one_key(self):
        # 목적/방법: 빈 값을 증명한 Edit에 a 한 번을 보내고 실제 값과
        # 갱신된 목록은 기록하되 결과 티켓은 발급하지 않는다.
        tab=self.begin(self.empty)
        after=frame(field=[*EDIT[:-1],48|1024|16384],caret=True,ink=True,results=[ROW])
        self.snap.side_effect=[self.empty,self.empty,after,after]
        with (patch.object(checks.keyboard_focus,"native_sample",return_value=self.keyboard_sample()),
              patch.object(checks.keyboard_focus,"raw_x11_focus",return_value=SHELL.id)):
            r=self.post("ascii_x11",tab_ticket=tab,request_id=str(uuid4()))
        out=r.json()
        self.assertEqual(out["state"],"keyboard_ascii_verified")
        self.assertEqual(out["evidence"],"uia_value")
        self.assertTrue(out["edit_pixels_changed"])
        self.assertTrue(out["result_view_changed"])
        self.assertNotIn("query_ticket",out)
        self.desktop.press.assert_called_once_with("a")
        self.native_write.assert_not_called()
        self.desktop.click_positioned.assert_not_called()

    def test_x11_ascii_owned_exact_placeholder_and_new_result_allows_exact_visual_receipt(self):
        # 목적/방법: Wine이 값 정보를 주지 않을 때, 소유된 입력칸의
        # 정확한 빈 안내 문구와 실제 a·갱신 결과가 모두 있는지 확인한다.
        from types import SimpleNamespace
        tab=self.begin(self.empty)
        prior=frame(field=[*EDIT[:-1],48],caret=True)
        after=frame(field=[*EDIT[:-1],48],caret=True,ink=True,results=[ROW])
        self.snap.side_effect=[prior,prior,after,after]
        with (patch.object(checks.keyboard_focus,"native_sample",return_value=self.keyboard_sample()),
              patch.object(checks.keyboard_focus,"raw_x11_focus",return_value=SHELL.id),
              patch.object(checks.AutoSelfRoom,"_search_label",return_value=("채팅방참여자검색",None)),
              patch.object(checks,"_ocr",return_value=[[SimpleNamespace(text="a",confidence=91)]]) as ocr):
            r=self.post("ascii_x11",tab_ticket=tab,request_id=str(uuid4()))
        self.assertEqual(r.json()["state"],"keyboard_ascii_verified")
        self.assertEqual(r.json()["evidence"],"exact_edit_crop_and_new_results")
        self.assertNotIn("query_ticket",r.json())
        crop,region=ocr.call_args.args
        self.assertEqual(crop.size,(EDIT[3],EDIT[4]))
        self.assertEqual(region,(0,0,EDIT[3],EDIT[4]))
        self.desktop.press.assert_called_once_with("a")

    def test_x11_ascii_does_not_override_authoritative_nonempty_or_allow_arbitrary_input(self):
        # 목적/방법: 이미 내용이 있는 검색창과 임의 요청 문자열을
        # 공급해 a, Enter, 다른 전송 동작이 모두 발생하지 않게 한다.
        tab=self.begin(self.empty)
        self.snap.return_value=frame(field=[*EDIT[:-1],48|1024],caret=True)
        payload={"tab_ticket":tab,"request_id":str(uuid4())}
        self.assertEqual(self.post("ascii_x11",query="임의 메시지",**payload).status_code,422)
        with patch.object(checks.AutoSelfRoom,"_search_label",return_value=("채팅방참여자검색",None)):
            r=self.post("ascii_x11",**payload)
        detail=r.json()["detail"]
        self.assertEqual(detail["code"],"server_keyboard_search_not_empty")
        self.assertFalse(detail["action_attempted"])
        self.assertFalse(detail["keyboard_preflight"]["initial_empty"])
        self.desktop.press.assert_not_called()

    def test_x11_ascii_native_read_guard_failure_keeps_attempted_and_never_retries(self):
        # 목적/방법: a 뒤 제공자 재확인에서 창이 변경되었다고 가정해
        # 입력 시도를 숨기거나 한 번 더 전달하지 않는지 확인한다.
        tab=self.begin(self.empty)
        after=frame(field=[*EDIT[:-1],48],caret=True,ink=True)
        self.snap.side_effect=[self.empty,self.empty,after,after]
        self.native_read.side_effect=checks.NamedChatError("hybrid_window_geometry_changed")
        request=str(uuid4())
        with (patch.object(checks.keyboard_focus,"native_sample",return_value=self.keyboard_sample()),
              patch.object(checks.keyboard_focus,"raw_x11_focus",return_value=SHELL.id)):
            r=self.post("ascii_x11",tab_ticket=tab,request_id=request)
        detail=r.json()["detail"]
        self.assertEqual(detail["code"],"server_keyboard_observation_failed")
        self.assertTrue(detail["action_attempted"])
        self.assertTrue(detail["keyboard_preflight"]["key_attempted"])
        self.assertEqual(self.post("ascii_x11",tab_ticket=tab,request_id=request).json()["detail"]["code"],
                         "search_request_already_used")
        self.desktop.press.assert_called_once_with("a")

    def test_x11_ascii_paint_without_changed_list_cannot_be_visual_exact(self):
        # 목적/방법: 검색칸 픽셀만 달라지고 목록은 그대로일 때,
        # 값 미제공 상태에서 입력이 소비됐다고 오인하지 않는다.
        tab=self.begin(self.empty)
        after=frame(field=[*EDIT[:-1],48],caret=True,ink=True)
        self.snap.side_effect=[self.empty,self.empty,after,after]
        with (patch.object(checks.keyboard_focus,"native_sample",return_value=self.keyboard_sample()),
              patch.object(checks.keyboard_focus,"raw_x11_focus",return_value=SHELL.id),
              patch.object(checks,"_ocr") as ocr):
            r=self.post("ascii_x11",tab_ticket=tab,request_id=str(uuid4()))
        self.assertEqual(r.json()["state"],"keyboard_ascii_inconclusive")
        self.assertTrue(r.json()["edit_pixels_changed"])
        self.assertFalse(r.json()["result_view_changed"])
        ocr.assert_not_called()
        self.desktop.press.assert_called_once_with("a")

    def test_x11_ascii_uses_latest_result_baseline_when_preflight_list_refreshes(self):
        # 목적/방법: 입력칸·커서 소유권과 빈 값이 유지된 채 검색 목록만
        # 달라져도 키 한 번을 허용하고, 두 번째 목록을 새 결과 비교 기준으로 삼는다.
        tab=self.begin(self.empty)
        self.commands.reset_mock()
        latest=frame(field=EDIT,caret=True,results=[ROW])
        observed=frame(field=[*EDIT[:-1],48|1024|16384],caret=True,ink=True,results=[ROW])
        self.snap.side_effect=[self.empty,latest,observed,observed]
        with (patch.object(checks.keyboard_focus,"native_sample",return_value=self.keyboard_sample()),
              patch.object(checks.keyboard_focus,"raw_x11_focus",return_value=SHELL.id)):
            r=self.post("ascii_x11",tab_ticket=tab,request_id=str(uuid4()))
        out=r.json()
        self.assertEqual(r.status_code,200)
        self.assertTrue(out["keyboard_preflight"]["viewport_changed"])
        self.assertTrue(out["keyboard_preflight"]["key_attempted"])
        self.assertFalse(out["result_view_changed"])
        self.desktop.press.assert_called_once_with("a")
        self.commands.assert_not_called()

    def test_x11_ascii_edit_paint_and_caret_changes_do_not_replace_two_empty_proofs(self):
        # 목적/방법: 커서 이동과 동일 Edit의 포커스 색상 변화는 진단값이다.
        # 독립된 두 빈 값과 동일 Edit를 확인한 경우에만 a를 한 번 보낸다.
        tab=self.begin(self.empty)
        self.commands.reset_mock()
        latest=frame(field=EDIT,caret=True,ink=True)
        latest["_native_search_caret"]=[16,152,84,1,17]
        self.snap.side_effect=[self.empty,latest,latest,latest]
        with (patch.object(checks.keyboard_focus,"native_sample",return_value=self.keyboard_sample()),
              patch.object(checks.keyboard_focus,"raw_x11_focus",return_value=SHELL.id)):
            r=self.post("ascii_x11",tab_ticket=tab,request_id=str(uuid4()))
        out=r.json()
        self.assertEqual(r.status_code,200)
        self.assertTrue(out["keyboard_preflight"]["same_edit"])
        self.assertTrue(out["keyboard_preflight"]["prior_empty"])
        self.assertFalse(out["keyboard_preflight"]["caret_rect_stable"])
        self.assertFalse(out["keyboard_preflight"]["edit_pixels_stable"])
        self.assertEqual(out["state"],"keyboard_ascii_inconclusive")
        self.desktop.press.assert_called_once_with("a")

    def test_x11_ascii_changed_empty_evidence_blocks_dispatch_even_if_list_unchanged(self):
        # 목적/방법: 첫 관측이 비어 있었어도 다음 동일 Edit에서 실제 값이
        # 확인되면 목록·픽셀이 같더라도 절대로 키를 보내지 않는다.
        tab=self.begin(self.empty)
        self.commands.reset_mock()
        populated=frame(field=[*EDIT[:-1],48|1024],caret=True)
        self.snap.side_effect=[self.empty,populated]
        r=self.post("ascii_x11",tab_ticket=tab,request_id=str(uuid4()))
        detail=r.json()["detail"]
        self.assertEqual(detail["code"],"server_keyboard_empty_proof_changed")
        self.assertTrue(detail["keyboard_preflight"]["initial_empty"])
        self.assertFalse(detail["keyboard_preflight"]["prior_empty"])
        self.assertTrue(detail["keyboard_preflight"]["same_edit"])
        self.assertFalse(detail["keyboard_preflight"]["viewport_changed"])
        self.desktop.press.assert_not_called()
        self.commands.assert_not_called()

    def test_x11_ascii_ignores_only_owned_native_caret_pixels_in_placeholder_crop(self):
        # 목적/방법: 빈 안내 문구 OCR 입력에서 관측된 커서 한 줄만 제거하고
        # 그 바로 옆의 밝기/글자 픽셀은 건드리지 않는지 확인한다.
        colors=[(15,24,33),(80,90,100),(35,45,55)]
        pixels=Image.new("RGB",(5,3),"white")
        for x in range(1,4):
            pixels.putpixel((x,1),colors[x-1])
        cleaned=self.worker._without_caret(pixels,(2,0,2,2))
        self.assertEqual(cleaned.getpixel((2,1)),(255,255,255))
        self.assertEqual(pixels.getpixel((2,1)),colors[1])
        self.assertEqual(cleaned.getpixel((1,1)),colors[0])
        self.assertEqual(cleaned.getpixel((3,1)),colors[2])

    def test_x11_ascii_focus_explicit_click_then_fresh_owned_search_recheck_and_key(self):
        # 목적/방법: 별도 버튼에서만 실제 마우스 클릭을 먼저 한 뒤 같은
        # Win32 소유권·갱신된 caret·빈 상태를 재검증하고 a를 딱 한 번 보낸다.
        tab=self.begin(self.empty)
        self.commands.reset_mock()
        after=frame(field=[*EDIT[:-1],48|1024|16384],caret=True,ink=True,results=[ROW])
        self.snap.side_effect=[self.empty,self.empty,self.empty,after,after]
        self.desktop.screenshot_png.return_value=base64.b64decode(self.empty["png"])
        request=str(uuid4())
        events=[]
        def sample(_rect,*,expected_xid):
            self.assertEqual(expected_xid,SHELL.id)
            events.append("native")
            return self.keyboard_sample()
        self.commands.side_effect=lambda *_args,**_kwargs:events.append("click") or b""
        self.desktop.press.side_effect=lambda key:events.append(key)
        with (patch.object(checks.keyboard_focus,"native_sample",side_effect=sample),
              patch.object(checks.keyboard_focus,"raw_x11_focus",return_value=SHELL.id)):
            r=self.post("ascii_focus_x11",tab_ticket=tab,request_id=request)
        out=r.json()
        self.assertEqual(r.status_code,200)
        self.assertEqual(out["transport"],"x11_focus_click")
        self.assertTrue(out["keyboard_preflight"]["focus_click_attempted"])
        self.assertTrue(out["keyboard_preflight"]["post_click_empty"])
        self.assertTrue(out["keyboard_preflight"]["key_attempted"])
        self.assertNotIn("query_ticket",out)
        self.assertEqual(events,["native","click","native","a"])
        self.commands.assert_called_once_with("xdotool","click","1",timeout=2)
        self.desktop.press.assert_called_once_with("a")
        self.assertEqual(self.post("ascii_focus_x11",tab_ticket=tab,request_id=request).json()["detail"]["code"],
                         "search_request_already_used")

    def test_x11_ascii_focus_foreign_pointer_blocks_click_and_key(self):
        # 목적/방법: Win32 Edit·커서 상태는 맞지만 최종 X11 포인터가
        # 다른 창이면 실제 클릭도 a도 시도하지 않는다.
        tab=self.begin(self.empty)
        self.commands.reset_mock()
        self.snap.side_effect=[self.empty,self.empty]
        self.desktop.screenshot_png.return_value=base64.b64decode(self.empty["png"])
        self.confirm_pointer.return_value="owner"
        with (patch.object(checks.keyboard_focus,"native_sample",return_value=self.keyboard_sample()),
              patch.object(checks.keyboard_focus,"raw_x11_focus",return_value=SHELL.id)):
            r=self.post("ascii_focus_x11",tab_ticket=tab,request_id=str(uuid4()))
        detail=r.json()["detail"]
        self.assertEqual(detail["code"],"control_pointer_unverified")
        self.assertFalse(detail["action_attempted"])
        self.assertFalse(detail["keyboard_preflight"]["focus_click_attempted"])
        self.commands.assert_not_called()
        self.desktop.press.assert_not_called()

    def test_x11_ascii_focus_refocus_failure_does_not_type_or_retry(self):
        # 목적/방법: 실제 클릭 뒤 caret가 사라진 캡처를 공급하면
        # 클릭 여부를 보고하지만 키는 시도하거나 재클릭하지 않는다.
        tab=self.begin(self.empty)
        self.commands.reset_mock()
        self.snap.side_effect=[self.empty,self.empty,frame(field=EDIT,caret=False)]
        self.desktop.screenshot_png.return_value=base64.b64decode(self.empty["png"])
        with (patch.object(checks.keyboard_focus,"native_sample",return_value=self.keyboard_sample()),
              patch.object(checks.keyboard_focus,"raw_x11_focus",return_value=SHELL.id)):
            r=self.post("ascii_focus_x11",tab_ticket=tab,request_id=str(uuid4()))
        detail=r.json()["detail"]
        self.assertEqual(detail["code"],"search_focus_unverified")
        self.assertTrue(detail["action_attempted"])
        self.assertTrue(detail["keyboard_preflight"]["focus_click_attempted"])
        self.assertFalse(detail["keyboard_preflight"]["key_attempted"])
        self.commands.assert_called_once_with("xdotool","click","1",timeout=2)
        self.desktop.press.assert_not_called()

    def test_x11_ascii_focus_same_x11_but_different_native_root_rejects_key(self):
        # 목적/방법: 클릭 직후 X11이 같아 보여도 독립 Win32 root/PID
        # 변경을 주입하여 한 번 클릭 후 a 전송 없이 멈추는지 확인한다.
        tab=self.begin(self.empty)
        self.commands.reset_mock()
        self.snap.side_effect=[self.empty,self.empty,self.empty]
        self.desktop.screenshot_png.return_value=base64.b64decode(self.empty["png"])
        with (patch.object(checks.keyboard_focus,"native_sample",
                           side_effect=[self.keyboard_sample(),self.keyboard_sample(root=590)]),
              patch.object(checks.keyboard_focus,"raw_x11_focus",return_value=SHELL.id)):
            r=self.post("ascii_focus_x11",tab_ticket=tab,request_id=str(uuid4()))
        detail=r.json()["detail"]
        self.assertEqual(detail["code"],"server_keyboard_window_changed")
        self.assertTrue(detail["action_attempted"])
        self.assertTrue(detail["keyboard_preflight"]["post_click_empty"])
        self.assertFalse(detail["keyboard_preflight"]["key_attempted"])
        self.commands.assert_called_once_with("xdotool","click","1",timeout=2)
        self.desktop.press.assert_not_called()

    def test_x11_ascii_focus_ambiguous_click_is_terminal_even_with_valid_search(self):
        # 목적/방법: 클릭 호출 이후 오류가 나면 실행 여부가 모호하므로
        # 키·네이티브 대체·추가 클릭 없이 그 요청을 한 번만 종료한다.
        tab=self.begin(self.empty)
        self.commands.reset_mock()
        self.snap.side_effect=[self.empty,self.empty]
        self.desktop.screenshot_png.return_value=base64.b64decode(self.empty["png"])
        self.commands.side_effect=DesktopError("ambiguous click")
        with (patch.object(checks.keyboard_focus,"native_sample",return_value=self.keyboard_sample()),
              patch.object(checks.keyboard_focus,"raw_x11_focus",return_value=SHELL.id)):
            r=self.post("ascii_focus_x11",tab_ticket=tab,request_id=str(uuid4()))
        detail=r.json()["detail"]
        self.assertEqual(detail["code"],"control_click_unconfirmed")
        self.assertTrue(detail["action_attempted"])
        self.assertTrue(detail["keyboard_preflight"]["focus_click_attempted"])
        self.assertFalse(detail["keyboard_preflight"]["key_attempted"])
        self.commands.assert_called_once_with("xdotool","click","1",timeout=2)
        self.desktop.press.assert_not_called()

    def test_append_ascii_without_empty_provider_or_ocr_dispatches_once(self):
        # 목적/방법: 빈 안내 문구를 OCR로 판독할 수 없는 검색칸에서,
        # 별도 동작의 강화된 네이티브 증명이 있을 때만 a를 한 번 보낸다.
        tab=self.begin(self.empty)
        unavailable=frame(field=[*EDIT[:-1],48],caret=True)
        after=frame(field=[*EDIT[:-1],48|1024|16384],caret=True,ink=True,results=[ROW])
        self.snap.side_effect=[unavailable,unavailable,after,after]
        with (patch.object(checks.keyboard_focus,"native_sample",return_value=self.keyboard_sample()) as sample,
              patch.object(checks.keyboard_focus,"raw_x11_focus",return_value=SHELL.id),
              patch.object(self.worker,"_empty_key_field",side_effect=AssertionError("empty OCR"))):
            r=self.post("ascii_append_x11",tab_ticket=tab,request_id=str(uuid4()))
        out=r.json()
        self.assertEqual(r.status_code,200)
        self.assertEqual(out["state"],"keyboard_ascii_verified")
        self.assertEqual(out["evidence"],"uia_value")
        self.assertTrue(out["keyboard_preflight"]["key_attempted"])
        self.assertIsNone(out["keyboard_preflight"]["prior_empty"])
        self.assertNotIn("query_ticket",out)
        sample.assert_called_once_with("122,83,286,102",require_verified_edit=True,expected_xid=SHELL.id)
        self.desktop.press.assert_called_once_with("a")
        self.native_write.assert_not_called()

    def test_append_ascii_changed_edit_and_results_without_exact_a_is_partial(self):
        # 목적/방법: 기존 검색어와 a가 섞일 수 있는 상태에서 입력칸과
        # 목록 모두 변해도 실제 a를 증명하지 못하면 부분 확인으로만 보고한다.
        tab=self.begin(self.empty)
        prior=frame(field=[*EDIT[:-1],48|1024],caret=True)
        after=frame(field=[*EDIT[:-1],48|1024],caret=True,ink=True,results=[ROW])
        self.snap.side_effect=[prior,prior,after,after]
        with (patch.object(checks.keyboard_focus,"native_sample",return_value=self.keyboard_sample()),
              patch.object(checks.keyboard_focus,"raw_x11_focus",return_value=SHELL.id)):
            r=self.post("ascii_append_x11",tab_ticket=tab,request_id=str(uuid4()))
        out=r.json()
        self.assertEqual(out["state"],"keyboard_ascii_partial")
        self.assertEqual(out["evidence"],"edit_and_results_changed_without_new_exact_value")
        self.assertFalse(out["keyboard_preflight"]["prior_empty"])
        self.assertFalse(out["keyboard_preflight"]["exact_a_before_key"])
        self.assertTrue(out["result_view_changed"])
        self.assertNotIn("query_ticket",out)
        self.desktop.press.assert_called_once_with("a")

    def test_append_ascii_already_exact_a_is_not_a_new_accepted_key(self):
        # 목적/방법: 초기 검색어가 정확히 a인 상태를 재현한다.
        # 이후 같은 값이 남아 있으면 키 전달 성공으로 꾸미지 않는다.
        tab=self.begin(self.exact)
        self.snap.side_effect=[self.exact,self.exact,self.exact,self.exact]
        with (patch.object(checks.keyboard_focus,"native_sample",return_value=self.keyboard_sample()),
              patch.object(checks.keyboard_focus,"raw_x11_focus",return_value=SHELL.id)):
            r=self.post("ascii_append_x11",tab_ticket=tab,request_id=str(uuid4()))
        out=r.json()
        self.assertEqual(out["state"],"keyboard_ascii_inconclusive")
        self.assertTrue(out["keyboard_preflight"]["exact_a_before_key"])
        self.assertEqual(out["evidence"],"existing_a_not_newly_verified")
        self.desktop.press.assert_called_once_with("a")

    def test_append_ascii_fails_closed_without_positive_public_edit_safety(self):
        # 목적/방법: 일반 창·커서 형태는 맞지만 비밀번호가 아닌 검색 Edit
        # 를 네이티브가 증명하지 못하면 키나 대체 경로가 실행되지 않아야 한다.
        tab=self.begin(self.empty)
        payload={"tab_ticket":tab,"request_id":str(uuid4())}
        self.assertEqual(self.post("ascii_append_x11",query="대체 글자",**payload).status_code,422)
        self.assertEqual(self.post("ascii_append_x11",auth="Bearer second",**payload).status_code,409)
        with (patch.object(checks.keyboard_focus,"native_sample",
                           side_effect=DesktopError("unverified specific Edit")) as sample,
              patch.object(checks.keyboard_focus,"raw_x11_focus") as raw):
            r=self.post("ascii_append_x11",**payload)
        detail=r.json()["detail"]
        self.assertEqual(detail["code"],"server_public_search_edit_unverified")
        self.assertFalse(detail["action_attempted"])
        self.assertFalse(detail["keyboard_preflight"]["key_attempted"])
        sample.assert_called_once_with("122,83,286,102",require_verified_edit=True,expected_xid=SHELL.id)
        raw.assert_not_called()
        self.desktop.press.assert_not_called()
        self.native_write.assert_not_called()

    def test_append_focus_reconfirms_public_edit_at_click_and_key(self):
        # 목적/방법: 진단용 클릭 전·후에 강화된 Edit 검사가 각각 호출되고,
        # 클릭 후 네이티브 확인이 사라지면 a가 전송되지 않음을 검증한다.
        tab=self.begin(self.empty)
        self.commands.reset_mock()
        prior=frame(field=[*EDIT[:-1],48|1024],caret=True)
        self.snap.side_effect=[prior,prior,prior]
        self.desktop.screenshot_png.return_value=base64.b64decode(prior["png"])
        with (patch.object(checks.keyboard_focus,"native_sample",side_effect=[
                    self.keyboard_sample(),DesktopError("unverified specific Edit")]) as sample,
              patch.object(checks.keyboard_focus,"raw_x11_focus",return_value=SHELL.id)):
            r=self.post("ascii_focus_append_x11",tab_ticket=tab,request_id=str(uuid4()))
        detail=r.json()["detail"]
        self.assertEqual(detail["code"],"server_public_search_edit_unverified")
        self.assertTrue(detail["action_attempted"])
        self.assertTrue(detail["keyboard_preflight"]["focus_click_attempted"])
        self.assertFalse(detail["keyboard_preflight"]["key_attempted"])
        self.assertEqual(sample.call_args_list,[call("122,83,286,102",require_verified_edit=True,expected_xid=SHELL.id)]*2)
        self.commands.assert_called_once_with("xdotool","click","1",timeout=2)
        self.desktop.press.assert_not_called()

    def test_exact_search_native_sample_only_accepts_readonly_selected_mode(self):
        # 목적/방법: 강화 진단이 이름·텍스트를 받지 않고 지정된 조회
        # 명령과 정확한 입력칸 경계만 네이티브 헬퍼에 전달하는지 확인한다.
        import json
        rect="122,83,286,102"
        with patch.object(checks.keyboard_focus,"_run",
                          return_value=json.dumps(self.keyboard_sample()).encode()) as run:
            receipt=checks.keyboard_focus.native_sample(rect,require_verified_edit=True)
        self.assertEqual(receipt,self.keyboard_sample())
        run.assert_called_once_with("wine","/opt/kakao/kakao-accessibility.exe",
                                    "staged_public_search_edit_probe","가",rect,timeout=5)

    def test_ascii_append_verified_filtered_rows_without_input_repaint_are_not_literal_a(self):
        # 목적/방법: 검색칸 픽셀과 UIA 값은 그대로인 상태에서,
        # 두 번 안정적으로 보인 소유 결과의 진부분집합만 독립 증거로 받는다.
        prior=result_panel([(2,48|8192),(8,48|8192)])
        after=result_panel([(8,48|8192)])
        tab=self.begin(prior)
        self.snap.side_effect=[prior,prior,after,after]
        with (patch.object(checks.keyboard_focus,"native_sample",return_value=self.keyboard_sample()),
              patch.object(checks.keyboard_focus,"raw_x11_focus",return_value=SHELL.id)):
            r=self.post("ascii_append_x11",tab_ticket=tab,request_id=str(uuid4()))
        out=r.json()
        self.assertEqual(r.status_code,200)
        self.assertEqual(out["state"],"keyboard_search_results_changed")
        self.assertEqual(out["evidence"],"owned_results_filtered_subset")
        self.assertFalse(out["edit_pixels_changed"])
        self.assertEqual(out["search_results_probe"]["native_input_value"],"unavailable")
        self.assertEqual(out["search_results_probe"]["before_key"]["owned"],2)
        self.assertEqual(out["search_results_probe"]["after"]["owned"],1)
        self.assertNotIn("query_ticket",out)
        self.assertNotIn("stamp",r.text)
        self.desktop.press.assert_called_once_with("a")
        self.native_write.assert_not_called()

    def test_ascii_append_whole_viewport_px_change_alone_is_still_inconclusive(self):
        # 목적/방법: 접근성 결과 행이 없는 상태에서 목록 영역 한 조각만
        # 바꿔 이전 전체 해시는 달라도 결과 변화로 통과하지 않도록 한다.
        prior,after=result_panel(),result_panel(noise=True)
        tab=self.begin(prior)
        self.snap.side_effect=[prior,prior,after,after]
        with (patch.object(checks.keyboard_focus,"native_sample",return_value=self.keyboard_sample()),
              patch.object(checks.keyboard_focus,"raw_x11_focus",return_value=SHELL.id),
              patch.object(checks,"_has_empty_label") as empty):
            r=self.post("ascii_append_x11",tab_ticket=tab,request_id=str(uuid4()))
        out=r.json()
        self.assertEqual(out["state"],"keyboard_ascii_inconclusive")
        self.assertTrue(out["result_view_changed"])
        self.assertEqual(out["search_results_probe"]["basis"],"baseline_rows_unverified")
        empty.assert_not_called()
        self.desktop.press.assert_called_once_with("a")

    def test_ascii_append_natively_owned_new_exact_result_is_independent_evidence(self):
        # 목적/방법: 새 행 전체 이름에 대한 네이티브 일치 플래그와
        # 구분되는 제목 글자 영역이 선후 두 번 확인된 경우만 별도 표시한다.
        old=result_panel([(2,48|8192)])
        after=result_panel([(8,48|2048|65536)])
        tab=self.begin(old)
        self.snap.side_effect=[old,old,after,after]
        with (patch.object(checks.keyboard_focus,"native_sample",return_value=self.keyboard_sample()),
              patch.object(checks.keyboard_focus,"raw_x11_focus",return_value=SHELL.id)):
            r=self.post("ascii_append_x11",tab_ticket=tab,request_id=str(uuid4()))
        self.assertEqual(r.json()["evidence"],"new_exact_owned_result")
        self.assertEqual(r.json()["state"],"keyboard_search_results_changed")
        self.assertNotIn("query_ticket",r.json())
        self.desktop.press.assert_called_once_with("a")

    def test_result_comparison_rejects_unstable_reorder_badges_and_unknown_replacements(self):
        # 목적/방법: 순서, 미리보기/시간, 관측 중 변한 구성, 전혀
        # 다른 행 교체는 실제 검색 필터 적용의 증거가 아니다.
        compare=checks.search_result_evidence.compare
        fallback=Mock(return_value=True)
        base=result_panel([(2,48|8192),(8,48|8192)])
        reordered=result_panel([(8,48|8192),(2,48|8192)],noise=True)
        unstable=result_panel([(2,48|8192)])
        unrelated=result_panel([(5,48|8192)])
        flags_only=result_panel([(2,48|2048|65536)])
        self.assertEqual(compare((base,base),(reordered,reordered),explicit_empty=fallback)["basis"],
                         "no_verified_filter_change")
        self.assertEqual(compare((base,base),(base,unstable),explicit_empty=fallback)["basis"],
                         "observations_unstable")
        self.assertEqual(compare((unstable,base),(unstable,unstable),explicit_empty=fallback)["basis"],
                         "observations_unstable")
        self.assertEqual(compare((base,base),(unrelated,unrelated),explicit_empty=fallback)["basis"],
                         "no_verified_filter_change")
        self.assertEqual(compare((unstable,unstable),(flags_only,flags_only),explicit_empty=fallback)["basis"],
                         "no_verified_filter_change")
        fallback.assert_not_called()

    def test_result_comparison_needs_owned_unambiguous_rows_and_explicit_empty_twice(self):
        # 목적/방법: 기존 소유 행이 있어도 새 화면에서 행을 못 찾는 것만
        # 으로 빈 결과를 단정하지 않고, 공개 안내 문구를 두 번 검증할 때만 인정한다.
        compare=checks.search_result_evidence.compare
        old=result_panel([(2,48|8192),(8,48|8192)])
        no_rows=result_panel()
        foreign=result_panel([(2,8192)])
        duplicate=result_panel([(2,48|8192),(2,48|8192)])
        changing_label=Mock(side_effect=[True,False])
        stable_label=Mock(return_value=True)
        self.assertEqual(compare((old,old),(foreign,foreign),explicit_empty=stable_label)["basis"],
                         "new_rows_unverified")
        self.assertEqual(compare((duplicate,duplicate),(old,old),explicit_empty=stable_label)["basis"],
                         "baseline_rows_unverified")
        stable_label.assert_not_called()
        self.assertEqual(compare((old,old),(no_rows,no_rows),explicit_empty=changing_label)["basis"],
                         "empty_label_unverified")
        self.assertEqual(changing_label.call_count,2)
        self.assertEqual(compare((old,old),(no_rows,no_rows),explicit_empty=stable_label)["basis"],
                         "owned_rows_to_explicit_empty")
        self.assertEqual(stable_label.call_count,2)

    @staticmethod
    def title_witness(data,*receipts):
        data["_result_title_evidence"]=[
            [25+i,*channels,source,exact,[154,126+70*i,25,13] if source>0 else [0]*4,digest]
            for i,(channels,source,exact,digest) in enumerate(receipts)]
        return data

    def test_visible_title_scan_returns_only_stable_verdicts_and_never_types(self):
        # 목적/방법: 네이티브 제목이 두 관측에서 전체 일치한 경우만
        # 번호·제공자 판정만 넘기고 원문·해시·키·클릭·티켓은 만들지 않는다.
        pre=self.title_witness(result_panel([(2,48|8192)]),((4,4,1,1),1,1,"a"*64))
        tab=self.begin(pre)
        self.commands.reset_mock()
        self.snap.side_effect=[pre,pre]
        with (patch.object(checks.secrets,"token_hex",return_value="b"*32),
              patch.object(checks.search_result_evidence,"_ocr") as ocr):
            r=self.post("title_scan",tab_ticket=tab,query="합성 참조")
        self.assertEqual(r.status_code,200)
        result=r.json()
        self.assertEqual(result["state"],"visible_result_title_scan")
        self.assertFalse(result["action_attempted"])
        self.assertEqual(result["title_match"],"one_exact")
        self.assertEqual(result["rows"],[{"row":1,"sources":{
            "raw_uia":"title_present","control_view":"title_present","msaa":"no_title_node","win32":"no_title_node"},
            "state":"native_title","visual":"not_used","verified":True,"exact":True}])
        self.assertNotIn("합성 참조",r.text)
        self.assertNotIn("a"*64,r.text)
        self.assertNotIn("query_ticket",result)
        supplied=[call.kwargs["result_title_key"] for call in self.snap.call_args_list[-2:]]
        self.assertEqual(supplied,["b"*32]*2)
        ocr.assert_not_called()
        self.desktop.press.assert_not_called()
        self.commands.assert_not_called()
        self.native_write.assert_not_called()
        self.assertEqual(self.post("title_scan",tab_ticket=tab,query="합성",request_id=str(uuid4())).status_code,422)

    def test_native_title_cli_receives_validated_extra_argument_and_returns_required_schema(self):
        # 목적/방법: 운영에서 검증한 CLI 4번째 인자가 호출부에서 누락된
        # 회귀가 반복되지 않도록 arity와 dispatch가 같은 조건을 쓰는지 확인한다.
        import json
        from pathlib import Path
        from app.uia import accessibility_overlay as overlay
        cpp=(Path(__file__).resolve().parents[2]/"docker"/"kakao-accessibility.cpp").read_text()
        self.assertIn("result_title_mode||main_search_focus||direct_open_mode||clip_mode;",cpp)
        self.assertIn("if(accepts_extra!=(argc==4)) return 30;",cpp)
        self.assertIn("act(c,mode,argv[2],accepts_extra?argv[3]:nullptr)",cpp)
        def native(*argv,**_):
            if argv[:2]==("xdotool","getactivewindow"):
                return b"8"
            self.assertEqual(argv[2:],("inspect_result_titles","a","3"*32))
            data={k:self.empty[k] for k in ("bounds","total","rows")}
            return json.dumps({**data,"result_title_scope":False,"result_title_evidence":[]}).encode()
        self.desktop.screenshot_png.return_value=base64.b64decode(self.empty["png"])
        with (patch.object(overlay,"shell_identity",return_value=SHELL),
              patch.object(overlay,"_geometry",return_value=GEO),
              patch.object(overlay,"_run",side_effect=native)):
            data=overlay.inspect(lambda:None,self.desktop,target_name="a",native_context=True,result_title_key="3"*32)
        self.assertEqual(data["_result_title_evidence"],[])
        self.assertFalse(data["_result_title_scope"])
        self.assertNotIn("result_title_evidence",data)

    def test_title_scope_diagnostic_only_reports_fixed_proof_stops(self):
        # 목적/방법: 실제 차단 단계와 미탐침을 구분하는 메타데이터만
        # 통과시키고, 상태와 모순되거나 임의 문자열인 값은 거절한다.
        import json
        from app.uia import accessibility_overlay as overlay
        base={k:self.empty[k] for k in ("bounds","total","rows")}
        base["result_title_evidence"]=[]
        for scope,reason,view in (
                (False,"native_chat_view_unverified","msaa_unavailable"),
                (False,"native_chat_view_unverified","msaa_tab_not_selected"),
                (False,"native_chat_view_unverified","uia_visibility_unavailable"),
                (False,"native_chat_view_unverified","uia_visibility_and_msaa_unavailable"),
                (False,"focus_unverified","not_sampled"),
                (False,"search_edit_ambiguous","msaa_header"),
                (True,"verified","uia_header")):
            with self.subTest(reason=reason,view=view):
                payload={**base,"result_title_scope":scope,"result_title_scope_reason":reason,
                         "result_title_chat_view_proof":view}
                raw=json.dumps(payload).encode()
                self.assertEqual(overlay.parse(raw,result_titles=True),payload)
                with self.assertRaises(ValueError):
                    overlay.parse(raw)
        for scope,reason,view in (
                (True,"native_chat_view_unverified","msaa_unavailable"),
                (False,"native_chat_view_unverified","uia_header"),
                (False,"focus_unverified","msaa_selected_tab"),
                (False,"synthetic-private-label","not_sampled"),
                (False,"focus_unverified",[]),
                (True,"verified","not_sampled")):
            with self.subTest(reason=reason,view=view):
                payload={**base,"result_title_scope":scope,"result_title_scope_reason":reason,
                         "result_title_chat_view_proof":view}
                with self.assertRaises(ValueError):
                    overlay.parse(json.dumps(payload).encode(),result_titles=True)

    def test_title_native_wine_paths_use_supported_provider_calls(self):
        # 목적/방법: Wine에서 미구현된 두 API가 제목 진단 경로에
        # 되돌아오지 않도록, native 실행 모드가 사용하는 API와 경계 검사를 확인한다.
        from pathlib import Path
        cpp=(Path(__file__).resolve().parents[2]/"docker"/"kakao-accessibility.cpp").read_text()
        visibility=cpp.split("static bool owned_public_header_visible",1)[1].split("static Ptr<",1)[0]
        self.assertIn("explicit_bool(e,UIA_IsOffscreenPropertyId)",visibility)
        self.assertIn("if(off<0) visibility_unknown=true",visibility)
        self.assertIn("return off==0",visibility)
        self.assertIn("room_owns_hwnd(c,WindowFromPoint(center))",visibility)
        probe=cpp.split("class SearchTitleProbe",1)[1].split("// Diagnostic-only:",1)[0]
        self.assertIn("get_ControlViewCondition(&ptr)",probe)
        self.assertIn("CreateTreeWalker(view.get(),&walker)",probe)
        self.assertNotIn("CreateAndCondition(",probe)
        self.assertIn("search_title_control_view(client,element,r,control.get()",probe)
        walk=cpp.split("static int collect_control_title",1)[1].split("static TitleRead search_title_msaa",1)[0]
        self.assertIn("GetFirstChildElement(parent,&raw)",walk)
        self.assertIn("GetNextSiblingElement(child.get(),&raw)",walk)
        self.assertIn("depth>6 || scan.remaining--<=0",walk)
        self.assertIn("search_title_bounds(c,row,rect)",walk)
        self.assertIn("if(scan.node) return title_ambiguous",walk)
        self.assertIn("if(state!=title_absent || !scan.node) return {state",walk)

    def test_title_scan_reports_control_view_unavailability_without_fabricating_absence(self):
        # 목적/방법: 읽기 전용 API에서 미지원, 노드 없음, 빈 값,
        # 읽기 오류가 각각 다른 판정이고 어느 것도 정확 제목이 되지 않는지 확인한다.
        frame=self.title_witness(result_panel([(2,48|8192)]),((0,5,1,2),0,0,""))
        tab=self.begin(frame)
        self.commands.reset_mock()
        frame.update(_result_title_scope=True,_result_title_scope_reason="verified",
                     _result_title_chat_view_proof="uia_header")
        self.snap.side_effect=[frame,frame]
        with patch.object(checks.search_result_evidence,"_ocr",return_value=[]):
            r=self.post("title_scan",tab_ticket=tab,query="합성 참조")
        self.assertEqual(r.status_code,200)
        result=r.json()
        self.assertEqual(result["native_search_chat_proof"],["uia_header","uia_header"])
        self.assertEqual(result["rows"][0]["sources"],{"raw_uia":"unsupported",
                         "control_view":"unreadable","msaa":"no_title_node","win32":"empty"})
        self.assertEqual(result["verified_titles"],0)
        self.assertEqual(result["exact_rows"],[])
        self.assertFalse(result["action_attempted"])
        self.desktop.press.assert_not_called()
        self.commands.assert_not_called()
        self.native_write.assert_not_called()

    def test_title_scope_report_is_read_only_and_tracks_each_snapshot(self):
        # 목적/방법: 운영과 같은 title_scan API에서 두 번의 차단 경로를
        # 익명 코드로 분리하고, 키/네이티브 쓰기/결과 티켓이 없는지 확인한다.
        tab=self.begin(self.empty)
        self.commands.reset_mock()
        first={**self.empty,"_result_title_scope":False,
               "_result_title_scope_reason":"native_chat_view_unverified",
               "_result_title_chat_view_proof":"msaa_unavailable"}
        second={**first,"_result_title_scope_reason":"search_edit_win32_hit_unverified",
                "_result_title_chat_view_proof":"msaa_header"}
        self.snap.side_effect=[first,second]
        r=self.post("title_scan",tab_ticket=tab,query="합성 참조")
        self.assertEqual(r.status_code,200)
        result=r.json()
        self.assertEqual(result["native_search_scope"],[False,False])
        self.assertEqual(result["native_search_scope_reasons"],
                         ["native_chat_view_unverified","search_edit_win32_hit_unverified"])
        self.assertEqual(result["native_search_chat_proof"],["msaa_unavailable","msaa_header"])
        self.assertFalse(result["action_attempted"])
        self.assertNotIn("합성 참조",r.text)
        self.assertNotIn("query_ticket",result)
        self.desktop.press.assert_not_called()
        self.commands.assert_not_called()
        self.native_write.assert_not_called()

    def test_visible_title_invalid_receipt_does_not_hide_the_probe_failure_or_type(self):
        # 목적/방법: 잘못된 네이티브 제목 메타데이터를 받은 경우 안전하게
        # 종료하고 일반 포커스 오류 대신 원인 분류를 익명으로 제공한다.
        tab=self.begin(self.empty)
        self.snap.side_effect=ValueError("malformed receipt")
        r=self.post("title_scan",tab_ticket=tab,query="a")
        self.assertEqual(r.json()["detail"],{"code":"search_title_receipt_invalid","action_attempted":False})
        self.desktop.press.assert_not_called()
        self.native_write.assert_not_called()

    def test_visible_title_scan_two_scoped_ocr_reads_cannot_promote_prefix_or_leak(self):
        # 목적/방법: 제목 영역에 국한된 서로 다른 두 OCR이 일치하더라도
        # 전체 문자열만 비교하고, 접두어·이름 원문은 API 결과에 포함하지 않는다.
        from types import SimpleNamespace
        row=self.title_witness(result_panel([(4,48|8192)]),((1,0,2,1),0,0,""))
        tab=self.begin(row)
        self.snap.side_effect=[row,row]
        token=SimpleNamespace(text="합성제목",x=16,y=11,height=10,confidence=93)
        with patch.object(checks.search_result_evidence,"_ocr",return_value=[[token]]) as ocr:
            r=self.post("title_scan",tab_ticket=tab,query="합성")
        out=r.json()
        self.assertEqual(out["visible_rows"],1)
        self.assertEqual(out["verified_titles"],1)
        self.assertEqual(out["title_match"],"no_exact")
        self.assertFalse(out["rows"][0]["exact"])
        self.assertEqual(out["rows"][0]["state"],"localized_title_ocr")
        self.assertEqual(out["rows"][0]["sources"],{
            "raw_uia":"no_title_node","control_view":"unsupported","msaa":"empty","win32":"no_title_node"})
        self.assertNotIn("합성제목",r.text)
        self.assertEqual([c.kwargs["psm"] for c in ocr.call_args_list],[6,11,6,11])
        for c in ocr.call_args_list:
            image,rect=c.args
            self.assertLess(image.width,100)
            self.assertEqual(image.height,48)
            self.assertEqual(rect,(0,0,image.width,image.height))
        self.desktop.press.assert_not_called()

    def test_visible_title_scan_never_uses_ocr_to_override_native_conflict_or_unstable_title(self):
        # 목적/방법: 두 제공자의 제목 충돌과 시점에 따라 다른 값은
        # 화면에 행이 보이더라도 확인 또는 정확히 일치했다고 표시하지 않는다.
        e=checks.search_result_evidence
        first=self.title_witness(result_panel([(2,48|8192)]),((4,4,1,1),1,1,"a"*64))
        different=self.title_witness(result_panel([(2,48|8192)]),((4,4,1,1),1,1,"c"*64))
        conflict=self.title_witness(result_panel([(2,48|8192)]),((4,4,1,1),-1,0,""))
        with patch.object(e,"_ocr",side_effect=AssertionError("private OCR")):
            unstable=e.scan_titles(first,different,"합성",b"x"*16,deadline=checks.time.monotonic()+5)
            conflicted=e.scan_titles(conflict,conflict,"합성",b"x"*16,deadline=checks.time.monotonic()+5)
        self.assertEqual(unstable["verified_titles"],0)
        self.assertEqual(unstable["title_match"],"unverified")
        self.assertEqual(conflicted["rows"][0]["state"],"native_title_conflict")
        self.assertEqual(conflicted["exact_rows"],[])

    def test_visible_title_parser_rejects_public_native_receipts_and_unowned_geometry(self):
        # 목적/방법: 내부 전용 제목 증거를 기본 스키마나 미소유 행,
        # 잘못된 제목 사각형에 끼워 넣을 수 없는지 확인한다.
        import json
        from app.uia import accessibility_overlay as ui
        draft=self.title_witness(result_panel([(2,48|8192|524288)]),((4,1,0,0),1,1,"7"*64))
        payload={k:draft[k] for k in ("bounds","total","rows")}
        payload["result_title_evidence"]=draft["_result_title_evidence"]
        payload["result_title_scope"]=True
        raw=lambda:json.dumps(payload).encode()
        with self.assertRaises(ValueError):
            ui.parse(raw())
        self.assertEqual(ui.parse(raw(),result_titles=True)["result_title_evidence"][0][8],"7"*64)
        payload["result_title_scope"]=False
        with self.assertRaises(ValueError):
            ui.parse(raw(),result_titles=True)
        payload["result_title_scope"]=True
        payload["result_title_evidence"][0][7]=[20,20,22,13]
        with self.assertRaises(ValueError):
            ui.parse(raw(),result_titles=True)
        payload["result_title_evidence"][0][7]=[154,126,25,13]
        payload["rows"][-1][10]&=~524288
        with self.assertRaises(ValueError):
            ui.parse(raw(),result_titles=True)

    def test_title_crop_keeps_verified_avatar_gap_and_excludes_timestamp(self):
        # 목적/방법: 와인형 긴 채팅행에 왼쪽 아바타, 실제 제목 선, 오른쪽
        # 시각 및 아래 미리보기를 그린다. 읽기 범위가 제목만 남기는지 확인한다.
        e=checks.search_result_evidence
        im=Image.new("RGB",(1280,800),"white")
        draw=ImageDraw.Draw(im)
        draw.ellipse((79,123,124,168),fill=(68,96,148))
        draw.rectangle((145,126,198,140),fill="black")
        draw.rectangle((155,130,173,134),fill="white")
        draw.rectangle((1170,128,1212,142),fill="black")
        draw.rectangle((145,151,226,165),fill="gray")
        row=[1,68,114,1200,68,50007,1,1,5,0,8240]
        crop,reason=e._tight_title(im,row)
        self.assertIsNone(reason)
        self.assertEqual(crop.size,(58,17))
        self.assertEqual(crop.getpixel((0,0)),255)
        self.assertGreater(sum(crop.histogram()[:10]),20)

    def test_verified_provider_titles_can_prove_row_subset_without_reading_rendered_value(self):
        # 목적/방법: 같은 요청 안의 안전한 제목 증거로 빠진 행을
        # 구분하지만 결과 수나 전체 화면 해시만으로 비교하지 않는다.
        e=checks.search_result_evidence
        old=self.title_witness(result_panel([(2,48|8192),(8,48|8192)]),
            ((4,1,1,1),1,0,"a"*64),((1,1,4,1),3,0,"b"*64))
        new=self.title_witness(result_panel([(8,48|8192)]),((1,1,4,1),3,0,"b"*64))
        with patch.object(e,"_tight_title",side_effect=AssertionError("rendered proof must not be required")):
            proof=e.compare((old,old),(new,new),explicit_empty=lambda _:False)
        self.assertEqual(proof["basis"],"owned_results_filtered_subset")

    def test_stage1_checks_legacy_transition_before_and_after_without_guessing(self):
        # 목적/방법: 전환 요청이 기존 안전한 채팅 탭을 눌렀더라도 시작 화면이 친구로 검증되지 않으면 보고용 티켓이 없다.
        before,after=frame(kind="unknown"),frame()
        self.desktop.screenshot_png.return_value=base64.b64decode(before["png"])
        self.snap.side_effect=[before,after]
        r=self.post("tab")
        self.assertEqual(r.json()["detail"]["code"],"friends_view_not_observed_before_tab")
        self.assertTrue(r.json()["detail"]["action_attempted"])
        self.assertNotIn("tab_ticket",r.json())
        self.desktop.click_positioned.assert_called_once_with(guard=ANY)
        self.desktop.press.assert_not_called()

    def test_stage1_resize_between_native_before_and_after_cannot_claim_same_view(self):
        # 목적/방법: 기존 클릭이 성공을 반환해도 중간에 창 크기가 바뀌면 전환 검수 토큰을 발급하지 않는다.
        before,after=frame(kind="friends"),frame()
        bigger=Shell(8,15,"fixture-process","카카오톡",400,660)
        geo=(0,0,400,660)
        def transport(action,authorize,desktop,*,blank_setup,observe_frame,dispatch_started,existing_search,diagnose_tab):
            observe_frame("initial",SHELL,GEO,before,None)
            observe_frame("before_click",SHELL,GEO,before,TAB)
            dispatch_started()
            self.current[:]=[bigger,geo]
            observe_frame("after_click",bigger,geo,after,None)
            return {"state":"navigation_verified"}
        with patch.object(checks.nav,"navigate",side_effect=transport) as shared:
            r=self.post("tab")
        self.assertEqual(r.json()["detail"]["code"],"tab_geometry_changed_during_action")
        self.assertNotIn("tab_ticket",r.json())
        shared.assert_called_once()

    def test_stage1_stale_view_never_reclicks(self):
        # 목적/방법: 친구 화면이 클릭 후에도 남아도 전환 성공으로 오인하거나 재클릭하지 않는다.
        before=frame(kind="friends")
        self.desktop.screenshot_png.return_value=base64.b64decode(before["png"])
        self.snap.return_value=before
        r=self.post("tab")
        detail=r.json()["detail"]
        self.assertEqual(detail["code"],"chat_view_unconfirmed_after_click")
        self.assertTrue(detail["action_attempted"])
        self.assertEqual(detail["tab_trace"]["transport"],"shared_tab_navigation")
        self.assertEqual(detail["tab_trace"]["readbacks"],["friends"])
        self.desktop.click_positioned.assert_called_once_with(guard=ANY)
        self.assertFalse(any(i.args[:2]==("xdotool","click") for i in self.commands.call_args_list))
        self.desktop.press.assert_not_called()

    def test_blank_main_real_resize_is_setup_only_until_new_explicit_tab_action(self):
        # 목적/방법: 첫 요청은 같은 창을 최대화하고 그리기만 확인한다. 새 요청만 실제 탭 클릭을 수행한다.
        blank,before,after=frame(kind="blank"),frame(kind="friends"),frame()
        bigger=Shell(8,15,"fixture-process","카카오톡",400,660)
        geo=(0,0,400,660)
        for data in (before,after):
            data["_native_shell"],data["_native_geometry"]=bigger,geo
        self.snap.side_effect=[blank,before,before,after]
        self.desktop.screenshot_png.return_value=base64.b64decode(before["png"])
        events=[]
        def resize(_,action,*,expected):
            self.assertEqual(action,"maximize")
            self.assertEqual(expected,checks.window_maximize.Window(8,15,"fixture-process","카카오톡"))
            events.append("resize")
            self.current[:]=[bigger,geo]
            return {"state":"changed","mode":"maximized","geometry":{"before":[400,640],"after":[400,660]}}
        self.desktop.click_positioned.side_effect=lambda *,guard:(guard(),events.append("click"))
        with patch.object(checks.window_maximize,"display_mode",side_effect=resize) as recovery:
            prepared=self.post("tab").json()
            self.assertEqual(prepared["state"],"repaint_ready")
            self.assertEqual(prepared["after"],"friends")
            self.assertEqual(prepared["initial_client_size"],[400,640])
            self.assertEqual(prepared["client_size"],[400,660])
            self.assertNotIn("tab_ticket",prepared)
            self.desktop.click.assert_not_called()
            r=self.post("tab")
        self.assertEqual(r.json()["state"],"tab_verified")
        self.assertEqual(r.json()["client_size"],[400,660])
        self.assertEqual(events,["resize","click"])
        recovery.assert_called_once()

    def test_blank_main_no_change_never_clicks_and_reports_recovery(self):
        # 목적/방법: 크기 변경이 입증되지 않으면 하얀 화면에서 탭 선택을 시도하지 않는다.
        self.snap.return_value=frame(kind="blank")
        with patch.object(checks.window_maximize,"display_mode",return_value={
                "state":"unchanged","mode":"maximized","geometry":{"before":[400,640],"after":[400,640]}}) as resize:
            r=self.post("tab")
        self.assertEqual(r.json()["detail"]["code"],"main_blank_recovery_unconfirmed")
        self.assertEqual(r.json()["detail"]["tab_trace"]["recovery"],"maximize_requested")
        self.assertFalse(r.json()["detail"]["action_attempted"])
        resize.assert_called_once()
        self.desktop.click.assert_not_called()
        self.desktop.press.assert_not_called()

    def test_cross_session_input_and_invalid_payload_never_dispatch(self):
        # 목적/방법: 인증 누락과 다른 세션의 증표 및 허용되지 않는 대상/문구를 거부한다.
        self.assertEqual(self.post("tab",auth="").status_code,401)
        tab=self.begin()
        r=self.post("query",auth="Bearer second",tab_ticket=tab,query="합성검색",request_id=str(uuid4()))
        self.assertEqual(r.json()["detail"]["code"],"search_ticket_invalid")
        self.assertEqual(self.post("tab",query="절대노출하지않는텍스트").status_code,422)
        r=self.post("results",tab_ticket=tab,query_ticket="토큰도-노출하지-않음")
        self.assertEqual(r.status_code,422)
        self.assertNotIn("토큰도",r.text)
        self.desktop.press.assert_not_called()

    def test_phantom_or_missing_edit_stops_without_query(self):
        # 목적/방법: 제목 가짜 Edit만 있고 크기 확인이 실패하면
        # Ctrl+F 한 번 외에는 어떠한 입력도 실행하지 않는다.
        tab=self.begin()
        stale=frame(field=STALE_EDIT)
        with patch.object(self.worker,"_query_repaint",side_effect=checks.LiveSearchError("search_repaint_unconfirmed")):
            r=self.query(tab,frames=[stale,stale,stale])
        self.assertEqual(r.json()["detail"],{"code":"search_repaint_unconfirmed",
                                             "action_attempted":True,"focus":"guarded_shortcut",
                                             "query_steps":["chats_painted","search_shortcut_sent",
                                                            "repaint_activated_search_field_not_observed"]})
        self.desktop.press.assert_called_once_with("ctrl+f")
        self.native_write.assert_not_called()

    def test_white_repaint_does_not_leave_maximized_search_or_repeat_input(self):
        # 목적/방법: 흰 화면으로 바뀌는 경우 최대화, 복원, 재최대화의
        # 각 실제 크기와 최종 커서를 확인한 뒤 검색어를 한 번만 입력한다.
        tab=self.begin()
        stale=frame(field=STALE_EDIT)
        self.native_write.return_value=True
        big=replace(SHELL,width=1280,height=800)
        geo=(0,0,1280,800)
        transitions=[]
        def resize(auth,action=None,*,expected):
            before=self.current[1]
            if action is None:
                return {"state":"observed","mode":"normal","geometry":{"after":list(before[2:])}}
            transitions.append(action)
            self.current[:]=[big,geo] if action=="maximize" else [SHELL,GEO]
            return {"state":"changed","mode":"maximized" if action=="maximize" else "normal",
                    "geometry":{"before":list(before[2:]),"after":list(self.current[1][2:])}}
        blank=frame(kind="blank",shell=big,geo=geo)
        fresh=frame(field=EDIT,caret=True,shell=big,geo=geo)
        exact=frame(field=[*EDIT[:-1],48|1024|16384],caret=True,results=[ROW],ink=True,shell=big,geo=geo)
        with patch.object(checks.window_maximize,"display_mode",side_effect=resize):
            r=self.query(tab,frames=[stale,stale,stale,blank,self.empty,fresh,fresh,exact,exact])
        self.assertEqual(r.json().get("state"),"query_verified",r.json())
        self.assertEqual(r.json()["client_size"],[1280,800])
        self.assertEqual(r.json()["query_steps"],[
            "chats_painted","search_shortcut_sent","repaint_activated_search_field_not_observed",
            "repaint_maximize_requested","repaint_maximize_measured","repaint_maximum_blank",
            "repaint_restore_requested","repaint_restore_measured","repaint_restored_focused",
            "repaint_remaximize_requested","repaint_remaximize_measured","repaint_final_focused",
            "focus_ok","native_input_attempted","value_read_requested","value_read","render_verified"])
        self.assertEqual(transitions,["maximize","restore","maximize"])
        self.desktop.press.assert_called_once_with("ctrl+f")
        self.native_write.assert_called_once()

    def _maximized_activation(self):
        big=replace(SHELL,width=1280,height=800)
        geo=(0,0,1280,800)
        self.current[:]=[big,geo]
        wide=frame(field=STALE_EDIT,shell=big,geo=geo)
        wide["rows"].append([13,1190,32,32,32,50000,0,1,2,0,48])
        self.desktop.screenshot_png.return_value=base64.b64decode(wide["png"])
        self.native_write.return_value=True
        return self.begin(wide),big,geo,wide

    def test_painted_wide_search_recovers_field_after_single_magnifier_click(self):
        # 목적/방법: 운영의 최대화+그려진 채팅 제목+y=33 가짜 Edit를
        # 재현한다. 복원에서 커서, 재최대화에서 다시 커서를 확인하여 한 번만 입력한다.
        tab,big,geo,wide=self._maximized_activation()
        self.native_write.return_value=None
        actions=[]
        def resize(auth,action=None,*,expected):
            self.assertEqual(expected.xid,big.id)
            before=self.current[1]
            actions.append(action)
            if action is None:
                return {"state":"observed","mode":"maximized","geometry":{"after":[1280,800]}}
            self.current[:]=[big,geo] if action=="maximize" else [SHELL,GEO]
            return {"state":"changed","mode":"maximized" if action=="maximize" else "normal",
                    "geometry":{"before":list(before[2:]),"after":list(self.current[1][2:])}}
        fresh=frame(field=EDIT,caret=True,shell=big,geo=geo)
        wide_row=[*ROW[:3],1100,*ROW[4:]]
        exact=frame(field=[*EDIT[:-1],48|1024|16384],caret=True,results=[wide_row],ink=True,shell=big,geo=geo)
        with patch.object(checks.window_maximize,"display_mode",side_effect=resize),              patch.object(checks.nav,"_visual_search",return_value=True):
            r=self.query(tab,frames=[wide,wide,wide,self.empty,fresh,fresh,fresh,exact,exact])
        self.assertEqual(r.json().get("state"),"query_verified",r.json())
        self.assertEqual(r.json()["client_size"],[1280,800])
        self.assertEqual(r.json()["query_steps"][1:9],[
            "magnifier_click_sent","repaint_activated_search_field_not_observed","repaint_initial_maximized",
            "repaint_restore_requested","repaint_restore_measured","repaint_restored_focused",
            "repaint_remaximize_requested","repaint_remaximize_measured"])
        self.assertIn("repaint_final_focused",r.json()["query_steps"])
        self.assertEqual(actions,[None,"restore","maximize"])
        self.assertEqual([c for c in self.commands.call_args_list if c.args[:2]==("xdotool","click")],
                         [call("xdotool","click","1",timeout=2)])
        self.desktop.press.assert_not_called()
        self.native_write.assert_called_once()
        self.native_paste.assert_called_once()
        self.assertEqual(self.native_paste.call_args.kwargs["timeout"],7.0)
        self.snap.side_effect=[exact,exact]
        self.assertEqual(self.post("results",tab_ticket=tab,query_ticket=r.json()["query_ticket"]).json()["state"],
                         "results_exact")

    def test_repaint_midpoint_focus_never_authorizes_input_or_reactivation(self):
        # 목적/방법: 복원 시 정상 커서가 보여도 복귀한 최대화 화면에서는
        # 사라지는 경우를 재현하고, 같은 요청을 재시도해도 클릭·입력이 없는지 검증한다.
        tab,big,geo,wide=self._maximized_activation()
        def resize(auth,action=None,*,expected):
            before=list(self.current[1][2:])
            if action is None:
                return {"state":"observed","mode":"maximized","geometry":{"after":before}}
            self.current[:]=([SHELL,GEO] if action=="restore" else [big,geo])
            return {"state":"changed","mode":"normal" if action=="restore" else "maximized",
                    "geometry":{"before":before,"after":list(self.current[1][2:])}}
        request=uuid4()
        missing=frame(shell=big,geo=geo)
        with patch.object(checks.window_maximize,"display_mode",side_effect=resize) as display,              patch.object(checks.nav,"_visual_search",return_value=True):
            r=self.query(tab,request=request,frames=[wide,missing,missing,self.empty,missing])
            detail=r.json()["detail"]
            self.assertEqual(detail["code"],"search_focus_missing_after_repaint")
            self.assertTrue(detail["action_attempted"])
            self.assertIn("repaint_restored_focused",detail["query_steps"])
            self.assertEqual(detail["query_steps"][-1],"repaint_final_focus_missing")
            self.assertEqual(self.query(tab,request=request,frames=[]).json()["detail"]["code"],
                             "search_request_already_used")
        self.assertEqual([c.args[1:] for c in display.call_args_list],[(),("restore",),("maximize",)])
        self.assertEqual(self.current,[big,geo])
        self.assertEqual(sum(c.args[:2]==("xdotool","click") for c in self.commands.call_args_list),1)
        self.desktop.press.assert_not_called()
        self.native_write.assert_not_called()

    def test_repaint_refuses_second_resize_when_restore_is_unconfirmed_or_owner_changes(self):
        # 목적/방법: 창 복원 실패 또는 복원 직후 활성 XID/PID 교체를
        # 모사한다. 같은 창임이 확인되지 않으면 재최대화·검색 입력 모두 금지한다.
        for owner_changes in (False,True):
            with self.subTest(owner_changes=owner_changes):
                tab,big,geo,wide=self._maximized_activation()
                self.commands.reset_mock()
                def resize(auth,action=None,*,expected):
                    if action is None:
                        return {"state":"observed","mode":"maximized","geometry":{"after":[1280,800]}}
                    if owner_changes:
                        self.current[:]=[replace(SHELL,pid=99),GEO]
                        return {"state":"changed","mode":"normal","geometry":{
                            "before":[1280,800],"after":[400,640]}}
                    return {"state":"blocked","mode":"maximized","geometry":{
                        "before":[1280,800],"after":[1280,800]}}
                with patch.object(checks.window_maximize,"display_mode",side_effect=resize) as display,                      patch.object(checks.nav,"_visual_search",return_value=True):
                    r=self.query(tab,frames=[wide,wide,wide])
                detail=r.json()["detail"]
                self.assertEqual(detail["code"],"search_repaint_unconfirmed")
                self.assertTrue(detail["action_attempted"])
                self.assertEqual(detail["query_steps"][-1],
                                 "repaint_window_changed" if owner_changes else "repaint_restore_unconfirmed")
                self.assertEqual([c.args[1:] for c in display.call_args_list],[(),("restore",)])
                self.assertEqual(sum(c.args[:2]==("xdotool","click") for c in self.commands.call_args_list),1)
        self.desktop.press.assert_not_called()
        self.native_write.assert_not_called()

    def test_interrupted_midpoint_observation_does_not_remaximize(self):
        # 목적/방법: 복원 자체는 성공했지만 중간 관찰에서 잠깐 소유권이
        # 바뀐 경우, 다시 같은 창이 보여도 같은 요청은 다음 동작을 내리지 않는다.
        tab,big,geo,wide=self._maximized_activation()
        def resize(auth,action=None,*,expected):
            if action is None:
                return {"state":"observed","mode":"maximized","geometry":{"after":[1280,800]}}
            self.assertEqual(action,"restore")
            self.current[:]=[SHELL,GEO]
            return {"state":"changed","mode":"normal","geometry":{"before":[1280,800],"after":[400,640]}}
        with (patch.object(checks.window_maximize,"display_mode",side_effect=resize) as display,
              patch.object(checks.nav,"_visual_search",return_value=True)):
            r=self.query(tab,frames=[wide,wide,wide,checks.LiveSearchError("kakao_main_changed")])
        detail=r.json()["detail"]
        self.assertEqual(detail["code"],"search_repaint_unconfirmed")
        self.assertEqual(detail["query_steps"][-1],"repaint_restored_observation_unavailable")
        self.assertEqual([c.args[1:] for c in display.call_args_list],[(),("restore",)])
        self.desktop.press.assert_not_called()
        self.native_write.assert_not_called()

    def test_magnifier_preclick_refusal_only_then_one_shortcut(self):
        # 목적/방법: 현재 돋보기 위치에서 마우스 소속 확인이 막힌 경우에만 검색 단축키 하나로 대체한다.
        tab=self.begin()
        blank=frame()
        btn=[13,310,32,32,32,50000,0,1,2,0,48]
        blank["rows"].append(btn)
        self.desktop.screenshot_png.return_value=base64.b64decode(blank["png"])
        self.native_write.return_value=True
        with patch.object(checks.nav,"_visual_search",return_value=True), \
             patch.object(checks,"settle_pointer",return_value="position"), \
             patch.object(checks,"confirm_pointer",return_value="position"):
            r=self.query(tab,frames=[blank,self.empty,self.empty,self.exact,self.exact])
        self.assertEqual(r.json().get("state"),"query_verified",r.json())
        self.assertIn("magnifier_pointer_refused_preclick",r.json()["query_steps"])
        self.desktop.press.assert_called_once_with("ctrl+f")
        self.desktop.click.assert_not_called()

    def test_ambiguous_magnifier_click_is_not_followed_by_shortcut(self):
        # 목적/방법: 돋보기 클릭이 이미 실행됐을 가능성이 있으면 단축키나 붙여넣기를 반복하지 않는다.
        tab=self.begin()
        blank=frame()
        blank["rows"].append([13,310,32,32,32,50000,0,1,2,0,48])
        with patch.object(checks.nav,"_visual_search",return_value=True), \
             patch.object(self.worker,"_click",side_effect=checks.LiveSearchError("control_click_unconfirmed",True)):
            r=self.query(tab,frames=[blank])
        self.assertEqual(r.json()["detail"]["code"],"control_click_unconfirmed")
        self.assertTrue(r.json()["detail"]["action_attempted"])
        self.desktop.press.assert_not_called()
        self.native_write.assert_not_called()

    def test_native_exact_replacement_never_falls_through_to_clipboard(self):
        # 목적/방법: 실제 커서를 확인한 후 네이티브가 정확히 입력했다고 검증되면 새로운 화면만 읽고 다시 입력하지 않는다.
        tab=self.begin()
        self.native_write.return_value=True
        r=self.query(tab,frames=[self.empty,self.empty,self.exact,self.exact])
        self.assertEqual(r.json().get("evidence"),"native_exact")
        self.assertEqual(r.json()["query_steps"],
                         ["chats_painted","focus_ok","native_input_attempted","value_read_requested","value_read","render_verified"])
        self.native_write.assert_called_once()
        self.desktop.press.assert_not_called()

    def test_native_prekey_refusal_requires_independent_owned_hit_before_clipboard(self):
        # 목적/방법: Wine 커서는 보이는데 실제 소속 증거가 빈약하면 입력 전 거절 후에도 클립보드를 쓰지 않는다.
        tab=self.begin()
        weak=frame(field=[*EDIT[:-1],512],caret=True)
        r=self.query(tab,frames=[weak,weak,weak])
        self.assertEqual(r.json()["detail"]["code"],"clipboard_search_owner_unverified")
        self.assertFalse(r.json()["detail"]["action_attempted"])
        self.native_write.assert_called_once()
        self.desktop.press.assert_not_called()

    def test_virtual_pane_without_value_pattern_cannot_retry_keyboard_or_clipboard(self):
        # 목적/방법: 접근성 쓰기 능력 미확인은 즉시 중단하고, 이미 실패한 한글 키/붙여넣기를 재사용하지 않는다.
        tab=self.begin()
        def refused(*_,prekey_refusal,staged,value_source):
            self.assertTrue(staged)
            prekey_refusal("value_pattern_native_edit_owner_unverified")
            return None
        self.native_write.side_effect=refused
        self.snap.side_effect=[self.empty,self.empty]
        r=self.post("query",tab_ticket=tab,query="ㄱㄴ",request_id=str(uuid4()))
        self.assertEqual(r.json()["detail"]["code"],"search_value_pattern_unavailable")
        self.assertIn("native_value_pattern_native_edit_owner_unverified",r.json()["detail"]["query_steps"])
        self.assertFalse(r.json()["detail"]["action_attempted"])
        self.desktop.press.assert_not_called()
        self.native_write.assert_called_once()

    def test_qt_missing_standard_edit_uses_one_owned_clipboard_write_and_exact_msaa(self):
        # 목적/방법: Wine Qt에 네이티브 Edit가 없다는 pre-key 응답은
        # 동일한 실제 커서와 소유된 Edit가 있을 때만 한 번 붙여넣는다.
        tab=self.begin()
        def refused(*_,prekey_refusal,**__):
            prekey_refusal("value_pattern_native_edit_class_unverified")
            return None
        self.native_write.side_effect=refused
        self.native_read.return_value="msaa_value"
        unknown=frame(field=[*EDIT[:-1],48],caret=True,ink=True,results=[ROW])
        r=self.query(tab,frames=[self.empty]*3+[unknown,unknown])
        self.assertEqual(r.json().get("evidence"),"msaa_value",r.json())
        self.assertEqual(r.json()["input_transport"],"native_clipboard")
        self.desktop.copy_selection.assert_not_called()
        self.native_paste.assert_called_once()
        self.desktop.press.assert_not_called()

    def test_staged_virtual_pane_native_no_write_receipt_uses_owned_clipboard(self):
        # 목적/방법: 실서비스 단계 API가 Wine 가상 Pane에서 네이티브
        # 키를 재시도하지 않고 실제 사전 거절 응답에만 한 번 붙여넣는다.
        from app.handler import hybrid_room
        tab=self.begin()
        self.native_write.side_effect=lambda *args,**kw:hybrid_room.HybridRoom._native_replace_search(
            self.worker.hybrid,*args,**kw)
        with (patch.object(self.worker.hybrid,"_guard_shell"),
              patch.object(hybrid_room,"_run",return_value=
                           b"search_value_prekey value_pattern_native_edit_class_unverified") as bridge):
            r=self.query(tab)
        self.assertEqual(r.json().get("state"),"query_verified",r.json())
        self.assertEqual(r.json()["input_transport"],"native_clipboard")
        self.assertIn("native_clipboard_attempted_paste_sent",r.json()["query_steps"])
        self.assertNotIn("native_input_attempted",r.json()["query_steps"])
        bridge.assert_called_once_with("wine","/opt/kakao/kakao-accessibility.exe","staged_search_query",
                                       "합성검색","122,83,286,102",timeout=9,expected_xid=8)
        self.native_paste.assert_called_once()
        self.desktop.press.assert_not_called()

    def test_focus_refusal_and_unattested_return_never_grant_clipboard(self):
        # 목적/방법: 명시된 컨트롤 소유권 충돌 또는 사전 거절 증명
        # 누락을 모의하여 어떠한 클립보드·키 동작도 하지 않는지 본다.
        for refusal in ("distinct_edit","virtual_pane_edit_hit_unverified",None):
            with self.subTest(refusal=refusal):
                tab=self.begin()
                def refuse(*_,prekey_refusal,**__):
                    if refusal is not None:
                        prekey_refusal(refusal)
                    return None
                self.native_write.side_effect=refuse
                r=self.query(tab,frames=[self.empty,self.empty])
                self.assertEqual(r.json()["detail"]["code"],
                    "search_native_focus_unverified" if refusal else "native_search_input_unconfirmed")
        self.native_paste.assert_not_called()
        self.desktop.press.assert_not_called()

    def test_displaced_native_clipboard_after_select_is_terminal_without_retry(self):
        # 목적/방법: Win32 선택 후 클립보드 임대가 바뀐 경우를 모사한다.
        # 다른 키 입력 경로를 쓰지 않으며, 동일 요청을 보내도 다시 실행하지 않는다.
        tab=self.begin()
        self.native_paste.return_value=("attempted","clipboard_payload_unverified_after_select")
        req=uuid4()
        r=self.query(tab,req,frames=[self.empty]*3)
        detail=r.json()["detail"]
        self.assertEqual(detail["code"],"native_search_clipboard_unconfirmed")
        self.assertTrue(detail["action_attempted"])
        self.assertEqual(detail["query_steps"][-1],"native_clipboard_attempted_clipboard_payload_unverified_after_select")
        self.assertEqual(self.query(tab,req,frames=[]).json()["detail"]["code"],"search_request_already_used")
        self.native_paste.assert_called_once()
        self.desktop.press.assert_not_called()

    def test_caret_conflict_before_native_clipboard_prevents_paste(self):
        # 목적/방법: 사전 거절 이후 실제 Windows 커서를 없애고,
        # 이 경우 네이티브 붙여넣기 자체를 호출하지 않는지 검증한다.
        tab=self.begin()
        no_caret=frame(field=EDIT)
        r=self.query(tab,frames=[self.empty,self.empty,no_caret])
        detail=r.json()["detail"]
        self.assertEqual(detail["code"],"search_focus_unverified")
        self.assertFalse(detail["action_attempted"])
        self.native_paste.assert_not_called()
        self.desktop.press.assert_not_called()

    def test_unconfirmed_native_input_with_unchanged_pixels_skips_slow_copy(self):
        # 목적/방법: Wine이 입력을 접수해도 기존 빈 화면이 두 번
        # 그대로면 Ctrl+C 또는 다른 입력으로 넘어가지 않고 즉시 중단한다.
        tab=self.begin()
        unavailable=frame(field=[*EDIT[:-1],48],caret=True)
        with patch.object(checks,"_POST_WRITE_REPAINT_START_CUTOFF",0):
            r=self.query(tab,frames=[self.empty]*3+[unavailable,unavailable])
        detail=r.json()["detail"]
        self.assertEqual(detail["code"],"search_input_not_rendered")
        self.assertIn("post_write_repaint_budget_exhausted",detail["query_steps"])
        self.assertIn("input_pixels_unchanged",detail["query_steps"])
        self.assertIn("input_pixels_still_unchanged",detail["query_steps"])
        self.native_paste.assert_called_once()
        self.native_read.assert_called_once()
        self.assertIn("native_read_unavailable",detail["query_steps"])
        self.desktop.copy_selection.assert_not_called()
        self.desktop.press.assert_not_called()

    def _postpaint_setup(self):
        big=replace(SHELL,width=1280,height=800)
        geo=(0,0,1280,800)
        self.current[:]=[big,geo]
        before=frame(field=EDIT,caret=True,shell=big,geo=geo)
        unpainted=frame(field=[*EDIT[:-1],48],caret=True,shell=big,geo=geo)
        painted=frame(field=[*EDIT[:-1],48],caret=True,ink=True,shell=big,geo=geo)

        def resize(auth,action=None,*,expected):
            self.assertEqual(expected.xid,big.id)
            old=list(self.current[1][2:])
            if action is None:
                return {"state":"observed","mode":"maximized","geometry":{"after":old}}
            self.current[:]=[big,geo] if action=="maximize" else [SHELL,GEO]
            return {"state":"changed","mode":"maximized" if action=="maximize" else "normal",
                    "geometry":{"before":old,"after":list(self.current[1][2:])}}

        return self.begin(before),before,unpainted,painted,resize

    def test_post_write_repaint_accepts_fresh_native_value_and_paint_without_second_input(self):
        # 목적/방법: 기존 최대화의 검색창에 1회 입력했으나 안 보이다가
        # 복원→재최대화 후 실제 값과 화면이 확인되면 결과 검수용 증표만 발급한다.
        tab,before,unpainted,painted,resize=self._postpaint_setup()
        self.native_read.side_effect=["unavailable","msaa_value"]
        with patch.object(checks.window_maximize,"display_mode",side_effect=resize) as mode:
            r=self.query(tab,frames=[before]*3+[unpainted,unpainted,self.empty,painted,painted])
        out=r.json()
        self.assertEqual(out.get("state"),"query_verified",out)
        self.assertEqual(out["evidence"],"msaa_value")
        self.assertEqual(out["client_size"],[1280,800])
        self.assertIn("post_write_repaint_restored_focused",out["query_steps"])
        self.assertIn("post_write_repaint_final_focused",out["query_steps"])
        self.assertEqual([c.args[1:] for c in mode.call_args_list],[(),("restore",),("maximize",)])
        self.assertEqual(self.native_read.call_count,2)
        self.native_write.assert_called_once()
        self.native_paste.assert_called_once()
        self.desktop.press.assert_not_called()
        self.desktop.click_positioned.assert_not_called()
        self.desktop.copy_selection.assert_not_called()

    def test_post_write_exact_value_still_unpainted_at_maximum_does_not_issue_ticket(self):
        # 목적/방법: 다시 그린 후 제공자 값이 일치하더라도 최대화 화면의
        # 픽셀이 여전히 비어 있으면 부분 검증으로 남기고 티켓이나 키를 내지 않는다.
        tab,before,unpainted,_,resize=self._postpaint_setup()
        self.native_read.side_effect=["unavailable","uia_value"]
        middle=frame(field=[*EDIT[:-1],48|1024|16384],caret=True,ink=True)
        with patch.object(checks.window_maximize,"display_mode",side_effect=resize) as mode:
            r=self.query(tab,frames=[before]*3+[unpainted,unpainted,middle,unpainted])
        detail=r.json()["detail"]
        self.assertEqual(detail["code"],"search_rendered_value_unconfirmed")
        self.assertIn("post_write_restored_exact_value_observed",detail["query_steps"])
        self.assertIn("provider_exact_but_pixels_unchanged",detail["query_steps"])
        self.assertNotIn("query_ticket",r.json())
        self.assertEqual([c.args[1:] for c in mode.call_args_list],[(),("restore",),("maximize",)])
        self.native_paste.assert_called_once()
        self.desktop.press.assert_not_called()
        self.desktop.copy_selection.assert_not_called()

    def test_post_write_repaint_with_missing_restored_field_remaximizes_but_refuses_result(self):
        # 목적/방법: 중간 복원 창의 독립 소유 Edit/커서가 없으면
        # 같은 창의 최대화 상태만 복구한 뒤 값을 다시 입력하거나 검증 성공을 선언하지 않는다.
        tab,before,unpainted,painted,resize=self._postpaint_setup()
        with patch.object(checks.window_maximize,"display_mode",side_effect=resize) as mode:
            r=self.query(tab,frames=[before]*3+[unpainted,unpainted,frame(),painted])
        detail=r.json()["detail"]
        self.assertEqual(detail["code"],"search_post_write_focus_unconfirmed")
        self.assertIn("post_write_repaint_restored_focus_missing",detail["query_steps"])
        self.assertIn("post_write_repaint_final_focused",detail["query_steps"])
        self.assertEqual(self.current[1],(0,0,1280,800))
        self.assertEqual([c.args[1:] for c in mode.call_args_list],[(),("restore",),("maximize",)])
        self.native_read.assert_called_once()
        self.native_paste.assert_called_once()
        self.desktop.press.assert_not_called()
        self.desktop.copy_selection.assert_not_called()

    def test_post_write_paint_without_exact_provider_value_does_not_copy_or_retype(self):
        # 목적/방법: 화면만 달라지고 공급자 값은 두 번 미제공이면
        # OCR이나 클립보드/키 재입력으로 검증을 우회하지 않는다.
        tab,before,unpainted,painted,resize=self._postpaint_setup()
        with patch.object(checks.window_maximize,"display_mode",side_effect=resize):
            r=self.query(tab,frames=[before]*3+[unpainted,unpainted,self.empty,painted])
        self.assertEqual(r.json()["detail"]["code"],"search_value_unverified_after_repaint")
        self.assertNotIn("query_ticket",r.json())
        self.assertEqual(self.native_read.call_count,2)
        self.native_paste.assert_called_once()
        self.desktop.press.assert_not_called()
        self.desktop.copy_selection.assert_not_called()

    def test_native_value_exact_without_paint_is_partial_not_a_result_ticket(self):
        # 목적/방법: 입력값은 MSAA에 있지만 픽셀이 갱신되지 않는 경우를
        # 만든다. 성공 티켓이나 추가 입력·복사는 실행하지 않고 부분 실패를 보고한다.
        tab=self.begin()
        self.native_read.return_value="msaa_value"
        unpainted=frame(field=[*EDIT[:-1],48],caret=True)
        r=self.query(tab,frames=[self.empty]*3+[unpainted,unpainted])
        detail=r.json()["detail"]
        self.assertEqual(detail["code"],"search_rendered_value_unconfirmed")
        self.assertIn("native_read_msaa_value",detail["query_steps"])
        self.assertIn("provider_exact_but_pixels_unchanged",detail["query_steps"])
        self.assertNotIn("query_ticket",r.json())
        self.native_paste.assert_called_once()
        self.native_read.assert_called_once()
        self.desktop.press.assert_not_called()

    def test_native_clipboard_bridge_refuses_unknown_receipts_no_replay(self):
        # 목적/방법: 실제 브리지 호출의 필드 좌표와 실패 영수증을
        # 검사하고, 정의되지 않은 영수증 뒤 다른 입력이 금지되는지 확인한다.
        tab=self.begin()
        self.native_paste.side_effect=lambda *args,**kw:checks.LiveSearchCheck._native_clipboard(
            self.worker,*args,**kw)
        req=uuid4()
        proc=search_clipboard.subprocess.CompletedProcess([],0,stdout=b"search_clipboard attempted unknown")
        with patch.object(search_clipboard.subprocess,"run",return_value=proc) as command:
            r=self.query(tab,req,frames=[self.empty]*3)
        self.assertEqual(r.json()["detail"]["code"],"native_search_clipboard_unconfirmed")
        self.assertTrue(r.json()["detail"]["action_attempted"])
        command.assert_called_once_with(
            ["wine","/opt/kakao/kakao-accessibility.exe","staged_search_clipboard","합성검색","122,83,286,102"],
            stdin=search_clipboard.subprocess.DEVNULL,stdout=search_clipboard.subprocess.PIPE,
            stderr=search_clipboard.subprocess.DEVNULL,timeout=13.0,check=False,env=ANY)
        self.assertEqual(command.call_args.kwargs["env"]["KAKAO_EXPECTED_XID"],str(SHELL.id))
        self.assertEqual(self.query(tab,req,frames=[]).json()["detail"]["code"],"search_request_already_used")
        self.desktop.press.assert_not_called()

    def test_native_clipboard_timeout_only_reports_fixed_complete_progress(self):
        # 목적/방법: 시간 초과 응답에 다른 내용과 불완전한 영수증을
        # 섞고, 마지막 완전한 허용 단계만 API 및 로그에 실리도록 한다.
        tab=self.begin()
        self.native_paste.side_effect=lambda *args,**kw:checks.LiveSearchCheck._native_clipboard(
            self.worker,*args,**kw)
        raw=(b"search_clip_step publish_open\nsearch_clip_step guard_select_uia_geometry\n"
             b"some-private-data\nsearch_clip_step wrong-tag\nsearch_clip_step guard_select_enabled")
        exp=search_clipboard.subprocess.TimeoutExpired("hidden-command-arg",13,output=raw)
        with patch.object(search_clipboard.subprocess,"run",side_effect=exp) as command:
            r=self.query(tab,frames=[self.empty]*3)
        detail=r.json()["detail"]
        self.assertEqual(detail["code"],"native_search_clipboard_unconfirmed")
        self.assertEqual(detail["query_steps"][-1],"native_clipboard_timeout_guard_select_uia_geometry")
        self.assertNotIn("private",r.text)
        self.assertNotIn("hidden-command",r.text)
        self.assertTrue(detail["action_attempted"])
        command.assert_called_once()
        self.desktop.press.assert_not_called()

    def test_native_clipboard_completed_protocol_allows_fixed_progress_around_receipt(self):
        # 목적/방법: 최종 성공 영수증 앞뒤에 고정 진행 로그를 심고
        # 그 자체가 검색어 성공으로 취급되지 않음을 확인한다.
        tab=self.begin()
        self.native_paste.side_effect=lambda *args,**kw:checks.LiveSearchCheck._native_clipboard(
            self.worker,*args,**kw)
        raw=(b"search_clip_step publish_unicode\nsearch_clipboard attempted paste_sent\n"
             b"search_clip_step cleanup_empty\nsearch_clip_step lease_released\n")
        proc=search_clipboard.subprocess.CompletedProcess([],0,stdout=raw)
        unpainted=frame(field=[*EDIT[:-1],48],caret=True)
        with (patch.object(search_clipboard.subprocess,"run",return_value=proc),
              patch.object(checks,"_POST_WRITE_REPAINT_START_CUTOFF",0)):
            r=self.query(tab,frames=[self.empty]*3+[unpainted,unpainted])
        self.assertEqual(r.json()["detail"]["code"],"search_input_not_rendered")
        self.assertIn("native_clipboard_attempted_paste_sent",r.json()["detail"]["query_steps"])
        self.assertNotIn("query_ticket",r.json())
        self.desktop.press.assert_not_called()

    def test_paste_receipt_without_later_lease_release_does_not_reobserve_uia(self):
        # 목적/방법: 붙여넣기 키 영수증 뒤 해제 증표가 없거나 순서가
        # 뒤집히면 값 확인을 시작하지 않고 같은 요청에서도 재입력하지 않는다.
        tab=self.begin()
        self.native_paste.side_effect=lambda *args,**kw:checks.LiveSearchCheck._native_clipboard(
            self.worker,*args,**kw)
        for raw in (b"search_clipboard attempted paste_sent\n",
                    b"search_clip_step lease_released\nsearch_clipboard attempted paste_sent\n"):
            with self.subTest(raw=raw):
                req=uuid4()
                proc=search_clipboard.subprocess.CompletedProcess([],0,stdout=raw)
                with patch.object(search_clipboard.subprocess,"run",return_value=proc) as command:
                    r=self.query(tab,req,frames=[self.empty]*3)
                detail=r.json()["detail"]
                self.assertEqual(detail["code"],"native_search_clipboard_unconfirmed")
                self.assertTrue(detail["action_attempted"])
                self.assertNotIn("value_read_requested",detail["query_steps"])
                self.assertEqual(self.query(tab,req,frames=[]).json()["detail"]["code"],
                                 "search_request_already_used")
                command.assert_called_once()
        self.native_read.assert_not_called()
        self.desktop.press.assert_not_called()

    def test_postlease_requires_independently_owned_edit_not_only_caret_or_exact_flag(self):
        # 목적/방법: 붙여넣기 뒤 같은 영역의 실제 커서와 일치 플래그를
        # 주되 Edit 소유권을 빼면 성공 티켓이나 추가 키 동작이 없어야 한다.
        tab=self.begin()
        weak=frame(field=[*EDIT[:-1],1024|16384],caret=True,ink=True)
        r=self.query(tab,frames=[self.empty]*3+[weak])
        detail=r.json()["detail"]
        self.assertEqual(detail["code"],"clipboard_search_owner_unverified")
        self.assertTrue(detail["action_attempted"])
        self.assertNotIn("query_ticket",r.json())
        self.native_paste.assert_called_once()
        self.native_read.assert_not_called()
        self.desktop.press.assert_not_called()

    def test_late_native_clipboard_never_starts_or_retries_input(self):
        # 목적/방법: 게이트웨이 마감 직전으로 예산을 강제하고,
        # 네이티브가 입력 전 거절했어도 예산 미달에 키를 보내지 않는지 확인한다.
        tab=self.begin()
        request=uuid4()
        with patch.object(checks,"_CLIPBOARD_GATEWAY_CUTOFF",1.0):
            r=self.query(tab,request,frames=[self.empty]*3)
        detail=r.json()["detail"]
        self.assertEqual(detail["code"],"search_clipboard_budget_exhausted")
        self.assertEqual(detail["query_steps"][-1],"native_clipboard_budget_exhausted")
        self.assertFalse(detail["action_attempted"])
        self.assertEqual(self.query(tab,request,frames=[]).json()["detail"]["code"],"search_request_already_used")
        self.native_paste.assert_not_called()
        self.desktop.press.assert_not_called()

    def test_late_copy_readback_never_starts_keyboard_dispatch(self):
        # 목적/방법: 게이트웨이 시간 한계에 가까운 경우를 모사해
        # 입력 후 보조 복사 검증을 생략하고 타임아웃 이유만 남기는지 본다.
        tab=self.begin()
        painted=frame(field=[*EDIT[:-1],48],caret=True,ink=True)
        with patch.object(checks,"_OPTIONAL_COPY_CUTOFF",-1):
            r=self.query(tab,frames=[self.empty]*3+[painted])
        self.assertEqual(r.json()["detail"]["code"],"search_copy_read_budget_exhausted")
        self.assertEqual(r.json()["detail"]["query_steps"][-1],"copy_read_budget_exhausted")
        self.native_paste.assert_called_once()
        self.desktop.press.assert_not_called()

    def test_qt_missing_standard_edit_with_only_virtual_caret_sends_no_keys(self):
        # 목적/방법: 쓰기 이전의 안전한 실패 코드더라도 소유권이 없는
        # 가상 Pane/커서 후보만 있으면 클립보드 입력을 허용하지 않는다.
        tab=self.begin()
        def refused(*_,prekey_refusal,**__):
            prekey_refusal("value_pattern_native_edit_class_unverified")
            return None
        self.native_write.side_effect=refused
        weak=frame(field=[*EDIT[:-1],512],caret=True)
        r=self.query(tab,frames=[weak,weak,weak])
        self.assertEqual(r.json()["detail"]["code"],"clipboard_search_owner_unverified")
        self.assertFalse(r.json()["detail"]["action_attempted"])
        self.desktop.press.assert_not_called()
        self.desktop.copy_selection.assert_not_called()

    def test_qt_native_owner_conflict_after_input_never_copies_or_issues_ticket(self):
        # 목적/방법: 한 채널의 정확한 결과도 다른 채널의 명시된 불일치와
        # 충돌하면 검색 목록을 확인했더라도 검증으로 처리하지 않는다.
        tab=self.begin()
        unknown=frame(field=[*EDIT[:-1],48],caret=True,ink=True,results=[ROW])
        self.native_read.return_value="mismatch"
        r=self.query(tab,frames=[self.empty]*3+[unknown])
        self.assertEqual(r.json()["detail"]["code"],"search_value_mismatch")
        self.assertNotIn("query_ticket",r.json())
        self.desktop.copy_selection.assert_not_called()
        self.native_paste.assert_called_once()
        self.desktop.press.assert_not_called()

    def test_native_exact_value_with_now_blank_field_is_not_render_proof(self):
        # 목적/방법: 값 설정이 일치 값을 반환해도 화면에 글자가 없으면 검수 성공이나 결과 접근권을 주지 않는다.
        tab=self.begin()
        previous=frame(field=EDIT,caret=True,ink=True)
        rendered_blank=frame(field=[*EDIT[:-1],48|1024|16384],caret=True)
        self.native_write.return_value=True
        r=self.query(tab,frames=[previous,previous,rendered_blank,rendered_blank])
        self.assertEqual(r.json()["detail"]["code"],"search_rendered_value_unconfirmed")
        self.assertNotIn("query_ticket",r.json())
        self.desktop.press.assert_not_called()

    def test_unconfirmed_value_attempt_never_falls_back_to_write(self):
        # 목적/방법: 값 설정을 시도한 뒤 실제 읽기값이 다르면 한 번의 네이티브 요청만 남고 키가 전달되지 않는다.
        tab=self.begin()
        self.native_write.return_value=False
        wrong=frame(field=[*EDIT[:-1],48|1024],caret=True,ink=True)
        r=self.query(tab,frames=[self.empty,self.empty,wrong])
        self.assertEqual(r.json()["detail"]["code"],"search_value_mismatch")
        self.assertTrue(r.json()["detail"]["action_attempted"])
        self.assertEqual(r.json()["detail"]["query_steps"][-1],"value_read")
        self.desktop.press.assert_not_called()

    def test_staged_native_bridge_receipts_are_bounded_and_distinguish_no_write(self):
        # 목적/방법: 운영 네이티브 프로토콜의 사전 능력 거절/실행 후 미확인/정확 완료를 구분한다.
        from app.handler import hybrid_room
        obj=hybrid_room.HybridRoom(desktop=self.desktop)
        evidence={**self.empty,"_verified_visual_chat":True}
        values=[
            b"search_value_prekey value_pattern_unsupported",
            b"search_value_prekey value_pattern_native_edit_owner_unverified",
            b"search_value_prekey value_pattern_native_edit_style_unverified",
            b"search_input_unconfirmed uia_value_pattern 50004",
            b"search_input_unconfirmed native_standard_edit 50004",
            b"search_input_exact native_standard_edit 50004",
            b"search_input_exact uia_value_pattern 50004",
        ]
        refusals=[]
        with patch.object(obj,"_guard_shell"),patch.object(hybrid_room,"_run",side_effect=values) as cmd:
            for expected in (None,None,None,False,False,True,True):
                actual=obj._native_replace_search(SHELL,evidence,EDIT,"합성검색",lambda:None,
                                                  staged=True,prekey_refusal=refusals.append)
                self.assertIs(actual,expected)
        self.assertEqual(refusals,["value_pattern_unsupported","value_pattern_native_edit_owner_unverified",
                                  "value_pattern_native_edit_style_unverified"])
        self.assertTrue(all(request.args==("wine","/opt/kakao/kakao-accessibility.exe",
                         "staged_search_query","합성검색","122,83,286,102")
                            for request in cmd.call_args_list))

    def test_focused_copy_marker_failure_reports_precise_phase_and_never_retypes(self):
        # 목적/방법: 한 번 입력 요청 후 실제 값 복사가 되지 않으면 구체적 원인을 남기고 재입력하지 않는다.
        tab=self.begin()
        unknown=frame(field=[*EDIT[:-1],48],caret=True,ink=True)
        self.desktop.copy_selection.side_effect=ClipboardProofError("copy_marker_unchanged_timeout")
        r=self.query(tab,frames=[self.empty]*3+[unknown]*10)
        self.assertEqual(r.json()["detail"]["code"],"search_copy_unavailable")
        self.assertEqual(r.json()["detail"]["query_steps"][-1],"copy_unavailable")
        self.assertIn("clipboard_copy_marker_unchanged_timeout",r.json()["detail"]["query_steps"])
        self.native_paste.assert_called_once()
        self.assertEqual(self.desktop.press.call_args_list,[call(x) for x in ("Home","shift+End","Right")])

    def test_native_possible_write_never_emits_second_input(self):
        # 목적/방법: 네이티브가 입력을 시도했을 가능성이 있으면 클립보드나 다른 입력을 허용하지 않는다.
        tab=self.begin()
        self.native_write.side_effect=checks.NamedChatError("synthetic ambiguous native input")
        r=self.query(tab,frames=[self.empty,self.empty])
        self.assertEqual(r.json()["detail"]["code"],"native_search_input_unconfirmed")
        self.assertTrue(r.json()["detail"]["action_attempted"])
        self.assertEqual(r.json()["detail"]["query_steps"][-1],"native_input_outcome_unknown")
        self.desktop.press.assert_not_called()

    def test_native_focus_only_when_x_pointer_rejected_before_click(self):
        # 목적/방법: 이동 미확정(다른 창 소유는 아님)에서 동일한 네이티브 Edit만 확인한다.
        tab=self.begin()
        no_caret=frame(field=EDIT)
        self.desktop.screenshot_png.return_value=base64.b64decode(no_caret["png"])
        with patch.object(checks,"settle_pointer",return_value="position"), \
             patch.object(checks,"confirm_pointer",return_value="position"):
            r=self.query(tab,frames=[no_caret,self.empty,self.empty,self.empty,self.exact,self.exact])
        self.assertEqual(r.json()["focus"],"native_edit_focus")
        self.assertIn(call("wine","/opt/kakao/kakao-accessibility.exe","focus_main_search","가","122,83,286,102",timeout=8,expected_xid=8),
                      self.commands.call_args_list)
        self.assertFalse(any(i.args[:2]==("xdotool","click") for i in self.commands.call_args_list))
        self.native_paste.assert_called_once()
        self.desktop.press.assert_not_called()

    def test_foreign_search_owner_does_not_bypass_with_native_or_keys(self):
        # 목적/방법: 정체를 증명 못한 오버레이는 클릭/네이티브 입력·붙여넣기 어느 것도 허용하지 않는다.
        tab=self.begin()
        no_caret=frame(field=EDIT)
        self.desktop.screenshot_png.return_value=base64.b64decode(no_caret["png"])
        with patch.object(checks,"settle_pointer",return_value="owner"), \
             patch.object(checks,"confirm_pointer",return_value="owner"), \
             patch("app.uia.ownership_probe.release_matching_clip",return_value=False) as release, \
             patch.object(self.worker,"_native_control") as native_focus:
            r=self.query(tab,frames=[no_caret])
        self.assertEqual(r.json()["detail"]["code"],"control_pointer_unverified")
        self.assertFalse(r.json()["detail"]["action_attempted"])
        self.desktop.press.assert_not_called()
        native_focus.assert_not_called()
        release.assert_called_once()

    def test_successful_tool_call_is_not_value_proof_and_no_request_replay(self):
        # 목적/방법: 붙여넣기 후 UIA 불일치면 티켓을 발급하지 않고 같은 요청 ID는 다시 실행하지 않는다.
        tab=self.begin()
        req=uuid4()
        wrong=frame(field=[*EDIT[:-1],48|1024],caret=True,ink=True)
        r=self.query(tab,req,frames=[self.empty,self.empty,self.empty,wrong])
        self.assertEqual(r.json()["detail"]["code"],"search_value_mismatch")
        self.assertTrue(r.json()["detail"]["action_attempted"])
        r=self.query(tab,req,frames=[])
        self.assertEqual(r.json()["detail"]["code"],"search_request_already_used")
        self.native_paste.assert_called_once()
        self.desktop.press.assert_not_called()

    def test_uia_without_exact_value_copies_actual_focused_text_not_staged_clipboard(self):
        # 목적/방법: UIA 값 미제공 때 실제 Edit 선택을 복사해 전체 일치 확인하며 Enter를 보내지 않는다.
        tab=self.begin()
        unknown=frame(field=[*EDIT[:-1],48],caret=True,ink=True)
        self.desktop.copy_selection.return_value="합성검색"
        r=self.query(tab,frames=[self.empty]*3+[unknown]*10)
        self.assertEqual(r.json().get("evidence"),"clipboard")
        self.assertEqual(r.json()["input_transport"],"native_clipboard")
        self.assertEqual(self.desktop.press.call_args_list,[call(x) for x in
                         ("Home","shift+End","Right")])

    def test_stale_order_unread_empty_duplicate_and_kind_are_distinct(self):
        # 목적/방법: 순서/두 프레임 검증, 동명이실, 표시 유형 미확인 및 빈 트리와 실제 0건을 분리한다.
        tab=self.begin()
        old=frame(field=EDIT,caret=True,results=[ALT])
        result=self.query(tab,frames=[old,old,old,self.exact,self.exact]).json()["query_ticket"]
        latest_field=[*EDIT[:-1],48|1024|16384]
        duplicate=frame(field=latest_field,caret=True,ink=True,results=[
            [21,82,184,304,70,*ROW[5:]],ROW])
        unknown=frame(field=latest_field,caret=True,ink=True,results=[ROW,ALT])
        empty=frame(field=latest_field,caret=True,ink=True)
        for captured,expected,extra in (
                (duplicate,"results_duplicate",{}),(unknown,"results_unconfirmed",{}),
                (self.exact,"result_kind_unconfirmed",{"expected_kind":"group"}),
                (empty,"results_unconfirmed",{}),(empty,"results_empty",{"has_empty":True})):
            self.snap.side_effect=[captured,captured]
            with patch.object(checks,"_has_empty_label",return_value=extra.pop("has_empty",False)):
                r=self.post("results",tab_ticket=tab,query_ticket=result,**extra)
            self.assertEqual(r.json()["state"],expected)
            if captured==duplicate:
                self.assertEqual(r.json()["exact_rows"],[1,2])
        self.snap.side_effect=[unknown,duplicate]
        self.assertEqual(self.post("results",tab_ticket=tab,query_ticket=result).json()["detail"]["code"],
                         "results_still_changing")
        self.snap.side_effect=[self.empty,self.empty]
        self.assertEqual(self.post("results",tab_ticket=tab,query_ticket=result).json()["detail"]["code"],
                         "search_query_changed")
        self.native_paste.assert_called_once()
        self.desktop.press.assert_not_called()

    def test_only_native_caret_pixels_can_differ_during_verification(self):
        # 목적/방법: 실제 Win32 커서 이외의 가는 문자 변화는 동일한 검색어로 오인하지 않는다.
        first=Image.new("RGB",(80,24),"white")
        caret=(9,1,9,19)
        second=first.copy()
        ImageDraw.Draw(second).rectangle(caret,fill="black")
        self.assertTrue(checks._matching_edit(first,second,caret,None))
        ImageDraw.Draw(second).rectangle((48,1,48,19),fill="black")
        self.assertFalse(checks._matching_edit(first,second,caret,None))

    def test_preinput_viewport_replay_never_counts_as_fresh(self):
        # 목적/방법: 새 입력이 맞더라도 목록이 이전 프레임과 동일하면 성공/0건으로 간주하지 않는다.
        tab=self.begin()
        old=frame(field=EDIT,caret=True,results=[ROW])
        result=self.query(tab,frames=[old,old,old,self.exact,self.exact]).json()["query_ticket"]
        self.snap.side_effect=[self.exact,self.exact]
        r=self.post("results",tab_ticket=tab,query_ticket=result)
        self.assertEqual(r.json()["detail"]["code"],"results_freshness_unverified")
