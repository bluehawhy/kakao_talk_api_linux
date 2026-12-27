"""Draft QA HTTP boundary: authenticated, fixed numeric, no send fields."""
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4
from fastapi import HTTPException
from fastapi.testclient import TestClient
from app import main


class DraftQaHttpTests(unittest.TestCase):
    def test_auth_confirmation_and_number_only(self):
        c=TestClient(main.app)
        path="/v1/desktop/chat-send/draft-qa"
        p={"room":"합성 방","number":1,"request_id":str(uuid4()),"confirmed":True}
        def auth(a):
            if a!="Bearer test-owner":
                raise HTTPException(401,detail={"code":"viewer_session_required"})
        def defer(a,allowed,work):
            self.assertTrue(allowed)
            auth(a)
            return work(lambda:None)
        service=Mock()
        service.cycle.return_value={"state":"blocked","number":1,"reason":"qa_empty_value_unverified",
                                    "uia_after":"not_run","ocr":"not_run","cleanup_verified":False,
                                    "send_dispatched":False}
        headers={"Authorization":"Bearer test-owner"}
        with patch.object(main,"authorize_viewer_session",side_effect=auth), patch.object(main,"_defer_tab",side_effect=defer), patch.object(main,"_draft_qa",service), patch.object(main,"LiveBackend",return_value=Mock()):
            self.assertEqual(c.post(path+"?deferred=true",json=p).status_code,401)
            self.assertEqual(c.post(path,headers=headers,json=p).status_code,422)
            self.assertEqual(c.post(path+"?deferred=true",headers=headers,json={**p,"confirmed":False}).status_code,422)
            for bad in ({**p,"number":"1"},{**p,"number":0},{**p,"number":101},{**p,"send":True},{**p,"text":"message"}):
                self.assertEqual(c.post(path+"?deferred=true",headers=headers,json=bad).status_code,422)
            self.assertEqual(service.cycle.call_count,0)
            r=c.post(path+"?deferred=true",headers=headers,json=p)
            self.assertEqual(r.status_code,200)
            self.assertEqual(r.json()["send_dispatched"],False)
            self.assertEqual(service.cycle.call_count,1)
            self.assertEqual(service.cycle.call_args.args[1:],("합성 방",1,p["request_id"]))
