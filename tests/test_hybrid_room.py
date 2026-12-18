"""QA of shared UIA geometry and exact OCR verification."""
import base64
from io import BytesIO
import unittest
from unittest.mock import Mock, patch
from contextlib import nullcontext
from app.closed_room_target import Shell

from PIL import Image

from app import hybrid_room as h
from app.internal_draft import Focus
from app.named_chat import NamedChatError
from app.screen_ocr import Word


def snapshot(*rows):
    buf=BytesIO()
    Image.new("RGB",(400,640),"white").save(buf,format="PNG")
    return {"bounds":[0,0,400,640],"rows":[list(r) for r in rows],
            "png":base64.b64encode(buf.getvalue()).decode()}


def row(i=1,flags=8192|48,label=5):
    return [i,70,122+(i-1)*60,320,60,50007,1,1,label,0,flags]


class HybridRoomTests(unittest.TestCase):
    def test_ocr_exact_name_not_similarity(self):
        # 목적: 제목 OCR은 정확한 이름만 허용하고 유사 이름을 차단한다.
        # 방법: 이름 끝 한 글자가 다른 후보와 올바른 후보를 각각 공급한다.
        img=Image.new("RGB",(120,40),"white")
        with patch.object(h,"_ocr",return_value=[[Word("합성(나비스)",90,1,1,60,15)]]):
            self.assertTrue(h._exact_ocr(img,(0,0,120,40),"합성(나비스)"))
            self.assertFalse(h._exact_ocr(img,(0,0,120,40),"합성(나비)"))

    def test_unique_structural_row_uses_ocr(self):
        # 목적: UIA 이름이 미노출이면 해당 행의 OCR만 사용한다.
        # 방법: 역할, hit가 확인된 유일 행을 정확한 OCR과 연결한다.
        data=snapshot(row())
        with patch.object(h,"_ocr_names",return_value={"합성방"}) as ocr:
            self.assertEqual(h._row(data,"합성방"),row())
            ocr.assert_called_once()
        with patch.object(h,"_ocr_names",return_value=set()):
            with self.assertRaisesRegex(NamedChatError,"hybrid_result_unverified"):
                h._row(data,"합성방")

    def test_duplicate_rows_even_if_only_one_exact_block(self):
        # 목적: 동명 또는 추가 후보를 자동 선택하지 않는다.
        # 방법: 두 행 중 하나만 정확한 UIA 제목일 때도 차단한다.
        d=snapshot(row(flags=2048|65536|48,label=4),row(2))
        with patch.object(h,"_ocr_names",return_value={"합성방"}):
            with self.assertRaisesRegex(NamedChatError,"room_ambiguous"):
                h._row(d,"합성방")

    def test_exact_uia_supports_emoji_not_blind_ocr_guess(self):
        # 목적: OCR이 이모지를 못 읽어도 정확한 접근성 이름으로 검증 가능.
        # 방법: UIA에서 정확한 이름 flag가 반환된 경우에만 허용.
        target=row(flags=2048|65536|48,label=4)
        with patch.object(h,"_exact_ocr",return_value=False):
            self.assertEqual(h._row(snapshot(target),"합성🩷"),target)

    def test_distinct_participant_search_result_can_be_disambiguated(self):
        # 목적: 참여자 검색에서 다른 제목의 단체방은 정확한 대상과 구분한다.
        # 방법: 한 행만 접근성 제목 일치, 다른 행은 명백한 OCR 이름으로 구별한다.
        target=row(flags=2048|65536|48,label=4)
        with patch.object(h,"_ocr_names",return_value={"다른 단체방"}):
            self.assertEqual(h._row(snapshot(target,row(2)),"합성방"),target)

    def test_strict_room_requires_exact_accessible_name_without_ocr(self):
        # 목적: 접근성 전용 경로에선 이름 미확인 행을 OCR로 보완하지 않는다.
        # 방법: 구조 요소만 있고 정확한 Name이 없는 후보를 제공.
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        data=snapshot(row())
        with patch.object(room,"prepare_search",return_value=(Mock(),data,False)),patch.object(h,"_ocr_names") as ocr,patch.object(room,"select_open") as select:
            with self.assertRaisesRegex(NamedChatError,"strict_uia_room_unverified"):
                room.open_accessibility("합성방",authorize=Mock())
            ocr.assert_not_called();select.assert_not_called()

    def test_prefix_candidate_is_not_exact_name(self):
        # 목적/방법: 앞부분만 일치하는 기존 2048 플래그는 접근성 전용 전송 근거가 되지 않는다.
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        data=snapshot(row(flags=2048|48,label=4))
        with patch.object(room,"prepare_search",return_value=(Mock(),data,False)),patch.object(room,"select_open") as select:
            with self.assertRaisesRegex(NamedChatError,"strict_uia_room_unverified"):
                room.open_accessibility("합성방",authorize=Mock())
            select.assert_not_called()
        # 기존 후보 플래그가 있어도 OCR의 공백/괄호/이모지가 다르면 자동 선택하지 않는다.
        for actual in ("합성 방", "합성방(다른 이름)", "합성방🩷"):
            with patch.object(h,"_ocr_names",return_value={actual}):
                with self.assertRaisesRegex(NamedChatError,"hybrid_result_unverified"):
                    h._row(data,"합성방")

    def test_nonowned_row_never_selected(self):
        # 목적: 다른 창이 가린 위치를 클릭하지 않는다.
        # 방법: hit root/PID가 없는 행을 주입.
        with self.assertRaisesRegex(NamedChatError,"hybrid_result_unverified"):
            h._row(snapshot(row(flags=8192)),"합성방")

    def test_search_replaces_verified_edit_without_placeholder_ocr(self):
        # 목적: UIA로 식별된 검색 입력칸에서는 흐린 빈칸 OCR에 의존하지 않는다.
        # 방법: 값 미지원 Edit를 모의하고 검색어 교체, 붙여넣기, 화면 재확인을 검증.
        desktop,native=Mock(),Mock()
        room=h.HybridRoom(desktop=desktop,native=native)
        shell=Shell(1,2,"3","카카오톡",400,640)
        edit=[1,122,83,164,19,50004,1,1,0,0,48]
        data=snapshot(edit)
        with patch.object(h,"_main_shell",return_value=shell),patch.object(room,"_observe",return_value=data),patch.object(room,"_click_main") as click,patch.object(room,"_guard_shell"),patch.object(h.nav,"_header",return_value=True),patch.object(h.nav,"_refresh_logical_chat",return_value=(data,True)),patch.object(h.nav,"_search_edit",return_value=True),patch.object(h.nav,"target",return_value=edit),patch.object(h,"temporary_clipboard",return_value=nullcontext()),patch.object(h.AutoSelfRoom,"repaint"),patch.object(h.time,"sleep"):
            self.assertTrue(room.prepare_search("합성방",authorize=Mock())[2])
            click.assert_called_once()
            self.assertEqual([c.args[0] for c in desktop.press.call_args_list],["ctrl+a","ctrl+v"])

    def test_strict_unnamed_search_uses_shortcut_not_ocr(self):
        # 목적: 접근성 이름이 없는 검색 버튼 대신 검증된 메인 창 단축키 사용.
        # 방법: 검색 Edit가 처음엔 없고 단축키 후 나타나는 UIA 트리 모의.
        desktop,native=Mock(),Mock()
        room=h.HybridRoom(desktop=desktop,native=native)
        shell=Shell(1,2,"3","카카오톡",400,640)
        edit=[1,122,83,164,19,50004,1,1,0,0,48|16384]
        before=snapshot();after=snapshot(edit)
        with patch.object(h,"_main_shell",return_value=shell),patch.object(room,"_observe",side_effect=[before,after,after]),patch.object(room,"_click_main"),patch.object(room,"_guard_shell"),patch.object(h.nav,"_header",return_value=True),patch.object(h.nav,"_search_edit",side_effect=lambda data:bool(data["rows"])),patch.object(h.nav,"target",return_value=edit),patch.object(h,"temporary_clipboard",return_value=nullcontext()),patch.object(h.AutoSelfRoom,"repaint"),patch.object(h.time,"sleep"),patch.object(h,"_ocr_names") as ocr:
            self.assertTrue(room.prepare_search("합성방",authorize=Mock(),strict=True)[2])
            native.shortcut.assert_called_once_with(shell)
            ocr.assert_not_called()

    def test_nonempty_composer_blocks_paste(self):
        # 목적: 기존 초안을 덮거나 합쳐 보내지 않는다.
        # 방법: 접근성 비어있지 않음 flag의 composer 모의.
        control=Mock(); room=h.HybridRoom(desktop=control,native=Mock())
        focus=Focus(42,42,"합성방",5,"22")
        edit=[1,10,500,350,100,50004,1,1,0,0,1024|48]
        with patch.object(room,"_snapshot_room",return_value=({},edit,Image.new("RGB",(350,100)))),patch.object(h,"paste_draft") as paste:
            with self.assertRaisesRegex(NamedChatError,"hybrid_composer_not_empty"):
                room.paste(focus,"합성",authorize=Mock())
            paste.assert_not_called()

    def test_failed_exact_readback_and_ocr_blocks_dispatch(self):
        # 목적: 본문을 클립보드나 OCR로 확인하지 못하면 Enter를 누르지 않는다.
        # 방법: 두 검증 모두 실패시키고 실제 입력 호출 없음을 확인.
        control=Mock(); room=h.HybridRoom(desktop=control,native=Mock())
        focus=Focus(42,42,"합성방",5,"22")
        edit=[1,10,500,350,100,50004,1,1,0,0,1024|48]
        result=({},edit,Image.new("RGB",(350,100)))
        with patch.object(room,"_snapshot_room",return_value=result),patch.object(room,"_click_composer"),patch.object(h,"verify_test_draft",side_effect=h.DesktopError("copy")),patch.object(h,"_exact_ocr",return_value=False):
            guard=Mock()
            with self.assertRaisesRegex(NamedChatError,"hybrid_draft_unverified"):
                room.send(focus,"합성",authorize=Mock(),before_dispatch=guard)
            guard.assert_not_called();control.press.assert_not_called()
