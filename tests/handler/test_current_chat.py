from contextlib import nullcontext
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from PIL import Image

from app.handler.current_chat import CurrentChat, _read_room_kind
from app.desktop import window_maximize
from app.handler.internal_draft import Focus
from app.handler.internal_room_target import RoomTargetError
from app.handler.named_chat import NamedChatError


class CurrentChatTests(TestCase):
    def setUp(self):
        self.auth = Mock()
        self.service = Mock()
        self.service.ledger.read.return_value = None
        self.service.ledger.unresolved_fingerprint.return_value=False
        self.h = self.service.hybrid
        self.focus = Focus(10, 10, "synthetic room", 20, "start")
        self.image = Image.new("RGB", (8, 8), "white")
        self.data = {"bounds": (0, 0, 8, 8), "native_geometry": (0, 0, 8, 8)}
        self.row = [1, 0, 0, 8, 8, 50004, 0, 0, 0, 0, 1024 | 131072]
        self.h._snapshot_room.return_value = self.data, self.row, self.image
        self.h.verify_accessibility.return_value = self.data, self.row, self.image
        self.h._snapshot_native_composer.return_value = self.data, self.row, None
        self.enterContext(patch("app.handler.current_chat.read_focused_draft",return_value="synthetic"))
        self.h.desktop.screenshot_png.return_value = b"test"
        self.current = CurrentChat(self.service)
        self.current.send_button=Mock()
        self.parent_read=self.enterContext(patch("app.history.visible_bubbles.capture_parent_rows",
                                                return_value=self._parent_result("different prior")))
        self.resize=self.enterContext(patch.object(window_maximize,"repaint_shortcut"))
        self.room_render=self.enterContext(patch("app.handler.current_chat.room_render_evidence",return_value="rendered"))
        self.redraw_receipt={"resize_confirmed":True,"before":[380,640],"after":[1280,800],
                             "before_surface":"detected_shapes","surface":"detected_shapes","count":2,
                             "reason":"detected_shapes"}
        self.redraw=self.enterContext(patch("app.history.visible_bubbles.redraw_after_open",return_value=self.redraw_receipt))
        self.read_kind=self.enterContext(patch("app.handler.current_chat._read_room_kind",return_value=("unknown",None)))
        for name, args in [("desktop_transaction", {"return_value": nullcontext()}),
                           ("current_focus", {"return_value": self.focus})]:
            context = patch("app.handler.current_chat." + name, **args)
            context.start()
            self.addCleanup(context.stop)

    def test_developer_draft_only_uses_focused_native_composer_and_one_paste(self):
        # No recovery, refocus or new send. Only a positively empty owned Edit.
        empty=list(self.row);empty[10]=512
        exact=list(self.row);exact[10]=1024|16384
        self.h._snapshot_native_composer.side_effect=[(self.data,empty,None),(self.data,empty,None)]
        self.h.verify_accessibility.return_value=(self.data,exact,None)
        with patch("app.handler.current_chat.paste_draft",side_effect=lambda *args,**kw:kw["before_dispatch"]()) as paste:
            self.current.draft_focused("synthetic",self.auth,viewer="viewer",expected_focus=self.focus)
        paste.assert_called_once()
        self.assertEqual(self.h._native_composer_focus.call_count,3)
        self.assertTrue(all(not c.kwargs.get("set_focus") for c in self.h._native_composer_focus.call_args_list))
        self.assertTrue(all(c.kwargs["max_attempts"]==1 for c in self.h._snapshot_native_composer.call_args_list))
        self.h.verify_accessibility.assert_called_once_with(self.focus,"synthetic",authorize=self.auth,max_attempts=1)
        self.h._snapshot_room.assert_not_called()
        self.h.desktop.screenshot_png.assert_not_called()
        self.h._click_composer.assert_not_called()
        self.h.send.assert_not_called()

    def test_developer_draft_focus_refusal_never_pastes_and_preserves_prior(self):
        self.row[10]=512
        prior=object();self.current._drafts[self.focus]=prior
        self.h._native_composer_focus.side_effect=NamedChatError("hybrid_composer_unverified")
        with patch("app.handler.current_chat.paste_draft") as paste:
            with self.assertRaisesRegex(NamedChatError,"input_composer_focus_unverified"):
                self.current.draft_focused("synthetic",self.auth,viewer="viewer",expected_focus=self.focus)
        paste.assert_not_called()
        self.assertIs(self.current._drafts[self.focus],prior)

    def _parent_result(self,text):
        return {"room_name":self.focus.title,"state":"read","clipped_or_limited":False,
                "items":[{"direction":"outgoing","source":"uia","status":"read","text":text},
                         {"direction":"incoming","source":"uia","status":"read","text":"합성 응답"}]}

    def test_multiline_draft_and_crlf_duplicate_proof_never_dispatches_same_text(self):
        raw="line\r\n\r\nlast\r\n"
        canonical="line\n\nlast\n"
        self.current.draft(raw,self.auth,viewer="viewer")
        self.assertEqual(self.h.paste_accessibility.call_args.args[1],canonical)
        self.assertNotIn("allow_review",self.h.paste_accessibility.call_args.kwargs)
        self.current.send_button.dispatch.assert_not_called()
        self.parent_read.return_value=self._parent_result(raw)
        with patch("app.handler.current_chat.read_focused_draft",return_value=canonical):
            result=self.current.send("id",self.auth,viewer="viewer")
        self.assertEqual(result["state"],"already_present")
        self.current.send_button.dispatch.assert_not_called()

    def test_multiline_writer_prewrite_rejection_preserves_previous_proof(self):
        self.h.paste_accessibility.side_effect=NamedChatError("composer_multiline_writer_unavailable")
        with self.assertRaisesRegex(NamedChatError,"composer_multiline_writer_unavailable"):
            self.current.draft("first\nlast",self.auth,viewer="viewer")
        self.assertNotIn(self.focus,self.current._drafts)
        self.current.send_button.dispatch.assert_not_called()

    def test_recovered_staged_send_suppresses_exact_last_visible_parent(self):
        self.current.draft("synthetic",self.auth,viewer="viewer")
        self.data["exact_focused_composer"]=True
        with patch("app.history.visible_bubbles.capture_parent_rows",return_value=self._parent_result("synthetic")):
            result=self.current.send("id",self.auth,viewer="viewer")
        self.assertEqual(result,{"state":"already_present","delivery_verified":False})
        self.current.send_button.plan.assert_not_called()
        self.current.send_button.dispatch.assert_not_called()
        self.service.ledger.change.assert_called_once_with("id","prepared","blocked")

    def test_recovered_staged_send_refuses_unknown_parent_and_old_unresolved_fingerprint(self):
        self.current.draft("synthetic",self.auth,viewer="viewer")
        self.data["exact_focused_composer"]=True
        with patch("app.history.visible_bubbles.capture_parent_rows",return_value=None):
            with self.assertRaisesRegex(NamedChatError,"send_history_text_unverified"):
                self.current.send("id",self.auth,viewer="viewer")
        self.service.ledger.unresolved_fingerprint.return_value=True
        with patch("app.history.visible_bubbles.capture_parent_rows",return_value=self._parent_result("different")):
            with self.assertRaisesRegex(NamedChatError,"strict_direct_previous_send_unknown"):
                self.current.send("id2",self.auth,viewer="viewer")
        self.current.send_button.dispatch.assert_not_called()
        self.service.ledger.begin.assert_not_called()

    def test_recovered_different_visible_parent_does_not_waive_button_or_draft_verification(self):
        self.current.draft("synthetic",self.auth,viewer="viewer")
        self.data["exact_focused_composer"]=True
        self.service.ledger.unresolved_fingerprint.return_value=False
        self.current.send_button.plan.side_effect=NamedChatError("current_send_button_unverified")
        with patch("app.history.visible_bubbles.capture_parent_rows",return_value=self._parent_result("different")):
            with self.assertRaisesRegex(NamedChatError,"current_send_button_unverified"):
                self.current.send("id",self.auth,viewer="viewer")
        self.assertEqual([c.args for c in self.service._fingerprint.call_args_list],[
            ("\0parent-row-current:"+self.focus.title,"synthetic"),
            (self.focus.title,"synthetic"),("\0strict-direct:"+self.focus.title,"synthetic")])
        self.current.send_button.dispatch.assert_not_called()
        self.service.ledger.begin.assert_not_called()

    def test_plain_web_native_draft_cannot_skip_content_duplicate_guard(self):
        # This is the ordinary UIA path: neither keyboard fallback nor a
        # recovered draft/self-room flag is needed for duplicate protection.
        self.assertNotIn("exact_focused_composer",self.data)
        self.current.draft("synthetic",self.auth,viewer="viewer")
        self.assertTrue(self.current._drafts[self.focus].require_parent_guard)
        self.parent_read.return_value=self._parent_result("synthetic")
        self.assertEqual(self.current.send("id1",self.auth,viewer="viewer")["state"],"already_present")
        self.current.send_button.plan.assert_not_called()
        self.parent_read.return_value=self._parent_result("different")
        self.service.ledger.unresolved_fingerprint.return_value=True
        with self.assertRaisesRegex(NamedChatError,"strict_direct_previous_send_unknown"):
            self.current.send("id2",self.auth,viewer="viewer")
        self.current.send_button.dispatch.assert_not_called()

    def test_no_outgoing_retries_fresh_draft_and_same_strict_duplicate_in_large_room(self):
        small={"bounds":(213,100,853,600),"native_geometry":(213,100,853,600)}
        large={"bounds":(11,38,1258,751),"native_geometry":(11,38,1258,751)}
        edit=[41,14,651,1244,64,50004,1,1,0,0,48|1024|16384]
        failures=[NamedChatError("send_history_text_unverified"),False]
        with patch.object(self.current,"_parent_duplicate",side_effect=failures) as compare, \
             patch.object(window_maximize,"fit_large_room",return_value=large["native_geometry"]) as fit:
            self.h.verify_accessibility.return_value=(large,edit,None)
            result=self.current._parent_duplicate_with_fit(self.focus,small,self.row,"synthetic",self.auth)
        self.assertEqual(result,(False,large,edit))
        self.assertEqual(compare.call_args_list[0].args[1],small)
        self.assertEqual(compare.call_args_list[1].args[1],large)
        fit.assert_called_once()
        self.assertEqual(self.h.verify_accessibility.call_count,2)
        self.h.paste_accessibility.assert_not_called()
        self.current.send_button.dispatch.assert_not_called()

    def test_send_without_prior_web_draft_does_not_paste_or_replay(self):
        # 목적/방법: 네이티브 초안을 단독 전송하고 같은 요청 ID면 키를 다시 누르지 않는다.
        self.assertEqual(self.current.send("id", self.auth)["state"], "dispatched_unconfirmed")
        self.service.ledger.read.return_value = ("hash", "dispatched_unconfirmed")
        self.service._visible.side_effect = lambda state: state
        self.current.send("id", self.auth)
        self.h.desktop.press.assert_not_called()
        self.current.send_button.dispatch.assert_called_once()
        self.h.paste_accessibility.assert_not_called()

    def test_send_blocks_when_direct_native_value_unavailable(self):
        from app.handler.internal_draft import DraftRejected
        with patch("app.handler.current_chat.read_focused_draft",side_effect=DraftRejected("native value missing")):
            with self.assertRaisesRegex(NamedChatError,"current_draft_unverified_read"):
                self.current.send("id",self.auth)
        self.current.send_button.dispatch.assert_not_called()
        self.service.ledger.begin.assert_not_called()
        self.h.desktop.press.assert_not_called()

    def test_focus_is_required_after_click(self):
        # 목적/방법: 값이 있어도 컴포저 포커스가 입증되지 않으면 실제 전송은 실행하지 않는다.
        self.row[10] = 1024
        self.h._focus_native_composer.side_effect=NamedChatError("hybrid_composer_unverified")
        with self.assertRaisesRegex(NamedChatError, "current_draft_unverified_focus"):
            self.current.send("id", self.auth)
        self.h.desktop.press.assert_not_called()
        self.service.ledger.begin.assert_not_called()

    def test_public_send_preflight_reports_empty_unknown_and_snapshot_reasons(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from fastapi.testclient import TestClient
        from app import main
        from app.handler.hybrid_room import ComposerProofError
        path="/v1/desktop/chat-send/current-action"
        auth={"Authorization":"Bearer fixture"}
        payload={"action":"send","request_id":"a7ce1884-351b-45ba-a884-d28668e7542f"}
        client=TestClient(main.app)
        cases=[(512,None,"empty"),(0,None,"value_unavailable"),(512|1024,None,"value_unavailable"),
               (1024,ComposerProofError("value_unavailable"),"value_unavailable"),
               (1024,ComposerProofError("edit_missing"),"edit_missing"),
               (1024,ComposerProofError("edit_ambiguous"),"edit_ambiguous"),
               (1024,NamedChatError("hybrid_composer_unverified"),"snapshot")]
        with patch.object(main,"authorize_viewer_session"),patch.object(main,"_current_chat",self.current):
            for flags,error,reason in cases:
                with self.subTest(reason=reason,flags=flags):
                    self.row[10]=flags
                    self.h._snapshot_native_composer.side_effect=error
                    logs=StringIO()
                    with redirect_stdout(logs):
                        result=client.post(path,json=payload,headers=auth)
                    self.assertEqual(result.status_code,409)
                    self.assertEqual(result.headers["cache-control"],"no-store")
                    self.assertEqual(result.json(),{"detail":{"code":"current_draft_unverified_"+reason}})
                    self.assertIn("KAKAO_CURRENT_SEND draft_blocked "+reason,logs.getvalue())
                    self.assertNotIn(self.focus.title,logs.getvalue())
                    self.assertNotIn(auth["Authorization"],logs.getvalue())
        self.h._focus_native_composer.assert_not_called()
        self.h.verify_accessibility.assert_not_called()
        self.h.paste_accessibility.assert_not_called()
        self.current.send_button.plan.assert_not_called()
        self.current.send_button.dispatch.assert_not_called()
        self.service.ledger.begin.assert_not_called()

    def test_send_preflight_distinguishes_exact_recheck_target_and_invalid_body(self):
        cases=[("",None,True,"empty"),(" ",None,True,"invalid_text"),
               ("synthetic",NamedChatError("strict_uia_draft_unverified"),True,"exact"),
               ("synthetic",None,False,"target_changed")]
        for body,error,same,reason in cases:
            with self.subTest(reason=reason):
                self.h.verify_accessibility.side_effect=error
                self.h._same_native_composer.return_value=same
                with patch("app.handler.current_chat.read_focused_draft",return_value=body), \
                     self.assertRaises(NamedChatError) as caught:
                    self.current.send("fixture",self.auth)
                self.assertEqual(caught.exception.code,"current_draft_unverified_"+reason)
        self.current.send_button.plan.assert_not_called()
        self.current.send_button.dispatch.assert_not_called()
        self.service.ledger.begin.assert_not_called()

    def test_send_preflight_proof_expiry_viewer_and_mismatch_stop_at_distinct_stages(self):
        from dataclasses import replace
        self.current.draft("합성 예상 원문",self.auth,viewer="fixture")
        proof=self.current._drafts[self.focus]
        with patch("app.handler.current_chat.read_focused_draft",return_value="다른 합성 원문") as read:
            with self.assertRaises(NamedChatError) as caught:
                self.current.send("id1",self.auth,viewer="other")
            self.assertEqual(caught.exception.code,"current_draft_unverified_viewer_changed")
            self.current._drafts[self.focus]=replace(proof,expires=0)
            with self.assertRaises(NamedChatError) as caught:
                self.current.send("id2",self.auth,viewer="fixture")
            self.assertEqual(caught.exception.code,"current_draft_unverified_expired")
            read.assert_not_called()
            self.h._snapshot_native_composer.assert_not_called()
            self.current._drafts[self.focus]=proof
            with self.assertRaises(NamedChatError) as caught:
                self.current.send("id3",self.auth,viewer="fixture")
            self.assertEqual(caught.exception.code,"current_draft_unverified_mismatch")
            read.assert_called_once()
        self.current.send_button.plan.assert_not_called()
        self.current.send_button.dispatch.assert_not_called()
        self.service.ledger.begin.assert_not_called()

    def test_public_draft_then_send_requires_exact_native_value_and_never_pastes_on_send(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from fastapi.testclient import TestClient
        from app import main
        path="/v1/desktop/chat-send/current-action"
        auth={"Authorization":"Bearer fixture"}
        request={"action":"send","request_id":"a7ce1884-351b-45ba-a884-d28668e7542f"}
        text="합성 전용 비공개 문구"
        logs=StringIO()
        with patch.object(main,"authorize_viewer_session"),patch.object(main,"_current_chat",self.current), \
             patch("app.handler.current_chat.read_focused_draft",return_value=text),redirect_stdout(logs):
            client=TestClient(main.app)
            invalid=client.post(path,json={**request,"text":text},headers=auth)
            self.assertEqual(invalid.status_code,422)
            self.h.paste_accessibility.assert_not_called()
            self.current.send_button.dispatch.assert_not_called()
            draft=client.post(path,json={"action":"draft","text":text},headers=auth)
            self.assertEqual(draft.json(),{"state":"draft_verified"})
            self.h.paste_accessibility.assert_called_once()
            self.current.send_button.dispatch.assert_not_called()
            sent=client.post(path,json=request,headers=auth)
            self.assertEqual(sent.json(),{"state":"dispatched_unconfirmed","delivery_verified":False})
            self.h.paste_accessibility.assert_called_once()
            self.current.send_button.dispatch.assert_called_once()
        self.assertIn("KAKAO_CURRENT_DRAFT exact_verified",logs.getvalue())
        self.assertIn("KAKAO_CURRENT_SEND draft_snapshot nonempty",logs.getvalue())
        self.assertIn("KAKAO_CURRENT_SEND draft_exact verified",logs.getvalue())
        self.assertNotIn(text,logs.getvalue())
        self.assertNotIn(auth["Authorization"],logs.getvalue())

    def test_draft_does_not_send_or_use_ledger(self):
        # 목적/방법: 초안 버튼만 눌러도 입력을 검증하지만 전송 준비·키 입력은 하지 않는다.
        self.assertEqual(self.current.draft("검사", self.auth), {"state": "draft_verified"})
        self.h.paste_accessibility.assert_called_once_with(self.focus, "검사", authorize=self.auth, allow_native_focus=True)
        self.h.verify_accessibility.assert_called_once()
        self.h.desktop.press.assert_not_called()
        self.service.ledger.begin.assert_not_called()

    def test_open_selected_makes_no_named_search(self):
        # 목적/방법: UIA 선택 항목 동작을 호출하고 같은 Kakao 프로세스에서 새 창이 열린 경우만 성공한다.
        with patch("app.handler.current_chat._run", side_effect=[b"5", b""]) as run, patch(
            "app.handler.current_chat.shell_identity",
            return_value=SimpleNamespace(id=5, pid=20, process_start="start", title="카카오톡"),
        ), patch("app.uia.accessibility_navigation._observe",return_value={}):
            self.assertEqual(self.current.open_selected(self.auth), {"state": "opened","room_kind":"unknown","redraw":self.redraw_receipt})
        self.assertEqual(run.call_args.args[-2:], ("open_selected", "채팅"))
        self.resize.assert_not_called()


    def test_open_named_falls_back_only_when_no_existing_room(self):
        # 이미 열린 방이 없을 때만 검색하며, 정확한 창 검증 후에도 전송은 하지 않는다.
        proof={"search_cleanup_verified":True,"search_verification":"complete"}
        with patch("app.handler.current_chat.open_registered_room", side_effect=RoomTargetError("room_not_found")), \
             patch("app.handler.current_chat.open_verified_named",return_value=(self.focus,proof)) as search:
            self.assertEqual(self.current.open_named("이름🩷", self.auth), {"state": "opened","room_kind":"unknown","redraw":self.redraw_receipt,**proof})
        search.assert_called_once_with(self.h,"이름🩷",self.auth)
        self.h.open_uia.assert_not_called()
        self.resize.assert_not_called()
        self.assertEqual(self.h._guard_room.call_args.args,(self.focus,self.auth))
        self.h.desktop.press.assert_not_called()


    def test_verified_self_search_never_invents_kind_or_permits_conflict(self):
        proof={"search_cleanup_verified":True,"search_verification":"visible_only","self_search_verified":True}
        for kind,source,allowed in (("self","uia_type",True),("unknown","metadata_missing",True),
                                    ("group","uia_member_count",False),("one_to_one","msaa_type",False),
                                    ("unknown","conflict",False),("unknown",None,False)):
            with self.subTest(kind=kind,source=source):
                self.read_kind.return_value=(kind,source)
                with patch("app.handler.current_chat.open_registered_room",side_effect=RoomTargetError("room_not_found")), \
                     patch("app.handler.current_chat.open_verified_named",return_value=(self.focus,proof)) as search:
                    if allowed:
                        result=self.current.open_named(self.focus.title,self.auth)
                        self.assertEqual(result["room_kind"],kind)
                        self.assertEqual(result["room_kind_source"],source)
                        self.assertTrue(result["self_search_verified"])
                    else:
                        with self.assertRaisesRegex(NamedChatError,"current_named_self_kind_unverified"):
                            self.current.open_named(self.focus.title,self.auth)
                    search.assert_called_once()
                self.h.paste_accessibility.assert_not_called();self.h.desktop.press.assert_not_called()

    def test_read_only_room_status_never_opens_or_sends(self):
        from fastapi import HTTPException
        from fastapi.testclient import TestClient
        from app import main
        def auth(token):
            if token != "Bearer fixture":
                raise HTTPException(401)
        client = TestClient(main.app)
        path = "/v1/desktop/chat-send/current-room"
        with patch.object(main,"authorize_viewer_session",side_effect=auth), \
             patch.object(main,"desktop_transaction",return_value=nullcontext()), \
             patch.object(main._current_chat,"focus",return_value=self.focus) as focus, \
             patch.object(main._current_chat,"open_named") as open_room, \
             patch.object(main._current_chat,"send") as send:
            self.assertEqual(client.get(path).status_code,401)
            response = client.get(path,headers={"Authorization":"Bearer fixture"})
            self.assertEqual(response.json(),{"state":"open","room_name":self.focus.title,"room_kind":"unknown"})
            focus.side_effect = NamedChatError("not_a_chat_window")
            self.assertEqual(client.get(path,headers={"Authorization":"Bearer fixture"}).json(),{"state":"none"})
            open_room.assert_not_called()
            send.assert_not_called()


    def test_open_reports_read_only_kind_and_current_status_adds_no_new_probe(self):
        # 목적/방법: 유형은 정확히 열린 같은 창의 조회 결과이고, 열기/상태 조회는 발송하지 않는다.
        self.read_kind.return_value=("group","uia_member_count")
        with patch("app.handler.current_chat.open_registered_room",return_value=self.focus):
            self.assertEqual(self.current.open_named(self.focus.title,self.auth),
                {"state":"opened","room_kind":"group","room_kind_source":"uia_member_count","redraw":self.redraw_receipt})
        self.read_kind.assert_called_once_with(self.focus)
        self.assertEqual(self.current.kind_for(self.focus),
                         {"room_kind":"group","room_kind_source":"uia_member_count"})
        self.assertEqual(self.current.kind_for(Focus(99,99,self.focus.title,20,"start")),
                         {"room_kind":"unknown"})
        self.h.desktop.press.assert_not_called()
        self.h.paste_accessibility.assert_not_called()
        self.current.send_button.dispatch.assert_not_called()

    def test_open_keeps_verified_open_but_discards_kind_if_focus_changes(self):
        # 목적/방법: 분류 중 방이 바뀌면 이전 방의 유형을 잘못 표시하지 않는다.
        self.read_kind.return_value=("one_to_one","uia_type")
        self.h._guard_room.side_effect=[None,NamedChatError("hybrid_window_unverified")]
        with patch("app.handler.current_chat.open_registered_room",return_value=self.focus):
            self.assertEqual(self.current.open_named(self.focus.title,self.auth),
                {"state":"opened","room_kind":"unknown","redraw":self.redraw_receipt})

    def test_kind_probe_parses_only_privacy_safe_explicit_receipts(self):
        # 목적/방법: 숫자 2, 값 없음 또는 개인 텍스트를 1:1로 분류하거나 밖으로 내보내지 않는다.
        from app.handler import current_chat as m
        for receipt,expected in (
            (b"one_to_one uia_type\n",("one_to_one","uia_type")),
            (b"one_to_one msaa_type\r\nroom_kind_meta 8 2 3 0 1 1\r\n",("one_to_one","msaa_type")),
            (b"one_to_one msaa_type\nroom_kind_meta extra data\n",("unknown",None)),
            (b"group uia_type\n",("group","uia_type")),
            (b"group uia_member_count\n",("group","uia_member_count")),
            (b"group msaa_member_count\n",("group","msaa_member_count")),
            (b"self uia_type\n",("self","uia_type")),
            (b"unknown\n",("unknown",None)),(b"2",("unknown",None)),
            (b"unknown metadata_missing\nroom_kind_meta 6 0 0 0 0 0 0 0\n",("unknown","metadata_missing")),
            (b"unknown conflict\nroom_kind_meta 6 2 0 1 1 0 0 0\n",("unknown","conflict")),
            (b"unknown metadata_missing\n",("unknown",None)),
            (b"unknown metadata_missing\nroom_kind_meta 0 0 0 0 0 0 0 0\n",("unknown",None)),
            (b"unknown metadata_missing\nroom_kind_meta untrusted\n",("unknown",None)),
            (b"group title fixture",("unknown",None)),
        ):
            with self.subTest(receipt=receipt),patch.object(m,"_run",return_value=receipt) as run:
                self.assertEqual(_read_room_kind(self.focus),expected)
                run.assert_called_once_with("wine","/opt/kakao/kakao-accessibility.exe",
                    "inspect_room_kind",self.focus.title,timeout=3,expected_xid=self.focus.window)

    def test_strict_current_send_cannot_fall_back_to_untracked_native_input(self):
        # Exact room is still insufficient if the viewer's exact staged draft
        # is missing. No presumed Return is allowed by the strict route.
        self.read_kind.return_value=("one_to_one","uia_type")
        with self.assertRaisesRegex(NamedChatError,"strict_direct_draft_unverified"):
            self.current.send("id",self.auth,viewer="fixture",
                              ticket_binding=(self.focus,b"digest","fingerprint"))
        self.h.desktop.press.assert_not_called()
        self.current.send_button.dispatch.assert_not_called()
        self.service.ledger.begin.assert_not_called()

    def test_strict_current_send_checks_expected_window_before_render_or_dispatch(self):
        from dataclasses import replace
        other=replace(self.focus,window=99,keyboard_window=99)
        with self.assertRaisesRegex(NamedChatError,"strict_direct_room_changed"):
            self.current.send("id",self.auth,viewer="fixture",
                              ticket_binding=(other,b"digest","fingerprint"))
        self.room_render.assert_not_called()
        self.h.desktop.press.assert_not_called()
        self.current.send_button.dispatch.assert_not_called()

    def test_painted_window_is_not_resized_before_send(self):
        # 목적/방법: 이미 그려진 채팅창에서는 크기를 바꾸지 않고 기존 전송 검증을 사용한다.
        self.current.send("id",self.auth)
        self.resize.assert_not_called()
        self.h.desktop.press.assert_not_called()
        self.current.send_button.dispatch.assert_called_once()

    def test_failed_shortcut_blocks_draft_send_and_read_context(self):
        # 목적/방법: 흰 화면에 대한 단축키 복구를 확인하지 못하면 어떠한 입력도 하지 않는다.
        self.room_render.return_value="white_blank"
        self.resize.side_effect=NamedChatError("render_resize_unconfirmed")
        for invoke in (
            lambda:self.current.focus_for_work(self.auth),
        ):
            with self.assertRaisesRegex(NamedChatError,"render_resize_unconfirmed"):
                invoke()
        self.h._snapshot_room.assert_not_called()
        self.h.paste_accessibility.assert_not_called()
        self.service.ledger.begin.assert_not_called()

    def test_open_already_done_not_retried_if_final_resize_fails(self):
        self.redraw_receipt.update(resize_confirmed=False,reason="render_resize_unconfirmed",surface="flat_blue",count=0)
        with patch("app.handler.current_chat.open_registered_room",return_value=self.focus) as opener:
            self.assertEqual(self.current.open_named("정확한 이름",self.auth),{
                "state":"opened_render_unconfirmed","reason":"render_resize_unconfirmed","room_kind":"unknown",
                "redraw":self.redraw_receipt})
        opener.assert_called_once()
        self.redraw.assert_called_once_with(self.h,self.focus,self.auth)
        self.h.open_uia.assert_not_called()
        self.read_kind.assert_not_called()

    def test_room_open_render_recovery_checks_same_window_once(self):
        # 목적/방법: 파란 화면에서 새 말풍선이 확인된 경우에만 실제 렌더 복구를 반환.
        self.redraw_receipt.update(before_surface="flat_blue")
        with patch("app.handler.current_chat.open_registered_room",return_value=self.focus):
            self.assertEqual(self.current.open_named(self.focus.title,self.auth),
                             {"state":"opened","room_kind":"unknown","render_recovered":True,"redraw":self.redraw_receipt})
        self.redraw.assert_called_once_with(self.h,self.focus,self.auth)
        self.resize.assert_not_called()
        self.h.desktop.press.assert_not_called()

    def test_room_open_flat_or_changed_after_recovery_is_not_a_render_success(self):
        # 목적/방법: 실제 치수가 바뀌어도 대화 내용 확인이 실패하면 성공으로 표시하지 않음.
        self.redraw_receipt.update(surface="flat_blue",count=0,reason="flat_blue")
        self.assertEqual(self.current._finish_open(self.focus,self.auth),
                         {"state":"opened_render_unconfirmed","reason":"flat_blue","room_kind":"unknown",
                          "redraw":self.redraw_receipt})
        self.redraw.assert_called_once()
        self.read_kind.assert_not_called()
        self.h.desktop.press.assert_not_called()

    def test_render_unconfirmed_native_display_marker_is_not_opened_or_writable(self):
        self.redraw_receipt.update(surface="no_qualified_shapes",count=0,reason="no_qualified_shapes")
        self.read_kind.return_value=("unknown","metadata_missing")
        for witness in ("readable_native_item","repeated_scoped_parent",None):
            with self.subTest(witness=witness),patch("app.history.visible_bubbles.native_display_evidence",return_value=witness) as proof:
                result=self.current._finish_open(self.focus,self.auth,allow_native_display=True)
                self.assertEqual(result["state"],"opened_render_unconfirmed")
                self.assertEqual(result["room_kind_source"],"metadata_missing")
                self.assertEqual(result.get("native_display_verified",False),witness is not None)
                self.assertEqual(self.current.kind_for(self.focus),{"room_kind":"unknown"})
                proof.assert_called_once()
                self.current.send_button.dispatch.assert_not_called()
        # An ordinary developer/action open still requires actual paint.
        with patch("app.history.visible_bubbles.native_display_evidence") as proof:
            result=self.current._finish_open(self.focus,self.auth)
        proof.assert_not_called()
        self.assertNotIn("native_display_verified",result)
        self.assertEqual(result["state"],"opened_render_unconfirmed")

    def test_room_open_never_resizes_unverified_window(self):
        self.h._guard_room.side_effect=NamedChatError("hybrid_window_unverified")
        with self.assertRaisesRegex(NamedChatError,"hybrid_window_unverified"):
            self.current._finish_open(self.focus,self.auth)
        self.redraw.assert_not_called()
        self.resize.assert_not_called()
        self.read_kind.assert_not_called()
        self.h.desktop.press.assert_not_called()

    def test_uncertain_web_paste_never_becomes_a_manual_draft(self):
        # 목적/방법: 붙여넣기는 끝났지만 확인에 실패한 상황. UIA가 값 있음
        # 을 보고해도 동일 방의 발송 요청을 기존 수동초안 경로로 보내지 않는다.
        self.h.verify_accessibility.side_effect=NamedChatError("hybrid_draft_unverified")
        with self.assertRaisesRegex(NamedChatError,"hybrid_draft_unverified"):
            self.current.draft("합성 초안",self.auth,viewer="A")
        with self.assertRaisesRegex(NamedChatError,"current_draft_unverified"):
            self.current.send("새 ID",self.auth,viewer="A")
        self.h.paste_accessibility.assert_called_once()
        self.h._snapshot_room.assert_not_called()
        self.h.desktop.press.assert_not_called()
        self.service.ledger.begin.assert_not_called()

    def test_native_web_draft_is_same_viewer_same_exact_text_and_one_use(self):
        # 목적/방법: 네이티브 창이 같은 것으로 확인되어도 다른 웹 인증/문구는
        # 차단하고, 동일한 문구만 한 번 전송하되 배달 결과는 확인하지 않는다.
        self.current.draft("합성 초안",self.auth,viewer="A")
        with patch("app.handler.current_chat.read_focused_draft",return_value="다른 문구") as read:
            with self.assertRaisesRegex(NamedChatError,"current_draft_unverified"):
                self.current.send("id1",self.auth,viewer="B")
            read.assert_not_called()
            with self.assertRaisesRegex(NamedChatError,"current_draft_unverified"):
                self.current.send("id2",self.auth,viewer="A")
            self.h.desktop.press.assert_not_called()
            self.service.ledger.begin.assert_not_called()
            read.return_value="합성 초안"
            self.assertEqual(self.current.send("id3",self.auth,viewer="A"),{
                "state":"dispatched_unconfirmed","delivery_verified":False})
            with self.assertRaisesRegex(NamedChatError,"current_draft_unverified"):
                self.current.send("id4",self.auth,viewer="A")
        self.h.desktop.press.assert_not_called()
        self.current.send_button.dispatch.assert_called_once()
        self.h.paste_accessibility.assert_called_once()


    def test_native_focus_approved_instead_of_unowned_pointer_for_bound_web_draft(self):
        # 목적/방법: 교차 검증된 Edit 직접 포커스는 실제 커서 없이도 확인할
        # 수 있다. 원문 일치, 동일 세션, 재확인 후 전송 버튼만 한 번 허용.
        self.current.draft("합성 초안",self.auth,viewer="A")
        self.h._click_composer.return_value="uia_focus"
        self.row[10]=48|1024|16384  # exact native value, not merely a digest.
        with patch("app.handler.current_chat.read_focused_draft",return_value="합성 초안"):
            self.assertEqual(self.current.send("id",self.auth,viewer="A"),{
                "state":"dispatched_unconfirmed","delivery_verified":False})
        self.h._focus_native_composer.assert_called_once()
        self.h._native_composer_focus.assert_called_once()
        self.h._guard_composer_pointer.assert_not_called()
        self.h.desktop.press.assert_not_called()
        self.current.send_button.dispatch.assert_called_once()

    def test_focus_lost_between_recheck_and_dispatch_never_sends(self):
        # 목적/방법: 복사 후 마지막 네이티브 포커스 확인을 실패시킨다.
        # 발송 결과를 확인불가로 남기고 새 ID에도 발송하지 않는다.
        self.current.draft("합성 초안",self.auth,viewer="A")
        self.h._click_composer.return_value="uia_focus"
        self.current.send_button.dispatch.side_effect=NamedChatError("current_send_button_unverified")
        with patch("app.handler.current_chat.read_focused_draft",return_value="합성 초안"):
            self.assertEqual(self.current.send("id1",self.auth,viewer="A"),{
                "state":"dispatch_unknown","delivery_verified":False})
            with self.assertRaisesRegex(NamedChatError,"current_draft_unverified"):
                self.current.send("id2",self.auth,viewer="A")
        self.h.desktop.press.assert_not_called()


    def test_app_send_staged_exact_anchor(self):
        from app.handler.visual_composer import _digest
        self.current.draft("synthetic",self.auth,viewer="app-owner",expected_focus=self.focus)
        before=self._parent_result("different prior")
        after={**before,"items":[*before["items"],
               {"direction":"outgoing","source":"uia","status":"read","text":"synthetic"}]}
        self.parent_read.side_effect=[before,after]
        result=self.current.send("app-id",self.auth,viewer="app-owner",app_binding=(self.focus,_digest("synthetic")))
        self.assertEqual(result["state"],"outgoing_bubble_verified")
        self.current.send_button.dispatch.assert_called_once()
        self.service.ledger.change.assert_any_call("app-id","dispatched_unconfirmed","outgoing_bubble_verified")
        self.assertEqual(self.parent_read.call_count,2)


    def test_app_send_no_bound_proof(self):
        from app.handler.visual_composer import _digest
        with self.assertRaisesRegex(NamedChatError,"app_draft_binding_unverified"):
            self.current.send("app-id",self.auth,viewer="app-owner",app_binding=(self.focus,_digest("synthetic")))
        self.current.send_button.dispatch.assert_not_called()
        self.current.draft("synthetic",self.auth,viewer="app-owner",expected_focus=self.focus)
        with self.assertRaisesRegex(NamedChatError,"app_draft_binding_unverified"):
            self.current.send("app-other",self.auth,viewer="app-owner",app_binding=(self.focus,_digest("wrong")))
        self.current.send_button.dispatch.assert_not_called()


    def test_app_send_unknown_tail_no_retry(self):
        from app.handler.visual_composer import _digest
        self.current.draft("synthetic",self.auth,viewer="app-owner",expected_focus=self.focus)
        self.parent_read.side_effect=[self._parent_result("different prior"),self._parent_result("synthetic")]
        result=self.current.send("app-id",self.auth,viewer="app-owner",app_binding=(self.focus,_digest("synthetic")))
        self.assertEqual(result["state"],"dispatched_unconfirmed")
        self.current.send_button.dispatch.assert_called_once()


    def test_app_later_read_only_reconcile_requires_same_owner_and_anchor(self):
        from app.handler.visual_composer import _digest
        self.current.draft("synthetic",self.auth,viewer="app-owner",expected_focus=self.focus)
        before=self._parent_result("different prior")
        after={**before,"items":[*before["items"],
               {"direction":"outgoing","source":"uia","status":"read","text":"synthetic"}]}
        self.parent_read.side_effect=[before,None,after]
        self.assertEqual(self.current.send("app-id",self.auth,viewer="app-owner",
            app_binding=(self.focus,_digest("synthetic")))["state"],"dispatched_unconfirmed")
        self.service.ledger.read.return_value=("fingerprint","dispatched_unconfirmed")
        self.assertEqual(self.current.reconcile_app("app-id",self.auth,viewer="other"),"dispatched_unconfirmed")
        self.assertEqual(self.parent_read.call_count,2)
        self.assertEqual(self.current.reconcile_app("app-id",self.auth,viewer="app-owner"),"outgoing_bubble_verified")
        self.current.send_button.dispatch.assert_called_once()
        self.service.ledger.change.assert_any_call("app-id","dispatched_unconfirmed","outgoing_bubble_verified")
