import unittest
import io
from contextlib import redirect_stdout
from unittest.mock import Mock
from contextlib import nullcontext
from unittest.mock import patch
from fastapi.testclient import TestClient
from fastapi import HTTPException
from app import main


class UiaSearchCountTests(unittest.TestCase):
    def test_search_counts_scoped_rows_without_open_or_send(self):
        # 목적/방법: 접근성 검색만 수행하고 현재 활성 UIA 목록 행을 좌표 소유권에 관계없이 센다.
        rows = [[1,70,122,320,60,50007,0,1,4,0,48|2048|65536],
                [2,70,182,320,60,50007,0,1,4,0,48|2048],
                [3,70,242,320,60,50007,0,1,5,0,8192]]
        data = {"bounds":[0,0,400,640],"total":3,"rows":rows,"name_evidence":[[1,1,0,0,0,0,0]],"png":"not exported"}
        with patch.object(main,"authorize_viewer_session"),patch.object(main,"desktop_transaction",return_value=nullcontext()),patch.object(main._web_chat_send,"hybrid") as hybrid:
            hybrid.prepare_search_uia.return_value=(None,data,True)
            hybrid._read_open_result_names.return_value=data
            res=TestClient(main.app).post("/v1/desktop/chat-send/search-count",json={"query":"이"})
            self.assertEqual(res.status_code,200)
            self.assertEqual(res.json(),{"count":3,"candidate_rows":3,"query_uia_verified":True,"query_evidence":"active_window_uia_or_native_value","full_match_ids":[1],"candidate_only_ids":[2],"unknown_name_count":2,"result_state":"incomplete_names","query_render_state":"capture_unavailable","query_render_text_verified":False,"tree":{k:data[k] for k in ("bounds","total","rows","name_evidence")}})
            hybrid.prepare_search_uia.assert_called_once()
            self.assertTrue(hybrid.prepare_search_uia.call_args.kwargs["observe_render"])
            hybrid.prepare_search.assert_not_called()
            self.assertTrue(hybrid._read_open_result_names.call_args.kwargs["native_only"])
            hybrid.select_open.assert_not_called()
            hybrid.send.assert_not_called()

    def test_fresh_list_evidence_not_returned_as_raw_proof_or_requeried(self):
        row=[20,70,122,320,60,50007,0,1,4,0,48]
        data={"bounds":[0,0,400,640],"total":1,"rows":[row],
              "_query_list_proof":("private-fixture",),"_open_result_names":{tuple(row[1:6]):"exact"}}
        with patch.object(main,"authorize_viewer_session"),patch.object(main,"desktop_transaction",return_value=nullcontext()),patch.object(main._web_chat_send,"hybrid") as hybrid:
            hybrid.prepare_search_uia.return_value=(None,data,True)
            res=TestClient(main.app).post("/v1/desktop/chat-send/search-count",json={"query":"내사랑🩷"})
            self.assertEqual(res.status_code,200)
            self.assertEqual(res.json()["query_evidence"],"fresh_uia_filtered_results")
            self.assertEqual(res.json()["full_match_ids"],[20])
            self.assertNotIn("private-fixture",res.text)
            hybrid._read_open_result_names.assert_not_called()
            hybrid.select_open.assert_not_called()

    def test_requires_auth_and_rejects_control_characters(self):
        # 목적/방법: 인증되지 않은 검색과 제어문자 포함 검색을 막는다.
        with patch.object(main,"authorize_viewer_session",side_effect=HTTPException(401)),patch.object(main._web_chat_send,"hybrid") as hybrid:
            self.assertEqual(TestClient(main.app).post("/v1/desktop/chat-send/search-count",json={"query":"이"}).status_code,401)
            hybrid.prepare_search.assert_not_called()
        with patch.object(main,"authorize_viewer_session"),patch.object(main._web_chat_send,"hybrid") as hybrid:
            self.assertEqual(TestClient(main.app).post("/v1/desktop/chat-send/search-count",json={"query":"이\n"}).status_code,422)
            hybrid.prepare_search.assert_not_called()

    def test_read_current_cannot_navigate_and_distinguishes_unread_from_absence(self):
        row=[21,70,122,320,60,50007,0,1,4,0,48]
        base={"bounds":[0,0,400,640],"total":1,"rows":[row]}
        client=TestClient(main.app)
        with patch.object(main,"authorize_viewer_session"),patch.object(main,"desktop_transaction",return_value=nullcontext()),patch.object(main._web_chat_send,"hybrid") as hybrid:
            for data,expected,unknown in [
                ({**base,"_open_result_names":{tuple(row[1:6]):"different"}},"no_exact_match",0),
                ({**base,"_open_result_names":{tuple(row[1:6]):"unknown"}},"incomplete_names",1),
                ({**base,"rows":[],"_open_result_names":{}},"no_visible_rows",0),
            ]:
                hybrid.observe_search_uia.return_value=data
                r=client.post("/v1/desktop/chat-send/search-count",json={"query":"합성방","observe_only":True})
                self.assertEqual(r.status_code,200,r.text)
                self.assertEqual((r.json()["result_state"],r.json()["unknown_name_count"]),(expected,unknown))
                self.assertEqual(r.json()["query_evidence"],"not_rechecked")
                self.assertNotIn("tree",r.json())
            hybrid.prepare_search_uia.assert_not_called()
            hybrid.select_open.assert_not_called()

    def test_search_query_and_result_failures_have_distinct_sanitized_diagnostics(self):
        client=TestClient(main.app)
        out=io.StringIO()
        data={"bounds":[0,0,400,640],"total":0,"rows":[]}
        with patch.object(main,"authorize_viewer_session"),patch.object(main,"desktop_transaction",return_value=nullcontext()),patch.object(main._web_chat_send,"hybrid") as hybrid,redirect_stdout(out):
            hybrid.prepare_search_uia.side_effect=main.DesktopError("search_focus_unverified")
            def post():
                return client.post("/v1/desktop/chat-send/search-count",json={"query":"민감한방"})
            self.assertEqual(post().json()["detail"],{"code":"search_focus_unverified","search_stage":"query"})
            hybrid.prepare_search_uia.side_effect=None;hybrid.prepare_search_uia.return_value=(None,data,True)
            hybrid._read_open_result_names.side_effect=ValueError("민감한 원문")
            self.assertEqual(post().json()["detail"],{"code":"desktop_blocked","search_stage":"result_read"})
            hybrid._read_open_result_names.side_effect=None;hybrid._read_open_result_names.return_value=data
            self.assertEqual(post().json()["result_state"],"names_unavailable")
            self.assertNotIn("민감한",out.getvalue())

    def test_read_current_helper_uses_single_scoped_observation_without_focusing_or_resizing(self):
        from app.handler.hybrid_room import HybridRoom
        with patch("app.handler.hybrid_room._main_shell",return_value=object()),patch("app.uia.automatic_navigation.ActiveMain") as cls:
            control=Mock();active=cls.return_value
            active._named_search.return_value=({"rows":[]},None,())
            result=HybridRoom.observe_search_uia(control,"합성방",authorize=Mock())
            self.assertEqual(result,{"rows":[],"_open_result_names":{}})
            active._named_search.assert_called_once_with("합성방")
            active.guard.assert_called_once()
            active.query.assert_not_called();active.ensure_tab.assert_not_called();active.repaint.assert_not_called()
            control.native.activate.assert_not_called()

    def test_deferred_search_posts_once_and_returns_only_a_summary_on_poll(self):
        import time
        row=[20,70,122,320,60,50007,0,1,4,0,48]
        data={"bounds":[0,0,400,640],"rows":[row],"_open_result_names":{tuple(row[1:6]):"exact"}}
        with patch.object(main,"authorize_viewer_session"),patch.object(main,"_tab_jobs",main.TabJobs()),patch.object(main,"desktop_transaction",return_value=nullcontext()),patch.object(main._web_chat_send,"hybrid") as hybrid:
            hybrid.prepare_search_uia.return_value=(None,data,True)
            client=TestClient(main.app)
            headers={"Authorization":"Bearer fixture"}
            job=client.post("/v1/desktop/chat-send/search-count?deferred=true",json={"query":"합성방"},headers=headers)
            self.assertEqual(job.status_code,202,job.text)
            for _ in range(20):
                polled=client.get("/v1/desktop/chat-send/tab-job/"+job.json()["job_id"],headers=headers)
                if polled.status_code!=202: break
                time.sleep(.005)
            self.assertEqual(polled.status_code,200,polled.text)
            self.assertEqual(polled.json()["result_state"],"exact_matches")
            self.assertNotIn("tree",polled.json())
            hybrid.prepare_search_uia.assert_called_once()
            self.assertEqual(client.post("/v1/desktop/chat-send/search-count?deferred=true",json={"query":"합성방","observe_only":True},headers=headers).status_code,422)

    def test_query_pixel_change_cannot_be_reported_as_exact_text_and_survives_name_read(self):
        frame={"bounds":[0,0,400,640],"total":0,"rows":[]}
        client=TestClient(main.app)
        with patch.object(main,"authorize_viewer_session"),patch.object(main,"desktop_transaction",return_value=nullcontext()),patch.object(main._web_chat_send,"hybrid") as hybrid:
            hybrid.prepare_search_uia.return_value=(None,{**frame,"_search_render_state":"unchanged"},True)
            hybrid._read_open_result_names.return_value={**frame,"_open_result_names":{}}
            result=client.post("/v1/desktop/chat-send/search-count",json={"query":"합성방"}).json()
            self.assertTrue(result["query_uia_verified"])
            self.assertEqual(result["query_render_state"],"unchanged")
            self.assertFalse(result["query_render_text_verified"])
            hybrid.prepare_search_uia.return_value=(None,{**frame,"_search_render_state":"pixels_changed"},True)
            result=client.post("/v1/desktop/chat-send/search-count",json={"query":"합성방"}).json()
            self.assertEqual(result["query_render_state"],"pixels_changed")
            self.assertFalse(result["query_render_text_verified"])
