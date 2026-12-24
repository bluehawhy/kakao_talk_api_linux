"""Private Name comparison; synthetic labels only, no actual account data."""
import unittest
from unittest.mock import patch
from app.uia.search_row_names import _unresolved_shape, classify_name, result_name_states


class SearchRowNameTests(unittest.TestCase):
    def test_complete_composite_and_exact_plain_title(self):
        for observed in ("합성(친구)", "합성(친구), 합성 내용, 오전 6:56",
                         "합성(친구), 합성 내용, 오후 12:05",
                         "합성(친구), 합성 내용, 23:59",
                         "합성(친구), 합성 내용, 12. 21.",
                         "합성(친구), 합성 내용, 26. 12. 21.",
                         "합성(친구), 합성 내용, 2026. 12. 21.",
                         "합성(친구), 합성 내용, 2. 29."):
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
                         "합성(친구), 내용, 13. 1.",
                         "합성(친구), 내용, 2025. 2. 29.",
                         "합성(친구), 내용, 2026. 4. 31.",
                         "합성(친구), 내용, 12. 21",
                         "합성(친구), 참가자, 내용, 12. 21.",
                         "합성(친구) 3, 내용, 오후 3:30",
                         "합성(친구) 3"):
            with self.subTest(observed=observed):
                self.assertEqual(classify_name(observed,"합성(친구)"),"unknown")
        self.assertEqual(classify_name("합성, 친구, 내용, 오전 6:56","합성, 친구"),"unknown")

    def test_observed_group_participant_badge_and_short_year(self):
        name="합성 단체"
        for text in (f"{name}, 3명, 미리보기, 오전 6:56",
                     f"{name}, 123명, 미리보기, 26. 12. 21.",
                     f"{name}, 2명, 줄1\n줄2, 24. 02. 29."):
            self.assertEqual(classify_name(text,name),"exact")
            self.assertEqual(classify_name(text,"다른 방"),"different")
        for text in (f"{name}, 0명, 미리보기, 오전 6:56",
                     f"{name}, 02명, 미리보기, 오전 6:56",
                     f"{name}, 2 명, 미리보기, 오전 6:56",
                     f"{name}, 2명, 미리보기, 25. 02. 29.",
                     f"{name}, 다른 친구, 미리보기, 오전 6:56",
                     f"{name}, 3명, 미리보기, 추가 내용, 오전 6:56",
                     f"{name}, 3명, , 오전 6:56"):
            self.assertEqual(classify_name(text,name),"unknown")
        self.assertEqual(classify_name("합성, 다른 친구, 3명, 미리보기, 오전 6:56","합성"),"unknown")

    def test_observed_unread_metadata_is_exact_and_not_group_title_guess(self):
        name="합성 가족"
        self.assertEqual(classify_name(f"{name}, 새로운 메시지 1개, 미리보기, 오후 8:30",name),"exact")
        self.assertEqual(classify_name(f"{name}, 새로운 메시지 15개, 미리보기, 26. 12. 21.","다른 방"),"different")
        for badge in ("새로운 메시지 0개","새로운 메시지 01개","새로운 메시지 2 개","새로운 메시지 2개 추가","새로운 메시지 두개"):
            self.assertEqual(classify_name(f"{name}, {badge}, 미리보기, 오후 8:30",name),"unknown")
        for text in (f"{name}, 새로운 메시지 1개, 미리보기, 오전 25:30",
                     f"{name}, 새로운 메시지 1개, 미리보기, 다른 내용, 오후 8:30",
                     f"{name}, 새로운 메시지 1개, , 오후 8:30",
                     f"{name}, 다른 사람, 미리보기, 3명"):
            self.assertEqual(classify_name(text,name),"unknown")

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
            self.assertEqual(classify_name("나와의 채팅, ㅁㅅㅋㅋ, 내용, 쉼표, 오전 8:03","ㅁㅅㅋㅋ"),"exact")
            self.assertEqual(classify_name("나와의 채팅, ㅁㅅㅋㅋ, 내용, 쉼표, 12. 21.","ㅁㅅㅋㅋ"),"exact")
            self.assertEqual(classify_name("나와의 채팅, ㅁㅅㅋㅋ, 내용, 2026. 12. 21.","다른이름"),"different")
            self.assertEqual(classify_name("나와의 채팅, ㅁㅅㅋㅋ, 내용, 26. 12. 21.","ㅁㅅㅋㅋ"),"exact")
            self.assertEqual(classify_name("나와의 채팅, ㅁㅅㅋㅋ, 내용, 25. 02. 29.","ㅁㅅㅋㅋ"),"unknown")
            self.assertEqual(classify_name("나와의 채팅, ㅁㅅㅋㅋ, 내용, 2025. 2. 29.","ㅁㅅㅋㅋ"),"unknown")
            self.assertEqual(classify_name("나와의 채팅, 다른이름, 내용, 쉼표, 12. 21.","다른이름",self_badge=True),"unknown")
            self.assertEqual(classify_name("나와의 채팅, ㅁㅅㅋㅋ, , 12. 21.","ㅁㅅㅋㅋ"),"unknown")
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

    def test_unresolved_shape_reports_only_fixed_structural_categories(self):
        self.assertEqual(_unresolved_shape("합성, 다른 참가자, 내용, 오전 8:03","합성"),
                         "exact_first_field_fields4_time")
        self.assertEqual(_unresolved_shape("나와의 채팅, 합성, 내용, 어제","합성"),
                         "self_reserved_fields4_other_tail")
        self.assertEqual(_unresolved_shape("합성, 참가자, 내용, 2026. 12. 21.","합성"),
                         "exact_first_field_fields4_date")
        self.assertEqual(_unresolved_shape("다른방, 내용, 어제","합성"),
                         "other_first_field_fields3_other_tail")
        self.assertEqual(_unresolved_shape("합성, 내용, "+", ".join(["다른"]*12),"합성"),
                         "exact_first_field_fields7_other_tail")

    def test_duplicate_geometries_or_duplicate_observation_ids_refuse(self):
        row=[20,82,114,304,70,50007,1,1,5,0,8192]
        copy=[21,*row[1:]]
        self.assertIsNone(result_name_states([row,copy],[row,copy],[],"합성"))
        self.assertIsNone(result_name_states([row],[row],[{"id":20},{"id":20}],"합성"))

    def test_group_prefix_ambiguity_requires_distinct_complete_title_evidence(self):
        rows=[[20+i,82,114+70*i,304,70,50007,0,1,0,0,0] for i in range(4)]
        names=[{"id":20+i,"status":"read","source":"uia_current_name","name":value}
               for i,value in enumerate(("합성, 다른 참가자, 미리보기, 오전 6:56",
                                         "합성, 다른 참가자, 미리보기, 알림",
                                         "합성, 자매, 친구, 미리보기, 2026. 12. 21.",
                                         "합성, 자매, 친구, 형제, 미리보기, 2026. 12. 21."))]
        self.assertEqual(tuple(result_name_states(rows,rows,names,"합성").values()),("unknown",)*4)
        result=result_name_states(rows,rows,names,"합성",title_labels=[[20,1],[21,2],[22,2],[23,2]])
        self.assertEqual(tuple(result.values()),("exact","different","different","different"))
        unresolved=result_name_states(rows,rows,names,"합성",title_labels=[[20,1],[21,0],[22,2],[23,3]])
        self.assertEqual(tuple(unresolved.values()),("exact","unknown","different","unknown"))
        self.assertIsNone(result_name_states(rows,rows,names,"합성",title_labels=[[20,1],[20,2]]))

    def test_title_evidence_can_read_empty_name_but_not_override_conflicting_raw_title(self):
        row=[20,82,114,304,70,50007,0,1,0,0,0]
        raw=[{"id":20,"status":"empty","source":"uia_current_name","name":""}]
        self.assertEqual(result_name_states([row],[row],raw,"합성",title_labels=[[20,1]])[tuple(row[1:6])],"exact")
        raw[0].update(status="read",name="다른 방")
        self.assertEqual(result_name_states([row],[row],raw,"합성",title_labels=[[20,1]])[tuple(row[1:6])],"unknown")
        raw[0]["name"]="합성"
        self.assertEqual(result_name_states([row],[row],raw,"합성",title_labels=[[20,3]])[tuple(row[1:6])],"unknown")


    def test_unresolved_composite_flags_are_readable_and_non_conflicting(self):
        row=[20,82,114,304,70,50007,0,1,0,0,0]
        key=tuple(row[1:6])
        for text,status,label,source,expected in [
            ("합성, 다른 참가자, 미리보기, 26. 12. 21.","read",0,"uia_current_name",{key}),
            ("합성, 다른 참가자, 미리보기, 오전 9:10","read",3,"uia_current_name",set()),
            ("합성, 다른 참가자, 미리보기, 오전 9:10","read",0,"unrecognized",set()),
            ("","empty",0,"uia_current_name",set()),
            ("합성, 다른 참가자, 미리보기, 미확인","read",0,"uia_current_name",set()),
            ("합성, 다른 참가자, 미리보기, 3명","read",0,"uia_current_name",{key}),
            ("합성, 다른 참가자, 미리보기, 03명","read",0,"uia_current_name",set()),
            ("합성, 다른 참가자, 미리보기, 추가, 3명","read",0,"uia_current_name",set())]:
            unknown=set()
            states=result_name_states([row],[row],[{"id":20,"status":status,"source":source,"name":text}],
                        "합성",title_labels=[[20,label]],unresolved_composites=unknown)
            self.assertEqual(states[key],"unknown")
            self.assertEqual(unknown,expected)
