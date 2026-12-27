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

    def test_document_fallback_keeps_real_hresult_and_rejects_conflicts(self):
        raw=receipt()
        raw["provider_calls"]={"value_hr":-2147467263,"document_hr":0,"text_path":"provider_document"}
        for src in raw["sources"]:
            if src["source"]=="uia_text":
                src.update(text=TEXT,length=len(TEXT.encode("utf-16-le"))//2,status="read")
            if src["source"]=="uia_value_property":
                src.update(text=None,length=-1,status="unavailable")
        with patch.object(s,"_run",side_effect=[json.dumps(TREE).encode(),json.dumps(raw).encode()]):
            result=s.inspect(ROOM,Mock(),Mock())
        self.assertEqual(result["provider_calls"],raw["provider_calls"])
        self.assertEqual(result["value_sources"],["uia_text"])
        self.assertEqual(result["value_state"],"nonempty")
        next(x for x in raw["sources"] if x["source"]=="uia_value_property").update(text="",length=0,status="empty")
        self.assertEqual(s._value_observation(raw)["value_state"],"conflict")
        raw["provider_calls"]["text_path"]="unknown"
        with patch.object(s,"_run",side_effect=[json.dumps(TREE).encode(),json.dumps(raw).encode()]):
            candidates=s.inspect(ROOM,Mock(),Mock())["candidates"]
            self.assertEqual([c["state"] for c in candidates if c["footer_geometry"]],["native_receipt_invalid"])

    def test_probe_stages_explain_absence_but_cannot_supply_draft_proof(self):
        raw=receipt()
        raw["probe_stages"]=[6,3]
        for src in raw["sources"]:
            src.update(text=None,length=-1,status="unavailable")
        raw["value_state"]="unavailable"
        with patch.object(s,"_run",side_effect=[json.dumps(TREE).encode(),json.dumps(raw).encode()]):
            result=s.inspect(ROOM,Mock(),Mock())
        self.assertEqual(result["probe_stages"],{"value":"null_bstr","document":"no_pattern"})
        self.assertEqual(result["value_state"],"unavailable")
        self.assertEqual(result["value_sources"],[])
        raw["probe_stages"]=[True,8]
        with patch.object(s,"_run",side_effect=[json.dumps(TREE).encode(),json.dumps(raw).encode()]):
            candidates=s.inspect(ROOM,Mock(),Mock())["candidates"]
        self.assertEqual([c["state"] for c in candidates if c["footer_geometry"]],["native_receipt_invalid"])

    def test_no_main_popup_or_unknown_target_can_read_draft(self):
        with patch.object(s,"_run") as run:
            for target in (None,replace(ROOM,scope="main"),replace(ROOM,scope="popup_or_unverified"),replace(ROOM,native=replace(ROOM.native,foreground=False))):
                with self.assertRaisesRegex(DesktopError,"composer_diagnostic_room_required"):
                    s.inspect(target,Mock(),Mock())
            run.assert_not_called()

    def test_multiple_distinct_candidates_return_separate_read_only_provider_statuses(self):
        multiple={**TREE,"total":5,"rows":[*TREE["rows"],[5,15,490,810,60,50004,0,1,0,0,0]]}
        read=receipt();read["candidate_count"]=2
        read["containers"]=[{"role":role,"state":"missing","rect":None,"sources":[]} for role in (50033,50026)]
        auth=Mock();guard=Mock()
        with patch.object(s,"_run",side_effect=[json.dumps(multiple).encode(),json.dumps(read).encode(),json.dumps(read).encode()]) as run:
            result=s.inspect(ROOM,auth,guard)
        self.assertEqual(result["state"],"candidates")
        self.assertEqual(result["footer_candidate_count"],2)
        self.assertEqual(result["native_probe_count"],2)
        self.assertEqual([g["state"] for g in result["candidates"]],["outside_footer_geometry","read","read"])
        self.assertEqual([g["native_candidate_count"] for g in result["candidates"][1:]],[2,2])
        self.assertEqual([call.args[-1] for call in run.call_args_list[1:]],["424,485,1263,549","425,490,1235,550"])
        self.assertNotIn("row_id",result);self.assertNotIn("value_state",result);self.assertNotIn("action_ticket",result)
        self.assertEqual(guard.call_count,5)
    def test_zero_footer_candidates_show_all_existing_edit_geometry_without_resize_or_probe(self):
        tree={**TREE,"rows":[TREE["rows"][0],*TREE["rows"][2:]]}
        with patch.object(s,"_run",return_value=json.dumps(tree).encode()) as run:
            result=s.inspect(ROOM,Mock(),Mock())
        self.assertEqual(result["reason"],"no_footer_geometry")
        self.assertEqual(result["state"],"candidates")
        self.assertEqual(result["native_probe_count"],0)
        self.assertEqual(result["candidates"],[{"rect":[1153,338,1243,372],"row_ids":[1],
                         "footer_geometry":False,"in_aligned_view":True,"state":"outside_footer_geometry","sources":[]}])
        run.assert_called_once()

    def test_duplicate_numeric_rect_is_one_provider_probe_and_not_a_single_row_claim(self):
        tree={**TREE,"total":5,"rows":[*TREE["rows"],[5,*TREE["rows"][1][1:]]]}
        with patch.object(s,"_run",side_effect=[json.dumps(tree).encode(),json.dumps(receipt()).encode()]) as run:
            result=s.inspect(ROOM,Mock(),Mock())
        self.assertEqual(result["state"],"candidates")
        self.assertEqual(result["reason"],"multiple_or_duplicate_geometry")
        self.assertEqual(result["candidates"][1]["row_ids"],[2,5])
        self.assertEqual(result["candidates"][1]["state"],"read")
        self.assertNotIn("row_id",result)
        self.assertEqual(run.call_count,2)

    def test_extended_footer_rect_is_read_candidate_not_authoritative_composer(self):
        tree={**TREE,"rows":[TREE["rows"][0],[2,14,365,839,140,50004,0,0,0,0,0],*TREE["rows"][2:]]}
        read=receipt()
        read["containers"]=[{"role":role,"state":"missing","rect":None,"sources":[]} for role in (50033,50026)]
        with patch.object(s,"_run",side_effect=[json.dumps(tree).encode(),json.dumps(read).encode()]) as run:
            result=s.inspect(ROOM,Mock(),Mock())
        self.assertEqual(result["reason"],"extended_footer_geometry")
        self.assertEqual(result["candidates"][1]["state"],"read");self.assertNotIn("row_id",result)

    def test_probe_limit_and_rejection_timeout_invalid_receipt_have_no_values(self):
        tree={**TREE,"total":7,"rows":[*TREE["rows"],*[ [i,14+i,485+i,800,48,50004,0,0,0,0,0] for i in range(5,8) ]]}
        with patch.object(s,"_run",side_effect=[json.dumps(tree).encode(),
                DesktopCommandError("private",kind="exit",returncode=92),
                DesktopCommandError("private",kind="timeout"),b'{"private":"secret"}']) as run:
            result=s.inspect(ROOM,Mock(),Mock())
        self.assertEqual(result["native_probe_count"],3)
        self.assertEqual([g["state"] for g in result["candidates"]],["outside_footer_geometry","native_candidate_rejected","native_timeout","native_receipt_invalid","probe_limit"])
        self.assertTrue(all(g["sources"]==[] for g in result["candidates"]))
        self.assertNotIn("private",json.dumps(result));self.assertNotIn("secret",json.dumps(result))
        self.assertEqual(run.call_count,4)

    def test_window_change_after_candidate_rejection_cannot_publish_geometry_or_previous_values(self):
        recheck=Mock(side_effect=[None,None,DesktopError("accessibility_window_changed")])
        with patch.object(s,"_run",side_effect=[json.dumps(TREE).encode(),
                DesktopCommandError("native",kind="exit",returncode=92)]):
            with self.assertRaisesRegex(DesktopError,"accessibility_window_changed"):
                s.inspect(ROOM,Mock(),recheck)

    def test_full_width_edit_outside_aligned_x11_border_remains_exact_native_read(self):
        # Native actual bounds are unchanged; X11 client excludes its right 8px.
        target=replace(ROOM,rect=(410,0,845,600))
        with patch.object(s,"_run",side_effect=[json.dumps(TREE).encode(),json.dumps(receipt()).encode()]) as run:
            result=s.inspect(target,Mock(),Mock())
        self.assertEqual(result["state"],"read")
        self.assertEqual(result["row_id"],2)
        self.assertEqual(result["bounds"],list(ROOM.native.rect))
        self.assertEqual(result["aligned_bounds"],list(target.rect))
        self.assertFalse(result["edit_geometry"][1]["in_aligned_view"])
        self.assertEqual(run.call_args.args[-1],"424,485,1263,549")
        # A contradictory native snapshot is a different window or moved
        # root, not an opportunity to read a new target.
        changed={**TREE,"bounds":[409,0,853,600]}
        with patch.object(s,"_run",return_value=json.dumps(changed).encode()) as run:
            with self.assertRaisesRegex(DesktopError,"accessibility_window_changed"):
                s.inspect(ROOM,Mock(),Mock())
            run.assert_called_once()

    def test_native_read_candidate_flag_is_only_on_diagnostic_path_and_password_unknown_vetoes(self):
        from pathlib import Path
        text=(Path(__file__).resolve().parents[2]/"docker"/"kakao-accessibility.cpp").read_text()
        editor=text[text.index("struct DirectRoomEdit"):text.index("static int probe_room_composer_focus_facts")]
        self.assertIn("bool read_candidate=false",editor)
        self.assertIn("if(read_candidate && !require_focus)",editor)
        self.assertIn("exact_candidates>1",editor)
        self.assertIn("candidate_count!=1 || !scoped_edit()",editor)
        self.assertIn("login_password_kind(item.get())!=0",editor)
        self.assertIn("positive_secure_edit(c,uia_edit.get(),rect)",editor)
        self.assertIn("editor.find(encoded,!read_only,read_only)",text)
        self.assertIn("review.collect(encoded,true)",text)
        self.assertIn("review.collect(encoded) || !review.editor.guard()",text)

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
