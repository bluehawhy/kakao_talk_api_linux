"""Production LIVE-03 route, with native-only synthetic receipts."""
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4
from fastapi.testclient import TestClient

from app import main
from app.handler import live_search_check as checks
from app.handler.closed_room_target import Shell
from app.desktop.desktop_control import DesktopError

GEO=(0,0,400,640)
SHELL=Shell(8,15,"fixture-process","카카오톡",400,640)
EDIT=[16,122,83,164,19,50004,0,1,0,0,48|1024|16384]
ROW=[20,82,114,304,70,50007,0,1,4,0,48|2048|65536]
ALT=[21,82,184,304,70,50007,0,1,5,0,48|8192]


class LiveSearchUiaTests(TestCase):
    def setUp(self):
        self.desktop=Mock()
        self.worker=checks.LiveSearchCheck(self.desktop)
        self.active=self.enterContext(patch.object(checks,"ActiveMain")).return_value
        self.active.geometry=GEO
        self.active.shell=SHELL
        self.active.identity=(80,90)
        self.active.action_attempted=False
        self.active.query_input_attempted=True
        self.active.ensure_tab.return_value=1
        self.active.read.return_value="chats"
        self.frame={"bounds":list(GEO),"rows":[EDIT,ROW,ALT]}
        self.active.query.return_value=self.frame
        self.active.verify_query.return_value=self.frame
        self.active.snapshot_names.return_value={
            **self.frame,"_native_view":"chats",
            "names":[{"id":20,"status":"read","source":"uia_current_name","name":"합성검색, 가상 미리보기, 오전 9:00"},
                     {"id":21,"status":"read","source":"uia_current_name","name":"다른방, 합성검색, 오전 9:00"}]}
        self.enterContext(patch.object(checks,"_main_shell",return_value=SHELL))
        self.enterContext(patch.object(main,"_live_search",self.worker))
        self.enterContext(patch.object(main,"authorize_viewer_session"))
        self.enterContext(patch.object(checks.time,"sleep"))
        self.legacy=self.enterContext(patch.object(self.worker,"run",side_effect=AssertionError("legacy/OCR path called")))
        self.client=TestClient(main.app)
    def post(self,stage,auth="Bearer owner",**fields):
        return self.client.post("/v1/desktop/chat-send/live-search",headers={"Authorization":auth},json={"stage":stage,**fields})

    def begin(self):
        r=self.post("tab")
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual("tab_verified",r.json()["state"])
        return r.json()["tab_ticket"]

    def query(self,token,request=None):
        return self.post("query",tab_ticket=token,query="합성검색",request_id=str(request or uuid4()))

    def test_legacy_keyboard_stage_refused_before_any_dispatch(self):
        result=self.post("keyboard_chats",request_id=str(uuid4()))
        self.assertEqual(409,result.status_code)
        self.assertEqual("uia_only_ocr_disabled",result.json()["detail"]["code"])
        self.legacy.assert_not_called()
        self.desktop.press.assert_not_called()

    def test_numbered_native_receipts_never_use_legacy_ocr_or_query(self):
        self.active.view.return_value="chats"
        self.active.focused_query.return_value=True
        with patch.object(self.worker,"_view",side_effect=AssertionError("OCR must not run")), \
             patch.object(self.worker,"_query",side_effect=AssertionError("legacy input must not run")), \
             patch.object(self.worker,"_snapshot",side_effect=AssertionError("pixel capture must not run")):
            binding={"scope":"main","foreground":True,"x11_window":SHELL.id,"hwnd":80,"win32_pid":90}
            self.assertEqual("chats",self.worker._number_view(SHELL,GEO,Mock(),binding=binding))
            self.assertEqual((80,90),self.active.identity)
            self.assertEqual({"state":"query_verified"},self.worker._number_input(SHELL,GEO,Mock(),"합성검색"))
        self.active.focused_query.assert_called_once()

    def test_production_three_stages_no_pixels_or_ocr(self):
        token=self.begin()
        q=self.query(token)
        self.assertEqual(q.status_code,200,q.text)
        self.assertEqual("query_verified",q.json()["state"])
        result=self.post("results",tab_ticket=token,query_ticket=q.json()["query_ticket"])
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json()["state"],"results_exact")
        self.assertEqual(result.json()["exact_rows"],[1])
        self.assertEqual(result.json()["visible_rows"],2)
        self.desktop.screenshot_png.assert_not_called()
        self.desktop.click.assert_not_called()
        self.active.query.assert_called_once()
        self.assertEqual(2,self.active.verify_query.call_count)
        self.legacy.assert_not_called()

    def test_value_only_result_uses_single_current_name_capture_after_list_redraw(self):
        token=self.begin()
        q=self.query(token)
        # Value probe observed an older two-row list. Current Name capture
        # has a changed, one-row filtered list with the same search edit.
        current=[25,82,122,304,64,50007,0,1,0,0,0]
        self.active.snapshot_names.return_value={
            "bounds":list(GEO),"rows":[EDIT,current],"_native_view":"chats",
            "names":[{"id":25,"status":"read","source":"uia_current_name",
                      "name":"합성검색, 미리보기, 오전 9:00"}]}
        result=self.post("results",tab_ticket=token,query_ticket=q.json()["query_ticket"])
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json()["state"],"results_exact")
        self.assertEqual(result.json()["visible_rows"],1)
        self.assertEqual(result.json()["exact_rows"],[1])
        self.assertNotIn("미리보기",result.text)
        self.desktop.screenshot_png.assert_not_called()
        self.active.query.assert_called_once()

    def test_fresh_filtered_list_receipt_is_private_and_revalidated(self):
        token=self.begin()
        list_proof=("private-fixture",)
        self.active.query.return_value={**self.frame,"_query_list_proof":list_proof}
        self.active.verify_query.return_value={**self.frame,
            "_open_result_names":{tuple(ROW[1:6]):"exact",tuple(ALT[1:6]):"different"}}
        query=self.query(token)
        self.assertEqual(query.status_code,200,query.text)
        data=query.json()
        self.assertEqual("fresh_uia_filtered_results",data["evidence"])
        self.assertEqual("native_unicode_keys",data["input_transport"])
        self.assertNotIn("private-fixture",query.text)
        self.assertEqual(self.worker.tabs[token].result.list_proof,list_proof)
        result=self.post("results",tab_ticket=token,query_ticket=data["query_ticket"])
        self.assertEqual(result.json()["state"],"results_exact")
        self.assertEqual(self.active.verify_query.call_count,2)
        for call in self.active.verify_query.call_args_list:
            self.assertEqual(call.kwargs["list_proof"],list_proof)
            self.assertFalse(call.kwargs["recover"])
        self.active.query.assert_called_once()
        self.active.snapshot_names.assert_not_called()  # already rechecked in verify_query

    def test_stale_filtered_receipt_stops_results_without_retyping(self):
        token=self.begin()
        self.active.query.return_value={**self.frame,"_query_list_proof":("fixture",)}
        data=self.query(token).json()
        self.active.verify_query.side_effect=DesktopError("search_text_unverified")
        denied=self.post("results",tab_ticket=token,query_ticket=data["query_ticket"])
        self.assertEqual(denied.status_code,409)
        self.active.query.assert_called_once()
        self.active.snapshot_names.assert_not_called()

    def test_verified_resize_updates_tab_and_query_receipts(self):
        bigger=Shell(SHELL.id,SHELL.pid,SHELL.process_start,SHELL.title,1280,800)
        def resize_during_query(*_args):
            self.active.shell=bigger
            self.active.geometry=(0,0,1280,800)
            return {**self.frame,"bounds":[0,0,1280,800],"rows":[[*EDIT[:3],980,*EDIT[4:]],ROW,ALT]}
        token=self.begin()
        self.active.query.side_effect=resize_during_query
        result=self.query(token).json()
        self.assertEqual([400,640],result["initial_client_size"])
        self.assertEqual([1280,800],result["client_size"])
        book=self.worker.tabs[token]
        self.assertEqual(bigger,book.shell)
        self.assertEqual((0,0,1280,800),book.geometry)
        self.assertEqual(980,book.result.edit[2])

    def test_existing_exact_not_claimed_as_new_input(self):
        token=self.begin()
        self.active.query_input_attempted=False
        q=self.query(token)
        self.assertEqual(q.json()["state"],"query_already_exact")
        self.assertNotIn("query_ticket",q.json())

    def test_cross_session_and_replay_rejected(self):
        token=self.begin()
        denied=self.post("query",auth="Bearer other",tab_ticket=token,query="합성검색",request_id=str(uuid4()))
        self.assertEqual(409,denied.status_code)
        request=uuid4()
        self.query(token,request)
        self.assertEqual(409,self.query(token,request).status_code)
        self.active.query.assert_called_once()

    def test_changed_query_does_not_scan_or_select(self):
        token=self.begin()
        q=self.query(token)
        self.active.verify_query.side_effect=DesktopError("search_value_mismatch")
        result=self.post("results",tab_ticket=token,query_ticket=q.json()["query_ticket"])
        self.assertEqual(result.status_code,409)
        self.active.snapshot_names.assert_not_called()

    def test_empty_no_rows_not_proven_by_ocr(self):
        token=self.begin()
        q=self.query(token)
        self.active.verify_query.return_value={"bounds":list(GEO),"rows":[EDIT]}
        self.active.snapshot_names.return_value={"bounds":list(GEO),"rows":[EDIT],"_native_view":"chats","names":[]}
        result=self.post("results",tab_ticket=token,query_ticket=q.json()["query_ticket"])
        self.assertEqual("results_unconfirmed",result.json()["state"])

    def test_ambiguous_or_missing_names_never_certify_exact(self):
        token=self.begin()
        q=self.query(token)
        self.active.snapshot_names.return_value["names"][1]={"id":21,"status":"unavailable"}
        result=self.post("results",tab_ticket=token,query_ticket=q.json()["query_ticket"])
        self.assertEqual("results_unconfirmed",result.json()["state"])
