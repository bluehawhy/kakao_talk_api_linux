"""UIA-only policy regressions: all data and actions are synthetic."""
import asyncio
import os
import time
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from app import main
from app.runtime.ocr_policy import automated_uia_only, OcrDisabled, require_legacy_ocr
from app.ocr import screen_ocr
from app.install import installer_flow
from app.history import message_history, wine_list_previews


class OcrBoundaryTests(unittest.TestCase):
    def test_scoped_policy_and_container_backstop(self):
        with patch.dict(os.environ, {"KAKAO_CONTAINER_MANAGED":"0"}):
            require_legacy_ocr()
            with automated_uia_only():
                with self.assertRaises(OcrDisabled):
                    require_legacy_ocr()
                with self.assertRaises(OcrDisabled):
                    asyncio.run(asyncio.to_thread(require_legacy_ocr))
            require_legacy_ocr()
        with patch.dict(os.environ, {"KAKAO_CONTAINER_MANAGED":"1"}):
            with self.assertRaises(OcrDisabled):
                require_legacy_ocr()

    def test_engine_and_install_block_before_capture(self):
        desktop=Mock()
        with automated_uia_only(), patch.object(screen_ocr.subprocess,"run") as process:
            with self.assertRaises(OcrDisabled):
                screen_ocr._read(None,language="kor",psm=7,origin=(0,0),scale=(1,1),border=0,deadline=time.monotonic()+1)
            with self.assertRaises(OcrDisabled):
                installer_flow._screen_text(desktop)
            with self.assertRaises(OcrDisabled):
                installer_flow.click_wine_mono_install(desktop)
            process.assert_not_called()
            self.assertEqual(desktop.mock_calls,[])

    def test_http_and_deferred_worker_cannot_run_ocr(self):
        client=TestClient(main.app)
        with patch.object(main,"authorize_viewer_session"),patch.object(main,"DesktopControl") as desktop:
            response=client.get("/v1/desktop/ocr")
            self.assertEqual(response.status_code,409)
            self.assertEqual(response.json()["detail"]["code"],OcrDisabled.code)
            desktop.assert_not_called()
        from app.handler.tab_jobs import TabJobs
        from fastapi.responses import JSONResponse
        with patch.object(main,"authorize_viewer_session"),patch.object(main,"_tab_jobs",TabJobs()),patch.object(main,"_check_accessibility_navigation",side_effect=lambda *_:require_legacy_ocr()):
            headers={"Authorization":"Bearer fixture"}
            response=client.post("/v1/desktop/chat-send/navigation?deferred=true",json={"action":"chat_tab"},headers=headers)
            self.assertEqual(response.status_code,202)
            path="/v1/desktop/chat-send/tab-job/"+response.json()["job_id"]
            for _ in range(150):
                out=client.get(path,headers=headers)
                if out.status_code!=202:break
                time.sleep(.01)
            self.assertEqual(out.status_code,409)
            self.assertEqual(out.json()["detail"]["code"],OcrDisabled.code)

    def test_no_history_or_notice_capture(self):
        archive,reader=Mock(),Mock()
        service=message_history.Service(archive=archive,reader=reader)
        with automated_uia_only():
            service.sync("synthetic-request","synthetic-room",lambda:None)
            archive.fail.assert_called_once_with("synthetic-request",OcrDisabled.code)
            archive.tail.assert_not_called()
            reader.scan.assert_not_called()
            watch=wine_list_previews.PreviewWatch(Mock())
            watch.banner=Mock()
            watch.tick()
            watch.banner.assert_not_called()
