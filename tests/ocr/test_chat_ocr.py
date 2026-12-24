import shutil
import subprocess
import unittest
from io import BytesIO
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont

from app.ocr import chat_ocr
from app import gateway, main
from app.desktop.desktop_control import DesktopControl, DesktopError
from app.ocr.screen_ocr import Word


API = "/v1/desktop/chat-ocr"
VIEWER = {"Authorization": "Bearer fixture-viewer"}
REGION = {"x": 20, "y": 61, "width": 380, "height": 240}


def simulated_image():
    image = Image.new("RGB", (380, 240), "#b4c8d8")
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((42, 23, 211, 65), radius=7, fill="white")
    draw.rounded_rectangle((160, 100, 345, 141), radius=8, fill="#ffeb37")
    draw.ellipse((5, 24, 34, 53), fill="white")  # profile circle, not a full bubble
    draw.text((220, 48), "12:00", fill="#444444")
    draw.text((5, 179), "Earlier date marker", fill="#444444")
    return image


def candidate(text, side="left"):
    return {"text": text, "side": side, "confidence": 95.0,
            "box": {"x": 42, "y": 23, "width": 169, "height": 41}}


class BubbleTests(unittest.TestCase):
    def test_only_color_shapes_and_multiline_in_absolute_coordinates(self):
        # 목적: 말풍선 밖 프로필·시각을 제외하고 방향별 본문을 읽습니다.
        # 방법: 합성 말풍선 두 개와 가짜 OCR 결과로 좌표 및 줄바꿈을 검증합니다.
        results = [
            [[Word("첫 줄", 93, 66, 41, 25, 12)], [Word("두 번째 줄", 96, 67, 55, 45, 12)]],
            [[Word("확인", 92, 184, 111, 35, 12)]],
        ]
        with patch.object(chat_ocr, "_read", side_effect=results) as read:
            messages, complete = chat_ocr.read_bubbles(simulated_image(), origin=(20, 31))
        self.assertTrue(complete)
        self.assertEqual(read.call_count, 2)
        self.assertEqual(messages[0]["box"], {"x": 62, "y": 54, "width": 170, "height": 43})
        self.assertEqual([(m["side"], m["text"]) for m in messages],
                         [("left", "첫 줄\n두 번째 줄"), ("right", "확인")])

    def test_partial_low_quality_and_unknown_palette_do_not_advance(self):
        # 목적: 말풍선 누락·테마 미지원 상태를 빈 새 메시지로 확정하지 않습니다.
        # 방법: 저신뢰 OCR, 잘린 하단, 같은 색 배경을 각각 합성합니다.
        source = simulated_image()
        with patch.object(chat_ocr, "_read", return_value=[[Word("오류", 21, 42, 42, 60, 12)]]):
            self.assertEqual(chat_ocr.read_bubbles(source), ([], False))
        draw = ImageDraw.Draw(source)
        draw.rounded_rectangle((42, 210, 250, 255), radius=7, fill="white")
        with patch.object(chat_ocr, "_read", return_value=[[Word("본문", 91, 42, 42, 60, 12)]]):
            messages, complete = chat_ocr.read_bubbles(source)
            self.assertEqual(len(messages), 2)
            self.assertFalse(complete)
        with patch.object(chat_ocr, "_read") as read:
            self.assertEqual(chat_ocr.read_bubbles(Image.new("RGB", (380, 240), "white")), ([], False))
            read.assert_not_called()

    def test_real_tesseract_on_synthetic_latin_bubbles(self):
        # 목적: 합성 영상의 말풍선이 실제 OCR 엔진에서도 별도 문장으로 추출됩니다.
        # 방법: 라틴 문장 두 개를 렌더링해 영문 Tesseract로 읽고 원문을 대조합니다.
        if shutil.which("tesseract") is None:
            self.skipTest("Tesseract not installed")
        langs = subprocess.check_output(["tesseract", "--list-langs"], stderr=subprocess.DEVNULL, timeout=5)
        if b"eng" not in langs.splitlines():
            self.skipTest("Tesseract eng data not installed")
        try:
            font = ImageFont.truetype("DejaVuSans.ttf", 19)
        except OSError:
            self.skipTest("Synthetic fixture font unavailable")
        image = simulated_image()
        draw = ImageDraw.Draw(image)
        draw.text((58, 31), "Meeting at 3", font=font, fill="black")
        draw.text((176, 107), "See you there", font=font, fill="black")
        got, complete = chat_ocr.read_bubbles(image, language="eng")
        self.assertTrue(complete)
        self.assertEqual([item["text"] for item in got], ["Meeting at 3", "See you there"])


class AppendTests(unittest.TestCase):
    def test_order_not_set_detects_a_repeated_new_visible_message(self):
        # 목적: 같은 문구 두 번을 보존하되 충분한 공통 문맥이 필요합니다.
        # 방법: 동일 문구의 연속 추가와 앞의 말풍선이 사라진 스크롤 사례를 비교합니다.
        self.assertEqual(chat_ocr.detect_append(["A", "B"], ["A", "B", "B", "B"]), ("appended", 2))
        self.assertEqual(chat_ocr.detect_append(["A", "B", "C"], ["B", "C", "C"]), ("appended", 2))
        self.assertEqual(chat_ocr.detect_append(["A", "B"], ["A", "B"]), ("unchanged", 0))
        self.assertEqual(chat_ocr.detect_append(["A", "B"], ["B", "B"]), ("uncertain", 0))

    def test_scroll_edit_and_ambiguous_alignment_are_not_marked_new(self):
        # 목적: 역스크롤·순서 변경·반복 패턴을 새 메시지로 추측하지 않습니다.
        # 방법: 중복 앵커와 수정된 원문, 이전 기록만 보이는 사례를 넣습니다.
        for old, new in [(["A", "B"], ["X", "A", "B"]),
                         (["A", "B", "A", "B"], ["A", "B", "A", "B", "C"]),
                         (["A", "A"], ["A", "A", "A"]),
                         (["A", "B", "C"], ["A", "D", "C", "E"]),
                         (["A", "B", "C"], ["B", "C"]),
                         (["A", "B", "Z", "A", "B"], ["A", "B", "C"]),
                         (["A", "B", "C"], [])]:
            with self.subTest(old=old, new=new):
                self.assertEqual(chat_ocr.detect_append(old, new), ("uncertain", 0))

    def test_checkpoints_expire_and_bind_to_session_and_window(self):
        # 목적: 세션·창·영역을 넘겨 쓰거나 변조된 체크포인트가 새 결과를 만들지 않습니다.
        # 방법: 인증값·영역·만료·서명·불완전 입력을 각각 바꿉니다.
        now = 1000
        tracker = chat_ocr.Observations(clock=lambda: now)
        baseline = tracker.frame(viewer_key="viewer", context=(12, "xy"), complete=True,
                                 candidates=[candidate("원문A"), candidate("원문B")])
        token = baseline["observation"]
        self.assertEqual(baseline["state"], "baseline")
        self.assertEqual(baseline["new_candidates"], [])
        self.assertNotIn("원문", token)
        options = dict(viewer_key="viewer", context=(12, "xy"), previous=token, complete=True,
                       candidates=[candidate("원문A"), candidate("원문B"), candidate("원문B")])
        self.assertEqual([m["text"] for m in tracker.frame(**options)["new_candidates"]], ["원문B"])
        for mutation in [{"viewer_key":"different"}, {"context":(12, "moved")},
                         {"previous":token + "a"}, {"complete":False}]:
            changed = tracker.frame(**{**options, **mutation})
            self.assertEqual(changed["state"], "uncertain")
            self.assertEqual(changed["new_candidates"], [])
        now += chat_ocr.TOKEN_TTL
        self.assertEqual(tracker.frame(**options)["state"], "uncertain")


class ViewerApiTests(unittest.TestCase):
    @patch.object(main, "require_legacy_ocr")
    def test_reuses_viewer_auth_and_checks_it_again_before_returning_content(self, _offline_legacy):
        # 목적: 미인증·도중 만료 요청에 OCR 본문이 반환되지 않습니다.
        # 방법: 권한 및 캡처를 대체하고 만료 시점과 응답 헤더를 검사합니다.
        web = TestClient(main.app)
        with patch.object(main, "DesktopControl") as control:
            self.assertEqual(web.post(API, json={"region": REGION}).status_code, 401)
            control.assert_not_called()
        with patch.object(main, "authorize_viewer_session", side_effect=[None, HTTPException(401)]):
            with patch.object(main, "DesktopControl") as control, patch.object(
                    chat_ocr, "read_bubbles", return_value=([candidate("PRIVATE")], True)):
                control.return_value.capture_foreground_region.return_value = simulated_image(), ("window",)
                denied = web.post(API, json={"region": REGION}, headers=VIEWER)
        self.assertEqual(denied.status_code, 401)
        self.assertNotIn("PRIVATE", denied.text)
        self.assertEqual(denied.headers["Cache-Control"], "no-store")

    @patch.object(main, "require_legacy_ocr")
    def test_observations_use_gateways_desktop_route_and_never_click(self, _offline_legacy):
        # 목적: OCR 결과가 뷰어 제어 컨테이너가 아닌 데스크톱으로 가며 입력 동작이 없습니다.
        # 방법: 라우팅 대상과 인증 후의 ROI 전달 및 이전 관찰 재사용을 확인합니다.
        self.assertEqual(gateway.upstream_for(API.lstrip("/")), gateway.DESKTOP_URL)
        web = TestClient(main.app)
        with patch.object(main, "authorize_viewer_session") as auth, patch.object(
                main, "DesktopControl") as factory, patch.object(
                chat_ocr, "read_bubbles", side_effect=[
                    ([candidate("A"), candidate("B")], True),
                    ([candidate("A"), candidate("B"), candidate("B")], True),
                ]):
            control = factory.return_value
            control.capture_foreground_region.return_value = simulated_image(), ("window",)
            request = {"region": REGION, "window_id": 33}
            first = web.post(API, json=request, headers=VIEWER).json()
            control.capture_foreground_region.assert_called_once_with((20, 61, 400, 301), expected_window_id=33)
            second = web.post(API, json={**request, "previous": first["observation"]}, headers=VIEWER)
            self.assertFalse(second.json()["click_performed"])
            self.assertEqual(second.json()["state"], "appended")
            self.assertEqual([m["text"] for m in second.json()["new_candidates"]], ["B"])
            for name in ("click", "activate_window", "set_clipboard"):
                getattr(control, name).assert_not_called()
            self.assertEqual(auth.call_count, 4)

    def test_calibration_frame_returns_window_bounds_and_fails_closed_on_focus_error(self):
        # 목적: 선택 영역에 같은 화면의 창 ID와 경계를 적용하고 오류 시 프레임을 보내지 않습니다.
        # 방법: 옛 경로와 인증된 opt-in 호출을 비교한 뒤 창 변경 예외를 주입합니다.
        web = TestClient(main.app)
        path = "/v1/desktop/screenshot"
        headers = {**VIEWER, "Origin": "https://app.bluewaikiki.top"}
        with patch.object(main, "authorize_viewer_session") as auth, patch.object(main, "DesktopControl") as cls:
            control = cls.return_value
            control.screenshot_png.return_value = b"old-png"
            control.capture_foreground_png.return_value = (b"bound-png", (4, 6, 380, 240), (33, "title"))
            plain = web.get(path, headers=headers)
            self.assertEqual(plain.content, b"old-png")
            self.assertNotIn("X-Kakao-Window-Id", plain.headers)
            bound = web.get(path + "?bind_window=true", headers=headers)
            self.assertEqual(bound.content, b"bound-png")
            self.assertEqual(bound.headers["X-Kakao-Window-Id"], "33")
            self.assertEqual(bound.headers["X-Kakao-Window-Region"], "4,6,376,234")
            self.assertIn("X-Kakao-Window-Id", bound.headers["Access-Control-Expose-Headers"])
            self.assertEqual(auth.call_count, 3)
            control.capture_foreground_png.side_effect = DesktopError("private details")
            failed = web.get(path + "?bind_window=true", headers=headers)
            self.assertEqual(failed.status_code, 409)
            self.assertNotIn("private details", failed.text)
            self.assertNotIn("X-Kakao-Window-Id", failed.headers)

    def test_bad_request_does_not_echo_input(self):
        # 목적: 지원하지 않는 문자열이나 범위가 오류 메시지에 노출되지 않습니다.
        # 방법: 토큰 위치에 형식 오류와 범위가 큰 ROI를 보내 거부되는지 점검합니다.
        web = TestClient(main.app)
        with patch.object(main, "_chat_scan_lock") as lock, patch.object(main, "authorize_viewer_session"):
            for data in [{"region": REGION, "unexpected": "PRIVATE"},
                         {"region": {**REGION, "width": 1200, "height": 1000}}]:
                invalid = web.post(API, json=data, headers=VIEWER)
                self.assertEqual(invalid.status_code, 422)
                self.assertEqual(invalid.headers["Cache-Control"], "no-store")
                self.assertNotIn("PRIVATE", invalid.text)
            lock.acquire.assert_not_called()


class ForegroundTests(unittest.TestCase):
    def test_capture_rejects_hidden_offscreen_and_changed_window(self):
        # 목적: 다른 앱으로 포커스가 바뀌거나 경계를 넘으면 프레임을 폐기합니다.
        # 방법: X11 조회를 대체하고 명시한 ID·경계·중간 창 전환을 검증합니다.
        def simulated_command(command, action, *args, **kwargs):
            if action == "getactivewindow":
                return next(ids)
            return b"simulated-room"
        bytes_out = BytesIO()
        simulated_image().save(bytes_out, format="PNG")
        agent = DesktopControl()
        with patch("app.desktop.desktop_control.desktop_transaction"), patch(
                "app.desktop.desktop_control._run", side_effect=simulated_command) as command, patch.object(
                agent, "window_geometry", return_value={"x": 4, "y": 4, "width": 380, "height": 240}
        ), patch.object(agent, "screenshot_png", return_value=bytes_out.getvalue()):
            ids = iter([b"11", b"11"])
            self.assertEqual(agent.capture_foreground_region((8, 8, 150, 200))[0].size, (142, 192))
            for rect, observed, expected in [((8, 8, 150, 200), [b"11"], 10),
                ((0, 8, 150, 200), [b"11", b"11"], 11), ((8, 8, 382, 200), [b"11", b"11"], 11),
                ((8, 8, 150, 200), [b"11", b"12"], None)]:
                ids = iter(observed)
                with self.assertRaises(DesktopError):
                    agent.capture_foreground_region(rect, expected_window_id=expected)
            self.assertTrue(all(call.args[1] in {"getactivewindow", "getwindowname"} for call in command.call_args_list))
