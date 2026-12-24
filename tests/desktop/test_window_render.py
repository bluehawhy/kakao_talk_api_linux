"""Render recovery tests use only synthetic images and verify no private input."""
import base64
import json
from contextlib import nullcontext
from io import BytesIO
import unittest
from unittest.mock import Mock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.uia import accessibility_navigation as nav
from app import main
from app.handler.closed_room_target import Shell
from app.handler.internal_draft import Focus
from app.desktop.window_render import chat_surface_visible, room_render_evidence


def img(kind, w=400, h=640):
    image=Image.new("RGB",(w,h),"white")
    draw=ImageDraw.Draw(image)
    if kind=="wallet":
        draw.rounded_rectangle((w-100,27,w-12,52),6,fill=(245,228,86))
        draw.rectangle((w-83,34,w-58,42),fill=(70,65,52))
    elif kind=="empty_room":
        draw.rectangle((0,44,w-1,int(h*.87)),fill=(171,193,209))
    elif kind=="main":
        # Public heading marks; the list can legitimately contain no rows.
        draw.rectangle((86,36,104,46),fill=(57,57,57))
    return image


def png(image):
    out=BytesIO()
    image.save(out,format="PNG")
    return out.getvalue()


class RenderRecoveryTests(unittest.TestCase):
    def test_wallet_is_not_complete_content_and_empty_room_is_valid(self):
        # 목적/방법: 흰 바탕의 지갑 조각은 렌더 통과가 아니고, 메시지 없는 방도
        # 정상적인 파란 대화 영역과 흰 입력칸의 경계가 있으면 통과한다.
        for width,height in ((400,640),(1280,800)):
            for kind,missing in (("wallet",True),("main",False)):
                data={"bounds":[0,0,width,height],"png":base64.b64encode(png(img(kind,width,height)))}
                self.assertEqual(nav.main_render_missing(data),missing)
            self.assertFalse(chat_surface_visible(img("wallet",width,height)))
            self.assertTrue(chat_surface_visible(img("empty_room",width,height)))

    def test_room_capture_must_belong_to_the_exact_verified_foreground(self):
        # 목적/방법: 렌더된 다른 창 및 잘린 화면은 방 내용 확인에 사용하지 않는다.
        hybrid=Mock()
        focus=Focus(10,10,"합성",20,"5")
        captured=png(img("empty_room"))
        auth=Mock()
        for xid,bounds,expected in ((10,(0,0,400,640),"rendered"),
                                    (11,(0,0,400,640),"window_unverified"),
                                    (10,(0,0,399,640),"window_unverified")):
            hybrid.desktop.capture_foreground_png.return_value=(captured,bounds,(xid,"digest",0,0,400,640))
            self.assertEqual(room_render_evidence(hybrid,focus,auth),expected)
            hybrid.desktop.capture_foreground_png.assert_called_with(expected_window_id=10)
        hybrid.desktop.click.assert_not_called()
        hybrid.desktop.press.assert_not_called()

    def test_legacy_manual_navigation_recovers_one_blank_without_click(self):
        # 목적/방법: 인증된 탭 검사에서 실제 클릭 전 흰 지갑 화면이면 같은 창
        # 최대화와 새 스냅샷을 하고, 채팅 제목이 확인되면 불필요한 클릭은 생략한다.
        shell=Shell(10,20,"5","카카오톡",400,640)
        maxed=Shell(10,20,"5","카카오톡",1280,800)
        header=[11,88,36,50,25,50019,1,1,1,0,48]
        def frame(size,kind):
            data=png(img(kind,*size))
            return {"bounds":[0,0,*size],"rows":[header],"png":base64.b64encode(data)}
        desktop=Mock()
        def auth(token):
            if token!="Bearer fixture":
                raise HTTPException(401)
        with patch.object(main,"authorize_viewer_session",side_effect=auth), \
             patch.object(nav,"navigate_uia",side_effect=nav.navigate), \
             patch.object(nav,"DesktopControl",return_value=desktop), \
             patch.object(nav,"desktop_transaction",return_value=nullcontext()), \
             patch.object(nav,"_run",return_value=b"10"), \
             patch.object(nav,"shell_identity",side_effect=[shell,shell,maxed,maxed]), \
             patch.object(nav,"_geometry",side_effect=lambda s:(0,0,s.width,s.height)), \
             patch.object(nav,"_observe",side_effect=[frame((400,640),"wallet"),frame((1280,800),"main")]), \
             patch.object(nav,"visually_chat",return_value=True),patch.object(nav.time,"sleep"), \
             patch.object(nav.window_maximize,"repaint_shortcut") as maximize:
            client=TestClient(main.app)
            path="/v1/desktop/chat-send/navigation"
            self.assertEqual(client.post(path,json={"action":"chat_tab"}).status_code,401)
            result=client.post(path,json={"action":"chat_tab"},headers={"Authorization":"Bearer fixture"})
            self.assertEqual(result.json(),{"state":"already_verified","action":"chat_tab"})
        maximize.assert_called_once()
        self.assertEqual(maximize.call_args.args[1],nav.window_maximize.Window(10,20,"5","카카오톡"))
        desktop.click.assert_not_called()
        desktop.press.assert_not_called()

    def test_production_navigation_rechecks_unknown_native_state_without_click(self):
        from app.uia import automatic_navigation as active
        from app.handler import auto_self_room
        shell=Shell(10,20,"5","카카오톡",400,640)
        desktop=Mock()
        current=[shell]
        def frame(size,found):
            rows=[[11,88,36,50,25,50019,0,0,0,0,0],[22,68,114,size[0]-68,348,50008,0,0,0,0,0]] if found else []
            return json.dumps({"total":22,"bounds":[0,0,*size],"rows":rows,
                               "panel":{"xid":10,"hwnd":44,"pid":55,"nodes":[[11,2],[22,3]] if found else []}}).encode()
        receipts=[frame((400,640),False),frame((1280,800),True)]
        def resize(auth,target):
            current[0]=Shell(10,20,"5","카카오톡",1280,800)
            return True
        with patch.object(main,"authorize_viewer_session"), \
             patch.object(auto_self_room,"_main_shell",return_value=shell), \
             patch.object(nav,"DesktopControl",return_value=desktop), \
             patch.object(active,"_geometry",side_effect=lambda s:(0,0,s.width,s.height)), \
             patch.object(active,"shell_identity",side_effect=lambda *a,**k:current[0]), \
             patch.object(active,"_run",side_effect=receipts) as reader, \
             patch.object(active.window_maximize,"alternate_verified_mode",side_effect=resize) as repaint:
            result=TestClient(main.app).post("/v1/desktop/chat-send/navigation",
                  json={"action":"chat_tab"},headers={"Authorization":"Bearer fixture"})
        self.assertEqual({"state":"already_verified","action":"chat_tab"},result.json())
        repaint.assert_called_once()
        self.assertEqual(2,reader.call_count)
        desktop.screenshot_png.assert_not_called()
        desktop.click_positioned.assert_not_called()

    def test_recovery_blocks_failed_maximize_and_wrong_window(self):
        # 목적/방법: 창 정체성이 바뀌거나 최대화가 거절되면 픽셀/검색/입력으로 넘어가지 않는다.
        shell=Shell(10,20,"5","카카오톡",400,640)
        other=Shell(10,21,"6","카카오톡",400,640)
        for identities,error in (([other],None),([shell,other],None),
                                 ([shell],nav.NamedChatError("render_resize_unconfirmed"))):
            observe=Mock()
            recovery=nav.MainRenderRecovery(shell,Mock(),observe)
            with self.subTest(identities=identities,error=error), \
                 patch.object(nav,"shell_identity",side_effect=identities),patch.object(nav.time,"sleep"), \
                 patch.object(nav.window_maximize,"repaint_shortcut",side_effect=error) as maximize:
                self.assertIsNone(recovery())
                self.assertIsNone(recovery())
                self.assertLessEqual(maximize.call_count,1)
            observe.assert_not_called()


class ShortcutResizeTests(unittest.TestCase):
    # Synthetic Openbox states: real keyboard commands remain mocked.
    def setUp(self):
        from app.desktop import window_maximize as wm
        self.wm=wm
        self.auth=Mock()
        self.target=wm.Window(10,20,"5","합성")
        self.normal=wm.Geometry((0,0,1280,800),(440,80,840,720),(400,640))
        self.full=wm.Geometry((0,0,1280,800),(0,0,1280,800),(1280,800))
        self.zoomed=frozenset({"_NET_WM_STATE_MAXIMIZED_VERT","_NET_WM_STATE_MAXIMIZED_HORZ"})
        self.enterContext(patch.object(wm,"desktop_transaction",return_value=nullcontext()))
        self.foreground=self.enterContext(patch.object(wm,"foreground_kakao",return_value=self.target))
        self.atoms=self.enterContext(patch.object(wm,"_window_atoms"))
        self.geom=self.enterContext(patch.object(wm,"_safe_geometry"))
        self.key=self.enterContext(patch.object(wm,"_run"))
        self.enterContext(patch.object(wm.time,"sleep"))

    def test_normal_and_maximized_both_change_real_dimensions_and_return(self):
        # 목적/방법: 두 시작 상태 모두 다른 크기를 확인한 뒤 정확한 이전 위치와 크기로 돌아온다.
        for normal_first in (True,False):
            states=(frozenset(),self.zoomed) if normal_first else (self.zoomed,frozenset())
            sizes=(self.normal,self.full) if normal_first else (self.full,self.normal)
            self.atoms.side_effect=[*states,states[0]]
            self.geom.side_effect=[*sizes,sizes[0]]
            self.key.reset_mock()
            self.wm.repaint_shortcut(self.auth,self.target)
            self.assertEqual([c.args for c in self.key.call_args_list],
                             [("xdotool","key","--clearmodifiers","ctrl+alt+F10")]*2)

    def test_atom_change_without_pixel_resize_never_sends_second_shortcut(self):
        # 목적/방법: 최대화 플래그만 바뀌고 크기가 같으면 키를 또 보내지 않고 실패로 남긴다.
        self.atoms.side_effect=[frozenset()]+[self.zoomed]*10
        self.geom.return_value=self.normal
        with self.assertRaisesRegex(self.wm.NamedChatError,"render_resize_unconfirmed"):
            self.wm.repaint_shortcut(self.auth,self.target)
        self.key.assert_called_once()

    def test_focus_changes_after_first_key_never_restores_another_window(self):
        # 목적/방법: 첫 키 직후 다른 창으로 포커스가 바뀌면 복원 키를 다른 창에 보내지 않는다.
        self.foreground.side_effect=[self.target]*3+[self.wm.Window(11,9,"8","다른 창")]
        self.atoms.return_value=frozenset()
        self.geom.return_value=self.normal
        with self.assertRaisesRegex(self.wm.NamedChatError,"render_window_changed"):
            self.wm.repaint_shortcut(self.auth,self.target)
        self.key.assert_called_once()

    def test_geometry_after_restore_must_match_original(self):
        # 목적/방법: 정상 상태라도 위치가 바뀌었으면 이전 좌표의 재사용을 막는다.
        shifted=self.wm.Geometry(self.normal.area,(450,80,850,720),self.normal.client_size)
        self.atoms.side_effect=[frozenset(),self.zoomed]+[frozenset()]*10
        self.geom.side_effect=[self.normal,self.full]+[shifted]*10
        with self.assertRaisesRegex(self.wm.NamedChatError,"render_restore_unconfirmed"):
            self.wm.repaint_shortcut(self.auth,self.target)
        self.assertEqual(self.key.call_count,2)

    def test_openbox_binding_survives_default_xml_namespace(self):
        # 목적/방법: 실제 시작 스크립트의 XML 변환으로 중복 키를 제거하고 토글 동작을 등록한다.
        from pathlib import Path
        import subprocess
        import sys
        import tempfile
        from xml.etree import ElementTree as ET
        script=(Path(__file__).resolve().parents[2]/"docker"/"entrypoint.sh").read_text()
        code=script.split('python - "$openbox_config" <<\'PY\'\n',1)[1].split("\nPY\n",1)[0]
        for namespace in ("","http://openbox.org/3.4/rc"):
            with tempfile.TemporaryDirectory() as directory:
                config=Path(directory)/"rc.xml"
                ns_attr=f' xmlns="{namespace}"' if namespace else ""
                config.write_text(f'<openbox_config{ns_attr}><keyboard><keybind key="C-A-F10">'
                                  '<action name="Close"/></keybind></keyboard></openbox_config>')
                subprocess.run([sys.executable,"-c",code,str(config)],check=True)
                root=ET.parse(config).getroot()
                ns="{"+namespace+"}" if namespace else ""
                binds=root.findall(f"{ns}keyboard/{ns}keybind[@key='C-A-F10']")
                self.assertEqual(len(binds),1)
                self.assertEqual(binds[0].find(ns+"action").get("name"),"ToggleMaximize")
