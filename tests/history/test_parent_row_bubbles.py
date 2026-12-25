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
