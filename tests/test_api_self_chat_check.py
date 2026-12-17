from contextlib import nullcontext
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi.testclient import TestClient
from app import api_self_chat_check as run, gateway, main
from app.closed_room_target import ClosedRoomError
from app.internal_draft import Focus
from app.internal_room_target import RoomTargetError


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
            self.assertEqual(answer.json(),{"state":"dispatched_unconfirmed","delivery_verified":False})
            self.assertEqual(answer.headers["cache-control"],"no-store")
            self.assertEqual(TestClient(main.app).post(public,json=req).status_code,405)
