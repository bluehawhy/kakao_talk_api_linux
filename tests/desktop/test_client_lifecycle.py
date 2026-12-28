"""App lifecycle must target one verified installed executable only."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from contextlib import nullcontext
from unittest import TestCase
from unittest.mock import patch, MagicMock
from app.desktop import client_lifecycle as life
from app.install import reinstall
from app import main

class LifecycleTests(TestCase):
    def test_process_mapping(self):
        with TemporaryDirectory() as d:
            root=Path(d)
            client=root/"KakaoTalkUI.exe"
            client.touch()
            proc=root/"123";proc.mkdir()
            (proc/"comm").write_text("KakaoTalkUI.exe\n")
            st=client.stat()
            maps=proc/"maps"
            maps.write_text(f"123-456 r-xp 00000000 {os.major(st.st_dev):x}:{os.minor(st.st_dev):x} {st.st_ino} {client}\n")
            self.assertEqual(life.process_state(client,root),"running")
            self.assertTrue(life.mapped_client_pid(client,123,root))
            self.assertFalse(life.mapped_client_pid(client,124,root))
            maps.write_text("123-456 r-xp 00000000 00:00 0 /other\n")
            self.assertEqual(life.process_state(client,root),"unknown")
            self.assertFalse(life.mapped_client_pid(client,123,root))
            (proc/"comm").write_text("unrelated.exe")
            self.assertEqual(life.process_state(client,root),"stopped")

    def test_window_without_owned_process_is_unknown(self):
        with patch.object(life,"process_state",return_value="stopped"), patch.object(life,"DesktopControl") as desktop:
            desktop.return_value.observe_kakao_windows.return_value="client"
            self.assertEqual(life.observe(Path("/client"))["state"],"unknown")

    def test_running_client_with_missed_title_search_has_independent_window_receipt(self):
        with patch.object(life,"process_state",return_value="running"),patch.object(life,"DesktopControl") as desktop, \
                patch.object(life,"mapped_main_window",return_value=True) as background:
            desktop.return_value.observe_kakao_windows.return_value="none"
            self.assertEqual(life.observe(Path("/client")),{"state":"running","window_ready":True})
            background.assert_called_once_with(Path("/client"),desktop.return_value)
            background.return_value=False
            self.assertEqual(life.observe(Path("/client")),{"state":"running","window_ready":False})
            desktop.return_value.observe_kakao_windows.return_value="setup";background.reset_mock()
            self.assertEqual(life.observe(Path("/client"))["state"],"unknown")
            background.assert_not_called()

    def test_exact_mapped_main_window_rechecks_ownership_without_focus(self):
        main=MagicMock();main.focus.pid=123
        desktop=MagicMock()
        with patch("app.desktop.window_switch._measure",return_value=main) as measure, \
                patch.object(life,"mapped_client_pid",return_value=True) as mapped:
            self.assertTrue(life.mapped_main_window(Path("/client"),desktop))
            mapped.assert_called_once_with(Path("/client"),123)
            self.assertEqual(measure.call_count,2);desktop.assert_not_called()
            mapped.return_value=False
            self.assertFalse(life.mapped_main_window(Path("/client"),desktop))
            mapped.return_value=True;measure.side_effect=[main,MagicMock()]
            self.assertFalse(life.mapped_main_window(Path("/client"),desktop))

    def test_restart_stops_then_launches_same_executable(self):
        client=Path("/prefix/drive_c/KakaoTalkUI.exe")
        with patch.object(life,"desktop_transaction",return_value=nullcontext()), \
             patch.object(life.reinstall,"installed_package",return_value=MagicMock(client=client)), \
             patch.object(life,"observe",return_value={"state":"running","window_ready":True}), \
             patch.object(life,"wait_state",side_effect=[{"state":"stopped"},{"state":"stopped"},{"state":"running","window_ready":True}]), \
             patch.object(life.reinstall,"stop_client") as stop, \
             patch.object(life.subprocess,"Popen") as popen:
            mark,guard,invalidate=MagicMock(),MagicMock(),MagicMock()
            result=life.operate(Path("/prefix"),"restart",mark,guard,invalidate)
            self.assertEqual(result["state"],"running")
            stop.assert_called_once_with(client,expect_running=True)
            self.assertEqual(popen.call_args.args[0],["wine",str(client)])
            invalidate.assert_called_once()
            self.assertEqual(mark.call_args_list[-1].args,("complete","process_running"))

    def test_unknown_identity_never_stops_or_starts(self):
        with patch.object(life,"desktop_transaction",return_value=nullcontext()), \
             patch.object(life.reinstall,"installed_package"), \
             patch.object(life,"observe",return_value={"state":"unknown"}), \
             patch.object(life.reinstall,"stop_client") as stop, patch.object(life.subprocess,"Popen") as launch:
            with self.assertRaisesRegex(reinstall.ReinstallError,"client_identity_unverified"):
                life.operate(Path("/prefix"),"restart",MagicMock(),MagicMock(),MagicMock())
            stop.assert_not_called();launch.assert_not_called()

    def test_failed_stop_never_launches(self):
        with patch.object(life,"desktop_transaction",return_value=nullcontext()), \
             patch.object(life.reinstall,"installed_package"), \
             patch.object(life,"observe",return_value={"state":"running"}), \
             patch.object(life.reinstall,"stop_client",side_effect=reinstall.ReinstallError("client_stop_timeout")), \
             patch.object(life.subprocess,"Popen") as launch:
            with self.assertRaisesRegex(reinstall.ReinstallError,"client_stop_timeout"):
                life.operate(Path("/prefix"),"restart",MagicMock(),MagicMock(),MagicMock())
            launch.assert_not_called()

    def test_start_is_noop_if_running(self):
        with patch.object(life,"desktop_transaction",return_value=nullcontext()), \
             patch.object(life.reinstall,"installed_package"), \
             patch.object(life,"observe",return_value={"state":"running","window_ready":True}), \
             patch.object(life.subprocess,"Popen") as launch:
            self.assertEqual(life.operate(Path("/prefix"),"start",MagicMock(),MagicMock(),MagicMock())["state"],"running")
            launch.assert_not_called()

    def test_authenticated_route_rejects_unauthorized_and_busy(self):
        from fastapi.testclient import TestClient
        from fastapi import HTTPException
        from uuid import uuid4
        client=TestClient(main.app)
        body={"action":"restart","request_id":str(uuid4()),"confirm":"KAKAO_CLIENT_ONLY"}
        with patch.object(main,"authorize_viewer_session",side_effect=HTTPException(401)), \
             patch.object(main,"lifecycle_allowed") as available:
            self.assertEqual(client.post("/v1/kakao/lifecycle",json=body).status_code,401)
            self.assertEqual(client.get("/v1/kakao/lifecycle").status_code,401)
            available.assert_not_called()
        with patch.object(main,"authorize_viewer_session"), patch.object(main,"lifecycle_busy",return_value=True):
            self.assertEqual(client.post("/v1/kakao/lifecycle",json=body).status_code,409)

    def test_stopped_state_verified_before_mark(self):
        client=Path("/prefix/KakaoTalkUI.exe")
        with patch.object(life,"desktop_transaction",return_value=nullcontext()), \
             patch.object(life.reinstall,"installed_package",return_value=MagicMock(client=client)), \
             patch.object(life,"observe",return_value={"state":"running"}), \
             patch.object(life.reinstall,"stop_client"), \
             patch.object(life,"wait_state",side_effect=reinstall.ReinstallError("client_stop_unconfirmed")):
            mark=MagicMock()
            with self.assertRaisesRegex(reinstall.ReinstallError,"client_stop_unconfirmed"):
                life.operate(Path("/prefix"),"stop",mark,MagicMock(),MagicMock())
            mark.assert_not_called()
