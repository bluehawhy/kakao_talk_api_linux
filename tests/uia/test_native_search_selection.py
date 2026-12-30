"""Compile the actual native transport with fake Win32 events, without UI."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


@unittest.skipUnless(shutil.which("c++"), "host C++ compiler unavailable")
class NativeSearchSelectionTests(unittest.TestCase):
    def test_search_never_uses_add_friend_ctrl_a_and_stops_on_focus_loss(self):
        source = (Path(__file__).resolve().parents[2] / "native" / "kakao-accessibility.cpp").read_text()
        transport = ("static int direct_unicode_keys(" +
                     source.split("static int direct_unicode_keys(", 1)[1]
                     .split("static int direct_search_keys(", 1)[0])
        search_mode = source.split("static int direct_search_keys(", 1)[1].split("struct DirectRoomEdit", 1)[0]
        self.assertIn("direct_unicode_keys(query,true,guard,true)", search_mode)
        harness = r'''
#include <cassert>
#include <cstdio>
#include <cwchar>
#include <vector>
using WORD=unsigned short; using UINT=unsigned; using DWORD=unsigned;
struct INPUT { WORD key,scan; DWORD flags; };
#define ARRAYSIZE(x) (sizeof(x)/sizeof((x)[0]))
constexpr WORD VK_HOME=0x24,VK_END=0x23,VK_SHIFT=0x10,VK_CONTROL=0x11;
constexpr DWORD KEYEVENTF_EXTENDEDKEY=1,KEYEVENTF_KEYUP=2,KEYEVENTF_UNICODE=4;
static std::vector<INPUT> events;
static int chord=0;
static bool active=true,lose_after_home=false;
static unsigned fail_after_unicode_groups=0,unicode_groups=0,partial_unicode_group=0;
static bool physical_modifiers_idle() { return true; }
static void Sleep(DWORD) {}
static INPUT search_key(WORD key,WORD scan=0,DWORD flags=0) {return {key,scan,flags};}
static UINT SendInput(UINT n,INPUT *input,size_t) {
    events.insert(events.end(),input,input+n);
    if(lose_after_home && n==2 && input[0].key==VK_HOME) active=false;
    if(input[0].flags&KEYEVENTF_UNICODE) {
        ++unicode_groups;
        if(fail_after_unicode_groups==unicode_groups) active=false;
        if(partial_unicode_group==unicode_groups) return n-1;
    }
    return n;
}
template<class Guard> bool compare_key_chord(WORD key,Guard guard) {
    assert(key=='A' && guard()); ++chord; return true;
}
template<class Guard>
''' + transport + r'''
int main() {
    auto guard=[] { return active; };
    const wchar_t query[]={0xd83e,0xde77,0};
    assert(direct_unicode_keys(query,true,guard,true)==0);
    assert(chord==0 && events.size()==10);
    assert(events[0].key==VK_HOME && events[0].flags==KEYEVENTF_EXTENDEDKEY);
    assert(events[2].key==VK_SHIFT && events[3].key==VK_END);
    assert(events[3].flags==KEYEVENTF_EXTENDEDKEY);
    for(size_t i=6;i<10;++i) assert(events[i].key==0 && (events[i].flags&KEYEVENTF_UNICODE));
    assert(events[6].scan==0xd83e && events[8].scan==0xde77);
    assert((events[7].flags&KEYEVENTF_KEYUP) && (events[9].flags&KEYEVENTF_KEYUP));
    for(const auto &event:events) assert(event.key!=VK_CONTROL);
    events.clear();lose_after_home=true;active=true;
    assert(direct_unicode_keys(L"a",true,guard,true)==98);
    assert(events.size()==2 && chord==0);
    events.clear();lose_after_home=false;active=false;
    assert(direct_unicode_keys(L"a",true,guard,true)==96 && events.empty());
    active=true;
    assert(direct_unicode_keys(L"a",true,guard)==0 && chord==1);
    events.clear();
    assert(direct_unicode_keys(L"a",false,guard)==0 && chord==1 && events.size()==2);
    // Every prior accepted pair is counted and never replayed; a final
    // caret loss must be distinguished from a partially attempted query.
    size_t completed=99;
    events.clear(); unicode_groups=0; fail_after_unicode_groups=2; active=true;
    assert(direct_unicode_keys(L"ab",false,guard,true,&completed)==98);
    assert(completed==2 && events.size()==4);
    events.clear(); unicode_groups=0; fail_after_unicode_groups=1; active=true;
    assert(direct_unicode_keys(L"ab",false,guard,true,&completed)==98);
    assert(completed==1 && events.size()==2);
    events.clear(); unicode_groups=0; fail_after_unicode_groups=0; active=true;
    assert(direct_unicode_keys(query,false,guard,true,&completed)==0);
    assert(completed==2 && events.size()==4 && unicode_groups==1);
    // A partial surrogate unit contributes no completed code units.
    events.clear(); unicode_groups=0; partial_unicode_group=1;
    assert(direct_unicode_keys(query,false,guard,true,&completed)==99);
    assert(completed==0);
}
'''
        with tempfile.TemporaryDirectory() as temp:
            cpp = Path(temp) / "selection.cpp"
            binary = Path(temp) / "selection"
            cpp.write_text(harness)
            subprocess.run(["c++", "-std=c++17", str(cpp), "-o", str(binary)], check=True, capture_output=True)
            subprocess.run([str(binary)], check=True, capture_output=True)
