"""Conversation-only capture; no server mutation, OCR, or history storage."""
from contextlib import nullcontext
from io import BytesIO
import unittest
from unittest.mock import Mock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image

from app.history import bubble_preview
from app import main
from app.desktop.desktop_control import DesktopError
from app.handler.internal_draft import DraftRejected, Focus


class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.bounds=(100,150,400,600)
        self.focus=Focus(17,17,"테스트 채팅",51,"start")
        self.hybrid=Mock()
        self.hybrid._snapshot_room.return_value=(
            {"bounds":self.bounds,"native_geometry":self.bounds,"rows":[]},
            [1,12,470,360,90,50004,1,1,0,0,48],None)
        self.hybrid.desktop.capture_foreground_region.return_value=Image.new("RGB",(396,387),"blue"),None
        self.auth=Mock()
        self.scope=self.enterContext(patch.object(bubble_preview,"desktop_transaction",return_value=nullcontext()))
        self.active=self.enterContext(patch.object(bubble_preview,"current_focus",return_value=self.focus))
        self.geometry=self.enterContext(patch.object(bubble_preview,"_geometry",return_value=self.bounds))

    def test_capture_is_scoped_to_visible_message_area(self):
        # 목적/방법: 제목과 작성란을 제외한 영역만 캡처하고 창 조작이 없는지 확인한다.
        result=bubble_preview.capture(self.hybrid,self.auth)
        self.hybrid.desktop.capture_foreground_region.assert_called_once_with((102,228,498,615),expected_window_id=17)
        with Image.open(BytesIO(result)) as image:
            self.assertEqual(image.size,(396,387))
        self.hybrid.desktop.press.assert_not_called()
        self.hybrid.desktop.scroll.assert_not_called()
        self.hybrid.desktop.click.assert_not_called()
        self.hybrid.desktop.recognize_screen.assert_not_called()
        self.assertEqual(self.auth.call_count,2)

    def test_foreground_main_does_not_trigger_capture(self):
        # 목적/방법: 별도 대화창이 아닌 경우 일반 화면 캡처로 대체하지 않는다.
        self.active.side_effect=DraftRejected("not_a_chat_window")
        with self.assertRaisesRegex(DraftRejected,"not_a_chat_window"):
            bubble_preview.capture(self.hybrid,self.auth)
        self.hybrid._snapshot_room.assert_not_called()

    def test_window_movement_or_auth_revocation_discards_capture(self):
        # 목적/방법: 캡처 전후 창 위치가 바뀌거나 인증이 만료되면 이미지가 반환되지 않는다.
        self.geometry.side_effect=[self.bounds,(101,150,400,600)]
        with self.assertRaisesRegex(DesktopError,"bubble_preview_window_changed"):
            bubble_preview.capture(self.hybrid,self.auth)
        self.geometry.side_effect=None
        self.auth.side_effect=[None,HTTPException(401)]
        with self.assertRaises(HTTPException):
            bubble_preview.capture(self.hybrid,self.auth)

    def test_get_endpoint_is_authenticated_and_uncached(self):
        # 목적/방법: 인증 실패는 캡처하지 않고, 인증 성공은 오직 PNG를 캐시 금지로 반환한다.
        client=TestClient(main.app)
        def authorize(header):
            if header!="Bearer fixture":
                raise HTTPException(401)
        path="/v1/desktop/chat-send/bubble-preview"
        with patch.object(main,"authorize_viewer_session",side_effect=authorize), \
             patch.object(bubble_preview,"capture",return_value=b"preview") as read:
            self.assertEqual(client.get(path).status_code,401)
            read.assert_not_called()
            res=client.get(path,headers={"Authorization":"Bearer fixture"})
            self.assertEqual(res.status_code,200)
            self.assertEqual(res.headers["Content-Type"],"image/png")
            self.assertEqual(res.headers["Cache-Control"],"no-store")
            self.assertEqual(res.content,b"preview")
            self.assertEqual(client.post(path,headers={"Authorization":"Bearer fixture"}).status_code,405)
