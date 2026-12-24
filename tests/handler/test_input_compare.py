"""Synthetic coverage for the real authenticated Wine input comparison."""
import json
import time
import unittest
from copy import deepcopy
from unittest.mock import Mock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import main
from app.desktop.desktop_control import DesktopError
from app.handler.input_compare import _receipt, compare_inputs
from app.handler.tab_jobs import TabJobs

PATH="/v1/desktop/chat-send/accessibility/input-compare"
A={"Authorization":"Bearer a"}
B={"Authorization":"Bearer b"}


def receipt():
    before={"foreground":True,"win32_focus":True,"uia_focus":True,"standard_edit":True,
            "uia_role":50004,"value":0,"name":-1,"text":0,"win32":0}
    after={**before,"value":1,"text":1,"win32":1}
    target={"before":before,"after":after,"select_sent":True,"input_sent":True,
            "clipboard_prepared":False,"clipboard_exact":False,"clipboard_after_select":False,
            "attempted":True}
    kakao=deepcopy(target)
    kakao["after"].update(value=0,text=-1,win32=-1,standard_edit=False)
    return {"notepad":target,"kakao":kakao,"restored":True,"cleanup":True}


class CompareTests(unittest.TestCase):
    def test_before_after_are_observation_not_dispatch_success(self):
        r=receipt()
        self.assertEqual(_receipt(json.dumps(r).encode()),r)
        self.assertTrue(r["kakao"]["input_sent"])
        self.assertEqual(r["kakao"]["after"]["value"],0)

    def test_reject_private_extra_fields_bad_types_and_oversize(self):
        for mutate in (
            lambda r:r.update(raw_clipboard="private"),
            lambda r:r["kakao"].update(message="private"),
            lambda r:r["kakao"]["after"].update(value="private"),
            lambda r:r["kakao"]["after"].update(value=True),
            lambda r:r["kakao"]["after"].update(uia_role=-100),
            lambda r:r.update(cleanup=1),
        ):
            r=receipt();mutate(r)
            with self.assertRaisesRegex(DesktopError,"input_compare_receipt_invalid"):
                _receipt(json.dumps(r).encode())
        for raw in [b"garbage not a receipt",b" " * 4097]:
            with self.assertRaisesRegex(DesktopError,"input_compare_receipt_invalid"):
                _receipt(raw)

    def setUp(self):
        self.shell=Mock(id=123)
        self.active=Mock()
        self.active.focused_search.return_value=(
            {"bounds":[440,80,400,640]},[16,122,83,164,19,50004,0,1,0,0,48])
        self.enterContext(patch("app.handler.input_compare._main_shell",return_value=self.shell))
        self.enterContext(patch("app.handler.input_compare.ActiveMain",return_value=self.active))
        self.invalidate=Mock()
        self.authorize=Mock()
        self.native=self.enterContext(patch("app.handler.input_compare._run",
                                            return_value=json.dumps(receipt()).encode()))

    def test_fixed_all_cases_single_helper_bound_to_main_and_exact_search(self):
        for case,name in [("keys","abc"),("keys_korean","ㅁㅅㅋㅋ"),("paste_ascii","xyz"),("paste_korean","ㅁㅅㅋㅋ")]:
            self.native.reset_mock();self.active.reset_mock();self.invalidate.reset_mock()
            result=compare_inputs(case,self.authorize,invalidate=self.invalidate)
            self.active.focused_search.assert_called_once_with(name)
            self.native.assert_called_once_with("wine","/opt/kakao/kakao-accessibility.exe",
                "diagnose_input_compare",case,"562,163,726,182",timeout=40,expected_xid=123)
            self.assertEqual(self.invalidate.call_count,2)
            self.assertTrue(result["same_active_main"])
            self.assertEqual(result["kakao"]["after"]["value"],0)

    def test_reject_unfocused_or_unknown_case_without_helper(self):
        with self.assertRaisesRegex(DesktopError,"input_compare_case_invalid"):
            compare_inputs("arbitrary",self.authorize)
        self.active.focused_search.side_effect=DesktopError("search_focus_unverified")
        with self.assertRaisesRegex(DesktopError,"search_focus_unverified"):
            compare_inputs("keys",self.authorize)
        self.native.assert_not_called()

    def test_native_uncertainty_never_repeats(self):
        self.native.side_effect=DesktopError("diagnostic helper timed out")
        with self.assertRaises(DesktopError):
            compare_inputs("keys",self.authorize,invalidate=self.invalidate)
        self.native.assert_called_once()
        self.assertEqual(self.invalidate.call_count,2)

    def test_unrestored_active_window_reported_not_hidden(self):
        self.active.guard.side_effect=[None,None,DesktopError("navigation_window_changed")]
        r=receipt();r["restored"]=False;self.native.return_value=json.dumps(r).encode()
        outcome=compare_inputs("keys",self.authorize)
        self.assertFalse(outcome["restored"])
        self.assertFalse(outcome["same_active_main"])


class CompareRouteTests(unittest.TestCase):
    def setUp(self):
        self.client=TestClient(main.app)
        def auth(token):
            if token not in {A["Authorization"],B["Authorization"]}:
                raise HTTPException(status_code=401,detail={"code":"viewer_session_required"})
        self.enterContext(patch.object(main,"_tab_jobs",TabJobs()))
        self.enterContext(patch.object(main,"authorize_viewer_session",side_effect=auth))

    def test_auth_fixed_case_no_arbitrary_fields_deferred_only(self):
        with patch.object(main,"compare_inputs") as compare:
            self.assertEqual(self.client.post(PATH+"?deferred=true",json={"case":"keys"}).status_code,401)
            self.assertEqual(self.client.post(PATH,headers=A,json={"case":"keys"}).status_code,422)
            for data in ({"case":"arbitrary"},{"case":"keys","text":"injection"},{"case":"keys","hwnd":1}):
                self.assertEqual(self.client.post(PATH+"?deferred=true",headers=A,json=data).status_code,422)
            compare.assert_not_called()

    def test_poll_receives_same_observation_and_never_dispatches_again(self):
        for case in ["keys","keys_korean","paste_ascii","paste_korean"]:
            with self.subTest(case=case):
                result={"state":"input_comparison_observed","case":case,**receipt()}
                with patch.object(main,"compare_inputs",return_value=result) as compare:
                    start=self.client.post(PATH+"?deferred=true",headers=A,json={"case":case})
                    self.assertEqual(start.status_code,202);url="/v1/desktop/chat-send/tab-job/"+start.json()["job_id"]
                    self.assertEqual(self.client.get(url,headers=B).status_code,404)
                    for _ in range(50):
                        r=self.client.get(url,headers=A)
                        if r.status_code!=202:break
                        time.sleep(.02)
                    self.assertEqual(r.status_code,200)
                    self.assertEqual(r.json(),result)
                    self.assertEqual(r.headers["cache-control"],"no-store")
                    self.assertEqual(self.client.get(url,headers=A).json(),result)
                    compare.assert_called_once()
                    self.assertEqual(compare.call_args.args[0],case)
