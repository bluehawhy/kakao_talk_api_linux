from copy import deepcopy
import unittest

from app.uia.room_bubble_diagnostics import (PROVIDER_PATHS, validate_room_bubbles,
                                              validate_main_provider)


def receipt(id):
    item={"id":id,"sources":{k:{"status":"unavailable","hr":-2147467263,"type":0,"length":-1}
                              for k in PROVIDER_PATHS}}
    item["sources"]["uia_current_name"]={"status":"read","hr":0,"type":8,"length":2}
    return item


def scope_receipt(id,role=50020,hr=-2147467263):
    return {"id":id,"role":role,"offscreen":0,"password":0,
            "offscreen_hr":hr,"password_hr":hr,
            "offscreen_getter":0 if hr==0 else -1,"password_getter":0 if hr==0 else -1}


def read(id,proof="static_text",name="합성"):
    return {"id":id,"proof":proof,"name":name,"value":None,"text":None}


class ProviderDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.rows=[[1,10,16,150,22,50020,1,0,0,0,0],
                   [2,10,100,200,30,50004,1,0,0,0,0],
                   [3,0,500,300,40,50004,1,0,0,0,0],
                   [4,20,150,200,20,50020,0,0,0,0,0],
                   [5,40,180,180,20,50000,1,0,0,0,0]]
        self.meta=[[2,0,0,1],[3,0,1,1]]
        self.room={"bounds":[0,0,400,640],"context_binding":{"scope":"room"},
                   "room_bubble_boundary":416,"room_bubble_reads":[read(2,"value_readonly")],
                   "room_text_reads":[read(1)],"room_provider_diagnostics":[receipt(1),receipt(2)],
                   "room_provider_scope":[scope_receipt(1),scope_receipt(2,50004)]}

    def validate(self,data):
        validate_room_bubbles(data,self.rows,self.meta)

    def test_header_history_text_scope_and_strict_metadata(self):
        self.validate(self.room)
        for bad in [3,4,5]:
            data=deepcopy(self.room)
            data["room_text_reads"][0]["id"]=bad
            data["room_provider_diagnostics"][0]["id"]=bad
            with self.assertRaises(ValueError): self.validate(data)
        data=deepcopy(self.room)
        data["room_bubble_reads"][0]["id"]=3
        data["room_provider_diagnostics"][1]["id"]=3
        with self.assertRaises(ValueError): self.validate(data)

    def test_reject_extra_source_fields_bad_hr_and_conflicting_projection(self):
        for changes in [{"raw_text":"private"},{"status":"unknown"},{"hr":2**40},{"length":True},
                        {"status":"read","length":4096},{"status":"unsafe","length":3},
                        {"status":"conflict","length":2}]:
            data=deepcopy(self.room)
            data["room_provider_diagnostics"][0]["sources"]["uia_current_name"].update(changes)
            with self.assertRaises(ValueError): self.validate(data)
        data=deepcopy(self.room)
        data["room_provider_diagnostics"][0]["sources"]["uia_current_name"].update(status="conflict",length=2)
        data["room_text_reads"][0]["name"]=None
        self.validate(data)

    def test_projected_string_must_match_source_status_type_and_utf16_length(self):
        for value in ("","다른길이","😀😀"):
            data=deepcopy(self.room)
            data["room_text_reads"][0]["name"]=value
            with self.assertRaises(ValueError):self.validate(data)
        data=deepcopy(self.room)
        data["room_text_reads"][0]["name"]=""
        data["room_provider_diagnostics"][0]["sources"]["uia_current_name"].update(status="empty",length=0)
        self.validate(data)
        data["room_provider_diagnostics"][0]["sources"]["uia_current_name"]["type"]=3
        with self.assertRaises(ValueError):self.validate(data)

    def test_no_context_no_diagnostics_missing_fields(self):
        for k in ("context_binding","room_provider_diagnostics","room_text_reads","room_provider_scope"):
            data=deepcopy(self.room);data.pop(k)
            with self.assertRaises(ValueError):self.validate(data)
        data=deepcopy(self.room)
        data["room_provider_diagnostics"].pop(0)
        with self.assertRaises(ValueError):self.validate(data)

    def test_combined_text_utf16_cap(self):
        data=deepcopy(self.room)
        data["room_bubble_reads"][0]["value"]="a"*2048
        data["room_bubble_reads"][0]["text"]="a"*2048
        data["room_bubble_reads"][0]["name"]="a"*2048
        data["room_text_reads"][0]["name"]="😀"*1024
        for d in data["room_provider_diagnostics"]:
            d["sources"]["uia_current_name"].update(length=2048)
        data["room_provider_diagnostics"][1]["sources"]["uia_value_property"]={"status":"read","hr":0,"type":8,"length":2048}
        data["room_provider_diagnostics"][1]["sources"]["uia_text"]={"status":"read","hr":0,"type":8,"length":2048}
        self.validate(data)
        data["room_text_reads"][0]["value"]="x"
        with self.assertRaises(ValueError):self.validate(data)

    def test_explicit_visibility_receipt_allows_legacy_bit_zero_only_with_matching_scope(self):
        self.rows[0][6]=0
        self.meta[0]=[2,-1,-1,1]
        self.validate(self.room)
        # The old row can have been sampled before a successful later
        # convenience getter; the exact explicit receipt is authoritative.
        known=deepcopy(self.room)
        known["room_provider_scope"][0]=scope_receipt(1,hr=0)
        self.validate(known)
        for patch in ({"offscreen":1},{"password":1},{"offscreen_getter":1},
                      {"offscreen_getter":0},{"password_hr":0},{"role":50004},{"id":99}):
            data=deepcopy(self.room);data["room_provider_scope"][0].update(patch)
            with self.assertRaises(ValueError):self.validate(data)
        self.meta[0]=[2,1,0,1]
        with self.assertRaises(ValueError):self.validate(self.room)

    def test_main_requires_signed_in_visible_static_role(self):
        main={"name_scope":"signed_in_main","context_binding":{"scope":"main"},
              "main_text_reads":[read(1)],"main_provider_diagnostics":[receipt(1)],
              "main_provider_scope":[scope_receipt(1)]}
        validate_main_provider(main,self.rows)
        for bad in (2,3,4,5):
            data=deepcopy(main)
            data["main_text_reads"][0]["id"]=bad
            data["main_provider_diagnostics"][0]["id"]=bad
            with self.assertRaises(ValueError):validate_main_provider(data,self.rows)
        main["name_scope"]="main_unverified"
        with self.assertRaises(ValueError):validate_main_provider(main,self.rows)
        main["main_text_reads"]=[];main["main_provider_diagnostics"]=[];main["main_provider_scope"]=[]
        validate_main_provider(main,self.rows)
