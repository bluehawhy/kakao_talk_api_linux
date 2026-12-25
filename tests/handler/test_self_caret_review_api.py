"""Review endpoint stages never accept a recipient, text or an unconfirmed action."""
from unittest import TestCase
from unittest.mock import patch
from fastapi.testclient import TestClient
from app import main
from app.desktop.desktop_control import DesktopError

PATH="/v1/desktop/chat-send/self-caret-review"
TOKEN="x"*32
RID="a7ce1884-351b-45ba-a884-d28668e7542f"


class SelfCaretReviewApiTests(TestCase):
    def setUp(self):
        self.client=TestClient(main.app)
        self.auth=self.enterContext(patch.object(main,"authorize_viewer_session"))
        self.service=self.enterContext(patch.object(main,"_self_caret_review"))
        self.heart=self.enterContext(patch.object(main,"_heart_caret_review"))

    def post(self,body):
        return self.client.post(PATH,json=body,headers={"Authorization":"Bearer viewer"})

    def test_preview_never_dispatches(self):
        self.service.preview.return_value={"state":"preview"}
        response=self.post({"action":"preview_draft"})
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.headers["cache-control"],"no-store")
        self.service.preview.assert_called_once()
        self.assertEqual(self.service.preview.call_args.args[:2],("Bearer viewer","draft"))
        self.service.draft.assert_not_called()
        self.service.send.assert_not_called()

    def test_stage_and_confirmation_are_disjoint(self):
        for body in (
            {"action":"preview_draft","ticket":TOKEN},
            {"action":"preview_send","confirmed":False},
            {"action":"draft","ticket":TOKEN},
            {"action":"draft","ticket":TOKEN,"confirmed":False},
            {"action":"draft","ticket":TOKEN,"confirmed":"true"},
            {"action":"draft","ticket":TOKEN,"confirmed":True,"request_id":RID},
            {"action":"send","ticket":TOKEN,"confirmed":True},
            {"action":"send","ticket":TOKEN,"confirmed":True,"request_id":RID,"text":"anything"},
            {"action":"send","ticket":TOKEN,"confirmed":True,"request_id":RID,"room":"other"},
        ):
            self.assertEqual(self.post(body).status_code,422,body)
        self.service.preview.assert_not_called()
        self.service.draft.assert_not_called()
        self.service.send.assert_not_called()

    def test_confirmed_stages_pass_only_opaque_ticket_and_id(self):
        self.service.draft.return_value={"state":"draft_attempted"}
        self.service.send.return_value={"state":"dispatch_unknown"}
        self.assertEqual(self.post({"action":"draft","ticket":TOKEN,"confirmed":True}).json()["state"],"draft_attempted")
        self.assertEqual(self.service.draft.call_args.args[:2],("Bearer viewer",TOKEN))
        self.assertEqual(self.service.draft.call_args.kwargs,{"confirmed":True})
        self.assertEqual(self.post({"action":"send","ticket":TOKEN,"confirmed":True,"request_id":RID}).json()["state"],"dispatch_unknown")
        self.assertEqual(self.service.send.call_args.args[:3],("Bearer viewer",TOKEN,RID))
        self.assertEqual(self.service.send.call_args.kwargs,{"confirmed":True})

    def test_unknown_errors_never_echo_native_content(self):
        self.service.preview.side_effect=DesktopError("private raw diagnostic")
        response=self.post({"action":"preview_draft"})
        self.assertEqual(response.status_code,409)
        self.assertEqual(response.json(),{"detail":{"code":"self_review_unavailable"}})

    def test_heart_explicit_identity_and_separate_service(self):
        self.heart.preview.return_value={"state":"preview","target":"heart"}
        self.heart.draft.return_value={"state":"draft_attempted"}
        self.heart.send.return_value={"state":"dispatch_unknown"}
        self.assertEqual(self.post({"action":"preview_draft","target":"heart"}).status_code,200)
        self.heart.preview.assert_called_once()
        self.assertEqual(self.post({"action":"draft","ticket":TOKEN,"confirmed":True,"target":"heart","identity_confirmed":True}).status_code,200)
        self.assertEqual(self.heart.draft.call_args.kwargs,{"confirmed":True,"identity_confirmed":True})
        self.assertEqual(self.post({"action":"send","ticket":TOKEN,"confirmed":True,"target":"heart","identity_confirmed":True,"history_confirmed":True,"request_id":RID}).status_code,200)
        self.assertEqual(self.heart.send.call_args.kwargs,{"confirmed":True,"identity_confirmed":True,"history_confirmed":True})
        self.service.preview.assert_not_called()
        self.service.draft.assert_not_called()
        self.service.send.assert_not_called()

    def test_heart_wrong_or_unconfirmed_target_never_dispatches(self):
        base={"action":"draft","ticket":TOKEN,"confirmed":True}
        for extra in (
            {"target":"other","identity_confirmed":True},
            {"target":None},
            {"target":"heart"},
            {"target":"heart","identity_confirmed":False},
            {"target":"heart","identity_confirmed":"true"},
            {"target":"heart","identity_confirmed":True,"history_confirmed":True},
            {"identity_confirmed":True},
        ):
            self.assertEqual(self.post({**base,**extra}).status_code,422,extra)
        self.assertEqual(self.post({**base,"action":"send","request_id":RID,"target":"heart","identity_confirmed":True,"history_confirmed":False}).status_code,422)
        self.heart.draft.assert_not_called()
        self.heart.send.assert_not_called()
        self.service.draft.assert_not_called()
        self.service.send.assert_not_called()

    def test_reconciliation_has_separate_read_only_dispatch_and_confirmation(self):
        for target,service in (({},self.service),({"target":"heart"},self.heart)):
            service.preview_reconcile.return_value={"state":"reconcile_preview"}
            service.reconcile.return_value={"state":"outgoing_reconciled","outgoing_verified":True,"delivery_verified":False}
            response=self.post({"action":"preview_reconcile",**target})
            self.assertEqual(response.json()["state"],"reconcile_preview")
            self.assertEqual(response.headers["cache-control"],"no-store")
            service.preview_reconcile.assert_called_once()
            confirmed={"identity_confirmed":True} if target else {}
            response=self.post({"action":"reconcile","ticket":TOKEN,"confirmed":True,**target,**confirmed})
            self.assertEqual(response.json()["state"],"outgoing_reconciled")
            self.assertFalse(response.json()["delivery_verified"])
            service.reconcile.assert_called_once()
            self.assertEqual(service.reconcile.call_args.kwargs,{"confirmed":True,**confirmed})
            service.draft.assert_not_called()
            service.send.assert_not_called()

    def test_reconciliation_rejects_arbitrary_actions_and_missing_confirmation(self):
        for body in (
            {"action":"preview_reconcile","ticket":TOKEN},
            {"action":"preview_reconcile","confirmed":True},
            {"action":"reconcile","ticket":TOKEN},
            {"action":"reconcile","ticket":TOKEN,"confirmed":False},
            {"action":"reconcile","ticket":TOKEN,"confirmed":True,"request_id":RID},
            {"action":"reconcile","ticket":TOKEN,"confirmed":True,"target":"heart"},
            {"action":"reconcile","ticket":TOKEN,"confirmed":True,"target":"heart","identity_confirmed":True,"history_confirmed":True},
            {"action":"reconcile","ticket":TOKEN,"confirmed":True,"text":"anything"},
        ):
            self.assertEqual(self.post(body).status_code,422,body)
        for service in (self.service,self.heart):
            service.preview_reconcile.assert_not_called()
            service.reconcile.assert_not_called()
            service.draft.assert_not_called()
            service.send.assert_not_called()
