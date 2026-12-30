"""Post-open repaint checks with synthetic frames; no chat contents or send."""
from contextlib import nullcontext
from collections import OrderedDict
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

    def setUp(self):
        # Synthetic frames must never interrogate a real X11/native window.
        self.late=self.enterContext(patch.object(service,"_late_render_target",return_value=None))
        self.fence=self.enterContext(patch.object(service,"_RENDER_MODE_FENCE",OrderedDict()))

    def frame(self,size,kind="blue"):
        w,h=size
        image=Image.new("RGB",size,"white")
        draw=ImageDraw.Draw(image)
        if kind!="white":
            edge=h if kind=="boundary" else int(h*.81)
            draw.rectangle((0,0,w-1,edge-1),fill="#b4c8d8")
            if kind=="clipped":
                draw.rectangle((w//3,45,w-20,220),fill="#ffeb37")
            if kind=="shapes":
                draw.rounded_rectangle((55,150,140,186),6,fill="white")
                draw.rounded_rectangle((w-150,250,w-20,289),6,fill="#ffeb37")
                draw.text((60,159),"alpha",fill="black")
                draw.text((w-144,258),"beta",fill="black")
        payload=BytesIO()
        image.save(payload,format="PNG")
        context=(self.focus.window,hashlib.sha256((self.focus.title+"\n").encode()).hexdigest(),0,0,w,h)
        return payload.getvalue(),(0,0,w,h),context

    def path(self,before,after,*,initial="blue",later="shapes",changed=True,foreign=False,delay=False,late_delay=False,late_hwnd_change=False,late_unverified=False):
        self.fence.clear()  # independent scenario, not a repeated request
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
        frames=[initial_frame]+([self.frame(after,"blue")]*4 if late_delay else [self.frame(after,"blue")] if delay else [])+[post]*(8 if before==self.full else 4)
        hybrid.desktop.capture_foreground_png.side_effect=frames
        mode="maximized" if before==self.full else "normal"
        expected="normal" if mode=="maximized" else "maximized"
        # Passive extended restore must retain the original exact native
        # incarnation, not merely a same-title X11 root.
        from app.desktop.window_switch import Target, Native
        self.late.side_effect=(lambda *_: Target("room",self.focus,Native(1818 if late_hwnd_change and active[0]==after else 1717,
            208,"123456",(0,0,*active[0]),True),(0,0,*active[0]))) if before==self.full and not late_unverified else None
        def invoke(auth,action=None,*,expected,verify_render_resize=False):
            self.assertEqual(expected,service.window_maximize.Window(17,51,"start",self.focus.title))
            if action is None:
                self.assertFalse(verify_render_resize)
                return {"state":"observed","mode":mode,"geometry":{"after":list(before)}}
            self.assertEqual(action,"restore" if mode=="maximized" else "maximize")
            self.assertEqual(verify_render_resize,action=="maximize")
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

    def test_native_maximize_blocked_but_exact_changed_normal_room_can_repaint(self):
        from app.desktop import window_maximize as wm
        from app.desktop.window_switch import Target,Native
        before=(853,600);after=(861,634);area=(0,0,1280,800)
        native=Native(1717,208,"123456",(0,0,*after),True)
        witnessed=wm._RenderResizeWitness(Target("room",self.focus,native,(0,0,*after)),
                  wm.Geometry(area,(0,0,*after),after,(0,0)))
        for variant in ("painted","blue","wrong_owner","unverified","mode_conflict","no_material_change","geometry_changed"):
            with self.subTest(variant=variant):
                self.fence.clear()
                hybrid=Mock();active=[before]
                hybrid.desktop.window_geometry.side_effect=lambda _:{
                    "width":active[0][0],"height":active[0][1]}
                later="blue" if variant=="blue" else "shapes"
                hybrid.desktop.capture_foreground_png.side_effect=[self.frame(before,"blue")]+[self.frame(after,later)]*4
                def mode(auth,action=None,*,expected,verify_render_resize=False):
                    if action is None:
                        self.assertFalse(verify_render_resize)
                        return {"state":"observed","mode":"normal","geometry":{"after":list(before)}}
                    self.assertEqual(action,"maximize");self.assertTrue(verify_render_resize)
                    active[0]=after if variant!="no_material_change" else before
                    if variant=="geometry_changed":active[0]=(862,634)
                    return {"state":"blocked","mode":"partial" if variant=="mode_conflict" else "normal",
                       "reason":"window_maximize_not_applied","stage":"native_maximize",
                       "geometry":{"before":list(before),"after":list(before if variant=="no_material_change" else after)},
                       "render_resize_verified":variant!="unverified","_render_resize_witness":witnessed}
                identity=(True,True,False) if variant=="wrong_owner" else None
                guard=Mock(side_effect=identity,return_value=True)
                with patch.object(service,"desktop_transaction",return_value=nullcontext()), \
                     patch.object(service,"_geometry",side_effect=lambda _:(0,0,*active[0])), \
                     patch.object(wm,"display_mode",side_effect=mode) as change, \
                     patch.object(wm,"_render_resize_current",guard), \
                     patch.object(service.time,"sleep"),patch.object(service,"_native_text") as read:
                    result=service.redraw_after_open(hybrid,self.focus,self.auth)
                self.assertEqual(change.call_count,2)
                read.assert_not_called()
                if variant=="painted":
                    self.assertEqual((result["resize_confirmed"],result["requested_mode_confirmed"],
                                      result["resize_observation"],result["reason"],result["count"]),
                        (True,False,"same_room_changed_normal","detected_shapes",2))
                    self.assertEqual(hybrid.desktop.capture_foreground_png.call_count,3)
                else:
                    self.assertNotEqual(result["reason"],"detected_shapes")
                    if variant=="blue":
                        self.assertEqual(result["count"],0)
                        self.assertFalse(result["requested_mode_confirmed"])
                    if variant in {"unverified","mode_conflict","no_material_change"}:
                        self.assertFalse(result["resize_confirmed"])
                        self.assertEqual(hybrid.desktop.capture_foreground_png.call_count,1)

    def test_unconfirmed_maximize_late_same_window_paint_does_not_claim_resize(self):
        from app.desktop.window_switch import Target,Native
        before=(885,736);after=(893,770)
        for variant in ("painted","same_size_painted","blue","one_frame","foreign_hwnd","wrong_geometry","moving_root",
                        "unknown_before","partial_mode","other_reason","boundary_painted","boundary_same_size",
                        "boundary_clipped","boundary_unpainted","boundary_foreign_start","boundary_lost_foreground"):
            with self.subTest(variant=variant):
                self.fence.clear()
                hybrid=Mock();active=[before]
                target_after=before if variant in {"same_size_painted","boundary_same_size"} else after
                stable=[self.frame(target_after,"shapes")]*4
                if variant=="boundary_clipped":stable=[self.frame(target_after,"clipped")]*4
                if variant=="boundary_unpainted":stable=[self.frame(target_after,"boundary")]*4
                if variant=="blue":stable=[self.frame(target_after,"blue")]*4
                if variant=="one_frame":stable=[self.frame(target_after,"shapes"),self.frame(target_after,"blue"),self.frame(target_after,"shapes"),self.frame(target_after,"blue")]
                hybrid.desktop.window_geometry.side_effect=lambda _:{"width":active[0][0],"height":active[0][1]}
                initial="boundary" if variant.startswith("boundary_") else "blue"
                hybrid.desktop.capture_foreground_png.side_effect=[self.frame(before,initial)]+stable
                def mode(auth,action=None,*,expected,verify_render_resize=False):
                    if action is None:
                        return {"state":"observed","mode":"normal","geometry":{"after":list(before)}}
                    self.assertEqual(action,"maximize")
                    active[0]=target_after
                    return {"state":"blocked","mode":"partial" if variant=="partial_mode" else "normal",
                        "stage":"native_maximize","reason":"window_geometry_unverified" if variant=="other_reason" else "window_native_action_unconfirmed",
                        "geometry":{"before":list(before),"after":list(target_after)}}
                calls=[0]
                def late(*_):
                    calls[0]+=1
                    if variant=="unknown_before" and calls[0]==1:return None
                    hwnd=1818 if variant=="foreign_hwnd" and calls[0]>1 or variant=="moving_root" and calls[0]>2 else 1717
                    rect=(0,0,*active[0])
                    if variant=="wrong_geometry" and calls[0]>1:rect=(0,0,892,770)
                    process_start="123457" if variant=="boundary_foreign_start" and calls[0]>1 else "123456"
                    foreground=not (variant=="boundary_lost_foreground" and calls[0]>1)
                    return Target("room",self.focus,Native(hwnd,208,process_start,rect,foreground),rect)
                self.late.side_effect=late
                with (patch.object(service,"desktop_transaction",return_value=nullcontext()),
                      patch.object(service,"_geometry",side_effect=lambda _:(0,0,*active[0])),
                      patch.object(service.window_maximize,"display_mode",side_effect=mode) as display,
                      patch.object(service.time,"sleep"),patch.object(service,"_native_text") as native,
                      patch.object(service,"_ocr_text") as ocr):
                    receipt=service.redraw_after_open(hybrid,self.focus,self.auth)
                display.assert_called();self.assertEqual(display.call_count,2)
                native.assert_not_called();ocr.assert_not_called()
                self.assertFalse(receipt["resize_confirmed"])
                if variant.startswith("boundary_"):
                    self.assertEqual(receipt["before_surface"],"boundary_unverified")
                if variant in {"painted","same_size_painted","boundary_painted"}:
                    self.assertEqual(receipt["reason"],"detected_shapes")
                    self.assertTrue(receipt["paint_after_unconfirmed_resize"])
                    self.assertFalse(receipt["requested_mode_confirmed"])
                    self.assertEqual(receipt["after"],list(target_after))
                else:
                    self.assertNotEqual(receipt["reason"],"detected_shapes")
                    self.assertNotIn("paint_after_unconfirmed_resize",receipt)
                self.assertTrue(all(not any(a in str(c) for a in ("paste","press","scroll","click")) for c in hybrid.mock_calls))
        self.late.side_effect=None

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

    def test_confirmed_restore_late_passive_frames_never_send_additional_mode(self):
        receipt,hybrid=self.path(self.full,self.normal,late_delay=True)
        self.assertTrue(receipt["resize_confirmed"])
        self.assertTrue(receipt["requested_mode_confirmed"])
        self.assertEqual(receipt["late_passive_frames"],2)
        self.assertEqual(receipt["reason"],"detected_shapes")
        self.assertEqual(hybrid.desktop.capture_foreground_png.call_count,7)
        # Even eight stable blue frames are not a successful room read.
        receipt,hybrid=self.path(self.full,self.normal,later="blue")
        self.assertEqual(receipt["reason"],"flat_blue")
        self.assertEqual(receipt["count"],0)
        self.assertEqual(receipt["late_passive_frames"],4)
        self.assertEqual(hybrid.desktop.capture_foreground_png.call_count,9)
        # A later frame belongs to a different root: discard it, no retry.
        receipt,hybrid=self.path(self.full,self.normal,late_delay=True,foreign=True)
        self.assertEqual(receipt["reason"],"render_window_changed")
        self.assertEqual(receipt["count"],0)
        receipt,hybrid=self.path(self.full,self.normal,late_delay=True,late_hwnd_change=True)
        self.assertEqual(receipt["reason"],"render_window_changed")
        self.assertEqual(hybrid.desktop.capture_foreground_png.call_count,5)
        receipt,hybrid=self.path(self.full,self.normal,late_delay=True,late_unverified=True)
        self.assertEqual(receipt["reason"],"flat_blue")
        self.assertNotIn("late_passive_frames",receipt)
        self.assertEqual(hybrid.desktop.capture_foreground_png.call_count,5)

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

    def test_unconfirmed_native_maximize_cannot_drift_again_on_subsequent_explicit_open(self):
        from app.desktop import window_maximize as wm
        from app.desktop.window_switch import Target,Native
        active=[(853,600)];hwnd=[1717];painted=[False];mutations=[]
        area=(0,0,1280,800)
        hybrid=Mock()
        hybrid.desktop.window_geometry.side_effect=lambda _:{
            "width":active[0][0],"height":active[0][1]}
        hybrid.desktop.capture_foreground_png.side_effect=lambda **_:self.frame(active[0],"shapes" if painted[0] else "blue")
        def target(*_):
            rect=(0,0,*active[0])
            return Target("room",self.focus,Native(hwnd[0],208,"123456",rect,True),rect)
        self.late.side_effect=target
        def mode(auth,action=None,*,expected,verify_render_resize=False):
            if action is None:
                return {"state":"observed","mode":"normal","geometry":{"after":list(active[0])}}
            self.assertEqual(action,"maximize")
            before=active[0];mutations.append(before)
            # Reproduce decoration extents accidentally added to the normal
            # rectangle, even though the requested mode never applied.
            active[0]=(before[0]+8,before[1]+34)
            proof=wm._RenderResizeWitness(target(),wm.Geometry(area,(0,0,*active[0]),active[0],(0,0)))
            return {"state":"blocked","mode":"normal","reason":"window_maximize_not_applied",
                    "stage":"native_maximize","geometry":{"before":list(before),"after":list(active[0])},
                    "render_resize_verified":True,"_render_resize_witness":proof}
        with (patch.object(service,"desktop_transaction",return_value=nullcontext()),
              patch.object(service,"_geometry",side_effect=lambda _:(0,0,*active[0])),
              patch.object(wm,"display_mode",side_effect=mode),
              patch.object(wm,"_render_resize_current",return_value=True),
              patch.object(service.time,"sleep")):
            first=service.redraw_after_open(hybrid,self.focus,self.auth)
            self.assertFalse(first["requested_mode_confirmed"])
            self.assertEqual(active[0],(861,634))
            for _ in range(3):
                repeated=service.redraw_after_open(hybrid,self.focus,self.auth)
                self.assertTrue(repeated["resize_suppressed"])
                self.assertFalse(repeated["resize_confirmed"])
                self.assertEqual(active[0],(861,634))
            # If the same room actually paints, the fence is not a reason
            # to reject current positive rendered content.
            painted[0]=True
            self.assertEqual(service.redraw_after_open(hybrid,self.focus,self.auth)["reason"],"detected_shapes")
            self.assertEqual(mutations,[(853,600)])
            # A positively different native HWND incarnation is independent.
            painted[0]=False;hwnd[0]=1818
            fresh=service.redraw_after_open(hybrid,self.focus,self.auth)
            self.assertFalse(fresh["requested_mode_confirmed"])
            self.assertEqual(mutations,[(853,600),(861,634)])
