"""LIVE-03 checks through the production FastAPI route with a simulated Wine desktop."""
import base64
from io import BytesIO
from unittest import TestCase
from unittest.mock import Mock, call, patch
from uuid import uuid4

from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app import live_search_check as checks, main
from app.closed_room_target import Shell
from app.desktop_control import DesktopError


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


def frame(*,kind="chats",field=None,caret=False,results=(),ink=None):
    img=Image.new("RGB",(400,640),"white")
    draw=ImageDraw.Draw(img)
    draw.rectangle((88,38,110,55),fill="black")
    if field and ink:
        draw.rectangle((field[1]+9,field[2]+3,field[1]+45,field[2]+15),fill="black")
    for row in results:
        draw.rectangle((row[1]+70,row[2]+13,row[1]+105,row[2]+28),
                       fill="black" if row[10]&65536 else "gray")
    out=BytesIO()
    img.save(out,format="PNG")
    return {"bounds":list(GEO),"total":28,"rows":[TAB,HEADER,LIST,*([field] if field else []),*results],
            "png":base64.b64encode(out.getvalue()).decode(),"_native_geometry":GEO,"_native_shell":SHELL,
            "_test_kind":kind,**({"_native_search_caret":CARET} if caret else {})}


class LiveSearchTests(TestCase):
    def setUp(self):
        self.desktop=Mock()
        self.worker=checks.LiveSearchCheck(self.desktop)
        self.enterContext(patch.object(self.worker.native,"guard"))
        self.snap=self.enterContext(patch.object(checks.nav,"_observe"))
        self.enterContext(patch.object(checks,"shell_identity",return_value=SHELL))
        self.enterContext(patch.object(checks,"_geometry",return_value=GEO))
        self.commands=self.enterContext(patch.object(checks,"_run",return_value=b"8"))
        self.enterContext(patch.object(checks,"settle_pointer",return_value=None))
        self.enterContext(patch.object(checks,"confirm_pointer",return_value=None))
        self.enterContext(patch.object(checks.time,"sleep"))
        self.enterContext(patch.object(self.worker,"_view",side_effect=lambda f:f["_test_kind"]))
        self.enterContext(patch.object(checks,"temporary_clipboard"))
        self.enterContext(patch.object(main,"_live_search",self.worker))
        self.enterContext(patch.object(main,"authorize_viewer_session",side_effect=self.authorize))
        self.client=TestClient(main.app)
        self.empty=frame(field=EDIT,caret=True)
        self.exact=frame(field=[*EDIT[:-1],48|1024|16384],caret=True,results=[ROW],ink=True)

    @staticmethod
    def authorize(header):
        if header not in {"Bearer owner","Bearer second"}:
            raise HTTPException(401,detail={"code":"viewer_session_required"})

    def post(self,stage,auth="Bearer owner",**fields):
        return self.client.post(ROUTE,headers={"Authorization":auth or ""},json={"stage":stage,**fields})

    def begin(self):
        self.snap.side_effect=None
        self.snap.return_value=frame()
        r=self.post("tab")
        self.assertEqual(r.json()["state"],"already_on_chats")
        return r.json()["tab_ticket"]

    def query(self,tab,request=None,frames=None):
        self.snap.side_effect=(frames if frames is not None else
                               [self.empty,self.empty,self.empty,self.exact,self.exact])
        return self.post("query",tab_ticket=tab,query="합성검색",request_id=str(request or uuid4()))

    def test_real_route_three_independent_stages(self):
        # 목적/방법: 친구→채팅 전환은 클릭 한 번뿐이고, 검색 입력/결과가 뒤의 별도 요청에만 실행되는지 확인.
        before,after=frame(kind="friends"),frame()
        self.desktop.screenshot_png.return_value=base64.b64decode(before["png"])
        self.snap.side_effect=[before,after]
        tab=self.post("tab").json()
        self.assertEqual(tab["state"],"tab_verified")
        self.assertEqual((tab["before"],tab["after"]),("friends","chats"))
        self.assertEqual([i for i in self.commands.call_args_list if i.args[:2]==("xdotool","click")],
                         [call("xdotool","click","1",timeout=2)])
        self.desktop.press.assert_not_called()
        query=self.query(tab["tab_ticket"]).json()
        self.assertEqual(query["state"],"query_verified")
        self.assertEqual(query["evidence"],"uia_value")
        self.assertEqual(self.desktop.press.call_args_list,[call("ctrl+a"),call("ctrl+v")])
        n=self.commands.call_count
        self.snap.side_effect=[self.exact,self.exact]
        result=self.post("results",tab_ticket=tab["tab_ticket"],query_ticket=query["query_ticket"])
        self.assertEqual(result.json(),{"state":"results_exact","visible_rows":1,"exact_rows":[1],"client_size":[400,640]})
        self.assertEqual(self.commands.call_count,n)
        self.assertEqual(self.desktop.press.call_count,2)
        self.assertNotIn("합성검색",result.text)

    def test_stage1_has_independently_guarded_win32_transport(self):
        # 목적/방법: 물리 클릭 전에 소속을 확인하지 못하면 Warp/X 클릭을 재시도하지 않고 HWND 조작만 한 번 실행한다.
        before,after=frame(kind="friends"),frame()
        self.desktop.screenshot_png.return_value=base64.b64decode(before["png"])
        self.snap.side_effect=[before,after]
        with patch.object(checks,"settle_pointer",return_value="owner"):
            r=self.post("tab")
        self.assertEqual(r.json()["transport"],"native_chat_tab")
        self.assertEqual(self.commands.call_args_list[-1],
                         call("wine","/opt/kakao/kakao-accessibility.exe","click_main_chat_tab","가","6,82,62,138",timeout=8))
        self.assertFalse(any(i.args[:2]==("xdotool","click") for i in self.commands.call_args_list))
        self.desktop.press.assert_not_called()

    def test_stage1_stale_view_never_reclicks(self):
        # 목적/방법: 친구 화면이 클릭 후에도 남아도 전환 성공으로 오인하거나 재클릭하지 않는다.
        before=frame(kind="friends")
        self.desktop.screenshot_png.return_value=base64.b64decode(before["png"])
        self.snap.return_value=before
        r=self.post("tab")
        self.assertEqual(r.json()["detail"],{"code":"chat_view_unconfirmed_after_click","action_attempted":True})
        self.assertEqual([i for i in self.commands.call_args_list if i.args[:2]==("xdotool","click")],
                         [call("xdotool","click","1",timeout=2)])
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
        # 목적/방법: 제목에 겹친 가짜 Edit는 입력 대상이 아니며 Ctrl+F 후에도 그대로면 한 번만 실행한다.
        tab=self.begin()
        stale=frame(field=STALE_EDIT)
        r=self.query(tab,frames=[stale,stale,stale])
        self.assertEqual(r.json()["detail"],{"code":"search_edit_not_in_search_band",
                                             "action_attempted":True,"focus":"guarded_shortcut"})
        self.desktop.press.assert_called_once_with("ctrl+f")

    def test_native_focus_only_when_x_pointer_rejected_before_click(self):
        # 목적/방법: X11 소유 확인 실패 후 Wine의 동일 Edit만 겨냥하고, 실제 커서 검증 뒤 붙여넣는다.
        tab=self.begin()
        no_caret=frame(field=EDIT)
        self.desktop.screenshot_png.return_value=base64.b64decode(no_caret["png"])
        with patch.object(checks,"settle_pointer",return_value="owner"):
            r=self.query(tab,frames=[no_caret,self.empty,self.empty,self.empty,self.exact,self.exact])
        self.assertEqual(r.json()["focus"],"native_edit_focus")
        self.assertIn(call("wine","/opt/kakao/kakao-accessibility.exe","focus_main_search","가","122,83,286,102",timeout=8),
                      self.commands.call_args_list)
        self.assertFalse(any(i.args[:2]==("xdotool","click") for i in self.commands.call_args_list))
        self.assertEqual(self.desktop.press.call_args_list,[call("ctrl+a"),call("ctrl+v")])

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
        self.assertEqual(self.desktop.press.call_args_list,[call("ctrl+a"),call("ctrl+v")])

    def test_uia_without_exact_value_copies_actual_focused_text_not_staged_clipboard(self):
        # 목적/방법: UIA 값 미제공 때 실제 Edit 선택을 복사해 전체 일치 확인하며 Enter를 보내지 않는다.
        tab=self.begin()
        unknown=frame(field=[*EDIT[:-1],48],caret=True,ink=True)
        self.desktop.copy_selection.return_value="합성검색"
        r=self.query(tab,frames=[self.empty,self.empty,self.empty,*([unknown]*6)])
        self.assertEqual(r.json().get("evidence"),"focused_copy")
        self.assertEqual(self.desktop.press.call_args_list,[call(x) for x in
                         ("ctrl+a","ctrl+v","Home","shift+End","Right")])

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
        self.assertEqual(self.desktop.press.call_count,2)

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
