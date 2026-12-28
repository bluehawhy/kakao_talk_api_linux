"""QA of shared UIA geometry and exact OCR verification."""
import base64
import json
from io import BytesIO
import unittest
from unittest.mock import ANY,Mock, patch
from contextlib import nullcontext
from app.handler.closed_room_target import Shell

from PIL import Image, ImageDraw

from app.handler import hybrid_room as h
from app.handler.internal_draft import Focus
from app.handler.named_chat import NamedChatError
from app.ocr.screen_ocr import Word


def snapshot(*rows,painted=True):
    buf=BytesIO()
    image=Image.new("RGB",(400,640),"white")
    if painted:
        ImageDraw.Draw(image).rectangle((88,37,104,45),fill=(60,60,60))
    image.save(buf,format="PNG")
    return {"bounds":[0,0,400,640],"rows":[list(r) for r in rows],
            "png":base64.b64encode(buf.getvalue()).decode()}


def row(i=1,flags=8192|48,label=5):
    return [i,70,122+(i-1)*60,320,60,50007,1,1,label,0,flags]


class HybridRoomTests(unittest.TestCase):
    def test_reviewed_direct_uia_uses_absolute_row_and_no_pointer_on_any_receipt(self):
        # 목적/방법: 정확한 행 하나의 좌표는 네이티브 요소 검색에만 전달.
        # 성공·미지원·소유 실패·선택 실패 모두 좌표 클릭으로 재시도하지 않는다.
        target=row(flags=8192|524288)
        data=snapshot(target)
        data["bounds"]=[440,80,400,640]
        shell=Shell(10,20,"5","카카오톡",400,640)
        for receipt,error in [
            (b"patterns 1 owner 1 ready 1\ninvoke_dispatched\n",None),
            (b"patterns 0 owner 1 ready 1\nunsupported\n","direct_uia_unsupported"),
            (b"patterns 2 owner 0 ready 0\nownership_unverified\n","direct_uia_ownership_unverified"),
            (b"patterns 2 owner 1 ready 1\nselection_failed\n","direct_uia_open_unconfirmed"),
        ]:
            with self.subTest(receipt=receipt):
                r=h.HybridRoom(desktop=Mock(),native=Mock())
                with patch.object(r,"_guard_shell"),patch.object(h,"_crop"),patch.object(h,"same_frame",return_value=True), \
                     patch.object(h,"_run",return_value=receipt) as run,patch.object(h,"_pointer_path") as pointer:
                    if error:
                        with self.assertRaisesRegex(NamedChatError,error):
                            r._invoke_reviewed_result(shell,data,target,Mock())
                    else:
                        r._invoke_reviewed_result(shell,data,target,Mock())
                    run.assert_called_once_with("wine","/opt/kakao/kakao-accessibility.exe",
                        "direct_reviewed_open","채팅","510,202,320,60,50007",timeout=8,expected_xid=shell.id)
                    pointer.assert_not_called()
                    r.desktop.click.assert_not_called()
                    r.desktop.press.assert_not_called()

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

    def test_title_subregion_hit_still_requires_exact_name(self):
        # 중앙 hit가 없어도 현재 제목 위치가 소유된 경우만 조사하고, 유사한 이름은 열지 않는다.
        target=row(flags=8192|524288,label=5)
        self.assertEqual(h.result_rows(snapshot(target)),[target])
        with patch.object(h,"_ocr_names",return_value={"합성방(다른 사람)"}):
            with self.assertRaisesRegex(NamedChatError,"hybrid_result_unverified"):
                h._row(snapshot(target),"합성방")
        with patch.object(h,"_ocr_names",return_value={"합성방"}):
            self.assertEqual(h._row(snapshot(target),"합성방"),target)

    def test_rendered_self_badge_can_be_excluded_without_removing_title_letters(self):
        # 실제 제목 앞의 채워진 원형 배지만 제외하고, 제목 자체나 네모 아이콘은 제거하지 않는다.
        from PIL import ImageDraw
        result=[20,82,114,1184,70,50007,0,1,5,0,8192|524288]
        for shape in ("ellipse","rectangle"):
            image=Image.new("RGB",(1280,800),(238,238,238))
            draw=ImageDraw.Draw(image)
            getattr(draw,shape)((142,127,155,140),fill=(81,86,96))
            draw.rectangle((147,131,149,134),fill=(192,198,207))
            draw.rectangle((160,130,167,137),outline=(47,48,52),width=2)
            area=h._self_badge_free_title(image,result)
            if shape=="ellipse":
                self.assertEqual(area,(157,118,1211,149))
                with patch.object(h,"_image",return_value=image), \
                     patch.object(h,"_ocr_names",return_value=set()), \
                     patch.object(h,"_plain_korean_title",return_value="ㅂㅈㅋ") as proof:
                    self.assertEqual(h._row({"bounds":[0,0,1280,800],"rows":[result]},"ㅂㅈㅋ"),result)
                    proof.assert_called_once_with(image,area)
                with patch.object(h,"_image",return_value=image), \
                     patch.object(h,"_ocr_names",return_value=set()), \
                     patch.object(h,"_plain_korean_title",return_value="ㅂ ㅈㅋ"):
                    with self.assertRaisesRegex(NamedChatError,"hybrid_result_unverified"):
                        h._row({"bounds":[0,0,1280,800],"rows":[result]},"ㅂㅈㅋ")
            else:
                self.assertIsNone(area)

    @staticmethod
    def _render_result_titles():
        # UIA geometry matches a wide display; the avatar, bold first line,
        # lower preview and right timestamp have distinct positions.
        from PIL import ImageDraw
        image=Image.new("RGB",(1280,800),(248,248,248))
        draw=ImageDraw.Draw(image)
        rows=[]
        for i in range(2):
            y=114+i*70
            rows.append([20+i,82,y,1184,70,50007,0,1,5,0,8192|524288])
            draw.ellipse((88,y+11,133+(i*5),y+55),fill=(50,80,80))
            if i:
                draw.ellipse((112,y+15,138,y+42),fill=(85,76,77))
            for x in (142,156,170,184,198,212):
                draw.rectangle((x,y+20,x+9,y+35),fill=(43,43,43))
            draw.rectangle((223,y+23,228,y+30),fill=(160,160,160))
            draw.rectangle((1100,y+44,1160,y+54),fill=(170,170,170))
            draw.rectangle((142,y+40,300,y+49),fill=(100,100,100))
        return image,{"bounds":[0,0,1280,800],"rows":rows}

    def test_isolated_title_keeps_punctuation_and_excludes_preview(self):
        # 목적/방법: 제목의 흐린 끝 문자와 여백을 보존하고 그림·미리보기·시간을 잘라낸다.
        image,data=self._render_result_titles()
        line,reason=h._isolated_title_line(image,data["rows"][0])
        self.assertIsNone(reason)
        self.assertIsNotNone(line)
        self.assertLess(line.width,100)
        self.assertLess(line.height,24)
        self.assertIn(160,line.tobytes())
        self.assertNotIn(100,line.tobytes())
        self.assertNotIn(170,line.tobytes())

    def test_avatar_separator_never_discards_left_title_like_ink(self):
        # 목적/방법: 폭이 넓은 아바타처럼 보여도 아바타와 연결되지 않은 제목 앞쪽 픽셀을 버리지 않는다.
        from PIL import ImageDraw
        image,data=self._render_result_titles()
        first=data["rows"][0]
        canvas=ImageDraw.Draw(image)
        # This separate leading mark has title height, not portrait height.
        canvas.rectangle((127,116,131,126),fill=(38,38,38))
        line,reason=h._isolated_title_line(image,first)
        self.assertIsNone(line)
        self.assertEqual(reason,"avatar_separator")
        with patch.object(h,"_image",return_value=image), \
             patch.object(h,"_ocr_names",return_value={"합성(테스트)"}) as broad, \
             patch.object(h,"_plain_title_line",return_value="다른 단체방"):
            with self.assertRaisesRegex(NamedChatError,"hybrid_result_unverified"):
                h._row(data,"합성(테스트)")
            broad.assert_not_called()

    def test_avatar_crop_distinguishes_top_and_bottom_ink_from_unknown_layout(self):
        # 목적/방법: 안티앨리어싱이 제목 가장자리에 닿으면 원인만 남기고 선택하지 않는다.
        from PIL import ImageDraw
        image,data=self._render_result_titles()
        first=data["rows"][0]
        draw=ImageDraw.Draw(image)
        draw.rectangle((142,114+38,151,114+39),fill=(160,160,160))
        line,reason=h._isolated_title_line(image,first)
        self.assertIsNone(line)
        self.assertEqual(reason,"title_bottom_boundary")

    def test_plain_title_ocr_sends_upscaled_padded_line_and_preserves_spacing(self):
        # 목적/방법: OCR 호출까지 실제 전처리를 실행하고, 괄호·공백을 임의 보정하지 않는다.
        pixels=Image.new("L",(40,14),244)
        pixels.putpixel((20,7),30)
        completed=Mock(returncode=0,stdout="합성 (테스트)\n".encode())
        with patch.object(h.subprocess,"run",return_value=completed) as process:
            self.assertEqual(h._plain_title_line(pixels,"kor",threshold=165),"합성 (테스트)")
        png=Image.open(BytesIO(process.call_args.kwargs["input"]))
        self.assertEqual(png.size,(240,110))
        self.assertEqual(png.getextrema(),(0,255))

    def test_pale_literal_digit_retained_and_not_assumed_participant_count(self):
        # Synthetic title tail: low contrast is not proof of group UI chrome.
        image,data=self._render_result_titles()
        first=data["rows"][0]
        y=first[2]
        ImageDraw.Draw(image).rectangle((234,y+22,239,y+31),fill=(205,205,205))
        crop,reason=h._isolated_title_line(image,first)
        self.assertIsNone(reason)
        self.assertIn(205,crop.tobytes())
        with patch.object(h,"_image",return_value=image), \
             patch.object(h,"_plain_title_line",side_effect=["합성 3"]*2+["다른 방"]*2):
            with self.assertRaisesRegex(NamedChatError,"hybrid_result_unverified"):
                h._row(data,"합성")
        with patch.object(h,"_image",return_value=image), \
             patch.object(h,"_plain_title_line",side_effect=["합성 3"]*2+["다른 방"]*2):
            self.assertEqual(h._row(data,"합성 3"),first)

    def test_new_title_profiles_keep_mixed_tokens_and_confidence_floor(self):
        pixels=Image.new("L",(100,15),245)
        ImageDraw.Draw(pixels).rectangle((5,3,35,12),fill=40)
        ImageDraw.Draw(pixels).rectangle((45,3,52,12),fill=205)
        words=[[Word("합성",80,5,3,30,10),Word("3",85,45,3,7,10)]]
        with patch.object(h,"_read_title_words",return_value=words) as reader:
            self.assertEqual(h._plain_title_line(pixels,"kor+eng",profile="natural"),"합성 3")
            self.assertEqual(h._plain_title_line(pixels,"kor+eng",profile="soft"),"합성 3")
            self.assertEqual([c.kwargs["scale"] for c in reader.call_args_list],[(5,5),(4,4)])
            self.assertTrue(all(c.kwargs["join_hangul"] is False for c in reader.call_args_list))
        words[0][1]=Word("3",64,45,3,7,10)
        with patch.object(h,"_read_title_words",return_value=words):
            self.assertIsNone(h._plain_title_line(pixels,"kor+eng",profile="soft"))

    def test_four_result_candidates_require_each_independent_exact_disposition(self):
        candidates=[row(i+1) for i in range(4)]
        data=snapshot(*candidates)
        # Exact selected name, three confident distinct full names.
        results=[("합성", "consistent"),("다른 1","consistent"),("다른 2","consistent"),("다른 3","consistent")]
        with patch.object(h,"_result_ocr_line",side_effect=results):
            self.assertEqual(h._row(data,"합성"),candidates[0])
        # A conflicting/unknown competitor cannot be discarded.
        results[-1]=(None,"profiles_disagree")
        with patch.object(h,"_result_ocr_line",side_effect=results):
            with self.assertRaisesRegex(NamedChatError,"hybrid_result_unverified"):
                h._row(data,"합성")

    def test_isolated_exact_title_disambiguates_a_different_group(self):
        # 목적/방법: 폭이 넓어도 이름 전체가 두 번 정확히 확인되고 다른 행 이름도 확인될 때만 고른다.
        image,data=self._render_result_titles()
        with patch.object(h,"_image",return_value=image), \
             patch.object(h,"_plain_title_line",side_effect=["합성(테스트)"]*2+["다른 단체방"]*2) as read, \
             patch.object(h,"_ocr_names") as broad:
            self.assertEqual(h._row(data,"합성(테스트)"),data["rows"][0])
            self.assertEqual(read.call_count,4)
            broad.assert_not_called()

    def test_isolated_ocr_disagreement_or_unread_other_row_never_select(self):
        # 목적/방법: 첫 결과의 한 OCR만 일치하거나 두 번째 결과를 못 읽으면 자동 선택하지 않는다.
        image,data=self._render_result_titles()
        for readings in (["합성(테스트)","합성 (테스트)","다른 단체방","다른 단체방"],
                         ["합성(테스트)","합성(테스트)",None,None],
                         ["합성(테스트)","합성(테스트)","합성(테스트) 3","합성(테스트) 3"],
                         ["합성(테스트)!","합성(테스트)!","다른 단체방","다른 단체방"]):
            with self.subTest(readings=readings),patch.object(h,"_image",return_value=image), \
                 patch.object(h,"_plain_title_line",side_effect=readings), \
                 patch.object(h,"_ocr_names",return_value={"합성(테스트)"}) as broad:
                with self.assertRaisesRegex(NamedChatError,"hybrid_result_unverified"):
                    h._row(data,"합성(테스트)")
                broad.assert_not_called()

    def test_isolated_duplicate_exact_titles_are_ambiguous(self):
        # 목적/방법: 서로 독립적인 두 행에서 각각 동일한 전체 이름이 확인되면 막는다.
        image,data=self._render_result_titles()
        with patch.object(h,"_image",return_value=image), \
             patch.object(h,"_plain_title_line",return_value="합성(테스트)"):
            with self.assertRaisesRegex(NamedChatError,"room_ambiguous"):
                h._row(data,"합성(테스트)")

    def test_result_title_point_rechecks_live_owner_and_does_not_use_center(self):
        # 창 이동과 무관하게 현재 제목 좌표를 환산하고 X11 소유 창 증거를 다시 검사한다.
        target=[20,82,114,1184,70,50007,0,1,5,0,8192|524288]
        shell=Shell(42,9,"10","카카오톡",1280,800)
        bounds=[40,20,1280,800]
        data={"bounds":bounds,"rows":[target]}
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        point=(203,156)
        with patch.object(room,"_guard_shell",return_value=tuple(bounds)), \
             patch.object(h,"_image"),patch.object(h,"_crop"),patch.object(h,"same_frame",return_value=True), \
             patch.object(h,"settle_pointer",return_value=None) as settle, \
             patch.object(h,"_pointer_path",side_effect=[(point,[42]),(point,[99])]):
            self.assertEqual(room._main_target(shell,data,target,Mock(),result=True),point)
            settle.assert_called_once_with(point,42,move=ANY,observe=ANY)
            with self.assertRaisesRegex(NamedChatError,"hybrid_control_unverified"):
                room._main_target(shell,data,target,Mock(),result=True)
        room.desktop.click.assert_not_called()

    def test_title_result_one_double_click_then_exact_new_window(self):
        # 목적/방법: 소유된 제목 좌표에 더블클릭 한 번만 하고, 같은 Kakao PID의 정확한 새 창을 확인한다.
        shell=Shell(42,9,"10","카카오톡",1280,800)
        focus=Focus(85,85,"합성방",9,"10")
        target=[20,82,114,1184,70,50007,0,1,5,0,8192|524288]
        data={"bounds":[0,0,1280,800],"rows":[target]}
        control=Mock()
        room=h.HybridRoom(desktop=control,native=Mock())
        with patch.object(h,"_unique_candidate",side_effect=h.RoomTargetError("room_not_found")), \
             patch.object(h,"verified_new_foreground",return_value=focus) as verify, \
             patch.object(room,"_dual_result_point",return_value=(163,136)),patch.object(room,"_guard_shell"), \
             patch.object(room,"_guard_room"):
            self.assertEqual(room.select_open(shell,data,target,"합성방",authorize=Mock()),focus)
        control.click_positioned.assert_called_once_with(guard=ANY,count=2)
        verify.assert_called_once_with("합성방")

    def test_dual_result_uses_same_x11_and_win32_point_even_if_uia_metadata_missing(self):
        # 목적/방법: UIA HWND/PID 0 자체는 실패 근거가 아님. X11 경로,
        # Win32 동일 루트·PID·행 1개, 최신 프레임 모두 확인 후 한 번 클릭.
        target=row(flags=8192|524288)
        data=snapshot(target)
        shell=Shell(42,9,"10","카카오톡",400,640)
        control=Mock()
        room=h.HybridRoom(desktop=control,native=Mock())
        anchor=(150,142)
        fg={"hwnd":30,"root":30,"parent":0,"pid":99,"rect":[0,0,400,640],"visible":1,"transparent":0}
        zero={"hwnd":0,"root":0,"parent":0,"pid":0,"rect":[0,0,0,0],"visible":0,"transparent":0}
        receipt=lambda pt:{"point":list(pt),"matches":1,"foreground":fg,"hit":fg,"uia_native":zero,
                            "uia_pid":0,"uia_hit_role":0,"uia_hit_same":0,"uia_owned":0,
                            "uia_enabled":0,"uia_offscreen":1,"title_hit_owned":1}
        with patch.object(room,"_guard_shell",return_value=(0,0,400,640)), \
             patch.object(h,"_image"),patch.object(h,"_crop"),patch.object(h,"same_frame",return_value=True), \
             patch.object(h,"_run",return_value=json.dumps(receipt(anchor)).encode()) as run, \
             patch.object(h,"settle_pointer",return_value=None),patch.object(h,"_pointer_path",return_value=(anchor,[42])):
            room._click_verified_result(shell,data,target,Mock())
        self.assertEqual(run.call_args.args[-1],"70,122,320,60,50007,150,142")
        run.assert_called_once()
        control.click_positioned.assert_called_once_with(guard=ANY,count=2)

    def test_dual_result_rejects_wrong_win32_root_and_late_x11_ownership(self):
        # 목적/방법: 실제 점이 같더라도 Win32 PID/root 불일치 또는
        # 네이티브 비교 뒤 X11 창 변경이 생기면 어떤 점도 클릭하지 않는다.
        target=row(flags=8192|524288)
        data=snapshot(target)
        shell=Shell(42,9,"10","카카오톡",400,640)
        fg={"hwnd":30,"root":30,"parent":0,"pid":99,"rect":[0,0,400,640],"visible":1,"transparent":0}
        zero={"hwnd":0,"root":0,"parent":0,"pid":0,"rect":[0,0,0,0],"visible":0,"transparent":0}
        for invalid in ("root","pid","uia","late_x11"):
            with self.subTest(invalid=invalid):
                control=Mock();room=h.HybridRoom(desktop=control,native=Mock())
                current=[(0,0)]
                probed=[False]
                def run(*args,**kwargs):
                    if args[0]=="xdotool":
                        current[0]=tuple(map(int,args[-2:]))
                        return b""
                    probed[0]=True
                    hit={**fg,**({"root":31} if invalid=="root" else {"pid":100} if invalid=="pid" else {})}
                    uia={**fg,"pid":100} if invalid=="uia" else zero
                    return json.dumps({"point":list(current[0]),"matches":1,"foreground":fg,"hit":hit,"uia_native":uia,
                        "uia_pid":0,"uia_hit_role":0,"uia_hit_same":0,"uia_owned":0,
                        "uia_enabled":0,"uia_offscreen":1,"title_hit_owned":1}).encode()
                with patch.object(room,"_guard_shell",return_value=(0,0,400,640)), \
                     patch.object(h,"_image"),patch.object(h,"_crop"),patch.object(h,"same_frame",return_value=True), \
                     patch.object(h,"_run",side_effect=run), \
                     patch.object(h,"_pointer_path",side_effect=lambda **kw:(current[0],[99] if invalid=="late_x11" and probed[0] else [42])):
                    with self.assertRaisesRegex(NamedChatError,"hybrid_control_unverified"):
                        room._click_verified_result(shell,data,target,Mock())
                control.click.assert_not_called()

    def test_dual_result_alternate_point_still_requires_both_layers(self):
        # 목적/방법: 첫 제목 지점이 X11에서 가려지면 같은 행의 가까운 지점만
        # 새로 검증. Win32 증거·최종 X11 일치 없이 대체 좌표를 사용하지 않는다.
        target=row(flags=8192|524288)
        data=snapshot(target)
        shell=Shell(42,9,"10","카카오톡",400,640)
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        chosen=(136,142)
        fg={"hwnd":30,"root":30,"parent":0,"pid":99,"rect":[0,0,400,640],"visible":1,"transparent":0}
        receipt={"point":list(chosen),"matches":1,"foreground":fg,"hit":fg,"uia_native":fg,
                 "uia_pid":99,"uia_hit_role":50007,"uia_hit_same":1,"uia_owned":1,
                 "uia_enabled":1,"uia_offscreen":0,"title_hit_owned":1}
        current=[(0,0)]
        def command(*args,**kwargs):
            if args[0]=="xdotool":
                current[0]=tuple(map(int,args[-2:]))
                return b""
            return json.dumps(receipt).encode()
        with patch.object(room,"_guard_shell",return_value=(0,0,400,640)), \
             patch.object(h,"_image"),patch.object(h,"_crop"),patch.object(h,"same_frame",return_value=True), \
             patch.object(h,"_run",side_effect=command) as run, \
             patch("app.uia.ownership_probe.release_matching_clip",return_value=False), \
             patch.object(h,"_pointer_path",side_effect=lambda **kw:(current[0],[42] if current[0]==chosen else [99])):
            room._click_verified_result(shell,data,target,Mock())
        self.assertEqual(run.call_count,3)
        room.desktop.click_positioned.assert_called_once_with(guard=ANY,count=2)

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

    def test_unknown_empty_state_is_not_reported_as_a_proven_draft(self):
        # 목적/방법: 빈값 플래그가 없고 넓은 크롭 OCR이 읽지 못하면 추측 입력하지 않고 좁은 검증을 허용한다.
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        row=[1,5,510,360,120,50004,1,1,0,0,48]
        pixels=Image.new("RGB",(360,120),"white")
        with patch.object(room,"_snapshot_room",return_value=({},row,pixels)), \
             patch.object(h,"_exact_ocr",return_value=False),patch.object(room,"_click_composer") as click, \
             patch.object(h,"paste_draft") as paste:
            with self.assertRaisesRegex(NamedChatError,"hybrid_composer_unverified"):
                room.paste(Mock(),"합성 테스트",authorize=Mock())
        click.assert_not_called()
        paste.assert_not_called()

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

    def _inspect_composer(self, rows, *, fallback=None, expected="합성 문구", allow_equivalent=False,
                          retry_rows=None, native=(0,0,400,640), allow_rebind=False):
        control=Mock()
        control.window_geometry.return_value={"width":400,"height":640}
        output=BytesIO()
        image=Image.new("RGB",(420,670),(171,193,209))
        ImageDraw.Draw(image).rectangle((0,555,419,669),fill="white")
        image.save(output,format="PNG")
        control.screenshot_png.return_value=output.getvalue()
        room=h.HybridRoom(desktop=control,native=Mock())
        focus=Focus(42,42,"합성방",5,"22")
        def raw(values):
            return json.dumps({"bounds":[0,0,400,640],"total":max([r[0] for r in values],default=0),
                               "rows":values}).encode()
        values=[raw(rows),raw(rows if retry_rows is None else retry_rows)]
        with patch.object(room,"_guard_room"),patch.object(h,"_geometry",return_value=native),patch.object(h,"_run",side_effect=values):
            return room._snapshot_room(focus,Mock(),expected,fallback=fallback,
                                       allow_equivalent=allow_equivalent,allow_rebind=allow_rebind)

    def _prior_composer(self):
        edit=[1,10,500,350,100,50004,1,1,0,0,48|512]
        return {"bounds":[0,0,400,640],"native_geometry":(0,0,400,640)},edit,Image.new("RGB",(350,100),"white")

    def test_native_composer_proof_never_uses_screenshot_or_ocr(self):
        focus=Focus(42,42,"synthetic",9,"10")
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        data,row,_=self._prior_composer();data["rows"]=[row]
        room.desktop.window_geometry.return_value={"width":400,"height":640}
        with patch.object(room,"_guard_room"),patch.object(h,"_geometry",return_value=(0,0,400,640)), \
             patch.object(h,"_run",return_value=b"fixture"),patch.object(h,"parse",return_value=data), \
             patch.object(h,"align_snapshot",side_effect=lambda d,g:d), \
             patch.object(h.window_maximize,"display_mode") as mode:
            self.assertEqual(room._snapshot_native_composer(focus,Mock(),require="empty"),(data,row,None))
            mode.assert_not_called()
            row[10]=48|1024
            with self.assertRaisesRegex(NamedChatError,"hybrid_composer_not_empty"):
                room._snapshot_native_composer(focus,Mock(),require="empty")
            with self.assertRaisesRegex(NamedChatError,"strict_uia_draft_unverified"):
                room._snapshot_native_composer(focus,Mock(),"expected",require="exact")
            mode.assert_not_called()
        room.desktop.screenshot_png.assert_not_called()
        room.desktop.press.assert_not_called()

    def test_edge_clipped_footer_fits_large_normal_and_reenumerates_exact_row(self):
        focus=Focus(42,42,"synthetic",9,"10")
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        maximum=(0,0,1280,800); fit=(11,38,1258,751)
        raw={"bounds":[0,0,1288,834],"rows":[[45,14,719,1274,64,50004,1,1,0,0,48|1024]]}
        fresh={"bounds":list(fit),"rows":[[41,14,651,1244,64,50004,1,1,0,0,48|1024]]}
        active=[maximum]
        room.desktop.window_geometry.side_effect=lambda _ : {"width":active[0][2],"height":active[0][3]}
        def fitted(*args):
            self.assertEqual(args[-1],maximum)
            active[0]=fit
            return fit
        with patch.object(room,"_guard_room"),patch.object(h,"_geometry",side_effect=lambda _:active[0]), \
             patch.object(h,"_run",return_value=b"fixture"),patch.object(h,"parse",side_effect=[raw,fresh]), \
             patch.object(h.window_maximize,"fit_large_room",side_effect=fitted) as resize, \
             patch.object(h.window_maximize,"display_mode") as legacy:
            data,edit,_=room._snapshot_native_composer(focus,Mock(),require="known")
        self.assertEqual(data["native_geometry"],fit)
        self.assertEqual(edit[0],41)
        resize.assert_called_once();legacy.assert_not_called()
        with patch.object(room,"_guard_room"),patch.object(h,"_geometry",return_value=maximum), \
             patch.object(h,"_run",return_value=b"fixture"),patch.object(h,"parse",return_value=raw), \
             patch.object(h.window_maximize,"fit_large_room") as resize:
            with self.assertRaises(h.ComposerProofError) as error:
                room._snapshot_native_composer(focus,Mock(),require="known",max_attempts=1)
            self.assertEqual(error.exception.reason,"edit_edge_clipped")
        resize.assert_not_called()
        room.desktop.press.assert_not_called()

    def test_native_known_composer_distinguishes_positive_empty_and_missing_value(self):
        from contextlib import redirect_stdout
        from io import StringIO
        focus=Focus(42,42,"합성 비공개 방",9,"10")
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        room.desktop.window_geometry.return_value={"width":400,"height":640}
        for kind,value in (("empty",512),("nonempty",1024),
                           ("value_unavailable",0),("edit_missing",None),("edit_ambiguous",None)):
            data,row,_=self._prior_composer()
            if value is not None: row[10]=48|value
            data["rows"]=[] if kind=="edit_missing" else ([row,[2,*row[1:]]] if kind=="edit_ambiguous" else [row])
            logs=StringIO()
            with self.subTest(kind=kind),patch.object(room,"_guard_room"), \
                 patch.object(room,"_guard_composer_geometry"),patch.object(h,"_geometry",return_value=(0,0,400,640)), \
                 patch.object(h,"_run",return_value=b"fixture"),patch.object(h,"parse",return_value=data), \
                 patch.object(h,"align_snapshot",side_effect=lambda d,g:d), \
                 patch.object(h,"read_native_draft",side_effect=h.DraftRejected("private value")),redirect_stdout(logs):
                if kind in ("empty","nonempty"):
                    self.assertEqual(room._snapshot_native_composer(focus,Mock(),require="known",max_attempts=1),(data,row,None))
                    self.assertIn("known verified 1 state "+kind,logs.getvalue())
                else:
                    with self.assertRaises(h.ComposerProofError) as caught:
                        room._snapshot_native_composer(focus,Mock(),require="known",max_attempts=1)
                    self.assertEqual(caught.exception.reason,kind)
                    if kind!="edit_ambiguous":
                        self.assertIn("known missing 1 state "+kind,logs.getvalue())
                self.assertNotIn(focus.title,logs.getvalue())
                self.assertNotIn("private value",logs.getvalue())
        room.desktop.screenshot_png.assert_not_called()
        room.desktop.press.assert_not_called()

    def test_absent_provider_value_can_be_proven_by_exact_focused_native_read(self):
        focus=Focus(42,42,"synthetic",9,"10")
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        room.desktop.window_geometry.return_value={"width":400,"height":640}
        auth=Mock()
        for observed,expected,require,flags,error in [
                ("",None,"empty",512,None),
                ("합성","합성","exact",1024|16384,None),
                ("other","합성","exact",0,"strict_uia_draft_unverified"),
                ("other",None,"empty",0,"hybrid_composer_not_empty"),
                (h.DraftRejected("native read missing"),None,"empty",0,"strict_uia_empty_unverified")]:
            data,row,_=self._prior_composer();row[10]=48;data["rows"]=[row]
            with self.subTest(observed=observed,require=require),patch.object(room,"_guard_room"), \
                 patch.object(room,"_guard_composer_geometry") as guard,patch.object(h,"_geometry",return_value=(0,0,400,640)), \
                 patch.object(h,"_run",return_value=b"fixture"),patch.object(h,"parse",return_value=data), \
                 patch.object(h,"align_snapshot",side_effect=lambda d,g:d), \
                 patch.object(h,"read_native_draft",side_effect=observed if isinstance(observed,Exception) else None,
                              return_value=observed) as read:
                if error:
                    with self.assertRaisesRegex(NamedChatError,error):
                        room._snapshot_native_composer(focus,auth,expected,require=require,max_attempts=1)
                else:
                    found,edit,_=room._snapshot_native_composer(focus,auth,expected,require=require,max_attempts=1)
                    self.assertEqual(found["composer_read_source"],"native_focused_value")
                    self.assertEqual(edit[10],48|flags)
                    self.assertEqual(guard.call_count,2)
                read.assert_called_once_with(focus,rect=(10,500,360,600))
        room.desktop.screenshot_png.assert_not_called()
        room.desktop.press.assert_not_called()

    def test_accessibility_input_dispatches_once_to_pinned_empty_edit_and_never_sends(self):
        focus=Focus(42,42,"synthetic",9,"10")
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        data,row,_=self._prior_composer();data["rows"]=[row]
        auth=Mock()
        with patch.object(room,"_snapshot_native_composer",return_value=(data,row,None)) as capture, \
             patch.object(room,"_focus_native_composer") as focus_native,patch.object(room,"_native_composer_focus") as check, \
             patch.object(h,"paste_draft",side_effect=lambda *args,**kw:kw["before_dispatch"]()) as write:
            room.paste_accessibility(focus,"합성 문구",authorize=auth)
        self.assertEqual(capture.call_count,2)
        focus_native.assert_called_once()
        check.assert_called_once()
        write.assert_called_once()
        self.assertEqual(write.call_args.kwargs["rect"],(10,500,360,600))
        room.desktop.press.assert_not_called()
        room.desktop.screenshot_png.assert_not_called()

    def test_native_composer_retries_only_missing_max_three(self):
        focus=Focus(42,42,"synthetic",9,"10"); room=h.HybridRoom(desktop=Mock(),native=Mock())
        normal=(0,0,400,640); large=(0,0,1280,800)
        active=[normal]
        room.desktop.window_geometry.side_effect=lambda _: {"width":active[0][2],"height":active[0][3]}
        def mode(auth,action=None,*,expected):
            self.assertEqual(expected.xid,42)
            before=active[0]
            if action is None:
                return {"state":"observed","mode":"normal" if before==normal else "maximized","geometry":{"after":list(before[2:])}}
            active[0]=large if action=="maximize" else normal
            return {"state":"changed","mode":"maximized" if action=="maximize" else "normal","geometry":{"before":list(before[2:]),"after":list(active[0][2:])}}
        with patch.object(room,"_guard_room"),patch.object(h,"_geometry",side_effect=lambda _:active[0]), \
             patch.object(h,"_run",return_value=b"fixture") as read,patch.object(h,"parse",return_value={"rows":[]}), \
             patch.object(h,"align_snapshot",side_effect=lambda d,g:{**d,"bounds":g}), \
             patch.object(h.window_maximize,"display_mode",side_effect=mode) as display:
            with self.assertRaisesRegex(NamedChatError,"strict_uia_empty_unverified"):
                room._snapshot_native_composer(focus,Mock(),require="empty")
        self.assertEqual(read.call_count,3);self.assertEqual(display.call_count,4)
        room.desktop.screenshot_png.assert_not_called();room.desktop.press.assert_not_called()

    def test_native_send_invokes_once_and_does_not_press_return(self):
        focus=Focus(42,42,"synthetic",9,"10"); room=h.HybridRoom(desktop=Mock(),native=Mock())
        data,row,_=self._prior_composer();row[10]=48|1024|16384
        auth=Mock();reserve=Mock()
        with patch.object(room,"verify_accessibility",return_value=(data,row,None)), \
             patch.object(room,"_focus_native_composer"),patch.object(room,"_native_composer_focus"), \
             patch("app.handler.room_send_button.RoomSendButton") as button:
            room.send_accessibility(focus,"expected",authorize=auth,before_dispatch=reserve)
            reserve.assert_called_once();button.return_value.plan.assert_called_once_with(focus,data,row,auth,uia_only=True)
            button.return_value.dispatch.assert_called_once()
        room.desktop.press.assert_not_called();room.desktop.screenshot_png.assert_not_called()

    def test_repaint_two_edits_keeps_only_prior_exact_region(self):
        # 목적: 작성 직후 Qt/Wine이 재노출하는 추가 Edit 때문에 전송 검증이 멈추지 않는다.
        # 방법: 이전 작성란과 다른 Edit를 반환시키고 이전 위치만 유지하며 오래된 값 플래그는 제거되는지 확인.
        old=self._prior_composer()
        first=[1,10,500,350,100,50004,1,1,0,0,48|1024|16384]
        second=[2,10,535,350,70,50004,1,1,0,0,48]
        data,row,image=self._inspect_composer([first,second],fallback=old)
        self.assertTrue(data["prior_geometry"])
        self.assertEqual(row[1:6],old[1][1:6])
        self.assertEqual(row[10]& (512|1024|16384),0)
        self.assertEqual(image.size,(350,100))

    def test_missing_provider_reuses_prior_only_in_same_native_geometry(self):
        # 목적: 작성란 누락이 발생하더라도 이전에 검증한 같은 창 좌표만 재사용한다.
        # 방법: 빈 UIA 트리와 동일/다른 실제 창 위치를 각각 모의한다.
        old=self._prior_composer()
        data,row,_=self._inspect_composer([],fallback=old)
        self.assertTrue(data["prior_geometry"])
        self.assertEqual(row[1:6],old[1][1:6])
        with self.assertRaisesRegex(NamedChatError,"hybrid_composer_unverified"):
            self._inspect_composer([],fallback=old,native=(2,0,400,640))

    def test_changed_input_region_never_reuses_prior(self):
        # 목적: 창 크기는 그대로지만 작성란 위치가 바뀌면 기존 위치로 입력하지 않음.
        # 방법: 새로운 위치의 단독 Edit를 생성하고 검증 오류를 확인.
        moved=[1,10,510,350,90,50004,1,1,0,0,48|1024]
        with self.assertRaisesRegex(NamedChatError,"hybrid_composer_unverified"):
            self._inspect_composer([moved],fallback=self._prior_composer())

    def test_duplicate_provider_nodes_same_rect_review_only(self):
        # 목적: 완전히 같은 물리 입력칸 중복은 일반 검증만 허용하고 상충 값은 차단한다.
        # 방법: 동일한 사각형에 서로 다른 ID/값 증거가 있는 UIA 행을 제공한다.
        one=[1,10,500,350,100,50004,1,1,0,0,48|1024]
        two=[2,*one[1:]]
        data,row,_=self._inspect_composer([one,two],allow_equivalent=True)
        self.assertTrue(row[10]&1024)
        with self.assertRaisesRegex(NamedChatError,"hybrid_composer_unverified"):
            self._inspect_composer([one,two])
        two[10]=48|512
        with self.assertRaisesRegex(NamedChatError,"hybrid_composer_unverified"):
            self._inspect_composer([one,two],allow_equivalent=True)

    def test_retry_logs_distinguish_missing_ambiguous_and_rejected(self):
        # 목적: 실패 원인 파악을 위해 비공개 본문 대신 해당 단계별 후보 수만 기록한다.
        # 방법: 불충분한 소유권의 Edit를 주입하고 stdout을 확인.
        from contextlib import redirect_stdout
        from io import StringIO
        bad=[1,10,500,350,100,50004,1,1,0,0,16]
        logs=StringIO()
        with redirect_stdout(logs),self.assertRaisesRegex(NamedChatError,"hybrid_composer_unverified"):
            self._inspect_composer([bad])
        self.assertIn("ownership_rejected 1 qualified 0",logs.getvalue())
        self.assertIn("room_retry",logs.getvalue())
        self.assertIn("composer_rejected missing",logs.getvalue())
        self.assertNotIn("합성 문구",logs.getvalue())

    def test_prior_crop_ocr_exact_required_before_dispatch(self):
        # 목적: 이전 위치의 UIA 값은 전송 근거가 되지 않으며 현재 크롭 OCR의 완전 일치가 필수.
        # 방법: 이전 좌표 기반 새 작성란을 모의하고 불일치 시 Enter와 예약이 없는지 확인.
        control=Mock()
        room=h.HybridRoom(desktop=control,native=Mock())
        focus=Focus(42,42,"합성방",5,"22")
        data,row,img=self._prior_composer()
        data["prior_geometry"]=True
        row[10]=48
        with patch.object(room,"_snapshot_room",return_value=(data,row,img)),patch.object(h,"_exact_ocr",return_value=False),patch.object(room,"_click_composer") as click:
            gate=Mock()
            with self.assertRaisesRegex(NamedChatError,"hybrid_draft_unverified"):
                room.send(focus,"합성 문구",authorize=Mock(),before_dispatch=gate,fallback=(data,row,img))
            gate.assert_not_called();click.assert_not_called();control.press.assert_not_called()
        with patch.object(room,"_snapshot_room",return_value=(data,row,img)),patch.object(h,"_exact_ocr",return_value=True) as ocr:
            self.assertEqual(room.verify(focus,"합성 문구",authorize=Mock(),fallback=(data,row,img)),(data,row,img))
            ocr.assert_called_once_with(img,(0,0,350,100),"합성 문구")

    def test_contradictory_hit_at_prior_region_blocks_even_if_retry_missing(self):
        # 목적: 기존 영역의 UIA 소유권 실패는 단순 미노출로 처리하지 않는다.
        # 방법: 같은 좌표의 소유권 불일치 후 재조회가 빈 경우에도 차단되는지 확인.
        bad=list(self._prior_composer()[1]);bad[10]=16
        with self.assertRaisesRegex(NamedChatError,"hybrid_composer_unverified"):
            self._inspect_composer([bad],retry_rows=[],fallback=self._prior_composer())

    def test_resized_main_frame_uses_fresh_ui_rect_not_old_screen_point(self):
        # 목적: 기존 440,80/400x640과 다른 0,0/408x674 및 화면 비율에서 실제 UIA 중심을 사용.
        # 방법: 동일한 상대 요소를 두 창 좌표에 놓고 포인터 소유권 및 클릭 위치를 모의.
        for x,y,w,height in ((440,80,400,640),(0,0,408,674),(120,50,580,730)):
            with self.subTest(bounds=(x,y,w,height)):
                control=Mock();room=h.HybridRoom(desktop=control,native=Mock())
                shell=Shell(42,9,"10","카카오톡",w,height)
                edit=[1,122,83,164,19,50004,1,1,0,0,48]
                pixels=BytesIO();Image.new("RGB",(w,height),"white").save(pixels,format="PNG")
                screen=BytesIO();Image.new("RGB",(1280,900),"white").save(screen,format="PNG")
                data={"bounds":[x,y,w,height],"rows":[edit],
                      "_native_shell":shell,"_native_geometry":(x,y,w,height),
                      "png":base64.b64encode(pixels.getvalue()).decode()}
                control.screenshot_png.return_value=screen.getvalue()
                control.click_positioned.side_effect=lambda *,guard:guard()
                point=(x+204,y+92)
                with patch.object(h,"_geometry",return_value=(x,y,w,height)),patch.object(h,"_run"),patch.object(h,"_pointer_path",return_value=(point,[1,42])):
                    room._click_main(shell,data,edit,Mock())
                control.click_positioned.assert_called_once_with(guard=ANY)
                control.click.assert_not_called()

    def test_tab_and_search_use_current_relative_boxes_in_a_clipped_frame(self):
        # 목적/방법: 탭과 검색칸 모두 현재 UIA 박스로 계산하며, 클리핑 오프셋을 한 번만 더한다.
        for geom,bounds,rects in (
            ((440,80,400,640),(442,82,398,638),((6,82,56,56),(122,83,164,19))),
            ((0,0,1280,800),(0,0,1280,800),((9,88,58,50),(144,96,1040,26))),
        ):
            control=Mock()
            control.click_positioned.side_effect=lambda *,guard:guard()
            room=h.HybridRoom(desktop=control,native=Mock())
            shell=Shell(42,9,"10","카카오톡",*geom[2:])
            tab=[4,*rects[0],50019,0,1,1,0,48]
            edit=[16,*rects[1],50004,1,1,0,0,48]
            data={"bounds":bounds,"rows":[tab,edit],"_native_shell":shell,
                  "_native_geometry":geom,"png":"unused"}
            with patch.object(h,"_geometry",return_value=geom),patch.object(h,"_run"), \
                 patch.object(h,"_image"),patch.object(h,"_crop"),patch.object(h,"same_frame",return_value=True), \
                 patch.object(h,"_pointer_path") as pointer:
                for row in (tab,edit):
                    x,y,w,ht=row[1:5]
                    point=(bounds[0]+x+w//2,bounds[1]+y+ht//2)
                    pointer.return_value=(point,[42])
                    self.assertEqual(room._click_main(shell,data,row,Mock()),point)
                    control.click_positioned.assert_called_with(guard=ANY)
                stale=[*tab];stale[1]+=1
                with self.assertRaisesRegex(NamedChatError,"hybrid_control_unverified"):
                    room._click_main(shell,data,stale,Mock())
                self.assertEqual(control.click_positioned.call_count,2)

    def test_main_search_does_not_replay_after_dispatch_on_geometry_error(self):
        # 목적/방법: 탭/검색 입력이 이미 발행된 뒤 기하 검증이 깨진 경우
        # 기존 자동 리사이즈 재시도 루프로 같은 입력을 재실행하지 않는다.
        shell=Shell(42,9,"10","카카오톡",400,640)
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        def changed(*args,on_dispatch,**kwargs):
            on_dispatch()
            raise NamedChatError("hybrid_window_geometry_changed")
        with patch.object(h,"_main_shell",return_value=shell), \
             patch.object(room,"_prepare_search_once",side_effect=changed) as once:
            with self.assertRaisesRegex(NamedChatError,"hybrid_window_geometry_changed"):
                room.prepare_search("합성방",authorize=Mock())
        once.assert_called_once()

    def test_main_snapshot_move_blocks_before_pointer_or_click(self):
        # 목적: 창이 이동하면 동일한 픽셀처럼 보이더라도 낡은 절대 좌표로 동작하지 않는다.
        # 방법: X11 위치만 달라진 상태를 주입하고 명령 미실행을 확인.
        control=Mock();room=h.HybridRoom(desktop=control,native=Mock())
        shell=Shell(42,9,"10","카카오톡",400,640)
        edit=[1,122,83,164,19,50004,1,1,0,0,48]
        data={**snapshot(edit),"_native_shell":shell,"_native_geometry":(440,80,400,640)}
        with patch.object(h,"_geometry",return_value=(0,0,400,640)),patch.object(h,"_run") as run:
            with self.assertRaisesRegex(NamedChatError,"hybrid_window_geometry_changed"):
                room._click_main(shell,data,edit,Mock())
            run.assert_not_called()
            control.click.assert_not_called()

    def test_explicit_named_search_raises_main_before_snapshot(self):
        # 목적/방법: 일반 방 검색 전에 활성 메인 창만 다시 올리고 새 화면을 얻는다.
        control,native=Mock(),Mock()
        parent=Mock()
        parent.attach_mock(control,"desktop")
        parent.attach_mock(native,"native")
        room=h.HybridRoom(desktop=control,native=native)
        shell=Shell(42,9,"10","카카오톡",400,640)
        with patch.object(room,"_guard_shell"),patch.object(room,"_observe",side_effect=NamedChatError("fixture_stop")):
            with self.assertRaisesRegex(NamedChatError,"fixture_stop"):
                room._prepare_search_once(shell,"합성방",authorize=Mock(),recover_query_paint=True)
        native.activate.assert_called_once()
        self.assertEqual(native.activate.call_args.args,(shell,))
        self.assertTrue(callable(native.activate.call_args.kwargs["authorize"]))
        control.raise_active_window.assert_called_once()
        self.assertEqual(control.raise_active_window.call_args.args[0],42)
        self.assertEqual([c[0] for c in parent.mock_calls[:2]],["native.activate","desktop.raise_active_window"])

    def test_search_retries_once_only_for_same_resized_client(self):
        # 목적: 같은 프로세스·창의 실제 크기 변경이면 검색만 재개하되 새 프로세스에는 재시도 금지.
        # 방법: 기존 창 크기 오류, 안정된 새 geometry, 다른 PID 경우를 주입.
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        original=Shell(42,9,"10","카카오톡",400,640)
        resized=Shell(42,9,"10","카카오톡",408,674)
        other=Shell(42,10,"11","카카오톡",408,674)
        for candidate,allowed in ((resized,True),(other,False)):
            with self.subTest(allowed=allowed),patch.object(h,"_main_shell",return_value=original),patch.object(h,"shell_identity",return_value=candidate),patch.object(h,"_geometry",return_value=(0,0,408,674)),patch.object(h.time,"sleep"),patch.object(room,"_prepare_search_once",side_effect=[NamedChatError("hybrid_window_geometry_changed"),(resized,{},True)]) as once:
                if allowed:
                    self.assertEqual(room.prepare_search("합성방",authorize=Mock())[0],resized)
                    self.assertEqual([call.args[0] for call in once.call_args_list],[original,resized])
                else:
                    with self.assertRaisesRegex(NamedChatError,"hybrid_window_geometry_changed"):
                        room.prepare_search("합성방",authorize=Mock())
                    once.assert_called_once()

    def test_shifted_toolbar_can_use_verified_chat_shortcut(self):
        # 목적: 창 비율에 따라 검색 아이콘 위치가 변해도 임의 좌표가 아닌 검증된 Ctrl+F만 사용.
        # 방법: 일반 검색에서 아이콘 탐색 실패와 새 Edit 조회를 모의하고 단축키 한 번만 확인.
        control,native=Mock(),Mock()
        room=h.HybridRoom(desktop=control,native=native)
        shell=Shell(1,2,"3","카카오톡",408,674)
        edit=[1,122,83,164,19,50004,1,1,0,0,48]
        before=snapshot();after=snapshot(edit)
        def target(data,action):
            if action=="search_button":
                raise h.nav.NavigationError("navigation_target_unverified")
            return edit
        with patch.object(h,"_main_shell",return_value=shell),patch.object(room,"_observe",side_effect=[before,after,after]),patch.object(room,"_guard_shell"),patch.object(room,"_click_main"),patch.object(h.nav,"_header",return_value=True),patch.object(h.nav,"_refresh_logical_chat",return_value=(before,True)),patch.object(h.nav,"_search_edit",side_effect=lambda data:bool(data["rows"])),patch.object(h.nav,"target",side_effect=target),patch.object(h,"temporary_clipboard",return_value=nullcontext()),patch.object(h.AutoSelfRoom,"repaint"),patch.object(h.time,"sleep"):
            self.assertTrue(room.prepare_search("합성방",authorize=Mock())[2])
            native.shortcut.assert_called_once_with(shell)
            self.assertEqual([c.args[0] for c in control.press.call_args_list],["ctrl+a","ctrl+v"])

    def test_rebind_only_fresh_current_edit_after_move(self):
        # 목적: 이동 후 검증된 새 Edit가 있는 경우만 메시지 크롭 재검증. 미노출 시 기존 좌표 사용 금지.
        # 방법: 새 창 위치에 현재 Edit가 1개 또는 0개인 경우를 모의.
        old=self._prior_composer()
        fresh=[1,10,510,350,90,50004,1,1,0,0,48|1024]
        data,row,_=self._inspect_composer([fresh],fallback=old,native=(2,0,400,640),allow_rebind=True)
        self.assertTrue(data["geometry_rebound"])
        self.assertEqual(row,[fresh[0],fresh[1]-2,*fresh[2:]])
        self.assertFalse(data.get("prior_geometry",False))
        with self.assertRaisesRegex(NamedChatError,"hybrid_composer_unverified"):
            self._inspect_composer([],fallback=old,native=(2,0,400,640),allow_rebind=True)

    def test_composer_move_after_review_prevents_click(self):
        # 목적: 입력/전송 직전 창 이동을 검출하고 클릭·Enter를 막는다.
        # 방법: 같은 제목/프로세스지만 새 X 좌표를 반환시켜 위치 검증만 실패하도록 한다.
        control=Mock();room=h.HybridRoom(desktop=control,native=Mock())
        focus=Focus(42,42,"합성방",9,"10")
        data,row,img=self._prior_composer()
        control.window_geometry.return_value={"width":400,"height":640}
        with patch.object(room,"_guard_room"),patch.object(h,"_geometry",return_value=(20,0,400,640)),patch.object(h,"_run") as run:
            with self.assertRaisesRegex(NamedChatError,"hybrid_window_geometry_changed"):
                room._click_composer(focus,data,row,img,Mock())
            run.assert_not_called();control.click.assert_not_called();control.press.assert_not_called()

    def test_failed_heading_logs_scoped_uia_and_both_frames_without_private_text(self):
        # 목적: 접근성/화면이 다른 이유를 재그리기 전후로 비교하되 개인 콘텐츠는 로깅하지 않는다.
        # 방법: 같은 접근성 제목과 다른 화면 제목을 주고, 오류·좌표·로그 제외 항목을 검증한다.
        shell=h.Shell(10,20,"5","카카오톡",400,640)
        control=Mock()
        room=h.HybridRoom(desktop=control,native=Mock())
        header=[11,88,36,50,25,50019,1,1,1,0,48]
        private_row=[20,82,115,304,70,50007,1,1,5,0,8240]
        initial=snapshot(header,private_row)
        initial["name_evidence"]=[[20,2,1,1,1,1,0]]
        next_frame={**initial,"rows":[[11,90,*header[2:]],private_row]}
        with patch.object(room,"_observe",side_effect=[initial,next_frame]), \
             patch.object(room,"_guard_shell"),patch.object(h.AutoSelfRoom,"repaint"), \
             patch.object(h.nav,"shell_identity",return_value=shell), \
             patch.object(h.nav,"_geometry",return_value=(0,0,400,640)), \
             patch.object(h.nav.window_maximize,"repaint_shortcut"), \
             patch.object(h.AutoSelfRoom,"_search_label",return_value=("개인 OCR 값",None)), \
             patch.object(h.AutoSelfRoom,"header",return_value=None), \
             patch("builtins.print") as output:
            with self.assertRaisesRegex(h.NamedChatError,"hybrid_chat_header_unverified"):
                room._prepare_search_once(shell,"개인방 이름",authorize=Mock())
        line=next(call.args[0] for call in output.call_args_list
                  if call.args and call.args[0].startswith("KAKAO_CHAT_TAB_DIAG "))
        data=json.loads(line.split(" ",1)[1])
        self.assertEqual([f["stage"] for f in data["frames"]],
                         ["activated","before_render_recovery","after_render_recovery"])
        before,after=data["frames"][1:]
        self.assertEqual(before["controls"][0]["rect"],[88,36,50,25])
        self.assertEqual(after["controls"][0]["rect"],[90,36,50,25])
        self.assertEqual(before["visual"][0]["result"],"other")
        self.assertEqual(after["visual"][1]["result"],"unread")
        self.assertTrue(all(len(f["controls"])==1 for f in data["frames"]))
        for secret in ("개인방 이름","개인 OCR 값","name_evidence","png",initial["png"]):
            self.assertNotIn(secret,line)
        control.press.assert_not_called()
        control.click.assert_not_called()

    def test_maximized_public_heading_can_verify_chats_without_clicking_tab(self):
        shell=h.Shell(10,20,"5","카카오톡",1280,800)
        control=Mock()
        native=Mock()
        room=h.HybridRoom(desktop=control,native=native)
        edit=[1,124,95,1050,25,50004,1,1,0,0,48|16384]
        frame={"bounds":[0,0,1280,800],"rows":[edit]}
        with patch.object(room,"_observe",return_value=frame), \
             patch.object(room,"_guard_shell"),patch.object(room,"_click_main") as click, \
             patch.object(h.nav,"visually_chat",return_value=True), \
             patch.object(h,"temporary_clipboard",return_value=nullcontext()), \
             patch.object(h.AutoSelfRoom,"repaint"),patch.object(h.time,"sleep"):
            _,data,verified=room._prepare_search_once(shell,"합성방",authorize=Mock())
        self.assertTrue(data["_verified_visual_chat"])
        self.assertTrue(verified)
        self.assertEqual([c.args[2] for c in click.call_args_list],[edit])

    def test_wide_friends_switches_to_chats_before_search_shortcut(self):
        # 목적/방법: 1280x800 친구 화면과 Wine의 visible=false 탭을 재현하고 동작 순서를 검사한다.
        shell=h.Shell(10,20,"5","카카오톡",1280,800)
        control,native,actions=Mock(),Mock(),[]
        room=h.HybridRoom(desktop=control,native=native)
        tab=[4,6,82,56,56,50019,0,1,1,0,48]
        edit=[16,124,95,1050,25,50004,1,1,0,0,48|512]
        initial={"bounds":[0,0,1280,800],"rows":[tab]}
        chats={**initial,"_test_chats":True}
        after={**chats,"rows":[tab,edit]}
        typed={**chats,"rows":[tab,[*edit[:-1],48|1024|16384]]}
        native.shortcut.side_effect=lambda _:actions.append("shortcut")
        control.press.side_effect=lambda key:actions.append(key)
        def click(_,data,row,authorize,*,on_dispatch,observe):
            self.assertTrue(callable(observe))
            self.assertIn(row,data["rows"])
            on_dispatch()
            actions.append(row[0])
        with patch.object(room,"_observe",side_effect=[initial,chats,after,typed]), \
             patch.object(room,"_guard_shell"),patch.object(room,"_click_main",side_effect=click), \
             patch.object(h.nav,"visually_chat",side_effect=lambda data,**kw:bool(data.get("_test_chats"))), \
             patch.object(h.nav,"_search_group",side_effect=AssertionError("wide toolbar must not be clicked")), \
             patch.object(h,"temporary_clipboard",return_value=nullcontext()), \
             patch.object(h.AutoSelfRoom,"repaint"),patch.object(h.time,"sleep"):
            _,_,verified=room._prepare_search_once(shell,"합성방",authorize=Mock())
        self.assertTrue(verified)
        self.assertEqual(actions,[4,"shortcut",16,"ctrl+a","ctrl+v"])

    def test_unowned_toolbar_edit_changes_mode_before_query_and_reacquires(self):
        # 목적/방법: 실제 로그의 y=33, hit=false Edit는 사용 금지.
        # 크기 변경 이후 새 채팅 제목·Edit가 확인된 경우에만 입력한다.
        shell=h.Shell(10,20,"5","카카오톡",400,640)
        fresh=h.Shell(10,20,"5","카카오톡",1280,800)
        control,native=Mock(),Mock()
        room=h.HybridRoom(desktop=control,native=native)
        control.raise_active_window.return_value=True
        header=[11,88,36,50,25,50019,0,1,1,0,48]
        wrong=[16,102,33,219,19,50004,0,1,0,0,0]
        edit=[16,124,95,1050,25,50004,1,1,0,0,48|512]
        button=[13,275,40,34,32,50000,1,1,2,0,48]
        initial={"bounds":[0,0,400,640],"rows":[header,button]}
        failed={**initial,"rows":[header,wrong]}
        new={"bounds":[0,0,1280,800],"rows":[header,edit]}
        focused={**new,"_native_search_caret":[16,160,97,1,19]}
        typed={**focused,"rows":[header,[*edit[:-1],48|1024|16384]]}
        active=[shell]
        def resize(auth,action=None,*,expected):
            if action is None:
                return {"state":"observed","mode":"normal","geometry":{"after":[400,640]}}
            self.assertEqual(action,"maximize")
            active[0]=fresh
            return {"state":"changed","mode":"maximized",
                    "geometry":{"before":[400,640],"after":[1280,800]}}
        with patch.object(room,"_observe",side_effect=[initial,failed,failed,new,focused,focused,typed,typed]), \
             patch.object(room,"_guard_shell",side_effect=lambda sh,*a:(0,0,sh.width,sh.height)), \
             patch.object(room,"_click_main") as click, \
             patch.object(h.nav,"visually_chat",return_value=True), \
             patch.object(h.window_maximize,"display_mode",side_effect=resize) as display, \
             patch.object(h.nav,"shell_identity",side_effect=lambda *a,**k:active[0]), \
             patch.object(h.nav,"_geometry",side_effect=lambda sh:(0,0,sh.width,sh.height)), \
             patch.object(h,"temporary_clipboard",return_value=nullcontext()), \
             patch.object(h.AutoSelfRoom,"repaint"),patch.object(h.time,"sleep"):
            _,_,verified=room._prepare_search_once(shell,"합성방",authorize=Mock(),recover_query_paint=True)
        self.assertTrue(verified)
        self.assertEqual([c.args[1:] for c in display.call_args_list],[(),("maximize",)])
        self.assertEqual([c.args[2] for c in click.call_args_list],[button,edit])
        native.shortcut.assert_not_called()

    def test_wide_shortcut_repaints_painted_missing_field_before_one_query(self):
        # 목적/방법: 최대화된 동일 창에서 Ctrl+F 1회 후 필터가 그려지지
        # 않는 상황을 만들고, 복원·재최대화 뒤에만 검색어를 입력한다.
        wide=Shell(10,20,"5","카카오톡",1280,800)
        narrow=Shell(10,20,"5","카카오톡",400,640)
        active=[wide]
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        geometry=lambda sh:(0,0,sh.width,sh.height)
        header=[11,88,36,50,25,50019,0,1,1,0,48]
        stale=[16,102,33,219,19,50004,0,1,0,0,48]
        edit=[16,124,95,220,25,50004,1,1,0,0,48|512]
        cached={"bounds":list(geometry(wide)),"rows":[header,stale]}
        restored={"bounds":list(geometry(narrow)),"rows":[header,edit],
                  "_native_search_caret":[16,160,97,1,19]}
        current={**restored,"bounds":list(geometry(wide))}
        typed={**current,"rows":[header,[*edit[:-1],48|1024|16384]]}
        readings=[cached,cached,cached,restored,current,current,current,current,typed,typed]
        def resize(auth,action=None,*,expected):
            self.assertEqual((expected.xid,expected.pid),(wide.id,wide.pid))
            before=list(geometry(active[0])[2:])
            if action is None:
                return {"state":"observed","mode":"maximized","geometry":{"after":before}}
            active[0]=narrow if action=="restore" else wide
            return {"state":"changed","mode":"normal" if action=="restore" else "maximized",
                    "geometry":{"before":before,"after":list(geometry(active[0])[2:])}}
        with patch.object(h,"_main_shell",return_value=wide), \
             patch.object(h,"current_focus",return_value=None), \
             patch.object(room,"_guard_shell",side_effect=lambda sh,*a:geometry(sh)), \
             patch.object(room,"_observe",side_effect=readings), \
             patch.object(room,"_click_main") as click, \
             patch.object(h.nav,"visually_chat",return_value=True), \
             patch.object(h.nav,"shell_identity",side_effect=lambda *a,**k:active[0]), \
             patch.object(h.nav,"_geometry",side_effect=geometry), \
             patch.object(h.window_maximize,"display_mode",side_effect=resize) as display, \
             patch.object(h,"temporary_clipboard",return_value=nullcontext()), \
             patch.object(h.AutoSelfRoom,"repaint"),patch.object(h.time,"sleep"):
            final,frame,verified=room.prepare_search("합성방",authorize=Mock(),recover_query_paint=True)
        self.assertEqual(final,wide)
        self.assertIs(frame,typed)
        self.assertTrue(verified)
        self.assertEqual(active,[wide])
        self.assertEqual([c.args[1:] for c in display.call_args_list],[(),("restore",),("maximize",)])
        room.native.shortcut.assert_called_once_with(wide)
        self.assertEqual([c.args[0] for c in room.desktop.press.call_args_list],["ctrl+a","ctrl+v"])
        click.assert_not_called()

    def test_strict_search_neither_repaints_painted_missing_field_nor_uses_ocr(self):
        # 목적/방법: 제목에 겹치는 가짜 요소를 주고, 엄격 모드에서는
        # 복구·OCR·좌표 클릭·검색어 입력 없이 중단하는지 검증한다.
        shell=Shell(10,20,"5","카카오톡",1280,800)
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        frame={"bounds":[0,0,1280,800],"rows":[[11,88,36,50,25,50019,0,1,1,0,48],
                                               [16,102,33,219,19,50004,0,1,0,0,48]]}
        with patch.object(room,"_guard_shell"),patch.object(room,"_observe",return_value=frame), \
             patch.object(h.nav,"recover_activated_search") as recover, \
             patch.object(h.nav,"visually_chat") as ocr,patch.object(h.time,"sleep"):
            with self.assertRaisesRegex(NamedChatError,"strict_uia_search_unverified"):
                room._prepare_search_once(shell,"합성방",authorize=Mock(),strict=True,recover_query_paint=True)
        room.native.shortcut.assert_called_once_with(shell)
        room.desktop.press.assert_not_called()
        room.desktop.click.assert_not_called()
        recover.assert_not_called()
        ocr.assert_not_called()

    def test_narrow_main_recovers_stale_nonwhite_surface_before_search(self):
        # 목적/방법: 방에서 복귀했든 처음부터 메인에 있었든 같은 카카오
        # 좁은 창의 탭 소유권이 없으면 입력 전 한 번만 최대화한다.
        shell=Shell(42,9,"10","카카오톡",400,640)
        fresh=Shell(42,9,"10","카카오톡",1280,800)
        prior=Focus(85,85,"합성 채팅방",9,"10")
        data={"bounds":[0,0,400,640],"rows":[]}
        current={"bounds":[0,0,1280,800],"rows":[[11,88,36,50,25,50019,0,1,1,0,48]]}
        for previous in (None,prior):
            room=h.HybridRoom(desktop=Mock(),native=Mock())
            room.native.shortcut.side_effect=h.DesktopError("stop_after_confirmed_recovery")
            with self.subTest(previous=previous),patch.object(h,"current_focus",return_value=previous), \
                 patch.object(h,"assert_unique_room") as prior_guard, \
                 patch.object(room,"_guard_shell",side_effect=lambda sh,*a:(0,0,sh.width,sh.height)), \
                 patch.object(room,"_observe",side_effect=[data,current]) as read, \
                 patch.object(h,"shell_identity",return_value=fresh), \
                 patch.object(h,"_geometry",return_value=(0,0,1280,800)), \
                 patch.object(h.AutoSelfRoom,"header",return_value=("채팅",40)),patch.object(h,"_image"), \
                 patch.object(h.nav,"visually_chat",return_value=True),patch.object(h.time,"sleep"), \
                 patch.object(h.window_maximize,"display_mode",return_value={"state":"changed","mode":"maximized",
                     "geometry":{"before":[400,640],"after":[1280,800]}}) as resize:
                with self.assertRaisesRegex(h.DesktopError,"stop_after_confirmed_recovery"):
                    room._prepare_search_once(shell,"합성",authorize=Mock(),recover_query_paint=True)
            self.assertEqual(read.call_count,2)
            if previous is None:
                prior_guard.assert_not_called()
            else:
                prior_guard.assert_called_once_with(prior.title,prior)
            resize.assert_called_once()
            self.assertEqual(resize.call_args.args[1],"maximize")
            room.native.shortcut.assert_called_once_with(fresh)
            room.desktop.click_positioned.assert_not_called()
            room.desktop.press.assert_not_called()

    def test_return_recovery_rejects_replaced_main_without_any_input(self):
        # 목적/방법: 클라이언트가 교체됐거나 창 위치가 검증대로 바뀌지
        # 않으면 검색창 확인에 옛 스냅샷이나 다른 프로세스를 쓰지 않는다.
        shell=Shell(42,9,"10","카카오톡",400,640)
        prior=Focus(85,85,"합성 채팅방",9,"10")
        for resize_ok in (True,False):
            room=h.HybridRoom(desktop=Mock(),native=Mock())
            with self.subTest(resize_ok=resize_ok),patch.object(h,"current_focus",return_value=prior), \
                 patch.object(h,"assert_unique_room"),patch.object(room,"_guard_shell",return_value=(0,0,400,640)), \
                 patch.object(room,"_observe",return_value={"bounds":[0,0,400,640],"rows":[]}) as read, \
                 patch.object(h,"shell_identity",return_value=Shell(42,19,"11","카카오톡",1280,800)), \
                 patch.object(h,"_geometry",return_value=(0,0,1280,800)), \
                 patch.object(h.AutoSelfRoom,"header",return_value=None),patch.object(h,"_image"), \
                 patch.object(h.time,"sleep"), \
                 patch.object(h.window_maximize,"display_mode",return_value=(
                     {"state":"changed","mode":"maximized","geometry":{"before":[400,640],"after":[1280,800]}}
                     if resize_ok else {"state":"unconfirmed","mode":"normal"})) as resize:
                with self.assertRaisesRegex(NamedChatError,
                        "task_window_changed" if resize_ok else "main_reactivation_render_unverified"):
                    room._prepare_search_once(shell,"합성",authorize=Mock(),recover_query_paint=True)
            read.assert_called_once()
            resize.assert_called_once()
            room.native.shortcut.assert_not_called()
            room.desktop.click_positioned.assert_not_called()
            room.desktop.press.assert_not_called()

    def test_wide_unverified_tab_never_searches(self):
        # 목적/방법: 탭 후보 없음과 한 번 클릭했지만 전환되지 않은 경우 모두 검색·입력을 금지한다.
        shell=h.Shell(10,20,"5","카카오톡",1280,800)
        tab=[4,6,82,56,56,50019,0,1,1,0,48]
        for rows in ([],[tab]):
            with self.subTest(rows=rows):
                control,native=Mock(),Mock()
                room=h.HybridRoom(desktop=control,native=native)
                frame={"bounds":[0,0,1280,800],"rows":rows}
                with patch.object(room,"_observe",return_value=frame), \
                     patch.object(room,"_guard_shell"),patch.object(room,"_click_main") as click, \
                     patch.object(h.nav,"visually_chat",return_value=False),patch.object(h.time,"sleep"):
                    with self.assertRaisesRegex(h.NamedChatError,"hybrid_chat_header_unverified"):
                        room._prepare_search_once(shell,"합성방",authorize=Mock())
                self.assertEqual(click.call_count,int(bool(rows)))
                native.shortcut.assert_not_called()
                control.press.assert_not_called()

    def test_shared_room_search_tab_retries_only_confirmed_friends_and_stops_at_three(self):
        # 목적/방법: 실제 방 열기 흐름에서 3회 탭 클릭 후에도 친구 화면이면
        # 검색, 메시지 입력/전송을 실행하지 않는다. 새 Name·소유권·좌표 확인 필수.
        shell=h.Shell(10,20,"5","카카오톡",400,640)
        tab=[4,6,82,56,56,50019,0,1,1,0,48]
        friend=[3,6,22,56,56,50019,0,1,3,0,48]
        frame=snapshot(tab,friend)
        named={**frame,"name_scope":"signed_in_main","_native_shell":shell,
               "_native_geometry":(0,0,400,640),
               "names":[{"id":4,"name":"채팅","status":"read","source":"uia_current_name"},
                        {"id":3,"name":"친구","status":"read","source":"uia_current_name"}],
               "actionable":[{"id":4,"kind":"chats_tab"},{"id":3,"kind":"friends_tab"}]}
        for views,expected in ((["friends"]*5,3),(["friends","unknown"],1)):
            room=h.HybridRoom(desktop=Mock(),native=Mock())
            with self.subTest(expected=expected),patch.object(room,"_observe",return_value=frame), \
                 patch.object(room,"_guard_shell",return_value=(0,0,400,640)), \
                 patch.object(room,"_click_main") as click,patch.object(h,"inspect",return_value=named), \
                 patch.object(h.nav,"public_tab_view",side_effect=views), \
                 patch.object(h.nav,"visually_chat",return_value=False),patch.object(h.time,"sleep"):
                with self.assertRaisesRegex(NamedChatError,"hybrid_chat_header_unverified"):
                    room._prepare_search_once(shell,"합성",authorize=Mock())
                self.assertEqual(click.call_count,expected)
                room.native.shortcut.assert_not_called()
                room.desktop.press.assert_not_called()

    def test_new_hidden_chat_headings_trigger_one_maximize_recheck_without_searching(self):
        # 목적/방법: 탭 뒤에 생긴 비가시 제목 후보는 재그리기 1회만 허용하고 검색 근거로 사용하지 않는다.
        shell=h.Shell(10,20,"5","카카오톡",1280,800)
        tab=[4,6,82,56,56,50019,0,1,1,0,48]
        header=[11,88,36,50,25,50019,0,1,1,0,0]
        before={"bounds":[0,0,1280,800],"rows":[tab]}
        after={**before,"rows":[tab,header]}
        control,native=Mock(),Mock()
        room=h.HybridRoom(desktop=control,native=native)
        with patch.object(room,"_observe",side_effect=[before,after,after]), \
             patch.object(room,"_guard_shell"),patch.object(room,"_click_main") as click, \
             patch.object(h.nav,"visually_chat",return_value=False), \
             patch.object(h.nav,"shell_identity",return_value=shell), \
             patch.object(h.nav,"_geometry",return_value=(0,0,1280,800)), \
             patch.object(h.nav.window_maximize,"repaint_shortcut") as maximize, \
             patch.object(h.AutoSelfRoom,"repaint") as repaint,patch.object(h.time,"sleep"):
            with self.assertRaisesRegex(NamedChatError,"hybrid_chat_header_unverified"):
                room._prepare_search_once(shell,"합성방",authorize=Mock())
        click.assert_called_once()
        maximize.assert_not_called()
        repaint.assert_not_called()
        native.shortcut.assert_not_called()
        control.press.assert_not_called()

    def test_public_title_without_nested_arrow_uses_current_rectangle(self):
        # 목적/방법: 이동된 창에서도 제목 내부에 UIA로 확인된 버튼만 잘라낸다.
        # 친구·미판독·소유자가 다른 버튼을 채팅으로 인정하지 않는다.
        header=[11,88,36,50,25,50019,0,1,1,0,48]
        arrow=[12,122,41,16,16,50000,0,1,3,0,48]
        data=snapshot(header,arrow)
        data["bounds"][:2]=[420,80]
        for word,expected in (("채팅",True),("친구",False),("",False)):
            def read(frame,area):
                self.assertEqual((frame.x,frame.y),(420,80))
                return (word,None) if area==(86,34,122,63) else ("",None)
            with self.subTest(word=word),patch.object(h.AutoSelfRoom,"_search_label",side_effect=read), \
                 patch.object(h.AutoSelfRoom,"header",return_value=None):
                self.assertEqual(h.nav.visually_chat(data),expected)
        for rows in ([header,[*arrow[:-1],16]],[header,arrow,[99,*arrow[1:]]]):
            self.assertEqual(list(h.nav._public_heading_areas({**data,"rows":rows},header)),
                             [("uia_heading_crop",(86,34,140,63))])

    def test_post_tab_blank_frame_gets_one_maximize_recheck_without_reclick(self):
        # 목적/방법: 빈 제목 이후 첫 실제 화면을 기다린다. 빈 상태가 지속되거나
        # 친구 화면이면 입력 금지, 채팅 제목이 실제로 확인된 경우만 검색 허용.
        shell=h.Shell(10,20,"5","카카오톡",400,640)
        tab=[4,6,82,56,56,50019,0,1,1,0,48]
        hidden=[11,88,36,50,25,50019,0,1,1,0,0]
        visible=[*hidden[:-1],48]
        edit=[16,124,82,164,19,50004,1,1,0,0,48|16384]
        for final,passed in (("chat",True),("blank",False),("friends",False)):
            before=snapshot(tab)
            after=snapshot(tab,hidden,painted=False)
            fresh={**snapshot(tab,visible,edit,painted=final!="blank"),"title":final}
            control,native=Mock(),Mock()
            room=h.HybridRoom(desktop=control,native=native)
            frames=[before,after,fresh]+([fresh] if final!="blank" else [])
            with self.subTest(final=final),patch.object(room,"_observe",side_effect=frames), \
                 patch.object(room,"_guard_shell"),patch.object(room,"_click_main") as click, \
                 patch.object(h.nav,"visually_chat",side_effect=lambda d,**k:d.get("title")=="chat"), \
                 patch.object(h,"temporary_clipboard",return_value=nullcontext()), \
                 patch.object(h.nav,"shell_identity",return_value=shell), \
                 patch.object(h.nav,"_geometry",return_value=(0,0,400,640)), \
                 patch.object(h.nav.window_maximize,"repaint_shortcut") as maximize, \
                 patch.object(h.AutoSelfRoom,"repaint"),patch.object(h.time,"sleep"):
                if passed:
                    self.assertTrue(room._prepare_search_once(shell,"합성",authorize=Mock())[2])
                    self.assertEqual([c.args[2][0] for c in click.call_args_list],[4,16])
                else:
                    error="main_render_unconfirmed" if final=="blank" else "hybrid_chat_header_unverified"
                    with self.assertRaisesRegex(NamedChatError,error):
                        room._prepare_search_once(shell,"합성",authorize=Mock())
                    click.assert_called_once()
                    native.shortcut.assert_not_called()
                    control.press.assert_not_called()
                maximize.assert_called_once()

    def test_strict_repaint_requires_element_evidence_never_pixels(self):
        # 목적/방법: 엄격 모드에서 숨은 제목의 전환은 한 번 갱신할 수 있으나
        # HWND 소유권만 회복된 경우는 거부한다. UIA 일치 후에도 OCR은 호출하지 않는다.
        shell=h.Shell(10,20,"5","카카오톡",400,640)
        tab=[4,6,82,56,56,50019,0,1,1,0,48]
        hidden=[11,88,36,50,25,50019,0,1,1,0,0]
        edit=[16,124,82,164,19,50004,1,1,0,0,48|16384]
        for flags,passed in ((48,False),(48|64,True)):
            ready=snapshot(tab,[*hidden[:-1],flags],edit)
            frames=[snapshot(tab),snapshot(tab,hidden),ready]+([ready] if passed else [])
            room=h.HybridRoom(desktop=Mock(),native=Mock())
            with self.subTest(flags=flags),patch.object(room,"_observe",side_effect=frames), \
                 patch.object(room,"_guard_shell"),patch.object(room,"_click_main") as click, \
                 patch.object(h.nav,"visually_chat",side_effect=AssertionError("unexpected OCR")), \
                 patch.object(h,"temporary_clipboard",return_value=nullcontext()), \
                 patch.object(h.nav,"shell_identity",return_value=shell), \
                 patch.object(h.nav,"_geometry",return_value=(0,0,400,640)), \
                 patch.object(h.nav.window_maximize,"repaint_shortcut") as maximize, \
                 patch.object(h.AutoSelfRoom,"repaint"),patch.object(h.time,"sleep"):
                if passed:
                    self.assertTrue(room._prepare_search_once(shell,"합성",authorize=Mock(),strict=True)[2])
                else:
                    with self.assertRaisesRegex(NamedChatError,"hybrid_chat_header_unverified"):
                        room._prepare_search_once(shell,"합성",authorize=Mock(),strict=True)
                    click.assert_called_once()
                    room.desktop.press.assert_not_called()

    def test_failed_maximize_does_not_click_the_stale_friends_view(self):
        # 목적/방법: UIA는 Chats이지만 그려진 제목은 Friends이며, 최대화
        # 복구 자체가 실패했을 때 클릭이나 키 입력을 하지 않는다.
        shell=h.Shell(10,20,"5","카카오톡",400,640)
        frame=snapshot([11,88,36,50,25,50019,1,1,1,0,48],painted=False)
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        def stale(data,*,probes,**kwargs):
            probes.append({"result":"친구"})
            return False
        with patch.object(room,"_observe",return_value=frame),patch.object(room,"_guard_shell"), \
             patch.object(room,"_click_main") as click,patch.object(h.nav,"visually_chat",side_effect=stale), \
             patch.object(h.nav,"shell_identity",return_value=shell), \
             patch.object(h.nav.window_maximize,"repaint_shortcut",side_effect=NamedChatError("render_resize_unconfirmed")) as maximize:
            with self.assertRaisesRegex(NamedChatError,"main_render_unconfirmed"):
                room._prepare_search_once(shell,"합성",authorize=Mock())
        maximize.assert_called_once()
        click.assert_not_called()
        room.desktop.press.assert_not_called()

    def test_native_composer_recovery_requires_proven_bottom_edit(self):
        flags=262144|1|2|4|16|32|128|512
        row=[1,5,400,370,130,50004,1,1,0,0,flags]
        _,found,_=self._inspect_composer([row])
        self.assertEqual(found,row)
        bad=[*row[:2],380,*row[3:]]
        with self.assertRaisesRegex(NamedChatError,"hybrid_composer_unverified"):
            self._inspect_composer([bad])


    def test_composer_pointer_settles_before_click_and_rejects_late_owner_change(self):
        # 목적/방법: 늦게 반영된 포인터가 정확한 중심과 같은 방일 때만 클릭.
        # 최종 스냅숏 중 다른 창이 포인터를 가리면 클릭·키 입력 금지.
        focus=Focus(42,42,"합성방",9,"10")
        control=Mock()
        room=h.HybridRoom(desktop=control,native=Mock())
        data,row,im=self._prior_composer()
        x,y,w,ht=row[1:5]
        point=(data["bounds"][0]+x+w//2,data["bounds"][1]+y+ht//2)
        stale=((1,1),(99,))
        exact=(point,(42,))
        for final in (exact,(point,(99,))):
            control.reset_mock()
            with self.subTest(same_room=final==exact),patch.object(room,"_guard_composer_geometry"), \
                 patch.object(h,"_crop",return_value=Image.new("RGB",(400,640),"white")), \
                 patch.object(h,"_same_pixels",return_value=True), \
                 patch.object(h,"_pointer_path",side_effect=[stale,stale,exact,final]), \
                 patch.object(h,"_run") as move,patch.object(h.time,"sleep"):
                if final==exact:
                    room._click_composer(focus,data,row,im,Mock())
                    control.click.assert_called_once_with(*point)
                else:
                    with self.assertRaisesRegex(NamedChatError,"hybrid_composer_unverified"):
                        room._click_composer(focus,data,row,im,Mock())
                    control.click.assert_not_called()
                move.assert_called_once()
                control.press.assert_not_called()


    def test_pointer_owner_failure_uses_exact_native_edit_without_any_click(self):
        # 목적/방법: X11은 다른 창을 가리키지만, 클리핑 후 복원한 Win32
        # 절대 좌표의 동일 편집칸이 직접 포커스를 증명할 때만 성공.
        focus=Focus(42,42,"합성방",9,"10")
        control=Mock()
        room=h.HybridRoom(desktop=control,native=Mock())
        raw={"bounds":[43,66,402,643],"rows":[[1,79,453,321,90,50004,1,1,0,0,48]]}
        data=h.align_snapshot(raw,(45,70,400,639))
        row=data["rows"][0]
        img=Image.new("RGB",(321,90),"white")
        with patch.object(room,"_guard_composer_geometry"), \
             patch.object(h,"_crop",return_value=Image.new("RGB",(400,639),"white")), \
             patch.object(h,"settle_pointer",return_value="owner"), \
             patch.object(h,"_run",side_effect=[b"",b"focused_exact_uia\n"]) as bridge:
            self.assertEqual(room._click_composer(focus,data,row,img,Mock(),allow_native_focus=True),"uia_focus")
            self.assertEqual(bridge.call_count,2)
            self.assertEqual(bridge.call_args_list[0].args[2],"check_room_composer_focus")
            bridge.assert_called_with("wine","/opt/kakao/kakao-accessibility.exe",
                "focus_room_composer","합성방","122,519,443,609",timeout=8,expected_xid=focus.window)
        control.click.assert_not_called()
        control.press.assert_not_called()

    def test_native_composer_bridge_rejects_stale_mismatched_or_unconfirmed_edit(self):
        # 목적/방법: 재사용 스냅숏, 모호한 소유권, 오동작하는 helper를 각각
        # 주입하며 실제 클릭·입력 없이 중단되는지 검증한다.
        focus=Focus(42,42,"합성방",9,"10")
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        data,row,_=self._prior_composer()
        data["rows"]=[row]
        for bad,edit in (({**data,"prior_geometry":True},row),(data,[*row[:-1],16])):
            with patch.object(h,"_run") as bridge,self.assertRaisesRegex(NamedChatError,"hybrid_composer_unverified"):
                room._native_composer_focus(focus,bad,edit,Mock())
            bridge.assert_not_called()
        with patch.object(room,"_guard_composer_geometry"), \
             patch.object(h,"_run",return_value=b""),self.assertRaisesRegex(NamedChatError,"hybrid_composer_unverified"):
            room._native_composer_focus(focus,data,row,Mock())
        room.desktop.press.assert_not_called()

    def test_delayed_pointer_does_not_trigger_the_native_focus_path(self):
        # 목적/방법: 포인터 지연과 소유 불일치를 구분한다. 단순 위치 실패
        # 에는 네이티브 전환도, 클릭도 허용하지 않는다.
        focus=Focus(42,42,"합성방",9,"10")
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        data,row,img=self._prior_composer()
        with patch.object(room,"_guard_composer_geometry"), \
             patch.object(h,"_crop",return_value=Image.new("RGB",(400,640),"white")), \
             patch.object(h,"settle_pointer",return_value="position"), \
             patch.object(room,"_native_composer_focus",side_effect=NamedChatError("hybrid_composer_unverified")) as bridge, \
             self.assertRaisesRegex(NamedChatError,"hybrid_composer_unverified"):
            room._click_composer(focus,data,row,img,Mock(),allow_native_focus=True)
        bridge.assert_called_once()
        self.assertFalse(bridge.call_args.kwargs.get("set_focus"))
        room.desktop.click.assert_not_called()


    def test_tight_placeholder_reaches_native_focus_when_wine_hides_value(self):
        # 목적/방법: 이동·클리핑된 채팅창에서 정확한 안내 문구를 2회 읽는다.
        # 첫 토큰 위치가 OCR 모드에 따라 달라도 동일한 색상 경계·Edit
        # 화면 및 내부 영역이면 직접 포커스 검증으로 진행한다.
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        focus=Focus(42,42,"합성방",9,"10")
        data={"bounds":[42,55,398,635],"native_geometry":(40,50,400,640)}
        row=[1,3,514,385,110,50004,1,1,0,0,48]
        data["rows"]=[row]
        img=Image.new("RGB",(385,110),"white")
        room_frame=Image.new("RGB",(400,640),"#b4c8d8")
        room_frame.paste((255,255,255),(0,514,400,640))
        with patch.object(room,"_snapshot_room",return_value=(data,row,img)), \
             patch.object(room,"_guard_composer_geometry"),patch.object(h,"_crop",return_value=room_frame), \
             patch("app.handler.visual_composer._anchor",side_effect=[(13,521),(31,529)]) as anchor, \
             patch.object(h,"_exact_ocr") as wide,patch.object(room,"_click_composer",return_value="uia_focus") as editor, \
             patch.object(room,"_native_composer_focus") as check,patch.object(h,"paste_draft") as paste, \
             patch.object(room,"_repaint"),patch.object(h.time,"sleep"):
            auth=Mock()
            room.paste(focus,"합성 초안",authorize=auth,allow_native_focus=True)
        self.assertEqual(anchor.call_count,2)
        wide.assert_not_called()
        editor.assert_called_once_with(focus,data,row,img,auth,allow_native_focus=True)
        check.assert_called_once_with(focus,data,row,auth)
        paste.assert_called_once_with("합성 초안",window_id=42,expected_title="합성방")
        room.desktop.press.assert_not_called()

    def test_empty_anchor_never_overrides_nonempty_changed_or_foreign_edit(self):
        # 목적/방법: 비어 있지 않다는 UIA 값, Edit 밖 문구, 새로 바뀐
        # 입력 픽셀, 두 프레임 사이에 이동한 실제 경계를 각각 차단한다.
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        focus=Focus(42,42,"합성방",9,"10")
        data={"bounds":[0,0,400,640],"native_geometry":(0,0,400,640)}
        initial=Image.new("RGB",(380,110),"white")
        white=Image.new("RGB",(400,640),"#b4c8d8")
        white.paste((255,255,255),(0,510,400,640))
        moved=Image.new("RGB",(400,640),"#b4c8d8")
        moved.paste((255,255,255),(0,517,400,640))
        changed=Image.new("RGB",(400,640),"black")
        cases=[
            (1024|48,[white],[(20,530)],"hybrid_composer_not_empty",0),
            (48,[white],[(20,505)],"hybrid_composer_unverified",1),
            (48,[white,changed],[(20,530)],"hybrid_composer_unverified",1),
            (48,[white,moved],[(20,530)],"hybrid_composer_unverified",1),
            (48,[white,white],[(20,530),(120,530)],"hybrid_composer_unverified",2),
            (16,[white],[(20,530)],"hybrid_composer_unverified",0),
        ]
        for flags,frames,anchors,expected,n in cases:
            row=[1,10,520,380,110,50004,1,1,0,0,flags]
            data["rows"]=[row]
            with self.subTest(flags=flags,anchors=anchors), \
                 patch.object(room,"_snapshot_room",return_value=(data,row,initial)), \
                 patch.object(room,"_guard_composer_geometry"),patch.object(h,"_crop",side_effect=frames), \
                 patch("app.handler.visual_composer._anchor",side_effect=anchors) as anchor, \
                 patch.object(room,"_click_composer") as editor,patch.object(h,"paste_draft") as paste, \
                 patch.object(h.time,"sleep"),self.assertRaisesRegex(NamedChatError,expected):
                room.paste(focus,"합성 초안",authorize=Mock(),allow_native_focus=True)
            self.assertEqual(anchor.call_count,n)
            editor.assert_not_called()
            paste.assert_not_called()


    def test_native_focus_stage_receipts_are_exact_and_redacted(self):
        # 목적/방법: 정확한 UIA/MSAA 확인 응답만 허용하고 방 이름이나
        # 명령 오류에 담긴 테스트 문자열을 로그에 기록하지 않는다.
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        focus=Focus(42,42,"합성 비밀 방",9,"10")
        data,row,_=self._prior_composer()
        data["rows"]=[row]
        auth=Mock()
        for evidence in ("uia","msaa","win32"):
            with self.subTest(evidence=evidence),patch.object(room,"_guard_composer_geometry"), \
                 patch.object(h,"_run",return_value=f"focused_exact_{evidence}\n".encode()), \
                 patch("builtins.print") as log:
                room._native_composer_focus(focus,data,row,auth)
            log.assert_called_once_with("KAKAO_HYBRID composer_native_focus","recheck","verified",evidence,flush=True)
        for rc,reason in ((64,"edit_missing"),(68,"edit_ambiguous"),(69,"win32_owner"),
                          (70,"not_editable"),(71,"gui_focus"),(74,"not_focusable"),(75,"role")):
            failure=h.DesktopCommandError("합성 비밀 방",kind="exit",returncode=rc)
            with self.subTest(reason=reason),patch.object(room,"_guard_composer_geometry"), \
                 patch.object(h,"_run",side_effect=failure),patch("builtins.print") as log, \
                 self.assertRaisesRegex(NamedChatError,"hybrid_composer_unverified"):
                room._native_composer_focus(focus,data,row,auth)
            log.assert_called_once_with("KAKAO_HYBRID composer_native_focus","recheck",reason,flush=True)
            self.assertNotIn(focus.title,str(log.call_args_list))
        room.desktop.click.assert_not_called()
        room.desktop.press.assert_not_called()


    def test_native_targeted_focus_requires_separate_read_only_receipt_before_write(self):
        # 목적/방법: 제한된 네이티브 포커스와 읽기-only 재확인을 구별한다.
        # 재확인이 클릭을 다시 했다고 응답하거나 포커스 증거가 없으면 차단.
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        focus=Focus(42,42,"합성 방",9,"10")
        data,row,_=self._prior_composer()
        data["rows"]=[row]
        auth=Mock()
        for evidence in ("caret","win32"):
            with self.subTest(evidence=evidence),patch.object(room,"_guard_composer_geometry"), \
                 patch.object(h,"_run",side_effect=[f"focused_exact_{evidence}_targeted\n".encode(),
                    f"focused_exact_{evidence}\n".encode(),f"focused_exact_{evidence}_targeted\n".encode()]) as bridge:
                room._native_composer_focus(focus,data,row,auth,set_focus=True)
                room._native_composer_focus(focus,data,row,auth)
                with self.assertRaisesRegex(NamedChatError,"hybrid_composer_unverified"):
                    room._native_composer_focus(focus,data,row,auth)
            self.assertEqual([c.args[2] for c in bridge.call_args_list],[
                "focus_room_composer","check_room_composer_focus","check_room_composer_focus"])
        room.desktop.click.assert_not_called()
        room.desktop.press.assert_not_called()

    def test_uncertain_targeted_focus_does_not_fall_back_to_physical_input(self):
        # 목적/방법: 네이티브 DOWN/UP/결과가 불확실하거나 출력이 누락되면
        # 대체 물리 클릭을 시작할 수 있는 오류와 구분하여 중단한다.
        room=h.HybridRoom(desktop=Mock(),native=Mock())
        focus=Focus(42,42,"합성 방",9,"10")
        data,row,_=self._prior_composer()
        data["rows"]=[row]
        responses=(h.DesktopCommandError("down",kind="exit",returncode=77),
                   h.DesktopCommandError("focus",kind="exit",returncode=78),
                   h.DesktopCommandError("up",kind="exit",returncode=79),
                   h.DesktopCommandError("timeout",kind="timeout"),b"")
        for response in responses:
            with self.subTest(kind=type(response).__name__),patch.object(room,"_guard_composer_geometry"), \
                 patch.object(h,"_run",side_effect=[response]) as bridge, \
                 self.assertRaisesRegex(NamedChatError,"hybrid_draft_unverified"):
                room._native_composer_focus(focus,data,row,Mock(),set_focus=True)
            bridge.assert_called_once()
        room.desktop.click.assert_not_called()
        room.desktop.press.assert_not_called()
