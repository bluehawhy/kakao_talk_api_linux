from contextlib import nullcontext
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi.testclient import TestClient
from app.selftest import api_self_chat_check as run
from app import gateway, main
from app.handler.closed_room_target import ClosedRoomError
from app.handler.internal_draft import Focus
from app.handler.internal_room_target import RoomTargetError


class ApiSelfChatCheckTests(unittest.TestCase):
    name = "합성 검수방"

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.ledger = run.StatusLedger(Path(folder.name) / "check.sqlite3")
        self.launcher = Mock()
        self.launcher.open.return_value = Focus(8, 8, self.name, 11, "20")
        self.check = run.ApiSelfChatCheck(self.ledger, self.launcher)
        for change in (
            patch.dict("os.environ", {"KAKAO_API_SELF_CHAT_NAME":self.name, "KAKAO_CONTROL_TOKEN":"synthetic-not-a-secret"}),
            patch.object(run, "desktop_transaction", return_value=nullcontext()),
            patch.object(run, "_validate_name"),
            patch.object(run, "_unique_candidate", side_effect=RoomTargetError("room_not_found")),
            patch.object(run, "assert_unique_room"),
            patch.object(run, "paste_draft"),
            patch.object(run, "verify_test_draft"),
        ):
            change.start()
            self.addCleanup(change.stop)

    def test_api_only_open_prepare_dispatch_and_restart_replay(self):
        # 목적: 한 요청은 등록 검색 → 정확한 고정 초안 → 1회 전송을 수행.
        # 방법: 합성 창으로 실행한 뒤 DB를 다시 열어 같은 요청이 재전송되지 않음을 확인.
        req = str(uuid4())
        auth = Mock()
        def dispatch(**kwargs):
            kwargs["before_dispatch"]()
            self.assertEqual(self.ledger.read(req)[1], "dispatching")
        with patch.object(run, "send_confirmed_draft", side_effect=dispatch) as send:
            self.assertEqual(self.check.run(req, auth), {"state":"dispatched_unconfirmed","delivery_verified":False})
            restarted = run.ApiSelfChatCheck(run.StatusLedger(self.ledger.path), self.launcher)
            self.assertEqual(restarted.run(req, auth)["state"], "dispatched_unconfirmed")
            send.assert_called_once()
        self.launcher.open.assert_called_once_with(self.name,authorize=auth)
        run.paste_draft.assert_called_once_with(run.TEST_MESSAGE,window_id=8,expected_title=self.name)
        self.assertEqual(self.ledger.latest()["state"],"dispatched_unconfirmed")

    def test_search_block_does_not_input_or_send(self):
        # 목적: 검증된 검색 등록이 없으면 우회하지 않고 전송 차단.
        # 방법: 검색 실패를 주입하고 초안이나 전송이 호출되지 않는지 검증.
        self.launcher.open.side_effect=ClosedRoomError("closed_room_not_enrolled")
        with patch.object(run,"send_confirmed_draft") as send:
            with self.assertRaisesRegex(ClosedRoomError,"closed_room_not_enrolled"):
                self.check.run(str(uuid4()),Mock())
            send.assert_not_called()
        run.paste_draft.assert_not_called()
        self.assertEqual(self.ledger.latest()["state"],"blocked")

    def test_api_loopback_and_public_read_only_status(self):
        # 목적: 공개 게이트웨이에서 실행을 차단하고 상태 조회만 허용.
        # 방법: 비루프백과 루프백 요청, 인증 조회, 공개 실행 경로를 HTTP 수준에서 대조.
        route="/internal/v1/self-chat/run"
        req={"request_id":str(uuid4())}
        with patch.object(main,"_api_self_chat_check",self.check), patch.object(main,"authorize_viewer_session"), patch.object(
                run,"send_confirmed_draft",side_effect=lambda **kw: kw["before_dispatch"]()):
            self.assertEqual(TestClient(main.app).post(route,json=req).status_code,404)
            self.assertEqual(TestClient(gateway.app).post(route,json=req).status_code,404)
            local=TestClient(main.app,client=("127.0.0.1",60123))
            self.assertEqual(local.post(route,json=req).status_code,401)
            self.assertEqual(local.post(route,json=req,headers={"Authorization":"Bearer synthetic-not-a-secret"}).status_code,202)
            public="/v1/desktop/api-self-test/status"
            answer=TestClient(main.app).get(public)
            self.assertEqual(answer.json(),{"state":"dispatched_unconfirmed","delivery_verified":False,"readiness":"anchors_unconfirmed"})
            self.assertEqual(answer.headers["cache-control"],"no-store")
            self.assertEqual(TestClient(main.app).post(public,json=req).status_code,405)

    def test_each_internal_phase_is_separate_and_only_last_sends_and_closes(self):
        # 목적: 검색과 방 열기 및 전송을 서로 분리하고 앞 단계에 전송 부작용이 없도록 검증.
        # 방법: 네 단계를 같은 요청 ID로 순차 호출하고 조기 전송, 최종 순서, 재호출을 확인.
        req=str(uuid4())
        self.launcher.select_chat.return_value=self.launcher.open.return_value
        def send_once(**kwargs):
            kwargs["before_dispatch"]()
        with patch.object(run,"send_confirmed_draft",side_effect=send_once) as send, patch.object(
                self.check,"_close_exact_window",return_value=True) as close:
            auth=Mock()
            with self.assertRaisesRegex(run.NamedChatError,"phase_out_of_order"):
                self.check.step(req,"send-and-close",auth)
            self.assertEqual(self.check.step(req,"chat-tab",auth)["state"],"chat_tab_verified")
            self.launcher.search_chat.assert_not_called()
            self.assertEqual(self.check.step(req,"search",auth)["state"],"result_verified")
            self.launcher.select_chat.assert_not_called()
            self.assertEqual(self.check.step(req,"select-room",auth)["state"],"room_open_verified")
            send.assert_not_called()
            close.assert_not_called()
            outcome=self.check.step(req,"send-and-close",auth)
            self.assertTrue(outcome["closed"])
            self.assertFalse(outcome["delivery_verified"])
            self.check.step(req,"send-and-close",auth)
            send.assert_called_once()
            close.assert_called_once()
        self.assertEqual(self.ledger.latest()["outcome"],"window_closed")

    def test_failed_search_never_selects_sends_or_closes(self):
        # 목적: 검색어 확인 실패는 오류 단계로 남기고 이후 동작을 실행하지 않음.
        # 방법: 검색에 실제 불일치 오류를 공급해 결과와 후속 API를 확인.
        req=str(uuid4())
        self.launcher.search_chat.side_effect=ClosedRoomError("search_text_unverified")
        with patch.object(run,"send_confirmed_draft") as send:
            self.check.step(req,"chat-tab",Mock())
            with self.assertRaisesRegex(ClosedRoomError,"search_text_unverified"):
                self.check.step(req,"search",Mock())
            self.assertEqual(self.check.step(req,"select-room",Mock())["state"],"blocked")
            send.assert_not_called()
        self.launcher.select_chat.assert_not_called()
        self.assertEqual(self.ledger.latest()["phase"],"search")
        self.assertEqual(self.ledger.latest()["outcome"],"search_text_unverified")

    def test_step_is_loopback_only_and_web_status_is_readonly(self):
        # 목적: 단계별 API를 공개 프록시에서 호출할 수 없고, 상태 화면은 검수에만 사용.
        # 방법: 내부 경로의 원격 접근 및 인증 없는 요청과 정상 내부 요청을 대비.
        route="/internal/v1/self-chat/step"
        body={"request_id":str(uuid4()),"phase":"chat-tab"}
        with patch.object(main,"_api_self_chat_check",self.check):
            self.assertEqual(TestClient(gateway.app).post(route,json=body).status_code,404)
            local=TestClient(main.app,client=("127.0.0.1",61000))
            self.assertEqual(local.post(route,json=body).status_code,401)
            result=local.post(route,json=body,headers={"Authorization":"Bearer synthetic-not-a-secret"})
            self.assertEqual(result.json()["state"],"chat_tab_verified")

    def test_uncertain_send_is_never_retried_and_window_is_not_closed(self):
        # 목적: 전송 응답이 끊기면 방을 닫거나 동일 요청으로 다시 보내지 않음.
        # 방법: 전송 1회 예약 후 실패를 주입하고 재호출 결과 및 닫기 부작용을 확인.
        req=str(uuid4())
        self.launcher.select_chat.return_value=self.launcher.open.return_value
        for phase in ("chat-tab","search","select-room"):
            self.check.step(req,phase,Mock())
        def uncertain(**kwargs):
            kwargs["before_dispatch"]()
            raise run.SendUnconfirmed()
        with patch.object(run,"send_confirmed_draft",side_effect=uncertain) as send, patch.object(
                self.check,"_close_exact_window") as close:
            self.assertFalse(self.check.step(req,"send-and-close",Mock())["closed"])
            self.assertEqual(self.check.step(req,"send-and-close",Mock())["state"],"dispatch_unknown")
            send.assert_called_once()
            close.assert_not_called()


    def test_readiness_does_not_open_or_send(self):
        # 목적: 설정과 등록 상태만 읽고 전송이나 GUI 변경은 하지 않음.
        # 방법: 대상 미설정과 등록 누락을 주입하여 상태만 반환하는지 확인.
        with patch.dict("os.environ",{"KAKAO_API_SELF_CHAT_NAME":""}):
            self.assertEqual(self.check.readiness(),"target_not_configured")
        self.launcher._load.side_effect=ClosedRoomError("closed_room_not_enrolled")
        self.assertEqual(self.check.readiness(),"anchors_not_enrolled")
        self.launcher.open.assert_not_called()
        self.launcher.gui.activate.assert_not_called()
