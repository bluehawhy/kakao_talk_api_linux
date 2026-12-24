from contextlib import nullcontext
from unittest import TestCase
from unittest.mock import Mock, patch

from app.handler import hybrid_room as h
from app.handler.closed_room_target import Shell
from app.handler.internal_draft import Focus
from app.handler.named_chat import NamedChatError
from app.handler.open_review import OpenReview
from app.handler.room_title import emoji_review_query,emoji_review_title_matches

from .test_open_review import snapshot


class EmojiOpenReviewTests(TestCase):
    def setUp(self):
        self.auth=Mock()
        self.current=Mock()
        self.hybrid=self.current.hybrid
        self.review=OpenReview(self.current)
        self.shell=Shell(1,2,"birth","카카오톡",1280,800)
        self.name="합성(이름)🩷"
        self.data=snapshot()
        self.data["rows"]=self.data["rows"][:-1]
        self.hybrid.prepare_search.return_value=(self.shell,self.data,True)
        self.hybrid._observe.return_value=self.data
        self.focus=Focus(4,4,"합성(이름)□",2,"birth")
        self.hybrid.select_open_for_emoji_review.return_value=self.focus
        self.current._finish_open.return_value={"state":"opened","room_kind":"unknown"}
        self.enterContext(patch("app.handler.open_review.desktop_transaction",return_value=nullcontext()))

    def start(self,*,relax=True):
        return self.review.start("fixture",self.name,self.auth,ignore_emoji=relax)

    def confirm(self,token,*,relax=True):
        return self.review.open("fixture",token,self.name,0,True,True,self.auth,ignore_emoji=relax)

    def test_preserves_every_literal_character_and_only_known_replacement_position(self):
        # 목적/방법: 하트·이모지 차이만 허용하며 모든 글자, 괄호, 공백과 다른 방 제목을 구분한다.
        for title in ("합성(이름)","합성(이름)❤️","합성(이름)□","합성(이름)\uFFFD"):
            self.assertTrue(emoji_review_title_matches(self.name,title),title)
        for title in ("합성(다른이름)","합성 이름","합성 (이름)","합성(이름)!", "합성(이름)★",
                      "합성□(이름)","합성(이름)□□","합성(이름) 3","합성(이름) □"):
            self.assertFalse(emoji_review_title_matches(self.name,title),title)
        self.assertFalse(emoji_review_title_matches("합성(이름)","합성(이름)□"))
        self.assertTrue(emoji_review_title_matches("합성(이름)","합성(이름)🩷"))
        self.assertEqual(emoji_review_query("합성👩‍👩‍👧(이름)"),"합성(이름)")
        self.assertIsNone(emoji_review_query("🩷"))
        self.assertIsNone(emoji_review_query("합성(이름)□"))
        self.assertIsNone(emoji_review_query("합성\n(이름)"))

    def test_open_review_searches_literal_name_and_verifies_fresh_native_title(self):
        # 목적/방법: 검색은 문자로 하고, 실제 이름이 확인되는 열기 경로만 실행한다.
        offered=self.start()
        self.assertEqual(offered["query_name"],"합성(이름)")
        self.assertTrue(offered["ignore_emoji"])
        self.assertEqual(self.hybrid.prepare_search.call_args.args,("합성(이름)",))
        self.assertEqual(self.confirm(offered["ticket"]),
                         {"state":"opened","room_kind":"unknown","ignore_emoji":True})
        self.hybrid._observe.assert_called_once_with(self.auth,"합성(이름)")
        self.hybrid.select_open_for_emoji_review.assert_called_once()
        self.hybrid.select_open.assert_not_called()
        self.current.send.assert_not_called()
        self.current.draft.assert_not_called()

    def test_relaxed_ticket_not_reusable_in_strict_mode_or_with_multiple_candidates(self):
        # 목적/방법: 검토에 다른 옵션을 끼워 넣거나 결과가 여러 개면 아예 열지 않는다.
        with self.assertRaisesRegex(NamedChatError,"open_review_confirmation_required"):
            self.confirm(self.start()["ticket"],relax=False)
        self.hybrid.prepare_search.return_value=(self.shell,snapshot(),True)
        with self.assertRaisesRegex(NamedChatError,"open_review_emoji_ambiguous"):
            self.start()
        self.hybrid.select_open_for_emoji_review.assert_not_called()
        self.hybrid.select_open.assert_not_called()

    def test_open_review_cannot_report_wrong_non_emoji_native_title(self):
        # 목적/방법: 후보의 실제 네이티브 창이 다른 문자로 열렸다는 응답은 실패만 반환한다.
        self.hybrid.select_open_for_emoji_review.return_value=Focus(4,4,"다른 단체방🩷",2,"birth")
        with self.assertRaisesRegex(NamedChatError,"open_review_title_unverified"):
            self.confirm(self.start()["ticket"])
        self.current._finish_open.assert_not_called()

    def test_exact_review_does_not_change_to_relaxed_matching(self):
        # 목적/방법: 기존 기본 검토는 실제 창 제목 이모지까지 같아야 한다.
        self.hybrid.select_open.return_value=self.focus
        with self.assertRaisesRegex(NamedChatError,"open_review_title_unverified"):
            self.confirm(self.start(relax=False)["ticket"],relax=False)
        self.assertEqual(self.hybrid.prepare_search.call_args.args,(self.name,))
        self.hybrid.select_open_for_emoji_review.assert_not_called()

    def test_real_selector_requires_single_candidate_and_native_owner(self):
        # 목적/방법: 브리지 바로 아래에서도 단일 행·실제 Kakao 프로세스·문자 제목을 재검증한다.
        nav=h.HybridRoom(desktop=Mock(),native=Mock())
        row=self.data["rows"][-1]
        for focus in (Focus(5,5,"다른 단체방",2,"birth"),
                      Focus(5,5,self.name,99,"birth"),self.focus):
            with self.subTest(focus=focus),patch.object(h,"result_rows",return_value=[row]), \
                 patch.object(h,"current_focus",return_value=focus),patch.object(nav,"_click_verified_result") as click, \
                 patch.object(nav,"_guard_room") as guard:
                if focus==self.focus:
                    self.assertEqual(nav.select_open_for_emoji_review(self.shell,self.data,row,self.name,authorize=self.auth),self.focus)
                    guard.assert_called_once_with(self.focus,self.auth)
                else:
                    with self.assertRaisesRegex(NamedChatError,"open_review_title_unverified"):
                        nav.select_open_for_emoji_review(self.shell,self.data,row,self.name,authorize=self.auth)
                    guard.assert_not_called()
                click.assert_called_once()

    def test_live_api_shape_accepts_emoji_option_only_on_open_review(self):
        # 목적/방법: 실제 FastAPI 경로에 옵션을 보내며, 기본 전송 요청은 여전히 이 필드를 거부한다.
        from fastapi.testclient import TestClient
        from app import main
        client=TestClient(main.app)
        path="/v1/desktop/chat-send/open-review"
        auth={"Authorization":"Bearer fixture"}
        with patch.object(main,"authorize_viewer_session"),patch.object(main,"_open_review",self.review):
            result=client.post(path+"/start",json={"name":self.name,"ignore_emoji":True},headers=auth)
            self.assertEqual(result.status_code,200)
            ticket=result.json()["ticket"]
            opened=client.post(path+"/confirm",json={"name":self.name,"ignore_emoji":True,
                "ticket":ticket,"index":0,"confirmed":True,"query_confirmed":True},headers=auth)
            self.assertEqual(opened.json()["ignore_emoji"],True)
            rejected=client.post("/v1/desktop/chat-send/current-action",headers=auth,
                json={"action":"send","request_id":"8f2e5126-0a0d-4d55-9ca9-ce082d971388","ignore_emoji":True})
            self.assertEqual(rejected.status_code,422)
