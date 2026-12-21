"""Read-only synthetic comparison tests; never invoke a real desktop."""
import base64
from contextlib import nullcontext
from io import BytesIO
import json
import unittest
from unittest.mock import Mock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image

from app import accessibility_overlay as overlay, main
from app.closed_room_target import Shell
from app.desktop_control import DesktopError


def picture(color):
    out=BytesIO()
    Image.new("RGB",(600,800),color).save(out,format="PNG")
    return out.getvalue()


class OverlayTests(unittest.TestCase):
    def setUp(self):
        self.data={"bounds":[10,20,400,640],"total":2,"rows":[
            [1,12,40,30,30,50000,1,1,0,1,32],
            [2,100,200,200,45,50007,1,0,0,0,256],
        ]}
        self.raw=json.dumps(self.data).encode()
        self.shell=Shell(10,15,"4","카카오톡",400,640)
        self.control=Mock()
        self.control.screenshot_png.side_effect=[picture("red"),picture("red")]
        self.enterContext(patch.object(overlay,"desktop_transaction",return_value=nullcontext()))
        self.identity=self.enterContext(patch.object(overlay,"shell_identity",return_value=self.shell))
        self.geom=self.enterContext(patch.object(overlay,"_geometry",return_value=(10,20,400,640)))
        self.run=self.enterContext(patch.object(overlay,"_run",side_effect=lambda *args,**kwargs:self.raw if args[0]=="wine" else b"10"))

    def test_snapshot_in_memory_unowned_rows_remain_diagnostics(self):
        # 목적/방법: 미확인 후보도 표시되나 클릭·키 입력은 하지 않는지 확인한다.
        auth=Mock()
        result=overlay.inspect(auth,self.control)
        self.assertEqual(result["rows"],self.data["rows"])
        with Image.open(BytesIO(base64.b64decode(result["png"]))) as image:
            self.assertEqual(image.size,(400,640))
        self.assertEqual(auth.call_count,2)
        self.control.click.assert_not_called()
        self.control.press.assert_not_called()
        self.assertEqual([c.args[0] for c in self.run.call_args_list],["xdotool","wine"])
        self.assertEqual(self.run.call_args.args[2],"inspect")

    def test_changed_pixels_reject_comparison(self):
        # 목적/방법: 도중에 실제 화면이 바뀌면 잘못된 동일 프레임 비교를 반환하지 않는다.
        self.control.screenshot_png.side_effect=[picture("red"),picture("blue")]
        with self.assertRaisesRegex(DesktopError,"frame_changed"):
            overlay.inspect(Mock(),self.control)

    def test_only_cursor_sized_difference_inside_verified_edit_is_allowed(self):
        # 목적/방법: 깜빡이는 커서는 허용하지만 넓은 변화와 다른 위치 변화는 차단.
        from PIL import ImageDraw
        first=Image.new("RGB",(400,640),"white")
        second=first.copy()
        data={**self.data,"rows":[[1,100,80,200,26,50004,0,1,3,0,48]]}
        ImageDraw.Draw(second).rectangle((106,83,107,100),fill="black")
        self.assertTrue(overlay.same_frame(first,second,data))
        self.assertFalse(overlay.same_frame(first,second,self.data))
        ImageDraw.Draw(second).rectangle((300,120,330,150),fill="black")
        self.assertFalse(overlay.same_frame(first,second,data))

    def test_geometry_disagreement_rejects_mapping(self):
        # 목적/방법: Win32와 X11의 좌표가 크게 다르면 임의로 끼워 맞추지 않는다.
        self.geom.return_value=(100,20,400,640)
        with self.assertRaisesRegex(DesktopError,"geometry_mismatch"):
            overlay.inspect(Mock(),self.control)

    def test_window_switch_rejects_mapping(self):
        # 목적/방법: 동일 프레임을 촬영했어도 다른 창/프로세스이면 반환하지 않는다.
        self.identity.side_effect=[self.shell,Shell(11,15,"4","카카오톡",400,640)]
        with self.assertRaisesRegex(DesktopError,"window_changed"):
            overlay.inspect(Mock(),self.control)

    def test_value_classification_only_for_edit_no_raw_text(self):
        # 목적/방법: 값 존재 여부만 Edit에 허용하며 서로 모순되는 플래그는 거부한다.
        edit=[1,100,80,200,26,50004,0,1,0,0,48|512]
        data={**self.data,"rows":[edit]}
        self.assertEqual(overlay.parse(json.dumps(data).encode()),data)
        edit[-1]=48|512|1024
        with self.assertRaises(ValueError):
            overlay.parse(json.dumps(data).encode())

    def test_exact_name_flag_requires_list_item_and_candidate(self):
        # 목적/방법: 새 완전 일치 flag는 이름 후보 목록 행에서만 유효하다.
        row=[1,82,114,304,70,50007,0,1,4,0,48|2048|65536]
        data={**self.data,"rows":[row]}
        self.assertEqual(overlay.parse(json.dumps(data).encode()),data)
        for invalid in ([*row[:-1],48|65536], [*row[:5],50004,*row[6:]]):
            with self.assertRaises(ValueError):
                overlay.parse(json.dumps({**data,"rows":[invalid]}).encode())

    def test_title_point_flag_only_for_search_list_rows(self):
        # 제목 위치의 소유권은 검색 결과 역할에만 허용하고 방 안이나 Edit에 쓰지 않는다.
        row=[1,82,114,304,70,50007,0,1,5,0,8192|524288]
        data={**self.data,"rows":[row]}
        self.assertEqual(overlay.parse(json.dumps(data).encode()),data)
        with self.assertRaises(ValueError):
            overlay.parse(json.dumps(data).encode(),room=True)
        with self.assertRaises(ValueError):
            overlay.parse(json.dumps({**data,"rows":[[*row[:5],50004,*row[6:]]]}).encode())

    def test_name_shape_diagnostic_rejects_raw_strings_and_unowned_ids(self):
        # 목적/방법: 목록 후보의 숫자형 구분자 데이터만 허용하고 원문이나 다른 행의 값은 거부한다.
        row=[1,82,114,304,70,50007,0,1,4,0,48|2048]
        data={**self.data,"rows":[row],"name_evidence":[[1,6,0,0,0,0,0]]}
        self.assertEqual(overlay.parse(json.dumps(data).encode()),data)
        for bad in ([[1,"raw private label",0,0,0,0,0]], [[2,6,0,0,0,0,0]], [[1,13,0,0,0,0,0]]):
            with self.assertRaises(ValueError):
                overlay.parse(json.dumps({**data,"name_evidence":bad}).encode())

    def test_maximized_borders_preserve_absolute_hit_coordinates(self):
        raw={"bounds":[-8,-24,1296,848],"client_bounds":[0,0,1280,800],
             "total":2,"rows":[[1,408,224,80,60,50000,1,1,0,1,48],
                               [2,2,20,12,16,50000,1,1,0,1,48]]}
        data=overlay.parse(json.dumps(raw).encode())
        aligned=overlay.align_snapshot(data,(0,0,1280,800))
        self.assertEqual(aligned["bounds"],[0,0,1280,800])
        self.assertEqual(aligned["rows"],[[1,400,200,80,60,50000,1,1,0,1,48]])
        self.assertNotIn("client_bounds",aligned)
        with self.assertRaisesRegex(DesktopError,"geometry_mismatch"):
            overlay.align_snapshot(data,(0,0,800,600))

    def test_focused_nonempty_edit_flag_is_internal_to_room(self):
        row=[1,50,500,260,25,50004,1,1,0,0,48|1024|131072]
        data={**self.data,"rows":[row]}
        self.assertEqual(overlay.parse(json.dumps(data).encode(),room=True),data)
        with self.assertRaises(ValueError):
            overlay.parse(json.dumps(data).encode())
        row[-1]=48|131072
        with self.assertRaises(ValueError):
            overlay.parse(json.dumps(data).encode(),room=True)

    def test_native_composer_flag_requires_owned_visible_room_edit(self):
        owned=262144|1|2|4|16|32|128|1024
        row=[1,50,500,260,26,50004,1,1,0,0,owned]
        data={**self.data,"rows":[row]}
        self.assertEqual(overlay.parse(json.dumps(data).encode(),room=True),data)
        with self.assertRaises(ValueError):
            overlay.parse(json.dumps(data).encode())
        for bad in ([*row[:6],0,*row[7:]], [*row[:5],50007,*row[6:]], [*row[:-1],owned&~32]):
            with self.assertRaises(ValueError):
                overlay.parse(json.dumps({**data,"rows":[bad]}).encode(),room=True)

    def test_parser_rejects_text_and_duplicate_or_outside_geometry(self):
        # 목적/방법: 개인 텍스트, 중복 번호, 크기 범위를 벗어난 네이티브 응답을 거부한다.
        for value in [
            {**self.data,"private":"text"},
            {**self.data,"rows":[self.data["rows"][0]]*2},
            {**self.data,"rows":[[1,390,40,30,30,50000,1,1,0,1,32]]},
            {**self.data,"rows":[[1,12,40,30,30,50000,1,0,2,1,32]]},
        ]:
            with self.assertRaises(ValueError):
                overlay.parse(json.dumps(value).encode())

    def test_http_uses_existing_viewer_permissions_and_no_cache(self):
        # 목적/방법: 실제 HTTP 진단 경로가 인증 없이는 서비스에 접근하지 못하며 결과를 캐시하지 않는다.
        client=TestClient(main.app)
        def authorize(value):
            if value!="Bearer fixture":
                raise HTTPException(401,detail={"code":"viewer_session_required"})
        with patch.object(main,"authorize_viewer_session",side_effect=authorize),patch.object(overlay,"inspect",return_value=self.data) as inspect:
            path="/v1/desktop/screenshot?accessibility_overlay=true"
            self.assertEqual(client.get(path).status_code,401)
            inspect.assert_not_called()
            r=client.get(path,headers={"Authorization":"Bearer fixture"})
            self.assertEqual(r.status_code,200)
            self.assertEqual(r.headers["Cache-Control"],"no-store")
            self.assertEqual(r.json(),self.data)
            inspect.assert_called_once()

    def test_native_geometry_context_is_internal_opt_in(self):
        # 목적: 입력 경로는 X11 원래 위치를 캡처하지만 공개 UIA 진단은 네이티브 핸들을 제공하지 않는다.
        # 방법: 비공개 플래그를 호출해 위치 및 같은 창 증거를 검증.
        result=overlay.inspect(Mock(),self.control,native_context=True)
        self.assertEqual(result["_native_shell"],self.shell)
        self.assertEqual(result["_native_geometry"],(10,20,400,640))

    def test_resized_search_caret_allows_only_verified_edit(self):
        # 목적: 높이가 커진 창의 검색 입력칸에서도 커서 깜빡임만 허용한다.
        # 방법: 높이 790의 현재 Edit 내부 2x19 픽셀 변화와 외부 변화를 대조.
        from PIL import ImageDraw
        first=Image.new("RGB",(580,790),"white")
        second=first.copy()
        data={"bounds":[0,0,580,790],"rows":[[1,100,130,200,26,50004,0,1,3,0,48]]}
        ImageDraw.Draw(second).rectangle((106,133,107,151),fill="black")
        self.assertTrue(overlay.same_frame(first,second,data))
        third=first.copy()
        ImageDraw.Draw(third).rectangle((10,133,11,151),fill="black")
        self.assertFalse(overlay.same_frame(first,third,data))


    def test_login_diagnostic_classifies_both_fields_without_capturing_or_input(self):
        # 목적/방법: 공개 진단은 UIA 유형만 반환하고 캡처·OCR·입력을 실행하지 않는다.
        self.raw = json.dumps({"bounds":[10,20,400,640],"edits":[
            [70,212,260,32,0,1,1,1], [70,244,260,32,1,1,1,0]
        ]}).encode()
        auth=Mock()
        with patch.object(overlay, "DesktopControl") as desktop:
            result=overlay.inspect_login(auth)
        self.assertEqual(result, {"bounds":[10,20,400,640],"fields_verified":True,"edits":[
            {"bounds":[70,212,260,32],"is_password":False,"enabled":True,"focusable":True,"focused":True},
            {"bounds":[70,244,260,32],"is_password":True,"enabled":True,"focusable":True,"focused":False}
        ]})
        desktop.assert_not_called()
        self.assertEqual(auth.call_count,2)
        self.assertEqual(self.run.call_args.args[2],"inspect_login")

    def test_login_diagnostic_never_guesses_unsupported_password_property(self):
        # 목적/방법: UIA 제공자가 IsPassword를 제공하지 않으면 미확인으로만 표시한다.
        self.raw=b'{"bounds":[10,20,400,640],"edits":[[70,210,260,32,0,1,1,1],[70,246,260,32,-1,1,1,0]]}'
        result=overlay.inspect_login(Mock())
        self.assertFalse(result["fields_verified"])
        self.assertIsNone(result["edits"][1]["is_password"])

    def test_login_diagnostic_rejects_window_switch_and_private_data(self):
        # 목적/방법: 조회 중 창 전환을 거부하고 네이티브 결과에 문자열 값을 허용하지 않는다.
        self.raw=b'{"bounds":[10,20,400,640],"edits":[[70,210,260,32,0,1,1,1,"raw"]]}'
        with self.assertRaises(ValueError):
            overlay.inspect_login(Mock())
        self.raw=b'{"bounds":[10,20,400,640],"edits":[]}'
        self.identity.side_effect=[self.shell,Shell(11,15,"4","카카오톡",400,640)]
        with self.assertRaisesRegex(DesktopError,"window_changed"):
            overlay.inspect_login(Mock())

    def test_login_diagnostic_http_needs_viewer_session_and_never_issues_tickets(self):
        # 목적/방법: 운영과 같은 HTTP 화면 경로에서 인증·캐시 차단·읽기 전용 동작을 검증한다.
        client=TestClient(main.app)
        def authorize(value):
            if value!="Bearer fixture":
                raise HTTPException(401,detail={"code":"viewer_session_required"})
        data={"bounds":[10,20,400,640],"edits":[],"fields_verified":False}
        with patch.object(main,"authorize_viewer_session",side_effect=authorize), \
                patch.object(overlay,"inspect_login",return_value=data) as inspect, \
                patch.object(overlay,"inspect") as image_overlay:
            path="/v1/desktop/screenshot?login_fields=true"
            self.assertEqual(client.get(path).status_code,401)
            inspect.assert_not_called()
            r=client.get(path,headers={"Authorization":"Bearer fixture"})
            self.assertEqual(r.status_code,200)
            self.assertEqual(r.headers["Cache-Control"],"no-store")
            self.assertEqual(r.json(),data)
            image_overlay.assert_not_called()
