from contextlib import nullcontext
from unittest import TestCase
from unittest.mock import Mock, patch

from app.handler.current_chat import NativeDraft
from app.handler.internal_draft import Focus
from app.handler.named_chat import NamedChatError
from app.handler.strict_direct_send import StrictDirectSend
from app.handler.strict_send_proof import SendProofError, TailProof
from app.handler.visual_composer import _digest


class StrictDirectSendTests(TestCase):
    def setUp(self):
        self.current=Mock()
        self.room="합성 1:1"
        self.text="검증용 메시지."
        self.focus=Focus(4,4,self.room,2,"synthetic")
        self.user="viewer fixture"
        self.current.focus.return_value=self.focus
        self.current.service.ledger.read.return_value=None
        self.current.service.ledger.unresolved_fingerprint.return_value=False
        self.current.service._fingerprint.return_value="synthetic exact fingerprint"
        self.current._drafts={self.focus:NativeDraft(_digest(self.user),_digest(self.text),float("inf"))}
        self.current.send.return_value={"state":"dispatched_unconfirmed","delivery_verified":False}
        self.prior=TailProof(self.focus,(0,0,380,680),(("right",b"first"),("left",b"second")),False)
        self.auth=Mock()
        self.flow=StrictDirectSend(self.current)
        self.enterContext(patch("app.handler.strict_direct_send.desktop_transaction",return_value=nullcontext()))
        self.kind=self.enterContext(patch("app.handler.strict_direct_send._is_direct_kind",return_value=True))
        self.tail=self.enterContext(patch("app.handler.strict_direct_send.capture_tail",return_value=self.prior))

    def run_step(self,stage,ticket=None,*,session=None,name=None,text=None,request="synthetic-request"):
        return self.flow.run(stage,session or self.user,name or self.room,text or self.text,
                             request,self.auth,ticket=ticket)

    def test_exact_bound_verified_dispatch_and_confirmed_outgoing_bubble(self):
        approved=self.run_step("check")
        self.current.draft.assert_not_called()
        self.current.send.assert_not_called()
        draft=self.run_step("draft",approved["ticket"])
        self.current.draft.assert_called_once_with(self.text,self.auth,viewer=self.user,expected_focus=self.focus)
        self.current.send.assert_not_called()
        with patch.object(self.flow,"_delivered",return_value=True):
            result=self.run_step("send",draft["ticket"])
        self.current.send.assert_called_once_with("synthetic-request",self.auth,viewer=self.user,
              ticket_binding=(self.focus,_digest(self.text),"synthetic exact fingerprint"))
        self.assertEqual(result,{"state":"outgoing_bubble_verified","outgoing_verified":True,"delivery_verified":False})
        with self.assertRaisesRegex(NamedChatError,"stage_expired_or_changed"):
            self.run_step("send",draft["ticket"])
        self.assertEqual(self.current.send.call_count,1)

    def test_wrong_viewer_room_or_literal_never_use_checked_ticket(self):
        for options in ({"session":"another"}, {"name":"다른 방"}, {"text":"달라요."},
                        {"request":"another-request"}):
            checked=self.run_step("check")
            with self.assertRaisesRegex(NamedChatError,"stage_expired_or_changed"):
                self.run_step("draft",checked["ticket"],**options)
        self.current.draft.assert_not_called()
        self.current.send.assert_not_called()

    def test_already_outgoing_same_does_not_draft_or_send(self):
        self.tail.return_value=TailProof(self.focus,self.prior.geometry,self.prior.sequence,True)
        self.assertEqual(self.run_step("check"),{"state":"already_present"})
        self.current.draft.assert_not_called()
        self.current.send.assert_not_called()

    def test_unverified_bottom_or_direct_type_does_not_draft_or_send(self):
        for reason in ("send_proof_direct_unverified","send_history_bottom_unverified"):
            self.tail.side_effect=SendProofError(reason)
            with self.assertRaisesRegex(NamedChatError,reason):
                self.run_step("check")
        self.current.draft.assert_not_called()
        self.current.send.assert_not_called()

    def test_changed_room_after_check_is_rejected_before_draft(self):
        checked=self.run_step("check")
        self.current.focus.return_value=Focus(6,6,self.room,2,"synthetic")
        with self.assertRaisesRegex(NamedChatError,"strict_direct_room_changed"):
            self.run_step("draft",checked["ticket"])
        self.current.draft.assert_not_called()
        self.current.send.assert_not_called()

    def test_changed_history_and_unverified_draft_each_block_send(self):
        approved=self.run_step("check")
        draft=self.run_step("draft",approved["ticket"])
        self.tail.return_value=TailProof(self.focus,self.prior.geometry,(("right",b"other"),),False)
        with self.assertRaisesRegex(NamedChatError,"send_history_changed"):
            self.run_step("send",draft["ticket"])
        self.tail.return_value=self.prior
        approved=self.run_step("check")
        draft=self.run_step("draft",approved["ticket"])
        self.current._drafts.clear()
        with self.assertRaisesRegex(NamedChatError,"strict_direct_draft_unverified"):
            self.run_step("send",draft["ticket"])
        self.current.send.assert_not_called()

    def test_uncertain_persistent_fingerprint_blocks_new_request(self):
        self.current.service.ledger.unresolved_fingerprint.return_value=True
        with self.assertRaisesRegex(NamedChatError,"strict_direct_previous_send_unknown"):
            self.run_step("check",request="new-attempt")
        self.current.send.assert_not_called()

    def test_dispatch_unknown_has_no_second_dispatch_or_history_claim(self):
        checked=self.run_step("check")
        draft=self.run_step("draft",checked["ticket"])
        self.current.send.return_value={"state":"dispatch_unknown","delivery_verified":False}
        with patch.object(self.flow,"_delivered") as delivered:
            self.assertEqual(self.run_step("send",draft["ticket"])["state"],"dispatch_unknown")
            delivered.assert_not_called()
        with self.assertRaises(NamedChatError):
            self.run_step("send",draft["ticket"])
        self.assertEqual(self.current.send.call_count,1)


    def test_strict_api_requires_auth_and_a_stage_correct_ticket(self):
        from fastapi import HTTPException
        from fastapi.testclient import TestClient
        from app import main
        def viewer(auth):
            if auth!="Bearer fixture":
                raise HTTPException(401)
        req={"name":self.room,"text":self.text,"request_id":"0d1907fb-f022-41f1-bbed-32e5cb15cc71"}
        path="/v1/desktop/chat-send/strict-direct"
        headers={"Authorization":"Bearer fixture"}
        with patch.object(main,"authorize_viewer_session",side_effect=viewer),patch.object(
                main,"_strict_direct",self.flow):
            client=TestClient(main.app)
            self.assertEqual(client.post(path,json={**req,"stage":"check"}).status_code,401)
            self.assertEqual(client.post(path,json={**req,"stage":"send"},headers=headers).status_code,422)
            self.assertEqual(client.post(path,json={**req,"stage":"check","ticket":"A"*32},headers=headers).status_code,422)
            result=client.post(path,json={**req,"stage":"check"},headers=headers)
            self.assertEqual(result.status_code,200)
            self.assertEqual(result.headers["cache-control"],"no-store")
            self.assertEqual(result.json()["state"],"preflight_verified")
            self.current.draft.assert_not_called()
            self.current.send.assert_not_called()

    def test_diagnose_unknown_kind_still_checks_composer_and_native_bottom_without_text(self):
        self.current.hybrid._snapshot_room.return_value={"native_geometry":self.prior.geometry},[1],None
        with patch("app.handler.strict_direct_send._read_room_kind",return_value=("unknown",None)),patch(
                "app.handler.strict_direct_send.viewport_spec",return_value="owned_history"),patch(
                "app.handler.strict_direct_send.probe_history_bottom",return_value=False) as bottom:
            diagnostic=self.flow.diagnose_room(self.room,self.auth)
        self.assertEqual(diagnostic,{"state":"diagnosed","room_kind":"unknown","kind_source":None,
                                       "composer_proven":True,"viewport_proven":True,"history_bottom":"not_at_bottom"})
        bottom.assert_called_once()
        self.tail.assert_not_called()
        self.current.draft.assert_not_called()
        self.current.send.assert_not_called()
