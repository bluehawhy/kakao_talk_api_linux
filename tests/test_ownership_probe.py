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

    def test_parse_rejects_unexpected_private_field(self):
        # 목적/방법: 네이티브 응답이 계약과 다르면 로그로 원문을 흘리지 않는다.
        with self.assertRaises(ValueError):
            p.parse_win32(b'{"point":[1,2],"title":"private"}',(1,2))
