from contextlib import nullcontext, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw
from app.history import wine_list_previews as w, notice_archive as n
from app.ocr.screen_ocr import Word
from app.runtime.operation_log import Reason


class WinePreviewTest(unittest.TestCase):
    window=w.Candidate(42,9,"100",(200,40),540,760)
    label="합성 검수방"

    def box(self,text,y,x=120):
        return [Word(text,94,x,y,65,11)]

    def test_only_unread_row_on_chat_list(self):
        # 목적: 로그인/친구 화면, 동일 제목 두 건, 읽은 행은 본문을 반환하지 않음.
        # 방법: 본인 대화 스냅샷 대신 합성 OCR과 읽지 않음 배지 픽셀을 주입.
        img=Image.new("RGB",(400,640),"white")
        ocr=[self.box(self.label,150),self.box("합성 미리보기",171)]
        with patch.object(w,"_ocr",side_effect=[[self.box("채팅",30)],ocr]):
            self.assertIsNone(w.list_preview(img,self.label).value)
        ImageDraw.Draw(img).ellipse((369,165,384,181),fill=(248,98,42))
        with patch.object(w,"_ocr",side_effect=[[self.box("채팅",30)],ocr]):
            self.assertEqual(w.list_preview(img,self.label).value,"합성 미리보기")
        with patch.object(w,"_ocr",return_value=[self.box("친구",30)]):
            self.assertIsNone(w.list_preview(img,self.label).value)
        with patch.object(w,"_ocr",side_effect=[[self.box("채팅",30)],ocr+[self.box(self.label,320)]]):
            self.assertIsNone(w.list_preview(img,self.label).value)

    def test_matching_stable_banner_and_list_are_saved_no_input(self):
        # 목적: 같은 제목의 안정적 안 읽은 미리보기만 보존하고 중복 저장하지 않음.
        # 방법: 검증된 크기의 배너, 프레임 두 장, 같은 미리보기 반환을 주입.
        shot=Image.new("RGB",(200,40),"white")
        png=Image.new("RGB",(400,640),"white")
        watch=w.PreviewWatch(Mock(),banner=Mock(return_value=(self.window,shot)),
                             chat_list=Mock(return_value=png),read_banner=Mock(return_value=w.Observation((self.label,"1"))),
                             read_list=Mock(return_value=w.Observation("합성 미리보기")),clock=lambda:100)
        watch.archive.same_latest.return_value=False
        watch.tick()
        watch.tick()
        watch.archive.put.assert_called_once_with(self.label,"합성 미리보기")
        self.assertEqual(watch.chat_list.call_count,2)
        self.assertEqual(watch.status()["state"],"preview_saved")

    def test_changed_text_or_wrong_banner_never_stores(self):
        # 목적: 캡처 중 다른 메시지로 바뀌거나 배너 크기가 같아도 창이 바뀌면 저장하지 않음.
        # 방법: 미리보기 불일치와 배너 소유 창 변경을 각각 주입.
        shot=Image.new("RGB",(200,40),"white")
        base=Mock(return_value=Image.new("RGB",(400,640)))
        watch=w.PreviewWatch(Mock(),banner=Mock(return_value=(self.window,shot)),chat_list=base,
                             read_banner=lambda _: w.Observation((self.label,"1")),read_list=Mock(side_effect=[w.Observation("old"),w.Observation("new")]))
        watch.tick()
        watch.archive.put.assert_not_called()
        replace=w.Candidate(43,9,"100",(200,40),540,760)
        watch=w.PreviewWatch(Mock(),banner=Mock(side_effect=[(self.window,shot),(replace,shot)]),chat_list=base,
                             read_banner=lambda _: w.Observation((self.label,"1")),read_list=lambda *_:w.Observation("preview"))
        watch.tick()
        watch.archive.put.assert_not_called()
        self.assertEqual(watch.status()["state"],"banner_changed")

    def test_unknown_owner_or_unrelated_small_window_is_not_captured(self):
        # 목적: 겉보기에 같은 크기여도 카카오 창 소유와 화면 아래 위치를 확인.
        # 방법: 가운데 다른 위치의 창과 PID 확인에 실패한 창을 모의.
        located=w.Candidate(42,9,"100",(200,40),10,90)
        with patch.dict(w.os.environ,{"DISPLAY":":99"}),patch.object(w,"desktop_transaction",return_value=nullcontext()),patch.object(
            w,"DesktopControl") as ctrl,patch.object(w,"_run",return_value=b'     0x2a "fixture": () 200x40+10+90 +10+90\n'),patch.object(
            w,"_window",return_value=located) as identity,patch.object(w,"_snapshot") as capture:
            ctrl.return_value.screen_size.return_value=(1280,800)
            self.assertIsNone(w.capture_banner())
            identity.side_effect=w.DesktopError("not a Kakao process")
            self.assertIsNone(w.capture_banner())
            capture.assert_not_called()

    def test_archive_matches_latest_with_retention(self):
        # 목적: 재시작 후 같은 미리보기를 반복 저장하지 않으면서 만료 레코드는 무시.
        # 방법: 임시 SQLite와 고정 시계를 사용해 최근값 및 보존 기간 경계를 검사.
        now=[1000000]
        with tempfile.TemporaryDirectory() as root:
            archive=n.Archive(Path(root)/"private",clock=lambda:now[0])
            self.assertFalse(archive.same_latest(self.label,"one"))
            archive.put(self.label,"one")
            archive.put(self.label,"two")
            self.assertFalse(archive.same_latest(self.label,"one"))
            self.assertTrue(archive.same_latest(self.label,"two"))
            now[0]+=n.RETENTION
            self.assertFalse(archive.same_latest(self.label,"two"))

    def test_banner_can_be_matched_without_reading_badge_digit(self):
        # 목적: 작은 배지의 숫자가 OCR되지 않아도 뱃지와 정확한 방 제목으로만 검색 가능.
        # 방법: 주황색 합성 배지와 제목 OCR만 주고 숫자 OCR 호출이 없는지 확인.
        img=Image.new("RGB",(200,40),"white")
        ImageDraw.Draw(img).ellipse((175,10,192,28),fill=(245,98,42))
        with patch.object(w,"_ocr",return_value=[self.box(self.label,10,44)]) as ocr:
            self.assertEqual(w.banner_text(img).value,(self.label,"badge"))
            ocr.assert_called_once()
        with patch.object(w,"_ocr") as ocr:
            self.assertEqual(w.banner_text(Image.new("RGB",(200,40),"white")).reason, Reason.NOTICE_BANNER_BADGE)
            ocr.assert_not_called()

    def test_list_rejection_reasons_are_distinct_without_changing_thresholds(self):
        # 목적: 직전 운영 로그에서 하나로 표시된 채팅 탭·방 이름·미리보기·배지 실패를 구분.
        # 방법: 실제 OCR 대신 픽셀·단어·신뢰도를 합성해 각 탈락 사유를 검증.
        image = Image.new("RGB", (400, 640), "white")
        hi = self.box(self.label, 150)
        low = [Word(self.label, 79, 120, 150, 65, 11)]
        preview = self.box("합성 미리보기", 171)
        low_preview = [Word("합성 미리보기", 69, 120, 171, 65, 11)]
        fixtures = (
            ("친구", [], Reason.NOTICE_LIST_HEADER),
            ("채팅", [], Reason.NOTICE_ROOM_MISSING),
            ("채팅", [low], Reason.NOTICE_ROOM_CONFIDENCE),
            ("채팅", [hi, self.box(self.label, 290)], Reason.NOTICE_ROOM_AMBIGUOUS),
            ("채팅", [hi], Reason.NOTICE_PREVIEW_MISSING),
            ("채팅", [hi, self.box("합성 미리보기", 202)], Reason.NOTICE_PREVIEW_LAYOUT),
            ("채팅", [hi, low_preview], Reason.NOTICE_PREVIEW_CONFIDENCE),
            ("채팅", [hi, preview], Reason.NOTICE_LIST_BADGE),
        )
        for tab, rows, reason in fixtures:
            with self.subTest(reason=reason), patch.object(
                w, "_ocr", side_effect=[[self.box(tab, 30)], rows]
            ):
                observation = w.list_preview(image, self.label)
                self.assertEqual((observation.value, observation.reason), (None, reason))

    def test_safe_reason_remains_after_banner_disappears_and_no_repeat_spam(self):
        # 목적: 방 이름과 메시지 없이 실패 단계를 남기고 배너가 사라져도 최근 실패를 조회.
        # 방법: 10초 간격으로 같은 배너를 두 번 관측한 뒤 빈 화면을 주입.
        now = [100]
        shot = Image.new("RGB", (200, 40), "white")
        watch = w.PreviewWatch(
            Mock(), banner=Mock(side_effect=[(self.window,shot), (self.window,shot), None]),
            chat_list=Mock(return_value=None), read_banner=Mock(return_value=w.Observation((self.label,"badge"))),
            clock=lambda: now[0],
        )
        out = StringIO()
        with redirect_stdout(out):
            watch.tick()
            now[0] = 110
            watch.tick()
            watch.tick()
        self.assertEqual(watch.status()["last_rejected"], {"reason":"chat_list_unavailable", "at":110})
        self.assertEqual(watch.status()["state"], "waiting_banner")
        watch.archive.put.assert_not_called()
        self.assertNotIn(self.label,out.getvalue())
        logs = out.getvalue().splitlines()
        categories = [json.loads(row.removeprefix("KAKAO_OP ")) for row in logs if row.startswith("KAKAO_OP ")]
        self.assertEqual(len(categories), 1)
        self.assertEqual({k: categories[0][k] for k in ("step", "event", "reason")},
                         {"step":"notice", "event":"rejected", "reason":"chat_list_unavailable"})
        traces = [json.loads(row.removeprefix("KAKAO_TRACE ")) for row in logs if row.startswith("KAKAO_TRACE ")]
        finals = [row for row in traces if row["event"] == "run_finished"]
        self.assertEqual([(row["outcome"],row["failed_phase"]) for row in finals],
                         [("rejected","notice_row"),("rejected","notice_row")])
