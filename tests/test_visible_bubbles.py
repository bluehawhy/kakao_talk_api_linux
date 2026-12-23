"""Regression cases for an exact room's one visible viewport, without writes."""
from contextlib import nullcontext
import hashlib
from io import BytesIO, StringIO
import json
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app import main, visible_bubbles as service
from app.desktop_control import DesktopCommandError
from app.internal_draft import Focus
from app.screen_ocr import Word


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
             patch.object(service,"_ocr_text",return_value=ocr or ("beta","read")) as read, \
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

    def test_uses_each_accessibility_value_before_its_cropped_ocr_in_display_order(self):
        # 목적/방법: 1번째 접근성 본문은 유지하고 2번째 개별 윤곽 안만 OCR.
        for w,h in [(380,640),(1280,800)]:
            with self.subTest(w=w):
                result,run,read = self.capture(w=w,h=h,native=({0:("uia","alpha")},set(),"matched"))
                self.assertEqual(result["state"],"read")
                self.assertEqual([(r["direction"],r["source"],r["text"]) for r in result["items"]],
                                 [("incoming","uia","alpha"),("outgoing","ocr","beta")])
                self.assertLess(read.call_args.args[0].width,140)
                self.assertLess(read.call_args.args[0].height,45)
                self.assertEqual(run.call_args.args[2][0],12)
                self.assertEqual(read.call_count,1)

    def test_conflict_and_unreadables_are_not_dropped_or_replaced(self):
        # 충돌한 첫 말풍선은 OCR하지 않으며, 두 번째 모호한 본문도 원문을 지어내지 않음.
        result,_,read = self.capture(native=({}, {0}, "conflict"),ocr=(None,"ocr_uncertain"))
        self.assertEqual(result["state"],"partial")
        self.assertEqual([r["status"] for r in result["items"]],["provider_conflict","ocr_uncertain"])
        self.assertEqual([r["text"] for r in result["items"]],[None,None])
        self.assertEqual(read.call_count,1)

    def test_clipped_bubble_uses_read_only_partial_state(self):
        frame=self.make(clipped=True)
        result,_,read=self.capture(images=[frame]*3)
        self.assertEqual((result["state"],result["clipped_or_limited"],read.call_count),("partial",True,1))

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
            self.assertEqual(service._ocr_text(image,deadline=deadline),("명확함","read"))
            self.assertEqual(ocr.call_args.kwargs["psm"],7)
        with patch.object(service.chat_ocr,"_read",return_value=[[Word("의심",21,1,1,20,12)]]):
            self.assertEqual(service._ocr_text(image,deadline=deadline),(None,"ocr_uncertain"))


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
