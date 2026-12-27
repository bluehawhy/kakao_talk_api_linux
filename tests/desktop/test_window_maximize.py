"""Only the selected Kakao X11 window receives a verified maximize request."""
from contextlib import nullcontext
import unittest
from unittest.mock import Mock, call, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import main
from app.desktop import window_maximize as wm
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
        self.run.assert_called_once_with("wmctrl","-i","-r","0x11","-b",
            "add,maximized_vert,maximized_horz",timeout=2)
        self.assertEqual(self.state.call_args_list,[call(17),call(17)])

    def test_verified_already_maximized_is_not_toggled(self):
        # 목적/방법: 이미 최대화된 창은 다시 눌러도 복원되지 않는다.
        self.state.side_effect=None
        self.state.return_value=True
        self.assertEqual(wm.maximize(self.authorize),{"state":"already_maximized"})
        self.run.assert_not_called()

    def test_chat_ticket_for_other_window_cannot_resize_active_window(self):
        # 목적/방법: 이전에 연 채팅창과 다른 창이 앞에 있으면 아무 창도 바꾸지 않는다.
        focus=Mock(window=18,pid=62,process_start="start",title="대상")
        with self.assertRaisesRegex(NamedChatError,"maximize_target_changed"):
            wm.maximize(self.authorize,expected=focus)
        self.run.assert_not_called()

    def test_focus_change_before_dispatch_stops(self):
        # 목적/방법: 상태 조회 중 창이 바뀌면 최대화 명령을 전송하지 않는다.
        self.target_probe.side_effect=[self.target,wm.Window(18,62,"start","다른 창")]
        with self.assertRaisesRegex(NamedChatError,"maximize_target_changed"):
            wm.maximize(self.authorize)
        self.run.assert_not_called()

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

    def test_restore_checks_both_axes_and_stays_blocked_if_wm_ignores_request(self):
        self.native.return_value=self.full
        self.axes.return_value=frozenset({"vert","horz"})
        self.atoms.return_value=frozenset({"_NET_WM_STATE_MAXIMIZED_VERT","_NET_WM_STATE_MAXIMIZED_HORZ"})
        result=wm.display_mode(self.auth,"restore")
        self.assertEqual((result["state"],result["mode"],result["reason"]),
                         ("blocked","maximized","restore_fallback_wm_state_unverified"))
        self.run.assert_called_once_with("wmctrl","-i","-r","0x11","-b","remove,maximized_vert,maximized_horz",timeout=2)

    def test_maximize_partial_state_is_not_success_then_restore_clears_it(self):
        self.native.return_value=self.partial
        self.axes.return_value=frozenset({"vert"})
        result=wm.display_mode(self.auth,"maximize")
        self.assertEqual((result["state"],result["mode"],result["reason"]),
                         ("blocked","partial","window_maximize_not_applied"))
        def restore(*args,**kwargs):
            if "remove,maximized_vert,maximized_horz" in args:
                self.axes.return_value=frozenset()
                self.native.return_value=self.normal
        self.run.side_effect=restore
        result=wm.display_mode(self.auth,"restore")
        self.assertEqual((result["state"],result["mode"]),("changed","normal"))

    def test_focus_change_does_not_resize_new_window(self):
        self.active.side_effect = [self.target, self.target, self.target, wm.Window(18,62,"start","다른 창")]
        self.axes.return_value = frozenset()
        with self.assertRaisesRegex(NamedChatError,"maximize_target_changed"):
            wm.display_mode(self.auth,"maximize")
        self.run.assert_not_called()

    def test_geometry_only_restore_reduces_real_size_and_keeps_prior_bounds(self):
        full = wm.Geometry((0, 0, 1280, 800),(0, 0, 1280, 800),(1280, 800))
        normal = wm.Geometry(full.area,(100, 100, 604, 724),(500, 600))
        self.enterContext(patch.object(wm, "_RESTORE_BOUNDS", wm.OrderedDict({self.target:normal})))
        self.axes.return_value = frozenset()
        self.native.return_value = full
        self.geometry.side_effect = lambda _: self.native.return_value.covers()
        def run(*args, **kwargs):
            if "-e" in args:
                self.native.return_value = normal
        self.run.side_effect = run
        result=wm.display_mode(self.auth,"restore")
        self.assertEqual((result["state"],result["mode"],result["stage"]),("changed","normal","ewmh_geometry"))
        self.assertEqual(result["geometry"]["after"],[500,600])
        self.assertEqual(self.run.call_args_list,[
            call("wmctrl","-i","-r","0x11","-b","remove,maximized_vert,maximized_horz",timeout=2),
            call("wmctrl","-i","-r","0x11","-e","0,100,100,500,600",timeout=2),
        ])

    def test_workarea_only_native_position_is_tried_once_after_ignored_ewmh(self):
        self.native.return_value=self.full
        self.axes.return_value=frozenset()
        self.native_zoom.return_value=False
        def restore(target):
            self.assertEqual(target,self.target)
            self.native.return_value=self.normal
            return True
        with patch.object(wm,"_try_native_restore",side_effect=restore) as action:
            result=wm.display_mode(self.auth,"restore")
        self.assertEqual((result["state"],result["stage"]),("changed","native_cover_restore"))
        action.assert_called_once_with(self.target)
        self.run.assert_called_once_with("wmctrl","-i","-r","0x11","-b",
                                         "remove,maximized_vert,maximized_horz",timeout=2)

    def test_ignoring_real_resize_reports_failed_and_preserves_maximized_label(self):
        full = wm.Geometry((0, 0, 1280, 800),(0, 0, 1280, 800),(1280, 800))
        self.enterContext(patch.object(wm,"_RESTORE_BOUNDS",wm.OrderedDict()))
        self.axes.return_value = frozenset()
        self.native.return_value = full
        self.geometry.return_value = True
        result=wm.display_mode(self.auth,"restore")
        self.assertEqual((result["state"],result["mode"],result["reason"]),
                         ("blocked","maximized","window_restore_not_applied"))
        self.assertEqual(result["geometry"]["before"],result["geometry"]["after"])
        self.assertEqual(self.run.call_args_list[-2:],[
            call("wmctrl","-i","-r","0x11","-e","0,213,100,853,600",timeout=2),
            call("xdotool","windowsize","17","853","600",timeout=2),
        ])

    def test_translate_without_reducing_window_is_not_restore(self):
        initial = wm.Geometry((0, 0, 1280, 800),(0, 0, 1280, 800),(1280, 800))
        moved = wm.Geometry(initial.area,(20, 20, 1300, 820),initial.client_size)
        self.assertFalse(wm._shrunk(initial,moved))

    def test_native_zoom_corrects_normal_x11_then_restores_without_x11_request(self):
        self.native.return_value=self.full
        self.axes.return_value=frozenset()
        self.native_zoom.return_value=True
        self.assertEqual(wm.display_mode(self.auth)["mode"],"maximized")
        def native_restore(_target):
            self.native.return_value=self.normal
            self.native_zoom.return_value=False
            return True
        with patch.object(wm,"_try_native_restore",side_effect=native_restore) as restore:
            result=wm.display_mode(self.auth,"restore")
            self.assertEqual((result["state"],result["mode"],result["stage"]),("changed","normal","native_restore"))
        restore.assert_called_once_with(self.target)
        self.run.assert_not_called()

    def test_native_receipts_cannot_confirm_noop_size_change(self):
        self.native.return_value=self.full
        self.axes.return_value=frozenset()
        self.native_zoom.return_value=True
        with patch.object(wm,"_try_native_restore",return_value=True):
            result=wm.display_mode(self.auth,"restore")
        self.assertEqual((result["state"],result["mode"]),("blocked","maximized"))
        self.assertEqual(result["geometry"]["before"],result["geometry"]["after"])
        self.native.return_value=self.normal
        self.native_zoom.return_value=False
        with patch.object(wm,"_native_window",return_value=b"maximized"):
            result=wm.display_mode(self.auth,"maximize")
        self.assertEqual((result["state"],result["mode"]),("blocked","normal"))
        self.assertEqual(result["geometry"]["before"],result["geometry"]["after"])

    def test_unreadable_initial_geometry_prevents_explicit_window_mutation(self):
        self.native.return_value=None
        self.axes.return_value=frozenset({"vert","horz"})
        result=wm.display_mode(self.auth,"restore")
        self.assertEqual((result["state"],result["reason"]),("blocked","window_geometry_unverified"))
        self.run.assert_not_called()

    def test_work_maximize_never_resizes_a_new_foreground_window(self):
        other=wm.Window(99,62,"start","다른 창")
        with self.assertRaisesRegex(NamedChatError,"task_window_changed"):
            wm.ensure_for_work(self.auth,other)
        self.run.assert_not_called()

    def test_work_maximize_falls_back_to_native_when_window_manager_is_ignored(self):
        self.axes.return_value=frozenset()
        def maximize(_target,_action):
            self.native.return_value=self.full
            return b"maximized"
        with patch.object(wm,"_native_window",side_effect=maximize) as native:
            wm.ensure_for_work(self.auth,self.target)
        native.assert_called_once_with(self.target,"maximize")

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

    def test_resize_catches_geometry_before_window_manager_atoms(self):
        self.axes.return_value=frozenset({"vert"})
        self.native.return_value=self.partial
        def maximize(*args,**kwargs):
            if "add,maximized_vert,maximized_horz" in args:
                self.native.return_value=self.full
        self.run.side_effect=maximize
        result=wm.display_mode(self.auth,"maximize")
        self.assertEqual((result["state"],result["mode"]),("changed","maximized"))
        self.run.assert_called_once_with("wmctrl","-i","-r","0x11","-b",
                                        "add,maximized_vert,maximized_horz",timeout=2)

    def test_live_fullscreen_exit_moves_frame_but_keeps_client_size_then_can_restore(self):
        # 목적/방법: 운영에서 전체화면 해제로 테두리/위치만 바뀌고 1280x800
        # 클라이언트가 남았다. 이어지는 일반 resize도 위치만 바뀔 때 한 번
        # 안전한 같은 XID 크기 요청을 하고 실제로 줄어든 경우만 성공한다.
        self.native.return_value=self.full
        self.axes.return_value=frozenset()
        self.atoms.return_value=frozenset({"_NET_WM_STATE_FULLSCREEN"})
        after_fullscreen=wm.Geometry(self.full.area,(440,80,1724,904),(1280,800))
        after_move_only=wm.Geometry(self.full.area,(213,100,1497,924),(1280,800))
        def apply(*args,**kwargs):
            if "remove,fullscreen" in args:
                self.atoms.return_value=frozenset()
                self.native.return_value=after_fullscreen
            if "-e" in args:
                self.native.return_value=after_move_only
            if "windowsize" in args:
                self.native.return_value=self.normal
        self.run.side_effect=apply
        result=wm.display_mode(self.auth,"restore")
        self.assertEqual((result["state"],result["mode"],result["stage"]),("changed","normal","direct_geometry"))
        self.assertEqual(result["geometry"]["before"],[1280,800])
        self.assertEqual(result["geometry"]["after"],[500,600])
        self.assertEqual(sum("windowsize" in c.args for c in self.run.call_args_list),1)

    def test_detached_fullsize_frame_does_not_qualify_for_geometry_fallback(self):
        # 목적/방법: 작업영역 밖으로 벗어난 같은 크기의 창을 복원 성공으로
        # 보거나 화면 밖에 두는 크기 요청을 발행하지 않는다.
        self.native.return_value=self.full
        self.axes.return_value=frozenset()
        self.atoms.return_value=frozenset({"_NET_WM_STATE_FULLSCREEN"})
        def apply(*args,**kwargs):
            if "remove,fullscreen" in args:
                self.atoms.return_value=frozenset()
                self.native.return_value=wm.Geometry(self.full.area,(800,500,2084,1324),(1280,800))
        self.run.side_effect=apply
        result=wm.display_mode(self.auth,"restore")
        self.assertEqual((result["state"],result["reason"]),("blocked","restore_fallback_geometry_unverified"))
        self.assertFalse(any("-e" in c.args or "windowsize" in c.args for c in self.run.call_args_list))

    def test_decorated_fullsize_client_is_still_reported_as_fullsize_after_atom_clears(self):
        # 목적/방법: 전체 화면 atom이 사라져도 크기가 그대로라면 UI가 복원으로
        # 오판하지 않는다. 상태 조회는 창에 어떠한 쓰기도 보내지 않는다.
        self.native.return_value=wm.Geometry(self.full.area,(440,80,1724,904),(1280,800))
        self.axes.return_value=frozenset()
        result=wm.display_mode(self.auth)
        self.assertEqual(result["mode"],"maximized")
        self.assertEqual(result["geometry"]["after"],[1280,800])
        self.run.assert_not_called()

    def test_restore_is_not_confirmed_while_frame_still_fills_workarea(self):
        self.axes.return_value=frozenset()
        self.native.return_value=self.full
        self.assertEqual(wm.display_mode(self.auth,"restore")["state"],"blocked")
        def restore(*args,**kwargs):
            if "windowsize" in args:
                self.native.return_value=self.normal
        self.run.side_effect=restore
        result=wm.display_mode(self.auth,"restore")
        self.assertEqual((result["state"],result["stage"]),("changed","direct_geometry"))
        self.assertEqual(result["geometry"]["after"],[500,600])

    def test_foreground_change_between_wm_and_direct_fallback_never_resizes_other_window(self):
        self.axes.return_value=frozenset()
        self.native.return_value=self.full
        def move(*args,**kwargs):
            if "-e" in args:
                self.active.return_value=wm.Window(99,70,"different","새 창")
        self.run.side_effect=move
        with self.assertRaisesRegex(NamedChatError,"maximize_target_changed"):
            wm.display_mode(self.auth,"restore")
        self.assertFalse(any("windowsize" in c.args for c in self.run.call_args_list))

    def test_direct_restore_never_used_when_hidden_or_fullscreen_state_is_still_reported(self):
        self.axes.return_value=frozenset()
        self.native.return_value=self.full
        for state in ("_NET_WM_STATE_HIDDEN","_NET_WM_STATE_FULLSCREEN","_NET_WM_STATE_SHADED"):
            with self.subTest(state=state):
                self.run.reset_mock()
                self.atoms.return_value=frozenset({state})
                self.assertEqual(wm.display_mode(self.auth,"restore")["state"],"blocked")
                self.assertFalse(any("windowsize" in c.args for c in self.run.call_args_list))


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
                if args[2]=="window_state":
                    return b"covering" if size==[1280,800] else b"normal"
                self.assertEqual(args[2],"window_restore")
                commands.append(("native_restore",target.xid)) # Wine did not change pixels.
                return b""
            if args[0]=="wmctrl":
                self.assertEqual(args[1:4],("-i","-r","0x11"))
                commands.append((args[4],args[5]))
                if args[-1]=="add,maximized_vert,maximized_horz":
                    size[:]=[1280,800]
                return b""
            if args[:2]==("xdotool","windowsize"):
                self.assertEqual(args[2],"17")
                commands.append(("windowsize",17))
                size[:]=[int(args[3]),int(args[4])]
                return b""
            raise AssertionError(f"unexpected input operation: {args[0]}")

        def auth(token):
            if token!="Bearer geometry-fixture":
                raise HTTPException(401)
        with patch.object(main,"authorize_viewer_session",side_effect=auth), \
             patch.object(wm,"desktop_transaction",return_value=nullcontext()), \
             patch.object(wm,"foreground_kakao",return_value=target), \
             patch.object(wm,"_run",side_effect=run),patch.object(wm.time,"sleep"), \
             patch.object(wm,"_RESTORE_BOUNDS",wm.OrderedDict()):
            client=TestClient(main.app)
            path="/v1/desktop/chat-send/window-mode"
            hdr={"Authorization":"Bearer geometry-fixture"}
            self.assertEqual(client.post(path,json={"action":"restore"}).status_code,401)
            first=client.get(path,headers=hdr).json()
            smaller=client.post(path,json={"action":"restore"},headers=hdr).json()
            full=client.post(path,json={"action":"maximize"},headers=hdr).json()
        self.assertEqual((first["mode"],first["geometry"]["after"]),("maximized",[1280,800]))
        self.assertEqual((smaller["state"],smaller["mode"],smaller["stage"]),("changed","normal","direct_geometry"))
        self.assertEqual(smaller["geometry"],{"before":[1280,800],"after":[853,600],"workarea":[1280,800]})
        self.assertEqual((full["state"],full["mode"],full["geometry"]["before"],full["geometry"]["after"]),
                         ("changed","maximized",[853,600],[1280,800]))
        self.assertEqual(set(smaller),{"state","mode","stage","geometry"})
        self.assertEqual(commands,[("-b","remove,maximized_vert,maximized_horz"),("native_restore",17),
                                   ("-e","0,213,100,853,600"),("windowsize",17),
                                   ("-b","add,maximized_vert,maximized_horz")])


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
