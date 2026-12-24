"""Unified send API contracts: identical safety boundaries for every exact room."""
from contextlib import nullcontext
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import gateway, main
from app.handler import web_chat_send as web
from app.handler.internal_draft import Focus
from app.selftest.internal_self_test import SendUnconfirmed
from app.handler.named_chat import Ledger, NamedChatError


class WebChatSendTests(unittest.TestCase):
    NAME="합성 검수방"
    TEXT="합성 메시지"

    def setUp(self):
        directory=tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db=Ledger(Path(directory.name)/"send.sqlite3")
        self.hybrid=Mock()
        self.hybrid.open_uia.side_effect=lambda name,**kwargs: Focus(42,42,name,5,"222")
        self.hybrid.send_accessibility.side_effect=lambda *a,**kw: kw["before_dispatch"]()
        self.service=web.WebChatSend(ledger=self.db,hybrid=self.hybrid)
        for setup in (
            patch.dict("os.environ",{"KAKAO_WEB_SEND_ROOMS":'["합성 검수방","ㅂㅌㅎㅎ","합성🩷"]',
                       "KAKAO_WEB_AUTO_SELF_CHAT_NAME":"ㅂㅌㅎㅎ","KAKAO_CONTROL_TOKEN":"synthetic-test-token"}),
            patch.object(web,"desktop_transaction",return_value=nullcontext()),
            patch.object(web,"assert_unique_room"),
        ):
            setup.start();self.addCleanup(setup.stop)

    def test_one_exact_room_one_dispatch_across_restart(self):
        # 목적: 한 번만 전송하며 재시작 뒤에도 같은 ID는 재사용한다.
        # 방법: DB에 동일 요청을 재호출하고 다른 본문에는 충돌을 검증한다.
        req,auth=str(uuid4()),Mock()
        self.assertEqual(self.service.run(req,self.NAME,self.TEXT,auth),"dispatched_unconfirmed")
        again=web.WebChatSend(ledger=Ledger(self.db.path),hybrid=self.hybrid)
        self.assertEqual(again.run(req,self.NAME,self.TEXT,auth),"dispatched_unconfirmed")
        with self.assertRaisesRegex(NamedChatError,"request_id_payload_conflict"):
            again.run(req,self.NAME,"다른 본문",auth)
        self.hybrid.open_uia.assert_called_once_with(self.NAME,authorize=auth)
        self.hybrid.send_accessibility.assert_called_once()

    def test_same_path_for_self_regular_and_emoji_room(self):
        # 목적: 본인/일반/이모지 이름을 같은 접근성 전용 경로로 처리한다.
        # 방법: 세 요청 각각 open→paste→verify→send 순서를 검사한다.
        for name,text in ((self.NAME,self.TEXT),("ㅂㅌㅎㅎ","테스트 성공!"),("합성🩷","한글!")):
            self.hybrid.reset_mock()
            self.assertEqual(self.service.run(str(uuid4()),name,text,Mock()),"dispatched_unconfirmed")
            self.assertEqual([c[0] for c in self.hybrid.mock_calls],["open_uia","paste_accessibility","verify_accessibility","send_accessibility"])

    def test_no_registered_room_required(self):
        # 목적: 방 사전 등록 없이 인증 후 동일한 정확한 방 검증 경로를 사용한다.
        # 방법: 설정에 없는 이름을 전송 경로에 넣어 검증된 방만 한 번 전송하는지 검사한다.
        auth=Mock()
        with patch.dict("os.environ",{"KAKAO_WEB_SEND_ROOMS":"not configured"}):
            self.assertEqual(self.service.run(str(uuid4()),"새 합성방",self.TEXT,auth),"dispatched_unconfirmed")
        self.hybrid.open_uia.assert_called_once_with("새 합성방",authorize=auth)
        self.hybrid.send_accessibility.assert_called_once()

    def test_ambiguous_and_failed_native_value_never_dispatch(self):
        # 목적: 동명·접근성 미확인인은 사전 등록 여부와 무관하게 전송하지 않는다.
        # 방법: 검색 오류와 본문 검증 오류를 주입하고 기록을 blocked로 확인한다.
        auth=Mock()
        req=str(uuid4())
        self.hybrid.open_uia.side_effect=NamedChatError("room_ambiguous",409)
        with self.assertRaisesRegex(NamedChatError,"room_ambiguous"):
            self.service.run(req,self.NAME,self.TEXT,auth)
        self.hybrid.paste_accessibility.assert_not_called()
        self.assertEqual(self.service.status(req),"blocked")
        self.hybrid.open_uia.side_effect=None
        self.hybrid.open_uia.return_value=Focus(42,42,self.NAME,5,"222")
        self.hybrid.verify_accessibility.side_effect=NamedChatError("hybrid_draft_unverified",409)
        req=str(uuid4())
        with self.assertRaisesRegex(NamedChatError,"hybrid_draft_unverified"):
            self.service.run(req,self.NAME,self.TEXT,auth)
        self.hybrid.send_accessibility.assert_not_called()
        self.assertEqual(self.service.status(req),"blocked")

    def test_accessibility_only_never_falls_back_to_ocr_workflow(self):
        # 목적: 접근성 전용 검수 모드에서 읽기 실패 시 OCR 경로로 우회하지 않는다.
        # 방법: 접근성 검증 실패를 주입하고 일반 open/paste/send를 호출하지 않음 확인.
        self.hybrid.open_uia.side_effect=None
        self.hybrid.open_uia.return_value=Focus(42,42,"ㅂㅌㅎㅎ",5,"222")
        self.hybrid.paste_accessibility.side_effect=NamedChatError("strict_uia_empty_unverified",409)
        req=str(uuid4())
        with self.assertRaisesRegex(NamedChatError,"strict_uia_empty_unverified"):
            self.service.run(req,"ㅂㅌㅎㅎ","테스트 성공!",Mock(),uia_only=True)
        self.hybrid.open.assert_not_called()
        self.hybrid.open_accessibility.assert_not_called()
        self.hybrid.paste.assert_not_called()
        self.hybrid.send_accessibility.assert_not_called()
        self.hybrid.send.assert_not_called()
        self.assertEqual(self.service.status(req),"blocked")

    def test_uncertain_dispatch_never_retries(self):
        # 목적: Enter 직후 오류가 나도 중복 발송을 막는다.
        # 방법: 예약 후 예외가 발생한 요청을 다시 실행한다.
        req,auth=str(uuid4()),Mock()
        def uncertain(*a,**kw):
            kw["before_dispatch"]()
            raise SendUnconfirmed()
        self.hybrid.send_accessibility.side_effect=uncertain
        self.assertEqual(self.service.run(req,self.NAME,self.TEXT,auth),"dispatch_unknown")
        self.assertEqual(self.service.run(req,self.NAME,self.TEXT,auth),"dispatch_unknown")
        self.hybrid.send_accessibility.assert_called_once()

    def test_auth_validation_http_and_no_content_echo(self):
        # 목적: 실제 웹 엔드포인트의 인증 및 비공개 응답을 유지한다.
        # 방법: 인증 누락, 미등록 이름의 접근성 검증 실패, 상태 조회 검증.
        c=TestClient(main.app)
        self.addCleanup(c.close)
        def auth(token):
            if token!="Bearer fixture":
                raise HTTPException(401)
        headers={"Authorization":"Bearer fixture"}
        route="/v1/desktop/chat-send"
        req={"request_id":str(uuid4()),"name":self.NAME,"text":self.TEXT}
        self.hybrid.open_uia.side_effect=NamedChatError("hybrid_result_unverified",409)
        with patch.object(main,"authorize_viewer_session",side_effect=auth),patch.object(main,"_web_chat_send",self.service):
            self.assertEqual(c.post(route,json=req).status_code,401)
            self.assertEqual(c.post(route,json={**req,"request_id":str(uuid4()),"name":"새 합성방"},headers=headers).status_code,409)
            response=c.post(route,json=req,headers=headers)
            self.assertEqual(response.json(),{"detail":{"code":"hybrid_result_unverified"}})
            self.assertEqual(response.headers["cache-control"],"no-store")
            self.assertEqual(c.get(route+"/"+req["request_id"],headers=headers).json(),
                             {"state":"blocked","delivery_verified":False})
        self.assertEqual(gateway.upstream_for(route.lstrip("/")),gateway.DESKTOP_URL)
