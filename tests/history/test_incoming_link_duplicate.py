"""Synthetic actual-shaped incoming card below the last visible outgoing."""
from unittest import TestCase
from unittest.mock import Mock,patch

from app.history import visible_bubbles as service
from app.handler.internal_draft import Focus
from tests.history.test_link_preview_bubbles import row,name,edit


GEO=(0,0,1280,800)
FOCUS=Focus(17,17,"synthetic-room",51,"start")
SENDER="합성 발신자"
TEXT="합성 메시지\n다음 줄\nhttps://link.example.com/fixture\n"
TITLE="합성 카드 제목"
DESC="합성 설명의 일부..."
DOMAIN="link.example.com"
STAMP="오후 7:21"
LABEL=SENDER+", "+TEXT+" "+TITLE+" 합성 설명의 일부 나머지 문구 www.example.com 링크, "+STAMP
OUTGOING="합성 이전 발신"


def snapshot():
    rows=[row(30,0,158,1274,40,50020),row(31,1146,158,122,34,50004),
          row(32,1099,176,43,16,50020),
          row(25,0,198,1274,69,50020),row(27,60,204,43,17,50020),row(28,60,227,137,34,50004),
          row(16,0,267,1274,363,50020),row(18,60,273,43,17,50020),row(19,60,296,264,91,50004),
          row(20,63,393,230,231,50026),row(21,73,518,210,34,50004),
          row(22,73,558,210,34,50004),row(23,73,598,210,16,50004),row(24,297,608,43,16,50020),
          row(11,0,630,1274,69,50020),row(13,60,636,43,17,50020),row(14,60,659,165,34,50004),
          row(45,14,719,1266,64,50004)]
    names=[name(30,OUTGOING+", 오후 7:19"),name(32,"오후 7:19"),
           name(25,SENDER+", 합성 응답, 오후 7:20"),name(27,SENDER),
           name(16,LABEL),name(18,SENDER),name(24,STAMP),
           name(11,SENDER+", 합성 새 응답, 오후 7:22"),name(13,SENDER)]
    reads=[edit(31,OUTGOING),edit(28,"합성 응답"),edit(19,TEXT),edit(21,TITLE),
           edit(22,DESC),edit(23,DOMAIN),edit(14,"합성 새 응답")]
    return {"bounds":list(GEO),"rows":rows,"names":names,"raw_name_scope":[n["id"] for n in names],
            "room_bubble_boundary":719,"room_bubble_reads":reads,
            "room_text_reads":[{"id":n["id"],"proof":"static_text","name":n["name"],"value":None,"text":None} for n in names],
            "_native_room_focus":FOCUS,"context_binding":{"x11_window":17},
            "window_identity":{"x11":{"rect":list(GEO)}},"frame_stable":True}


def change_label(d,label):
    next(n for n in d["names"] if n["id"]==16)["name"]=label
    next(n for n in d["room_text_reads"] if n["id"]==16)["name"]=label


class IncomingLinkDuplicateTests(TestCase):
    def capture(self,d,*,display=False):
        with patch.object(service.accessibility_overlay,"inspect",return_value=d):
            return service.capture_parent_rows(Mock(),FOCUS,Mock(),GEO,service.time.monotonic()+10,
                                                read_only_composites=display)

    def test_actual_three_card_edits_resolve_incoming_not_outgoing(self):
        d=snapshot()
        strict=self.capture(d)
        self.assertEqual(strict["state"],"read")
        self.assertEqual([x["direction"] for x in strict["items"]],["outgoing","incoming","incoming","incoming"])
        self.assertEqual([x["text"] for x in strict["items"] if x["direction"]=="outgoing"],[OUTGOING])
        self.assertEqual(strict["items"][2]["text"],TEXT)
        self.assertNotIn("link_preview",strict["items"][2])
        display=self.capture(d,display=True)
        self.assertEqual(display["state"],"read")
        self.assertEqual(display["items"][2]["link_preview"],{
            "title":TITLE,"domain":DOMAIN,"title_truncated":False,
            "description":DESC,"description_truncated":True})

    def test_mismatch_or_newer_possible_outgoing_remains_blocked(self):
        for reason in ("description","sender","card","domain","timestamp","provider","newer_unmapped"):
            with self.subTest(reason=reason):
                d=snapshot()
                if reason=="description":
                    next(e for e in d["room_bubble_reads"] if e["id"]==22)["value"]="다른 설명..."
                elif reason=="sender":
                    d["raw_name_scope"].remove(18)
                elif reason=="card":
                    next(r for r in d["rows"] if r[0]==22)[1]=950
                elif reason=="domain":
                    next(e for e in d["room_bubble_reads"] if e["id"]==23)["value"]="other.example.com"
                elif reason=="timestamp":
                    next(r for r in d["rows"] if r[0]==24)[1]=10
                elif reason=="provider":
                    d["room_provider_diagnostics"]=[{"id":22,"sources":{"uia_value_pattern":{"status":"conflict"}}}]
                elif reason=="newer_unmapped":
                    d["rows"].append(row(46,1050,700,160,16,50004))
                    d["room_bubble_reads"].append(edit(46,"synthetic"))
                result=self.capture(d)
                self.assertEqual(result["state"],"partial")

    def test_outgoing_three_edit_card_cannot_replace_strict_outgoing(self):
        d=snapshot()
        for r in d["rows"]:
            if r[0] in (19,20,21,22,23,24):
                r[1]=1280-r[1]-r[3]
        d["rows"]=[r for r in d["rows"] if r[0]!=18]
        d["names"]=[n for n in d["names"] if n["id"]!=18]
        d["raw_name_scope"].remove(18)
        d["room_text_reads"]=[r for r in d["room_text_reads"] if r["id"]!=18]
        change_label(d,LABEL[len(SENDER)+2:])
        strict=self.capture(d)
        self.assertEqual(strict["state"],"partial")
        self.assertEqual([x["text"] for x in strict["items"] if x["direction"]=="outgoing"],[OUTGOING])
        display=self.capture(d,display=True)
        self.assertEqual(display["state"],"read")
        self.assertEqual(display["items"][2]["direction"],"outgoing")
