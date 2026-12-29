from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4
import time

from fastapi import HTTPException

from app.handler.current_chat import NativeDraft, _viewer_digest
from app.handler.internal_draft import Focus
from app.handler.named_chat import Ledger, NamedChatError
from app.handler.server_send_flow import ServerSendFlow, _append_verified
from app.handler.visual_composer import _digest
from app.handler.web_chat_send import WebChatSend


class FakeThread:
    """Explicitly run deferred job after checking durable queued receipt."""
    pending=None

    def __init__(self,*,target,args,**kwargs):
        self.pending=lambda: target(*args)

    def start(self):
        FakeThread.pending=self.pending


class ServerSendFlowTests(TestCase):
    def setUp(self):
        root=self.enterContext(TemporaryDirectory())
        self.ledger=Ledger(Path(root)/"ledger.sqlite")
        self.enterContext(patch.dict("os.environ",{"KAKAO_CONTROL_TOKEN":"synthetic-test-key-not-real"}))
        self.enterContext(patch("app.handler.server_send_flow.desktop_transaction",return_value=nullcontext()))
        self.enterContext(patch("app.handler.server_send_flow.time.sleep"))
        self.enterContext(patch("app.handler.server_send_flow.Thread",FakeThread))
        self.native_empty=self.enterContext(patch("app.handler.server_send_flow.read_native_draft",return_value=""))
        self.text="합성\n\n테스트\n"
        self.owner="synthetic owner";self.room="R"*32;self.key=str(uuid4())
        self.focus=Focus(10,10,"synthetic room",20,"synthetic start")
        self.auth=Mock();self.rooms=Mock();self.rooms.guard_room.return_value=self.focus
        self.current=Mock();self.current._drafts={};self.current._recovery_viewers={}
        self.current.service=WebChatSend(ledger=self.ledger,hybrid=Mock())
        self.h=self.current.hybrid
        self.h._same_native_composer.side_effect=lambda a,b,c,d:a==c and b[1:6]==d[1:6]
        self.data={"native_geometry":(0,0,1280,800),"bounds":(0,0,1280,800)}
        self.edit=[1,100,700,1000,760,50004,0,0,0,0,1024|16384]
        empty=self.edit.copy();empty[10]=512
        self.h.verify_accessibility.return_value=(self.data,self.edit,None)
        self.h._snapshot_native_composer.return_value=(self.data,empty,None)
        self.before=[(_digest("previous"),"09:10"),(_digest("anchor"),"09:11")]
        self.after=self.before+[(_digest(self.text),"09:12")]
        self.dispatched=False
        self.current._app_tail.side_effect=lambda *a,**k: list(self.after if self.dispatched else self.before)
        self.proof=NativeDraft(_viewer_digest(self.owner),_digest(self.text),time.monotonic()+180,True)
        self.current._prepare_send.return_value=(self.focus,self.proof,self.text,self.data,self.edit,object(),"canonical",self.before[-1])
        self.current.draft.side_effect=lambda *a,**kw:self.current._drafts.update({self.focus:self.proof})
        def dispatch(*args,**kwargs):
            self.assertEqual(self.ledger.read(self.key),("canonical","dispatching"))
            self.dispatched=True
        self.current.send_button.dispatch.side_effect=dispatch
        self.flow=ServerSendFlow(self.current,self.rooms)

    def submit(self,text=None):
        return self.flow.submit(self.key,self.owner,self.room,self.text if text is None else text,self.auth)

    def run_job(self):
        receipt=self.submit()
        self.assertEqual(receipt["state"],"queued")
        self.assertTrue(self.ledger.read(self.key))
        self.current.draft.assert_not_called()
        FakeThread.pending()
        return self.flow.status(self.key,self.owner,self.auth)

    def test_exact_new_outgoing_and_empty_once_shared_durable_id(self):
        receipt=self.run_job()
        self.assertEqual(receipt["state"],"outgoing_bubble_verified")
        self.assertTrue(receipt["composer_empty_verified"] and receipt["outgoing_verified"])
        self.assertFalse(receipt["delivery_verified"])
        self.current.draft.assert_called_once()
        self.current.send_button.dispatch.assert_called_once()
        self.assertEqual(self.submit(),receipt)
        self.assertNotIn(self.text.encode(),self.ledger.path.read_bytes())
        self.assertEqual(self.ledger.read(self.key)[1],"outgoing_bubble_verified")
        with self.assertRaisesRegex(NamedChatError,"request_id_payload_conflict"):
            self.submit("another")
        # A legacy/photo ID cannot be re-used as a new one-tap operation.
        other=str(uuid4());self.ledger.begin(other,"legacy")
        with self.assertRaisesRegex(NamedChatError,"request_id_already_used"):
            self.flow.submit(other,self.owner,self.room,self.text,self.auth)

    def test_existing_draft_wrong_room_or_auth_never_mutates(self):
        self.current._drafts[self.focus]=self.proof
        self.h._snapshot_native_composer.side_effect=NamedChatError("hybrid_composer_not_empty")
        receipt=self.run_job()
        self.assertEqual(receipt["state"],"blocked")
        self.current.draft.assert_not_called()
        self.current.send_button.dispatch.assert_not_called()

    def test_read_only_favorite_token_never_reaches_composer_or_native_send(self):
        from app.handler.app_rooms import AppRooms
        from tests.handler.test_app_rooms import Registry
        self.rooms=AppRooms(self.current,registry=Registry())
        self.rooms._session(self.owner).active=(self.room,self.focus,"read_only")
        self.flow.rooms=self.rooms
        result=self.run_job()
        self.assertEqual((result["state"],result["reason"]),("blocked","app_room_read_only"))
        self.current.focus.assert_not_called()
        self.h._snapshot_native_composer.assert_not_called()
        self.current.draft.assert_not_called()
        self.current.send_button.dispatch.assert_not_called()
        self.assertEqual(self.ledger.read(self.key)[1],"blocked")

    def test_wrong_room_after_typing_no_dispatch_and_replay_status_only(self):
        next_focus=Focus(11,10,"another",20,"synthetic start")
        self.rooms.guard_room.side_effect=lambda *args: self.focus if self.rooms.guard_room.call_count==1 else next_focus
        receipt=self.run_job()
        self.assertEqual(receipt["state"],"blocked")
        self.current.send_button.dispatch.assert_not_called()
        self.assertEqual(self.submit()["state"],"blocked")
        self.current.draft.assert_called_once()

    def test_revoked_after_queue_no_draft(self):
        self.submit()
        self.auth.side_effect=HTTPException(401,detail={"code":"revoked"})
        FakeThread.pending()
        self.auth.side_effect=None
        self.assertEqual(self.flow.status(self.key,self.owner,self.auth)["state"],"blocked")
        self.current.draft.assert_not_called()
        self.current.send_button.dispatch.assert_not_called()

    def test_unknown_native_failure_never_second_dispatch(self):
        self.current.send_button.dispatch.side_effect=OSError("synthetic timeout")
        result=self.run_job()
        self.assertEqual(result["state"],"dispatch_unknown")
        self.assertFalse(result["composer_empty_verified"])
        self.current.send_button.dispatch.assert_called_once()
        self.assertEqual(self.submit()["state"],"dispatch_unknown")

    def test_missing_clear_or_bubble_are_pending_no_retry(self):
        self.h._snapshot_native_composer.side_effect=NamedChatError("strict_uia_empty_unverified")
        receipt=self.run_job()
        self.assertEqual(receipt["state"],"dispatched_unconfirmed")
        self.assertFalse(receipt["composer_empty_verified"])
        self.assertTrue(receipt["outgoing_verified"])
        self.current.send_button.dispatch.assert_called_once()
        self.h._snapshot_native_composer.side_effect=None
        receipt=self.flow.status(self.key,self.owner,self.auth)
        self.assertEqual(receipt["state"],"outgoing_bubble_verified")
        self.current.send_button.dispatch.assert_called_once()

    def test_clear_only_wrong_final_then_late_exact_reconcile(self):
        late=self.after;self.after=self.before
        receipt=self.run_job()
        self.assertTrue(receipt["composer_empty_verified"])
        self.assertFalse(receipt["outgoing_verified"])
        self.assertEqual(receipt["state"],"dispatched_unconfirmed")
        self.after=late
        self.assertEqual(self.flow.status(self.key,"different owner",self.auth)["state"],"dispatched_unconfirmed")
        self.assertEqual(self.flow.status(self.key,self.owner,self.auth)["state"],"outgoing_bubble_verified")
        self.current.send_button.dispatch.assert_called_once()

    def test_one_pre_action_replan_only_unchanged_exact_draft_and_tail(self):
        prepared=self.current._prepare_send.return_value
        self.current._prepare_send.side_effect=[NamedChatError("current_send_button_unverified"),prepared]
        self.assertEqual(self.run_job()["state"],"outgoing_bubble_verified")
        self.assertEqual(self.current._prepare_send.call_count,2)
        self.current.draft.assert_called_once()
        self.current.send_button.dispatch.assert_called_once()

    def test_pre_action_replan_rejects_changed_baseline(self):
        self.current._prepare_send.side_effect=NamedChatError("current_send_button_unverified")
        self.current._app_tail.side_effect=[self.before,self.before+[(_digest("intervening"),"09:12")]]
        result=self.run_job()
        self.assertEqual(result["state"],"blocked")
        self.assertEqual(self.current._prepare_send.call_count,1)
        self.current.send_button.dispatch.assert_not_called()

    def test_blocked_manual_clear_exact_same_room_only_unlocks_receipt(self):
        self.current._prepare_send.side_effect=NamedChatError("current_send_button_unverified")
        self.native_empty.return_value=self.text
        result=self.run_job()
        self.assertEqual(result["state"],"blocked")
        self.assertFalse(result["composer_empty_verified"])
        self.native_empty.return_value=""
        wrong=self.flow.status(self.key,"other viewer",self.auth)
        self.assertFalse(wrong["composer_empty_verified"])
        cleared=self.flow.status(self.key,self.owner,self.auth)
        self.assertEqual(cleared["state"],"blocked")
        self.assertTrue(cleared["composer_empty_verified"])
        self.assertFalse(cleared["outgoing_verified"])
        self.current.send_button.dispatch.assert_not_called()
        self.assertNotIn(self.focus,self.current._drafts)
        self.assertEqual(self.submit(),cleared)

    def test_interrupted_queued_id_never_reexecutes(self):
        self.submit()
        replacement=ServerSendFlow(self.current,self.rooms)
        self.assertEqual(replacement.submit(self.key,self.owner,self.room,self.text,self.auth)["state"],"running")
        with patch("app.handler.server_send_flow.desktop_transaction",side_effect=NamedChatError("busy")):
            self.assertEqual(replacement.status(self.key,self.owner,self.auth)["state"],"running")
        self.assertEqual(replacement.status(self.key,self.owner,self.auth)["state"],"blocked")
        FakeThread.pending()  # a delayed old worker cannot input after fencing
        self.current.draft.assert_not_called()
        self.current.send_button.dispatch.assert_not_called()

    def test_privileged_or_lifecycle_guard_blocks_before_input(self):
        for code in ("server_send_manual_active","server_send_lifecycle_busy"):
            self.key=str(uuid4())
            self.flow.work_guard=Mock(side_effect=NamedChatError(code))
            result=self.run_job()
            self.assertEqual(result["state"],"blocked")
            self.assertEqual(result["reason"],code)
        self.current.draft.assert_not_called()
        self.current.send_button.dispatch.assert_not_called()

    def test_changed_geometry_and_ambiguous_tail_fail_closed(self):
        self.assertFalse(_append_verified(tuple(self.before),tuple(self.before+[self.before[-1],self.after[-1]]),_digest(self.text)))
        self.assertFalse(_append_verified(tuple(self.before),tuple([self.after[-1]]),_digest(self.text)))
        self.assertFalse(_append_verified(tuple(self.before+[self.before[-1]]),tuple([self.before[-1],self.after[-1]]),_digest(self.text)))
        self.assertTrue(_append_verified(tuple(self.before),tuple(self.after[-2:]),_digest(self.text)))
        self.h._same_native_composer.side_effect=lambda *args:False
        receipt=self.run_job()
        self.assertEqual(receipt["state"],"blocked")
        self.current.send_button.dispatch.assert_not_called()
