from contextlib import nullcontext
from io import BytesIO
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image

from app import gateway, main
from app.handler import web_self_room as web
from app.handler.closed_room_target import ClosedRoomError, Shell
from app.handler.internal_room_target import RoomTargetError


class WebSelfRoomTests(unittest.TestCase):
    def setUp(self):
        self.room = web.WebSelfRoom(clock=lambda: 5)
        self.room.launcher = Mock()
        self.shell = Shell(5, 6, "100", "KakaoTalk", 200, 200)
        self.auth = Mock()
        self.image = BytesIO()
        Image.new("RGB", (200, 200)).save(self.image, format="PNG")
        desktop = Mock()
        desktop.capture_foreground_png.return_value = (self.image.getvalue(), (0,0,200,200), (5,"hash",0,0,200,200))
        for mock in (patch.object(web, "desktop_transaction", return_value=nullcontext()),
                     patch.object(web, "DesktopControl", return_value=desktop),
                     patch.object(web, "shell_identity", return_value=self.shell)):
            mock.start()
            self.addCleanup(mock.stop)

    def save(self, owner, stage, name="테스트방"):
        ticket, png = self.room.preview(owner,stage,self.auth)
        self.assertEqual(png[:8],b"\x89PNG\r\n\x1a\n")
        body = SimpleNamespace(ticket=ticket, stage=stage, rect=(0,30,200,170), point=(30,50), clicks=2, name=name)
        self.room.enroll(owner,body,self.auth)
        return body

    def test_two_stages_owner_and_closed_fallback(self):
        # 목적: 등록한 세션만 닫힌 방을 열고 다른 이름이나 중복 결과로 진행하지 않음.
        # 방법: 두 캡처를 등록한 뒤 정확한 기존 창 부재와 동명 창을 각각 모의.
        self.save("owner","entry")
        self.save("owner","result")
        self.room.launcher.prepare_query.assert_called_once_with("테스트방", self.shell, self.auth, visual_preview=True)
        self.room.launcher.open.return_value = SimpleNamespace(pid=6, process_start="100")
        with patch.object(web,"_unique_candidate",side_effect=RoomTargetError("room_not_found")):
            self.room.open("owner",self.auth)
            self.room.launcher.open.assert_called_once_with("테스트방",authorize=self.auth)
            with self.assertRaises(ClosedRoomError):
                self.room.open("other",self.auth)
        with patch.object(web,"_unique_candidate",side_effect=RoomTargetError("room_ambiguous")):
            with self.assertRaises(RoomTargetError):
                self.room.open("owner",self.auth)
            self.assertEqual(self.room.launcher.open.call_count,1)

    def test_capture_bound_to_owner_time_and_only_once(self):
        # 목적: 미리보기를 다른 세션에서 쓰거나 만료·재사용하지 않음.
        # 방법: 동일한 캡처 토큰으로 다른 사용자, 정상 등록, 재사용, 만료를 차례로 호출.
        ticket,_ = self.room.preview("owner","entry",self.auth)
        body = SimpleNamespace(ticket=ticket, stage="entry", rect=(0,0,100,40), point=(40,12),clicks=2,name="테스트방")
        with self.assertRaises(ClosedRoomError):
            self.room.enroll("other",body,self.auth)
        self.room.enroll("owner",body,self.auth)
        with self.assertRaises(ClosedRoomError):
            self.room.enroll("owner",body,self.auth)
        body.ticket,_ = self.room.preview("owner","entry",self.auth)
        self.room.clock = lambda: 200
        with self.assertRaises(ClosedRoomError):
            self.room.enroll("owner",body,self.auth)
        self.room.launcher.enroll.assert_called_once()
        self.assertEqual(len(self.room.launcher.enroll.call_args.kwargs["expected_digest"]),64)

    def test_session_required_and_no_generic_internal_proxy(self):
        # 목적: 허용된 세 개 뷰어 경로 외에 내부 API를 열지 않음.
        # 방법: 실제 ASGI의 미인증 호출, 잘못된 입력, 등록/열기 경로 전달 경계를 점검.
        c = TestClient(main.app)
        proxy = TestClient(gateway.app)
        route = "/v1/desktop/self-room/"
        with patch.object(main,"authorize_viewer_session",side_effect=HTTPException(401)):
            self.assertEqual(c.post(route+"open").status_code,401)
            self.assertEqual(c.post(route+"preview",json={"stage":"entry"}).status_code,401)
            self.assertEqual(c.post(route+"preview",json={"stage":"entry","extra":"not-for-response"}).json(),
                             {"detail":{"code":"invalid_chat_request"}})
        for part in ("preview","enroll","open"):
            self.assertEqual(gateway.upstream_for(route.strip("/")+"/"+part),gateway.DESKTOP_URL)
        self.assertEqual(gateway.upstream_for("v1/desktop/self-room/send"),gateway.VIEWER_CONTROL_URL)
        self.assertEqual(proxy.post("/internal/v1/chat/open").status_code,404)

    def test_no_existing_window_shortcut_or_unverified_send_target(self):
        # 목적: 기존 방을 앞으로 가져오는 것으로 검색 테스트를 통과시키지 않음.
        # 방법: 기존 창을 반환한 다음에는 새 검색도, 전송 대상 승인도 없는지 확인.
        self.save("owner","entry")
        self.save("owner","result")
        with patch.object(web,"_unique_candidate",return_value=object()):
            with self.assertRaisesRegex(ClosedRoomError,"close_self_chat_first"):
                self.room.open("owner",self.auth)
        self.room.launcher.open.assert_not_called()
        with self.assertRaisesRegex(ClosedRoomError,"closed_room_open_unconfirmed"):
            self.room.assert_opened("owner")

    def test_visible_result_is_session_bound_and_consumed_without_entering_search(self):
        # 목적: 현재 보이는 결과의 승인은 등록자 한 명과 한 번의 열기로 제한.
        # 방법: 검색 입력 없는 캡처를 승인해 다른 세션, 등록 세션, 재호출을 검증.
        import hashlib
        expected=hashlib.sha256(bytes(200*170*3)).hexdigest()
        self.room.launcher.gui.snapshot.return_value=(expected,(30,50))
        self.save("owner","visible")
        self.room.launcher.prepare_query.assert_not_called()
        self.room.launcher.open_visible.return_value=SimpleNamespace(pid=6,process_start="100")
        with patch.object(web,"_unique_candidate",side_effect=RoomTargetError("room_not_found")):
            with self.assertRaises(ClosedRoomError):
                self.room.open("other",self.auth)
            self.room.open("owner",self.auth)
            with self.assertRaises(ClosedRoomError):
                self.room.open("owner",self.auth)
        self.room.launcher.open_visible.assert_called_once()
        self.room.launcher.open.assert_not_called()
