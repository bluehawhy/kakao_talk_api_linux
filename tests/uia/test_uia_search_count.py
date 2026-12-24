import unittest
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
            self.assertEqual(res.json(),{"count":3,"candidate_rows":3,"query_uia_verified":True,"query_evidence":"active_window_uia_or_native_value","full_match_ids":[1],"candidate_only_ids":[2],"tree":{k:data[k] for k in ("bounds","total","rows","name_evidence")}})
            hybrid.prepare_search_uia.assert_called_once()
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
