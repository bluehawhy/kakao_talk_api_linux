"""Static native contract checks; runtime Wine observations remain separate."""
from pathlib import Path
import unittest

SOURCE=(Path(__file__).resolve().parents[2]/"native/kakao-accessibility.cpp").read_text()

class NativeRoomStructureTests(unittest.TestCase):
    def setUp(self):
        self.body=SOURCE.split("static int probe_room_structure(const Client &c)",1)[1].split("struct ActiveNameRow",1)[0]

    def test_read_only_fixed_receipt(self):
        self.assertIn('puts(ok?"room_structure verified":"room_structure unverified")',self.body)
        for forbidden in ("SendInput","SetFocus","SetValue","Invoke(","GetText(","get_CurrentValue","printf(","ElementFromPoint"):
            self.assertNotIn(forbidden,self.body)
        self.assertIn("!c.expected_xid",self.body)
        self.assertIn("reserved_room_title(c.title)",self.body)
        self.assertIn("scoped_diagnostic_name_member",self.body)

    def test_requires_distinct_chat_semantics(self):
        for marker in ("UIA_EditControlTypeId","UIA_ListControlTypeId","UIA_DocumentControlTypeId",
                       "UIA_IsPasswordPropertyId)==0","writable_composer","edit_count!=1",
                       "name_is(e.get(),c.title)","header_count!=1","UIA_ButtonControlTypeId",
                       "r.bottom<=composer.top+2","r.top>=header.bottom",
                       "history && button && c.guard()"):
            self.assertIn(marker,self.body)

    def test_generic_window_receipt_observes_structure_without_authorizing_actions(self):
        body=SOURCE.split("static int inspect_active_window_names(const Client &c)",1)[1].split('#include "kakao-photo.inc"',1)[0]
        for forbidden in ("SendInput","SetFocus","SetValue","Invoke(","GetText(","get_CurrentValue","ElementFromPoint"):
            self.assertNotIn(forbidden,body)
        self.assertIn("!c.expected_xid",body)
        self.assertIn("scoped_diagnostic_name_member",body)
        self.assertIn("active_ordinary_name",body)
        self.assertIn("password_geometry_complete",body)
        self.assertIn("room_structure_verified",body)
        self.assertNotIn("if(!structure)",body)
        self.assertNotIn("return structure?",body)
        self.assertIn('if(!wcscmp(mode,L"inspect_active_window_names")) return inspect_active_window_names(c);',SOURCE)
        self.assertIn("active_name_mode || room_structure_mode",SOURCE)

    def test_dispatch_requires_exact_xid_and_title(self):
        self.assertIn('if(!wcscmp(mode,L"probe_room_structure")) return probe_room_structure(c);',SOURCE)
        self.assertIn('room_kind_mode=!wcscmp(mode,L"inspect_room_kind") || room_structure_mode;',SOURCE)
        gate=SOURCE.split('if(!context_xid(L"KAKAO_EXPECTED_XID",c.expected_xid)',1)[1].split("&& !c.expected_xid)",1)[0]
        for mode in ('room_structure_mode','room_bubbles_mode','main_diag_mode',
                     '!wcscmp(mode,L"read_visible_bubbles_readonly")'):
            self.assertIn(mode,gate)
        self.assertIn('(composer||native_window||clip_room)?argv[2]:nullptr',SOURCE)

if __name__=="__main__":
    unittest.main()
