"""Exercise native title geometry/badge policy without the Wine desktop."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


@unittest.skipUnless(shutil.which("c++"), "host C++ compiler unavailable")
class NativeTitleChildScopeTests(unittest.TestCase):
    def test_preview_zone_and_non_title_badges_are_not_title_evidence(self):
        source = (Path(__file__).resolve().parents[2] / "docker" / "kakao-accessibility.cpp").read_text()
        body = ("static bool scoped_title_zone(" +
                source.split("static bool scoped_title_zone(", 1)[1]
                .split("static bool valid_search_query(", 1)[0])
        self.assertIn('names_title_mode || replace_search_mode || result_title_mode', source)
        self.assertIn('if(title_labels_overflow) title_labels.clear();', source)
        harness = r'''
#include <cassert>
#include <cwchar>
using LONG=long; using BSTR=const wchar_t*;
struct RECT {LONG left,top,right,bottom;};
static unsigned SysStringLen(BSTR text) {return text?std::wcslen(text):0;}
static bool same(BSTR a,BSTR b){return a&&b&&std::wcscmp(a,b)==0;}
''' + body + r'''
int main() {
    RECT row{70,130,390,190};
    assert(scoped_title_zone(row,{120,134,215,154}));
    assert(!scoped_title_zone(row,{120,163,215,182})); // preview
    assert(!scoped_title_zone(row,{350,134,387,154})); // timestamp/badge strip
    assert(!scoped_title_zone(row,{72,134,94,154})); // avatar
    assert(title_badge_or_partial(L"나"));
    assert(title_badge_or_partial(L"나와의 채팅"));
    assert(title_badge_or_partial(L"12명"));
    assert(title_badge_or_partial(L"(8)"));
    assert(title_badge_or_partial(L"누나…"));
    assert(title_badge_or_partial(L"누나..."));
    assert(!title_badge_or_partial(L"누나"));
    assert(!title_badge_or_partial(L"누나, 여행"));
}
'''
        with tempfile.TemporaryDirectory() as temp:
            cpp = Path(temp) / "title.cpp"
            binary = Path(temp) / "title"
            cpp.write_text(harness)
            subprocess.run(["c++", "-std=c++17", str(cpp), "-o", str(binary)], check=True, capture_output=True)
            subprocess.run([str(binary)], check=True, capture_output=True)
