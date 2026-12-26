from contextlib import nullcontext, redirect_stdout
from dataclasses import replace
from io import StringIO
import json
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import main
from app.desktop.desktop_control import DesktopError, DesktopCommandError
from app.desktop.window_switch import Native, Target
from app.handler.internal_draft import Focus
from app.selftest.caret_review import SOURCES
from app.uia import composer_sources as s

ROOM = Target("room", Focus(20,20,"합성방",69,"123"),
              Native(202,32,"123456",(410,0,853,600),True),(410,0,853,600))
TEXT = "일반 전송 테스트?? 🩷"
TREE = {"bounds":[410,0,853,600],"total":4,"rows":[
    [1,743,338,90,34,50004,0,0,0,0,0],
    [2,14,485,839,64,50004,0,0,0,0,0],
    [3,0,475,853,125,50033,0,0,0,0,0],
    [4,14,485,839,64,50026,0,0,0,0,0]],"name_evidence":[]}


def receipt():
    return {"candidate_count":1,"eligible":True,"focus_proof":"unavailable",
        "pointer":"same_pid_background","value_state":"different","room_kind":"unknown",
        "send_button_count":1,"send_enabled":True,"sources":[
          {"source":name,"status":"read" if name=="uia_value_property" else "unavailable",
           "length":len(TEXT.encode("utf-16-le"))//2 if name=="uia_value_property" else -1,
           "text":TEXT if name=="uia_value_property" else None} for name in sorted(SOURCES)],
        "containers":[{"role":role,"state":"read","rect":rect,
            "sources":[{"source":name,"status":"read" if name=="uia_current_name" else "unavailable",
              "text":TEXT if name=="uia_current_name" else None,
              "length":len(TEXT.encode("utf-16-le"))//2 if name=="uia_current_name" else -1}
              for name in sorted(s.CONTAINER_SOURCES)]}
            for role,rect in ((50033,[410,475,1263,600]),(50026,[424,485,1263,549]))]}


class ComposerSourceTests(TestCase):
    def test_writable_composer_read_no_navigation_no_pointer_no_action_or_raw_log(self):
        auth=Mock(); recheck=Mock(); log=StringIO()
        with patch.object(s,"_run",side_effect=[json.dumps(TREE).encode(),json.dumps(receipt()).encode()]) as run, redirect_stdout(log):
            result=s.inspect(ROOM,auth,recheck)
        self.assertEqual(result["active_window"],ROOM.public())
        self.assertEqual(result["row_id"],2)
        self.assertEqual(result["rect"],[424,485,1263,549])
        self.assertEqual(result["value_state"],"nonempty")
        self.assertEqual([n["row_id"] for n in result["containers"]],[3,4])
        self.assertTrue(all(n["relation"]=="geometry_contains_edit" for n in result["containers"]))
        self.assertEqual(result["focus_proof"],"unavailable")
        self.assertIn(TEXT,json.dumps(result,ensure_ascii=False))
        self.assertNotIn(TEXT,log.getvalue())
        self.assertEqual([call.args[2] for call in run.call_args_list],["inspect_room","inspect_room_composer_sources"])
        self.assertEqual(run.call_args.args[-1],"424,485,1263,549")
        self.assertEqual(run.call_args.kwargs["expected_xid"],ROOM.focus.window)
        self.assertNotIn("input_bytes",run.call_args.kwargs)
        self.assertEqual(recheck.call_count,3)

    def test_no_main_popup_or_unknown_target_can_read_draft(self):
        with patch.object(s,"_run") as run:
            for target in (None,replace(ROOM,scope="main"),replace(ROOM,scope="popup_or_unverified"),replace(ROOM,native=replace(ROOM.native,foreground=False))):
                with self.assertRaisesRegex(DesktopError,"composer_diagnostic_room_required"):
                    s.inspect(target,Mock(),Mock())
            run.assert_not_called()

    def test_ambiguous_candidates_never_read_values(self):
        multiple={**TREE,"total":5,"rows":[*TREE["rows"],[5,15,490,810,60,50004,0,1,0,0,0]]}
        with patch.object(s,"_run",return_value=json.dumps(multiple).encode()) as run:
            with self.assertRaisesRegex(DesktopError,"composer_diagnostic_candidate_ambiguous"):
                s.inspect(ROOM,Mock(),Mock())
            run.assert_called_once()

    def test_window_change_after_read_refuses_result(self):
        recheck=Mock(side_effect=[None,None,DesktopError("accessibility_window_changed")])
        with patch.object(s,"_run",side_effect=[json.dumps(TREE).encode(),json.dumps(receipt()).encode()]):
            with self.assertRaisesRegex(DesktopError,"accessibility_window_changed"):
                s.inspect(ROOM,Mock(),recheck)

    def test_container_geometry_changes_discard_text_and_protected_receipt_empty(self):
        r=receipt();r["containers"][0]["rect"]=[411,475,1263,600]
        r["containers"][1]={"role":50026,"state":"protected_or_changed","rect":None,"sources":[]}
        with patch.object(s,"_run",side_effect=[json.dumps(TREE).encode(),json.dumps(r).encode()]):
            result=s.inspect(ROOM,Mock(),Mock())
        self.assertEqual([n["state"] for n in result["containers"]],["unavailable","protected_or_changed"])
        self.assertTrue(all(n["sources"]==[] and n["row_id"] is None for n in result["containers"]))

    def test_api_authorizes_and_never_exposes_failed_native_result(self):
        client=TestClient(main.app); path="/v1/desktop/chat-send/accessibility/composer"
        with patch.object(main,"desktop_transaction",return_value=nullcontext()), patch.object(main,"authorize_viewer_session",side_effect=HTTPException(401,detail={"code":"invalid_session"})), patch.object(main._window_switch,"active_target") as target:
            self.assertEqual(client.get(path).status_code,401); target.assert_not_called()
        with patch.object(main,"desktop_transaction",return_value=nullcontext()), patch.object(main,"authorize_viewer_session"), patch.object(main._window_switch,"active_target",return_value=ROOM), patch.object(main.composer_sources,"inspect",side_effect=DesktopCommandError("wine timed out",kind="timeout")):
            result=client.get(path,headers={"Authorization":"Bearer synthetic"})
            self.assertEqual(result.status_code,409);self.assertEqual(result.json(),{"detail":{"code":"composer_diagnostic_native_timeout"}})
            self.assertEqual(result.headers["cache-control"],"no-store")
        with patch.object(main,"desktop_transaction",return_value=nullcontext()), patch.object(main,"authorize_viewer_session"), patch.object(main._window_switch,"active_target",return_value=ROOM), patch.object(main.composer_sources,"inspect",return_value={"state":"read","sources":[]}):
            result=client.get(path,headers={"Authorization":"Bearer synthetic"})
            self.assertEqual(result.status_code,200);self.assertEqual(result.json(),{"state":"read","sources":[]});self.assertEqual(result.headers["cache-control"],"no-store")
