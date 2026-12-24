import base64
from contextlib import nullcontext
from io import BytesIO
from unittest import TestCase
from unittest.mock import Mock, patch
from types import SimpleNamespace

from PIL import Image, ImageDraw

from app.handler.closed_room_target import Shell
from app.handler.internal_draft import Focus
from app.handler.named_chat import NamedChatError
from app.handler.open_review import OpenReview, _confirm_chats, _snapshot_evidence


def snapshot(*, variant=None, exact=(False,False), dense=False):
    image=Image.new("RGB",(1280,800),(250,250,250))
    draw=ImageDraw.Draw(image)
    draw.rectangle((125,86,166,99),fill=(40,40,40))
    rows=[[11,88,36,50,25,50019,1,1,1,0,48],[16,122,83,1044,19,50004,1,1,0,0,48|16384]]
    for i in range(2):
        y=(684 if dense else 114)+i*70
        rows.append([20+i,82,y,1184,70,50007,1,1,5,0,524288|8192|(65536 if exact[i] else 0)])
        draw.rectangle((142,y+20,260,y+32),fill=(38,38,38))
        draw.rectangle((142,y+42,260,y+54),fill=(200,17,180))
    if variant=="header":
        image.putpixel((90,42),(234,123,123))
    if variant=="query":
        image.putpixel((130,90),(234,123,123))
    if variant=="title":
        image.putpixel((150,135),(123,234,123))
    stream=BytesIO()
    image.save(stream,format="PNG")
    return {"bounds":[0,0,1280,800],"rows":rows,"png":base64.b64encode(stream.getvalue()).decode()}


class OpenReviewTests(TestCase):
    def setUp(self):
        self.auth=Mock()
        self.current=Mock()
        self.h=self.current.hybrid
        self.review=OpenReview(self.current)
        self.shell=Shell(1,2,"birth","카카오톡",1280,800)
        self.data=snapshot()
        self.name="합성방🩷"
        self.focus=Focus(4,4,self.name,2,"birth")
        self.h.prepare_search.return_value=(self.shell,self.data,True)
        self.h._observe.return_value=self.data
        self.h.select_open.return_value=self.focus
        self.current._finish_open.return_value={"state":"opened","room_kind":"unknown"}
        self.enterContext(patch("app.handler.open_review.desktop_transaction",return_value=nullcontext()))
        self.enterContext(patch("app.handler.open_review.time.sleep"))

    def start(self):
        return self.review.start("viewer A",self.name,self.auth)

    def confirm(self,ticket,**opts):
        values=dict(session="viewer A",token=ticket,name=self.name,index=0,confirmed=True,query_confirmed=True,authorize=self.auth)
        values.update(opts)
        return self.review.open(**values)

    def assert_no_message_action(self):
        self.current.send.assert_not_called()
        self.current.draft.assert_not_called()
        self.h.paste.assert_not_called()
        self.h.send.assert_not_called()

    def test_neutral_reobserve_keeps_reviewed_title_crops_and_disallows_changed_result(self):
        # 목적/방법: 명시적인 열기만 이전 hover에서 벗어나고,
        # 그 뒤 title crop이 다르면 이전 검수 토큰으로 열 수 없다.
        ticket=self.start()["ticket"]
        self.h._observe.side_effect=[self.data,snapshot(variant="title")]
        with patch("app.handler.open_review.park_from_rail",return_value=(640,9)):
            with self.assertRaisesRegex(NamedChatError,"open_review_frame_changed"):
                self.confirm(ticket)
        self.h.select_open.assert_not_called()
        self.assert_no_message_action()

    def test_preview_searches_exact_query_without_opening_or_exposing_preview(self):
        # 목적/방법: 검수 단계는 검색만 수행하며 제목 PNG에 다음 줄 메시지를 넣지 않는다.
        result=self.start()
        self.assertEqual(result["state"],"review_required")
        self.assertEqual(len(result["candidates"]),2)
        self.assertTrue(self.h.prepare_search.call_args.kwargs["require_exact_query"])
        image=Image.open(BytesIO(base64.b64decode(result["candidates"][0]["title_png"])))
        self.assertNotIn(bytes((200,17,180)),image.tobytes())
        self.h.select_open.assert_not_called()
        self.assert_no_message_action()

    def test_existing_filter_review_never_retypes_or_opens_before_confirmation(self):
        # 게이트웨이 실패 뒤 현재 검색 화면만 두 번 읽는다. 새 검색이나 클릭은 없다.
        self.data["_native_shell"]=self.shell
        self.data["rows"][1][10]=48
        self.data["_native_search_caret"]=[16,155,85,1,15]
        with patch("app.handler.open_review.nav.inspect",return_value=self.data) as inspect:
            r=self.review.start("viewer A",self.name,self.auth,existing_only=True)
            self.assertTrue(r["existing_only"])
            self.assertFalse(r["query_exact"])
            self.assertEqual(len(r["candidates"]),2)
            self.assertEqual(inspect.call_count,2)
            self.assertEqual(inspect.call_args.kwargs["native_timeout"],4)
            self.h.prepare_search.assert_not_called()
            self.h.select_open.assert_not_called()
            for changed in (512,1024):
                self.data["rows"][1][10]=48|changed
                with self.assertRaisesRegex(NamedChatError,"open_review_existing_query_conflict"):
                    self.confirm(r["ticket"])
                if changed==512:
                    self.data["rows"][1][10]=48
                    r=self.review.start("viewer A",self.name,self.auth,existing_only=True)
        self.h.select_open.assert_not_called()
        self.assert_no_message_action()

    def test_existing_stable_exact_cropped_filter_without_caret_is_read_only(self):
        # 클릭으로 기존 값만 다시 그려져 caret이 없을 때, 해당 Edit만
        # 정확히 읽고 안정 사진+수동 확인 없이 절대 방을 열지 않는다.
        self.data["_native_shell"]=self.shell
        self.data["rows"][1][10]=48
        word=SimpleNamespace(text=self.name,x=124,confidence=88)
        with patch("app.handler.open_review.nav.inspect",return_value=self.data),patch(
             "app.handler.open_review._ocr",return_value=[[word]]) as ocr:
            result=self.review.start("viewer A",self.name,self.auth,existing_only=True)
            self.assertEqual(result["query_source"],"cropped_exact")
            self.assertTrue(result["query_exact"])
            self.assertEqual(len(result["candidates"]),2)
            self.assertEqual([c.args[1] for c in ocr.call_args_list],[(122,83,1166,102)]*2)
            self.h.select_open.assert_not_called()
            self.assert_no_message_action()
            ocr.return_value=[[SimpleNamespace(text=self.name+"다름",x=124,confidence=95)]]
            with self.assertRaisesRegex(NamedChatError,"open_review_query_unverified"):
                self.confirm(result["ticket"])
            self.h.select_open.assert_not_called()
            self.assert_no_message_action()

    def test_existing_crop_cannot_override_native_contradiction_or_missing_ownership(self):
        self.data["_native_shell"]=self.shell
        for flag in (48|512,48|1024,32):
            self.data["rows"][1][10]=flag
            with self.subTest(flag=flag),patch("app.handler.open_review.nav.inspect",return_value=self.data),patch(
                 "app.handler.open_review._ocr") as ocr:
                with self.assertRaises(NamedChatError):
                    self.review.start("viewer A",self.name,self.auth,existing_only=True)
                ocr.assert_not_called()
        self.h.select_open.assert_not_called()
        self.assert_no_message_action()

    def test_existing_filter_review_fails_if_caret_or_result_changes(self):
        self.data["_native_shell"]=self.shell
        self.data["rows"][1][10]=48
        with patch("app.handler.open_review.nav.inspect",return_value=self.data):
            with self.assertRaisesRegex(NamedChatError,"open_review_query_unverified"):
                self.review.start("viewer A",self.name,self.auth,existing_only=True)
        self.h.prepare_search.assert_not_called()
        self.data["_native_search_caret"]=[16,155,85,1,15]
        changed=snapshot(variant="title")
        changed.update(_native_shell=self.shell,_native_search_caret=self.data["_native_search_caret"])
        changed["rows"][1][10]=48
        with patch("app.handler.open_review.nav.inspect",side_effect=[self.data,changed]):
            with self.assertRaisesRegex(NamedChatError,"open_review_frame_changed"):
                self.review.start("viewer A",self.name,self.auth,existing_only=True)
        self.h.select_open.assert_not_called()
        self.assert_no_message_action()

    def _focused_fixture(self,after=None):
        self.data["_native_shell"]=self.shell
        self.data["_native_search_caret"]=[16,155,85,1,15]
        self.data["rows"][1][10]=48
        for data in (() if after is None else (after,)):
            data.update(_native_shell=self.shell,_native_search_caret=[16,155,85,1,15])
            data["rows"][1][10]=48
        frames=[self.data,self.data,self.data if after is None else after]
        self.enterContext(patch("app.handler.open_review.nav.inspect",side_effect=frames))
        self.heading=self.enterContext(patch("app.handler.open_review.tab_timeline.rendered_baseline",return_value="chats"))
        self.native=self.enterContext(patch("app.handler.open_review.keyboard_focus.native_sample",
            return_value=dict(root=2,pid=3,focus=4,search_focus=1,modifiers_idle=1)))
        self.raw=self.enterContext(patch("app.handler.open_review.keyboard_focus.raw_x11_focus",return_value=5))
        self.keys=self.enterContext(patch("app.handler.open_review._run"))
        self.clip_verify=Mock()
        self.lease=self.enterContext(patch("app.handler.open_review.temporary_clipboard",
                                         return_value=nullcontext(self.clip_verify)))
        self.h._native_read_search_value.return_value="unavailable"
        self.h._click_main.side_effect=lambda *args, on_dispatch: on_dispatch()

    def _retry(self):
        return self.review.retry_input("viewer A", self.name, "synthetic-request", self.auth)

    def test_focused_retry_clicks_only_verified_search_then_one_select_and_paste(self):
        # After the original shortcut produced only a caret, choose one physical
        # focus click in the same proven Edit, not a second blind paste.
        self._focused_fixture(after=snapshot(variant="query"))
        result=self._retry()
        self.assertEqual(result,dict(state="search_input_pixels_changed",paste_attempted=True,paint_changed=True))
        self.h._click_main.assert_called_once()
        self.assertEqual([call.args[-1] for call in self.keys.call_args_list],["ctrl+a","ctrl+v"])
        self.assertTrue(all(call.kwargs=={"require_verified_edit":True,"expected_xid":self.shell.id} for call in self.native.call_args_list))
        self.lease.assert_called_once_with(self.name.encode("utf-8"))
        self.assertEqual(self.clip_verify.call_count,2)
        with self.assertRaisesRegex(NamedChatError,"focused_search_duplicate_request"):
            self._retry()
        self.h.select_open.assert_not_called()
        self.assert_no_message_action()

    def test_focused_retry_normal_public_heading_crop_recovers_timeline_unavailable(self):
        self._focused_fixture()
        self.heading.return_value="unavailable"
        with patch("app.handler.open_review.nav.visually_chat",return_value=True) as public:
            self.assertEqual(self._retry()["state"],"search_input_unconfirmed")
        self.assertEqual(public.call_count,3)
        self.h._click_main.assert_called_once()
        self.assertEqual([call.args[-1] for call in self.keys.call_args_list],["ctrl+a","ctrl+v"])
        self.assert_no_message_action()

    def test_contradictory_friends_heading_never_clicks_or_attempts_a_fallback(self):
        self._focused_fixture()
        self.heading.return_value="friends"
        with patch("app.handler.open_review.nav.visually_chat") as public:
            self.assertIsNone(_confirm_chats(self.data))
            with self.assertRaisesRegex(NamedChatError,"focused_search_field_unverified"):
                self._retry()
            public.assert_not_called()
        self.h._click_main.assert_not_called()
        self.keys.assert_not_called()
        self.assert_no_message_action()

    def test_focused_retry_never_pastes_after_select_moved_to_other_native_focus(self):
        self._focused_fixture()
        good=self.native.return_value
        self.native.side_effect=[good,good,good,{**good,"focus":9}]
        with self.assertRaisesRegex(NamedChatError,"focused_search_target_changed"):
            self._retry()
        self.assertEqual([call.args[-1] for call in self.keys.call_args_list],["ctrl+a"])
        self.h.select_open.assert_not_called()
        self.assert_no_message_action()

    def test_focused_retry_never_pastes_after_payload_proof_fails(self):
        from app.desktop.desktop_control import DesktopError
        self._focused_fixture()
        self.clip_verify.side_effect=[None,DesktopError("utf8_clipboard_payload_unverified")]
        with self.assertRaises(DesktopError):
            self._retry()
        self.assertEqual([call.args[-1] for call in self.keys.call_args_list],["ctrl+a"])
        self.h.select_open.assert_not_called()
        self.assert_no_message_action()

    def test_focused_retry_does_not_treat_unchanged_pixels_and_missing_value_as_success(self):
        self._focused_fixture()
        result=self._retry()
        self.assertEqual(result,dict(state="search_input_unconfirmed",paste_attempted=True,paint_changed=False))
        self.h.select_open.assert_not_called()
        self.assert_no_message_action()

    def test_focused_retry_after_possible_paste_never_replays(self):
        from app.desktop.desktop_control import DesktopCommandError
        self._focused_fixture()
        self.keys.side_effect=[None,DesktopCommandError("command timed out",kind="timeout")]
        with self.assertRaisesRegex(NamedChatError,"focused_search_outcome_unconfirmed"):
            self._retry()
        with self.assertRaisesRegex(NamedChatError,"focused_search_duplicate_request"):
            self._retry()
        self.assertEqual([call.args[-1] for call in self.keys.call_args_list],["ctrl+a","ctrl+v"])
        self.h.select_open.assert_not_called()
        self.assert_no_message_action()

    def test_confirm_window_and_title_before_one_open_only(self):
        # 목적/방법: 동일한 스냅샷에서 선택한 실제 행만 한 번 열고 티켓을 재사용하지 않는다.
        ticket=self.start()["ticket"]
        self.assertEqual(self.confirm(ticket,index=1),{"state":"opened","room_kind":"unknown"})
        self.h.select_open.assert_called_once_with(self.shell,self.data,self.data["rows"][3],self.name,authorize=self.auth)
        self.current._finish_open.assert_called_once_with(self.focus,self.auth)
        with self.assertRaisesRegex(NamedChatError,"open_review_expired"):
            self.confirm(ticket)
        self.assert_no_message_action()

    def test_direct_uia_is_only_offered_for_single_confirmed_self_row(self):
        # 목적/방법: UIA 실험은 설정된 본인 방 하나에만 노출하고 일반 클릭과 구분한다.
        import os
        with patch.dict(os.environ,{"KAKAO_WEB_AUTO_SELF_CHAT_NAME":self.name}):
            with self.assertRaisesRegex(NamedChatError,"direct_uia_row_unverified"):
                self.confirm(self.start()["ticket"],direct_only=True)
            self.data["rows"].pop()
            preview=self.start()
            self.assertTrue(preview["direct_uia_available"])
            self.assertEqual(self.confirm(preview["ticket"],direct_only=True),
                             {"state":"opened","room_kind":"unknown"})
        self.h.select_open.assert_called_once_with(self.shell,self.data,self.data["rows"][2],
                                                   self.name,authorize=self.auth,direct_only=True)
        self.assert_no_message_action()

    def test_owner_diagnostic_consumes_self_ticket_but_does_not_open(self):
        # 목적/방법: 두 OS의 소유권만 비교하는 독립 요청이다.
        # 단일 본인 방의 확인된 현재 UIA 행만 진단하고 방 열기·전송 금지.
        import os
        self.data["rows"].pop()
        evidence={"x11":{"target_in_path":False},"win32":{"title_hit_owned":1,"uia_owned":0}}
        with patch.dict(os.environ,{"KAKAO_WEB_AUTO_SELF_CHAT_NAME":self.name}), \
             patch("app.uia.ownership_probe.inspect",return_value=evidence) as probe:
            ticket=self.start()["ticket"]
            self.assertEqual(self.confirm(ticket,diagnose_only=True),{"state":"ownership_diagnosed",
                "x11_owned":False,"win32_owned":True,"uia_owned":False})
            self.assertEqual(probe.call_args.args[:3],(1,(163,136),"82,114,1184,70,50007"))
        self.h.select_open.assert_not_called()
        self.current._finish_open.assert_not_called()
        self.assert_no_message_action()

    def test_direct_uia_rejects_non_self_even_if_unique(self):
        # 목적/방법: 본인 전용 시험을 다른 방 이름으로 호출해도 실행하지 않는다.
        import os
        self.data["rows"].pop()
        with patch.dict(os.environ,{"KAKAO_WEB_AUTO_SELF_CHAT_NAME":"다른이름"}):
            offered=self.start()
            self.assertNotIn("direct_uia_available",offered)
            with self.assertRaisesRegex(NamedChatError,"direct_uia_row_unverified"):
                self.confirm(offered["ticket"],direct_only=True)
        self.h.select_open.assert_not_called()

    def test_decline_or_wrong_viewer_name_index_cannot_open(self):
        # 목적/방법: 다른 인증 세션, 다른 방 이름, 잘못된 행 번호, 명시적 미승인을 각각 거부한다.
        for options in ({"session":"viewer B"},{"name":"다른 합성방"},{"index":-1},{"confirmed":False},{"query_confirmed":False}):
            with self.subTest(options=options):
                with self.assertRaises(NamedChatError):
                    self.confirm(self.start()["ticket"],**options)
        self.h.select_open.assert_not_called()
        self.assert_no_message_action()

    def test_query_with_no_exact_copy_requires_a_separate_visual_confirmation(self):
        # 목적/방법: 자동 복사 검증이 없으면 검색 칸 이미지와 명시적 별도 확인을 요구한다.
        self.h.prepare_search.return_value=(self.shell,self.data,False)
        offered=self.start()
        self.assertFalse(offered["query_exact"])
        self.assertTrue(base64.b64decode(offered["query_png"]).startswith(b"\x89PNG"))
        with self.assertRaisesRegex(NamedChatError,"open_review_confirmation_required"):
            self.confirm(offered["ticket"],query_confirmed=False)
        self.h.select_open.assert_not_called()
        self.confirm(self.start()["ticket"])
        self.h.select_open.assert_called_once()

    def test_search_or_title_pixel_changes_consume_ticket_without_opening(self):
        # 목적/방법: 질의 한 픽셀이나 제목 한 픽셀이 바뀌어도 클릭하지 않는다.
        for variant in ("query","title","header"):
            with self.subTest(variant=variant):
                ticket=self.start()["ticket"]
                self.h._observe.return_value=snapshot(variant=variant)
                with self.assertRaisesRegex(NamedChatError,"open_review_frame_changed"):
                    self.confirm(ticket)
                with self.assertRaisesRegex(NamedChatError,"open_review_expired"):
                    self.confirm(ticket)
        self.h.select_open.assert_not_called()
        self.assert_no_message_action()

    def test_blink_retries_passively_without_input(self):
        # 목적/방법: 처음 쿼리 픽셀이 다르면 다시 읽어 동일 스냅샷을 확인하고 새 키는 누르지 않는다.
        self.h._observe.side_effect=[snapshot(variant="query"),self.data]
        self.confirm(self.start()["ticket"])
        self.assertEqual(self.h._observe.call_count,2)
        self.h.desktop.press.assert_not_called()

    def test_open_mismatched_native_title_never_reports_success(self):
        # 목적/방법: 모의 선택 이후 네이티브 창 이름이 다른 경우 성공·재시도를 제공하지 않는다.
        self.h.select_open.return_value=Focus(4,4,"다른 합성방",2,"birth")
        ticket=self.start()["ticket"]
        with self.assertRaisesRegex(NamedChatError,"open_review_title_unverified"):
            self.confirm(ticket)
        self.current._finish_open.assert_not_called()
        self.h.select_open.assert_called_once()

    def test_duplicate_uia_and_no_space_for_remaining_rows_block_preview(self):
        # 목적/방법: 접근성 일치 행 둘이나 끝이 잘린 목록은 선택 가능한 미리보기를 발급하지 않는다.
        with self.assertRaisesRegex(NamedChatError,"room_ambiguous"):
            _snapshot_evidence(snapshot(exact=(True,True)))
        with self.assertRaisesRegex(NamedChatError,"open_review_results_incomplete"):
            _snapshot_evidence(snapshot(dense=True))

    def test_expired_and_superseded_tickets_are_rejected(self):
        # 목적/방법: 다시 검색하면 옛 티켓을 무효화하고 시간 제한 이후에도 클릭하지 않는다.
        with patch("app.handler.open_review.time.monotonic",return_value=10):
            older=self.start()["ticket"]
            newer=self.start()["ticket"]
            with self.assertRaisesRegex(NamedChatError,"open_review_expired"):
                self.confirm(older)
        with patch("app.handler.open_review.time.monotonic",return_value=131):
            with self.assertRaisesRegex(NamedChatError,"open_review_expired"):
                self.confirm(newer)
        self.h.select_open.assert_not_called()

    def test_route_requires_viewer_auth_and_accepts_only_open_operations(self):
        # 목적/방법: 웹 진입점은 인증·확인 필드를 검증하고 메시지를 받거나 처리하지 않는다.
        from fastapi import HTTPException
        from fastapi.testclient import TestClient
        from app import main
        def viewer(token):
            if token!="Bearer fixture":
                raise HTTPException(401)
        client=TestClient(main.app)
        path="/v1/desktop/chat-send/open-review"
        headers={"Authorization":"Bearer fixture"}
        with patch.object(main,"authorize_viewer_session",side_effect=viewer),              patch.object(main,"_open_review",self.review):
            self.assertEqual(client.post(path+"/start",json={"name":self.name}).status_code,401)
            payload={"name":self.name,"request_id":"0d1907fb-f022-41f1-bbed-32e5cb15cc71"}
            self.assertEqual(client.post(path+"/retry-input",json=payload).status_code,401)
            for invalid in ({**payload,"text":"금지"},{**payload,"request_id":"not-a-uuid"}):
                self.assertEqual(client.post(path+"/retry-input",json=invalid,headers=headers).status_code,422)
            with patch.object(self.review,"retry_input",return_value={"state":"search_input_unconfirmed"}) as retry:
                retry_response=client.post(path+"/retry-input",json=payload,headers=headers)
                self.assertEqual(retry_response.json(),{"state":"search_input_unconfirmed"})
                self.assertEqual(retry_response.headers["cache-control"],"no-store")
                self.assertEqual(retry.call_args.args[:3],("Bearer fixture",self.name,payload["request_id"]))
            self.assertEqual(client.post(path+"/start",json={"name":self.name,"text":"금지"},headers=headers).status_code,422)
            offered=client.post(path+"/start",json={"name":self.name},headers=headers)
            self.assertEqual(offered.status_code,200)
            self.assertEqual(offered.headers["cache-control"],"no-store")
            response=client.post(path+"/confirm",headers=headers,json={
                "name":self.name,"ticket":offered.json()["ticket"],"index":0,"confirmed":True,"query_confirmed":True})
            self.assertEqual(response.json(),{"state":"opened","room_kind":"unknown"})
            self.assert_no_message_action()
