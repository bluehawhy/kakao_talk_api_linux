import os
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi.testclient import TestClient
from app import gateway, main
from app.handler.named_chat import NamedChatError


class NamedChatHttpTests(unittest.TestCase):
    def test_private_auth_validation_and_duplicate_delivery_state(self):
        # 목적: 외부망과 비인증 호출 배제, 비인가 필드 숨김, 디스패치와 수신 확인 분리.
        # 방법: 실제 ASGI 요청으로 접근 경계, 안정적 202 응답, 중복 상태 조회를 확인.
        client = TestClient(main.app, client=("127.0.0.1", 7777))
        remote = TestClient(main.app, client=("172.20.1.8", 7000))
        proxy = TestClient(gateway.app)
        prefix = "/internal/v1/chat"
        service = Mock()
        service.prepare.return_value = "k" * 43
        service.send.return_value = "dispatch_unknown"
        service.status.return_value = "dispatch_unknown"
        headers = {"Authorization":"Bearer test-control-token"}
        packet = {"name":"합성 검수방","text":"검수 문구","request_id":str(uuid4())}
        with patch.dict(os.environ, {"KAKAO_CONTROL_TOKEN":"test-control-token"}), patch.object(main, "_named_chat",service):
            room = {"name":packet["name"]}
            self.assertEqual(proxy.post(prefix+"/open",headers=headers,json=room).status_code,404)
            self.assertEqual(remote.post(prefix+"/open",headers=headers,json=room).status_code,404)
            self.assertEqual(client.post(prefix+"/open",json=room).status_code,401)
            self.assertEqual(client.post(prefix+"/open",headers=headers,json=room).json()["state"],"foreground_verified")
            malformed = client.post(prefix+"/prepare",headers=headers,json={**packet,"arm":"a"*43,"extra":"must-not-echo"})
            self.assertEqual(malformed.status_code,422)
            self.assertNotIn("must-not-echo",malformed.text)
            prep = client.post(prefix+"/prepare",headers=headers,json={**packet,"arm":"a"*43})
            self.assertEqual(prep.json()["state"],"draft_verified")
            res = client.post(prefix+"/send",headers=headers,json={**packet,"ticket":prep.json()["ticket"]})
            self.assertEqual(res.status_code,202)
            self.assertEqual(res.json(),{"state":"dispatch_unknown","delivery_verified":False})
            self.assertEqual(client.get(prefix+"/requests/"+packet["request_id"],headers=headers).json(),res.json())

    def test_operator_sees_exact_stable_error_code_for_scope(self):
        # 목적: 방 이름·문구를 노출하지 않고 미등록 등 상태별 오류 코드를 전달.
        # 방법: 실제 ASGI에서 NamedChat의 안전한 거부 코드를 확인.
        service = Mock()
        service.open.side_effect = NamedChatError("chat_not_allowed",403)
        with patch.dict(os.environ, {"KAKAO_CONTROL_TOKEN":"test-control-token"}), patch.object(main,"_named_chat",service):
            r = TestClient(main.app,client=("127.0.0.1",1011)).post(
                "/internal/v1/chat/open",headers={"Authorization":"Bearer test-control-token"},json={"name":"미등록 검수방"})
        self.assertEqual(r.status_code,403)
        self.assertEqual(r.json(),{"detail":{"code":"chat_not_allowed"}})
