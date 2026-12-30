"""Private Name comparison; synthetic labels only, no actual account data."""
import unittest
from unittest.mock import patch
from app.uia.search_row_names import _unresolved_shape, classify_name, list_room_title, result_name_states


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

    def test_counted_generated_group_title_preserves_entire_literal_name(self):
        # Synthetic reproduction of the verified live grammar; no chats.
        title="친구A, 친구B, 친구C"
        label=title+", 4명, 합성 미리보기, 오전 6:56"
        self.assertEqual(list_room_title(label),title)
        self.assertEqual(classify_name(label,title),"exact")
        self.assertEqual(classify_name(label,"친구A"),"unknown")
        self.assertEqual(classify_name(label,"친구A, 친구B"),"unknown")
        self.assertEqual(classify_name(label,"친구A, 친구D, 친구C"),"different")
        self.assertEqual(classify_name("다른방, 합성 내용, 어제",title),"different")
        self.assertEqual(classify_name("다른방",title),"different")
        self.assertEqual(classify_name("친구A, 내용, 어제",title),"unknown")

    def test_count_boundary_not_inferred_from_invalid_or_ambiguous_fields(self):
        for label in ("A, B, C, 5명, preview", "A, B, 3명, 4명, preview",
                      "A, B, C, 4명, preview, 4명", "A, B, C, 2명, preview",
                      "A, B, C, 4명, A", "A, B, C, 4명"):
            if label in ("A, B, C, 4명, A","A, B, C, 4명"):
                # A count-only label can name the room but cannot supply
                # a separate conversation preview/rebinding proof.
                self.assertEqual(list_room_title(label),"A, B, C")
                continue
            with self.subTest(label=label):
                self.assertIsNone(list_room_title(label))
                self.assertEqual(classify_name(label,"A, B, C"),"unknown")
        self.assertEqual(classify_name("A, B, preview, now","A, B"),"unknown")
        self.assertEqual(classify_name("A, B","A, B"),"exact")
        self.assertEqual(classify_name("A, B, C, 04명, preview","A, B, C"),"unknown")
        # A count-looking preview alone cannot certify the first fragment.
        self.assertEqual(classify_name("A, B, C, 4명, preview","A"),"unknown")
        # Any independent conflicting complete native title vetoes a match.
        row=[20,70,110,300,60,50007,0,1,0,0,0]
        evidence=[{"id":20,"status":"read","source":"uia_current_name","name":"A, B, C, 4명, preview"}]
        self.assertEqual(result_name_states([row],[row],evidence,"A, B, C",
             title_labels=[[20,2]])[tuple(row[1:6])],"unknown")

    def test_participant_preview_and_similar_title_are_not_exact(self):
        for observed in ("다른 단체방, 합성(친구) 대화, 오전 6:56",
                         "다른 방, 합성(친구), 오전 6:56",
                         "합성(친구)2, 합성 내용, 오전 6:56",
                         "합성(친구)🩷, 합성 내용, 오전 6:56"):
            with self.subTest(observed=observed):
                self.assertEqual(classify_name(observed,"합성(친구)"),"different")

    def test_literal_title_field_does_not_need_preview_or_timestamp_grammar(self):
        name="합성(친구)"
        for observed in (f"{name}, 다른 참가자, 합성 내용, 오전 6:56",
                         f"{name}, 합성, 내용, 어제",f"{name}, 내용",
                         f"{name}, 내용, 오전 25:99",f"{name}, 내용, 13. 1.",
                         f"{name}, 새로운 메시지 두개, 미리보기",f"{name}, 3명, , 어제",
                         f"{name}, ",f"{name}, 내용, 오늘 "):
            self.assertEqual(classify_name(observed,name),"exact",observed)
        self.assertEqual(classify_name(f"{name} 3, 내용, 어제",name),"unknown")
        self.assertEqual(classify_name(f"{name} 3",name),"unknown")
        self.assertEqual(classify_name(f"{name} , 내용, 어제",name),"unknown")
        self.assertEqual(classify_name("합성, 친구, 내용, 오전 6:56","합성, 친구"),"unknown")
        self.assertEqual(classify_name("합성, 친구","합성, 친구"),"exact")
        self.assertEqual(classify_name("다른방, 합성(친구), 어제",name),"different")
        self.assertEqual(classify_name("합성(친구)🩷, 내용, 어제",name),"different")
        self.assertEqual(classify_name("합성(친구)🩷, 내용, 어제",name+"🩷"),"exact")

    def test_preview_scalar_controls_do_not_poison_exact_first_title(self):
        suffix="미리보기\u00a0\u200b\u0000, 어제"
        self.assertEqual(classify_name("합성, "+suffix,"합성"),"exact")
        self.assertEqual(classify_name("다른방, 합성, "+suffix,"합성"),"different")
        self.assertEqual(classify_name("합성\u0000, "+suffix,"합성"),"unknown")
        self.assertEqual(classify_name("합성\u200b, "+suffix,"합성"),"unknown")

    def test_long_preview_and_complete_native_utf16_limit(self):
        name="합성"
        self.assertEqual(classify_name(name+", "+"내용"*500+", 어제",name),"exact")
        self.assertEqual(classify_name(name+", "+"😀"*1023,name),"unknown")
        self.assertEqual(classify_name(name+", "+"😀"*1022,name),"exact")
        self.assertEqual(classify_name(name+", "+"가"*2045,name),"unknown")
        self.assertEqual(classify_name(name+", "+"\ud800",name),"unknown")
        self.assertEqual(classify_name("합성,친구, 미리보기, 어제",name),"different")
        self.assertEqual(classify_name("합성,친구, 미리보기, 어제","합성,친구"),"unknown")

    def test_self_badge_is_not_inferred_or_emoji_removed(self):
        self.assertEqual(classify_name("나 합성, 내용, 오전 6:56","합성",self_badge=True),"exact")
        self.assertEqual(classify_name("나 합성, 내용, 오전 6:56","합성"),"different")
        self.assertEqual(classify_name("합성🩷, 내용, 오전 6:56","합성"),"different")

    def test_self_provider_name_requires_configured_self_or_badge(self):
        with patch.dict("os.environ",{"KAKAO_WEB_AUTO_SELF_CHAT_NAME":"ㅁㅅㅋㅋ"}):
            self.assertEqual(classify_name("나와의 채팅, ㅁㅅㅋㅋ","ㅁㅅㅋㅋ"),"exact")
            self.assertEqual(classify_name("나와의 채팅, 다른이름","다른이름"),"unknown")
            self.assertEqual(classify_name("나와의 채팅, ㅁㅅㅋㅋ","다른이름"),"different")
            self.assertEqual(classify_name("나와의 채팅, ㅁㅅㅋㅋ, 오전 8:03","ㅁㅅㅋㅋ"),"exact")
            self.assertEqual(classify_name("나와의 채팅, ㅁㅅㅋㅋ, 합성 미리보기, 오전 8:03","ㅁㅅㅋㅋ"),"exact")
            self.assertEqual(classify_name("나와의 채팅, ㅁㅅㅋㅋ, 합성 미리보기, 오전 8:03","다른이름"),"different")
            self.assertEqual(classify_name("나와의 채팅, 다른이름, ㅁㅅㅋㅋ, 오전 8:03","다른이름"),"unknown")
            self.assertEqual(classify_name("나와의 채팅, ㅁㅅㅋㅋ, 내용, 쉼표, 오전 8:03","ㅁㅅㅋㅋ"),"exact")
            self.assertEqual(classify_name("나와의 채팅, ㅁㅅㅋㅋ, 내용, 쉼표, 12. 21.","ㅁㅅㅋㅋ"),"exact")
            self.assertEqual(classify_name("나와의 채팅, ㅁㅅㅋㅋ, 내용, 2026. 12. 21.","다른이름"),"different")
            self.assertEqual(classify_name("나와의 채팅, ㅁㅅㅋㅋ, 내용, 26. 12. 21.","ㅁㅅㅋㅋ"),"exact")
            self.assertEqual(classify_name("나와의 채팅, ㅁㅅㅋㅋ, 내용, 25. 02. 29.","ㅁㅅㅋㅋ"),"exact")
            self.assertEqual(classify_name("나와의 채팅, ㅁㅅㅋㅋ, 내용, 2025. 2. 29.","ㅁㅅㅋㅋ"),"exact")
            self.assertEqual(classify_name("나와의 채팅, 다른이름, 내용, 쉼표, 12. 21.","다른이름",self_badge=True),"unknown")
            self.assertEqual(classify_name("나와의 채팅, ㅁㅅㅋㅋ, , 12. 21.","ㅁㅅㅋㅋ"),"exact")
            self.assertEqual(classify_name("나와의 채팅, ㅁㅅㅋㅋ, 내용, 오전 25:03","ㅁㅅㅋㅋ"),"exact")
            self.assertEqual(classify_name("일반방, ㅁㅅㅋㅋ, 내용, 오전 8:03","ㅁㅅㅋㅋ"),"different")

    def test_multiline_preview_not_title_and_exact_zwj_emoji(self):
        self.assertEqual(classify_name("합성, 첫째 줄\n둘째 줄, 오전 8:03","합성"),"exact")
        self.assertEqual(classify_name("다른방, 합성\n둘째 줄, 오전 8:03","합성"),"different")
        self.assertEqual(classify_name("합성\n다른제목, 미리보기, 오전 8:03","합성"),"unknown")
        self.assertEqual(classify_name("합성, 줄1\n줄2, 쉼표, 오전 8:03","합성"),"exact")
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
                         "exact_first_field_fields4")
        self.assertEqual(_unresolved_shape("나와의 채팅, 합성, 내용, 어제","합성"),
                         "self_reserved_fields4")
        self.assertEqual(_unresolved_shape("합성, 참가자, 내용, 2026. 12. 21.","합성"),
                         "exact_first_field_fields4")
        self.assertEqual(_unresolved_shape("다른방, 내용, 어제","합성"),
                         "other_first_field_fields3")
        self.assertEqual(_unresolved_shape("합성, 내용, "+", ".join(["다른"]*12),"합성"),
                         "exact_first_field_fields7")

    def test_duplicate_geometries_or_duplicate_observation_ids_refuse(self):
        row=[20,82,114,304,70,50007,1,1,5,0,8192]
        copy=[21,*row[1:]]
        self.assertIsNone(result_name_states([row,copy],[row,copy],[],"합성"))
        self.assertIsNone(result_name_states([row],[row],[{"id":20},{"id":20}],"합성"))

    def test_group_prefix_duplicate_and_conflicting_title_evidence_remain_ambiguous(self):
        rows=[[20+i,82,114+70*i,304,70,50007,0,1,0,0,0] for i in range(4)]
        names=[{"id":20+i,"status":"read","source":"uia_current_name","name":value}
               for i,value in enumerate(("합성, 다른 참가자, 미리보기, 오전 6:56",
                                         "합성, 다른 참가자, 미리보기, 알림",
                                         "합성, 자매, 친구, 미리보기, 2026. 12. 21.",
                                         "합성, 자매, 친구, 형제, 미리보기, 2026. 12. 21."))]
        self.assertEqual(tuple(result_name_states(rows,rows,names,"합성").values()),("exact",)*4)
        result=result_name_states(rows,rows,names,"합성",title_labels=[[20,1],[21,2],[22,2],[23,2]])
        self.assertEqual(tuple(result.values()),("exact","unknown","unknown","unknown"))
        unresolved=result_name_states(rows,rows,names,"합성",title_labels=[[20,1],[21,0],[22,2],[23,3]])
        self.assertEqual(tuple(unresolved.values()),("exact","exact","unknown","unknown"))
        self.assertIsNone(result_name_states(rows,rows,names,"합성",title_labels=[[20,1],[20,2]]))

    def test_title_evidence_can_read_empty_name_but_not_override_conflicting_raw_title(self):
        row=[20,82,114,304,70,50007,0,1,0,0,0]
        raw=[{"id":20,"status":"empty","source":"uia_current_name","name":""}]
        self.assertEqual(result_name_states([row],[row],raw,"합성",title_labels=[[20,1]])[tuple(row[1:6])],"exact")
        raw[0].update(status="read",name="다른 방")
        self.assertEqual(result_name_states([row],[row],raw,"합성",title_labels=[[20,1]])[tuple(row[1:6])],"unknown")
        raw[0]["name"]="합성"
        self.assertEqual(result_name_states([row],[row],raw,"합성",title_labels=[[20,3]])[tuple(row[1:6])],"unknown")


    def test_readable_unknown_is_never_waived_for_explicit_open(self):
        row=[20,82,114,304,70,50007,0,1,0,0,0]
        key=tuple(row[1:6])
        for expected,text,status,label,source,state in [
            ("합성","합성, 다른 참가자, 미리보기, 어제","read",0,"uia_current_name","exact"),
            ("합성","합성, 다른 참가자, 미리보기, 어제","read",3,"uia_current_name","unknown"),
            ("합성","합성, 다른 참가자, 미리보기, 어제","read",0,"unrecognized","unknown"),
            ("합성","","empty",0,"uia_current_name","unknown"),
            ("합성, 친구","합성, 친구, 미리보기, 어제","read",0,"uia_current_name","unknown"),
            ("합성, 친구","합성, 친구, 미리보기, 어제","read",1,"uia_current_name","exact")]:
            unknown=set()
            states=result_name_states([row],[row],[{"id":20,"status":status,"source":source,"name":text}],
                        expected,title_labels=[[20,label]],unresolved_composites=unknown)
            self.assertEqual(states[key],state)
            self.assertEqual(unknown,set())

    def test_provider_unread_receipt_requires_scoped_explicit_absence(self):
        row=[20,82,114,304,70,50007,0,1,0,0,0]
        key=tuple(row[1:6])
        sources={k:{"status":"unavailable"} for k in ("uia_current_name","uia_name_property","legacy_iaccessible","msaa_name")}
        scoped=[{"id":20,"scope":"verified","sources":sources}]
        cases=[("unavailable",None,None,0,0,None,True),
               ("empty","uia_name_property","",0,0,scoped,True),
               ("unavailable",None,None,0,0,scoped,True),
               ("blocked_scope",None,None,0,0,None,False),
               ("blocked_policy",None,None,0,0,None,False),
               ("owner_unverified",None,None,0,0,None,False),
               ("unavailable",None,None,3,0,scoped,False),
               ("unavailable",None,None,0,1,scoped,False),
               ("unavailable",None,None,0,65536,scoped,False),
               ("empty","unrecognized","",0,0,None,False),
               ("unavailable",None,None,0,0,[{**scoped[0],"scope":"blocked"}],False),
               ("unavailable",None,None,0,0,[{**scoped[0],"sources":{**sources,"msaa_name":{"status":"conflict"}}}],False),
               ("read","uia_current_name","합성 3",0,0,scoped,False)]
        for status,source,name,label,flags,metadata,accepted in cases:
            row[10]=flags
            receipt=set()
            states=result_name_states([row],[row],[{"id":20,"status":status,"source":source,"name":name}],"합성",
                title_labels=[[20,label]],unread_candidates=receipt,list_name_provider=metadata)
            self.assertEqual(states[key],"unknown")
            self.assertEqual(bool(receipt),accepted,(status,label,flags,metadata))
        receipt=set();result_name_states([row],[row],[],"합성",unread_candidates=receipt)
        self.assertFalse(receipt)  # Missing metadata row is not proof of absence.

    def test_explicit_property_and_msaa_name_are_exact_sources(self):
        row=[20,82,114,304,70,50007,0,1,0,0,0]
        for source in ("uia_name_property","msaa_name"):
            states=result_name_states([row],[row],[{"id":20,"status":"read","source":source,"name":"합성, 내용, 어제"}],"합성")
            self.assertEqual(states[tuple(row[1:6])],"exact")
