import json
import unittest
from unittest.mock import Mock,patch
from app import ownership_probe as p
from app.desktop_control import DesktopError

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
            "release_verified_clip","채팅","2,9,598,216",timeout=4)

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

    def test_stale_verified_clip_unmaps_only_exact_id_once(self):
        # 목적/방법: 정상 ClipCursor 해제 성공 후에도 같은 입력 전용 창이
        # 남아 있으면 Wine과 X11의 소유권을 다시 확인한 뒤 그 XID만 해제한다.
        point=(598,216)
        cover={"root":1,"parent":1,"rect":[0,0,1280,800],"class":"InputOnly",
               "map":"IsViewable","override":"yes"}
        root={"rect":[0,0,1280,800]}
        blocked=(point,(1,9))
        receipt=b"clip_ids 2 9\nclip_release_requested\n"
        with patch.object(p,"_pointer_path",side_effect=[blocked]*9+[(point,(1,2))]), \
             patch.object(p,"x11_window",side_effect=[cover,root,cover,root,cover,{**cover,"map":"IsUnMapped"}]), \
             patch.object(p,"_run",side_effect=[receipt,receipt,b""]) as run, \
             patch.object(p.time,"sleep"):
            self.assertTrue(p.release_matching_clip(2,point,Mock()))
        self.assertEqual(run.call_count,3)
        run.assert_called_with("xdotool","windowunmap","9",timeout=2)

    def test_stale_clip_stops_when_second_native_proof_differs(self):
        # 목적/방법: 두 번째 Wine 소유권/상태 확인 불일치 시 X11 unmap 금지.
        point=(598,216)
        cover={"root":1,"parent":1,"rect":[0,0,1280,800],"class":"InputOnly",
               "map":"IsViewable","override":"yes"}
        root={"rect":[0,0,1280,800]}
        receipt=b"clip_ids 2 9\nclip_release_requested\n"
        for bad in (b"clip_ids 2 10\nnot_wine_clip\n",
                    b"clip_ids 2 9\nclip_state_unverified\n"):
            with patch.object(p,"_pointer_path",return_value=(point,(1,9))), \
                 patch.object(p,"x11_window",side_effect=[cover,root,cover,root]), \
                 patch.object(p,"_run",side_effect=[receipt,bad]) as run, \
                 patch.object(p.time,"sleep"):
                self.assertFalse(p.release_matching_clip(2,point,Mock()))
            self.assertEqual(run.call_count,2)

    def test_stale_clip_stops_when_cover_changes(self):
        # 목적/방법: 처음 확인한 X11 창 속성이 달라지면 재해제도 금지.
        point=(598,216)
        cover={"root":1,"parent":1,"rect":[0,0,1280,800],"class":"InputOnly",
               "map":"IsViewable","override":"yes"}
        root={"rect":[0,0,1280,800]}
        with patch.object(p,"_pointer_path",return_value=(point,(1,9))), \
             patch.object(p,"x11_window",side_effect=[cover,root,{**cover,"class":"InputOutput"}]), \
             patch.object(p,"_run",return_value=b"clip_ids 2 9\nclip_release_requested\n") as run, \
             patch.object(p.time,"sleep"):
            self.assertFalse(p.release_matching_clip(2,point,Mock()))
        run.assert_called_once()

    def test_stale_clip_unmap_without_recovered_path_fails_closed(self):
        # 목적/방법: unmap 요청 성공만으로 클릭 허용하지 않고 경로 복원 확인.
        point=(598,216)
        cover={"root":1,"parent":1,"rect":[0,0,1280,800],"class":"InputOnly",
               "map":"IsViewable","override":"yes"}
        root={"rect":[0,0,1280,800]}
        receipt=b"clip_ids 2 9\nclip_release_requested\n"
        with patch.object(p,"_pointer_path",return_value=(point,(1,9))), \
             patch.object(p,"x11_window",side_effect=[cover,root,cover,root,cover]), \
             patch.object(p,"_run",side_effect=[receipt,receipt,b""]) as run, \
             patch.object(p.time,"sleep"):
            self.assertFalse(p.release_matching_clip(2,point,Mock()))
        self.assertEqual(run.call_count,3)

    def test_parse_rejects_unexpected_private_field(self):
        # 목적/방법: 네이티브 응답이 계약과 다르면 로그로 원문을 흘리지 않는다.
        with self.assertRaises(ValueError):
            p.parse_win32(b'{"point":[1,2],"title":"private"}',(1,2))
