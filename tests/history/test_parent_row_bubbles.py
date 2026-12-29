"""Actual-shaped Qt full-width message row Names, with no bubble Edit text."""
from unittest import TestCase
from unittest.mock import Mock, patch
from app.history import visible_bubbles as service
from app.handler.internal_draft import Focus

GEO=(0,0,1280,800)
FOCUS=Focus(17,17,"fixture",51,"start")


def snapshot():
    rows=[];names=[]
    for j,(text,clock) in enumerate([
        ("TEST","오전 1:57"),("TEST","오전 1:57"),("ㅋㅋㅋ","오전 2:01"),
        ("테스트 성공!","오전 2:50"),("테스트 성공!","오전 4:05"),("테스트 성공!","오전 12:48"),
        ("테스트 성공!","오전 3:34"),("테스트 성공!","오후 12:08")]):
        y=100+j*60;i=2*j+1
        rows.extend([[i,0,y,1274,46,50020,0,0,0,0,0],
                     [i+1,1020,y+4,240,38,50004,0,0,0,0,0]])
        names.extend([{"id":i,"status":"read","name":text+", "+clock,"source":"uia_current_name"},
                      {"id":i+1,"status":"empty","name":"","source":"uia_current_name"}])
    rows.extend([[17,0,80,1274,18,50020,0,0,0,0,0],[18,900,103,80,30,50020,0,0,0,0,0],
                 [19,14,670,1250,70,50004,0,0,0,0,0]])
    names.extend([{"id":17,"status":"read","name":"날짜 2026.12.25","source":"uia_current_name"},
                  {"id":18,"status":"read","name":"오전 1:57","source":"uia_current_name"}])
    return {"bounds":list(GEO),"rows":rows,"names":names,
        "raw_name_scope":[n["id"] for n in names],"_native_room_focus":FOCUS,
        "context_binding":{"x11_window":17},"window_identity":{"x11":{"rect":list(GEO)}}}


class ParentRowsTests(TestCase):
    def test_extract_eight_preserve_duplicates_and_order(self):
        with patch.object(service.accessibility_overlay,"inspect",return_value=snapshot()):
            result=service.capture_parent_rows(Mock(),FOCUS,Mock(),GEO,service.time.monotonic()+10)
        self.assertEqual(result["state"],"read")
        self.assertEqual([r["text"] for r in result["items"]],["TEST","TEST","ㅋㅋㅋ"]+["테스트 성공!"]*5)
        self.assertTrue(all(r["direction"]=="outgoing" for r in result["items"]))
    def test_preserve_commas_newlines_and_incoming_direction(self):
        d=snapshot();d["names"][0]["name"]="문장, 이대로\n두 줄, 오전 1:57"
        d["rows"][1][1]=30
        e=service._parent_entries(d)[0]
        self.assertEqual(e[1:5],("incoming","문장, 이대로\n두 줄","uia","read"))
    def test_ambiguity_and_invalid_time_are_not_guessed(self):
        d=snapshot();d["rows"].append([20,24,103,120,30,50004,0,0,0,0,0])
        d["names"][2]["name"]="TEST, 오전 13:99"
        e=service._parent_entries(d)
        self.assertEqual(e[0][4],"provider_conflict")
        self.assertEqual(e[1][4],"provider_unavailable")
        self.assertIsNone(e[1][2])
    def test_does_not_capture_when_window_changed(self):
        d=snapshot();d["context_binding"]["x11_window"]=19
        with patch.object(service.accessibility_overlay,"inspect",return_value=d):
            with self.assertRaisesRegex(service.BubbleReadError,"visible_bubbles_window_changed"):
                service.capture_parent_rows(Mock(),FOCUS,Mock(),GEO,service.time.monotonic()+10)
    def test_capture_prefers_native_parent_over_pixel_and_resize(self):
        from contextlib import nullcontext
        from unittest.mock import Mock
        hybrid=Mock()
        with patch.object(service,"desktop_transaction",return_value=nullcontext()), \
             patch.object(service,"current_focus",return_value=FOCUS), \
             patch.object(service,"_owned_geometry",return_value=(Mock(),GEO)), \
             patch.object(service.accessibility_overlay,"inspect",return_value=snapshot()), \
             patch.object(service,"_owned_frame") as capture, \
             patch.object(service.window_maximize,"display_mode") as resize:
            result=service.capture(hybrid,FOCUS.title,Mock())
        self.assertEqual(len(result["items"]),8)
        capture.assert_not_called();resize.assert_not_called()

class MediaParentRowsTests(TestCase):
    GEO=(213,100,853,600)

    def snapshot(self):
        return {"bounds":list(self.GEO),
                "rows":[[11,0,130,839,335,50020,0,0,0,0,0],
                        [14,63,159,169,300,50026,0,0,0,0,0]],
                "names":[{"id":11,"status":"read","source":"uia_current_name",
                          "name":"합성발신자, 사진, 오후 4:06"}],
                "raw_name_scope":[11],"_native_room_focus":FOCUS,
                "context_binding":{"x11_window":17},
                "window_identity":{"x11":{"rect":list(self.GEO)}}}

    def test_actual_shape_media_only_no_resize_or_pixel_read(self):
        from contextlib import nullcontext
        d=self.snapshot()
        self.assertEqual(service._photo_entries(d),
                         [((0,130,839,465),(63,159,232,459),"incoming")])
        with patch.object(service,"desktop_transaction",return_value=nullcontext()), \
             patch.object(service,"current_focus",return_value=FOCUS), \
             patch.object(service,"_owned_geometry",return_value=(Mock(),self.GEO)), \
             patch.object(service.accessibility_overlay,"inspect",return_value=d), \
             patch.object(service,"_owned_frame") as pixels, \
             patch.object(service.window_maximize,"display_mode") as resize:
            result=service.capture(Mock(),FOCUS.title,Mock())
        self.assertEqual(result["state"],"no_detected_text")
        self.assertEqual(result["surface"],"uia_media_rows")
        self.assertEqual(result["media_count"],1)
        self.assertEqual(result["items"],[])
        self.assertEqual(service.existing_room_structure_evidence(result,FOCUS.title),"scoped_media_row")
        for invalid in ({**result,"media_count":0},{**result,"media_count":True},{**result,"media_count":25},
                        {**result,"media_count":"1"},{**result,"surface":"detected_shapes"},
                        {**result,"state":"read"},{**result,"room_name":"other-room"}):
            self.assertIsNone(service.existing_room_structure_evidence(invalid,FOCUS.title))
        self.assertNotIn("합성발신자",str(result))
        pixels.assert_not_called();resize.assert_not_called()

    def test_no_proof_from_label_alone_or_conflicting_association(self):
        d=self.snapshot();d["rows"].pop()
        self.assertEqual(service._photo_entries(d),[])
        d=self.snapshot();d["rows"].append([15,64,159,169,300,50026,0,0,0,0,0])
        self.assertEqual(service._photo_entries(d),[])
        d=self.snapshot();d["names"][0]["name"]="사진 이야기를 했어, 오후 4:06"
        self.assertEqual(service._photo_entries(d),[])
        d=self.snapshot();d["room_provider_diagnostics"]=[{"id":11,"sources":{"uia_current_name":{"status":"conflict"}}}]
        self.assertEqual(service._photo_entries(d),[])
        d=self.snapshot();d["context_binding"]["x11_window"]=18
        with patch.object(service.accessibility_overlay,"inspect",return_value=d):
            with self.assertRaisesRegex(service.BubbleReadError,"visible_bubbles_window_changed"):
                service.capture_parent_rows(Mock(),FOCUS,Mock(),self.GEO,service.time.monotonic()+10)

    def test_mixed_media_text_retains_text_but_not_complete_tail(self):
        d=self.snapshot()
        d["rows"].extend([[21,0,470,839,46,50020,0,0,0,0,0],
                          [22,650,474,180,38,50004,0,0,0,0,0]])
        d["names"].append({"id":21,"status":"read","source":"uia_current_name","name":"hello, 오후 4:07"})
        d["raw_name_scope"].append(21)
        with patch.object(service.accessibility_overlay,"inspect",return_value=d):
            result=service.capture_parent_rows(Mock(),FOCUS,Mock(),self.GEO,service.time.monotonic()+10)
        self.assertEqual(result["state"],"partial")
        self.assertEqual(result["media_count"],1)
        self.assertEqual([r["text"] for r in result["items"]],["hello"])

class UnreadBadgeTests(TestCase):
    def snapshot(self, body="테스트 전달"):
        rows=[[29,0,653,1274,46,50020,0,0,0,0,0],
              [30,1182,659,86,34,50004,0,0,0,0,0],
              [31,1172,661,6,16,50020,0,0,0,0,0],
              [32,1135,677,43,16,50020,0,0,0,0,0]]
        names=[{"id":i,"status":"read","source":"uia_current_name","name":n} for i,n in
               [(29,body+", 읽지 않음 1, 오전 3:05"),(31,"1"),(32,"오전 3:05")]]
        return {"bounds":list(GEO),"rows":rows,"names":names,"raw_name_scope":[29,31,32],
                "_native_room_focus":FOCUS,"context_binding":{"x11_window":17},
                "window_identity":{"x11":{"rect":list(GEO)}}}
    def test_actual_outgoing_badge_geometry_and_body_preserved(self):
        d=self.snapshot("테스트, 전달\n다음 줄")
        with patch.object(service.accessibility_overlay,"inspect",return_value=d):
            result=service.capture_parent_rows(Mock(),FOCUS,Mock(),GEO,service.time.monotonic()+10)
        item=result["items"][0]
        self.assertEqual(item["text"],"테스트, 전달\n다음 줄")
        self.assertEqual(item["unread_count"],1)
        self.assertEqual(item["timestamp"],"오전 3:05")
        self.assertEqual(len(service._parent_entries(d)[0]),6)

    def test_literal_suffix_without_badge_is_not_stripped(self):
        d=self.snapshot();d["rows"]=d["rows"][:2]
        meta={}
        entry=service._parent_entries(d,metadata=meta)[0]
        self.assertEqual(entry[2],"테스트 전달, 읽지 않음 1")
        self.assertNotIn("unread_count",meta[entry[0]])
        # The full literal child value positively corroborates the original.
        d["room_bubble_reads"]=[{"id":30,"name":"","value":"테스트 전달, 읽지 않음 1","text":None}]
        self.assertEqual(service._parent_entries(d)[0][2],"테스트 전달, 읽지 않음 1")

    def test_child_value_independently_corroborates_exact_strip(self):
        d=self.snapshot();d["rows"]=d["rows"][:2]
        d["room_bubble_reads"]=[{"id":30,"name":"","value":"테스트 전달","text":None}]
        meta={};e=service._parent_entries(d,metadata=meta)[0]
        self.assertEqual(e[2],"테스트 전달")
        self.assertEqual(meta[e[0]]["unread_count"],1)

    def test_incoming_suffix_is_ordinary_body(self):
        d=self.snapshot();d["rows"][1][1]=25
        entry=service._parent_entries(d)[0]
        self.assertEqual((entry[1],entry[2]),("incoming","테스트 전달, 읽지 않음 1"))

    def test_different_digits_and_duplicate_badge_conflict(self):
        d=self.snapshot();d["names"][1]["name"]="2"
        self.assertEqual(service._parent_entries(d)[0][4],"provider_conflict")
        d=self.snapshot();d["rows"].append([33,1164,661,6,16,50020,0,0,0,0,0])
        d["names"].append({"id":33,"status":"read","source":"uia_current_name","name":"1"})
        d["raw_name_scope"].append(33)
        self.assertEqual(service._parent_entries(d)[0][4],"provider_conflict")

    def test_badge_without_matching_timestamp_preserves_literal(self):
        d=self.snapshot();d["names"][2]["name"]="오전 3:06"
        e=service._parent_entries(d)[0]
        self.assertEqual(e[2],"테스트 전달, 읽지 않음 1")

class ReadOnlyCompositeParentTests(TestCase):
    GEO=(213,100,853,600)

    def snapshot(self):
        # Observed shape: full-width 358px tall row (over old 55% cap),
        # one Group and two contained, blank-Name Edits; footer at y=485.
        rows=[[11,0,107,839,358,50020,0,0,0,0,0],
              [12,620,113,210,346,50026,0,0,0,0,0],
              [13,630,333,190,17,50004,0,0,0,0,0],
              [14,630,356,190,17,50004,0,0,0,0,0],
              [25,14,485,839,64,50004,0,0,0,0,0]]
        label="합성 본문, 쉼표\n두 줄, 오후 4:06"
        return {"bounds":list(self.GEO),"rows":rows,"raw_name_scope":[11],"room_bubble_boundary":390,
                "names":[{"id":11,"status":"read","source":"uia_current_name","name":label}],
                "room_text_reads":[{"id":11,"proof":"static_text","name":label,"value":None,"text":None}],
                "room_bubble_reads":[{"id":i,"proof":"value_readonly","name":"","value":None,"text":None} for i in (13,14)],
                "_native_room_focus":FOCUS,"context_binding":{"x11_window":17},
                "window_identity":{"x11":{"rect":list(self.GEO)}},"frame_stable":False}

    def test_actual_tall_one_group_two_edits_is_single_provider_row_only_for_explicit_read(self):
        from contextlib import nullcontext
        d=self.snapshot()
        with patch.object(service.accessibility_overlay,"inspect",return_value=d), \
             patch.object(service,"desktop_transaction",return_value=nullcontext()), \
             patch.object(service,"current_focus",return_value=FOCUS), \
             patch.object(service,"_owned_geometry",return_value=(Mock(),self.GEO)), \
             patch.object(service,"_owned_frame") as pixels, \
             patch.object(service,"_ocr_text") as ocr, \
             patch.object(service.window_maximize,"display_mode") as resize:
            # Strict caller and explicit read endpoint use different evidence.
            self.assertIsNone(service.capture_parent_rows(Mock(),FOCUS,Mock(),self.GEO,service.time.monotonic()+10))
            result=service.capture(Mock(),FOCUS.title,Mock())
        self.assertEqual(result["state"],"read")
        self.assertEqual(result["unclassified_count"],0)
        self.assertEqual(len(result["items"]),1)
        row=result["items"][0]
        self.assertEqual((row["text"],row["timestamp"],row["direction"],row["source"]),
                         ("합성 본문, 쉼표\n두 줄","오후 4:06","outgoing","uia"))
        pixels.assert_not_called();ocr.assert_not_called();resize.assert_not_called()

    def test_read_only_two_rows_keep_same_text_as_distinct_bubbles(self):
        d=self.snapshot()
        d["bounds"]=[0,0,1280,800]
        d["room_bubble_boundary"]=700
        d["rows"]=[[11,0,90,1274,280,50020,0,0,0,0,0],[12,40,96,220,268,50026,0,0,0,0,0],
                   [13,48,302,192,18,50004,0,0,0,0,0],[14,48,325,192,18,50004,0,0,0,0,0],
                   [31,0,380,1274,280,50020,0,0,0,0,0],[32,1020,386,220,268,50026,0,0,0,0,0],
                   [33,1025,592,192,18,50004,0,0,0,0,0],[34,1025,615,192,18,50004,0,0,0,0,0],
                   [55,14,700,1252,64,50004,0,0,0,0,0]]
        d["raw_name_scope"]=[11,31];d["names"].append({**d["names"][0],"id":31})
        metadata={}
        entries,added=service.read_current_visible_bubbles(d,metadata)
        self.assertEqual(added,2)
        self.assertEqual([e[4] for e in entries],["read","read"])
        self.assertEqual([e[1] for e in entries],["incoming","outgoing"])
        self.assertEqual(entries[0][2],entries[1][2])
        self.assertEqual(len(metadata),2)

    def test_mixed_media_multiple_groups_or_child_provider_disagreement_remains_one_unclassified_row(self):
        for kind in ("mixed","groups","child","static","protected","other_parent"):
            with self.subTest(kind=kind):
                d=self.snapshot()
                if kind=="mixed":
                    d["names"][0]["name"]="사진, 설명, 오후 4:06"
                    d["room_text_reads"][0]["name"]=d["names"][0]["name"]
                elif kind=="groups":
                    d["rows"].append([16,621,114,209,344,50026,0,0,0,0,0])
                elif kind=="child":
                    d["room_bubble_reads"][0]["value"]="다른 본문"
                elif kind=="static":
                    d["room_text_reads"][0]["name"]="다른 전체 행, 오후 4:06"
                elif kind=="protected":
                    d["password_ids"]=[13]
                else:
                    d["rows"].append([17,0,106,839,360,50020,0,0,0,0,0])
                    d["raw_name_scope"].append(17)
                    d["names"].append({**d["names"][0],"id":17})
                with patch.object(service.accessibility_overlay,"inspect",return_value=d):
                    result=service.capture_parent_rows(Mock(),FOCUS,Mock(),self.GEO,
                        service.time.monotonic()+10,read_only_composites=True)
                self.assertEqual(result["state"],"partial")
                self.assertGreaterEqual(result["unclassified_count"],1)
                self.assertTrue(all(r["text"] is None and r["source"] is None and r["direction"] is None for r in result["items"]))

    def test_scope_missing_or_footer_overlap_cannot_promote_composite(self):
        for kind in ("scope","overlap"):
            d=self.snapshot()
            if kind=="scope":
                d["raw_name_scope"]=[]
            else:
                d["rows"][0][4]=410  # extends below actual footer top
            with patch.object(service.accessibility_overlay,"inspect",return_value=d):
                self.assertIsNone(service.capture_parent_rows(Mock(),FOCUS,Mock(),self.GEO,
                    service.time.monotonic()+10,read_only_composites=True))

    def test_actual_public_read_endpoint_returns_composite_not_empty_result(self):
        from contextlib import nullcontext
        from fastapi.testclient import TestClient
        from app import main
        with patch.object(main,"authorize_viewer_session"),patch.object(main._web_chat_send,"hybrid") as hybrid, \
             patch.object(service,"desktop_transaction",return_value=nullcontext()), \
             patch.object(service,"current_focus",return_value=FOCUS), \
             patch.object(service,"_owned_geometry",return_value=(Mock(),self.GEO)), \
             patch.object(service.accessibility_overlay,"inspect",return_value=self.snapshot()), \
             patch.object(service,"_owned_frame") as pixels,patch.object(service,"_ocr_text") as ocr:
            response=TestClient(main.app).post("/v1/desktop/chat-send/visible-bubbles",
                headers={"Authorization":"Bearer fixture"},json={"room_name":FOCUS.title})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.headers["cache-control"],"no-store")
        result=response.json()
        self.assertEqual(result["state"],"read")
        self.assertEqual(len(result["items"]),1)
        self.assertEqual(result["items"][0]["timestamp"],"오후 4:06")
        self.assertNotIn("room_text_reads",result)
        pixels.assert_not_called();ocr.assert_not_called()
        hybrid.send_accessibility.assert_not_called()
