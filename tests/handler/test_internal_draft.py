from contextlib import nullcontext
import os
import unittest
from unittest.mock import MagicMock, patch

from app.handler import internal_draft as draft


class InternalDraftTests(unittest.TestCase):
    def setUp(self):
        self.focus = draft.Focus(27, 27, "내 테스트방", 1040, "19")

    def run_draft(self, text="달빛 한글 확인"):
        return draft.paste_draft(text, window_id=27, expected_title="내 테스트방")

    def test_korean_utf8_and_only_one_direct_native_write_never_send(self):
        # Original text on stdin only; neither clipboard nor Return is used.
        with patch.object(draft,"current_focus",return_value=self.focus), \
             patch.object(draft,"_native_composer",return_value=(1,20,200,80)) as composer, \
             patch.object(draft,"temporary_clipboard") as selection, patch.object(draft,"_run") as run:
            self.run_draft()
        selection.assert_not_called()
        composer.assert_called_once_with(self.focus,require="empty")
        run.assert_called_once_with("wine","/opt/kakao/kakao-accessibility.exe","direct_room_keys",
            self.focus.title,"1,20,200,80",expected_xid=27,input_bytes="달빛 한글 확인".encode(),timeout=25)

    def test_multiline_route_is_single_targeted_native_request_and_preserves_blank_lines(self):
        with patch.object(draft,"current_focus",return_value=self.focus), \
             patch.object(draft,"_native_composer",return_value=(1,20,200,80)), \
             patch.object(draft,"temporary_clipboard") as clip,patch.object(draft,"_run") as run:
            self.run_draft("첫 줄\r\n\r\n둘째 줄\n")
        run.assert_called_once_with("wine","/opt/kakao/kakao-accessibility.exe","direct_room_multiline",
            self.focus.title,"1,20,200,80",expected_xid=27,input_bytes="첫 줄\n\n둘째 줄\n".encode(),timeout=25)
        clip.assert_not_called()

    def test_multiline_unsupported_writer_or_uncertain_write_is_not_retried(self):
        for code,kind in ((93,draft.DraftRejected),(97,draft.DraftUnconfirmed),(98,draft.DraftUnconfirmed)):
            with self.subTest(code=code),patch.object(draft,"current_focus",return_value=self.focus), \
                 patch.object(draft,"_native_composer",return_value=(1,20,200,80)), \
                 patch.object(draft,"_run",side_effect=draft.DesktopCommandError("fixture",kind="exit",returncode=code)) as run:
                with self.assertRaises(kind) as exc:
                    self.run_draft("line\nline")
                if code==93:
                    self.assertEqual(str(exc.exception),"composer_multiline_writer_unavailable")
                run.assert_called_once()
                self.assertEqual(run.call_args.args[2],"direct_room_multiline")

    def test_native_read_canonicalizes_crlf_only_not_blank_or_trailing_line(self):
        import json
        value=" a\r\n\r\nb\r\n"
        with patch.object(draft,"current_focus",return_value=self.focus), \
             patch.object(draft,"_run",return_value=json.dumps(value).encode()):
            self.assertEqual(draft.read_native_draft(self.focus,rect=(1,20,200,80))," a\n\nb\n")

    def test_pinned_rect_and_guard_rejection_never_dispatch(self):
        with patch.object(draft,"current_focus",return_value=self.focus), \
             patch.object(draft,"_native_composer") as native, patch.object(draft,"_run") as run:
            def refuse():
                raise draft.DraftRejected("focus_changed")
            with self.assertRaises(draft.DraftRejected):
                draft.paste_draft("synthetic",window_id=27,expected_title=self.focus.title,
                                  rect=(1,20,200,80),before_dispatch=refuse)
        native.assert_not_called()
        run.assert_not_called()

    def test_changed_focus_or_pid_reuse_never_dispatches(self):
        for changed in (draft.Focus(28,28,"내 테스트방",1040,"19"),
                        draft.Focus(27,27,"내 테스트방",1040,"20")):
            with self.subTest(changed=changed), patch.object(draft,"current_focus",side_effect=[self.focus,changed]), \
                 patch.object(draft,"_native_composer",return_value=(1,20,200,80)), patch.object(draft,"_run") as run:
                with self.assertRaises(draft.DraftRejected):
                    self.run_draft()
                run.assert_not_called()

    def test_mismatch_and_control_lines_do_not_touch_clipboard(self):
        with patch.object(draft,"current_focus",return_value=self.focus), \
             patch.object(draft,"temporary_clipboard") as clip,patch.object(draft,"_run") as run:
            with self.assertRaises(draft.DraftRejected):
                draft.paste_draft("안녕",window_id=28,expected_title=self.focus.title)
            for value in ("안\r녕","안\t녕","테스트\x00"," \n","한"*1024):
                with self.assertRaises(draft.DraftRejected):
                    self.run_draft(value)
            clip.assert_not_called()
            run.assert_not_called()

    def test_dispatch_uncertainty_is_never_retried(self):
        for error,kind in [(draft.DesktopError("timeout"),draft.DraftUnconfirmed),
            (draft.DesktopCommandError("fixture",kind="exit",returncode=90),draft.DraftRejected),
            (draft.DesktopCommandError("fixture",kind="exit",returncode=97),draft.DraftUnconfirmed)]:
            with self.subTest(error=error),patch.object(draft,"current_focus",return_value=self.focus), \
                 patch.object(draft,"_native_composer",return_value=(1,20,200,80)), \
                 patch.object(draft,"_run",side_effect=error) as run:
                with self.assertRaises(kind):
                    self.run_draft()
                run.assert_called_once()

    def test_post_write_focus_loss_is_uncertain_and_no_retry(self):
        with patch.object(draft,"current_focus",side_effect=[self.focus]*3+[draft.DraftRejected("focus lost")]), \
             patch.object(draft,"_run") as run:
            with self.assertRaises(draft.DraftUnconfirmed):
                draft.paste_draft("합성",window_id=27,expected_title=self.focus.title,rect=(1,20,200,80))
            run.assert_called_once()

    def test_direct_read_native_value_no_keys_clipboard_or_untrusted_data(self):
        with patch.object(draft,"current_focus",return_value=self.focus), \
             patch.object(draft,"_run",return_value='"합성 초안"'.encode()) as run, \
             patch.object(draft,"temporary_clipboard") as clip:
            self.assertEqual(draft.read_native_draft(self.focus,rect=(1,20,200,80)),"합성 초안")
        run.assert_called_once_with("wine","/opt/kakao/kakao-accessibility.exe","read_room_draft",
                                    self.focus.title,"1,20,200,80",expected_xid=27,timeout=4)
        clip.assert_not_called()
        for bad in (b"not-json",b'{"value":"wrong"}',b'"bad\\rline"',b'"'+b"x"*600+b'"'):
            with patch.object(draft,"current_focus",return_value=self.focus),patch.object(draft,"_run",return_value=bad):
                with self.assertRaises(draft.DraftRejected):
                    draft.read_native_draft(self.focus,rect=(1,20,200,80))

    def test_clipboard_uses_utf8_and_releases_after_failure(self):
        # 목적: 실패가 생겨도 임시 클립보드 소유자가 종료되고 원문이 인자로 노출되지 않음.
        # 방법: xclip의 stdin, UTF-8 요청, 예외 뒤 소유자 종료를 모의 검증.
        data = "한글 확인".encode()
        process = MagicMock()
        process.poll.return_value = None
        with patch.object(draft.subprocess, "Popen", return_value=process) as popen, \
             patch.object(draft, "_run", return_value=data) as lookup:
            with self.assertRaisesRegex(RuntimeError, "fixture"):
                with draft.temporary_clipboard(data):
                    raise RuntimeError("fixture")
        self.assertIn("UTF8_STRING", popen.call_args.args[0])
        self.assertNotIn(data.decode(), popen.call_args.args[0])
        process.stdin.write.assert_called_once_with(data)
        lookup.assert_called_once()
        process.terminate.assert_called_once()

    def test_clipboard_lease_rejects_replaced_payload_and_never_restores_prior_value(self):
        # 목적/방법: 임시 준비 뒤 외부 선택 값이 들어온 경우 읽기
        # 검증만 실패하고 이전 값을 재설정하거나 외부 선택을 지우지 않는다.
        payload="한글🩷".encode()
        process=MagicMock()
        process.poll.return_value=None
        with (patch.object(draft.subprocess,"Popen",return_value=process) as popen,
              patch.object(draft,"_run",side_effect=[payload,b"other owner"]) as lookup):
            with draft.temporary_clipboard(payload) as verify:
                with self.assertRaisesRegex(draft.DraftRejected,"utf8_clipboard_payload_unverified"):
                    verify()
        popen.assert_called_once()
        self.assertEqual(lookup.call_count,2)
        self.assertTrue(all("-out" in call.args and "-in" not in call.args for call in lookup.call_args_list))
        process.terminate.assert_called_once()

    def test_clipboard_lease_detects_loss_during_final_focus_guard(self):
        # 목적/방법: UTF-8 값은 일치했으나 눈앞에서 원래 선택 프로세스가
        # 종료되었다면 더는 자신의 페이로드라고 사용하지 않는다.
        payload=b"fixture"
        process=MagicMock()
        process.poll.return_value=None
        def focus_guard():
            process.poll.return_value=0
        with (patch.object(draft.subprocess,"Popen",return_value=process),
              patch.object(draft,"_run",return_value=payload)):
            with draft.temporary_clipboard(payload) as verify:
                with self.assertRaisesRegex(draft.DraftRejected,"utf8_clipboard_payload_unverified"):
                    verify(guard=focus_guard)
        process.terminate.assert_not_called()

    def test_remote_display_and_installer_do_not_pass_guard(self):
        # 목적: 컨테이너의 실제 로컬 X 세션 및 채팅창만 대상으로 함.
        # 방법: 원격 DISPLAY와 설치 창 제목을 각각 공급해 거부 확인.
        with patch.dict(os.environ, {"DISPLAY": "another-host:99"}), patch.object(draft, "_run") as run:
            with self.assertRaises(draft.DraftRejected):
                self.run_draft()
            run.assert_not_called()
        with patch.dict(os.environ, {"DISPLAY": ":99"}), patch.object(
            draft, "_run", side_effect=[b"27", b"27", b"KakaoTalk Setup", b"1040"]
        ), patch.object(draft, "_proc_identity") as identify:
            with self.assertRaises(draft.DraftRejected):
                draft.current_focus()
            identify.assert_not_called()

    def test_kakao_process_owner_and_real_image_are_required(self):
        # 목적: 이름만 닮은 프로세스나 같은 제목의 다른 프로그램을 거부.
        # 방법: Wine 방식의 경로 및 다른 프로세스·UID로 /proc 응답을 대체.
        from io import BytesIO
        from types import SimpleNamespace

        class FakeProc:
            image = rb"C:\Kakao\KakaoTalk\bin\KakaoTalkUI.exe"
            owner = os.geteuid()

            def __truediv__(self, _):
                return self

            def stat(self):
                return SimpleNamespace(st_uid=self.owner)

            def open(self, _):
                return BytesIO(self.image + b"\0--arg\0")

            def read_text(self):
                return "1040 (KakaoTalkUI.e) " + " ".join(["S"] + ["0"] * 18 + ["19"])

        proc = FakeProc()
        with patch.object(draft, "Path", return_value=proc):
            self.assertEqual(draft._proc_identity(1040), "19")
            proc.image = b"other-editor"
            with self.assertRaises(draft.DraftRejected):
                draft._proc_identity(1040)
            proc.owner += 1
            with self.assertRaises(draft.DraftRejected):
                draft._proc_identity(1040)
