from contextlib import ExitStack, nullcontext, redirect_stdout
from io import StringIO
import json
from unittest.mock import Mock, patch
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image

from app import auto_self_room as auto, gateway, main, web_chat_send as web
from app.closed_room_target import ClosedRoomError, Shell
from app.desktop_control import DesktopCommandError
from app.internal_draft import Focus
from app.internal_room_target import RoomTargetError
from app.internal_self_test import SendUnconfirmed
from app.named_chat import Ledger, NamedChatError
from app.screen_ocr import Word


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

    def exercise_native_search_api(self, *, readbacks=(None, None), rows=None,
                                   pointer_owned=True, focus=None, error=None,
                                   verified_reads=2, expected_clicks=0):
        # HTTP·검색 판정·요청 기록은 실제 코드를 사용하고 Wine·OCR·메시지 입력만 모의.
        name = "ㅂㅌㅎㅎ"
        shell = Shell(4, 17, "100", "카카오톡", 400, 640)
        frame = auto.Frame(Image.new("RGB", (400, 640), "white"), 90, 70)
        target = Focus(8, 8, name, 17, "100")
        result_point = (247, 201)
        line = [Word("나", 91, 130, 127, 18, 11), Word(name, 91, 154, 127, 18, 11)]
        candidates = {"badgeless": [line[1:]], "duplicate": [line, line[1:]]}
        native, desktop = Mock(), Mock()
        search = auto.AutoSelfRoom(desktop=desktop, native=native)
        service = web.WebChatSend(ledger=self.db, launcher=self.launcher, auto_self=search)
        self.launcher.open.side_effect = ClosedRoomError("closed_room_not_enrolled")
        remaining = iter(readbacks)
        actions = Mock()
        actions.attach_mock(native.choose, "choose")
        actions.attach_mock(web.paste_draft, "paste")
        actions.attach_mock(web.verify_test_draft, "verify_draft")

        def ocr(_image, _region, *, psm, language):
            return candidates.get(rows, [line]) if psm == 11 else []

        def run(*args, **kwargs):
            if args[:2] == ("wine", "/opt/kakao/kakao-chat-tab.exe"):
                self.assertEqual(args[-2:], ("verify", name))
                code = next(remaining)
                if code is not None:
                    raise DesktopCommandError("synthetic return code", kind="exit", returncode=code)
            else:
                self.assertEqual(args, ("xdotool", "mousemove", "247", "201"))
            return b""

        def dispatch(**kwargs):
            self.assertEqual(kwargs["expected_focus"], target)
            self.assertEqual(kwargs["expected_text"], self.TEXT)
            kwargs["before_dispatch"]()

        def auth(token):
            self.assertEqual(token, "Bearer fixture")

        req = {"request_id": str(uuid4()), "name": name, "text": self.TEXT}
        route = "/v1/desktop/chat-send"
        with ExitStack() as stack:
            trace = stack.enter_context(redirect_stdout(StringIO()))
            def mock(obj, attr, **kw):
                return stack.enter_context(patch.object(obj, attr, **kw))

            stack.enter_context(patch.dict("os.environ", {
                "KAKAO_WEB_SEND_ROOMS": f'["{name}"]', "KAKAO_WEB_AUTO_SELF_CHAT_NAME": name,
            }))
            mock(main, "authorize_viewer_session", side_effect=auth)
            mock(main, "_web_chat_send", new=service)
            mock(auto, "desktop_transaction", return_value=nullcontext())
            mock(auto, "_main_shell", return_value=shell)
            mock(auto, "_geometry", return_value=(90, 70, 400, 640))
            mock(auto, "_pointer_path",
                 return_value=(result_point, (1, shell.id if pointer_owned else 99)))
            mock(auto, "verified_new_foreground", return_value=focus or target)
            helper = mock(auto, "_run", side_effect=run)
            mock(auto, "_ocr", side_effect=ocr)
            mock(auto.time, "sleep")
            mock(search, "frame", return_value=frame)
            mock(search, "header", return_value=("채팅", 44))
            mock(search, "search_box", side_effect=[((260, 155), 80), None])
            mock(search, "search_action", return_value=80)
            sent = mock(web, "send_confirmed_draft", side_effect=dispatch)
            actions.attach_mock(sent, "send")
            headers = {"Authorization": "Bearer fixture"}
            # Request-only test: do not start the app's Wine installer lifecycle.
            client = TestClient(main.app)
            stack.callback(client.close)
            first = client.post(route, json=req, headers=headers)
            replay = client.post(route, json=req, headers=headers)
            status = client.get(f"{route}/{req['request_id']}", headers=headers)

        # The same production entry point must log only categories.
        output = trace.getvalue()
        for private in (name, self.TEXT, req["request_id"], "Bearer fixture"):
            self.assertNotIn(private, output)
        steps = [json.loads(row.removeprefix("KAKAO_OP ")) for row in output.splitlines()
                 if row.startswith("KAKAO_OP ")]
        send_events = [row["event"] for row in steps if row["step"] == "send"]
        self.assertEqual(send_events.count("request_replay"), 1)
        execution = [json.loads(row.removeprefix("KAKAO_TRACE ")) for row in output.splitlines()
                     if row.startswith("KAKAO_TRACE ")]
        starts = [row for row in execution if row["event"] == "run_started"]
        self.assertEqual(len(starts), 2)  # Original API call and harmless replay.
        self.assertNotEqual(starts[0]["trace_id"], starts[1]["trace_id"])
        first_run = [row for row in execution if row["trace_id"] == starts[0]["trace_id"]]
        if error:
            first_id = first_run[0]["trace_id"]
            self.assertTrue(any("reason=query_not_readable" in line and f"trace_id={first_id}" in line
                                for line in output.splitlines() if line.startswith("KAKAO_AUTO_SELF ")))
            expected_phase = ("verify_new_window" if expected_clicks else
                              "select_room" if not pointer_owned else "verify_query_and_result")
            self.assertEqual(first_run[-1]["failed_phase"], expected_phase)
            self.assertEqual(first_run[-1]["outcome"], "rejected")
            self.assertFalse(any(row.get("phase") == "dispatch" for row in first_run))
            self.assertIn("blocked_before_dispatch", send_events)
            self.assertNotIn("dispatch_reserved", send_events)
        else:
            self.assertIn("dispatch", [row.get("phase") for row in first_run
                                       if row["event"] == "phase_completed"])
            self.assertEqual(first_run[-1]["outcome"], "dispatched_unconfirmed")
            self.assertEqual(send_events, [
                "started", "target_search", "auto_search", "target_verified",
                "draft_paste_requested", "draft_verified", "dispatch_reserved",
                "dispatched_unconfirmed", "started", "request_replay",
            ])

        state = "blocked" if error else "dispatched_unconfirmed"
        result = {"state": state, "delivery_verified": False}
        self.assertEqual(first.status_code, 409 if error else 202)
        self.assertEqual(first.json(), {"detail": {"code": error}} if error else result)
        self.assertEqual(first.headers["cache-control"], "no-store")
        self.assertEqual((replay.status_code, replay.json()), (202, result))
        self.assertEqual((status.status_code, status.json()), (200, result))
        self.assertEqual(native.choose.call_count, expected_clicks)
        self.assertEqual(sum(c.args[0] == "wine" for c in helper.call_args_list), verified_reads)
        self.assertEqual([c.args[0] for c in desktop.press.call_args_list],
                         [f"U{ord(ch):04X}" for ch in name])
        self.launcher.open.assert_called_once()
        if error:
            web.paste_draft.assert_not_called()
            web.verify_test_draft.assert_not_called()
            sent.assert_not_called()
        else:
            self.assertEqual([entry[0] for entry in actions.mock_calls],
                             ["choose", "paste", "verify_draft", "send"])
            native.choose.assert_called_once_with(shell, result_point, 2)
            web.paste_draft.assert_called_once_with(self.TEXT, window_id=8, expected_title=name)

    def test_native_search_api_sends_once_after_verified_room(self):
        # 목적/방법: OCR이 자모를 못 읽어도 정확한 Wine 값·나 배지·새 창이면 HTTP 요청당 한 번만 전송.
        self.exercise_native_search_api(expected_clicks=1)

    def test_native_search_api_blocks_mismatched_query(self):
        # 목적/방법: 첫 Wine 읽기가 불일치(16)를 반환하면 방 선택과 본문 입력 모두 차단.
        self.exercise_native_search_api(readbacks=(16,), verified_reads=1,
                                        error="self_chat_result_unverified")

    def test_native_search_api_blocks_unsupported_accessibility(self):
        # 목적/방법: Wine 접근성 값을 얻지 못하면 OCR 실패를 성공으로 처리하거나 재전송하지 않음.
        self.exercise_native_search_api(readbacks=(15,), verified_reads=1,
                                        error="self_chat_result_unverified")

    def test_native_search_api_blocks_query_changed_before_click(self):
        # 목적/방법: 첫 읽기가 정확해도 클릭 직전 값이 달라지면 방을 열지 않음.
        self.exercise_native_search_api(readbacks=(None, 16), error="self_chat_result_unverified")

    def test_native_search_api_blocks_result_without_self_badge(self):
        # 목적/방법: Wine 검색어와 방 이름이 정확하더라도 OCR에 나 배지가 없으면 차단.
        self.exercise_native_search_api(rows="badgeless", verified_reads=1,
                                        error="self_chat_result_unverified")

    def test_native_search_api_blocks_duplicate_room(self):
        # 목적/방법: 한 행에만 나 배지가 있어도 똑같은 이름이 두 행이면 어느 방에도 보내지 않음.
        self.exercise_native_search_api(rows="duplicate", verified_reads=1,
                                        error="self_chat_result_unverified")

    def test_native_search_api_blocks_pointer_owned_by_another_window(self):
        # 목적/방법: 정확한 행 좌표 위에 다른 창이 있으면 더블클릭을 실행하지 않음.
        self.exercise_native_search_api(pointer_owned=False, error="self_chat_result_unverified")

    def test_native_search_api_blocks_new_window_from_restarted_process(self):
        # 목적/방법: 더블클릭 후 제목·PID가 같아도 프로세스 시작 시각이 달라지면 본문 입력 차단.
        self.exercise_native_search_api(focus=Focus(8, 8, "ㅂㅌㅎㅎ", 17, "101"),
                                        expected_clicks=1, error="self_chat_native_title_unverified")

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

    def test_accessibility_only_smoke_never_falls_back_to_ocr(self):
        # 목적/방법: 본인 검수 문구는 UIA 전용으로 수행. 실패해도 OCR·등록 좌표로 재시도하지 않음.
        name = "ㅂㅌㅎㅎ"
        text = "테스트 성공!"
        room = Focus(42, 42, name, 5, "222")
        uia, ocr = Mock(), Mock()
        service = web.WebChatSend(ledger=self.db, launcher=self.launcher, auto_self=ocr, accessibility=uia)
        req = str(uuid4())
        auth = Mock()
        with patch.dict("os.environ", {"KAKAO_WEB_SEND_ROOMS":f'["{name}"]',
                                      "KAKAO_WEB_AUTO_SELF_CHAT_NAME":name}):
            uia.open.side_effect = web.AutoSelfError("self_chat_accessibility_unverified")
            with self.assertRaisesRegex(NamedChatError,"self_chat_accessibility_unverified"):
                service.run(req,name,text,auth)
            self.assertEqual(service.run(req,name,text,auth),"blocked")
            uia.open.assert_called_once()
            self.launcher.open.assert_not_called()
            ocr.open.assert_not_called()
            web.paste_draft.assert_not_called()
            uia.send.assert_not_called()

            uia.open.side_effect = None
            uia.open.return_value = room
            def dispatch(*args, **kwargs):
                kwargs["before_dispatch"]()
            uia.send.side_effect=dispatch
            self.assertEqual(service.run(str(uuid4()),name,text,auth),"dispatched_unconfirmed")
            uia.verify_draft.assert_called_once_with(name,room)
            uia.send.assert_called_once()
            web.verify_test_draft.assert_not_called()
            self.launcher.open.assert_not_called()
            ocr.open.assert_not_called()
