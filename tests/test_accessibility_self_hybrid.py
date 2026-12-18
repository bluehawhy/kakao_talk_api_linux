"""Synthetic self-chat access checks. No actual messages or Wine access."""
from contextlib import nullcontext
import base64
from io import BytesIO
import unittest
from unittest.mock import Mock,patch

from PIL import Image
from app import accessibility_self_hybrid as h
from app.closed_room_target import Shell
from app.internal_draft import Focus
from app.desktop_control import DesktopError
from app.internal_room_target import RoomTargetError

NAME="ㅁㅅㅋㅋ"


def png():
    out=BytesIO()
    Image.new("RGB",(400,640),"white").save(out,format="PNG")
    return out.getvalue()


class HybridSelfTests(unittest.TestCase):
    def setUp(self):
        self.ledger=Mock()
        self.ledger.read.return_value=None
        self.service=h.HybridSelf(self.ledger)
        self.session="Bearer one"
        self.shell=Shell(10,20,"5","카카오톡",400,640)
        self.room=Focus(11,11,NAME,20,"5")
        self.row=[20,82,158,304,70,50007,0,1,4,0,48|2048|4096]
        self.edit=[16,122,83,164,19,50004,0,1,0,0,48]
        self.header=[11,88,36,50,25,50019,0,1,1,0,48]
        self.data={"bounds":[0,0,400,640],"total":30,"rows":[self.row,self.edit,self.header],"png":base64.b64encode(png()).decode()}
        self.composer=[9,30,480,340,115,50004,0,1,0,0,48]
        self.room_data={**self.data,"rows":[self.composer]}
        self.enterContext(patch.object(h,"_owner",return_value=NAME))
        self.enterContext(patch.object(h,"desktop_transaction",return_value=nullcontext()))
        self.enterContext(patch.object(h,"_run",return_value=b"10"))
        self.enterContext(patch.object(h,"shell_identity",return_value=self.shell))
        self.enterContext(patch.object(h,"assert_unique_room"))
        self.control=Mock()
        self.control.screenshot_png.return_value=png()
        self.enterContext(patch.object(h,"DesktopControl",return_value=self.control))

    def test_only_unique_accessible_owner_row_issues_ticket(self):
        # 목적/방법: 다른 방이나 중복된 이름에는 본인 방 열기 토큰을 발급하지 않는다.
        self.assertTrue(self.service.preview_open(self.session,self.data))
        other=[*self.row[:8],3,0,48]
        self.assertIsNone(self.service.preview_open(self.session,{**self.data,"rows":[other,self.edit,self.header]}))
        self.assertIsNone(self.service.preview_open(self.session,{**self.data,"rows":[self.row,[21,*self.row[1:]],self.edit,self.header]}))

    def test_single_unnamed_accessible_row_requires_visual_ticket(self):
        # 목적/방법: 이름 미제공의 유일한 목록행에 한해 시각 확인 토큰을 발급한다.
        row=[20,82,158,304,70,50007,0,1,5,0,48|8192]
        data={**self.data,"rows":[row,self.edit,self.header]}
        self.assertTrue(self.service.preview_open(self.session,data))
        other=[21,82,228,304,70,50007,0,0,0,0,0]
        self.assertIsNone(self.service.preview_open(self.session,{**data,"rows":[row,other,self.edit,self.header]}))

    def test_open_uses_verified_owner_row_then_new_exact_window(self):
        # 목적/방법: 접근성 후보에서 계산한 위치를 기존 서버 더블클릭에 넘기고 새 창을 검증한다.
        token=self.service.preview_open(self.session,self.data)
        with patch.object(h,"_unique_candidate",side_effect=RoomTargetError("room_not_found")),patch.object(h.nav,"_observe",return_value=self.data),patch.object(h,"NativeSearch") as native,patch.object(h,"verified_new_foreground",return_value=self.room):
            self.assertEqual(self.service.open(self.session,token,Mock())["state"],"self_opened")
        native.return_value.choose.assert_called_once_with(self.shell,(234,193),2)
        self.assertEqual(self.service.opened[1],self.room)

    def test_send_requires_own_draft_and_single_use_ticket(self):
        # 목적/방법: 테스트 문구의 시각 확인 토큰은 확정된 본인 방과 기존 입력에만 연결된다.
        with patch.object(self.service,"_room_snapshot",return_value=(self.room,self.room_data,self.composer)),patch.object(self.service,"_focus",return_value=self.room),patch.object(h.WebChatSend,"_fingerprint",return_value="fixed"),patch.object(self.service,"repaint_room"):
            with self.assertRaisesRegex(DesktopError,"draft_proof_required"):
                self.service.preview_composer(self.session,Mock(),"send")
            self.service.drafted=(h._hash(self.session),self.room)
            ticket=self.service.preview_composer(self.session,Mock(),"send")["ticket"]
            self.assertEqual(self.service.send(self.session,ticket,"id",Mock())["state"],"dispatched_unconfirmed")
            self.control.press.assert_called_once_with("Return")
            self.ledger.change.assert_any_call("id","prepared","dispatching")
            self.ledger.read.return_value=("fixed","dispatched_unconfirmed")
            self.assertEqual(self.service.send(self.session,ticket,"id",Mock())["state"],"dispatched_unconfirmed")
            self.control.press.assert_called_once()

    def test_repaint_preserves_exact_room_identity(self):
        # 목적/방법: 실제 입력이 보이지 않을 때 동일 창만 최소화·복원하고 추가 입력은 하지 않는다.
        with patch.object(self.service,"_focus",return_value=self.room),patch.object(h,"_unique_candidate",return_value=self.room),patch.object(h,"_run") as run,patch.object(h.time,"sleep"):
            self.service.repaint_room(self.session,Mock())
        run.assert_called_once_with("xdotool","windowminimize",str(self.room.window),timeout=1)
        self.control.activate_window.assert_called_once_with(self.room.window)
        self.control.press.assert_not_called()

    def test_nonempty_composer_blocks_draft(self):
        # 목적/방법: 다른 초안이 보이는 값이면 새로운 테스트 문구를 덮어쓰지 않는다.
        row=[*self.composer[:-1],48|1024]
        with patch.object(self.service,"_room_snapshot",return_value=(self.room,self.room_data,row)):
            with self.assertRaisesRegex(DesktopError,"not_empty"):
                self.service.preview_composer(self.session,Mock(),"draft")
        self.control.press.assert_not_called()
