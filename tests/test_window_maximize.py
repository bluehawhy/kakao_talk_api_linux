"""Only the selected Kakao X11 window receives a verified maximize request."""
from contextlib import nullcontext
import unittest
from unittest.mock import Mock, call, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import main, window_maximize as wm
from app.named_chat import NamedChatError
from app.window_maximize import _maximized as parse_state


class MaximizeTests(unittest.TestCase):
    def setUp(self):
        self.target=wm.Window(17,62,"start","카카오톡")
        self.scope=self.enterContext(patch.object(wm,"desktop_transaction",return_value=nullcontext()))
        self.target_probe=self.enterContext(patch.object(wm,"foreground_kakao",return_value=self.target))
        self.run=self.enterContext(patch.object(wm,"_run",return_value=b""))
        self.state=self.enterContext(patch.object(wm,"_maximized",side_effect=[False,True]))
        self.authorize=Mock()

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
        self.native = self.enterContext(patch.object(wm, "_measure_geometry", return_value=None))
        self.atoms = self.enterContext(patch.object(wm, "_window_atoms", return_value=frozenset()))
        self.native_zoom = self.enterContext(patch.object(wm, "_native_zoomed", return_value=None))
        self.enterContext(patch.object(wm, "_native_window", return_value=b""))
        self.enterContext(patch.object(wm.time, "sleep"))

    def test_observation_and_existing_desired_state_do_not_resize(self):
        self.axes.return_value = frozenset({"vert", "horz"})
        self.assertEqual(wm.display_mode(self.auth), {"state": "observed", "mode": "maximized"})
        self.assertEqual(wm.display_mode(self.auth, "maximize"), {"state": "unchanged", "mode": "maximized"})
        self.axes.return_value = frozenset()
        self.assertEqual(wm.display_mode(self.auth, "restore"), {"state": "unchanged", "mode": "normal"})
        self.run.assert_not_called()

    def test_restore_checks_both_axes_and_stays_blocked_if_wm_ignores_request(self):
        self.axes.return_value = frozenset({"vert", "horz"})
        self.assertEqual(wm.display_mode(self.auth, "restore"), {
            "state": "blocked", "mode": "maximized", "reason": "window_restore_not_applied"})
        self.run.assert_called_once_with("wmctrl","-i","-r","0x11","-b","remove,maximized_vert,maximized_horz",timeout=2)

    def test_maximize_partial_state_is_not_success_then_restore_clears_it(self):
        self.axes.return_value = frozenset({"vert"})
        self.assertEqual(wm.display_mode(self.auth, "maximize"), {
            "state": "blocked", "mode": "partial", "reason": "window_maximize_not_applied"})
        self.axes.side_effect = [frozenset({"vert"}), frozenset()]
        self.assertEqual(wm.display_mode(self.auth, "restore"), {"state": "changed", "mode": "normal"})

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
        self.assertEqual(wm.display_mode(self.auth, "restore"), {"state":"changed","mode":"normal"})
        self.assertEqual(self.run.call_args_list,[
            call("wmctrl","-i","-r","0x11","-b","remove,maximized_vert,maximized_horz",timeout=2),
            call("wmctrl","-i","-r","0x11","-e","0,100,100,500,600",timeout=2),
        ])

    def test_ignoring_real_resize_reports_failed_and_preserves_maximized_label(self):
        full = wm.Geometry((0, 0, 1280, 800),(0, 0, 1280, 800),(1280, 800))
        self.enterContext(patch.object(wm,"_RESTORE_BOUNDS",wm.OrderedDict()))
        self.axes.return_value = frozenset()
        self.native.return_value = full
        self.geometry.return_value = True
        self.assertEqual(wm.display_mode(self.auth, "restore"), {
            "state":"blocked","mode":"maximized","reason":"window_restore_not_applied"})
        self.assertEqual(self.run.call_args_list[-1],
            call("wmctrl","-i","-r","0x11","-e","0,213,100,853,600",timeout=2))

    def test_translate_without_reducing_window_is_not_restore(self):
        initial = wm.Geometry((0, 0, 1280, 800),(0, 0, 1280, 800),(1280, 800))
        moved = wm.Geometry(initial.area,(20, 20, 1300, 820),initial.client_size)
        self.assertFalse(wm._shrunk(initial,moved))

    def test_native_zoom_corrects_normal_x11_then_restores_without_x11_request(self):
        self.axes.return_value = frozenset()
        self.native_zoom.return_value = True
        self.assertEqual(wm.display_mode(self.auth), {"state":"observed","mode":"maximized"})
        with patch.object(wm,"_try_native_restore",return_value=True) as restore:
            self.assertEqual(wm.display_mode(self.auth,"restore"), {"state":"changed","mode":"normal"})
        restore.assert_called_once_with(self.target)
        self.run.assert_not_called()

    def test_work_maximize_never_resizes_a_new_foreground_window(self):
        other=wm.Window(99,62,"start","다른 창")
        with self.assertRaisesRegex(NamedChatError,"task_window_changed"):
            wm.ensure_for_work(self.auth,other)
        self.run.assert_not_called()

    def test_work_maximize_falls_back_to_native_when_window_manager_is_ignored(self):
        self.axes.return_value=frozenset()
        with patch.object(wm,"_native_window",return_value=b"maximized") as native:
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
        self.axes.return_value = frozenset()
        self.geometry.return_value = True
        self.assertEqual(wm.display_mode(self.auth, "maximize"), {"state":"unchanged","mode":"maximized"})
        self.run.assert_not_called()

    def test_resize_catches_geometry_before_window_manager_atoms(self):
        self.axes.return_value = frozenset({"vert"})
        self.geometry.side_effect = [False, True]
        self.assertEqual(wm.display_mode(self.auth, "maximize"), {"state":"changed","mode":"maximized"})
        self.run.assert_called_once_with("wmctrl","-i","-r","0x11","-b",
            "add,maximized_vert,maximized_horz",timeout=2)

    def test_restore_is_not_confirmed_while_frame_still_fills_workarea(self):
        self.axes.return_value = frozenset()
        self.geometry.return_value = True
        self.assertEqual(wm.display_mode(self.auth, "restore"), {
            "state":"blocked","mode":"maximized","reason":"window_restore_not_applied"})
        self.geometry.side_effect = [True, False]
        self.assertEqual(wm.display_mode(self.auth, "restore"), {"state":"changed","mode":"normal"})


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
