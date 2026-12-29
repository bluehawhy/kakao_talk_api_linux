"""Regression cases for an exact room's one visible viewport, without writes."""
from contextlib import nullcontext
import hashlib
from io import BytesIO, StringIO
import json
import shutil
import subprocess
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont

from app import main
from app.history import visible_bubbles as service
from app.desktop.desktop_control import DesktopCommandError
from app.handler.internal_draft import Focus
from app.ocr.screen_ocr import Word


API = "/v1/desktop/chat-send/visible-bubbles"
VIEWER = {"Authorization":"Bearer fixture-viewer"}
TITLE = "fixture room"


class SnapshotTests(TestCase):
    def make(self,w=380,h=640,*,changed=False,blank=False,clipped=False):
        pic = Image.new("RGB",(w+20,h+30),"black")
        draw = ImageDraw.Draw(pic)
        edge = int(h*.81)+20
        draw.rectangle((10,20,w+9,edge-1),fill="white" if blank else "#b4c8d8")
        draw.rectangle((10,edge,w+9,h+19),fill="white")
        if not blank:
            left = 105 if not clipped else max(72,min(112,int(h*.13)))+19
            draw.rounded_rectangle((55,left+40 if not clipped else left,140,left+76 if not clipped else left+38),6,fill="white")
            draw.rounded_rectangle((w-150,250,w-20,289),6,fill="#ffeb37")
            draw.text((65,max(left+5,138)),"alpha",fill="black")
            draw.text((w-144,258),"other" if changed else "beta",fill="black")
            draw.text((14,edge+12),"NEVER READ EDITOR",fill="black")
        out = BytesIO()
        pic.save(out,format="PNG")
        bounds = (10,20,10+w,20+h)
        context = (17,hashlib.sha256((TITLE+"\n").encode()).hexdigest(),10,20,w,h)
        return out.getvalue(), bounds, context

    def capture(self, *, w=380,h=640,images=None,native=None,ocr=None,room=TITLE,auth=None):
        hybrid = Mock()
        hybrid.desktop.window_geometry.return_value = {"width":w,"height":h}
        hybrid.desktop.capture_foreground_png.side_effect = images or [self.make(w,h)]*3
        with patch.object(service,"desktop_transaction",return_value=nullcontext()), \
             patch.object(service,"current_focus",return_value=Focus(17,17,TITLE,51,"start")), \
             patch.object(service,"_geometry",return_value=(10,20,w,h)), \
             patch.object(service,"_native_text",return_value=native or ({},set(),"unavailable")) as run, \
             patch.object(service,"capture_parent_rows",return_value=None), \
             patch.object(service,"_scoped_edit_text",return_value=({},set())), \
             patch.object(service.window_maximize,"display_mode",return_value={"state":"unavailable"}), \
             patch.object(service,"_ocr_text",return_value=ocr or ("beta","read",92.0,"bilingual")) as read, \
             patch("sys.stdout",new_callable=StringIO) as log:
            try:
                result=service.capture(hybrid,room,auth or Mock())
            finally:
                self.assertTrue(all(kw=={"expected_window_id":17}
                                    for _,kw in hybrid.desktop.capture_foreground_png.call_args_list))
                self.assertFalse(any(any(name in str(call) for name in ("scroll","click","activate","press","resize"))
                                     for call in hybrid.mock_calls))
                self.assertNotIn(TITLE,log.getvalue())
                self.assertNotIn("alpha",log.getvalue())
                self.assertNotIn("beta",log.getvalue())
        return result,run,read

    def test_uses_only_accessibility_values_in_display_order(self):
        # 첫 접근성 원문은 유지하고 미제공 말풍선도 OCR 하지 않는다.
        for w,h in [(380,640),(1280,800)]:
            with self.subTest(w=w):
                result,run,read = self.capture(w=w,h=h,native=({0:("uia","alpha")},set(),"matched"))
                self.assertEqual(result["state"],"partial")
                self.assertEqual([(r["direction"],r["source"],r["text"]) for r in result["items"]],
                                 [("incoming","uia","alpha"),("outgoing",None,None)])
                self.assertEqual(run.call_args.args[2][0],12)
                read.assert_not_called()

    def test_conflict_and_unreadables_are_not_dropped_or_replaced(self):
        # 충돌한 첫 말풍선은 OCR하지 않으며, 두 번째 모호한 본문도 원문을 지어내지 않음.
        result,_,read = self.capture(native=({}, {0}, "conflict"),ocr=(None,"ocr_low_confidence",None,None))
        self.assertEqual(result["state"],"partial")
        self.assertEqual([r["status"] for r in result["items"]],["provider_conflict","provider_unavailable"])
        self.assertEqual([r["text"] for r in result["items"]],[None,None])
        read.assert_not_called()

    def test_clipped_bubble_uses_read_only_partial_state(self):
        frame=self.make(clipped=True)
        result,_,read=self.capture(images=[frame]*3)
        self.assertEqual((result["state"],result["clipped_or_limited"],read.call_count),("partial",True,0))

    def test_changed_room_boundary_and_popup_like_frames_fail_closed(self):
        # 서로 다른 방, 렌더되지 않은 화면, 판독 도중 바뀐 픽셀은 본문을 반환하지 않음.
        frame=self.make()
        cases=[({"room":"different"},"visible_bubbles_room_changed"),
               ({"images":[self.make(blank=True)]*3},"visible_bubbles_boundary_unverified"),
               ({"images":[frame,frame,self.make(changed=True)]},"visible_bubbles_frame_changed"),
               ({"images":[(frame[0],frame[1],(19,*frame[2][1:]))]*3},"visible_bubbles_window_changed")]
        for inputs,code in cases:
            with self.subTest(code=code),self.assertRaisesRegex(service.BubbleReadError,code):
                self.capture(**inputs)

    def test_missing_native_provider_attempts_at_most_three_exact_room_reads(self):
        hybrid=Mock(); focus=Focus(17,17,TITLE,51,"start"); auth=Mock()
        partial={"state":"partial","items":[{"status":"provider_unavailable"}]}
        normal=(10,20,380,640); large=(0,0,1280,800)
        receipts=[{"state":"observed","mode":"normal","geometry":{"after":[380,640]}},
                  {"state":"changed","mode":"maximized","geometry":{"before":[380,640],"after":[1280,800]}},
                  {"state":"observed","mode":"maximized","geometry":{"after":[1280,800]}},
                  {"state":"changed","mode":"normal","geometry":{"before":[1280,800],"after":[380,640]}}]
        with patch.object(service,"desktop_transaction",return_value=nullcontext()), \
             patch.object(service,"current_focus",return_value=focus), \
             patch.object(service,"_capture_once",return_value=partial) as read, \
             patch.object(service,"_owned_geometry",side_effect=[(normal,normal),(large,large),(normal,normal)]), \
             patch.object(service,"_geometry",side_effect=lambda shell:shell), \
             patch.object(service.window_maximize,"display_mode",side_effect=receipts) as mode, \
             patch.object(service.time,"sleep"):
            self.assertEqual(service.capture(hybrid,TITLE,auth),partial)
        self.assertEqual(read.call_count,3)
        self.assertEqual([c.kwargs["binding"][1] for c in read.call_args_list],[normal,large,normal])
        self.assertEqual(mode.call_count,4)
        self.assertEqual([c.args[1] for c in mode.call_args_list if len(c.args)==2],["maximize","restore"])
        self.assertTrue(all(c.kwargs["expected"].xid==17 for c in mode.call_args_list))
        hybrid.desktop.scroll.assert_not_called()
        hybrid.desktop.press.assert_not_called()

    def test_acknowledged_normal_geometry_rebind_reads_only_same_verified_incarnation(self):
        from app.desktop import window_maximize as wm
        from app.desktop.window_switch import Native,Target
        focus=Focus(17,17,TITLE,51,"start");auth=Mock()
        before=(10,20,853,600);after=(10,20,861,634)
        observed=Target("room",focus,Native(1717,208,"123456",after,True),after)
        witness=wm._RenderResizeWitness(observed,wm.Geometry((0,0,1280,800),
                    (10,20,871,654),after[2:],after[:2]))
        initial={"state":"no_detected_text","surface":"flat_blue","items":[]}
        read={"state":"read","items":[{"text":"verified fixture","status":"read"}]}
        for variant in ("read","still_blue","partial","wrong_root","wrong_bounds","missing_witness",
                        "missing_flag","late_identity_change","mode_conflict","same_size","other_reason"):
            with self.subTest(variant=variant):
                hybrid=Mock()
                later=initial if variant=="still_blue" else {"state":"partial","items":[{"status":"provider_unavailable"}]} if variant=="partial" else read
                proof=witness
                if variant=="wrong_root":
                    other=Focus(19,19,TITLE,51,"start")
                    proof=wm._RenderResizeWitness(Target("room",other,observed.native,after),witness.geometry)
                if variant=="missing_witness":proof=None
                size=before[2:] if variant=="same_size" else after[2:]
                result={"state":"blocked","mode":"partial" if variant=="mode_conflict" else "normal",
                    "stage":"native_maximize","reason":"window_native_action_unconfirmed" if variant=="other_reason" else "window_maximize_not_applied",
                    "geometry":{"before":list(before[2:]),"after":list(size)},"render_resize_verified":variant!="missing_flag",
                    "_render_resize_witness":proof}
                crop=(10,20,862,634) if variant=="wrong_bounds" else after
                with (patch.object(service,"desktop_transaction",return_value=nullcontext()),
                      patch.object(service,"current_focus",return_value=focus),
                      patch.object(service,"_capture_once",side_effect=[initial,later]) as sample,
                      patch.object(service,"_owned_geometry",side_effect=[(before,before),(crop,crop)]),
                      patch.object(service,"_geometry",side_effect=lambda shell:shell),
                      patch.object(wm,"display_mode",side_effect=[{"state":"observed","mode":"normal","geometry":{"after":list(before[2:])}},result]) as mode,
                      patch.object(wm,"_render_resize_current",side_effect=[True,True,True,False] if variant=="late_identity_change" else None,return_value=True),
                      patch.object(service.time,"sleep"),patch.object(service,"_ocr_text") as ocr):
                    if variant in {"read","still_blue","partial"}:
                        self.assertEqual(service.capture(hybrid,TITLE,auth),later)
                        self.assertEqual(sample.call_count,2)
                        self.assertEqual(sample.call_args.kwargs["binding"][1],after)
                    else:
                        with self.assertRaisesRegex(service.BubbleReadError,"visible_bubbles_window_changed"):
                            service.capture(hybrid,TITLE,auth)
                    self.assertEqual(mode.call_count,2)
                    self.assertEqual(mode.call_args.args[1],"maximize")
                    self.assertTrue(mode.call_args.kwargs["verify_render_resize"])
                    ocr.assert_not_called()
                hybrid.desktop.press.assert_not_called();hybrid.desktop.scroll.assert_not_called();hybrid.desktop.click.assert_not_called()

    def test_own_verified_resize_rebinds_actual_crop_when_provider_omits_values(self):
        # Same room survives a normal/full/normal transition. Different native
        # decoration sizes are not reused as X11 client/visible bubble geometry.
        hybrid=Mock();focus=Focus(17,17,TITLE,51,"start");auth=Mock()
        normal=(10,20,853,600);large=(10,20,1280,800)
        active=[normal]
        hybrid.desktop.window_geometry.side_effect=lambda xid:{"width":active[0][2],"height":active[0][3]}
        hybrid.desktop.capture_foreground_png.side_effect=lambda **kw:self.make(*active[0][2:])
        def mode(authorize,action=None,*,expected,verify_render_resize=False):
            self.assertEqual(expected.xid,focus.window)
            before=list(active[0][2:])
            if action is None:
                return {"state":"observed","mode":"normal" if active[0]==normal else "maximized",
                        "geometry":{"after":before}}
            active[0]=large if action=="maximize" else normal
            return {"state":"changed","mode":"maximized" if action=="maximize" else "normal",
                    "geometry":{"before":before,"after":list(active[0][2:])}}
        with patch.object(service,"desktop_transaction",return_value=nullcontext()), \
             patch.object(service,"current_focus",return_value=focus), \
             patch.object(service,"_geometry",side_effect=lambda shell:active[0]), \
             patch.object(service,"capture_parent_rows",return_value=None), \
             patch.object(service,"_scoped_edit_text",return_value=({},set())), \
             patch.object(service,"_native_text",return_value=({},set(),"no_scoped_text")) as native, \
             patch.object(service.window_maximize,"display_mode",side_effect=mode), \
             patch.object(service,"_ocr_text") as ocr,patch.object(service.time,"sleep"):
            out=service.capture(hybrid,TITLE,auth)
        self.assertEqual(out["state"],"partial")
        self.assertEqual(out["surface"],"detected_shapes")
        self.assertTrue(out["items"])
        self.assertTrue(all(row["status"]=="provider_unavailable" and row["text"] is None and row["source"] is None
                            for row in out["items"]))
        self.assertEqual([call.args[1] for call in native.call_args_list],
                         [(10,20,863,620),(10,20,1290,820),(10,20,863,620)])
        self.assertEqual(native.call_count,3)
        ocr.assert_not_called()
        self.assertTrue(all(call.kwargs=={"expected_window_id":17}
                            for call in hybrid.desktop.capture_foreground_png.call_args_list))

    def test_resize_receipt_must_match_fresh_same_room_geometry(self):
        focus=Focus(17,17,TITLE,51,"start");partial={"state":"partial","items":[{"status":"provider_unavailable"}]}
        normal=(10,20,853,600);different=(0,0,1200,700)
        receipts=[{"state":"observed","mode":"normal","geometry":{"after":[853,600]}},
                  {"state":"changed","mode":"maximized","geometry":{"before":[853,600],"after":[1280,800]}}]
        with patch.object(service,"desktop_transaction",return_value=nullcontext()), \
             patch.object(service,"current_focus",return_value=focus), \
             patch.object(service,"_capture_once",return_value=partial) as read, \
             patch.object(service,"_owned_geometry",side_effect=[(normal,normal),(different,different)]), \
             patch.object(service,"_geometry",side_effect=lambda shell:shell), \
             patch.object(service.window_maximize,"display_mode",side_effect=receipts),patch.object(service.time,"sleep"):
            with self.assertRaisesRegex(service.BubbleReadError,"visible_bubbles_window_changed"):
                service.capture(Mock(),TITLE,Mock())
        read.assert_called_once()

    def test_read_only_edit_values_can_survive_unrelated_header_repaint(self):
        focus=Focus(17,17,TITLE,51,"start")
        geo=(0,0,1280,800)
        # Actual aligned X11 client; native Win32 window can have an outer
        # decoration margin. Values still need exact visible box containment.
        snapshot={"_native_room_focus":focus,"context_binding":{"x11_window":17},
                  "window_identity":{"x11":{"rect":list(geo)},"win32":{"rect":[0,0,1288,834]}},
                  "bounds":list(geo),"rows":[[1,20,100,25,18,50004,0,0,0,0,0]],
                  "room_frame_stable":False,
                  "room_bubble_reads":[{"id":1,"name":"","value":"합성","text":None}]}
        box=service.chat_ocr.Bubble("left",(15,18,55,42))
        with patch.object(service.accessibility_overlay,"inspect",return_value=snapshot) as inspect:
            read,conflicts=service._scoped_edit_text(Mock(),focus,Mock(),geo,(0,80),[box],service.time.monotonic()+5)
        self.assertEqual((read,conflicts),({0:("uia","합성")},set()))
        self.assertTrue(inspect.call_args.kwargs["allow_unpainted_read"])
        # No matching active-room client geometry: do not adopt the values.
        with patch.object(service.accessibility_overlay,"inspect",return_value=snapshot):
            with self.assertRaisesRegex(service.BubbleReadError,"visible_bubbles_window_changed"):
                service._scoped_edit_text(Mock(),focus,Mock(),(0,0,853,600),(0,80),[box],service.time.monotonic()+5)

    def test_explicit_history_provider_text_is_scoped_and_conflict_not_guessed(self):
        focus=Focus(17,17,TITLE,51,"start")
        geo=(0,0,1280,800)
        snapshot={"_native_room_focus":focus,"context_binding":{"x11_window":17},
                  "window_identity":{"x11":{"rect":list(geo)}},"bounds":list(geo),
                  "rows":[[1,20,100,25,18,50020,0,0,0,0,0],
                          [2,95,100,20,18,50020,0,0,0,0,0]],
                  "room_bubble_reads":[],
                  "room_text_reads":[{"id":1,"proof":"static_text","name":"합성 본문","value":None,"text":None},
                                     {"id":2,"proof":"static_text","name":"outside","value":None,"text":None}],
                  "room_provider_diagnostics":[{"id":1,"sources":{"legacy_name":{"status":"read"}}}]}
        box=service.chat_ocr.Bubble("left",(15,18,55,42))
        import copy
        with patch.object(service.accessibility_overlay,"inspect",return_value=snapshot) as inspect:
            read,conflicts=service._scoped_edit_text(Mock(),focus,Mock(),geo,(0,80),[box],
                                                     service.time.monotonic()+5,history_only=True)
            self.assertEqual((read,conflicts),({0:("msaa","합성 본문")},set()))
            self.assertTrue(inspect.call_args.kwargs["provider_diagnostics"])
            # The strict send reader does not adopt the broader diagnostic values.
            self.assertEqual(service._scoped_edit_text(Mock(),focus,Mock(),geo,(0,80),[box],
                                                       service.time.monotonic()+5),({},set()))
            self.assertNotIn("provider_diagnostics",inspect.call_args.kwargs)
        conflicting=copy.deepcopy(snapshot)
        conflicting["room_provider_diagnostics"][0]["sources"]["legacy_name"]["status"]="conflict"
        with patch.object(service.accessibility_overlay,"inspect",return_value=conflicting):
            self.assertEqual(service._scoped_edit_text(Mock(),focus,Mock(),geo,(0,80),[box],
                service.time.monotonic()+5,history_only=True),({}, {0}))

    def test_malformed_readonly_diagnostic_reports_native_schema_failure(self):
        focus=Focus(17,17,TITLE,51,"start")
        box=service.chat_ocr.Bubble("left",(15,18,55,42))
        with patch.object(service.accessibility_overlay,"inspect",side_effect=ValueError("invalid room provider diagnostics")):
            with self.assertRaisesRegex(service.BubbleReadError,"visible_bubbles_native_invalid"):
                service._scoped_edit_text(Mock(),focus,Mock(),(0,0,1280,800),(0,80),[box],
                                           service.time.monotonic()+5,history_only=True)

    def test_explicit_history_native_probe_does_not_replace_strict_send_probe(self):
        box=service.chat_ocr.Bubble("left",(8,5,81,27))
        reply=json.dumps({"rows":[],"ambiguous":[]}).encode()
        with patch.object(service,"_run",return_value=reply) as run:
            for history_only,mode in ((False,"read_visible_bubbles"),(True,"read_visible_bubbles_readonly")):
                self.assertEqual(service._native_text(TITLE,(0,0,380,640),(2,83),[box],
                          service.time.monotonic()+5,expected_xid=17,history_only=history_only),({},set(),"no_scoped_text"))
                self.assertEqual(run.call_args.args[2],mode)
                self.assertEqual(run.call_args.kwargs["expected_xid"],17)

    def test_native_schema_accepts_only_scoped_matches_with_no_duplicate_rows(self):
        valid={"rows":[[1,"msaa","테스트"]],"ambiguous":[0]}
        self.assertEqual(service.parse_native(json.dumps(valid).encode(),2),({1:("msaa","테스트")},{0}))
        for item in [{"rows":[[0,"uia","TEST"]],"ambiguous":[0]},
                     {"rows":[[False,"uia","TEST"]],"ambiguous":[]},
                     {"rows":[[2,"uia","TEST"]],"ambiguous":[]},
                     {"rows":[[0,"document","TEST"]],"ambiguous":[]},
                     {"rows":[[0,"uia","\ud800"]],"ambiguous":[]}]:
            with self.subTest(item=item),self.assertRaisesRegex(service.BubbleReadError,"native_invalid"):
                service.parse_native(json.dumps(item).encode(),2)

    def test_native_foreground_mismatch_prevents_fallback(self):
        error=DesktopCommandError("fixture",kind="exit",returncode=32)
        with patch.object(service,"_run",side_effect=error):
            with self.assertRaisesRegex(service.BubbleReadError,"window_changed"):
                service._native_text(TITLE,(0,0,380,640),(2,83),[service.chat_ocr.Bubble("right",(8,5,81,27))],
                                     service.time.monotonic()+5)

    def test_ocr_output_is_approximate_and_rejects_low_scores(self):
        image=Image.new("RGB",(65,30),"yellow")
        deadline=service.time.monotonic()+5
        with patch.object(service.chat_ocr,"_read",return_value=[[Word("명확함",90,1,1,25,12)]]) as ocr:
            self.assertEqual(service._ocr_text(image,deadline=deadline),("명확함","read",90.0,"bilingual"))
            self.assertEqual(ocr.call_args.kwargs["psm"],7)
        with patch.object(service.chat_ocr,"_read",return_value=[[Word("의심",21,1,1,20,12)]]):
            self.assertEqual(service._ocr_text(image,deadline=deadline),(None,"ocr_low_confidence",None,None))


    def test_short_english_fallback_requires_two_matching_profiles(self):
        # 첫 영문 줄의 한국어 우선 모델 오판을 합성; 두 영문 판정이 일치할 때만 표시.
        image=Image.new("RGB",(85,29),"yellow")
        deadline=service.time.monotonic()+5
        word=lambda content,score: [[Word(content,score,1,1,25,12)]]
        with patch.object(service.chat_ocr,"_read",side_effect=[word("오판",31),word("HELLO!",94),word("HELLO!",91)]) as ocr:
            self.assertEqual(service._ocr_text(image,deadline=deadline),("HELLO!","read",91.0,"english_confirmed"))
            self.assertEqual([r.kwargs["language"] for r in ocr.call_args_list],["kor+eng","eng","eng"])
            self.assertEqual([r.kwargs["psm"] for r in ocr.call_args_list],[7,7,6])
        with patch.object(service.chat_ocr,"_read",side_effect=[None,word("HELLO!",94),word("H3LLO!",91)]):
            self.assertEqual(service._ocr_text(image,deadline=deadline),(None,"ocr_english_disagreement",None,None))
        with patch.object(service.chat_ocr,"_read",side_effect=[None,word("1651",90)]) as ocr:
            self.assertEqual(service._ocr_text(image,deadline=deadline),(None,"ocr_no_text",None,None))
            self.assertEqual(ocr.call_count,2)

    def test_ocr_joins_only_pixel_supported_hangul_fragment_boundaries(self):
        # 목적: 두 음절 뭉치 사이를 단어 경계로 오인할 수 있지만 실제 큰 공백은 유지.
        gray=Image.new("L",(60,24),255)
        ink=ImageDraw.Draw(gray)
        for box in ((3,5,13,17),(15,5,25,17),(32,5,44,17)):
            ink.rectangle(box,fill=0)
        words=[Word("바다",95,3,5,11,13),Word("산책",94,15,5,11,13),Word("기록",93,32,5,13,13)]
        kw=dict(language="kor+eng",psm=7,scale=1,deadline=service.time.monotonic()+3,min_word=58,min_mean=72,layout=gray)
        with patch.object(service.chat_ocr,"_read",return_value=[words]) as tsv:
            read=service._profile(gray,**kw)
        self.assertEqual((read.text,read.layout_refined,read.score),("바다산책 기록",True,94.0))
        self.assertFalse(tsv.call_args.kwargs["join_hangul"])
        # At small font sizes an intentional word space can be just two
        # pixels: preserve it even if the OCR boxes touch the two ink edges.
        ink.rectangle((15,5,15,17),fill=255)
        shifted=[words[0],Word("산책",94,16,5,10,13),words[-1]]
        self.assertEqual(service._render_rows([shifted],gray),"바다 산책 기록")
        # Tight box coordinates alone cannot remove a space: actual ink recedes.
        ink.rectangle((15,5,17,17),fill=255)
        with patch.object(service.chat_ocr,"_read",return_value=[words]):
            self.assertEqual(service._profile(gray,**kw).text,"바다 산책 기록")

    def test_mixed_text_linebreaks_and_uncertain_geometry_are_not_edited(self):
        gray=Image.new("L",(60,50),0)
        words=[[Word("한글",95,3,3,10,12),Word("ABC",95,13,3,10,12),Word("7",95,23,3,10,12)],
               [Word("다음",94,3,26,10,12),Word("줄",94,13,42,10,7)]]
        self.assertEqual(service._render_rows(words,gray),"한글 ABC 7\n다음 줄")
        self.assertFalse(service._tight_hangul_seam(Word("샘플",95,2,4,24,13),Word("문장",95,8,4,22,13),gray))

    def test_new_spacing_and_retry_cannot_hide_an_original_low_word(self):
        # Legacy syllable grouping was confidence-weighted; that behavior is
        # retained for unchanged output, never for a newly accepted retry.
        gray=Image.new("L",(64,28),0)
        words=[Word("구간",96,3,5,25,13),Word("의",46,29,5,7,13),Word("시작",92,37,5,20,13)]
        kw=dict(language="kor+eng",psm=7,scale=1,deadline=service.time.monotonic()+3,min_word=58,min_mean=72,layout=gray)
        with patch.object(service.chat_ocr,"_read",return_value=[words]):
            base=service._profile(gray,**kw)
            recovered=service._profile(gray,strict=True,**kw)
        self.assertEqual((base.text,base.layout_refined),("구간의 시작",False))
        self.assertEqual((recovered.text,recovered.status),(None,"ocr_low_confidence"))

    def test_bilingual_recovery_requires_exact_agreement_at_same_thresholds(self):
        gray=Image.new("RGB",(140,31),"#ffeb37")
        def accepted(word="출력",score=92):
            return [[Word("합성문장",95,4,5,44,12),Word(word,score,58,5,41,12)]]
        broken=accepted(score=35)
        deadline=service.time.monotonic()+5
        with patch.object(service.chat_ocr,"_read",side_effect=[broken,accepted(),accepted(score=88)]) as tsv:
            result=service._ocr_text(gray,deadline=deadline)
        self.assertEqual(result,("합성문장 출력","read",91.5,"bilingual_recovered"))
        self.assertEqual([(c.kwargs["language"],c.kwargs["psm"],c.kwargs["scale"]) for c in tsv.call_args_list],
                         [("kor+eng",7,(3,3)),("kor+eng",6,(4,4)),("kor+eng",7,(2,2))])
        with patch.object(service.chat_ocr,"_read",side_effect=[broken,accepted(),accepted("오류")]) as tsv:
            self.assertEqual(service._ocr_text(gray,deadline=deadline),(None,"ocr_bilingual_disagreement",None,None))
            self.assertEqual(tsv.call_count,3)
        with patch.object(service.chat_ocr,"_read",side_effect=[broken,accepted(),accepted(score=57),None,None]):
            self.assertEqual(service._ocr_text(gray,deadline=deadline),(None,"ocr_low_confidence",None,None))
        with patch.object(service.chat_ocr,"_read",side_effect=[broken,accepted(),None,accepted(score=90)]):
            self.assertEqual(service._ocr_text(gray,deadline=deadline),
                             ("합성문장 출력","read",92.5,"bilingual_recovered"))
        with patch.object(service.chat_ocr,"_read") as tsv:
            self.assertEqual(service._ocr_text(gray,deadline=service.time.monotonic()+.05),(None,"time_budget",None,None))
            tsv.assert_not_called()

    def test_real_english_fallback_with_synthetic_raster(self):
        if not shutil.which("tesseract"):
            self.skipTest("Tesseract unavailable")
        langs=subprocess.check_output(["tesseract","--list-langs"],stderr=subprocess.DEVNULL,timeout=5)
        if b"eng" not in langs.splitlines():
            self.skipTest("English fixture language unavailable")
        try:
            font=ImageFont.truetype("DejaVuSans.ttf",20)
        except OSError:
            self.skipTest("Font unavailable")
        pic=Image.new("RGB",(90,34),"#ffeb37")
        ImageDraw.Draw(pic).text((11,2),"HELLO",font=font,fill="black")
        real_read=service.chat_ocr._read
        def legacy_missing(img,**kw):
            return None if kw["language"]=="kor+eng" else real_read(img,**kw)
        with patch.object(service.chat_ocr,"_read",side_effect=legacy_missing):
            text,status,score,profile=service._ocr_text(pic,deadline=service.time.monotonic()+4)
        self.assertEqual((text,status,profile),("HELLO","read","english_confirmed"))
        self.assertGreaterEqual(score,80)

    def test_real_korean_raster_preserves_spaces_and_repairs_tight_fragment(self):
        if not shutil.which("tesseract"):
            self.skipTest("Tesseract unavailable")
        langs=subprocess.check_output(["tesseract","--list-langs"],stderr=subprocess.DEVNULL,timeout=5)
        if not {b"kor",b"eng"}.issubset(langs.splitlines()):
            self.skipTest("Korean and English fixture languages unavailable")
        # Two invented lines, rendered from scratch. Neither a real chat nor
        # a screenshot is needed to prove an ordinary two-pixel word space.
        font="/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
        for text,size in (("고래를 보러갔어요 다음에 또 가요",12),("샘플 문장에 띄어쓰기가 있어요",14)):
            try:
                face=ImageFont.truetype(font,size,index=1)
            except OSError:
                self.skipTest("Korean synthetic fixture font unavailable")
            pic=Image.new("RGB",(round(face.getlength(text))+20,30),"#ffeb37")
            ImageDraw.Draw(pic).text((10,6),text,font=face,fill="#29230d")
            with self.subTest(size=size):
                actual,status,score,_=service._ocr_text(pic,deadline=service.time.monotonic()+5)
                self.assertEqual((actual,status),(text,"read"))
                self.assertGreaterEqual(score,72)

    def test_center_badge_and_unanchored_shapes_are_not_sent_or_received(self):
        # 색·크기가 말풍선과 유사한 날짜/시스템 영역도 양끝 정렬이 없으면 제외.
        pic=Image.new("RGB",(400,200),"#b4c8d8")
        d=ImageDraw.Draw(pic)
        d.rectangle((45,22,110,48),fill="white")
        d.rectangle((139,60,259,85),fill="white")
        d.rectangle((144,92,291,115),fill="#ffeb37")
        d.rectangle((310,132,375,160),fill="#ffeb37")
        details={}
        boxes,_=service.chat_ocr._bubble_boxes(pic,history=True,visible_only=True,details=details)
        self.assertEqual([b.side for b in boxes],["left","right"])
        self.assertEqual(details["unanchored"],2)

    def test_keeps_bottom_twenty_four_after_detector_limit_without_claiming_latest(self):
        # 25 및 34개 실픽셀 합성. 마지막 말풍선의 화면 좌표가 항상 남고 top clipping과 개수 제한을 구분.
        for n in (25,34):
            w,h=400,1000
            pic=Image.new("RGB",(w+20,h+30),"black")
            d=ImageDraw.Draw(pic)
            d.rectangle((10,20,409,828),fill="#b4c8d8")
            d.rectangle((10,829,409,1019),fill="white")
            for i in range(n):
                y=143+i*20
                d.rectangle((345,y,391,y+15),fill="#ffeb37")
            out=BytesIO();pic.save(out,format="PNG")
            frame=out.getvalue(),(10,20,410,1020),(17,hashlib.sha256((TITLE+"\n").encode()).hexdigest(),10,20,w,h)
            with self.subTest(n=n):
                result,native,_=self.capture(w=w,h=h,images=[frame]*3)
                boxes=native.call_args.args[3]
                origin=native.call_args.args[2][1]
                self.assertEqual(len(boxes),24)
                self.assertEqual(origin+boxes[-1].rect[1],143+(n-1)*20)
                self.assertEqual(origin+boxes[0].rect[1],143+(n-24)*20)
                self.assertEqual((result["limited"],result["clipped"]),(True,False))
                self.assertNotIn("latest",result)

    def test_flat_blue_diagnoses_missing_shapes_and_does_not_probe_native(self):
        pic=Image.new("RGB",(400,670),"black")
        d=ImageDraw.Draw(pic)
        d.rectangle((10,20,389,538),fill="#b4c8d8")
        d.rectangle((10,539,389,659),fill="white")
        out=BytesIO();pic.save(out,format="PNG")
        frame=out.getvalue(),(10,20,390,660),(17,hashlib.sha256((TITLE+"\n").encode()).hexdigest(),10,20,380,640)
        result,native,ocr=self.capture(images=[frame]*3)
        self.assertEqual((result["state"],result["surface"]),("no_detected_text","flat_blue"))
        native.assert_not_called()
        ocr.assert_not_called()


class ViewerEndpointTests(TestCase):
    def test_requires_authentication_and_stays_out_of_history_and_send(self):
        web=TestClient(main.app)
        with patch.object(service,"capture") as capture:
            result=web.post(API,json={"room_name":TITLE})
        self.assertEqual(result.status_code,401)
        capture.assert_not_called()
        def read_only(hybrid,room,authorize):
            self.assertEqual(room,TITLE)
            authorize()
            return {"state":"read","room_name":TITLE,"items":[{"text":"fixture bubble"}]}
        with patch.object(main,"authorize_viewer_session") as auth,patch.object(service,"capture",side_effect=read_only), \
             patch.object(main._current_chat,"draft") as draft,patch.object(main._current_chat,"send") as send:
            result=web.post(API,json={"room_name":TITLE},headers=VIEWER)
        self.assertEqual(result.status_code,200)
        self.assertEqual(result.headers["cache-control"],"no-store")
        self.assertEqual(auth.call_count,2)
        draft.assert_not_called()
        send.assert_not_called()

    def test_expiry_during_capture_never_returns_contents(self):
        web=TestClient(main.app)
        def read_only(hybrid,room,authorize):
            authorize()
            self.fail("no private body may be returned after expiry")
        with patch.object(main,"authorize_viewer_session",side_effect=[None,HTTPException(401)]), \
             patch.object(service,"capture",side_effect=read_only):
            response=web.post(API,json={"room_name":TITLE},headers=VIEWER)
        self.assertEqual(response.status_code,401)
