"""Target-bound result repaint regressions; synthetic images, no desktop calls."""
import base64
import json
from io import BytesIO
from unittest import TestCase
from unittest.mock import Mock, patch
from PIL import Image, ImageDraw
from app.handler import hybrid_room as h, open_review as review


def png(image):
    f=BytesIO();image.save(f,format="PNG");return f.getvalue()


def fixture():
    image=Image.new("RGB",(400,640),"white")
    draw=ImageDraw.Draw(image)
    draw.rectangle((88,36,125,50),fill="black")
    draw.rectangle((124,86,166,99),fill="black")
    rows=[[11,88,36,50,25,50019,1,1,1,0,48],
          [16,122,83,164,19,50004,1,1,0,0,48|16384],
          [19,68,114,332,425,50008,0,0,0,0,0],
          [20,82,114,304,70,50007,1,1,4,0,48|2048|65536],
          [21,82,184,304,70,50007,1,1,5,0,48|8192]]
    for y in (114,184):
        draw.rectangle((142,y+20,235,y+32),fill="black")
        draw.rectangle((142,y+42,235,y+54),fill="gray")
    return image,{"bounds":[0,0,400,640],"rows":rows,"png":base64.b64encode(png(image)).decode(),
                  "_native_search_caret":[16,170,85,1,15]}


def updated(data,im):
    return {**data,"png":base64.b64encode(png(im)).decode()}


class ResultScopeTests(TestCase):
    def setUp(self):
        self.im,self.data=fixture()
        self.shell=h.Shell(42,9,"10","카카오톡",400,640)
        self.room=h.HybridRoom(desktop=Mock(),native=Mock())
        self.auth=Mock();self.row=self.data["rows"][3];self.point=(158,136)
        self.enterContext(patch.object(self.room,"_guard_shell",return_value=(0,0,400,640)))
        self.enterContext(patch.object(h,"confirm_pointer",return_value=None))
        self.read=self.enterContext(patch.object(h,"inspect",return_value=self.data))

    def guard(self):
        return self.room._result_action_guard(self.shell,self.data,self.row,self.auth,"합성방")

    def test_measured_same_caret_blink_only_keeps_review_query_hash(self):
        ink=self.im.copy();ImageDraw.Draw(ink).rectangle((170,85,170,99),fill="black")
        before=review._snapshot_evidence(self.data)[0]
        after=review._snapshot_evidence(updated(self.data,ink))[0]
        self.assertNotEqual(before.query_image,after.query_image)
        self.assertTrue(review._same_evidence(before,after))
        changed=updated(self.data,ink);changed["_native_search_caret"]=[16,171,85,1,15]
        self.assertFalse(review._same_evidence(before,review._snapshot_evidence(changed)[0]))
        # A changed real character beside the same caret must not be masked.
        ink.putpixel((169,90),(30,30,30))
        self.assertFalse(review._same_evidence(before,review._snapshot_evidence(updated(self.data,ink))[0]))

    def test_unrelated_ad_or_preview_repaint_requires_fresh_all_candidate_proof(self):
        current=self.im.copy();ImageDraw.Draw(current).rectangle((90,570,300,620),fill="gray")
        ImageDraw.Draw(current).point((151,231),fill="red") # preview only, not title
        self.room.desktop.screenshot_png.return_value=png(current)
        check=self.guard()
        self.assertTrue(check(self.point))
        self.read.assert_not_called()
        self.assertTrue(check(self.point,final=True))
        self.read.assert_called_once_with(self.auth,self.room.desktop,target_name="합성방",native_context=True,native_timeout=4)

    def test_filter_title_and_new_candidate_slot_changes_stop_before_reproof(self):
        for point in ((129,91),(150,138),(150,208),(100,330),(99,43)):
            with self.subTest(point=point):
                current=self.im.copy();current.putpixel(point,(10,30,50))
                self.room.desktop.screenshot_png.return_value=png(current)
                with self.assertRaisesRegex(h.NamedChatError,"hybrid_frame_changed"):
                    self.guard()(self.point)
        self.read.assert_not_called()

    def test_fresh_row_count_or_authoritative_query_contradiction_blocks(self):
        from copy import deepcopy
        current=self.im.copy();current.putpixel((120,570),(10,30,50))
        self.room.desktop.screenshot_png.return_value=png(current)
        for change in ("extra","query"):
            with self.subTest(change=change):
                stale=deepcopy(self.data)
                if change=="extra": stale["rows"].append([22,82,254,304,70,50007,1,1,5,0,48|8192])
                else: stale["rows"][1][10]=48|1024
                self.read.return_value=stale
                with self.assertRaisesRegex(h.NamedChatError,"hybrid_frame_changed"):
                    self.guard()(self.point,final=True)

    def test_scoped_final_requires_new_native_exact_hit_and_never_replays(self):
        current=self.im.copy();current.putpixel((120,570),(10,30,50))
        self.room.desktop.screenshot_png.return_value=png(current)
        win={"hwnd":31,"root":31,"parent":0,"pid":99,"rect":[0,0,400,640],"visible":1,"transparent":0}
        receipt={"point":list(self.point),"matches":1,"foreground":win,"hit":win,"uia_native":win,
                 "uia_pid":99,"uia_hit_role":50007,"uia_hit_same":1,"uia_owned":1,
                 "uia_enabled":1,"uia_offscreen":0,"title_hit_owned":1}
        dispatched=[]
        def click(*,guard,count):
            guard();dispatched.append(count)
        self.room.desktop.click_positioned.side_effect=click
        with patch.object(self.room,"_dual_result_point",return_value=self.point),patch.object(h,"_run") as run:
            run.return_value=json.dumps({**receipt,"matches":2}).encode()
            with self.assertRaisesRegex(h.NamedChatError,"hybrid_control_unverified"):
                self.room._click_verified_result(self.shell,self.data,self.row,self.auth,name="합성방")
            self.assertEqual(dispatched,[])
            run.reset_mock();run.return_value=json.dumps(receipt).encode()
            self.room._click_verified_result(self.shell,self.data,self.row,self.auth,name="합성방")
            self.assertEqual(dispatched,[2]);run.assert_called_once()
