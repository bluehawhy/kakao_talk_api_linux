"""Render recovery tests use only synthetic images and verify no private input."""
import base64
from contextlib import nullcontext
from io import BytesIO
import unittest
from unittest.mock import Mock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app import accessibility_navigation as nav, main
from app.closed_room_target import Shell
from app.internal_draft import Focus
from app.window_render import chat_surface_visible, room_render_evidence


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

    def test_actual_navigation_route_recovers_one_blank_without_click(self):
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
             patch.object(nav,"DesktopControl",return_value=desktop), \
             patch.object(nav,"desktop_transaction",return_value=nullcontext()), \
             patch.object(nav,"_run",return_value=b"10"), \
             patch.object(nav,"shell_identity",side_effect=[shell,shell,maxed,maxed]), \
             patch.object(nav,"_geometry",side_effect=lambda s:(0,0,s.width,s.height)), \
             patch.object(nav,"_observe",side_effect=[frame((400,640),"wallet"),frame((1280,800),"main")]), \
             patch.object(nav,"visually_chat",return_value=True),patch.object(nav.time,"sleep"), \
             patch.object(nav.window_maximize,"display_mode",
                          return_value={"state":"changed","mode":"maximized"}) as maximize:
            client=TestClient(main.app)
            path="/v1/desktop/chat-send/navigation"
            self.assertEqual(client.post(path,json={"action":"chat_tab"}).status_code,401)
            result=client.post(path,json={"action":"chat_tab"},headers={"Authorization":"Bearer fixture"})
            self.assertEqual(result.json(),{"state":"already_verified","action":"chat_tab"})
        maximize.assert_called_once()
        self.assertEqual(maximize.call_args.kwargs["expected"],nav.window_maximize.Window(10,20,"5","카카오톡"))
        desktop.click.assert_not_called()
        desktop.press.assert_not_called()

    def test_recovery_blocks_failed_maximize_and_wrong_window(self):
        # 목적/방법: 창 정체성이 바뀌거나 최대화가 거절되면 픽셀/검색/입력으로 넘어가지 않는다.
        shell=Shell(10,20,"5","카카오톡",400,640)
        other=Shell(10,21,"6","카카오톡",400,640)
        for identities,status in (([other],{"mode":"maximized","state":"changed"}),
                                  ([shell,other],{"mode":"maximized","state":"changed"}),
                                  ([shell],{"mode":"normal","state":"blocked"})):
            observe=Mock()
            recovery=nav.MainRenderRecovery(shell,Mock(),observe)
            with self.subTest(identities=identities,status=status), \
                 patch.object(nav,"shell_identity",side_effect=identities),patch.object(nav.time,"sleep"), \
                 patch.object(nav.window_maximize,"display_mode",return_value=status) as maximize:
                self.assertIsNone(recovery())
                self.assertIsNone(recovery())
                self.assertLessEqual(maximize.call_count,1)
            observe.assert_not_called()
