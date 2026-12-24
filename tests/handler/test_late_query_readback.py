"""Synthetic delayed filter-render proofs; never actual Kakao input."""
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from PIL import Image
from app.handler import hybrid_room as h, open_review


class LateQueryTests(unittest.TestCase):
    def setUp(self):
        self.shell=h.Shell(1,2,"3","카카오톡",400,640)
        self.room=h.HybridRoom(desktop=Mock(),native=Mock())
        self.edit=[16,100,80,220,20,50004,1,1,0,0,48]
        self.geo=(0,0,400,640)
        self.image=Image.new("RGB",(400,640),"white")
        self.query=self.image.crop((100,80,320,100))
        self.auth=Mock()
        self.frame={"bounds":self.geo,"_native_shell":self.shell,"_native_geometry":self.geo,
                    "rows":[self.edit],"_verified_visual_chat":True}
        self.enterContext(patch.object(self.room,"_guard_shell",return_value=self.geo))
        self.enterContext(patch.object(h.nav,"_header",return_value=True))
        self.enterContext(patch.object(h.nav,"_keyboard_search_edit",return_value=None))
        self.enterContext(patch.object(h.nav,"_search_edits",side_effect=lambda d:d["rows"]))
        self.enterContext(patch.object(h,"_image",return_value=self.image))
        self.enterContext(patch.object(h,"_crop",return_value=self.image))
        self.enterContext(patch.object(h.time,"sleep"))
        self.ocr=self.enterContext(patch.object(h,"_ocr",return_value=[[SimpleNamespace(confidence=92,text="synthetic",x=0)]]))
        self.equal=self.enterContext(patch.object(open_review,"_equal_edit",return_value=True))
        self.observe=self.enterContext(patch.object(h,"inspect",return_value=self.frame))
        self.evidence=SimpleNamespace(heading_image=b"heading",rows=[[20,75,112,300,70,50007,1,1,4,0,48]],image_digests=(b"title",))
        self.capture=self.enterContext(patch.object(open_review,"_snapshot_evidence",return_value=(self.evidence,self.query,[],[])))

    def read(self):
        return self.room._late_query_readback(self.shell,self.frame,self.edit,"synthetic",self.auth,
                                               deadline=time.monotonic()+6)

    def test_late_crop_requires_two_fresh_stable_observations_and_exact_profiles(self):
        self.assertEqual(self.read(),(self.frame,"late_crop_exact"))
        self.assertEqual(self.observe.call_count,2)
        self.assertEqual([x.kwargs["language"] for x in self.ocr.call_args_list],["kor+eng","kor"])
        self.room.desktop.press.assert_not_called()
        self.room.native.enter_query.assert_not_called()

    def test_native_empty_or_conflict_veto_even_after_a_prior_frame(self):
        for flags in (512,1024):
            self.ocr.reset_mock()
            mismatch={**self.frame,"rows":[[*self.edit[:10],48|flags]]}
            self.observe.side_effect=[self.frame,mismatch]
            with self.assertRaisesRegex(h.NamedChatError,"search_value_mismatch"):
                self.read()
            self.ocr.assert_not_called()

    def test_geometry_changed_or_discordant_ocr_never_verifies(self):
        moved={**self.frame,"bounds":(1,0,400,640)}
        self.observe.side_effect=[moved]
        with self.assertRaisesRegex(h.NamedChatError,"search_repaint_unconfirmed"):
            self.read()
        self.observe.side_effect=None
        self.observe.return_value=self.frame
        self.ocr.side_effect=[self.ocr.return_value,[[SimpleNamespace(confidence=99,text="different",x=0)]]]*3
        self.assertEqual(self.read(),(self.frame,"unavailable"))

    def test_unstable_title_requires_a_new_pair_and_never_guesses(self):
        different=SimpleNamespace(heading_image=b"heading",rows=self.evidence.rows,image_digests=(b"new",))
        self.capture.side_effect=[(self.evidence,self.query,[],[]),(different,self.query,[],[])]*2
        self.assertEqual(self.read(),(self.frame,"unavailable"))
        self.ocr.assert_not_called()
        self.room.desktop.press.assert_not_called()

    def test_two_initial_placeholder_samples_then_stable_exact_value(self):
        # 실제 마지막 검색에서 UI상 placeholder가 먼저 보이고, 이후
        # 검색 글자/후보가 렌더된 상황. 기존 write는 재실행하지 않는다.
        changed=SimpleNamespace(heading_image=b"heading",rows=self.evidence.rows,image_digests=(b"new_title",))
        self.capture.side_effect=[(self.evidence,self.query,[],[])]*2+[(changed,self.query,[],[])]*2
        low=[[SimpleNamespace(confidence=94,text="placeholder",x=0)]]
        self.ocr.side_effect=[low,low,self.ocr.return_value,self.ocr.return_value]
        self.assertEqual(self.read(),(self.frame,"late_crop_exact"))
        self.assertEqual(self.observe.call_count,4)
        self.room.desktop.press.assert_not_called()
        self.room.native.enter_query.assert_not_called()
        self.room.desktop.click.assert_not_called()

    def test_late_query_success_cannot_bypass_unique_title_verification(self):
        # Even an independently exact filter may contain multiple identical
        # titles. The existing verified result selector must still refuse.
        r1=[20,75,112,300,70,50007,1,1,4,0,48|65536]
        r2=[21,75,182,300,70,50007,1,1,4,0,48|65536]
        with patch.object(self.room,"prepare_search",return_value=(self.shell,self.frame,True)), \
             patch.object(h,"result_rows",return_value=[r1,r2]), \
             patch.object(self.room,"select_open") as opened:
            with self.assertRaisesRegex(h.NamedChatError,"room_ambiguous"):
                self.room.open("synthetic",authorize=self.auth,recover_query_paint=True)
            opened.assert_not_called()


if __name__=="__main__":
    unittest.main()
