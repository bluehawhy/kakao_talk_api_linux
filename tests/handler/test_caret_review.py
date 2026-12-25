from contextlib import nullcontext
import json
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, patch

from PIL import Image

from app.selftest import caret_review as c
from app.desktop.window_switch import Native,Target
from app.handler.internal_draft import Focus
from app.desktop.desktop_control import DesktopCommandError, DesktopError


class CaretReviewTests(TestCase):
    def setUp(self):
        self.env=self.enterContext(patch.dict("os.environ",{"KAKAO_WEB_AUTO_SELF_CHAT_NAME":"self"}))
        self.enterContext(patch.object(c,"desktop_transaction",return_value=nullcontext()))
        self.current=Mock()
        self.current.service._fingerprint.side_effect=lambda *args: str(args)
        self.ledger=Mock()
        self.ledger.unresolved_fingerprint.return_value=False
        self.ledger.read.return_value=None
        self.service=c.ReviewedSelfCaret(self.current,self.ledger)
        self.auth=Mock()
        f=Focus(1,1,"self",2,"3")
        target=Target("room",f,Native(4,5,"6",(0,0,400,600),True),(0,0,400,600))
        facts={"candidate_count":1,"eligible":True,"focus_proof":"caret","pointer":"same_pid_background",
               "value_state":"unavailable","room_kind":"self","sources":[],"send_button_count":1,"send_enabled":True}
        self.sample=c.Sample(target,(0,480,400,540),(0,480,400,120),Image.new("RGB",(400,120),"white"),facts)
        self.snapshot=self.enterContext(patch.object(self.service,"_snapshot",return_value=self.sample))
        self.enterContext(patch.object(self.service,"_check_target"))
        self.redraw=self.enterContext(patch.object(self.service,"_redraw",return_value=False))
        self.native=self.enterContext(patch.object(self.service,"_native",side_effect=lambda mode,*args,**kwargs: b"keys_attempted" if mode=="self_review_keys" else b"send_attempted"))

    def prepare(self):
        probe=self.service.preview("viewer","draft",self.auth)
        self.service.draft("viewer",probe["ticket"],self.auth,confirmed=True)

    def test_requires_explicit_review_and_ticket_cannot_replay(self):
        probe=self.service.preview("viewer","draft",self.auth)
        with self.assertRaisesRegex(DesktopError,"self_review_confirmation"):
            self.service.draft("viewer",probe["ticket"],self.auth,confirmed=False)
        self.native.assert_not_called()
        self.service.draft("viewer",probe["ticket"],self.auth,confirmed=True)
        self.native.assert_called_once()
        with self.assertRaisesRegex(DesktopError,"self_review_ticket"):
            self.service.draft("viewer",probe["ticket"],self.auth,confirmed=True)
        with self.assertRaisesRegex(DesktopError,"self_review_prior_attempt"):
            self.service.preview("viewer","draft",self.auth)

    def test_changed_pixels_never_type(self):
        probe=self.service.preview("viewer","draft",self.auth)
        self.snapshot.return_value=replace(self.sample,pixels=Image.new("RGB",(400,120),"black"))
        with self.assertRaisesRegex(DesktopError,"self_review_changed"):
            self.service.draft("viewer",probe["ticket"],self.auth)
        self.native.assert_not_called()

    def test_prior_attempt_required_and_duplicate_suppressed(self):
        with self.assertRaisesRegex(DesktopError,"self_review_prior_attempt"):
            self.service.preview("viewer","send",self.auth)
        self.prepare()
        probe=self.service.preview("viewer","send",self.auth)
        with patch.object(self.service,"_tail",return_value=c.TailProof(self.sample.target.focus,self.sample.target.rect,(),True)):
            self.assertEqual(self.service.send("viewer",probe["ticket"],"one",self.auth)["state"],"already_present")
        self.assertEqual(self.native.call_count,1)

    def test_unknown_send_never_retries(self):
        self.prepare()
        probe=self.service.preview("viewer","send",self.auth)
        self.native.side_effect=DesktopError("unknown")
        with patch.object(self.service,"_tail",return_value=c.TailProof(self.sample.target.focus,self.sample.target.rect,(),False)):
            self.assertEqual(self.service.send("viewer",probe["ticket"],"one",self.auth)["state"],"dispatch_unknown")
        self.assertEqual(self.native.call_count,2)
        with self.assertRaisesRegex(DesktopError,"self_review_prior_attempt"):
            self.service.preview("viewer","send",self.auth)


    def test_explicit_native_prekey_refusal_is_not_an_unknown_input(self):
        probe=self.service.preview("viewer","draft",self.auth)
        self.native.side_effect=DesktopCommandError("native",kind="exit",returncode=95)
        out=self.service.draft("viewer",probe["ticket"],self.auth)
        self.assertEqual(out,{"state":"draft_blocked","reason":"self_review_value"})
        self.assertIsNone(self.service.attempt)
        self.ledger.change.assert_called_with(self.ledger.begin.call_args.args[0],"dispatching","blocked")
        self.native.assert_called_once()

    def test_known_pre_dispatch_send_refusal_needs_fresh_review_not_retry(self):
        self.prepare()
        probe=self.service.preview("viewer","send",self.auth)
        self.native.side_effect=DesktopCommandError("native",kind="exit",returncode=82)
        with patch.object(self.service,"_tail",return_value=c.TailProof(self.sample.target.focus,self.sample.target.rect,(),False)):
            out=self.service.send("viewer",probe["ticket"],"one",self.auth)
        self.assertEqual(out,{"state":"not_dispatched","reason":"self_review_button","delivery_verified":False})
        self.assertFalse(self.service.attempt[3])
        self.ledger.change.assert_called_with("one","dispatching","blocked")
        self.assertEqual(self.native.call_count,2)

    def test_unique_new_parent_row_verifies_local_outgoing_not_composer_empty(self):
        self.prepare()
        probe=self.service.preview("viewer","send",self.auth)
        f,g=self.sample.target.focus,self.sample.target.rect
        old=c.TailProof(f,g,(("right",b"a"),("right",b"b"),("right",b"c")),False)
        new=c.TailProof(f,g,(("right",b"b"),("right",b"c"),("right",b"fixed")),True)
        with patch.object(self.service,"_tail",side_effect=[old,new]), patch.object(c.time,"sleep"):
            out=self.service.send("viewer",probe["ticket"],"one",self.auth)
        self.assertEqual(out,{"state":"outgoing_bubble_verified","outgoing_verified":True,"delivery_verified":False})
        self.ledger.change.assert_called_with("one","dispatched_unconfirmed","outgoing_bubble_verified")


    def test_actual_provider_receipt_requires_all_ten_sources(self):
        facts=dict(self.sample.facts)
        facts["sources"]=[{"source":source,"status":"unavailable","length":-1,"text":None} for source in sorted(c.SOURCES)]
        self.assertEqual(c._parse_facts(json.dumps(facts).encode()),facts)
        facts["sources"].pop()
        with self.assertRaisesRegex(DesktopError,"self_review_composer"):
            c._parse_facts(json.dumps(facts).encode())

    def as_heart(self):
        self.service.target="heart"
        self.sample=replace(self.sample,facts={**self.sample.facts,"room_kind":"unknown"},
            target=replace(self.sample.target,focus=replace(self.sample.target.focus,title=c.HEART_TITLE)))
        self.snapshot.return_value=self.sample

    def test_heart_requires_explicit_identity_and_visual_history_review(self):
        self.as_heart()
        d=self.service.preview("viewer","draft",self.auth)
        self.assertEqual(d["target"],"heart")
        self.assertEqual(d["room_kind"],"unknown")
        with self.assertRaisesRegex(DesktopError,"self_review_confirmation"):
            self.service.draft("viewer",d["ticket"],self.auth)
        self.native.assert_not_called()
        self.service.draft("viewer",d["ticket"],self.auth,identity_confirmed=True)
        with patch.object(self.service,"_tail",side_effect=DesktopError("self_review_history")):
            p=self.service.preview("viewer","send",self.auth)
            self.assertEqual(p["history_state"],"visual_review")
            with self.assertRaisesRegex(DesktopError,"self_review_history"):
                self.service.send("viewer",p["ticket"],"a",self.auth,identity_confirmed=True)
            p=self.service.preview("viewer","send",self.auth)
            out=self.service.send("viewer",p["ticket"],"b",self.auth,
                                  identity_confirmed=True,history_confirmed=True)
        self.assertEqual(out["state"],"dispatched_unconfirmed")
        self.assertEqual(self.native.call_count,2)
        self.assertFalse(out["delivery_verified"])

    def test_post_input_redraw_without_second_write(self):
        self.as_heart()
        probe=self.service.preview("viewer","draft",self.auth)
        exact=replace(self.sample,facts={**self.sample.facts,"value_state":"exact"})
        self.snapshot.side_effect=[self.sample,self.sample,exact]
        self.redraw.return_value=True
        out=self.service.draft("viewer",probe["ticket"],self.auth,identity_confirmed=True)
        self.assertEqual(out["state"],"draft_verified")
        self.native.assert_called_once()
        self.redraw.assert_called_once()

    def test_heart_fingerprint_separate_from_self(self):
        self_fp=self.service._fingerprint("send")
        self.as_heart()
        self.assertNotEqual(self_fp,self.service._fingerprint("send"))

    def test_only_scoped_photo_pixels_may_change(self):
        self.as_heart()
        sample=replace(self.sample,footer=(0,0,400,600),
                       pixels=Image.new("RGB",(400,600),"white"),
                       media=(((30,100,120,220),b"unchanged"),))
        img=sample.pixels.copy()
        img.paste("blue",(30,100,120,220))
        self.assertTrue(c._same(sample,replace(sample,pixels=img)))
        self.assertFalse(c._same(sample,replace(sample,pixels=img,media=())))
        img.paste("black",(0,0,20,20))
        self.assertFalse(c._same(sample,replace(sample,pixels=img)))

    def test_heart_media_requires_exact_scoped_child_and_name(self):
        self.as_heart()
        target=self.sample.target
        receipt={"_native_room_focus":target.focus,
                 "context_binding":{"x11_window":target.focus.window},
                 "window_identity":{"x11":{"rect":target.rect}},
                 "rows":[[11,0,130,390,200,50020,0,0,0,0,0],
                         [14,63,159,169,150,50026,0,0,0,0,0],
                         [15,240,310,48,20,50020,0,0,0,0,0]],
                 "names":[{"id":11,"name":"Synthetic, 사진, 오후 4:06","status":"read"}],
                 "raw_name_scope":[11]}
        with patch.object(c,"inspect",return_value=receipt):
            media=self.service._media(target,self.sample.rect,self.auth)
            self.assertEqual(len(media),1)
            self.assertEqual(media[0][0],(63,159,232,309))
            receipt["rows"].append([16,80,165,30,20,50020,0,0,0,0,0])
            self.assertEqual(self.service._media(target,self.sample.rect,self.auth),())

    def test_heart_duplicate_detected_at_preview_no_ticket(self):
        self.as_heart()
        probe=self.service.preview("viewer","draft",self.auth)
        self.service.draft("viewer",probe["ticket"],self.auth,identity_confirmed=True)
        with patch.object(self.service,"_tail",return_value=c.TailProof(self.sample.target.focus,self.sample.target.rect,(),True)):
            result=self.service.preview("viewer","send",self.auth)
        self.assertEqual(result["state"],"already_present")
        self.assertNotIn("ticket",result)
        self.native.assert_called_once()

    def test_positive_unique_media_anchor_and_negative_unknown_later_row(self):
        self.as_heart()
        target=self.sample.target
        label="Synthetic, 사진, 오후 4:06"
        anchor=c.hashlib.sha256(label.encode()).digest()
        before=replace(self.sample,media=(((63,159,232,309),anchor),))
        receipt={"_native_room_focus":target.focus,
                 "context_binding":{"x11_window":target.focus.window},
                 "window_identity":{"x11":{"rect":target.rect}},
                 "bounds":(0,0,400,600),"rows":[
                     [11,0,130,390,200,50020,0,0,0,0,0],
                     [14,63,159,169,150,50026,0,0,0,0,0],
                     [20,0,340,390,55,50020,0,0,0,0,0]],
                 "names":[{"id":11,"name":label,"status":"read"}],
                 "raw_name_scope":[11]}
        entry=((0,340,390,395),"outgoing",c.TEST_TEXT,"uia","read",(250,350,380,390))
        with patch.object(c,"inspect",return_value=receipt), patch.object(
            c,"_parent_entries",return_value=[entry]), patch.object(
            self.service,"_target",return_value=target):
            self.assertTrue(self.service._media_append(before,target,self.auth))
            receipt["rows"].append([30,0,400,390,30,50020,0,0,0,0,0])
            self.assertFalse(self.service._media_append(before,target,self.auth))
            receipt["rows"].pop()
            receipt["rows"].pop(1)
            self.assertFalse(self.service._media_append(before,target,self.auth))
            receipt["rows"].insert(1,[14,63,159,169,150,50026,0,0,0,0,0])
            receipt["names"][0]["name"]="Other"
            self.assertFalse(self.service._media_append(before,target,self.auth))
