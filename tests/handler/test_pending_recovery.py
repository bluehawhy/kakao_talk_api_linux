"""Durable old-ID fencing and read-only new-draft verification."""
from contextlib import nullcontext,redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock,patch
from uuid import uuid4

from fastapi.testclient import TestClient
from app import main
from app.handler.current_chat import CurrentChat
from app.handler.internal_draft import Focus
from app.handler.named_chat import Ledger,NamedChatError
from app.handler.web_chat_send import WebChatSend


class PendingRecoveryTests(TestCase):
    def setUp(self):
        directory=self.enterContext(TemporaryDirectory())
        self.ledger=Ledger(Path(directory)/"ledger.sqlite3")
        self.service=WebChatSend(ledger=self.ledger,hybrid=Mock())
        self.current=CurrentChat(self.service)
        self.current.send_button=Mock()
        self.h=self.service.hybrid
        self.focus=Focus(17,17,"synthetic-room",42,"start")
        self.text="synthetic new draft"
        self.old=str(uuid4())
        self.viewer="Bearer fixture"
        self.auth={"Authorization":self.viewer}
        self.path="/v1/desktop/chat-send/"
        self.data={"bounds":(0,0,800,600),"native_geometry":(0,0,800,600)}
        self.row=[1,0,500,790,55,50004,1,1,0,0,48|1024]
        self.exact=[*self.row[:-1],48|1024|16384]
        self.empty=[*self.row[:-1],48|512]
        self.h._snapshot_native_composer.return_value=(self.data,self.row,None)
        self.h.verify_accessibility.return_value=(self.data,self.exact,None)
        self.h._same_native_composer.return_value=True
        self.read=self.enterContext(patch("app.handler.current_chat.read_focused_draft",return_value=self.text))
        self.active=self.enterContext(patch("app.handler.current_chat.current_focus",return_value=self.focus))
        self.enterContext(patch("app.handler.current_chat.desktop_transaction",return_value=nullcontext()))
        self.enterContext(patch.object(main,"desktop_transaction",return_value=nullcontext()))
        self.enterContext(patch.object(main,"authorize_viewer_session"))
        self.enterContext(patch.object(main,"_current_chat",self.current))
        self.enterContext(patch.object(main,"_web_chat_send",self.service))
        self.enterContext(patch.dict("os.environ",{"KAKAO_CONTROL_TOKEN":"synthetic-fixture-secret"}))
        self.client=TestClient(main.app)
        self.ledger.read("initialize")

    def recover(self,**overrides):
        return self.client.post(self.path+"recover-pending",headers=self.auth,json={
            "request_id":self.old,"name":self.focus.title,"text":self.text,
            "confirmed_before_dispatch":True,**overrides})

    def send(self,rid):
        return self.client.post(self.path+"current-action",headers=self.auth,
            json={"action":"send","request_id":rid})

    def status(self,rid):
        return self.client.get(self.path+rid,headers=self.auth)

    def assert_no_action(self,*,read_only=True):
        self.h.paste_accessibility.assert_not_called()
        if read_only:
            self.h._focus_native_composer.assert_not_called()
        self.current.send_button.plan.assert_not_called()
        self.current.send_button.dispatch.assert_not_called()

    def test_missing_id_never_auto_clears_and_exact_recovery_fences_id_without_input(self):
        self.assertEqual(self.status(self.old).json(),{"detail":{"code":"request_not_found"}})
        self.assertIsNone(self.ledger.read(self.old))
        self.assertEqual(self.recover(confirmed_before_dispatch=False).status_code,422)
        self.assertIsNone(self.ledger.read(self.old))
        self.h._snapshot_native_composer.assert_not_called()
        logs=StringIO()
        with redirect_stdout(logs):
            result=self.recover()
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json(),{"state":"pending_recovered","draft_state":"exact","delivery_verified":False})
        self.assertEqual(self.ledger.read(self.old),("pre_dispatch_fenced","blocked"))
        self.assertTrue(self.current._drafts[self.focus].require_parent_guard)
        self.assertEqual(self.status(self.old).json()["state"],"blocked")
        self.assertEqual(self.send(self.old).json()["state"],"blocked")
        self.assert_no_action()
        self.assertNotIn(self.text,logs.getvalue())
        self.assertNotIn(self.focus.title,logs.getvalue())
        self.assertNotIn(self.old,logs.getvalue())
        with patch.object(self.current,"_parent_duplicate",return_value=True) as duplicate:
            result=self.send(str(uuid4()))
        self.assertEqual(result.json()["state"],"already_present")
        duplicate.assert_called_once()
        self.assert_no_action(read_only=False)

    def test_attempted_states_cannot_be_fenced_or_rebound(self):
        for state in ("dispatching","dispatch_unknown","dispatched_unconfirmed","outgoing_bubble_verified"):
            with self.subTest(state=state):
                self.old=str(uuid4())
                self.ledger.begin(self.old,"original-fingerprint")
                self.ledger.change(self.old,"prepared",state)
                result=self.recover()
                self.assertEqual(result.status_code,409)
                self.assertEqual(result.json()["detail"]["code"],"pending_send_outcome_unknown")
                self.assertEqual(self.ledger.read(self.old),("original-fingerprint",state))
        self.h._snapshot_native_composer.assert_not_called()
        self.assert_no_action()

    def test_unknown_or_changed_native_draft_and_room_keep_old_lock(self):
        self.assertEqual(self.recover(name="different-room").json()["detail"]["code"],"pending_recovery_room_changed")
        self.read.return_value="different body"
        self.assertEqual(self.recover().json()["detail"]["code"],"pending_recovery_draft_changed")
        self.read.return_value=self.text
        self.h.verify_accessibility.return_value=(self.data,self.row,None)
        self.assertEqual(self.recover().json()["detail"]["code"],"pending_recovery_draft_unverified")
        self.assertIsNone(self.ledger.read(self.old))
        self.assert_no_action()

    def test_empty_recovery_requires_explicit_new_input_and_duplicate_guard(self):
        self.h._snapshot_native_composer.side_effect=[(self.data,self.empty,None),(self.data,self.empty,None)]
        self.read.return_value=""
        result=self.recover()
        self.assertEqual(result.json()["draft_state"],"empty")
        self.assertEqual(self.status(self.old).json()["state"],"blocked")
        self.assert_no_action()
        blocked=self.send(str(uuid4()))
        self.assertEqual(blocked.json()["detail"]["code"],"current_draft_unverified_attempt_unresolved")
        self.current.send_button.plan.assert_not_called()
        result=self.client.post(self.path+"current-action",headers=self.auth,json={"action":"draft","text":self.text})
        self.assertEqual(result.json(),{"state":"draft_verified"})
        self.assertTrue(self.current._drafts[self.focus].require_parent_guard)
        self.h.paste_accessibility.assert_called_once()
        self.read.return_value=self.text
        self.h._snapshot_native_composer.side_effect=None
        with patch.object(self.current,"_parent_duplicate",return_value=False) as duplicate:
            result=self.send(str(uuid4()))
        self.assertEqual(result.json()["state"],"dispatched_unconfirmed")
        duplicate.assert_called_once()
        self.h.paste_accessibility.assert_called_once()
        self.current.send_button.dispatch.assert_called_once()

    def test_recovered_draft_cannot_redirect_to_other_room_or_bypass_unknown_same_content(self):
        self.assertEqual(self.recover().status_code,200)
        self.active.return_value=Focus(23,23,"different-room",42,"start")
        self.assertEqual(self.send(str(uuid4())).json()["detail"]["code"],"current_draft_unverified_target_changed")
        self.assert_no_action()
        self.active.return_value=self.focus
        for scope in ("\0parent-row-current:","","\0strict-direct:"):
            with self.subTest(scope=scope):
                fp=self.service._fingerprint(scope+self.focus.title,self.text)
                prior=str(uuid4())
                self.ledger.begin(prior,fp)
                self.ledger.change(prior,"prepared","dispatch_unknown")
                with patch.object(self.current,"_parent_duplicate",return_value=False):
                    self.assertEqual(self.send(str(uuid4())).json()["detail"]["code"],"strict_direct_previous_send_unknown")
                self.assertEqual(self.ledger.read(prior),(fp,"dispatch_unknown"))
                # Test each unresolved fingerprint in isolation without
                # deleting the previous record (simulated observation only).
                self.ledger.change(prior,"dispatch_unknown","outgoing_bubble_verified")
        self.assert_no_action(read_only=False)

    def test_future_pre_dispatch_refusal_has_durable_terminal_receipt(self):
        rid=str(uuid4())
        self.current.send_button.plan.side_effect=NamedChatError("current_send_button_unverified")
        result=self.send(rid)
        self.assertEqual(result.json()["detail"]["code"],"current_send_button_unverified")
        self.assertEqual(self.status(rid).json()["state"],"blocked")
        self.assertEqual(self.send(rid).json()["state"],"blocked")
        self.current.send_button.plan.assert_called_once()
        self.current.send_button.dispatch.assert_not_called()

    def test_missing_store_is_not_treated_as_missing_request(self):
        self.ledger.path.unlink()
        self.assertEqual(self.status(self.old).json()["detail"]["code"],"request_store_unavailable")
        self.assertFalse(self.ledger.path.exists())
        self.assertEqual(self.recover().json()["detail"]["code"],"request_store_unavailable")
        self.assertFalse(self.ledger.path.exists())
        self.assert_no_action()
