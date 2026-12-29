"""Typed native window-mode ACK plus independent X11 geometry/state confirmation."""
from contextlib import nullcontext
import unittest
from unittest.mock import ANY, Mock, call, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import main
from app.desktop import window_maximize as wm, window_switch as ws, native_control
from app.handler import app_account
from app.handler.internal_draft import Focus
from app.handler.named_chat import NamedChatError
from app.desktop.window_maximize import _maximized as parse_state


class MaximizeTests(unittest.TestCase):
    def setUp(self):
        self.target=wm.Window(17,62,"start","카카오톡")
        self.scope=self.enterContext(patch.object(wm,"desktop_transaction",return_value=nullcontext()))
        self.target_probe=self.enterContext(patch.object(wm,"foreground_kakao",return_value=self.target))
        self.run=self.enterContext(patch.object(wm,"_run",return_value=b""))
        self.state=self.enterContext(patch.object(wm,"_maximized",side_effect=[False,True]))
        self.authorize=Mock()
        self.exact=self.enterContext(patch.object(wm,"_exact_native_mode",return_value=True))

    def test_visible_x11_but_clipped_full_width_wine_room_restores_once(self):
        area=(0,0,1280,800)
        full=wm.Geometry(area,area,(1280,800),(0,0))
        normal=wm.Geometry(area,(213,100,1066,700),(853,600),(213,100))
        change={"state":"changed","mode":"normal","geometry":{"after":[853,600]}}
        with patch.object(wm,"_safe_geometry",side_effect=[full,normal]), \
             patch.object(wm,"display_mode",return_value=change) as mode:
            got=wm.fit_review_window(self.authorize,self.target,area,native_rect=(0,0,1288,834))
        self.assertEqual(got,(213,100,853,600))
        mode.assert_called_once_with(self.authorize,"restore",expected=self.target,expected_geometry=full)

    def test_visible_matching_full_or_decorated_normal_room_does_not_resize(self):
        area=(0,0,1280,800)
        for rect,native in [(area,area),((213,100,853,600),(213,100,861,634))]:
            geom=wm.Geometry(area,(0,0,*rect[2:]),rect[2:],rect[:2])
            with patch.object(wm,"_safe_geometry",return_value=geom),patch.object(wm,"display_mode") as mode:
                self.assertEqual(wm.fit_review_window(self.authorize,self.target,rect,native_rect=native),rect)
                mode.assert_not_called()

    def test_alternate_mode_requires_verified_size_change(self):
        # 목적/방법: 최대화·복원 응답만으로 성공 처리하지 않고 실제 크기 변화와
        # 같은 exact target을 요구한다. 부분 최대화 상태에서는 실행하지 않는다.
        for old,new,action in (("normal","maximized","maximize"),("maximized","normal","restore")):
            for actual_change in (True,False):
                result={"mode":new,"state":"changed","geometry":{
                    "before":[400,640],"after":[1280,800] if actual_change else [400,640]}}
                with patch.object(wm,"display_mode",side_effect=[{"mode":old},result]) as mode:
                    self.assertEqual(wm.alternate_verified_mode(self.authorize,self.target),actual_change)
                self.assertEqual(mode.call_args_list,[call(self.authorize,expected=self.target),
                    call(self.authorize,action,expected=self.target)])
        with patch.object(wm,"display_mode",return_value={"mode":"partial"}) as mode:
            self.assertFalse(wm.alternate_verified_mode(self.authorize,self.target))
        mode.assert_called_once_with(self.authorize,expected=self.target)

    def test_maximize_updates_both_axes_with_no_input(self):
        # 목적/방법: 창 ID만 지정하고 키·마우스·메시지 조작 없이 수직·수평 최대화를 검증한다.
        self.assertEqual(wm.maximize(self.authorize),{"state":"maximized"})
        self.exact.assert_called_once_with(self.target,"maximize",self.authorize)
        self.run.assert_not_called()
        self.assertEqual(self.state.call_args_list,[call(17),call(17)])

    def test_verified_already_maximized_is_not_toggled(self):
        # 목적/방법: 이미 최대화된 창은 다시 눌러도 복원되지 않는다.
        self.state.side_effect=None
        self.state.return_value=True
        self.assertEqual(wm.maximize(self.authorize),{"state":"already_maximized"})
        self.run.assert_not_called()
        self.exact.assert_not_called()

    def test_chat_ticket_for_other_window_cannot_resize_active_window(self):
        # 목적/방법: 이전에 연 채팅창과 다른 창이 앞에 있으면 아무 창도 바꾸지 않는다.
        focus=Mock(window=18,pid=62,process_start="start",title="대상")
        with self.assertRaisesRegex(NamedChatError,"maximize_target_changed"):
            wm.maximize(self.authorize,expected=focus)
        self.run.assert_not_called()
        self.exact.assert_not_called()

    def test_focus_change_before_dispatch_stops(self):
        # 목적/방법: 상태 조회 중 창이 바뀌면 최대화 명령을 전송하지 않는다.
        self.target_probe.side_effect=[self.target,wm.Window(18,62,"start","다른 창")]
        with self.assertRaisesRegex(NamedChatError,"maximize_target_changed"):
            wm.maximize(self.authorize)
        self.run.assert_not_called()
        self.exact.assert_not_called()

    def test_xprop_requires_both_exact_atoms(self):
        # 목적/방법: 한 방향만 최대화 또는 접두어만 같은 값은 성공으로 보지 않는다.
        self.run.return_value=b"_NET_WM_STATE = _NET_WM_STATE_MAXIMIZED_VERT, _NET_WM_STATE_MAXIMIZED_HORZ_OTHER"
        self.assertFalse(parse_state(17))
        self.run.return_value=b"_NET_WM_STATE = _NET_WM_STATE_MAXIMIZED_VERT, _NET_WM_STATE_MAXIMIZED_HORZ"
        self.assertTrue(parse_state(17))

    def test_absent_xprop_atom_accepts_spacing_without_accepting_other_fields(self):
        for raw in (b"_NET_WM_STATE:  not found.",b"_NET_WM_STATE: no   such atom on any window."):
            self.run.return_value=raw
            self.assertEqual(wm._window_atoms(17),frozenset())
        self.run.return_value=b"_NET_WM_DESKTOP: not found."
        with self.assertRaisesRegex(NamedChatError,"window_state_unverified"):
            wm._window_atoms(17)

    def test_native_probe_separates_cover_from_zoom(self):
        for receipt,expected in ((b"covering",False),(b"normal",False),(b"zoomed",True),
                                 (b"maximized",None),(b"other",None)):
            with self.subTest(receipt=receipt),patch.object(wm,"_native_window",return_value=receipt):
                self.assertIs(wm._native_zoomed(self.target),expected)

    def test_public_maximize_actions_require_viewer_and_bind_chat(self):
        # 목적/방법: 인증되지 않은 요청과 다른 단계의 데이터로는 앱을 조작할 수 없다.
        client=TestClient(main.app)
        auth={"Authorization":"Bearer fixture"}
        focus=Mock()
        def verify(token):
            if token!=auth["Authorization"]:
                raise HTTPException(401)
        with patch.object(main,"authorize_viewer_session",side_effect=verify), \
             patch.object(main._chat_steps,"read_context",return_value=("대상",focus)) as opened, \
             patch.object(main.window_maximize,"maximize",return_value={"state":"maximized"}) as resize:
            toolbar="/v1/desktop/chat-send/maximize-active"
            step="/v1/desktop/chat-send/step"
            self.assertEqual(client.post(toolbar).status_code,401)
            self.assertEqual(client.post(step,json={"action":"maximize","ticket":"opened-ticket-fixture"},headers=auth).status_code,200)
            opened.assert_called_once()
            self.assertIs(resize.call_args.kwargs["expected"],focus)
            self.assertEqual(client.post(step,json={"action":"maximize","ticket":"opened-ticket-fixture","text":"not allowed"},headers=auth).status_code,422)
            self.assertEqual(resize.call_count,1)


class DisplayModeTests(unittest.TestCase):
    def setUp(self):
        self.target = wm.Window(17, 62, "start", "카카오톡")
        self.auth = Mock()
        self.enterContext(patch.object(wm, "desktop_transaction", return_value=nullcontext()))
        self.active = self.enterContext(patch.object(wm, "foreground_kakao", return_value=self.target))
        self.run = self.enterContext(patch.object(wm, "_run"))
        self.axes = self.enterContext(patch.object(wm, "_window_axes"))
        self.geometry = self.enterContext(patch.object(wm, "_covers_workarea", return_value=None))
        self.full=wm.Geometry((0,0,1280,800),(0,0,1280,800),(1280,800))
        self.normal=wm.Geometry(self.full.area,(100,100,604,724),(500,600))
        self.partial=wm.Geometry(self.full.area,(0,100,1280,724),(1280,600))
        self.native = self.enterContext(patch.object(wm, "_measure_geometry", return_value=self.normal))
        self.atoms = self.enterContext(patch.object(wm, "_window_atoms", return_value=frozenset()))
        self.native_zoom = self.enterContext(patch.object(wm, "_native_zoomed", return_value=None))
        self.enterContext(patch.object(wm, "_native_window", return_value=b""))
        self.enterContext(patch.object(wm.time, "sleep"))
        self.exact=self.enterContext(patch.object(wm,"_exact_native_mode",side_effect=self.dispatch_mode))

    def dispatch_mode(self,target,action,approve):
        self.assertEqual(target,self.target)
        self.assertIn(action,("restore","maximize"))
        self.assertTrue(callable(approve))
        before=self.auth.call_count
        approve()
        self.assertGreater(self.auth.call_count,before)
        self.assertEqual(wm.foreground_kakao(),target)
        return True

    def apply_mode(self,target,action,approve,geometry,*,axes=None,zoomed=None):
        self.dispatch_mode(target,action,approve)
        self.native.return_value=geometry
        if axes is not None:self.axes.return_value=axes
        if zoomed is not None:self.native_zoom.return_value=zoomed
        return True


    def test_observation_and_existing_desired_state_do_not_resize(self):
        self.native.return_value=self.full
        self.axes.return_value=frozenset({"vert","horz"})
        observed=wm.display_mode(self.auth)
        self.assertEqual((observed["state"],observed["mode"]),("observed","maximized"))
        self.assertEqual(observed["geometry"],{"before":[1280,800],"after":[1280,800],"workarea":[1280,800]})
        self.assertEqual(wm.display_mode(self.auth,"maximize")["state"],"unchanged")
        self.native.return_value=self.normal
        self.axes.return_value=frozenset()
        self.assertEqual(wm.display_mode(self.auth,"restore")["state"],"unchanged")
        self.run.assert_not_called()
        self.exact.assert_not_called()

    def test_restore_checks_both_axes_and_stays_blocked_if_native_ignores_request(self):
        self.native.return_value=self.full
        self.axes.return_value=frozenset({"vert","horz"})
        self.atoms.return_value=frozenset({"_NET_WM_STATE_MAXIMIZED_VERT","_NET_WM_STATE_MAXIMIZED_HORZ"})
        result=wm.display_mode(self.auth,"restore")
        self.assertEqual((result["state"],result["mode"],result["reason"]),
                         ("blocked","maximized","window_restore_not_applied"))
        self.exact.assert_called_once_with(self.target,"restore",ANY)
        self.run.assert_not_called()

    def test_maximize_partial_state_is_not_success_then_restore_clears_it(self):
        self.native.return_value=self.partial
        self.axes.return_value=frozenset({"vert"})
        result=wm.display_mode(self.auth,"maximize")
        self.assertEqual((result["state"],result["mode"],result["reason"]),
                         ("blocked","partial","window_maximize_not_applied"))
        self.exact.side_effect=lambda t,a,p:self.apply_mode(t,a,p,self.normal,axes=frozenset())
        result=wm.display_mode(self.auth,"restore")
        self.assertEqual((result["state"],result["mode"]),("changed","normal"))
        self.assertEqual(self.exact.call_args_list,[call(self.target,"maximize",ANY),call(self.target,"restore",ANY)])
        self.run.assert_not_called()

    def test_private_render_observation_normal_size_change_does_not_claim_maximized(self):
        # Live room B: exact native maximize ACK, but Openbox settles normal
        # at 861x634 instead of 853x600. Geometry and identity alone only
        # permit a subsequent read-only paint check, not maximize success.
        self.target=wm.Window(17,62,"start","synthetic room");self.active.return_value=self.target
        focus=Focus(17,17,self.target.title,62,"start")
        before=wm.Geometry(self.full.area,(213,100,1066,700),(853,600),(213,100))
        after=wm.Geometry(self.full.area,(0,0,861,634),(861,634),(0,0))
        native_before=ws.Native(101,32,"123456",(213,100,861,634),True)
        native_after=ws.Native(101,32,"123456",(0,0,861,634),True)
        bound=ws.Target("room",focus,native_before,before.client_origin+before.client_size)
        self.axes.return_value=frozenset()
        self.native_zoom.return_value=False
        def dispatch(target,action,approve):
            self.dispatch_mode(target,action,approve)
            self.native.return_value=after
            return bound
        self.exact.side_effect=dispatch
        for enabled in (False,True):
            self.native.return_value=before
            with patch.object(wm,"_native_position",return_value="normal"), \
                 patch.object(ws,"_native_probe",return_value=native_after) as probe, \
                 patch.object(ws,"_x11_foreground",return_value=17), \
                 patch.object(app_account,"_installed_main_mapping",return_value=True):
                result=wm.display_mode(self.auth,"maximize",verify_render_resize=enabled)
            self.assertEqual((result["state"],result["mode"],result["reason"]),
                             ("blocked","normal","window_maximize_not_applied"))
            self.assertEqual(result["geometry"]["before"],[853,600])
            self.assertEqual(result["geometry"]["after"],[861,634])
            if enabled:
                self.assertTrue(result["render_resize_verified"])
                self.assertIsInstance(result["_render_resize_witness"],wm._RenderResizeWitness)
                self.assertEqual(result["_render_resize_witness"].target.native,native_after)
                self.assertGreaterEqual(probe.call_count,3)
            else:
                self.assertNotIn("render_resize_verified",result)
                self.assertNotIn("_render_resize_witness",result)
                probe.assert_not_called()
        self.assertEqual(self.exact.call_count,2)  # one per independent invocation
        self.run.assert_not_called()

    def test_private_render_observation_rejects_wrong_identity_and_unsettled_geometry(self):
        self.target=wm.Window(17,62,"start","synthetic room");self.active.return_value=self.target
        focus=Focus(17,17,self.target.title,62,"start")
        before=wm.Geometry(self.full.area,(213,100,1066,700),(853,600),(213,100))
        after=wm.Geometry(self.full.area,(0,0,861,634),(861,634),(0,0))
        original=ws.Native(101,32,"123456",(213,100,861,634),True)
        actual=ws.Native(101,32,"123456",(0,0,861,634),True)
        bound=ws.Target("room",focus,original,before.client_origin+before.client_size)
        self.native.return_value=after
        for changed in (ws.Native(102,32,"123456",actual.rect,True),
                        ws.Native(101,99,"123456",actual.rect,True),
                        ws.Native(101,32,"654321",actual.rect,True),
                        ws.Native(101,32,"123456",actual.rect,False),
                        ws.Native(101,32,"123456",(300,0,861,634),True)):
            with patch.object(wm,"_native_position",return_value="normal"), \
                 patch.object(ws,"_native_probe",return_value=changed), \
                 patch.object(ws,"_x11_foreground",return_value=17), \
                 patch.object(app_account,"_installed_main_mapping",return_value=True):
                self.assertIsNone(wm._normal_render_resize_witness(self.target,before,after,bound,self.auth))
        for invalid in (before,
                        wm.Geometry(before.area,(0,0,860,607),(860,607),(0,0)),
                        wm.Geometry(before.area,(500,200,1361,834),(861,634),(500,200)),
                        self.full):
            with patch.object(ws,"_native_probe") as probe:
                self.assertIsNone(wm._normal_render_resize_witness(self.target,before,invalid,bound,self.auth))
                probe.assert_not_called()
        with patch.object(wm,"_native_position",return_value="normal"), \
             patch.object(ws,"_native_probe",return_value=actual), \
             patch.object(ws,"_x11_foreground",return_value=99), \
             patch.object(app_account,"_installed_main_mapping",return_value=True):
            self.assertIsNone(wm._normal_render_resize_witness(self.target,before,after,bound,self.auth))

    def test_focus_change_does_not_resize_new_window(self):
        self.active.side_effect = [self.target, self.target, self.target, wm.Window(18,62,"start","다른 창")]
        self.axes.return_value = frozenset()
        with self.assertRaisesRegex(NamedChatError,"maximize_target_changed"):
            wm.display_mode(self.auth,"maximize")
        self.run.assert_not_called()
        self.exact.assert_not_called()

    def test_geometry_only_restore_reduces_real_size_and_keeps_prior_bounds(self):
        # Verified native restore can shrink an atom-less full-size client; no
        # X11 geometry fallback or inferred restore from position alone.
        self.enterContext(patch.object(wm,"_RESTORE_BOUNDS",wm.OrderedDict({self.target:self.normal})))
        self.axes.return_value=frozenset()
        self.native.return_value=self.full
        self.exact.side_effect=lambda t,a,p:self.apply_mode(t,a,p,self.normal)
        result=wm.display_mode(self.auth,"restore")
        self.assertEqual((result["state"],result["mode"],result["stage"]),("changed","normal","native_restore"))
        self.assertEqual(result["geometry"]["after"],[500,600])
        self.assertEqual(wm._RESTORE_BOUNDS[self.target],self.normal)
        self.exact.assert_called_once_with(self.target,"restore",ANY)
        self.run.assert_not_called()

    def test_live_fitted_covering_frame_restores_instead_of_rejected_maximize(self):
        # 실제 1264×784 @8,8 / 1280×800 workarea: Python must agree with
        # native covering without misreporting IsZoomed or blindly resizing.
        near=wm.Geometry(self.full.area,(8,8,1272,792),(1264,784),(8,8))
        restored=wm.Geometry(self.full.area,(213,100,1066,700),(853,600),(213,100))
        self.native.return_value=near
        self.axes.return_value=frozenset()
        self.native_zoom.return_value=False
        with patch.object(wm,"_native_window",side_effect=lambda target,action:
                          b"covering" if self.native.return_value==near else b"normal"):
            observed=wm.display_mode(self.auth)
            self.assertEqual((observed["state"],observed["mode"]),("observed","maximized"))
            self.assertEqual(observed["geometry"]["after"],[1264,784])
            self.assertEqual(wm.display_mode(self.auth,"maximize")["state"],"unchanged")
            self.exact.assert_not_called()
            self.exact.side_effect=lambda t,a,p:self.apply_mode(t,a,p,restored,axes=frozenset(),zoomed=False)
            result=wm.display_mode(self.auth,"restore")
        self.assertEqual((result["state"],result["mode"],result["stage"]),("changed","normal","native_restore"))
        self.assertEqual(result["geometry"]["before"],[1264,784])
        self.assertEqual(result["geometry"]["after"],[853,600])
        self.exact.assert_called_once_with(self.target,"restore",ANY)
        self.run.assert_not_called()

    def test_near_geometry_alone_does_not_prove_native_covering(self):
        near=wm.Geometry(self.full.area,(8,8,1272,792),(1264,784),(8,8))
        self.native.return_value=near
        self.axes.return_value=frozenset()
        self.native_zoom.return_value=False
        for mode in (b"normal",b"",b"invalid"):
            with self.subTest(mode=mode),patch.object(wm,"_native_window",return_value=mode):
                self.assertEqual(wm.display_mode(self.auth)["mode"],"normal")
                self.assertEqual(wm.display_mode(self.auth,"restore")["state"],"unchanged")
        # An off-area or genuinely small window cannot be admitted by a
        # contradictory native covering status.
        self.native.return_value=self.normal
        with patch.object(wm,"_native_window",return_value=b"covering"):
            self.assertEqual(wm.display_mode(self.auth)["mode"],"normal")
        self.exact.assert_not_called()

    def test_covering_restore_requires_native_normal_not_resize_only(self):
        near=wm.Geometry(self.full.area,(8,8,1272,792),(1264,784),(8,8))
        self.native.return_value=near
        self.axes.return_value=frozenset()
        self.native_zoom.return_value=False
        self.exact.side_effect=lambda t,a,p:self.apply_mode(t,a,p,self.normal)
        # The resize receipt and X11 shrink alone cannot override contrary
        # native state; no second dispatch/recovery is performed.
        with patch.object(wm,"_native_window",return_value=b"covering"):
            result=wm.display_mode(self.auth,"restore")
        self.assertEqual((result["state"],result["reason"]),("blocked","window_restore_not_applied"))
        self.exact.assert_called_once_with(self.target,"restore",ANY)
        self.run.assert_not_called()

    def test_covering_probe_detects_geometry_change_before_dispatch(self):
        near=wm.Geometry(self.full.area,(8,8,1272,792),(1264,784),(8,8))
        self.native.side_effect=[near,self.normal]
        self.axes.return_value=frozenset()
        with patch.object(wm,"_native_window",return_value=b"covering"), \
             self.assertRaisesRegex(NamedChatError,"window_geometry_changed"):
            wm.display_mode(self.auth,"restore")
        self.exact.assert_not_called()

    def test_workarea_only_native_position_is_tried_exactly_once(self):
        self.native.return_value=self.full
        self.axes.return_value=frozenset()
        self.native_zoom.return_value=False
        self.exact.side_effect=lambda t,a,p:self.apply_mode(t,a,p,self.normal)
        result=wm.display_mode(self.auth,"restore")
        self.assertEqual((result["state"],result["stage"]),("changed","native_restore"))
        self.exact.assert_called_once_with(self.target,"restore",ANY)
        self.run.assert_not_called()

    def test_ignoring_real_resize_reports_failed_and_preserves_maximized_label(self):
        self.enterContext(patch.object(wm,"_RESTORE_BOUNDS",wm.OrderedDict()))
        self.axes.return_value=frozenset()
        self.native.return_value=self.full
        result=wm.display_mode(self.auth,"restore")
        self.assertEqual((result["state"],result["mode"],result["reason"]),
                         ("blocked","maximized","window_restore_not_applied"))
        self.assertEqual(result["geometry"]["before"],result["geometry"]["after"])
        self.exact.assert_called_once_with(self.target,"restore",ANY)
        self.run.assert_not_called()

    def test_translate_without_reducing_window_is_not_restore(self):
        initial = wm.Geometry((0, 0, 1280, 800),(0, 0, 1280, 800),(1280, 800))
        moved = wm.Geometry(initial.area,(20, 20, 1300, 820),initial.client_size)
        self.assertFalse(wm._shrunk(initial,moved))

    def test_native_zoom_corrects_normal_x11_then_restores_without_x11_request(self):
        self.native.return_value=self.full
        self.axes.return_value=frozenset()
        self.native_zoom.return_value=True
        self.assertEqual(wm.display_mode(self.auth)["mode"],"maximized")
        self.exact.side_effect=lambda t,a,p:self.apply_mode(t,a,p,self.normal,zoomed=False)
        result=wm.display_mode(self.auth,"restore")
        self.assertEqual((result["state"],result["mode"],result["stage"]),("changed","normal","native_restore"))
        self.exact.assert_called_once_with(self.target,"restore",ANY)
        self.run.assert_not_called()

    def test_native_receipts_cannot_confirm_noop_size_change(self):
        self.native.return_value=self.full
        self.axes.return_value=frozenset()
        self.native_zoom.return_value=True
        result=wm.display_mode(self.auth,"restore")
        self.assertEqual((result["state"],result["mode"]),("blocked","maximized"))
        self.assertEqual(result["geometry"]["before"],result["geometry"]["after"])
        self.native.return_value=self.normal
        self.native_zoom.return_value=False
        result=wm.display_mode(self.auth,"maximize")
        self.assertEqual((result["state"],result["mode"]),("blocked","normal"))
        self.assertEqual(result["geometry"]["before"],result["geometry"]["after"])
        self.assertEqual(self.exact.call_args_list,[call(self.target,"restore",ANY),call(self.target,"maximize",ANY)])
        self.run.assert_not_called()

    def test_unreadable_initial_geometry_prevents_explicit_window_mutation(self):
        self.native.return_value=None
        self.axes.return_value=frozenset({"vert","horz"})
        result=wm.display_mode(self.auth,"restore")
        self.assertEqual((result["state"],result["reason"]),("blocked","window_geometry_unverified"))
        self.run.assert_not_called()
        self.exact.assert_not_called()

    def test_work_maximize_never_resizes_a_new_foreground_window(self):
        other=wm.Window(99,62,"start","다른 창")
        with self.assertRaisesRegex(NamedChatError,"task_window_changed"):
            wm.ensure_for_work(self.auth,other)
        self.run.assert_not_called()
        self.exact.assert_not_called()

    def test_work_maximize_requires_native_and_actual_geometry_once(self):
        self.axes.return_value=frozenset()
        self.exact.side_effect=lambda t,a,p:self.apply_mode(t,a,p,self.full)
        wm.ensure_for_work(self.auth,self.target)
        self.exact.assert_called_once_with(self.target,"maximize",ANY)
        self.run.assert_not_called()

    def test_close_only_uses_the_still_foreground_native_window(self):
        with patch.object(wm,"_native_window",return_value=b"closed") as native:
            self.assertEqual(wm.close_active(self.auth), {"state":"closed"})
            native.assert_called_once_with(self.target,"close")
            native.reset_mock()
            self.active.side_effect=[self.target, wm.Window(99,62,"start","다른 창")]
            with self.assertRaisesRegex(NamedChatError,"close_target_changed"):
                wm.close_active(self.auth)
            native.assert_not_called()
        self.run.assert_not_called()

    def test_failed_close_never_retries_or_falls_back_to_a_process_kill(self):
        with patch.object(wm,"_native_window", side_effect=wm.DesktopCommandError(
                "failed",kind="exit",returncode=62)) as native:
            with self.assertRaisesRegex(NamedChatError,"close_unconfirmed"):
                wm.close_active(self.auth)
            native.assert_called_once()
        self.run.assert_not_called()

    def test_close_route_requires_a_viewer_session(self):
        client=TestClient(main.app)
        def authorize(authorization):
            if authorization != "Bearer fixture":
                raise HTTPException(401)
        with patch.object(main,"authorize_viewer_session",side_effect=authorize), \
             patch.object(wm,"close_active",return_value={"state":"closed"}) as close:
            path="/v1/desktop/chat-send/close-active"
            self.assertEqual(client.post(path).status_code,401)
            self.assertEqual(client.get(path,headers={"Authorization":"Bearer fixture"}).status_code,422)
            close.assert_not_called()
            self.assertEqual(client.post(path,headers={"Authorization":"Bearer fixture"}).json(),{"state":"closed"})
            close.assert_called_once()

    def test_window_mode_routes_and_name_scope(self):
        client = TestClient(main.app)
        def auth(token):
            if token != "Bearer fixture":
                raise HTTPException(401)
        with patch.object(main,"authorize_viewer_session",side_effect=auth), \
             patch.object(main.window_maximize,"display_mode",return_value={"state":"observed","mode":"normal"}) as window, \
             patch.object(main._current_chat,"open_named",return_value={"state":"opened"}) as open_name:
            path = "/v1/desktop/chat-send/window-mode"
            headers={"Authorization":"Bearer fixture"}
            self.assertEqual(client.get(path).status_code,401)
            self.assertEqual(client.post(path,json={"action":"restore"}).status_code,401)
            self.assertEqual(client.get(path,headers=headers).status_code,200)
            self.assertIsNone(window.call_args.args[1])
            self.assertEqual(client.post(path,json={"action":"restore"},headers=headers).status_code,200)
            self.assertEqual(window.call_args.args[1],"restore")
            current = "/v1/desktop/chat-send/current-action"
            self.assertEqual(client.post(current,json={"action":"open","name":"이름"},headers=headers).status_code,200)
            self.assertEqual(open_name.call_args.args[0],"이름")
            self.assertEqual(client.post(current,json={"action":"read","name":"이름","request_id":"a7ce1884-351b-45ba-a884-d28668e7542f"},headers=headers).status_code,422)


    def test_already_maximized_visual_frame_needs_no_new_command(self):
        self.axes.return_value=frozenset()
        self.native.return_value=self.full
        self.assertEqual(wm.display_mode(self.auth,"maximize")["state"],"unchanged")
        self.run.assert_not_called()
        self.exact.assert_not_called()

    def test_resize_catches_geometry_before_window_manager_atoms(self):
        self.axes.return_value=frozenset({"vert"})
        self.native.return_value=self.partial
        self.exact.side_effect=lambda t,a,p:self.apply_mode(t,a,p,self.full)
        result=wm.display_mode(self.auth,"maximize")
        self.assertEqual((result["state"],result["mode"]),("changed","maximized"))
        self.exact.assert_called_once_with(self.target,"maximize",ANY)
        self.run.assert_not_called()

    def test_live_fullscreen_exit_moves_frame_but_keeps_client_size_no_replay(self):
        # Native restore may change the frame position and clear fullscreen but
        # leave a 1280x800 client. That is not a successful restore and must
        # not trigger a second native or X11 geometry request.
        self.native.return_value=self.full
        self.axes.return_value=frozenset()
        self.atoms.return_value=frozenset({"_NET_WM_STATE_FULLSCREEN"})
        after_fullscreen=wm.Geometry(self.full.area,(440,80,1724,904),(1280,800))
        def native_restore(t,a,p):
            self.atoms.return_value=frozenset()
            return self.apply_mode(t,a,p,after_fullscreen)
        self.exact.side_effect=native_restore
        result=wm.display_mode(self.auth,"restore")
        self.assertEqual((result["state"],result["mode"],result["reason"]),("blocked","maximized","window_restore_not_applied"))
        self.assertEqual(result["geometry"]["before"],[1280,800])
        self.assertEqual(result["geometry"]["after"],[1280,800])
        self.exact.assert_called_once_with(self.target,"restore",ANY)
        self.run.assert_not_called()

    def test_detached_fullsize_frame_does_not_qualify_for_geometry_fallback(self):
        self.native.return_value=self.full
        self.axes.return_value=frozenset()
        self.atoms.return_value=frozenset({"_NET_WM_STATE_FULLSCREEN"})
        moved=wm.Geometry(self.full.area,(800,500,2084,1324),(1280,800))
        self.exact.side_effect=lambda t,a,p:self.apply_mode(t,a,p,moved)
        result=wm.display_mode(self.auth,"restore")
        self.assertEqual((result["state"],result["reason"]),("blocked","window_restore_not_applied"))
        self.exact.assert_called_once_with(self.target,"restore",ANY)
        self.run.assert_not_called()

    def test_decorated_fullsize_client_is_still_reported_as_fullsize_after_atom_clears(self):
        # 목적/방법: 전체 화면 atom이 사라져도 크기가 그대로라면 UI가 복원으로
        # 오판하지 않는다. 상태 조회는 창에 어떠한 쓰기도 보내지 않는다.
        self.native.return_value=wm.Geometry(self.full.area,(440,80,1724,904),(1280,800))
        self.axes.return_value=frozenset()
        result=wm.display_mode(self.auth)
        self.assertEqual(result["mode"],"maximized")
        self.assertEqual(result["geometry"]["after"],[1280,800])
        self.run.assert_not_called()
        self.exact.assert_not_called()

    def test_restore_is_not_confirmed_while_frame_still_fills_workarea(self):
        self.axes.return_value=frozenset()
        self.native.return_value=self.full
        self.assertEqual(wm.display_mode(self.auth,"restore")["state"],"blocked")
        self.exact.assert_called_once_with(self.target,"restore",ANY)
        self.run.assert_not_called()
        # A separate user request with a real native-confirmed resize can succeed.
        self.exact.reset_mock()
        self.exact.side_effect=lambda t,a,p:self.apply_mode(t,a,p,self.normal)
        result=wm.display_mode(self.auth,"restore")
        self.assertEqual((result["state"],result["stage"]),("changed","native_restore"))
        self.assertEqual(result["geometry"]["after"],[500,600])
        self.exact.assert_called_once_with(self.target,"restore",ANY)
        self.run.assert_not_called()

    def test_foreground_change_after_native_ack_never_resizes_other_window(self):
        self.axes.return_value=frozenset()
        self.native.return_value=self.full
        def move(t,a,p):
            self.dispatch_mode(t,a,p)
            self.active.return_value=wm.Window(99,70,"different","새 창")
            return True
        self.exact.side_effect=move
        with self.assertRaisesRegex(NamedChatError,"maximize_target_changed"):
            wm.display_mode(self.auth,"restore")
        self.exact.assert_called_once_with(self.target,"restore",ANY)
        self.run.assert_not_called()

    def test_ambiguous_native_ack_even_with_desired_geometry_is_blocked_no_fallback(self):
        self.native.return_value=self.full
        self.axes.return_value=frozenset()
        def uncertain(t,a,p):
            self.apply_mode(t,a,p,self.normal)
            raise ws.WindowSwitchError("native_window_action_unconfirmed",attempted=True)
        self.exact.side_effect=uncertain
        result=wm.display_mode(self.auth,"restore")
        self.assertEqual((result["state"],result["reason"]),("blocked","window_native_action_unconfirmed"))
        self.exact.assert_called_once_with(self.target,"restore",ANY)
        self.run.assert_not_called()

    def test_mode_baseline_changes_before_ready_ack_no_dispatch(self):
        self.axes.return_value=frozenset()
        self.native.return_value=self.full
        def changed(t,a,p):
            # The display-mode baseline, not merely the current Win32 HWND,
            # must still match when the typed native operation asks approval.
            self.native.return_value=self.normal
            p()
            self.fail("stale baseline must not reach native ACK")
        self.exact.side_effect=changed
        with self.assertRaisesRegex(NamedChatError,"window_geometry_changed"):
            wm.display_mode(self.auth,"restore")
        self.exact.assert_called_once_with(self.target,"restore",ANY)
        self.run.assert_not_called()

    def test_native_refusal_hidden_fullscreen_or_shaded_never_falls_back(self):
        self.axes.return_value=frozenset()
        self.native.return_value=self.full
        for state in ("_NET_WM_STATE_HIDDEN","_NET_WM_STATE_FULLSCREEN","_NET_WM_STATE_SHADED"):
            with self.subTest(state=state):
                self.exact.reset_mock()
                self.atoms.return_value=frozenset({state})
                self.exact.side_effect=ws.WindowSwitchError("native_window_action_unconfirmed",attempted=False)
                result=wm.display_mode(self.auth,"restore")
                self.assertEqual((result["state"],result["reason"]),("blocked","window_native_action_unconfirmed"))
                self.exact.assert_called_once_with(self.target,"restore",ANY)
                self.run.assert_not_called()


class SameMainApiCycleTests(unittest.TestCase):
    def test_live_02_1_geometry_only_main_can_restore_then_grow_on_same_native_id(self):
        # 목적/방법: 실제 HTTP 라우트와 X11 출력 파서를 사용하고, Wine 주 창
        # 의 응답만 재현한다. 최대화 atom 없이 전체 크기인 창에서 복원·최대화
        # 모두 동일 창을 대상으로 하고, 실제 클라이언트 크기가 바뀌어야 통과.
        target=wm.Window(17,62,"test-process","카카오톡")
        size=[1280,800]
        commands=[]
        def run(*args,timeout,expected_xid=None):
            if args[0]!="wine":
                self.assertIsNone(expected_xid)
            if args[0]=="xprop":
                if args[1]=="-root":
                    return b"_NET_CURRENT_DESKTOP = 0\n_NET_WORKAREA = 0, 0, 1280, 800"
                self.assertIn("0x11",args)
                if args[-1]=="_NET_FRAME_EXTENTS":
                    return b"_NET_FRAME_EXTENTS = 0, 0, 0, 0"
                if args[-1]=="_NET_WM_STATE":
                    return b"_NET_WM_STATE:  not found."
            if args[:3]==("env","LC_ALL=C","xwininfo"):
                self.assertEqual(args[3:],("-id","0x11"))
                return (f"  Absolute upper-left X:  0\n  Absolute upper-left Y:  0\n"
                        f"  Width: {size[0]}\n  Height: {size[1]}\n  Map State: IsViewable\n").encode()
            if args[0]=="wine":
                self.assertEqual(expected_xid,target.xid)
                self.assertEqual(args[1],"/opt/kakao/kakao-accessibility.exe")
                self.assertEqual(args[-1],target.title)
                self.assertEqual(args[2],"window_state")
                return b"covering" if size==[1280,800] else b"normal"
            raise AssertionError(f"unexpected write/fallback: {args[0]}")

        def probe(focus):
            self.assertEqual(focus,Focus(17,17,target.title,62,"test-process"))
            return ws.Native(101,32,"133123123123123123",(0,0,*size),True)

        def dispatch(action,receipt,source,approve):
            self.assertEqual(receipt.focus,Focus(17,17,target.title,62,"test-process"))
            self.assertEqual(receipt.native,probe(receipt.focus))
            self.assertEqual(source,17)
            approve()
            commands.append((action,receipt.focus.window,receipt.native.hwnd))
            size[:]=[853,600] if action=="restore" else [1280,800]
            return native_control.ControlReceipt("window_action_sent",True)

        def auth(token):
            if token!="Bearer geometry-fixture":
                raise HTTPException(401)
        with patch.object(main,"authorize_viewer_session",side_effect=auth), \
             patch.object(wm,"desktop_transaction",return_value=nullcontext()), \
             patch.object(wm,"foreground_kakao",return_value=target), \
             patch.object(wm,"_run",side_effect=run),patch.object(wm.time,"sleep"), \
             patch.object(wm,"_RESTORE_BOUNDS",wm.OrderedDict()), \
             patch.object(ws,"_x11_foreground",return_value=17),patch.object(ws,"_native_probe",side_effect=probe), \
             patch.object(app_account,"_installed_main_mapping",return_value=True), \
             patch.object(native_control,"window_action",side_effect=dispatch):
            client=TestClient(main.app)
            path="/v1/desktop/chat-send/window-mode"
            hdr={"Authorization":"Bearer geometry-fixture"}
            self.assertEqual(client.post(path,json={"action":"restore"}).status_code,401)
            first=client.get(path,headers=hdr).json()
            smaller=client.post(path,json={"action":"restore"},headers=hdr).json()
            full=client.post(path,json={"action":"maximize"},headers=hdr).json()
        self.assertEqual((first["mode"],first["geometry"]["after"]),("maximized",[1280,800]))
        self.assertEqual((smaller["state"],smaller["mode"],smaller["stage"]),("changed","normal","native_restore"))
        self.assertEqual(smaller["geometry"],{"before":[1280,800],"after":[853,600],"workarea":[1280,800]})
        self.assertEqual((full["state"],full["mode"],full["geometry"]["before"],full["geometry"]["after"]),
                         ("changed","maximized",[853,600],[1280,800]))
        self.assertEqual(set(smaller),{"state","mode","stage","geometry"})
        self.assertEqual(commands,[("restore",17,101),("maximize",17,101)])


class ExactNativeModeTests(unittest.TestCase):
    def setUp(self):
        self.target=wm.Window(17,62,"start","카카오톡")
        self.focus=Focus(17,17,"카카오톡",62,"start")
        self.geometry=wm.Geometry((0,0,1280,800),(10,30,510,630),(500,600),(10,30))
        self.native=ws.Native(101,32,"133123123123123123",(10,30,500,600),True)
        self.approve=Mock()
        self.enterContext(patch.object(wm,"foreground_kakao",return_value=self.target))
        self.geom=self.enterContext(patch.object(wm,"_safe_geometry",return_value=self.geometry))
        self.foreground=self.enterContext(patch.object(ws,"_x11_foreground",return_value=17))
        self.probe=self.enterContext(patch.object(ws,"_native_probe",return_value=self.native))
        self.mapping=self.enterContext(patch.object(app_account,"_installed_main_mapping",return_value=True))
        self.run=self.enterContext(patch.object(wm,"_run",side_effect=AssertionError("X11 mutation forbidden")))
        self.receipts=[]
        self.dispatch=self.enterContext(patch.object(native_control,"window_action",side_effect=self.ack))
        self.addCleanup(self.run.assert_not_called)

    def ack(self,action,target,source,approve):
        self.assertEqual(target,ws.Target("main",self.focus,self.native,(10,30,500,600)))
        self.assertEqual(source,17);approve()
        self.receipts.append((action,target.native.hwnd,source))
        return native_control.ControlReceipt("window_action_sent",True)

    def test_exact_main_receipt_and_installed_owner_bound_at_ack(self):
        self.assertTrue(wm._exact_native_mode(self.target,"maximize",self.approve))
        self.assertEqual(self.receipts,[("maximize",101,17)])
        self.assertGreaterEqual(self.mapping.call_count,2)
        self.dispatch.assert_called_once()

    def test_native_rectangle_mismatch_or_foreign_foreground_never_dispatches(self):
        for native in (ws.Native(101,32,self.native.process_start,(400,30,500,600),True),
                       ws.Native(101,32,self.native.process_start,self.native.rect,False)):
            with self.subTest(native=native):
                self.probe.return_value=native
                with self.assertRaisesRegex(NamedChatError,"window_geometry_unverified"):
                    wm._exact_native_mode(self.target,"restore",self.approve)
        self.dispatch.assert_not_called()

    def test_changed_geometry_at_ready_recheck_never_acknowledges(self):
        def changed(action,target,source,approve):
            self.geom.return_value=wm.Geometry(self.geometry.area,(20,30,520,630),(500,600),(20,30))
            approve()
            self.fail("must not ACK stale geometry")
        self.dispatch.side_effect=changed
        with self.assertRaisesRegex(NamedChatError,"maximize_target_changed"):
            wm._exact_native_mode(self.target,"restore",self.approve)
        self.dispatch.assert_called_once();self.assertEqual(self.receipts,[])

    def test_foreign_mapping_or_wrong_x11_source_never_dispatches(self):
        self.mapping.return_value=False
        with self.assertRaises(ws.WindowSwitchError):
            wm._exact_native_mode(self.target,"restore",self.approve)
        self.mapping.return_value=True;self.foreground.return_value=99
        with self.assertRaisesRegex(NamedChatError,"maximize_target_changed"):
            wm._exact_native_mode(self.target,"restore",self.approve)
        self.dispatch.assert_not_called()


class WorkareaGeometryTests(unittest.TestCase):
    root = b"_NET_CURRENT_DESKTOP = 1\n_NET_WORKAREA = 0, 0, 1280, 800, 5, 30, 1260, 760\n"
    frame = b"_NET_FRAME_EXTENTS = 2, 2, 24, 3\n"

    def _covers(self, *, x=7, y=54, width=1256, height=733, visible=True, root=None):
        window = (f"  Absolute upper-left X: {x}\n  Absolute upper-left Y: {y}\n"
                  f"  Width: {width}\n  Height: {height}\n"
                  f"  Map State: {'IsViewable' if visible else 'IsUnMapped'}\n").encode()
        with patch.object(wm, "_run", side_effect=[root or self.root, window, self.frame]):
            return wm._covers_workarea(17)

    def test_measures_frame_and_actual_active_workarea(self):
        self.assertIs(self._covers(), True)
        self.assertIs(self._covers(x=10), True)  # minor frame rounding
        self.assertIs(self._covers(x=12), False)

    def test_rejects_half_tile_offscreen_or_unmapped_windows(self):
        self.assertIs(self._covers(width=600), False)
        self.assertIs(self._covers(x=-350), False)
        self.assertIsNone(self._covers(visible=False))
        self.assertIsNone(self._covers(root=b"unexpected"))
