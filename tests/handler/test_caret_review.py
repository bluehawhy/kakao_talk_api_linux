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
               "value_state":"unavailable","sources":[],"send_button_count":1,"send_enabled":True}
        self.sample=c.Sample(target,(0,480,400,540),(0,480,400,120),Image.new("RGB",(400,120),"white"),facts)
        self.snapshot=self.enterContext(patch.object(self.service,"_snapshot",return_value=self.sample))
        self.enterContext(patch.object(self.service,"_check_target"))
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
