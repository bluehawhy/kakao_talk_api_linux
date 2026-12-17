from contextlib import redirect_stdout
from io import StringIO
import json
from subprocess import CompletedProcess, TimeoutExpired
import unittest
from unittest.mock import patch

from app import auto_self_room, desktop_control
from app.operation_log import Event, Reason, Step, emit


class OperationLogTests(unittest.TestCase):
    def test_only_fixed_categories_are_emitted(self):
        # 목적: 방 이름·본문·자격 증명 같은 임의 문자열이 로그에 들어가지 않음.
        # 방법: 각 필드에 민감 문자열을 직접 넣고 고정 분류 한 줄만 남는지 확인.
        out = StringIO()
        secret = "untrusted credential\nforged log"
        with redirect_stdout(out):
            emit(secret, Event.REJECTED)
            emit(Step.NOTICE, secret)
            emit(Step.NOTICE, Event.REJECTED, reason=secret)
            emit(Step.NOTICE, Event.REJECTED, reason=Reason.NOTICE_LIST_BADGE)
        line, = out.getvalue().splitlines()
        self.assertTrue(line.startswith("KAKAO_OP "))
        self.assertEqual(json.loads(line.removeprefix("KAKAO_OP ")),
                         {"step":"notice", "event":"rejected", "reason":"row_unread_badge_missing"})

    def test_native_helper_failure_is_classified_from_metadata_not_raw_text(self):
        # 목적: 실제 Wine 타임아웃·포커스·접근성·잘못된 값이 각각 구분되고 원문은 기록되지 않음.
        # 방법: subprocess 종료 코드와 예외를 모의하여 고정 분류를 검사.
        fixtures = {
            10:Reason.HELPER_ARGUMENTS, 11:Reason.HELPER_FOREGROUND, 12:Reason.HELPER_FOCUS,
            15:Reason.HELPER_COM, 16:Reason.HELPER_VALUE_MISMATCH, 17:Reason.HELPER_OBJECT,
            18:Reason.HELPER_ROLE, 19:Reason.HELPER_STATE, 20:Reason.HELPER_BOUNDS,
            21:Reason.HELPER_VALUE, 255:Reason.HELPER_UNAVAILABLE,
        }
        for code, reason in fixtures.items():
            with self.subTest(code=code), patch.object(desktop_control.subprocess, "run",
                return_value=CompletedProcess([],code,stdout=b"private output")
            ):
                with self.assertRaises(desktop_control.DesktopCommandError) as error:
                    desktop_control._run("wine", "/helper", "private value")
                self.assertEqual(auto_self_room._native_read_reason(error.exception), reason)
                self.assertNotIn("private", str(error.exception))
        with patch.object(desktop_control.subprocess, "run", side_effect=TimeoutExpired("command",1)):
            with self.assertRaises(desktop_control.DesktopCommandError) as error:
                desktop_control._run("wine", "/helper", "private value")
            self.assertEqual(auto_self_room._native_read_reason(error.exception), Reason.HELPER_TIMEOUT)
        self.assertEqual(auto_self_room._native_read_reason(
            desktop_control.DesktopError("made-up exit code 16")), Reason.HELPER_UNAVAILABLE)
