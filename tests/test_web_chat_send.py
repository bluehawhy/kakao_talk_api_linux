from contextlib import nullcontext
from unittest.mock import Mock, patch
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import gateway, main, web_chat_send as web
from app.closed_room_target import ClosedRoomError
from app.internal_draft import Focus
from app.internal_room_target import RoomTargetError
from app.internal_self_test import SendUnconfirmed
from app.named_chat import Ledger, NamedChatError


class WebChatSendTests(unittest.TestCase):
    NAME = "합성 검수방"
    TEXT = "합성 메시지"

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db=Ledger(Path(directory.name)/"send.sqlite3")
        self.launcher=Mock()
        self.launcher.open.return_value=Focus(42,42,self.NAME,5,"222")
        self.service=web.WebChatSend(ledger=self.db,launcher=self.launcher)
        for setup in (
            patch.dict("os.environ",{"KAKAO_WEB_SEND_ROOMS":'["합성 검수방"]',"KAKAO_CONTROL_TOKEN":"synthetic-test-token"}),
            patch.object(web,"desktop_transaction",return_value=nullcontext()),
            patch.object(web,"_unique_candidate",side_effect=RoomTargetError("room_not_found")),
            patch.object(web,"assert_unique_room"),
            patch.object(web,"paste_draft"),
            patch.object(web,"verify_test_draft"),
        ):
            setup.start()
            self.addCleanup(setup.stop)

    def test_one_exact_room_one_dispatch_across_restart(self):
        # 목적: 등록된 방을 정확히 열고 본문을 검증한 뒤 같은 요청은 서버 재시작 뒤에도 재전송 금지.
        # 방법: 저장된 요청을 새 객체로 다시 호출하고 같은 ID의 다른 본문을 거부.
        req,auth=str(uuid4()),Mock()
        def send(**kwargs):
            kwargs["before_dispatch"]()
        with patch.object(web,"send_confirmed_draft",side_effect=send) as dispatch:
            self.assertEqual(self.service.run(req,self.NAME,self.TEXT,auth),"dispatched_unconfirmed")
            again=web.WebChatSend(ledger=Ledger(self.db.path),launcher=self.launcher)
            self.assertEqual(again.run(req,self.NAME,self.TEXT,auth),"dispatched_unconfirmed")
            with self.assertRaisesRegex(NamedChatError,"request_id_payload_conflict"):
                again.run(req,self.NAME,"다른 본문",auth)
            dispatch.assert_called_once()
        self.launcher.open.assert_called_once_with(self.NAME,authorize=auth)
        web.paste_draft.assert_called_once_with(self.TEXT,window_id=42,expected_title=self.NAME)

    def test_unregistered_and_uncertain_paths_do_not_retry(self):
        # 목적: 미등록·동명 방을 열지 않고, 전송 확인이 끊긴 요청도 재시도하지 않음.
        # 방법: 검색 등록 누락과 전송 응답 불확실 상태를 각각 모의.
        req,auth=str(uuid4()),Mock()
        self.launcher.open.side_effect=ClosedRoomError("closed_room_not_enrolled")
        with patch.object(web,"send_confirmed_draft") as dispatch:
            with self.assertRaisesRegex(ClosedRoomError,"closed_room_not_enrolled"):
                self.service.run(req,self.NAME,self.TEXT,auth)
            dispatch.assert_not_called()
        self.assertEqual(self.service.status(req),"blocked")
        self.launcher.open.side_effect=None
        req=str(uuid4())
        def uncertain(**kwargs):
            kwargs["before_dispatch"]()
            raise SendUnconfirmed()
        with patch.object(web,"send_confirmed_draft",side_effect=uncertain) as dispatch:
            self.assertEqual(self.service.run(req,self.NAME,self.TEXT,auth),"dispatch_unknown")
            self.assertEqual(self.service.run(req,self.NAME,self.TEXT,auth),"dispatch_unknown")
            dispatch.assert_called_once()

    def test_api_authentication_validation_and_no_content_echo(self):
        # 목적: 승인된 웹 세션 필요, 설정된 방만 전송, 본문·채팅방을 응답에서 노출하지 않음.
        # 방법: 실제 ASGI에서 미인증의 거부, 미허용 방, 등록 누락을 요청하고 응답 검사.
        c=TestClient(main.app)
        def auth(token):
            if token!="Bearer fixture":
                raise HTTPException(401)
        headers={"Authorization":"Bearer fixture"}
        route="/v1/desktop/chat-send"
        req={"request_id":str(uuid4()),"name":self.NAME,"text":self.TEXT}
        self.launcher.open.side_effect=ClosedRoomError("closed_room_not_enrolled")
        with patch.object(main,"authorize_viewer_session",side_effect=auth),patch.object(main,"_web_chat_send",self.service):
            self.assertEqual(c.post(route,json=req).status_code,401)
            self.assertEqual(c.post(route,json={**req,"name":"미허용 방"},headers=headers).status_code,403)
            response=c.post(route,json=req,headers=headers)
            self.assertEqual(response.json(),{"detail":{"code":"closed_room_not_enrolled"}})
            self.assertEqual(response.headers["cache-control"],"no-store")
            self.assertEqual(c.get(route+"/"+req["request_id"],headers=headers).json(),
                             {"state":"blocked","delivery_verified":False})
        self.assertEqual(gateway.upstream_for(route.lstrip("/")),gateway.DESKTOP_URL)
