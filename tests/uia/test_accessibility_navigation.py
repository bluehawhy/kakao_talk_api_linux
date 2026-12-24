"""Synthetic UIA selection and existing server input; no real desktop clicks."""
import base64
from contextlib import nullcontext
from io import BytesIO
import unittest
from unittest.mock import ANY,Mock,patch
from PIL import Image
from fastapi import HTTPException
from fastapi.testclient import TestClient
from app.uia import accessibility_navigation as nav
from app import main
from app.handler.closed_room_target import Shell
from app.desktop.desktop_control import DesktopError


def png():
    out=BytesIO()
    Image.new("RGB",(400,640),"red").save(out,format="PNG")
    return out.getvalue()


class NavigationTests(unittest.TestCase):
    def setUp(self):
        self.shell=Shell(10,20,"5","카카오톡",400,640)
        self.tab=[4,6,82,56,56,50019,0,1,1,0,48]
        self.header=[10,68,26,182,44,50018,0,1,1,0,48]
        self.before={"bounds":[0,0,400,640],"total":58,"rows":[self.tab],"png":base64.b64encode(png()).decode()}
        self.after={**self.before,"rows":[self.tab,self.header]}
        self.control=Mock()
        self.control.click_positioned.side_effect=lambda *,guard:guard()
        self.settle=self.enterContext(patch.object(nav,"settle_pointer",return_value=None))
        self.confirm=self.enterContext(patch.object(nav,"confirm_pointer",return_value=None))
        self.control.screenshot_png.return_value=png()
        self.enterContext(patch.object(nav,"desktop_transaction",return_value=nullcontext()))
        self.enterContext(patch.object(nav,"_run",return_value=b"10"))
        self.enterContext(patch.object(nav,"shell_identity",return_value=self.shell))
        self.enterContext(patch.object(nav,"_geometry",return_value=(0,0,400,640)))
        self.enterContext(patch.object(nav.time,"sleep"))
        self.render=self.enterContext(patch.object(nav,"visually_chat",return_value=True))
        self.maximize=self.enterContext(patch.object(nav.window_maximize,"repaint_shortcut"))

    def test_fresh_label_and_role_select_dynamic_center(self):
        # 목적/방법: 번호에 의존하지 않고 정확한 탭 역할·이름·소유 창 위치를 선택해 기존 클릭 한 번 실행.
        with patch.object(nav,"inspect",side_effect=[self.before,self.after]):
            result=nav.navigate("chat_tab",Mock(),self.control)
        self.assertEqual(result["state"],"navigation_verified")
        self.control.click_positioned.assert_called_once_with(guard=ANY)
        self.settle.assert_called_once_with((34,110),10,move=ANY,observe=ANY)
        self.control.click.assert_not_called()
        self.control.press.assert_not_called()

    def test_unconfirmed_after_click_never_repeats(self):
        # 목적/방법: 화면 변화가 확인되지 않으면 재시도나 전송을 하지 않는다.
        with patch.object(nav,"inspect",side_effect=[self.before,self.before]):
            result=nav.navigate("chat_tab",Mock(),self.control)
        self.assertEqual(result["state"],"navigation_unconfirmed")
        self.control.click_positioned.assert_called_once()
        self.control.press.assert_not_called()

    def test_confirmed_opposite_chat_retry_with_fresh_named_target(self):
        # 목적/방법: 서버의 공통 채팅 탭 경로도 확정된 Friends readback과
        # 현재 동일한 named rail, geometry가 있어야 한 번 더 클릭한다.
        named={**self.before,"name_scope":"signed_in_main","_native_shell":self.shell,
               "_native_geometry":(0,0,400,640),"rows":[self.tab,[3,6,22,56,56,50019,0,1,3,0,48]],
               "names":[{"id":4,"name":"채팅","status":"read","source":"uia_current_name"},
                        {"id":3,"name":"친구","status":"read","source":"uia_current_name"}],
               "actionable":[{"id":4,"kind":"chats_tab"},{"id":3,"kind":"friends_tab"}]}
        with patch.object(nav,"inspect",side_effect=[self.before,self.before,named,self.after]), \
             patch.object(nav,"public_tab_view",side_effect=["friends","friends"]), \
             patch.object(nav,"park_from_rail",return_value=None):
            result=nav.navigate("chat_tab",Mock(),self.control)
        self.assertEqual(result["state"],"navigation_verified")
        self.assertEqual(result["attempt_count"],2)
        self.assertEqual(self.control.click_positioned.call_count,2)

    def test_late_target_at_fresh_retry_snapshot_does_not_click(self):
        named={**self.before,"name_scope":"signed_in_main","_native_shell":self.shell,
               "_native_geometry":(0,0,400,640),"rows":[self.tab,[3,6,22,56,56,50019,0,1,3,0,48]],
               "names":[{"id":4,"name":"채팅","status":"read","source":"uia_current_name"},
                        {"id":3,"name":"친구","status":"read","source":"uia_current_name"}],
               "actionable":[{"id":4,"kind":"chats_tab"},{"id":3,"kind":"friends_tab"}]}
        with patch.object(nav,"inspect",side_effect=[self.before,self.before,named]), \
             patch.object(nav,"public_tab_view",side_effect=["friends","chats"]), \
             patch.object(nav,"park_from_rail",return_value=None):
            result=nav.navigate("chat_tab",Mock(),self.control)
        self.assertEqual(result["state"],"navigation_verified")
        self.assertEqual(result["attempt_count"],1)
        self.control.click_positioned.assert_called_once()

    def test_clip_recovery_rechecks_pointer_and_frame_before_click(self):
        # 목적/방법: 복구가 성공해도 포인터 재검증에서 가려지면 클릭/완료 콜백이 없다.
        self.settle.return_value="owner"
        self.confirm.return_value="owner"
        mark=Mock()
        with patch.object(nav,"inspect",return_value=self.before), \
             patch("app.uia.ownership_probe.release_matching_clip",return_value=True) as recover:
            with self.assertRaisesRegex(DesktopError,"navigation_pointer_unverified"):
                nav.navigate("chat_tab",Mock(),self.control,dispatch_started=mark)
        recover.assert_called_once()
        self.control.click_positioned.assert_not_called()
        mark.assert_not_called()

    def test_final_transport_guard_rejects_a_late_pointer_change(self):
        # 목적/방법: 이동/복구 완료 직후 경로가 맞아도 실제 전송 직전
        # 다른 창으로 바뀌면 클릭 신호와 dispatch 콜백을 발행하지 않는다.
        self.confirm.side_effect=[None,"owner"]
        mark=Mock()
        dispatched=Mock()
        def transport(*,guard):
            guard()
            dispatched()
        self.control.click_positioned.side_effect=transport
        with patch.object(nav,"inspect",return_value=self.before):
            result=nav.navigate("chat_tab",Mock(),self.control,dispatch_started=mark)
        self.assertEqual(result["state"],"navigation_unconfirmed")
        self.control.click_positioned.assert_called_once()
        dispatched.assert_not_called()
        mark.assert_not_called()

    def test_ambiguous_or_foreign_hit_rejected(self):
        # 목적/방법: 동명이거나 Win32 소유 창 증거가 없으면 입력 금지.
        duplicate=[5,*self.tab[1:]]
        for rows in [[self.tab,duplicate],[[*self.tab[:-1],16]],[[*self.tab[:-1],49]]]:
            with patch.object(nav,"inspect",return_value={**self.before,"rows":rows}):
                with self.assertRaisesRegex(DesktopError,"target_unverified"):
                    nav.navigate("chat_tab",Mock(),self.control)
        self.control.click.assert_not_called()

    def test_already_at_chat_has_no_side_effect(self):
        # 목적/방법: 채팅 헤더가 이미 확인되면 재클릭하지 않는다.
        with patch.object(nav,"inspect",return_value=self.after):
            self.assertEqual(nav.navigate("chat_tab",Mock(),self.control)["state"],"already_verified")
        self.control.click.assert_not_called()
        self.maximize.assert_not_called()

    def test_logical_chat_stale_render_recovers_once_no_second_click(self):
        # 목적/방법: UIA는 채팅인데 그려진 화면이 친구면 크기 변경 없이 다시 확인한다.
        self.render.side_effect=[False,True]
        with patch.object(nav,"inspect",side_effect=[self.before,self.after,self.after]),patch.object(nav,"AutoSelfRoom") as room:
            result=nav.navigate("chat_tab",Mock(),self.control)
        self.assertEqual(result["state"],"navigation_verified")
        room.return_value.repaint.assert_not_called()
        self.maximize.assert_not_called()
        self.control.click_positioned.assert_called_once()

    def test_stale_render_after_maximize_stops_without_search_or_repeat(self):
        # 목적/방법: 갱신 후에도 UIA와 화면 불일치하면 후속 입력을 하지 않는다.
        self.render.return_value=False
        with patch.object(nav,"inspect",side_effect=[self.after,self.after]),patch.object(nav,"AutoSelfRoom") as room:
            result=nav.navigate("search_button",Mock(),self.control)
        self.assertEqual(result["state"],"render_unconfirmed")
        room.return_value.repaint.assert_not_called()
        self.maximize.assert_not_called()
        self.control.click.assert_not_called()

    def test_changed_frame_blocks_click(self):
        # 목적/방법: 진단 결과와 실제 클릭 직전 픽셀이 다르면 중단.
        changed=BytesIO()
        Image.new("RGB",(400,640),"blue").save(changed,format="PNG")
        self.control.screenshot_png.return_value=changed.getvalue()
        with patch.object(nav,"inspect",return_value=self.before):
            with self.assertRaisesRegex(DesktopError,"frame_changed"):
                nav.navigate("chat_tab",Mock(),self.control)
        self.control.click.assert_not_called()

    def test_search_requires_confirmed_chat_header(self):
        # 목적/방법: 친구 탭 등의 검색 버튼은 채팅 검색으로 취급하지 않는다.
        with patch.object(nav,"inspect",return_value=self.before):
            with self.assertRaisesRegex(DesktopError,"chat_view_unverified"):
                nav.navigate("search_button",Mock(),self.control)
        self.control.click.assert_not_called()

    def test_toolbar_group_and_visual_icon_selects_first_accessible_button(self):
        # 목적/방법: 이름 없는 버튼 세 개의 접근성 역할·순서와 기존 아이콘 검증을 결합한다.
        buttons=[[13,280,32,32,32,50000,0,1,3,0,48],
                 [14,316,32,32,32,50000,0,1,3,0,48],
                 [15,352,32,32,32,50000,0,1,3,0,48]]
        data={**self.after,"rows":[*self.after["rows"],*buttons]}
        with patch.object(nav,"_visual_search",return_value=True):
            self.assertEqual(nav.target(data,"search_button"),buttons[0])
            with self.assertRaisesRegex(DesktopError,"target_unverified"):
                nav.target({**data,"rows":data["rows"][:-1]},"search_button")
        with patch.object(nav,"_visual_search",return_value=False):
            with self.assertRaisesRegex(DesktopError,"target_unverified"):
                nav.target(data,"search_button")

    def test_self_query_uses_only_configured_name_and_existing_input(self):
        # 목적/방법: UIA Edit 가운데를 기존 검색 입력에 넘기고 원문 확인 후 종료한다.
        edit=[22,115,80,140,25,50004,0,1,3,0,48]
        data={**self.after,"rows":[*self.after["rows"],edit]}
        name="ㅁㅅㅋㅋ"
        with patch.dict("os.environ",{"KAKAO_WEB_AUTO_SELF_CHAT_NAME":name}),patch.object(nav,"inspect",return_value=data),patch.object(nav,"visually_empty_search",return_value=True),patch.object(nav.NativeSearch,"enter_query") as enter:
            result=nav.navigate("query_self",Mock(),self.control)
        self.assertEqual(result["state"],"query_verified")
        enter.assert_called_once_with(self.shell,(185,92),name,force_clipboard=True,pointer_guard=ANY)
        self.control.press.assert_not_called()

    def test_empty_value_guard_never_overrides_nonempty_edit(self):
        # 목적/방법: UIA의 비어 있음 증거를 활용하며 실제 입력값 있음이면 OCR로 우회하지 않는다.
        edit=[22,115,80,140,25,50004,0,1,0,0,48|512]
        data={**self.after,"rows":[*self.after["rows"],edit]}
        self.assertTrue(nav.visually_empty_search(data))
        edit[-1]=48|1024
        self.assertFalse(nav.visually_empty_search(data))
        edit[-1]=48
        with patch.object(nav.AutoSelfRoom,"_search_label",return_value=("채팅방참여자검색",None)):
            self.assertTrue(nav.visually_empty_search(data))

    def test_visual_ticket_bound_to_session_field_and_single_use(self):
        # 목적/방법: 운영자 시각 확인 토큰은 같은 세션·입력칸·픽셀에서 단 한 번만 사용 가능.
        edit=[22,115,80,140,25,50004,0,1,0,0,48]
        data={**self.after,"rows":[*self.after["rows"],edit]}
        token=nav.issue_visual_ticket(data,"Bearer A")
        self.assertTrue(token)
        self.assertFalse(nav.consume_visual_ticket(token,"Bearer B",data,edit,self.shell))
        self.assertFalse(nav.consume_visual_ticket(token,"Bearer A",data,edit,self.shell))
        token=nav.issue_visual_ticket(data,"Bearer A")
        self.assertTrue(nav.consume_visual_ticket(token,"Bearer A",data,edit,self.shell))
        self.assertFalse(nav.consume_visual_ticket(token,"Bearer A",data,edit,self.shell))
        token=nav.issue_visual_ticket(data,"Bearer A")
        changed=BytesIO()
        Image.new("RGB",(400,640),"blue").save(changed,format="PNG")
        self.assertFalse(nav.consume_visual_ticket(token,"Bearer A",{**data,"png":base64.b64encode(changed.getvalue()).decode()},edit,self.shell))

    def test_visual_proof_does_not_allow_nonempty_value(self):
        # 목적/방법: 실제 값 있음이 제공되면 시각 승인 토큰 자체를 발급하지 않는다.
        edit=[22,115,80,140,25,50004,0,1,0,0,48|1024]
        data={**self.after,"rows":[*self.after["rows"],edit]}
        self.assertIsNone(nav.issue_visual_ticket(data,"Bearer A"))

    def test_auth_and_no_arbitrary_clicks(self):
        # 목적/방법: 실제 HTTP 경로에 인증, 고정 동작 열거, 임의 좌표 거부 적용.
        client=TestClient(main.app)
        path="/v1/desktop/chat-send/navigation"
        def auth(value):
            if value!="Bearer valid":
                raise HTTPException(401)
        with patch.object(main,"authorize_viewer_session",side_effect=auth),patch.object(nav,"navigate_uia",return_value={"state":"navigation_verified","action":"chat_tab"}) as call:
            self.assertEqual(client.post(path,json={"action":"chat_tab"}).status_code,401)
            headers={"Authorization":"Bearer valid"}
            for body in [{"action":"chat_tab","x":1},{"action":"send"}]:
                self.assertEqual(client.post(path,headers=headers,json=body).status_code,422)
            call.assert_not_called()
            self.assertEqual(client.post(path,headers=headers,json={"action":"chat_tab"}).status_code,200)
            call.assert_called_once()

    def test_scaled_window_uses_actual_header_search_and_list_regions(self):
        # 목적: 창 이동 및 가로/세로 크기 변경은 상대 요소의 의미와 소유권을 유지해야 한다.
        # 방법: 408x674와 더 넓은 580x790에 고정폭 사이드바와 내려간 검색 UIA 행을 제공.
        from app.handler.hybrid_room import candidate_result_rows
        for width,height in ((408,674),(580,790)):
            header=[1,68,30,182,48,50018,0,1,1,0,48]
            edit=[2,124,106,width-200,25,50004,0,1,0,0,48]
            candidate=[3,82,145,width-96,70,50007,0,1,5,0,48|8192]
            data={"bounds":[0,0,width,height],"rows":[header,edit,candidate]}
            self.assertTrue(nav._header(data))
            self.assertEqual(nav.target(data,"query_self"),edit)
            self.assertEqual(candidate_result_rows(data),[candidate])

    def test_wide_toolbar_proof_uses_verified_button_not_old_width_fraction(self):
        from io import BytesIO
        from PIL import Image, ImageDraw
        img=Image.new("RGB",(1280,800),"white")
        draw=ImageDraw.Draw(img)
        draw.ellipse((1171,40,1184,53),outline="black",width=2)
        draw.line((1181,50,1187,56),fill="black",width=2)
        stream=BytesIO()
        img.save(stream,"PNG")
        data={"bounds":[0,0,1280,800],"png":base64.b64encode(stream.getvalue()).decode(),"rows":[]}
        row=[1,1163,32,32,32,50000,1,1,0,1,48]
        self.assertTrue(nav._visual_search(data,row))
        self.assertFalse(nav._visual_search(data,[1,970,*row[2:]]))

    def test_room_filter_must_be_below_current_owned_chats_title(self):
        # 목적/방법: Wine이 제목과 겹치는 Edit도 노출할 때 제목 아래의 검색칸만 허용한다.
        # 창의 원점·제목 높이를 바꾸어 y 절대값에 의존하지 않는지 확인한다.
        for origin,dy in (((0,0),0),((240,80),14)):
            title=[11,88,36+dy,50,25,50019,0,1,1,0,48]
            transient=[9,102,33+dy,219,19,50004,0,1,0,0,48]
            field=[16,122,83+dy,1044,19,50004,0,1,0,0,48]
            d={"bounds":[*origin,1280,800],"rows":[title,transient,field]}
            self.assertEqual(nav._search_edits(d),[field])
            self.assertFalse(nav._search_edit({**d,"rows":[title,transient]}))
