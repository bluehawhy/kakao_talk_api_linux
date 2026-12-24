"""Run the native geometry guard against measured Wine/X11 fixtures.

The host harness mocks only Win32 foreground/client geometry, not the
production rectangle decision. Real Wine functionality needs the LIVE test.
"""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


@unittest.skipUnless(shutil.which("g++"), "host C++ compiler unavailable")
class NativeVisibleGeometryTests(unittest.TestCase):
    def test_actual_maximized_decorations_and_foreign_or_moving_window(self):
        source=(Path(__file__).resolve().parents[2]/"docker"/"kakao-accessibility.cpp").read_text()
        body=source.split("static bool visible_room_geometry(",1)[1].split("static int read_visible_bubbles(",1)[0]
        harness=r'''
#include <algorithm>
#include <cassert>
#include <cstdlib>
using LONG=long;
struct RECT { LONG left,top,right,bottom; };
struct POINT { LONG x,y; };
static RECT measured_client{0,0,1280,800};
static POINT measured_origin{0,0};
struct Client {
    RECT bounds; bool expected_xid=true; bool active=true; int hwnd=1;
    bool guard() const { return active; }
};
static bool IsRectEmpty(const RECT *r) { return r->left>=r->right || r->top>=r->bottom; }
static bool GetClientRect(int,RECT *r) { *r=measured_client; return true; }
static bool ClientToScreen(int,POINT *p) { *p=measured_origin; return true; }
static void OffsetRect(RECT *r,LONG x,LONG y) { r->left+=x; r->right+=x; r->top+=y; r->bottom+=y; }
static bool IntersectRect(RECT *out,const RECT *a,const RECT *b) {
    *out={std::max(a->left,b->left),std::max(a->top,b->top),std::min(a->right,b->right),std::min(a->bottom,b->bottom)};
    return !IsRectEmpty(out);
}
''' + "\nstatic bool visible_room_geometry(" + body + r'''
int main() {
    RECT visible{};
    const RECT x11max{0,0,1280,800};
    Client wine{{0,0,1288,834}};
    assert(visible_room_geometry(wine,x11max,visible));
    assert(visible.left==0 && visible.top==0 && visible.right==1280 && visible.bottom==800);
    Client normal{{213,100,1066,700}};
    assert(visible_room_geometry(normal,normal.bounds,visible));
    assert(!visible_room_geometry(wine,{520,100,900,700},visible));
    assert(!visible_room_geometry(wine,{0,0,1280,600},visible));
    wine.active=false;
    assert(!visible_room_geometry(wine,x11max,visible));
    wine.active=true; wine.expected_xid=false;
    assert(!visible_room_geometry(wine,x11max,visible));
    wine.expected_xid=true; wine.bounds={0,0,1288,864};
    assert(visible_room_geometry(wine,x11max,visible)); // actual client corroborates wider border
    measured_client={0,0,900,500};
    assert(!visible_room_geometry(wine,x11max,visible));
    wine.bounds={0,0,1288,908}; measured_client={0,0,1280,800};
    assert(!visible_room_geometry(wine,x11max,visible)); // never arbitrary clipping
}
'''
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/"geometry.cpp"
            binary=Path(temp)/"geometry"
            path.write_text(harness)
            subprocess.run(["g++","-std=c++17","-Wall","-Wextra","-Werror",str(path),"-o",str(binary)],check=True,timeout=15,capture_output=True)
            subprocess.run([str(binary)],check=True,timeout=5,capture_output=True)
