/* Wine-side chat navigation and search input only. Never sends a message. */
#ifndef _WIN32_WINNT
#define _WIN32_WINNT 0x0601
#endif
#define COBJMACROS
#include <windows.h>
#include <oleacc.h>
#include <oleauto.h>
#include <stdlib.h>
#include <wchar.h>

static int number(const wchar_t *text, int min, int max, int *out) {
    wchar_t *end = NULL;
    long value = wcstol(text, &end, 10);
    if (end == text || *end || value < min || value > max) return 0;
    *out = (int)value;
    return 1;
}

static int own_kakao_client(HWND window, DWORD *pid) {
    wchar_t title[32], path[1024];
    DWORD size = ARRAYSIZE(path);
    if (!GetWindowTextW(window, title, ARRAYSIZE(title)) ||
        (wcscmp(title, L"KakaoTalk") && wcscmp(title, L"\xCE74\xCE74\xC624\xD1A1"))) return 0;
    if (!GetWindowThreadProcessId(window, pid) || !*pid) return 0;
    HANDLE handle = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, *pid);
    if (!handle) return 0;
    int ok = QueryFullProcessImageNameW(handle, 0, path, &size);
    CloseHandle(handle);
    if (!ok) return 0;
    const wchar_t *base = wcsrchr(path, L'\\');
    return base && (!_wcsicmp(base + 1, L"KakaoTalkUI.exe") ||
                    !_wcsicmp(base + 1, L"KakaoTalk.exe"));
}

/* MSAA verification does not click, change selection or touch the clipboard.
 * Report only an exit code, never text or other accessibility data. */
static int exact_search_value(HWND focus, POINT point, RECT root, int width,
                              const wchar_t *expected) {
    IAccessible *acc = NULL, *object = NULL;
    VARIANT child, role, state;
    BSTR value = NULL;
    LONG x, y, w, h;
    int result = 17; /* no accessible object for the focused control */
    VariantInit(&child);
    VariantInit(&role);
    VariantInit(&state);
    if (FAILED(AccessibleObjectFromWindow(focus, OBJID_CLIENT, &IID_IAccessible, (void **)&acc)) ||
        !acc || FAILED(IAccessible_get_accFocus(acc, &child))) goto done;
    if (V_VT(&child) == VT_DISPATCH && V_DISPATCH(&child)) {
        if (FAILED(IDispatch_QueryInterface(V_DISPATCH(&child), &IID_IAccessible, (void **)&object)) ||
            !object) goto done;
        VariantClear(&child);
        V_VT(&child) = VT_I4;
        V_I4(&child) = CHILDID_SELF;
    } else if (V_VT(&child) == VT_I4) {
        object = acc;
        IAccessible_AddRef(object);
    } else goto done;
    result = 18; /* object is not a plain text edit */
    if (FAILED(IAccessible_get_accRole(object, child, &role)) || V_VT(&role) != VT_I4 ||
        V_I4(&role) != ROLE_SYSTEM_TEXT) goto done;
    result = 19; /* edit has no usable focus/visibility */
    if (FAILED(IAccessible_get_accState(object, child, &state)) || V_VT(&state) != VT_I4 ||
        !(V_I4(&state) & STATE_SYSTEM_FOCUSED) ||
        (V_I4(&state) & (STATE_SYSTEM_PROTECTED | STATE_SYSTEM_UNAVAILABLE |
                        STATE_SYSTEM_INVISIBLE | STATE_SYSTEM_OFFSCREEN | STATE_SYSTEM_READONLY))) goto done;
    result = 20; /* control is not in the guarded search rectangle */
    if (FAILED(IAccessible_accLocation(object, &x, &y, &w, &h, child))) goto done;
    if (w < width / 8 || w > width / 2 || h < 13 || h > 43 ||
        x < root.left + width / 5 || x + w > root.left + width * 74 / 100 ||
        y < root.top + 59 || y+h > root.top+120 ||
        point.x < x || point.x >= x+w || point.y < y || point.y >= y+h) goto done;
    result = 21; /* no readable value */
    if (FAILED(IAccessible_get_accValue(object, child, &value)) || !value) goto done;
    const size_t length = wcslen(expected);
    result = SysStringLen(value) == length && !wmemcmp(expected, value, length) ? 0 : 16;
done:
    SysFreeString(value);
    VariantClear(&state);
    VariantClear(&role);
    VariantClear(&child);
    if (object) IAccessible_Release(object);
    if (acc) IAccessible_Release(acc);
    return result;
}

int wmain(int argc, wchar_t **argv) {
    // These helpers inspect and operate the server's Wine desktop only.
    HMODULE ntdll=GetModuleHandleW(L"ntdll.dll");
    if(!ntdll || !GetProcAddress(ntdll,"wine_get_version")) return 125;
    int x, y, sx, sy, width, height;
    int search = argc == 8 && !wcscmp(argv[7], L"search");
    int query = argc == 9 && !wcscmp(argv[7], L"query");
    int verify = argc == 9 && !wcscmp(argv[7], L"verify");
    if ((argc != 7 && !search && !query && !verify) || !number(argv[1], 0, 3000, &x) || !number(argv[2], 0, 3000, &y) ||
        !number(argv[3], 0, 3000, &sx) || !number(argv[4], 0, 3000, &sy) ||
        !number(argv[5], 300, 500, &width) || !number(argv[6], 460, 900, &height)) return 10;
    const int px = (x - sx) * 100, y_offset = y - sy;
    if (search && (px < width * 71 || px > width * 78 || y_offset < 38 || y_offset > 58)) return 10;
    if ((query || verify) && (px < width * 29 || px > width * 64 || y_offset < 78 || y_offset > 108)) return 10;
    if (!search && !query && !verify && (px < width * 4 || px > width * 13 || y_offset < 77 || y_offset > 128)) return 10;
    if (query || verify) {
        const size_t len = wcslen(argv[8]);
        if (!len || len > 32) return 10;
        for (size_t i=0;i<len;i++) {
            unsigned ch = (unsigned)argv[8][i];
            if (!((ch>=0x3131 && ch<=0x318e) || (ch>=0xac00 && ch<=0xd7a3))) return 10;
        }
    }
    SetProcessDPIAware();
    POINT p = {x, y};
    HWND foreground = GetForegroundWindow();
    DWORD owner, child_pid;
    RECT rect;
    if (!foreground || !own_kakao_client(foreground, &owner) ||
        !GetWindowRect(foreground, &rect) ||
        abs(rect.left - sx) > 20 || abs(rect.top - sy) > 20 ||
        abs(rect.right - rect.left - width) > 30 ||
        abs(rect.bottom - rect.top - height) > 38) return 11;
    if (verify) {
        GUITHREADINFO gui = {0};
        const DWORD thread = GetWindowThreadProcessId(foreground, NULL);
        gui.cbSize = sizeof(gui);
        if (!thread || !GetGUIThreadInfo(thread, &gui) || !gui.hwndFocus ||
            GetAncestor(gui.hwndFocus, GA_ROOT) != foreground ||
            !GetWindowThreadProcessId(gui.hwndFocus, &child_pid) || child_pid != owner)
            return 12;
        HWND focus = gui.hwndFocus;
        if (FAILED(CoInitializeEx(NULL, COINIT_APARTMENTTHREADED))) return 15;
        int result = exact_search_value(focus, p, rect, width, argv[8]);
        CoUninitialize();
        if (GetForegroundWindow() != foreground || !GetGUIThreadInfo(thread, &gui) ||
            gui.hwndFocus != focus) return 12;
        return result;
    }
    HWND hit = WindowFromPoint(p);
    if (!hit || GetAncestor(hit, GA_ROOT) != foreground ||
        !GetWindowThreadProcessId(hit, &child_pid) || child_pid != owner ||
        !ScreenToClient(hit, &p) || !GetClientRect(hit, &rect) || !PtInRect(&rect, p) ||
        GetForegroundWindow() != foreground) return 12;

    DWORD_PTR ignored;
    const LPARAM coordinates = MAKELPARAM(p.x, p.y);
    const UINT flags = SMTO_ABORTIFHUNG | SMTO_BLOCK | SMTO_ERRORONEXIT;
    if (!SendMessageTimeoutW(hit, WM_LBUTTONDOWN, MK_LBUTTON, coordinates, flags, 400, &ignored)) return 13;
    /* Release the same button on the same guarded HWND, never a new window. */
    if (!IsWindow(hit) || !GetWindowThreadProcessId(hit, &child_pid) || child_pid != owner ||
        !SendMessageTimeoutW(hit, WM_LBUTTONUP, 0, coordinates, flags, 400, &ignored)) return 14;
    if (query) {
        const DWORD thread=GetWindowThreadProcessId(foreground, NULL);
        GUITHREADINFO gui = {0};
        gui.cbSize=sizeof(gui);
        if (!thread || !GetGUIThreadInfo(thread,&gui) || !gui.hwndFocus ||
            GetAncestor(gui.hwndFocus,GA_ROOT)!=foreground) return 12;
        const HWND focus=gui.hwndFocus;
        for (const wchar_t *c=argv[8];*c;c++) {
            if (GetForegroundWindow()!=foreground || !GetGUIThreadInfo(thread,&gui) || gui.hwndFocus!=focus ||
                !GetWindowThreadProcessId(focus,&child_pid) || child_pid!=owner ||
                GetAsyncKeyState(VK_CONTROL)<0 || GetAsyncKeyState(VK_MENU)<0) return 13;
            /* SendInput emits VK_PACKET so the Qt message pump can translate
             * the press into text; a bare WM_CHAR is ignored by this client. */
            INPUT events[2] = {0};
            events[0].type=events[1].type=INPUT_KEYBOARD;
            events[0].ki.wScan=events[1].ki.wScan=(WORD)*c;
            events[0].ki.dwFlags=KEYEVENTF_UNICODE;
            events[1].ki.dwFlags=KEYEVENTF_UNICODE|KEYEVENTF_KEYUP;
            if (SendInput(2,events,sizeof(events[0]))!=2) return 13;
            Sleep(35);
        }
    }
    return 0;
}
