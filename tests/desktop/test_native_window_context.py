"""서버 선택 창만 Wine helper에 전달하는 독립 XID 결합의 회귀 테스트."""
import os
import subprocess
import unittest
from unittest.mock import patch

from app.desktop import desktop_control as c


class NativeWindowContextTests(unittest.TestCase):
    def test_scoped_child_only_receives_server_selected_xid(self):
        # 목적: Win32 HWND나 Linux PID가 아닌 실제 XID를 프로세스별로
        # 전달하고 서로 다른 scope 요청 간 오염을 방지한다.
        with patch.dict(os.environ,{"KAKAO_EXPECTED_XID":"999","KAKAO_MAIN_CONTEXT_XID":"998"}):
            response=subprocess.CompletedProcess([],0,stdout=b"receipt")
            with patch.object(c.subprocess,"run",return_value=response) as run:
                self.assertEqual(c._run("wine","/opt/kakao/kakao-accessibility.exe",
                                        "inspect_room_names","fixture",expected_xid=101,main_xid=202),b"receipt")
                env=run.call_args.kwargs["env"]
                self.assertEqual(env["KAKAO_EXPECTED_XID"],"101")
                self.assertEqual(env["KAKAO_MAIN_CONTEXT_XID"],"202")
                c._run("wine","/opt/kakao/kakao-accessibility.exe","inspect_names","가",expected_xid=202)
                env=run.call_args.kwargs["env"]
                self.assertEqual(env["KAKAO_EXPECTED_XID"],"202")
                self.assertNotIn("KAKAO_MAIN_CONTEXT_XID",env)
                self.assertEqual(os.environ["KAKAO_EXPECTED_XID"],"999")

    def test_invalid_context_never_dispatches(self):
        # 목적: 범용 명령이나 브라우저 제공 임의 HWND를 위한 실행
        # 경로가 생기지 않도록 오직 검증된 서버 XID 허용.
        with patch.object(c.subprocess,"run") as run:
            for bad in (False,0,-1,2**32,"101"):
                with self.assertRaises(c.DesktopError):
                    c._run("wine","/opt/kakao/kakao-accessibility.exe",
                           "inspect_names","가",expected_xid=bad)
            with self.assertRaises(c.DesktopError):
                c._run("xdotool","getactivewindow",expected_xid=101)
            with self.assertRaises(c.DesktopError):
                c._run("wine","/opt/kakao/kakao-accessibility.exe","inspect_room_names","fixture",main_xid=202)
            run.assert_not_called()
