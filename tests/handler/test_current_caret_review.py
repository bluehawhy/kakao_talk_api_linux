from contextlib import nullcontext
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from PIL import Image

from app import main
from app.desktop.desktop_control import DesktopCommandError, DesktopError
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
        args,kw=self.native.call_args_list[0]
        self.assertEqual(args[2:4],("current_review_keys","합성방"))
        self.assertNotIn(TEXT,args)
        self.assertEqual(kw["input_bytes"],TEXT.encode())
        self.assertTrue(kw["capture_with_input"])
        self.ledger.read.side_effect=lambda rid: ("draft", "dispatched_unconfirmed") if rid!=RID else None

    def test_unavailable_provider_returns_durable_key_receipt_without_post_snapshot_or_redraw(self):
        p=self.service.preview("viewer","draft",self.auth)
        # Only the mandatory fresh pre-dispatch snapshot is allowed. A second
        # full snapshot here reproduces the old slow post-write path.
        self.snapshot.side_effect=[self.sample,DesktopCommandError("fixture",kind="timeout")]
        out=self.service.draft("viewer",p["ticket"],self.auth,identity_confirmed=True)
        self.assertEqual(out,{"state":"draft_attempted","input_dispatch":"keys_attempted",
                              "value_verification":"readback_unavailable","composer_ocr":"unavailable","send_dispatched":False})
        self.assertEqual(self.snapshot.call_count,2)  # preview, consumed ticket
        self.service._redraw.assert_not_called()
        self.ledger.change.assert_called_with(self.ledger.begin.call_args.args[0],"dispatching","dispatched_unconfirmed")
        self.assertEqual([a.args[2] for a in self.native.call_args_list],
                         ["current_review_keys","inspect_current_review_composer"])
        self.assertIsNone(self.current._drafts[self.focus]) # cannot be used as exact native send proof
        with self.assertRaisesRegex(DesktopError,"self_review_ticket"):
            self.service.draft("viewer",p["ticket"],self.auth,identity_confirmed=True)
        self.assertEqual([a.args[2] for a in self.native.call_args_list],
                         ["current_review_keys","inspect_current_review_composer"])

    def test_ocr_match_is_only_a_hint_and_never_replays_input(self):
        desktop=self.current.hybrid.desktop
        desktop.capture_foreground_region.return_value=(self.sample.pixels,None)
        with patch.object(c,"_parse_facts",return_value=self.sample.facts), patch.object(c,"compare_draft",return_value="match"):
            out=self.service._current_draft_readback(self.sample,self.auth)
        self.assertEqual(out["composer_ocr"],"match")
        self.assertEqual(out["state"],"draft_attempted")
        self.assertEqual(out["value_verification"],"unavailable")
        self.assertFalse(out["send_dispatched"])
        desktop.capture_foreground_region.assert_called_once_with(self.sample.rect,expected_window_id=self.focus.window)
        self.assertEqual([a.args[2] for a in self.native.call_args_list],["inspect_current_review_composer"]*2)

    def test_changed_composer_cannot_supply_ocr_evidence(self):
        self.current.hybrid.desktop.capture_foreground_region.return_value=(self.sample.pixels,None)
        with patch.object(c,"_parse_facts",side_effect=[self.sample.facts,dict(self.sample.facts,send_enabled=False)]), patch.object(c,"compare_draft") as ocr:
            out=self.service._current_draft_readback(self.sample,self.auth)
        self.assertEqual(out["value_verification"],"target_changed")
        ocr.assert_not_called()

    def test_readable_empty_provider_gets_one_separate_readback_after_keys(self):
        empty=replace(self.sample,facts={**self.sample.facts,"value_state":"empty"})
        self.snapshot.return_value=empty
        p=self.service.preview("viewer","draft",self.auth)
        self.snapshot.side_effect=[empty,replace(empty,facts={**empty.facts,"value_state":"exact"})]
        out=self.service.draft("viewer",p["ticket"],self.auth,identity_confirmed=True)
        self.assertEqual((out["state"],out["input_dispatch"],out["value_verification"],out["send_dispatched"]),
                         ("draft_verified","keys_attempted","exact",False))
        self.assertEqual(self.snapshot.call_count,3)
        self.service._redraw.assert_not_called()
        self.native.assert_called_once()
        self.assertIsNone(self.current._drafts[self.focus])

    def test_post_key_readback_timeout_is_not_a_dispatch_failure_and_no_repeat(self):
        empty=replace(self.sample,facts={**self.sample.facts,"value_state":"empty"})
        self.snapshot.return_value=empty
        p=self.service.preview("viewer","draft",self.auth)
        self.snapshot.side_effect=[empty,DesktopCommandError("fixture",kind="timeout")]
        out=self.service.draft("viewer",p["ticket"],self.auth,identity_confirmed=True)
        self.assertEqual((out["state"],out["input_dispatch"],out["value_verification"],out["send_dispatched"]),
                         ("draft_attempted","keys_attempted","readback_unavailable",False))
        self.assertEqual(self.snapshot.call_count,3)
        self.service._redraw.assert_not_called()
        self.native.assert_called_once()
        self.ledger.read.return_value=("draft","dispatched_unconfirmed")
        # A later send still obtains its own fresh verified frame: no exact
        # receipt was manufactured by the draft job's successful completion.
        self.snapshot.side_effect=None
        self.snapshot.return_value=replace(empty,facts={**empty.facts,"value_state":"different"})
        with self.assertRaisesRegex(DesktopError,"self_review_value"):
            self.service.preview("viewer","send",self.auth)
        self.native.assert_called_once()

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
        self.assertEqual([a.args[2] for a in self.native.call_args_list],
                         ["current_review_keys","inspect_current_review_composer","current_review_send"])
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
        self.assertEqual([a.args[2] for a in self.native.call_args_list],
                         ["current_review_keys","inspect_current_review_composer"])

    def test_duplicate_last_outgoing_never_sends(self):
        self.prepare()
        t=self.sample.target
        with patch.object(self.service,"_tail",return_value=c.TailProof(t.focus,t.rect,(("right",b"x"),),True)):
            self.assertEqual(self.service.preview("viewer","send",self.auth)["state"],"already_present")
        self.assertEqual([a.args[2] for a in self.native.call_args_list],
                         ["current_review_keys","inspect_current_review_composer"])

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

    def test_deferred_input_confirm_returns_polling_job_before_slow_preflight_and_executes_once(self):
        from threading import Event
        import time
        entered,release=Event(),Event()
        path="/v1/desktop/chat-send/current-caret-review"
        headers={"Authorization":"Bearer fixture"}
        draft={"action":"draft","ticket":"x"*30,"confirmed":True,"identity_confirmed":True}
        expected={"state":"draft_attempted","input_dispatch":"keys_attempted","value_verification":"readback_unavailable","send_dispatched":False}
        def slow(*args,**kwargs):
            entered.set()
            try:
                if not release.wait(2):
                    raise RuntimeError("fixture timeout")
                args[2]()
                return expected
            finally:
                release.set()
        with patch.object(main,"authorize_viewer_session"),patch.object(main,"_tab_jobs",main.TabJobs()),patch.object(main,"_current_caret_review") as service:
            service.run.side_effect=slow
            client=TestClient(main.app)
            for body in (
                {"action":"preview_draft","text":TEXT},
                {"action":"preview_send"},
                {"action":"send","ticket":"x"*30,"confirmed":True,"identity_confirmed":True,"request_id":RID},
                {**draft,"identity_confirmed":False},
            ):
                self.assertEqual(client.post(path+"?deferred=true",headers=headers,json=body).status_code,422)
            service.run.assert_not_called()
            start=client.post(path+"?deferred=true",headers=headers,json=draft)
            try:
                self.assertEqual(start.status_code,202,start.text)
                self.assertTrue(entered.wait(1))
                poll="/v1/desktop/chat-send/tab-job/"+start.json()["job_id"]
                self.assertEqual(client.get(poll,headers=headers).status_code,202)
                self.assertEqual(client.get(poll,headers={"Authorization":"Bearer other"}).status_code,404)
            finally:
                release.set()
            for _ in range(30):
                result=client.get(poll,headers=headers)
                if result.status_code!=202:break
                time.sleep(.01)
            self.assertEqual(result.status_code,200,result.text)
            self.assertEqual(result.json(),expected)
            self.assertEqual(client.get(poll,headers=headers).json(),expected)
            service.run.assert_called_once()
