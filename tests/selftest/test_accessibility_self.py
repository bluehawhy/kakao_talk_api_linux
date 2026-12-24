"""Synthetic server-only UIA smoke test; never launches Wine or sends KakaoTalk."""
from contextlib import nullcontext
from unittest.mock import Mock, patch
import unittest

from app.selftest import accessibility_self as a
from app.handler.closed_room_target import Shell
from app.desktop.desktop_control import DesktopCommandError
from app.handler.internal_draft import Focus

NAME = "ㅂㅌㅎㅎ"
SHELL = Shell(10, 15, "10", "카카오톡", 400, 640)
FOCUS = Focus(20, 21, NAME, 15, "10")


class AccessibilitySelfTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {"KAKAO_WEB_AUTO_SELF_CHAT_NAME": NAME}))
        self.native = Mock()
        self.desktop = Mock()
        self.service = a.AccessibilitySelf(native=self.native, desktop=self.desktop)
        self.enterContext(patch.object(a, "_main_shell", return_value=SHELL))
        self.enterContext(patch.object(a, "current_focus", return_value=FOCUS))
        self.enterContext(patch.object(a, "assert_unique_room"))
        self.enterContext(patch.object(a.time, "sleep"))

    def test_only_owner_and_fixed_text(self):
        # 목적/방법: 본인 설정 이름과 고정 문구 외에는 실험 경로를 사용할 수 없음을 검증.
        self.assertTrue(a.is_smoke_test(NAME, a.TEST_MESSAGE))
        self.assertFalse(a.is_smoke_test(NAME, "다른 메시지"))
        self.assertFalse(a.is_smoke_test("다른 사람", a.TEST_MESSAGE))

    def test_uia_tab_search_query_self_row_and_empty_composer(self):
        # 목적/방법: 네이티브 API만 사용하며 검색·선택·새 창·빈 입력칸 순서로 검증.
        with patch.object(a, "_run", return_value=b"") as run, patch.object(
            a, "verified_new_foreground", return_value=FOCUS
        ):
            self.assertEqual(self.service.open(NAME, authorize=Mock()), FOCUS)
        self.assertEqual([c.args[-2] for c in run.call_args_list],["tab","search","query","open","composer"])
        self.desktop.press.assert_not_called()

    def test_uia_unavailable_does_not_try_ocr_or_next_step(self):
        # 목적/방법: UIA 초기화 실패 시 이후 검색이나 선택도 하지 않음.
        with patch.object(a, "_run", side_effect=DesktopCommandError("private",kind="exit",returncode=31)) as run, patch.object(a,"verified_new_foreground") as found:
            with self.assertRaisesRegex(a.AutoSelfError,"self_chat_accessibility_unverified"):
                self.service.open(NAME,authorize=Mock())
        self.assertEqual(run.call_args.args[-2],"tab")
        run.assert_called_once()
        found.assert_not_called()

    def test_foreign_process_never_prepares_composer(self):
        # 목적/방법: 동일한 이름이라도 다른 프로세스가 열린 경우 입력하지 않음.
        with patch.object(a,"_run",return_value=b"") as run, patch.object(
            a,"verified_new_foreground",return_value=Focus(20,21,NAME,16,"10")
        ):
            with self.assertRaisesRegex(a.AutoSelfError,"self_chat_native_title_unverified"):
                self.service.open(NAME,authorize=Mock())
        self.assertEqual([c.args[-2] for c in run.call_args_list],["tab","search","query","open"])

    def test_send_requires_two_exact_draft_proofs(self):
        # 목적/방법: UIA 원문 확인 전후로 예약하고 Enter는 한 번만 실행.
        guard = Mock()
        with patch.object(a,"_run",return_value=b"") as run:
            self.service.send(NAME,FOCUS,before_dispatch=guard)
        self.assertEqual([c.args[-2] for c in run.call_args_list],["draft","draft"])
        guard.assert_called_once()
        self.desktop.press.assert_called_once_with("Return")

    def test_mismatch_after_reservation_never_sends(self):
        # 목적/방법: 최초 값은 일치하지만 마지막 확인에서 불일치하면 전송을 중단.
        guard = Mock()
        with patch.object(a,"_run",side_effect=[b"",DesktopCommandError("private",kind="exit",returncode=41)]):
            with self.assertRaisesRegex(a.AutoSelfError,"self_chat_accessibility_unverified"):
                self.service.send(NAME,FOCUS,before_dispatch=guard)
        guard.assert_called_once()
        self.desktop.press.assert_not_called()


    def test_failed_tab_probes_counts_without_attempting_actions(self):
        # 목적: 접근성 탭 실패 시 읽기 전용 숫자 진단만 수행하며 OCR/전송에는 접근하지 않음.
        from io import StringIO
        from contextlib import redirect_stdout
        import json
        counts = {"uia_descendants":0,"uia_header":0,"uia_tab":0,
                  "msaa_examined":1,"msaa_header":0,"msaa_tab":0,"msaa_search":0}
        out=StringIO()
        with patch.object(a,"_run",side_effect=[
            DesktopCommandError("synthetic",kind="exit",returncode=33),json.dumps(counts).encode()
        ]) as call, redirect_stdout(out):
            with self.assertRaises(a.AutoSelfError):
                self.service.open(NAME,authorize=Mock())
        self.assertEqual([c.args[-2] for c in call.call_args_list], ["tab", "probe"])
        self.assertTrue(all(c.kwargs["expected_xid"]==SHELL.id for c in call.call_args_list))
        self.assertIn("KAKAO_UIA_PROBE",out.getvalue())
        self.assertNotIn(NAME,out.getvalue())
        self.desktop.press.assert_not_called()
        out=StringIO()
        counts["uia_header"]="private title"
        with patch.object(a,"_run",return_value=json.dumps(counts).encode()),redirect_stdout(out):
            self.service._probe(NAME,expected_xid=SHELL.id)
        self.assertEqual(out.getvalue(),"")

    def test_navigation_metadata_never_logs_raw_control_name(self):
        # 목적: 메뉴 위치와 유형만 기록하고 이름 필드의 원문은 거부.
        from io import StringIO
        from contextlib import redirect_stdout
        import json
        counts={"uia_descendants":58,"uia_header":0,"uia_tab":0,
                "msaa_examined":3,"msaa_header":0,"msaa_tab":0,"msaa_search":0}
        valid=[50000,10,80,32,32,1,4,1]
        for row, should_log in ((valid,True),([*valid[:5],"private",4,1],False)):
            out=StringIO()
            with patch.object(a,"_run",return_value=json.dumps({**counts,"nav":[row]}).encode()),redirect_stdout(out):
                self.service._probe(NAME,expected_xid=SHELL.id)
            self.assertEqual("KAKAO_UIA_PROBE" in out.getvalue(),should_log)
            self.assertNotIn("private",out.getvalue())
