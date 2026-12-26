from contextlib import nullcontext
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from PIL import Image

from app import main
from app.desktop.desktop_control import DesktopError
from app.desktop.window_switch import Native, Target
from app.handler.current_caret_review import CurrentCaretReview
from app.handler.internal_draft import Focus
from app.handler.named_chat import NamedChatError
from app.selftest import caret_review as c

TEXT="잘 가나?? 🩷"
RID="a7ce1884-351b-45ba-a884-d28668e7542f"


class GeneralReviewTests(TestCase):
    def setUp(self):
        self.enterContext(patch.object(c,"desktop_transaction",return_value=nullcontext()))
        self.current=Mock()
        self.current.service._fingerprint.side_effect=lambda *args: str(args)
        self.current._drafts={}
        self.ledger=Mock()
        self.ledger.unresolved_fingerprint.return_value=False
        self.ledger.read.return_value=None
        self.service=c.ReviewedSelfCaret(self.current,self.ledger,target="current",room="합성방",text=TEXT)
        self.focus=Focus(9,9,"합성방",12,"13")
        target=Target("room",self.focus,Native(4,5,"6",(0,0,400,600),True),(0,0,400,600))
        self.sample=c.Sample(target,(0,480,400,540),(0,0,400,600),Image.new("RGB",(400,600),"white"),
             {"candidate_count":1,"eligible":True,"focus_proof":"caret","pointer":"same_pid_background",
              "value_state":"unavailable","room_kind":"unknown","sources":[],"send_button_count":1,"send_enabled":True})
        self.snapshot=self.enterContext(patch.object(self.service,"_snapshot",return_value=self.sample))
        self.enterContext(patch.object(self.service,"_check_target"))
        self.enterContext(patch.object(self.service,"_redraw",return_value=False))
        self.native=self.enterContext(patch.object(c,"_run",side_effect=lambda *args,**kw:
            b"keys_attempted" if args[2]=="current_review_keys" else b"send_attempted"))
        self.auth=Mock()

    def prepare(self):
        p=self.service.preview("viewer","draft",self.auth)
        self.assertEqual(p["test_text"],TEXT)
        self.assertEqual(p["room_name"],"합성방")
        self.assertEqual(p["target"],"current")
        self.native.assert_not_called()
        self.assertEqual(self.service.draft("viewer",p["ticket"],self.auth,identity_confirmed=True)["state"],"draft_attempted")
        self.assertIsNone(self.current._drafts[self.focus])
        args,kw=self.native.call_args
        self.assertEqual(args[2:4],("current_review_keys","합성방"))
        self.assertNotIn(TEXT,args)
        self.assertEqual(kw["input_bytes"],TEXT.encode())
        self.assertTrue(kw["capture_with_input"])
        self.ledger.read.side_effect=lambda rid: ("draft", "dispatched_unconfirmed") if rid!=RID else None

    def test_variable_message_requires_confirmed_input_then_one_send_and_verifies_append(self):
        self.prepare()
        t=self.sample.target
        old=c.TailProof(t.focus,t.rect,(("right",b"a"),("right",b"b")),False)
        new=c.TailProof(t.focus,t.rect,(("right",b"a"),("right",b"b"),("right",b"new")),True)
        with patch.object(self.service,"_tail",side_effect=[old,old,new]),patch.object(c.time,"sleep"):
            p=self.service.preview("viewer","send",self.auth)
            r=self.service.send("viewer",p["ticket"],RID,self.auth,identity_confirmed=True)
        self.assertEqual(r["state"],"outgoing_bubble_verified")
        self.assertFalse(r["delivery_verified"])
        self.assertEqual(self.native.call_count,2)
        self.assertEqual(self.native.call_args.args[2],"current_review_send")
        self.assertEqual(self.native.call_args.kwargs["input_bytes"],TEXT.encode())

    def test_unconfirmed_or_changed_frame_never_types(self):
        p=self.service.preview("viewer","draft",self.auth)
        with self.assertRaisesRegex(DesktopError,"self_review_confirmation"):
            self.service.draft("viewer",p["ticket"],self.auth)
        self.snapshot.return_value=replace(self.sample,pixels=Image.new("RGB",(400,600),"black"))
        with self.assertRaisesRegex(DesktopError,"self_review_changed"):
            self.service.draft("viewer",p["ticket"],self.auth,identity_confirmed=True)
        self.native.assert_not_called()

    def test_unknown_prior_draft_never_sends(self):
        self.prepare()
        self.ledger.read.side_effect=None
        self.ledger.read.return_value=("draft","dispatch_unknown")
        with self.assertRaisesRegex(DesktopError,"self_review_prior_attempt"):
            self.service.preview("viewer","send",self.auth)
        self.native.assert_called_once()

    def test_duplicate_last_outgoing_never_sends(self):
        self.prepare()
        t=self.sample.target
        with patch.object(self.service,"_tail",return_value=c.TailProof(t.focus,t.rect,(("right",b"x"),),True)):
            self.assertEqual(self.service.preview("viewer","send",self.auth)["state"],"already_present")
        self.native.assert_called_once()

    def test_manager_requires_current_verified_open_and_own_viewer(self):
        with patch("app.handler.current_caret_review.desktop_transaction",return_value=nullcontext()), \
             patch("app.handler.current_caret_review.ReviewedSelfCaret",return_value=self.service):
            self.current.focus.return_value=self.focus
            self.current.verified_open_focus.return_value=None
            manager=CurrentCaretReview(self.current)
            with self.assertRaisesRegex(NamedChatError,"self_review_target"):
                manager.run("viewer","preview_draft",self.auth,text=TEXT)
            self.current.verified_open_focus.return_value=self.focus
            manager.run("viewer","preview_draft",self.auth,text=TEXT)
            with self.assertRaisesRegex(NamedChatError,"self_review_ticket"):
                manager.run("other","preview_send",self.auth)
            self.native.assert_not_called()


class GeneralReviewApiTests(TestCase):
    def test_invalid_or_unconfirmed_requests_do_not_call_service(self):
        client=TestClient(main.app)
        path="/v1/desktop/chat-send/current-caret-review"
        with patch.object(main,"authorize_viewer_session"),patch.object(main,"_current_caret_review") as service:
            for payload in (
                {"action":"draft","ticket":"x"*30,"confirmed":True},
                {"action":"send","ticket":"x"*30,"request_id":RID,"confirmed":True,"identity_confirmed":True,"text":TEXT},
                {"action":"preview_draft","text":TEXT,"room":"other"},
                {"action":"send","ticket":"x"*30,"request_id":RID,"confirmed":False,"identity_confirmed":True},
            ):
                self.assertEqual(client.post(path,json=payload).status_code,422)
            service.run.assert_not_called()
            service.run.return_value={"state":"preview"}
            response=client.post(path,json={"action":"preview_draft","text":TEXT})
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.headers["cache-control"],"no-store")
            self.assertEqual(service.run.call_args.kwargs["text"],TEXT)
