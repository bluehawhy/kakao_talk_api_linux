import json
import unittest
from unittest.mock import Mock,patch
from app.uia import ownership_probe as p
from app.desktop.desktop_control import DesktopError

class OwnershipProbeTests(unittest.TestCase):
    def test_x11_metadata_does_not_log_private_title(self):
        # 목적/방법: xwininfo 원문에 제목이 있더라도 숫자·고정 범주만 반환.
        raw=b'''xwininfo: Window id: 0x22 "PRIVATE MESSAGE"
  Root window id: 0x1 (the root window)
  Parent window id: 0x9 "PRIVATE TITLE"
  Absolute upper-left X: 440
  Absolute upper-left Y: 80
  Width: 400
  Height: 640
  Class: InputOutput
  Map State: IsViewable
  Override Redirect State: no
'''
        props=b'WM_CLASS = "KakaoTalk.exe", "KakaoTalk.exe"\n_NET_WM_PID = 88\n_NET_WM_WINDOW_TYPE = _NET_WM_WINDOW_TYPE_NORMAL\n'
        with patch.object(p,"_run",side_effect=[raw,props]):
            result=p.x11_window(0x22)
        self.assertEqual(result["parent"],9)
        self.assertEqual(result["rect"],[440,80,400,640])
        self.assertEqual(result["app_class"],"kakaotalk")
        self.assertNotIn("PRIVATE",json.dumps(result))

    def test_probe_same_point_distinguishes_x11_and_win32_no_click(self):
        # 목적/방법: X11에는 대상이 없지만 Win32 hit가 맞는 경우를 각각 기록.
        node={"hwnd":3,"root":3,"parent":0,"pid":4,"rect":[0,0,400,640],"visible":1,"transparent":0}
        win={"point":[100,200],"matches":1,"foreground":node,"hit":node,"uia_native":node,
             "uia_pid":4,"uia_hit_role":50007,"uia_hit_same":0,"uia_owned":0,"uia_enabled":1,
             "uia_offscreen":0,"title_hit_owned":1}
        def run(*args,**kwargs):
            if args[:2]==("xdotool","mousemove"):
                return b""
            if args[0]=="wine":
                self.assertEqual(args[2],"probe_reviewed_owner")
                return json.dumps(win).encode()
            if args[0]=="xprop":
                return b"_NET_CLIENT_LIST_STACKING = 0x2"
            raise AssertionError(args)
        with patch.object(p,"_run",side_effect=run) as commands, \
             patch.object(p,"_pointer_path",side_effect=[((1,1),(1,)),((100,200),(1,9)),((100,200),(1,9))]), \
             patch.object(p,"x11_window",side_effect=lambda x:{"xid":x,"parent":1}):
            proof=p.inspect(2,(100,200),"82,114,320,70,50007",Mock())
        self.assertFalse(proof["x11"]["target_in_path"])
        self.assertTrue(proof["win32"]["title_hit_owned"])
        self.assertEqual([x.args[0] for x in commands.call_args_list],["xdotool","wine","xprop"])

    def test_release_only_verified_fullscreen_wine_clip_and_recheck_x11(self):
        # 목적/방법: Wine desktop clip XID가 정확히 확인되고 X11 실제 경로가
        # 돌아온 경우만 복구 성공. 버튼 클릭·창 강제 unmap은 없음.
        point=(598,216)
        cover={"root":1,"parent":1,"rect":[0,0,1280,800],"class":"InputOnly",
               "map":"IsViewable","override":"yes"}
        root={"rect":[0,0,1280,800]}
        with patch.object(p,"_pointer_path",side_effect=[(point,(1,9)),(point,(1,9)),(point,(1,2))]), \
             patch.object(p,"x11_window",side_effect=[cover,root]), \
             patch.object(p,"_run",return_value=b"clip_ids 2 9\nclip_release_requested\n") as run:
            self.assertTrue(p.release_matching_clip(2,point,Mock()))
        run.assert_called_once_with("wine","/opt/kakao/kakao-accessibility.exe",
            "release_verified_clip","채팅","2,9,598,216",timeout=4,expected_xid=2)

    def test_foreign_or_nonfullscreen_overlay_is_never_released(self):
        # 목적/방법: 일반 InputOutput 팝업, 다른 Wine property의 XID 등은
        # ClipCursor 호출 대상이 아니며 성공 상태로 만들지 않는다.
        point=(598,216)
        cover={"root":1,"parent":1,"rect":[0,0,1280,800],"class":"InputOnly",
               "map":"IsViewable","override":"yes"}
        root={"rect":[0,0,1280,800]}
        for invalid in ({"class":"InputOutput"},{"rect":[0,0,200,100]},{"override":"no"}):
            with patch.object(p,"_pointer_path",return_value=(point,(1,9))), \
                 patch.object(p,"x11_window",side_effect=[{**cover,**invalid},root]),patch.object(p,"_run") as run:
                self.assertFalse(p.release_matching_clip(2,point,Mock()))
            run.assert_not_called()
        with patch.object(p,"_pointer_path",return_value=(point,(1,9))), \
             patch.object(p,"x11_window",side_effect=[cover,root]), \
             patch.object(p,"_run",return_value=b"clip_ids 2 10\nnot_wine_clip\n") as run:
            self.assertFalse(p.release_matching_clip(2,point,Mock()))
        run.assert_called_once()

    def stale_clip_fixture(self):
        point=(598,216)
        cover={"root":1,"parent":1,"rect":[0,0,1280,800],"class":"InputOnly",
               "map":"IsViewable","override":"yes"}
        return point,cover,{"rect":cover["rect"]}

    def test_stale_verified_clip_unmaps_only_exact_id_once(self):
        # 목적/방법: 방 복구는 정확한 네이티브 제목, 읽기 전용 재증명과
        # 원래 overlay ID에 대한 단 한 번의 unmap을 사용한다.
        point,cover,root=self.stale_clip_fixture()
        blocked=(point,(1,9))
        with patch.object(p,"_pointer_path",side_effect=[blocked]*9+[(point,(1,2))]), \
             patch.object(p,"x11_window",side_effect=[cover,root,cover,root,{**cover,"map":"IsUnMapped"}]), \
             patch.object(p,"_run",side_effect=[b"clip_ids 2 9\nclip_release_requested\n",
                                               b"clip_ids 2 9\nclip_state_verified\n"]) as run, \
             patch.object(p,"_unmap_same_clip",return_value=True) as unmap,patch.object(p.time,"sleep"):
            self.assertTrue(p.release_matching_clip(2,point,Mock(),room_title="본인🩷"))
        self.assertEqual([c.args[2:4] for c in run.call_args_list],
                         [("release_verified_room_clip","본인🩷"),("probe_verified_room_clip","본인🩷")])
        unmap.assert_called_once_with(1,9,point,cover["rect"])

    def test_late_natural_recovery_never_unmaps(self):
        # 목적/방법: 폴링 직후 또는 네이티브 재증명 직후 자연 해제되면
        # 정확한 포인터 경로를 성공으로 인정하며 unmap 하지 않는다.
        point,cover,root=self.stale_clip_fixture()
        blocked=(point,(1,9))
        for blocked_count in (7,8):
            with self.subTest(blocked_count=blocked_count), \
                 patch.object(p,"_pointer_path",side_effect=[blocked]*blocked_count+[(point,(1,2))]), \
                 patch.object(p,"x11_window",side_effect=[cover,root,cover,root]), \
                 patch.object(p,"_run",side_effect=[b"clip_ids 2 9\nclip_release_requested\n",
                                                   b"clip_ids 2 9\nclip_state_verified\n"]) as run, \
                 patch.object(p,"_unmap_same_clip") as unmap,patch.object(p.time,"sleep"):
                self.assertTrue(p.release_matching_clip(2,point,Mock()))
                self.assertEqual(run.call_count,blocked_count-6)
                unmap.assert_not_called()

    def test_stale_clip_stops_when_second_native_proof_differs(self):
        # 목적/방법: 재증명이 다른 XID 또는 캡처 상태 미확인이면 unmap 금지.
        point,cover,root=self.stale_clip_fixture()
        for bad in (b"clip_ids 2 10\nnot_wine_clip\n",b"clip_ids 2 9\nclip_state_unverified\n"):
            with patch.object(p,"_pointer_path",return_value=(point,(1,9))), \
                 patch.object(p,"x11_window",side_effect=[cover,root,cover,root]), \
                 patch.object(p,"_run",side_effect=[b"clip_ids 2 9\nclip_release_requested\n",bad]) as run, \
                 patch.object(p,"_unmap_same_clip") as unmap,patch.object(p.time,"sleep"):
                self.assertFalse(p.release_matching_clip(2,point,Mock()))
                self.assertEqual(run.call_args.args[2],"probe_verified_clip")
                unmap.assert_not_called()

    def test_changed_cover_or_pointer_never_unmaps(self):
        # 목적/방법: 다른 창이 나타나거나 포인터를 옮기면 전역 캡처를 더 건드리지 않는다.
        point,cover,root=self.stale_clip_fixture()
        blocked=(point,(1,9))
        variants=[([blocked]*8+[(point,(1,10))],[cover,root,cover,root]),
                  ([blocked]*8+[((point[0]+1,point[1]),(1,9))],[cover,root,cover,root]),
                  ([blocked]*9,[cover,root,{**cover,"class":"InputOutput"}])]
        for paths,windows in variants:
            with patch.object(p,"_pointer_path",side_effect=paths), \
                 patch.object(p,"x11_window",side_effect=windows), \
                 patch.object(p,"_run",side_effect=[b"clip_ids 2 9\nclip_release_requested\n",
                                                   b"clip_ids 2 9\nclip_state_verified\n"]), \
                 patch.object(p,"_unmap_same_clip") as unmap,patch.object(p.time,"sleep"):
                self.assertFalse(p.release_matching_clip(2,point,Mock()))
                unmap.assert_not_called()

    def test_missing_geometry_is_not_fullscreen_proof(self):
        # 목적/방법: 파싱 실패로 overlay와 root의 위치가 모두 비어 있어도 같은 크기로 보지 않는다.
        point,cover,root=self.stale_clip_fixture()
        with patch.object(p,"_pointer_path",return_value=(point,(1,9))), \
             patch.object(p,"x11_window",side_effect=[{**cover,"rect":[None]*4},{**root,"rect":[None]*4}]), \
             patch.object(p,"_run") as run:
            self.assertFalse(p.release_matching_clip(2,point,Mock()))
        run.assert_not_called()

    def test_stale_clip_unmap_without_recovered_path_fails_closed(self):
        # 목적/방법: unmap 명령 성공만으로 클릭을 허용하지 않고 실제 경로 복원을 확인한다.
        point,cover,root=self.stale_clip_fixture()
        with patch.object(p,"_pointer_path",return_value=(point,(1,9))), \
             patch.object(p,"x11_window",side_effect=[cover,root,cover,root]), \
             patch.object(p,"_run",side_effect=[b"clip_ids 2 9\nclip_release_requested\n",
                                               b"clip_ids 2 9\nclip_state_verified\n"]), \
             patch.object(p,"_unmap_same_clip",return_value=True) as unmap,patch.object(p.time,"sleep"):
            self.assertFalse(p.release_matching_clip(2,point,Mock()))
        unmap.assert_called_once()

    def test_clip_recovery_scope_has_a_single_attempt(self):
        # 목적/방법: 실패하더라도 같은 요청에서 두 번째 복구 호출을 하지 않는다.
        recovery=p.ClipRecovery(room_title="검증된 방")
        guard=Mock()
        with patch.object(p,"release_matching_clip",return_value=False) as release:
            self.assertFalse(recovery.attempt(42,(10,10),guard))
            self.assertFalse(recovery.attempt(42,(20,10),guard))
        release.assert_called_once_with(42,(10,10),guard,room_title="검증된 방")

    def test_final_atomic_x11_unmap_rejects_new_popup_or_held_mouse(self):
        # 목적/방법: 마지막 X11 서버 재검증에서 실제 경로·창 클래스·버튼
        # 상태를 검사하고 다른 창이 끼거나 드래그 중이면 unmap 하지 않는다.
        point=(598,216)
        for variant in ("valid","other_child","other_class","held_button"):
            with self.subTest(variant=variant):
                lib=Mock()
                lib.XDefaultRootWindow.return_value=1
                def query(connection,window,root,child,x,y,wx,wy,mask):
                    root._obj.value=1
                    child._obj.value=(10 if variant=="other_child" else 9) if window==1 else 0
                    x._obj.value,y._obj.value=point
                    mask._obj.value=0x100 if variant=="held_button" else 0
                    return 1
                def attributes(connection,window,ptr):
                    data=ptr._obj
                    data.root=1
                    data.width=1280
                    data.height=800
                    data.window_class=1 if variant=="other_class" else 2
                    data.map_state=2
                    data.override_redirect=1
                    return 1
                lib.XQueryPointer.side_effect=query
                lib.XGetWindowAttributes.side_effect=attributes
                with patch.dict("os.environ",{"DISPLAY":":99"}),patch.object(p.ctypes,"CDLL",return_value=lib):
                    self.assertEqual(p._unmap_same_clip(1,9,point,[0,0,1280,800]),variant=="valid")
                lib.XUngrabServer.assert_called_once()
                lib.XCloseDisplay.assert_called_once()
                if variant=="valid":
                    lib.XUnmapWindow.assert_called_once_with(lib.XOpenDisplay.return_value,9)
                else:
                    lib.XUnmapWindow.assert_not_called()

    def test_parse_rejects_unexpected_private_field(self):
        # 목적/방법: 네이티브 응답이 계약과 다르면 로그로 원문을 흘리지 않는다.
        with self.assertRaises(ValueError):
            p.parse_win32(b'{"point":[1,2],"title":"private"}',(1,2))
