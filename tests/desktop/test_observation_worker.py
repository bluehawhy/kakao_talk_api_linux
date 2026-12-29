"""Read-only Wine observation pooling; no native GUI or real messages."""
from collections import OrderedDict
from unittest import TestCase
from unittest.mock import Mock, patch
from app.desktop import observation_worker as worker
from app.handler.favorite_request import ROOM_DEADLINE,bounded_room_timeout
import subprocess
import time

class ObservationWorkerTests(TestCase):
    def setUp(self):
        self.env={"KAKAO_EXPECTED_XID":"11","KAKAO_UIA_WORKER":"1","DISPLAY":":1","WINEPREFIX":"synthetic"}
        self.args=(*worker._PROGRAM,"inspect_names_panel","채팅")
        self.enterContext(patch.object(worker,"_workers",OrderedDict()))
        self.enterContext(patch.object(worker,"_retry_after",0.0))
        self.child=Mock()
        self.child.poll.return_value=None
        self.launch=self.enterContext(patch.object(worker.subprocess,"Popen",return_value=self.child))
        self.exchange=self.enterContext(patch.object(worker,"_exchange",return_value=(0,b"synthetic")))
    def test_only_allowed_pure_reads_pooled_same_context(self):
        a=worker.observe(self.args,self.env,2.0)
        b=worker.observe(self.args,self.env,2.0)
        self.assertEqual(a.stdout,b.stdout)
        self.launch.assert_called_once()
        self.assertEqual(self.exchange.call_count,2)
        for mode in ("favorite_search_write","favorite_search_open","favorite_search_clear","favorite_search_relocated_clear","direct_room_keys","click_room_send_button","window_maximize"):
            self.assertIsNone(worker.observe((*worker._PROGRAM,mode,"synthetic","none"),self.env,2.0))
        self.assertIsNone(worker.observe(self.args,{**self.env,"KAKAO_MAIN_CONTEXT_XID":"12"},2.0))
        self.assertIsNone(worker.observe(self.args,{**self.env,"KAKAO_UIA_WORKER":"0"},2.0))
        self.assertEqual(self.exchange.call_count,2)
    def test_recent_bootstrap_mode_reuses_read_only_worker_and_propagates_refusal(self):
        worker.observe(self.args,self.env,2.0)
        self.exchange.return_value=(95,b"")
        result=worker.observe((*worker._PROGRAM,"inspect_recent_panel","가"),self.env,2.0)
        self.assertEqual(result.returncode,95)
        self.assertEqual(result.stdout,b"")
        self.launch.assert_called_once()
        self.assertEqual(self.exchange.call_count,2)
        self.assertIsNone(worker.observe((*worker._PROGRAM,"inspect_recent_panel","가","extra"),self.env,2.0))
        self.assertEqual(self.exchange.call_count,2)

    def test_worker_start_failure_and_timeout(self):
        self.launch.side_effect=OSError("synthetic")
        self.assertIsNone(worker.observe(self.args,self.env,2.0))
        self.assertGreater(worker._retry_after,time.monotonic())
        worker._retry_after=0.0
        self.launch.side_effect=None
        self.exchange.side_effect=TimeoutError()
        with self.assertRaises(subprocess.TimeoutExpired):
            worker.observe(self.args,self.env,1.)
        self.child.kill.assert_called_once()
        self.assertFalse(worker._workers)
    def test_deadline_never_expands_budget(self):
        token=ROOM_DEADLINE.set(time.monotonic()+0.15)
        try:
            self.assertGreater(bounded_room_timeout(3.),0.)
            self.assertLessEqual(bounded_room_timeout(3.),.15)
            self.assertLessEqual(bounded_room_timeout(.02),.02)
        finally: ROOM_DEADLINE.reset(token)
        self.assertEqual(bounded_room_timeout(3.),3.)
        token=ROOM_DEADLINE.set(time.monotonic()-1.)
        try: self.assertEqual(bounded_room_timeout(3.),0.)
        finally: ROOM_DEADLINE.reset(token)
