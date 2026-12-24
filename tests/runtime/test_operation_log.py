from contextlib import redirect_stdout
from io import StringIO
import json
from subprocess import CompletedProcess, TimeoutExpired
import unittest
from unittest.mock import patch

from app.handler import auto_self_room
from app.desktop import desktop_control
from app.runtime.operation_log import Event, Reason, Step, emit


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


def trace_rows(output):
    return [json.loads(row.removeprefix("KAKAO_TRACE ")) for row in output.splitlines()
            if row.startswith("KAKAO_TRACE ")]


class TraceTests(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_jobs_share_nested_trace_without_crossing_requests(self):
        # 목적: 동시에 처리되는 요청별 로그를 분리하고 중첩 검색은 전송과 같은 ID를 사용.
        # 방법: 중첩 함수를 가진 요청을 둘 다 일시중지한 뒤 동시에 재개.
        import asyncio
        from app.runtime.operation_log import Outcome, Phase, conclude, phase, traced

        @traced(Step.SEARCH)
        async def search():
            with phase(Phase.VERIFY_QUERY_AND_RESULT):
                await asyncio.sleep(0)
                emit(Step.SEARCH, Event.NATIVE_MATCH)

        @traced(Step.SEND)
        async def send():
            with phase(Phase.FIND_TARGET):
                await search()
            conclude(Outcome.DISPATCH_UNCONFIRMED)

        out = StringIO()
        with redirect_stdout(out):
            await asyncio.gather(send(), send())
        groups = {}
        for row in trace_rows(out.getvalue()):
            groups.setdefault(row["trace_id"], []).append(row)
        self.assertEqual(len(groups),2)
        for group in groups.values():
            self.assertTrue(all(row["flow"] == "send" for row in group))
            self.assertEqual([row["event"] for row in group],
                             ["run_started", "phase_started", "phase_started",
                              "phase_completed", "phase_completed", "run_finished"])
            self.assertEqual(group[-1]["outcome"],"dispatched_unconfirmed")
            self.assertEqual(sorted(row["seq"] for row in group), [row["seq"] for row in group])
            self.assertTrue(all(row["elapsed_ms"] >= 0 for row in group))

    async def test_background_work_after_http_return_gets_new_trace(self):
        # 목적: 설치 요청이 반환된 뒤 시작하는 백그라운드 작업에 종료된 실행 ID가 재사용되지 않음.
        # 방법: HTTP에 해당하는 실행이 끝난 이후 이벤트로 작업을 시작.
        import asyncio
        from app.runtime.operation_log import Phase, phase, traced

        ready = asyncio.Event()

        @traced(Step.INSTALL)
        async def worker():
            with phase(Phase.REINSTALL_WORKER):
                pass

        async def wait_then_work():
            await ready.wait()
            await worker()

        @traced(Step.INSTALL)
        async def request():
            return asyncio.create_task(wait_then_work())

        out = StringIO()
        with redirect_stdout(out):
            job = await request()
            ready.set()
            await job
        rows = trace_rows(out.getvalue())
        self.assertEqual([row["event"] for row in rows],
                         ["run_started","run_finished","run_started","phase_started",
                          "phase_completed","run_finished"])
        self.assertNotEqual(rows[0]["trace_id"], rows[-1]["trace_id"])

    async def test_nested_error_preserves_deepest_phase_without_leaking_exception(self):
        # 목적: 상위 단계도 실패하더라도 실제 중단 위치와 개인정보가 없는 요약을 남김.
        # 방법: 중첩 검색 단계에 민감문자열이 든 예외를 던지고 최종 로그를 검사.
        from app.runtime.operation_log import Phase, phase, traced

        @traced(Step.SEARCH)
        def open_room():
            with phase(Phase.VERIFY_QUERY_AND_RESULT):
                raise ValueError("private message content")

        @traced(Step.SEND)
        def send():
            with phase(Phase.FIND_TARGET):
                open_room()

        out = StringIO()
        with redirect_stdout(out), self.assertRaises(ValueError):
            send()
        rows = trace_rows(out.getvalue())
        self.assertNotIn("private", out.getvalue())
        self.assertEqual(rows[-1]["outcome"], "failed")
        self.assertEqual(rows[-1]["failed_phase"], "verify_query_and_result")
        self.assertEqual([row["phase"] for row in rows if row["event"] == "phase_failed"],
                         ["verify_query_and_result", "find_target"])
