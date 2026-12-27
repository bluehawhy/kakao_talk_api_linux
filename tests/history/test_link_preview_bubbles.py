"""Synthetic UIA evidence for a text bubble with a separate link card."""
from contextlib import nullcontext
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from app import main
from app.handler.internal_draft import Focus
from app.history import visible_bubbles as service
from app.uia.room_bubble_diagnostics import PROVIDER_PATHS, validate_room_bubbles


GEO=(0,0,1280,800)
FOCUS=Focus(17,17,"fixture",51,"start")
BODY="합성 본문, 그대로\n둘째 줄\nhttps://short.example.com/fixture\n"
TITLE="합성 상품 제목 - 예..."
LONG_TITLE="합성 상품 제목 - 예시 상품"
DOMAIN="short.example.com"
STAMP="오후 7:21"
LABEL=BODY+" "+LONG_TITLE+" 합성 설명입니다 www.example.com 링크, "+STAMP


def row(i,x,y,w,h,role):
    return [i,x,y,w,h,role,0,0,0,0,0]


def name(i,text):
    return {"id":i,"status":"read","source":"uia_current_name","name":text}


def edit(i,value):
    return {"id":i,"proof":"value_readonly","name":"","value":value,"text":None}


def snapshot():
    return {"bounds":list(GEO),
            "rows":[row(9,0,330,1274,45,50020),row(10,1080,335,188,34,50004),
                    row(11,0,399,1274,300,50020),row(12,948,405,320,91,50004),
                    row(13,1035,502,230,191,50026),row(14,1045,627,210,34,50004),
                    row(15,1045,667,210,16,50004),row(16,988,677,43,16,50020),
                    row(20,14,700,1250,65,50004)],
            "names":[name(9,"일반 메시지, 오후 7:20"),name(11,LABEL),name(16,STAMP)],
            "raw_name_scope":[9,11,16],"room_bubble_boundary":700,
            "room_bubble_reads":[edit(12,BODY),edit(14,TITLE),edit(15,DOMAIN)],
            "room_text_reads":[{"id":11,"proof":"static_text","name":LABEL,"value":None,"text":None},
                               {"id":16,"proof":"static_text","name":STAMP,"value":None,"text":None}],
            "_native_room_focus":FOCUS,"context_binding":{"x11_window":17},
            "window_identity":{"x11":{"rect":list(GEO)}},"frame_stable":False}


def change_label(d,label):
    d["names"][1]["name"]=d["room_text_reads"][0]["name"]=label


def project(d):
    metadata={}
    entries,added=service.read_current_visible_bubbles(d,metadata)
    return entries[-1],metadata,added


def validated_snapshot():
    """Use the same scoped receipt and provider schema as the native inspector."""
    d=snapshot()
    by_id={r[0]:r for r in d["rows"]}
    d["room_edit_meta"]=[[r[0],0,0,1] for r in d["rows"] if r[5]==50004]
    d["room_provider_scope"]=[]
    d["room_provider_diagnostics"]=[]
    for rec in d["room_bubble_reads"]+d["room_text_reads"]:
        idx=rec["id"]
        d["room_provider_scope"].append({"id":idx,"role":by_id[idx][5],"offscreen":0,"password":0,
            "offscreen_hr":0,"password_hr":0,"offscreen_getter":0,"password_getter":0})
        sources={path:{"status":"unavailable","hr":-1,"type":-1,"length":-1} for path in PROVIDER_PATHS}
        for field,path in (("name","uia_current_name"),("value","uia_value_pattern"),("text","uia_text")):
            if rec[field] is not None:
                units=len(rec[field].encode("utf-16-le"))//2
                sources[path]={"status":"read" if units else "empty","hr":0,"type":8,"length":units}
        d["room_provider_diagnostics"].append({"id":idx,"sources":sources})
    validate_room_bubbles(d,d["rows"],d["room_edit_meta"])
    return d


class LinkPreviewTests(TestCase):
    def test_actual_shape_separates_body_and_displayed_card_once(self):
        for boundary in (700,705):
            with self.subTest(boundary=boundary):
                d=snapshot()
                d["room_bubble_boundary"]=boundary
                d["rows"][-1][2]=boundary
                entry,metadata,added=project(d)
                self.assertEqual(added,1)
                self.assertEqual(entry[1:],("outgoing",BODY,"uia","read",(948,405,1268,496)))
                self.assertEqual(metadata[entry[0]],{"timestamp":STAMP,
                    "link_preview":{"title":TITLE,"domain":DOMAIN,"title_truncated":True}})
                original=service._parent_entries(d)
                self.assertEqual(original[0][1:5],("outgoing","일반 메시지","uia","read"))
                self.assertEqual(original[1][1:5],(None,None,None,"provider_conflict"))

    def test_incoming_requires_separate_sender_and_correct_side(self):
        d=snapshot()
        for r in d["rows"]:
            if r[0] in (12,13,14,15,16):
                r[1]=1280-r[1]-r[3]
        d["rows"].append(row(17,12,399,100,6,50020))
        d["names"].append(name(17,"합성 발신자"))
        d["raw_name_scope"].append(17)
        change_label(d,"합성 발신자, "+LABEL)
        entry,metadata,added=project(d)
        self.assertEqual((entry[1],entry[2],added),("incoming",BODY,1))
        self.assertEqual(metadata[entry[0]]["link_preview"]["title"],TITLE)
        d["raw_name_scope"].remove(17)
        self.assertEqual(project(d)[0][4],"provider_conflict")

    def test_full_title_and_same_host_supported_without_guessing(self):
        d=snapshot()
        d["room_bubble_reads"][1]["value"]=LONG_TITLE
        change_label(d,LABEL.replace("www.example.com",DOMAIN))
        entry,metadata,_=project(d)
        self.assertEqual(entry[2],BODY)
        self.assertEqual(metadata[entry[0]]["link_preview"],
                         {"title":LONG_TITLE,"domain":DOMAIN,"title_truncated":False})
        # A literal title ending in dots is not necessarily shortened.
        d["room_bubble_reads"][1]["value"]=TITLE
        change_label(d,LABEL.replace(LONG_TITLE,TITLE))
        entry,metadata,_=project(d)
        self.assertFalse(metadata[entry[0]]["link_preview"]["title_truncated"])

    def test_disagreements_missing_proof_or_ambiguous_geometry_fail_closed(self):
        cases={
            "missing_body":lambda d:d["room_bubble_reads"].pop(0),
            "name_only":lambda d:d["room_bubble_reads"][0].update(name=BODY,value=None),
            "bad_proof":lambda d:d["room_bubble_reads"][0].update(proof="static_text"),
            "body_disagreement":lambda d:d["room_bubble_reads"][0].update(text=BODY+"changed"),
            "newline_lost":lambda d:d["room_bubble_reads"][0].update(value=BODY.rstrip()),
            "parent_scope":lambda d:d["raw_name_scope"].remove(11),
            "title_prefix":lambda d:d["room_bubble_reads"][1].update(value="전혀 다른 제목..."),
            "title_unreadable":lambda d:d["room_bubble_reads"][1].update(value=None),
            "wrong_domain":lambda d:d["room_bubble_reads"][2].update(value="other.example.com"),
            "parent_domain":lambda d:change_label(d,LABEL.replace("www.example.com","www.unrelated.com")),
            "no_link_marker":lambda d:change_label(d,LABEL.replace(" 링크,"," 카드,")),
            "parent_body":lambda d:change_label(d,"다른 "+LABEL),
            "parent_conflict":lambda d:d["room_text_reads"][0].update(value="unrelated"),
            "provider_conflict":lambda d:d.update(room_provider_diagnostics=[
                {"id":14,"sources":{"uia_value_pattern":{"status":"conflict"}}}]),
            "protected":lambda d:d.update(password_ids=[14]),
            "second_group":lambda d:d["rows"].append(row(21,1035,502,230,191,50026)),
            "second_body":lambda d:d["rows"].append(row(21,1000,400,240,20,50004)),
            "crossing_edit":lambda d:d["rows"].append(row(21,1050,390,200,25,50004)),
            "wrong_direction":lambda d:d["rows"][3].__setitem__(1,20),
            "overlap_body_card":lambda d:d["rows"][3].__setitem__(4,100),
            "overlap_card_edits":lambda d:d["rows"][5].__setitem__(4,44),
            "missing_timestamp":lambda d:d["names"].pop(),
            "duplicate_timestamp":lambda d:(d["rows"].append(row(21,940,677,43,16,50020)),
                                            d["names"].append(name(21,STAMP)),d["raw_name_scope"].append(21)),
            "timestamp_scope":lambda d:d["raw_name_scope"].remove(16),
            "timestamp_moved":lambda d:d["rows"][7].__setitem__(2,410),
            "image":lambda d:d["rows"].append(row(21,1040,511,210,110,50006)),
            "unrelated_extra_url":lambda d:(
                d["room_bubble_reads"][0].update(value=BODY+"https://elsewhere.example.org/a\n"),
                change_label(d,LABEL.replace(BODY,BODY+"https://elsewhere.example.org/a\n"))),
        }
        for kind,mutate in cases.items():
            with self.subTest(kind=kind):
                d=snapshot()
                mutate(d)
                entry,metadata,_=project(d)
                self.assertEqual(entry[1:5],(None,None,None,"provider_conflict"))
                self.assertNotIn(entry[0],metadata)
                self.assertEqual(service._parent_entries(d)[0][2],"일반 메시지")

    def test_overlapping_parent_and_footer_do_not_promote(self):
        for kind in ("other_parent","footer"):
            d=snapshot()
            if kind=="other_parent":
                d["rows"].append(row(22,0,397,1274,302,50020))
                d["names"].append(name(22,LABEL))
                d["raw_name_scope"].append(22)
            else:
                d["rows"][8][2]=680
                d["rows"][8][4]=85
            metadata={}
            entries,_=service.read_current_visible_bubbles(d,metadata)
            self.assertEqual(entries[0][2],"일반 메시지")
            self.assertTrue(all(e[4]=="provider_conflict" for e in entries[1:]))
            self.assertTrue(all("link_preview" not in v for v in metadata.values()))

    def test_public_read_endpoint_returns_one_original_body_and_separate_preview(self):
        d=validated_snapshot()
        with patch.object(main,"authorize_viewer_session"),patch.object(main._web_chat_send,"hybrid") as hybrid, \
             patch.object(service,"desktop_transaction",return_value=nullcontext()), \
             patch.object(service,"current_focus",return_value=FOCUS), \
             patch.object(service,"_owned_geometry",return_value=(Mock(),GEO)), \
             patch.object(service.accessibility_overlay,"inspect",return_value=d), \
             patch.object(service,"_owned_frame") as pixels,patch.object(service,"_ocr_text") as ocr, \
             patch.object(service.window_maximize,"display_mode") as resize, \
             patch.object(main._current_chat,"draft") as draft,patch.object(main._current_chat,"send") as send:
            strict=service.capture_parent_rows(hybrid,FOCUS,Mock(),GEO,service.time.monotonic()+10)
            response=TestClient(main.app).post("/v1/desktop/chat-send/visible-bubbles",
                headers={"Authorization":"Bearer fixture"},json={"room_name":FOCUS.title})
        self.assertEqual(strict["state"],"partial")
        self.assertEqual([i["text"] for i in strict["items"]],["일반 메시지"])
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.headers["cache-control"],"no-store")
        result=response.json()
        self.assertEqual((result["state"],result["unclassified_count"]),("read",0))
        self.assertEqual([r["text"] for r in result["items"]],["일반 메시지",BODY])
        self.assertEqual(result["items"][1]["link_preview"]["title"],TITLE)
        self.assertNotIn(LONG_TITLE,response.text)
        for operation in (pixels,ocr,resize,draft,send,hybrid.send_accessibility):
            operation.assert_not_called()
