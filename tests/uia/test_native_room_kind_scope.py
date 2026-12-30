"""Room metadata proof contract; actual Wine provider data remains separate."""
from pathlib import Path
import unittest
import shutil
import subprocess
import tempfile

SOURCE=(Path(__file__).resolve().parents[2]/"native/kakao-accessibility.cpp").read_text()


class NativeRoomKindScopeTests(unittest.TestCase):
    def test_msaa_missing_uia_name_does_not_bypass_exact_header(self):
        probe=SOURCE.split("static HeaderMetadata msaa_exact_room_header_metadata",1)[1].split("struct RoomKindEvidence",1)[0]
        for check in ("native_owned_point(c,point)","room_owns_hwnd(c,hwnd)",
                      "get_accState","STATE_SYSTEM_OFFSCREEN","accLocation",
                      "same(uia_name,name_raw)","same(name_raw,c.title)",
                      "text && uia_role!=UIA_ButtonControlTypeId",
                      "V_I4(&role)==ROLE_SYSTEM_PUSHBUTTON && uia_role==UIA_ButtonControlTypeId",
                      "semantic_room_type(description_raw)","!same(description_raw,c.title)"):
            self.assertIn(check,probe)
        self.assertNotIn("semantic_room_type(name_raw)",probe)
        self.assertNotIn("SendInput",probe)

    def test_fallback_bounded_and_conflict_vetoes(self):
        body=SOURCE.split("static int inspect_room_kind",1)[1].split("static bool valid_search_query",1)[0]
        for check in ("!concrete_foreign","explicit_bool(e.get(),UIA_IsOffscreenPropertyId)!=1",
                      "msaa_attempted<8","GetTickCount64()-native_probe_started<700",
                      "if(native.conflict) conflict=true","if(members && members!=n) conflict=true",
                      "members>=3 && (type==RoomKind::direct || type==RoomKind::self)",
                      'has_uia_members?"group uia_member_count":"group msaa_member_count"'):
            self.assertIn(check,body)
        self.assertNotIn("members==2",body)
        self.assertNotIn("members==1",body)
        self.assertIn("if(native_titles.size()==1)",body)
        self.assertIn("if(r.top>=title.bottom || r.bottom<=title.top) continue",body)

    @unittest.skipUnless(shutil.which("c++"),"requires host C++ compiler")
    def test_native_semantic_parser_exact_markers_only(self):
        # Compile the same native parsers with synthetic BSTR helpers,
        # not independently reimplemented decision logic.
        native="enum class RoomKind"+SOURCE.split("enum class RoomKind",1)[1].split("struct HeaderMetadata",1)[0]
        harness=r'''
#include <cassert>
#include <cwchar>
using BSTR=const wchar_t *;
static size_t SysStringLen(BSTR p) { return std::wcslen(p); }
static bool same(BSTR a,const wchar_t *b) { return a && std::wcscmp(a,b)==0; }
#define ARRAYSIZE(a) (sizeof(a)/sizeof((a)[0]))
'''
        main=r'''
int main() {
    assert(semantic_room_type(L"1:1 채팅")==RoomKind::direct);
    assert(semantic_room_type(L"나와의 채팅")==RoomKind::self);
    assert(semantic_room_type(L"그룹 채팅")==RoomKind::group);
    assert(semantic_room_type(L"2")==RoomKind::unknown);
    assert(semantic_room_type(L"my Group Chat")==RoomKind::unknown);
    assert(semantic_room_type(L"")==RoomKind::unknown);
    assert(room_member_count(L"참여자 3명")==3);
    assert(room_member_count(L"Chat participants: 31")==31);
    assert(room_member_count(L"2")==0);
    assert(room_member_count(L"3명")==0);
    assert(room_member_count(L"참여자 3명 (preview)")==0);
    assert(room_member_count(L"참여자 0000명")==0);
    assert(room_member_count(L"참여자 12345명")==0);
    assert(room_member_count(L"Chat participants: 2")==2); // never a direct kind
}
'''
        with tempfile.TemporaryDirectory() as directory:
            source=Path(directory)/"kind.cpp"
            binary=Path(directory)/"kind"
            source.write_text(harness+native+main)
            subprocess.run(["c++","-std=c++17","-Wall","-Wextra","-Werror",str(source),"-o",str(binary)],check=True,capture_output=True)
            subprocess.run([str(binary)],check=True,capture_output=True)
