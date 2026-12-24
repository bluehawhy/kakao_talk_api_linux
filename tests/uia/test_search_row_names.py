"""Private Name comparison; synthetic labels only, no actual account data."""
import unittest
from unittest.mock import patch
from app.uia.search_row_names import classify_name, result_name_states


class SearchRowNameTests(unittest.TestCase):
    def test_complete_composite_and_exact_plain_title(self):
        for observed in ("합성(친구)", "합성(친구), 합성 내용, 오전 6:56",
                         "합성(친구), 합성 내용, 오후 12:05",
                         "합성(친구), 합성 내용, 23:59"):
            with self.subTest(observed=observed):
                self.assertEqual(classify_name(observed,"합성(친구)"),"exact")

    def test_participant_preview_and_similar_title_are_not_exact(self):
        for observed in ("다른 단체방, 합성(친구) 대화, 오전 6:56",
                         "다른 방, 합성(친구), 오전 6:56",
                         "합성(친구)2, 합성 내용, 오전 6:56",
                         "합성(친구)🩷, 합성 내용, 오전 6:56"):
            with self.subTest(observed=observed):
                self.assertEqual(classify_name(observed,"합성(친구)"),"different")

    def test_composite_boundary_and_count_ambiguity_not_guessed(self):
        for observed in ("합성(친구), 다른 참가자, 합성 내용, 오전 6:56",
                         "합성(친구), 합성, 내용, 오전 6:56",
                         "합성(친구), 내용",
                         "합성(친구), 내용, 오전 25:99",
                         "합성(친구) 3, 내용, 오후 3:30",
                         "합성(친구) 3"):
            with self.subTest(observed=observed):
                self.assertEqual(classify_name(observed,"합성(친구)"),"unknown")
        self.assertEqual(classify_name("합성, 친구, 내용, 오전 6:56","합성, 친구"),"unknown")

    def test_self_badge_is_not_inferred_or_emoji_removed(self):
        self.assertEqual(classify_name("나 합성, 내용, 오전 6:56","합성",self_badge=True),"exact")
        self.assertEqual(classify_name("나 합성, 내용, 오전 6:56","합성"),"different")
        self.assertEqual(classify_name("합성🩷, 내용, 오전 6:56","합성"),"different")

    def test_self_provider_name_requires_configured_self_or_badge(self):
        with patch.dict("os.environ",{"KAKAO_WEB_AUTO_SELF_CHAT_NAME":"ㅁㅅㅋㅋ"}):
            self.assertEqual(classify_name("나와의 채팅, ㅁㅅㅋㅋ","ㅁㅅㅋㅋ"),"exact")
            self.assertEqual(classify_name("나와의 채팅, 다른이름","다른이름"),"unknown")
            self.assertEqual(classify_name("나와의 채팅, ㅁㅅㅋㅋ","다른이름"),"different")
            self.assertEqual(classify_name("나와의 채팅, ㅁㅅㅋㅋ, 오전 8:03","ㅁㅅㅋㅋ"),"different")
            self.assertEqual(classify_name("나와의 채팅, ㅁㅅㅋㅋ, 합성 미리보기, 오전 8:03","ㅁㅅㅋㅋ"),"exact")
            self.assertEqual(classify_name("나와의 채팅, ㅁㅅㅋㅋ, 합성 미리보기, 오전 8:03","다른이름"),"different")
            self.assertEqual(classify_name("나와의 채팅, 다른이름, ㅁㅅㅋㅋ, 오전 8:03","다른이름"),"unknown")
            self.assertEqual(classify_name("나와의 채팅, ㅁㅅㅋㅋ, 내용, 쉼표, 오전 8:03","ㅁㅅㅋㅋ"),"unknown")
            self.assertEqual(classify_name("나와의 채팅, ㅁㅅㅋㅋ, 내용, 오전 25:03","ㅁㅅㅋㅋ"),"unknown")
            self.assertEqual(classify_name("일반방, ㅁㅅㅋㅋ, 내용, 오전 8:03","ㅁㅅㅋㅋ"),"unknown")

    def test_multiline_preview_not_title_and_exact_zwj_emoji(self):
        self.assertEqual(classify_name("합성, 첫째 줄\n둘째 줄, 오전 8:03","합성"),"exact")
        self.assertEqual(classify_name("다른방, 합성\n둘째 줄, 오전 8:03","합성"),"different")
        self.assertEqual(classify_name("합성\n다른제목, 미리보기, 오전 8:03","합성"),"unknown")
        self.assertEqual(classify_name("합성, 줄1\n줄2, 쉼표, 오전 8:03","합성"),"unknown")
        family="합성👩\u200d👧"
        self.assertEqual(classify_name(family,family),"exact")
        self.assertEqual(classify_name(family+", 줄1\n줄2, 오전 8:03",family),"exact")
        self.assertEqual(classify_name("합성👩👧",family),"different")
        self.assertEqual(classify_name(family,"합성"),"different")

    def test_geometry_mapping_does_not_require_read_only_row_ownership(self):
        row=[20,82,114,304,70,50007,0,1,5,0,8192]
        moved_id=[35,*row[1:]]
        result=result_name_states([row],[moved_id],[
            {"id":35,"status":"read","source":"uia_current_name","name":"합성, 내용, 오전 6:56"}],
            "합성")
        self.assertEqual(result,{tuple(row[1:6]):"exact"})
        unread=result_name_states([row],[moved_id],[{"id":35,"status":"blocked_scope","name":None}],"합성")
        self.assertEqual(unread,{tuple(row[1:6]):"unknown"})
        moved_id[2]+=1
        self.assertIsNone(result_name_states([row],[moved_id],[],"합성"))

    def test_duplicate_geometries_or_duplicate_observation_ids_refuse(self):
        row=[20,82,114,304,70,50007,1,1,5,0,8192]
        copy=[21,*row[1:]]
        self.assertIsNone(result_name_states([row,copy],[row,copy],[],"합성"))
        self.assertIsNone(result_name_states([row],[row],[{"id":20},{"id":20}],"합성"))
