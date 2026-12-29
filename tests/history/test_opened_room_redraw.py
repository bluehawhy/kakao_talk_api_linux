"""Post-open repaint checks with synthetic frames; no chat contents or send."""
from contextlib import nullcontext
from unittest import TestCase
from unittest.mock import Mock, patch
from dataclasses import replace
from io import BytesIO, StringIO
from PIL import Image, ImageDraw
import hashlib

from app.history import visible_bubbles as service
from app.handler.internal_draft import Focus
from app.handler.named_chat import NamedChatError


class OpenedRoomRedrawTests(TestCase):
    focus=Focus(17,17,"synthetic room",51,"start")
    auth=Mock()
    normal=(380,640)
    full=(1280,800)

    def frame(self,size,kind="blue"):
        w,h=size
        image=Image.new("RGB",size,"white")
        draw=ImageDraw.Draw(image)
        if kind!="white":
            edge=int(h*.81)
            draw.rectangle((0,0,w-1,edge-1),fill="#b4c8d8")
            if kind=="shapes":
                draw.rounded_rectangle((55,150,140,186),6,fill="white")
                draw.rounded_rectangle((w-150,250,w-20,289),6,fill="#ffeb37")
                draw.text((60,159),"alpha",fill="black")
                draw.text((w-144,258),"beta",fill="black")
        payload=BytesIO()
        image.save(payload,format="PNG")
        context=(self.focus.window,hashlib.sha256((self.focus.title+"\n").encode()).hexdigest(),0,0,w,h)
        return payload.getvalue(),(0,0,w,h),context

    def path(self,before,after,*,initial="blue",later="shapes",changed=True,foreign=False,delay=False):
        hybrid=Mock()
        active=[before]
        def geometry(_):
            w,h=active[0];return 0,0,w,h
        def window_geometry(_):
            w,h=active[0];return {"width":w,"height":h}
        hybrid.desktop.window_geometry.side_effect=window_geometry
        initial_frame=self.frame(before,initial)
        post=self.frame(after,later)
        if foreign:
            post=(post[0],post[1],(18,*post[2][1:]))
        frames=[initial_frame]+([self.frame(after,"blue")] if delay else [])+[post]*4
        hybrid.desktop.capture_foreground_png.side_effect=frames
        mode="maximized" if before==self.full else "normal"
        expected="normal" if mode=="maximized" else "maximized"
        def invoke(auth,action=None,*,expected):
            self.assertEqual(expected,service.window_maximize.Window(17,51,"start",self.focus.title))
            if action is None:
                return {"state":"observed","mode":mode,"geometry":{"after":list(before)}}
            self.assertEqual(action,"restore" if mode=="maximized" else "maximize")
            if changed:
                active[0]=after
            return {"state":"changed" if changed else "unchanged","mode":("normal" if action=="restore" else "maximized"),
                    "geometry":{"before":list(before),"after":list(active[0])}}
        with patch.object(service,"desktop_transaction",return_value=nullcontext()), \
             patch.object(service,"_geometry",side_effect=geometry), \
             patch.object(service.window_maximize,"display_mode",side_effect=invoke) as display, \
             patch.object(service,"_native_text") as native,patch.object(service,"_ocr_text") as ocr, \
             patch.object(service.time,"sleep"),patch("sys.stdout",new_callable=StringIO) as log:
            receipt=service.redraw_after_open(hybrid,self.focus,self.auth)
            native.assert_not_called();ocr.assert_not_called()
            self.assertNotIn(self.focus.title,log.getvalue())
            self.assertNotIn("alpha",log.getvalue())
            self.assertNotIn("beta",log.getvalue())
            self.assertEqual(display.call_count,0 if initial=="shapes" else 2)
            self.assertTrue(all(not any(a in str(c) for a in ("paste","press","scroll","click")) for c in hybrid.mock_calls))
        return receipt,hybrid

    def test_normal_blue_to_painted_maximum_after_actual_resize(self):
        # 목적/방법: 실제 크기 전환 후 두 번 일치한 새 말풍선 윤곽을 확인.
        result,h=self.path(self.normal,self.full,delay=True)
        self.assertTrue(result["resize_confirmed"])
        self.assertEqual((result["before_surface"],result["reason"],result["count"]),("flat_blue","detected_shapes",2))
        self.assertEqual((result["before"],result["after"]),(list(self.normal),list(self.full)))
        self.assertEqual(h.desktop.capture_foreground_png.call_count,4)

    def test_fitted_native_covering_room_repaints_at_verified_normal_size(self):
        from app.desktop import window_maximize as wm
        hybrid=Mock()
        near=wm.Geometry((0,0,1280,800),(0,0,1264,784),(1264,784),(0,0))
        normal=wm.Geometry(near.area,(0,0,853,600),(853,600),(0,0))
        active=[near]
        expected=wm.Window(17,51,"start",self.focus.title)
        def geometry(_):
            return (0,0,*active[0].client_size)
        def size(_):
            w,h=active[0].client_size
            return {"width":w,"height":h}
        hybrid.desktop.window_geometry.side_effect=size
        hybrid.desktop.capture_foreground_png.side_effect=[
            self.frame(near.client_size,"blue"),self.frame(normal.client_size,"shapes"),
            self.frame(normal.client_size,"shapes")]
        def dispatch(target,action,approve):
            self.assertEqual((target,action),(expected,"restore"))
            approve()
            active[0]=normal
            return True
        with patch.object(service,"desktop_transaction",return_value=nullcontext()), \
             patch.object(service,"_geometry",side_effect=geometry), \
             patch.object(wm,"desktop_transaction",return_value=nullcontext()), \
             patch.object(wm,"foreground_kakao",return_value=expected), \
             patch.object(wm,"_safe_geometry",side_effect=lambda _:active[0]), \
             patch.object(wm,"_window_axes",return_value=frozenset()), \
             patch.object(wm,"_native_window",side_effect=lambda target,action:
                          b"covering" if active[0]==near else b"normal"), \
             patch.object(wm,"_exact_native_mode",side_effect=dispatch) as mutate, \
             patch.object(wm,"_run") as x11,patch.object(service.time,"sleep"):
            result=service.redraw_after_open(hybrid,self.focus,self.auth)
        self.assertEqual((result["resize_confirmed"],result["before_surface"],result["reason"],result["count"]),
                         (True,"flat_blue","detected_shapes",2))
        self.assertEqual((result["before"],result["after"]),([1264,784],[853,600]))
        mutate.assert_called_once()
        x11.assert_not_called()

    def test_already_maximized_must_restore_and_not_repeat(self):
        result,_=self.path(self.full,self.normal)
        self.assertTrue(result["resize_confirmed"])
        self.assertEqual(result["reason"],"detected_shapes")
        self.assertEqual(result["after"],list(self.normal))

    def test_already_painted_open_does_not_resize(self):
        result,_=self.path(self.normal,self.full,initial="shapes")
        self.assertEqual((result["before_surface"],result["reason"]),("detected_shapes","detected_shapes"))
        self.assertFalse(result["resize_confirmed"])
        self.assertEqual(result["after"],list(self.normal))

    def test_resize_alone_is_not_render_success(self):
        result,_=self.path(self.normal,self.full,later="blue")
        self.assertTrue(result["resize_confirmed"])
        self.assertEqual((result["reason"],result["count"]),("flat_blue",0))

    def test_mode_or_other_window_failure_stops_without_extra_resize(self):
        result,hybrid=self.path(self.normal,self.full,changed=False)
        self.assertFalse(result["resize_confirmed"])
        self.assertEqual(result["reason"],"render_resize_unconfirmed")
        self.assertEqual(hybrid.desktop.capture_foreground_png.call_count,1)
        result,hybrid=self.path(self.normal,self.full,foreign=True)
        self.assertTrue(result["resize_confirmed"])
        self.assertEqual(result["reason"],"render_window_changed")
        self.assertEqual(hybrid.desktop.capture_foreground_png.call_count,2)

    def test_unverified_initial_window_never_resizes(self):
        hybrid=Mock()
        hybrid._guard_room.side_effect=NamedChatError("hybrid_window_unverified")
        with patch.object(service,"desktop_transaction",return_value=nullcontext()),\
             patch.object(service.window_maximize,"display_mode") as mode:
            result=service.redraw_after_open(hybrid,self.focus,self.auth)
        mode.assert_not_called()
        self.assertFalse(result["resize_confirmed"])
