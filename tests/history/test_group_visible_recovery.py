"""Read-only real-shaped group parents: full body proof versus raw label repeat."""
from contextlib import nullcontext
from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock, patch
from app.history import visible_bubbles as svc
from app.handler.internal_draft import Focus

GEO=(0,0,1280,800)
FOCUS=Focus(17,17,"synthetic group",51,"start")
STAMP="오전 9:08"


def group_snapshot():
    # Four synthetic full-width rows with six independently visible Edits.
    # Two group sender-prefix rows lack a separate header; two composite
    # rows have multiple child values not independently separable as a card.
    rows=[];names=[];edits=[];text=[];scope=[];labels=[]
    for n,(y,children) in enumerate(((100,1),(200,1),(310,2),(455,2)),1):
        pid=n*10
        body=f"합성 본문 {n}, 줄바꿈\n끝"
        label=f"합성 발신자 {n}, {body}"+(" 합성 카드 요약" if children>1 else "")+", "+STAMP
        labels.append(label)
        rows.append([pid,0,y,1274,78 if children==1 else 123,50020,0,0,0,0,0])
        names.append({"id":pid,"status":"read","source":"uia_current_name","name":label});scope.append(pid)
        text.append({"id":pid,"proof":"static_text","name":label,"value":None,"text":None})
        for i in range(children):
            eid=pid+i+1
            rows.append([eid,60,y+8+i*43,240,34,50004,0,0,0,0,0])
            edits.append({"id":eid,"proof":"value_readonly","value":body if i==0 else "합성 카드 부분", "text":None,"name":""})
    rows.append([99,14,700,1250,64,50004,0,0,0,0,0])
    return {"bounds":list(GEO),"rows":rows,"names":names,"raw_name_scope":scope,
        "room_bubble_reads":edits,"room_text_reads":text,"room_bubble_boundary":700,
        "room_provider_diagnostics":[],"_native_room_focus":FOCUS,
        "context_binding":{"scope":"room","foreground":True,"x11_window":17,"hwnd":900,"win32_pid":42},
        "window_identity":{"x11":{"rect":list(GEO)},"win32":{"active":{"rect":[0,0,1288,834]}}},
        "frame_stable":False}, labels


class GroupDisplayRecoveryTests(TestCase):
    def call(self,samples,*,strict=False,seconds=15):
        with patch.object(svc.accessibility_overlay,"inspect",side_effect=samples) as inspect, \
             patch.object(svc.time,"sleep"),patch.object(svc.window_maximize,"display_mode") as resize, \
             patch.object(svc,"_owned_frame") as frames,patch.object(svc,"_native_text") as fallback, \
             patch.object(svc,"_ocr_text") as ocr:
            result=svc.capture_parent_rows(Mock(),FOCUS,Mock(),GEO,svc.time.monotonic()+seconds,
                read_only_composites=not strict)
        for action in (resize,frames,fallback,ocr):action.assert_not_called()
        return result,inspect.call_count

    def test_four_unresolved_rows_return_repeated_literal_parent_labels_not_read_bodies(self):
        d,labels=group_snapshot()
        original=svc._parent_entries(d)
        self.assertEqual([e[4] for e in original],["provider_conflict"]*4)
        result,count=self.call([d,deepcopy(d)])
        self.assertEqual(count,2)
        self.assertEqual((result["state"],result["unclassified_count"]),("partial",2))
        self.assertEqual([x["direction"] for x in result["items"]],["incoming","incoming",None,None])
        self.assertEqual([x["status"] for x in result["items"]],["provider_conflict"]*4)
        self.assertEqual([x.get("raw_parent_name") for x in result["items"]],labels)
        self.assertTrue(all(x["text"] is None and "timestamp" not in x for x in result["items"]))
        # No new acceptance or repeat in content-based send/duplicate preflight.
        strict,count=self.call([d],strict=True)
        self.assertIsNone(strict);self.assertEqual(count,1)

    def test_existing_room_structure_evidence_from_actual_repeated_native_parent_projection(self):
        d,labels=group_snapshot()
        # One real-shaped incoming row whose child value is a suffix but
        # lacks independently corroborated sender/body decomposition.
        d["rows"]=[r for r in d["rows"] if r[0] in (10,11,99)]
        d["names"]=[n for n in d["names"] if n["id"]==10]
        d["raw_name_scope"]=[10]
        d["room_bubble_reads"]=[n for n in d["room_bubble_reads"] if n["id"]==11]
        d["room_text_reads"]=[n for n in d["room_text_reads"] if n["id"]==10]
        result,count=self.call([d,deepcopy(d)])
        self.assertEqual(count,2)
        self.assertEqual(svc.existing_room_structure_evidence(result,FOCUS.title),"repeated_scoped_parent")
        self.assertEqual(result["items"][0]["status"],"provider_conflict")
        self.assertIsNone(result["items"][0]["text"])
        self.assertEqual(result["items"][0]["raw_parent_name"],labels[0])
        self.assertIsNone(svc.existing_room_structure_evidence(result,"other-room"))
        # Repainting alone, a first single sample, directionless raw
        # label or missing repeated scope may not establish room identity.
        first,count=self.call([d],seconds=3.5)
        self.assertEqual(count,1)
        self.assertIsNone(svc.existing_room_structure_evidence(first,FOCUS.title))
        changed=deepcopy(d)
        changed["names"][0]["name"]="변경된 합성 발신자, 변경된 합성 원문, "+STAMP
        changed["room_text_reads"][0]["name"]=changed["names"][0]["name"]
        fresh,count=self.call([d,changed])
        self.assertEqual(count,2)
        self.assertIsNone(svc.existing_room_structure_evidence(fresh,FOCUS.title))
        for invalid in ({**result,"surface":"detected_shapes"},
                        {**result,"unclassified_count":1},
                        {**result,"items":[{**result["items"][0],"direction":None}],"unclassified_count":1},
                        {**result,"items":[{**result["items"][0],"text":"not independently proven"}]},
                        {**result,"items":[{**result["items"][0],"raw_parent_name":"literal without time"}]},
                        {**result,"items":[{**result["items"][0],"source":"uia"}]}):
            self.assertIsNone(svc.existing_room_structure_evidence(invalid,FOCUS.title))

    def test_fresh_independently_read_body_replaces_old_conflicts_without_merging(self):
        d,_=group_snapshot();fresh=deepcopy(d)
        fresh["rows"]=[r for r in fresh["rows"] if r[0] in (10,11,99)]
        body="합성 완전 확인"
        fresh["names"]=[{"id":10,"status":"read","source":"uia_current_name","name":body+", "+STAMP}]
        fresh["raw_name_scope"]=[10];fresh["room_text_reads"]=[]
        fresh["room_bubble_reads"]=[{"id":11,"proof":"value_readonly","value":body,"name":"","text":None}]
        fresh["frame_stable"]=True
        result,count=self.call([d,fresh]);self.assertEqual(count,2);self.assertEqual(result["state"],"read")
        self.assertEqual([x["text"] for x in result["items"]],[body]);self.assertFalse(any("raw_parent_name" in x for x in result["items"]))

    def test_changed_label_and_unverified_native_regions_never_display_raw(self):
        first,labels=group_snapshot();second=deepcopy(first)
        # Changing first parent's literal label between observations forbids
        # publishing it as a stable Name, even though its geometry is unchanged.
        second["names"][0]["name"]="변경된 합성 발신자, 다른 합성 원문, "+STAMP
        second["room_text_reads"][0]["name"]=second["names"][0]["name"]
        # Remaining three fail separately: excluded scope, protected child,
        # and a genuine conflict on the parent itself.
        second["raw_name_scope"].remove(20)
        second["password_ids"]=[31]
        second["room_provider_diagnostics"]=[{"id":40,"sources":{"uia_current_name":{"status":"conflict"}}}]
        result,count=self.call([first,second]);self.assertEqual(count,2)
        self.assertFalse(any("raw_parent_name" in x for x in result["items"]))

    def test_overlap_or_composer_boundary_blocks_raw_even_on_repeat(self):
        d,labels=group_snapshot();d["room_bubble_boundary"]=540
        # Overlapping timestamp parents conflict with first row, and last
        # parent extends below the positive history boundary. Neither raw
        # label is displayed; the two unaffected rows remain available.
        d["rows"].append([95,0,105,1274,60,50020,0,0,0,0,0])
        d["names"].append({"id":95,"status":"read","source":"uia_current_name","name":"합성 중복, "+STAMP});d["raw_name_scope"].append(95)
        result,count=self.call([d,deepcopy(d)]);self.assertEqual(count,2)
        self.assertEqual([x["raw_parent_name"] for x in result["items"] if "raw_parent_name" in x],labels[1:3])
        # An intrinsically unverified boundary cannot produce a raw result.
        d["room_bubble_boundary"]=440;d["rows"]=[r for r in d["rows"] if r[0]!=99]
        result,count=self.call([d]);self.assertIsNone(result);self.assertEqual(count,1)

    def test_changed_hwnd_or_geometry_rejects_retry_instead_of_exposing_old_content(self):
        for field in ("hwnd","geometry"):
            with self.subTest(field=field):
                d,_=group_snapshot();second=deepcopy(d)
                if field=="hwnd":second["context_binding"]["hwnd"]=901
                else:second["window_identity"]["x11"]["rect"]=[0,0,853,600]
                with self.assertRaisesRegex(svc.BubbleReadError,"visible_bubbles_window_changed"):
                    self.call([d,second])

    def test_time_budget_or_missing_native_binding_never_retries_or_promotes(self):
        d,_=group_snapshot();result,count=self.call([d],seconds=3.5)
        self.assertEqual(count,1);self.assertFalse(any("raw_parent_name" in x for x in result["items"]))
        d["context_binding"].pop("hwnd")
        result,count=self.call([d]);self.assertEqual(count,1);self.assertFalse(any("raw_parent_name" in x for x in result["items"]))

    def childless_snapshot(self, *, only_childless=False):
        d,labels=group_snapshot()
        # Last row now has no Edit, Group or Image, but a separate exact
        # timestamp Text near the bottom of the fully visible parent.
        d["rows"]=[r for r in d["rows"] if r[0] not in (41,42)]
        d["room_bubble_reads"]=[r for r in d["room_bubble_reads"] if r["id"] not in (41,42)]
        d["rows"].append([43,308,552,43,18,50020,0,0,0,0,0])
        d["names"].append({"id":43,"status":"read","source":"uia_name_property","name":STAMP})
        d["raw_name_scope"].append(43)
        d["room_text_reads"].append({"id":43,"proof":"static_text","name":STAMP,"value":None,"text":None})
        if only_childless:
            d["rows"]=[r for r in d["rows"] if r[0] in (40,43,99)]
            d["names"]=[r for r in d["names"] if r["id"] in (40,43)]
            d["raw_name_scope"]=[40,43]
            d["room_text_reads"]=[r for r in d["room_text_reads"] if r["id"] in (40,43)]
            d["room_bubble_reads"]=[]
        d["frame_stable"]=True
        return d,labels

    def test_childless_parent_with_scoped_timestamp_repeats_literal_only(self):
        d,labels=self.childless_snapshot()
        result,count=self.call([d,deepcopy(d)])
        self.assertEqual(count,2);self.assertEqual(result["state"],"partial")
        self.assertEqual([x.get("raw_parent_name") for x in result["items"]],labels)
        last=result["items"][-1]
        self.assertIsNone(last["direction"]);self.assertEqual(last["status"],"provider_conflict")
        self.assertIsNone(last["text"]);self.assertNotIn("timestamp",last)
        strict,count=self.call([d],strict=True);self.assertIsNone(strict);self.assertEqual(count,1)
        # Also retain the result when this is the only unresolved visible row.
        one,_=self.childless_snapshot(only_childless=True)
        single,count=self.call([one,deepcopy(one)]);self.assertEqual(count,2)
        self.assertEqual(len(single["items"]),1);self.assertEqual(single["items"][0]["raw_parent_name"],labels[-1])

    def test_childless_raw_refuses_weak_or_unrelated_timestamp_evidence(self):
        def time_name(d):return next(n for n in d["names"] if n["id"]==43)
        def time_row(d):return next(n for n in d["rows"] if n[0]==43)
        def time_text(d):return next(n for n in d["room_text_reads"] if n["id"]==43)
        rejected={
            "no_time":lambda d:d["rows"].remove(time_row(d)),
            "scope":lambda d:d["raw_name_scope"].remove(43),
            "source":lambda d:time_name(d).update(source="legacy_iaccessible"),
            "status":lambda d:time_name(d).update(status="unavailable"),
            "wrong_literal":lambda d:time_name(d).update(name="오후 1:00"),
            "source_conflict":lambda d:d.update(room_provider_diagnostics=[{"id":43,"sources":{"uia_name_property":{"status":"conflict"}}}]),
            "text_conflict":lambda d:time_text(d).update(name="모순되는 합성 텍스트"),
            "top_header_not_time":lambda d:time_row(d).__setitem__(2,460),
            "whole_width":lambda d:time_row(d).__setitem__(3,300),
            "too_tall":lambda d:time_row(d).__setitem__(4,50),
            "protected":lambda d:d.update(password_ids=[43]),
            "group":lambda d:d["rows"].append([44,60,470,230,36,50026,0,0,0,0,0]),
            "image":lambda d:d["rows"].append([44,60,470,230,36,50006,0,0,0,0,0]),
            "duplicate_time":lambda d:(d["rows"].append([44,370,552,43,18,50020,0,0,0,0,0]),d["names"].append({**time_name(d),"id":44}),d["raw_name_scope"].append(44)),
        }
        for case,mutate in rejected.items():
            with self.subTest(case=case):
                d,labels=self.childless_snapshot();mutate(d)
                result,count=self.call([d,deepcopy(d)]);self.assertEqual(count,2)
                self.assertNotIn(labels[-1],[i.get("raw_parent_name") for i in result["items"]])
                self.assertTrue(all(i["text"]!=labels[-1] for i in result["items"]))

    def test_childless_raw_not_published_from_only_one_positive_time_observation(self):
        first,labels=self.childless_snapshot();second=deepcopy(first)
        second["raw_name_scope"].remove(43)
        result,count=self.call([first,second]);self.assertEqual(count,2)
        self.assertNotIn(labels[-1],[i.get("raw_parent_name") for i in result["items"]])

    def test_public_visible_reader_retry_is_not_a_send_or_resize(self):
        d,labels=group_snapshot()
        with patch.object(svc,"desktop_transaction",return_value=nullcontext()), \
             patch.object(svc,"current_focus",return_value=FOCUS), \
             patch.object(svc,"_owned_geometry",return_value=(Mock(),GEO)), \
             patch.object(svc.accessibility_overlay,"inspect",side_effect=[d,deepcopy(d)]) as inspect, \
             patch.object(svc.time,"sleep"),patch.object(svc.window_maximize,"display_mode") as resize, \
             patch.object(svc,"_owned_frame") as frames:
            result=svc.capture(Mock(),FOCUS.title,Mock(),expected_focus=FOCUS)
        self.assertEqual([x.get("raw_parent_name") for x in result["items"]],labels)
        self.assertEqual(inspect.call_count,2);resize.assert_not_called();frames.assert_not_called()
