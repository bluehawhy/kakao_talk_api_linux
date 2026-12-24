"""Explicit-stage tests. No desktop, Wine, authentication server or real messages."""
from contextlib import nullcontext
import unittest
from unittest.mock import Mock, call, patch

from app import main
from app.handler import web_steps
from fastapi import HTTPException
from fastapi.testclient import TestClient
from app.handler.named_chat import NamedChatError
from app.handler.internal_room_target import RoomTargetError
from app.handler.internal_draft import Focus


class FlowTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(web_steps,"desktop_transaction",return_value=nullcontext()))
        self.auth=Mock()
        self.viewer="viewer-session-fixture"

    def test_login_separates_username_password_and_click(self):
        # 목적/방법: 아이디·비밀번호 입력 단계의 키 목록에 전송 또는 Enter가 없는지 검사한다.
        desktop=Mock()
        desktop.active_window.return_value={"id":12,"title":"카카오톡"}
        native=Mock(return_value=0)
        flow=web_steps.LoginSteps(lambda:desktop,native)
        user=flow.run("account",self.viewer,self.auth,account="a@example.invalid")
        self.assertEqual(user["state"],"account_entered")
        desktop.press.assert_not_called()
        native.assert_any_call("direct_login_account",value="a@example.invalid",expected_xid=12)
        native.assert_any_call("login_verify_account",account="a@example.invalid",expected_xid=12)
        pw=flow.run("password",self.viewer,self.auth,ticket=user["ticket"],password="b")
        self.assertEqual(pw["state"],"password_entered")
        self.assertNotIn("login_submit",[c.args[0] for c in native.call_args_list])
        self.assertNotIn("a@example.invalid",repr(flow.slot.current))
        desktop.set_clipboard.assert_not_called()
        native.assert_any_call("direct_login_password",value="b",expected_xid=12)
        native.side_effect=lambda mode,**kw:53 if mode=="login_status" else 0
        self.assertEqual(flow.run("submit",self.viewer,self.auth,ticket=pw["ticket"],account="a@example.invalid")["state"],"credentials_rejected")
        self.assertEqual([c.args[0] for c in native.call_args_list].count("login_submit"),1)
        with self.assertRaisesRegex(NamedChatError,"stage_expired_or_changed"):
            flow.run("submit",self.viewer,self.auth,ticket=pw["ticket"],account="a@example.invalid")

    def test_login_window_switch_or_foreign_session_stops_before_paste(self):
        # 목적/방법: 다른 뷰어 또는 다른 창에서 같은 티켓으로 비밀번호를 입력하지 못한다.
        desktop=Mock()
        desktop.active_window.return_value={"id":12,"title":"카카오톡"}
        native=Mock(return_value=0)
        flow=web_steps.LoginSteps(lambda:desktop,native)
        t=flow.run("account",self.viewer,self.auth,account="a@example.invalid")["ticket"]
        desktop.set_clipboard.reset_mock()
        with self.assertRaisesRegex(NamedChatError,"stage_expired_or_changed"):
            flow.run("password","different-viewer",self.auth,ticket=t,password="b")
        desktop.active_window.return_value={"id":13,"title":"카카오톡"}
        with self.assertRaisesRegex(NamedChatError,"stage_expired_or_changed"):
            flow.run("password",self.viewer,self.auth,ticket=t,password="b")
        desktop.set_clipboard.assert_not_called()

    def test_login_read_recovery_max_three_same_xid_no_focus_retry(self):
        desktop=Mock()
        desktop.active_window.return_value={"id":12,"title":"카카오톡"}
        native=Mock(side_effect=[50,50,50])
        flow=web_steps.LoginSteps(lambda:desktop,native)
        with patch.object(web_steps,"resize_unavailable_login_form",return_value=True) as resize:
            with self.assertRaisesRegex(NamedChatError,"kakao_login_fields_not_detected"):
                flow.run("account",self.viewer,self.auth,account="a@example.invalid")
            self.assertEqual(resize.call_count,2)
        self.assertEqual(native.call_args_list,[call("login_fields",account=None,expected_xid=12)]*3)
        desktop.press.assert_not_called()
        desktop.set_clipboard.assert_not_called()
        native.side_effect=[0,50]
        native.reset_mock()
        with patch.object(web_steps,"resize_unavailable_login_form") as resize:
            with self.assertRaisesRegex(NamedChatError,"kakao_login_focus_unverified"):
                flow.run("account",self.viewer,self.auth,account="a@example.invalid")
            resize.assert_not_called()
        self.assertEqual([c.args[0] for c in native.call_args_list],["login_fields","login_account"])
        desktop.press.assert_not_called()

    def test_direct_login_uncertain_write_does_not_retry_or_issue_ticket(self):
        desktop=Mock()
        desktop.active_window.return_value={"id":12,"title":"카카오톡"}
        native=Mock(side_effect=lambda mode,**kw:97 if mode=="direct_login_account" else 0)
        flow=web_steps.LoginSteps(lambda:desktop,native)
        with self.assertRaisesRegex(NamedChatError,"kakao_login_input_failed"):
            flow.run("account",self.viewer,self.auth,account="a@example.invalid")
        self.assertEqual([c.args[0] for c in native.call_args_list].count("direct_login_account"),1)
        self.assertNotIn("login_submit",[c.args[0] for c in native.call_args_list])
        self.assertIsNone(flow.slot.current)
        desktop.set_clipboard.assert_not_called()
        desktop.press.assert_not_called()

    def test_expired_ticket_is_not_usable(self):
        # 목적/방법: TTL 만료 이후에는 같은 세션도 이전 단계의 작업을 재개하지 못한다.
        clock=Mock(return_value=8)
        slot=web_steps.StageSlot(clock)
        t=slot.issue(self.viewer,"draft","fixture")
        clock.return_value=200
        with self.assertRaisesRegex(NamedChatError,"stage_expired_or_changed"):
            slot.read(self.viewer,t,{"draft"},consume=True)

    def test_chat_open_read_draft_and_send_are_independent(self):
        # 목적/방법: 열기와 읽기 준비는 입력하지 않고, 입력은 보내지 않으며, 명시적 전송만 한 번 예약한다.
        service=Mock()
        focus=Mock()
        service._fingerprint.return_value="fixture-digest"
        existing=Mock(side_effect=RoomTargetError("room_not_found"))
        service.hybrid.open_uia.return_value=focus
        flow=web_steps.ChatSteps(service,open_existing=existing)
        t=flow.open(self.viewer,"테스트 방",False,self.auth)["ticket"]
        self.assertEqual(flow.read_context(self.viewer,t,self.auth),("테스트 방",focus))
        service.hybrid.paste_accessibility.assert_not_called()
        service.hybrid.send_accessibility.assert_not_called()
        d=flow.draft(self.viewer,t,"request","가짜 문구",self.auth)
        service.hybrid.send_accessibility.assert_not_called()
        self.assertNotIn("가짜 문구",repr(flow.slot.current))
        service.hybrid.send_accessibility.side_effect=lambda *args,**kw:kw["before_dispatch"]()
        self.assertEqual(flow.send(self.viewer,d["ticket"],"request","가짜 문구",self.auth)["state"],"dispatched_unconfirmed")
        service.hybrid.send_accessibility.assert_called_once()
        self.assertEqual(service.ledger.change.call_args_list,[call("request","prepared","dispatching"),call("request","dispatching","dispatched_unconfirmed")])

    def test_chat_changed_draft_is_never_sent(self):
        # 목적/방법: 초안 작성 이후 다른 문자열로 전송 요청하면 기존 티켓이 차단된다.
        service=Mock()
        service._fingerprint.side_effect=lambda room,text:text.encode().hex()
        flow=web_steps.ChatSteps(service,open_existing=Mock())
        t=flow.open(self.viewer,"테스트 방",False,self.auth)["ticket"]
        d=flow.draft(self.viewer,t,"request","original",self.auth)
        with self.assertRaisesRegex(NamedChatError,"stage_expired_or_changed"):
            flow.send(self.viewer,d["ticket"],"request","different",self.auth)
        service.hybrid.send_accessibility.assert_not_called()

    def test_http_login_stage_has_explicit_payloads_and_authorization(self):
        # 목적/방법: 인증 없이 조작할 수 없고, 아이디 단계에 비밀번호를 섞을 수 없다.
        client=TestClient(main.app)
        path="/v1/session/login/step"
        as_user={"Authorization":"Bearer fixture"}
        def auth(value):
            if value!="Bearer fixture":raise HTTPException(401)
        with patch.object(main,"authorize_viewer_session",side_effect=auth), patch.object(main._login_steps,"run") as f:
            self.assertEqual(client.post(path,json={"action":"account","username":"a@example.invalid"}).status_code,401)
            self.assertEqual(client.post(path,json={"action":"account","username":"a@example.invalid","password":"b"},headers=as_user).status_code,422)
            f.assert_not_called()

    def test_login_validation_never_echoes_credentials(self):
        # 목적/방법: 유효하지 않은 입력에도 FastAPI 기본 응답으로 비밀번호가 반사되지 않는다.
        client=TestClient(main.app)
        sentinel="secret-fixture-"+("x"*300)
        result=client.post("/v1/session/login/step",json={"action":"password","password":sentinel})
        self.assertEqual(result.status_code,422)
        self.assertNotIn(sentinel,result.text)

    def test_legacy_history_ocr_is_blocked_before_any_chat_or_archive_action(self):
        # OCR 기반 저장 경로는 명시적으로 요청해도 자동화에서 중단한다.
        client=TestClient(main.app)
        path="/v1/desktop/chat-send/step"
        token={"Authorization":"Bearer fixture"}
        native_focus=Mock()
        request_id="a7ce1884-351b-45ba-a884-d28668e7542f"
        cmd={"action":"read","ticket":"room-stage-ticket-fixture","request_id":request_id}
        with patch.object(main,"authorize_viewer_session"), \
             patch.object(main._chat_steps,"read_context",return_value=("테스트 방",native_focus)) as bound, \
             patch.object(main._message_history.archive,"start",return_value=("running",True)) as start, \
             patch.object(main._message_history,"sync") as reader:
            self.assertEqual(client.post(path,json=cmd,headers=token).status_code,422)
            bound.assert_not_called();reader.assert_not_called()
            response=client.post(path,json={**cmd,"confirm_read":True},headers=token)
            self.assertEqual(response.status_code,409)
            self.assertIn("uia_only_ocr_disabled",response.text)
            bound.assert_not_called();reader.assert_not_called();start.assert_not_called()

    def test_attach_binds_already_open_chat_without_navigating(self):
        # 목적/방법: 직접 열어 둔 채팅창을 연결할 때 검색·열기·전송이 없고 같은 포커스만 반환한다.
        service=Mock()
        focus=Focus(17,17,"직접 연 방",4,"start")
        opener=Mock()
        flow=web_steps.ChatSteps(service,open_existing=opener)
        with patch.object(web_steps,"current_focus",return_value=focus):
            result=flow.attach(self.viewer,False,self.auth)
        self.assertEqual(result["room_name"],"직접 연 방")
        self.assertEqual(flow.read_context(self.viewer,result["ticket"],self.auth),("직접 연 방",focus))
        opener.assert_not_called()
        service.hybrid.open_uia.assert_not_called()
        service.hybrid.send_accessibility.assert_not_called()

    def test_read_uses_open_room_even_with_draft_and_send_rebinds_same_room(self):
        # 목적/방법: 입력 후에도 읽기는 같은 방만 확인하고, 전송 후 다시 열지 않고 이어서 쓸 수 있다.
        service=Mock()
        service._fingerprint.return_value="fingerprint"
        focus=Mock()
        flow=web_steps.ChatSteps(service,open_existing=Mock(return_value=focus))
        opened=flow.open(self.viewer,"테스트 방",False,self.auth)["ticket"]
        draft=flow.draft(self.viewer,opened,"request","초안",self.auth)
        self.assertEqual(flow.read_context(self.viewer,draft["ticket"],self.auth),("테스트 방",focus))
        service.hybrid.send_accessibility.side_effect=lambda *a,**k:k["before_dispatch"]()
        sent=flow.send(self.viewer,draft["ticket"],"request","초안",self.auth)
        self.assertEqual(sent["room_name"],"테스트 방")
        self.assertEqual(flow.read_context(self.viewer,sent["room_ticket"],self.auth),("테스트 방",focus))
        flow.open_existing.assert_called_once()

    def test_archive_endpoint_rejects_supplied_room_name(self):
        # 목적/방법: 저장 결과를 읽는 요청에 이름을 끼워 넣어 다른 방을 조회할 수 없다.
        client=TestClient(main.app)
        with patch.object(main,"authorize_viewer_session"), \
             patch.object(main._chat_steps,"read_context",return_value=("확인한 방",Mock())) as ctx, \
             patch.object(main._message_history.archive,"latest",return_value=[]) as archive:
            path="/v1/desktop/chat-send/step"
            headers={"Authorization":"Bearer fixture"}
            data={"action":"archive","ticket":"room-stage-ticket-fixture"}
            self.assertEqual(client.post(path,json={**data,"name":"다른 방"},headers=headers).status_code,422)
            ctx.assert_not_called()
            self.assertEqual(client.post(path,json=data,headers=headers).status_code,200)
            archive.assert_called_once_with("확인한 방",10)
