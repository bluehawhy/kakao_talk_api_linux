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

from app.uia import accessibility_overlay as overlay
from app import main
from app.handler.closed_room_target import Shell
from app.desktop.desktop_control import DesktopError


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


class RawNameTests(unittest.TestCase):
    def setUp(self):
        self.data={"bounds":[10,20,400,640],"total":5,"rows":[
            [1,6,82,56,56,50019,0,1,1,0,48],
            [2,68,114,332,425,50008,0,0,0,0,0],
            [3,82,114,304,70,50007,0,0,0,0,0],
            [4,82,190,304,60,50029,0,0,0,0,0],
            [5,82,280,304,70,50030,0,0,0,0,0],
        ],"name_scope":"signed_in_main","actionable":[],"names":[
            {"id":1,"status":"read","source":"uia_current_name","name":"채팅 (1)"},
            {"id":2,"status":"blocked_policy","source":None,"name":None},
            {"id":3,"status":"read","source":"legacy_iaccessible","name":"샘플 방  🧪\n미리보기"},
            {"id":4,"status":"empty","source":"uia_current_name","name":""},
            {"id":5,"status":"blocked_policy","source":None,"name":None},
        ]}

    def parse(self):
        return overlay.parse(json.dumps(self.data).encode(),include_names=True)

    def test_exact_name_and_providers_preserve_all_rows(self):
        # 목적/방법: 후보 숫자 배열, 공백·줄바꿈·이모지, Name 출처와 실제 빈 값을 그대로 확인.
        snapshot=self.parse()
        self.assertEqual(snapshot,self.data)
        self.assertEqual(snapshot["names"][2]["name"],"샘플 방  🧪\n미리보기")
        self.assertEqual(snapshot["names"][2]["source"],"legacy_iaccessible")
        self.assertEqual(snapshot["names"][3]["name"],"")
        with self.assertRaisesRegex(ValueError,"invalid schema"):
            overlay.parse(json.dumps(self.data).encode())

    def test_actual_integrated_search_button_public_name_not_generic_neighbor(self):
        # Live shape reproduced without account/room data: only the measured
        # fixed Search+shortcut Name authorizes the 32px header button.
        self.data["total"]=7
        self.data["rows"] += [[6,280,32,32,32,50000,0,1,0,0,48],
                              [7,334,30,60,24,50000,0,1,0,0,48]]
        self.data["names"] += [{"id":6,"status":"read","source":"uia_current_name","name":"통합검색 Ctrl+F"},
                               {"id":7,"status":"blocked_policy","source":None,"name":None}]
        self.data["actionable"]=[{"id":6,"kind":"search_button"},{"id":7,"kind":"search_button"}]
        parsed=self.parse()
        self.assertEqual(parsed["actionable"],[{"id":6,"kind":"search_button"}])
        self.assertNotIn("통합검색",overlay.PUBLIC_MAIN_NAMES)

    def test_prune_names_with_geometry_and_block_wrong_view_or_content_role(self):
        # 목적/방법: 같은 좌표 검증 후 제거된 행의 원문도 제거하고 방 본문과 로그인 뷰는 비공개.
        snapshot=overlay.align_snapshot(self.parse(),(10,20,368,640))
        self.assertEqual([n["id"] for n in snapshot["names"]],[1])
        self.data["names"][4].update(status="read",source="uia_current_name",name="가상 받은 메시지")
        denied=self.parse()["names"][4]
        self.assertEqual(denied,{"id":5,"status":"blocked_policy","source":None,"name":None})
        self.data["names"][4].update(status="blocked_policy",source=None,name=None)
        self.data["name_scope"]="main_unverified"
        with self.assertRaisesRegex(ValueError,"outside authorized scope"):
            self.parse()

    def test_ordinary_list_preview_words_and_numbers_are_not_password_fields(self):
        # 일반 목록의 메시지 단어/숫자는 비밀번호 입력 UI가 아니다.
        self.data["names"][2]["name"]="샘플 방\n인증 번호 432109"
        out=self.parse()
        self.assertEqual(out["names"][2],{"id":3,"status":"read","source":"legacy_iaccessible","name":"샘플 방\n인증 번호 432109"})
        self.assertEqual(out["names"][0]["name"],"채팅 (1)")
        self.data["names"][3].update(status="unavailable",source=None,name=None)
        self.assertIsNone(self.parse()["names"][3]["name"])

    def test_list_item_outside_list_is_not_allowed(self):
        # 목적/방법: 같은 역할의 요소가 창 안에 있어도 검증된 목록 영역 바깥이면 Name 내보내기 금지.
        self.data["rows"][2][2]=560
        snapshot=self.parse()
        self.assertEqual(snapshot["names"][2],{"id":3,"status":"blocked_policy","source":None,"name":None})
        self.assertEqual(snapshot["names"][0]["name"],"채팅 (1)")

    def test_login_labels_allow_only_fixed_fields_and_fixed_mask(self):
        # 목적/방법: native 응답은 Name뿐이고 고정 별표에 실제 비밀번호 값·길이는 들어가지 않는다.
        rows=[[70,210,260,32,0,1,1,1],[70,246,260,32,1,1,1,0]]
        entries=[
            {"id":1,"status":"read","source":"legacy_iaccessible","name":"카카오계정"},
            {"id":2,"status":"read","source":"uia_current_name","name":"비밀번호"},
        ]
        data={"bounds":[10,20,400,640],"edits":rows,"edit_names":entries}
        shell=Shell(10,15,"4","카카오톡",400,640)
        with patch.object(overlay,"desktop_transaction",return_value=nullcontext()), \
                patch.object(overlay,"shell_identity",return_value=shell), \
                patch.object(overlay,"_geometry",return_value=(10,20,400,640)), \
                patch.object(overlay,"_run",side_effect=lambda *a,**k:json.dumps(data).encode() if a[0]=="wine" else b"10"):
            auth=Mock()
            out=overlay.inspect_login(auth)
            self.assertEqual(auth.call_count,2)
            self.assertTrue(out["fields_verified"])
            self.assertEqual(out["edits"][1]["value_mask"],"*")
            self.assertEqual(out["edits"][1]["input_state"],"not_read")
            self.assertIsNone(out["edits"][0]["value_mask"])
            entries[1]["name"]="not a UI label"
            with self.assertRaisesRegex(ValueError,"invalid scoped UIA Name"):
                overlay.inspect_login(auth)

    def test_http_is_owner_viewer_authorized_noncached_and_withholds_internal_proof(self):
        # 목적/방법: 운영 웹 진입점의 조회만 허용하고 선택하지 않은 이미지·내부 증거·토큰을 반환하지 않는다.
        client=TestClient(main.app)
        def authorize(value):
            if value!="Bearer fixture":
                raise HTTPException(401,detail={"code":"viewer_session_required"})
        path="/v1/desktop/chat-send/accessibility/names"
        data={**self.data,"png":"image","visual_ticket":"discard","win32_proof":"discard",
              "_native_shell":Shell(10,15,"4","카카오톡",400,640),"_native_geometry":(10,20,400,640)}
        with patch.object(main,"authorize_viewer_session",side_effect=authorize), \
                patch.object(overlay,"inspect",return_value=data) as inspect:
            denied=client.post(path)
            self.assertEqual(denied.status_code,401)
            self.assertEqual(denied.headers["Cache-Control"],"no-store")
            inspect.assert_not_called()
            headers={"Authorization":"Bearer fixture"}
            r=client.post(path,headers=headers)
            self.assertEqual(r.status_code,200)
            self.assertEqual(r.headers["Cache-Control"],"no-store")
            receipt=r.json()
            self.assertTrue(receipt.pop("action_ticket"))
            self.assertEqual(dict(receipt.pop("action_notes")),{
                1:"element_action_unverified",2:"element_role_not_supported",
                3:"element_action_unverified",4:"element_name_empty",5:"element_role_not_supported"})
            self.assertEqual(receipt,self.data)
            self.assertTrue(inspect.call_args.kwargs["include_names"])
            self.assertEqual(client.post(path+"?image=true",headers=headers).json()["png"],"image")
            data["name_scope"]="main_unverified"
            unverified=client.post(path+"?image=true",headers=headers).json()
            self.assertNotIn("png",unverified)
            self.assertNotIn("action_ticket",unverified)
            self.assertNotIn("action_notes",unverified)

    def bind_main_read_scope(self):
        # This receipt models the exact ElementFromHandle-root/X11 binding;
        # the list rows deliberately have no point hit or actionable UIA flags.
        active=room_window_ref(hwnd=100,pid=424,rect=tuple(self.data["bounds"]))
        self.data["context_binding"]={"scope":"main","x11_window":10,"hwnd":100,
                                      "win32_pid":424,"foreground":True}
        self.data["main_win32_identity"]={"active":active,"root":active,"root_owner":active,
            "uia_root":{"role":50032,"native_window":active,"pid_state":"unavailable"}}
        self.data["list_names_read_only"]=[3,4]

    def test_list_explicit_name_property_fallback_requires_verified_receipt_no_action(self):
        self.bind_main_read_scope()
        self.data["names"][2].update(source="uia_name_property",status="read",name="합성 이름 🩷")
        sources={k:{"status":"unavailable","hr":-2147467263,"type":0,"length":-1}
                 for k in overlay.LIST_NAME_SOURCES}
        sources["uia_name_property"]={"status":"read","hr":0,"type":8,
                      "length":len(self.data["names"][2]["name"].encode("utf-16-le"))//2}
        self.data["list_name_provider"]=[{"id":3,"scope":"verified","sources":sources}]
        self.data["list_names_read_only"]=[4]
        self.data["actionable"]=[{"id":3,"kind":"list_item"}]
        out=self.parse()
        self.assertEqual(out["names"][2]["name"],self.data["names"][2]["name"])
        self.assertEqual(out["actionable"],[])
        self.assertEqual(out["list_name_provider"],self.data["list_name_provider"])
        self.assertEqual(overlay.align_snapshot(out,(10,20,368,640))["list_name_provider"],[])
        for changes in ({"length":1},{"status":"conflict"},{"type":3}):
            saved=dict(sources["uia_name_property"])
            sources["uia_name_property"].update(changes)
            with self.assertRaises(ValueError):self.parse()
            sources["uia_name_property"]=saved
        self.data["list_name_provider"][0]["scope"]="blocked"
        with self.assertRaises(ValueError):self.parse()
        self.data["list_name_provider"][0]["scope"]="verified"
        self.data["rows"][2][-1]=1 # foreign concrete NativeWindowHandle
        with self.assertRaises(ValueError):self.parse()
        self.data["rows"][2][-1]=0
        del self.data["list_name_provider"]
        with self.assertRaises(ValueError):self.parse()

    def test_actual_shaped_list_name_with_format_spacing_and_embedded_nul(self):
        self.bind_main_read_scope()
        self.data["rows"][3][5]=50007 # adjacent same-role list items
        private="합성 방, 미리보기\u00a0\u200b\x00\x85 🩷"
        self.data["names"][3].update(status="read",source="uia_current_name",name=private)
        source={key:{"status":"unavailable","hr":-2147467263,"type":0,"length":-1}
                for key in overlay.LIST_NAME_SOURCES}
        source["uia_current_name"]={"status":"read","hr":0,"type":8,
                                    "length":len(private.encode("utf-16-le"))//2}
        self.data["list_name_provider"]=[{"id":4,"scope":"verified","sources":source}]
        self.data["list_names_read_only"]=[3]
        self.data["actionable"]=[{"id":4,"kind":"list_item"}]
        result=self.parse()
        self.assertEqual(result["names"][3]["status"],"read")
        self.assertEqual(result["names"][3]["name"],private)
        self.assertEqual(result["actionable"],[])
        self.assertEqual(result["list_name_provider"],self.data["list_name_provider"])
        # No surrogate code unit can escape, even if the metadata length agrees.
        self.data["names"][3]["name"]="broken\ud800"
        source["uia_current_name"]["length"]=7
        result=self.parse()
        self.assertEqual(result["names"][3]["status"],"blocked_policy")
        self.assertIsNone(result["names"][3]["name"])
        self.assertEqual(result["actionable"],[])

    def test_list_provider_metadata_only_logs_and_api_receipt(self):
        from io import StringIO
        from contextlib import redirect_stdout
        self.bind_main_read_scope()
        private="합성 private list name"
        self.data["names"][2].update(status="read",source="msaa_name",name=private)
        sources={k:{"status":"unavailable","hr":-2147467263,"type":0,"length":-1}
                 for k in overlay.LIST_NAME_SOURCES}
        sources["msaa_name"]={"status":"read","hr":0,"type":8,"length":len(private)}
        self.data["list_name_provider"]=[{"id":3,"scope":"verified","sources":sources}]
        shell=Shell(10,15,"4","카카오톡",400,640)
        control=Mock();control.screenshot_png.side_effect=[picture("red"),picture("blue")]
        log=StringIO()
        with patch.object(overlay,"desktop_transaction",return_value=nullcontext()), \
             patch.object(overlay,"shell_identity",return_value=shell), \
             patch.object(overlay,"_main_shell",return_value=shell), \
             patch.object(overlay,"_geometry",return_value=(10,20,400,640)), \
             patch.object(overlay,"_run",side_effect=lambda *a,**k:
                          json.dumps(self.data).encode() if a[0]=="wine" else b"10"), \
             redirect_stdout(log):
            result=overlay.inspect(Mock(),control,include_names=True,native_context=True,
                                   scope="main",allow_unpainted_read=True,provider_diagnostics=True)
        self.assertNotIn(private,log.getvalue())
        self.assertIn("KAKAO_UIA_LIST_NAME_PROVIDER",log.getvalue())
        with patch.object(main,"authorize_viewer_session"),patch.object(overlay,"inspect",return_value=result):
            response=TestClient(main.app).post("/v1/desktop/chat-send/accessibility/names?scope=main",
                                              headers={"Authorization":"Bearer synthetic"})
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.json()["list_name_provider"],self.data["list_name_provider"])
            self.assertEqual(response.headers["Cache-Control"],"no-store")

    def test_internal_title_labels_require_bound_current_list_and_are_clipped(self):
        self.bind_main_read_scope()
        self.data["panel"]={"xid":10,"hwnd":100,"pid":424,"nodes":[[1,5],[2,3]]}
        self.data["title_labels"]=[[3,1],[4,2]]
        def read():
            return overlay.parse(json.dumps(self.data).encode(),include_names=True,include_panel=True)
        out=read()
        self.assertEqual(out["title_labels"],[[3,1],[4,2]])
        self.assertEqual(out["actionable"],[])
        self.assertEqual(overlay.align_snapshot(out,(10,20,368,640))["title_labels"],[])
        for bad in ([[5,1]],[[3,1],[3,2]],[[3,4]],[[3,"private"]],[[True,1]]):
            self.data["title_labels"]=bad
            with self.assertRaisesRegex(ValueError,"title label"):
                read()
        self.data["title_labels"]=[[3,1]]
        with self.assertRaisesRegex(ValueError,"invalid schema"):
            overlay.parse(json.dumps(self.data).encode(),include_names=True)
        self.data["rows"][2][10]=1  # concrete foreign HWND contradiction
        with self.assertRaisesRegex(ValueError,"title label"):
            read()

    def test_scoped_read_only_names_preserve_raw_and_empty_without_action(self):
        # 목적/방법: 정확한 현재 메인 루트의 두 목록 행의 Name(문자/빈 값)은
        # 소유권/HitRoot 관련 플래그가 0이어도 읽기 전용. 오류 action metadata 무효화.
        self.bind_main_read_scope()
        self.data["actionable"]=[{"id":1,"kind":"chats_tab"},{"id":3,"kind":"list_item"}]
        out=self.parse()
        self.assertEqual(out["list_names_read_only"],[3,4])
        self.assertEqual(out["names"][2]["name"],"샘플 방  🧪\n미리보기")
        self.assertEqual(out["names"][3]["name"],"")
        self.assertEqual(out["actionable"],[{"id":1,"kind":"chats_tab"}])
        self.assertEqual(out["rows"][2][7:], [0,0,0,0])
        # No foreign/same-PID-only concrete HWND contradiction may be promoted.
        self.data["rows"][2][-1]=1|4
        with self.assertRaisesRegex(ValueError,"read-only list Name"):
            self.parse()

    def test_main_provider_mode_bound_visible_static_name_and_api_no_raw_log(self):
        from io import StringIO
        from contextlib import redirect_stdout
        from app.uia.room_bubble_diagnostics import PROVIDER_PATHS
        self.bind_main_read_scope()
        self.data["rows"][4][5:7]=[50020,1]
        private="합성 표시 텍스트"
        sources={key:{"status":"unavailable","hr":-2147467263,"type":0,"length":-1} for key in PROVIDER_PATHS}
        sources["uia_current_name"]={"status":"read","hr":0,"type":8,"length":len(private)}
        self.data["main_text_reads"]=[{"id":5,"proof":"static_text","name":private,"value":None,"text":None}]
        self.data["main_provider_diagnostics"]=[{"id":5,"sources":sources}]
        self.data["main_provider_scope"]=[{"id":5,"role":50020,"offscreen":0,"password":0,
            "offscreen_hr":-2147467263,"password_hr":-2147467263,
            "offscreen_getter":-1,"password_getter":-1}]
        self.data["rows"][4][6]=0
        with self.assertRaises(ValueError):self.parse()
        shell=Shell(10,15,"4","카카오톡",400,640)
        control=Mock();control.screenshot_png.side_effect=[picture("red"),picture("blue")]
        log=StringIO()
        with patch.object(overlay,"desktop_transaction",return_value=nullcontext()), \
             patch.object(overlay,"shell_identity",return_value=shell), \
             patch.object(overlay,"_main_shell",return_value=shell), \
             patch.object(overlay,"_geometry",return_value=(10,20,400,640)), \
             patch.object(overlay,"_run",side_effect=lambda *a,**k:
                          json.dumps(self.data).encode() if a[0]=="wine" else b"10") as run, \
             redirect_stdout(log):
            result=overlay.inspect(Mock(),control,include_names=True,native_context=True,
                                   scope="main",allow_unpainted_read=True,provider_diagnostics=True)
        self.assertEqual(run.call_args_list[1].args[2],"inspect_main_provider_diagnostics")
        self.assertNotIn(private,log.getvalue())
        self.assertEqual(result["main_text_reads"],self.data["main_text_reads"])
        with patch.object(main,"authorize_viewer_session"),patch.object(overlay,"inspect",return_value=result) as inspect:
            response=TestClient(main.app).post("/v1/desktop/chat-send/accessibility/names?scope=main",
                                              headers={"Authorization":"Bearer synthetic"})
            self.assertEqual(response.status_code,200)
            self.assertTrue(inspect.call_args.kwargs["provider_diagnostics"])
            self.assertEqual(response.json()["main_provider_diagnostics"],self.data["main_provider_diagnostics"])
            self.assertEqual(response.json()["main_provider_scope"],self.data["main_provider_scope"])
            self.assertEqual(response.json()["main_text_reads"],self.data["main_text_reads"])
            self.assertNotIn("action_ticket",response.json())

    def test_explicit_main_repaint_retains_scoped_names_without_png_or_ticket(self):
        self.bind_main_read_scope()
        self.data["actionable"]=[{"id":1,"kind":"chats_tab"}]
        shell=Shell(10,15,"4","카카오톡",400,640)
        control=Mock()
        control.screenshot_png.side_effect=[picture("red"),picture("blue")]
        auth=Mock()
        with patch.object(overlay,"desktop_transaction",return_value=nullcontext()), \
             patch.object(overlay,"shell_identity",return_value=shell), \
             patch.object(overlay,"_main_shell",return_value=shell), \
             patch.object(overlay,"_geometry",return_value=(10,20,400,640)), \
             patch.object(overlay,"_run",side_effect=lambda *a,**k:
                      json.dumps(self.data).encode() if a[0]=="wine" else b"10"):
            out=overlay.inspect(auth,control,include_names=True,native_context=True,
                                scope="main",allow_unpainted_read=True,diagnostic_preview=True)
            self.assertFalse(out["frame_stable"])
            self.assertEqual(out["names"][2]["name"],self.data["names"][2]["name"])
            self.assertEqual(out["actionable"],[])
            self.assertNotIn("png",out)
            self.assertEqual(out["diagnostic_preview_reason"],"pixels_changed")
            with Image.open(BytesIO(base64.b64decode(out["diagnostic_png"]))) as photo:
                self.assertEqual(photo.getpixel((10,10)),(0,0,255))
            # Ordinary action observers cannot adopt the read-only exception.
            control.screenshot_png.side_effect=[picture("red"),picture("blue")]
            with self.assertRaisesRegex(DesktopError,"accessibility_frame_changed"):
                overlay.inspect(auth,control,include_names=True,native_context=True)
            with self.assertRaisesRegex(ValueError,"invalid unpainted UIA read"):
                overlay.inspect(auth,control,include_names=True,native_context=True,
                                allow_unpainted_read=True)
        client=TestClient(main.app)
        with patch.object(main,"authorize_viewer_session"), \
             patch.object(overlay,"inspect",return_value=out) as inspect, \
             patch.object(main._uia_diagnostics,"issue") as issue:
            response=client.post("/v1/desktop/chat-send/accessibility/names?scope=main&image=true",
                                 headers={"Authorization":"Bearer synthetic"})
            self.assertEqual(response.status_code,200)
            self.assertTrue(inspect.call_args.kwargs["allow_unpainted_read"])
            result=response.json()
            self.assertFalse(result["frame_stable"])
            self.assertEqual(result["names"][2]["name"],self.data["names"][2]["name"])
            self.assertNotIn("png",result)
            self.assertEqual(result["diagnostic_preview_reason"],"pixels_changed")
            self.assertEqual(result["diagnostic_png"],out["diagnostic_png"])
            self.assertNotIn("action_ticket",result)
            self.assertNotIn("actionable",result)
            issue.assert_not_called()

    def test_explicit_main_target_retains_numeric_rows_across_repaint(self):
        # Internal target hint only: no raw names, action ticket, or stale PNG.
        numeric={k:self.data[k] for k in ("bounds","total","rows")}
        shell=Shell(10,15,"4","카카오톡",400,640)
        control=Mock()
        control.screenshot_png.side_effect=[picture("red"),picture("blue")]
        auth=Mock()
        with patch.object(overlay,"desktop_transaction",return_value=nullcontext()), \
             patch.object(overlay,"shell_identity",return_value=shell), \
             patch.object(overlay,"_main_shell",return_value=shell) as main_shell, \
             patch.object(overlay,"_geometry",return_value=(10,20,400,640)), \
             patch.object(overlay,"_run",side_effect=lambda *a,**k:
                          json.dumps(numeric).encode() if a[0]=="wine" else b"10") as run:
            options=dict(target_name="sample",scope="main",native_context=True,allow_unpainted_read=True)
            result=overlay.inspect(auth,control,**options)
            self.assertEqual(result["rows"],numeric["rows"])
            self.assertEqual(result["_native_shell"],shell)
            self.assertFalse(result["frame_stable"])
            self.assertEqual(result["actionable"],[])
            self.assertNotIn("png",result)
            self.assertNotIn("names",result)
            self.assertEqual(run.call_args.args[-2:],("inspect_target","sample"))
            self.assertEqual(run.call_args.kwargs["expected_xid"],10)
            # The same opt-in must not use an unrelated active window.
            main_shell.return_value=Shell(11,15,"4","카카오톡",400,640)
            with self.assertRaisesRegex(DesktopError,"accessibility_main_context_unverified"):
                overlay.inspect(auth,control,**options)
            for bad in ({"scope":None},{"scope":"room"},{"target_name":None},
                        {"native_context":False},{"allow_current_room":True},
                        {"tab_target":1},{"result_title_key":"a"*32}):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    overlay.inspect(auth,control,**(options|bad))

    def test_scoped_read_only_metadata_requires_exact_scope_and_list_rows(self):
        # 목적/방법: 단순 정수 ID, 비목록, 중복, scope 없음/다른 창은 원문 조회 증거가 아니다.
        self.bind_main_read_scope()
        self.data["list_names_read_only"]=[1]
        with self.assertRaisesRegex(ValueError,"read-only list Name"): self.parse()
        self.data["list_names_read_only"]=[3,3]
        with self.assertRaisesRegex(ValueError,"read-only list Name"): self.parse()
        self.data["list_names_read_only"]=[3]
        self.data["context_binding"]["scope"]="room"
        with self.assertRaisesRegex(ValueError,"window context binding"): self.parse()
        del self.data["context_binding"]
        del self.data["main_win32_identity"]
        with self.assertRaisesRegex(ValueError,"read-only list Name"): self.parse()

    def test_unavailable_or_blocked_list_name_does_not_blank_pixels(self):
        # 목적/방법: 실제 화면과 Name 비교 가능한 픽셀 유지, 명시 차단된 비밀/타범위는 계속 가림.
        self.bind_main_read_scope()
        self.data["names"][2]={"id":3,"status":"owner_unverified","source":None,"name":None}
        self.data["names"][3]={"id":4,"status":"blocked_scope","source":None,"name":None}
        data=self.parse()
        data["png"]=base64.b64encode(picture("red")).decode()
        with Image.open(BytesIO(base64.b64decode(overlay.public_name_preview(data)))) as image:
            self.assertEqual(image.getpixel((83,115)),(255,0,0))
            self.assertEqual(image.getpixel((83,191)),(255,0,0))

    def test_literal_preview_keeps_pixels_without_granting_new_action(self):
        # 목적/방법: 비공개 처리한 목록 Name의 픽셀도 가리고 허용 목록에서 빠지는지 확인.
        self.data["names"][2]["name"]="가상 샘플 방\n인증코드 545555"
        self.data["actionable"]=[{"id":1,"kind":"chats_tab"},{"id":3,"kind":"list_item"}]
        out=self.parse()
        self.assertEqual(out["actionable"],[{"id":1,"kind":"chats_tab"}])
        out["png"]=base64.b64encode(picture("red")).decode()
        with Image.open(BytesIO(base64.b64decode(overlay.public_name_preview(out)))) as image:
            self.assertEqual(image.getpixel((83,115)),(255,0,0))
            self.assertEqual(image.getpixel((8,85)),(255,0,0))

    def test_extended_name_scope_and_password_mask_are_independent(self):
        self.bind_main_read_scope()
        self.data["rows"][4][5:7]=[50020,1]
        self.data["names"][4].update(status="read",source="uia_current_name",name="일반 텍스트 password 123456")
        self.data["raw_name_scope"]=[5]
        self.data["main_password_meta"]=[]
        self.data["names"][2]["name"]="긴 목록 이름 "+"한"*1500
        out=overlay.parse(json.dumps(self.data).encode(),include_names=True,allow_provider_diagnostics=True)
        self.assertEqual(out["names"][4]["name"],"일반 텍스트 password 123456")
        self.assertEqual(out["names"][2]["name"],self.data["names"][2]["name"])
        self.assertEqual(out["actionable"],[])
        self.data["raw_name_scope"]=[2] # invalid List parent
        with self.assertRaises(ValueError):
            overlay.parse(json.dumps(self.data).encode(),include_names=True,allow_provider_diagnostics=True)
        self.data["raw_name_scope"]=[5]
        self.data["rows"][4][-1]=1 # concrete foreign native ownership
        with self.assertRaises(ValueError):
            overlay.parse(json.dumps(self.data).encode(),include_names=True,allow_provider_diagnostics=True)
        # Image preview masks only actual/unknown password Edit, not names.
        sample={"bounds":[0,0,100,100],"rows":[[1,0,0,20,20,50004,1,0,0,0,0],
                [2,25,0,20,20,50004,1,0,0,0,0],[3,50,0,20,20,50004,1,0,0,0,0],
                [4,75,0,20,20,50004,1,0,0,0,0]],
                "main_password_meta":[[1,1,1,1],[2,-1,-1,-1],[3,0,-1,0],[4,-1,-1,1]],
                "png":base64.b64encode(picture("red")).decode()}
        with Image.open(BytesIO(base64.b64decode(overlay.public_name_preview(sample)))) as image:
            self.assertEqual(image.getpixel((10,10)),(219,228,236))
            self.assertEqual(image.getpixel((30,10)),(255,0,0))
            self.assertEqual(image.getpixel((55,10)),(255,0,0))
            self.assertEqual(image.getpixel((80,10)),(219,228,236))
        sample["main_password_meta"][3][3]=2
        with self.assertRaises(ValueError):
            overlay.public_name_preview(sample)

    def test_literal_format_name_is_readable_but_never_actionable_and_logs_stay_private(self):
        # Ordinary list Name retains valid Unicode controls, never action capability.
        self.data["names"][2]["name"]="샘플\u200b이름"
        self.data["actionable"]=[{"id":1,"kind":"chats_tab"},{"id":3,"kind":"list_item"}]
        snapshot=self.parse()
        self.assertEqual(snapshot["names"][2]["name"],"샘플\u200b이름")
        self.assertEqual(snapshot["actionable"],[{"id":1,"kind":"chats_tab"}])
        client=TestClient(main.app)
        with patch.object(main,"authorize_viewer_session"), \
                patch.object(overlay,"inspect",side_effect=ValueError("private not returned")):
            r=client.post("/v1/desktop/chat-send/accessibility/names",headers={"Authorization":"Bearer fixture"})
            self.assertEqual(r.status_code,409)
            self.assertEqual(r.json()["detail"]["reason"],"decode_or_geometry")
            self.assertNotIn("private not returned",r.text)


def room_window_ref(state="same_process", *, hwnd=100, pid=424, kind="EVA_Window",
                    rect=(10,20,400,640), active=True):
    if state!="same_process":
        hwnd=pid=kind=rect=active=None
    return {"state":state,"hwnd":hwnd,"pid":pid,"class_name":kind,
            "rect":list(rect) if rect is not None else None,"is_active":active}


def room_edit_hit(row, origin=(10,20), *, native=None, provider_pid="unavailable",
                  hit=None, root=None, parent=None, owner=None, root_owner=None,
                  root_same=None, pid_same=None, compare="not_sampled"):
    idx,x,y,w,h,_,_,nav,*_=row
    return {"id":idx,"center":[origin[0]+x+w//2,origin[1]+y+h//2] if nav else None,
        "native_window":native or room_window_ref("unavailable"),
        "uia_pid_state":provider_pid,"hit":hit or room_window_ref("not_sampled"),
        "root":root or room_window_ref("not_sampled"),
        "parent":parent or room_window_ref("not_sampled"),
        "owner":owner or room_window_ref("not_sampled"),
        "root_owner":root_owner or room_window_ref("not_sampled"),
        "hit_root_same":root_same,"hit_pid_same":pid_same,"uia_compare":compare}


class RoomComparisonTests(unittest.TestCase):
    """Current room comparison is strictly read-only and scope-bound."""

    def setUp(self):
        from app.handler.internal_draft import Focus
        self.focus=Focus(10,10,"합성 테스트 방",15,"4")
        self.data={"bounds":[10,20,400,640],"total":6,"rows":[
            [1,20,50,250,20,50004,0,0,0,0,0],
            [2,10,500,60,30,50004,0,0,0,0,8],
            [3,45,470,300,30,50004,0,1,0,0,1|4|16|32],
            [4,60,520,280,40,50004,1,1,0,0,48|128],
            [5,40,240,200,40,50020,1,0,0,0,0],
            [6,310,590,60,30,50000,1,0,0,0,0],
        ],"name_scope":"verified_chat_room","names":[
            {"id":i,"status":"blocked_policy","source":None,"name":None} for i in range(1,7)
        ],"actionable":[],"room_native_edit_probe":"missing",
           "room_edit_meta":[[1,-1,-1,-1],[2,1,0,1],[3,-1,0,1],[4,0,0,1]]}
        active=room_window_ref()
        self.data["room_win32_identity"]={"active":active,"root":active,"root_owner":active,
               "uia_root":{"role":50032,"native_window":active,"pid_state":"different"}}
        rows=self.data["rows"]
        self.data["room_edit_hits"]=[
            room_edit_hit(rows[0],native=room_window_ref("absent")),
            room_edit_hit(rows[1],provider_pid="same"),
            room_edit_hit(rows[2],native=room_window_ref(hwnd=200,active=False,kind="Edit"),
                hit=room_window_ref(hwnd=201,active=False,kind="EVA_Child"),root=active,
                parent=active,owner=room_window_ref("absent"),root_owner=active,
                root_same=True,pid_same=True,compare="compare_unavailable"),
            room_edit_hit(rows[3],native=room_window_ref("absent"),hit=active,root=active,
                parent=room_window_ref("foreign_process"),owner=room_window_ref("absent"),
                root_owner=active,root_same=True,pid_same=True,compare="different"),
        ]
        self.data["names"][5].update(status="read",source="uia_current_name",name="전송")
        self.control=Mock()
        self.control.window_geometry.return_value={"x":10,"y":20,"width":400,"height":640}
        self.control.screenshot_png.side_effect=[picture("red"),picture("red")]
        self.enterContext(patch.object(overlay,"desktop_transaction",return_value=nullcontext()))
        self.enterContext(patch.object(overlay,"shell_identity",side_effect=DesktopError("search_client_changed")))
        self.current=self.enterContext(patch.object(overlay,"current_focus",return_value=self.focus))
        self.room=self.enterContext(patch.object(overlay,"assert_unique_room"))
        self.geometry=self.enterContext(patch.object(overlay,"_geometry",return_value=(10,20,400,640)))
        self.run=self.enterContext(patch.object(overlay,"_run",side_effect=lambda *a,**k:
            json.dumps(self.data).encode() if a[0]=="wine" else b"10"))

    def inspect(self):
        return overlay.inspect(Mock(),self.control,include_names=True,native_context=True,allow_current_room=True)

    def test_active_room_geometry_and_all_edit_rejection_stages_without_actions(self):
        out=self.inspect()
        self.assertEqual(out["name_scope"],"verified_chat_room")
        self.assertEqual(out["rows"],self.data["rows"])
        self.assertEqual(out["actionable"],[])
        self.assertNotIn("_native_shell",out)
        self.assertNotIn("_native_geometry",out)
        self.assertNotIn("room_edit_meta",out)
        self.assertNotIn("room_win32_identity",out)
        self.assertEqual(out["window_identity"]["x11"],{"window_id":10,"pid":15,"rect":[10,20,400,640]})
        self.assertEqual(out["window_identity"]["win32"]["active"]["hwnd"],100)
        self.assertEqual(out["window_identity"]["win32"]["active"]["pid"],424)
        self.assertEqual(out["window_identity"]["win32"]["uia_root"]["role"],50032)
        self.assertEqual(out["room_edit_hits"][2]["uia_compare"],"compare_unavailable")
        self.assertEqual(out["room_edit_hits"][2]["hit"]["hwnd"],201)
        self.assertTrue(out["room_frame_stable"])
        self.assertIn("png",out)
        first,narrow,wrong,eligible=out["room_edit_diagnostics"]
        self.assertEqual(first["stage"],"navigation_rejected")
        self.assertFalse(first["position_ok"])
        self.assertIsNone(first["hit_root"])
        self.assertEqual(first["visibility_state"],"unavailable")
        self.assertFalse(narrow["width_ok"])
        self.assertEqual(narrow["visibility_state"],"offscreen")
        self.assertEqual(wrong["stage"],"ownership_rejected")
        self.assertTrue(wrong["hit_root"])
        self.assertTrue(wrong["hit_pid"])
        self.assertFalse(wrong["native_root"])
        self.assertTrue(wrong["native_pid"])
        self.assertEqual(eligible["stage"],"eligible")
        self.assertTrue(eligible["eligible"])
        self.assertIsNone(eligible["native_root"])
        self.assertEqual(self.room.call_count,3)
        self.assertEqual([c.args[:3] for c in self.run.call_args_list],
                         [("xdotool","getactivewindow"),("wine","/opt/kakao/kakao-accessibility.exe","inspect_room_names")])
        self.assertEqual(self.control.method_calls[0].args,(10,))
        self.control.press.assert_not_called()
        self.control.click.assert_not_called()
        self.control.click_positioned.assert_not_called()

    def test_nonmain_fallback_is_never_available_to_operations(self):
        with self.assertRaisesRegex(DesktopError,"search_client_changed"):
            overlay.inspect(Mock(),self.control,include_names=True,native_context=True)
        self.current.assert_not_called()
        self.room.assert_not_called()
        self.control.screenshot_png.assert_not_called()

    def test_foreign_or_login_window_rejected_before_native_query_or_capture(self):
        for error in ("unexpected_process_image","not_a_chat_window"):
            self.current.side_effect=DesktopError(error)
            with self.assertRaisesRegex(DesktopError,"accessibility_room_scope_unverified"):
                self.inspect()
        self.room.assert_not_called()
        self.control.screenshot_png.assert_not_called()
        self.assertNotIn("wine",[c.args[0] for c in self.run.call_args_list])

    def test_stale_window_after_sampling_cannot_return_image_or_tree(self):
        self.room.side_effect=[None,DesktopError("focus_changed")]
        with self.assertRaisesRegex(DesktopError,"accessibility_window_changed"):
            self.inspect()
        self.assertEqual(self.control.screenshot_png.call_count,1)

    def test_different_active_xid_does_not_select_room(self):
        from dataclasses import replace
        self.current.return_value=replace(self.focus,window=11,keyboard_window=11)
        with self.assertRaisesRegex(DesktopError,"accessibility_room_scope_unverified"):
            self.inspect()
        self.room.assert_not_called()
        self.control.screenshot_png.assert_not_called()

    def test_same_window_repaint_yields_geometry_only_without_click(self):
        self.control.screenshot_png.side_effect=[picture("red"),picture("blue")]
        out=self.inspect()
        self.assertFalse(out["room_frame_stable"])
        self.assertNotIn("png",out)
        self.assertEqual(len(out["room_edit_diagnostics"]),4)
        self.control.press.assert_not_called()
        self.control.click.assert_not_called()

    def test_room_parser_masks_private_names_and_blocks_value_or_action_metadata(self):
        self.data["names"][4].update(status="read",source="uia_current_name",name="합성 메시지 본문")
        self.data["names"][3].update(status="read",source="uia_current_name",name="합성 입력 내용")
        parsed=overlay.parse(json.dumps(self.data).encode(),room=True,include_names=True)
        self.assertIsNone(parsed["names"][4]["name"])
        self.assertIsNone(parsed["names"][3]["name"])
        self.assertEqual(parsed["names"][5]["name"],"전송")
        for invalid in ({"actionable":[{"id":6,"kind":"search_button"}]},
                        {"room_edit_meta":[[1,0,0,1]]},{"room_native_edit_probe":"secret"},
                        {"name_scope":"signed_in_main"}):
            with self.assertRaises(ValueError):
                overlay.parse(json.dumps({**self.data,**invalid}).encode(),room=True,include_names=True)
        self.data["rows"][3][-1]|=1024
        with self.assertRaisesRegex(ValueError,"unexpected private"):
            overlay.parse(json.dumps(self.data).encode(),room=True,include_names=True)

    def test_partial_edit_stays_masked_when_aligned_to_smaller_window(self):
        rows=self.data["rows"]
        self.data["rows"][3]=[4,60,600,280,40,50004,1,1,0,0,48|128]
        self.data["room_edit_hits"][3]=room_edit_hit(self.data["rows"][3],native=room_window_ref("absent"),hit=room_window_ref(),root=room_window_ref(),
            parent=room_window_ref("foreign_process"),owner=room_window_ref("absent"),root_owner=room_window_ref(),
            root_same=True,pid_same=True,compare="different")
        data=overlay.parse(json.dumps(self.data).encode(),room=True,include_names=True)
        out=overlay.align_snapshot(data,(10,20,400,620))
        self.assertNotIn(4,[r[0] for r in out["rows"]])
        self.assertIn([60,600,280,20],out["_room_mask_rects"])
        self.data["rows"]=rows

    def test_http_returns_room_only_to_owner_and_never_issues_ticket(self):
        data=self.inspect()
        client=TestClient(main.app)
        def authorize(value):
            if value!="Bearer fixture":
                raise HTTPException(401,detail={"code":"viewer_session_required"})
        with patch.object(main,"authorize_viewer_session",side_effect=authorize), \
             patch.object(overlay,"inspect",return_value=data) as inspect, \
             patch.object(main._uia_diagnostics,"issue") as issue:
            path="/v1/desktop/chat-send/accessibility/names"
            self.assertEqual(client.post(path).status_code,401)
            inspect.assert_not_called()
            headers={"Authorization":"Bearer fixture"}
            reply=client.post(path+"?image=true",headers=headers)
            self.assertEqual(reply.status_code,200)
            self.assertEqual(reply.headers["Cache-Control"],"no-store")
            result=reply.json()
            self.assertEqual(result["name_scope"],"verified_chat_room")
            self.assertNotIn("action_ticket",result)
            self.assertNotIn("actionable",result)
            self.assertNotIn("_native_shell",result)
            self.assertEqual(result["window_identity"],data["window_identity"])
            self.assertEqual(result["room_edit_hits"],data["room_edit_hits"])
            self.assertTrue(inspect.call_args.kwargs["allow_current_room"])
            with Image.open(BytesIO(base64.b64decode(result["png"]))) as photo:
                self.assertEqual(photo.size,(400,640))
                self.assertEqual(photo.getpixel((50,475)),(255,0,0))
                self.assertEqual(photo.getpixel((10,300)),(255,0,0))
                self.assertEqual(photo.getpixel((10,630)),(255,0,0))
            self.assertNotIn("png",client.post(path,headers=headers).json())
            data["room_frame_stable"]=False
            self.assertNotIn("png",client.post(path+"?image=true",headers=headers).json())
            issue.assert_not_called()


    def test_same_process_hit_different_root_keeps_eligibility_blocked(self):
        # 실제 입력 후보가 같은 프로세스 안의 별도 최상위 창에 걸리는
        # 경우에도 이전 HitRoot 필터는 유지하고 수치만 진단한다.
        row=self.data["rows"][3]
        row[-1]=32
        foreign_root=room_window_ref(hwnd=300,kind="EVA_Overlay",active=False)
        self.data["room_edit_hits"][3]=room_edit_hit(row,
            native=room_window_ref("absent"),hit=foreign_root,root=foreign_root,
            parent=room_window_ref("foreign_process"),owner=room_window_ref(),
            root_owner=room_window_ref(),root_same=False,pid_same=True,compare="different")
        result=self.inspect()
        hit=result["room_edit_hits"][3]
        self.assertEqual(hit["hit"]["hwnd"],300)
        self.assertEqual(hit["root"]["class_name"],"EVA_Overlay")
        self.assertEqual(hit["owner"]["hwnd"],100)
        self.assertFalse(hit["hit_root_same"])
        self.assertTrue(hit["hit_pid_same"])
        self.assertFalse(result["room_edit_diagnostics"][3]["eligible"])

    def test_foreign_process_reports_only_category_and_never_foreign_relationship_metadata(self):
        # An unrelated hit provides only fixed negative/unknown receipts.
        row=self.data["rows"][3]
        row[-1]=0
        self.data["room_edit_hits"][3]=room_edit_hit(row,
            native=room_window_ref("absent"),hit=room_window_ref("foreign_process"),
            root_same=False,pid_same=False,compare="element_from_point_unavailable")
        result=self.inspect()
        self.assertIsNone(result["room_edit_hits"][3]["hit"]["hwnd"])
        self.assertEqual(result["room_edit_hits"][3]["root"]["state"],"not_sampled")
        self.data["room_edit_hits"][3]["hit"]["hwnd"]=999
        with self.assertRaisesRegex(ValueError,"outside verified process"):
            overlay.parse(json.dumps(self.data).encode(),room=True,include_names=True)
        self.data["room_edit_hits"][3]["hit"]["hwnd"]=None
        self.data["room_edit_hits"][3]["owner"]=room_window_ref()
        with self.assertRaisesRegex(ValueError,"foreign ancestry"):
            overlay.parse(json.dumps(self.data).encode(),room=True,include_names=True)

    def test_scope_geometry_hit_flags_and_private_fields_rejected(self):
        from copy import deepcopy
        for change in (
            lambda d:d["room_win32_identity"]["active"].update(rect=[0,0,400,640]),
            lambda d:d["room_win32_identity"]["uia_root"].update(name="private"),
            lambda d:d["room_edit_hits"][2]["hit"].update(pid=999),
            lambda d:d["room_edit_hits"][2]["hit"].update(class_name="bad\nprivate"),
            lambda d:d["room_edit_hits"][2].update(hit_pid_same=False),
            lambda d:d["room_edit_hits"][2].update(center=[11,21]),
            lambda d:d["room_edit_hits"][0].update(root=room_window_ref()),
            lambda d:d["room_edit_hits"][2].update(uia_compare="same"),
        ):
            data=deepcopy(self.data)
            change(data)
            with self.assertRaises(ValueError):
                overlay.parse(json.dumps(data).encode(),room=True,include_names=True)

    def test_native_readability_axes_distinguish_unknown_vs_negative(self):
        row=self.data["rows"][3]
        row[-1]=32
        hit=room_window_ref(hwnd=250,active=False,kind="EVA_Window")
        self.data["room_edit_hits"][3]=room_edit_hit(row,native=room_window_ref("unavailable"),
            hit=hit,root=room_window_ref("unavailable"),parent=room_window_ref("absent"),
            owner=room_window_ref("absent"),root_owner=room_window_ref("unavailable"),
            root_same=None,pid_same=True,compare="compare_unavailable")
        result=self.inspect()["room_edit_hits"][3]
        self.assertIsNone(result["hit_root_same"])
        self.assertTrue(result["hit_pid_same"])
        self.assertEqual(result["uia_compare"],"compare_unavailable")
        self.assertEqual(result["native_window"]["state"],"unavailable")
        self.assertEqual(result["root"]["state"],"unavailable")


class SeparateWindowContextTests(unittest.TestCase):
    """명시적 창 분리, Wine XID 직접 결합 및 동일 PID의 다른 root를 검증한다."""
    setUp=RoomComparisonTests.setUp
    # Only these new cases opt into the explicit scope API.
    def add_room_binding(self):
        self.data["context_binding"]={"scope":"room","x11_window":10,"hwnd":100,
                                      "win32_pid":424,"foreground":True}
        self.data["companion_main"]={"x11_window":20,"hwnd":300,"pid":424,
                                     "rect":[0,0,1288,834],"foreground":False}
        other=Shell(20,15,"4","카카오톡",1280,800)
        self.enterContext(patch.object(overlay,"_main_shell",return_value=other))
        self.geometry.side_effect=lambda shell:(0,0,1280,800) if shell.id==20 else (10,20,400,640)
        return other

    def explicit(self,scope):
        return overlay.inspect(Mock(),self.control,include_names=True,native_context=True,
                               allow_current_room=True,scope=scope)

    def test_auto_exact_foreground_room_reads_duplicate_title_without_action_permission(self):
        self.add_room_binding()
        self.room.side_effect=DesktopError("room_ambiguous")
        # The public explicit path still needs the original title-unique
        # proof. Only server-pinned auto diagnostic scope bypasses it.
        with self.assertRaisesRegex(DesktopError,"accessibility_room_context_unverified"):
            self.explicit("room")
        self.room.reset_mock()
        result=overlay.inspect(Mock(),self.control,include_names=True,native_context=True,
                               scope="room",allow_current_room=True,allow_unpainted_read=True,
                               expected_room_focus=self.focus)
        self.assertEqual(result["context_binding"]["x11_window"],self.focus.window)
        self.assertEqual(result["actionable"],[])
        self.room.assert_not_called()
        other=type(self.focus)(self.focus.window+1,self.focus.window+1,self.focus.title,
                    self.focus.pid,self.focus.process_start)
        with self.assertRaisesRegex(DesktopError,"accessibility_room_context_unverified"):
            overlay.inspect(Mock(),self.control,include_names=True,native_context=True,
                            scope="room",allow_current_room=True,allow_unpainted_read=True,
                            expected_room_focus=other)

    def test_provider_diagnostics_explicit_room_route_and_privacy(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from app.uia.room_bubble_diagnostics import PROVIDER_PATHS
        self.add_room_binding()
        private="합성 테스트 본문 private sentinel"
        source={k:{"status":"unavailable","hr":-2147467263,"type":0,"length":-1} for k in PROVIDER_PATHS}
        source["uia_current_name"]={"status":"read","hr":0,"type":8,
                                   "length":len(private.encode("utf-16-le"))//2}
        self.data.update(room_bubble_boundary=416,room_bubble_reads=[],
            room_text_reads=[{"id":5,"proof":"static_text","name":private,"value":None,"text":None}],
            room_provider_diagnostics=[{"id":5,"sources":source}],
            room_provider_scope=[{"id":5,"role":50020,"offscreen":0,"password":0,
                "offscreen_hr":-2147467263,"password_hr":-2147467263,
                "offscreen_getter":-1,"password_getter":-1}])
        self.data["rows"][4][6]=0
        # Native tree index 6 has no emitted row. It cannot acquire a Name,
        # Value, geometry, or action from the diagnostic receipt.
        missing=self.data["total"]+1
        self.data["total"]=missing
        self.data["room_omitted_rows"]=[[missing,"clipped_window"]]
        accepted=overlay.parse(json.dumps(self.data).encode(),room=True,include_names=True,
                               allow_bubbles=True,allow_provider_diagnostics=True)
        self.assertEqual(accepted["room_omitted_rows"],[[missing,"clipped_window"]])
        for invalid in ([],[[missing,"private text"]],[[missing,"outside_window"],[missing,"outside_window"]],
                        [[5,"outside_window"]],[[missing,{"text":private}]]):
            with self.subTest(invalid=invalid):
                self.data["room_omitted_rows"]=invalid
                with self.assertRaisesRegex(ValueError,"invalid room omitted row diagnostics"):
                    overlay.parse(json.dumps(self.data).encode(),room=True,include_names=True,
                                  allow_bubbles=True,allow_provider_diagnostics=True)
        self.data["room_omitted_rows"]=[[missing,"clipped_window"]]
        clipped={"id":missing,"role":50004,"state":"visible_text_range",
                 "raw":[100,-40,200,340],"visible":[100,76,200,224],
                 "pane":[0,60,400,356],"text":"synthetic visible range"}
        self.data["room_clipped_history"]=[clipped]
        accepted=overlay.parse(json.dumps(self.data).encode(),room=True,include_names=True,
                               allow_bubbles=True,allow_provider_diagnostics=True)
        self.assertEqual(accepted["room_clipped_history"],[clipped])
        for mutation in ({"role":50000},{"id":5},{"visible":[100,0,200,300]},
                         {"visible":[100,76,200,230]},{"raw":[100,25,200,340]},
                         {"pane":[0,0,400,416]},{"state":"geometry_unverified"},
                         {"text":"\x00"}):
            self.data["room_clipped_history"]=[{**clipped,**mutation}]
            with self.subTest(mutation=mutation),self.assertRaises(ValueError):
                overlay.parse(json.dumps(self.data).encode(),room=True,include_names=True,
                              allow_bubbles=True,allow_provider_diagnostics=True)
        self.data["room_clipped_history"]=[clipped]
        # Strict-send and old room reader cannot accept extended metadata.
        with self.assertRaises(ValueError):
            overlay.parse(json.dumps(self.data).encode(),room=True,include_names=True,allow_bubbles=True)
        output=StringIO()
        with redirect_stdout(output):
            result=overlay.inspect(Mock(),self.control,scope="room",include_names=True,
                                  native_context=True,allow_current_room=True,read_bubbles=True,
                                  allow_unpainted_read=True,provider_diagnostics=True)
        self.assertEqual(self.run.call_args_list[1].args[2],"inspect_room_bubbles_diagnostics")
        self.assertNotIn(private,output.getvalue())
        self.assertIn("KAKAO_UIA_ROOM_PROVIDER",output.getvalue())
        self.assertIn("KAKAO_UIA_ROOM_OMISSIONS",output.getvalue())
        self.assertIn("clipped_window",output.getvalue())
        self.assertNotIn("room_omitted_rows",result)
        self.assertNotIn("synthetic visible range",output.getvalue())
        self.assertEqual(result["_clipped_history"][0]["text"],clipped["text"])
        self.assertNotIn("room_clipped_history",result)
        self.assertEqual(result["room_text_reads"],self.data["room_text_reads"])
        self.assertEqual(result["actionable"],[])
        with patch.object(main,"authorize_viewer_session"),patch.object(overlay,"inspect",return_value=result) as inspect:
            response=TestClient(main.app).post("/v1/desktop/chat-send/accessibility/names?scope=room",
                                              headers={"Authorization":"Bearer synthetic"})
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.json()["room_text_reads"],self.data["room_text_reads"])
            self.assertEqual(response.json()["room_provider_diagnostics"],self.data["room_provider_diagnostics"])
            self.assertEqual(response.json()["room_provider_scope"],self.data["room_provider_scope"])
            self.assertNotIn("action_ticket",response.json())
            self.assertTrue(inspect.call_args.kwargs["provider_diagnostics"])

    def test_readonly_bubble_in_verified_subtree_unmasks_only_that_edit(self):
        # A real read-only Edit has no point ownership flags. It is not an
        # input target. The same room's writable composer remains masked.
        self.data["rows"][0][2]=180
        self.data["room_edit_meta"][0]=[1,0,0,1]
        self.data["room_bubble_boundary"]=416
        self.data["room_bubble_reads"]=[{"id":1,"proof":"value_readonly",
             "name":"","value":"합성 말풍선","text":None}]
        self.add_room_binding()
        out=overlay.inspect(Mock(),self.control,include_names=True,native_context=True,scope="room",read_bubbles=True)
        self.assertEqual(out["room_bubble_reads"],self.data["room_bubble_reads"])
        self.assertEqual(out["actionable"],[])
        client=TestClient(main.app)
        with patch.object(main,"authorize_viewer_session"), patch.object(overlay,"inspect",return_value=out):
            reply=client.post("/v1/desktop/chat-send/accessibility/names?image=true&scope=room",
                              headers={"Authorization":"Bearer synthetic"})
            self.assertEqual(reply.status_code,200)
            self.assertEqual(reply.json()["room_bubble_reads"],self.data["room_bubble_reads"])
            self.assertNotIn("action_ticket",reply.json())
            self.assertNotIn("_room_mask_rects",reply.json())
        with Image.open(BytesIO(base64.b64decode(overlay.public_room_preview(out)))) as photo:
            self.assertEqual(photo.getpixel((25,185)),(255,0,0))
            self.assertEqual(photo.getpixel((50,475)),(255,0,0))
            self.assertEqual(photo.getpixel((10,630)),(255,0,0))
        self.assertEqual(self.run.call_args_list[1].args[2],"inspect_room_bubbles")

    def test_developer_room_preview_unmasks_known_ordinary_edit_not_password(self):
        self.add_room_binding()
        self.data["room_password_meta"]=[[1,-1,-1,-1],[2,1,1,1],[3,0,-1,-1],[4,0,0,0]]
        self.data["room_bubble_boundary"]=416
        self.data["room_bubble_reads"]=[]
        self.data["room_text_reads"]=[]
        self.data["room_provider_diagnostics"]=[]
        self.data["room_provider_scope"]=[]
        self.data["raw_name_scope"]=[]
        out=overlay.inspect(Mock(),self.control,include_names=True,native_context=True,scope="room",
                            allow_current_room=True,read_bubbles=True,allow_unpainted_read=True,
                            provider_diagnostics=True)
        with Image.open(BytesIO(base64.b64decode(overlay.public_room_preview(out)))) as image:
            self.assertEqual(image.getpixel((25,55)),(255,0,0))
            self.assertEqual(image.getpixel((20,510)),(219,228,236))
            self.assertEqual(image.getpixel((50,475)),(255,0,0))
            self.assertEqual(image.getpixel((100,525)),(255,0,0))
            self.assertEqual(image.getpixel((10,630)),(255,0,0))
        self.assertEqual(out["actionable"],[])

    def test_bubble_proof_rejects_composer_password_and_unstable_frame(self):
        self.data["rows"][0][2]=180
        self.data["room_edit_meta"][0]=[1,0,0,1]
        self.data["room_bubble_boundary"]=416
        good={"id":1,"proof":"text_readonly","name":"합성","value":None,"text":"합성"}
        for invalid in ({**good,"id":4},{**good,"id":5},{**good,"proof":"unknown"},
                        {**good,"text":"bad\x00"},{**good,"text":"😀"*1025}):
            self.data["room_bubble_reads"]=[invalid]
            with self.assertRaises(ValueError):
                overlay.parse(json.dumps(self.data).encode(),room=True,include_names=True,allow_bubbles=True)
        self.data["room_bubble_reads"]=[good]
        self.data["room_edit_meta"][0]=[1,0,1,1]
        with self.assertRaises(ValueError):
            overlay.parse(json.dumps(self.data).encode(),room=True,include_names=True,allow_bubbles=True)
        self.data["room_edit_meta"][0]=[1,0,0,1]
        self.control.screenshot_png.side_effect=[picture("red"),picture("blue")]
        self.add_room_binding()
        out=overlay.inspect(Mock(),self.control,include_names=True,native_context=True,scope="room",read_bubbles=True)
        self.assertFalse(out["room_frame_stable"])
        self.assertEqual(out["room_bubble_reads"],[])
        self.assertNotIn("png",out)


    def test_explicit_native_only_room_values_omit_image_and_action_proof(self):
        self.data["rows"][0][2]=180
        self.data["room_edit_meta"][0]=[1,0,0,1]
        private={"id":1,"proof":"value_readonly","name":"","value":"합성 본문","text":None}
        self.data.update(room_bubble_boundary=416,room_bubble_reads=[private])
        self.add_room_binding()
        for frames in ([picture("red"),picture("blue")],
                       [DesktopError("capture_unavailable"),picture("blue")]):
            self.control.screenshot_png.side_effect=frames
            out=overlay.inspect(Mock(),self.control,include_names=True,native_context=True,
                                scope="room",read_bubbles=True,allow_unpainted_read=True,diagnostic_preview=True)
            self.assertFalse(out["frame_stable"])
            self.assertFalse(out["room_frame_stable"])
            self.assertEqual(out["room_bubble_reads"],[private])
            self.assertEqual(out["actionable"],[])
            self.assertNotIn("png",out)
            self.assertIn(out["diagnostic_preview_reason"],{"pixels_changed","before_unavailable"})
            with Image.open(BytesIO(base64.b64decode(out["diagnostic_png"]))) as photo:
                self.assertEqual(photo.getpixel((10,10)),(0,0,255))
        client=TestClient(main.app)
        with patch.object(main,"authorize_viewer_session"), \
             patch.object(overlay,"inspect",return_value=out) as inspect, \
             patch.object(main._uia_diagnostics,"issue") as issue, \
             patch.object(main._window_switch,"remember_snapshot") as pin:
            path="/v1/desktop/chat-send/accessibility/names?scope=room&image=true"
            reply=client.post(path,headers={"Authorization":"Bearer synthetic"})
            self.assertEqual(reply.status_code,200)
            self.assertTrue(inspect.call_args.kwargs["allow_unpainted_read"])
            self.assertEqual(reply.json()["room_bubble_reads"],[private])
            self.assertNotIn("png",reply.json())
            self.assertEqual(reply.json()["diagnostic_png"],out["diagnostic_png"])
            self.assertEqual(reply.json()["diagnostic_preview_reason"],"before_unavailable")
            self.assertNotIn("action_ticket",reply.json())
            issue.assert_not_called()
            pin.assert_not_called()

    def test_native_only_repaint_does_not_permit_changed_or_unbound_room(self):
        self.add_room_binding()
        self.control.screenshot_png.side_effect=[picture("red"),picture("blue")]
        self.room.side_effect=[None,DesktopError("focus_changed")]
        with self.assertRaisesRegex(DesktopError,"accessibility_window_changed"):
            overlay.inspect(Mock(),self.control,include_names=True,native_context=True,
                            scope="room",allow_unpainted_read=True)
        self.room.side_effect=None
        self.data["context_binding"]["x11_window"]=999
        self.control.screenshot_png.side_effect=[picture("red"),picture("blue")]
        with self.assertRaisesRegex(DesktopError,"accessibility_context_binding_unverified"):
            overlay.inspect(Mock(),self.control,include_names=True,native_context=True,
                            scope="room",allow_unpainted_read=True)

    def test_missing_scope_or_geometry_only_cannot_request_private_fields(self):
        self.add_room_binding()
        self.data["room_bubble_boundary"]=416
        self.data["room_bubble_reads"]=[]
        for scope in (None,"room"):
            self.control.screenshot_png.side_effect=[picture("red"),picture("red")]
            with self.assertRaisesRegex(ValueError,"invalid schema"):
                overlay.inspect(Mock(),self.control,include_names=True,native_context=True,
                                allow_current_room=True,scope=scope,read_bubbles=False)
            self.assertEqual(self.run.call_args.args[2],"inspect_room_names")
        with self.assertRaisesRegex(ValueError,"invalid window scope"):
            overlay.inspect(Mock(),self.control,include_names=True,native_context=True,
                            allow_current_room=True,scope=None,read_bubbles=True)

    def test_endpoint_only_explicit_room_reads_bubbles_and_never_logs_field_values(self):
        from contextlib import redirect_stdout
        from io import StringIO
        self.add_room_binding()
        self.data["rows"][0][2]=180
        self.data["room_edit_meta"][0]=[1,0,0,1]
        private={"id":1,"proof":"value_readonly","name":"synthetic-room-only","value":None,"text":"합성"}
        self.data.update(room_bubble_boundary=416,room_bubble_reads=[private])
        client=TestClient(main.app)
        path="/v1/desktop/chat-send/accessibility/names"
        log=StringIO()
        def authorize(auth):
            if auth!="Bearer synthetic":
                raise HTTPException(401)
        with patch.object(overlay,"DesktopControl",return_value=self.control), \
             patch.object(main,"authorize_viewer_session",side_effect=authorize), \
             patch.object(main._uia_diagnostics,"issue") as issue,redirect_stdout(log):
            self.assertEqual(client.post(path+"?scope=room").status_code,401)
            self.run.assert_not_called()
            headers={"Authorization":"Bearer synthetic"}
            r=client.post(path+"?scope=room&image=true",headers=headers)
            self.assertEqual(r.status_code,200)
            self.assertEqual(r.json()["room_bubble_reads"],[private])
            self.assertEqual(r.headers["Cache-Control"],"no-store")
            self.assertNotIn("action_ticket",r.json())
            del self.data["room_bubble_reads"], self.data["room_bubble_boundary"]
            for query in ("","?scope=room&bubbles=false"):
                self.control.screenshot_png.side_effect=[picture("red"),picture("red")]
                r=client.post(path+query,headers=headers)
                self.assertEqual(r.status_code,200)
                self.assertNotIn("room_bubble_reads",r.json())
                self.assertEqual(self.run.call_args.args[2],"inspect_room_names")
            issue.assert_not_called()
        self.assertNotIn(private["name"],log.getvalue())
        self.assertNotIn(private["text"],log.getvalue())

    def test_same_pid_overlapping_main_and_room_independent(self):
        self.add_room_binding()
        # The Win32 UIA hit selects the MAIN root behind this room.
        self.data["rows"][3][-1]=32
        other=room_window_ref(hwnd=300,active=False,kind="EVA_Window")
        self.data["room_edit_hits"][3]=room_edit_hit(self.data["rows"][3],native=room_window_ref("absent"),
            hit=other,root=other,parent=room_window_ref("foreign_process"),owner=room_window_ref("absent"),
            root_owner=other,root_same=False,pid_same=True,compare="element_from_point_unavailable")
        result=self.explicit("room")
        self.assertEqual(result["context_binding"]["x11_window"],10)
        self.assertEqual(result["window_contexts"]["main"]["x11"]["window_id"],20)
        self.assertEqual(result["window_contexts"]["main"]["win32"]["hwnd"],300)
        self.assertFalse(result["window_contexts"]["main"]["win32"]["foreground"])
        self.assertTrue(result["window_contexts"]["room"]["win32"]["foreground"])
        self.assertFalse(result["room_edit_diagnostics"][3]["eligible"])
        self.assertEqual(result["actionable"],[])
        self.assertEqual(self.run.call_args_list[1].kwargs["expected_xid"],10)
        self.assertEqual(self.run.call_args_list[1].kwargs["main_xid"],20)

    def test_explicit_wrong_scope_never_falls_back(self):
        with self.assertRaisesRegex(DesktopError,"accessibility_main_not_active"):
            self.explicit("main")
        self.current.assert_not_called()
        self.control.screenshot_png.assert_not_called()
        self.current.side_effect=DesktopError("not_a_chat_window")
        with self.assertRaisesRegex(DesktopError,"accessibility_room_not_active"):
            self.explicit("room")
        self.control.screenshot_png.assert_not_called()
        self.assertNotIn("wine",[c.args[0] for c in self.run.call_args_list])

    def test_missing_or_other_xid_rejected_even_when_rect_and_win32_pid_match(self):
        with patch.object(overlay,"_main_shell",side_effect=DesktopError("no main")):
            with self.assertRaisesRegex(DesktopError,"accessibility_context_binding_unverified"):
                self.explicit("room")
            self.control.screenshot_png.side_effect=[picture("red"),picture("red")]
            self.data["context_binding"]={"scope":"room","x11_window":11,"hwnd":100,
                                          "win32_pid":424,"foreground":True}
            with self.assertRaisesRegex(DesktopError,"accessibility_context_binding_unverified"):
                self.explicit("room")

    def test_same_root_companion_and_foreign_root_blocked(self):
        from copy import deepcopy
        self.add_room_binding()
        for mutation in (
                lambda d:d["companion_main"].update(hwnd=100),
                lambda d:d["companion_main"].update(foreground=True),
                lambda d:d["context_binding"].update(win32_pid=999),
                lambda d:d["room_win32_identity"].update(root=room_window_ref(hwnd=999,active=False)),
                lambda d:d["context_binding"].update(scope="main")):
            d=deepcopy(self.data); mutation(d)
            with self.assertRaises(ValueError):
                overlay.parse(json.dumps(d).encode(),room=True,include_names=True)

    def test_stale_companion_cannot_bind_to_selected_room(self):
        other=self.add_room_binding()
        from dataclasses import replace
        # A changed background context doesn't contaminate the still-valid
        # selected room. Don't publish private/foreign HWND information.
        overlay._main_shell.side_effect=[other,replace(other,id=21)]
        result=self.explicit("room")
        self.assertEqual(result["window_contexts"]["main"],{"state":"unverified","x11":None,"win32":None})
        self.assertEqual(result["window_contexts"]["room"]["state"],"verified")
        self.assertEqual(result["_native_scope_title"],self.focus.title)
        self.assertEqual(result["coordinate_context"]["rows"][3],
            {"id":4,"window_relative":[60,520,280,40],"absolute":[70,540,280,40]})

    def test_explicit_main_uses_its_own_root_and_xid(self):
        shell=Shell(20,15,"4","카카오톡",400,640)
        active=room_window_ref(hwnd=300)
        self.data={"bounds":[10,20,400,640],"total":1,
                   "rows":[[1,6,82,56,56,50019,0,1,1,0,48]],
                   "name_scope":"signed_in_main","actionable":[],
                   "names":[{"id":1,"status":"read","source":"uia_current_name","name":"채팅"}],
                   "context_binding":{"scope":"main","x11_window":20,"hwnd":300,"win32_pid":424,"foreground":True},
                   "main_win32_identity":{"active":active,"root":active,"root_owner":active,
                      "uia_root":{"role":50032,"native_window":active,"pid_state":"same"}}}
        overlay.shell_identity.side_effect=None
        overlay.shell_identity.return_value=shell
        self.enterContext(patch.object(overlay,"_main_shell",return_value=shell))
        self.run.side_effect=lambda *a,**k:json.dumps(self.data).encode() if a[0]=="wine" else b"20"
        result=self.explicit("main")
        self.current.assert_not_called()
        self.assertEqual(result["window_identity"]["win32"]["active"]["hwnd"],300)
        self.assertEqual(result["window_contexts"]["main"]["x11"]["window_id"],20)
        self.assertEqual(result["window_contexts"]["room"]["state"],"unverified")
        self.assertEqual(result["coordinate_context"],{"x11_origin":[10,20],"aligned_origin":[10,20],
            "rows":[{"id":1,"window_relative":[6,82,56,56],"absolute":[16,102,56,56]}]})
        self.assertEqual(result["_native_scope_title"],"카카오톡")
        self.assertEqual(self.run.call_args_list[1].kwargs["expected_xid"],20)

    def test_api_selected_scope_auth_and_fixed_errors(self):
        client=TestClient(main.app)
        path="/v1/desktop/chat-send/accessibility/names?scope=room"
        with patch.object(main,"authorize_viewer_session"), patch.object(overlay,"inspect",side_effect=
                DesktopError("accessibility_room_not_active")) as inspect, patch.object(main._uia_diagnostics,"issue") as issue:
            result=client.post(path,headers={"Authorization":"Bearer fixture"})
            self.assertEqual(result.status_code,409)
            self.assertEqual(result.json()["detail"]["code"],"accessibility_room_not_active")
            self.assertEqual(result.json()["detail"]["requested_scope"],"room")
            self.assertEqual(inspect.call_args.kwargs["scope"],"room")
            issue.assert_not_called()

    def test_active_room_with_ambiguous_identity_is_not_mislabeled_inactive(self):
        # Exact foreground exists, but duplicate/title/geometry proof failed.
        self.room.side_effect=DesktopError("room_ambiguous")
        with self.assertRaisesRegex(DesktopError,"accessibility_room_context_unverified"):
            self.explicit("room")
        self.control.screenshot_png.assert_not_called()
        self.assertNotIn("wine",[c.args[0] for c in self.run.call_args_list])

    def test_manually_opened_room_is_visible_without_activation_pin_or_ticket(self):
        # UIA read scope is independent of a service-open receipt. Exact
        # native foreground is exposed, but can't register a switch or send.
        self.add_room_binding()
        data=self.explicit("room")
        client=TestClient(main.app)
        path="/v1/desktop/chat-send/accessibility/names?scope=room"
        from app.desktop.window_switch import WindowSwitch
        switch=WindowSwitch()
        with patch.object(main,"authorize_viewer_session"), patch.object(overlay,"inspect",return_value=data), \
                patch.object(main,"_window_switch",switch), patch.object(main._current_chat,"verified_open_focus",return_value=None), \
                patch.object(main._uia_diagnostics,"issue") as issue:
            r=client.post(path,headers={"Authorization":"Bearer manual-fixture"})
            self.assertEqual(r.status_code,200)
            self.assertEqual(r.headers["Cache-Control"],"no-store")
            result=r.json()
            self.assertEqual(result["requested_scope"],"room")
            self.assertEqual(result["active_window"],{"scope":"room","title":self.focus.title,"x11_window":10,"hwnd":100})
            self.assertIsNone(result["switch_room_title"])
            self.assertIsNone(switch.room_title("Bearer manual-fixture"))
            self.assertNotIn("action_ticket",result)
            issue.assert_not_called()

    def test_scoped_endpoint_rejects_mismatched_main_room_response(self):
        # Even stale/incorrect provider result cannot silently fall back or
        # promote a read-only room into an action-ticket eligible main.
        self.add_room_binding()
        data=self.explicit("room")
        client=TestClient(main.app)
        headers={"Authorization":"Bearer fixture"}
        with patch.object(main,"authorize_viewer_session"), patch.object(overlay,"inspect",return_value=data), \
                patch.object(main._uia_diagnostics,"issue") as issue:
            main_result=client.post("/v1/desktop/chat-send/accessibility/names?scope=main",headers=headers)
            self.assertEqual(main_result.status_code,409)
            self.assertEqual(main_result.json()["detail"]["requested_scope"],"main")
            data["name_scope"]="signed_in_main"
            room_result=client.post("/v1/desktop/chat-send/accessibility/names?scope=room",headers=headers)
            self.assertEqual(room_result.status_code,409)
            self.assertEqual(room_result.json()["detail"]["requested_scope"],"room")
            self.assertEqual(room_result.json()["detail"]["code"],"accessibility_context_binding_unverified")
            issue.assert_not_called()
