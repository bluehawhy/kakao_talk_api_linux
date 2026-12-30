// UIA-scoped Kakao navigation and diagnostics. No screen capture or OCR.
// Every action is scoped to the foreground signed-in Kakao desktop executable.
// Only explicit read-only diagnostics can return scoped accessible text.
// Exit codes are fixed diagnostic categories.
#ifndef _WIN32_WINNT
#define _WIN32_WINNT 0x0601
#endif
#include <windows.h>
#include <oleauto.h>
#include <oleacc.h>
#include <bcrypt.h>
#include <algorithm>
#include <array>
#include <cstdio>
#include <cstdint>
#include <fcntl.h>
#include <io.h>
#include <cstring>
#include <uiautomationclient.h>
#include <cwchar>
#include <cwctype>
#include <memory>
#include <string>
#include <initializer_list>
#include <utility>
#include <vector>
#include "favorite-mouse-gesture.inc"
#include "favorite-search-write.inc"

template<class T> struct Release { void operator()(T *p) const { if(p) p->Release(); } };
template<class T> using Ptr = std::unique_ptr<T, Release<T>>;
struct FreeString { void operator()(OLECHAR *p) const { SysFreeString(p); } };
using String = std::unique_ptr<OLECHAR, FreeString>;

static bool same(BSTR value, const wchar_t *expected) {
    return value && SysStringLen(value)==wcslen(expected)
        && wmemcmp(value,expected,SysStringLen(value))==0;
}
// Room body equality alone normalizes CRLF to LF. A bare CR is
// invalid; no whitespace, Unicode normalization or line trimming.
static bool room_text_equal(const wchar_t *a,size_t an,const wchar_t *b,size_t bn) {
    if(!a || !b) return false;
    size_t i=0,j=0;
    auto next=[](const wchar_t *value,size_t size,size_t &offset,wchar_t &out) {
        if(offset>=size || !value[offset]) return false;
        out=value[offset++];
        if(out==L'\r') {
            if(offset>=size || value[offset++]!=L'\n') return false;
            out=L'\n';
        }
        return true;
    };
    while(i<an && j<bn) {
        wchar_t x=0,y=0;
        if(!next(a,an,i,x) || !next(b,bn,j,y) || x!=y) return false;
    }
    return i==an && j==bn;
}
static bool room_text_matches(BSTR value,const wchar_t *expected) {
    return value && expected && room_text_equal(value,SysStringLen(value),expected,wcslen(expected));
}
static String canonical_room_value(BSTR value) {
    if(!value || SysStringLen(value)>2048 || SysStringLen(value)!=wcslen(value)) return {};
    const UINT n=SysStringLen(value);
    wchar_t canonical[2049]{};
    UINT written=0;
    for(UINT i=0;i<n;++i) {
        wchar_t ch=value[i];
        if(ch==L'\r') {
            if(i+1==n || value[++i]!=L'\n') {
                SecureZeroMemory(canonical,sizeof(canonical)); return {};
            }
            ch=L'\n';
        }
        canonical[written++]=ch;
    }
    String result(SysAllocStringLen(canonical,written));
    SecureZeroMemory(canonical,sizeof(canonical));
    return result;
}

static bool owner(HWND hwnd, DWORD &pid, const wchar_t *expected) {
    wchar_t title[128], path[1024];
    DWORD len=ARRAYSIZE(path);
    if (!hwnd || !GetWindowTextW(hwnd,title,ARRAYSIZE(title)) ||
        (expected ? wcscmp(title,expected) :
         (wcscmp(title,L"KakaoTalk") && wcscmp(title,L"카카오톡")))) return false;
    if(!GetWindowThreadProcessId(hwnd,&pid) || !pid) return false;
    HANDLE h=OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION,FALSE,pid);
    if(!h) return false;
    const BOOL ok=QueryFullProcessImageNameW(h,0,path,&len);
    CloseHandle(h);
    const wchar_t *base=ok?wcsrchr(path,L'\\'):nullptr;
    return base && (!_wcsicmp(base+1,L"KakaoTalkUI.exe") || !_wcsicmp(base+1,L"KakaoTalk.exe"));
}

// This Wine property is the precise X11 whole-window ID (not the HWND or
// Windows PID). A server-provided XID is checked locally; no public HWND
// selector is accepted. An unavailable or contradictory binding fails closed.
static unsigned long long whole_window_xid(HWND hwnd) {
    return static_cast<unsigned long long>(reinterpret_cast<uintptr_t>(
        GetPropW(hwnd,L"__wine_x11_whole_window")));
}
static bool context_xid(const wchar_t *name,unsigned long long &value) {
    wchar_t buf[16]{};
    const DWORD size=GetEnvironmentVariableW(name,buf,ARRAYSIZE(buf));
    if(!size) { value=0; return GetLastError()==ERROR_ENVVAR_NOT_FOUND; }
    if(size>=ARRAYSIZE(buf) || size>10 || wcsspn(buf,L"0123456789")!=size) return false;
    value=wcstoull(buf,nullptr,10);
    return value>0 && value<=0xffffffffULL;
}
static bool reserved_room_title(const wchar_t *title) {
    if(!title || !*title) return true;
    if(!_wcsicmp(title,L"KakaoTalk") || !wcscmp(title,L"카카오톡")) return true;
    wchar_t lower[128]{};
    if(wcslen(title)>=ARRAYSIZE(lower)) return true;
    wcscpy(lower,title);
    CharLowerBuffW(lower,static_cast<DWORD>(wcslen(lower)));
    for(const auto *part:{L"setup",L"installer",L"login",L"설치",L"로그인"})
        if(wcsstr(lower,part)) return true;
    return false;
}

struct Client {
    HWND hwnd;
    DWORD pid=0;
    const wchar_t *title;
    RECT bounds{};
    Ptr<IUIAutomation> uia;
    Ptr<IUIAutomationElement> root;
    unsigned long long expected_xid=0;
    unsigned long long main_context_xid=0;

    bool bound() const {
        return !expected_xid || (GetAncestor(hwnd,GA_ROOT)==hwnd &&
                                  whole_window_xid(hwnd)==expected_xid);
    }
    bool guard() const {
        DWORD current=0; RECT now{};
        return GetForegroundWindow()==hwnd && owner(hwnd,current,title) &&
            current==pid && bound() && GetWindowRect(hwnd,&now) && EqualRect(&now,&bounds);
    }
    bool owns(IUIAutomationElement *e) const {
        if(!e || !guard()) return false;
        // Wine's proxy can report a PID from a different identity namespace.
        // A concrete HWND is stronger evidence: use Win32 ownership directly
        // and reject a contradictory handle, even if the UIA PID matches.
        UIA_HWND native=nullptr;
        DWORD actual=0;
        if(SUCCEEDED(e->get_CurrentNativeWindowHandle(&native)) && native) {
            HWND win=reinterpret_cast<HWND>(native);
            return GetAncestor(win,GA_ROOT)==hwnd &&
                   GetWindowThreadProcessId(win,&actual) && actual==pid;
        }
        int process=0;
        if(SUCCEEDED(e->get_CurrentProcessId(&process)) && process>0 && DWORD(process)==pid) return true;

        // Windowless UIA elements have no HWND. Independently prove the
        // actual Win32 hit at the reported center is in this foreground root,
        // then confirm the exact same UIA element occupies that point.
        // This is a read-only hit test, never a coordinate click.
        RECT r{};
        if(FAILED(e->get_CurrentBoundingRectangle(&r)) ||
           r.left<bounds.left || r.top<bounds.top || r.right>bounds.right ||
           r.bottom>bounds.bottom || r.right<=r.left || r.bottom<=r.top) return false;
        POINT p{r.left+(r.right-r.left)/2,r.top+(r.bottom-r.top)/2};
        HWND hit=WindowFromPoint(p);
        if(!hit || GetAncestor(hit,GA_ROOT)!=hwnd ||
           !GetWindowThreadProcessId(hit,&actual) || actual!=pid) return false;
        IUIAutomationElement *raw=nullptr;
        if(FAILED(uia->ElementFromPoint(p,&raw)) || !raw) return false;
        Ptr<IUIAutomationElement> under(raw);
        BOOL same_element=FALSE;
        return guard() && SUCCEEDED(uia->CompareElements(e,under.get(),&same_element)) && same_element;
    }
    bool visible(IUIAutomationElement *e, RECT &r) const {
        BOOL off=TRUE;
        return owns(e) && SUCCEEDED(e->get_CurrentIsOffscreen(&off)) && !off &&
            SUCCEEDED(e->get_CurrentBoundingRectangle(&r)) &&
            r.left>=bounds.left && r.top>=bounds.top && r.right<=bounds.right &&
            r.bottom<=bounds.bottom && r.right>r.left && r.bottom>r.top;
    }
    Ptr<IUIAutomationElementArray> find(IUIAutomationElement *parent, PROPERTYID id, VARIANT value) const {
        IUIAutomationCondition *condition=nullptr;
        if(FAILED(uia->CreatePropertyCondition(id,value,&condition)) || !condition) return {};
        Ptr<IUIAutomationCondition> c(condition);
        IUIAutomationElementArray *array=nullptr;
        if(FAILED(parent->FindAll(TreeScope_Descendants,c.get(),&array))) return {};
        return Ptr<IUIAutomationElementArray>(array);
    }
    Ptr<IUIAutomationElementArray> names(IUIAutomationElement *parent,const wchar_t *name) const {
        VARIANT v; VariantInit(&v); V_VT(&v)=VT_BSTR; V_BSTR(&v)=SysAllocString(name);
        if(!V_BSTR(&v)) return {};
        auto result=find(parent,UIA_NamePropertyId,v); VariantClear(&v); return result;
    }
    Ptr<IUIAutomationElementArray> types(CONTROLTYPEID type) const {
        VARIANT v; VariantInit(&v); V_VT(&v)=VT_I4; V_I4(&v)=type;
        return find(root.get(),UIA_ControlTypePropertyId,v);
    }
};

static Ptr<IUIAutomationElement> at(IUIAutomationElementArray *a,int i) {
    IUIAutomationElement *e=nullptr;
    if(FAILED(a->GetElement(i,&e))) return {};
    return Ptr<IUIAutomationElement>(e);
}
static int count(IUIAutomationElementArray *a) {
    int n=0;
    return a && SUCCEEDED(a->get_Length(&n)) && n>=0 && n<=256?n:-1;
}
template<class T> static Ptr<T> pattern(IUIAutomationElement *e,PATTERNID id,const IID &iid) {
    T *p=nullptr;
    if(FAILED(e->GetCurrentPatternAs(id,iid,reinterpret_cast<void **>(&p)))) return {};
    return Ptr<T>(p);
}
static bool value(IUIAutomationElement *e,const wchar_t *expected) {
    auto v=pattern<IUIAutomationValuePattern>(e,UIA_ValuePatternId,IID_IUIAutomationValuePattern);
    BSTR text=nullptr;
    if(!v || FAILED(v->get_CurrentValue(&text))) return false;
    String result(text);
    return same(result.get(),expected);
}
static bool name_is(IUIAutomationElement *e,const wchar_t *expected) {
    BSTR raw=nullptr;
    if(FAILED(e->get_CurrentName(&raw))) return false;
    String text(raw);
    return same(text.get(),expected);
}
static bool invoke(const Client &c,IUIAutomationElement *e) {
    RECT r{};
    BOOL enabled=FALSE;
    if(!c.guard() || !c.visible(e,r) || FAILED(e->get_CurrentIsEnabled(&enabled)) || !enabled) return false;
    auto p=pattern<IUIAutomationInvokePattern>(e,UIA_InvokePatternId,IID_IUIAutomationInvokePattern);
    if(p) return c.guard() && SUCCEEDED(p->Invoke());
    // A tab may expose SelectionItem or a legacy action instead of Invoke.
    // Never call a second pattern after an attempted action fails.
    auto selection=pattern<IUIAutomationSelectionItemPattern>(e,UIA_SelectionItemPatternId,IID_IUIAutomationSelectionItemPattern);
    if(selection) return c.guard() && SUCCEEDED(selection->Select());
    auto legacy=pattern<IUIAutomationLegacyIAccessiblePattern>(e,UIA_LegacyIAccessiblePatternId,IID_IUIAutomationLegacyIAccessiblePattern);
    return legacy && c.guard() && SUCCEEDED(legacy->DoDefaultAction());
}

// Only the precise search edit or composer region may supply a focused value.
static Ptr<IUIAutomationElement> edit(const Client &c,bool composer) {
    auto a=c.types(UIA_EditControlTypeId);
    int n=count(a.get());
    Ptr<IUIAutomationElement> found;
    const LONG w=c.bounds.right-c.bounds.left,h=c.bounds.bottom-c.bounds.top;
    for(int i=0;i<n;i++) {
        auto e=at(a.get(),i); RECT r{};
        if(!c.visible(e.get(),r)) continue;
        const LONG x=r.left-c.bounds.left,y=r.top-c.bounds.top;
        bool in_zone=composer?(y>=h*65/100 && r.right-r.left>=w/3):
            (x>=w/5 && y>=50 && y<=108 && r.bottom-c.bounds.top<=130 && r.right-r.left>=w/8);
        BOOL enabled=FALSE,password=TRUE;
        if(!in_zone || FAILED(e->get_CurrentIsEnabled(&enabled)) || !enabled ||
           FAILED(e->get_CurrentIsPassword(&password)) || password) continue;
        auto p=pattern<IUIAutomationValuePattern>(e.get(),UIA_ValuePatternId,IID_IUIAutomationValuePattern);
        BOOL ro=TRUE;
        if(!p || FAILED(p->get_CurrentIsReadOnly(&ro)) || ro) continue;
        if(found) return {};
        found=std::move(e);
    }
    return found;
}
static bool focus_is(IUIAutomationElement *e) {
    BOOL b=FALSE;
    return e && SUCCEEDED(e->get_CurrentHasKeyboardFocus(&b)) && b;
}

// Identical enumeration to inspect_room, including windowless provider rows.
static Ptr<IUIAutomationElementArray> all_controls(const Client &c);

// Do not mistake a proxy-generated default for a reported unsupported
// property. Supported, contradictory explicit states are always a veto.
static int explicit_bool(IUIAutomationElement *e,PROPERTYID id) {
    VARIANT v; VariantInit(&v);
    int result=-1;
    if(SUCCEEDED(e->GetCurrentPropertyValueEx(id,TRUE,&v)) && V_VT(&v)==VT_BOOL)
        result=V_BOOL(&v)!=VARIANT_FALSE;
    VariantClear(&v);
    return result;
}

static bool writable_composer(IUIAutomationElement *e) {
    if(explicit_bool(e,UIA_IsEnabledPropertyId)==0 ||
       explicit_bool(e,UIA_IsPasswordPropertyId)==1 ||
       explicit_bool(e,UIA_ValueIsReadOnlyPropertyId)==1) return false;
    auto value=pattern<IUIAutomationValuePattern>(e,UIA_ValuePatternId,IID_IUIAutomationValuePattern);
    BOOL ro=FALSE;
    if(value && SUCCEEDED(value->get_CurrentIsReadOnly(&ro)) && ro) return false;
    auto legacy=pattern<IUIAutomationLegacyIAccessiblePattern>(
        e,UIA_LegacyIAccessiblePatternId,IID_IUIAutomationLegacyIAccessiblePattern);
    DWORD state=0;
    return !legacy || FAILED(legacy->get_CurrentState(&state)) ||
        !(state&(STATE_SYSTEM_READONLY|STATE_SYSTEM_PROTECTED|STATE_SYSTEM_UNAVAILABLE));
}

static bool native_composer_control_safe(HWND hwnd) {
    if(!hwnd || !IsWindowEnabled(hwnd) || !IsWindowVisible(hwnd)) return false;
    wchar_t cls[80]{};
    if(!GetClassNameW(hwnd,cls,ARRAYSIZE(cls))) return false;
    if(!_wcsicmp(cls,L"Edit") || !_wcsnicmp(cls,L"RichEdit",8)) {
        const LONG_PTR style=GetWindowLongPtrW(hwnd,GWL_STYLE);
        if(style&(ES_READONLY|ES_PASSWORD)) return false;
    }
    return true;
}

static bool room_owns_hwnd(const Client &c,HWND window) {
    DWORD pid=0;
    return window && GetAncestor(window,GA_ROOT)==c.hwnd &&
        GetWindowThreadProcessId(window,&pid) && pid==c.pid;
}

// Direct keyboard focus is not a pointer action. For a windowless virtual
// Edit, exact membership in the guarded room tree + an independent Win32
// hit to the same root/PID replace c.owns' point/element identity shortcut.
// A contradictory concrete native handle still always rejects.
static int composer_hit(const Client &c,IUIAutomationElement *e,const RECT &expected) {
    RECT rect{}; CONTROLTYPEID role=0;
    if(!c.guard() || !e || FAILED(e->get_CurrentBoundingRectangle(&rect)) ||
       !EqualRect(&rect,&expected)) return 63;
    if(FAILED(e->get_CurrentControlType(&role)) || role!=UIA_EditControlTypeId) return 75;
    UIA_HWND native=nullptr;
    if(SUCCEEDED(e->get_CurrentNativeWindowHandle(&native)) && native) {
        HWND hwnd=reinterpret_cast<HWND>(native);
        if(!room_owns_hwnd(c,hwnd)) return 69;
        if(!native_composer_control_safe(hwnd)) return 70;
    }
    const POINT center{rect.left+(rect.right-rect.left)/2,rect.top+(rect.bottom-rect.top)/2};
    const HWND hit=WindowFromPoint(center);
    if(!room_owns_hwnd(c,hit) || !c.guard()) return 69;
    return native_composer_control_safe(hit) && writable_composer(e) ? 0 : 70;
}

static HWND composer_gui_focus(const Client &c,GUITHREADINFO *observed=nullptr) {
    DWORD pid=0;
    const DWORD thread=GetWindowThreadProcessId(c.hwnd,&pid);
    GUITHREADINFO info{};
    info.cbSize=sizeof(info);
    if(!thread || pid!=c.pid || !c.guard() || !GetGUIThreadInfo(thread,&info) ||
       (info.flags&(GUI_INMOVESIZE|GUI_INMENUMODE|GUI_SYSTEMMENUMODE|GUI_POPUPMENUMODE)) ||
       !room_owns_hwnd(c,info.hwndActive) || !room_owns_hwnd(c,info.hwndFocus) ||
       !native_composer_control_safe(info.hwndFocus)) return nullptr;
    if(!c.guard()) return nullptr;
    if(observed) *observed=info;
    return info.hwndFocus;
}

// Actual keyboard/GUI caret ownership is independent from mouse hit testing.
static bool search_native_caret(const Client &c,RECT &caret) {
    GUITHREADINFO info{},next{};
    HWND window=composer_gui_focus(c,&info);
    if(!window || !room_owns_hwnd(c,info.hwndCaret) ||
       (info.hwndCaret!=window && !IsChild(window,info.hwndCaret)) ||
       !native_composer_control_safe(info.hwndCaret)) return false;
    LONG w=info.rcCaret.right-info.rcCaret.left,h=info.rcCaret.bottom-info.rcCaret.top;
    if(w<0 || w>3 || h<6 || h>32) return false;
    POINT point{info.rcCaret.left,info.rcCaret.top};
    if(!ClientToScreen(info.hwndCaret,&point)) return false;
    caret={point.x,point.y,point.x+(w?w:1),point.y+h};
    return composer_gui_focus(c,&next)==window && next.hwndCaret==info.hwndCaret &&
        EqualRect(&next.rcCaret,&info.rcCaret) && c.guard();
}

static bool focused_by_msaa(const Client &c,HWND hwnd,const RECT &expected,BSTR *read_value=nullptr) {
    if(read_value) *read_value=nullptr;
    IAccessible *raw=nullptr;
    if(FAILED(AccessibleObjectFromWindow(hwnd,OBJID_CLIENT,IID_IAccessible,
                                      reinterpret_cast<void **>(&raw))) || !raw) return false;
    Ptr<IAccessible> root(raw), child_object;
    VARIANT focus,child,role,state;
    VariantInit(&focus); VariantInit(&child); VariantInit(&role); VariantInit(&state);
    IAccessible *target=root.get();
    child.vt=VT_I4;
    child.lVal=CHILDID_SELF;
    bool ok=SUCCEEDED(root->get_accFocus(&focus));
    if(ok && focus.vt==VT_I4 && focus.lVal>=CHILDID_SELF) {
        child.lVal=focus.lVal;
    } else if(ok && focus.vt==VT_DISPATCH && focus.pdispVal) {
        IAccessible *focused=nullptr;
        ok=SUCCEEDED(focus.pdispVal->QueryInterface(IID_IAccessible,reinterpret_cast<void **>(&focused))) && focused;
        child_object.reset(focused);
        target=child_object.get();
    } else ok=false;
    LONG x=0,y=0,w=0,h=0;
    HWND reported=nullptr;
    ok=ok && SUCCEEDED(WindowFromAccessibleObject(target,&reported)) && room_owns_hwnd(c,reported) &&
        (reported==hwnd || IsChild(reported,hwnd) || IsChild(hwnd,reported)) &&
        SUCCEEDED(target->get_accRole(child,&role)) && role.vt==VT_I4 && role.lVal==ROLE_SYSTEM_TEXT &&
        SUCCEEDED(target->get_accState(child,&state)) && state.vt==VT_I4 &&
        (state.lVal&STATE_SYSTEM_FOCUSED) &&
        !(state.lVal&(STATE_SYSTEM_READONLY|STATE_SYSTEM_PROTECTED|STATE_SYSTEM_UNAVAILABLE|
                      STATE_SYSTEM_INVISIBLE|STATE_SYSTEM_OFFSCREEN)) &&
         SUCCEEDED(target->accLocation(&x,&y,&w,&h,child)) &&
         x==expected.left && y==expected.top && w==expected.right-expected.left && h==expected.bottom-expected.top;
    // The search-value caller already verified its exact Win32 field and
    // foreground. Only that caller requests a value; composer focus checks
    // still never read this property.
    if(ok && read_value && c.guard()) {
        BSTR value=nullptr;
        if(SUCCEEDED(target->get_accValue(child,&value)) && c.guard())
            *read_value=value;
        else SysFreeString(value);
    }
    VariantClear(&focus); VariantClear(&role); VariantClear(&state);
    return ok;
}

// A Qt/Wine provider may return a UIA container rather than the focused
// child. Only an actual ancestor wrapper is an acceptable omission. A
// different Edit, sibling or unrelated control is explicit contradiction.
static bool is_focused_wrapper(const Client &c,IUIAutomationElement *candidate,IUIAutomationElement *focused) {
    CONTROLTYPEID role=0;
    if(FAILED(focused->get_CurrentControlType(&role)) ||
       !(role==UIA_WindowControlTypeId || role==UIA_PaneControlTypeId ||
         role==UIA_CustomControlTypeId || role==UIA_GroupControlTypeId)) return false;
    IUIAutomationTreeWalker *raw=nullptr;
    if(FAILED(c.uia->get_RawViewWalker(&raw)) || !raw) return false;
    Ptr<IUIAutomationTreeWalker> walk(raw);
    candidate->AddRef();
    Ptr<IUIAutomationElement> child(candidate);
    for(int attempt=0;attempt<16 && c.guard();++attempt) {
        IUIAutomationElement *parent=nullptr;
        if(FAILED(walk->GetParentElement(child.get(),&parent)) || !parent) return false;
        Ptr<IUIAutomationElement> ancestor(parent);
        BOOL equal=FALSE;
        if(FAILED(c.uia->CompareElements(ancestor.get(),focused,&equal))) return false;
        if(equal) return true;
        if(FAILED(c.uia->CompareElements(ancestor.get(),c.root.get(),&equal)) || equal) return false;
        child=std::move(ancestor);
    }
    return false;
}

static bool caret_in_composer(const Client &c,const GUITHREADINFO &info,const RECT &rect,bool keyboard_only=false) {
    if(!room_owns_hwnd(c,info.hwndCaret) ||
       (info.hwndCaret!=info.hwndFocus && !IsChild(info.hwndFocus,info.hwndCaret)) ||
       !native_composer_control_safe(info.hwndCaret)) return false;
    LONG w=info.rcCaret.right-info.rcCaret.left,h=info.rcCaret.bottom-info.rcCaret.top;
    if(w<0 || w>8 || h<6 || h>52) return false;
    POINT point{info.rcCaret.left,info.rcCaret.top};
    if(!ClientToScreen(info.hwndCaret,&point) || point.x<rect.left || point.y<rect.top ||
       point.x+ (w?w:1)>rect.right || point.y+h>rect.bottom) return false;
    if(!keyboard_only && !room_owns_hwnd(c,WindowFromPoint(point))) return false;
    GUITHREADINFO next{};
    return composer_gui_focus(c,&next)==info.hwndFocus && next.hwndCaret==info.hwndCaret &&
        EqualRect(&next.rcCaret,&info.rcCaret) && c.guard();
}

// 1=exact UIA, 2=exact MSAA Edit, 3=exact-Edit-contained Win32 caret.
// Every alternative corroborates the guarded room's native GUI focus.
static int composer_focused(const Client &c,IUIAutomationElement *candidate,const RECT &rect,bool keyboard_only=false) {
    GUITHREADINFO info{};
    HWND hwnd=composer_gui_focus(c,&info);
    if(!hwnd) return 0;
    UIA_HWND native=nullptr;
    if(SUCCEEDED(candidate->get_CurrentNativeWindowHandle(&native)) && native) {
        HWND target=reinterpret_cast<HWND>(native);
        if(!room_owns_hwnd(c,target) || (target!=hwnd && !IsChild(target,hwnd))) return 0;
    }
    IUIAutomationElement *raw=nullptr;
    if(SUCCEEDED(c.uia->GetFocusedElement(&raw)) && raw) {
        Ptr<IUIAutomationElement> focused(raw);
        BOOL equal=FALSE;
        if(SUCCEEDED(c.uia->CompareElements(candidate,focused.get(),&equal))) {
            if(equal) return composer_gui_focus(c)==hwnd?1:0;
            if(!is_focused_wrapper(c,candidate,focused.get())) return 0;
        }
    }
    if(focused_by_msaa(c,hwnd,rect) && composer_gui_focus(c)==hwnd) return 2;
    return caret_in_composer(c,info,rect,keyboard_only)?3:0;
}

// Send the click messages only to the target under the exact Edit midpoint;
// never move/click the X11 pointer and never deliver a key, paste or send.
template<class Ready> static int click_room_native_point(const Client &c,POINT p,Ready ready) {
    const HWND hit=WindowFromPoint(p);
    POINT down=p;
    RECT client{};
    if(!ready() || !room_owns_hwnd(c,hit) ||
       !ScreenToClient(hit,&down) || !GetClientRect(hit,&client) || !PtInRect(&client,down) ||
       down.x>32767 || down.y>32767 || WindowFromPoint(p)!=hit || !c.guard()) return 76;
    const LPARAM where=MAKELPARAM(down.x,down.y);
    DWORD_PTR ignored=0;
    const UINT flags=SMTO_ABORTIFHUNG|SMTO_BLOCK|SMTO_ERRORONEXIT;
    if(!SendMessageTimeoutW(hit,WM_LBUTTONDOWN,MK_LBUTTON,where,flags,400,&ignored)) return 77;
    POINT up=p;
    if(!ready() || WindowFromPoint(p)!=hit ||
       !room_owns_hwnd(c,hit) || !ScreenToClient(hit,&up) ||
       !GetClientRect(hit,&client) || !PtInRect(&client,up) ||
       up.x!=down.x || up.y!=down.y || !c.guard() ||
       !SendMessageTimeoutW(hit,WM_LBUTTONUP,0,where,flags,400,&ignored)) return 79;
    return 0;
}

static int focus_composer_at_hit(const Client &c,IUIAutomationElement *candidate,const RECT &rect) {
    const POINT p{rect.left+(rect.right-rect.left)/2,rect.top+(rect.bottom-rect.top)/2};
    return click_room_native_point(c,p,[&] { return !composer_hit(c,candidate,rect); });
}

static int native_focus_composer(const Client &c,const RECT &rect,bool set_focus);

static int composer_focus(const Client &c,const wchar_t *encoded,bool set_focus) {
    RECT rect{};
    wchar_t trailing=0;
    if(!encoded || wcslen(encoded)>48 ||
       swscanf(encoded,L"%ld,%ld,%ld,%ld%lc",&rect.left,&rect.top,&rect.right,&rect.bottom,&trailing)!=4)
        return 63;
    const LONG width=c.bounds.right-c.bounds.left,height=c.bounds.bottom-c.bounds.top;
    if(rect.left<c.bounds.left || rect.top<c.bounds.top || rect.right>c.bounds.right ||
       rect.bottom>c.bounds.bottom || rect.right<=rect.left || rect.bottom<=rect.top ||
       rect.right-rect.left<width/3 || rect.bottom-rect.top<17 ||
       rect.top-c.bounds.top<height*60/100) return 63;
    auto edits=all_controls(c);
    const int n=count(edits.get());
    Ptr<IUIAutomationElement> candidate;
    bool other_role=false;
    for(int i=0;i<n;++i) {
        auto e=at(edits.get(),i);
        RECT current{};
        if(!e || FAILED(e->get_CurrentBoundingRectangle(&current)) || !EqualRect(&current,&rect)) continue;
        CONTROLTYPEID role=0;
        if(FAILED(e->get_CurrentControlType(&role)) || role!=UIA_EditControlTypeId) {
            other_role=true;
            continue;
        }
        if(candidate) return 68;
        candidate=std::move(e);
    }
    if(!candidate) return other_role?75:native_focus_composer(c,rect,set_focus);
    if(rect.top-c.bounds.top<height*65/100) return 63;
    if(int reason=composer_hit(c,candidate.get(),rect)) return reason;
    int verified=composer_focused(c,candidate.get(),rect);
    bool targeted=false;
    if(!verified && set_focus) {
        if(explicit_bool(candidate.get(),UIA_IsKeyboardFocusablePropertyId)==0) return 74;
        if(int reason=composer_hit(c,candidate.get(),rect)) return reason;
        if(FAILED(candidate->SetFocus())) {
            if(int reason=focus_composer_at_hit(c,candidate.get(),rect)) return reason;
            targeted=true;
        }
        for(int attempt=0;attempt<3 && !verified;++attempt) {
            if(attempt) Sleep(40);
            verified=composer_focused(c,candidate.get(),rect);
        }
    }
    if(!verified) return targeted?78:(composer_gui_focus(c)?66:71);
    if(int reason=composer_hit(c,candidate.get(),rect)) return targeted?78:reason;
    verified=composer_focused(c,candidate.get(),rect);
    if(!verified) return targeted?78:66;
    if(verified==1) puts(targeted?"focused_exact_uia_targeted":"focused_exact_uia");
    else if(verified==2) puts(targeted?"focused_exact_msaa_targeted":"focused_exact_msaa");
    else puts(targeted?"focused_exact_caret_targeted":"focused_exact_caret");
    return 0;
}
// Native UIA can expose a name through LegacyIAccessible even when the
// UIA Name is empty. Never substitute a different non-empty name.
static String accessible_name(IUIAutomationElement *e) {
    BSTR raw=nullptr;
    if(SUCCEEDED(e->get_CurrentName(&raw)) && raw && SysStringLen(raw))
        return String(raw);
    SysFreeString(raw); raw=nullptr;
    auto legacy=pattern<IUIAutomationLegacyIAccessiblePattern>(e,UIA_LegacyIAccessiblePatternId,IID_IUIAutomationLegacyIAccessiblePattern);
    if(legacy && SUCCEEDED(legacy->get_CurrentName(&raw))) return String(raw);
    SysFreeString(raw); return {};
}

// Wine extension in native/patches/wine-11.8-edit.patch. It asks the bound Qt
// ITextProvider for this exact Edit's document, without using focus or Name.
static constexpr PROPERTYID edit_document_property=51001;

static String edit_document(IUIAutomationElement *e) {
    VARIANT v; VariantInit(&v);
    String result;
    if(e->GetCurrentPropertyValueEx(edit_document_property,TRUE,&v)==S_OK &&
       V_VT(&v)==VT_BSTR && V_BSTR(&v) && SysStringLen(V_BSTR(&v))<=2048)
        result.reset(SysAllocStringLen(V_BSTR(&v),SysStringLen(V_BSTR(&v))));
    VariantClear(&v);
    return result;
}

// Read UIA Value, then accessibility fallback providers; never OCR.
static String accessible_value(IUIAutomationElement *e) {
    VARIANT property; VariantInit(&property);
    if(SUCCEEDED(e->GetCurrentPropertyValueEx(UIA_ValueValuePropertyId,TRUE,&property)) &&
       V_VT(&property)==VT_BSTR && V_BSTR(&property)) {
        String value(SysAllocStringLen(V_BSTR(&property),SysStringLen(V_BSTR(&property))));
        VariantClear(&property);
        if(value) return value;
    } else VariantClear(&property);
    BSTR raw=nullptr;
    auto modern=pattern<IUIAutomationValuePattern>(e,UIA_ValuePatternId,IID_IUIAutomationValuePattern);
    if(modern && SUCCEEDED(modern->get_CurrentValue(&raw)) && raw) return String(raw);
    SysFreeString(raw); raw=nullptr;
    auto legacy=pattern<IUIAutomationLegacyIAccessiblePattern>(e,UIA_LegacyIAccessiblePatternId,IID_IUIAutomationLegacyIAccessiblePattern);
    if(legacy && SUCCEEDED(legacy->get_CurrentValue(&raw)) && raw && SysStringLen(raw)) return String(raw);
    SysFreeString(raw); raw=nullptr;
    auto text=pattern<IUIAutomationTextPattern>(e,UIA_TextPatternId,IID_IUIAutomationTextPattern);
    if(text) {
        IUIAutomationTextRange *range_raw=nullptr;
        if(SUCCEEDED(text->get_DocumentRange(&range_raw)) && range_raw) {
            Ptr<IUIAutomationTextRange> range(range_raw);
            if(SUCCEEDED(range->GetText(2048,&raw)) && raw) return String(raw);
            SysFreeString(raw);
        }
    }
    return {};
}

static bool chat_name(BSTR n) {
    if(!n || SysStringLen(n)!=wcslen(n)) return false;
    if(same(n,L"채팅") || same(n,L"채팅 탭") || same(n,L"채팅 목록") ||
       same(n,L"채팅목록") || same(n,L"Chats") || same(n,L"Chat")) return true;
    // An unread-count suffix can be part of a tab's accessible name.
    if(wcsncmp(n,L"채팅",2)) return false;
    bool digit=false, decoration=false;
    for(const wchar_t *p=n+2;*p;p++) {
        if(*p>=L'0' && *p<=L'9') digit=true;
        else if(*p==L'▼'||*p==L'▾') decoration=true;
        else if(*p!=L' ' && *p!=L'(' && *p!=L')') return false;
    }
    return digit||decoration;
}
static bool friends_name(BSTR n) {
    return same(n,L"친구")||same(n,L"친구 탭")||same(n,L"친구 목록")||
           same(n,L"친구목록")||same(n,L"Friends");
}
static bool search_name(BSTR n) {
    return same(n,L"검색")||same(n,L"통합검색 Ctrl+F")||same(n,L"검색하기")||same(n,L"검색 버튼")||
           same(n,L"채팅 검색")||same(n,L"채팅방 검색")||same(n,L"채팅방검색")||
           same(n,L"채팅방 검색하기")||same(n,L"채팅 검색하기")||
           same(n,L"채팅방 찾기")||same(n,L"대화 검색")||same(n,L"채팅방 참여자 검색")||
           same(n,L"Search")||same(n,L"Search chats")||same(n,L"Find chat");
}
// Do not confuse a UIA default empty string with a provider's real empty Name.
// This route reads Name (never Value), and only exports public interface labels.
struct DiagnosticName {
    const char *state="blocked_policy";
    const char *source=nullptr;
    String text;
};
using NameFilter=bool(*)(BSTR);

static bool public_main_name(BSTR value) {
    return chat_name(value)||friends_name(value)||search_name(value)||
        same(value,L"더보기")||same(value,L"설정")||same(value,L"새 채팅")||
        same(value,L"오픈채팅")||same(value,L"새로운 채팅")||
        same(value,L"채팅방, 참여자 검색")||same(value,L"채팅방 및 참여자 검색")||
        same(value,L"More")||same(value,L"Settings")||same(value,L"New chat")||
        same(value,L"Open Chat");
}

// Room diagnostics disclose only fixed UI labels, never the conversation
// body, participant labels, draft content or any input Value.
static bool public_room_name(BSTR value) {
    return search_name(value)||same(value,L"전송")||same(value,L"Send")||
        same(value,L"파일 첨부")||same(value,L"사진")||same(value,L"이모티콘")||
        same(value,L"메시지 입력")||same(value,L"메시지 입력창")||
        same(value,L"Attach file")||same(value,L"Photo")||same(value,L"Emoticon")||
        same(value,L"Type a message")||same(value,L"닫기")||same(value,L"Close");
}

static bool diagnostic_room_slot(LONG y,LONG w,LONG h,LONG width,LONG height,CONTROLTYPEID type) {
    if(type==UIA_EditControlTypeId) return y>=height*65/100 && w>=width/3;
    return type==UIA_ButtonControlTypeId && (y<=76 || y>=height*65/100) &&
           w>=10 && w<=width*2/3 && h>=10 && h<=80;
}

static bool bounded_ordinary_name(BSTR value) {
    const UINT n=SysStringLen(value);
    if(!value || !n || n>2048) return false;
    // Name is a length-delimited BSTR, not an action string. Ordinary format
    // marks, spaces and controls (including embedded NUL) are serialized as
    // literal JSON escapes. Only malformed UTF-16 or excessive length fails.
    for(UINT i=0;i<n;i++) {
        const unsigned ch=value[i];
        if(ch>=0xd800 && ch<=0xdbff) {
            if(++i>=n || value[i]<0xdc00 || value[i]>0xdfff) return false;
        } else if(ch>=0xdc00 && ch<=0xdfff) return false;
    }
    return true;
}

// The old action-label restriction remains exact: no NUL, C0/C1 controls
// apart from tab/newline/CR, no malformed UTF-16 or overlength.
static bool diagnostic_list_name(BSTR value) {
    if(!value || SysStringLen(value)>128 || !bounded_ordinary_name(value) ||
       SysStringLen(value)!=wcslen(value)) return false;
    for(UINT i=0;i<SysStringLen(value);++i) {
        unsigned ch=value[i];
        if((ch<32 && ch!=9 && ch!=10 && ch!=13) || (ch>=127 && ch<=159)) return false;
    }
    return true;
}

static bool public_login_field_name(BSTR value) {
    return same(value,L"카카오계정")||same(value,L"카카오 계정")||
        same(value,L"카카오계정 (이메일 또는 전화번호)")||same(value,L"카카오계정(이메일 또는 전화번호)")||
        same(value,L"이메일 또는 전화번호")||same(value,L"아이디")||same(value,L"비밀번호")||
        same(value,L"Kakao Account")||same(value,L"Email or phone number")||same(value,L"Password");
}

static DiagnosticName diagnostic_name(IUIAutomationElement *e,NameFilter allowed,UINT limit=128) {
    BSTR raw=nullptr;
    const HRESULT name_status=e->get_CurrentName(&raw);
    String name(raw);
    const auto disclose=[&](String str,const char *source) -> DiagnosticName {
        if(SysStringLen(str.get())>limit || !allowed(str.get())) return {"blocked_policy",source,{}};
        return {"read",source,std::move(str)};
    };
    if(name_status==S_OK && name && SysStringLen(name.get())) return disclose(std::move(name),"uia_current_name");
    VARIANT explicit_name; VariantInit(&explicit_name);
    const bool uia_empty=name_status==S_OK &&
        e->GetCurrentPropertyValueEx(UIA_NamePropertyId,TRUE,&explicit_name)==S_OK &&
        V_VT(&explicit_name)==VT_BSTR && V_BSTR(&explicit_name) && !SysStringLen(V_BSTR(&explicit_name));
    VariantClear(&explicit_name);
    raw=nullptr;
    auto legacy=pattern<IUIAutomationLegacyIAccessiblePattern>(e,UIA_LegacyIAccessiblePatternId,IID_IUIAutomationLegacyIAccessiblePattern);
    const HRESULT legacy_status=legacy?legacy->get_CurrentName(&raw):E_NOTIMPL;
    String legacy_name(raw);
    if(legacy_status==S_OK && legacy_name && SysStringLen(legacy_name.get()))
        return disclose(std::move(legacy_name),"legacy_iaccessible");
    if(uia_empty) return {"empty","uia_current_name",{}};
    if(legacy_status==S_OK && legacy_name) return {"empty","legacy_iaccessible",{}};
    return {"unavailable",nullptr,{}};
}

static void write_diagnostic_name(int id,const DiagnosticName &n) {
    std::printf("{\"id\":%d,\"status\":\"%s\",\"source\":",id,n.state);
    if(n.source) std::printf("\"%s\"",n.source); else std::printf("null");
    std::printf(",\"name\":");
    if(n.text || !strcmp(n.state,"empty")) {
        std::putchar('"');
        for(UINT j=0;n.text && j<SysStringLen(n.text.get());++j)
            std::printf("\\u%04x",unsigned(n.text.get()[j]));
        std::putchar('"');
    } else std::printf("null");
    std::putchar('}');
}

static int actions(IUIAutomationElement *e) {
    return (pattern<IUIAutomationInvokePattern>(e,UIA_InvokePatternId,IID_IUIAutomationInvokePattern)?1:0) |
           (pattern<IUIAutomationSelectionItemPattern>(e,UIA_SelectionItemPatternId,IID_IUIAutomationSelectionItemPattern)?2:0) |
           (pattern<IUIAutomationLegacyIAccessiblePattern>(e,UIA_LegacyIAccessiblePatternId,IID_IUIAutomationLegacyIAccessiblePattern)?4:0);
}
static Ptr<IUIAutomationElementArray> all_controls(const Client &c) {
    IUIAutomationCondition *raw=nullptr;
    if(FAILED(c.uia->CreateTrueCondition(&raw)) || !raw) return {};
    Ptr<IUIAutomationCondition> condition(raw);
    IUIAutomationElementArray *items=nullptr;
    if(FAILED(c.root->FindAll(TreeScope_Descendants,raw,&items))) return {};
    return Ptr<IUIAutomationElementArray>(items);
}
// The sidebar remains near its normal width even if the Chats pane grows.
static LONG chat_rail(LONG width) {
    return width/7<68 ? width/7 : 68;
}

// The convenience visibility getter is unavailable in Wine 11.8. Ask
// for an explicit provider value, never presume unsupported means visible.
static bool owned_public_header_visible(const Client &c,IUIAutomationElement *e,const RECT &r,
                                        bool &visibility_unknown) {
    if(!c.owns(e) || r.left<c.bounds.left || r.top<c.bounds.top ||
       r.right>c.bounds.right || r.bottom>c.bounds.bottom || IsRectEmpty(&r)) return false;
    const POINT center{r.left+(r.right-r.left)/2,r.top+(r.bottom-r.top)/2};
    if(!room_owns_hwnd(c,WindowFromPoint(center)) || !c.guard()) return false;
    const int off=explicit_bool(e,UIA_IsOffscreenPropertyId);
    if(off<0) visibility_unknown=true;
    return off==0;
}

// Diagnostics may identify a public rail label even when Wine cannot prove
// an actionable UIA element. The row must descend from the foreground root,
// hit the current native window, and never contradict any concrete UIA HWND.
static bool diagnostic_public_hit(const Client &c,IUIAutomationElement *e,const RECT &r) {
    if(!c.guard() || r.left<c.bounds.left || r.top<c.bounds.top || r.right>c.bounds.right ||
       r.bottom>c.bounds.bottom || IsRectEmpty(&r) || explicit_bool(e,UIA_IsOffscreenPropertyId)==1) return false;
    UIA_HWND native=nullptr;
    if(SUCCEEDED(e->get_CurrentNativeWindowHandle(&native)) && native &&
       !room_owns_hwnd(c,reinterpret_cast<HWND>(native))) return false;
    const POINT p{r.left+(r.right-r.left)/2,r.top+(r.bottom-r.top)/2};
    return room_owns_hwnd(c,WindowFromPoint(p)) && c.guard();
}

static bool diagnostic_rail(LONG x,LONG y,LONG w,LONG h,LONG width,CONTROLTYPEID type) {
    return (type==UIA_TabItemControlTypeId||type==UIA_ButtonControlTypeId) &&
            x>=0 && x<chat_rail(width) && y>=0 && y<150 && w>=10 && w<=68 && h>=10 && h<=72;
}

static bool diagnostic_public_slot(LONG x,LONG y,LONG w,LONG h,LONG width,CONTROLTYPEID type) {
    if(diagnostic_rail(x,y,w,h,width,type)) return true;
    const bool public_role=type==UIA_ButtonControlTypeId||type==UIA_TextControlTypeId||
       type==UIA_HeaderControlTypeId||type==UIA_HeaderItemControlTypeId||type==UIA_TabItemControlTypeId||
       type==UIA_EditControlTypeId;
    return public_role && x>=chat_rail(width) && y>=0 && y<=100 && h>=4 && h<=48 && w<=width*2/3;
}

static bool named_signed_in_rail(const Client &c,IUIAutomationElementArray *all) {
    const LONG width=c.bounds.right-c.bounds.left;
    int friends=0,chats=0;
    for(int i=0;i<count(all);++i) {
        auto e=at(all,i); RECT r{}; CONTROLTYPEID type=0;
        if(!e || FAILED(e->get_CurrentBoundingRectangle(&r)) || FAILED(e->get_CurrentControlType(&type)) ||
           !diagnostic_rail(r.left-c.bounds.left,r.top-c.bounds.top,r.right-r.left,r.bottom-r.top,width,type) ||
           !diagnostic_public_hit(c,e.get(),r)) continue;
        const auto n=accessible_name(e.get());
        if(friends_name(n.get())) ++friends;
        if(chat_name(n.get())) ++chats;
    }
    // Both distinct tabs within the same foreground main window, not a page
    // title alone (login may share the title).
    return friends==1 && chats==1 && c.guard();
}

static bool exact_diagnostic_hit(const Client &c,IUIAutomationElement *e,const RECT &r) {
    if(!diagnostic_public_hit(c,e,r)) return false;
    if(explicit_bool(e,UIA_IsOffscreenPropertyId)==0 && c.owns(e)) return true;
    const POINT p{r.left+(r.right-r.left)/2,r.top+(r.bottom-r.top)/2};
    IUIAutomationElement *raw=nullptr;
    if(FAILED(c.uia->ElementFromPoint(p,&raw)) || !raw) return false;
    Ptr<IUIAutomationElement> under(raw);
    BOOL identical=FALSE;
    return c.guard() && SUCCEEDED(c.uia->CompareElements(e,under.get(),&identical)) && identical;
}

enum DiagnosticTarget { NoTarget, FriendsTab, ChatsTab, SearchButton, SearchEdit, ListRow };
static const char *target_name(DiagnosticTarget kind) {
    switch(kind) {
        case FriendsTab:return "friends_tab";
        case ChatsTab:return "chats_tab";
        case SearchButton:return "search_button";
        case SearchEdit:return "search_edit";
        case ListRow:return "list_item";
        default:return "none";
    }
}
static DiagnosticTarget diagnostic_target(const Client &c,IUIAutomationElement *e,const RECT &r,
                                          CONTROLTYPEID type,bool list_row,BSTR label) {
    const LONG x=r.left-c.bounds.left, y=r.top-c.bounds.top, w=r.right-r.left, h=r.bottom-r.top;
    const LONG width=c.bounds.right-c.bounds.left;
    if(!diagnostic_public_hit(c,e,r) || explicit_bool(e,UIA_IsEnabledPropertyId)==0 ||
       explicit_bool(e,UIA_IsPasswordPropertyId)==1) return NoTarget;
    if(diagnostic_rail(x,y,w,h,width,type)) {
        if(friends_name(label)) return FriendsTab;
        if(chat_name(label)) return ChatsTab;
    }
    if(type==UIA_ButtonControlTypeId && x>=chat_rail(width) && y>=0 && y<=76 &&
       w>=12 && w<=72 && h>=12 && h<=64 && search_name(label)) return SearchButton;
    if(type==UIA_EditControlTypeId && x>=chat_rail(width) && 58<=y && y<=125 &&
       h>=12 && h<=48 && w>=(width/8<120?width/8:120) &&
       explicit_bool(e,UIA_IsPasswordPropertyId)==0 &&
       explicit_bool(e,UIA_ValueIsReadOnlyPropertyId)!=1 && exact_diagnostic_hit(c,e,r)) return SearchEdit;
    if(list_row && label && diagnostic_list_name(label) && exact_diagnostic_hit(c,e,r)) return ListRow;
    return NoTarget;
}

// Read only the exact previously authorized public rail target. Wine may
// lose broad signed-in Name scope when a sibling's hover surface temporarily
// covers that sibling. That must not grant access to any other Name or value.
// A current exact target and both unique rail identities are still mandatory;
// only the TARGET's native hit, actual mouse point, and idle state authorize
// this fixed receipt. No click/key/focus/selection occurs in this helper.
static int probe_public_tab_hit(const Client &c,const wchar_t *name,const wchar_t *spec) {
    const auto reply=[](const char *value) { puts(value); return 0; };
    const bool friends=!wcscmp(name,L"친구");
    if(!friends && wcscmp(name,L"채팅")) return reply("invalid_target");
    RECT expected{}; int role=0; wchar_t extra=0;
    if(!spec || wcslen(spec)>72 || swscanf(spec,L"%ld,%ld,%ld,%ld,%d%lc",&expected.left,&expected.top,
       &expected.right,&expected.bottom,&role,&extra)!=5 ||
       (role!=UIA_TabItemControlTypeId && role!=UIA_ButtonControlTypeId) || IsRectEmpty(&expected))
        return reply("invalid_target");
    const LONG width=c.bounds.right-c.bounds.left;
    if(!c.guard() || !diagnostic_rail(expected.left-c.bounds.left,expected.top-c.bounds.top,
          expected.right-expected.left,expected.bottom-expected.top,width,role) ||
       expected.right>c.bounds.right || expected.bottom>c.bounds.bottom) return reply("target_unverified");
    auto all=all_controls(c);
    if(count(all.get())<0) return reply("target_unverified");
    int friend_count=0,chat_count=0;
    RECT fr{},cr{};
    Ptr<IUIAutomationElement> target;
    for(int i=0;i<count(all.get());++i) {
        auto e=at(all.get(),i); RECT r{}; CONTROLTYPEID type=0;
        if(!e || FAILED(e->get_CurrentBoundingRectangle(&r)) || FAILED(e->get_CurrentControlType(&type)) ||
           !diagnostic_rail(r.left-c.bounds.left,r.top-c.bounds.top,r.right-r.left,r.bottom-r.top,width,type) ||
           r.right>c.bounds.right || r.bottom>c.bounds.bottom) continue;
        auto label=accessible_name(e.get());
        const bool is_friends=same(label.get(),L"친구"), is_chats=same(label.get(),L"채팅");
        // Never silently select a known alternate/suffixed or duplicate tab.
        if((!is_friends && friends_name(label.get())) || (!is_chats && chat_name(label.get())))
            return reply("ambiguous_target");
        if(!is_friends && !is_chats) continue;
        UIA_HWND native=nullptr;
        if((SUCCEEDED(e->get_CurrentNativeWindowHandle(&native)) && native &&
            !room_owns_hwnd(c,reinterpret_cast<HWND>(native))) ||
           explicit_bool(e.get(),UIA_IsOffscreenPropertyId)==1 ||
           explicit_bool(e.get(),UIA_IsPasswordPropertyId)==1) return reply("target_unverified");
        if(is_friends) { ++friend_count; fr=r; }
        if(is_chats) { ++chat_count; cr=r; }
        if((friends?is_friends:is_chats) && type==role && EqualRect(&r,&expected)) target=std::move(e);
    }
    RECT overlap{};
    if(friend_count!=1 || chat_count!=1 || IntersectRect(&overlap,&fr,&cr) || !target)
        return reply("ambiguous_target");
    const POINT point{expected.left+(expected.right-expected.left)/2,
                      expected.top+(expected.bottom-expected.top)/2};
    auto fresh=[&]() {
        POINT p{}; RECT r{}; CONTROLTYPEID type=0;
        GUITHREADINFO gui{}; gui.cbSize=sizeof(gui);
        const DWORD thread=GetWindowThreadProcessId(c.hwnd,nullptr);
        const auto label=accessible_name(target.get());
        return c.guard() && GetCursorPos(&p) && p.x==point.x && p.y==point.y &&
            thread && GetGUIThreadInfo(thread,&gui) && !gui.hwndCapture && !gui.hwndMenuOwner &&
            !(gui.flags&(GUI_INMOVESIZE|GUI_INMENUMODE|GUI_SYSTEMMENUMODE|GUI_POPUPMENUMODE)) &&
            !(GetAsyncKeyState(VK_LBUTTON)&0x8000) && !(GetAsyncKeyState(VK_RBUTTON)&0x8000) &&
            !(GetAsyncKeyState(VK_MBUTTON)&0x8000) && !(GetAsyncKeyState(VK_XBUTTON1)&0x8000) &&
            !(GetAsyncKeyState(VK_XBUTTON2)&0x8000) &&
            SUCCEEDED(target->get_CurrentBoundingRectangle(&r)) && EqualRect(&r,&expected) &&
            SUCCEEDED(target->get_CurrentControlType(&type)) && type==role && same(label.get(),name) &&
            diagnostic_target(c,target.get(),r,type,false,label.get())==(friends?FriendsTab:ChatsTab) && c.guard();
    };
    return reply(fresh()?"tab_target_verified":"target_unverified");
}

static std::vector<RECT> diagnostic_lists(const Client &c,IUIAutomationElementArray *all) {
    std::vector<RECT> lists;
    const LONG width=c.bounds.right-c.bounds.left;
    for(int i=0;i<count(all);++i) {
        auto item=at(all,i);
        CONTROLTYPEID type=0; RECT rect{};
        if(item && SUCCEEDED(item->get_CurrentBoundingRectangle(&rect)) &&
           rect.left>=c.bounds.left+chat_rail(width) && rect.top>=c.bounds.top+75 &&
           SUCCEEDED(item->get_CurrentControlType(&type)) &&
           (type==UIA_ListControlTypeId || type==UIA_DataGridControlTypeId) &&
           diagnostic_public_hit(c,item.get(),rect))
            lists.push_back(rect);
    }
    return lists;
}
// Read-only Name scope: the element comes from ElementFromHandle(c.hwnd)
// -> FindAll(TreeScope_Descendants), NOT a desktop/point lookup.  A Wine
// windowless row may have no PID, HWND or usable hit-test provider.  That
// does not make its Name unreadable.  Check the exact foreground root and
// geometry, and reject positive evidence of a foreign HWND or offscreen /
// password node.  Do not use this for any mouse, keyboard or input action.
static bool scoped_diagnostic_name_member(const Client &c,IUIAutomationElement *e,const RECT &r) {
    if(!e || !c.expected_xid || !c.guard() || IsRectEmpty(&r) ||
       r.left<c.bounds.left || r.top<c.bounds.top ||
       r.right>c.bounds.right || r.bottom>c.bounds.bottom ||
       explicit_bool(e,UIA_IsOffscreenPropertyId)==1 ||
       explicit_bool(e,UIA_IsPasswordPropertyId)==1) return false;
    UIA_HWND native=nullptr;
    if(SUCCEEDED(e->get_CurrentNativeWindowHandle(&native)) && native)
        return room_owns_hwnd(c,reinterpret_cast<HWND>(native)) && c.guard();
    // A real foreign provider PID is contradictory. Wine can instead report
    // its UIA proxy PID (also on this root), or omit the PID altogether.
    int pid=0,root_pid=0;
    if(SUCCEEDED(e->get_CurrentProcessId(&pid)) && pid>0 && DWORD(pid)!=c.pid &&
       !(SUCCEEDED(c.root->get_CurrentProcessId(&root_pid)) && root_pid>0 && root_pid==pid))
        return false;
    return c.guard();
}

// Read-only Name can use independently scoped root membership even where
// Wine cannot produce a hit or actionable provider. Never query Edit Value.
static bool ordinary_name_member(const Client &c,IUIAutomationElement *e,const RECT &r,
                                 CONTROLTYPEID role,bool list_proven=false) {
    const bool ordinary=role==UIA_ButtonControlTypeId || role==UIA_TabItemControlTypeId ||
        role==UIA_TextControlTypeId || role==UIA_HeaderControlTypeId || role==UIA_HeaderItemControlTypeId;
    const bool list=list_proven && (role==UIA_ListItemControlTypeId || role==UIA_DataItemControlTypeId);
    RECT current{}; CONTROLTYPEID actual=0;
    if(!(ordinary || list) || !scoped_diagnostic_name_member(c,e,r) ||
       FAILED(e->get_CurrentBoundingRectangle(&current)) || !EqualRect(&current,&r) ||
       FAILED(e->get_CurrentControlType(&actual)) || actual!=role) return false;
    BOOL off=TRUE,password=TRUE;
    const HRESULT off_hr=e->get_CurrentIsOffscreen(&off);
    const HRESULT pwd_hr=e->get_CurrentIsPassword(&password);
    if((off_hr==S_OK && off) || (pwd_hr==S_OK && password)) return false;
    // List descendants were already scoped to the current visible list.
    // For a generic static label require positive display/nonpassword
    // evidence, not merely absence of a real provider property.
    if(!list && ((explicit_bool(e,UIA_IsOffscreenPropertyId)!=0 && off_hr!=S_OK) ||
                (explicit_bool(e,UIA_IsPasswordPropertyId)!=0 && pwd_hr!=S_OK))) return false;
    auto legacy=pattern<IUIAutomationLegacyIAccessiblePattern>(e,UIA_LegacyIAccessiblePatternId,IID_IUIAutomationLegacyIAccessiblePattern);
    DWORD state=0;
    if(legacy && legacy->get_CurrentState(&state)==S_OK &&
       state&(STATE_SYSTEM_PROTECTED|STATE_SYSTEM_INVISIBLE|STATE_SYSTEM_OFFSCREEN)) return false;
    // This is a noneditable role's Name, not its Value or Text. A disabled
    // label or unsupported/writable Value property does not make its name
    // private. Password/hidden/foreign checks above remain mandatory.
    return c.guard();
}

// General signed-in labels are not filtered by textual words or numbers.
// Authentication context is gated independently; actual password inputs
// are not sampled for a raw Name.
static bool ordinary_nonsecret_name(BSTR text) {
    return bounded_ordinary_name(text);
}

// Positive native secure-field evidence, without reading any input value.
// Only an actual same-root Edit/RichEdit child with exact rectangle and
// ES_PASSWORD, or a same-root protected Legacy IAccessible child qualifies.
static bool password_native_edit(const Client &c,HWND hwnd,const RECT &r) {
    wchar_t cls[80]{}; RECT actual{};
    return hwnd && hwnd!=c.hwnd && room_owns_hwnd(c,hwnd) &&
        GetClassNameW(hwnd,cls,ARRAYSIZE(cls)) &&
        (!_wcsicmp(cls,L"Edit") || !_wcsnicmp(cls,L"RichEdit",8)) &&
        (GetWindowLongPtrW(hwnd,GWL_STYLE)&ES_PASSWORD) &&
        GetWindowRect(hwnd,&actual) && EqualRect(&r,&actual) && c.guard();
}
struct PasswordEditScan {
    const Client &c;
    const RECT &rect;
    bool found=false;
    unsigned scanned=0;
};
static BOOL CALLBACK scan_password_edit(HWND hwnd,LPARAM param) {
    auto &scan=*reinterpret_cast<PasswordEditScan *>(param);
    if(++scan.scanned>256 || !scan.c.guard()) return FALSE;
    if(password_native_edit(scan.c,hwnd,scan.rect)) {
        scan.found=true; return FALSE;
    }
    return TRUE;
}
static bool positive_secure_edit(const Client &c,IUIAutomationElement *e,const RECT &r) {
    if(!c.expected_xid || !c.guard()) return false;
    UIA_HWND handle=nullptr;
    if(SUCCEEDED(e->get_CurrentNativeWindowHandle(&handle)) && handle &&
       password_native_edit(c,reinterpret_cast<HWND>(handle),r)) return true;
    auto legacy=pattern<IUIAutomationLegacyIAccessiblePattern>(e,UIA_LegacyIAccessiblePatternId,IID_IUIAutomationLegacyIAccessiblePattern);
    DWORD state=0;
    if(legacy && legacy->get_CurrentState(&state)==S_OK && (state&STATE_SYSTEM_PROTECTED)) {
        IAccessible *raw=nullptr; int child_id=-1;
        const HRESULT hr=legacy->GetIAccessible(&raw);
        Ptr<IAccessible> acc(raw);
        HWND owner=nullptr;
        if(hr==S_OK && acc && legacy->get_CurrentChildId(&child_id)==S_OK && child_id>=0 &&
           WindowFromAccessibleObject(acc.get(),&owner)==S_OK && room_owns_hwnd(c,owner)) {
            VARIANT child,actual_state; VariantInit(&child); VariantInit(&actual_state);
            V_VT(&child)=VT_I4; V_I4(&child)=child_id;
            LONG x=0,y=0,w=0,h=0;
            const bool protected_child=acc->get_accState(child,&actual_state)==S_OK &&
                V_VT(&actual_state)==VT_I4 && (V_I4(&actual_state)&STATE_SYSTEM_PROTECTED) &&
                acc->accLocation(&x,&y,&w,&h,child)==S_OK &&
                x==r.left && y==r.top && w==r.right-r.left && h==r.bottom-r.top && c.guard();
            VariantClear(&child); VariantClear(&actual_state);
            if(protected_child) return true;
        }
    }
    PasswordEditScan scan{c,r};
    EnumChildWindows(c.hwnd,scan_password_edit,reinterpret_cast<LPARAM>(&scan));
    return scan.found && c.guard();
}

// Project only fixed public labels and list roles from this exact root.
// This is read evidence, not permission to click, type, focus or select.
static int scoped_panel_kind(const Client &c,IUIAutomationElement *e,const RECT &r,CONTROLTYPEID type) {
    const LONG width=c.bounds.right-c.bounds.left;
    const LONG x=r.left-c.bounds.left,y=r.top-c.bounds.top,w=r.right-r.left,h=r.bottom-r.top;
    const bool list=type==UIA_ListControlTypeId || type==UIA_DataGridControlTypeId;
    const bool header=(type==UIA_TabItemControlTypeId || type==UIA_TextControlTypeId ||
        type==UIA_HeaderControlTypeId || type==UIA_HeaderItemControlTypeId) &&
        x>=0 && y>=0 && x<width*3/5 && y<70 && h>=8 && h<=48;
    const bool rail=diagnostic_rail(x,y,w,h,width,type);
    if(!(rail || (x>=chat_rail(width) && (list || header))) ||
       !scoped_diagnostic_name_member(c,e,r)) return 0;
    if(!rail && !header) return list?3:0;
    auto name=diagnostic_name(e,public_main_name);
    return friends_name(name.text.get())?(rail?4:1):
           chat_name(name.text.get())?(rail?5:2):0;
}

struct MainNameScope {
    int kind=0,headers=0,lists=0;
    RECT header{};
    std::vector<RECT> matching_lists;
    bool verified() const { return headers==1 && kind && !matching_lists.empty(); }
};

static MainNameScope semantic_main_name_scope(const Client &c,IUIAutomationElementArray *all) {
    MainNameScope scope;
    const LONG width=c.bounds.right-c.bounds.left;
    std::vector<RECT> lists;
    // Exactly the same controls as the Name/role/row snapshot. Do not
    // inspect rail selection, UIA hit equality, focus or private row Names.
    if(!c.expected_xid || !c.guard() || count(all)<0) return scope;
    for(int i=0;i<count(all);++i) {
        auto item=at(all,i); RECT r{}; CONTROLTYPEID role=0;
        if(!item || FAILED(item->get_CurrentBoundingRectangle(&r)) ||
           FAILED(item->get_CurrentControlType(&role))) continue;
        const int kind=scoped_panel_kind(c,item.get(),r,role);
        if(kind==1 || kind==2) {
            ++scope.headers; scope.kind=kind; scope.header=r;
        } else if(kind==3 && r.left<c.bounds.left+width/2 &&
                  r.right-r.left>=width/3 && r.bottom-r.top>=14) {
            // A short result pane can collapse to a single visible 14px
            // row. It remains a List and still has to fit its heading.
            lists.push_back(r);
        }
    }
    scope.lists=int(lists.size());
    if(scope.headers!=1 || !c.guard()) return scope;
    for(const RECT &r:lists)
        if(r.left<=scope.header.left+16 && r.right>scope.header.left &&
           r.top>=scope.header.bottom && r.top<=scope.header.bottom+120)
            scope.matching_lists.push_back(r);
    return scope;
}

static bool same_semantic_main_scope(const MainNameScope &first,const MainNameScope &second) {
    if(!first.verified() || !second.verified() || first.kind!=second.kind ||
       !EqualRect(&first.header,&second.header) ||
       first.matching_lists.size()!=second.matching_lists.size()) return false;
    for(size_t i=0;i<first.matching_lists.size();++i)
        if(!EqualRect(&first.matching_lists[i],&second.matching_lists[i])) return false;
    return true;
}

// Independent of diagnostic_lists(), which deliberately keeps its Win32
// point ownership and is still used by diagnostic_target (actual actions).
static std::vector<RECT> scoped_diagnostic_name_lists(const Client &c,IUIAutomationElementArray *all) {
    std::vector<RECT> lists;
    const LONG width=c.bounds.right-c.bounds.left;
    for(int i=0;i<count(all);++i) {
        auto item=at(all,i);
        CONTROLTYPEID type=0; RECT rect{};
        if(item && SUCCEEDED(item->get_CurrentBoundingRectangle(&rect)) &&
           rect.left>=c.bounds.left+chat_rail(width) && rect.top>=c.bounds.top+75 &&
           SUCCEEDED(item->get_CurrentControlType(&type)) &&
           (type==UIA_ListControlTypeId || type==UIA_DataGridControlTypeId) &&
           scoped_diagnostic_name_member(c,item.get(),rect))
            lists.push_back(rect);
    }
    return lists;
}
static bool diagnostic_list_row(const Client &c,const RECT &r,CONTROLTYPEID type,const std::vector<RECT> &lists) {
    if(type!=UIA_ListItemControlTypeId && type!=UIA_DataItemControlTypeId) return false;
    const LONG width=c.bounds.right-c.bounds.left;
    if(r.left<c.bounds.left+chat_rail(width) || r.top<c.bounds.top+110 ||
       r.right-r.left<width/3 || r.bottom-r.top<14 || r.bottom-r.top>110) return false;
    int containing=0;
    for(const RECT &list:lists) {
        if(r.left>=list.left && r.top>=list.top && r.right<=list.right && r.bottom<=list.bottom) ++containing;
    }
    return containing==1;
}

// Overlapping/nested provider lists can contain the same root-descendant
// item (especially one filtered result). Containment scopes a read only;
// the action predicate above still demands exactly one containing list.
static bool scoped_diagnostic_name_row(const Client &c,const RECT &r,CONTROLTYPEID type,
                                       const std::vector<RECT> &lists) {
    if(type!=UIA_ListItemControlTypeId && type!=UIA_DataItemControlTypeId) return false;
    const LONG width=c.bounds.right-c.bounds.left;
    if(r.left<c.bounds.left+chat_rail(width) || r.top<c.bounds.top+110 ||
       r.right-r.left<width/3 || r.bottom-r.top<14 || r.bottom-r.top>110) return false;
    for(const RECT &list:lists)
        if(r.left>=list.left && r.top>=list.top && r.right<=list.right && r.bottom<=list.bottom)
            return true;
    return false;
}

static Ptr<IUIAutomationElement> named_zone(const Client &c,const wchar_t *,int zone,
                                            bool *title_visibility_unknown=nullptr) {
    auto a=all_controls(c);
    const int n=count(a.get());
    Ptr<IUIAutomationElement> found;
    const LONG w=c.bounds.right-c.bounds.left;
    for(int i=0;i<n;i++) {
        auto e=at(a.get(),i); RECT r{}; CONTROLTYPEID type=0;
        // Filter the cheap bounding rectangle first; querying every property
        // of every descendant is slow through Wine's COM bridge.
        if(!e || FAILED(e->get_CurrentBoundingRectangle(&r))) continue;
        LONG x=r.left-c.bounds.left,y=r.top-c.bounds.top;
        if(r.right-r.left>w*2/3 || r.bottom-r.top>100) continue;
        bool in_zone=zone==0?(x>=chat_rail(w) && x<w*3/5 && y>=0 && y<76 && r.bottom-r.top<=48):
                     zone==1?(x<chat_rail(w) && y>=45 && y<145):(x>=w*65/100 && y>=0 && y<76);
        if(!in_zone) continue;
        // Only the read-only title scope uses this Wine-aware provider path.
        if(title_visibility_unknown && zone==0) {
            if(!owned_public_header_visible(c,e.get(),r,*title_visibility_unknown)) continue;
        } else if(!c.visible(e.get(),r)) continue;
        if(FAILED(e->get_CurrentControlType(&type))) continue;
        auto ntext=accessible_name(e.get());
        if(zone==2?!search_name(ntext.get()):!chat_name(ntext.get())) continue;
        bool matches=zone==0?(type==UIA_TextControlTypeId || type==UIA_HeaderControlTypeId ||
            type==UIA_HeaderItemControlTypeId || type==UIA_CustomControlTypeId || type==UIA_PaneControlTypeId):
            (type==UIA_ButtonControlTypeId || type==UIA_TabItemControlTypeId ||
             type==UIA_CustomControlTypeId || type==UIA_ListItemControlTypeId || type==UIA_PaneControlTypeId) &&
             actions(e.get());
        if(matches) { if(found) return {}; found=std::move(e); }
    }
    return found;
}

// MSAA fallback: only exact visible navigation labels in the toolbar/sidebar.
// Read only geometry, role and known label equality; never output actual names.
struct MsMatch {
    Ptr<IAccessible> object;
    LONG child=CHILDID_SELF;
    bool selected=false;
    bool selection_known=false;
    int matches=0;
};

static VARIANT child_id(LONG id) {
    VARIANT v; VariantInit(&v); V_VT(&v)=VT_I4; V_I4(&v)=id; return v;
}
static bool nav_label(BSTR n,int zone) {
    if(zone==2) return same(n,L"검색")||same(n,L"채팅 검색")||same(n,L"Search");
    if(zone==3 || zone==4) return friends_name(n);
    return same(n,L"채팅")||same(n,L"Chats")||same(n,L"채팅 목록");
}
static bool nav_rect(const Client &c,LONG x,LONG y,LONG w,LONG h,int zone) {
    if(w<=0 || h<=0 || x<c.bounds.left || y<c.bounds.top ||
        x+w>c.bounds.right || y+h>c.bounds.bottom) return false;
    x-=c.bounds.left; y-=c.bounds.top;
    LONG cw=c.bounds.right-c.bounds.left;
    if(zone==0 || zone==3) return x>=chat_rail(cw) && x<cw*3/5 && y<76;
    if(zone==1) return x<chat_rail(cw) && y>=45 && y<145;
    if(zone==4) return x<chat_rail(cw) && y<82;
    return x>=cw*65/100 && y<76;
}

static void scan_msaa(const Client &c,IAccessible *acc,LONG id,int zone,
                      int depth,int &budget,int &examined,MsMatch &out) {
    if(!acc || depth>7 || budget<=0) return;
    --budget; ++examined;
    VARIANT child=child_id(id),role,state;
    VariantInit(&role); VariantInit(&state);
    LONG x=0,y=0,w=0,h=0;
    if(SUCCEEDED(acc->accLocation(&x,&y,&w,&h,child)) && nav_rect(c,x,y,w,h,zone) &&
       SUCCEEDED(acc->get_accRole(child,&role)) && role.vt==VT_I4 &&
       SUCCEEDED(acc->get_accState(child,&state)) && state.vt==VT_I4 &&
       !(state.lVal&(STATE_SYSTEM_INVISIBLE|STATE_SYSTEM_OFFSCREEN|STATE_SYSTEM_PROTECTED|STATE_SYSTEM_UNAVAILABLE))) {
        const bool header_zone=zone==0||zone==3;
        bool header=header_zone&&(role.lVal==ROLE_SYSTEM_STATICTEXT||role.lVal==ROLE_SYSTEM_TEXT);
        bool action=!header_zone&&(role.lVal==ROLE_SYSTEM_PUSHBUTTON||role.lVal==ROLE_SYSTEM_PAGETAB||
                             role.lVal==ROLE_SYSTEM_BUTTONDROPDOWN);
        if(header||action) {
            BSTR name=nullptr;
            if(SUCCEEDED(acc->get_accName(child,&name))) {
                String n(name);
                if(nav_label(n.get(),zone)) {
                    ++out.matches;
                    if(out.matches==1) {
                        acc->AddRef(); out.object.reset(acc); out.child=id;
                        out.selected=(state.lVal&STATE_SYSTEM_SELECTED)!=0;
                        out.selection_known=out.selected || (state.lVal&STATE_SYSTEM_SELECTABLE) ||
                                            role.lVal==ROLE_SYSTEM_PAGETAB;
                    }
                }
            }
        }
    }
    VariantClear(&role); VariantClear(&state);
    if(id!=CHILDID_SELF || depth==7) return;
    LONG children=0;
    if(FAILED(acc->get_accChildCount(&children)) || children<=0) return;
    if(children>128) { budget=0; return; }
    VARIANT nodes[128];
    for(LONG i=0;i<children;i++) VariantInit(&nodes[i]);
    LONG obtained=0;
    if(SUCCEEDED(AccessibleChildren(acc,0,children,nodes,&obtained))) {
        for(LONG i=0;i<obtained && budget>0;i++) {
            auto &v=nodes[i];
            if(v.vt==VT_DISPATCH && v.pdispVal) {
                IAccessible *next=nullptr;
                if(SUCCEEDED(v.pdispVal->QueryInterface(IID_IAccessible,reinterpret_cast<void **>(&next))) && next) {
                    Ptr<IAccessible> owned(next);
                    scan_msaa(c,next,CHILDID_SELF,zone,depth+1,budget,examined,out);
                }
            } else if(v.vt==VT_I4) {
                scan_msaa(c,acc,v.lVal,zone,depth+1,budget,examined,out);
            }
        }
    }
    for(LONG i=0;i<children;i++) VariantClear(&nodes[i]);
}
static MsMatch msaa_nav(const Client &c,int zone,int &examined) {
    MsMatch match;
    IAccessible *raw=nullptr;
    if(!c.guard() || FAILED(AccessibleObjectFromWindow(c.hwnd,OBJID_CLIENT,IID_IAccessible,
                                                       reinterpret_cast<void **>(&raw))) || !raw) return match;
    Ptr<IAccessible> root(raw);
    int budget=256;
    scan_msaa(c,raw,CHILDID_SELF,zone,0,budget,examined,match);
    // An incomplete walk is not unique proof.
    if(budget<=0) { match.object.reset(); match.matches=0; }
    return match;
}
static bool msaa_action(const Client &c,MsMatch &m,int zone) {
    if(m.matches!=1 || !m.object || !c.guard()) return false;
    VARIANT child=child_id(m.child);
    LONG x=0,y=0,w=0,h=0;
    VARIANT role,state; VariantInit(&role); VariantInit(&state);
    bool valid=SUCCEEDED(m.object->accLocation(&x,&y,&w,&h,child)) && nav_rect(c,x,y,w,h,zone) &&
        SUCCEEDED(m.object->get_accRole(child,&role)) && role.vt==VT_I4 &&
        (role.lVal==ROLE_SYSTEM_PUSHBUTTON || role.lVal==ROLE_SYSTEM_PAGETAB || role.lVal==ROLE_SYSTEM_BUTTONDROPDOWN) &&
        SUCCEEDED(m.object->get_accState(child,&state)) && state.vt==VT_I4 &&
        !(state.lVal&(STATE_SYSTEM_INVISIBLE|STATE_SYSTEM_OFFSCREEN|STATE_SYSTEM_PROTECTED|STATE_SYSTEM_UNAVAILABLE));
    VariantClear(&role); VariantClear(&state);
    if(!valid) return false;
    BSTR label=nullptr;
    if(FAILED(m.object->get_accName(child,&label))) return false;
    String name(label);
    if(!nav_label(name.get(),zone)) return false;
    BSTR raw=nullptr;
    if(FAILED(m.object->get_accDefaultAction(child,&raw)) || !raw) return false;
    String action(raw);
    return SysStringLen(action.get())>0 && c.guard() &&
           SUCCEEDED(m.object->accDoDefaultAction(child));
}
static Ptr<IUIAutomationElement> chat_zone(const Client &c,int zone) {
    return named_zone(c,L"채팅",zone);
}
static bool chat_view(const Client &c,const char **receipt=nullptr) {
    auto finish=[&](bool verified,const char *proof) {
        if(receipt) *receipt=proof;
        return verified;
    };
    bool visibility_unknown=false;
    auto uia_header=receipt?named_zone(c,L"채팅",0,&visibility_unknown):chat_zone(c,0);
    if(uia_header) return finish(true,"uia_header");
    int examined=0;
    auto header=msaa_nav(c,0,examined);
    if(header.matches==1) return finish(true,"msaa_header");
    auto tab=msaa_nav(c,1,examined);
    if(tab.matches==1 && tab.selected) return finish(true,"msaa_selected_tab");
    if(header.matches>1 || tab.matches>1) return finish(false,"msaa_ambiguous");
    if(tab.matches==1) return finish(false,"msaa_tab_not_selected");
    if(visibility_unknown)
        return finish(false,examined>0?"uia_visibility_unavailable":"uia_visibility_and_msaa_unavailable");
    return finish(false,examined>0?"no_native_chats_proof":"msaa_unavailable");
}
// Read only the public selection state and header inside the proved Kakao
// main window. A missing provider/property is never an unselected tab.
static int observe_chat_tab_state(const Client &c,bool friends=false) {
    auto controls=all_controls(c);
    const LONG width=c.bounds.right-c.bounds.left;
    int matched=0, uia_selection=-1;
    for(int i=0;i<count(controls.get());++i) {
        auto e=at(controls.get(),i);
        RECT rect{};
        CONTROLTYPEID type=0;
        if(!e || FAILED(e->get_CurrentBoundingRectangle(&rect)) ||
           rect.left<c.bounds.left || rect.left>=c.bounds.left+chat_rail(width) ||
           rect.top<c.bounds.top+(friends?0:45) || rect.top>=c.bounds.top+(friends?82:145) ||
           FAILED(e->get_CurrentControlType(&type)) ||
           !(type==UIA_TabItemControlTypeId||type==UIA_ListItemControlTypeId||
             type==UIA_ButtonControlTypeId||type==UIA_CustomControlTypeId||type==UIA_PaneControlTypeId))
            continue;
        bool unknown=false;
        if(!owned_public_header_visible(c,e.get(),rect,unknown)) continue;
        auto label=accessible_name(e.get());
        if(!(friends?friends_name(label.get()):chat_name(label.get()))) continue;
        ++matched;
        uia_selection=explicit_bool(e.get(),UIA_SelectionItemIsSelectedPropertyId);
    }
    if(matched>1) uia_selection=-2;
    int examined=0;
    auto msaa_tab=msaa_nav(c,friends?4:1,examined);
    const int msaa_selection=msaa_tab.matches==1 && msaa_tab.selection_known?int(msaa_tab.selected):
                             msaa_tab.matches>1?-2:-1;
    bool visibility_unknown=false;
    auto header=friends?Ptr<IUIAutomationElement>{}:named_zone(c,L"채팅",0,&visibility_unknown);
    if(friends) {
        for(int i=0;i<count(controls.get());++i) {
            auto e=at(controls.get(),i);
            RECT r{}; CONTROLTYPEID role=0;
            if(!e || FAILED(e->get_CurrentBoundingRectangle(&r)) ||
               !nav_rect(c,r.left,r.top,r.right-r.left,r.bottom-r.top,3) ||
               r.right-r.left>width*2/3 || r.bottom-r.top>48 ||
               FAILED(e->get_CurrentControlType(&role)) ||
               !(role==UIA_TextControlTypeId||role==UIA_HeaderControlTypeId||
                 role==UIA_HeaderItemControlTypeId||role==UIA_PaneControlTypeId||role==UIA_CustomControlTypeId) ||
               !owned_public_header_visible(c,e.get(),r,visibility_unknown) ||
               !friends_name(accessible_name(e.get()).get())) continue;
            if(header) { header.reset(); break; }
            header=std::move(e);
        }
    }
    int msaa_heading_examined=0;
    auto msaa_header=header?MsMatch{}:msaa_nav(c,friends?3:0,msaa_heading_examined);
    RECT client{}; POINT origin{};
    if(!GetClientRect(c.hwnd,&client) || !ClientToScreen(c.hwnd,&origin) || !c.guard()) return 32;
    // Internal binding to the Python-verified X11 geometry. The API strips
    // the native identity and both rectangles from the observable verdict.
    std::printf("{\"uia_selected\":%d,\"msaa_selected\":%d,\"heading\":\"%s\","
                "\"identity\":[%llu,%lu],\"bounds\":[%ld,%ld,%ld,%ld],"
                "\"client_bounds\":[%ld,%ld,%ld,%ld]}\n",
        uia_selection,msaa_selection,header?(friends?"uia_friends":"uia_chats"):
                                       msaa_header.matches==1?(friends?"msaa_friends":"msaa_chats"):"unavailable",
        static_cast<unsigned long long>(reinterpret_cast<uintptr_t>(c.hwnd)),c.pid,
        c.bounds.left,c.bounds.top,c.bounds.right-c.bounds.left,c.bounds.bottom-c.bounds.top,
        origin.x,origin.y,client.right-client.left,client.bottom-client.top);
    return 0;
}

static int probe(const Client &c) {
    // One bounded pass: avoid repeated UIA traversal/COM round trips and never
    // access values or names outside the public navigation area. MSAA counts
    // are separately available in the preceding probe (-1 = not repeated).
    auto controls=all_controls(c);
    int n=count(controls.get()), emitted=0, chat_headers=0, chat_tabs=0;
    LONG width=c.bounds.right-c.bounds.left;
    int data[24][8]={};
    int rect_ok=0, positive=0, within=0, zone=0, owned=0, typed=0;
    for(int i=0;i<n && emitted<24;i++) {
        auto e=at(controls.get(),i); RECT r{}; CONTROLTYPEID type=0;
        if(!e || FAILED(e->get_CurrentBoundingRectangle(&r))) continue;
        ++rect_ok;
        LONG x=r.left-c.bounds.left,y=r.top-c.bounds.top,w=r.right-r.left,h=r.bottom-r.top;
        if(w>0&&h>0) ++positive;
        if(x>=0&&y>=0&&x+w<=width&&y+h<=c.bounds.bottom-c.bounds.top) ++within;
        if(x<0||y<0||w<=0||h<=0||w>width*2/3||h>100||x+w>width||
           !(y<110||(x<chat_rail(width)&&y<145))) continue;
        ++zone;
        if(!c.owns(e.get())) continue;
        ++owned;
        if(FAILED(e->get_CurrentControlType(&type))) continue;
        ++typed;
        auto name=accessible_name(e.get());
        int label=!name?0:chat_name(name.get())?1:search_name(name.get())?2:3;
        int supported=(label==1||label==2)?actions(e.get()):0;
        BOOL off=TRUE;
        int visible=SUCCEEDED(e->get_CurrentIsOffscreen(&off))&&!off?1:0;
        if(label==1 && visible && x>=chat_rail(width) && x<width*3/5 && y<76 && h<=48) ++chat_headers;
        if(label==1 && visible && x<chat_rail(width) && y>=45 && y<145 && supported) ++chat_tabs;
        int row[8]={int(type),int(x),int(y),int(w),int(h),label,supported,visible};
        for(int j=0;j<8;j++) data[emitted][j]=row[j];
        ++emitted;
    }
    if(!c.guard()) return 32;
    std::printf("{\"uia_descendants\":%d,\"uia_header\":%d,\"uia_tab\":%d,\"msaa_examined\":-1,\"msaa_header\":-1,\"msaa_tab\":-1,\"msaa_search\":-1,\"nav\":[",
                n,chat_headers,chat_tabs);
    for(int i=0;i<emitted;i++) {
        std::printf("%s[%d,%d,%d,%d,%d,%d,%d,%d]",i?",":"",
          data[i][0],data[i][1],data[i][2],data[i][3],data[i][4],data[i][5],data[i][6],data[i][7]);
    }
    std::printf("],\"counts\":[%d,%d,%d,%d,%d,%d]}\n",rect_ok,positive,within,zone,owned,typed);
    return 0;
}


static bool self_delimiter(wchar_t ch) {
    return !ch || iswspace(ch) || ch==L',' || ch==L':' || ch==L'·' || ch==L'|' || ch==L'(' || ch==L')';
}
static bool self_prefix(BSTR value,const wchar_t *expected,bool &badge) {
    if(!value || !expected) return false;
    const wchar_t *p=value;
    while(iswspace(*p)) ++p;
    // Match the exact name at the start of a composite accessibility row, or
    // a distinct self badge followed by the exact name. Never substring-match
    // a name appearing elsewhere among chat participants or message content.
    bool own_badge=false;
    if(*p==L'나') { ++p; while(iswspace(*p)) ++p; own_badge=true; }
    size_t len=wcslen(expected);
    if(wcsncmp(p,expected,len)!=0 || !self_delimiter(p[len])) return false;
    badge=badge||own_badge;
    return true;
}

// Privacy-preserving shape only: report the boundary immediately after the
// requested title, never the row's label, suffix, message or unrelated text.
// 0=missing, 1=exact, 2=line break, 3=tab, 4=comma, 5=colon,
// 6=space, 7=open paren, 8=close paren, 9=middle dot, 10=pipe,
// 11=other continuation, 12=not a prefix. A badge is separately indicated.
static int name_shape(BSTR actual,const wchar_t *expected,bool &badge) {
    badge=false;
    if(!actual || !SysStringLen(actual) || !expected || !*expected) return 0;
    if(same(actual,expected)) return 1;
    const wchar_t *p=actual;
    size_t n=SysStringLen(actual), len=wcslen(expected);
    if(n>=2 && p[0]==L'나' && p[1]==L' ') {
        p+=2; n-=2; badge=true;
    }
    if(n<len || wmemcmp(p,expected,len)!=0) return 12;
    if(n==len) return 1;
    switch(p[len]) {
        case L'\r': case L'\n': return 2;
        case L'\t': return 3;
        case L',': return 4;
        case L':': return 5;
        case L'(': return 7;
        case L')': return 8;
        case L'·': return 9;
        case L'|': return 10;
        default: return iswspace(p[len])?6:11;
    }
}

// In a wide results row, the middle may be a blank pane rather than
// an owned hit. Probe the title portion of this *current* UIA rectangle.
static constexpr int RESULT_TITLE_OWNED = 524288;
static POINT result_title_point(const RECT &r) {
    const LONG w=r.right-r.left,h=r.bottom-r.top;
    return POINT{r.left+(w/4<81?w/4:81),r.top+(h/3<22?h/3:22)};
}

static bool native_owned_point(const Client &c,POINT p) {
    HWND hit=WindowFromPoint(p); DWORD pid=0;
    return hit && GetAncestor(hit,GA_ROOT)==c.hwnd &&
           GetWindowThreadProcessId(hit,&pid) && pid==c.pid;
}

// Read only at a point whose native role, geometry, root and PID agree.
// The search result title probe can return an exact static text child.
static String msaa_read_at(const Client &c,const RECT &r,bool list_item,bool title_probe=false) {
    POINT p=title_probe?result_title_point(r):POINT{r.left+(r.right-r.left)/2,r.top+(r.bottom-r.top)/2};
    if(!c.guard() || !native_owned_point(c,p)) return {};
    IAccessible *raw=nullptr; VARIANT child,role,state;
    VariantInit(&child); VariantInit(&role); VariantInit(&state);
    if(FAILED(AccessibleObjectFromPoint(p,&raw,&child)) || !raw) {
        if(raw) raw->Release();
        VariantClear(&child); return {};
    }
    Ptr<IAccessible> acc(raw);
    LONG x=0,y=0,w=0,h=0;
    const bool role_ok=SUCCEEDED(acc->get_accRole(child,&role)) && V_VT(&role)==VT_I4;
    const bool title_text=role_ok && title_probe && V_I4(&role)==ROLE_SYSTEM_STATICTEXT;
    bool ok=role_ok &&
        (list_item?(V_I4(&role)==ROLE_SYSTEM_LISTITEM || title_text):V_I4(&role)==ROLE_SYSTEM_TEXT) &&
        SUCCEEDED(acc->get_accState(child,&state)) && V_VT(&state)==VT_I4 &&
        !(V_I4(&state)&(STATE_SYSTEM_INVISIBLE|STATE_SYSTEM_OFFSCREEN|STATE_SYSTEM_PROTECTED|STATE_SYSTEM_UNAVAILABLE)) &&
        (list_item || !(V_I4(&state)&STATE_SYSTEM_READONLY)) &&
        SUCCEEDED(acc->accLocation(&x,&y,&w,&h,child)) && w>0 && h>0 &&
        x>=r.left-5 && y>=r.top-5 && x+w<=r.right+5 && y+h<=r.bottom+5 &&
        p.x>=x && p.x<x+w && p.y>=y && p.y<y+h &&
        (!title_text || y+h<=r.top+(r.bottom-r.top)/2) && c.guard();
    BSTR value=nullptr;
    if(ok) {
        HRESULT hr=list_item?acc->get_accName(child,&value):acc->get_accValue(child,&value);
        if(FAILED(hr)) { SysFreeString(value); value=nullptr; }
    }
    VariantClear(&state); VariantClear(&role); VariantClear(&child);
    if(!c.guard()) { SysFreeString(value); return {}; }
    return String(value);
}

// Read only a distinct, bounded title control. A list item's accessible
// Name can contain a preview or participant list and is never a title.
enum TitleState { title_unsupported=0,title_absent=1,title_empty=2,title_ambiguous=3,
                  title_available=4,title_unreadable=5 };
struct TitleRead {
    int state=title_unsupported;
    String text;
    RECT rect{};
};
struct TitleEvidence {
    int id=0;
    int states[4]={};
    int source=0; // 1 raw UIA, 2 Control View, 3 MSAA, 4 Win32; -1 conflicting
    bool exact=false;
    RECT rect{};
    char digest[65]={};
};

static bool search_title_bounds(const Client &c,const RECT &row,const RECT &rect) {
    const LONG width=row.right-row.left,height=row.bottom-row.top;
    return rect.left>=row.left+(width/5<45?width/5:45) &&
           rect.right<=row.right-(width/6<55?width/6:55) &&
           rect.top>=row.top && rect.bottom<=row.top+height*58/100 &&
           rect.right-rect.left>=3 && rect.right-rect.left<=430 &&
           rect.bottom-rect.top>=6 && rect.bottom-rect.top<=32 &&
           native_owned_point(c,{rect.left+(rect.right-rect.left)/2,
                                   rect.top+(rect.bottom-rect.top)/2});
}

static TitleRead checked_search_title(String text,const RECT &rect) {
    if(!text) return {title_unreadable,{},rect};
    const UINT length=SysStringLen(text.get());
    if(!length) return {title_empty,{},rect};
    if(length>120 || length!=wcslen(text.get()) || iswspace(text.get()[0]) ||
       iswspace(text.get()[length-1])) return {title_ambiguous,{},rect};
    for(const wchar_t *p=text.get();*p;++p)
        if(*p<32 || (*p>=127 && *p<=159)) return {title_ambiguous,{},rect};
    return {title_available,std::move(text),rect};
}

// Anonymous title evidence from a genuine Text descendant of one
// current scoped ListItem. Geometry is title-zone evidence only; do not
// guess a title by splitting the containing ListItem Name or use a hit.
static bool scoped_title_zone(const RECT &row,const RECT &rect) {
    const LONG width=row.right-row.left,height=row.bottom-row.top;
    return rect.left>=row.left+(width/5<45?width/5:45) &&
           rect.right<=row.right-(width/6<55?width/6:55) &&
           rect.top>=row.top && rect.bottom<=row.top+height/2 &&
           rect.right-rect.left>=3 && rect.right-rect.left<=430 &&
           rect.bottom-rect.top>=6 && rect.bottom-rect.top<=32;
}

static bool title_badge_or_partial(BSTR value) {
    if(!value || !SysStringLen(value) || SysStringLen(value)!=wcslen(value)) return true;
    if(same(value,L"나") || same(value,L"나와의 채팅")) return true;
    const size_t n=wcslen(value);
    if(value[n-1]==L'…' || (n>=3 && !wcscmp(value+n-3,L"..."))) return true;
    bool numeric=true;
    for(const wchar_t *p=value;*p;++p)
        if(!((*p>=L'0' && *p<=L'9') || *p==L'+' || *p==L' ' ||
             *p==L':' || *p==L'.' || *p==L',' || *p==L'(' || *p==L')' ||
             *p==L'명' || *p==L'개')) { numeric=false; break; }
    return numeric;
}

static bool valid_search_query(const wchar_t *query);

static int scoped_title_label(const Client &c,IUIAutomationElement *row,const RECT &rect,
                              IUIAutomationCondition *condition,const wchar_t *expected) {
    if(!condition || !row || !expected || !*expected ||
       !scoped_diagnostic_name_member(c,row,rect)) return 0;
    IUIAutomationElementArray *raw=nullptr;
    const HRESULT status=row->FindAll(TreeScope_Descendants,condition,&raw);
    Ptr<IUIAutomationElementArray> items(raw);
    if(FAILED(status) || !items) return 0;
    const int n=count(items.get());
    if(n<0) return 0;
    if(n>24) return 3;
    Ptr<IUIAutomationElement> chosen;
    RECT actual{};
    for(int i=0;i<n;++i) {
        auto node=at(items.get(),i); RECT r{}; CONTROLTYPEID role=0;
        // Incomplete traversal is not proof of a unique title.
        if(!node || FAILED(node->get_CurrentControlType(&role)) ||
           role!=UIA_TextControlTypeId || FAILED(node->get_CurrentBoundingRectangle(&r))) return 0;
        if(!scoped_title_zone(rect,r)) continue;
        if(!scoped_diagnostic_name_member(c,node.get(),r)) return 3;
        if(chosen) return 3;
        chosen=std::move(node); actual=r;
    }
    if(!chosen) return 0;
    BSTR raw_text=nullptr;
    const HRESULT read=chosen->get_CurrentName(&raw_text);
    String text(raw_text);
    if(FAILED(read) || title_badge_or_partial(text.get()) || !valid_search_query(text.get()) ||
       iswspace(text.get()[0]) || iswspace(text.get()[SysStringLen(text.get())-1])) return 0;
    RECT row_after{},child_after{};
    CONTROLTYPEID row_role=0,child_role=0;
    if(FAILED(row->get_CurrentControlType(&row_role)) ||
       (row_role!=UIA_ListItemControlTypeId && row_role!=UIA_DataItemControlTypeId) ||
       FAILED(row->get_CurrentBoundingRectangle(&row_after)) || !EqualRect(&row_after,&rect) ||
       FAILED(chosen->get_CurrentControlType(&child_role)) || child_role!=UIA_TextControlTypeId ||
       FAILED(chosen->get_CurrentBoundingRectangle(&child_after)) || !EqualRect(&child_after,&actual) ||
       !scoped_diagnostic_name_member(c,row,rect) ||
       !scoped_diagnostic_name_member(c,chosen.get(),actual)) return 3;
    return same(text.get(),expected)?1:2;
}

static TitleRead search_title_uia(const Client &c,IUIAutomationElement *row,const RECT &rect,
                                  IUIAutomationCondition *condition) {
    if(!row || !condition || !c.guard()) return {};
    IUIAutomationElementArray *items_raw=nullptr;
    const HRESULT status=row->FindAll(TreeScope_Descendants,condition,&items_raw);
    Ptr<IUIAutomationElementArray> items(items_raw);
    if(FAILED(status) || !items)
        return {status==E_NOTIMPL||status==E_NOINTERFACE?title_unsupported:title_unreadable,{},{}};
    Ptr<IUIAutomationElement> selected;
    RECT actual{};
    const int n=count(items.get());
    if(n<0) return {title_unreadable,{},{}};
    if(n>24) return {title_ambiguous,{},{}};
    for(int i=0;i<n;++i) {
        auto node=at(items.get(),i);
        RECT bounds{};
        CONTROLTYPEID kind=0;
        if(!node || FAILED(node->get_CurrentControlType(&kind)) || kind!=UIA_TextControlTypeId ||
           FAILED(node->get_CurrentBoundingRectangle(&bounds)) || !search_title_bounds(c,rect,bounds)) continue;
        UIA_HWND native=nullptr;
        if(SUCCEEDED(node->get_CurrentNativeWindowHandle(&native)) && native &&
           !room_owns_hwnd(c,reinterpret_cast<HWND>(native))) return {title_ambiguous,{},{}};
        if(selected) return {title_ambiguous,{},{}};
        selected=std::move(node);
        actual=bounds;
    }
    if(!selected) return {title_absent,{},{}};
    BSTR value=nullptr;
    const HRESULT read=selected->get_CurrentName(&value);
    String owned(value);
    return SUCCEEDED(read) ? checked_search_title(std::move(owned),actual) :
                            TitleRead{read==E_NOTIMPL?title_unsupported:title_unreadable,{},actual};
}

struct ControlTitleWalk {
    Ptr<IUIAutomationElement> node;
    RECT rect{};
    int remaining=24;
};

static int collect_control_title(const Client &c,IUIAutomationTreeWalker *walker,IUIAutomationElement *parent,
                                 const RECT &row,ControlTitleWalk &scan,int depth) {
    if(!c.guard()) return title_unreadable;
    IUIAutomationElement *raw=nullptr;
    HRESULT status=walker->GetFirstChildElement(parent,&raw);
    Ptr<IUIAutomationElement> child(raw);
    while(true) {
        if(FAILED(status))
            return status==E_NOTIMPL||status==E_NOINTERFACE?title_unsupported:title_unreadable;
        if(!child) return title_absent; // Complete branch; candidate remains in scan.
        if(depth>6 || scan.remaining--<=0) return title_ambiguous;
        CONTROLTYPEID role=0;
        if(FAILED(child->get_CurrentControlType(&role))) return title_unreadable;
        if(role==UIA_TextControlTypeId) {
            RECT rect{};
            if(FAILED(child->get_CurrentBoundingRectangle(&rect))) return title_unreadable;
            if(search_title_bounds(c,row,rect)) {
                UIA_HWND native=nullptr;
                if(SUCCEEDED(child->get_CurrentNativeWindowHandle(&native)) && native &&
                   !room_owns_hwnd(c,reinterpret_cast<HWND>(native))) return title_ambiguous;
                if(scan.node) return title_ambiguous;
                child->AddRef();
                scan.node.reset(child.get());
                scan.rect=rect;
            }
        } else {
            const int nested=collect_control_title(c,walker,child.get(),row,scan,depth+1);
            if(nested!=title_absent) return nested;
        }
        if(!c.guard()) return title_unreadable;
        raw=nullptr;
        status=walker->GetNextSiblingElement(child.get(),&raw);
        child.reset(raw);
    }
}

static TitleRead search_title_control_view(const Client &c,IUIAutomationElement *row,const RECT &rect,
                                            IUIAutomationTreeWalker *walker,int unavailable) {
    if(!walker) return {unavailable,{},{}};
    if(!row || !c.guard()) return {title_unreadable,{},{}};
    ControlTitleWalk scan;
    const int state=collect_control_title(c,walker,row,rect,scan,1);
    // A partial traversal is neither a successful title nor a completed
    // absence. Read a Name only on one verified, independently owned upper Text.
    if(state!=title_absent || !scan.node) return {state,{},{}};
    RECT actual{};
    if(!c.guard() || FAILED(scan.node->get_CurrentBoundingRectangle(&actual)) ||
       !EqualRect(&scan.rect,&actual) || !search_title_bounds(c,rect,actual))
        return {title_unreadable,{},{}};
    BSTR value=nullptr;
    const HRESULT read=scan.node->get_CurrentName(&value);
    String owned(value);
    if(!c.guard()) return {title_unreadable,{},{}};
    return SUCCEEDED(read) ? checked_search_title(std::move(owned),actual) :
                            TitleRead{read==E_NOTIMPL?title_unsupported:title_unreadable,{},actual};
}

static TitleRead search_title_msaa(const Client &c,const RECT &r) {
    const POINT point=result_title_point(r);
    if(!c.guard() || !native_owned_point(c,point)) return {};
    IAccessible *raw=nullptr;
    VARIANT child,role,state;
    VariantInit(&child); VariantInit(&role); VariantInit(&state);
    const HRESULT hit=AccessibleObjectFromPoint(point,&raw,&child);
    Ptr<IAccessible> acc(raw);
    int reason=title_unsupported;
    String title;
    RECT rect{};
    if(SUCCEEDED(hit) && acc && SUCCEEDED(acc->get_accRole(child,&role)) && V_VT(&role)==VT_I4) {
        reason=title_absent;
        if(V_I4(&role)==ROLE_SYSTEM_STATICTEXT) {
            reason=title_unreadable;
            LONG x=0,y=0,w=0,h=0;
            if(SUCCEEDED(acc->get_accState(child,&state)) && V_VT(&state)==VT_I4 &&
               !(V_I4(&state)&(STATE_SYSTEM_INVISIBLE|STATE_SYSTEM_OFFSCREEN|
                              STATE_SYSTEM_PROTECTED|STATE_SYSTEM_UNAVAILABLE)) &&
               SUCCEEDED(acc->accLocation(&x,&y,&w,&h,child)) && w>0 && h>0) {
                RECT possible{x,y,x+w,y+h};
                if(search_title_bounds(c,r,possible)&&PtInRect(&possible,point)&&c.guard()) {
                    rect=possible;
                    BSTR value=nullptr;
                    if(SUCCEEDED(acc->get_accName(child,&value))) {
                        title.reset(value);
                        reason=title_available;
                    } else SysFreeString(value);
                }
            }
        }
    }
    VariantClear(&state); VariantClear(&role); VariantClear(&child);
    return reason==title_available ? checked_search_title(std::move(title),rect):TitleRead{reason,{},rect};
}

static TitleRead search_title_win32(const Client &c,const RECT &r) {
    const POINT point=result_title_point(r);
    if(!c.guard()) return {};
    const HWND hit=WindowFromPoint(point);
    if(!hit || hit==c.hwnd || !room_owns_hwnd(c,hit)) return {title_absent,{},{}};
    wchar_t klass[32]{};
    RECT rect{};
    if(!GetClassNameW(hit,klass,ARRAYSIZE(klass)) || _wcsicmp(klass,L"Static") ||
       !IsWindowVisible(hit) || !GetWindowRect(hit,&rect) || !search_title_bounds(c,r,rect))
        return {title_absent,{},{}};
    wchar_t text[121]{};
    const UINT flags=SMTO_ABORTIFHUNG|SMTO_BLOCK|SMTO_ERRORONEXIT;
    DWORD_PTR length=0,copied=0;
    String value;
    if(SendMessageTimeoutW(hit,WM_GETTEXTLENGTH,0,0,flags,120,&length) && length<ARRAYSIZE(text) &&
       SendMessageTimeoutW(hit,WM_GETTEXT,ARRAYSIZE(text),reinterpret_cast<LPARAM>(text),flags,120,&copied) &&
       copied==length && copied==wcslen(text) && c.guard() && WindowFromPoint(point)==hit)
        value.reset(SysAllocStringLen(text,static_cast<UINT>(copied)));
    SecureZeroMemory(text,sizeof(text));
    return checked_search_title(std::move(value),rect);
}

class SearchTitleProbe {
    const Client &client;
    const wchar_t *query;
    Ptr<IUIAutomationCondition> raw;
    Ptr<IUIAutomationTreeWalker> control;
    int control_unavailable=title_unsupported;
    BCRYPT_ALG_HANDLE algorithm=nullptr;
    std::array<UCHAR,16> key{};
    ULONG object_size=0;
    bool ready=false;

    static int hex(wchar_t c) { return c>=L'0'&&c<=L'9'?c-L'0':c>=L'a'&&c<=L'f'?c-L'a'+10:-1; }
    bool digest(BSTR title,char *out) {
        if(!ready || !title) return false;
        std::vector<UCHAR> object(object_size);
        std::array<UCHAR,32> checksum{};
        BCRYPT_HASH_HANDLE hash=nullptr;
        if(BCryptCreateHash(algorithm,&hash,object.data(),object_size,key.data(),key.size(),0)<0) return false;
        const bool ok=BCryptHashData(hash,reinterpret_cast<PUCHAR>(title),SysStringByteLen(title),0)>=0 &&
                      BCryptFinishHash(hash,checksum.data(),checksum.size(),0)>=0;
        BCryptDestroyHash(hash);
        SecureZeroMemory(object.data(),object.size());
        if(!ok) return false;
        const char *digits="0123456789abcdef";
        for(size_t i=0;i<checksum.size();++i) {
            out[2*i]=digits[checksum[i]>>4]; out[2*i+1]=digits[checksum[i]&15];
        }
        out[64]=0;
        return true;
    }
public:
    SearchTitleProbe(const Client &c,const wchar_t *q,const wchar_t *salt):client(c),query(q) {
        if(!salt || wcslen(salt)!=32) return;
        for(size_t i=0;i<key.size();++i) {
            const int high=hex(salt[2*i]),low=hex(salt[2*i+1]);
            if(high<0 || low<0) return;
            key[i]=static_cast<UCHAR>(high*16+low);
        }
        VARIANT kind;
        VariantInit(&kind);
        V_VT(&kind)=VT_I4; V_I4(&kind)=UIA_TextControlTypeId;
        IUIAutomationCondition *ptr=nullptr;
        if(SUCCEEDED(c.uia->CreatePropertyCondition(UIA_ControlTypePropertyId,kind,&ptr))) raw.reset(ptr);
        else if(ptr) ptr->Release();
        // Use the supported standard Control View factory on Wine. The
        // convenience walker and condition conjunction are not implemented.
        ptr=nullptr;
        HRESULT status=c.uia->get_ControlViewCondition(&ptr);
        Ptr<IUIAutomationCondition> view(ptr);
        if(SUCCEEDED(status) && view) {
            IUIAutomationTreeWalker *walker=nullptr;
            status=c.uia->CreateTreeWalker(view.get(),&walker);
            if(SUCCEEDED(status)) control.reset(walker);
            else if(walker) walker->Release();
        }
        control_unavailable=status==E_NOTIMPL||status==E_NOINTERFACE?title_unsupported:title_unreadable;
        ULONG size=0;
        ready=BCryptOpenAlgorithmProvider(&algorithm,BCRYPT_SHA256_ALGORITHM,nullptr,BCRYPT_ALG_HANDLE_HMAC_FLAG)>=0 &&
              BCryptGetProperty(algorithm,BCRYPT_OBJECT_LENGTH,reinterpret_cast<PUCHAR>(&object_size),
                                sizeof(object_size),&size,0)>=0 && object_size>0 && object_size<65536;
    }
    ~SearchTitleProbe() {
        SecureZeroMemory(key.data(),key.size());
        if(algorithm) BCryptCloseAlgorithmProvider(algorithm,0);
    }
    TitleEvidence observe(int id,IUIAutomationElement *element,const RECT &r) {
        TitleEvidence ev{};
        ev.id=id;
        TitleRead sources[]={search_title_uia(client,element,r,raw.get()),
                             search_title_control_view(client,element,r,control.get(),control_unavailable),
                             search_title_msaa(client,r),search_title_win32(client,r)};
        for(int i=0;i<4;++i) ev.states[i]=sources[i].state;
        for(int i=0;i<4;++i) if(sources[i].state==title_available) {
            if(!ev.source) ev.source=i+1;
            else if(!same(sources[i].text.get(),sources[ev.source-1].text.get())) {
                ev.source=-1;
                return ev;
            }
        }
        if(ev.source>0) {
            const TitleRead &found=sources[ev.source-1];
            if(!client.guard() || !digest(found.text.get(),ev.digest)) ev.source=0;
            else { ev.exact=same(found.text.get(),query); ev.rect=found.rect; }
        }
        return ev;
    }
};

// Diagnostic-only: export geometry even when ownership is unverified.
// No private labels, values, handles or raw process IDs leave this helper.
// IDs are indices in this snapshot, never durable selectors or action targets.
// Wine can omit the real composer from UIA or expose message-history Edit
// nodes instead. Resolve one owned Win32 Edit/RichEdit, never a visual guess.
struct ComposerScan {
    const Client &client;
    HWND found=nullptr;
    RECT rect{};
    bool ambiguous=false;
    // Only an independently verified exact UIA Edit may request a read-only
    // match when Wine reports another surface under the pointer.
    const RECT *diagnostic_rect=nullptr;
};

static BOOL CALLBACK find_native_composer(HWND handle, LPARAM cookie) {
    auto &scan=*reinterpret_cast<ComposerScan*>(cookie);
    const Client &c=scan.client;
    DWORD pid=0;
    if(!IsWindowVisible(handle) || !IsWindowEnabled(handle) ||
       GetAncestor(handle,GA_ROOT)!=c.hwnd ||
       !GetWindowThreadProcessId(handle,&pid) || pid!=c.pid) return TRUE;
    wchar_t cls[80]{};
    if(!GetClassNameW(handle,cls,ARRAYSIZE(cls))) return TRUE;
    if(_wcsicmp(cls,L"Edit") && _wcsicmp(cls,L"RichEdit") &&
       _wcsicmp(cls,L"RichEdit20W") && _wcsicmp(cls,L"RichEdit20A") &&
       _wcsicmp(cls,L"RichEdit50W") && _wcsicmp(cls,L"RichEdit60W") &&
       _wcsicmp(cls,L"RichEditD2DPT")) return TRUE;
    const LONG_PTR style=GetWindowLongPtrW(handle,GWL_STYLE);
    if(style&(ES_READONLY|ES_PASSWORD)) return TRUE;
    RECT r{};
    if(!GetWindowRect(handle,&r)) return TRUE;
    const LONG w=c.bounds.right-c.bounds.left,h=c.bounds.bottom-c.bounds.top;
    const LONG rw=r.right-r.left,rh=r.bottom-r.top,y=r.top-c.bounds.top;
    if(r.left<c.bounds.left || r.right>c.bounds.right || y<h*60/100 ||
       r.bottom>c.bounds.bottom || rw<w/3 || rh<17 || y+rh/2<h*72/100) return TRUE;
    if(scan.diagnostic_rect) {
        if(!style || !EqualRect(&r,scan.diagnostic_rect) || !c.guard()) return TRUE;
    } else {
        const POINT point{r.left+rw/2,r.top+rh/2};
        const HWND hit=WindowFromPoint(point);
        if(hit!=handle && (!hit || !IsChild(handle,hit))) return TRUE;
    }
    if(scan.found) { scan.ambiguous=true; return FALSE; }
    scan.found=handle; scan.rect=r;
    return TRUE;
}

// A synthetic composer row may be backed by a real Win32 Edit/RichEdit
// omitted from the UIA provider. Use precisely the same EnumChildWindows
// proof as that row; no virtual wrapper or visually guessed rectangle.
static int native_focus_composer(const Client &c,const RECT &expected,bool set_focus) {
    if(!c.expected_xid || !c.guard()) return 32;
    ComposerScan scan{c};
    EnumChildWindows(c.hwnd,find_native_composer,reinterpret_cast<LPARAM>(&scan));
    if(scan.ambiguous) return 68;
    if(!scan.found || !EqualRect(&scan.rect,&expected)) return 64;
    const HWND editor=scan.found;
    const POINT point{expected.left+(expected.right-expected.left)/2,
                      expected.top+(expected.bottom-expected.top)/2};
    auto ready=[&] {
        RECT fresh{};
        const HWND hit=WindowFromPoint(point);
        return c.guard() && room_owns_hwnd(c,editor) && native_composer_control_safe(editor) &&
               room_owns_hwnd(c,hit) && (hit==editor || IsChild(editor,hit)) &&
               GetWindowRect(editor,&fresh) && EqualRect(&expected,&fresh);
    };
    auto focused=[&] {
        const HWND focus=composer_gui_focus(c);
        return ready() && (focus==editor || (focus && IsChild(editor,focus)));
    };
    if(!ready()) return 69;
    bool targeted=false;
    if(!focused() && set_focus) {
        const int result=click_room_native_point(c,point,ready);
        if(result) return result;
        targeted=true;
        for(int attempt=0;attempt<3 && !focused();++attempt) Sleep(40);
    }
    if(!focused()) return targeted?78:66;
    puts(targeted?"focused_exact_win32_targeted":"focused_exact_win32");
    return 0;
}

static bool native_composer_row(const Client &c,const wchar_t *expected,int id,int (&row)[11]) {
    if(!c.guard()) return false;
    ComposerScan scan{c};
    EnumChildWindows(c.hwnd,find_native_composer,reinterpret_cast<LPARAM>(&scan));
    if(!scan.found || scan.ambiguous || !c.guard()) return false;
    DWORD_PTR length=0,copied=0;
    wchar_t text[2049]{};
    if(!SendMessageTimeoutW(scan.found,WM_GETTEXTLENGTH,0,0,SMTO_ABORTIFHUNG|SMTO_BLOCK,150,&length) ||
       length>=ARRAYSIZE(text) ||
       !SendMessageTimeoutW(scan.found,WM_GETTEXT,ARRAYSIZE(text),
                            reinterpret_cast<LPARAM>(text),SMTO_ABORTIFHUNG|SMTO_BLOCK,150,&copied) ||
       copied>length || (!copied && length) || copied!=wcslen(text) || !c.guard()) return false;
    RECT current{};
    const POINT center{scan.rect.left+(scan.rect.right-scan.rect.left)/2,
                       scan.rect.top+(scan.rect.bottom-scan.rect.top)/2};
    const HWND hit=WindowFromPoint(center);
    if(!GetWindowRect(scan.found,&current) || !EqualRect(&scan.rect,&current) ||
       (hit!=scan.found && (!hit || !IsChild(scan.found,hit)))) return false;
    // Read only state flags; never return the clipboard or composer value.
    int flags=262144|1|2|4|16|32|128;
    flags|=copied ? 1024 : 512;
    if(expected && room_text_equal(text,copied,expected,wcslen(expected))) flags|=16384;
    DWORD pid=0;
    const DWORD thread=GetWindowThreadProcessId(scan.found,&pid);
    GUITHREADINFO info{};
    info.cbSize=sizeof(info);
    if(thread && pid==c.pid && GetGUIThreadInfo(thread,&info) &&
       (info.hwndFocus==scan.found || (info.hwndFocus && IsChild(scan.found,info.hwndFocus)))) {
        for(DWORD_PTR i=0;i<copied;++i) if(!iswspace(text[i])) { flags|=131072; break; }
    }
    SecureZeroMemory(text,sizeof(text));
    const RECT r=scan.rect;
    const int value[11]={id,int(r.left-c.bounds.left),int(r.top-c.bounds.top),int(r.right-r.left),
                         int(r.bottom-r.top),50004,1,1,0,0,flags};
    for(int i=0;i<11;++i) row[i]=value[i];
    return c.guard();
}

static bool win32_owned_search_hit(const Client &c,HWND focus,const RECT &edit);

struct ResultTitleScope {
    const char *reason="not_requested";
    const char *chat_view_proof="not_sampled";
    bool verified=false;
};

static ResultTitleScope result_title_search_scope(const Client &c,IUIAutomationElementArray *controls) {
    // Keep all previous short-circuit gates. Record only which proof stopped
    // inspection, never a title, field value, process identity or raw provider error.
    ResultTitleScope scope;
    auto finish=[&](const char *reason,bool verified=false) {
        scope.reason=reason;
        scope.verified=verified;
        return scope;
    };
    const HWND focus=composer_gui_focus(c);
    if(!focus) return finish("focus_unverified");
    RECT caret{};
    if(!search_native_caret(c,caret)) return finish("caret_unverified");
    if(!chat_view(c,&scope.chat_view_proof)) return finish("native_chat_view_unverified");
    const LONG width=c.bounds.right-c.bounds.left;
    Ptr<IUIAutomationElement> edit;
    RECT chosen{};
    for(int i=0;i<count(controls);++i) {
        auto item=at(controls,i);
        CONTROLTYPEID type=0;
        RECT r{};
        if(!item || FAILED(item->get_CurrentControlType(&type)) || type!=UIA_EditControlTypeId ||
           FAILED(item->get_CurrentBoundingRectangle(&r))) continue;
        const LONG top=r.top-c.bounds.top;
        if(r.left<c.bounds.left+chat_rail(width) || r.right>c.bounds.right ||
           top<58 || top>125 || r.bottom-r.top<12 || r.bottom-r.top>48 ||
           r.right-r.left<(width/8<120?width/8:120) ||
           caret.left<r.left || caret.right>r.right || caret.top<r.top || caret.bottom>r.bottom) continue;
        if(edit) return finish("search_edit_ambiguous");
        edit=std::move(item);
        chosen=r;
    }
    if(!edit) return finish("search_edit_missing");
    if(composer_hit(c,edit.get(),chosen)) return finish("search_edit_owner_or_safety_unverified");
    if(explicit_bool(edit.get(),UIA_IsEnabledPropertyId)!=1) return finish("search_edit_enabled_unverified");
    if(explicit_bool(edit.get(),UIA_IsPasswordPropertyId)!=0) return finish("search_edit_nonpassword_unverified");
    if(!win32_owned_search_hit(c,focus,chosen)) return finish("search_edit_win32_hit_unverified");
    return finish("verified",true);
}

// Scoped structural receipts only, for the explicit room Name comparison.
// The real input/send ownership predicates are unchanged. Never query the
// class, rectangle, title or value of a window outside this proved process.
struct DiagnosticWindowRef {
    const char *state;
    unsigned long long hwnd=0;
    DWORD pid=0;
    char class_name[97]{};
    RECT rect{};
    bool rect_valid=false;
    bool is_active=false;
};

static DiagnosticWindowRef diagnostic_window_ref(const Client &c,HWND win,const char *null_state="unavailable") {
    if(!win) return {null_state};
    DWORD process=0;
    if(!IsWindow(win) || !GetWindowThreadProcessId(win,&process) || !process)
        return {"unavailable"};
    if(process!=c.pid) return {"foreign_process"};
    const auto id=static_cast<unsigned long long>(reinterpret_cast<uintptr_t>(win));
    if(!id || id>9007199254740991ULL) return {"unavailable"};
    DiagnosticWindowRef out{"same_process"};
    out.hwnd=id; out.pid=process; out.is_active=win==c.hwnd;
    wchar_t name[98]{};
    const int n=GetClassNameW(win,name,ARRAYSIZE(name));
    if(n>0 && n<=96) {
        bool valid=true;
        for(int i=0;i<n;++i) {
            const wchar_t ch=name[i];
            if(!((ch>=L'a'&&ch<=L'z')||(ch>=L'A'&&ch<=L'Z')||(ch>=L'0'&&ch<=L'9')||
                 ch==L'_'||ch==L'-'||ch==L'.'||ch==L'#'||ch==L':'||ch==L'{'||ch==L'}'||ch==L' ')) {
                valid=false; break;
            }
            out.class_name[i]=static_cast<char>(ch);
        }
        if(!valid) out.class_name[0]=0;
    }
    RECT r{};
    if(GetWindowRect(win,&r) && r.left>=-32768 && r.left<=32768 &&
       r.top>=-32768 && r.top<=32768 && r.right>r.left && r.bottom>r.top &&
       r.right-r.left<=16384 && r.bottom-r.top<=16384) {
        out.rect=r; out.rect_valid=true;
    }
    DWORD check=0; // Discard observations if the HWND is destroyed/reassigned.
    if(!IsWindow(win) || !GetWindowThreadProcessId(win,&check) || check!=process)
        return {"unavailable"};
    return out;
}

static void write_window_ref(const DiagnosticWindowRef &r) {
    std::printf("{\"state\":\"%s\",\"hwnd\":",r.state);
    if(!r.hwnd) {
        std::printf("null,\"pid\":null,\"class_name\":null,\"rect\":null,\"is_active\":null}");
        return;
    }
    std::printf("%llu,\"pid\":%lu,\"class_name\":",r.hwnd,static_cast<unsigned long>(r.pid));
    if(*r.class_name) std::printf("\"%s\"",r.class_name); else std::printf("null");
    std::printf(",\"rect\":");
    if(r.rect_valid) std::printf("[%ld,%ld,%ld,%ld]",r.rect.left,r.rect.top,
                                r.rect.right-r.rect.left,r.rect.bottom-r.rect.top);
    else std::printf("null");
    std::printf(",\"is_active\":%s}",r.is_active?"true":"false");
}

static const char *provider_pid_state(const Client &c,HRESULT status,int pid) {
    if(FAILED(status) || pid<=0) return "unavailable";
    return DWORD(pid)==c.pid?"same":"different";
}

static DiagnosticWindowRef provider_window_ref(const Client &c,HRESULT status,UIA_HWND handle) {
    if(FAILED(status)) return {"unavailable"};
    return diagnostic_window_ref(c,reinterpret_cast<HWND>(handle),"absent");
}

static void write_nullable_bool(int value) {
    std::printf("%s",value<0?"null":value?"true":"false");
}

struct RoomEditHit {
    int id=0;
    bool sampled=false;
    POINT center{};
    DiagnosticWindowRef native_window{"unavailable"};
    const char *uia_pid_state="unavailable";
    DiagnosticWindowRef hit{"not_sampled"},root{"not_sampled"},parent{"not_sampled"},
                        owner{"not_sampled"},root_owner{"not_sampled"};
    int hit_root_same=-1,hit_pid_same=-1;
    const char *uia_compare="not_sampled";
};

static void write_room_edit_hit(const RoomEditHit &d) {
    std::printf("{\"id\":%d,\"center\":",d.id);
    if(d.sampled) std::printf("[%ld,%ld]",d.center.x,d.center.y);
    else std::printf("null");
    std::printf(",\"native_window\":"); write_window_ref(d.native_window);
    std::printf(",\"uia_pid_state\":\"%s\",\"hit\":",d.uia_pid_state); write_window_ref(d.hit);
    std::printf(",\"root\":"); write_window_ref(d.root);
    std::printf(",\"parent\":"); write_window_ref(d.parent);
    std::printf(",\"owner\":"); write_window_ref(d.owner);
    std::printf(",\"root_owner\":"); write_window_ref(d.root_owner);
    std::printf(",\"hit_root_same\":"); write_nullable_bool(d.hit_root_same);
    std::printf(",\"hit_pid_same\":"); write_nullable_bool(d.hit_pid_same);
    std::printf(",\"uia_compare\":\"%s\"}",d.uia_compare);
}

struct RoomWin32Identity {
    DiagnosticWindowRef active{"unavailable"},root{"unavailable"},root_owner{"unavailable"},
                        uia_root_window{"unavailable"};
    int uia_root_role=0;
    const char *uia_root_pid="unavailable";
};

static RoomWin32Identity room_win32_identity(const Client &c) {
    RoomWin32Identity d;
    d.active=diagnostic_window_ref(c,c.hwnd);
    d.root=diagnostic_window_ref(c,GetAncestor(c.hwnd,GA_ROOT));
    d.root_owner=diagnostic_window_ref(c,GetAncestor(c.hwnd,GA_ROOTOWNER));
    CONTROLTYPEID role=0;
    if(SUCCEEDED(c.root->get_CurrentControlType(&role)) && role>0 && role<=100000)
        d.uia_root_role=role;
    UIA_HWND native=nullptr;
    const HRESULT native_status=c.root->get_CurrentNativeWindowHandle(&native);
    d.uia_root_window=provider_window_ref(c,native_status,native);
    int pid=0;
    const HRESULT pid_status=c.root->get_CurrentProcessId(&pid);
    d.uia_root_pid=provider_pid_state(c,pid_status,pid);
    return d;
}

static void write_room_win32_identity(const RoomWin32Identity &d) {
    std::printf("{\"active\":"); write_window_ref(d.active);
    std::printf(",\"root\":"); write_window_ref(d.root);
    std::printf(",\"root_owner\":"); write_window_ref(d.root_owner);
    std::printf(",\"uia_root\":{\"role\":");
    if(d.uia_root_role) std::printf("%d",d.uia_root_role); else std::printf("null");
    std::printf(",\"native_window\":"); write_window_ref(d.uia_root_window);
    std::printf(",\"pid_state\":\"%s\"}}",d.uia_root_pid);
}


struct ContextMainScan {
    unsigned long long xid;
    HWND result=nullptr;
    DWORD pid=0;
    unsigned matches=0;
};
static BOOL CALLBACK find_context_main(HWND win,LPARAM arg) {
    auto &scan=*reinterpret_cast<ContextMainScan *>(arg);
    if(whole_window_xid(win)!=scan.xid || GetAncestor(win,GA_ROOT)!=win) return TRUE;
    DWORD pid=0;
    if(!owner(win,pid,nullptr)) return TRUE;
    ++scan.matches; scan.result=win; scan.pid=pid;
    return TRUE;
}
static void write_context_main(const Client &c) {
    ContextMainScan scan{c.main_context_xid};
    if(scan.xid) EnumWindows(find_context_main,reinterpret_cast<LPARAM>(&scan));
    RECT r{}; DWORD pid=0;
    if(scan.matches!=1 || !scan.result || !owner(scan.result,pid,nullptr) || pid!=scan.pid ||
       whole_window_xid(scan.result)!=scan.xid || GetAncestor(scan.result,GA_ROOT)!=scan.result ||
       !GetWindowRect(scan.result,&r) || r.right<=r.left || r.bottom<=r.top) {
        std::printf("null"); return;
    }
    std::printf("{\"x11_window\":%llu,\"hwnd\":%llu,\"pid\":%lu,\"rect\":[%ld,%ld,%ld,%ld],\"foreground\":%s}",
        scan.xid,static_cast<unsigned long long>(reinterpret_cast<uintptr_t>(scan.result)),
        static_cast<unsigned long>(pid),r.left,r.top,r.right-r.left,r.bottom-r.top,
        GetForegroundWindow()==scan.result?"true":"false");
}

// Read-only message nodes are distinct from the writable composer. The exact
// root-descendant binding remains mandatory; a failed coordinate hit is not
// a reason to withhold a read-only node. Never inspect a password or draft.
static const char *room_readonly_source(IUIAutomationElement *e) {
    if(explicit_bool(e,UIA_IsPasswordPropertyId)!=0) return nullptr;
    int prop=explicit_bool(e,UIA_ValueIsReadOnlyPropertyId);
    if(prop==0) return nullptr;
    auto value=pattern<IUIAutomationValuePattern>(e,UIA_ValuePatternId,IID_IUIAutomationValuePattern);
    BOOL ro=FALSE;
    const HRESULT value_status=value?value->get_CurrentIsReadOnly(&ro):E_NOTIMPL;
    if(value_status==S_OK && !ro) return nullptr;
    auto legacy=pattern<IUIAutomationLegacyIAccessiblePattern>(e,UIA_LegacyIAccessiblePatternId,IID_IUIAutomationLegacyIAccessiblePattern);
    DWORD state=0;
    const bool legacy_state=legacy && SUCCEEDED(legacy->get_CurrentState(&state));
    if(legacy_state && (state&STATE_SYSTEM_PROTECTED)) return nullptr;
    auto tp=pattern<IUIAutomationTextPattern>(e,UIA_TextPatternId,IID_IUIAutomationTextPattern);
    IUIAutomationTextRange *raw_range=nullptr;
    int text_ro=-1;
    if(tp && SUCCEEDED(tp->get_DocumentRange(&raw_range)) && raw_range) {
        Ptr<IUIAutomationTextRange> range(raw_range);
        VARIANT attribute; VariantInit(&attribute);
        if(SUCCEEDED(range->GetAttributeValue(40015 /* UIA_IsReadOnlyAttributeId (SDK) */,&attribute)) && V_VT(&attribute)==VT_BOOL)
            text_ro=V_BOOL(&attribute)!=VARIANT_FALSE;
        VariantClear(&attribute);
    }
    if(text_ro==0) return nullptr;
    if(prop==1 || (value_status==S_OK && ro)) return "value_readonly";
    if(legacy_state && (state&STATE_SYSTEM_READONLY)) return "legacy_readonly";
    if(text_ro==1) return "text_readonly";
    return nullptr;
}

static bool room_bubble_member(const Client &c,IUIAutomationElement *e,const RECT &r,LONG boundary) {
    CONTROLTYPEID type=0; RECT current{};
    return scoped_diagnostic_name_member(c,e,r) &&
        explicit_bool(e,UIA_IsOffscreenPropertyId)==0 &&
        explicit_bool(e,UIA_IsPasswordPropertyId)==0 &&
        SUCCEEDED(e->get_CurrentControlType(&type)) && type==UIA_EditControlTypeId &&
        SUCCEEDED(e->get_CurrentBoundingRectangle(&current)) && EqualRect(&r,&current) &&
        r.top>=c.bounds.top+76 && r.bottom<=boundary && r.right-r.left>=8 && r.bottom-r.top>=8;
}

struct RoomBubbleRead {
    int id;
    const char *proof;
    String name,value,text;
};

static String bounded_bubble_text(BSTR raw) {
    String result(raw);
    if(!result || SysStringLen(result.get())>2048 || SysStringLen(result.get())!=wcslen(result.get())) return {};
    for(UINT i=0;i<SysStringLen(result.get());++i) {
        const unsigned ch=result.get()[i];
        if((ch<32 && ch!=9 && ch!=10 && ch!=13) || (ch>=127 && ch<=159)) return {};
        if(ch>=0xd800 && ch<=0xdbff) {
            if(++i>=SysStringLen(result.get()) || result.get()[i]<0xdc00 || result.get()[i]>0xdfff) return {};
        } else if(ch>=0xdc00 && ch<=0xdfff) return {};
    }
    return result;
}

// TextPattern's document range can refer to a larger editor. Read it only
// when every returned text rectangle is contained in the verified bubble.
static bool range_within_bubble(IUIAutomationTextRange *range,const RECT &r) {
    SAFEARRAY *boxes=nullptr;
    if(FAILED(range->GetBoundingRectangles(&boxes)) || !boxes) return false;
    LONG lo=0,hi=-1;
    VARTYPE vt=VT_EMPTY;
    bool valid=SafeArrayGetDim(boxes)==1 && SUCCEEDED(SafeArrayGetVartype(boxes,&vt)) && vt==VT_R8 &&
        SUCCEEDED(SafeArrayGetLBound(boxes,1,&lo)) && SUCCEEDED(SafeArrayGetUBound(boxes,1,&hi)) &&
        hi>=lo && (hi-lo+1)%4==0 && hi-lo+1<=256;
    double *coords=nullptr;
    if(valid && SUCCEEDED(SafeArrayAccessData(boxes,reinterpret_cast<void **>(&coords))) && coords) {
        for(LONG i=0;i<hi-lo+1;i+=4) {
            const double x=coords[i],y=coords[i+1],w=coords[i+2],h=coords[i+3];
            if(!(w>0 && h>0 && x>=r.left-2 && y>=r.top-2 &&
                 x+w<=r.right+2 && y+h<=r.bottom+2)) { valid=false; break; }
        }
        SafeArrayUnaccessData(boxes);
    } else valid=false;
    SafeArrayDestroy(boxes);
    return valid;
}

// GetBoundingRectangles reports visible rectangles only, not whether a
// DocumentRange contains offscreen text. Read the visible bubble range itself.
static String visible_bubble_text(const Client &c,IUIAutomationElement *e,const RECT &r) {
    auto tp=pattern<IUIAutomationTextPattern>(e,UIA_TextPatternId,IID_IUIAutomationTextPattern);
    IUIAutomationTextRangeArray *raw_ranges=nullptr;
    if(!tp || tp->GetVisibleRanges(&raw_ranges)!=S_OK || !raw_ranges) return {};
    Ptr<IUIAutomationTextRangeArray> ranges(raw_ranges);
    int n=0;
    if(ranges->get_Length(&n)!=S_OK || n!=1) return {};
    IUIAutomationTextRange *raw_range=nullptr;
    if(ranges->GetElement(0,&raw_range)!=S_OK || !raw_range) return {};
    Ptr<IUIAutomationTextRange> range(raw_range);
    IUIAutomationElement *raw_enclosing=nullptr;
    if(range->GetEnclosingElement(&raw_enclosing)!=S_OK || !raw_enclosing) return {};
    Ptr<IUIAutomationElement> enclosing(raw_enclosing);
    BOOL same_element=FALSE;
    if(c.uia->CompareElements(e,enclosing.get(),&same_element)!=S_OK || !same_element ||
       !range_within_bubble(range.get(),r)) return {};
    BSTR value=nullptr;
    if(range->GetText(2049,&value)==S_OK) return bounded_bubble_text(value);
    SysFreeString(value);
    return {};
}

static RoomBubbleRead read_room_bubble(const Client &c,int id,IUIAutomationElement *e,const RECT &r,const char *proof) {
    RoomBubbleRead out{id,proof,{},{},{}};
    BSTR raw=nullptr;
    if(e->get_CurrentName(&raw)==S_OK) out.name=bounded_bubble_text(raw);
    else SysFreeString(raw);
    raw=nullptr;
    VARIANT property; VariantInit(&property);
    if(SUCCEEDED(e->GetCurrentPropertyValueEx(UIA_ValueValuePropertyId,TRUE,&property)) &&
       V_VT(&property)==VT_BSTR && V_BSTR(&property))
        out.value=bounded_bubble_text(SysAllocStringLen(V_BSTR(&property),SysStringLen(V_BSTR(&property))));
    VariantClear(&property);
    auto value=pattern<IUIAutomationValuePattern>(e,UIA_ValuePatternId,IID_IUIAutomationValuePattern);
    BOOL ro=FALSE;
    if(!out.value && value && value->get_CurrentIsReadOnly(&ro)==S_OK && ro) {
        if(value->get_CurrentValue(&raw)==S_OK) out.value=bounded_bubble_text(raw);
        else SysFreeString(raw);
    }
    if(!out.value) {
        raw=nullptr;
        auto legacy=pattern<IUIAutomationLegacyIAccessiblePattern>(e,UIA_LegacyIAccessiblePatternId,IID_IUIAutomationLegacyIAccessiblePattern);
        DWORD state=0;
        if(legacy && SUCCEEDED(legacy->get_CurrentState(&state)) &&
           (state&STATE_SYSTEM_READONLY) && !(state&STATE_SYSTEM_PROTECTED)) {
            if(legacy->get_CurrentValue(&raw)==S_OK) out.value=bounded_bubble_text(raw);
            else SysFreeString(raw);
        }
    }
    out.text=visible_bubble_text(c,e,r);
    return out;
}

static void write_bubble_string(const String &s) {
    if(!s) { std::printf("null"); return; }
    std::putchar('"');
    for(UINT i=0;i<SysStringLen(s.get());++i) std::printf("\\u%04x",unsigned(s.get()[i]));
    std::putchar('"');
}


static LONG room_bubble_boundary(const Client &c,IUIAutomationElementArray *controls) {
    const LONG width=c.bounds.right-c.bounds.left,height=c.bounds.bottom-c.bounds.top;
    const LONG fallback=c.bounds.top+height*65/100;
    LONG candidate=0;
    int candidates=0;
    const int n=count(controls);
    for(int i=0;i<n;++i) {
        auto e=at(controls,i); RECT r{}; CONTROLTYPEID type=0;
        if(!e || FAILED(e->get_CurrentControlType(&type)) || type!=UIA_EditControlTypeId ||
           FAILED(e->get_CurrentBoundingRectangle(&r)) || !scoped_diagnostic_name_member(c,e.get(),r) ||
           r.top<fallback || r.bottom<c.bounds.top+height*80/100 || r.right-r.left<width/3 ||
           explicit_bool(e.get(),UIA_IsPasswordPropertyId)!=0 ||
           explicit_bool(e.get(),UIA_ValueIsReadOnlyPropertyId)!=0) continue;
        candidate=r.top; ++candidates;
    }
    return candidates==1?candidate:fallback;
}

// Independent provider diagnostics. No raw per-provider values reach logs;
// legacy production message readers do not call these functions.
struct BubbleProvider {
    const char *status="unavailable";
    HRESULT hr=E_NOTIMPL;
    int type=VT_EMPTY,length=-1;
    String data{};
};
static constexpr const char *bubble_provider_keys[]={
    "uia_name_property","uia_current_name","uia_value_property","uia_value_pattern",
    "legacy_name","legacy_value","uia_text","msaa_name","msaa_value"
};
static void provider_bstr(BubbleProvider &p,HRESULT hr,BSTR raw) {
    p=BubbleProvider{}; p.hr=hr;
    if(hr!=S_OK || !raw) { SysFreeString(raw); return; }
    p.type=VT_BSTR; p.length=static_cast<int>(SysStringLen(raw));
    p.data=bounded_bubble_text(raw);
    p.status=!p.data?"rejected":p.length?"read":"empty";
}
static void provider_property(BubbleProvider &p,IUIAutomationElement *e,PROPERTYID prop) {
    VARIANT v; VariantInit(&v);
    const HRESULT hr=e->GetCurrentPropertyValueEx(prop,TRUE,&v);
    if(hr==S_OK && V_VT(&v)==VT_BSTR && V_BSTR(&v))
        provider_bstr(p,hr,SysAllocStringLen(V_BSTR(&v),SysStringLen(V_BSTR(&v))));
    else {
        p.hr=hr; p.type=V_VT(&v);
        // An unsupported property's reserved sentinel is a VT_UNKNOWN
        // object, not a provider string or a meaningful empty string.
        if(hr==S_OK && V_VT(&v)!=VT_UNKNOWN && V_VT(&v)!=VT_EMPTY && V_VT(&v)!=VT_NULL)
            p.status="type_mismatch";
    }
    VariantClear(&v);
}
struct ProviderScope {
    CONTROLTYPEID role=0;
    int offscreen=-1,password=-1,offscreen_getter=-1,password_getter=-1;
    HRESULT offscreen_hr=E_NOTIMPL,password_hr=E_NOTIMPL;
};
// List Name providers are read independently. The source metadata contains
// no text; only the final coherent Name can be returned to the authorized
// caller. A fallback-only source never authorizes a mouse/keyboard action.
// List Name diagnostics deliberately do not reuse bubble-body content
// filters. Preserve the full provider BSTR and compare its explicit length.
static void provider_name_bstr(BubbleProvider &p,HRESULT hr,BSTR raw) {
    p=BubbleProvider{}; p.hr=hr;
    if(hr!=S_OK || !raw) {SysFreeString(raw); return;}
    p.type=VT_BSTR; p.length=static_cast<int>(SysStringLen(raw));
    if(p.length==0 || bounded_ordinary_name(raw)) {
        p.status=p.length?"read":"empty";
        p.data.reset(raw);
    } else {
        // Rejected + length distinguishes an oversized Name (>2048) from
        // malformed bounded UTF-16; no content or length-truncated string.
        p.status="rejected"; SysFreeString(raw);
    }
}
static void provider_name_property(BubbleProvider &p,IUIAutomationElement *e) {
    VARIANT v; VariantInit(&v);
    const HRESULT hr=e->GetCurrentPropertyValueEx(UIA_NamePropertyId,TRUE,&v);
    if(hr==S_OK && V_VT(&v)==VT_BSTR && V_BSTR(&v))
        provider_name_bstr(p,hr,SysAllocStringLen(V_BSTR(&v),SysStringLen(V_BSTR(&v))));
    else {
        p.hr=hr; p.type=V_VT(&v);
        if(hr==S_OK && V_VT(&v)!=VT_UNKNOWN && V_VT(&v)!=VT_EMPTY && V_VT(&v)!=VT_NULL)
            p.status="type_mismatch";
    }
    VariantClear(&v);
}
static bool identical_name_bstr(BSTR a,BSTR b) {
    return a && b && SysStringLen(a)==SysStringLen(b) &&
        wmemcmp(a,b,SysStringLen(a))==0;
}

static constexpr const char *list_name_provider_keys[]={
    "uia_current_name","uia_name_property","legacy_iaccessible","msaa_name"
};
struct ListNameProviderReceipt {
    int id=0;
    bool verified=false;
    std::array<BubbleProvider,4> sources{};
    void block() {
        verified=false;
        for(auto &source:sources) {
            source=BubbleProvider{};
            source.status="unsafe";
        }
    }
};
static void read_list_msaa_name(const Client &c,IUIAutomationLegacyIAccessiblePattern *legacy,
                                const RECT &rect,BubbleProvider &out) {
    if(!legacy) return;
    out.status="unsafe";
    IAccessible *raw=nullptr;
    const HRESULT access_hr=legacy->GetIAccessible(&raw);
    Ptr<IAccessible> acc(raw);
    out.hr=access_hr;
    int child_id=-1;
    HWND owner_window=nullptr;
    if(access_hr!=S_OK || !acc || legacy->get_CurrentChildId(&child_id)!=S_OK || child_id<0 ||
       WindowFromAccessibleObject(acc.get(),&owner_window)!=S_OK || !room_owns_hwnd(c,owner_window)) return;
    VARIANT child,role,state; VariantInit(&child); VariantInit(&role); VariantInit(&state);
    V_VT(&child)=VT_I4; V_I4(&child)=child_id;
    const auto prove=[&] {
        LONG x=0,y=0,w=0,h=0;
        VariantClear(&role); VariantClear(&state);
        return c.guard() && WindowFromAccessibleObject(acc.get(),&owner_window)==S_OK &&
            room_owns_hwnd(c,owner_window) &&
            acc->get_accRole(child,&role)==S_OK && V_VT(&role)==VT_I4 &&
            (V_I4(&role)==ROLE_SYSTEM_LISTITEM || V_I4(&role)==ROLE_SYSTEM_ROW) &&
            acc->get_accState(child,&state)==S_OK && V_VT(&state)==VT_I4 &&
            !(V_I4(&state)&(STATE_SYSTEM_PROTECTED|STATE_SYSTEM_INVISIBLE|STATE_SYSTEM_OFFSCREEN)) &&
            acc->accLocation(&x,&y,&w,&h,child)==S_OK &&
            x==rect.left && y==rect.top && w==rect.right-rect.left && h==rect.bottom-rect.top;
    };
    if(prove()) {
        BSTR text=nullptr;
        const HRESULT hr=acc->get_accName(child,&text);
        if(prove()) provider_name_bstr(out,hr,text);
        else SysFreeString(text);
    }
    VariantClear(&child); VariantClear(&role); VariantClear(&state);
}

static DiagnosticName read_scoped_list_name(const Client &c,IUIAutomationElement *e,const RECT &r,
                                           ListNameProviderReceipt &receipt,bool &old_action_label) {
    receipt.verified=true;
    auto &p=receipt.sources;
    old_action_label=false;
    BSTR raw=nullptr;
    HRESULT hr=e->get_CurrentName(&raw);
    provider_name_bstr(p[0],hr,raw);
    provider_name_property(p[1],e);
    // CurrentName can manufacture a default empty value. Count it as a
    // meaningful provider empty only if the explicit property agrees.
    if(p[0].length==0 && std::strcmp(p[1].status,"empty")) {
        p[0].data.reset(); p[0].length=-1; p[0].status="unavailable";
    }
    auto legacy=pattern<IUIAutomationLegacyIAccessiblePattern>(e,UIA_LegacyIAccessiblePatternId,IID_IUIAutomationLegacyIAccessiblePattern);
    if(legacy) {
        DWORD state=0;
        const HRESULT status=legacy->get_CurrentState(&state);
        if(status==S_OK && !(state&(STATE_SYSTEM_PROTECTED|STATE_SYSTEM_INVISIBLE|STATE_SYSTEM_OFFSCREEN))) {
            raw=nullptr; hr=legacy->get_CurrentName(&raw);
            provider_name_bstr(p[2],hr,raw);
            read_list_msaa_name(c,legacy.get(),r,p[3]);
        } else if(status!=S_OK) {
            // A missing legacy state cannot prove protection; unlike the
            // CurrentName/explicit UIA path, do not retrieve legacy content.
            p[2].status=p[3].status="unsafe";p[2].hr=p[3].hr=status;
        } else {
            receipt.block();
            return {"blocked_scope",nullptr,{}};
        }
    }
    if(!c.guard()) {receipt.block();return {"blocked_scope",nullptr,{}};}
    BubbleProvider *first=nullptr;
    bool conflict=false;
    for(auto &item:p) {
        if(!std::strcmp(item.status,"rejected") && item.length>0) conflict=true;
        if(std::strcmp(item.status,"read") || !item.data) continue;
        if(!first) first=&item;
        else if(!identical_name_bstr(item.data.get(),first->data.get())) conflict=true;
    }
    if(conflict) {
        for(auto &item:p) if(!std::strcmp(item.status,"read")) item.status="conflict";
        return {"blocked_policy",nullptr,{}};
    }
    // Retain former source preference IF independently corroborated by the
    // old source. Explicit Name / native MSAA are new read-only fallback.
    for(size_t index:{size_t(0),size_t(2),size_t(1),size_t(3)}) {
        auto &item=p[index];
        if(std::strcmp(item.status,"read") || !item.data) continue;
        old_action_label=(index==0 || index==2) && diagnostic_list_name(item.data.get());
        return {"read",list_name_provider_keys[index],String(SysAllocStringLen(item.data.get(),SysStringLen(item.data.get())))};
    }
    for(size_t index:{size_t(0),size_t(2),size_t(1),size_t(3)}) {
        if(!std::strcmp(p[index].status,"empty")) return {"empty",list_name_provider_keys[index],{}};
    }
    return {"unavailable",nullptr,{}};
}

static void write_list_name_provider(const std::vector<ListNameProviderReceipt> &receipts) {
    std::printf(",\"list_name_provider\":[");
    bool comma=false;
    for(const auto &receipt:receipts) {
        std::printf("%s{\"id\":%d,\"scope\":\"%s\",\"sources\":{",
                    comma?",":"",receipt.id,receipt.verified?"verified":"blocked");
        for(size_t i=0;i<receipt.sources.size();++i) {
            const auto &v=receipt.sources[i];
            std::printf("%s\"%s\":{\"status\":\"%s\",\"hr\":%ld,\"type\":%d,\"length\":%d}",
                i?",":"",list_name_provider_keys[i],v.status,static_cast<long>(v.hr),v.type,v.length);
        }
        std::printf("}}");comma=true;
    }
    std::putchar(']');
}
static bool diagnostic_history_member(const Client &c,IUIAutomationElement *e,const RECT &r,LONG boundary,bool &edit,bool main=false,ProviderScope *scope=nullptr) {
    CONTROLTYPEID role=0; RECT now{};
    ProviderScope result;
    BOOL off=TRUE,password=TRUE;
    result.offscreen=explicit_bool(e,UIA_IsOffscreenPropertyId);
    result.password=explicit_bool(e,UIA_IsPasswordPropertyId);
    result.offscreen_hr=e->get_CurrentIsOffscreen(&off);
    result.password_hr=e->get_CurrentIsPassword(&password);
    if(result.offscreen_hr==S_OK) result.offscreen_getter=off?1:0;
    if(result.password_hr==S_OK) result.password_getter=password?1:0;
    if(!scoped_diagnostic_name_member(c,e,r) || result.offscreen!=0 || result.password!=0 ||
        result.offscreen_getter==1 || result.password_getter==1 ||
        FAILED(e->get_CurrentControlType(&role)) ||
        (role!=UIA_EditControlTypeId && role!=UIA_TextControlTypeId && role!=UIA_HeaderControlTypeId && role!=UIA_HeaderItemControlTypeId) ||
        FAILED(e->get_CurrentBoundingRectangle(&now)) || !EqualRect(&r,&now) ||
        r.top<c.bounds.top || r.bottom>boundary || r.right-r.left<8 || r.bottom-r.top<8)
        return false;
    result.role=role; if(scope) *scope=result;
    edit=role==UIA_EditControlTypeId;
    if(edit) return !main && r.top>=c.bounds.top+76 && room_readonly_source(e)!=nullptr;
    // Static Text role is independent of Edit's writable composer. Explicit
    // contradictory Value/Text/legacy states still veto this narrow read.
    if(explicit_bool(e,UIA_ValueIsReadOnlyPropertyId)==0) return false;
    auto value=pattern<IUIAutomationValuePattern>(e,UIA_ValuePatternId,IID_IUIAutomationValuePattern);
    BOOL ro=FALSE;
    if(value && (value->get_CurrentIsReadOnly(&ro)!=S_OK || !ro)) return false;
    auto legacy=pattern<IUIAutomationLegacyIAccessiblePattern>(e,UIA_LegacyIAccessiblePatternId,IID_IUIAutomationLegacyIAccessiblePattern);
    DWORD state=0;
    if(legacy && (legacy->get_CurrentState(&state)!=S_OK ||
        state&(STATE_SYSTEM_PROTECTED|STATE_SYSTEM_INVISIBLE|STATE_SYSTEM_OFFSCREEN|STATE_SYSTEM_UNAVAILABLE)))
        return false;
    return c.guard();
}
// Read native IAccessible from the exact root-descendant legacy child.
// A concrete MSAA owner, role, state and exact accLocation are mandatory;
// point hit failure is not a veto for this read-only operation.
static void diagnostic_msaa(const Client &c,IUIAutomationLegacyIAccessiblePattern *legacy,
                            const RECT &rect,bool edit,BubbleProvider &name,BubbleProvider &value) {
    if(!legacy) return;
    name.status=value.status="unsafe";
    IAccessible *legacy_raw=nullptr;
    int child_id=0;
    HRESULT hr=legacy->GetIAccessible(&legacy_raw);
    Ptr<IAccessible> known(legacy_raw);
    name.hr=value.hr=hr;
    if(hr!=S_OK || !known) return;
    hr=legacy->get_CurrentChildId(&child_id);
    name.hr=value.hr=hr;
    if(hr!=S_OK || child_id<0) return;
    VARIANT child,role,state; VariantInit(&child); VariantInit(&role); VariantInit(&state);
    V_VT(&child)=VT_I4; V_I4(&child)=child_id;
    HWND hwnd=nullptr; LONG x=0,y=0,w=0,h=0;
    const bool same_child=SUCCEEDED(WindowFromAccessibleObject(known.get(),&hwnd)) &&
        room_owns_hwnd(c,hwnd) &&
        known->get_accRole(child,&role)==S_OK && V_VT(&role)==VT_I4 &&
        V_I4(&role)==(edit?ROLE_SYSTEM_TEXT:ROLE_SYSTEM_STATICTEXT) &&
        known->get_accState(child,&state)==S_OK && V_VT(&state)==VT_I4 &&
        !(V_I4(&state)&(STATE_SYSTEM_PROTECTED|STATE_SYSTEM_INVISIBLE|STATE_SYSTEM_OFFSCREEN|STATE_SYSTEM_UNAVAILABLE)) &&
        (!edit || (V_I4(&state)&STATE_SYSTEM_READONLY)) &&
        known->accLocation(&x,&y,&w,&h,child)==S_OK &&
        x==rect.left && y==rect.top && w==rect.right-rect.left && h==rect.bottom-rect.top && c.guard();
    if(same_child) {
        BSTR raw=nullptr; HRESULT status=known->get_accName(child,&raw);
        name.status="unavailable"; provider_bstr(name,status,raw);
        raw=nullptr;
        status=known->get_accValue(child,&raw);
        value.status="unavailable"; provider_bstr(value,status,raw);
    }
    VariantClear(&child); VariantClear(&role); VariantClear(&state);
}

// A separate, bounded native MSAA client-root inventory supplies a fallback
// when UIA's Legacy route is missing. Only geometry, role and state are
// collected until one exact candidate survives a complete traversal.
struct MsaaHistoryCandidate {
    Ptr<IAccessible> object;
    LONG id=0;
    RECT rect{};
    bool edit=false;
};
struct MsaaTextIndex {
    // The history instance only accepts read-only edits. A separate one-shot
    // index may look up a writable Edit at one exact diagnostic rectangle.
    const RECT *const draft_rect;
    explicit MsaaTextIndex(const RECT *draft=nullptr):draft_rect(draft) {}
    bool scanned=false,complete=false;
    int budget=128;
    HRESULT status=E_NOTIMPL;
    std::vector<MsaaHistoryCandidate> candidates;
    bool identify(const Client &c,IAccessible *acc,LONG id,RECT &rect,bool &edit,bool &safe) {
        VARIANT child,role,state;
        VariantInit(&child); VariantInit(&role); VariantInit(&state);
        V_VT(&child)=VT_I4; V_I4(&child)=id;
        safe=false;
        const HRESULT role_status=acc->get_accRole(child,&role);
        bool ok=role_status==S_OK && V_VT(&role)==VT_I4;
        if(ok && (V_I4(&role)==ROLE_SYSTEM_TEXT || V_I4(&role)==ROLE_SYSTEM_STATICTEXT)) {
            edit=V_I4(&role)==ROLE_SYSTEM_TEXT;
            LONG x=0,y=0,w=0,h=0;
            HWND window=nullptr;
            ok=acc->accLocation(&x,&y,&w,&h,child)==S_OK &&
                w>0 && h>0 && x>=-32768 && y>=-32768 &&
                x<=32768 && y<=32768 && w<=32768 && h<=32768;
            if(ok) {
                rect={x,y,x+w,y+h};
                // Offscreen or protected entries are never read. Their
                // geometry cannot authorize a transfer from the provider.
                safe=acc->get_accState(child,&state)==S_OK && V_VT(&state)==VT_I4 &&
                    !(V_I4(&state)&(STATE_SYSTEM_PROTECTED|STATE_SYSTEM_INVISIBLE|STATE_SYSTEM_OFFSCREEN|STATE_SYSTEM_UNAVAILABLE)) &&
                    (draft_rect ? (edit && EqualRect(&rect,draft_rect) && !(V_I4(&state)&STATE_SYSTEM_READONLY))
                                : (!edit || (V_I4(&state)&STATE_SYSTEM_READONLY))) &&
                    WindowFromAccessibleObject(acc,&window)==S_OK && room_owns_hwnd(c,window) &&
                    c.guard();
            }
        }
        VariantClear(&child); VariantClear(&role); VariantClear(&state);
        return ok;
    }
    bool scan(const Client &c,IAccessible *acc,LONG id,int depth) {
        if(!c.guard() || --budget<0) return false;
        // A native client tree can include proxies to other windows. Do not
        // walk a foreign object or a hidden/protected subtree even for metadata.
        HWND owner_window=nullptr;
        if(WindowFromAccessibleObject(acc,&owner_window)!=S_OK || !room_owns_hwnd(c,owner_window)) return false;
        VARIANT child,state; VariantInit(&child); VariantInit(&state);
        V_VT(&child)=VT_I4; V_I4(&child)=id;
        const HRESULT state_status=acc->get_accState(child,&state);
        const bool known_state=state_status==S_OK && V_VT(&state)==VT_I4;
        const bool protected_subtree=known_state &&
            (V_I4(&state)&(STATE_SYSTEM_PROTECTED|STATE_SYSTEM_INVISIBLE|STATE_SYSTEM_OFFSCREEN));
        VariantClear(&state); VariantClear(&child);
        if(!known_state || !c.guard()) return false;
        if(protected_subtree) return true; // no descendant text from hidden/credential controls
        RECT rect{}; bool edit=false,safe=false;
        if(!identify(c,acc,id,rect,edit,safe)) return false;
        if(safe) {
            acc->AddRef();
            candidates.push_back({Ptr<IAccessible>(acc),id,rect,edit});
        }
        if(id!=CHILDID_SELF) return true;
        LONG count=0;
        if(acc->get_accChildCount(&count)!=S_OK || count<0 || count>budget || count>128 ||
            (depth>=8 && count>0)) return false;
        if(count==0) return true;
        VARIANT children[128]{};
        for(LONG i=0;i<count;++i) VariantInit(&children[i]);
        LONG obtained=0;
        bool ok=AccessibleChildren(acc,0,count,children,&obtained)==S_OK && obtained==count;
        for(LONG i=0;i<obtained && ok;++i) {
            auto &child=children[i];
            if(V_VT(&child)==VT_DISPATCH && V_DISPATCH(&child)) {
                IAccessible *raw=nullptr;
                HRESULT hr=V_DISPATCH(&child)->QueryInterface(IID_IAccessible,reinterpret_cast<void **>(&raw));
                Ptr<IAccessible> descendant(raw);
                ok=hr==S_OK && descendant && scan(c,descendant.get(),CHILDID_SELF,depth+1);
            } else if(V_VT(&child)==VT_I4 && V_I4(&child)>0) {
                ok=scan(c,acc,V_I4(&child),depth+1);
            } else ok=false;
        }
        for(LONG i=0;i<count;++i) VariantClear(&children[i]);
        return ok && c.guard();
    }
    void read(const Client &c,const RECT &rect,bool edit,BubbleProvider &name,BubbleProvider &value) {
        if(!c.guard()) return;
        if(!scanned) {
            scanned=true;
            IAccessible *raw=nullptr;
            status=AccessibleObjectFromWindow(c.hwnd,OBJID_CLIENT,IID_IAccessible,reinterpret_cast<void **>(&raw));
            Ptr<IAccessible> root(raw);
            HWND hwnd=nullptr;
            complete=status==S_OK && root &&
                WindowFromAccessibleObject(root.get(),&hwnd)==S_OK && room_owns_hwnd(c,hwnd) &&
                scan(c,root.get(),CHILDID_SELF,0);
        }
        const bool need_name=!draft_rect && std::strcmp(name.status,"read") && std::strcmp(name.status,"empty");
        const bool need_value=std::strcmp(value.status,"read") && std::strcmp(value.status,"empty");
        if(!need_name && !need_value) return;
        if(!complete) {
            if(need_name) {name=BubbleProvider{};name.status="unsafe";name.hr=status;}
            if(need_value) {value=BubbleProvider{};value.status="unsafe";value.hr=status;}
            return;
        }
        MsaaHistoryCandidate *target=nullptr;
        for(auto &item:candidates) {
            if(item.edit!=edit || !EqualRect(&item.rect,&rect)) continue;
            if(target) {
                if(need_name) name.status="conflict";
                if(need_value) value.status="conflict";
                return;
            }
            target=&item;
        }
        if(!target) return;
        RECT latest{}; bool latest_edit=false,safe=false;
        if(!identify(c,target->object.get(),target->id,latest,latest_edit,safe) ||
            !safe || latest_edit!=edit || !EqualRect(&latest,&rect) || !c.guard()) return;
        VARIANT child; VariantInit(&child); V_VT(&child)=VT_I4; V_I4(&child)=target->id;
        if(need_name) {
            BSTR raw=nullptr; HRESULT hr=target->object->get_accName(child,&raw);
            name=BubbleProvider{}; provider_bstr(name,hr,raw);
        }
        if(need_value) {
            BSTR raw=nullptr; HRESULT hr=target->object->get_accValue(child,&raw);
            value=BubbleProvider{}; provider_bstr(value,hr,raw);
        }
        VariantClear(&child);
        if(!identify(c,target->object.get(),target->id,latest,latest_edit,safe) ||
            !safe || latest_edit!=edit || !EqualRect(&latest,&rect) || !c.guard()) {
            if(need_name) {name=BubbleProvider{};name.status="unsafe";}
            if(need_value) {value=BubbleProvider{};value.status="unsafe";}
        }
    }
};
using MsaaHistoryIndex = MsaaTextIndex;
struct ProviderRead {
    RoomBubbleRead read;
    bool edit;
    std::array<BubbleProvider,9> channels{};
    ProviderScope scope{};
};
static ProviderRead diagnose_room_text(const Client &c,int id,IUIAutomationElement *e,const RECT &r,const char *proof,bool edit,MsaaHistoryIndex &msaa) {
    ProviderRead out{{id,proof,{},{},{}},edit,{}, {}};
    auto &p=out.channels;
    provider_property(p[0],e,UIA_NamePropertyId);
    BSTR raw=nullptr; HRESULT hr=e->get_CurrentName(&raw);
    provider_bstr(p[1],hr,raw);
    if(p[0].type==VT_UNKNOWN && p[1].length==0) {p[1].data.reset();p[1].length=-1;p[1].status="unavailable";}
    provider_property(p[2],e,UIA_ValueValuePropertyId);
    auto val=pattern<IUIAutomationValuePattern>(e,UIA_ValuePatternId,IID_IUIAutomationValuePattern);
    BOOL ro=FALSE;
    if(val) {
        hr=val->get_CurrentIsReadOnly(&ro);
        if(hr==S_OK && ro) { raw=nullptr; hr=val->get_CurrentValue(&raw); provider_bstr(p[3],hr,raw); }
        else { p[3].status="unsafe"; p[3].hr=hr; }
    }
    auto legacy=pattern<IUIAutomationLegacyIAccessiblePattern>(e,UIA_LegacyIAccessiblePatternId,IID_IUIAutomationLegacyIAccessiblePattern);
    DWORD state=0;
    if(legacy) {
        hr=legacy->get_CurrentState(&state);
        if(hr==S_OK && !(state&(STATE_SYSTEM_PROTECTED|STATE_SYSTEM_INVISIBLE|STATE_SYSTEM_OFFSCREEN|STATE_SYSTEM_UNAVAILABLE)) &&
           (!edit || state&STATE_SYSTEM_READONLY)) {
            raw=nullptr; hr=legacy->get_CurrentName(&raw); provider_bstr(p[4],hr,raw);
            raw=nullptr; hr=legacy->get_CurrentValue(&raw); provider_bstr(p[5],hr,raw);
            diagnostic_msaa(c,legacy.get(),r,edit,p[7],p[8]);
        } else { p[4].status=p[5].status=p[7].status=p[8].status="unsafe"; p[4].hr=p[5].hr=hr; }
    }
    if((std::strcmp(p[7].status,"read") && std::strcmp(p[7].status,"empty")) ||
       (std::strcmp(p[8].status,"read") && std::strcmp(p[8].status,"empty")))
        msaa.read(c,r,edit,p[7],p[8]);
    auto tp=pattern<IUIAutomationTextPattern>(e,UIA_TextPatternId,IID_IUIAutomationTextPattern);
    if(tp) {
        IUIAutomationTextRangeArray *rr=nullptr;
        hr=tp->GetVisibleRanges(&rr);
        Ptr<IUIAutomationTextRangeArray> ranges(rr);
        int n=0;
        if(hr==S_OK && ranges && ranges->get_Length(&n)==S_OK && n>=1 && n<=16) {
            Ptr<IUIAutomationTextRange> previous;
            std::vector<wchar_t> combined;
            bool safe=true;
            for(int i=0;i<n && safe;++i) {
                IUIAutomationTextRange *rg=nullptr;
                hr=ranges->GetElement(i,&rg);
                Ptr<IUIAutomationTextRange> range(rg);
                if(hr!=S_OK || !range) { safe=false; break; }
                IUIAutomationElement *en=nullptr;
                hr=range->GetEnclosingElement(&en);
                Ptr<IUIAutomationElement> enclosing(en);
                BOOL equal=FALSE;
                VARIANT attr; VariantInit(&attr);
                const HRESULT attr_hr=range->GetAttributeValue(40015,&attr);
                const bool readonly=attr_hr==S_OK && V_VT(&attr)==VT_BOOL && V_BOOL(&attr)!=VARIANT_FALSE;
                VariantClear(&attr);
                safe=readonly && hr==S_OK && enclosing &&
                   c.uia->CompareElements(e,enclosing.get(),&equal)==S_OK && equal &&
                   range_within_bubble(range.get(),r) && c.guard();
                if(safe && previous) {
                    // Do not fill missing gaps or reorder provider ranges.
                    // A positive gap or overlap would invent or duplicate text.
                    int endpoint=0;
                    hr=previous->CompareEndpoints(TextPatternRangeEndpoint_End,range.get(),TextPatternRangeEndpoint_Start,&endpoint);
                    safe=hr==S_OK && endpoint==0;
                }
                if(!safe) break;
                raw=nullptr; hr=range->GetText(2049,&raw);
                auto part=bounded_bubble_text(raw);
                if(hr!=S_OK || !part || combined.size()+SysStringLen(part.get())>2048) {
                    safe=false; break;
                }
                combined.insert(combined.end(),part.get(),part.get()+SysStringLen(part.get()));
                previous=std::move(range);
            }
            if(safe && c.guard()) {
                BSTR joined=SysAllocStringLen(combined.empty()?nullptr:combined.data(),static_cast<UINT>(combined.size()));
                provider_bstr(p[6],S_OK,joined);
            } else { p[6].status="unsafe"; p[6].hr=hr; }
            if(!combined.empty()) SecureZeroMemory(combined.data(),combined.size()*sizeof(wchar_t));
        } else { p[6].status="unsafe"; p[6].hr=hr; }
    }
    // Select nonempty corroborated values; missing/empty providers must not
    // mask another provider. A disagreement is explicit metadata, no guess.
    const auto select=[&](std::initializer_list<size_t> indexes) -> String {
        BubbleProvider *chosen=nullptr; bool conflict=false;
        for(size_t idx:indexes) {
            auto &v=p[idx];
            if(!std::strcmp(v.status,"conflict")) conflict=true;
            if(!v.data || v.length<=0 || std::strcmp(v.status,"read")) continue;
            if(!chosen) chosen=&v;
            else if(!same(v.data.get(),chosen->data.get())) conflict=true;
        }
        if(conflict) {
            for(size_t idx:indexes) if(p[idx].data && p[idx].length>0) p[idx].status="conflict";
            return {};
        }
        if(chosen) return String(SysAllocStringLen(chosen->data.get(),SysStringLen(chosen->data.get())));
        for(size_t idx:indexes) if(p[idx].data && !std::strcmp(p[idx].status,"empty"))
            return String(SysAllocStringLen(nullptr,0));
        return {};
    };
    out.read.name=select({0,1,4,7});
    out.read.value=select({2,3,5,8});
    out.read.text=select({6});
    return out;
}


// Separate clipped history diagnostic. Never add a clipped element to the
// regular row/action tree. Require actual history-ancestor membership and
// positive nonsecret, visible, readonly role receipts before any text getter.
struct ClippedHistoryRead {
    int id=0; CONTROLTYPEID role=0; RECT raw{}, visible{}, pane{};
    const char *state="geometry_unverified";
    String text;
};
static bool clipped_history_scope(const Client &c,IUIAutomationElement *e,
        IUIAutomationElementArray *tree,const RECT &raw,CONTROLTYPEID role,LONG boundary,
        RECT &visible,RECT &pane) {
    const LONG width=c.bounds.right-c.bounds.left,height=c.bounds.bottom-c.bounds.top;
    if((role!=UIA_EditControlTypeId && role!=UIA_TextControlTypeId) ||
       raw.top>=c.bounds.top || raw.top<c.bounds.top-4096 ||
       raw.left<c.bounds.left || raw.right>c.bounds.right || raw.bottom>boundary ||
       raw.bottom<c.bounds.top+84 || raw.right-raw.left<8 || raw.right-raw.left>width ||
       !c.guard()) return false;
    // Do not use the clipped rectangle as an action coordinate. The contained
    // visible part is only a read-only owner/geometry witness.
    RECT body{c.bounds.left,c.bounds.top+76,c.bounds.right,boundary};
    RECT candidate{};
    if(!IntersectRect(&candidate,&raw,&body) || !scoped_diagnostic_name_member(c,e,candidate) ||
       explicit_bool(e,UIA_IsOffscreenPropertyId)!=0 || explicit_bool(e,UIA_IsPasswordPropertyId)!=0 ||
       positive_secure_edit(c,e,raw)) return false;
    BOOL off=TRUE,pw=TRUE;
    if((e->get_CurrentIsOffscreen(&off)==S_OK && off) ||
       (e->get_CurrentIsPassword(&pw)==S_OK && pw)) return false;
    // The exact native root already owns FindAll; require positive HWND or
    // exact same-root PID instead of absence of contradictory owner evidence.
    UIA_HWND handle=nullptr; int pid=0, root_pid=0;
    bool owner=false;
    if(e->get_CurrentNativeWindowHandle(&handle)==S_OK && handle)
        owner=room_owns_hwnd(c,reinterpret_cast<HWND>(handle));
    else owner=e->get_CurrentProcessId(&pid)==S_OK && pid>0 &&
        (DWORD(pid)==c.pid || (c.root->get_CurrentProcessId(&root_pid)==S_OK && root_pid==pid));
    if(!owner) return false;
    if(role==UIA_EditControlTypeId) {
        if(!room_readonly_source(e)) return false;
    } else if(explicit_bool(e,UIA_ValueIsReadOnlyPropertyId)==0) return false;
    auto legacy=pattern<IUIAutomationLegacyIAccessiblePattern>(e,UIA_LegacyIAccessiblePatternId,IID_IUIAutomationLegacyIAccessiblePattern);
    DWORD state=0;
    if(legacy && (legacy->get_CurrentState(&state)!=S_OK ||
       state&(STATE_SYSTEM_PROTECTED|STATE_SYSTEM_OFFSCREEN|STATE_SYSTEM_INVISIBLE|STATE_SYSTEM_UNAVAILABLE))) return false;
    // Geometry alone is not a history-pane proof. Find the exact candidate
    // in a bounded pane's descendants; a missing Wine comparison is a veto.
    int matches=0;
    const int n=count(tree);
    for(int i=0;i<n && c.guard();++i) {
        auto parent=at(tree,i);
        RECT r{}; CONTROLTYPEID ptype=0;
        if(!parent || parent->get_CurrentControlType(&ptype)!=S_OK ||
           (ptype!=UIA_ListControlTypeId && ptype!=UIA_DocumentControlTypeId && ptype!=UIA_PaneControlTypeId) ||
           parent->get_CurrentBoundingRectangle(&r)!=S_OK ||
           !scoped_diagnostic_name_member(c,parent.get(),r) ||
           r.top<c.bounds.top+24 || r.top>c.bounds.top+height/3 ||
           r.right-r.left<width*2/3 || r.bottom-r.top<height/4 ||
           r.bottom<boundary-height/5 || r.bottom>boundary+2 ||
           r.left>candidate.left || r.right<candidate.right || r.bottom<candidate.bottom) continue;
        VARIANT v; VariantInit(&v); V_VT(&v)=VT_I4; V_I4(&v)=role;
        auto children=c.find(parent.get(),UIA_ControlTypePropertyId,v);
        const int m=count(children.get()); int contained=0;
        for(int j=0;j<m;++j) {
            auto child=at(children.get(),j); BOOL equal=FALSE;
            if(!child || c.uia->CompareElements(child.get(),e,&equal)!=S_OK) return false;
            if(equal) ++contained;
        }
        if(contained!=1) continue;
        RECT clip{};
        if(!IntersectRect(&clip,&candidate,&r) || clip.bottom-clip.top<8) continue;
        if(++matches!=1) return false;
        visible=clip; pane=r;
    }
    RECT fresh{}; CONTROLTYPEID actual=0;
    return matches==1 && e->get_CurrentBoundingRectangle(&fresh)==S_OK && EqualRect(&fresh,&raw) &&
        e->get_CurrentControlType(&actual)==S_OK && actual==role && c.guard();
}
static ClippedHistoryRead clipped_history_read(const Client &c,int id,IUIAutomationElement *e,
        IUIAutomationElementArray *tree,const RECT &raw,LONG boundary) {
    ClippedHistoryRead out; out.id=id; out.raw=raw;
    if(e->get_CurrentControlType(&out.role)!=S_OK || out.role<0 || out.role>100000) {out.role=0;return out;}
    if(!clipped_history_scope(c,e,tree,raw,out.role,boundary,out.visible,out.pane)) return out;
    // Only an independently enclosed *visible text range* is a readable
    // clipped fragment. Whole Name/Value may describe hidden content or a
    // composite preview and cannot be promoted to the visible body.
    out.state="provider_unavailable";
    out.text=visible_bubble_text(c,e,out.visible);
    RECT visible{},pane{};
    if(!clipped_history_scope(c,e,tree,raw,out.role,boundary,visible,pane) ||
       !EqualRect(&visible,&out.visible) || !EqualRect(&pane,&out.pane)) {
        out.text.reset();out.state="scope_changed";return out;
    }
    if(out.text && SysStringLen(out.text.get())) out.state="visible_text_range";
    else out.text.reset();
    return out;
}
struct RoomProviderDiagnostics {
    LONG boundary=0;
    std::vector<ProviderRead> items;
    MsaaHistoryIndex msaa;
    size_t text_units=0;
    bool main=false;

    bool collect(const Client &c,int id,IUIAutomationElement *e,const RECT &r) {
        bool edit=false; ProviderScope initial;
        if(items.size()>=24 || !diagnostic_history_member(c,e,r,boundary,edit,main,&initial) ||
           positive_secure_edit(c,e,r)) return true;
        const char *proof=edit?room_readonly_source(e):"static_text";
        if(!proof) return true;
        auto item=diagnose_room_text(c,id,e,r,proof,edit,msaa);
        bool confirmed_edit=false;
        if(!diagnostic_history_member(c,e,r,boundary,confirmed_edit,main,&item.scope) || confirmed_edit!=edit ||
           item.scope.role!=initial.role || positive_secure_edit(c,e,r)) return false;
        for(String *value:{&item.read.name,&item.read.value,&item.read.text}) {
            if(!*value) continue;
            const auto length=SysStringLen(value->get());
            if(text_units+length>8192) value->reset();
            else text_units+=length;
        }
        items.push_back(std::move(item));
        return true;
    }

    void write(LONG origin) const {
        if(!main) std::printf(",\"room_bubble_boundary\":%ld",boundary-origin);
        for(bool edits:{true,false}) {
            if(main && edits) continue;
            std::printf(",\"%s\":[",main?"main_text_reads":edits?"room_bubble_reads":"room_text_reads");
            bool comma=false;
            for(const auto &item:items) {
                if(item.edit!=edits) continue;
                const auto &read=item.read;
                std::printf("%s{\"id\":%d,\"proof\":\"%s\",\"name\":",comma?",":"",read.id,read.proof);
                write_bubble_string(read.name);
                std::printf(",\"value\":"); write_bubble_string(read.value);
                std::printf(",\"text\":"); write_bubble_string(read.text); std::putchar('}');
                comma=true;
            }
            std::putchar(']');
        }
        std::printf(",\"%s\":[",main?"main_provider_scope":"room_provider_scope");
        bool scope_comma=false;
        for(const auto &item:items) {
            const auto &p=item.scope;
            std::printf("%s{\"id\":%d,\"role\":%d,\"offscreen\":%d,\"password\":%d,"
                        "\"offscreen_hr\":%ld,\"password_hr\":%ld,\"offscreen_getter\":%d,\"password_getter\":%d}",
                        scope_comma?",":"",item.read.id,p.role,p.offscreen,p.password,
                        static_cast<long>(p.offscreen_hr),static_cast<long>(p.password_hr),
                        p.offscreen_getter,p.password_getter);
            scope_comma=true;
        }
        std::putchar(']');
        std::printf(",\"%s\":[",main?"main_provider_diagnostics":"room_provider_diagnostics");
        bool comma=false;
        for(const auto &item:items) {
            std::printf("%s{\"id\":%d,\"sources\":{",comma?",":"",item.read.id);
            for(size_t k=0;k<item.channels.size();++k) {
                const auto &v=item.channels[k];
                std::printf("%s\"%s\":{\"status\":\"%s\",\"hr\":%ld,\"type\":%d,\"length\":%d}",
                    k?",":"",bubble_provider_keys[k],v.status,static_cast<long>(v.hr),v.type,v.length);
            }
            std::printf("}}"); comma=true;
        }
        std::putchar(']');
    }
};

struct RoomBubbleDiagnostics {
    LONG boundary=0;
    std::vector<RoomBubbleRead> items;
    size_t text_units=0;

    bool collect(const Client &c,int id,IUIAutomationElement *e,const RECT &r) {
        if(items.size()>=24 || !room_bubble_member(c,e,r,boundary)) return true;
        const char *proof=room_readonly_source(e);
        if(!proof) return true;
        auto read=read_room_bubble(c,id,e,r,proof);
        if(!room_bubble_member(c,e,r,boundary) || !room_readonly_source(e)) return false;
        for(String *value:{&read.name,&read.value,&read.text}) {
            if(!*value) continue;
            const auto length=SysStringLen(value->get());
            if(text_units+length>8192) value->reset();
            else text_units+=length;
        }
        items.push_back(std::move(read));
        return true;
    }

    void write(LONG origin) const {
        std::printf(",\"room_bubble_boundary\":%ld,\"room_bubble_reads\":[",boundary-origin);
        for(size_t i=0;i<items.size();++i) {
            const auto &read=items[i];
            std::printf("%s{\"id\":%d,\"proof\":\"%s\",\"name\":",i?",":"",read.id,read.proof);
            write_bubble_string(read.name);
            std::printf(",\"value\":"); write_bubble_string(read.value);
            std::printf(",\"text\":"); write_bubble_string(read.text); std::putchar('}');
        }
        std::putchar(']');
    }
};



// Internal signed-in Chats Name panel only. Report search empty/nonempty
// bits, not raw Value, Text, equality, or an input/action capability.
struct NamedPanelSearchState {
    int index=-1;
    RECT rect{};
    int flags=0;
};

static bool named_panel_search_geometry(const Client &c,const RECT &r) {
    const LONG width=c.bounds.right-c.bounds.left,height=c.bounds.bottom-c.bounds.top;
    const LONG x=r.left-c.bounds.left,y=r.top-c.bounds.top,w=r.right-r.left,h=r.bottom-r.top;
    const double rail=std::min(width/7.0,68.0);
    const double search_top=std::max(108.0,std::min(156.0,height*.18));
    // A compact Chats header embeds the search Edit in the toolbar.
    // This geometry is for read-only panel state, never keyboard dispatch.
    return x>=rail && y>=25 && y<=search_top && h>=12 && h<=48 &&
           w>=std::min(width/8.0,120.0) && x+w<=width && y+h<=height;
}

static bool named_panel_search_safe(const Client &c,IUIAutomationElement *e,const RECT &r) {
    RECT current{}; CONTROLTYPEID role=0;
    if(!scoped_diagnostic_name_member(c,e,r) || !named_panel_search_geometry(c,r) ||
       FAILED(e->get_CurrentControlType(&role)) || role!=UIA_EditControlTypeId ||
       FAILED(e->get_CurrentBoundingRectangle(&current)) || !EqualRect(&current,&r) ||
       explicit_bool(e,UIA_IsPasswordPropertyId)!=0 ||
       explicit_bool(e,UIA_ValueIsReadOnlyPropertyId)==1 || positive_secure_edit(c,e,r)) return false;
    if(r.top-c.bounds.top<58) {
        auto label=accessible_name(e);
        if(!same(label.get(),L"채팅방, 참여자 검색") &&
           !same(label.get(),L"채팅방 및 참여자 검색")) return false;
    }
    BOOL password=FALSE,off=FALSE,enabled=FALSE;
    const int explicit_enabled=explicit_bool(e,UIA_IsEnabledPropertyId);
    const HRESULT enabled_status=e->get_CurrentIsEnabled(&enabled);
    if((e->get_CurrentIsPassword(&password)==S_OK && password) ||
       (e->get_CurrentIsOffscreen(&off)==S_OK && off) || explicit_enabled==0 ||
       (enabled_status==S_OK && !enabled) ||
       (explicit_enabled!=1 && !(enabled_status==S_OK && enabled))) return false;
    auto legacy=pattern<IUIAutomationLegacyIAccessiblePattern>(e,UIA_LegacyIAccessiblePatternId,IID_IUIAutomationLegacyIAccessiblePattern);
    DWORD state=0;
    if(legacy && legacy->get_CurrentState(&state)==S_OK &&
       (state&(STATE_SYSTEM_PROTECTED|STATE_SYSTEM_INVISIBLE|STATE_SYSTEM_OFFSCREEN|
               STATE_SYSTEM_UNAVAILABLE|STATE_SYSTEM_READONLY))) return false;
    return c.guard();
}

// Read one exact focused search Edit through MSAA only when its ordinary
// Value/Text providers omit data. The native caret remains independently
// attached to that bounded slot before and after the read; no root/window
// wrapper, Name, arbitrary HWND text or input action is used.
static String named_panel_focused_search_value(const Client &c,IUIAutomationElement *edit,const RECT &rect) {
    if(!named_panel_search_safe(c,edit,rect) || composer_hit(c,edit,rect)) return {};
    const HWND focus=composer_gui_focus(c);
    UIA_HWND handle=nullptr;
    edit->get_CurrentNativeWindowHandle(&handle);
    const HWND native=reinterpret_cast<HWND>(handle);
    if(!win32_owned_search_hit(c,focus,rect) ||
       (native && native!=focus && !IsChild(native,focus))) return {};
    BSTR raw=nullptr;
    focused_by_msaa(c,focus,rect,&raw);
    if(!win32_owned_search_hit(c,focus,rect) || !named_panel_search_safe(c,edit,rect)) {
        if(raw) {
            SecureZeroMemory(raw,SysStringLen(raw)*sizeof(wchar_t));
            SysFreeString(raw);
        }
        return {};
    }
    return String(raw);
}

static NamedPanelSearchState named_panel_search_state(const Client &c,IUIAutomationElementArray *controls,
                                                       const MainNameScope &scope) {
    NamedPanelSearchState result;
    if(!scope.verified() || scope.kind!=2 || !c.expected_xid || !c.guard()) return result;
    Ptr<IUIAutomationElement> chosen;
    for(int i=0;i<count(controls);++i) {
        auto item=at(controls,i); RECT r{}; CONTROLTYPEID role=0;
        if(!item || FAILED(item->get_CurrentControlType(&role)) ||
           role!=UIA_EditControlTypeId || FAILED(item->get_CurrentBoundingRectangle(&r)) ||
           !named_panel_search_geometry(c,r)) continue;
        // Count all structural candidates before attempting a Value read;
        // an unproven or protected second candidate cannot be ignored.
        if(chosen) return {};
        chosen=std::move(item); result.index=i; result.rect=r;
    }
    if(!chosen || !named_panel_search_safe(c,chosen.get(),result.rect)) return result;
    auto value=accessible_value(chosen.get());
    if(!value) value=msaa_read_at(c,result.rect,false);
    auto document=edit_document(chosen.get());
    if(!value && !document) value=named_panel_focused_search_value(c,chosen.get(),result.rect);
    // Only an explicit BSTR proves empty/nonempty. A contradictory
    // independent Text provider cannot certify an empty filter.
    if(value && document && ((SysStringLen(value.get())==0)!=(SysStringLen(document.get())==0))) {
        result.flags=0;
    } else if(value || document) {
        const auto length=SysStringLen(value?value.get():document.get());
        result.flags=length?1024:512;
    }
    for(auto *text:{&value,&document}) if(*text)
        SecureZeroMemory(text->get(),SysStringLen(text->get())*sizeof(wchar_t));
    if(!named_panel_search_safe(c,chosen.get(),result.rect)) result.flags=0;
    return result;
}

static int inspect(const Client &c,const wchar_t *self_name=nullptr,bool room=false,
                   const wchar_t *expected_text=nullptr,const wchar_t *title_key=nullptr,
                   bool include_names=false,bool include_bubbles=false,bool panel=false,bool panel_only=false,
                   const wchar_t *requested_title=nullptr,bool provider_diag=false,bool main_diag=false,
                   bool recent_only=false) {
    if(recent_only && (!include_names || !panel || room || panel_only || main_diag || provider_diag ||
                       include_bubbles || self_name || expected_text || title_key || requested_title)) return 30;
    if(main_diag && (room || !include_names || !c.expected_xid || !c.guard())) return 32;
    if(provider_diag && (!room || !include_bubbles || !include_names || !c.expected_xid || !c.guard())) return 32;
    if(panel && (room || !c.expected_xid || !c.guard())) return 32;
    auto controls=all_controls(c);
    const auto title_proof=title_key?result_title_search_scope(c,controls.get()):ResultTitleScope{};
    const bool title_scope=title_proof.verified;
    SearchTitleProbe title_probe(c,self_name,title_scope?title_key:nullptr);
    std::vector<TitleEvidence> title_rows;
    int n=count(controls.get());
    const bool room_names=room && include_names;
    if(n<0 && (!room || room_names)) return 31;
    if(n<0) n=0;
    const LONG width=c.bounds.right-c.bounds.left,height=c.bounds.bottom-c.bounds.top;
    int rows[256][11]={}, emitted=0;
    int evidence[256][7]={}, evidence_count=0;
    // The panel Name mode is exclusively read-only. Public diagnostics
    // retain the old action gate, but their Name read can use independent
    // same-root semantic heading/list proof when hit/selection is absent.
    const char *chat_proof=nullptr;
    const bool action_signed_in=include_names && !room && !panel &&
        (named_signed_in_rail(c,controls.get()) || chat_view(c,&chat_proof));
    const MainNameScope semantic_scope=include_names && !room?
        semantic_main_name_scope(c,controls.get()):MainNameScope{};
    const bool signed_in=semantic_scope.verified() || action_signed_in;
    const bool named_chat_panel=include_names && panel && !panel_only && !room &&
        semantic_scope.verified() && semantic_scope.kind==2;
    const auto before_search=named_chat_panel?
        named_panel_search_state(c,controls.get(),semantic_scope):NamedPanelSearchState{};
    if(recent_only) {
        // A bootstrap may read Names only from a verified unfiltered Chats
        // panel. Refuse before collecting any private list-row labels.
        if(!semantic_scope.verified() || !c.guard()) return 92;
        if(semantic_scope.kind==1) return 93;
        if(semantic_scope.kind!=2) return 92;
        if(before_search.flags==1024) return 95;
        if(before_search.index<0 || before_search.flags!=512) return 94;
    }
    int scoped_rows=0,blocked_rows=0,readable_rows=0;
    std::vector<DiagnosticName> names;
    RoomBubbleDiagnostics bubbles;
    RoomProviderDiagnostics providers;
    // Structural exclusions only: never read a Name/Value from a skipped element.
    std::vector<std::pair<int,const char *>> omitted_room_rows;
    std::vector<ClippedHistoryRead> clipped_history_rows;
    if(main_diag) { providers.main=true; providers.boundary=c.bounds.bottom; }
    if(include_bubbles) bubbles.boundary=providers.boundary=room_bubble_boundary(c,controls.get());
    std::vector<std::array<int,4>> room_edit_meta;
    std::vector<RoomEditHit> room_edit_hits;
    std::vector<DiagnosticTarget> choices;
    const auto lists=action_signed_in?diagnostic_lists(c,controls.get()):std::vector<RECT>{};
    const auto scoped_lists=signed_in?scoped_diagnostic_name_lists(c,controls.get()):std::vector<RECT>{};
    std::vector<RECT> name_lists;
    for(const RECT &list:scoped_lists) {
        bool matched=action_signed_in;
        // Under semantic-only scope, read only lists proved beneath the
        // public content heading (or their actually contained sublists).
        for(const RECT &pane:semantic_scope.matching_lists)
            if(list.left>=pane.left && list.top>=pane.top &&
               list.right<=pane.right && list.bottom<=pane.bottom) { matched=true; break; }
        if(matched) name_lists.push_back(list);
    }
    std::vector<int> names_read_only,raw_name_scope;
    std::vector<ListNameProviderReceipt> list_name_receipts;
    std::vector<std::array<int,4>> password_meta;
    size_t raw_name_units=0;
    std::vector<std::pair<int,int>> title_labels;
    bool title_labels_overflow=false;
    Ptr<IUIAutomationCondition> title_condition;
    if(requested_title && include_names && panel && semantic_scope.verified() && semantic_scope.kind==2) {
        VARIANT role; VariantInit(&role); V_VT(&role)=VT_I4; V_I4(&role)=UIA_TextControlTypeId;
        IUIAutomationCondition *raw=nullptr;
        if(SUCCEEDED(c.uia->CreatePropertyCondition(UIA_ControlTypePropertyId,role,&raw)))
            title_condition.reset(raw);
        else if(raw) raw->Release();
        VariantClear(&role);
    }
    // One foreground ElementFromHandle tree. Only fixed public header labels
    // and list node IDs are projected; no row text, pixels or selection state.
    std::vector<std::pair<int,int>> panel_nodes;
    for(int i=0;i<n;i++) {
        auto e=at(controls.get(),i); RECT r{};
        const auto omitted=[&](const char *reason) {
            if(provider_diag) omitted_room_rows.emplace_back(i+1,reason);
        };
        if(!e) { omitted("element_unavailable"); continue; }
        if(FAILED(e->get_CurrentBoundingRectangle(&r))) { omitted("bounds_unavailable"); continue; }
        LONG x=r.left-c.bounds.left,y=r.top-c.bounds.top,w=r.right-r.left,h=r.bottom-r.top;
        if(w<=0||h<=0) { omitted("empty_bounds"); continue; }
        if(x<0||y<0||x+w>width||y+h>height) {
            const bool outside=x+w<=0||y+h<=0||x>=width||y>=height;
            omitted(outside?"outside_window":"clipped_window");
            if(provider_diag && !outside && clipped_history_rows.size()<8 &&
               x>=-8192 && y>=-8192 && w<=8192 && h<=8192)
                clipped_history_rows.push_back(clipped_history_read(c,i+1,e.get(),controls.get(),r,providers.boundary));
            continue;
        }
        CONTROLTYPEID type=0;
        e->get_CurrentControlType(&type);
        BOOL off=TRUE;
        const HRESULT row_offscreen_status=e->get_CurrentIsOffscreen(&off);
        // Preserve the legacy visibility bit for actions; a successful true
        // getter is contradictory to a later read-only visible receipt.
        bool provider_conflict=row_offscreen_status==S_OK && off;
        if(panel) {
            const int kind=scoped_panel_kind(c,e.get(),r,type);
            if(kind) panel_nodes.emplace_back(i+1,kind);
            if(panel_only) {
                // The view-only probe never samples an Edit value, any row
                // Name, point hit, or selection pattern. It grants no actions.
                if(kind) {
                    const int row[11]={i+1,int(x),int(y),int(w),int(h),int(type),0,0,0,0,0};
                    for(int j=0;j<11;j++) rows[emitted][j]=row[j];
                    ++emitted;
                }
                continue;
            }
        }
        if((main_diag || provider_diag) && type==UIA_EditControlTypeId) {
            int explicit_password=-1,getter_password=-1;
            if(scoped_diagnostic_name_member(c,e.get(),r)) {
                explicit_password=explicit_bool(e.get(),UIA_IsPasswordPropertyId);
                BOOL password=TRUE;
                if(e->get_CurrentIsPassword(&password)==S_OK) getter_password=password?1:0;
            } else {
                // A positive password result is recorded for masking. A
                // normal signed-in unknown remains visible; foreign/unverified
                // roots never authorize the public preview itself.
                if(explicit_bool(e.get(),UIA_IsPasswordPropertyId)==1) explicit_password=1;
                BOOL password=FALSE;
                if(e->get_CurrentIsPassword(&password)==S_OK && password) getter_password=1;
            }
            // A positive secure native child overrides UIA uncertainty or
            // a contradictory false property; ordinary unknown stays unknown.
            const int native_protected=positive_secure_edit(c,e.get(),r)?1:-1;
            provider_conflict=provider_conflict || explicit_password==1 || getter_password==1 || native_protected==1;
            password_meta.push_back({i+1,explicit_password,getter_password,native_protected});
        }
        RoomEditHit *edit_hit=nullptr;
        if(room_names && type==UIA_EditControlTypeId) {
            room_edit_hits.emplace_back();
            edit_hit=&room_edit_hits.back();
            edit_hit->id=i+1;
            // Explicit property probes distinguish unsupported from a negative
            // value without changing the sender's historic row predicate.
            room_edit_meta.push_back({i+1,explicit_bool(e.get(),UIA_IsOffscreenPropertyId),
                explicit_bool(e.get(),UIA_IsPasswordPropertyId),explicit_bool(e.get(),UIA_IsEnabledPropertyId)});
            const auto &meta=room_edit_meta.back();
            provider_conflict=provider_conflict || meta[1]==1 || meta[2]==1;
            if(include_bubbles && !provider_diag && !bubbles.collect(c,i+1,e.get(),r)) return 32;
        }
        if(!provider_conflict && (provider_diag || (main_diag && semantic_scope.verified())) &&
            !providers.collect(c,i+1,e.get(),r)) return 32;
        // Inspect labels/actions only on small public navigation candidates.
        bool top_edit=type==UIA_EditControlTypeId &&
            ((!room && y>=25 && y<=108 && h<=100) ||
             (room && y>=height*65/100 && w>=width/3) ||
             (named_chat_panel && named_panel_search_geometry(c,r)));
        bool self_candidate=false, self_badge=false, structural_self=false, full_name=false;
        int direct_shape=0, legacy_shape=0, exact_children=-1;
        bool direct_badge=false, legacy_badge=false, title_child_exact=false;
        // Panel query checks the Edit only; room titles are read separately
        // by inspect_names_panel. Do not call MSAA/FindAll for every preview.
        if(self_name && !panel && !room && (type==UIA_ListItemControlTypeId||type==UIA_DataItemControlTypeId) &&
           x>=chat_rail(width) && y>=110 && w>=width/3 && h<=110) {
            if(title_key) structural_self=true;
            else {
            // Compare only the owner's configured name. Never expose other
            // chat names, messages, or composite descriptions.
            wchar_t combined[128]{};
            swprintf(combined,ARRAYSIZE(combined),L"나 %ls",self_name);
            auto name=accessible_name(e.get());
            direct_shape=name_shape(name.get(),self_name,direct_badge);
            bool combined_match=same(name.get(),combined);
            auto titles=c.names(e.get(),self_name);
            auto combined_titles=c.names(e.get(),combined);
            auto badges=c.names(e.get(),L"나");
            int exact=count(titles.get()), prefixed=count(combined_titles.get());
            exact_children=exact;
            self_badge=combined_match||prefixed==1||count(badges.get())==1;
            self_candidate=same(name.get(),self_name)||combined_match||exact==1||prefixed==1||
                           self_prefix(name.get(),self_name,self_badge);
            // Independent strict equality: compare the returned title, not
            // the requested prefix. Never accept extra spaces, brackets, or emoji.
            // An exact descendant must be a distinct text label in the row's
            // title zone; a matching participant or message preview is not proof.
            full_name=same(name.get(),self_name);
            if(!full_name && exact==1) {
                auto title=at(titles.get(),0); RECT tr{}; CONTROLTYPEID kind=0;
                if(title && SUCCEEDED(title->get_CurrentControlType(&kind)) &&
                   kind==UIA_TextControlTypeId &&
                   SUCCEEDED(title->get_CurrentBoundingRectangle(&tr)) &&
                   tr.left>=r.left && tr.right<=r.right && tr.top>=r.top &&
                   tr.bottom<=r.top+h/2 && tr.right>tr.left && tr.bottom>tr.top) {
                    auto actual_title=accessible_name(title.get());
                    title_child_exact=same(actual_title.get(),self_name);
                    full_name=title_child_exact;
                }
            }
            if(!full_name && exact<=1 && prefixed<=1) {
                auto msaa=msaa_read_at(c,r,true);
                if(!same(msaa.get(),self_name)) {
                    auto title=msaa_read_at(c,r,true,true);
                    if(!msaa || same(title.get(),self_name)) msaa=std::move(title);
                }
                legacy_shape=name_shape(msaa.get(),self_name,legacy_badge);
                full_name=same(msaa.get(),self_name);
                self_candidate=self_candidate||full_name||same(msaa.get(),combined)||
                    self_prefix(msaa.get(),self_name,self_badge);
            }
            // Even a visible self row is not usable if subtree labels conflict.
            if(exact>1||prefixed>1) {self_candidate=false;full_name=false;}
            // The Wine list item can expose a composite preview instead of any
            // room title. A structural-only row is never an automatic name
            // match: the operator must see the exact self badge and name in
            // the stable screenshot before accepting its one-use ticket.
            structural_self=!self_candidate && exact<=1 && prefixed<=1;
            }
        }
        // Read-only evidence of chat contents; do not expose actual private values.
        bool chat_value=room && expected_text && y>=76 && y+h<=height*65/100 &&
                        (type==UIA_TextControlTypeId || type==UIA_ListItemControlTypeId ||
                         type==UIA_DataItemControlTypeId || type==UIA_DocumentControlTypeId);
        bool nav=top_edit || chat_value || self_candidate || structural_self || (!room && w<=width*2/3 && h<=100 && (y<110||(x<chat_rail(width)&&y<145)));
        int label=0, supported=0, flags=0;
        UIA_HWND native=nullptr;
        DWORD actual=0;
        const HRESULT native_status=e->get_CurrentNativeWindowHandle(&native);
        if(SUCCEEDED(native_status) && native) {
            flags|=1;
            HWND win=reinterpret_cast<HWND>(native);
            if(GetAncestor(win,GA_ROOT)==c.hwnd) flags|=2;
            if(GetWindowThreadProcessId(win,&actual) && actual==c.pid) flags|=4;
        }
        int process=0;
        const HRESULT process_status=e->get_CurrentProcessId(&process);
        if(SUCCEEDED(process_status) && process>0 && DWORD(process)==c.pid) flags|=8;
        if(edit_hit) {
            edit_hit->native_window=provider_window_ref(c,native_status,native);
            edit_hit->uia_pid_state=provider_pid_state(c,process_status,process);
        }
        if(nav) {
            if(self_candidate) {
                label=4;
                flags|=2048;
                if(full_name) flags|=65536;
                if(self_badge) flags|=4096;
            } else if(structural_self) {
                label=5;
                flags|=8192;
            } else if(chat_value) {
                auto name=accessible_name(e.get());
                if(name && SysStringLen(name.get())) {
                    flags|=32768;
                    if(room_text_matches(name.get(),expected_text)) flags|=16384;
                }
                VARIANT v; VariantInit(&v);
                if(SUCCEEDED(e->GetCurrentPropertyValueEx(UIA_ValueValuePropertyId,TRUE,&v)) &&
                   V_VT(&v)==VT_BSTR && V_BSTR(&v) && SysStringLen(V_BSTR(&v))) {
                    flags|=32768;
                    if(room_text_matches(V_BSTR(&v),expected_text)) flags|=16384;
                }
                VariantClear(&v);
            } else if(!top_edit) {
                auto name=accessible_name(e.get());
                label=!name||!SysStringLen(name.get())?0:chat_name(name.get())?1:search_name(name.get())?2:3;
                supported=actions(e.get());
            } else if(!include_names && (!title_key || title_scope)) {
                // Property access can work without an actionable ValuePattern.
                // Only report empty/nonempty, never the value itself. Ignore
                // provider defaults so unsupported is never mistaken for empty.
                auto actual_value=accessible_value(e.get());
                if(!actual_value) actual_value=msaa_read_at(c,r,false);
                if(room && type==UIA_EditControlTypeId && y>=height*60/100 &&
                   w>=width/3 && explicit_bool(e.get(),UIA_IsPasswordPropertyId)==0) {
                    auto document=edit_document(e.get());
                    if(document && actual_value && !room_text_equal(document.get(),SysStringLen(document.get()),actual_value.get(),SysStringLen(actual_value.get())))
                        actual_value.reset(); // inconsistent evidence cannot prove empty
                    else if(!actual_value && document)
                        actual_value=std::move(document);
                }
                if(room && focus_is(e.get()) && actual_value) {
                    for(const wchar_t *ch=actual_value.get(); *ch; ++ch) {
                        if(!iswspace(*ch)) { flags|=131072; break; }
                    }
                }
                if(actual_value) {
                    flags|=SysStringLen(actual_value.get())?1024:512;
                    const wchar_t *expected=room?expected_text:self_name;
                    if(expected && (room?room_text_matches(actual_value.get(),expected):same(actual_value.get(),expected))) flags|=16384;
                }
            }
            POINT point{r.left+w/2,r.top+h/2};
            HWND hit=WindowFromPoint(point);
            const HWND hit_root=hit?GetAncestor(hit,GA_ROOT):nullptr;
            if(hit_root==c.hwnd) flags|=16;
            actual=0;
            const bool hit_pid_known=hit && GetWindowThreadProcessId(hit,&actual) && actual!=0;
            if(hit_pid_known && actual==c.pid) flags|=32;
            if(edit_hit) {
                edit_hit->sampled=true;
                edit_hit->center=point;
                edit_hit->hit_root_same=hit_root?int(hit_root==c.hwnd):-1;
                edit_hit->hit_pid_same=hit_pid_known?int(actual==c.pid):-1;
                edit_hit->hit=diagnostic_window_ref(c,hit);
                // Do not explore foreign/unknown windows. For a same-process
                // hit, each relationship is independently owner-checked.
                if(edit_hit->hit.hwnd) {
                    edit_hit->root=diagnostic_window_ref(c,hit_root);
                    edit_hit->parent=diagnostic_window_ref(c,GetAncestor(hit,GA_PARENT),"absent");
                    edit_hit->owner=diagnostic_window_ref(c,GetWindow(hit,GW_OWNER),"absent");
                    edit_hit->root_owner=diagnostic_window_ref(c,GetAncestor(hit,GA_ROOTOWNER));
                }
                edit_hit->uia_compare="element_from_point_unavailable";
            }
            IUIAutomationElement *raw=nullptr;
            if(SUCCEEDED(c.uia->ElementFromPoint(point,&raw)) && raw) {
                Ptr<IUIAutomationElement> under(raw);
                BOOL equal=FALSE;
                const HRESULT compare_status=c.uia->CompareElements(e.get(),under.get(),&equal);
                if(SUCCEEDED(compare_status) && equal) flags|=64;
                if(edit_hit) edit_hit->uia_compare=SUCCEEDED(compare_status)?
                    (equal?"same":"different"):"compare_unavailable";
            }
            if(c.owns(e.get())) flags|=128;
        }
        BSTR raw=nullptr;
        int id_present=0;
        if(SUCCEEDED(e->get_CurrentAutomationId(&raw)) && raw && SysStringLen(raw)) id_present=1;
        SysFreeString(raw);
        int row[11]={i+1,int(x),int(y),int(w),int(h),int(type),int(!off),int(nav),label,supported,flags};
        // Sign of the role is not changed; encode ID presence as independent flag.
        if(id_present) row[10]|=256;
        if((label==4 || label==5) && native_owned_point(c,result_title_point(r))) {
            row[10]|=RESULT_TITLE_OWNED;
            if(title_scope && (!native || (flags&6)==6) && title_rows.size()<12)
                title_rows.push_back(title_probe.observe(row[0],e.get(),r));
        }
        // Limit diagnostics to matching candidates owned by the current window.
        if(self_candidate && (flags&48)==48) {
            int ev[7]={i+1,direct_shape,legacy_shape,exact_children,
                      int(title_child_exact),int(direct_badge),int(legacy_badge)};
            for(int j=0;j<7;j++) evidence[evidence_count][j]=ev[j];
            ++evidence_count;
        }
        if(include_names) {
            DiagnosticName name;
            DiagnosticTarget action=NoTarget;
            if(room_names) {
                // The room root is bound to exact foreground title and owner in
                // wmain/Client::guard. Only narrow public UI labels may leave
                // the provider, even if its Name contains a composite message.
                // No legacy Value, WM_GETTEXT, action pattern or room action.
                if(diagnostic_room_slot(y,w,h,width,height,type)) {
                    const int password=explicit_bool(e.get(),UIA_IsPasswordPropertyId);
                    if((type==UIA_EditControlTypeId?password==0:password!=1) &&
                       exact_diagnostic_hit(c,e.get(),r))
                        name=diagnostic_name(e.get(),public_room_name);
                    else name.state="owner_unverified";
                }
            } else if(!signed_in) name.state="blocked_scope";
            else {
                const bool list_row=diagnostic_list_row(c,r,type,lists);
                const bool list_type=type==UIA_ListItemControlTypeId || type==UIA_DataItemControlTypeId;
                if(list_type) {
                    ListNameProviderReceipt receipt; receipt.id=i+1; receipt.block();
                    // Read from the actual root-descendant node, not an
                    // element fetched at its screen coordinates. List geometry
                    // only bounds the display scope; it never approves a click.
                    const bool name_scope=scoped_diagnostic_name_row(c,r,type,name_lists) &&
                        ordinary_name_member(c,e.get(),r,type,true);
                    if(name_scope) {
                        ++scoped_rows;
                        if(requested_title && semantic_scope.verified() && semantic_scope.kind==2) {
                            if(title_labels.size()<12)
                                title_labels.emplace_back(i+1,scoped_title_label(c,e.get(),r,title_condition.get(),requested_title));
                            else title_labels_overflow=true;
                        }
                        bool old_action_label=false;
                        receipt=ListNameProviderReceipt{}; receipt.id=i+1;
                        name=read_scoped_list_name(c,e.get(),r,receipt,old_action_label);
                        // Recheck the same node's role, rect and window after
                        // provider calls. No Name leaves an inconsistent frame.
                        RECT current{}; CONTROLTYPEID current_type=0;
                        if(FAILED(e->get_CurrentBoundingRectangle(&current)) || !EqualRect(&current,&r) ||
                           FAILED(e->get_CurrentControlType(&current_type)) || current_type!=type ||
                           !ordinary_name_member(c,e.get(),r,type,true)) {
                            name={"blocked_scope",nullptr,{}}; receipt.block();
                            if(!title_labels.empty() && title_labels.back().first==i+1)
                                title_labels.back().second=0;
                        } else {
                            // Action eligibility is INDEPENDENT and retains
                            // every original exact hit, owner and list guard.
                            if(action_signed_in && list_row && old_action_label && name.text && exact_diagnostic_hit(c,e.get(),r))
                                action=diagnostic_target(c,e.get(),r,type,true,name.text.get());
                            if(action==NoTarget) names_read_only.push_back(i+1);
                        }
                        if(name.text) ++readable_rows;
                        else ++blocked_rows;
                    } else { name.state="blocked_scope"; ++blocked_rows; }
                    list_name_receipts.push_back(std::move(receipt));
                } else if(diagnostic_public_slot(x,y,w,h,width,type) ||
                          (type==UIA_EditControlTypeId && y>=58 && y<=125)) {
                    if(explicit_bool(e.get(),UIA_IsPasswordPropertyId)!=1 &&
                       diagnostic_public_hit(c,e.get(),r)) {
                        if(diagnostic_public_slot(x,y,w,h,width,type))
                            name=diagnostic_name(e.get(),public_main_name);
                        if(action_signed_in)
                            action=diagnostic_target(c,e.get(),r,type,false,name.text.get());
                    } else if(!action_signed_in && diagnostic_public_slot(x,y,w,h,width,type) &&
                              scoped_diagnostic_name_member(c,e.get(),r)) {
                        // Public labels only; no action candidate from scoped
                        // root membership without the old action eligibility.
                        name=diagnostic_name(e.get(),public_main_name);
                    } else name.state="owner_unverified";
                }
            }
            bool expanded=false;
            // Preserve all original public and list action decisions. Only
            // the separately authorized developer display may reveal another
            // ordinary Name, and a broad-only row cannot grant click eligibility.
            if((provider_diag || (main_diag && semantic_scope.verified())) &&
               !provider_conflict && action==NoTarget && !name.text && std::strcmp(name.state,"empty") &&
               ordinary_name_member(c,e.get(),r,type) && !positive_secure_edit(c,e.get(),r)) {
                auto broad=diagnostic_name(e.get(),ordinary_nonsecret_name,2048);
                if((broad.text || !std::strcmp(broad.state,"empty")) &&
                   ordinary_name_member(c,e.get(),r,type)) {
                    name=std::move(broad); expanded=true;
                }
            }
            // Whole Names only; never truncate to a potentially ambiguous title.
            if(name.text) {
                const auto length=SysStringLen(name.text.get());
                if(raw_name_units+length>16384) {
                    name={"blocked_policy",name.source,{}}; action=NoTarget; expanded=false;
                } else raw_name_units+=length;
            }
            if(expanded) raw_name_scope.push_back(i+1);
            choices.push_back(action);
            names.push_back(std::move(name));
        }
        for(int j=0;j<11;j++) rows[emitted][j]=row[j];
        ++emitted;
    }
    if(room && !room_names && n<256 && emitted<256) {
        bool owned_uia=false;
        for(int i=0;i<emitted;++i) {
            const int *r=rows[i];
            if(r[5]==50004 && r[7] && r[2]>=height*65/100 && r[3]>=width/3 &&
               (r[10]&48)==48 && (!(r[10]&1) || (r[10]&6)==6)) owned_uia=true;
        }
        if(!owned_uia && native_composer_row(c,expected_text,n+1,rows[emitted])) {
            ++emitted;
            ++n;
        }
    }
    bool search_state_confirmed=false;
    if(named_chat_panel && before_search.index>=0 && before_search.flags) {
        // Re-prove the same unique search Edit before publishing flags.
        // The initial and terminal samples bracket every row Name read.
        auto after_scope=semantic_main_name_scope(c,controls.get());
        const auto after=named_panel_search_state(c,controls.get(),after_scope);
        if(same_semantic_main_scope(semantic_scope,after_scope) &&
           before_search.index==after.index && EqualRect(&before_search.rect,&after.rect) &&
           before_search.flags==after.flags) {
            for(int i=0;i<emitted;++i)
                if(rows[i][0]==before_search.index+1 && rows[i][5]==50004 && rows[i][7]) {
                    rows[i][10]|=before_search.flags;
                    search_state_confirmed=true;
                    break;
                }
        }
    }
    // Discard all collected Names if the empty-search proof changed during
    // the scan or the verified Edit was not in the emitted panel geometry.
    if(recent_only && !search_state_confirmed) return 96;
    if(include_names && !room) {
        const bool stable=!semantic_scope.verified() ||
            same_semantic_main_scope(semantic_scope,semantic_main_name_scope(c,controls.get()));
        std::fprintf(stderr,"KAKAO_NAME_SCOPE headers=%d lists=%d matched=%zu readable=%d blocked=%d scoped=%d semantic=%d legacy_action=%d stable=%d\n",
                     semantic_scope.headers,semantic_scope.lists,semantic_scope.matching_lists.size(),
                     readable_rows,blocked_rows,scoped_rows,int(semantic_scope.verified()),
                     int(action_signed_in),int(stable));
        if(!stable) return recent_only?96:92;
    }
    if(!c.guard()) return 32;
    std::printf("{\"bounds\":[%ld,%ld,%ld,%ld],\"total\":%d,",
                c.bounds.left,c.bounds.top,width,height,n);
    RECT content{}; POINT origin{};
    if(GetClientRect(c.hwnd,&content) && ClientToScreen(c.hwnd,&origin) &&
       content.right>content.left && content.bottom>content.top)
        std::printf("\"client_bounds\":[%ld,%ld,%ld,%ld],", origin.x, origin.y,
                    content.right-content.left, content.bottom-content.top);
    RECT caret{};
    if(!panel_only && !room && search_native_caret(c,caret)) {
        const LONG x=caret.left-c.bounds.left,y=caret.top-c.bounds.top;
        const LONG cw=caret.right-caret.left,ch=caret.bottom-caret.top;
        int id=0;
        for(int i=0;i<emitted;++i) {
            const int *row=rows[i];
            if(row[5]!=UIA_EditControlTypeId || !row[7] ||
               row[1]<chat_rail(width) || row[2]<58 || row[2]>125 ||
               row[3]<(width/8<120?width/8:120) || row[4]<12 || row[4]>48 ||
               ((row[10]&1) && (row[10]&6)!=6) ||
               x<row[1] || x+cw>row[1]+row[3] || y<row[2] || y+ch>row[2]+row[4]) continue;
            if(id) { id=0; break; }
            id=row[0];
        }
        // Coordinates only; never expose HWND, PID or the query text.
        if(id) std::printf("\"search_caret\":[%d,%ld,%ld,%ld,%ld],",id,x,y,cw,ch);
    }
    std::printf("\"rows\":[");
    for(int i=0;i<emitted;i++) {
        std::printf("%s[",i?",":"");
        for(int j=0;j<11;j++) std::printf("%s%d",j?",":"",rows[i][j]);
        std::printf("]");
    }
    std::printf("],\"name_evidence\":[");
    for(int i=0;i<evidence_count;i++) {
        std::printf("%s[",i?",":"");
        for(int j=0;j<7;j++) std::printf("%s%d",j?",":"",evidence[i][j]);
        std::printf("]");
    }
    std::printf("]");
    if(panel) {
        std::printf(",\"panel\":{\"xid\":%llu,\"hwnd\":%llu,\"pid\":%lu,\"nodes\":[",
                    c.expected_xid,(unsigned long long)(UINT_PTR)c.hwnd,(unsigned long)c.pid);
        for(size_t i=0;i<panel_nodes.size();++i)
            std::printf("%s[%d,%d]",i?",":"",panel_nodes[i].first,panel_nodes[i].second);
        std::printf("]}");
    }
    if(include_names && c.expected_xid) {
        const auto identity=room_win32_identity(c);
        if(!c.guard() || !identity.active.hwnd || !identity.active.rect_valid ||
           !EqualRect(&identity.active.rect,&c.bounds)) return 32;
        std::printf(",\"context_binding\":{\"scope\":\"%s\",\"x11_window\":%llu,\"hwnd\":%llu,\"win32_pid\":%lu,\"foreground\":true}",
                    room?"room":"main",c.expected_xid,identity.active.hwnd,static_cast<unsigned long>(c.pid));
        if(!room) {
            std::printf(",\"main_win32_identity\":");
            write_room_win32_identity(identity);
        } else {
            std::printf(",\"companion_main\":");
            write_context_main(c);
        }
        if(!c.guard()) return 32;
    }
    if(room_names) {
        // Inspect the native Edit geometry only. In contrast to the real
        // composer's fallback, this never reads input text or alters focus.
        ComposerScan scan{c};
        EnumChildWindows(c.hwnd,find_native_composer,reinterpret_cast<LPARAM>(&scan));
        if(!c.guard()) return 32;
        const auto identity=room_win32_identity(c);
        if(!c.guard() || !identity.active.hwnd || !identity.active.rect_valid ||
           !EqualRect(&identity.active.rect,&c.bounds)) return 32;
        std::printf(",\"room_win32_identity\":");
        write_room_win32_identity(identity);
        std::printf(",\"room_edit_hits\":[");
        for(size_t i=0;i<room_edit_hits.size();++i) {
            if(i) std::putchar(',');
            write_room_edit_hit(room_edit_hits[i]);
        }
        std::putchar(']');
        const char *native_probe=scan.ambiguous?"ambiguous":scan.found?"unique_geometry":"missing";
        // Keep the owned geometry even when Wine omitted the UIA Edit. Never
        // invoke native_composer_row here: that path reads the draft value.
        if(scan.found && !scan.ambiguous && c.expected_xid) {
            RECT current{};
            if(GetWindowRect(scan.found,&current) && EqualRect(&current,&scan.rect) &&
               room_owns_hwnd(c,scan.found) && native_composer_control_safe(scan.found)) {
                std::printf(",\"room_native_edit_rect\":[%ld,%ld,%ld,%ld]",current.left,current.top,
                            current.right-current.left,current.bottom-current.top);
            }
            if(!c.guard()) return 32;
        }
        if(include_bubbles) { if(provider_diag) providers.write(c.bounds.top); else bubbles.write(c.bounds.top); }
        if(provider_diag) {
            std::printf(",\"room_omitted_rows\":[");
            for(size_t i=0;i<omitted_room_rows.size();++i)
                std::printf("%s[%d,\"%s\"]",i?",":"",omitted_room_rows[i].first,omitted_room_rows[i].second);
            std::putchar(']');
            std::printf(",\"room_clipped_history\":[");
            for(size_t i=0;i<clipped_history_rows.size();++i) {
                const auto &r=clipped_history_rows[i];
                std::printf("%s{\"id\":%d,\"role\":%d,\"state\":\"%s\",\"raw\":[%ld,%ld,%ld,%ld],\"visible\":",
                    i?",":"",r.id,int(r.role),r.state,
                    r.raw.left-c.bounds.left,r.raw.top-c.bounds.top,r.raw.right-r.raw.left,r.raw.bottom-r.raw.top);
                const auto rect=[&](const RECT &box) {
                    if(IsRectEmpty(&box)) std::printf("null");
                    else std::printf("[%ld,%ld,%ld,%ld]",box.left-c.bounds.left,box.top-c.bounds.top,
                        box.right-box.left,box.bottom-box.top);
                };
                const bool proven=!std::strcmp(r.state,"provider_unavailable") || !std::strcmp(r.state,"visible_text_range");
                if(proven) rect(r.visible); else std::printf("null");
                std::printf(",\"pane\":"); if(proven) rect(r.pane); else std::printf("null");
                std::printf(",\"text\":");write_bubble_string(r.text);std::putchar('}');
            }
            std::putchar(']');
        }
        std::printf(",\"room_native_edit_probe\":\"%s\",\"room_edit_meta\":[",native_probe);
        for(size_t i=0;i<room_edit_meta.size();++i) {
            const auto &r=room_edit_meta[i];
            std::printf("%s[%d,%d,%d,%d]",i?",":"",r[0],r[1],r[2],r[3]);
        }
        std::putchar(']');
    }
    if(main_diag) providers.write(c.bounds.top);
    if(main_diag || provider_diag) {
        std::printf(",\"raw_name_scope\":[");
        for(size_t i=0;i<raw_name_scope.size();++i)
            std::printf("%s%d",i?",":"",raw_name_scope[i]);
        std::printf("],\"%s\":[",room?"room_password_meta":"main_password_meta");
        for(size_t i=0;i<password_meta.size();++i) {
            const auto &r=password_meta[i];
            std::printf("%s[%d,%d,%d,%d]",i?",":"",r[0],r[1],r[2],r[3]);
        }
        std::putchar(']');
    }
    if(include_names) {
        std::printf(",\"name_scope\":\"%s\",\"names\":[",
                    room_names?"verified_chat_room":signed_in?"signed_in_main":"main_unverified");
        for(int i=0;i<emitted;i++) {
            if(i) std::putchar(',');
            write_diagnostic_name(rows[i][0],names[i]);
        }
        std::printf("]");
        if(!room_names && signed_in && c.expected_xid) {
            std::printf(",\"list_names_read_only\":[");
            for(size_t i=0;i<names_read_only.size();++i)
                std::printf("%s%d",i?",":"",names_read_only[i]);
            std::putchar(']');
            write_list_name_provider(list_name_receipts);
        }
        std::printf(",\"actionable\":[");
        bool comma=false;
        for(int i=0;i<emitted;++i) if(choices[i]!=NoTarget) {
            std::printf("%s{\"id\":%d,\"kind\":\"%s\"}",comma?",":"",rows[i][0],target_name(choices[i]));
            comma=true;
        }
        std::putchar(']');
    }
    if(requested_title && semantic_scope.verified() && semantic_scope.kind==2) {
        std::printf(",\"title_labels\":[");
        if(title_labels_overflow) title_labels.clear();
        for(size_t i=0;i<title_labels.size();++i)
            std::printf("%s[%d,%d]",i?",":"",title_labels[i].first,title_labels[i].second);
        std::putchar(']');
    }
    if(title_key) {
        std::printf(",\"result_title_scope\":%s,\"result_title_scope_reason\":\"%s\","
                    "\"result_title_chat_view_proof\":\"%s\",\"result_title_evidence\":[",
                    title_scope?"true":"false",title_proof.reason,title_proof.chat_view_proof);
        for(size_t i=0;i<title_rows.size();++i) {
            const auto &ev=title_rows[i];
            const RECT r=ev.rect;
            std::printf("%s[%d,%d,%d,%d,%d,%d,%d,[%ld,%ld,%ld,%ld],\"%s\"]",i?",":"",
                        ev.id,ev.states[0],ev.states[1],ev.states[2],ev.states[3],ev.source,int(ev.exact),
                        ev.source>0?r.left-c.bounds.left:0,ev.source>0?r.top-c.bounds.top:0,
                        r.right-r.left,r.bottom-r.top,ev.digest);
        }
        std::printf("]");
    }
    std::printf("}\n");
    return 0;
}

static Ptr<IUIAutomationElement> menu_at_point(const Client &c,int zone) {
    const LONG w=c.bounds.right-c.bounds.left;
    POINT p{c.bounds.left+w*(zone==1?8:74)/100,c.bounds.top+(zone==1?109:46)};
    DWORD pid=0;
    HWND hit=WindowFromPoint(p);
    if(!c.guard() || !hit || GetAncestor(hit,GA_ROOT)!=c.hwnd ||
       !GetWindowThreadProcessId(hit,&pid) || pid!=c.pid) return {};
    IUIAutomationElement *raw=nullptr;
    if(FAILED(c.uia->ElementFromPoint(p,&raw)) || !raw) return {};
    auto e=Ptr<IUIAutomationElement>(raw);
    if(!c.owns(e.get()) || !c.guard()) return {};
    auto name=accessible_name(e.get());
    CONTROLTYPEID t=0; BOOL enabled=FALSE;
    if((zone==1?!chat_name(name.get()):!search_name(name.get())) ||
       FAILED(e->get_CurrentControlType(&t)) ||
       !(t==UIA_ButtonControlTypeId || t==UIA_TabItemControlTypeId ||
         t==UIA_CustomControlTypeId || t==UIA_PaneControlTypeId) ||
       FAILED(e->get_CurrentIsEnabled(&enabled)) || !enabled || !actions(e.get())) return {};
    return e;
}
static bool point_action(const Client &c,int zone) {
    auto e=menu_at_point(c,zone);
    if(!e || !c.guard()) return false;
    // No coordinate clicks. Invoke a specifically verified accessible
    // control, never an arbitrary element at the calibrated point.
    auto i=pattern<IUIAutomationInvokePattern>(e.get(),UIA_InvokePatternId,IID_IUIAutomationInvokePattern);
    if(i) return c.guard() && SUCCEEDED(i->Invoke());
    auto selection=pattern<IUIAutomationSelectionItemPattern>(e.get(),UIA_SelectionItemPatternId,IID_IUIAutomationSelectionItemPattern);
    if(selection) return c.guard() && SUCCEEDED(selection->Select());
    auto legacy=pattern<IUIAutomationLegacyIAccessiblePattern>(e.get(),UIA_LegacyIAccessiblePatternId,IID_IUIAutomationLegacyIAccessiblePattern);
    return legacy && c.guard() && SUCCEEDED(legacy->DoDefaultAction());
}

static Ptr<IUIAutomationElement> self_row(const Client &c,const wchar_t *name) {
    auto titles=c.names(c.root.get(),name);
    int n=count(titles.get());
    // A second exact label, even if apparently unselected, defeats identity.
    if(n!=1) return {};
    auto title=at(titles.get(),0); RECT r{};
    if(!c.visible(title.get(),r) || !name_is(title.get(),name) ||
        r.top-c.bounds.top<105 || r.top-c.bounds.top>220) return {};
    IUIAutomationTreeWalker *raw=nullptr;
    if(FAILED(c.uia->get_ControlViewWalker(&raw)) || !raw) return {};
    Ptr<IUIAutomationTreeWalker> walker(raw);
    auto row=std::move(title);
    for(int i=0;i<4 && row;i++) {
        CONTROLTYPEID t=0;
        if(FAILED(row->get_CurrentControlType(&t))) return {};
        if(t==UIA_ListItemControlTypeId || t==UIA_DataItemControlTypeId) {
            RECT rr{};
            if(!c.visible(row.get(),rr) || rr.top-c.bounds.top<98 ||
                rr.bottom-rr.top>90 || rr.top>r.top || rr.bottom<r.bottom) return {};
            auto badges=c.names(row.get(),L"나");
            if(count(badges.get())!=1) return {};
            auto badge=at(badges.get(),0); RECT br{};
            if(!c.visible(badge.get(),br) || !name_is(badge.get(),L"나") ||
                br.right>r.left || r.left-br.right>30 ||
                br.top<rr.top || br.bottom>rr.bottom || br.bottom<r.top || br.top>r.bottom)
                return {};
            return row;
        }
        IUIAutomationElement *parent=nullptr;
        if(FAILED(walker->GetParentElement(row.get(),&parent))) return {};
        row.reset(parent);
    }
    return {};
}

// Direct action experiment for a single, explicitly reviewed list item.
// The server supplies the current absolute UIA rectangle, not a click point.
// Enumerate the actual foreground root again and never dispatch via mouse.
template<class T> static Ptr<T> reviewed_pattern(IUIAutomationElement *e,PATTERNID id,const IID &iid) {
    auto direct=pattern<T>(e,id,iid);
    if(direct) return direct;
    IUnknown *raw=nullptr;
    if(FAILED(e->GetCurrentPattern(id,&raw)) || !raw) return {};
    Ptr<IUnknown> unknown(raw);
    T *typed=nullptr;
    if(FAILED(unknown->QueryInterface(iid,reinterpret_cast<void **>(&typed))) || !typed) return {};
    return Ptr<T>(typed);
}
// Numeric HWND evidence only, never window captions or messages.
static unsigned long long handle_id(HWND hwnd) {
    return static_cast<unsigned long long>(reinterpret_cast<uintptr_t>(hwnd));
}
static void probe_hwnd(HWND hwnd) {
    DWORD pid=0;
    RECT r{};
    HWND root=hwnd?GetAncestor(hwnd,GA_ROOT):nullptr;
    if(hwnd) { GetWindowThreadProcessId(hwnd,&pid); GetWindowRect(hwnd,&r); }
    const LONG_PTR ex=hwnd?GetWindowLongPtrW(hwnd,GWL_EXSTYLE):0;
    std::printf("{\"hwnd\":%llu,\"root\":%llu,\"parent\":%llu,\"pid\":%lu,\"rect\":[%ld,%ld,%ld,%ld],\"visible\":%d,\"transparent\":%d}",
        handle_id(hwnd),handle_id(root),handle_id(hwnd?GetParent(hwnd):nullptr),pid,
        r.left,r.top,r.right,r.bottom,int(hwnd&&IsWindowVisible(hwnd)),int((ex&WS_EX_TRANSPARENT)!=0));
}
static int reviewed_owner_probe(const Client &c,IUIAutomationElement *row,int matches,POINT point) {
    if(!c.guard()) return 32;
    HWND hit=WindowFromPoint(point);
    UIA_HWND row_handle=nullptr;
    int row_pid=0,hit_role=0;
    BOOL equal=FALSE,enabled=FALSE,offscreen=TRUE;
    IUIAutomationElement *raw=nullptr;
    if(SUCCEEDED(c.uia->ElementFromPoint(point,&raw)) && raw) {
        Ptr<IUIAutomationElement> under(raw);
        under->get_CurrentControlType(&hit_role);
        if(row) c.uia->CompareElements(row,under.get(),&equal);
    }
    bool owned=false;
    if(row) {
        row->get_CurrentNativeWindowHandle(&row_handle);
        row->get_CurrentProcessId(&row_pid);
        row->get_CurrentIsEnabled(&enabled);
        row->get_CurrentIsOffscreen(&offscreen);
        owned=c.owns(row);
    }
    if(!c.guard()) return 32;
    std::printf("{\"point\":[%ld,%ld],\"matches\":%d,\"foreground\":",point.x,point.y,matches);
    probe_hwnd(c.hwnd); std::printf(",\"hit\":"); probe_hwnd(hit);
    std::printf(",\"uia_native\":"); probe_hwnd(reinterpret_cast<HWND>(row_handle));
    std::printf(",\"uia_pid\":%d,\"uia_hit_role\":%d,\"uia_hit_same\":%d,\"uia_owned\":%d,\"uia_enabled\":%d,\"uia_offscreen\":%d,\"title_hit_owned\":%d}\n",
        row_pid,hit_role,int(equal!=FALSE),int(owned),int(enabled!=FALSE),int(offscreen!=FALSE),int(native_owned_point(c,point)));
    return 0;
}
// Wine's documented internal desktop property identifies the precise X11
// cursor-clipping window. This helper never unmaps or destroys a window.
// Source: Wine 11.8 winex11.drv/window.c (clip_window_prop) and mouse.c.
static int verify_clip(const Client &c,const wchar_t *spec,bool release) {
    unsigned long long expected=0,overlay=0; LONG px=0,py=0; wchar_t extra=0;
    if(!spec || wcslen(spec)>96 || swscanf(spec,L"%llu,%llu,%ld,%ld%lc",&expected,&overlay,&px,&py,&extra)!=4 ||
       !expected || !overlay || expected==overlay || expected>0xffffffffULL || overlay>0xffffffffULL) return 30;
    const POINT point{px,py};
    if(!c.guard() || !PtInRect(&c.bounds,point) || !native_owned_point(c,point)) return 32;
    const auto whole=static_cast<unsigned long long>(reinterpret_cast<uintptr_t>(
        GetPropW(c.hwnd,L"__wine_x11_whole_window")));
    const auto clip=static_cast<unsigned long long>(reinterpret_cast<uintptr_t>(
        GetPropW(GetDesktopWindow(),L"__wine_x11_clip_window")));
    std::printf("clip_ids %llu %llu\n",whole,clip);
    if(whole!=expected || clip!=overlay) { puts("not_wine_clip"); return 0; }
    // Avoid interrupting a real drag, popup capture or an intentional
    // sub-rectangle restriction. Only clear the full virtual-screen clip.
    GUITHREADINFO gui{};
    gui.cbSize=sizeof(gui);
    const DWORD thread=GetWindowThreadProcessId(c.hwnd,nullptr);
    RECT bounds{};
    RECT screen{GetSystemMetrics(SM_XVIRTUALSCREEN),GetSystemMetrics(SM_YVIRTUALSCREEN),0,0};
    screen.right=screen.left+GetSystemMetrics(SM_CXVIRTUALSCREEN);
    screen.bottom=screen.top+GetSystemMetrics(SM_CYVIRTUALSCREEN);
    if(!thread || !GetGUIThreadInfo(thread,&gui) || gui.hwndCapture || gui.hwndMenuOwner ||
       (gui.flags&(GUI_INMOVESIZE|GUI_INMENUMODE|GUI_SYSTEMMENUMODE|GUI_POPUPMENUMODE)) ||
       (GetAsyncKeyState(VK_LBUTTON)&0x8000) || (GetAsyncKeyState(VK_RBUTTON)&0x8000) ||
       (GetAsyncKeyState(VK_MBUTTON)&0x8000) || (GetAsyncKeyState(VK_XBUTTON1)&0x8000) ||
       (GetAsyncKeyState(VK_XBUTTON2)&0x8000) ||
       !GetClipCursor(&bounds) || !EqualRect(&bounds,&screen) || !c.guard() ||
       !native_owned_point(c,point) ||
       reinterpret_cast<uintptr_t>(GetPropW(c.hwnd,L"__wine_x11_whole_window"))!=whole ||
       reinterpret_cast<uintptr_t>(GetPropW(GetDesktopWindow(),L"__wine_x11_clip_window"))!=clip) {
        puts("clip_state_unverified");
        return 0;
    }
    if(!release) { puts("clip_state_verified"); return 0; }
    puts(ClipCursor(nullptr)?"clip_release_requested":"clip_release_failed");
    return 0;
}

static int direct_reviewed_open(const Client &c,const wchar_t *spec,bool probe_only=false,bool alternate_point=false) {
    LONG x=0,y=0,w=0,h=0,role=0,px=0,py=0; wchar_t extra=0;
    if(!spec || wcslen(spec)>96) return 30;
    const int parsed=alternate_point?
        swscanf(spec,L"%ld,%ld,%ld,%ld,%ld,%ld,%ld%lc",&x,&y,&w,&h,&role,&px,&py,&extra):
        swscanf(spec,L"%ld,%ld,%ld,%ld,%ld%lc",&x,&y,&w,&h,&role,&extra);
    if(parsed!=(alternate_point?7:5) ||
       (role!=UIA_ListItemControlTypeId && role!=UIA_DataItemControlTypeId) ||
       w<=0 || h<=0 || w>4096 || h>160 || x<-64 || y<-64 || x>10000 || y>10000) return 30;
    RECT expected{x,y,x+w,y+h};
    POINT point=result_title_point(expected);
    if(alternate_point) {
        if(px<point.x-14 || px>point.x+14 || py<point.y-6 || py>point.y+6 ||
           px<=expected.left+15 || px>=expected.right-15 ||
           py<=expected.top+4 || py>=expected.top+h/2) return 30;
        point={px,py};
    }
    if(!c.guard() || expected.left<c.bounds.left+chat_rail(c.bounds.right-c.bounds.left) ||
       expected.top<c.bounds.top+100 || expected.right>c.bounds.right ||
       expected.bottom>c.bounds.bottom || w<(c.bounds.right-c.bounds.left)/3) return 32;
    auto items=all_controls(c);
    int n=count(items.get()), matches=0;
    Ptr<IUIAutomationElement> row;
    for(int i=0;i<n;i++) {
        auto e=at(items.get(),i);
        RECT actual{}; CONTROLTYPEID kind=0;
        if(e && SUCCEEDED(e->get_CurrentControlType(&kind)) && kind==role &&
           SUCCEEDED(e->get_CurrentBoundingRectangle(&actual)) && EqualRect(&expected,&actual)) {
            ++matches; row=std::move(e);
        }
    }
    if(probe_only) return reviewed_owner_probe(c,matches==1?row.get():nullptr,matches,point);
    if(n<0 || matches!=1 || !row || !c.guard()) { puts("row_unverified"); return 0; }
    // Probe providers even if ownership subsequently fails; no text is logged.
    auto invoke_pattern=reviewed_pattern<IUIAutomationInvokePattern>(row.get(),UIA_InvokePatternId,IID_IUIAutomationInvokePattern);
    auto selection=reviewed_pattern<IUIAutomationSelectionItemPattern>(row.get(),UIA_SelectionItemPatternId,IID_IUIAutomationSelectionItemPattern);
    auto legacy=reviewed_pattern<IUIAutomationLegacyIAccessiblePattern>(row.get(),UIA_LegacyIAccessiblePatternId,IID_IUIAutomationLegacyIAccessiblePattern);
    bool legacy_open=false;
    if(legacy) {
        BSTR raw=nullptr;
        if(SUCCEEDED(legacy->get_CurrentDefaultAction(&raw))) {
            String label(raw);
            legacy_open=same(label.get(),L"Open")||same(label.get(),L"열기");
        }
    }
    const int mask=(invoke_pattern?1:0)|(selection?2:0)|(legacy_open?4:0);
    RECT actual{}; BOOL enabled=FALSE;
    // The server has rechecked the visually reviewed pixels. Still require
    // exact root ownership, Win32 title hit and enabled state before acting.
    // No synthetic pointer movement or X11 click is performed.
    const bool owned=c.owns(row.get()) && native_owned_point(c,result_title_point(expected));
    const bool ready=owned && SUCCEEDED(row->get_CurrentIsEnabled(&enabled)) && enabled &&
        SUCCEEDED(row->get_CurrentBoundingRectangle(&actual)) && EqualRect(&expected,&actual) && c.guard();
    std::printf("patterns %d owner %d ready %d\n",mask,int(owned),int(ready));
    if(!ready) { puts("ownership_unverified"); return 0; }
    if(!mask) { puts("unsupported"); return 0; }
    if(!c.guard()) return 32;
    // A single attempt: failure or selection alone never triggers a fallback.
    if(invoke_pattern) { puts(SUCCEEDED(invoke_pattern->Invoke())?"invoke_dispatched":"invoke_failed"); return 0; }
    if(legacy_open) { puts(SUCCEEDED(legacy->DoDefaultAction())?"legacy_dispatched":"legacy_failed"); return 0; }
    puts(SUCCEEDED(selection->Select())?"selection_dispatched":"selection_failed");
    return 0;
}

// Login automation uses the same unfiltered traversal as the diagnostic tree:
// Wine providers may fail filtered Edit queries.
static int login_password_kind(IUIAutomationElement *e) {
    VARIANT v; VariantInit(&v);
    int kind=-1;
    if(SUCCEEDED(e->GetCurrentPropertyValueEx(UIA_IsPasswordPropertyId,TRUE,&v)) &&
       V_VT(&v)==VT_BOOL) kind=V_BOOL(&v)!=VARIANT_FALSE?1:0;
    VariantClear(&v);
    auto legacy=pattern<IUIAutomationLegacyIAccessiblePattern>(e,UIA_LegacyIAccessiblePatternId,
        IID_IUIAutomationLegacyIAccessiblePattern);
    DWORD state=0;
    if(legacy && SUCCEEDED(legacy->get_CurrentState(&state)) && (state&STATE_SYSTEM_PROTECTED)) return 1;
    return kind;
}

static int inspect_login_fields(const Client &c) {
    auto edits=all_controls(c);
    int n=count(edits.get());
    if(n<0) return 31;
    int rows[256][8]={}, size=0;
    std::vector<Ptr<IUIAutomationElement>> fields;
    for(int i=0;i<n;i++) {
        auto e=at(edits.get(),i); RECT r{}; CONTROLTYPEID kind=0;
        if(!e || FAILED(e->get_CurrentControlType(&kind)) || kind!=UIA_EditControlTypeId ||
           !c.visible(e.get(),r)) continue;
        BOOL enabled=FALSE, focusable=FALSE, focus=FALSE;
        e->get_CurrentIsEnabled(&enabled);
        e->get_CurrentIsKeyboardFocusable(&focusable);
        e->get_CurrentHasKeyboardFocus(&focus);
        int row[8]={int(r.left-c.bounds.left),int(r.top-c.bounds.top),
                    int(r.right-r.left),int(r.bottom-r.top),login_password_kind(e.get()),
                    int(enabled!=FALSE),int(focusable!=FALSE),int(focus!=FALSE)};
        for(int j=0;j<8;j++) rows[size][j]=row[j];
        fields.push_back(std::move(e));
        ++size;
    }
    if(!c.guard()) return 32;
    std::printf("{\"bounds\":[%ld,%ld,%ld,%ld],\"edits\":[",c.bounds.left,c.bounds.top,
        c.bounds.right-c.bounds.left,c.bounds.bottom-c.bounds.top);
    for(int i=0;i<size;i++) {
        std::printf("%s[",i?",":"");
        for(int j=0;j<8;j++) std::printf("%s%d",j?",":"",rows[i][j]);
        std::printf("]");
    }
    std::printf("],\"edit_names\":[");
    int account=-1,secret=-1,eligible=0;
    for(int i=0;i<size;i++) if(rows[i][5] && rows[i][6]) {
        ++eligible;
        if(rows[i][4]==0) account=i;
        if(rows[i][4]==1) secret=i;
    }
    const bool verified=eligible==2 && account>=0 && secret>=0 &&
        rows[account][1]+rows[account][3]<=rows[secret][1];
    for(int i=0;i<size;i++) {
        if(i) std::putchar(',');
        const auto name=(verified && (i==account || i==secret) && c.guard())
            ?diagnostic_name(fields[i].get(),public_login_field_name)
            :DiagnosticName{"blocked_scope",nullptr,{}};
        write_diagnostic_name(i+1,name);
    }
    if(!c.guard()) return 32;
    std::printf("]}\n");
    return 0;
}

struct LoginForm {
    Ptr<IUIAutomationElement> account, password, button;
    RECT account_rect{},password_rect{},button_rect{};
};

static bool login_form(const Client &c,LoginForm &form,bool require_button) {
    auto controls=all_controls(c);
    int n=count(controls.get()), edits=0;
    if(n<0) return false;
    for(int i=0;i<n;i++) {
        auto e=at(controls.get(),i); CONTROLTYPEID type=0; RECT r{};
        if(!e || FAILED(e->get_CurrentControlType(&type))) continue;
        if(type!=UIA_EditControlTypeId && type!=UIA_ButtonControlTypeId) continue;
        if(!c.visible(e.get(),r)) continue;
        if(type==UIA_EditControlTypeId) {
            BOOL enabled=FALSE,focusable=FALSE;
            if(FAILED(e->get_CurrentIsEnabled(&enabled)) || !enabled ||
               FAILED(e->get_CurrentIsKeyboardFocusable(&focusable)) || !focusable) continue;
            ++edits;
            const int kind=login_password_kind(e.get());
            if(kind==1 && !form.password) {form.password=std::move(e);form.password_rect=r;}
            if(kind==0 && !form.account) {form.account=std::move(e);form.account_rect=r;}
        } else if(require_button && (name_is(e.get(),L"로그인") || name_is(e.get(),L"Login") || name_is(e.get(),L"Log in"))) {
            if(form.button) return false;
            form.button=std::move(e);form.button_rect=r;
        }
    }
    return c.guard() && edits==2 && form.account && form.password &&
        form.account_rect.bottom<=form.password_rect.top &&
        (!require_button || (form.button && form.password_rect.bottom<=form.button_rect.top));
}

static bool verify_account_from_pipe(const Client &c,LoginForm &form) {
    char raw[1020]{};
    wchar_t expected[255]{};
    if(!std::fgets(raw,ARRAYSIZE(raw),stdin)) return false;
    const size_t size=std::strlen(raw);
    if(!size || raw[size-1]!='\n') return false;
    raw[size-1]=0;
    bool ok=false;
    if(MultiByteToWideChar(CP_UTF8,MB_ERR_INVALID_CHARS,raw,-1,expected,ARRAYSIZE(expected))>0 &&
       c.guard() && login_password_kind(form.account.get())==0) {
        auto observed=accessible_value(form.account.get());
        if(!observed) observed=msaa_read_at(c,form.account_rect,false);
        ok=same(observed.get(),expected) && c.guard();
    }
    SecureZeroMemory(raw,sizeof(raw));
    SecureZeroMemory(expected,sizeof(expected));
    return ok;
}

static int login_status(const Client &c) {
    auto controls=all_controls(c); int n=count(controls.get());
    if(n<0) return 31;
    for(int i=0;i<n;i++) {
        auto e=at(controls.get(),i); CONTROLTYPEID role=0; RECT r{};
        if(!e || FAILED(e->get_CurrentControlType(&role)) ||
           (role!=UIA_TextControlTypeId && role!=UIA_DocumentControlTypeId && role!=UIA_PaneControlTypeId) ||
           !c.visible(e.get(),r)) continue;
        auto name=accessible_name(e.get());
        if(!name) continue;
        const wchar_t *contents=name.get();
        if((wcsstr(contents,L"비밀번호") &&
            (wcsstr(contents,L"일치하지 않") || wcsstr(contents,L"틀렸") ||
             wcsstr(contents,L"정확하지 않") || wcsstr(contents,L"다시 확인"))) ||
           wcsstr(contents,L"Incorrect password") || wcsstr(contents,L"incorrect password"))
            return c.guard()?53:32;
    }
    return 54; // No confirmed rejection; never report success from dispatch.
}

static int login_operation(const Client &c,const wchar_t *mode) {
    if(!wcscmp(mode,L"login_status")) return login_status(c);
    LoginForm form;
    const bool submit=!wcscmp(mode,L"login_submit");
    const bool check_form=!wcscmp(mode,L"login_form");
    if(!login_form(c,form,submit||check_form)) return submit?55:50;
    if(check_form || !wcscmp(mode,L"login_fields")) return 0;
    if(!wcscmp(mode,L"login_verify_account")) return verify_account_from_pipe(c,form)?0:52;
    if(!wcscmp(mode,L"login_submit"))
        return focus_is(form.password.get()) && invoke(c,form.button.get())?0:55;
    const bool password=!wcscmp(mode,L"login_password") || !wcscmp(mode,L"login_check_password");
    auto *target=password?form.password.get():form.account.get();
    const bool focus=!wcscmp(mode,L"login_account") || !wcscmp(mode,L"login_password");
    if(focus && !focus_is(target) && (!c.guard() || FAILED(target->SetFocus()))) return 51;
    return c.guard() && focus_is(target)?0:51;
}

// Open only the focused and selected item under a visible Kakao chat list.
static int open_selected_chat(const Client &c) {
    if(!chat_view(c)) return 34;
    IUIAutomationElement *focused=nullptr;
    if(FAILED(c.uia->GetFocusedElement(&focused)) || !focused) return 38;
    Ptr<IUIAutomationElement> row(focused);
    IUIAutomationTreeWalker *raw=nullptr;
    if(FAILED(c.uia->get_ControlViewWalker(&raw)) || !raw) return 38;
    Ptr<IUIAutomationTreeWalker> walker(raw);
    RECT rect{};
    if(!c.visible(row.get(),rect) || !focus_is(row.get())) return 38;
    CONTROLTYPEID type=0;
    if(FAILED(row->get_CurrentControlType(&type)) ||
       (type!=UIA_ListItemControlTypeId && type!=UIA_DataItemControlTypeId)) return 38;
    Ptr<IUIAutomationElement> list;
    IUIAutomationElement *parent=nullptr;
    if(FAILED(walker->GetParentElement(row.get(),&parent)) || !parent) return 38;
    list.reset(parent);
    RECT lr{};
    if(!c.visible(list.get(),lr) || FAILED(list->get_CurrentControlType(&type)) ||
       type!=UIA_ListControlTypeId || rect.top<lr.top || rect.bottom>lr.bottom ||
       rect.left<lr.left || rect.right>lr.right ||
       lr.left<c.bounds.left+48 || lr.top<c.bounds.top+60) return 38;
    auto selected=pattern<IUIAutomationSelectionItemPattern>(row.get(),UIA_SelectionItemPatternId,IID_IUIAutomationSelectionItemPattern);
    auto legacy=pattern<IUIAutomationLegacyIAccessiblePattern>(row.get(),UIA_LegacyIAccessiblePatternId,IID_IUIAutomationLegacyIAccessiblePattern);
    BOOL is_selected=FALSE;
    DWORD state=0;
    if(selected) {
        if(FAILED(selected->get_CurrentIsSelected(&is_selected)) || !is_selected) return 38;
    } else if(!legacy || FAILED(legacy->get_CurrentState(&state)) || !(state&STATE_SYSTEM_SELECTED)) return 38;
    auto action=pattern<IUIAutomationInvokePattern>(row.get(),UIA_InvokePatternId,IID_IUIAutomationInvokePattern);
    if(!c.guard() || !focus_is(row.get())) return 38;
    if(action) return SUCCEEDED(action->Invoke())?0:39;
    if(!legacy) return 39;
    BSTR label=nullptr;
    if(FAILED(legacy->get_CurrentDefaultAction(&label))) return 39;
    String default_action(label);
    // Selection/highlight is not a room-open action.
    if(!(same(default_action.get(),L"열기") || same(default_action.get(),L"Open"))) return 39;
    return c.guard() && focus_is(row.get()) && SUCCEEDED(legacy->DoDefaultAction())?0:39;
}

// The authenticated caller supplies the freshly verified composer rectangle,
// and for a dispatch the single button rectangle from this request's plan.
static bool decode_send_rects(const wchar_t *value,RECT &editor,RECT &button,bool full) {
    if(!value || wcslen(value)>96) return false;
    wchar_t extra=0;
    if(full)
        return swscanf(value,L"%ld,%ld,%ld,%ld;%ld,%ld,%ld,%ld%lc",
            &editor.left,&editor.top,&editor.right,&editor.bottom,
            &button.left,&button.top,&button.right,&button.bottom,&extra)==8;
    return swscanf(value,L"%ld,%ld,%ld,%ld%lc",
        &editor.left,&editor.top,&editor.right,&editor.bottom,&extra)==4;
}

static bool room_send_zone(const Client &c,const RECT &editor,const RECT &r) {
    LONG w=r.right-r.left,h=r.bottom-r.top;
    return w>=28 && w<=130 && h>=17 && h<=65 &&
        r.left>=c.bounds.right-185 && r.right<=c.bounds.right &&
        r.top>=editor.top-4 && r.bottom<=c.bounds.bottom &&
        r.left>=editor.left && r.bottom>editor.top;
}

static bool exact_send_name(IUIAutomationElement *e) {
    auto name=accessible_name(e);
    return same(name.get(),L"전송")||same(name.get(),L"Send");
}

enum class RoomKind { unknown, direct, group, self };

static RoomKind semantic_room_type(BSTR label) {
    if(same(label,L"1:1 채팅") || same(label,L"1:1 대화") || same(label,L"1:1 Chat") ||
       same(label,L"Direct Chat") || same(label,L"Direct message")) return RoomKind::direct;
    if(same(label,L"그룹채팅") || same(label,L"그룹 채팅") || same(label,L"단체 채팅") ||
       same(label,L"그룹 대화") || same(label,L"Group Chat") || same(label,L"Group chat"))
        return RoomKind::group;
    if(same(label,L"나와의 채팅") || same(label,L"Chat with myself")) return RoomKind::self;
    return RoomKind::unknown;
}

static unsigned room_member_count(BSTR value) {
    if(!value || SysStringLen(value)>32 || SysStringLen(value)!=wcslen(value)) return 0;
    const wchar_t *p=value;
    // An isolated number, another UI badge, or user-supplied text is not a count.
    const wchar_t *prefixes[]={L"대화상대 ",L"대화 상대 ",L"참여자 ",L"채팅방 참여자 ",
                              L"Participants: ",L"Chat participants: "};
    for(unsigned i=0;i<ARRAYSIZE(prefixes);i++) {
        const size_t length=wcslen(prefixes[i]);
        if(wcsncmp(p,prefixes[i],length)) continue;
        p+=length;
        unsigned n=0,digits=0;
        while(*p>=L'0' && *p<=L'9' && digits<4) {
            n=n*10+unsigned(*p++-L'0'); ++digits;
        }
        if(!digits || !n || (i<4 ? wcscmp(p,L"명")!=0 : *p!=0)) return 0;
        return n;
    }
    return 0;
}

struct HeaderMetadata {
    RoomKind kind=RoomKind::unknown;
    unsigned members=0;
    bool supported=false,title=false,conflict=false;
};

// A missing UIA title does not prevent an independent native MSAA point
// from proving that this exact bounded slot is the visible room header.
// Never infer room kind from its title or a bare numerical badge.
static HeaderMetadata msaa_exact_room_header_metadata(const Client &c,const RECT &rect,
        CONTROLTYPEID uia_role,BSTR uia_name) {
    HeaderMetadata metadata;
    const POINT point{rect.left+(rect.right-rect.left)/2,rect.top+(rect.bottom-rect.top)/2};
    if(!c.guard() || !native_owned_point(c,point)) return metadata;
    IAccessible *raw=nullptr;
    VARIANT child,role,state;
    VariantInit(&child); VariantInit(&role); VariantInit(&state);
    const HRESULT result=AccessibleObjectFromPoint(point,&raw,&child);
    Ptr<IAccessible> accessible(raw);
    LONG x=0,y=0,w=0,h=0;
    HWND hwnd=nullptr;
    BSTR name_raw=nullptr,description_raw=nullptr;
    if(SUCCEEDED(result) && accessible &&
       (!SUCCEEDED(WindowFromAccessibleObject(accessible.get(),&hwnd)) || room_owns_hwnd(c,hwnd)) &&
       SUCCEEDED(accessible->accLocation(&x,&y,&w,&h,child)) && w>=5 && h>=5 &&
       x>=rect.left-3 && y>=rect.top-3 && x+w<=rect.right+3 && y+h<=rect.bottom+3 &&
       x<=point.x && point.x<x+w && y<=point.y && point.y<y+h &&
       SUCCEEDED(accessible->get_accRole(child,&role)) && V_VT(&role)==VT_I4 &&
       SUCCEEDED(accessible->get_accState(child,&state)) && V_VT(&state)==VT_I4 &&
       !(V_I4(&state)&(STATE_SYSTEM_INVISIBLE|STATE_SYSTEM_OFFSCREEN|
                      STATE_SYSTEM_PROTECTED|STATE_SYSTEM_UNAVAILABLE)) &&
       SUCCEEDED(accessible->get_accName(child,&name_raw)) && name_raw &&
       c.guard() && native_owned_point(c,point)) {
        // Never use contradictory names from the two independent sources.
        // Missing UIA Name alone is an availability issue.
        const bool compatible=!uia_name || !SysStringLen(uia_name) || same(uia_name,name_raw);
        const bool text=V_I4(&role)==ROLE_SYSTEM_STATICTEXT || V_I4(&role)==ROLE_SYSTEM_TEXT;
        const bool button=V_I4(&role)==ROLE_SYSTEM_PUSHBUTTON && uia_role==UIA_ButtonControlTypeId;
        metadata.title=compatible && text && uia_role!=UIA_ButtonControlTypeId && same(name_raw,c.title);
        const unsigned count=compatible && button && !same(name_raw,c.title)?room_member_count(name_raw):0;
        if(metadata.title || count) {
            metadata.members=count;
            if(SUCCEEDED(accessible->get_accDescription(child,&description_raw)) &&
               description_raw && SysStringLen(description_raw)>0 && !same(description_raw,c.title)) {
                metadata.supported=true;
                if(metadata.title) metadata.kind=semantic_room_type(description_raw);
                const auto described=room_member_count(description_raw);
                if(described && metadata.members && described!=metadata.members) metadata.conflict=true;
                if(described) metadata.members=described;
            }
        }
    }
    String name(name_raw),description(description_raw);
    VariantClear(&state); VariantClear(&role); VariantClear(&child);
    if(!c.guard() || !native_owned_point(c,point)) return {};
    return metadata;
}

struct RoomKindEvidence {
    RoomKind kind=RoomKind::unknown;
    bool conflict=false;
};
static int inspect_room_kind(const Client &c,RoomKindEvidence *evidence=nullptr) {
    // Only read metadata controls that are visible in the already-proven
    // foreground room header. Never inspect chat-history items or click.
    const LONG width=c.bounds.right-c.bounds.left,height=c.bounds.bottom-c.bounds.top;
    auto controls=all_controls(c);
    const int total=count(controls.get());
    if(!c.guard()) return 32;
    if(total<0) { if(evidence) *evidence={}; else puts("unknown"); return 0; }
    const LONG band=height/6<105?height/6:105;
    RoomKind type=RoomKind::unknown;
    bool conflict=false,has_uia_type=false,has_uia_members=false;
    unsigned members=0;
    int header_candidates=0,uia_visible_count=0,uia_visibility_unavailable=0;
    int uia_help_count=0,msaa_attempted=0,msaa_description_count=0,msaa_visible_title=0,hybrid_visible_title=0;
    const auto type_evidence=[&](RoomKind candidate,bool from_uia) {
        if(candidate==RoomKind::unknown) return;
        if(type!=RoomKind::unknown && type!=candidate) conflict=true;
        type=candidate;
        if(from_uia) has_uia_type=true;
    };
    const auto member_evidence=[&](unsigned n,bool from_uia) {
        if(!n) return;
        if(members && members!=n) conflict=true;
        members=n;
        if(from_uia) has_uia_members=true;
    };
    std::vector<RECT> native_titles;
    std::vector<std::pair<RECT,HeaderMetadata>> native_counts;
    const auto native_probe_started=GetTickCount64();
    for(int i=0;i<total;i++) {
        auto e=at(controls.get(),i);
        RECT r{};
        CONTROLTYPEID role=0;
        if(!e || FAILED(e->get_CurrentBoundingRectangle(&r)) ||
           r.top<c.bounds.top+8 || r.bottom>c.bounds.top+band ||
           r.left<c.bounds.left || r.right>c.bounds.right ||
           r.right-r.left<5 || r.right-r.left>width*3/4 ||
           r.bottom-r.top<5 || r.bottom-r.top>42 ||
           FAILED(e->get_CurrentControlType(&role)) ||
           (role!=UIA_ButtonControlTypeId && role!=UIA_TextControlTypeId &&
            role!=UIA_HeaderControlTypeId && role!=UIA_HeaderItemControlTypeId)) continue;
        ++header_candidates;
        bool visibility_unknown=false;
        const bool uia_visible=owned_public_header_visible(c,e.get(),r,visibility_unknown);
        if(visibility_unknown) ++uia_visibility_unavailable;
        BSTR raw_name=nullptr;
        e->get_CurrentName(&raw_name);
        String name(raw_name);
        const bool title_match=same(name.get(),c.title);
        // When UIA cannot export HelpText, an actual native title control can
        // independently describe its room kind through an explicit MSAA value.
        bool exact_native_header=false;
        // Some Wine trees export no Name and cannot establish UIA
        // ownership. Allow a bounded independent MSAA point probe of a
        // non-contradictory public header slot, not only UIA title matches.
        UIA_HWND candidate_handle=nullptr;
        const bool concrete_foreign=SUCCEEDED(e->get_CurrentNativeWindowHandle(&candidate_handle)) &&
            candidate_handle && !room_owns_hwnd(c,reinterpret_cast<HWND>(candidate_handle));
        const bool semantic_candidate=title_match || !name || !SysStringLen(name.get()) ||
            (role==UIA_ButtonControlTypeId && room_member_count(name.get())>0);
        if(semantic_candidate && !concrete_foreign && explicit_bool(e.get(),UIA_IsOffscreenPropertyId)!=1 &&
           msaa_attempted<8 && GetTickCount64()-native_probe_started<700) {
            ++msaa_attempted;
            const auto native=msaa_exact_room_header_metadata(c,r,role,name.get());
            type_evidence(native.kind,false);
            if(native.title) {
                native_titles.push_back(r);
                member_evidence(native.members,false);
                if(native.conflict) conflict=true;
            } else if(native.members) native_counts.push_back({r,native});
            if(native.supported) ++msaa_description_count;
            exact_native_header=native.title;
            if(exact_native_header) ++msaa_visible_title;
        }
        if(uia_visible) ++uia_visible_count;
        else {
            // Wine can lack UIA point/element identity. Read this single
            // title element's metadata only if the independent native+MSAA
            // point, exact rectangle, label and visible state all matched.
            // An explicit offscreen state or foreign concrete HWND is fatal.
            UIA_HWND handle=nullptr;
            if(!exact_native_header || explicit_bool(e.get(),UIA_IsOffscreenPropertyId)==1 ||
               (SUCCEEDED(e->get_CurrentNativeWindowHandle(&handle)) && handle &&
                !room_owns_hwnd(c,reinterpret_cast<HWND>(handle))) || !c.guard()) continue;
            ++hybrid_visible_title;
        }
        VARIANT help_value; VariantInit(&help_value);
        String help;
        if(SUCCEEDED(e->GetCurrentPropertyValueEx(UIA_HelpTextPropertyId,TRUE,&help_value)) &&
           V_VT(&help_value)==VT_BSTR && V_BSTR(&help_value))
            help.reset(SysAllocStringLen(V_BSTR(&help_value),SysStringLen(V_BSTR(&help_value))));
        VariantClear(&help_value);
        if(help && SysStringLen(help.get())) ++uia_help_count;
        // A user-supplied room title can mimic a type label; the title
        // itself never proves a type. Independent metadata on its native
        // header can, unless it merely repeats the user-supplied name.
        if(!same(help.get(),c.title) && (!title_match || role!=UIA_ButtonControlTypeId))
            type_evidence(semantic_room_type(help.get()),true);
        if(!title_match && (role==UIA_HeaderControlTypeId || role==UIA_HeaderItemControlTypeId))
            type_evidence(semantic_room_type(name.get()),true);
        const unsigned count_help=!same(help.get(),c.title)?room_member_count(help.get()):0;
        const unsigned count_name=role==UIA_ButtonControlTypeId && !title_match?room_member_count(name.get()):0;
        for(unsigned n:{count_help,count_name}) member_evidence(n,true);
    }
    // A participant button is public metadata only on the same header
    // row as the independently observed exact native title. If no title
    // or multiple title slots were observed its position is not proven.
    if(native_titles.size()==1) {
        const auto &title=native_titles.front();
        for(const auto &candidate:native_counts) {
            const auto &r=candidate.first;
            if(r.top>=title.bottom || r.bottom<=title.top) continue;
            member_evidence(candidate.second.members,false);
            if(candidate.second.conflict) conflict=true;
        }
    }
    if(!c.guard()) return 32;
    const bool contradictory=conflict || (members>=3 && (type==RoomKind::direct || type==RoomKind::self));
    if(evidence) {
        evidence->conflict=contradictory;
        evidence->kind=contradictory?RoomKind::unknown:
            (type==RoomKind::unknown && members>=3?RoomKind::group:type);
        return 0;
    }
    if(contradictory)
        puts("unknown conflict");
    else if(type==RoomKind::direct) puts(has_uia_type?"one_to_one uia_type":"one_to_one msaa_type");
    else if(type==RoomKind::self) puts(has_uia_type?"self uia_type":"self msaa_type");
    else if(type==RoomKind::group) puts(has_uia_type?"group uia_type":"group msaa_type");
    else if(members>=3) puts(has_uia_members?"group uia_member_count":"group msaa_member_count");
    else if(header_candidates>0) puts("unknown metadata_missing");
    else puts("unknown");  // Two participants or no badge is not proof of 1:1.
    // Only the completed header inspection with missing evidence (not a
    // contradictory type, incomplete enumeration or transport failure)
    // may inform a separately fenced, display-only room receipt. The
    // internal action kind evidence above has not changed.
    std::printf("room_kind_meta %d %d %d %d %d %d %d %d\n",header_candidates,uia_visible_count,
                uia_visibility_unavailable,uia_help_count,msaa_attempted,msaa_description_count,
                msaa_visible_title,hybrid_visible_title);
    return 0;
}

static bool valid_search_query(const wchar_t *query) {
    const size_t units=wcslen(query);
    if(!units || units>240) return false;
    size_t chars=0;
    for(size_t i=0;i<units;++i) {
        const unsigned u=unsigned(query[i]);
        if(u<32 || (u>=127 && u<=159) || u==0x2028 || u==0x2029 ||
           u==0xfffe || u==0xffff || (u>=0xdc00 && u<=0xdfff)) return false;
        if(u>=0xd800 && u<=0xdbff) {
            if(++i==units || unsigned(query[i])<0xdc00 || unsigned(query[i])>0xdfff) return false;
        }
        ++chars;
    }
    return chars<=120;
}

static bool physical_modifiers_idle() {
    for(int key:{VK_CONTROL,VK_SHIFT,VK_MENU,VK_LWIN,VK_RWIN})
        if(GetAsyncKeyState(key)<0) return false;
    return true;
}

static INPUT search_key(WORD key,WORD scan=0,DWORD flags=0) {
    INPUT event{};
    event.type=INPUT_KEYBOARD;
    event.ki.wVk=key;
    event.ki.wScan=scan;
    event.ki.dwFlags=flags;
    return event;
}

static bool exact_search_focus(const Client &c,HWND focused,const RECT &edit_rect) {
    RECT caret{};
    return focused && composer_gui_focus(c)==focused && search_native_caret(c,caret) &&
        caret.left>=edit_rect.left && caret.top>=edit_rect.top &&
        caret.right<=edit_rect.right && caret.bottom<=edit_rect.bottom &&
        composer_gui_focus(c)==focused;
}

static bool equivalent_search_client_link(const Client &c,IUIAutomationElement *e,HWND focus,
                                          HWND &native) {
    UIA_HWND handle=nullptr;
    native=nullptr;
    if(SUCCEEDED(e->get_CurrentNativeWindowHandle(&handle)) && handle) {
        native=reinterpret_cast<HWND>(handle);
        // Contrary concrete native ownership always wins over UIA aliases.
        return room_owns_hwnd(c,native) && (native==focus || IsChild(native,focus));
    }
    int process=0;
    RECT caret{};
    if(FAILED(e->get_CurrentProcessId(&process)) || process<=0 || DWORD(process)!=c.pid ||
       !search_native_caret(c,caret)) return false;
    return room_owns_hwnd(c,WindowFromPoint(POINT{caret.left,caret.top}));
}

static bool exact_root_wrapper_rect(const Client &c,const RECT &r,HWND native) {
    if(native) {
        RECT actual{};
        if(!GetWindowRect(native,&actual) || !EqualRect(&actual,&r)) return false;
    }
    if(EqualRect(&c.bounds,&r)) return true;
    RECT client{};
    POINT origin{};
    if(!GetClientRect(c.hwnd,&client) || !ClientToScreen(c.hwnd,&origin)) return false;
    OffsetRect(&client,origin.x,origin.y);
    return EqualRect(&client,&r);
}

static bool pane_contains_search_edit(const Client &c,const RECT &pane,const RECT &edit) {
    // Bounded structural container, not a popup or another Edit-shaped alias.
    return pane.left>=c.bounds.left && pane.top>=c.bounds.top &&
        pane.right<=c.bounds.right && pane.bottom<=c.bounds.bottom &&
        pane.left<=edit.left && pane.top<=edit.top && pane.right>=edit.right &&
        pane.bottom>=edit.bottom && pane.bottom-pane.top>=edit.bottom-edit.top+8;
}

static bool win32_owned_search_hit(const Client &c,HWND focus,const RECT &edit) {
    RECT caret{};
    if(!exact_search_focus(c,focus,edit) || !search_native_caret(c,caret) ||
       caret.left<edit.left || caret.top<edit.top || caret.right>edit.right || caret.bottom>edit.bottom) return false;
    POINT center{edit.left+(edit.right-edit.left)/2,edit.top+(edit.bottom-edit.top)/2};
    HWND middle=WindowFromPoint(center);
    HWND caret_owner=WindowFromPoint(POINT{caret.left,caret.top+(caret.bottom-caret.top)/2});
    // A separate child layer or top-level popup at the center is not the
    // focused search field, even if it is owned by the same process.
    return room_owns_hwnd(c,middle) && caret_owner==middle &&
           (middle==focus || IsChild(middle,focus) || IsChild(focus,middle)) &&
           exact_search_focus(c,focus,edit);
}

// Equivalent provider records do not relax the keyboard target: both
// alternatives retain independent Win32 GUI focus/caret checks in the exact
// Edit. An unrelated focused Edit is contradictory even inside this client.
static const char *search_focus_alias(const Client &c,IUIAutomationElement *selected,
                                     IUIAutomationElement *reported,HWND native_focus,
                                     const RECT &expected,int &role,const char *&rejection) {
    CONTROLTYPEID kind=0;
    if(FAILED(reported->get_CurrentControlType(&kind))) {
        rejection="role_unavailable"; return nullptr;
    }
    role=int(kind);
    BOOL exact=FALSE;
    if(SUCCEEDED(c.uia->CompareElements(selected,reported,&exact)) && exact) return "uia_exact";
    HWND native=nullptr;
    UIA_HWND concrete=nullptr;
    if(SUCCEEDED(reported->get_CurrentNativeWindowHandle(&concrete)) && concrete) {
        HWND handle=reinterpret_cast<HWND>(concrete);
        if(!room_owns_hwnd(c,handle) || (handle!=native_focus && !IsChild(handle,native_focus))) {
            rejection="concrete_owner_conflict"; return nullptr;
        }
    }
    if(kind==UIA_EditControlTypeId) {
        RECT actual{};
        if(FAILED(reported->get_CurrentBoundingRectangle(&actual)) || !EqualRect(&actual,&expected)) {
            rejection="distinct_edit"; return nullptr;
        }
        if(!focus_is(reported) || !writable_composer(reported)) {
            rejection="edit_alias_not_focused_or_writable"; return nullptr;
        }
        if(!equivalent_search_client_link(c,reported,native_focus,native)) {
            rejection="edit_alias_owner_unverified"; return nullptr;
        }
        return "uia_edit_alias";
    }
    if(kind!=UIA_WindowControlTypeId && kind!=UIA_PaneControlTypeId &&
       kind!=UIA_CustomControlTypeId && kind!=UIA_GroupControlTypeId) {
        rejection="unrelated_role"; return nullptr;
    }
    if(is_focused_wrapper(c,selected,reported)) return "uia_ancestor";
    const bool linked=equivalent_search_client_link(c,reported,native_focus,native);
    RECT actual{};
    const bool got_rect=SUCCEEDED(reported->get_CurrentBoundingRectangle(&actual));
    if(linked && got_rect && exact_root_wrapper_rect(c,actual,native)) return "uia_native_root_wrapper";
    if(kind==UIA_PaneControlTypeId && !concrete) {
        // Qt's windowless Pane can be in a different UIA proxy PID
        // namespace. The *actual* edit/caret/root must independently agree;
        // the Pane's PID is never used to authorize this alternate proof.
        if(!got_rect || !pane_contains_search_edit(c,actual,expected)) {
            rejection="virtual_pane_rect_mismatch"; return nullptr;
        }
        if(!win32_owned_search_hit(c,native_focus,expected)) {
            rejection="virtual_pane_edit_hit_unverified"; return nullptr;
        }
        return "uia_owned_virtual_pane";
    }
    rejection=linked?"wrapper_rect_mismatch":"wrapper_owner_unverified";
    return nullptr;
}

// Check-only outside the targeted click. Use a freshly found unique search
// Edit and the same Kakao main root/PID for both click messages. X11 pointer
// ancestry is deliberately not queried here; Win32 delivers to its exact
// owned HWND, not to the current pointer or another app.
static int live_main_control(const Client &c,const wchar_t *encoded,bool chat_tab) {
    RECT rect{}; wchar_t trailing=0;
    if(!encoded || wcslen(encoded)>63 ||
       swscanf(encoded,L"%ld,%ld,%ld,%ld%lc",&rect.left,&rect.top,&rect.right,&rect.bottom,&trailing)!=4)
        return 63;
    const LONG width=c.bounds.right-c.bounds.left;
    const LONG x=rect.left-c.bounds.left,y=rect.top-c.bounds.top;
    const LONG w=rect.right-rect.left,h=rect.bottom-rect.top;
    if(rect.left<c.bounds.left || rect.right>c.bounds.right || rect.bottom>c.bounds.bottom ||
       (chat_tab ? (x>=chat_rail(width) || y<45 || y>=145 || w<20 || w>width/3 || h<20 || h>80) :
        (x<chat_rail(width) || y<58 || y>125 || h<12 || h>48 || w<(width/8<120?width/8:120))))
        return 63;
    auto tree=all_controls(c);
    const int n=count(tree.get());
    if(n<1) return 67;
    Ptr<IUIAutomationElement> edit;
    for(int i=0;i<n;++i) {
        auto item=at(tree.get(),i);
        RECT current{}; CONTROLTYPEID role=0;
        if(!item || FAILED(item->get_CurrentControlType(&role)) ||
           role!=(chat_tab?UIA_ImageControlTypeId:UIA_EditControlTypeId) ||
           FAILED(item->get_CurrentBoundingRectangle(&current)) || !EqualRect(&current,&rect)) continue;
        if(edit) return 67;
        edit=std::move(item);
    }
    if(!edit) return 67;
    if(chat_tab) {
        const POINT point{rect.left+w/2,rect.top+h/2};
        const auto ready=[&]() {
            RECT latest{}; UIA_HWND native=nullptr;
            if(!c.guard() || FAILED(edit->get_CurrentBoundingRectangle(&latest)) || !EqualRect(&latest,&rect) ||
               !chat_name(accessible_name(edit.get()).get()) || explicit_bool(edit.get(),UIA_IsEnabledPropertyId)==0 ||
               !native_owned_point(c,point)) return false;
            return FAILED(edit->get_CurrentNativeWindowHandle(&native)) || !native ||
                   room_owns_hwnd(c,reinterpret_cast<HWND>(native));
        };
        return click_room_native_point(c,point,ready);
    }
    // A same-root hit can still be a different Kakao control (e.g. the
    // Add Friend button). Bind focus to the exact current Chats Edit,
    // never treat the root HWND/PID alone as click permission.
    if(!c.expected_xid || !c.guard()) return 32;
    const auto scope=semantic_main_name_scope(c,tree.get());
    if(!scope.verified() || scope.kind!=2) return 76;
    const auto scoped_edit=[&]() {
        return !composer_hit(c,edit.get(),rect) &&
            scoped_diagnostic_name_member(c,edit.get(),rect) &&
            explicit_bool(edit.get(),UIA_IsPasswordPropertyId)==0 &&
            explicit_bool(edit.get(),UIA_IsEnabledPropertyId)==1 && c.guard();
    };
    if(!scoped_edit()) return 76;
    int candidates=0;
    for(int i=0;i<n;++i) {
        auto item=at(tree.get(),i);
        RECT r{}; CONTROLTYPEID role=0;
        if(!item || FAILED(item->get_CurrentControlType(&role)) || role!=UIA_EditControlTypeId ||
           FAILED(item->get_CurrentBoundingRectangle(&r))) continue;
        const LONG ry=r.top-c.bounds.top,rh=r.bottom-r.top,rw=r.right-r.left;
        if(r.left>=c.bounds.left+chat_rail(width) && r.right<=c.bounds.right &&
           r.bottom<=c.bounds.bottom && ry>=58 && ry<=125 &&
           rh>=12 && rh<=48 && rw>=(width/8<120?width/8:120)) ++candidates;
    }
    if(candidates!=1) return 76;
    if(exact_search_focus(c,composer_gui_focus(c),rect)) return 0;
    const auto wait_focus=[&]() {
        for(int i=0;i<5;++i) {
            if(scoped_edit() && exact_search_focus(c,composer_gui_focus(c),rect)) return true;
            Sleep(35);
        }
        return false;
    };
    // An independently scoped UIA SetFocus is an exact semantic action;
    // only a definitive unsupported result permits an alternate method.
    if(explicit_bool(edit.get(),UIA_IsKeyboardFocusablePropertyId)==1) {
        if(!scoped_edit()) return 76;
        const HRESULT result=edit->SetFocus();
        if(SUCCEEDED(result)) return wait_focus()?0:78;
        if(result!=E_NOTIMPL) return 78;
    }
    const POINT point{rect.left+w/2,rect.top+h/2};
    const auto exact_hit=[&]() {
        if(!scoped_edit()) return false;
        const HWND hit=WindowFromPoint(point);
        if(!room_owns_hwnd(c,hit)) return false;
        // A concrete child Edit with matching geometry is a real native
        // target; a root/proxy HWND is not. Otherwise require exact UIA hit.
        UIA_HWND native=nullptr; RECT r{}; wchar_t cls[24]{};
        if(SUCCEEDED(edit->get_CurrentNativeWindowHandle(&native)) && native) {
            const HWND hwnd=reinterpret_cast<HWND>(native);
            if(hwnd!=c.hwnd && room_owns_hwnd(c,hwnd) && native_composer_control_safe(hwnd) &&
               GetClassNameW(hwnd,cls,ARRAYSIZE(cls)) && !_wcsicmp(cls,L"Edit") &&
               GetWindowRect(hwnd,&r) && EqualRect(&r,&rect) &&
               (hit==hwnd || IsChild(hwnd,hit))) return c.guard();
        }
        IUIAutomationElement *raw=nullptr;
        if(FAILED(c.uia->ElementFromPoint(point,&raw)) || !raw) return false;
        Ptr<IUIAutomationElement> under(raw);
        BOOL same=FALSE;
        return SUCCEEDED(c.uia->CompareElements(edit.get(),under.get(),&same)) && same && c.guard();
    };
    if(!exact_hit() ||
       !same_semantic_main_scope(scope,semantic_main_name_scope(c,tree.get()))) return 76;
    if(int rc=click_room_native_point(c,point,exact_hit)) return rc;
    return wait_focus()?0:78;
}

// Match the existing Python align_snapshot rule, not client bounds alone.
// A Wine-managed maximized window may agree exactly with the X11 outer
// frame while the reported Win32 client area still differs by decoration.
static constexpr long long tab_delta(LONG a,LONG b) {
    const auto d=static_cast<long long>(a)-b;
    return d<0?-d:d;
}
static constexpr bool keyboard_tab_geometry(RECT x11,RECT window,bool have_client,RECT client) {
    const auto within=[&](int tolerance) {
        return tab_delta(x11.left,window.left)<=tolerance &&
               tab_delta(x11.top,window.top)<=tolerance &&
               tab_delta(x11.right,window.right)<=tolerance &&
               tab_delta(x11.bottom,window.bottom)<=tolerance;
    };
    const bool client_agrees=have_client &&
        tab_delta(x11.left,client.left)<=16 && tab_delta(x11.top,client.top)<=16 &&
        tab_delta(x11.right-x11.left,client.right-client.left)<=16 &&
        tab_delta(x11.bottom-x11.top,client.bottom-client.top)<=16;
    return within(48) || (within(96) && client_agrees);
}
static_assert(keyboard_tab_geometry({0,0,1280,800},{0,0,1280,800},true,{0,28,1280,800}));
static_assert(keyboard_tab_geometry({440,80,840,720},{390,30,890,770},true,{440,80,840,720}));
static_assert(!keyboard_tab_geometry({440,80,840,720},{390,30,890,770},true,{442,100,840,720}));
static_assert(!keyboard_tab_geometry({440,80,840,720},{350,30,960,770},true,{440,80,840,720}));

// Dedicated keyboard transport for the public navigation rail. No Invoke,
// default action, mouse movement or click is allowed in this mode.
static int keyboard_main_tab(const Client &c,const wchar_t *encoded,bool friends) {
    auto reply=[](const char *step) {
        std::printf("%s\n",step); std::fflush(stdout); return 0;
    };
    RECT outer{},expected{}; wchar_t trailing=0;
    const wchar_t *separator=encoded?wcschr(encoded,L';'):nullptr;
    if(!encoded || wcslen(encoded)>115 ||
       (separator ? swscanf(encoded,L"%ld,%ld,%ld,%ld;%ld,%ld,%ld,%ld%lc",
           &outer.left,&outer.top,&outer.right,&outer.bottom,
           &expected.left,&expected.top,&expected.right,&expected.bottom,&trailing)!=8
        : swscanf(encoded,L"%ld,%ld,%ld,%ld%lc",&outer.left,&outer.top,&outer.right,&outer.bottom,&trailing)!=4))
        return reply("invalid_bounds");
    const auto sane=[](RECT r) {
        return r.left>=-256 && r.top>=-256 && r.right<=14096 && r.bottom<=14096 &&
               r.right>r.left && r.bottom>r.top && r.right-r.left<=4096 && r.bottom-r.top<=4096;
    };
    RECT client{}; POINT origin{};
    const bool has_client=GetClientRect(c.hwnd,&client) && ClientToScreen(c.hwnd,&origin);
    if(has_client) OffsetRect(&client,origin.x,origin.y);
    if(!sane(outer) || !sane(c.bounds) ||
       !keyboard_tab_geometry(outer,c.bounds,has_client&&sane(client),client) || !c.guard())
        return reply("geometry_unverified");
    const int zone=friends?4:1;
    auto label_matches=[&](BSTR n) { return friends?friends_name(n):chat_name(n); };
    auto layout=[&](const RECT &r) {
        const LONG w=r.right-r.left,h=r.bottom-r.top;
        return w>=20 && w<=96 && h>=20 && h<=80 && nav_rect(c,r.left,r.top,w,h,zone) &&
               r.right<=c.bounds.left+chat_rail(c.bounds.right-c.bounds.left)+12;
    };
    auto point_owner=[&](const RECT &r) {
        const POINT center{r.left+(r.right-r.left)/2,r.top+(r.bottom-r.top)/2};
        return room_owns_hwnd(c,WindowFromPoint(center)) && c.guard();
    };
    auto acceptable_role=[](CONTROLTYPEID role) {
        return role==UIA_ButtonControlTypeId||role==UIA_TabItemControlTypeId;
    };
    auto tree=all_controls(c);
    const int n=count(tree.get());
    Ptr<IUIAutomationElement> target;
    RECT rect{};
    int matches=0; bool unhandled_role=false;
    for(int i=0;i<n;++i) {
        auto e=at(tree.get(),i);
        RECT r{}; CONTROLTYPEID role=0;
        if(!e || FAILED(e->get_CurrentBoundingRectangle(&r)) || !layout(r) ||
           !label_matches(accessible_name(e.get()).get()) ||
           FAILED(e->get_CurrentControlType(&role))) continue;
        if(!acceptable_role(role)) { unhandled_role=true; continue; }
        ++matches;
        if(matches>1) return reply("tab_ambiguous");
        target=std::move(e); rect=r;
    }
    if(n<1) return reply("tab_tree_unavailable");
    if(!target) return reply(unhandled_role?"tab_role_not_keyboard_actionable":"tab_label_unavailable");
    if(separator && (!sane(expected) || !EqualRect(&rect,&expected))) return reply("geometry_unverified");
    auto safe_target=[&](IUIAutomationElement *e) {
        RECT fresh{}; CONTROLTYPEID role=0; UIA_HWND native=nullptr;
        return c.guard() && e &&
            SUCCEEDED(e->get_CurrentBoundingRectangle(&fresh)) && EqualRect(&fresh,&rect) &&
            SUCCEEDED(e->get_CurrentControlType(&role)) && acceptable_role(role) &&
            label_matches(accessible_name(e).get()) &&
            explicit_bool(e,UIA_IsEnabledPropertyId)==1 &&
            explicit_bool(e,UIA_IsOffscreenPropertyId)==0 &&
            explicit_bool(e,UIA_IsPasswordPropertyId)!=1 &&
            (FAILED(e->get_CurrentNativeWindowHandle(&native)) || !native ||
             room_owns_hwnd(c,reinterpret_cast<HWND>(native))) && point_owner(fresh);
    };
    auto keyboard_target=[&]() -> HWND {
        if(!safe_target(target.get())) return nullptr;
        GUITHREADINFO info{};
        HWND focus=composer_gui_focus(c,&info);
        // A caret/input or modal surface is not a rail button.
        if(!focus || info.hwndCaret) return nullptr;
        IUIAutomationElement *raw=nullptr;
        if(FAILED(c.uia->GetFocusedElement(&raw)) || !raw) return nullptr;
        Ptr<IUIAutomationElement> focused(raw);
        if(!safe_target(focused.get()) ||
           explicit_bool(focused.get(),UIA_HasKeyboardFocusPropertyId)!=1) return nullptr;
        return composer_gui_focus(c,&info)==focus && !info.hwndCaret ? focus : nullptr;
    };
    if(!safe_target(target.get())) return reply("tab_owner_or_visibility_unverified");
    if(explicit_bool(target.get(),UIA_SelectionItemIsSelectedPropertyId)==1)
        return reply("target_already_selected");
    HWND focus=keyboard_target();
    if(!focus) {
        if(explicit_bool(target.get(),UIA_IsKeyboardFocusablePropertyId)!=1)
            return reply("tab_keyboard_focusability_unverified");
        if(!c.guard()) return reply("tab_owner_changed_before_focus");
        const HRESULT focus_status=target->SetFocus();
        if(focus_status==E_NOTIMPL) return reply("tab_set_focus_unsupported");
        if(focus_status==E_ACCESSDENIED) return reply("tab_set_focus_access_denied");
        if(FAILED(focus_status)) return reply("tab_set_focus_failed");
        focus=keyboard_target();
    }
    if(!focus) return reply("tab_focused_element_unverified");
    if(!physical_modifiers_idle() || explicit_bool(target.get(),UIA_SelectionItemIsSelectedPropertyId)==1)
        return reply("modifiers_or_selection_changed");
    // Two-phase dispatch: after all expensive setup, Python rechecks its X11
    // owner and the same public source view. No ACK means no key, even if a
    // read timed out or the authorization expired. Only one byte is accepted.
    reply("ready");
    if(std::getchar()!='1') return reply("not_authorized");
    if(keyboard_target()!=focus || explicit_bool(target.get(),UIA_SelectionItemIsSelectedPropertyId)==1 ||
       !physical_modifiers_idle() || composer_gui_focus(c)!=focus || !point_owner(rect))
        return reply("prekey_focus_changed");
    INPUT press[2]{};
    press[0].type=press[1].type=INPUT_KEYBOARD;
    press[0].ki.wVk=press[1].ki.wVk=VK_SPACE;
    press[1].ki.dwFlags=KEYEVENTF_KEYUP;
    const UINT delivered=SendInput(ARRAYSIZE(press),press,sizeof(INPUT));
    if(delivered==1) SendInput(1,&press[1],sizeof(INPUT));  // only release the held key
    return reply(delivered==ARRAYSIZE(press)?"space_sent":"space_delivery_unconfirmed");
}

// Common fixed receipt for two-phase typed native controls. Never include
// title, text, coordinates, or provider diagnostics in this action receipt.
static int typed_control_reply(const char *receipt) {
    std::puts(receipt); std::fflush(stdout); return 0;
}

static bool typed_input_idle() {
    if(!physical_modifiers_idle()) return false;
    for(const int key:{VK_LBUTTON,VK_RBUTTON,VK_MBUTTON,VK_XBUTTON1,VK_XBUTTON2,int('F')})
        if(GetAsyncKeyState(key)&0x8000) return false;
    return true;
}

static bool window_process_start(DWORD pid,unsigned long long &value);

// Wine 11.8 may expose the complete Qt toolbar through FindAll while
// ElementFromPoint and MSAA both return no object. Only for the fixed
// integrated search button: re-enumerate from the bound root, reject any
// overlapping sibling, and require a containing toolbar and exact native hit.
// The independent X11 point handshake is still mandatory for a click.
static bool toolbar_search_hit(const Client &c,IUIAutomationElement *button,const RECT &rect) {
    auto tree=all_controls(c);
    const int n=count(tree.get());
    if(!c.guard() || n<1 || n>4096) return false;
    const POINT pt{rect.left+(rect.right-rect.left)/2,rect.top+(rect.bottom-rect.top)/2};
    const HWND hit=WindowFromPoint(pt);
    if(!room_owns_hwnd(c,hit) || !native_composer_control_safe(hit)) return false;
    int targets=0,toolbars=0;
    for(int i=0;i<n;++i) {
        auto e=at(tree.get(),i); RECT r{}; CONTROLTYPEID role=0;
        if(!e || e->get_CurrentControlType(&role)!=S_OK) return false;
        if(explicit_bool(e.get(),UIA_IsOffscreenPropertyId)==1) continue;
        if(e->get_CurrentBoundingRectangle(&r)!=S_OK) return false;
        if(!PtInRect(&r,pt)) continue;
        if(!scoped_diagnostic_name_member(c,e.get(),r)) return false;
        if((role==UIA_TabControlTypeId || role==UIA_ToolBarControlTypeId) &&
           r.left<=rect.left && r.right>=rect.right && r.top<=rect.top && r.bottom>=rect.bottom &&
           r.top>=c.bounds.top && r.bottom<=c.bounds.top+100 && r.right-r.left>rect.right-rect.left) {
            ++toolbars;
            continue;
        }
        if(role==UIA_PaneControlTypeId && pane_contains_search_edit(c,r,rect)) continue;
        BOOL equal=FALSE;
        if(role!=UIA_ButtonControlTypeId || !EqualRect(&r,&rect) ||
           !same(accessible_name(e.get()).get(),L"통합검색 Ctrl+F") ||
           explicit_bool(e.get(),UIA_IsEnabledPropertyId)!=1 ||
           explicit_bool(e.get(),UIA_IsOffscreenPropertyId)!=0 ||
           c.uia->CompareElements(button,e.get(),&equal)!=S_OK || !equal || ++targets!=1) return false;
    }
    return targets==1 && toolbars==1 && c.guard() && WindowFromPoint(pt)==hit;
}

// Wine can return the window wrapper for a windowless header button.
// A different control at the point is a veto. Only accept the same public
// button independently identified by MSAA at the exact center and bounds.
static bool integrated_button_hit(const Client &c,IUIAutomationElement *button,const RECT &r,
                                  IUIAutomationElement *at_point) {
    auto name=accessible_name(button);
    if(!same(name.get(),L"통합검색 Ctrl+F") || !diagnostic_public_hit(c,button,r)) return false;
    if(at_point) {
        CONTROLTYPEID type=0;
        RECT wrapper{};
        if(at_point->get_CurrentControlType(&type)!=S_OK ||
           (type!=UIA_WindowControlTypeId && type!=UIA_PaneControlTypeId) ||
           at_point->get_CurrentBoundingRectangle(&wrapper)!=S_OK ||
           !scoped_diagnostic_name_member(c,at_point,wrapper) ||
           !pane_contains_search_edit(c,wrapper,r) ||
           !(exact_root_wrapper_rect(c,wrapper,nullptr) || is_focused_wrapper(c,button,at_point))) return false;
    }
    const POINT center{r.left+(r.right-r.left)/2,r.top+(r.bottom-r.top)/2};
    const HWND hit=WindowFromPoint(center);
    if(!room_owns_hwnd(c,hit) || !native_composer_control_safe(hit)) return false;
    VARIANT child{},role{},state{};
    IAccessible *raw=nullptr;
    const HRESULT status=AccessibleObjectFromPoint(center,&raw,&child);
    Ptr<IAccessible> acc(raw);
    HWND owner=nullptr;
    LONG x=0,y=0,w=0,h=0;
    BSTR label=nullptr;
    const bool exact=status==S_OK && acc && child.vt==VT_I4 && child.lVal>=CHILDID_SELF &&
        WindowFromAccessibleObject(acc.get(),&owner)==S_OK && room_owns_hwnd(c,owner) &&
        (owner==hit || IsChild(owner,hit) || IsChild(hit,owner)) &&
        acc->get_accRole(child,&role)==S_OK && role.vt==VT_I4 && role.lVal==ROLE_SYSTEM_PUSHBUTTON &&
        acc->get_accState(child,&state)==S_OK && state.vt==VT_I4 &&
        !(state.lVal&(STATE_SYSTEM_PROTECTED|STATE_SYSTEM_INVISIBLE|STATE_SYSTEM_OFFSCREEN|STATE_SYSTEM_UNAVAILABLE)) &&
        acc->accLocation(&x,&y,&w,&h,child)==S_OK && x==r.left && y==r.top &&
        w==r.right-r.left && h==r.bottom-r.top &&
        acc->get_accName(child,&label)==S_OK && same(label,name.get()) &&
        c.guard() && WindowFromPoint(center)==hit;
    SysFreeString(label);
    // An MSAA client wrapper has no button identity. A different actual
    // button, an unrelated control, or a foreign owner must still veto.
    const bool container=acc && owner==hit && role.vt==VT_I4 &&
        (role.lVal==ROLE_SYSTEM_CLIENT || role.lVal==ROLE_SYSTEM_WINDOW) &&
        child.vt==VT_I4 && child.lVal==CHILDID_SELF;
    VariantClear(&state); VariantClear(&role); VariantClear(&child);
    if(!at_point && (!acc || container)) return toolbar_search_hit(c,button,r);
    return exact;
}

// Search is a single public control action. Ctrl+F requires the original
// rooted keyboard proof. An exact collapsed-header button may instead use
// a separate independently owned point plan; unknown UIA focus membership
// is never keyboard permission. Both plans survive the Python-side ACK.
static int main_search_shortcut(const Client &c,const wchar_t *encoded) {
    const auto report=[](const char *stage,const char *reason) {
        std::printf("%s:%s\n",stage,reason); std::fflush(stdout); return 0;
    };
    if(!c.expected_xid || !encoded || !c.guard()) return report("precondition_unverified","invalid_context");
    const bool closed=!wcscmp(encoded,L"closed");
    RECT expected{}; wchar_t trailing=0;
    if(!closed && (wcslen(encoded)>75 || swscanf(encoded,L"refocus,%ld,%ld,%ld,%ld%lc",
        &expected.left,&expected.top,&expected.right,&expected.bottom,&trailing)!=4 || IsRectEmpty(&expected)))
        return report("precondition_unverified","invalid_spec");
    unsigned long long started=0;
    if(!window_process_start(c.pid,started)) return report("precondition_unverified","process_identity");
    const auto identity=[&] {
        unsigned long long now=0;
        return c.guard() && window_process_start(c.pid,now) && now==started && c.guard();
    };
    MainNameScope scope;
    HWND focus=nullptr;
    Ptr<IUIAutomationElement> prior_focused,prior_edit,prior_button;
    RECT prior_button_rect{},prior_accelerator_rect{};
    String prior_button_name;
    enum class Method { shortcut, root_shortcut, button, button_point };
    Method method=Method::shortcut;
    bool prior_independent_point=false,prior_root_accelerator=false;
    const char *reason="identity_changed";
    const auto fail=[&](const char *fixed) { reason=fixed; return false; };
    // Fixed categorical receipts distinguish a missing property from a
    // button identity/hit/name conflict, without exposing provider data.
    const auto button_problem=[&](IUIAutomationElement *e,const RECT &r,BSTR expected_name) -> const char * {
        CONTROLTYPEID role=0; RECT fresh{};
        if(!e || !search_name(expected_name)) return "button_name_unverified";
        BSTR raw=nullptr;
        if(e->get_CurrentName(&raw)!=S_OK || !raw) { SysFreeString(raw); return "button_name_unverified"; }
        String label(raw);
        const int password=login_password_kind(e);
        BOOL protected_property=FALSE;
        if(password==1 || (e->get_CurrentIsPassword(&protected_property)==S_OK && protected_property)) return "button_password";
        if(e->get_CurrentControlType(&role)!=S_OK || role!=UIA_ButtonControlTypeId) return "button_role";
        if(e->get_CurrentBoundingRectangle(&fresh)!=S_OK || !EqualRect(&fresh,&r)) return "button_geometry";
        if(!same(label.get(),expected_name)) return "button_name_conflict";
        const int enabled=explicit_bool(e,UIA_IsEnabledPropertyId), offscreen=explicit_bool(e,UIA_IsOffscreenPropertyId);
        if(enabled!=1) return enabled==0?"button_disabled":"button_enabled_unverified";
        if(offscreen!=0) return offscreen==1?"button_offscreen":"button_visible_unverified";
        if(!scoped_diagnostic_name_member(c,e,r) || diagnostic_target(c,e,r,role,false,label.get())!=SearchButton) return "button_owner";
        if(!exact_diagnostic_hit(c,e,r) || password<0) {
            // Require exact point evidence from UIA or, for the integrated
            // search button only, matching native MSAA identity.
            const POINT pt{r.left+(r.right-r.left)/2,r.top+(r.bottom-r.top)/2};
            const HWND hit=WindowFromPoint(pt);
            if(!room_owns_hwnd(c,hit) || !native_composer_control_safe(hit)) return "button_owner";
            IUIAutomationElement *at_point=nullptr;
            const HRESULT status=c.uia->ElementFromPoint(pt,&at_point);
            Ptr<IUIAutomationElement> point_element(at_point); BOOL equal=FALSE;
            if(status!=S_OK && point_element) return "button_point_provider";
            if(!point_element || c.uia->CompareElements(e,point_element.get(),&equal)!=S_OK || !equal) {
                if(!integrated_button_hit(c,e,r,point_element.get()))
                    return point_element?"button_point_identity":"button_point_provider";
            }
        }
        VARIANT prop; VariantInit(&prop);
        const bool conflict=e->GetCurrentPropertyValueEx(UIA_NamePropertyId,TRUE,&prop)==S_OK &&
            V_VT(&prop)==VT_BSTR && V_BSTR(&prop) && SysStringLen(V_BSTR(&prop)) && !same(V_BSTR(&prop),expected_name);
        VariantClear(&prop);
        if(conflict) return "button_name_conflict";
        return c.guard()?nullptr:"identity_changed";
    };
    const auto button_safe=[&](IUIAutomationElement *e,const RECT &r,BSTR expected_name) {
        return !button_problem(e,r,expected_name);
    };
    const auto point_safe=[&](IUIAutomationElement *e,const RECT &r,bool require_cursor) {
        const POINT point{r.left+(r.right-r.left)/2,r.top+(r.bottom-r.top)/2};
        POINT cursor{};
        if(require_cursor && (!GetCursorPos(&cursor) || cursor.x!=point.x || cursor.y!=point.y)) return false;
        const HWND hit_hwnd=WindowFromPoint(point);
        if(!room_owns_hwnd(c,hit_hwnd) || !native_composer_control_safe(hit_hwnd)) return false;
        IUIAutomationElement *raw=nullptr;
        const HRESULT status=c.uia->ElementFromPoint(point,&raw);
        Ptr<IUIAutomationElement> hit(raw); BOOL same_element=FALSE;
        if(status!=S_OK && hit) return false;
        if(hit && c.uia->CompareElements(e,hit.get(),&same_element)==S_OK && same_element) return c.guard();
        return integrated_button_hit(c,e,r,hit.get());
    };
    const auto no_modal=[&] {
        const HWND popup=GetLastActivePopup(c.hwnd);
        return (!popup || popup==c.hwnd || !IsWindowVisible(popup)) && c.guard();
    };
    const auto observe=[&](bool initial) {
        if(!identity()) return fail("identity_changed");
        if(!typed_input_idle()) return fail("input_busy");
        auto tree=all_controls(c);
        const int n=count(tree.get());
        if(n<1 || n>4096) return fail("member_tree");
        const auto latest=semantic_main_name_scope(c,tree.get());
        if(!latest.verified() || latest.kind!=2 || (!initial && !same_semantic_main_scope(scope,latest))) return fail("chat_scope");
        Ptr<IUIAutomationElement> search;
        const LONG width=c.bounds.right-c.bounds.left;
        // The actual public accelerator is advertised by a unique fixed
        // integrated-search button in the signed-in Chats header. Ctrl+F
        // goes to the real foreground Win32 root, never to a point target.
        // No point-provider equality is needed to identify this command.
        RECT accelerator_rect{};
        int accelerator_count=0;
        bool accelerator_valid=false;
        if(closed) for(int i=0;i<n;++i) {
            auto item=at(tree.get(),i); CONTROLTYPEID role=0; RECT r{};
            if(!item || item->get_CurrentControlType(&role)!=S_OK) return fail("button_provider");
            if(role!=UIA_ButtonControlTypeId) continue;
            auto label=accessible_name(item.get());
            if(!::same(label.get(),L"통합검색 Ctrl+F")) continue;
            ++accelerator_count;
            BOOL protected_item=FALSE;
            const LONG left=c.bounds.left;
            if(item->get_CurrentBoundingRectangle(&r)==S_OK &&
               r.left>=left+chat_rail(width) && r.top>=c.bounds.top &&
               r.top<=c.bounds.top+76 && r.right-r.left>=12 && r.right-r.left<=72 &&
               r.bottom-r.top>=12 && r.bottom-r.top<=64 &&
               scoped_diagnostic_name_member(c,item.get(),r) &&
               explicit_bool(item.get(),UIA_IsEnabledPropertyId)==1 &&
               explicit_bool(item.get(),UIA_IsOffscreenPropertyId)==0 &&
               login_password_kind(item.get())!=1 &&
               !(item->get_CurrentIsPassword(&protected_item)==S_OK && protected_item)) {
                accelerator_rect=r; accelerator_valid=true;
            }
        }
        const bool accelerator_unique=accelerator_count==1 && accelerator_valid;
        for(int i=0;i<n;++i) {
            auto e=at(tree.get(),i); CONTROLTYPEID role=0;
            if(!e || e->get_CurrentControlType(&role)!=S_OK) return fail("edit_role");
            if(role!=UIA_EditControlTypeId) continue;
            RECT r{};
            if(login_password_kind(e.get())!=0) return fail("edit_password");
            const int off=explicit_bool(e.get(),UIA_IsOffscreenPropertyId);
            if(off==1) continue;
            if(off!=0 || e->get_CurrentBoundingRectangle(&r)!=S_OK || IsRectEmpty(&r) ||
               !scoped_diagnostic_name_member(c,e.get(),r)) return fail("edit_visibility");
            const LONG y=r.top-c.bounds.top,w=r.right-r.left,h=r.bottom-r.top;
            if(closed || search || !EqualRect(&r,&expected) || r.left<c.bounds.left+chat_rail(width) ||
               r.right>c.bounds.right || r.bottom>c.bounds.bottom || y<25 || y>125 ||
               w<(width/8<120?width/8:120) || h<12 || h>48 ||
               explicit_bool(e.get(),UIA_IsEnabledPropertyId)!=1 ||
               explicit_bool(e.get(),UIA_IsPasswordPropertyId)!=0 ||
               !writable_composer(e.get()) || positive_secure_edit(c,e.get(),r)) return fail("edit_conflict");
            search=std::move(e);
        }
        if(!closed && !search) return fail("edit_missing");
        GUITHREADINFO gui{};
        const HWND current=composer_gui_focus(c,&gui);
        if(!current || gui.hwndCapture || gui.hwndMenuOwner || gui.hwndMoveSize || !no_modal()) return fail("focus_modal");
        wchar_t native_class[80]{};
        const bool ordinary_native=GetClassNameW(current,native_class,ARRAYSIZE(native_class)) &&
            _wcsicmp(native_class,L"Edit") && _wcsnicmp(native_class,L"RichEdit",8) && _wcsicmp(native_class,L"#32770") && _wcsnicmp(native_class,L"ComboBox",8);
        const bool root_focus=closed && !gui.hwndCaret && ordinary_native && gui.hwndFocus==c.hwnd && gui.hwndActive==c.hwnd;
        // The point receiver is this exact foreground, active root, not
        // the focused UIA element. Never route keys through this proof.
        const bool point_context=root_focus && room_owns_hwnd(c,current) && !gui.hwndCapture &&
            !gui.hwndMenuOwner && !gui.hwndMoveSize && no_modal();
        IUIAutomationElement *raw=nullptr;
        const HRESULT focus_status=c.uia->GetFocusedElement(&raw);
        Ptr<IUIAutomationElement> selected(raw),button;
        RECT button_rect{};
        String button_name;
        Method chosen=Method::shortcut;
        bool choose_button=false,independent_point=false,root_accelerator=false;
        BOOL same=FALSE;
        if(focus_status!=S_OK || !selected) {
            // No positive UIA focus is not itself key permission. The
            // collapsed Chats panel and positively focused Win32 root can
            // independently prove the no-caret shortcut receiver.
            if(selected || !closed || !ordinary_native || gui.hwndCaret) return fail("uia_focus_unavailable");
            if(root_focus && accelerator_unique) {
                chosen=Method::root_shortcut; root_accelerator=true;
            } else if(root_focus) chosen=Method::root_shortcut;
            else choose_button=true;
        } else {
            RECT selected_rect{}; CONTROLTYPEID role=0; BOOL same_root=FALSE;
            if(selected->get_CurrentControlType(&role)!=S_OK) return fail("focus_role_unavailable");
            const int password=login_password_kind(selected.get());
            BOOL protected_property=FALSE;
            if(password==1 || (selected->get_CurrentIsPassword(&protected_property)==S_OK && protected_property)) return fail("focus_password");
            const bool focus_offscreen=explicit_bool(selected.get(),UIA_IsOffscreenPropertyId)==1;
            // A real positive contradictory UIA role/owner/rectangle vetoes
            // even root-focus fallback. An unsupported password property
            // is waived only on exact Win32 root focus and a scoped known
            // non-Edit role; a real positive password still vetoes.
            const bool root_member=(role==UIA_WindowControlTypeId || role==UIA_PaneControlTypeId) &&
                c.uia->CompareElements(c.root.get(),selected.get(),&same_root)==S_OK && same_root;
            const bool exact_root=root_focus && root_member;
            UIA_HWND concrete=nullptr;
            if(selected->get_CurrentNativeWindowHandle(&concrete)==S_OK && concrete &&
               !room_owns_hwnd(c,reinterpret_cast<HWND>(concrete))) return fail("focus_foreign");
            const HRESULT rect_status=selected->get_CurrentBoundingRectangle(&selected_rect);
            const bool ordinary_role=role==UIA_WindowControlTypeId || role==UIA_PaneControlTypeId || role==UIA_ListControlTypeId ||
                role==UIA_ListItemControlTypeId || role==UIA_DataGridControlTypeId || role==UIA_DataItemControlTypeId ||
                role==UIA_TextControlTypeId || role==UIA_HeaderControlTypeId || role==UIA_HeaderItemControlTypeId ||
                role==UIA_ButtonControlTypeId || role==UIA_TabItemControlTypeId || role==UIA_ImageControlTypeId;
            const bool rect_available=rect_status==S_OK && !IsRectEmpty(&selected_rect);
            const bool focus_clipped=rect_available && (selected_rect.left<c.bounds.left || selected_rect.top<c.bounds.top ||
               selected_rect.right>c.bounds.right || selected_rect.bottom>c.bounds.bottom);
            // Actual positive rooted identity for benign non-edit fallback:
            // concrete HWND or exactly one equal element in this root tree.
            int matches=0;
            if(!concrete && !root_member) for(int i=0;i<n;++i) {
                auto e=at(tree.get(),i); BOOL equal=FALSE;
                if(!e || c.uia->CompareElements(e.get(),selected.get(),&equal)!=S_OK) continue;
                if(equal) ++matches;
            }
            int provider=0,root_provider=0;
            if(selected->get_CurrentProcessId(&provider)==S_OK && provider>0 && DWORD(provider)!=c.pid &&
               !(c.root->get_CurrentProcessId(&root_provider)==S_OK && root_provider>0 && root_provider==provider)) return fail("focus_foreign");
            const bool rooted=concrete || root_member || matches==1;
            const bool benign_button=closed && ordinary_native && ordinary_role && rooted && !gui.hwndCaret;
            auto focused_value=pattern<IUIAutomationValuePattern>(selected.get(),UIA_ValuePatternId,IID_IUIAutomationValuePattern);
            BOOL readonly=FALSE;
            IUnknown *text_edit_raw=nullptr;
            const bool text_edit=closed && selected->GetCurrentPattern(UIA_TextEditPatternId,&text_edit_raw)==S_OK && text_edit_raw;
            if(text_edit_raw) text_edit_raw->Release();
            if(closed && (explicit_bool(selected.get(),UIA_ValueIsReadOnlyPropertyId)==0 ||
               explicit_bool(selected.get(),UIA_IsTextEditPatternAvailablePropertyId)==1 || text_edit ||
               (focused_value && focused_value->get_CurrentIsReadOnly(&readonly)==S_OK && !readonly)))
                return fail("focus_editable");
            if(closed && (role==UIA_EditControlTypeId || gui.hwndCaret)) return fail("focus_edit");
            const bool scoped=rect_available && scoped_diagnostic_name_member(c,selected.get(),selected_rect);
            RECT overlap{};
            const bool disjoint=rect_available && !IntersectRect(&overlap,&selected_rect,&c.bounds);
            // A focus-scope disagreement is not positive action authority.
            // Only the independent exact header-button point proof below
            // may proceed if the Win32 active root is owned, there is no
            // actual/positive editable or protected focus, and the UIA role
            // is a known non-edit. A positively foreign rectangle or
            // provider remains a veto. Do not widen the keyboard proof.
            const auto use_independent_point=[&](const char *failure) {
                if(disjoint) return fail("focus_scope_foreign_geometry");
                if(!ordinary_role) return fail("focus_role");
                if(!point_context) return fail(closed?"focus_scope_native_focus":failure);
                choose_button=true;
                independent_point=true;
                return true;
            };
            const char *scope_failure=matches>1?"focus_scope_multiple":!rooted?"focus_scope_missing":"focus_scope_member";
            // Inconsistent/duplicate focus membership cannot authorize a key.
            if(point_context && accelerator_unique && ordinary_role && !disjoint) {
                // A non-edit UIA wrapper can be stale, duplicated or lack
                // root-tree membership under Wine. Its positive foreign,
                // editable, password and caret vetoes above still apply.
                // The verified native root and public accelerator prove
                // the keyboard receiver independently of that wrapper.
                if(exact_root && ((concrete && reinterpret_cast<HWND>(concrete)!=c.hwnd) ||
                   (rect_status==S_OK && !EqualRect(&selected_rect,&c.bounds)))) return fail("focus_geometry");
                chosen=Method::root_shortcut; root_accelerator=true;
            } else if(matches>1) {
                if(!use_independent_point(scope_failure)) return false;
            } else if(focus_offscreen || focus_clipped || !rect_available) {
                if(benign_button) choose_button=true;
                else if(!rooted) {
                    if(!use_independent_point(scope_failure)) return false;
                } else return fail(focus_offscreen?"focus_offscreen":"focus_geometry");
            } else if(root_focus && ordinary_role && password<0) {
                if(exact_root) {
                    if((concrete && reinterpret_cast<HWND>(concrete)!=c.hwnd) ||
                       (rect_status==S_OK && !EqualRect(&selected_rect,&c.bounds))) return fail("focus_geometry");
                    chosen=Method::root_shortcut;
                } else if(rooted && scoped) chosen=Method::root_shortcut;
                else if(!use_independent_point(scope_failure)) return false;
            } else {
                if(role==UIA_EditControlTypeId || gui.hwndCaret) {
                    int alias_role=0; const char *rejection=nullptr;
                    if(closed) return fail("focus_edit");
                    if(!rect_available || password!=0 || !scoped ||
                       !search || !win32_owned_search_hit(c,current,expected) ||
                       !search_focus_alias(c,search.get(),selected.get(),current,expected,alias_role,rejection)) return fail("focus_edit");
                } else {
                    if(!ordinary_native || !ordinary_role) return fail("focus_role");
                    if(!rect_available || password!=0 || !scoped) {
                        if(benign_button && (!rect_available || scoped)) choose_button=true;
                        else if(!use_independent_point(scope_failure)) return false;
                    } else if(closed && !rooted) {
                        // Even explicit non-password focus with a matching
                        // rectangle cannot prove a keyboard receiver when
                        // root-tree identity is unavailable.
                        if(!use_independent_point(scope_failure)) return false;
                    }
                }
            }
        }
        if(choose_button) {
            if(!closed || !ordinary_native || gui.hwndCaret || !no_modal()) return fail("focus_edit");
            int candidates=0;
            for(int i=0;i<n;++i) {
                auto e=at(tree.get(),i); CONTROLTYPEID role=0; RECT r{};
                if(!e || e->get_CurrentControlType(&role)!=S_OK) return fail("button_provider");
                if(role!=UIA_ButtonControlTypeId) continue;
                BSTR raw_name=nullptr;
                if(e->get_CurrentName(&raw_name)!=S_OK || !raw_name) { SysFreeString(raw_name); continue; }
                String label(raw_name);
                if(!search_name(label.get())) continue;
                if(++candidates>1) return fail("button_ambiguous");
                if(e->get_CurrentBoundingRectangle(&r)!=S_OK) return fail("button_geometry");
                if(const char *problem=button_problem(e.get(),r,label.get())) return fail(problem);
                button_rect=r; button_name=std::move(label); button=std::move(e);
            }
            if(!button) return fail("button_missing");
            if(independent_point) {
                // Exact actual integrated-search header only, and force the
                // separately witnessed X11/native point ACK, even if Invoke
                // exists. No keyboard/Invoke path from unrooted UIA focus.
                if(!point_context || !::same(button_name.get(),L"통합검색 Ctrl+F")) return fail("button_integrated_name");
                if(!point_safe(button.get(),button_rect,false)) return fail("button_point_identity");
                chosen=Method::button_point;
            } else if(pattern<IUIAutomationInvokePattern>(button.get(),UIA_InvokePatternId,IID_IUIAutomationInvokePattern)) chosen=Method::button;
            else {
                if(!selected) return fail("button_invoke_unavailable");
                if(!point_safe(button.get(),button_rect,false)) return fail("button_hit");
                chosen=Method::button_point;
            }
        }
        if(!initial) {
            if(focus!=current || method!=chosen || prior_independent_point!=independent_point ||
               prior_root_accelerator!=root_accelerator ||
               (root_accelerator && !EqualRect(&prior_accelerator_rect,&accelerator_rect))) return fail("focus_changed");
            // The independent point plan rechecks all positive vetoes and
            // the same actual root/focus HWND. Its permission does not
            // depend on identity of an unrooted UIA focus object.
            if(!independent_point && !root_accelerator && (bool(prior_focused)!=bool(selected) ||
               (selected && (c.uia->CompareElements(prior_focused.get(),selected.get(),&same)!=S_OK || !same)))) return fail("focus_changed");
            if(search && (c.uia->CompareElements(prior_edit.get(),search.get(),&same)!=S_OK || !same)) return fail("focus_changed");
            if(button && (!::same(prior_button_name.get(),button_name.get()) || !EqualRect(&prior_button_rect,&button_rect) ||
               c.uia->CompareElements(prior_button.get(),button.get(),&same)!=S_OK || !same)) return fail("focus_changed");
        } else {
            scope=latest; focus=current; method=chosen; prior_independent_point=independent_point;
            prior_root_accelerator=root_accelerator; prior_accelerator_rect=accelerator_rect;
            prior_focused=std::move(selected);
            prior_edit=std::move(search); prior_button=std::move(button); prior_button_rect=button_rect; prior_button_name=std::move(button_name);
        }
        if(!identity() || composer_gui_focus(c)!=current) return fail("focus_changed");
        if(!typed_input_idle()) return fail("input_busy");
        return true;
    };
    if(!observe(true)) return report("precondition_unverified",reason);
    if(method==Method::button_point) {
        const RECT &r=prior_button_rect;
        std::printf("ready_button_point,%ld,%ld,%ld,%ld,%ld,%ld\n",r.left+(r.right-r.left)/2,r.top+(r.bottom-r.top)/2,r.left,r.top,r.right,r.bottom);
        std::fflush(stdout);
    } else typed_control_reply("ready");
    if(std::getchar()!='1') return report("predispatch_changed","ack_missing");
    if(!observe(false)) return report("predispatch_changed",reason);
    if(method==Method::button) {
        auto invocation=pattern<IUIAutomationInvokePattern>(prior_button.get(),UIA_InvokePatternId,IID_IUIAutomationInvokePattern);
        if(!invocation || !button_safe(prior_button.get(),prior_button_rect,prior_button_name.get()) || !identity() || composer_gui_focus(c)!=focus || !no_modal() || !typed_input_idle())
            return report("predispatch_changed","search_button_unverified");
        if(invocation->Invoke()!=S_OK) return report("dispatch_unconfirmed","invoke_transport");
        if(!identity() || !composer_gui_focus(c)) return report("dispatch_unconfirmed","post_identity");
        return typed_control_reply("search_button_invoked");
    }
    if(method==Method::button_point) {
        GUITHREADINFO gui{};
        if(const char *problem=button_problem(prior_button.get(),prior_button_rect,prior_button_name.get()))
            return report("predispatch_changed",problem);
        if(!identity() || composer_gui_focus(c,&gui)!=focus ||
           (prior_independent_point && gui.hwndActive!=c.hwnd) || gui.hwndCaret || gui.hwndCapture || gui.hwndMenuOwner || gui.hwndMoveSize ||
           !no_modal() || !typed_input_idle() || !point_safe(prior_button.get(),prior_button_rect,true))
            return report("predispatch_changed","button_pointer");
        const RECT &r=prior_button_rect;
        const POINT point{r.left+(r.right-r.left)/2,r.top+(r.bottom-r.top)/2};
        POINT cursor{};
        if(!GetCursorPos(&cursor) || cursor.x!=point.x || cursor.y!=point.y ||
           !room_owns_hwnd(c,WindowFromPoint(point)) || !no_modal() || !typed_input_idle())
            return report("predispatch_changed","button_pointer");
        INPUT click[2]{};
        click[0].type=click[1].type=INPUT_MOUSE;
        click[0].mi.dwFlags=MOUSEEVENTF_LEFTDOWN; click[1].mi.dwFlags=MOUSEEVENTF_LEFTUP;
        const UINT delivered=SendInput(ARRAYSIZE(click),click,sizeof(INPUT));
        if(delivered==1) SendInput(1,&click[1],sizeof(INPUT));
        if(delivered!=ARRAYSIZE(click)) return report("dispatch_unconfirmed","button_point_transport");
        if(!identity() || !composer_gui_focus(c)) return report("dispatch_unconfirmed","post_identity");
        return typed_control_reply("search_button_clicked");
    }
    INPUT events[]={search_key(VK_CONTROL),search_key('F'),search_key('F',0,KEYEVENTF_KEYUP),search_key(VK_CONTROL,0,KEYEVENTF_KEYUP)};
    const UINT delivered=SendInput(ARRAYSIZE(events),events,sizeof(INPUT));
    // Any partial sequence is uncertain, never retry Ctrl+F. Only release
    // keys which the partial sequence might have left held down.
    if(delivered==1 || delivered==3) SendInput(1,&events[3],sizeof(INPUT));
    else if(delivered==2) SendInput(2,&events[2],sizeof(INPUT));
    if(delivered!=ARRAYSIZE(events)) return report("dispatch_unconfirmed","key_transport");
    if(!identity() || !composer_gui_focus(c)) return report("dispatch_unconfirmed","post_identity");
    return typed_control_reply(prior_root_accelerator?"shortcut_sent:root_accelerator_verified":
        method==Method::root_shortcut?"shortcut_sent:root_focus_verified":"shortcut_sent");
}

// The same candidate classification used for the snapshot is rerun on the
// current window. This access-key path uses UIA only; no pointer, arbitrary
// key, editor submit, or room activation is issued on unsupported controls.
static int diagnostic_uia_action(const Client &c,const wchar_t *encoded) {
    const auto reply=[](const char *receipt) { std::puts(receipt); return 0; };
    RECT expect{}; int raw_kind=0; wchar_t trailing=0;
    if(!encoded || wcslen(encoded)>72 ||
       swscanf(encoded,L"%ld,%ld,%ld,%ld,%d%lc",&expect.left,&expect.top,&expect.right,
               &expect.bottom,&raw_kind,&trailing)!=5 ||
       raw_kind<SearchButton || raw_kind>ListRow || IsRectEmpty(&expect)) return reply("invalid_target");
    auto tree=all_controls(c);
    const char *proof=nullptr;
    if(!tree || !(named_signed_in_rail(c,tree.get()) || chat_view(c,&proof)))
        return reply("main_scope_unverified");
    const auto lists=diagnostic_lists(c,tree.get());
    Ptr<IUIAutomationElement> chosen;
    const auto matches=[&](IUIAutomationElement *e) {
        RECT r{}; CONTROLTYPEID type=0;
        if(!e || FAILED(e->get_CurrentBoundingRectangle(&r)) || !EqualRect(&r,&expect) ||
           FAILED(e->get_CurrentControlType(&type))) return false;
        const auto label=raw_kind==SearchEdit?String{}:accessible_name(e);
        return diagnostic_target(c,e,r,type,diagnostic_list_row(c,r,type,lists),label.get())==raw_kind;
    };
    for(int i=0;i<count(tree.get());++i) {
        auto e=at(tree.get(),i);
        if(!matches(e.get())) continue;
        if(chosen) return reply("ambiguous_target");
        chosen=std::move(e);
    }
    if(!chosen || !matches(chosen.get()) || !c.guard()) return reply("target_unverified");
    if(raw_kind==SearchButton) {
        auto invoke_pattern=pattern<IUIAutomationInvokePattern>(chosen.get(),UIA_InvokePatternId,IID_IUIAutomationInvokePattern);
        if(!invoke_pattern) return reply("invoke_unavailable");
        if(!matches(chosen.get())) return reply("target_unverified");
        return reply(SUCCEEDED(invoke_pattern->Invoke())?"accessibility_activated":"act_unconfirmed");
    }
    if(raw_kind==ListRow) {
        auto selector=pattern<IUIAutomationSelectionItemPattern>(chosen.get(),UIA_SelectionItemPatternId,IID_IUIAutomationSelectionItemPattern);
        if(!selector) return reply("selection_unavailable");
        if(!matches(chosen.get())) return reply("target_unverified");
        if(FAILED(selector->Select())) return reply("act_unconfirmed");
        return reply(explicit_bool(chosen.get(),UIA_SelectionItemIsSelectedPropertyId)==1
                     ?"selection_verified":"act_unconfirmed");
    }
    if(!matches(chosen.get())) return reply("target_unverified");
    if(FAILED(chosen->SetFocus())) return reply("focus_unavailable");
    return reply(focus_is(chosen.get()) && matches(chosen.get())?"focus_verified":"act_unconfirmed");
}

static int search_value_no_write(const char *reason) {
    std::printf("search_value_prekey %s\n",reason);
    return 0;
}

// Use text messages only on an independently proven, focused Unicode Edit
// child. On a custom/popup/root HWND WM_SETTEXT could change a title, so
// neither a rectangle nor a matching app process is sufficient by itself.
static int set_standard_search_edit(const Client &c,IUIAutomationElement *edit,HWND focus,
                                    const RECT &expected,const wchar_t *query) {
    if(!focus || focus==c.hwnd || !IsWindowUnicode(focus))
        return search_value_no_write("value_pattern_native_edit_class_unverified");
    wchar_t klass[24]{};
    const auto standard=[&] {
        return GetClassNameW(focus,klass,ARRAYSIZE(klass)) &&
               !_wcsicmp(klass,L"Edit");
    };
    if(!standard()) return search_value_no_write("value_pattern_native_edit_class_unverified");
    const auto owned=[&] {
        RECT rect{};
        return win32_owned_search_hit(c,focus,expected) && !composer_hit(c,edit,expected) &&
               standard() && IsWindowUnicode(focus) && GetWindowRect(focus,&rect) &&
               EqualRect(&rect,&expected) && c.guard();
    };
    const auto writable=[&] {
        const LONG_PTR style=GetWindowLongPtrW(focus,GWL_STYLE);
        return (style&WS_CHILD) && !(style&(WS_DISABLED|ES_READONLY|ES_PASSWORD|ES_MULTILINE)) &&
               native_composer_control_safe(focus);
    };
    if(!owned()) return search_value_no_write("value_pattern_native_edit_owner_unverified");
    if(!writable()) return search_value_no_write("value_pattern_native_edit_style_unverified");
    const UINT flags=SMTO_ABORTIFHUNG|SMTO_BLOCK|SMTO_ERRORONEXIT;
    const auto read=[&](bool &exact) {
        wchar_t buffer[241]{};
        DWORD_PTR length=0,copied=0;
        const bool copied_ok=owned() && writable() &&
            SendMessageTimeoutW(focus,WM_GETTEXTLENGTH,0,0,flags,150,&length) &&
            length<ARRAYSIZE(buffer) &&
            SendMessageTimeoutW(focus,WM_GETTEXT,ARRAYSIZE(buffer),
                reinterpret_cast<LPARAM>(buffer),flags,150,&copied);
        buffer[ARRAYSIZE(buffer)-1]=0;
        const bool ok=copied_ok && length==copied && copied==wcslen(buffer) && owned() && writable();
        exact=ok && !wcscmp(buffer,query);
        SecureZeroMemory(buffer,sizeof(buffer));
        return ok;
    };
    bool already=false;
    if(!read(already)) return search_value_no_write("value_pattern_native_edit_read_unavailable");
    if(already) return search_value_no_write("value_pattern_already_exact");
    if(!owned()) return search_value_no_write("value_pattern_native_edit_owner_unverified");
    if(!writable()) return search_value_no_write("value_pattern_native_edit_style_unverified");
    DWORD_PTR receipt=0;
    const bool called=SendMessageTimeoutW(focus,WM_SETTEXT,0,
                        reinterpret_cast<LPARAM>(query),flags,400,&receipt);
    if(called && receipt==TRUE) {
        bool exact=false;
        if(read(exact) && exact) {
            puts("search_input_exact native_standard_edit 50004");
            return 0;
        }
    }
    // Do not retry or fall back: the window may have processed WM_SETTEXT.
    puts("search_input_unconfirmed native_standard_edit 50004");
    return 0;
}

// Staged QA writes a virtual-Pane search only through the proven
// Edit's SetValue/standard Win32 Edit, not global Unicode keys.
// A returned prekey receipt means SetValue was never called. Anything
// after calling it is terminal regardless of HRESULT or delayed painting.
static int set_verified_search_value(const Client &c,IUIAutomationElement *edit,HWND focus,
                                     const RECT &rect,const wchar_t *query) {
    const auto no_write=[](const char *reason) {
        std::printf("search_value_prekey %s\n",reason);
        return 0;
    };
    const auto owned=[&] {
        return win32_owned_search_hit(c,focus,rect) && !composer_hit(c,edit,rect);
    };
    if(!owned()) return no_write("value_pattern_owner_unverified");
    if(explicit_bool(edit,UIA_IsEnabledPropertyId)!=1 ||
       explicit_bool(edit,UIA_IsPasswordPropertyId)!=0)
        return no_write("value_pattern_edit_not_confirmed");
    auto value=pattern<IUIAutomationValuePattern>(edit,UIA_ValuePatternId,IID_IUIAutomationValuePattern);
    if(!value) return set_standard_search_edit(c,edit,focus,rect,query);
    BOOL read_only=TRUE;
    if(FAILED(value->get_CurrentIsReadOnly(&read_only)) || read_only)
        return no_write("value_pattern_writability_unverified");
    BSTR raw=nullptr;
    const HRESULT read=value->get_CurrentValue(&raw);
    String previous(raw);
    if(FAILED(read) || !previous) return no_write("value_pattern_read_unavailable");
    if(same(previous.get(),query)) return no_write("value_pattern_already_exact");
    String requested(SysAllocString(query));
    if(!requested || !owned()) return no_write("value_pattern_owner_unverified");
    if(SUCCEEDED(value->SetValue(requested.get()))) {
        for(int i=0;i<5;++i) {
            if(!owned()) break;
            BSTR current=nullptr;
            const HRESULT checked=value->get_CurrentValue(&current);
            String actual(current);
            if(SUCCEEDED(checked) && same(actual.get(),query) && owned()) {
                puts("search_input_exact uia_value_pattern 50004");
                return 0;
            }
            Sleep(45);
        }
    }
    puts("search_input_unconfirmed uia_value_pattern 50004");
    return 0;
}

// Compare only the unique search Edit in the exact active Chats root.
// These are read-only values, not key permission. A lost caret/hit after
// dispatch or resize may remove Win32/MSAA evidence but does not invalidate
// an independently scoped UIA Value. Never return the private value itself.
static int read_search_value(const Client &c,const wchar_t *query,const wchar_t *encoded) {
    RECT rect{}; wchar_t extra=0;
    if(!valid_search_query(query) || !encoded || wcslen(encoded)>63 ||
       swscanf(encoded,L"%ld,%ld,%ld,%ld%lc",&rect.left,&rect.top,&rect.right,&rect.bottom,&extra)!=4)
        return 91;
    const LONG width=c.bounds.right-c.bounds.left;
    const auto slot=[&](const RECT &r) {
        const LONG y=r.top-c.bounds.top;
        return r.left>=c.bounds.left+chat_rail(width) && r.right<=c.bounds.right &&
               r.bottom<=c.bounds.bottom && y>=58 && y<=125 && r.bottom-r.top>=12 &&
               r.bottom-r.top<=48 && r.right-r.left>=(width/8<120?width/8:120);
    };
    if(!slot(rect)) return 91;
    if(!c.expected_xid || !c.guard()) return 32;
    const auto unavailable=[&](const char *reason) {
        if(!c.guard()) return 32;
        std::fprintf(stderr,"KAKAO_SEARCH_READ_SCOPE %s\n",reason);
        puts("search_value_read unavailable");
        return 0;
    };
    auto tree=all_controls(c);
    if(count(tree.get())<0) return unavailable("tree_unavailable");
    const auto scope=semantic_main_name_scope(c,tree.get());
    if(scope.verified() && scope.kind!=2) return 95;
    if(!scope.verified()) return unavailable("chat_scope_unavailable");
    Ptr<IUIAutomationElement> edit;
    int candidates=0;
    for(int i=0;i<count(tree.get());++i) {
        auto item=at(tree.get(),i);
        RECT bounds{}; CONTROLTYPEID role=0;
        if(!item || FAILED(item->get_CurrentControlType(&role)) || role!=UIA_EditControlTypeId ||
           FAILED(item->get_CurrentBoundingRectangle(&bounds)) || !slot(bounds)) continue;
        ++candidates;
        if(EqualRect(&bounds,&rect)) edit=std::move(item);
    }
    if(candidates>1) return 94;
    if(!edit) return unavailable("search_edit_unavailable");
    const int password=explicit_bool(edit.get(),UIA_IsPasswordPropertyId);
    if(password==1) return 95;
    if(password!=0) return unavailable("password_state_unavailable");
    if(explicit_bool(edit.get(),UIA_IsOffscreenPropertyId)==1) return unavailable("edit_offscreen");
    // Read permission is not write permission; UIA ValueIsReadOnly and
    // keyboard enabled/focusability need not be available or writable.
    if(!scoped_diagnostic_name_member(c,edit.get(),rect)) return 95;
    UIA_HWND concrete=nullptr;
    HWND native_edit=nullptr;
    if(SUCCEEDED(edit->get_CurrentNativeWindowHandle(&concrete)) && concrete) {
        native_edit=reinterpret_cast<HWND>(concrete);
        if(!room_owns_hwnd(c,native_edit)) return 95;
    }
    const auto same_scoped_edit=[&] {
        RECT fresh{}; CONTROLTYPEID role=0;
        return c.guard() && SUCCEEDED(edit->get_CurrentBoundingRectangle(&fresh)) &&
            EqualRect(&fresh,&rect) && SUCCEEDED(edit->get_CurrentControlType(&role)) &&
            role==UIA_EditControlTypeId && explicit_bool(edit.get(),UIA_IsPasswordPropertyId)==0 &&
            scoped_diagnostic_name_member(c,edit.get(),rect);
    };
    if(!same_scoped_edit()) return unavailable("edit_changed");

    unsigned matched=0,mismatched=0;
    const auto witness=[&](BSTR value,unsigned channel) {
        if(value) (same(value,query)?matched:mismatched)|=channel;
    };
    const auto ui=accessible_value(edit.get());
    if(!same_scoped_edit()) return unavailable("edit_changed");
    witness(ui.get(),1);
    // MSAA's own native hit + role + location checks remain intact. A
    // concealed/unfocused Edit simply has fewer independent observations.
    const auto msaa=msaa_read_at(c,rect,false);
    witness(msaa.get(),2);
    const HWND focus=composer_gui_focus(c);
    bool owned_focus=win32_owned_search_hit(c,focus,rect);
    if(owned_focus && native_edit && native_edit!=focus && !IsChild(native_edit,focus)) owned_focus=false;
    if(owned_focus) {
        BSTR msaa_focused=nullptr;
        focused_by_msaa(c,focus,rect,&msaa_focused);
        const String focused_value(msaa_focused);
        if(win32_owned_search_hit(c,focus,rect)) witness(focused_value.get(),2);
    }

    // WM_GETTEXT on arbitrary Qt/root wrappers would read the wrong field.
    // Only a real owned Unicode Edit at this exact rect can corroborate.
    const HWND handle=native_edit?native_edit:(owned_focus?focus:nullptr);
    auto exact_win32_edit=[&] {
        if(!handle || handle==c.hwnd || !room_owns_hwnd(c,handle) ||
           !IsWindowUnicode(handle) || !IsWindowVisible(handle) || !IsWindowEnabled(handle) ||
           (!native_edit && !win32_owned_search_hit(c,focus,rect))) return false;
        wchar_t cls[24]{}; RECT win_rect{};
        const LONG_PTR style=GetWindowLongPtrW(handle,GWL_STYLE);
        return GetClassNameW(handle,cls,ARRAYSIZE(cls)) && !_wcsicmp(cls,L"Edit") &&
               (style&WS_CHILD) && !(style&(WS_DISABLED|ES_PASSWORD|ES_MULTILINE)) &&
               GetWindowRect(handle,&win_rect) && EqualRect(&win_rect,&rect) && c.guard();
    };
    if(exact_win32_edit()) {
        const UINT flags=SMTO_ABORTIFHUNG|SMTO_BLOCK|SMTO_ERRORONEXIT;
        DWORD_PTR length=0,copied=0;
        wchar_t text[241]{};
        if(SendMessageTimeoutW(handle,WM_GETTEXTLENGTH,0,0,flags,150,&length) &&
           length<ARRAYSIZE(text) &&
           SendMessageTimeoutW(handle,WM_GETTEXT,ARRAYSIZE(text),reinterpret_cast<LPARAM>(text),flags,150,&copied) &&
           copied==length && copied==wcslen(text) && exact_win32_edit()) {
            if(!wcscmp(text,query)) matched|=4;
            else mismatched|=4;
        }
        SecureZeroMemory(text,sizeof(text));
    }
    if(!c.guard()) return 32;
    if(!same_scoped_edit() || !same_semantic_main_scope(scope,semantic_main_name_scope(c,tree.get())))
        return unavailable("scope_changed");
    std::fprintf(stderr,"KAKAO_SEARCH_READ_SCOPE matched=%u mismatched=%u focused=%d\n",matched,mismatched,int(owned_focus));
    if(matched && mismatched) puts("search_value_read conflict");
    else if(mismatched) puts("search_value_read mismatch");
    else if(matched) puts((matched&1)?"search_value_read uia":(matched&2)?"search_value_read msaa":"search_value_read win32");
    else puts("search_value_read unavailable");
    return 0;
}

// Fixed diagnostics visible even if a Wine clipboard call never returns.
// Never print clipboard bytes, query text, a HWND, or a provider value.
static bool search_clip_quiet=false;
static void search_clip_step(const char *stage) {
    if(search_clip_quiet) return;
    std::printf("search_clip_step %s\n",stage);
    std::fflush(stdout);
}

// A non-activating clipboard owner inside Wine; no reuse of X11 xclip data.
// Eager CF_UNICODETEXT and exact readback; never read or restore a previous
// clipboard value, and never clear a newer owner on cleanup.
class SearchClipboard {
    HWND window_=CreateWindowExW(0,L"STATIC",L"",0,0,0,0,0,HWND_MESSAGE,
                                 nullptr,GetModuleHandleW(nullptr),nullptr);
    DWORD sequence_=0;
    bool owns_=false;
public:
    SearchClipboard()=default;
    SearchClipboard(const SearchClipboard &)=delete;
    SearchClipboard &operator=(const SearchClipboard &)=delete;
    ~SearchClipboard() {
        if(!window_) return;
        search_clip_step("cleanup_open");
        if(owns_ && OpenClipboard(window_)) {
            if(GetClipboardOwner()==window_ && GetClipboardSequenceNumber()==sequence_) {
                search_clip_step("cleanup_empty");
                EmptyClipboard();
            }
            search_clip_step("cleanup_close");
            CloseClipboard();
        }
        search_clip_step("destroy_owner");
        DestroyWindow(window_);
    }
    bool publish(const wchar_t *text) {
        const SIZE_T bytes=(wcslen(text)+1)*sizeof(wchar_t);
        HGLOBAL value=GlobalAlloc(GMEM_MOVEABLE,bytes);
        if(!value) return false;
        auto *out=static_cast<wchar_t *>(GlobalLock(value));
        if(!out) { GlobalFree(value); return false; }
        std::memcpy(out,text,bytes);
        GlobalUnlock(value);
        search_clip_step("publish_open");
        if(!window_ || !OpenClipboard(window_)) { GlobalFree(value); return false; }
        search_clip_step("publish_empty");
        const bool empty=EmptyClipboard();
        search_clip_step("publish_unicode");
        const bool accepted=empty && SetClipboardData(CF_UNICODETEXT,value);
        if(!accepted) GlobalFree(value);
        search_clip_step("publish_close");
        const bool closed=CloseClipboard();
        if(accepted) {
            owns_=true;
            search_clip_step("publish_sequence");
            sequence_=GetClipboardSequenceNumber();
        }
        return accepted && closed;
    }
    bool exact(const wchar_t *text) const {
        search_clip_step("verify_open");
        if(!owns_ || !OpenClipboard(window_)) return false;
        const auto owned=[&] {
            return GetClipboardOwner()==window_ && GetClipboardSequenceNumber()==sequence_;
        };
        bool equal=false;
        search_clip_step("verify_owner");
        if(owned()) {
            search_clip_step("verify_unicode");
            HGLOBAL value=GetClipboardData(CF_UNICODETEXT);
            const SIZE_T bytes=(wcslen(text)+1)*sizeof(wchar_t);
            if(value && GlobalSize(value)>=bytes) {
                const auto *read=static_cast<const wchar_t *>(GlobalLock(value));
                if(read) {
                    equal=std::memcmp(read,text,bytes)==0 && owned();
                    GlobalUnlock(value);
                }
            }
        }
        search_clip_step("verify_close");
        return CloseClipboard() && equal;
    }
    bool owns() const {
        return owns_ && GetClipboardOwner()==window_ && GetClipboardSequenceNumber()==sequence_;
    }
};

struct SearchKeyAnchor {
    HWND focus=nullptr,caret_window=nullptr,hit=nullptr;
    RECT focus_bounds{},caret_bounds{},hit_bounds{},caret{};
};

// Bounded Win32-only proof. The caret and center hit must still resolve to
// one exact safe Search Edit owner, not a popup/another Kakao control.
static bool search_key_anchor(const Client &c,HWND focus,const RECT &rect,SearchKeyAnchor &out) {
    GUITHREADINFO info{},final{};
    if(composer_gui_focus(c,&info)!=focus || !room_owns_hwnd(c,info.hwndCaret) ||
       (info.hwndCaret!=focus && !IsChild(focus,info.hwndCaret)) ||
       !native_composer_control_safe(info.hwndCaret)) return false;
    const LONG w=info.rcCaret.right-info.rcCaret.left,h=info.rcCaret.bottom-info.rcCaret.top;
    if(w<0 || w>3 || h<6 || h>32) return false;
    POINT origin{info.rcCaret.left,info.rcCaret.top};
    if(!ClientToScreen(info.hwndCaret,&origin)) return false;
    const RECT caret{origin.x,origin.y,origin.x+(w?w:1),origin.y+h};
    if(caret.left<rect.left || caret.top<rect.top || caret.right>rect.right || caret.bottom>rect.bottom)
        return false;
    POINT center{rect.left+(rect.right-rect.left)/2,rect.top+(rect.bottom-rect.top)/2};
    HWND hit=WindowFromPoint(center);
    if(!room_owns_hwnd(c,hit) || !native_composer_control_safe(hit) ||
       WindowFromPoint(POINT{caret.left,caret.top+h/2})!=hit ||
       (hit!=focus && !IsChild(hit,focus) && !IsChild(focus,hit))) return false;
    out.focus=focus;
    out.caret_window=info.hwndCaret;
    out.hit=hit;
    out.caret=caret;
    if(!GetWindowRect(focus,&out.focus_bounds)) return false;
    if(info.hwndCaret==focus) out.caret_bounds=out.focus_bounds;
    else if(!GetWindowRect(info.hwndCaret,&out.caret_bounds)) return false;
    if(hit==focus) out.hit_bounds=out.focus_bounds;
    else if(hit==info.hwndCaret) out.hit_bounds=out.caret_bounds;
    else if(!GetWindowRect(hit,&out.hit_bounds)) return false;
    return composer_gui_focus(c,&final)==focus && final.hwndCaret==info.hwndCaret &&
           EqualRect(&final.rcCaret,&info.rcCaret) && c.guard();
}

static bool same_search_anchor(const SearchKeyAnchor &before,const SearchKeyAnchor &after,bool selected) {
    return before.focus==after.focus && before.caret_window==after.caret_window && before.hit==after.hit &&
           EqualRect(&before.focus_bounds,&after.focus_bounds) && EqualRect(&before.caret_bounds,&after.caret_bounds) &&
           EqualRect(&before.hit_bounds,&after.hit_bounds) &&
           (selected ? (before.caret.top==after.caret.top && before.caret.bottom==after.caret.bottom) :
                       EqualRect(&before.caret,&after.caret));
}

static int search_clipboard_result(const char *phase,const char *reason) {
    std::printf("search_clipboard %s %s\n",phase,reason);
    std::fflush(stdout);  // cleanup is also a possible point of blockage
    return 0;
}

// No UIA provider/element is queried in this function. Wine can block in
// a synchronous COM call while the helper holds its clipboard lease, even
// on the already-proven Edit's BoundingRectangle. The separate preflight
// supplies the exact UIA rectangle and native owner/caret anchor.
static int paste_native_clipboard_lease(const Client &c,HWND focus,const RECT &rect,
                                       const SearchKeyAnchor &anchor,const wchar_t *query) {
    search_clip_step("create_owner");
    SearchClipboard clipboard;
    if(!clipboard.publish(query)) return search_clipboard_result("prekey","clipboard_publish_failed");
    if(!clipboard.exact(query)) return search_clipboard_result("prekey","clipboard_payload_unverified");

    const auto guard=[&](bool selected) {
        // Recheck only the foreground and exact Win32 anchor. HWND/caret/hit
        // and their rectangles must remain identical; Select-All can move
        // the caret horizontally *inside* this same one-line Edit.
        search_clip_step(selected?"guard_paste_foreground":"guard_select_foreground");
        if(!c.guard()) return false;
        search_clip_step(selected?"guard_paste_clipboard_owner":"guard_select_clipboard_owner");
        if(!clipboard.owns()) return false;
        search_clip_step(selected?"guard_paste_win32_focus_hit":"guard_select_win32_focus_hit");
        SearchKeyAnchor current{};
        if(!search_key_anchor(c,focus,rect,current) || !same_search_anchor(anchor,current,selected)) return false;
        search_clip_step(selected?"guard_paste_modifier":"guard_select_modifier");
        if(!physical_modifiers_idle() || !c.guard()) return false;
        search_clip_step(selected?"guard_paste_clipboard_owner_final":"guard_select_clipboard_owner_final");
        return clipboard.owns();
    };
    const auto chord=[&](WORD key) {
        INPUT keys[]={search_key(VK_CONTROL),search_key(key),
                      search_key(key,0,KEYEVENTF_KEYUP),search_key(VK_CONTROL,0,KEYEVENTF_KEYUP)};
        const UINT n=SendInput(ARRAYSIZE(keys),keys,sizeof(INPUT));
        if(n && n!=ARRAYSIZE(keys) && c.guard()) {
            // Release only modifier state introduced by this bounded chord.
            INPUT release=search_key(VK_CONTROL,0,KEYEVENTF_KEYUP);
            SendInput(1,&release,sizeof(INPUT));
        }
        return n==ARRAYSIZE(keys);
    };
    if(!guard(false)) return search_clipboard_result("prekey","focus_or_lease_changed");
    search_clip_step("dispatch_select");
    if(!chord('A')) return search_clipboard_result("attempted","selection_unconfirmed");
    Sleep(60);
    search_clip_step("verify_after_select");
    if(!clipboard.exact(query)) return search_clipboard_result("attempted","clipboard_payload_unverified_after_select");
    if(!guard(true)) return search_clipboard_result("attempted","focus_or_lease_changed_after_select");
    search_clip_step("dispatch_paste");
    if(!chord('V')) return search_clipboard_result("attempted","paste_unconfirmed");
    // Let Qt consume the owned selection before cleanup. Successful delivery
    // of the key stream does not prove the Edit accepted the clipboard text.
    Sleep(500);
    search_clip_step("focus_after_paste");
    if(!win32_owned_search_hit(c,focus,rect)) return search_clipboard_result("attempted","focus_changed_after_paste");
    return search_clipboard_result("attempted","paste_sent");
}

static int paste_verified_search_native(const Client &c,IUIAutomationElement *edit,HWND focus,
                                        const RECT &rect,const wchar_t *query) {
    search_clip_step("preflight_foreground");
    if(!c.guard()) return search_clipboard_result("prekey","focus_unverified");
    search_clip_step("preflight_uia_composer_hit");
    if(composer_hit(c,edit,rect)) return search_clipboard_result("prekey","focus_unverified");
    search_clip_step("preflight_enabled");
    if(explicit_bool(edit,UIA_IsEnabledPropertyId)!=1) return search_clipboard_result("prekey","focus_unverified");
    search_clip_step("preflight_readonly");
    if(explicit_bool(edit,UIA_ValueIsReadOnlyPropertyId)==1) return search_clipboard_result("prekey","focus_unverified");
    search_clip_step("preflight_password");
    if(explicit_bool(edit,UIA_IsPasswordPropertyId)!=0) return search_clipboard_result("prekey","focus_unverified");
    SearchKeyAnchor anchor{};
    search_clip_step("preflight_win32_focus_hit");
    if(!search_key_anchor(c,focus,rect,anchor)) return search_clipboard_result("prekey","focus_unverified");
    search_clip_step("preflight_modifier");
    if(!physical_modifiers_idle()) return search_clipboard_result("prekey","focus_unverified");
    const int result=paste_native_clipboard_lease(c,focus,rect,anchor,query);
    search_clip_step("lease_released"); // Destructor has run before any COM resumes.
    return result;
}

static int move_search_focus(const Client &c,IUIAutomationElement *edit,HWND focus,const RECT &rect) {
    if(!c.guard() || !win32_owned_search_hit(c,focus,rect) || composer_hit(c,edit,rect) ||
       explicit_bool(edit,UIA_IsEnabledPropertyId)!=1 ||
       explicit_bool(edit,UIA_IsPasswordPropertyId)!=0 || !physical_modifiers_idle()) {
        puts("search_motion prekey focus_unverified");
        return 0;
    }
    INPUT tab[]={search_key(VK_TAB),search_key(VK_TAB,0,KEYEVENTF_KEYUP)};
    if(SendInput(ARRAYSIZE(tab),tab,sizeof(INPUT))!=ARRAYSIZE(tab)) {
        puts("search_motion attempted key_unconfirmed");
        return 0;
    }
    // Only one Tab; no key, click, restoration or input if it didn't
    // positively move to another control within this exact native client.
    for(int i=0;i<5;++i) {
        Sleep(50);
        if(!c.guard()) {
            puts("search_motion attempted window_changed");
            return 0;
        }
        HWND current=composer_gui_focus(c);
        if(current && current!=focus && room_owns_hwnd(c,current) && c.guard()) {
            puts("search_motion verified win32_focus_moved");
            return 0;
        }
        if(!current) continue;
        IUIAutomationElement *raw=nullptr;
        if(FAILED(c.uia->GetFocusedElement(&raw)) || !raw) continue;
        Ptr<IUIAutomationElement> moved(raw);
        RECT destination{},overlap{};
        CONTROLTYPEID type=0;
        if(FAILED(moved->get_CurrentControlType(&type)) ||
           (type!=UIA_ButtonControlTypeId && type!=UIA_ListItemControlTypeId &&
            type!=UIA_MenuItemControlTypeId && type!=UIA_EditControlTypeId &&
            type!=UIA_TabItemControlTypeId && type!=UIA_HyperlinkControlTypeId) ||
           FAILED(moved->get_CurrentBoundingRectangle(&destination)) ||
           IsRectEmpty(&destination) || IntersectRect(&overlap,&rect,&destination) ||
           destination.left<c.bounds.left || destination.top<c.bounds.top ||
           destination.right>c.bounds.right || destination.bottom>c.bounds.bottom ||
           !focus_is(moved.get()) || !c.owns(moved.get()) || !c.guard()) continue;
        puts("search_motion verified uia_focus_moved");
        return 0;
    }
    puts("search_motion attempted movement_unverified");
    return 0;
}

// Observe the same foreground main with no key, pointer, clipboard or
// room operation. Handles/PID are only internal identity witnesses; the
// viewer gets anonymous roles/relative rectangles and change flags.
static bool verified_public_search_edit(const Client &c,HWND focus,const RECT &rect) {
    auto tree=all_controls(c);
    Ptr<IUIAutomationElement> edit;
    for(int i=0;i<count(tree.get());++i) {
        auto item=at(tree.get(),i);
        RECT actual{};
        CONTROLTYPEID role=0;
        if(!item || FAILED(item->get_CurrentControlType(&role)) || role!=UIA_EditControlTypeId ||
           FAILED(item->get_CurrentBoundingRectangle(&actual)) || !EqualRect(&actual,&rect)) continue;
        if(edit) return false;
        edit=std::move(item);
    }
    if(!edit || composer_hit(c,edit.get(),rect) || explicit_bool(edit.get(),UIA_IsEnabledPropertyId)!=1 ||
       explicit_bool(edit.get(),UIA_IsPasswordPropertyId)!=0 ||
       explicit_bool(edit.get(),UIA_ValueIsReadOnlyPropertyId)==1) return false;
    UIA_HWND handle=nullptr;
    if(SUCCEEDED(edit->get_CurrentNativeWindowHandle(&handle)) && handle) {
        HWND target=reinterpret_cast<HWND>(handle);
        if(!room_owns_hwnd(c,target) || (target!=focus && !IsChild(target,focus))) return false;
    }
    return win32_owned_search_hit(c,focus,rect);
}

static int observe_search_focus(const Client &c,const wchar_t *encoded,bool require_verified_edit=false) {
    RECT wanted{};
    wchar_t extra=0;
    if(!encoded || wcslen(encoded)>63 ||
       swscanf(encoded,L"%ld,%ld,%ld,%ld%lc",&wanted.left,&wanted.top,&wanted.right,&wanted.bottom,&extra)!=4)
        return 91;
    const LONG width=c.bounds.right-c.bounds.left;
    const LONG y=wanted.top-c.bounds.top,h=wanted.bottom-wanted.top;
    if(wanted.left<c.bounds.left+chat_rail(width) || wanted.right>c.bounds.right ||
       wanted.bottom>c.bounds.bottom || y<58 || y>125 || h<12 || h>48 ||
       wanted.right-wanted.left<(width/8<120?width/8:120)) return 91;
    if(!c.guard()) return 32;
    const HWND focus=composer_gui_focus(c);
    RECT caret{};
    const bool has_caret=search_native_caret(c,caret);
    const bool search_focus=has_caret && win32_owned_search_hit(c,focus,wanted);
    // This mode permits only a diagnostic key in an existing search value.
    // Positively prove the unique enabled, non-password Edit before the
    // X11 client may dispatch anything. Never read a value in this probe.
    if(require_verified_edit && (!search_focus || !verified_public_search_edit(c,focus,wanted))) return 95;
    CONTROLTYPEID role=0;
    RECT bounds{};
    bool owned=false;
    IUIAutomationElement *raw=nullptr;
    if(SUCCEEDED(c.uia->GetFocusedElement(&raw)) && raw) {
        Ptr<IUIAutomationElement> active(raw);
        if(SUCCEEDED(active->get_CurrentControlType(&role)) &&
           SUCCEEDED(active->get_CurrentBoundingRectangle(&bounds))) {
            owned=focus_is(active.get()) && c.owns(active.get()) && !IsRectEmpty(&bounds) &&
                  bounds.left>=c.bounds.left && bounds.top>=c.bounds.top &&
                  bounds.right<=c.bounds.right && bounds.bottom<=c.bounds.bottom;
        } else {
            role=0; bounds={};
        }
    }
    if(!c.guard() || composer_gui_focus(c)!=focus ||
       (require_verified_edit && !win32_owned_search_hit(c,focus,wanted))) return 92;
    const auto relative=[&](RECT r,bool valid) {
        if(!valid) return RECT{};
        OffsetRect(&r,-c.bounds.left,-c.bounds.top);
        return r;
    };
    caret=relative(caret,has_caret);
    bounds=relative(bounds,role!=0);
    std::printf("{\"root\":%llu,\"pid\":%lu,\"focus\":%llu,\"caret\":[%ld,%ld,%ld,%ld],"
                "\"uia_role\":%d,\"uia_rect\":[%ld,%ld,%ld,%ld],\"uia_owned\":%d,"
                "\"search_focus\":%d,\"modifiers_idle\":%d}\n",
                static_cast<unsigned long long>(reinterpret_cast<uintptr_t>(c.hwnd)),c.pid,
                static_cast<unsigned long long>(reinterpret_cast<uintptr_t>(focus)),
                caret.left,caret.top,caret.right,caret.bottom,int(role),
                bounds.left,bounds.top,bounds.right,bounds.bottom,owned?1:0,search_focus?1:0,
                physical_modifiers_idle()?1:0);
    return 0;
}

enum class SearchWrite { Ordinary, Staged, NativeClipboard, Motion };

static int replace_search_query(const Client &c,const wchar_t *query,const wchar_t *encoded,
                                SearchWrite mode) {
    const bool staged=mode!=SearchWrite::Ordinary;
    const bool paste=mode==SearchWrite::NativeClipboard;
    const bool motion=mode==SearchWrite::Motion;
    if(paste) search_clip_step("initial_target");
    if(!c.guard() || !query || !valid_search_query(query)) return 90;
    RECT expected{};
    wchar_t trailing=0;
    if(!encoded || wcslen(encoded)>63 ||
       swscanf(encoded,L"%ld,%ld,%ld,%ld%lc",&expected.left,&expected.top,&expected.right,&expected.bottom,&trailing)!=4)
        return 91;
    const LONG width=c.bounds.right-c.bounds.left;
    if(expected.left<c.bounds.left+chat_rail(width) || expected.right>c.bounds.right ||
       expected.top<c.bounds.top+58 || expected.top>c.bounds.top+125 ||
       expected.bottom>c.bounds.bottom || expected.bottom-expected.top<12 ||
       expected.bottom-expected.top>48 || expected.right-expected.left<(width/8<120?width/8:120))
        return 91;
    HWND focus=composer_gui_focus(c);
    if(!exact_search_focus(c,focus,expected)) return 92;
    if(paste) search_clip_step("find_edit");
    auto tree=all_controls(c);
    const int n=count(tree.get());
    if(n<1) return 94;
    Ptr<IUIAutomationElement> selected;
    for(int i=0;i<n;++i) {
        auto item=at(tree.get(),i);
        RECT r{};
        CONTROLTYPEID role=0;
        if(!item || FAILED(item->get_CurrentControlType(&role)) || role!=UIA_EditControlTypeId ||
           FAILED(item->get_CurrentBoundingRectangle(&r)) || !EqualRect(&r,&expected)) continue;
        if(selected) return 94;
        selected=std::move(item);
    }
    if(!selected) return 94;
    if(paste) search_clip_step("verify_edit");
    if(!writable_composer(selected.get())) return 95;
    UIA_HWND owner_handle=nullptr;
    if(SUCCEEDED(selected->get_CurrentNativeWindowHandle(&owner_handle)) && owner_handle) {
        HWND edit_handle=reinterpret_cast<HWND>(owner_handle);
        if(!room_owns_hwnd(c,edit_handle) || !native_composer_control_safe(edit_handle) ||
           (edit_handle!=focus && !IsChild(edit_handle,focus))) return 95;
    }
    IUIAutomationElement *reported=nullptr;
    const char *method="win32_caret";
    int focus_role=0;
    if(paste) search_clip_step("verify_native_focus");
    if(SUCCEEDED(c.uia->GetFocusedElement(&reported)) && reported) {
        Ptr<IUIAutomationElement> active(reported);
        const char *rejection="unknown";
        method=search_focus_alias(c,selected.get(),active.get(),focus,expected,focus_role,rejection);
        if(!method) {
            // Only the observed virtual Pane geometry issue permits this
            // exact-target alternative. A distinct Edit or contrary HWND
            // never reaches ValuePattern and does not redirect the action.
            if(staged && focus_role==UIA_PaneControlTypeId &&
               !std::strcmp(rejection,"virtual_pane_rect_mismatch")) {
                if(!physical_modifiers_idle()) return 96;
                if(paste) return paste_verified_search_native(c,selected.get(),focus,expected,query);
                if(motion) return move_search_focus(c,selected.get(),focus,expected);
                return set_verified_search_value(c,selected.get(),focus,expected,query);
            }
            // Fixed reasons and role ID only; no user labels/values. This
            // literal receipt positively guarantees no key was attempted.
            std::printf("search_prekey_focus %d %s\n",focus_role,rejection);
            return 0;
        }
    }
    const bool needs_owned_hit=!std::strcmp(method,"uia_owned_virtual_pane");
    if(motion) return move_search_focus(c,selected.get(),focus,expected);
    if(staged && needs_owned_hit) {
        // Qt can expose an authentic search caret through a virtual Pane yet
        // silently discard VK_PACKET. A focus proof isn't a Unicode transport
        // proof. Return before selection/SendInput when no targeted writer exists.
        if(!physical_modifiers_idle()) return 96;
        if(paste) return paste_verified_search_native(c,selected.get(),focus,expected,query);
        return set_verified_search_value(c,selected.get(),focus,expected,query);
    }
    // The separate staged clipboard command never degrades to Unicode keys
    // if its independently checked native focus role has changed.
    if(paste) {
        puts("search_clipboard prekey provider_changed");
        return 0;
    }
    const auto still_focused=[&]() {
        return needs_owned_hit?win32_owned_search_hit(c,focus,expected):
            exact_search_focus(c,focus,expected);
    };
    // Never manufacture key-up for a modifier the operator already held.
    if(!still_focused() || !physical_modifiers_idle()) return 96;
    INPUT select_all[]={
        search_key(VK_CONTROL),search_key('A'),search_key('A',0,KEYEVENTF_KEYUP),
        search_key(VK_CONTROL,0,KEYEVENTF_KEYUP)
    };
    const UINT selection=SendInput(ARRAYSIZE(select_all),select_all,sizeof(INPUT));
    if(selection!=ARRAYSIZE(select_all)) {
        // If only our Ctrl-down was accepted, attempt release on the same
        // foreground Kakao client. Do not repeat the selection/write action.
        if(selection>0 && c.guard()) {
            INPUT release=search_key(VK_CONTROL,0,KEYEVENTF_KEYUP);
            SendInput(1,&release,sizeof(INPUT));
        }
        return 97;
    }
    Sleep(55);
    for(size_t i=0;query[i];++i) {
        if(!still_focused() || !physical_modifiers_idle()) return 98;
        // Keep surrogate halves in one bounded send; Qt translates VK_PACKET
        // to characters. Do not use Return, physical typing, or a clipboard.
        INPUT input[4]{};
        const WORD first=WORD(query[i]);
        input[0]=search_key(0,first,KEYEVENTF_UNICODE);
        input[1]=search_key(0,first,KEYEVENTF_UNICODE|KEYEVENTF_KEYUP);
        UINT events=2;
        if(first>=0xd800 && first<=0xdbff) {
            const WORD second=WORD(query[++i]);
            input[2]=search_key(0,second,KEYEVENTF_UNICODE);
            input[3]=search_key(0,second,KEYEVENTF_UNICODE|KEYEVENTF_KEYUP);
            events=4;
        }
        if(SendInput(events,input,sizeof(INPUT))!=events) return 99;
        Sleep(30);
    }
    Sleep(210);
    if(!still_focused()) return 98;
    auto reported_value=accessible_value(selected.get());
    if(!reported_value) reported_value=msaa_read_at(c,expected,false);
    if(!still_focused()) return 98;
    std::printf("%s %s %d\n",same(reported_value.get(),query)?"search_input_exact":"search_input_unconfirmed",
                method,focus_role);
    return 0;
}

// Walk the standard UIA Control View rooted at the verified chat window.
// Never export a Name, Value, or TextPattern string; only report sample hits.
struct ChatTreeNode {
    Ptr<IUIAutomationElement> element;
    int parent, depth;
};
static int inspect_chat_tree(const Client &c,bool flat) {
    Ptr<IUIAutomationTreeWalker> walk;
    if(!flat) {
        IUIAutomationTreeWalker *raw=nullptr;
        HRESULT status=c.uia->get_ControlViewWalker(&raw);
        walk.reset(raw);
        // Wine 11.8 leaves get_ControlViewWalker unimplemented. Creating a
        // walker from the same standard condition preserves real hierarchy.
        if(FAILED(status) || !walk) {
            IUIAutomationCondition *condition_raw=nullptr;
            status=c.uia->get_ControlViewCondition(&condition_raw);
            Ptr<IUIAutomationCondition> condition(condition_raw);
            if(FAILED(status) || !condition) return 38;
            raw=nullptr;
            status=c.uia->CreateTreeWalker(condition.get(),&raw);
            walk.reset(raw);
            if(FAILED(status) || !walk) return 38;
        }
    }
    c.root->AddRef();
    std::vector<ChatTreeNode> nodes;
    nodes.reserve(256);
    nodes.push_back({Ptr<IUIAutomationElement>(c.root.get()),-1,0});
    if(flat) {
        auto controls=all_controls(c);
        const int total=count(controls.get());
        if(total<=0) return 38;
        for(int i=0;i<total && nodes.size()<256;++i) {
            auto element=at(controls.get(),i);
            if(element) nodes.push_back({std::move(element),0,1});
        }
    }
    bool complete=!flat;
    int rows[256][11]{};
    const LONG width=c.bounds.right-c.bounds.left, height=c.bounds.bottom-c.bounds.top;
    auto markers=[](BSTR text) {
        return (text && wcsstr(text,L"테스트 성공!")?1:0) |
               (text && wcsstr(text,L"TEST")?2:0);
    };
    for(size_t i=0;i<nodes.size();++i) {
        if(!c.guard()) return 32;
        auto *element=nodes[i].element.get();
        auto &row=rows[i];
        row[0]=nodes[i].parent;
        RECT r{};
        CONTROLTYPEID type=0;
        element->get_CurrentControlType(&type);
        row[1]=type;
        if(SUCCEEDED(element->get_CurrentBoundingRectangle(&r))) {
            row[2]=r.left-c.bounds.left; row[3]=r.top-c.bounds.top;
            row[4]=r.right-r.left; row[5]=r.bottom-r.top;
        }
        // Wine can leave convenience visibility/ownership getters unimplemented.
        // For this metadata-only diagnostic, the already verified UIA subtree
        // plus an in-bounds hit in the same native window is sufficient. An
        // explicit offscreen result always wins; never loosen action guards.
        const bool in_bounds=row[2]>=0 && row[3]>=0 && row[4]>0 && row[5]>0 &&
            row[2]+row[4]<=width && row[3]+row[5]<=height;
        POINT point{r.left+(r.right-r.left)/2,r.top+(r.bottom-r.top)/2};
        row[6]=in_bounds && explicit_bool(element,UIA_IsOffscreenPropertyId)!=1 &&
            native_owned_point(c,point);
        if(i && row[6] && row[3]>=60 &&
           type!=UIA_EditControlTypeId && type!=UIA_ButtonControlTypeId) {
            auto name=accessible_name(element);
            row[7]=name&&SysStringLen(name.get())?1:0;
            row[10]=markers(name.get());
            auto text=pattern<IUIAutomationTextPattern>(element,UIA_TextPatternId,IID_IUIAutomationTextPattern);
            row[8]=text||explicit_bool(element,UIA_IsTextPatternAvailablePropertyId)==1;
            if(text) {
                IUIAutomationTextRange *range=nullptr;
                if(SUCCEEDED(text->get_DocumentRange(&range)) && range) {
                    Ptr<IUIAutomationTextRange> document(range);
                    BSTR value=nullptr;
                    HRESULT status=document->GetText(2048,&value);
                    String body(value);
                    if(SUCCEEDED(status) && body && SysStringLen(body.get())) {
                        row[9]=1;
                        row[10]|=markers(body.get())<<2;
                    }
                }
            }
        }
        if(flat) continue;
        IUIAutomationElement *child_raw=nullptr;
        if(FAILED(walk->GetFirstChildElement(element,&child_raw))) {complete=false; continue;}
        Ptr<IUIAutomationElement> child(child_raw);
        while(child) {
            if(nodes.size()>=256 || nodes[i].depth>=24) {complete=false;break;}
            IUIAutomationElement *sibling=nullptr;
            HRESULT status=walk->GetNextSiblingElement(child.get(),&sibling);
            nodes.push_back({std::move(child),static_cast<int>(i),nodes[i].depth+1});
            child.reset(sibling);
            if(FAILED(status)) {complete=false;break;}
        }
    }
    if(!c.guard()) return 32;
    std::printf("{\"bounds\":[%ld,%ld,%ld,%ld],\"complete\":%s,\"rows\":[",
        c.bounds.left,c.bounds.top,width,height,complete?"true":"false");
    for(size_t i=0;i<nodes.size();++i) {
        auto &r=rows[i];
        std::printf("%s[%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d]",i?",":"",
            r[0],r[1],r[2],r[3],r[4],r[5],r[6],r[7],r[8],r[9],r[10]);
    }
    std::printf("]}\n");
    return 0;
}

// Read-only bottom proof. Unsupported/defaulted UIA properties are never
// evidence that the history is at its newest position.
static bool explicit_double(IUIAutomationElement *e,PROPERTYID id,double &result) {
    VARIANT v; VariantInit(&v);
    const bool ok=SUCCEEDED(e->GetCurrentPropertyValueEx(id,TRUE,&v)) && V_VT(&v)==VT_R8;
    if(ok) result=V_R8(&v);
    VariantClear(&v);
    return ok;
}

static int probe_history_bottom(const Client &c,const wchar_t *encoded) {
    const auto report=[](const char *status) { std::printf("history_bottom %s\n",status); return 0; };
    RECT room{}, viewport{};
    long role=0, composer_top=0;
    wchar_t extra=0;
    if(!encoded || wcslen(encoded)>224 ||
       swscanf(encoded,L"%ld,%ld,%ld,%ld,%ld,%ld,%ld,%ld,%ld,%ld%lc",
          &room.left,&room.top,&room.right,&room.bottom,
          &viewport.left,&viewport.top,&viewport.right,&viewport.bottom,&role,&composer_top,&extra)!=10 ||
       !EqualRect(&c.bounds,&room) || !c.guard()) return report("scope_unverified");
    if(!wcscmp(c.title,L"카카오톡") || !_wcsicmp(c.title,L"KakaoTalk"))
        return report("scope_unverified");
    const LONG w=room.right-room.left,h=room.bottom-room.top;
    if((role!=UIA_ListControlTypeId && role!=UIA_DocumentControlTypeId) ||
       viewport.left<room.left || viewport.right>room.right ||
       viewport.top<room.top+40 || viewport.top>room.top+142 ||
       viewport.right-viewport.left<w*7/10 || viewport.bottom-viewport.top<h*35/100 ||
       viewport.bottom>composer_top || composer_top>=room.bottom || composer_top<room.top+h/2)
        return report("scope_unverified");
    auto controls=all_controls(c);
    const int n=count(controls.get());
    if(n<=0) return report("provider_unavailable");
    Ptr<IUIAutomationElement> selected;
    for(int i=0;i<n;++i) {
        auto e=at(controls.get(),i);
        CONTROLTYPEID kind=0; RECT r{};
        if(!e || FAILED(e->get_CurrentControlType(&kind))) return report("provider_unavailable");
        if(kind!=UIA_ListControlTypeId && kind!=UIA_DocumentControlTypeId) continue;
        if(FAILED(e->get_CurrentBoundingRectangle(&r))) return report("provider_unavailable");
        if(r.left<room.left || r.right>room.right || r.top<room.top+40 ||
           r.top>room.top+142 || r.right-r.left<w*7/10 ||
           r.bottom-r.top<h*35/100 || r.bottom>composer_top) continue;
        if(selected || kind!=role || !EqualRect(&r,&viewport))
            return report("viewport_ambiguous");
        selected=std::move(e);
    }
    if(!selected) return report("viewport_unavailable");
    const auto owns_viewport=[&]() {
        RECT r{};
        if(!c.guard() || !c.owns(selected.get()) ||
           explicit_bool(selected.get(),UIA_IsOffscreenPropertyId)!=0 ||
           FAILED(selected->get_CurrentBoundingRectangle(&r)) || !EqualRect(&r,&viewport)) return false;
        const LONG dx=viewport.right-viewport.left,dy=viewport.bottom-viewport.top;
        for(const LONG x : {viewport.left+dx/4,viewport.left+3*dx/4})
            for(const LONG y : {viewport.top+dy/4,viewport.top+3*dy/4})
                if(!room_owns_hwnd(c,WindowFromPoint(POINT{x,y}))) return false;
        return c.guard();
    };
    int prior=-2;
    for(int i=0;i<2;++i) {
        if(!owns_viewport()) return report("ownership_unverified");
        if(explicit_bool(selected.get(),UIA_IsScrollPatternAvailablePropertyId)!=1)
            return report("scroll_provider_unavailable");
        const int scrollable=explicit_bool(selected.get(),UIA_ScrollVerticallyScrollablePropertyId);
        double percent=0,view=0;
        if(scrollable<0 || !explicit_double(selected.get(),UIA_ScrollVerticalScrollPercentPropertyId,percent) ||
           !explicit_double(selected.get(),UIA_ScrollVerticalViewSizePropertyId,view))
            return report("scroll_provider_unavailable");
        int state=-1;
        if(scrollable==0 && percent==-1.0 && view==100.0) state=0;
        else if(scrollable==1 && percent>=0.0 && percent<=100.0 && view>0.0 && view<100.0)
            state=percent==100.0?1:2;
        if(state<0 || (i && state!=prior)) return report("scroll_state_unverified");
        prior=state;
    }
    if(!owns_viewport()) return report("ownership_unverified");
    return report(prior==0?"not_scrollable":prior==1?"at_bottom":"not_at_bottom");
}

// Private, scoped visible bubble reads. The caller supplies the visually
// segmented boxes; native text is never fetched until role, geometry and
// current room ownership have been checked. No broad MSAA subtree or UI
// input is used. A positively read-only Edit may supply its Name, Value,
// or bounded visible Text (never the whole document range).
static bool bubble_contains(const RECT &outer,const RECT &inner) {
    return inner.left>=outer.left && inner.top>=outer.top &&
           inner.right<=outer.right && inner.bottom<=outer.bottom &&
           inner.right>inner.left && inner.bottom>inner.top;
}
static bool bubble_overlap(const RECT &a,const RECT &b) {
    return a.left<b.right && b.left<a.right && a.top<b.bottom && b.top<a.bottom;
}
static bool bubble_parse_rect(const wchar_t *&p,RECT &r) {
    LONG *fields[]={&r.left,&r.top,&r.right,&r.bottom};
    for(int i=0;i<4;++i) {
        bool neg=*p==L'-';
        if(neg) ++p;
        if(*p<L'0' || *p>L'9') return false;
        LONG v=0;
        int digits=0;
        do {
            if(++digits>6) return false;
            v=v*10+(*p++-L'0');
            if(v>100000) return false;
        } while(*p>=L'0' && *p<=L'9');
        *fields[i]=neg?-v:v;
        if(i<3 && *p++!=L',') return false;
    }
    return r.right>r.left && r.bottom>r.top;
}

// X11 captures the visible rectangle; Wine can report the same maximized
// window with an extra non-client border (observed 1280x800 vs 1288x834).
// Match the exact foreground XID/HWND first, then intersect the two measured
// rectangles just as align_snapshot does. Never rescale any bubble points.
static bool visible_room_geometry(const Client &c,const RECT &supplied,RECT &visible) {
    if(!c.expected_xid || !c.guard() || IsRectEmpty(&supplied)) return false;
    const auto difference=[](const RECT &a,const RECT &b) {
        return std::max({labs(a.left-b.left),labs(a.top-b.top),
                         labs(a.right-b.right),labs(a.bottom-b.bottom)});
    };
    const LONG delta=difference(c.bounds,supplied);
    if(delta>48) {
        RECT client{}; POINT origin{};
        if(delta>96 || !GetClientRect(c.hwnd,&client) || !ClientToScreen(c.hwnd,&origin)) return false;
        OffsetRect(&client,origin.x,origin.y);
        if(difference(client,supplied)>16) return false;
    }
    return IntersectRect(&visible,&supplied,&c.bounds) && c.guard();
}
static int read_visible_bubbles(const Client &c,const wchar_t *encoded,bool history_only=false) {
    if(!encoded || !c.guard() || !_wcsicmp(c.title,L"KakaoTalk") ||
       !wcscmp(c.title,L"카카오톡") || wcslen(encoded)>1024) return 30;
    const wchar_t *p=encoded;
    RECT supplied{},visible{};
    if(!bubble_parse_rect(p,supplied) || !visible_room_geometry(c,supplied,visible)) return 32;
    std::vector<RECT> boxes;
    const LONG w=supplied.right-supplied.left,h=supplied.bottom-supplied.top;
    if(w<120 || h<180) return 30;
    while(*p) {
        RECT box{};
        if(*p++!=L';' || boxes.size()>=24 || !bubble_parse_rect(p,box) ||
           !bubble_contains(visible,box) || box.top<supplied.top+64 ||
           box.bottom>supplied.bottom-24 || box.right-box.left<8 ||
           box.bottom-box.top<8) return 30;
        for(const RECT &previous:boxes)
            if(bubble_overlap(previous,box)) return 30;
        boxes.push_back(box);
    }
    if(boxes.empty()) return 30;
    // Only the strict send proof requires pointer ownership. The explicitly
    // requested read-only history probe has independently captured visible
    // boxes, exact foreground XID/HWND and verified root descendants.
    if(!history_only) for(const RECT &box:boxes) {
        const LONG bx=box.right-box.left,by=box.bottom-box.top;
        for(const LONG px : {box.left+bx/4,box.left+bx/2,box.left+3*bx/4})
            if(!native_owned_point(c,POINT{px,box.top+by/2})) return 32;
    }
    auto controls=all_controls(c);
    const int n=count(controls.get());
    if(n<=0 || n>256) { puts("{\"rows\":[],\"ambiguous\":[]}"); return c.guard()?0:32; }
    // Confirm a singular composer boundary before reading a message node. Its
    // role and rectangle are read-only evidence from this exact root; Wine's
    // windowless nodes need not expose point identity or a native handle.
    LONG composer_top=0;
    bool multiple_composers=false;
    for(int i=0;i<n;++i) {
        auto e=at(controls.get(),i);
        CONTROLTYPEID role=0; RECT r{};
        if(!e || FAILED(e->get_CurrentControlType(&role))) continue;
        if(role!=UIA_EditControlTypeId || FAILED(e->get_CurrentBoundingRectangle(&r)) ||
           !bubble_contains(c.bounds,r) || r.top<supplied.top+h*65/100 ||
           r.right-r.left<w/3 || r.bottom-r.top<16) continue;
        if(!scoped_diagnostic_name_member(c,e.get(),r) ||
           explicit_bool(e.get(),UIA_IsPasswordPropertyId)!=0 ||
           explicit_bool(e.get(),UIA_ValueIsReadOnlyPropertyId)==1) continue;
        if(composer_top) {
            if(!history_only) { puts("{\"rows\":[],\"ambiguous\":[]}"); return c.guard()?0:32; }
            multiple_composers=true;
        }
        composer_top=r.top;
    }
    if(!composer_top || multiple_composers) {
        if(!history_only) { puts("{\"rows\":[],\"ambiguous\":[]}"); return c.guard()?0:32; }
        // The explicitly requested history read additionally requires the
        // caller's stable visible bubble frame; no composer is required
        // for proven readonly descendants above this conservative boundary.
        composer_top=std::min(supplied.top+h*65/100,
            c.bounds.top+(c.bounds.bottom-c.bounds.top)*65/100);
        std::fprintf(stderr,"KAKAO_VISIBLE_BUBBLE_PROVIDER boundary_fallback composer_%s\n",
                     multiple_composers?"ambiguous":"missing");
    }
    if(!history_only) for(const RECT &box:boxes) if(box.bottom>composer_top) return 30;
    struct BubbleValue { String text; bool ambiguous=false; bool msaa=false; };
    std::vector<BubbleValue> values(boxes.size());
    const auto scoped_text=[&](IUIAutomationElement *e,const RECT &expected,CONTROLTYPEID kind) {
        RECT r{};
        CONTROLTYPEID role=0;
        if(!c.guard() || FAILED(e->get_CurrentControlType(&role)) || role!=kind ||
           FAILED(e->get_CurrentBoundingRectangle(&r)) || !EqualRect(&r,&expected) ||
           explicit_bool(e,UIA_IsOffscreenPropertyId)!=0 || !bubble_contains(visible,r) ||
           r.bottom>composer_top || !scoped_diagnostic_name_member(c,e,r)) return false;
        // The message rectangle is already independently visible and in the
        // exact foreground root. A missing UIA CompareElements hit doesn't
        // make static Name or positively read-only Edit content inaccessible.
        return (kind==UIA_TextControlTypeId && (!history_only ||
                 explicit_bool(e,UIA_IsPasswordPropertyId)==0)) ||
               (kind==UIA_EditControlTypeId && room_readonly_source(e)!=nullptr);
    };
    size_t total=0;
    for(int i=0;i<n;++i) {
        auto e=at(controls.get(),i);
        CONTROLTYPEID role=0; RECT r{};
        if(!e || FAILED(e->get_CurrentControlType(&role)) ||
           (role!=UIA_TextControlTypeId && role!=UIA_EditControlTypeId) ||
           FAILED(e->get_CurrentBoundingRectangle(&r))) continue;
        size_t box=boxes.size();
        for(size_t k=0;k<boxes.size();++k) {
            if((!history_only || boxes[k].bottom<=composer_top) && bubble_contains(boxes[k],r)) { box=k; break; }
        }
        if(box==boxes.size() || values[box].ambiguous) continue;
        auto &value=values[box];
        // Explicit contradictory visibility/ownership must not become a
        // positive result. Unknown visibility simply leaves provider absent.
        int off=explicit_bool(e.get(),UIA_IsOffscreenPropertyId);
        UIA_HWND native=nullptr;
        if(off==1 || (SUCCEEDED(e->get_CurrentNativeWindowHandle(&native)) && native &&
                     !room_owns_hwnd(c,reinterpret_cast<HWND>(native)))) {
            value.ambiguous=true; value.text.reset(); continue;
        }
        if(!scoped_text(e.get(),r,role)) continue;
        String uia_text,msaa_text;
        BSTR raw=nullptr;
        if(role==UIA_EditControlTypeId) {
            // Only an explicitly read-only, non-password Edit entirely inside
            // one visible bubble can be read. Never query writable content.
            const char *proof=room_readonly_source(e.get());
            if(!proof) return 32;
            auto read=read_room_bubble(c,i+1,e.get(),r,proof);
            for(auto *candidate:{&read.name,&read.value,&read.text}) {
                if(!*candidate || !SysStringLen(candidate->get())) continue;
                if(uia_text && !same(uia_text.get(),candidate->get())) {
                    value.ambiguous=true; value.text.reset(); break;
                }
                if(!uia_text) uia_text=std::move(*candidate);
            }
        } else {
            if(SUCCEEDED(e->get_CurrentName(&raw))) uia_text=bounded_bubble_text(raw);
            else SysFreeString(raw);
            auto legacy=reviewed_pattern<IUIAutomationLegacyIAccessiblePattern>(
              e.get(),UIA_LegacyIAccessiblePatternId,IID_IUIAutomationLegacyIAccessiblePattern);
            DWORD legacy_role=0;
            if(legacy && SUCCEEDED(legacy->get_CurrentRole(&legacy_role)) && legacy_role==ROLE_SYSTEM_STATICTEXT) {
                raw=nullptr;
                if(!scoped_text(e.get(),r,role)) return 32;
                if(SUCCEEDED(legacy->get_CurrentName(&raw))) msaa_text=bounded_bubble_text(raw);
                else SysFreeString(raw);
            }
        }
        if(!scoped_text(e.get(),r,role)) return 32;
        if(value.ambiguous) continue;
        const UINT u=uia_text?SysStringLen(uia_text.get()):0,m=msaa_text?SysStringLen(msaa_text.get()):0;
        if(!u && !m) continue;
        if(u>2048 || m>2048 || (u && m && (u!=m || wmemcmp(uia_text.get(),msaa_text.get(),u))) ||
           value.text) { value.ambiguous=true; value.text.reset(); continue; }
        value.msaa=!u;
        value.text=u?std::move(uia_text):std::move(msaa_text);
        total+=SysStringLen(value.text.get());
        if(total>8192) return 30;
    }
    if(!c.guard()) return 32;
    // ASCII JSON escapes preserve all UTF-16 code units (including CR/LF,
    // quotation marks and surrogate pairs) without locale or normalization.
    // Stdout is a private API capture, never the operational log.
    std::printf("{\"rows\":[");
    bool comma=false;
    for(size_t i=0;i<values.size();++i) {
        const auto &v=values[i];
        if(v.ambiguous || !v.text) continue;
        std::printf("%s[%zu,\"%s\",\"",comma?",":"",i,v.msaa?"msaa":"uia");
        for(UINT j=0;j<SysStringLen(v.text.get());++j)
            std::printf("\\u%04x",unsigned(v.text.get()[j]));
        std::printf("\"]");
        comma=true;
    }
    std::printf("],\"ambiguous\":[");
    comma=false;
    for(size_t i=0;i<values.size();++i) if(values[i].ambiguous) {
        std::printf("%s%zu",comma?",":"",i);
        comma=true;
    }
    puts("]}");
    return c.guard()?0:32;
}

// A deliberately narrow comparison of the same keyboard transport in the
// Kakao search Edit and a new, untitled Wine Notepad. No provider text, UIA
// labels, native handles, clipboard contents or process names are returned.
struct CompareRead {
    bool foreground=false,win32_focus=false,uia_focus=false,standard_edit=false;
    int uia_role=0,value=-1,name=-1,text=-1,win32=-1;
};
struct CompareInput {
    CompareRead before{},after{};
    bool select_sent=false,input_sent=false,clipboard_prepared=false,clipboard_exact=false,
         clipboard_after_select=false,attempted=false;
};
static void emit_compare_read(const CompareRead &r) {
    const auto b=[](bool x){return x?"true":"false";};
    std::printf("{\"foreground\":%s,\"win32_focus\":%s,\"uia_focus\":%s,\"uia_role\":%d,"
                "\"standard_edit\":%s,\"value\":%d,\"name\":%d,\"text\":%d,\"win32\":%d}",
        b(r.foreground),b(r.win32_focus),b(r.uia_focus),r.uia_role,b(r.standard_edit),
        r.value,r.name,r.text,r.win32);
}
static void emit_compare_input(const CompareInput &d) {
    const auto b=[](bool x){return x?"true":"false";};
    std::printf("{\"before\":"); emit_compare_read(d.before);
    std::printf(",\"after\":"); emit_compare_read(d.after);
    std::printf(",\"select_sent\":%s,\"input_sent\":%s,\"clipboard_prepared\":%s,"
                "\"clipboard_exact\":%s,\"clipboard_after_select\":%s,\"attempted\":%s}",
                b(d.select_sent),b(d.input_sent),b(d.clipboard_prepared),b(d.clipboard_exact),
                b(d.clipboard_after_select),b(d.attempted));
}
static bool compare_standard_edit(HWND root,HWND focus,const RECT &expected) {
    wchar_t klass[24]{}; RECT rect{};
    const LONG_PTR style=GetWindowLongPtrW(focus,GWL_STYLE);
    return root!=focus && IsWindowUnicode(focus) && GetClassNameW(focus,klass,ARRAYSIZE(klass)) &&
        !_wcsicmp(klass,L"Edit") && (style&WS_CHILD) && !(style&(WS_DISABLED|ES_PASSWORD|ES_READONLY)) &&
        native_composer_control_safe(focus) && GetWindowRect(focus,&rect) && EqualRect(&rect,&expected);
}

static int compare_native_edit(HWND focus,const wchar_t *query) {
    wchar_t text[128]{}; DWORD_PTR length=0,copied=0;
    const UINT flags=SMTO_ABORTIFHUNG|SMTO_BLOCK|SMTO_ERRORONEXIT;
    int result=-1;
    if(SendMessageTimeoutW(focus,WM_GETTEXTLENGTH,0,0,flags,150,&length) &&
       length<ARRAYSIZE(text) &&
       SendMessageTimeoutW(focus,WM_GETTEXT,ARRAYSIZE(text),reinterpret_cast<LPARAM>(text),flags,150,&copied) &&
       copied==length && copied==wcslen(text)) result=!wcscmp(text,query);
    SecureZeroMemory(text,sizeof(text));
    return result;
}

static Ptr<IUIAutomationElement> compare_search_edit(const Client &c,HWND focus,const RECT &rect) {
    if(!win32_owned_search_hit(c,focus,rect)) return {};
    auto tree=all_controls(c);
    Ptr<IUIAutomationElement> found;
    for(int i=0;i<count(tree.get());++i) {
        auto item=at(tree.get(),i);
        RECT bounds{}; CONTROLTYPEID role=0;
        if(!item || FAILED(item->get_CurrentControlType(&role)) || role!=UIA_EditControlTypeId ||
           FAILED(item->get_CurrentBoundingRectangle(&bounds)) || !EqualRect(&bounds,&rect)) continue;
        if(found) return {};
        found=std::move(item);
    }
    if(!found || composer_hit(c,found.get(),rect) || !writable_composer(found.get()) ||
        explicit_bool(found.get(),UIA_IsPasswordPropertyId)!=0 ||
        explicit_bool(found.get(),UIA_IsEnabledPropertyId)!=1) return {};
    UIA_HWND handle=nullptr;
    if(SUCCEEDED(found->get_CurrentNativeWindowHandle(&handle)) && handle) {
        HWND target=reinterpret_cast<HWND>(handle);
        if(!room_owns_hwnd(c,target) || (target!=focus && !IsChild(target,focus))) return {};
    }
    return found;
}

template<class Guard,class GetEdit>
static CompareRead observe_compare(IUIAutomation *uia,HWND root,HWND focus,const RECT &r,
                                   const wchar_t *query,Guard guard,GetEdit get_edit) {
    CompareRead out{};
    out.foreground=GetForegroundWindow()==root;
    if(!out.foreground || !guard()) return out;
    out.win32_focus=true;
    auto edit=get_edit();
    // Only UIA properties of the exact verified target, never a tree or the
    // focused pane's Name (the focused pane can wrap an entire chat list).
    IUIAutomationElement *raw=nullptr;
    if(SUCCEEDED(uia->GetFocusedElement(&raw)) && raw) {
        Ptr<IUIAutomationElement> active(raw);
        CONTROLTYPEID role=0;
        if(SUCCEEDED(active->get_CurrentControlType(&role)) && role>0 && role<=60000)
            out.uia_role=role;
        BOOL equal=FALSE;
        if(edit && SUCCEEDED(uia->CompareElements(edit.get(),active.get(),&equal)) && equal)
            out.uia_focus=focus_is(active.get());
    }
    if(edit && guard()) {
        auto v=pattern<IUIAutomationValuePattern>(edit.get(),UIA_ValuePatternId,IID_IUIAutomationValuePattern);
        BSTR b=nullptr;
        if(v && SUCCEEDED(v->get_CurrentValue(&b)) && b) out.value=same(b,query);
        if(b) SysFreeString(b);
        b=nullptr;
        if(SUCCEEDED(edit->get_CurrentName(&b)) && b) out.name=same(b,query);
        if(b) SysFreeString(b);
        auto t=pattern<IUIAutomationTextPattern>(edit.get(),UIA_TextPatternId,IID_IUIAutomationTextPattern);
        IUIAutomationTextRange *range_raw=nullptr;
        if(t && SUCCEEDED(t->get_DocumentRange(&range_raw)) && range_raw) {
            Ptr<IUIAutomationTextRange> range(range_raw); b=nullptr;
            if(SUCCEEDED(range->GetText(64,&b)) && b) out.text=same(b,query);
            if(b) SysFreeString(b);
        }
    }
    out.standard_edit=guard() && compare_standard_edit(root,focus,r);
    if(out.standard_edit) out.win32=compare_native_edit(focus,query);
    if(!guard()) return CompareRead{};
    return out;
}

template<class Guard>
static bool compare_key_chord(WORD key,Guard guard) {
    if(!guard() || !physical_modifiers_idle()) return false;
    INPUT keys[]={search_key(VK_CONTROL),search_key(key),search_key(key,0,KEYEVENTF_KEYUP),
                  search_key(VK_CONTROL,0,KEYEVENTF_KEYUP)};
    const UINT n=SendInput(ARRAYSIZE(keys),keys,sizeof(INPUT));
    if(n && n!=ARRAYSIZE(keys)) {
        // Release only key state this bounded chord might have introduced.
        const INPUT release[]={search_key(key,0,KEYEVENTF_KEYUP),search_key(VK_CONTROL,0,KEYEVENTF_KEYUP)};
        INPUT up[2]={release[0],release[1]};
        SendInput(ARRAYSIZE(up),up,sizeof(INPUT));
    }
    return n==ARRAYSIZE(keys);
}
enum class CompareTransport { AsciiKeys, UnicodeKeys, Clipboard };

template<class Guard>
static void compare_transport(CompareInput &out,const wchar_t *query,CompareTransport transport,Guard guard) {
    if(!guard() || !physical_modifiers_idle()) return;
    if(transport!=CompareTransport::Clipboard) {
        out.attempted=true;
        out.select_sent=compare_key_chord('A',guard);
        if(!out.select_sent) return;
        Sleep(60);
        // AsciiKeys uses the physical virtual-key sequence (A/B/C).
        // UnicodeKeys sends each fixed Hangul compatibility jamo as a
        // Unicode key down/up. It does not change the keyboard layout,
        // IME state, use the clipboard or fall back to any other method.
        for(const wchar_t *p=query;*p;++p) {
            if(!guard() || !physical_modifiers_idle()) return;
            const bool unicode=transport==CompareTransport::UnicodeKeys;
            if(!unicode && (*p<L'a' || *p>L'c')) return;
            const WORD key=unicode?0:WORD(L'A'+(*p-L'a'));
            const WORD scan=unicode?WORD(*p):0;
            const DWORD flags=unicode?KEYEVENTF_UNICODE:0;
            INPUT letters[]={search_key(key,scan,flags),search_key(key,scan,flags|KEYEVENTF_KEYUP)};
            const UINT n=SendInput(ARRAYSIZE(letters),letters,sizeof(INPUT));
            if(n!=ARRAYSIZE(letters)) {
                if(n==1) SendInput(1,&letters[1],sizeof(INPUT));
                return;
            }
            Sleep(40);
        }
        out.input_sent=true;
        Sleep(500);
        return;
    }
    // Exactly one lease and one key chord. No provider calls while the
    // Wine clipboard is ours, no retry when the delivery is uncertain.
    SearchClipboard clipboard;
    out.clipboard_prepared=clipboard.publish(query);
    if(!out.clipboard_prepared) return;
    out.clipboard_exact=clipboard.exact(query);
    if(!out.clipboard_exact || !clipboard.owns() || !guard()) return;
    out.attempted=true;
    out.select_sent=compare_key_chord('A',guard);
    if(!out.select_sent) return;
    Sleep(60);
    out.clipboard_after_select=clipboard.exact(query);
    if(!out.clipboard_after_select || !clipboard.owns() || !guard()) return;
    out.input_sent=compare_key_chord('V',guard);
    Sleep(500);
}

static bool compare_notepad_root(HWND hwnd,DWORD expected_pid) {
    DWORD pid=0; wchar_t cls[80]{};
    return hwnd && GetAncestor(hwnd,GA_ROOT)==hwnd &&
        GetWindowThreadProcessId(hwnd,&pid) && pid==expected_pid &&
        GetClassNameW(hwnd,cls,ARRAYSIZE(cls)) && !_wcsicmp(cls,L"Notepad");
}

static HWND compare_notepad_focus(HWND root,DWORD expected_pid,RECT &r) {
    DWORD pid=0,edit_pid=0;
    GUITHREADINFO info{}; info.cbSize=sizeof(info);
    const DWORD thread=GetWindowThreadProcessId(root,&pid);
    if(!thread || pid!=expected_pid || GetForegroundWindow()!=root ||
        !compare_notepad_root(root,pid) || !GetGUIThreadInfo(thread,&info) ||
        info.hwndActive!=root || !info.hwndFocus || GetAncestor(info.hwndFocus,GA_ROOT)!=root ||
        !GetWindowThreadProcessId(info.hwndFocus,&edit_pid) || edit_pid!=pid ||
        !GetWindowRect(info.hwndFocus,&r) ||
        !compare_standard_edit(root,info.hwndFocus,r)) return nullptr;
    return info.hwndFocus;
}

// A private kill-on-close job is established before a fresh Notepad starts.
// No file or path can be supplied, no reuse of an existing process/window;
// cleanup uses only this process handle, even on a helper timeout.
static void compare_notepad(const Client &c,const wchar_t *query,CompareTransport transport,
                            CompareInput &out,bool &cleanup,bool &restored) {
    if(!c.guard()) return;
    wchar_t file[MAX_PATH]{};
    UINT length=GetSystemDirectoryW(file,ARRAYSIZE(file));
    const wchar_t suffix[]=L"\\notepad.exe";
    if(!length || length+ARRAYSIZE(suffix)>ARRAYSIZE(file)) return;
    wcscat(file,suffix);
    wchar_t command[MAX_PATH+3]{};
    swprintf(command,ARRAYSIZE(command),L"\"%ls\"",file);
    HANDLE job=CreateJobObjectW(nullptr,nullptr);
    if(!job) return;
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION limit{};
    limit.BasicLimitInformation.LimitFlags=JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    if(!SetInformationJobObject(job,JobObjectExtendedLimitInformation,&limit,sizeof(limit))) {
        CloseHandle(job); return;
    }
    STARTUPINFOW start{}; start.cb=sizeof(start);
    PROCESS_INFORMATION pi{};
    if(!c.guard() || !CreateProcessW(file,command,nullptr,nullptr,FALSE,CREATE_SUSPENDED,
                                     nullptr,nullptr,&start,&pi)) {CloseHandle(job); return;}
    if(!AssignProcessToJobObject(job,pi.hProcess) || ResumeThread(pi.hThread)==DWORD(-1)) {
        TerminateProcess(pi.hProcess,0);
        cleanup=WaitForSingleObject(pi.hProcess,1500)==WAIT_OBJECT_0;
        CloseHandle(pi.hThread); CloseHandle(pi.hProcess); CloseHandle(job);
        restored=c.guard(); return;
    }
    CloseHandle(pi.hThread);
    HWND root=nullptr,focus=nullptr; RECT rect{};
    for(int i=0;i<40;++i) {
        HWND current=GetForegroundWindow();
        if(current && current!=c.hwnd && !compare_notepad_root(current,pi.dwProcessId)) break;
        if(compare_notepad_root(current,pi.dwProcessId)) {
            root=current;
            focus=compare_notepad_focus(root,pi.dwProcessId,rect);
            if(focus) break;
        }
        if(WaitForSingleObject(pi.hProcess,0)!=WAIT_TIMEOUT) break;
        Sleep(100);
    }
    if(focus && compare_native_edit(focus,L"")==1) {
        auto guard=[&] {
            RECT latest{};
            return WaitForSingleObject(pi.hProcess,0)==WAIT_TIMEOUT &&
                compare_notepad_focus(root,pi.dwProcessId,latest)==focus && EqualRect(&latest,&rect);
        };
        auto edit=[&]() -> Ptr<IUIAutomationElement> {
            IUIAutomationElement *raw=nullptr;
            if(!guard() || FAILED(c.uia->ElementFromHandle(focus,&raw)) || !raw) return {};
            Ptr<IUIAutomationElement> target(raw);
            // The native Edit is authoritative for Notepad dispatch. UIA
            // only contributes comparable readback from the exact child.
            CONTROLTYPEID role=0; RECT b{};
            if(FAILED(target->get_CurrentControlType(&role)) || role!=UIA_EditControlTypeId ||
                FAILED(target->get_CurrentBoundingRectangle(&b)) || !EqualRect(&b,&rect) ||
                explicit_bool(target.get(),UIA_IsPasswordPropertyId)==1) return {};
            return target;
        };
        out.before=observe_compare(c.uia.get(),root,focus,rect,query,guard,edit);
        if(out.before.win32_focus && out.before.standard_edit) compare_transport(out,query,transport,guard);
        out.after=observe_compare(c.uia.get(),root,focus,rect,query,guard,edit);
    }
    // Do not steal an unrelated application's foreground. Restoration is
    // permitted only while the new Notepad is still the active application.
    if(root && GetForegroundWindow()==root && compare_notepad_root(root,pi.dwProcessId)) {
        DWORD original_pid=0; RECT original{};
        if(owner(c.hwnd,original_pid,c.title) && original_pid==c.pid && c.bound() &&
            GetWindowRect(c.hwnd,&original) && EqualRect(&original,&c.bounds)) SetForegroundWindow(c.hwnd);
    }
    // This exact, newly created process was launched without a document and
    // never receives file/open/save commands.
    if(WaitForSingleObject(pi.hProcess,0)==WAIT_TIMEOUT) TerminateProcess(pi.hProcess,0);
    cleanup=WaitForSingleObject(pi.hProcess,1500)==WAIT_OBJECT_0;
    CloseHandle(pi.hProcess); CloseHandle(job);
    for(int i=0;i<10 && !c.guard();++i) Sleep(100);
    restored=c.guard();
}

static int diagnose_input_compare(const Client &c,const wchar_t *case_name,const wchar_t *encoded) {
    const bool ascii_keys=!wcscmp(case_name,L"keys");
    const bool unicode_keys=!wcscmp(case_name,L"keys_korean");
    const auto transport=ascii_keys?CompareTransport::AsciiKeys:
                         unicode_keys?CompareTransport::UnicodeKeys:CompareTransport::Clipboard;
    const wchar_t *query=ascii_keys?L"abc":!wcscmp(case_name,L"paste_ascii")?L"xyz":
                   (unicode_keys || !wcscmp(case_name,L"paste_korean"))?L"ㅁㅅㅋㅋ":nullptr;
    RECT rect{}; wchar_t extra=0;
    if(!query || !c.expected_xid || !c.guard() || !encoded || wcslen(encoded)>63 ||
        swscanf(encoded,L"%ld,%ld,%ld,%ld%lc",&rect.left,&rect.top,&rect.right,&rect.bottom,&extra)!=4)
        return 91;
    const LONG width=c.bounds.right-c.bounds.left,y=rect.top-c.bounds.top;
    if(rect.left<c.bounds.left+chat_rail(width) || rect.right>c.bounds.right || rect.bottom>c.bounds.bottom ||
       y<58 || y>125 || rect.bottom-rect.top<12 || rect.bottom-rect.top>48 ||
       rect.right-rect.left<(width/8<120?width/8:120)) return 91;
    // The only foreground accepted initially is the exact verified Kakao
    // main HWND and its one focused editable search field.
    HWND focus=composer_gui_focus(c);
    auto guard=[&]{return win32_owned_search_hit(c,focus,rect);};
    auto edit=[&]{return compare_search_edit(c,focus,rect);};
    if(!guard() || !edit()) return 92;
    CompareInput kakao{},notepad{}; bool cleanup=false,restored=false;
    kakao.before=observe_compare(c.uia.get(),c.hwnd,focus,rect,query,guard,edit);
    if(kakao.before.win32_focus && guard() && edit()) {
        compare_transport(kakao,query,transport,guard);
        kakao.after=observe_compare(c.uia.get(),c.hwnd,focus,rect,query,guard,edit);
    }
    if(c.guard()) compare_notepad(c,query,transport,notepad,cleanup,restored);
    std::printf("{\"kakao\":"); emit_compare_input(kakao);
    std::printf(",\"notepad\":"); emit_compare_input(notepad);
    std::printf(",\"restored\":%s,\"cleanup\":%s}\n",restored?"true":"false",cleanup?"true":"false");
    return 0;
}

// Direct input uses the Unicode packet transport proven by the comparison
// diagnostic. Selection is used only for replacement fields (search/login),
// never for a composer. No clipboard, IME changes, Return or fallback.
static bool valid_direct_text(const wchar_t *text,size_t max_chars=512,bool allow_lf=false) {
    if(!text) return false;
    size_t units=wcslen(text),chars=0;
    if(!units || units>1024) return false;
    for(size_t i=0;i<units;++i) {
        const unsigned u=unsigned(text[i]);
        if((u<32 && !(allow_lf && u==10)) || (u>=127 && u<=159) || u==0x2028 || u==0x2029 ||
           u==0xfffe || u==0xffff || (u>=0xdc00 && u<=0xdfff)) return false;
        if(u>=0xd800 && u<=0xdbff) {
            if(++i==units || unsigned(text[i])<0xdc00 || unsigned(text[i])>0xdfff) return false;
        }
        if(++chars>max_chars) return false;
    }
    return true;
}

// Payloads for the room/login modes are supplied on stdin, not argv. Never
// write plaintext or the decoded payload to stdout/stderr or diagnostics.
struct DirectTextPipe {
    char utf8[2049]{};
    wchar_t text[1025]{};
    ~DirectTextPipe() {
        SecureZeroMemory(utf8,sizeof(utf8));
        SecureZeroMemory(text,sizeof(text));
    }
    bool read(size_t max_chars=512,bool allow_lf=false) {
        if(_setmode(_fileno(stdin),_O_BINARY)==-1) return false;
        const size_t size=std::fread(utf8,1,ARRAYSIZE(utf8),stdin);
        if(!size || size>=ARRAYSIZE(utf8) || std::ferror(stdin) ||
           std::memchr(utf8,0,size)) return false;
        const int n=MultiByteToWideChar(CP_UTF8,MB_ERR_INVALID_CHARS,utf8,int(size),
                                      text,ARRAYSIZE(text)-1);
        return n>0 && valid_direct_text(text,max_chars,allow_lf);
    }
};

// Verify the target Windows wchar_t representation for the user's pink
// heart emoji. The loop below submits high/low surrogate key down/up events
// together rather than substituting or dropping either code unit.
static_assert(sizeof(wchar_t)==2 && ARRAYSIZE(L"\U0001FA77")==3 &&
              L"\U0001FA77"[0]==0xd83e && L"\U0001FA77"[1]==0xde77);

// Zero means the complete sequence was attempted, not that the UI actually
// contains the text. 96 means no key was attempted, 97-99 uncertain input.
template<class Guard>
static int direct_unicode_keys(const wchar_t *text,bool replace,Guard guard,bool search_line=false,
                               size_t *complete_units=nullptr) {
    // Count only fully accepted down/up pairs (a surrogate pair is atomic).
    // A caller may read back after a lost FINAL guard, but never after a
    // partially dispatched unit or by resending the unfinished sequence.
    if(complete_units) *complete_units=0;
    if(!guard() || !physical_modifiers_idle()) return 96;
    if(replace && search_line) {
        // Ctrl+A is also Kakao's global Add Friend shortcut. Even a
        // transiently stale virtual caret must never trigger that shortcut.
        // On the verified one-line search field, Home then Shift+End
        // selects the existing query without clipboard or Ctrl.
        std::fprintf(stderr,"KAKAO_SEARCH_KEY_PHASE home\n");
        INPUT home[]={search_key(VK_HOME,0,KEYEVENTF_EXTENDEDKEY),
                      search_key(VK_HOME,0,KEYEVENTF_EXTENDEDKEY|KEYEVENTF_KEYUP)};
        const UINT moved=SendInput(ARRAYSIZE(home),home,sizeof(INPUT));
        if(moved!=ARRAYSIZE(home)) {
            if(moved==1) SendInput(1,&home[1],sizeof(INPUT));
            return 97;
        }
        Sleep(40);
        if(!guard() || !physical_modifiers_idle()) return 98;
        std::fprintf(stderr,"KAKAO_SEARCH_KEY_PHASE shift_end\n");
        INPUT select[]={search_key(VK_SHIFT),search_key(VK_END,0,KEYEVENTF_EXTENDEDKEY),
                        search_key(VK_END,0,KEYEVENTF_EXTENDEDKEY|KEYEVENTF_KEYUP),
                        search_key(VK_SHIFT,0,KEYEVENTF_KEYUP)};
        const UINT chosen=SendInput(ARRAYSIZE(select),select,sizeof(INPUT));
        if(chosen!=ARRAYSIZE(select)) {
            if(chosen==2) SendInput(1,&select[2],sizeof(INPUT));
            if(chosen>0) SendInput(1,&select[3],sizeof(INPUT));
            return 97;
        }
        Sleep(60);
        if(!guard() || !physical_modifiers_idle()) return 98;
        std::fprintf(stderr,"KAKAO_SEARCH_KEY_PHASE selection_guarded\n");
    } else if(replace) {
        if(!compare_key_chord('A',guard)) return 97;
        Sleep(60);
    }
    size_t attempted=0;
    // Preserve the observed 40ms cadence for normal names/short text.
    // Bound cumulative sleeps for longer (up to 1024 UTF-16 unit) drafts.
    const size_t units=wcslen(text);
    const DWORD pause=DWORD(units>75?3000/units:40);
    for(size_t i=0;text[i];++i) {
        if(!guard() || !physical_modifiers_idle()) return (replace||attempted)?98:96;
        INPUT press[4]{};
        const WORD first=WORD(text[i]);
        press[0]=search_key(0,first,KEYEVENTF_UNICODE);
        press[1]=search_key(0,first,KEYEVENTF_UNICODE|KEYEVENTF_KEYUP);
        UINT events=2;
        if(first>=0xd800 && first<=0xdbff) {
            const WORD second=WORD(text[++i]);
            press[2]=search_key(0,second,KEYEVENTF_UNICODE);
            press[3]=search_key(0,second,KEYEVENTF_UNICODE|KEYEVENTF_KEYUP);
            events=4;
        }
        ++attempted;
        const UINT sent=SendInput(events,press,sizeof(INPUT));
        if(sent!=events) {
            // Release only a key-down already introduced by this sequence.
            if(sent<events && sent%2) SendInput(1,&press[sent],sizeof(INPUT));
            return 99;
        }
        if(complete_units) *complete_units=i+1;
        Sleep(pause);
    }
    Sleep(500);
    return attempted && guard() ? 0 : (replace||attempted)?98:96;
}

static int direct_search_keys(const Client &c,const wchar_t *query,const wchar_t *encoded) {
    RECT r{}; wchar_t trailing=0;
    const auto prekey=[] { puts("search_keys prekey rejected"); return 0; };
    if(!c.expected_xid || !c.guard() || !valid_search_query(query) ||
       !encoded || wcslen(encoded)>63 ||
       swscanf(encoded,L"%ld,%ld,%ld,%ld%lc",&r.left,&r.top,&r.right,&r.bottom,&trailing)!=4)
        return prekey();
    const LONG w=c.bounds.right-c.bounds.left;
    if(r.left<c.bounds.left+chat_rail(w) || r.right>c.bounds.right ||
       r.top<c.bounds.top+58 || r.top>c.bounds.top+125 || r.bottom>c.bounds.bottom ||
       r.bottom-r.top<12 || r.bottom-r.top>48 || r.right-r.left<(w/8<120?w/8:120))
        return prekey();
    const HWND focus=composer_gui_focus(c);
    // Same unique Edit + exact owned Win32 caret/hit proof that succeeded in
    // diagnose_input_compare; a missing UIA Value is not a keyboard veto.
    auto edit=compare_search_edit(c,focus,r);
    if(!edit) return prekey();
    auto tree=all_controls(c);
    const auto scope=semantic_main_name_scope(c,tree.get());
    if(!scope.verified() || scope.kind!=2) return prekey();
    int candidates=0;
    for(int i=0;i<count(tree.get());++i) {
        auto item=at(tree.get(),i); RECT b{}; CONTROLTYPEID role=0;
        if(!item || FAILED(item->get_CurrentControlType(&role)) || role!=UIA_EditControlTypeId ||
           FAILED(item->get_CurrentBoundingRectangle(&b))) continue;
        const LONG y=b.top-c.bounds.top,h=b.bottom-b.top,wid=b.right-b.left;
        if(b.left>=c.bounds.left+chat_rail(w) && b.right<=c.bounds.right && b.bottom<=c.bounds.bottom &&
           y>=58 && y<=125 && h>=12 && h<=48 && wid>=(w/8<120?w/8:120)) ++candidates;
    }
    if(candidates!=1) return prekey();
    auto guard=[&] {
        return win32_owned_search_hit(c,focus,r) && !composer_hit(c,edit.get(),r) &&
            explicit_bool(edit.get(),UIA_IsPasswordPropertyId)==0;
    };
    if(!guard()) return prekey();
    std::fprintf(stderr,"KAKAO_SEARCH_KEY_PHASE target_verified\n");
    const int result=direct_unicode_keys(query,true,guard,true);
    std::fprintf(stderr,"KAKAO_SEARCH_KEY_PHASE outcome=%d foreground=%d\n",result,int(c.guard()));
    if(result==96) return prekey();
    puts(result==0?"search_keys attempted sent":"search_keys attempted uncertain");
    return 0;
}

struct DirectRoomEdit {
    const Client &c;
    RECT rect{};
    Ptr<IUIAutomationElement> uia_edit;
    HWND focus=nullptr,native_edit=nullptr;
    int candidate_count=0;
    bool eligible=false;
    explicit DirectRoomEdit(const Client &client):c(client) {}

    // Mouse hit belongs to a distinct observation. A stale same-process Hit
    // on the background main window cannot veto a positive keyboard receipt.
    // A foreign or missing hit is never a keyboard recipient proof.
    const char *pointer() const {
        const POINT center{rect.left+(rect.right-rect.left)/2,rect.top+(rect.bottom-rect.top)/2};
        HWND hit=WindowFromPoint(center);
        DWORD pid=0;
        if(!hit || !GetWindowThreadProcessId(hit,&pid)) return "unavailable";
        if(room_owns_hwnd(c,hit)) return "same_root";
        return pid==c.pid?"same_pid_background":"foreign";
    }
    bool safe_pointer() const {
        const char *p=pointer();
        return !strcmp(p,"same_root") || !strcmp(p,"same_pid_background");
    }
    bool scoped_edit() const {
        RECT fresh{};
        CONTROLTYPEID role=0;
        return uia_edit && scoped_diagnostic_name_member(c,uia_edit.get(),rect) &&
            uia_edit->get_CurrentBoundingRectangle(&fresh)==S_OK && EqualRect(&fresh,&rect) &&
            uia_edit->get_CurrentControlType(&role)==S_OK && role==UIA_EditControlTypeId &&
            login_password_kind(uia_edit.get())==0 && writable_composer(uia_edit.get()) && c.guard();
    }
    int focus_proof() const {
        if(!eligible || !focus || composer_gui_focus(c)!=focus || !safe_pointer()) return 0;
        if(native_edit) {
            RECT fresh{};
            if(!room_owns_hwnd(c,native_edit) || !native_composer_control_safe(native_edit) ||
               (focus!=native_edit && !IsChild(native_edit,focus)) ||
               !GetWindowRect(native_edit,&fresh) || !EqualRect(&fresh,&rect)) return 0;
        }
        if(uia_edit) {
            if(!scoped_edit()) return 0;
            return composer_focused(c,uia_edit.get(),rect,true);
        }
        return native_edit && c.guard()?4:0;
    }
    bool guard() const { return focus_proof()!=0 && c.guard(); }

    // The diagnostic observes the exact foreground root and candidate's own
    // geometry, not the pointer/focus authorization required for a key action.
    bool observation_guard() const {
        if(!eligible || !c.guard() || (!uia_edit && !native_edit)) return false;
        if(uia_edit && (!scoped_edit() || positive_secure_edit(c,uia_edit.get(),rect))) return false;
        RECT fresh{};
        if(native_edit && (!room_owns_hwnd(c,native_edit) || !native_composer_control_safe(native_edit) ||
            !GetWindowRect(native_edit,&fresh) || !EqualRect(&fresh,&rect))) return false;
        return c.guard();
    }

    bool find(const wchar_t *encoded,bool require_focus=true,bool read_candidate=false) {
        wchar_t trailing=0; RECT expected{};
        if(!c.expected_xid || !c.guard() || !encoded || wcslen(encoded)>63 ||
           swscanf(encoded,L"%ld,%ld,%ld,%ld%lc",&expected.left,&expected.top,&expected.right,&expected.bottom,&trailing)!=4)
            return false;
        return find_in_tree(expected,nullptr,require_focus,read_candidate);
    }

    // Send probes bind both controls to one enumeration of the guarded room.
    bool find_in_tree(const RECT &expected,IUIAutomationElementArray *tree,
                      bool require_focus,bool read_candidate) {
        if(!c.expected_xid || !c.guard()) return false;
        rect=expected;
        const LONG w=c.bounds.right-c.bounds.left,h=c.bounds.bottom-c.bounds.top;
        if(rect.left<c.bounds.left || rect.right>c.bounds.right || rect.top<c.bounds.top+h*60/100 ||
           rect.bottom>c.bounds.bottom || rect.right-rect.left<w/3 || rect.bottom-rect.top<17 ||
           (rect.top<c.bounds.top+h*65/100 && rect.top-c.bounds.top+(rect.bottom-rect.top)/2<h*72/100)) return false;
        focus=composer_gui_focus(c);
        Ptr<IUIAutomationElementArray> owned;
        if(!tree) {
            owned=all_controls(c);
            tree=owned.get();
        }
        const int n=count(tree);
        if(n<0) return false;
        bool exact_ineligible=false;
        int exact_candidates=0;
        for(int i=0;i<n;++i) {
            auto item=at(tree,i); RECT r{}; CONTROLTYPEID role=0;
            if(!item || FAILED(item->get_CurrentBoundingRectangle(&r)) ||
               FAILED(item->get_CurrentControlType(&role)) || role!=UIA_EditControlTypeId) continue;
            const LONG y=r.top-c.bounds.top;
            const bool extended=read_candidate && !require_focus;
            if(r.left<c.bounds.left || r.right>c.bounds.right ||
               y<h*(extended?60:65)/100 || r.bottom>c.bounds.bottom ||
               r.right-r.left<w/3 || r.bottom-r.top<17 ||
               (extended && y<h*65/100 && y+(r.bottom-r.top)/2<h*72/100) ||
               !scoped_diagnostic_name_member(c,item.get(),r) || login_password_kind(item.get())!=0 ||
               !writable_composer(item.get())) {
                if(EqualRect(&r,&rect)) exact_ineligible=true;
                continue;
            }
            ++candidate_count;
            if(EqualRect(&r,&rect)) { ++exact_candidates; uia_edit=std::move(item); }
        }
        if(exact_ineligible) return false;
        if(read_candidate && !require_focus) {
            // An explicitly read-only diagnostic may enumerate distinct
            // footer rectangles. Never choose between duplicate UIA
            // elements of the exact same rectangle, or relax write focus.
            if(exact_candidates>1 || (uia_edit && !scoped_edit())) return false;
        } else if(candidate_count && (candidate_count!=1 || !scoped_edit())) return false;
        ComposerScan scan{c};
        EnumChildWindows(c.hwnd,find_native_composer,reinterpret_cast<LPARAM>(&scan));
        if(scan.found && !scan.ambiguous && EqualRect(&scan.rect,&rect) &&
           room_owns_hwnd(c,scan.found) && native_composer_control_safe(scan.found))
            native_edit=scan.found;
        if(!uia_edit && !native_edit) return false;
        eligible=c.guard();
        return eligible && (!require_focus || guard());
    }

    String value() const {
        if(!guard()) return {};
        String out;
        if(uia_edit) {
            VARIANT value; VariantInit(&value);
            if(uia_edit->GetCurrentPropertyValueEx(UIA_ValueValuePropertyId,TRUE,&value)==S_OK &&
               V_VT(&value)==VT_BSTR && V_BSTR(&value))
                out.reset(SysAllocStringLen(V_BSTR(&value),SysStringLen(V_BSTR(&value))));
            VariantClear(&value);
            if(!out) {
                auto pattern_value=pattern<IUIAutomationValuePattern>(uia_edit.get(),UIA_ValuePatternId,IID_IUIAutomationValuePattern);
                BSTR raw=nullptr;
                if(pattern_value && pattern_value->get_CurrentValue(&raw)==S_OK && raw) out.reset(raw);
                else SysFreeString(raw);
            }
            if(!out) {
                BSTR raw=nullptr;
                if(focused_by_msaa(c,focus,rect,&raw) && raw) out.reset(raw);
                else SysFreeString(raw);
            }
            if(!out) {
                auto tp=pattern<IUIAutomationTextPattern>(uia_edit.get(),UIA_TextPatternId,IID_IUIAutomationTextPattern);
                IUIAutomationTextRange *raw_range=nullptr;
                if(tp && tp->get_DocumentRange(&raw_range)==S_OK && raw_range) {
                    Ptr<IUIAutomationTextRange> range(raw_range);
                    IUIAutomationElement *raw_owner=nullptr;
                    if(range->GetEnclosingElement(&raw_owner)==S_OK && raw_owner) {
                        Ptr<IUIAutomationElement> owner_element(raw_owner);
                        BOOL equal=FALSE;
                        BSTR raw=nullptr;
                        if(c.uia->CompareElements(owner_element.get(),uia_edit.get(),&equal)==S_OK && equal &&
                           range->GetText(2049,&raw)==S_OK && raw && SysStringLen(raw)<2049 &&
                           (!SysStringLen(raw) || range_within_bubble(range.get(),rect))) out.reset(raw);
                        else SysFreeString(raw);
                    }
                }
            }
        }
        if(uia_edit && observation_guard()) {
            auto document=edit_document(uia_edit.get());
            if(document && out && !room_text_equal(document.get(),SysStringLen(document.get()),out.get(),SysStringLen(out.get()))) return {};
            if(!out && document) out=std::move(document);
        }
        if(native_edit) {
            wchar_t buffer[2049]{};
            DWORD_PTR length=0,copied=0;
            const UINT flags=SMTO_ABORTIFHUNG|SMTO_BLOCK|SMTO_ERRORONEXIT;
            String actual;
            if(SendMessageTimeoutW(native_edit,WM_GETTEXTLENGTH,0,0,flags,150,&length) &&
               length<ARRAYSIZE(buffer) &&
               SendMessageTimeoutW(native_edit,WM_GETTEXT,ARRAYSIZE(buffer),reinterpret_cast<LPARAM>(buffer),
                                   flags,150,&copied) && copied==length && copied==wcslen(buffer))
                actual.reset(SysAllocStringLen(buffer,UINT(copied)));
            SecureZeroMemory(buffer,sizeof(buffer));
            if(actual && out && !room_text_equal(actual.get(),SysStringLen(actual.get()),out.get(),SysStringLen(out.get()))) return {};
            if(actual && !out) out=std::move(actual);
        }
        if(!guard()) return {};
        return canonical_room_value(out.get());
    }
};

// Wine can report the inactive Kakao main surface at a point in the
// foreground chat. Only a root-bound UIA action may tolerate that exact
// discrepancy. Never use this HWND as the target of a click or Invoke.
static bool send_surface(const Client &c,const RECT &r,bool uia) {
    if(!c.guard()) return false;
    POINT point{r.left+(r.right-r.left)/2,r.top+(r.bottom-r.top)/2};
    HWND hit=WindowFromPoint(point);
    if(!native_composer_control_safe(hit)) return false;
    if(room_owns_hwnd(c,hit)) return c.guard();
    DWORD pid=0;
    if(!uia || !c.expected_xid || hit==c.hwnd || GetAncestor(hit,GA_ROOT)!=hit ||
       !owner(hit,pid,nullptr) || pid!=c.pid) return false;
    const auto xid=whole_window_xid(hit);
    return xid && xid!=c.expected_xid && WindowFromPoint(point)==hit && c.guard();
}

// Check the three independent UIA Name representations. A different
// nonempty provider Name must not turn an adjacent split/option control
// into Send. Never print provider content.
enum class SendName { missing, other, exact, conflict };
static SendName send_name_evidence(IUIAutomationElement *e) {
    bool known=false,other=false;
    auto consider=[&](BSTR label) {
        if(!label || !SysStringLen(label)) return;
        if(same(label,L"전송") || same(label,L"Send")) known=true;
        else other=true;
    };
    BSTR raw=nullptr;
    if(e->get_CurrentName(&raw)==S_OK) consider(raw);
    SysFreeString(raw);
    VARIANT value; VariantInit(&value);
    if(e->GetCurrentPropertyValueEx(UIA_NamePropertyId,TRUE,&value)==S_OK &&
       V_VT(&value)==VT_BSTR) consider(V_BSTR(&value));
    VariantClear(&value);
    auto legacy=pattern<IUIAutomationLegacyIAccessiblePattern>(
        e,UIA_LegacyIAccessiblePatternId,IID_IUIAutomationLegacyIAccessiblePattern);
    raw=nullptr;
    if(legacy && legacy->get_CurrentName(&raw)==S_OK) consider(raw);
    SysFreeString(raw);
    return known?(other?SendName::conflict:SendName::exact):
                 other?SendName::other:SendName::missing;
}

static bool send_legacy_state_safe(IUIAutomationElement *e) {
    auto legacy=pattern<IUIAutomationLegacyIAccessiblePattern>(
        e,UIA_LegacyIAccessiblePatternId,IID_IUIAutomationLegacyIAccessiblePattern);
    DWORD state=0;
    return !legacy || legacy->get_CurrentState(&state)!=S_OK ||
        !(state&(STATE_SYSTEM_INVISIBLE|STATE_SYSTEM_OFFSCREEN|STATE_SYSTEM_PROTECTED|STATE_SYSTEM_UNAVAILABLE));
}

static bool send_button_hit(const Client &c,const RECT &r,IUIAutomationElement *e=nullptr) {
    if(!c.guard()) return false;
    if(e) {
        RECT now{};
        CONTROLTYPEID type=0;
        if(!scoped_diagnostic_name_member(c,e,r) ||
           FAILED(e->get_CurrentBoundingRectangle(&now)) || !EqualRect(&now,&r) ||
           FAILED(e->get_CurrentControlType(&type)) || type!=UIA_ButtonControlTypeId ||
           send_name_evidence(e)!=SendName::exact || explicit_bool(e,UIA_IsEnabledPropertyId)!=1 ||
           !send_legacy_state_safe(e)) return false;
    }
    return send_surface(c,r,e!=nullptr);
}

static Ptr<IUIAutomationLegacyIAccessiblePattern> send_legacy_action(IUIAutomationElement *e) {
    auto legacy=pattern<IUIAutomationLegacyIAccessiblePattern>(
        e,UIA_LegacyIAccessiblePatternId,IID_IUIAutomationLegacyIAccessiblePattern);
    DWORD role=0,state=0;
    if(!legacy || legacy->get_CurrentRole(&role)!=S_OK || role!=ROLE_SYSTEM_PUSHBUTTON ||
       legacy->get_CurrentState(&state)!=S_OK ||
       (state&(STATE_SYSTEM_INVISIBLE|STATE_SYSTEM_OFFSCREEN|STATE_SYSTEM_PROTECTED|STATE_SYSTEM_UNAVAILABLE))) return {};
    BSTR raw=nullptr;
    const auto nh=legacy->get_CurrentName(&raw);
    String label(raw);
    if(nh!=S_OK || !(same(label.get(),L"전송")||same(label.get(),L"Send"))) return {};
    raw=nullptr;
    const auto dh=legacy->get_CurrentDefaultAction(&raw);
    String action(raw);
    if(dh!=S_OK || !(same(action.get(),L"Press")||same(action.get(),L"Click")||
       same(action.get(),L"누르기")||same(action.get(),L"클릭")||
       same(action.get(),L"전송")||same(action.get(),L"Send"))) return {};
    return legacy;
}

// A point action is narrower than Invoke: its actual HWND must belong to
// this room, never the same-PID background. A unique, exactly named UIA
// push button owns the point; another button (including the split menu)
// overlapping that point or a positive contradictory UIA hit vetoes it.
static bool send_button_point(const Client &c,IUIAutomationElement *button,const RECT &r,
                              IUIAutomationElementArray *tree,int *reason=nullptr) {
    const auto reject=[&](int code) { if(reason) *reason=code; return false; };
    if(!send_button_hit(c,r,button)) return reject(98);
    if(!send_surface(c,r,false)) return reject(100);
    if(!physical_modifiers_idle()) return reject(103);
    if(GetAsyncKeyState(VK_LBUTTON)<0 || GetAsyncKeyState(VK_RBUTTON)<0 || GetAsyncKeyState(VK_MBUTTON)<0)
        return reject(103);
    POINT p{r.left+(r.right-r.left)/2,r.top+(r.bottom-r.top)/2};
    int at_point=0;
    const int n=count(tree);
    if(n<1) return reject(101);
    for(int i=0;i<n;++i) {
        auto e=at(tree,i); RECT box{}; CONTROLTYPEID role=0;
        if(e && e->get_CurrentControlType(&role)==S_OK && role==UIA_ButtonControlTypeId &&
           e->get_CurrentBoundingRectangle(&box)==S_OK && PtInRect(&box,p))
            ++at_point;
    }
    if(at_point!=1) return reject(101);
    IUIAutomationElement *raw=nullptr;
    if(c.uia->ElementFromPoint(p,&raw)==S_OK && raw) {
        Ptr<IUIAutomationElement> hit(raw);
        UIA_HWND native=nullptr;
        if(hit->get_CurrentNativeWindowHandle(&native)==S_OK && native &&
           !room_owns_hwnd(c,reinterpret_cast<HWND>(native))) return reject(102);
        BOOL identical=FALSE;
        HRESULT compared=c.uia->CompareElements(button,hit.get(),&identical);
        if(compared==S_OK && !identical) {
            // A child text label of the very same button may own this
            // coordinate; require independently proved ancestry, not just
            // rectangle overlap. Never accept a different sibling.
            IUIAutomationTreeWalker *walker_raw=nullptr;
            if(c.uia->get_RawViewWalker(&walker_raw)!=S_OK || !walker_raw) return reject(102);
            Ptr<IUIAutomationTreeWalker> walker(walker_raw);
            auto ancestor_of=[&](IUIAutomationElement *ancestor,IUIAutomationElement *child) {
                child->AddRef();
                Ptr<IUIAutomationElement> current(child);
                for(int depth=0;depth<8;++depth) {
                    IUIAutomationElement *parent=nullptr;
                    if(walker->GetParentElement(current.get(),&parent)!=S_OK || !parent) break;
                    current.reset(parent);
                    BOOL equal=FALSE;
                    if(c.uia->CompareElements(ancestor,current.get(),&equal)==S_OK && equal)
                        return true;
                }
                return false;
            };
            if(!ancestor_of(button,hit.get())) {
                // Wine may report the containing window/pane rather than
                // a virtual button. Accept only a positively proved
                // ancestor whose rectangle contains this exact button.
                // A sibling or another button is always a veto.
                CONTROLTYPEID role=0; RECT wrapper{};
                if(hit->get_CurrentControlType(&role)!=S_OK ||
                   (role!=UIA_WindowControlTypeId && role!=UIA_PaneControlTypeId &&
                    role!=UIA_GroupControlTypeId && role!=UIA_CustomControlTypeId) ||
                   hit->get_CurrentBoundingRectangle(&wrapper)!=S_OK ||
                   wrapper.left>r.left || wrapper.top>r.top ||
                   wrapper.right<r.right || wrapper.bottom<r.bottom ||
                   !ancestor_of(hit.get(),button)) return reject(102);
            }
        } else if(compared!=S_OK) {
            // An unavailable comparison can never corroborate a different
            // button rectangle; allow only the exact target rectangle or
            // a contained hit label with independent native room ownership.
            RECT actual{};
            if(hit->get_CurrentBoundingRectangle(&actual)!=S_OK || !PtInRect(&actual,p) ||
               actual.left<r.left || actual.top<r.top || actual.right>r.right || actual.bottom>r.bottom)
                return reject(102);
        }
    } else if(raw) raw->Release();
    return (send_button_hit(c,r,button) && send_surface(c,r,false) && c.guard()) || reject(98);
}

// One-tap callers opt into a separate exact-body protocol. Legacy callers
// retain the old mode and arity; a missing new helper cannot dispatch.
static bool exact_send_button_mode(const wchar_t *mode) {
    return !wcscmp(mode,L"invoke_room_send_button_exact") ||
           !wcscmp(mode,L"legacy_room_send_button_exact") ||
           !wcscmp(mode,L"click_uia_room_send_button_exact");
}

static int room_send_button(const Client &c,const wchar_t *mode,const wchar_t *encoded) {
    const bool exact=exact_send_button_mode(mode);
    DirectTextPipe expected;
    if(exact && (!c.expected_xid || !expected.read(512,true))) return 104;
    const bool probe=!wcscmp(mode,L"probe_room_send_button");
    const bool visual=!wcscmp(mode,L"click_room_send_button");
    const bool legacy_request=!wcscmp(mode,L"legacy_room_send_button") ||
        !wcscmp(mode,L"legacy_room_send_button_exact");
    const bool point_request=!wcscmp(mode,L"click_uia_room_send_button") ||
        !wcscmp(mode,L"click_uia_room_send_button_exact");
    RECT editor{},quoted{};
    if(!decode_send_rects(encoded,editor,quoted,!probe) || editor.left<c.bounds.left ||
       editor.top<c.bounds.top+(c.bounds.bottom-c.bounds.top)*65/100 ||
       editor.right>c.bounds.right || editor.bottom>c.bounds.bottom ||
       editor.right-editor.left<(c.bounds.right-c.bounds.left)/3 || editor.bottom-editor.top<17 ||
       (!probe && !room_send_zone(c,editor,quoted))) return 83;
    auto list=all_controls(c);
    const int n=count(list.get());
    if(n<1) return 81;
    Ptr<IUIAutomationElement> composition,button;
    RECT observed{};
    bool visual_disabled=false;
    int zone_buttons=0;
    bool conflicting_name=false;
    for(int i=0;i<n;++i) {
        auto e=at(list.get(),i);
        RECT r{};
        CONTROLTYPEID role=0;
        if(!e || FAILED(e->get_CurrentBoundingRectangle(&r)) || FAILED(e->get_CurrentControlType(&role))) continue;
        if(role==UIA_EditControlTypeId && EqualRect(&r,&editor)) {
            if(composition) return 81;
            composition=std::move(e);
        } else if(role==UIA_ButtonControlTypeId && room_send_zone(c,editor,r)) {
            ++zone_buttons;
            if(visual && explicit_bool(e.get(),UIA_IsEnabledPropertyId)==0 &&
               r.left<=quoted.left+(quoted.right-quoted.left)/2 &&
               r.right>quoted.left+(quoted.right-quoted.left)/2 &&
               r.top<=quoted.top+(quoted.bottom-quoted.top)/2 &&
               r.bottom>quoted.top+(quoted.bottom-quoted.top)/2) visual_disabled=true;
            const auto name=send_name_evidence(e.get());
            if(name==SendName::conflict) conflicting_name=true;
            if(name!=SendName::exact) continue;
            if(button) return 81;
            button=std::move(e);
            observed=r;
        }
    }
    if(!composition) return 85;
    if(visual) {
        if(composer_hit(c,composition.get(),editor) ||
           !composer_focused(c,composition.get(),editor)) return 85;
        if(visual_disabled || (button && explicit_bool(button.get(),UIA_IsEnabledPropertyId)==0)) return 82;
        if(button) {
            // A later exposed named button can corroborate the OCR plan, but
            // never choose a different action or click a mismatched target.
            auto close=[](LONG a,LONG b){ return a-b>=-4 && a-b<=4; };
            if(!close(observed.left,quoted.left) || !close(observed.top,quoted.top) ||
               !close(observed.right,quoted.right) || !close(observed.bottom,quoted.bottom)) return 81;
        }
        if(!send_button_hit(c,quoted)) return 83;
        POINT point{quoted.left+(quoted.right-quoted.left)/2,quoted.top+(quoted.bottom-quoted.top)/2};
        int rc=click_room_native_point(c,point,[&] { return send_button_hit(c,quoted); });
        if(rc) return rc==76?83:84;
        puts("send_attempted");
        return 0;
    }
    // A UIA Invoke does not click the composer. Use the same independent
    // UIA/MSAA/caret proof as draft verification, including uniqueness,
    // native-handle vetoes and focus ownership. No native-only fallback.
    DirectRoomEdit focused(c);
    if(!focused.find_in_tree(editor,list.get(),true,false) || !focused.uia_edit) return 85;
    const auto editor_ready=[&] {
        UIA_HWND native=nullptr;
        if(SUCCEEDED(focused.uia_edit->get_CurrentNativeWindowHandle(&native)) && native &&
           !native_composer_control_safe(reinterpret_cast<HWND>(native))) return false;
        return send_surface(c,editor,true) && focused.guard();
    };
    if(!editor_ready()) return 85;
    if(conflicting_name) return 89;
    if(!button) return zone_buttons?86:97;
    const int active=explicit_bool(button.get(),UIA_IsEnabledPropertyId);
    if(active==0 || !send_legacy_state_safe(button.get())) return 82;
    if(active!=1) return 87;
    if(!send_button_hit(c,observed,button.get())) return 83;
    auto invocation=pattern<IUIAutomationInvokePattern>(button.get(),UIA_InvokePatternId,IID_IUIAutomationInvokePattern);
    auto legacy=invocation?Ptr<IUIAutomationLegacyIAccessiblePattern>{}:send_legacy_action(button.get());
    int point_failure=98;
    const bool point=!invocation && !legacy && send_button_point(c,button.get(),observed,list.get(),&point_failure);
    if(!invocation && !legacy && !point) return point_failure;
    const char *transport=invocation?"uia":legacy?"uia_legacy":"uia_point";
    if(!probe && !EqualRect(&quoted,&observed)) return 83;
    if(!probe && (legacy_request!=bool(legacy) || point_request!=point)) return 99;
    if(!editor_ready()) return 85;
    if(!send_button_hit(c,observed,button.get()) || !physical_modifiers_idle()) return 83;
    if(probe) {
        std::printf("%s %ld,%ld,%ld,%ld\n",transport,observed.left,observed.top,observed.right,observed.bottom);
        return 0;
    }
    // Re-read the actual focused Edit at the native event boundary. A
    // Python preflight alone does not bind a body against manual input.
    // DirectRoomEdit::value rejects conflicting provider/native values;
    // only CRLF/LF equivalence is allowed, never Name or guessed text.
    const auto exact_body=[&] {
        if(!exact) return true;
        if(!editor_ready()) return false;
        auto actual=focused.value();
        const bool matches=room_text_matches(actual.get(),expected.text);
        if(actual) SecureZeroMemory(actual.get(),SysStringLen(actual.get())*sizeof(wchar_t));
        return matches && editor_ready() && physical_modifiers_idle();
    };
    if(invocation) {
        if(!exact_body()) return 104;
        if(FAILED(invocation->Invoke())) return 84;
    } else if(legacy) {
        // Do not switch to a click if a semantic dispatch is attempted.
        auto fresh_legacy=send_legacy_action(button.get());
        if(!fresh_legacy) return 99;
        if(!exact_body()) return 104;
        if(FAILED(fresh_legacy->DoDefaultAction())) return 84;
    } else {
        // Actual keyboard ownership is required immediately before the
        // single targeted click. The button itself may take focus on down;
        // only its exact same ownership/Name/geometry is required for up.
        if(!editor_ready() || !send_button_point(c,button.get(),observed,list.get())) return 98;
        POINT center{observed.left+(observed.right-observed.left)/2,
                     observed.top+(observed.bottom-observed.top)/2};
        bool before_down=true;
        int rc=click_room_native_point(c,center,[&] {
            if(!send_button_point(c,button.get(),observed,list.get())) return false;
            // The first callback precedes any down event; the second
            // protects the corresponding up even if down changed focus.
            // Never require the body to persist after a possible event.
            if(before_down) {
                if(!exact_body()) return false;
                before_down=false;
            }
            return true;
        });
        if(rc) return rc==76?98:84;
    }
    puts("send_attempted");
    return 0;
}

static int probe_room_composer_focus_facts(const Client &c,const wchar_t *encoded) {
    DirectRoomEdit editor{c};
    if(!c.expected_xid || !c.guard()) return 32;
    editor.find(encoded,false);
    const int proof=editor.focus_proof();
    const char *proof_names[]={"unavailable","uia","msaa","caret","win32"};
    auto value=proof?editor.value():String{};
    if(!c.guard()) return 32;
    printf("{\"candidate_count\":%d,\"eligible\":%s,\"focus_proof\":\"%s\",\"pointer\":\"%s\",\"value\":\"%s\"}\n",
           editor.candidate_count,editor.eligible?"true":"false",proof_names[proof],
           editor.pointer(),value?(SysStringLen(value.get())?"nonempty":"empty"):"unavailable");
    return 0;
}

static int check_room_keyboard_focus(const Client &c,const wchar_t *encoded) {
    DirectRoomEdit editor{c};
    if(!editor.find(encoded)) return 66;
    const char *names[]={"","focused_exact_uia","focused_exact_msaa","focused_exact_caret","focused_exact_win32"};
    const int proof=editor.focus_proof();
    if(!proof || !editor.guard()) return 66;
    puts(names[proof]);
    return 0;
}

static int direct_room_keys(const Client &c,const wchar_t *encoded) {
    DirectTextPipe payload;
    if(!payload.read()) return 90;
    DirectRoomEdit editor{c};
    if(!editor.find(encoded)) return 92;
    auto before=editor.value();
    if(!before || SysStringLen(before.get())) return 95; // known empty, never overwrite a draft
    return direct_unicode_keys(payload.text,false,[&] { return editor.guard(); });
}

// Multiline cannot safely use Unicode packets for LF: some composers
// interpret Return as Send. One independently verified targeted Edit setter
// only, no Enter/Shift+Enter/clipboard or keyboard fallback. 93 is a
// confirmed pre-write unavailable writer; 97-99 are uncertain/no replay.
static int direct_room_multiline(const Client &c,const wchar_t *encoded) {
    DirectTextPipe payload;
    if(!payload.read(512,true) || !wcschr(payload.text,L'\n')) return 90;
    DirectRoomEdit editor{c};
    if(!editor.find(encoded) || !editor.guard()) return 92;
    auto blank=[&](DirectRoomEdit &target) {
        auto value=target.value();
        return value && !SysStringLen(value.get()) && target.guard() && physical_modifiers_idle();
    };
    if(!blank(editor)) return 95;
    DirectRoomEdit fresh{c};
    // An element can be replaced underneath the same geometry; fresh
    // unique enumeration must agree with the original focused receiver.
    if(!fresh.find(encoded) || fresh.focus!=editor.focus || fresh.native_edit!=editor.native_edit ||
       !EqualRect(&fresh.rect,&editor.rect) || !editor.guard() || !fresh.guard()) return 95;
    if(fresh.native_edit) {
        // A concrete virtual/foreign/root widget never receives WM_SETTEXT.
        // Only an actual standard Win32 multiline Edit with the exact
        // focused same-room rectangle is a supported native writer.
        const HWND target=fresh.native_edit;
        const auto safe_native=[&] {
            wchar_t klass[24]{};
            RECT r{};
            const LONG_PTR style=GetWindowLongPtrW(target,GWL_STYLE);
            return target!=c.hwnd && room_owns_hwnd(c,target) &&
                fresh.guard() && fresh.focus==target && IsWindowUnicode(target) &&
                GetClassNameW(target,klass,ARRAYSIZE(klass)) && !_wcsicmp(klass,L"Edit") &&
                GetWindowRect(target,&r) && EqualRect(&r,&fresh.rect) &&
                (style&WS_CHILD) && (style&ES_MULTILINE) &&
                !(style&(WS_DISABLED|ES_PASSWORD|ES_READONLY)) &&
                native_composer_control_safe(target);
        };
        if(!safe_native()) return 93;
        const UINT io_flags=SMTO_ABORTIFHUNG|SMTO_BLOCK|SMTO_ERRORONEXIT;
        // The concrete native writer must independently prove its own
        // empty state; a virtual UIA empty value cannot substitute for it.
        const auto native_blank=[&] {
            wchar_t value[2]{};
            DWORD_PTR length=1,copied=1;
            return safe_native() &&
                SendMessageTimeoutW(target,WM_GETTEXTLENGTH,0,0,io_flags,150,&length) && !length &&
                SendMessageTimeoutW(target,WM_GETTEXT,ARRAYSIZE(value),
                    reinterpret_cast<LPARAM>(value),io_flags,150,&copied) && !copied && !value[0] &&
                safe_native();
        };
        // Windows standard EDIT stores line breaks in CRLF form. The
        // external canonical text remains exact LF on verified readback.
        wchar_t native_text[2049]{};
        size_t offset=0;
        for(const wchar_t *p=payload.text;*p;++p) {
            if(*p==L'\n') native_text[offset++]=L'\r';
            native_text[offset++]=*p;
        }
        if(!blank(fresh) || !native_blank() || !physical_modifiers_idle() || !safe_native()) {
            SecureZeroMemory(native_text,sizeof(native_text)); return 95;
        }
        DWORD_PTR receipt=0;
        const bool called=SendMessageTimeoutW(target,WM_SETTEXT,0,reinterpret_cast<LPARAM>(native_text),
            io_flags,400,&receipt);
        SecureZeroMemory(native_text,sizeof(native_text));
        if(!called || !receipt) return 97; // never retry a possibly processed setter
    } else {
        BOOL equal=FALSE;
        if(!editor.uia_edit || !fresh.uia_edit ||
           c.uia->CompareElements(editor.uia_edit.get(),fresh.uia_edit.get(),&equal)!=S_OK || !equal ||
           !fresh.observation_guard() ||
           explicit_bool(fresh.uia_edit.get(),UIA_IsPasswordPropertyId)!=0 ||
           positive_secure_edit(c,fresh.uia_edit.get(),fresh.rect)) return 93;
        auto writer=pattern<IUIAutomationValuePattern>(fresh.uia_edit.get(),UIA_ValuePatternId,IID_IUIAutomationValuePattern);
        BOOL read_only=TRUE;
        BSTR raw=nullptr;
        if(!writer || writer->get_CurrentIsReadOnly(&read_only)!=S_OK || read_only) return 93;
        const HRESULT status=writer->get_CurrentValue(&raw);
        String before(raw);
        if(status!=S_OK || !before) return 93;
        if(SysStringLen(before.get())) return 95;
        String requested(SysAllocString(payload.text));
        if(!requested || !blank(fresh) || !fresh.observation_guard() ||
           writer->get_CurrentIsReadOnly(&read_only)!=S_OK || read_only) return 95;
        // Recheck direct writer's Value after all other proof reads.
        raw=nullptr;
        const HRESULT check=writer->get_CurrentValue(&raw);
        String current(raw);
        if(check!=S_OK || !current || SysStringLen(current.get()) ||
           !editor.guard() || !fresh.guard() || !physical_modifiers_idle()) return 95;
        // One local automation value mutation. There is no action on a
        // button, no focus movement, and no Return-key event.
        const HRESULT wrote=writer->SetValue(requested.get());
        SecureZeroMemory(requested.get(),SysStringLen(requested.get())*sizeof(wchar_t));
        if(wrote!=S_OK) return 97;
    }
    for(int i=0;i<5;++i) {
        if(!fresh.guard()) return 98;
        auto actual=fresh.value();
        if(actual && room_text_matches(actual.get(),payload.text) && fresh.guard()) return 0;
        Sleep(45);
    }
    return 98;
}

static int read_room_draft(const Client &c,const wchar_t *encoded) {
    DirectRoomEdit editor{c};
    if(!editor.find(encoded)) return 92;
    auto text=editor.value();
    if(!text || SysStringLen(text.get())!=wcslen(text.get()) ||
       (SysStringLen(text.get()) && !valid_direct_text(text.get(),512,true)) || !editor.guard()) return 95;
    // Read-only, exact active composer; returned exclusively to the private
    // verifier, never emitted by production endpoint or diagnostic logger.
    write_bubble_string(text);
    std::putchar('\n');
    return 0;
}

// A separately reviewed, fixed test for the configured self or exact heart room.
// These modes never serve generic
// input or sending. The authenticated caller binds a fresh human-reviewed
// frame; the native receiver still independently proves exact keyboard focus.
static constexpr wchar_t reviewed_self_text[]=L"테스트 전달";
static constexpr wchar_t reviewed_heart_title[]=L"내사랑🩷";
static bool reviewed_heart_target(const Client &c) {
    return c.title && !wcscmp(c.title,reviewed_heart_title);
}
static bool reviewed_self_owner(const Client &c) {
    if(!c.title || !c.expected_xid || !c.guard()) return false;
    if(reviewed_heart_target(c)) return true;
    wchar_t configured[128]{};
    const DWORD length=GetEnvironmentVariableW(L"KAKAO_WEB_AUTO_SELF_CHAT_NAME",configured,ARRAYSIZE(configured));
    return length>0 && length<ARRAYSIZE(configured) && !wcscmp(c.title,configured);
}
static bool reviewed_room_kind_allowed(const Client &c,const RoomKindEvidence &evidence) {
    if(!reviewed_heart_target(c)) return true; // Existing configured-self behavior unchanged.
    return !evidence.conflict && evidence.kind!=RoomKind::group && evidence.kind!=RoomKind::self;
}
static const char *reviewed_room_kind_label(const RoomKindEvidence &evidence) {
    if(evidence.conflict) return "conflict";
    switch(evidence.kind) {
        case RoomKind::direct:return "one_to_one";
        case RoomKind::group:return "group";
        case RoomKind::self:return "self";
        default:return "unknown";
    }
}
static constexpr const char *review_source_names[]={
    "uia_current_name","uia_name_property","uia_value_property","uia_value_pattern",
    "uia_text","legacy_name","legacy_value","msaa_value","win32_value","child_name"
};
struct ReviewedComposer {
    DirectRoomEdit editor;
    std::array<BubbleProvider,10> sources{};
    Ptr<IUIAutomationElement> button;
    RECT button_rect{};
    int button_count=0,enabled=-1;
    const char *msaa_path="no_focus";
    const char *win32_path="no_handle";
    HRESULT value_hr=E_PENDING, document_hr=E_PENDING;
    const char *text_path="none";
    explicit ReviewedComposer(const Client &c):editor(c) {}

    // Called by the explicit composer diagnostic only. Never reuse a
    // display-only handle or MSAA value for an input or send decision.
    bool read_msaa_root() {
        if(!editor.observation_guard()) return false;
        MsaaTextIndex index(&editor.rect);
        BubbleProvider unused,value;
        index.read(editor.c,editor.rect,true,unused,value);
        if(!editor.observation_guard()) return false;
        msaa_path=!index.complete?"incomplete":index.candidates.empty()?"no_match":
                  index.candidates.size()>1?"ambiguous":"root";
        if(!strcmp(value.status,"unsafe")) return true;
        sources[7]=std::move(value);
        return true;
    }

    bool read_win32(bool diagnostic) {
        HWND handle=editor.native_edit;
        if(handle) win32_path="native";
        if(diagnostic && editor.uia_edit) {
            if(!editor.observation_guard()) return false;
            ComposerScan scan{editor.c};
            scan.diagnostic_rect=&editor.rect;
            EnumChildWindows(editor.c.hwnd,find_native_composer,reinterpret_cast<LPARAM>(&scan));
            if(scan.ambiguous) { win32_path="ambiguous"; return true; }
            if(handle && handle!=scan.found) return false;
            if(!handle && scan.found) win32_path="exact_rect";
            handle=scan.found;
        }
        if(!handle) return true;
        const auto valid=[&] {
            RECT now{};
            return editor.observation_guard() && room_owns_hwnd(editor.c,handle) &&
                   native_composer_control_safe(handle) && GetWindowRect(handle,&now) &&
                   EqualRect(&now,&editor.rect);
        };
        if(diagnostic && !valid()) return false;
        wchar_t buffer[2049]{};
        DWORD_PTR length=0,copied=0;
        const UINT flags=SMTO_ABORTIFHUNG|SMTO_BLOCK|SMTO_ERRORONEXIT;
        if(SendMessageTimeoutW(handle,WM_GETTEXTLENGTH,0,0,flags,150,&length) &&
           length<ARRAYSIZE(buffer) &&
           SendMessageTimeoutW(handle,WM_GETTEXT,ARRAYSIZE(buffer),reinterpret_cast<LPARAM>(buffer),flags,150,&copied) &&
           copied==length && copied==wcslen(buffer))
            provider_name_bstr(sources[8],S_OK,SysAllocStringLen(buffer,UINT(copied)));
        SecureZeroMemory(buffer,sizeof(buffer));
        return !diagnostic || valid();
    }
    template<class T> static Ptr<T> composer_pattern(IUIAutomationElement *element,
                                                  PATTERNID id,const IID &iid,bool diagnostic) {
        return diagnostic ? reviewed_pattern<T>(element,id,iid) : pattern<T>(element,id,iid);
    }

    HRESULT property(BubbleProvider &p,IUIAutomationElement *e,PROPERTYID prop) {
        VARIANT v; VariantInit(&v);
        const HRESULT hr=e->GetCurrentPropertyValueEx(prop,TRUE,&v);
        if(hr==S_OK && V_VT(&v)==VT_BSTR && V_BSTR(&v))
            provider_name_bstr(p,hr,SysAllocStringLen(V_BSTR(&v),SysStringLen(V_BSTR(&v))));
        else if(hr==S_OK && V_VT(&v)!=VT_UNKNOWN && V_VT(&v)!=VT_EMPTY && V_VT(&v)!=VT_NULL)
            p.status="rejected";
        VariantClear(&v);
        return hr;
    }
    bool collect(const wchar_t *encoded,bool read_only=false) {
        if(!editor.find(encoded,!read_only,read_only) || (read_only && !editor.observation_guard())) return false;
        const Client &c=editor.c;
        auto *e=editor.uia_edit.get();
        if(e) {
            auto legacy=composer_pattern<IUIAutomationLegacyIAccessiblePattern>(e,UIA_LegacyIAccessiblePatternId,IID_IUIAutomationLegacyIAccessiblePattern,read_only);
            DWORD state=0;
            const bool legacy_state=legacy && legacy->get_CurrentState(&state)==S_OK;
            if(read_only && legacy_state && (state&(STATE_SYSTEM_PROTECTED|STATE_SYSTEM_READONLY|
                    STATE_SYSTEM_UNAVAILABLE|STATE_SYSTEM_INVISIBLE|STATE_SYSTEM_OFFSCREEN))) return false;
            BSTR raw=nullptr;
            auto hr=e->get_CurrentName(&raw); provider_name_bstr(sources[0],hr,raw);
            property(sources[1],e,UIA_NamePropertyId);
            value_hr=property(sources[2],e,UIA_ValueValuePropertyId);
            auto value=composer_pattern<IUIAutomationValuePattern>(e,UIA_ValuePatternId,IID_IUIAutomationValuePattern,read_only);
            BOOL readonly=FALSE;
            if(read_only && value && value->get_CurrentIsReadOnly(&readonly)==S_OK && readonly) return false;
            if(value) { raw=nullptr; hr=value->get_CurrentValue(&raw); provider_name_bstr(sources[3],hr,raw); }
            auto tp=composer_pattern<IUIAutomationTextPattern>(e,UIA_TextPatternId,IID_IUIAutomationTextPattern,read_only);
            IUIAutomationTextRange *range_raw=nullptr;
            if(tp && tp->get_DocumentRange(&range_raw)==S_OK && range_raw) {
                Ptr<IUIAutomationTextRange> range(range_raw);
                IUIAutomationElement *owner_raw=nullptr;
                if(range->GetEnclosingElement(&owner_raw)==S_OK && owner_raw) {
                    Ptr<IUIAutomationElement> owner_element(owner_raw);
                    BOOL equal=FALSE;
                    if(c.uia->CompareElements(owner_element.get(),e,&equal)==S_OK && equal) {
                        raw=nullptr; hr=range->GetText(2049,&raw);
                        if(hr==S_OK && raw && SysStringLen(raw) && !range_within_bubble(range.get(),editor.rect)) {
                            SysFreeString(raw); sources[4].status="rejected";
                        } else provider_name_bstr(sources[4],hr,raw);
                    }
                }
            }
            if(sources[4].data) text_path="text_pattern";
            else if(!strcmp(sources[4].status,"unavailable") && editor.observation_guard()) {
                document_hr=property(sources[4],e,edit_document_property);
                if(sources[4].data) text_path="provider_document";
                if(!editor.observation_guard()) return false;
            }
            if(legacy_state && !(state&STATE_SYSTEM_PROTECTED)) {
                raw=nullptr; hr=legacy->get_CurrentName(&raw); provider_name_bstr(sources[5],hr,raw);
                raw=nullptr; hr=legacy->get_CurrentValue(&raw); provider_name_bstr(sources[6],hr,raw);
            }
            raw=nullptr;
            if(editor.focus) msaa_path="focus";
            if(editor.focus && focused_by_msaa(c,editor.focus,editor.rect,&raw)) provider_name_bstr(sources[7],S_OK,raw);
            else SysFreeString(raw);
        }
        if(!read_win32(read_only)) return false;
        if(read_only && e && !strcmp(value_state(L""),"unavailable") && !read_msaa_root()) return false;
        auto tree=all_controls(c);
        const int n=count(tree.get());
        if(n<0) return false;
        int children=0;
        Ptr<IUIAutomationElement> read_child;
        RECT read_child_rect{};
        bool read_child_safe=true;
        for(int i=0;i<n;++i) {
            auto item=at(tree.get(),i); RECT r{}; CONTROLTYPEID role=0;
            if(!item || item->get_CurrentBoundingRectangle(&r)!=S_OK || item->get_CurrentControlType(&role)!=S_OK ||
               !scoped_diagnostic_name_member(c,item.get(),r)) continue;
            RECT overlap{};
            if(read_only && role==UIA_EditControlTypeId && IntersectRect(&overlap,&r,&editor.rect) &&
               (login_password_kind(item.get())!=0 || positive_secure_edit(c,item.get(),r)))
                read_child_safe=false;
            if(role==UIA_ButtonControlTypeId && room_send_zone(c,editor.rect,r) && exact_send_name(item.get())) {
                ++button_count; enabled=explicit_bool(item.get(),UIA_IsEnabledPropertyId);
                button_rect=r; button=std::move(item);
            } else if(role==UIA_TextControlTypeId && r.left>=editor.rect.left && r.top>=editor.rect.top &&
                      r.right<=editor.rect.right && r.bottom<=editor.rect.bottom &&
                      explicit_bool(item.get(),UIA_IsPasswordPropertyId)!=1) {
                ++children;
                if(children==1) {
                    if(read_only) {read_child=std::move(item); read_child_rect=r;}
                    else provider_name_property(sources[9],item.get());
                }
            }
        }
        if(read_only && children==1 && read_child_safe && read_child &&
           login_password_kind(read_child.get())==0 && !positive_secure_edit(c,read_child.get(),read_child_rect) &&
           editor.observation_guard()) {
            RECT fresh{};
            if(read_child->get_CurrentBoundingRectangle(&fresh)==S_OK && EqualRect(&fresh,&read_child_rect) &&
               explicit_bool(read_child.get(),UIA_IsOffscreenPropertyId)!=1) {
                provider_name_property(sources[9],read_child.get());
                if(!strcmp(sources[9].status,"unavailable")) {
                    BSTR label=nullptr;
                    const auto hr=read_child->get_CurrentName(&label);
                    provider_name_bstr(sources[9],hr,label);
                }
            }
        }
        if(children!=1) sources[9]=BubbleProvider{};
        if(button_count!=1) {button.reset(); enabled=-1;}
        return read_only?editor.observation_guard():editor.guard();
    }
    const char *value_state(const wchar_t *expected=reviewed_self_text) const {
        BSTR prior=nullptr;
        // Names and static labels are observations, not actual draft values.
        for(int i:{2,3,4,6,7,8}) {
            const auto &p=sources[i];
            if(!strcmp(p.status,"rejected") || !strcmp(p.status,"conflict")) return "conflict";
            if(!p.data) continue;
            if(prior && !identical_name_bstr(prior,p.data.get())) return "conflict";
            prior=p.data.get();
        }
        return !prior?"unavailable":!SysStringLen(prior)?"empty":same(prior,expected)?"exact":"different";
    }
    bool send_guard() const {
        RECT now{}; CONTROLTYPEID role=0;
        return editor.guard() && button_count==1 && button && enabled==1 &&
            button->get_CurrentBoundingRectangle(&now)==S_OK && EqualRect(&now,&button_rect) &&
            scoped_diagnostic_name_member(editor.c,button.get(),now) &&
            button->get_CurrentControlType(&role)==S_OK && role==UIA_ButtonControlTypeId &&
            exact_send_name(button.get()) && explicit_bool(button.get(),UIA_IsEnabledPropertyId)==1 &&
            physical_modifiers_idle();
    }
};

// Numeric draft QA has no send capability, arbitrary text, selection or
// clipboard fallback. A targeted writer must positively read the same value
// and possess a stable identity before the first key. Missing Value is not
// evidence of empty, nor may pixels authorize deletion.
static bool draft_qa_number(const wchar_t *value);

struct DraftQaWriter {
    using NumericEdit=HRESULT (WINAPI *)(IUIAutomationElement *,ULONG,BSTR,LONG,LONG *);
    NumericEdit numeric=nullptr;
    LONG fragment=0;

    bool numeric_edit(DirectRoomEdit &editor,LONG clear_id) const {
        LONG observed=0;
        return numeric && fragment && value && editor.guard() && editor.observation_guard() &&
            numeric(editor.uia_edit.get(),HandleToULong(editor.c.hwnd),value.get(),clear_id,&observed)==S_OK &&
            observed==fragment && editor.guard();
    }

    bool locate_document(DirectRoomEdit &editor) {
        // The first call is always read-only. Wine independently checks Qt's
        // writable Value provider and the exact document in the same process.
        HMODULE library=GetModuleHandleW(L"uiautomationcore.dll");
        if(!library || !editor.observation_guard()) return false;
        auto proc=GetProcAddress(library,"WineUiaNumericEdit");
        static_assert(sizeof(proc)==sizeof(numeric));
        std::memcpy(&numeric,&proc,sizeof(proc));
        value=edit_document(editor.uia_edit.get());
        if(!numeric || !value || SysStringLen(value.get())!=wcslen(value.get()) ||
           (SysStringLen(value.get()) && !draft_qa_number(value.get())) || !editor.guard()) return false;
        if(numeric(editor.uia_edit.get(),HandleToULong(editor.c.hwnd),value.get(),0,&fragment)!=S_OK ||
           !fragment || !editor.guard()) return false;
        anchor=L"q:"+std::to_wstring(HandleToULong(editor.c.hwnd))+L","+std::to_wstring(fragment);
        return true;
    }

    HWND native=nullptr;
    Ptr<IUIAutomationValuePattern> uia;
    std::wstring anchor;
    String value;

    bool locate(DirectRoomEdit &editor) {
        if(!editor.guard()) return false;
        if(editor.native_edit) {
            const HWND handle=editor.native_edit;
            wchar_t buf[2049]{};
            DWORD_PTR length=0,copied=0;
            const UINT flags=SMTO_ABORTIFHUNG|SMTO_BLOCK|SMTO_ERRORONEXIT;
            if(SendMessageTimeoutW(handle,WM_GETTEXTLENGTH,0,0,flags,150,&length) &&
               length<ARRAYSIZE(buf) &&
               SendMessageTimeoutW(handle,WM_GETTEXT,ARRAYSIZE(buf),reinterpret_cast<LPARAM>(buf),flags,150,&copied) &&
               length==copied && copied==wcslen(buf)) {
                value.reset(SysAllocStringLen(buf,UINT(copied)));
                native=handle;
                anchor=L"n:"+std::to_wstring(static_cast<unsigned long long>(reinterpret_cast<uintptr_t>(handle)));
            }
            SecureZeroMemory(buf,sizeof(buf));
            // Do not switch writers if a concrete native Edit disagrees.
            return value && editor.guard();
        }
        if(!editor.uia_edit) return false;
        uia=pattern<IUIAutomationValuePattern>(editor.uia_edit.get(),UIA_ValuePatternId,IID_IUIAutomationValuePattern);
        BOOL read_only=TRUE;
        BSTR raw=nullptr;
        if(!uia) return locate_document(editor);
        if(uia->get_CurrentIsReadOnly(&read_only)!=S_OK || read_only ||
           uia->get_CurrentValue(&raw)!=S_OK || !raw) {
            SysFreeString(raw); return false;
        }
        value.reset(raw);
        SAFEARRAY *id=nullptr;
        if(editor.uia_edit->GetRuntimeId(&id)!=S_OK || !id) {
            if(id) SafeArrayDestroy(id);
            return false;
        }
        LONG lo=0,hi=-1;
        VARTYPE type=VT_EMPTY;
        const bool valid=SafeArrayGetDim(id)==1 && SafeArrayGetVartype(id,&type)==S_OK && type==VT_I4 &&
            SafeArrayGetLBound(id,1,&lo)==S_OK && SafeArrayGetUBound(id,1,&hi)==S_OK &&
            lo>=0 && hi>=lo && hi-lo<32;
        bool read=valid;
        if(valid) {
            anchor=L"u:";
            for(LONG i=lo;i<=hi;++i) {
                LONG part=0;
                if(SafeArrayGetElement(id,&i,&part)!=S_OK) {read=false;break;}
                if(i!=lo) anchor+=L",";
                anchor+=std::to_wstring(part);
            }
        }
        SafeArrayDestroy(id);
        return read && !anchor.empty() && editor.guard();
    }

    bool clear(DirectRoomEdit &editor, const wchar_t *expected) {
        DraftQaWriter fresh;
        if(!fresh.locate(editor) || fresh.anchor!=anchor || !same(fresh.value.get(),expected) ||
           !editor.guard() || !physical_modifiers_idle()) return false;
        if(fresh.numeric) {
            return draft_qa_number(expected) && fresh.fragment==fragment &&
                fresh.numeric_edit(editor,fresh.fragment);
        }
        // Only these concrete, independently rebound targeted setters are
        // permitted. Never emit Backspace, Ctrl+A, Return or a button action.
        if(fresh.native) {
            DWORD_PTR result=0;
            const UINT flags=SMTO_ABORTIFHUNG|SMTO_BLOCK|SMTO_ERRORONEXIT;
            return editor.guard() &&
                SendMessageTimeoutW(fresh.native,WM_SETTEXT,0,reinterpret_cast<LPARAM>(L""),flags,300,&result) &&
                result && editor.guard();
        }
        String empty(SysAllocString(L""));
        return empty && fresh.uia && editor.guard() && fresh.uia->SetValue(empty.get())==S_OK && editor.guard();
    }
};

static bool draft_qa_number(const wchar_t *value) {
    if(!value || !*value) return false;
    const size_t n=wcslen(value);
    if(n<1 || n>3 || value[0]==L'0' || wcsspn(value,L"0123456789")!=n) return false;
    const long number=wcstol(value,nullptr,10);
    return number>=1 && number<=100;
}

static const char *draft_qa_uia_state(const ReviewedComposer &review,const wchar_t *expected) {
    BSTR prior=nullptr;
    for(int i:{2,3,4}) {
        const auto &p=review.sources[i];
        if(!strcmp(p.status,"rejected") || !strcmp(p.status,"conflict")) return "conflict";
        if(!p.data) continue;
        if(prior && !identical_name_bstr(prior,p.data.get())) return "conflict";
        prior=p.data.get();
    }
    return !prior?"unavailable":!SysStringLen(prior)?"empty":same(prior,expected)?"exact":"different";
}

static int draft_qa_operation(const Client &c,const wchar_t *mode,const wchar_t *encoded) {
    DirectTextPipe payload;
    if(!payload.read(512)) return 90;
    wchar_t *sep=wcschr(payload.text,L'|');
    const bool probe=!wcscmp(mode,L"draft_qa_probe");
    if(probe!=(sep==nullptr)) return 90;
    if(sep) { *sep++=0; if(!*sep || wcslen(sep)>400) return 90; }
    if(!draft_qa_number(payload.text) || !c.expected_xid || !c.guard()) return 90;
    ReviewedComposer review(c);
    if(!review.collect(encoded) || !review.editor.guard()) return 92;
    const char *state=review.value_state(payload.text);
    DraftQaWriter writer;
    const bool have=writer.locate(review.editor);
    const bool agrees=have && (( !strcmp(state,"empty") && same(writer.value.get(),L"")) ||
                               ( !strcmp(state,"exact") && same(writer.value.get(),payload.text)));
    if(probe) {
        // Private server receipt: only an opaque internal writer anchor and
        // state labels. Even unexpected draft content is never emitted.
        printf("{\"value_state\":\"%s\",\"uia_state\":\"%s\",\"send_button_count\":%d,\"send_enabled\":%s,\"writer\":",
               state,draft_qa_uia_state(review,payload.text),review.button_count,review.enabled==1?"true":review.enabled==0?"false":"null");
        if(agrees) {
            putchar('"');
            for(wchar_t ch:writer.anchor) putchar(static_cast<char>(ch));
            putchar('"');
        } else printf("null");
        printf("}\n");
        return review.editor.guard()?0:92;
    }
    if(!agrees || writer.anchor!=sep || !review.editor.guard() || review.button_count!=1) return 95;
    if(!wcscmp(mode,L"draft_qa_redraw")) {
        // A targeted paint request only; it cannot change focus or draft.
        return RedrawWindow(c.hwnd,nullptr,nullptr,RDW_INVALIDATE|RDW_UPDATENOW|RDW_ALLCHILDREN) && review.editor.guard()?0:98;
    }
    if(!wcscmp(mode,L"draft_qa_type")) {
        if(strcmp(state,"empty") || review.enabled!=0 || !physical_modifiers_idle()) return 95;
        // Re-read exact writer and native focus immediately before attempting keys.
        DraftQaWriter fresh;
        if(!fresh.locate(review.editor) || fresh.anchor!=writer.anchor ||
           !same(fresh.value.get(),L"") || !review.editor.guard()) return 95;
        const int rc=direct_unicode_keys(payload.text,false,[&]{return review.editor.guard();});
        if(!rc) puts("qa_keys_attempted");
        return rc;
    }
    if(!wcscmp(mode,L"draft_qa_clear")) {
        if(strcmp(state,"exact") || review.enabled!=1) return 95;
        // The only deletion target is an independently verified exact test
        // number in the very same concrete Edit, not an inferred OCR value.
        if(!writer.clear(review.editor,payload.text)) return 98;
        puts("qa_clear_attempted");
        return 0;
    }
    return 90;
}

// Read only the unique footer Pane/Group overlapping the exact composer.
// Wine may not implement TreeWalker; these are independently bound root
// descendants and geometry candidates, not assumed parent links or actions.
struct ComposerContainerRead {
    CONTROLTYPEID role=0;
    RECT rect{};
    const char *state="missing";
    std::array<BubbleProvider,7> sources{};
};
static bool contains_composer_rect(const RECT &outer,const RECT &inner) {
    return outer.left<=inner.left && outer.top<=inner.top &&
        outer.right>=inner.right && outer.bottom>=inner.bottom;
}
static ComposerContainerRead inspect_composer_container(ReviewedComposer &review,CONTROLTYPEID wanted) {
    ComposerContainerRead result; result.role=wanted;
    const Client &c=review.editor.c; const RECT edit=review.editor.rect;
    auto tree=all_controls(c); const int n=count(tree.get());
    if(n<0 || !review.editor.observation_guard()) {result.state="unavailable"; return result;}
    Ptr<IUIAutomationElement> selected; int matched=0;
    const LONG h=c.bounds.bottom-c.bounds.top;
    for(int i=0;i<n;++i) {
        auto item=at(tree.get(),i); RECT r{}; CONTROLTYPEID role=0;
        if(!item || item->get_CurrentControlType(&role)!=S_OK || role!=wanted ||
           item->get_CurrentBoundingRectangle(&r)!=S_OK || !contains_composer_rect(r,edit) ||
           r.top<c.bounds.top+h*60/100 || r.bottom>c.bounds.bottom ||
           !scoped_diagnostic_name_member(c,item.get(),r)) continue;
        ++matched; result.rect=r; selected=std::move(item);
    }
    if(matched!=1) {result.state=matched?"ambiguous":"missing"; return result;}
    auto *e=selected.get(); const RECT r=result.rect;
    const auto safe=[&] {
        RECT fresh{}; CONTROLTYPEID actual=0;
        if(!review.editor.observation_guard() || !scoped_diagnostic_name_member(c,e,r) ||
           e->get_CurrentBoundingRectangle(&fresh)!=S_OK || !EqualRect(&fresh,&r) ||
           e->get_CurrentControlType(&actual)!=S_OK || actual!=wanted ||
           explicit_bool(e,UIA_IsPasswordPropertyId)==1 || positive_secure_edit(c,e,r)) return false;
        // Never query a container that also includes an unknown or protected
        // Edit. Only a verified chat's normal footer is eligible.
        for(int i=0;i<n;++i) {
            auto item=at(tree.get(),i); RECT child{}; CONTROLTYPEID role=0;
            RECT overlap{};
            if(item && item->get_CurrentControlType(&role)==S_OK && role==UIA_EditControlTypeId &&
               item->get_CurrentBoundingRectangle(&child)==S_OK && IntersectRect(&overlap,&r,&child) &&
               (login_password_kind(item.get())!=0 || positive_secure_edit(c,item.get(),child))) return false;
        }
        return review.editor.observation_guard();
    };
    if(!safe()) {result.state="protected_or_changed"; return result;}
    BSTR raw=nullptr;
    auto hr=e->get_CurrentName(&raw); provider_name_bstr(result.sources[0],hr,raw);
    review.property(result.sources[1],e,UIA_NamePropertyId);
    review.property(result.sources[2],e,UIA_ValueValuePropertyId);
    auto value=pattern<IUIAutomationValuePattern>(e,UIA_ValuePatternId,IID_IUIAutomationValuePattern);
    if(value) {raw=nullptr; hr=value->get_CurrentValue(&raw); provider_name_bstr(result.sources[3],hr,raw);}
    auto tp=pattern<IUIAutomationTextPattern>(e,UIA_TextPatternId,IID_IUIAutomationTextPattern);
    IUIAutomationTextRange *range_raw=nullptr;
    if(tp && tp->get_DocumentRange(&range_raw)==S_OK && range_raw) {
        Ptr<IUIAutomationTextRange> range(range_raw); IUIAutomationElement *owner_raw=nullptr;
        if(range->GetEnclosingElement(&owner_raw)==S_OK && owner_raw) {
            Ptr<IUIAutomationElement> enclosing(owner_raw); BOOL equal=FALSE;
            if(c.uia->CompareElements(enclosing.get(),e,&equal)==S_OK && equal) {
                raw=nullptr; hr=range->GetText(2049,&raw);
                if(hr==S_OK && raw && SysStringLen(raw) && !range_within_bubble(range.get(),r)) {
                    SysFreeString(raw); result.sources[4].status="rejected";
                } else provider_name_bstr(result.sources[4],hr,raw);
            }
        }
    }
    auto legacy=pattern<IUIAutomationLegacyIAccessiblePattern>(e,UIA_LegacyIAccessiblePatternId,IID_IUIAutomationLegacyIAccessiblePattern);
    DWORD state=0;
    if(legacy && legacy->get_CurrentState(&state)==S_OK && !(state&STATE_SYSTEM_PROTECTED)) {
        raw=nullptr; hr=legacy->get_CurrentName(&raw); provider_name_bstr(result.sources[5],hr,raw);
        raw=nullptr; hr=legacy->get_CurrentValue(&raw); provider_name_bstr(result.sources[6],hr,raw);
    }
    if(!safe()) {result.sources={};result.state="protected_or_changed";return result;}
    result.state="read"; return result;
}
static void write_composer_container(const ComposerContainerRead &read) {
    printf("{\"role\":%ld,\"state\":\"%s\",\"rect\":",static_cast<long>(read.role),read.state);
    if(!strcmp(read.state,"read")) printf("[%ld,%ld,%ld,%ld]",read.rect.left,read.rect.top,read.rect.right,read.rect.bottom);
    else printf("null");
    printf(",\"sources\":[");
    if(!strcmp(read.state,"read")) for(size_t i=0;i<read.sources.size();++i) {
        const auto &p=read.sources[i]; const char *status=!strcmp(p.status,"type_mismatch")?"rejected":p.status;
        printf("%s{\"source\":\"%s\",\"status\":\"%s\",\"length\":%d,\"text\":",i?",":"",review_source_names[i],status,p.length);
        write_bubble_string(p.data); putchar('}');
    }
    printf("]}");
}

// Stage only. This optional second observation is never a draft or action proof.
static int edit_probe_stage(IUIAutomationElement *element, PROPERTYID property) {
    if(!element) return 0;
    VARIANT v; VariantInit(&v);
    int stage=0;
    if(element->GetCurrentPropertyValueEx(property,TRUE,&v)==S_OK && V_VT(&v)==VT_I4 &&
       V_I4(&v)>=1 && V_I4(&v)<=8) stage=V_I4(&v);
    VariantClear(&v);
    return stage;
}

// Called only by the explicitly authenticated UIA composer diagnosis; no
// key, click, focus, clipboard, resize or send operation is possible here.
static int inspect_room_composer_sources(const Client &c,const wchar_t *encoded) {
    ReviewedComposer review(c);
    if(!review.collect(encoded,true) || !review.editor.observation_guard()) return 92;
    const char *proof_names[]={"unavailable","uia","msaa","caret","win32"};
    const int proof=review.editor.focus_proof();
    const char *state=review.value_state(L""); // different = a nonempty value, not a failed comparison
    int value_stage=0,document_stage=0;
    if(!strcmp(state,"unavailable") && review.editor.observation_guard()) {
        value_stage=edit_probe_stage(review.editor.uia_edit.get(),51002);
        document_stage=edit_probe_stage(review.editor.uia_edit.get(),51003);
        if(!review.editor.observation_guard()) return 92;
    }
    const auto pane=inspect_composer_container(review,UIA_PaneControlTypeId);
    const auto group=inspect_composer_container(review,UIA_GroupControlTypeId);
    if(!review.editor.observation_guard()) return 92;
    printf("{\"candidate_count\":%d,\"eligible\":true,\"focus_proof\":\"%s\",\"pointer\":\"%s\",\"value_state\":\"%s\",\"room_kind\":\"unknown\",\"sources\":[",
           review.editor.candidate_count,proof_names[proof],review.editor.pointer(),state);
    for(size_t i=0;i<review.sources.size();++i) {
        const auto &p=review.sources[i];
        const char *status=!strcmp(p.status,"type_mismatch")?"rejected":p.status;
        printf("%s{\"source\":\"%s\",\"status\":\"%s\",\"length\":%d,\"text\":",i?",":"",review_source_names[i],status,p.length);
        write_bubble_string(p.data); putchar('}');
    }
    printf("],\"read_paths\":{\"msaa\":\"%s\",\"win32\":\"%s\"}",review.msaa_path,review.win32_path);
    printf(",\"send_button_count\":%d,\"send_enabled\":%s,\"containers\":[",review.button_count,
           review.enabled==1?"true":review.enabled==0?"false":"null");
    write_composer_container(pane);putchar(',');write_composer_container(group);
    printf("],\"probe_stages\":[%d,%d]",value_stage,document_stage);
    printf(",\"provider_calls\":{\"value_hr\":%ld,\"document_hr\":%ld,\"text_path\":\"%s\"}}\n",
           static_cast<long>(review.value_hr),static_cast<long>(review.document_hr),review.text_path);
    return review.editor.observation_guard()?0:92;
}

static int self_review_operation(const Client &c,const wchar_t *mode,const wchar_t *encoded) {
    const bool generic=!wcscmp(mode,L"inspect_current_review_composer") ||
        !wcscmp(mode,L"current_review_keys") || !wcscmp(mode,L"current_review_send");
    DirectTextPipe payload;
    if(generic && !payload.read()) return 90;
    const wchar_t *expected=generic?payload.text:reviewed_self_text;
    const auto owner_guard=[&] {return generic?(c.title && c.expected_xid && c.guard()):reviewed_self_owner(c);};
    if(!owner_guard()) return 90;
    RoomKindEvidence room_kind;
    if((generic || reviewed_heart_target(c)) && inspect_room_kind(c,&room_kind)) return 92;
    if(generic && room_kind.conflict) return 90;
    if(!generic && wcscmp(mode,L"inspect_self_review_composer") && !reviewed_room_kind_allowed(c,room_kind)) return 90;
    ReviewedComposer review(c);
    if(!review.collect(encoded) || !review.editor.guard()) return 92;
    const char *state=review.value_state(expected);
    if(!wcscmp(mode,L"inspect_self_review_composer") || !wcscmp(mode,L"inspect_current_review_composer")) {
        const char *proof_names[]={"unavailable","uia","msaa","caret","win32"};
        const int proof=review.editor.focus_proof();
        if(!proof || !review.editor.guard()) return 92;
        printf("{\"candidate_count\":%d,\"eligible\":true,\"focus_proof\":\"%s\",\"pointer\":\"%s\",\"value_state\":\"%s\",\"room_kind\":\"%s\",\"sources\":[",
            review.editor.candidate_count,proof_names[proof],review.editor.pointer(),state,reviewed_room_kind_label(room_kind));
        for(size_t i=0;i<review.sources.size();++i) {
            const auto &p=review.sources[i];
            const char *status=!strcmp(p.status,"type_mismatch")?"rejected":p.status;
            printf("%s{\"source\":\"%s\",\"status\":\"%s\",\"length\":%d,\"text\":",i?",":"",review_source_names[i],status,p.length);
            write_bubble_string(p.data); putchar('}');
        }
        printf("],\"send_button_count\":%d,\"send_enabled\":%s}\n",review.button_count,
            review.enabled==1?"true":review.enabled==0?"false":"null");
        return c.guard()?0:32;
    }
    if(!wcscmp(mode,L"self_review_keys") || !wcscmp(mode,L"current_review_keys")) {
        if(strcmp(state,"empty") && strcmp(state,"unavailable")) return 95;
        if((generic || reviewed_heart_target(c)) &&
           (inspect_room_kind(c,&room_kind) || (generic?room_kind.conflict:!reviewed_room_kind_allowed(c,room_kind)))) return 90;
        const int rc=direct_unicode_keys(expected,false,[&] {return owner_guard() && review.editor.guard();});
        if(!rc) puts("keys_attempted");
        return rc;
    }
    if(wcscmp(mode,L"self_review_send") && wcscmp(mode,L"current_review_send")) return 90;
    if(strcmp(state,"exact") && strcmp(state,"unavailable")) return 95;
    if(!review.button_count) return 80;
    if(review.button_count!=1) return 81;
    if(review.enabled!=1) return 82;
    if(!review.send_guard() || !owner_guard()) return 83;
    auto invoke_pattern=pattern<IUIAutomationInvokePattern>(review.button.get(),UIA_InvokePatternId,IID_IUIAutomationInvokePattern);
    if((generic || reviewed_heart_target(c)) &&
       (inspect_room_kind(c,&room_kind) || (generic?room_kind.conflict:!reviewed_room_kind_allowed(c,room_kind)))) return 90;
    if(!review.send_guard() || !owner_guard()) return 83;
    if(invoke_pattern) {
        if(FAILED(invoke_pattern->Invoke())) return 84;
    } else {
        INPUT keys[]={search_key(VK_RETURN),search_key(VK_RETURN,0,KEYEVENTF_KEYUP)};
        const UINT done=SendInput(ARRAYSIZE(keys),keys,sizeof(INPUT));
        if(done!=ARRAYSIZE(keys)) {
            if(done==1) SendInput(1,&keys[1],sizeof(INPUT));
            return 84;
        }
    }
    puts("send_attempted");
    return 0;
}

static int direct_login_keys(const Client &c,bool password) {
    DirectTextPipe payload;
    if(!payload.read(password?256:254)) return 90;
    if(!c.expected_xid || !c.guard()) return 92;
    LoginForm form;
    if(!login_form(c,form,false)) return 50;
    IUIAutomationElement *target=password?form.password.get():form.account.get();
    const RECT rect=password?form.password_rect:form.account_rect;
    const auto current_focus=[&]() -> HWND {
        DWORD pid=0;
        const DWORD thread=GetWindowThreadProcessId(c.hwnd,&pid);
        GUITHREADINFO info{}; info.cbSize=sizeof(info);
        if(!thread || pid!=c.pid || !GetGUIThreadInfo(thread,&info) ||
           (info.flags&(GUI_INMOVESIZE|GUI_INMENUMODE|GUI_SYSTEMMENUMODE|GUI_POPUPMENUMODE)) ||
           !room_owns_hwnd(c,info.hwndActive) || !room_owns_hwnd(c,info.hwndFocus) ||
           !IsWindowEnabled(info.hwndFocus) || !IsWindowVisible(info.hwndFocus)) return nullptr;
        return info.hwndFocus;
    };
    const HWND focus=current_focus();
    auto guard=[&] {
        RECT r{}; UIA_HWND native=nullptr;
        const POINT center{rect.left+(rect.right-rect.left)/2,rect.top+(rect.bottom-rect.top)/2};
        if(!focus || !c.guard() || current_focus()!=focus || !focus_is(target) ||
           login_password_kind(target)!=int(password) || !c.visible(target,r) ||
           !EqualRect(&r,&rect) || !room_owns_hwnd(c,WindowFromPoint(center)) ||
           explicit_bool(target,UIA_IsEnabledPropertyId)!=1 ||
           explicit_bool(target,UIA_ValueIsReadOnlyPropertyId)==1)
            return false;
        if(SUCCEEDED(target->get_CurrentNativeWindowHandle(&native)) && native) {
            const HWND handle=reinterpret_cast<HWND>(native);
            if(!room_owns_hwnd(c,handle) || (handle!=focus && !IsChild(handle,focus))) return false;
        }
        return c.guard();
    };
    if(!guard()) return 51;
    // Do not query or expose password Value/Name/Text or submit a form.
    const int result=direct_unicode_keys(payload.text,true,guard);
    if(result || !password) return result;
    // On a concrete password Edit the numeric WM_GETTEXTLENGTH may be
    // observed without accessing plaintext. Do not claim receipt proof if
    // unavailable; the caller still treats zero as attempted input only.
    RECT native_rect{};
    wchar_t cls[24]{};
    const LONG_PTR style=GetWindowLongPtrW(focus,GWL_STYLE);
    if(focus!=c.hwnd && room_owns_hwnd(c,focus) && (style&ES_PASSWORD) &&
       GetClassNameW(focus,cls,ARRAYSIZE(cls)) && !_wcsicmp(cls,L"Edit") &&
       GetWindowRect(focus,&native_rect) && EqualRect(&rect,&native_rect)) {
        DWORD_PTR masked_length=0;
        if(SendMessageTimeoutW(focus,WM_GETTEXTLENGTH,0,0,SMTO_ABORTIFHUNG|SMTO_BLOCK|SMTO_ERRORONEXIT,
                              150,&masked_length) && masked_length && masked_length!=wcslen(payload.text))
            return 99;
    }
    return guard()?0:98;
}

// A manually opened non-main HWND is not automatically a chat. This is
// read-only semantics from its own exact active root: a room title header,
// broad List/Document history and one writable lower Edit. No text values,
// names, handles, or other metadata leave this diagnostic.
static int probe_room_structure(const Client &c) {
    const auto reply=[](bool ok){puts(ok?"room_structure verified":"room_structure unverified");return 0;};
    if(!c.expected_xid || !c.guard() || reserved_room_title(c.title)) return reply(false);
    const LONG width=c.bounds.right-c.bounds.left,height=c.bounds.bottom-c.bounds.top;
    if(width<180 || height<200) return reply(false);
    auto tree=all_controls(c);
    const int n=count(tree.get());
    if(n<1) return reply(false);
    RECT composer{},header{};
    int edit_count=0,header_count=0;
    std::vector<RECT> histories,buttons;
    for(int i=0;i<n;++i) {
        auto e=at(tree.get(),i); CONTROLTYPEID role=0; RECT r{};
        if(!e || FAILED(e->get_CurrentControlType(&role)) ||
           FAILED(e->get_CurrentBoundingRectangle(&r)) ||
           !scoped_diagnostic_name_member(c,e.get(),r)) continue;
        const LONG w=r.right-r.left,h=r.bottom-r.top;
        const LONG y=r.top-c.bounds.top;
        if(role==UIA_EditControlTypeId && y>=height*60/100 &&
           r.bottom>=c.bounds.top+height*78/100 && w>=width/3 && h>=16 &&
           explicit_bool(e.get(),UIA_IsEnabledPropertyId)!=0 &&
           explicit_bool(e.get(),UIA_IsPasswordPropertyId)==0 &&
           explicit_bool(e.get(),UIA_ValueIsReadOnlyPropertyId)!=1 &&
           writable_composer(e.get())) {
            composer=r; ++edit_count;
        }
        if((role==UIA_ListControlTypeId || role==UIA_DocumentControlTypeId) &&
           y>=24 && y<=height/3 && w>=width*2/3 && h>=height/4)
            histories.push_back(r);
        if(y>=8 && r.bottom<=c.bounds.top+(height/4<120?height/4:120) &&
           h>=5 && h<=48 && w>=5 && w<=width*9/10) {
            if((role==UIA_TextControlTypeId || role==UIA_HeaderControlTypeId ||
                role==UIA_HeaderItemControlTypeId) && name_is(e.get(),c.title)) {
                // Nested duplicate identical geometry doesn't make a second
                // room header. Different titles/rectangles do not corroborate.
                if(!header_count || !EqualRect(&header,&r)) { header=r; ++header_count; }
            }
            if(role==UIA_ButtonControlTypeId && y>=20 && w<=80)
                buttons.push_back(r);
        }
    }
    if(edit_count!=1 || header_count!=1 || !c.guard()) return reply(false);
    bool history=false,button=false;
    for(const RECT &r:histories)
        if(r.top>=header.bottom && r.bottom<=composer.top+2 &&
           r.bottom>=composer.top-height/5) history=true;
    for(const RECT &r:buttons)
        if(r.top<header.bottom && r.bottom>header.top &&
           (r.left>=header.right || r.right<=header.left)) button=true;
    return reply(history && button && c.guard());
}

// A verified foreground Kakao window can be inspected without first
// proving a room/chat structure. This mode publishes observations only.
struct ActiveNameRow {
    int id=0;
    RECT rect{};
    CONTROLTYPEID role=0;
    bool visible=false;
    bool password=false;
    Ptr<IUIAutomationElement> element;
};
struct ActivePasswordScan {
    const Client &c;
    std::vector<RECT> rects;
    bool complete=true;
    bool positive_unlocated=false;
    unsigned count=0;
};
static BOOL CALLBACK active_password_child(HWND hwnd,LPARAM param) {
    auto &scan=*reinterpret_cast<ActivePasswordScan*>(param);
    if(++scan.count>256 || !scan.c.guard()) {scan.complete=false;return FALSE;}
    wchar_t cls[80]{};
    if(!room_owns_hwnd(scan.c,hwnd) || !IsWindowVisible(hwnd)) return TRUE;
    if(GetClassNameW(hwnd,cls,ARRAYSIZE(cls)) &&
       (!_wcsicmp(cls,L"Edit") || !_wcsnicmp(cls,L"RichEdit",8)) &&
       (GetWindowLongPtrW(hwnd,GWL_STYLE)&ES_PASSWORD)) {
        RECT r{};
        if(!GetWindowRect(hwnd,&r) || IsRectEmpty(&r)) {
            scan.complete=false;scan.positive_unlocated=true;
        } else scan.rects.push_back(r);
    }
    return TRUE;
}
static DiagnosticName active_ordinary_name(IUIAutomationElement *e) {
    BSTR raw=nullptr;
    const HRESULT hr=e->get_CurrentName(&raw);
    BubbleProvider current, property, legacy;
    provider_name_bstr(current,hr,raw);
    const auto result=[](BubbleProvider &p,const char *source)->DiagnosticName {
        if(!std::strcmp(p.status,"read")) return {"read",source,std::move(p.data)};
        if(!std::strcmp(p.status,"empty")) return {"empty",source,{}};
        return {"blocked_policy",source,{}};
    };
    if(!std::strcmp(current.status,"read") || !std::strcmp(current.status,"rejected"))
        return result(current,"uia_current_name");
    provider_name_property(property,e);
    if(!std::strcmp(property.status,"read") || !std::strcmp(property.status,"rejected"))
        return result(property,"uia_name_property");
    auto l=pattern<IUIAutomationLegacyIAccessiblePattern>(e,UIA_LegacyIAccessiblePatternId,IID_IUIAutomationLegacyIAccessiblePattern);
    DWORD state=0;
    if(l && l->get_CurrentState(&state)==S_OK && !(state&STATE_SYSTEM_PROTECTED)) {
        raw=nullptr;
        const HRESULT lh=l->get_CurrentName(&raw);
        provider_name_bstr(legacy,lh,raw);
        if(!std::strcmp(legacy.status,"read") || !std::strcmp(legacy.status,"rejected"))
            return result(legacy,"legacy_iaccessible");
    }
    if(!std::strcmp(property.status,"empty")) return result(property,"uia_name_property");
    if(!std::strcmp(legacy.status,"empty")) return result(legacy,"legacy_iaccessible");
    return {"unavailable",nullptr,{}};
}

static int inspect_active_window_names(const Client &c) {
    if(!c.expected_xid || !c.guard() || reserved_room_title(c.title)) return 32;
    const LONG width=c.bounds.right-c.bounds.left,height=c.bounds.bottom-c.bounds.top;
    if(width<1 || height<1 || width>4096 || height>4096) return 32;
    auto tree=all_controls(c);
    const int n=count(tree.get());
    if(n<0) return 31;
    ActivePasswordScan scan{c,{},true,false,0};
    EnumChildWindows(c.hwnd,active_password_child,reinterpret_cast<LPARAM>(&scan));
    std::vector<ActiveNameRow> rows;
    std::vector<RECT> protected_rects=scan.rects;
    bool password_geometry_complete=scan.complete;
    bool unlocated_password=scan.positive_unlocated;
    const auto in_bounds=[&](const RECT &r) {
        return !IsRectEmpty(&r) && r.left>=c.bounds.left && r.top>=c.bounds.top &&
               r.right<=c.bounds.right && r.bottom<=c.bounds.bottom;
    };
    for(int i=0;i<n;++i) {
        auto e=at(tree.get(),i);
        if(!e) {password_geometry_complete=false;continue;}
        RECT r{}; CONTROLTYPEID role=0;
        const bool has_rect=e->get_CurrentBoundingRectangle(&r)==S_OK;
        const bool has_role=e->get_CurrentControlType(&role)==S_OK;
        BOOL pw=FALSE;
        auto legacy=pattern<IUIAutomationLegacyIAccessiblePattern>(e.get(),
            UIA_LegacyIAccessiblePatternId,IID_IUIAutomationLegacyIAccessiblePattern);
        DWORD legacy_state=0;
        const bool password=explicit_bool(e.get(),UIA_IsPasswordPropertyId)==1 ||
            (e->get_CurrentIsPassword(&pw)==S_OK && pw) ||
            (legacy && legacy->get_CurrentState(&legacy_state)==S_OK &&
                (legacy_state&STATE_SYSTEM_PROTECTED)) ||
            (has_rect && has_role && role==UIA_EditControlTypeId && positive_secure_edit(c,e.get(),r));
        if(password) {
            if(!has_rect || !in_bounds(r)) {
                password_geometry_complete=false;unlocated_password=true;
            } else protected_rects.push_back(r);
        }
        if(!has_rect || !in_bounds(r) || !has_role || role<0) continue;
        const bool visible=scoped_diagnostic_name_member(c,e.get(),r);
        rows.push_back({i+1,r,role,visible,password,std::move(e)});
    }
    // A native secure rectangle not represented by an actual UIA row cannot
    // be safely masked by an ID-based screenshot projection.
    for(const RECT &p:protected_rects) {
        if(!in_bounds(p) || std::none_of(rows.begin(),rows.end(),[&](const ActiveNameRow &row){
            return EqualRect(&row.rect,&p);
        })) password_geometry_complete=false;
    }
    std::vector<DiagnosticName> names;
    std::vector<int> password_ids;
    int visible_count=0,header_count=0,edit_count=0;
    RECT composer{},header{};
    std::vector<RECT> histories,buttons;
    size_t units=0;
    for(auto &row:rows) {
        auto &e=row.element;
        const RECT &r=row.rect;
        const LONG w=r.right-r.left,h=r.bottom-r.top,y=r.top-c.bounds.top;
        bool direct_password=row.password;
        bool overlap_password=false;
        for(const RECT &p:protected_rects) {
            if(EqualRect(&p,&r)) direct_password=true;
            RECT intersect{};
            if(IntersectRect(&intersect,&r,&p)) overlap_password=true;
        }
        if(direct_password) password_ids.push_back(row.id);
        if(row.visible) ++visible_count;
        DiagnosticName name{"blocked_scope",nullptr,{}};
        if(direct_password || overlap_password || unlocated_password)
            name={"blocked_policy",nullptr,{}};
        else if(row.visible) name=active_ordinary_name(e.get());
        // Do not publish a Name from an element that moved or became secure.
        RECT now{};
        BOOL pw=FALSE;
        const bool moved=e->get_CurrentBoundingRectangle(&now)!=S_OK || !EqualRect(&r,&now);
        const bool now_password=explicit_bool(e.get(),UIA_IsPasswordPropertyId)==1 ||
            (e->get_CurrentIsPassword(&pw)==S_OK && pw);
        if((direct_password && moved) || (now_password && !direct_password)) {
            password_geometry_complete=false;unlocated_password=true;
        }
        if(moved || now_password)
            name={direct_password?"blocked_policy":"blocked_scope",nullptr,{}};
        if(name.text && units+SysStringLen(name.text.get())>32768)
            name={"blocked_policy",name.source,{}};
        if(name.text) units+=SysStringLen(name.text.get());
        if(row.visible && !direct_password && !overlap_password) {
            if(row.role==UIA_EditControlTypeId && y>=height*60/100 &&
               r.bottom>=c.bounds.top+height*78/100 && w>=width/3 && h>=16 &&
               explicit_bool(e.get(),UIA_IsEnabledPropertyId)!=0 &&
               explicit_bool(e.get(),UIA_IsPasswordPropertyId)==0 &&
               explicit_bool(e.get(),UIA_ValueIsReadOnlyPropertyId)!=1 &&
               writable_composer(e.get())) {composer=r;++edit_count;}
            if((row.role==UIA_ListControlTypeId || row.role==UIA_DocumentControlTypeId) &&
               y>=24 && y<=height/3 && w>=width*2/3 && h>=height/4)
                histories.push_back(r);
            if(y>=8 && r.bottom<=c.bounds.top+(height/4<120?height/4:120) &&
               h>=5 && h<=48 && w>=5 && w<=width*9/10) {
                if((row.role==UIA_TextControlTypeId || row.role==UIA_HeaderControlTypeId ||
                    row.role==UIA_HeaderItemControlTypeId) && name.text && same(name.text.get(),c.title) &&
                   (!header_count || !EqualRect(&header,&r))) {header=r;++header_count;}
                if(row.role==UIA_ButtonControlTypeId && y>=20 && w<=80) buttons.push_back(r);
            }
        }
        names.push_back(std::move(name));
    }
    if(unlocated_password) {
        // A positive protected field without stable geometry may overlap an otherwise ordinary
        // Name. Preserve geometry only, never a possible password string.
        for(auto &name:names) name={"blocked_policy",nullptr,{}};
    }
    int history_count=0,button_count=0;
    for(const RECT &r:histories)
        if(r.top>=header.bottom && r.bottom<=composer.top+2 &&
           r.bottom>=composer.top-height/5) ++history_count;
    for(const RECT &r:buttons)
        if(r.top<header.bottom && r.bottom>header.top &&
           (r.left>=header.right || r.right<=header.left)) ++button_count;
    const bool structure=width>=180 && height>=200 && edit_count==1 && header_count==1 &&
                         history_count>0 && button_count>0;
    ComposerScan composer_scan{c};
    EnumChildWindows(c.hwnd,find_native_composer,reinterpret_cast<LPARAM>(&composer_scan));
    const char *native_edit=composer_scan.ambiguous?"ambiguous":
        composer_scan.found?"unique_geometry":"missing";
    if(!c.guard()) return 32;
    std::printf("{\"bounds\":[%ld,%ld,%ld,%ld],\"total\":%d,\"rows\":[",
                c.bounds.left,c.bounds.top,width,height,n);
    for(size_t i=0;i<rows.size();++i) {
        const auto &r=rows[i];
        std::printf("%s[%d,%ld,%ld,%ld,%ld,%d,%d,0,0,0,0]",i?",":"",r.id,
                    r.rect.left-c.bounds.left,r.rect.top-c.bounds.top,
                    r.rect.right-r.rect.left,r.rect.bottom-r.rect.top,int(r.role),int(r.visible));
    }
    std::printf("],\"names\":[");
    for(size_t i=0;i<rows.size();++i) {
        if(i) std::putchar(',');
        write_diagnostic_name(rows[i].id,names[i]);
    }
    std::printf("],\"password_ids\":[");
    for(size_t i=0;i<password_ids.size();++i)
        std::printf("%s%d",i?",":"",password_ids[i]);
    std::printf("],\"context_binding\":{\"scope\":\"window\",\"x11_window\":%llu,\"hwnd\":%llu,\"win32_pid\":%lu,\"foreground\":true},"
                "\"operation_facts\":{\"provider_available\":true,\"element_count\":%d,\"visible_count\":%d,"
                "\"header_count\":%d,\"edit_count\":%d,\"history_count\":%d,\"button_count\":%d,"
                "\"room_structure_verified\":%s,\"native_edit_probe\":\"%s\",\"password_geometry_complete\":%s}}\n",
                c.expected_xid,static_cast<unsigned long long>(reinterpret_cast<uintptr_t>(c.hwnd)),
                static_cast<unsigned long>(c.pid),n,visible_count,header_count,edit_count,
                static_cast<int>(histories.size()),static_cast<int>(buttons.size()),structure?"true":"false",native_edit,
                password_geometry_complete?"true":"false");
    return c.guard()?0:32;
}

#include "kakao-photo.inc"

// Scoped favorite search: one ValuePattern CAS, independently proven
// direct writer (one exact SetFocus request if required), or a read-only
// complete result proof. Never use stale contents, clipboard or replay.
static bool favorite_search_mode(const wchar_t *mode) {
    return !wcscmp(mode,L"favorite_search_write") || !wcscmp(mode,L"favorite_search_clear") ||
           !wcscmp(mode,L"favorite_search_complete") || !wcscmp(mode,L"favorite_search_read") ||
           !wcscmp(mode,L"favorite_search_empty") || !wcscmp(mode,L"favorite_search_relocated_read") ||
           !wcscmp(mode,L"favorite_search_relocated_clear") ||
           !wcscmp(mode,L"favorite_search_visible") || !wcscmp(mode,L"favorite_search_open") ||
           !wcscmp(mode,L"recent_row_open");
}
// Native physical single click for the specifically proved stale-caret
// recovery. Existing focus and the destination are independently proved by
// the caller. This helper never types, clicks twice, or falls back to X11.
template<class Proof> static FavoriteFocusClickResult favorite_search_focus_click(
        const Client &c,POINT point,HWND host,Proof proof) {
    POINT original=point;
    RECT client{};
    if(!c.guard() || !room_owns_hwnd(c,host) || !native_composer_control_safe(host) ||
       !ScreenToClient(host,&original) || !GetClientRect(host,&client) ||
       !PtInRect(&client,original)) return FavoriteFocusClickResult::preflight_blocked;
    const auto owned=[&] {
        POINT p=point; RECT live{},clip{};
        return c.guard() && room_owns_hwnd(c,host) && native_composer_control_safe(host) &&
            WindowFromPoint(point)==host && ScreenToClient(host,&p) &&
            GetClientRect(host,&live) && PtInRect(&live,p) &&
            p.x==original.x && p.y==original.y &&
            GetClipCursor(&clip) && PtInRect(&clip,point) && typed_input_idle();
    };
    const auto prove=[&] { return owned() && proof() && owned(); };
    const auto move=[&] { return owned() && SetCursorPos(point.x,point.y); };
    const auto pointer=[&] {
        POINT cursor{};
        return owned() && GetCursorPos(&cursor) && cursor.x==point.x && cursor.y==point.y;
    };
    const auto click=[&] {
        if(!pointer()) return false;
        INPUT inputs[2]{};
        inputs[0].type=inputs[1].type=INPUT_MOUSE;
        inputs[0].mi.dwFlags=MOUSEEVENTF_LEFTDOWN; inputs[1].mi.dwFlags=MOUSEEVENTF_LEFTUP;
        const UINT delivered=SendInput(ARRAYSIZE(inputs),inputs,sizeof(INPUT));
        if(delivered==1) SendInput(1,&inputs[1],sizeof(INPUT)); // release only
        return delivered==ARRAYSIZE(inputs);
    };
    return favorite_focus_click(prove,move,[]{Sleep(50);},pointer,click);
}

// Exact prior window title witness, privately compared to a digest supplied
// by the server after its X11/native departure receipt. No text is printed.
static bool favorite_departed_title_matches(HWND hwnd,const wchar_t *digest,DWORD expected_pid) {
    wchar_t caption[128]{};
    const int length=GetWindowTextW(hwnd,caption,ARRAYSIZE(caption));
    DWORD pid=0;
    bool ok=length>0 && length<static_cast<int>(ARRAYSIZE(caption)-1) &&
        !reserved_room_title(caption) && owner(hwnd,pid,caption) && pid==expected_pid;
    BCRYPT_ALG_HANDLE algorithm=nullptr; BCRYPT_HASH_HANDLE hash=nullptr;
    DWORD size=0,got=0; std::array<UCHAR,32> sum{};
    if(ok) ok=BCryptOpenAlgorithmProvider(&algorithm,BCRYPT_SHA256_ALGORITHM,nullptr,0)>=0;
    if(ok) ok=BCryptGetProperty(algorithm,BCRYPT_OBJECT_LENGTH,reinterpret_cast<PUCHAR>(&size),sizeof(size),&got,0)>=0 &&
        size>0 && size<65536;
    std::vector<UCHAR> object(ok?size:0);
    if(ok) ok=BCryptCreateHash(algorithm,&hash,object.data(),size,nullptr,0,0)>=0;
    if(ok) ok=BCryptHashData(hash,reinterpret_cast<PUCHAR>(caption),
                            DWORD(length*sizeof(wchar_t)),0)>=0 &&
        BCryptFinishHash(hash,sum.data(),sum.size(),0)>=0;
    if(hash) BCryptDestroyHash(hash);
    if(!object.empty()) SecureZeroMemory(object.data(),object.size());
    if(algorithm) BCryptCloseAlgorithmProvider(algorithm,0);
    SecureZeroMemory(caption,sizeof(caption));
    const wchar_t *digits=L"0123456789abcdef";
    for(size_t i=0;ok && i<sum.size();++i)
        ok=digest[2*i]==digits[sum[i]>>4] && digest[2*i+1]==digits[sum[i]&15];
    return ok;
}

static int favorite_search_operation(const Client &c,const wchar_t *mode,const wchar_t *query,const wchar_t *encoded) {
    const auto blocked=[](const char *reason="favorite_search_complete_unverified") { return typed_control_reply(reason); };
    RECT rect{},selected_rect{},departed_rect{}; wchar_t extra=0,label_digest[65]{},departed_digest[65]{};
    unsigned long long departed_xid=0,departed_hwnd=0,departed_start=0;
    DWORD departed_pid=0;
    bool departed_receipt=false;
    LONG selected_role=0;
    const bool recent_open=!wcscmp(mode,L"recent_row_open");
    const bool opening=recent_open || !wcscmp(mode,L"favorite_search_open");
    // Recent rows are never search results. The fixed public argument is
    // just an operation marker; an independently exact EMPTY Value in
    // the bound compact/ordinary Chats Edit is mandatory throughout.
    const wchar_t *expected_filter=recent_open?L"":query;
    const size_t row_limit=recent_open?16:12;
    const bool complete=!wcscmp(mode,L"favorite_search_complete");
    const bool visible=opening || !wcscmp(mode,L"favorite_search_visible");
    const bool result_mode=complete || visible;
    struct VisibleWitness { RECT rect{}; LONG role=0; std::wstring digest; };
    std::vector<VisibleWitness> visible_witnesses;
    const auto valid_digest=[](const wchar_t *digest) {
        return wcslen(digest)==64 && std::all_of(digest,digest+64,[](wchar_t ch) {
            return (ch>=L'0'&&ch<=L'9')||(ch>=L'a'&&ch<=L'f');
        });
    };
    if(!c.expected_xid || !c.guard() || !valid_search_query(query) || !encoded ||
       (recent_open && wcscmp(query,L"채팅")))
        return blocked("favorite_search_window_unverified");
    if(opening) {
        // Existing complete/single-row confirmations carry the exact
        // selected digest. Multi-row visible-only confirmations also
        // bind *every* positively classified visible row's rectangle,
        // role, and raw name digest, in order. The native helper can
        // then detect an in-place changed/duplicate row before any click.
        if(wcslen(encoded)>2000) return blocked("favorite_search_open_target_unverified");
        const std::wstring spec(encoded);
        const size_t first=spec.find(L';');
        const size_t second=first==std::wstring::npos?first:spec.find(L';',first+1);
        const size_t third=second==std::wstring::npos?second:spec.find(L';',second+1);
        // Every recent visible row has a positive server witness, even a
        // one-row panel; no title-only/selected-digest-only recent action.
        if(recent_open && third==std::wstring::npos)
            return blocked("favorite_search_open_visible_rows_changed");
        const auto selected_spec=spec.substr(0,third);
        if(selected_spec.size()>180 || swscanf(selected_spec.c_str(),L"%ld,%ld,%ld,%ld;%ld,%ld,%ld,%ld,%ld;%64ls%lc",
            &rect.left,&rect.top,&rect.right,&rect.bottom,
            &selected_rect.left,&selected_rect.top,&selected_rect.right,&selected_rect.bottom,&selected_role,label_digest,&extra)!=10 ||
            (selected_role!=UIA_ListItemControlTypeId && selected_role!=UIA_DataItemControlTypeId) ||
            IsRectEmpty(&selected_rect) || !valid_digest(label_digest))
            return blocked("favorite_search_open_target_unverified");
        if(third!=std::wstring::npos) {
            size_t at=third+1; int selected_matches=0;
            while(at<=spec.size()) {
                const size_t end=spec.find(L'|',at);
                const auto field=spec.substr(at,end==std::wstring::npos?end:end-at);
                VisibleWitness witness;
                wchar_t checksum[65]{},trailing=0;
                if(field.empty() || field.size()>128 || visible_witnesses.size()>=row_limit ||
                   swscanf(field.c_str(),L"%ld,%ld,%ld,%ld,%ld,%64ls%lc",
                       &witness.rect.left,&witness.rect.top,&witness.rect.right,&witness.rect.bottom,
                       &witness.role,checksum,&trailing)!=6 ||
                   IsRectEmpty(&witness.rect) || !valid_digest(checksum) ||
                   (witness.role!=UIA_ListItemControlTypeId && witness.role!=UIA_DataItemControlTypeId))
                    return blocked("favorite_search_open_visible_rows_changed");
                witness.digest.assign(checksum);
                if(std::any_of(visible_witnesses.begin(),visible_witnesses.end(),[&](const VisibleWitness &old) {
                    return old.digest==witness.digest || old.rect.bottom>witness.rect.top;
                })) return blocked("favorite_search_open_visible_rows_changed");
                if(EqualRect(&witness.rect,&selected_rect) && witness.role==selected_role) {
                    if(witness.digest!=label_digest) return blocked("favorite_search_open_visible_rows_changed");
                    ++selected_matches;
                }
                visible_witnesses.push_back(std::move(witness));
                if(end==std::wstring::npos) break;
                at=end+1;
            }
            if(visible_witnesses.size()<(recent_open?1u:2u) || selected_matches!=1)
                return blocked("favorite_search_open_visible_rows_changed");
        }
    } else if(!wcscmp(mode,L"favorite_search_write") && wcschr(encoded,L';')) {
        // A one-operation prior-room receipt can accompany a NEW search
        // only. No caller-selected native input target: the click destination
        // is still this exact foreground main's independently proved Edit.
        if(wcslen(encoded)>240 || swscanf(encoded,L"%ld,%ld,%ld,%ld;%llu,%llu,%lu,%llu,%ld,%ld,%ld,%ld;%64ls%lc",
           &rect.left,&rect.top,&rect.right,&rect.bottom,
           &departed_xid,&departed_hwnd,&departed_pid,&departed_start,
           &departed_rect.left,&departed_rect.top,&departed_rect.right,&departed_rect.bottom,
           departed_digest,&extra)!=13 ||
           !departed_xid || departed_xid>0xffffffffULL || departed_xid==c.expected_xid ||
           !departed_hwnd || departed_hwnd>9007199254740991ULL ||
           departed_hwnd==static_cast<unsigned long long>(reinterpret_cast<uintptr_t>(c.hwnd)) ||
           departed_pid!=c.pid || !departed_start || IsRectEmpty(&departed_rect) ||
           wcslen(departed_digest)!=64 ||
           std::any_of(departed_digest,departed_digest+64,[](wchar_t ch){return !((ch>=L'0'&&ch<=L'9')||(ch>=L'a'&&ch<=L'f'));}))
            return blocked("favorite_search_departed_room_unverified");
        departed_receipt=true;
    } else if(wcslen(encoded)>63 ||
       swscanf(encoded,L"%ld,%ld,%ld,%ld%lc",&rect.left,&rect.top,&rect.right,&rect.bottom,&extra)!=4)
        return blocked("favorite_search_window_unverified");
    const bool relocated=!wcscmp(mode,L"favorite_search_relocated_read") ||
                         !wcscmp(mode,L"favorite_search_relocated_clear");
    const bool clear=!wcscmp(mode,L"favorite_search_clear") ||
                     !wcscmp(mode,L"favorite_search_relocated_clear");
    auto public_search_label=[](IUIAutomationElement *element) {
        auto label=accessible_name(element);
        return same(label.get(),L"채팅방, 참여자 검색") ||
               same(label.get(),L"채팅방 및 참여자 검색");
    };
    auto tree=all_controls(c);
    const auto scope=semantic_main_name_scope(c,tree.get());
    if(!scope.verified() || scope.kind!=2 || count(tree.get())<1 || count(tree.get())>4096) return blocked("favorite_search_window_unverified");
    const LONG width=c.bounds.right-c.bounds.left;
    Ptr<IUIAutomationElement> edit,pane;
    RECT pane_rect{};
    for(int i=0;i<count(tree.get());++i) {
        auto e=at(tree.get(),i); CONTROLTYPEID role=0; RECT r{};
        if(!e || e->get_CurrentControlType(&role)!=S_OK) return blocked();
        if(role==UIA_EditControlTypeId) {
            if(login_password_kind(e.get())!=0) return blocked("favorite_search_edit_unverified");
            if(e->get_CurrentBoundingRectangle(&r)!=S_OK) return blocked("favorite_search_edit_unverified");
            if(!named_panel_search_geometry(c,r)) continue;
            if(!EqualRect(&r,&rect) || edit || !named_panel_search_safe(c,e.get(),r))
                return blocked("favorite_search_edit_unverified");
            edit=std::move(e);
        } else if(result_mode && (role==UIA_ListControlTypeId || role==UIA_DataGridControlTypeId) &&
                  e->get_CurrentBoundingRectangle(&r)==S_OK && scoped_diagnostic_name_member(c,e.get(),r) &&
                  r.left>=c.bounds.left+chat_rail(width) && r.right-r.left>=width/3 && r.top>=rect.bottom) {
            if(pane) return blocked("favorite_search_complete_pane_unverified");
            pane_rect=r; pane=std::move(e);
        }
    }
    if(!edit) return blocked("favorite_search_edit_unverified");
    // A relocated toolbar search may acquire a different rectangle on
    // main activation. Never infer ownership from geometry or a Name
    // placeholder: require the explicit public label and exact old Value.
    if(relocated && !public_search_label(edit.get()))
        return blocked("favorite_search_relocated_edit_unverified");
    unsigned long long started=0;
    if(!window_process_start(c.pid,started)) return blocked("favorite_search_window_unverified");
    if(departed_receipt && departed_start!=started)
        return blocked("favorite_search_departed_room_unverified");
    const HWND departed_root=reinterpret_cast<HWND>(static_cast<uintptr_t>(departed_hwnd));
    auto departed_owns=[&](HWND child) {
        DWORD root_pid=0,child_pid=0;
        unsigned long long now=0;
        RECT live{};
        const HWND popup=departed_root?GetLastActivePopup(departed_root):nullptr;
        // Only a known exact just-departed background window of the same
        // process generation. Its caret HWND is observed, never clicked,
        // focused, messaged or read as an Edit. Modal/new roots fail.
        return departed_receipt && child && c.guard() &&
            departed_root && departed_root!=c.hwnd && IsWindowVisible(departed_root) &&
            IsWindowEnabled(departed_root) && GetForegroundWindow()!=departed_root &&
            (!popup || popup==departed_root || popup==c.hwnd || !IsWindowVisible(popup)) &&
            GetAncestor(departed_root,GA_ROOT)==departed_root &&
            GetAncestor(child,GA_ROOT)==departed_root &&
            whole_window_xid(departed_root)==departed_xid &&
            GetWindowThreadProcessId(departed_root,&root_pid) && root_pid==departed_pid && root_pid==c.pid &&
            GetWindowThreadProcessId(child,&child_pid) && child_pid==root_pid &&
            window_process_start(root_pid,now) && now==departed_start && now==started &&
            GetWindowRect(departed_root,&live) && EqualRect(&live,&departed_rect) &&
            favorite_departed_title_matches(departed_root,departed_digest,root_pid) &&
            GetAncestor(child,GA_ROOT)==departed_root && whole_window_xid(departed_root)==departed_xid &&
            GetWindowRect(departed_root,&live) && EqualRect(&live,&departed_rect) && c.guard();
    };
    if(departed_receipt && !departed_owns(departed_root))
        return blocked("favorite_search_departed_room_unverified");
    auto value=pattern<IUIAutomationValuePattern>(edit.get(),UIA_ValuePatternId,IID_IUIAutomationValuePattern);
    auto text=pattern<IUIAutomationTextPattern>(edit.get(),UIA_TextPatternId,IID_IUIAutomationTextPattern);
    const auto original_name=accessible_name(edit.get());
    UIA_HWND original_hwnd=nullptr;
    edit->get_CurrentNativeWindowHandle(&original_hwnd);
    // The search slot is identified by the exact main root/geometry, known
    // semantic header, unique owned Edit and its prevalue, not COM pointers
    // returned by separate Wine FindAll calls. A real concrete handle or
    // public label contradiction still rejects this operation.
    auto same_slot=[&](IUIAutomationElement *item,const RECT &r) {
        UIA_HWND handle=nullptr;
        if(!EqualRect(&r,&rect) || !named_panel_search_safe(c,item,r) || !writable_composer(item) ||
           (relocated && !public_search_label(item))) return false;
        if(item->get_CurrentNativeWindowHandle(&handle)==S_OK && handle &&
           (!room_owns_hwnd(c,reinterpret_cast<HWND>(handle)) ||
            (original_hwnd && handle!=original_hwnd))) return false;
        auto name=accessible_name(item);
        if(!same(name.get(),original_name.get()) && (name || original_name)) return false;
        return c.guard();
    };
    auto same_edit=[&] {
        unsigned long long now=0;
        return c.guard() && window_process_start(c.pid,now) && now==started &&
               same_slot(edit.get(),rect);
    };
    auto fresh_unique=[&](bool before_write,bool same_writer=true) {
        unsigned long long now=0;
        if(!c.guard() || !window_process_start(c.pid,now) || now!=started) return false;
        auto current=all_controls(c);
        const auto latest=semantic_main_name_scope(c,current.get());
        if(!latest.verified() || latest.kind!=2 || !EqualRect(&scope.header,&latest.header) ||
           (before_write && !same_semantic_main_scope(scope,latest)) || count(current.get())<1 || count(current.get())>4096) return false;
        int candidates=0;
        Ptr<IUIAutomationElement> replacement;
        for(int i=0;i<count(current.get());++i) {
            auto item=at(current.get(),i); CONTROLTYPEID role=0; RECT r{};
            if(!item || item->get_CurrentControlType(&role)!=S_OK) return false;
            if(role!=UIA_EditControlTypeId) continue;
            if(item->get_CurrentBoundingRectangle(&r)!=S_OK) return false;
            if(!named_panel_search_geometry(c,r)) continue;
            if(++candidates!=1 || !same_slot(item.get(),r)) return false;
            replacement=std::move(item);
        }
        if(candidates!=1 || !replacement) return false;
        // Rebind to the live object actually observed in this fresh tree.
        // Never call SetFocus/SetValue on a stale proxy just because its
        // prior name and rectangle matched. The write mode and previous
        // value are rechecked after the native ACK on this replacement.
        auto fresh_value=pattern<IUIAutomationValuePattern>(replacement.get(),UIA_ValuePatternId,IID_IUIAutomationValuePattern);
        auto fresh_text=pattern<IUIAutomationTextPattern>(replacement.get(),UIA_TextPatternId,IID_IUIAutomationTextPattern);
        if(same_writer && bool(fresh_value)!=bool(value)) return false;
        edit=std::move(replacement);
        value=std::move(fresh_value);
        text=std::move(fresh_text);
        return same_edit();
    };
    auto value_observation=[&](const wchar_t *expected,const wchar_t *transient_prefix) {
        if(!same_edit()) return FavoriteSearchValueState::pending;
        unsigned matched=0,pending=0,conflict=0;
        auto witness=[&](BSTR raw) {
            if(!raw) return;
            if(same(raw,expected)) ++matched;
            // Only the old value or a literal query prefix may be a
            // delayed provider during the ONE already-dispatched write.
            // An unrelated nonempty value remains a contradiction.
            else if(transient_prefix && favorite_search_prefix(raw,SysStringLen(raw),transient_prefix)) ++pending;
            else ++conflict;
        };
        BSTR raw=nullptr;
        if(value && value->get_CurrentValue(&raw)==S_OK) witness(raw);
        if(raw) { SecureZeroMemory(raw,SysStringLen(raw)*sizeof(wchar_t)); SysFreeString(raw); }
        auto ui=accessible_value(edit.get()),doc=edit_document(edit.get()),msaa=msaa_read_at(c,rect,false);
        for(auto *source:{&ui,&doc,&msaa}) if(*source) {
            witness(source->get());
            SecureZeroMemory(source->get(),SysStringLen(source->get())*sizeof(wchar_t));
        }
        // An exact focused MSAA text field is an additional read witness
        // when all above providers omit Value. Never use a focused wrapper,
        // Name, stale caret, or a different HWND to read the search value.
        if(!matched && !pending && !conflict) {
            auto focused_value=named_panel_focused_search_value(c,edit.get(),rect);
            if(focused_value) {
                if(same_edit()) witness(focused_value.get());
                SecureZeroMemory(focused_value.get(),SysStringLen(focused_value.get())*sizeof(wchar_t));
            }
        }
        if(conflict) return FavoriteSearchValueState::blocked;
        if(matched && !conflict && !pending && same_edit()) return FavoriteSearchValueState::exact;
        return FavoriteSearchValueState::pending;
    };
    auto exact_value=[&](const wchar_t *expected) {
        return value_observation(expected,nullptr)==FavoriteSearchValueState::exact;
    };
    if(!wcscmp(mode,L"favorite_search_read")) {
        if(!exact_value(query)) return blocked("favorite_search_query_unverified");
        return typed_control_reply("favorite_search_value_verified");
    }
    if(!wcscmp(mode,L"favorite_search_relocated_read")) {
        if(!fresh_unique(false) || !exact_value(query) ||
           !fresh_unique(false) || !exact_value(query))
            return blocked("favorite_search_query_unverified");
        return typed_control_reply("favorite_search_value_verified");
    }
    if(!wcscmp(mode,L"favorite_search_empty")) {
        // Kakao can clear its search automatically when a room is opened.
        // This operation is deliberately read-only: neither a placeholder
        // Name nor lack of a Value provider proves an empty query. Require
        // explicit empty values, no provider contradiction, in two unique
        // live Edit samples under the exact signed-in main root.
        if(!fresh_unique(false) || !exact_value(L"") ||
           !fresh_unique(false) || !exact_value(L""))
            return blocked("favorite_search_query_unverified");
        return typed_control_reply("favorite_search_empty_verified");
    }
    if(!result_mode) {
        const wchar_t *previous=clear?query:L"",*next=clear?L"":query;
        if(!exact_value(previous)) return blocked("favorite_search_query_unverified");
        BOOL ro=TRUE;
        const bool setter=value && value->get_CurrentIsReadOnly(&ro)==S_OK && !ro;
        if(value && !setter) return blocked("favorite_search_writer_unverified");
        HWND focus=composer_gui_focus(c);
        bool requested_stale_caret=false,requested_departed_caret=false;
        // GetFocusedElement may be an unbound Qt non-edit wrapper even
        // while the actual Edit has keyboard focus and an owned Win32 caret.
        auto owned_search_caret=[&](HWND current) {
            return current && win32_owned_search_hit(c,current,rect) &&
                !composer_hit(c,edit.get(),rect) &&
                composer_gui_focus(c)==current && same_edit();
        };
        auto keyboard_guard=[&] {
            GUITHREADINFO gui{};
            const HWND popup=GetLastActivePopup(c.hwnd);
            if(composer_gui_focus(c,&gui)!=focus || gui.hwndActive!=c.hwnd ||
               gui.hwndCapture || gui.hwndMenuOwner || gui.hwndMoveSize ||
               (popup && popup!=c.hwnd && IsWindowVisible(popup)) ||
               !same_edit() || !win32_owned_search_hit(c,focus,rect) || composer_hit(c,edit.get(),rect)) return false;
            IUIAutomationElement *raw_focus=nullptr;
            const HRESULT focus_hr=c.uia->GetFocusedElement(&raw_focus);
            Ptr<IUIAutomationElement> reported(raw_focus);
            // The Win32 caret is an actual GUI input target. The owning
            // native window and the unique current search Edit were proved
            // independently; absence of the UIA focus proxy alone is not
            // an input ambiguity. A positively conflicting proxy still vetoes.
            if(focus_hr!=S_OK || !reported) return !reported && owned_search_caret(focus);
            int role=0; const char *why=nullptr;
            if(search_focus_alias(c,edit.get(),reported.get(),focus,rect,role,why))
                return composer_gui_focus(c)==focus;
            if(role==UIA_EditControlTypeId) {
                RECT r{};
                return reported->get_CurrentBoundingRectangle(&r)==S_OK &&
                    same_slot(reported.get(),r) && owned_search_caret(focus);
            }
            if(role!=UIA_WindowControlTypeId && role!=UIA_PaneControlTypeId &&
               role!=UIA_ListControlTypeId && role!=UIA_ListItemControlTypeId &&
               role!=UIA_ToolBarControlTypeId && role!=UIA_GroupControlTypeId) return false;
            RECT r{},intersection{};
            UIA_HWND concrete=nullptr;
            int pid=0,root_pid=0;
            if(reported->get_CurrentNativeWindowHandle(&concrete)==S_OK && concrete &&
               !room_owns_hwnd(c,reinterpret_cast<HWND>(concrete))) return false;
            if(!concrete && reported->get_CurrentProcessId(&pid)==S_OK && pid>0 && DWORD(pid)!=c.pid &&
               !(c.root->get_CurrentProcessId(&root_pid)==S_OK && root_pid==pid)) return false;
            if(reported->get_CurrentBoundingRectangle(&r)==S_OK && !IsRectEmpty(&r) &&
               !IntersectRect(&intersection,&r,&c.bounds)) return false;
            auto reported_value=pattern<IUIAutomationValuePattern>(reported.get(),UIA_ValuePatternId,IID_IUIAutomationValuePattern);
            BOOL readonly=TRUE,password=FALSE;
            IUnknown *text_edit_raw=nullptr;
            const bool text_edit=reported->GetCurrentPattern(UIA_TextEditPatternId,&text_edit_raw)==S_OK && text_edit_raw;
            if(text_edit_raw) text_edit_raw->Release();
            // A window/list/toolbar wrapper can itself be reported focused
            // by Wine. The actual caret inside the independently proved Edit
            // is authoritative only if that wrapper is not another editor.
            return login_password_kind(reported.get())!=1 &&
                !(reported->get_CurrentIsPassword(&password)==S_OK && password) &&
                (explicit_bool(reported.get(),UIA_ValueIsReadOnlyPropertyId)!=0 ||
                 (requested_stale_caret && !reported_value)) &&
                explicit_bool(reported.get(),UIA_IsTextEditPatternAvailablePropertyId)!=1 && !text_edit &&
                !(reported_value && (requested_stale_caret?
                  reported_value->get_CurrentIsReadOnly(&readonly)!=S_OK || !readonly:
                  reported_value->get_CurrentIsReadOnly(&readonly)==S_OK && !readonly)) &&
                owned_search_caret(focus);
        };
        // Explicitly focus only this exact verified compact search Edit.
        // A foreign or unrelated active text field is not a focus request.
        const char *focus_reason="favorite_search_focus_acquisition_unverified";
        auto focus_fail=[&](const char *reason) { focus_reason=reason; return false; };
        HWND requested_from=nullptr,requested_caret=nullptr;
        RECT requested_caret_rect{};
        bool source_observed=false;
        const bool public_focus_slot=same(original_name.get(),L"채팅방, 참여자 검색") ||
                                     same(original_name.get(),L"채팅방 및 참여자 검색");
        // A stale Win32 caret after Friends/Chats switching is not keyboard
        // permission. For a NEW (positively empty) search only, positively
        // prove the existing caret is owned by this exact foreground main
        // root and not by another real native editor. Its old geometry may
        // be stale and never becomes a click or keyboard destination.
        // Recover exclusively by the separately proved native focus point.
        auto stable_caret_source=[&](HWND current,const GUITHREADINFO &gui) {
            GUITHREADINFO fresh{};
            const HWND popup=GetLastActivePopup(c.hwnd);
            return composer_gui_focus(c,&fresh)==current && fresh.hwndActive==c.hwnd &&
                fresh.hwndCaret==gui.hwndCaret &&
                (requested_departed_caret?departed_owns(fresh.hwndCaret):room_owns_hwnd(c,fresh.hwndCaret)) &&
                EqualRect(&fresh.rcCaret,&gui.rcCaret) &&
                !fresh.hwndCapture && !fresh.hwndMenuOwner && !fresh.hwndMoveSize &&
                (!popup || popup==c.hwnd || !IsWindowVisible(popup)) &&
                same_edit() && typed_input_idle();
        };
        const char *caret_reason="favorite_search_focus_caret_scope_unverified";
        const auto caret_fail=[&](const char *reason) { caret_reason=reason; return false; };
        auto same_root_stale_caret=[&](HWND current,const GUITHREADINFO &gui) {
            if(clear || !public_focus_slot || !exact_value(L"") || !room_owns_hwnd(c,current))
                return caret_fail("favorite_search_focus_caret_scope_unverified");
            if(requested_departed_caret) {
                if(!departed_owns(gui.hwndCaret))
                    return caret_fail("favorite_search_focus_departed_caret_unverified");
                // A positively proven old room's composer caret is not the
                // destination. Never sample its Value/class or use its old
                // coordinates. Only the current main Edit point may act.
            } else {
                if(!room_owns_hwnd(c,gui.hwndCaret) || !native_composer_control_safe(gui.hwndCaret))
                    return caret_fail("favorite_search_focus_caret_scope_unverified");
                wchar_t caret_class[80]{};
                if(!GetClassNameW(gui.hwndCaret,caret_class,ARRAYSIZE(caret_class)) ||
                   !_wcsicmp(caret_class,L"Edit") || !_wcsnicmp(caret_class,L"RichEdit",8) ||
                   !_wcsnicmp(caret_class,L"ComboBox",8) || !_wcsicmp(caret_class,L"#32770"))
                    return caret_fail("favorite_search_focus_caret_native_editor");
                POINT caret_point{gui.rcCaret.left,gui.rcCaret.top};
                if(ClientToScreen(gui.hwndCaret,&caret_point) && PtInRect(&c.bounds,caret_point)) {
                    const HWND hit=WindowFromPoint(caret_point);
                    if(!room_owns_hwnd(c,hit) || !native_composer_control_safe(hit))
                        return caret_fail("favorite_search_focus_caret_hit_conflict");
                }
            }
            // A complete fresh signed-in Chats tree, not inferred coordinates
            // of an old slot. The only visible Edit must be today's target.
            auto latest=all_controls(c);
            if(count(latest.get())<1 || count(latest.get())>4096 ||
               !same_semantic_main_scope(scope,semantic_main_name_scope(c,latest.get())))
                return caret_fail("favorite_search_focus_caret_tree_unverified");
            int edits=0;
            for(int i=0;i<count(latest.get());++i) {
                auto item=at(latest.get(),i); CONTROLTYPEID role=0; RECT r{};
                if(!item || item->get_CurrentControlType(&role)!=S_OK)
                    return caret_fail("favorite_search_focus_caret_tree_unverified");
                if(role!=UIA_EditControlTypeId) continue;
                if(login_password_kind(item.get())!=0 ||
                   item->get_CurrentBoundingRectangle(&r)!=S_OK)
                    return caret_fail("favorite_search_focus_caret_slot_conflict");
                if(explicit_bool(item.get(),UIA_IsOffscreenPropertyId)==1) continue;
                if(++edits!=1 || !same_slot(item.get(),r))
                    return caret_fail("favorite_search_focus_caret_slot_conflict");
            }
            if(edits!=1) return caret_fail("favorite_search_focus_caret_slot_conflict");
            return stable_caret_source(current,gui) ||
                caret_fail("favorite_search_focus_caret_scope_unverified");
        };
        auto focus_request_safe=[&] {
            if(!fresh_unique(true))
                return focus_fail("favorite_search_focus_target_unverified");
            if(!same_edit() || !typed_input_idle())
                return focus_fail("favorite_search_focus_context_unverified");
            if(explicit_bool(edit.get(),UIA_IsKeyboardFocusablePropertyId)!=1)
                return focus_fail("favorite_search_focusability_unverified");
            GUITHREADINFO gui{};
            const HWND current=composer_gui_focus(c,&gui);
            if(source_observed && requested_from!=current)
                return focus_fail("favorite_search_focus_context_unverified");
            const HWND popup=GetLastActivePopup(c.hwnd);
            if(!current || gui.hwndActive!=c.hwnd || !room_owns_hwnd(c,current) ||
               gui.hwndCapture || gui.hwndMenuOwner || gui.hwndMoveSize ||
               (popup && popup!=c.hwnd && IsWindowVisible(popup)))
                return focus_fail("favorite_search_focus_modal_unverified");
            const bool own_caret=win32_owned_search_hit(c,current,rect);
            const bool stale=gui.hwndCaret && !own_caret;
            const bool old_room=stale && !room_owns_hwnd(c,gui.hwndCaret);
            if(old_room && !departed_owns(gui.hwndCaret)) {
                // Arbitrary other/foreign roots remain blocked, including
                // a same-process window not explicitly pinned before main
                // activation or whose native PID/start/XID/HWND changed.
                if(departed_receipt && GetAncestor(gui.hwndCaret,GA_ROOT)!=departed_root)
                    return focus_fail("favorite_search_focus_departed_caret_other_root");
                return focus_fail(departed_receipt?"favorite_search_focus_departed_caret_unverified":
                                  "favorite_search_focus_foreign_caret");
            }
            if(source_observed && (requested_stale_caret!=stale || requested_departed_caret!=old_room ||
                (stale && (requested_caret!=gui.hwndCaret ||
                           !EqualRect(&requested_caret_rect,&gui.rcCaret)))))
                return focus_fail("favorite_search_focus_context_unverified");
            requested_departed_caret=old_room;
            if(stale && !same_root_stale_caret(current,gui))
                return focus_fail(caret_reason);
            requested_from=current;
            requested_stale_caret=stale;
            requested_caret=gui.hwndCaret;
            requested_caret_rect=gui.rcCaret;
            source_observed=true;
            wchar_t native_class[80]{};
            if(!GetClassNameW(current,native_class,ARRAYSIZE(native_class)))
                return focus_fail("favorite_search_focus_native_unverified");
            if((!_wcsicmp(native_class,L"Edit") || !_wcsnicmp(native_class,L"RichEdit",8) ||
                !_wcsnicmp(native_class,L"ComboBox",8) || !_wcsicmp(native_class,L"#32770")) && !own_caret)
                return focus_fail("favorite_search_focus_foreign_edit");
            IUIAutomationElement *raw=nullptr;
            const HRESULT reported_status=c.uia->GetFocusedElement(&raw);
            Ptr<IUIAutomationElement> reported(raw);
            if(reported_status!=S_OK || !reported) {
                // For this ONLY-click route, absence of a UIA focus proxy
                // is not actual keyboard authorization. A nonnull failed
                // proxy or an ordinary focus request still fails closed.
                if(stale && !reported && stable_caret_source(current,gui))
                    return true;
                return focus_fail("favorite_search_focus_uia_unavailable");
            }
            RECT r{}; CONTROLTYPEID role=0;
            BOOL password=FALSE;
            if(reported->get_CurrentControlType(&role)!=S_OK)
                return focus_fail("favorite_search_focus_role_unverified");
            const int password_kind=login_password_kind(reported.get());
            if(password_kind==1 || (reported->get_CurrentIsPassword(&password)==S_OK && password))
                return focus_fail("favorite_search_focus_password_unverified");
            UIA_HWND concrete=nullptr; BOOL root_member=FALSE;
            if(reported->get_CurrentNativeWindowHandle(&concrete)==S_OK && concrete &&
               !room_owns_hwnd(c,reinterpret_cast<HWND>(concrete))) {
                // Only a concrete focus proxy in the exact prior window
                // is a permissible stale receipt for the click-only path.
                // Unknown or actual foreign focus still forbids action.
                const bool safe_role=role==UIA_EditControlTypeId || role==UIA_WindowControlTypeId ||
                    role==UIA_PaneControlTypeId || role==UIA_GroupControlTypeId ||
                    role==UIA_ListControlTypeId || role==UIA_TextControlTypeId;
                if(old_room && safe_role && departed_owns(reinterpret_cast<HWND>(concrete)) &&
                   stable_caret_source(current,gui)) return true;
                return focus_fail("favorite_search_focus_foreign_window");
            }
            if(password_kind!=0 && (!stale || role==UIA_EditControlTypeId))
                return focus_fail("favorite_search_focus_password_unverified");
            int provider=0,root_provider=0;
            if(!concrete && reported->get_CurrentProcessId(&provider)==S_OK && provider>0 && DWORD(provider)!=c.pid &&
               !(c.root->get_CurrentProcessId(&root_provider)==S_OK && root_provider==provider))
                return focus_fail("favorite_search_focus_foreign_window");
            const bool located=reported->get_CurrentBoundingRectangle(&r)==S_OK && !IsRectEmpty(&r);
            RECT overlap{};
            if(located && !IntersectRect(&overlap,&r,&c.bounds))
                return focus_fail("favorite_search_focus_foreign_geometry");
            const bool scoped=located && scoped_diagnostic_name_member(c,reported.get(),r);
            if(stale) {
                // UIA's stale focus proxy is not the click destination.
                // It must not positively describe another Edit, password,
                // editable or foreign surface. A different real Edit
                // cannot become an input source by this exception.
                if(role==UIA_EditControlTypeId) {
                    if(!scoped || !same_slot(reported.get(),r))
                        return focus_fail("favorite_search_focus_foreign_edit");
                } else {
                    const bool passive=role==UIA_WindowControlTypeId || role==UIA_PaneControlTypeId ||
                        role==UIA_ListControlTypeId || role==UIA_ListItemControlTypeId ||
                        role==UIA_DataGridControlTypeId || role==UIA_DataItemControlTypeId ||
                        role==UIA_TabItemControlTypeId || role==UIA_ButtonControlTypeId ||
                        role==UIA_TextControlTypeId || role==UIA_HeaderControlTypeId ||
                        role==UIA_HeaderItemControlTypeId || role==UIA_ImageControlTypeId ||
                        role==UIA_ToolBarControlTypeId || role==UIA_GroupControlTypeId;
                    auto value=pattern<IUIAutomationValuePattern>(reported.get(),UIA_ValuePatternId,IID_IUIAutomationValuePattern);
                    BOOL ro=TRUE;
                    IUnknown *raw_text_edit=nullptr;
                    const bool text_edit=reported->GetCurrentPattern(UIA_TextEditPatternId,&raw_text_edit)==S_OK && raw_text_edit;
                    if(raw_text_edit) raw_text_edit->Release();
                    if(!passive || explicit_bool(reported.get(),UIA_IsTextEditPatternAvailablePropertyId)==1 ||
                       text_edit || (value && (value->get_CurrentIsReadOnly(&ro)!=S_OK || !ro)))
                        return focus_fail("favorite_search_focus_foreign_edit");
                }
                return stable_caret_source(current,gui) ||
                    focus_fail("favorite_search_focus_caret_scope_unverified");
            }
            if(c.uia->CompareElements(c.root.get(),reported.get(),&root_member)!=S_OK) root_member=FALSE;
            bool member=concrete || root_member;
            if(!member && scoped) {
                auto current_tree=all_controls(c); int matches=0, n=count(current_tree.get());
                if(n<1 || n>4096) return focus_fail("favorite_search_focus_membership_unverified");
                for(int i=0;i<n;++i) {
                    auto item=at(current_tree.get(),i); BOOL equal=FALSE;
                    if(!item || c.uia->CompareElements(item.get(),reported.get(),&equal)!=S_OK)
                        return focus_fail("favorite_search_focus_compare_failed");
                    if(equal) ++matches;
                }
                if(matches!=1) {
                    if(matches>1) return focus_fail("favorite_search_focus_ambiguous");
                    if(role==UIA_EditControlTypeId) return focus_fail("favorite_search_focus_membership_unverified");
                } else member=true;
            }
            if(role==UIA_EditControlTypeId) {
                if(!member || !scoped || !EqualRect(&r,&rect))
                    return focus_fail("favorite_search_focus_membership_unverified");
                BOOL exact=FALSE;
                if((c.uia->CompareElements(edit.get(),reported.get(),&exact)!=S_OK || !exact) &&
                   !(own_caret && same_slot(reported.get(),r) && focus_is(reported.get())))
                    return focus_fail("favorite_search_focus_foreign_edit");
            } else {
                auto reported_value=pattern<IUIAutomationValuePattern>(reported.get(),UIA_ValuePatternId,IID_IUIAutomationValuePattern);
                BOOL readonly=TRUE;
                IUnknown *text_edit_raw=nullptr;
                const bool text_edit=reported->GetCurrentPattern(UIA_TextEditPatternId,&text_edit_raw)==S_OK && text_edit_raw;
                if(text_edit_raw) text_edit_raw->Release();
                if(explicit_bool(reported.get(),UIA_ValueIsReadOnlyPropertyId)==0 ||
                   (reported_value && reported_value->get_CurrentIsReadOnly(&readonly)==S_OK && !readonly) ||
                   explicit_bool(reported.get(),UIA_IsTextEditPatternAvailablePropertyId)==1 || text_edit)
                    return focus_fail("favorite_search_focus_foreign_edit");
                if(role!=UIA_WindowControlTypeId && role!=UIA_PaneControlTypeId &&
                   role!=UIA_ListControlTypeId && role!=UIA_ListItemControlTypeId &&
                   role!=UIA_DataGridControlTypeId && role!=UIA_DataItemControlTypeId &&
                   role!=UIA_TabItemControlTypeId && role!=UIA_ButtonControlTypeId &&
                   role!=UIA_TextControlTypeId && role!=UIA_HeaderControlTypeId &&
                   role!=UIA_HeaderItemControlTypeId && role!=UIA_ImageControlTypeId)
                    return focus_fail("favorite_search_focus_role_unverified");
                // Wine can report a clipped or windowless non-edit from the
                // previous view. It is never the destination of SetFocus.
                // Require the owned Win32 focus chain and a fresh hit on
                // the sole verified Edit, both before and after the ACK.
                if(!member || !scoped) {
                    const POINT center{rect.left+(rect.right-rect.left)/2,rect.top+(rect.bottom-rect.top)/2};
                    const HWND host=WindowFromPoint(center);
                    if(!room_owns_hwnd(c,host) || !native_composer_control_safe(host) ||
                       (current!=c.hwnd && current!=host && !IsChild(current,host) && !IsChild(host,current)) ||
                       (gui.hwndCaret && !own_caret))
                        return focus_fail("favorite_search_focus_root_unverified");
                    // This is a semantic SetFocus request on a freshly
                    // enumerated exact live Edit, not a mouse click. The
                    // native host and slot proof above are sufficient for
                    // requesting focus; actual input still requires an
                    // exact Win32 caret and verified input target.
                    if(!fresh_unique(true))
                        return focus_fail("favorite_search_focus_target_unverified");
                    if(!same_edit() || explicit_bool(edit.get(),UIA_IsKeyboardFocusablePropertyId)!=1)
                        return focus_fail("favorite_search_focusability_unverified");
                }
            }
            return (composer_gui_focus(c)==current && same_edit() && typed_input_idle()) ||
                focus_fail("favorite_search_focus_context_unverified");
        };
        // Wine 11.8 IUIAutomationElement::SetFocus is E_NOTIMPL. Choose
        // one native focus click before the ACK when the exact live search
        // Edit is proved at its point. No global cursor move or X11 action.
        const POINT focus_point{rect.left+(rect.right-rect.left)/2,rect.top+(rect.bottom-rect.top)/2};
        HWND point_host=nullptr;
        const char *point_reason="favorite_search_native_point_unverified";
        const auto point_fail=[&](const char *reason) { point_reason=reason; return false; };
        const auto public_placeholder=[](BSTR label) {
            return same(label,L"채팅방, 참여자 검색") || same(label,L"채팅방 및 참여자 검색");
        };
        const bool semantic_point=public_placeholder(original_name.get());
        const auto contains_edit=[&](const RECT &r) {
            return r.left<=rect.left && r.top<=rect.top && r.right>=rect.right && r.bottom>=rect.bottom;
        };
        const auto inside_edit=[&](const RECT &r) {
            return r.left>=rect.left && r.top>=rect.top && r.right<=rect.right && r.bottom<=rect.bottom;
        };
        // Only a larger known noninteractive container or the exact public
        // placeholder can share this point. A second Edit, button, list
        // item, image, link, unknown role or foreign HWND vetoes the click.
        const auto passive_wrapper=[&](IUIAutomationElement *item,CONTROLTYPEID role) {
            if(role!=UIA_WindowControlTypeId && role!=UIA_PaneControlTypeId &&
               role!=UIA_GroupControlTypeId && role!=UIA_ToolBarControlTypeId &&
               role!=UIA_TabControlTypeId) return false;
            auto value=pattern<IUIAutomationValuePattern>(item,UIA_ValuePatternId,IID_IUIAutomationValuePattern);
            BOOL ro=TRUE;
            if(login_password_kind(item)==1 || explicit_bool(item,UIA_IsPasswordPropertyId)==1 ||
               (explicit_bool(item,UIA_ValueIsReadOnlyPropertyId)==0 &&
                (!requested_stale_caret || value)) ||
               (value && (value->get_CurrentIsReadOnly(&ro)!=S_OK || !ro)) ||
               explicit_bool(item,UIA_IsTextEditPatternAvailablePropertyId)==1 ||
               pattern<IUIAutomationInvokePattern>(item,UIA_InvokePatternId,IID_IUIAutomationInvokePattern)) return false;
            UIA_HWND native=nullptr;
            if(item->get_CurrentNativeWindowHandle(&native)==S_OK && native &&
               !room_owns_hwnd(c,reinterpret_cast<HWND>(native))) return false;
            int provider=0,root_provider=0;
            if(item->get_CurrentProcessId(&provider)==S_OK && provider>0 && DWORD(provider)!=c.pid &&
               !(c.root->get_CurrentProcessId(&root_provider)==S_OK && root_provider==provider)) return false;
            return c.guard();
        };
        const auto passive_point=[&](IUIAutomationElement *item,CONTROLTYPEID role,const RECT &r) {
            if(!scoped_diagnostic_name_member(c,item,r) || login_password_kind(item)==1) return false;
            if(role==UIA_TextControlTypeId)
                return semantic_point && inside_edit(r) && public_placeholder(accessible_name(item).get()) &&
                    explicit_bool(item,UIA_ValueIsReadOnlyPropertyId)!=0 &&
                    explicit_bool(item,UIA_IsTextEditPatternAvailablePropertyId)!=1 &&
                    !pattern<IUIAutomationInvokePattern>(item,UIA_InvokePatternId,IID_IUIAutomationInvokePattern);
            return passive_wrapper(item,role) && contains_edit(r) && !EqualRect(&r,&rect);
        };
        const auto point_proof=[&](bool rebind) {
            if((rebind && !fresh_unique(true)) || !same_edit() || !exact_value(previous) ||
               !typed_input_idle()) return point_fail("favorite_search_native_point_state_unverified");
            const HWND host=WindowFromPoint(focus_point);
            if(!room_owns_hwnd(c,host) || !native_composer_control_safe(host) ||
               (point_host && host!=point_host)) return point_fail("favorite_search_native_point_host_unverified");
            POINT client_point=focus_point; RECT client{};
            if(!ScreenToClient(host,&client_point) || !GetClientRect(host,&client) ||
               !PtInRect(&client,client_point)) return point_fail("favorite_search_native_point_host_unverified");
            // Reject a meaningful, contradictory UIA point result. A
            // missing result or a same-root passive container is not proof
            // of the target; use the complete bounded live root tree below.
            IUIAutomationElement *point_raw=nullptr;
            const HRESULT point_status=c.uia->ElementFromPoint(focus_point,&point_raw);
            Ptr<IUIAutomationElement> under(point_raw);
            bool exact_point=false;
            if(under && point_status==S_OK) {
                CONTROLTYPEID role=0; RECT r{};
                if(under->get_CurrentControlType(&role)!=S_OK)
                    return point_fail("favorite_search_native_point_provider_conflict");
                const bool located=under->get_CurrentBoundingRectangle(&r)==S_OK && !IsRectEmpty(&r);
                BOOL equal=FALSE;
                exact_point=located && role==UIA_EditControlTypeId && same_slot(under.get(),r) &&
                    ((c.uia->CompareElements(edit.get(),under.get(),&equal)==S_OK && equal) || semantic_point);
                if(!exact_point && !(located?passive_point(under.get(),role,r):passive_wrapper(under.get(),role)))
                    return point_fail("favorite_search_native_point_provider_conflict");
            }
            // On Wine the same-root Qt wrapper or a missing result can cover
            // the whole native client. Only the known exact public search
            // placeholder may use independent visual-tree slot proof there.
            if(!exact_point && !semantic_point)
                return point_fail("favorite_search_native_point_provider_unavailable");
            auto current=all_controls(c);
            if(count(current.get())<1 || count(current.get())>4096 ||
               !same_semantic_main_scope(scope,semantic_main_name_scope(c,current.get())))
                return point_fail("favorite_search_native_point_tree_unverified");
            int targets=0;
            for(int i=0;i<count(current.get());++i) {
                auto item=at(current.get(),i); RECT r{}; CONTROLTYPEID role=0;
                if(!item || item->get_CurrentControlType(&role)!=S_OK)
                    return point_fail("favorite_search_native_point_tree_unverified");
                if(explicit_bool(item.get(),UIA_IsOffscreenPropertyId)==1) continue;
                if(item->get_CurrentBoundingRectangle(&r)!=S_OK)
                    return point_fail("favorite_search_native_point_tree_unverified");
                if(!PtInRect(&r,focus_point)) continue;
                if(role==UIA_EditControlTypeId) {
                    if(!same_slot(item.get(),r) || ++targets!=1)
                        return point_fail("favorite_search_native_point_overlap");
                } else if(!passive_point(item.get(),role,r))
                    return point_fail("favorite_search_native_point_overlap");
            }
            // When MSAA has actual point data, foreign or unrelated
            // roles must never be overridden by the UIA-tree fallback.
            VARIANT child{},role{},state{};
            IAccessible *raw_acc=nullptr;
            const HRESULT acc_status=AccessibleObjectFromPoint(focus_point,&raw_acc,&child);
            Ptr<IAccessible> acc(raw_acc);
            bool msaa_conflict=false;
            if(acc && acc_status==S_OK) {
                HWND owner=nullptr; LONG x=0,y=0,w=0,h=0;
                const bool owner_known=WindowFromAccessibleObject(acc.get(),&owner)==S_OK && owner;
                const bool owner_ok=owner_known && room_owns_hwnd(c,owner) &&
                    (owner==host || IsChild(owner,host) || IsChild(host,owner));
                if(owner_known && !owner_ok) msaa_conflict=true;
                else if(acc->get_accRole(child,&role)==S_OK && role.vt==VT_I4) {
                    if(!owner_ok && role.lVal!=ROLE_SYSTEM_CLIENT && role.lVal!=ROLE_SYSTEM_WINDOW)
                        msaa_conflict=true;
                    if(acc->get_accState(child,&state)==S_OK && state.vt==VT_I4 &&
                       (state.lVal&(STATE_SYSTEM_PROTECTED|STATE_SYSTEM_UNAVAILABLE|STATE_SYSTEM_INVISIBLE|STATE_SYSTEM_OFFSCREEN)))
                        msaa_conflict=true;
                    if(acc->accLocation(&x,&y,&w,&h,child)==S_OK && w>0 && h>0) {
                        const RECT r{x,y,x+w,y+h};
                        if(role.lVal==ROLE_SYSTEM_TEXT) {
                            if(!EqualRect(&r,&rect) || (state.vt==VT_I4 && (state.lVal&STATE_SYSTEM_READONLY)))
                                msaa_conflict=true;
                        } else if(role.lVal==ROLE_SYSTEM_STATICTEXT) {
                            BSTR label=nullptr;
                            if(!semantic_point || !inside_edit(r) ||
                               acc->get_accName(child,&label)!=S_OK || !public_placeholder(label))
                                msaa_conflict=true;
                            SysFreeString(label);
                        } else if((role.lVal!=ROLE_SYSTEM_CLIENT && role.lVal!=ROLE_SYSTEM_WINDOW &&
                                   role.lVal!=ROLE_SYSTEM_PANE && role.lVal!=ROLE_SYSTEM_GROUPING &&
                                   role.lVal!=ROLE_SYSTEM_TOOLBAR) || !contains_edit(r) || EqualRect(&r,&rect))
                            msaa_conflict=true;
                    } else if(role.lVal!=ROLE_SYSTEM_CLIENT && role.lVal!=ROLE_SYSTEM_WINDOW)
                        msaa_conflict=true;
                }
            } else if(acc) msaa_conflict=true;
            VariantClear(&state); VariantClear(&role); VariantClear(&child);
            if(msaa_conflict) return point_fail("favorite_search_native_point_msaa_conflict");
            if(targets!=1 || WindowFromPoint(focus_point)!=host || !same_edit() || !c.guard())
                return point_fail("favorite_search_native_point_state_unverified");
            point_host=host;
            return true;
        };
        auto standard_edit=[&] {
            wchar_t klass[24]{}; RECT actual{};
            if(!keyboard_guard() || focus==c.hwnd || !IsWindowUnicode(focus) ||
               !GetClassNameW(focus,klass,ARRAYSIZE(klass)) || _wcsicmp(klass,L"Edit") ||
               !GetWindowRect(focus,&actual) || !EqualRect(&actual,&rect)) return false;
            const LONG_PTR style=GetWindowLongPtrW(focus,GWL_STYLE);
            return (style&WS_CHILD) && !(style&(WS_DISABLED|ES_READONLY|ES_PASSWORD|ES_MULTILINE)) &&
                   native_composer_control_safe(focus);
        };
        auto selection_supported=[&] {
            SupportedTextSelection support=SupportedTextSelection_None;
            return text && text->get_SupportedTextSelection(&support)==S_OK && support!=SupportedTextSelection_None;
        };
        auto selection_exact=[&](const wchar_t *expected) {
            if(!selection_supported() || !keyboard_guard()) return false;
            IUIAutomationTextRangeArray *raw_ranges=nullptr;
            if(text->GetSelection(&raw_ranges)!=S_OK || !raw_ranges) return false;
            Ptr<IUIAutomationTextRangeArray> ranges(raw_ranges);
            int n=0;
            if(ranges->get_Length(&n)!=S_OK || n!=1) return false;
            IUIAutomationTextRange *raw_range=nullptr;
            if(ranges->GetElement(0,&raw_range)!=S_OK || !raw_range) return false;
            Ptr<IUIAutomationTextRange> range(raw_range);
            BSTR raw=nullptr;
            if(range->GetText(2048,&raw)!=S_OK || !raw) { SysFreeString(raw); return false; }
            String selected(raw);
            bool exact=same(selected.get(),expected);
            SecureZeroMemory(selected.get(),SysStringLen(selected.get())*sizeof(wchar_t));
            return exact && keyboard_guard();
        };
        // Choose exactly one transport before authorization. Do not start a
        // direct keyboard write when no safe cleanup transport is available.
        const bool standard=!setter && standard_edit();
        const bool selection=!setter && !standard && selection_supported();
        const bool acquire_focus=!setter && !keyboard_guard();
        bool native_point=false;
        if(acquire_focus) {
            if(!focus_request_safe()) return blocked(focus_reason);
            // A compact public search slot has an exact native point
            // transport; use it rather than Wine's unsupported SetFocus.
            native_point=point_proof(false);
            if(!native_point && semantic_point) return blocked(point_reason);
            if(requested_stale_caret && !native_point) return blocked(point_reason);
        }
        // Exactly one transport is selected before READY. No fallback
        // after a possible pointer/focus dispatch.
        typed_control_reply(setter?"wine_uia_value":acquire_focus?
            (requested_departed_caret?"wine_native_search_departed_point":
             requested_stale_caret?"wine_native_search_recover_point":
             native_point?"wine_native_search_point":"wine_uia_setfocus"):"wine_uia_caret");
        // A compact provider may expose exact document Value but no
        // selection API. For bounded short names, End+Backspace can clear
        // only the exact owned query with an independently verified prefix
        // after every single key; never repair a differing prefix.
        const bool prefix_clear=!setter && !standard && !selection && wcslen(query)<=32;
        if(!setter && !standard && !selection && !prefix_clear)
            return blocked("favorite_search_writer_unverified");
        if(!typed_input_idle()) return blocked("favorite_search_focus_unverified");
        String requested(SysAllocString(next));
        if(!requested) return blocked("favorite_search_writer_unverified");
        typed_control_reply("ready");
        if(std::getchar()!='1' || !fresh_unique(true) || !exact_value(previous) || !typed_input_idle())
            return blocked("favorite_search_predispatch_changed");
        if(acquire_focus) {
            // ACK authorizes this exact Edit's one focus request, not a
            // coordinate click, another field, or any text dispatch.
            if(!focus_request_safe()) return blocked(focus_reason);
            if(!exact_value(previous) || composer_gui_focus(c)!=requested_from || !typed_input_idle())
                return blocked("favorite_search_predispatch_changed");
            if(native_point) {
                if(!requested_stale_caret && (!point_proof(true) || composer_gui_focus(c)!=requested_from))
                    return blocked(point_reason);
                // The message pair is delivered only to the proved Win32
                // child/root at this point. The callback must survive a
                // change to the input focus caused by mouse-down itself;
                // no character or submit key is dispatched by this action.
                if(requested_stale_caret) {
                    // Genuine native cursor + one physical click, not a
                    // WM_LBUTTON message that may leave Qt focus unchanged.
                    // Reprove the original same-root stale caret and exact
                    // current search Edit after hover and before the click.
                    const auto action=favorite_search_focus_click(c,focus_point,point_host,[&] {
                        return focus_request_safe() && requested_stale_caret &&
                            point_proof(false) && composer_gui_focus(c)==requested_from &&
                            exact_value(previous) && c.guard();
                    });
                    if(action==FavoriteFocusClickResult::dispatch_unconfirmed)
                        return blocked("favorite_search_focus_recovery_dispatch_unconfirmed");
                    if(action!=FavoriteFocusClickResult::dispatched)
                        return blocked("favorite_search_focus_recovery_pointer_unverified");
                } else {
                    const int clicked=click_room_native_point(c,focus_point,[&] {
                        return same_edit() && exact_value(previous) &&
                               WindowFromPoint(focus_point)==point_host && c.guard();
                    });
                    if(clicked!=0) return blocked("favorite_search_native_point_dispatch_unconfirmed");
                }
            } else {
                const HRESULT focused_status=edit->SetFocus();
                if(focused_status==E_NOTIMPL) return blocked("favorite_search_setfocus_unsupported");
                if(focused_status!=S_OK) return blocked("favorite_search_setfocus_failed");
            }
            bool focused=false;
            for(int i=0;i<(requested_stale_caret?8:4);++i) {
                focus=composer_gui_focus(c);
                if(keyboard_guard()) { focused=true; break; }
                if(!same_edit()) break;
                Sleep(50);
            }
            if(!focused || !fresh_unique(true) || !exact_value(previous) || !typed_input_idle() || !keyboard_guard())
                return blocked(requested_stale_caret?"favorite_search_focus_recovery_postfocus_unverified":
                    native_point?"favorite_search_native_point_postfocus_unverified":"favorite_search_postfocus_unverified");
        }
        if(setter) {
            if(value->get_CurrentIsReadOnly(&ro)!=S_OK || ro) return blocked("favorite_search_predispatch_changed");
            if(value->SetValue(requested.get())!=S_OK) return blocked("favorite_search_write_uncertain");
        } else if(clear && standard) {
            if(!standard_edit() || !exact_value(previous)) return blocked("favorite_search_predispatch_changed");
            DWORD_PTR receipt=0;
            if(!SendMessageTimeoutW(focus,WM_SETTEXT,0,reinterpret_cast<LPARAM>(requested.get()),
                 SMTO_ABORTIFHUNG|SMTO_BLOCK|SMTO_ERRORONEXIT,400,&receipt) || receipt!=TRUE)
                return blocked("favorite_search_write_uncertain");
        } else if(clear && selection) {
            if(!keyboard_guard() || !exact_value(previous) || !selection_supported())
                return blocked("favorite_search_predispatch_changed");
            auto send_pair=[&](WORD key) {
                INPUT events[]={search_key(key,0,KEYEVENTF_EXTENDEDKEY),search_key(key,0,KEYEVENTF_EXTENDEDKEY|KEYEVENTF_KEYUP)};
                const UINT sent=SendInput(ARRAYSIZE(events),events,sizeof(INPUT));
                if(sent==1) SendInput(1,&events[1],sizeof(INPUT));
                return sent==ARRAYSIZE(events);
            };
            if(!send_pair(VK_HOME)) return blocked("favorite_search_write_uncertain");
            Sleep(40);
            if(!keyboard_guard() || !exact_value(previous) || !typed_input_idle())
                return blocked("favorite_search_write_uncertain");
            INPUT select[]={search_key(VK_SHIFT),search_key(VK_END,0,KEYEVENTF_EXTENDEDKEY),
                            search_key(VK_END,0,KEYEVENTF_EXTENDEDKEY|KEYEVENTF_KEYUP),search_key(VK_SHIFT,0,KEYEVENTF_KEYUP)};
            const UINT sent=SendInput(ARRAYSIZE(select),select,sizeof(INPUT));
            if(sent!=ARRAYSIZE(select)) {
                if(sent==2) SendInput(1,&select[2],sizeof(INPUT));
                if(sent>0) SendInput(1,&select[3],sizeof(INPUT));
                return blocked("favorite_search_write_uncertain");
            }
            Sleep(60);
            // Delete only after independent TextPattern proof of the exact
            // owned query selected in this same focused Edit.
            if(!selection_exact(query) || !exact_value(previous) || !typed_input_idle() || !keyboard_guard())
                return blocked("favorite_search_write_uncertain");
            if(!send_pair(VK_DELETE)) return blocked("favorite_search_write_uncertain");
        } else if(clear && prefix_clear) {
            if(!keyboard_guard() || !exact_value(previous)) return blocked("favorite_search_predispatch_changed");
            auto single_key=[&](WORD key,DWORD extended) {
                if(!keyboard_guard() || !typed_input_idle()) return false;
                INPUT events[]={search_key(key,0,extended),search_key(key,0,extended|KEYEVENTF_KEYUP)};
                const UINT sent=SendInput(ARRAYSIZE(events),events,sizeof(INPUT));
                if(sent==1) SendInput(1,&events[1],sizeof(INPUT));
                return sent==ARRAYSIZE(events);
            };
            if(!single_key(VK_END,KEYEVENTF_EXTENDEDKEY)) return blocked("favorite_search_write_uncertain");
            Sleep(40);
            if(!exact_value(query) || !keyboard_guard()) return blocked("favorite_search_write_uncertain");
            std::wstring prefix(query);
            const ULONGLONG deadline=GetTickCount64()+5000;
            while(!prefix.empty()) {
                if(GetTickCount64()>=deadline || !exact_value(prefix.c_str()) || !keyboard_guard())
                    return blocked("favorite_search_write_uncertain");
                const wchar_t last=prefix.back();
                prefix.pop_back();
                if(last>=0xdc00 && last<=0xdfff && !prefix.empty() && prefix.back()>=0xd800 && prefix.back()<=0xdbff)
                    prefix.pop_back();
                if(!single_key(VK_BACK,0)) return blocked("favorite_search_write_uncertain");
                Sleep(40);
                if(!exact_value(prefix.c_str()) || !keyboard_guard()) return blocked("favorite_search_write_uncertain");
            }
        } else {
            if(!keyboard_guard() || !exact_value(previous)) return blocked("favorite_search_predispatch_changed");
            size_t complete_units=0;
            auto guarded_search_keys=[&] {
                if(keyboard_guard()) return true;
                // A filtered-list refresh may invalidate the old UIA
                // proxy mid-write. Rebind only when that proxy is actually
                // stale, the SAME native focus/caret still occupies this
                // exact search slot, and every previously accepted code
                // unit is independently read back as the exact prefix.
                // No focus request, new click, or key replay here.
                if(same_edit() || !typed_input_idle() ||
                   !win32_owned_search_hit(c,focus,rect) ||
                   !fresh_unique(false)) return false;
                String prefix(SysAllocStringLen(query,static_cast<UINT>(complete_units)));
                if(!prefix) return false;
                const bool exact=exact_value(prefix.get());
                SecureZeroMemory(prefix.get(),SysStringLen(prefix.get())*sizeof(wchar_t));
                return exact && keyboard_guard();
            };
            const int rc=direct_unicode_keys(query,false,guarded_search_keys,true,&complete_units);
            // Losing the final caret observation after every pair was
            // accepted is not a new write or proof of the final Value.
            // It merely permits the read-only final verification below.
            if(!favorite_search_full_dispatch(rc,complete_units,wcslen(query)))
                return blocked("favorite_search_write_dispatch_incomplete");
        }
        // Native acceptance is not final Value proof. The filtered list
        // can reflow after keyboard dispatch; wait for two consecutive
        // independent exact, non-conflicting reads on the same main/slot.
        // The post-write phase is READ-ONLY (no focus/retype/clear/replay).
        // A different concrete field, root/process, or unrelated Value
        // cannot certify completion; the outer subprocess deadline still
        // bounds potentially slow Wine/UIA calls.
        const auto observation=favorite_search_settle(
            [&] {
                unsigned long long now=0;
                if(!c.guard() || !window_process_start(c.pid,now) || now!=started)
                    return FavoriteSearchValueState::blocked;
                // Provider availability may change on reflow, but this is
                // read-only; identity/semantic header/unique slot remain.
                if(!fresh_unique(false,false)) return FavoriteSearchValueState::pending;
                return value_observation(next,query);
            },[]{ return GetTickCount64(); },[](unsigned delay){ Sleep(delay); });
        if(observation==FavoriteSearchValueState::exact)
            return typed_control_reply("favorite_search_value_verified");
        return blocked(observation==FavoriteSearchValueState::blocked?
            "favorite_search_write_postvalue_conflict":"favorite_search_write_postvalue_unverified");
    }
    if(!pane) return blocked("favorite_search_complete_pane_unverified");
    if(!exact_value(expected_filter)) return blocked("favorite_search_query_unverified");
    auto scroll=pattern<IUIAutomationScrollPattern>(pane.get(),UIA_ScrollPatternId,IID_IUIAutomationScrollPattern);
    auto explicit_double=[](IUIAutomationElement *element,PROPERTYID id,double expected) {
        VARIANT v; VariantInit(&v);
        const bool ok=element->GetCurrentPropertyValueEx(id,TRUE,&v)==S_OK &&
            V_VT(&v)==VT_R8 && V_R8(&v)==expected;
        VariantClear(&v); return ok;
    };
    // Native standard list transport can independently establish completeness
    // even if Wine exposes no Scroll/Grid COM pattern. Never send list-count
    // messages to a windowless Qt/root HWND based on geometry alone.
    auto standard_list_count=[&]() -> long long {
        UIA_HWND raw=nullptr; RECT r{}; wchar_t klass[64]{};
        if(pane->get_CurrentNativeWindowHandle(&raw)!=S_OK || !raw) return -1;
        const HWND hwnd=reinterpret_cast<HWND>(raw);
        if(hwnd==c.hwnd || !room_owns_hwnd(c,hwnd) || !native_composer_control_safe(hwnd) ||
           !GetWindowRect(hwnd,&r) || !EqualRect(&r,&pane_rect) || !GetClassNameW(hwnd,klass,ARRAYSIZE(klass))) return -1;
        const UINT count_message=!_wcsicmp(klass,L"ListBox")?LB_GETCOUNT:!_wcsicmp(klass,L"SysListView32")?(0x1000+4):0;
        if(!count_message) return -1;
        const LONG_PTR style=GetWindowLongPtrW(hwnd,GWL_STYLE);
        for(const int bar:{SB_VERT,SB_HORZ}) {
            if(!(style&(bar==SB_VERT?WS_VSCROLL:WS_HSCROLL))) continue;
            SCROLLINFO info{}; info.cbSize=sizeof(info); info.fMask=SIF_RANGE|SIF_PAGE|SIF_POS;
            if(!GetScrollInfo(hwnd,bar,&info) || info.nPage==0 ||
               static_cast<long long>(info.nMax)-info.nMin+1>info.nPage || info.nPos!=info.nMin) return -1;
        }
        DWORD_PTR count_result=0;
        if(!SendMessageTimeoutW(hwnd,count_message,0,0,SMTO_ABORTIFHUNG|SMTO_BLOCK|SMTO_ERRORONEXIT,150,&count_result) ||
           count_result<1 || count_result>12 || !c.guard()) return -1;
        return static_cast<long long>(count_result);
    };
    auto fully_visible=[&] {
        BOOL vertical=TRUE,horizontal=TRUE; double vsize=0,hsize=0,vpercent=0,hpercent=0;
        RECT r{};
        if(!c.guard() || pane->get_CurrentBoundingRectangle(&r)!=S_OK || !EqualRect(&r,&pane_rect)) return false;
        if(scroll && scroll->get_CurrentVerticallyScrollable(&vertical)==S_OK && !vertical &&
           scroll->get_CurrentHorizontallyScrollable(&horizontal)==S_OK && !horizontal &&
           scroll->get_CurrentVerticalViewSize(&vsize)==S_OK && vsize==100.0 &&
           scroll->get_CurrentHorizontalViewSize(&hsize)==S_OK && hsize==100.0 &&
           scroll->get_CurrentVerticalScrollPercent(&vpercent)==S_OK && vpercent==-1.0 &&
           scroll->get_CurrentHorizontalScrollPercent(&hpercent)==S_OK && hpercent==-1.0) return true;
        return (explicit_bool(pane.get(),UIA_ScrollVerticallyScrollablePropertyId)==0 &&
            explicit_bool(pane.get(),UIA_ScrollHorizontallyScrollablePropertyId)==0 &&
            explicit_double(pane.get(),UIA_ScrollVerticalViewSizePropertyId,100.0) &&
            explicit_double(pane.get(),UIA_ScrollHorizontalViewSizePropertyId,100.0) &&
            explicit_double(pane.get(),UIA_ScrollVerticalScrollPercentPropertyId,-1.0) &&
            explicit_double(pane.get(),UIA_ScrollHorizontalScrollPercentPropertyId,-1.0)) ||
            standard_list_count()>0;
    };
    if(complete && !fully_visible()) return blocked("favorite_search_complete_scroll_unverified");
    IUIAutomationTreeWalker *raw_walker=nullptr;
    if(complete && (c.uia->get_RawViewWalker(&raw_walker)!=S_OK || !raw_walker))
        return blocked("favorite_search_complete_walker_unavailable");
    Ptr<IUIAutomationTreeWalker> walker(raw_walker);
    auto ancestor_of=[&](IUIAutomationElement *ancestor,IUIAutomationElement *child) {
        child->AddRef(); Ptr<IUIAutomationElement> current(child);
        for(int i=0;i<32;++i) {
            IUIAutomationElement *parent=nullptr;
            if(walker->GetParentElement(current.get(),&parent)!=S_OK || !parent) return false;
            current.reset(parent); BOOL same=FALSE;
            if(c.uia->CompareElements(current.get(),ancestor,&same)!=S_OK) return false;
            if(same) return true;
        }
        return false;
    };
    std::vector<std::pair<RECT,CONTROLTYPEID>> rows;
    bool tail_seen=false;
    LONG tail_top=0;
    const auto row_scope_error=[&](const char *category) {
        return blocked(recent_open?category:(visible?"favorite_search_visible_unverified":"favorite_search_complete_rows_unverified"));
    };
    const auto is_selected_row=[&](const RECT &r,CONTROLTYPEID role) {
        return role==selected_role && EqualRect(&r,&selected_rect);
    };
    const auto recent_hidden=[&](IUIAutomationElement *item,int property_offscreen) {
        if(!recent_open || property_offscreen==0) return false;
        BOOL off=FALSE;
        // A positive offscreen getter is equivalent to the explicit hidden
        // property when the latter is unavailable. A contrary live false
        // is not accepted by this fallback and remains a scope conflict.
        return item->get_CurrentIsOffscreen(&off)==S_OK && off;
    };
    for(int i=0;i<count(tree.get());++i) {
        auto e=at(tree.get(),i); CONTROLTYPEID role=0; RECT r{};
        if(!e || e->get_CurrentControlType(&role)!=S_OK)
            return blocked(recent_open?"recent_row_inventory_role_unverified":"favorite_search_complete_rows_unverified");
        if(role!=UIA_ListItemControlTypeId && role!=UIA_DataItemControlTypeId) continue;
        // Never skip a visible unproved candidate. A raw virtualized
        // offscreen/zero-area/disjoint node is not a currently visible
        // Chats row (the registered projection already excludes it).
        const int offscreen=explicit_bool(e.get(),UIA_IsOffscreenPropertyId);
        if((visible && offscreen==1) || recent_hidden(e.get(),offscreen)) continue;
        if(e->get_CurrentBoundingRectangle(&r)!=S_OK)
            return row_scope_error("recent_row_inventory_bounds_unavailable");
        if(recent_open) {
            const auto geometry=favorite_recent_row_geometry(r,pane_rect);
            if(geometry==FavoriteRecentRowGeometry::not_visible) continue;
            if(geometry==FavoriteRecentRowGeometry::ambiguous)
                return row_scope_error("recent_row_inventory_geometry_conflict");
            if(geometry==FavoriteRecentRowGeometry::tail_sliver) {
                if(tail_seen) return row_scope_error("recent_row_inventory_multiple_slivers");
                tail_seen=true;
                tail_top=r.top;
                continue;
            }
        } else if(IsRectEmpty(&r)) return row_scope_error("recent_row_inventory_bounds_unavailable");
        if((complete && (!ancestor_of(pane.get(),e.get()) || offscreen!=0)) ||
           !ordinary_name_member(c,e.get(),r,role,true))
            return row_scope_error("recent_row_inventory_scope_unverified");
        if(r.left<pane_rect.left || r.top<pane_rect.top || r.right>pane_rect.right || r.bottom>pane_rect.bottom)
            return row_scope_error("recent_row_inventory_geometry_conflict");
        // In the recent list only the SELECTED row receives mouse input:
        // require its exact native hit, not point/action authority on an
        // unrelated read-only row. Every row must still be a freshly
        // scoped root-descendant with the exact supplied raw Name digest.
        // Filtered favorites retain their preexisting all-point contract.
        if(visible && (!recent_open || is_selected_row(r,role)) &&
           !native_owned_point(c,result_title_point(r)))
            return row_scope_error("recent_row_inventory_selected_point_unverified");
        if(rows.size()>=row_limit) return row_scope_error("recent_row_inventory_count_unverified");
        for(const auto &old:rows) if(r.top<old.first.bottom && old.first.top<r.bottom)
            return row_scope_error("recent_row_inventory_overlap");
        rows.emplace_back(r,role);
    }
    if(tail_seen && std::any_of(rows.begin(),rows.end(),[&](const auto &item){return item.first.bottom>tail_top;}))
        return row_scope_error("recent_row_inventory_overlap");
    if(rows.empty()) return row_scope_error("recent_row_inventory_count_unverified");
    std::sort(rows.begin(),rows.end(),[](const auto &x,const auto &y){return x.first.top<y.first.top;});
    if(visible) {
        if(!exact_value(expected_filter) || !c.guard()) return blocked("favorite_search_query_unverified");
        if(!opening) {
            // Enumerate ALL whole visible rows, not a total result count.
            // Python requires exactly one exact name and every other
            // visible name positively different. Hidden rows still
            // require the explicit visible-only user confirmation.
            puts("favorite_search_visible_verified");
            for(const auto &item:rows) {
                const auto &r=item.first;
                std::printf("%ld,%ld,%ld,%ld,%d\n",r.left,r.top,r.right-r.left,r.bottom-r.top,int(item.second));
            }
            return 0;
        }
        // Match the exact raw BSTR label approved by the user without
        // exposing it in process arguments, logs or new persisted state.
        auto label_matches_digest=[&](BSTR label,const wchar_t *expected) {
            if(!label || !SysStringLen(label) || SysStringLen(label)>4096) return false;
            BCRYPT_ALG_HANDLE algorithm=nullptr; BCRYPT_HASH_HANDLE hash=nullptr;
            DWORD size=0,got=0; std::array<UCHAR,32> sum{};
            if(BCryptOpenAlgorithmProvider(&algorithm,BCRYPT_SHA256_ALGORITHM,nullptr,0)<0) return false;
            bool ok=BCryptGetProperty(algorithm,BCRYPT_OBJECT_LENGTH,reinterpret_cast<PUCHAR>(&size),sizeof(size),&got,0)>=0 &&
                size>0 && size<65536;
            std::vector<UCHAR> object(ok?size:0);
            if(ok) {
                ok=BCryptCreateHash(algorithm,&hash,object.data(),size,nullptr,0,0)>=0;
                if(ok) ok=BCryptHashData(hash,reinterpret_cast<PUCHAR>(label),SysStringByteLen(label),0)>=0 &&
                    BCryptFinishHash(hash,sum.data(),sum.size(),0)>=0;
            }
            if(hash) BCryptDestroyHash(hash);
            if(!object.empty()) SecureZeroMemory(object.data(),object.size());
            BCryptCloseAlgorithmProvider(algorithm,0);
            const wchar_t *digits=L"0123456789abcdef";
            for(size_t i=0;ok && i<sum.size();++i)
                ok=expected[2*i]==digits[sum[i]>>4] && expected[2*i+1]==digits[sum[i]&15];
            return ok;
        };
        auto label_equal=[&](BSTR label) { return label_matches_digest(label,label_digest); };
        if(!visible_witnesses.empty()) {
            if(visible_witnesses.size()!=rows.size())
                return blocked(recent_open?"recent_row_inventory_count_unverified":"favorite_search_open_visible_rows_changed");
            for(size_t i=0;i<rows.size();++i)
                if(visible_witnesses[i].role!=rows[i].second ||
                   !EqualRect(&visible_witnesses[i].rect,&rows[i].first))
                    return blocked(recent_open?"recent_row_inventory_witness_changed":"favorite_search_open_visible_rows_changed");
        }
        if(std::count_if(rows.begin(),rows.end(),[&](const auto &item){
            return item.second==selected_role && EqualRect(&item.first,&selected_rect);
        })!=1) return blocked("favorite_search_open_target_unverified");
        const POINT point=result_title_point(selected_rect);
        const char *point_conflict="favorite_search_open_point_scope_conflict";
        const auto at_selected_point=[&](IUIAutomationElement *item,CONTROLTYPEID role,const RECT &r) {
            point_conflict="favorite_search_open_point_scope_conflict";
            if(!PtInRect(&r,point) || !scoped_diagnostic_name_member(c,item,r) ||
               login_password_kind(item)==1) return false;
            if(role==UIA_ListItemControlTypeId || role==UIA_DataItemControlTypeId) {
                point_conflict="favorite_search_open_point_row_conflict";
                return role==selected_role && EqualRect(&r,&selected_rect);
            }
            // UIA read-only=false on a non-edit container alone is not a
            // positive editable provider. Only an actual Edit/Value/TextEdit
            // or other advertised action may veto the proven row point.
            const bool value_edit=explicit_bool(item,UIA_IsValuePatternAvailablePropertyId)==1 &&
                explicit_bool(item,UIA_ValueIsReadOnlyPropertyId)==0;
            const bool other_action=explicit_bool(item,UIA_IsInvokePatternAvailablePropertyId)==1 ||
                explicit_bool(item,UIA_IsTogglePatternAvailablePropertyId)==1 ||
                explicit_bool(item,UIA_IsExpandCollapsePatternAvailablePropertyId)==1;
            if(role==UIA_EditControlTypeId || value_edit ||
               explicit_bool(item,UIA_IsTextEditPatternAvailablePropertyId)==1 || other_action) {
                point_conflict="favorite_search_open_point_action_conflict";return false;
            }
            const bool inside=r.left>=selected_rect.left && r.top>=selected_rect.top &&
                r.right<=selected_rect.right && r.bottom<=selected_rect.bottom;
            const bool contains=r.left<=selected_rect.left && r.top<=selected_rect.top &&
                r.right>=selected_rect.right && r.bottom>=selected_rect.bottom;
            if(role==UIA_TextControlTypeId || role==UIA_ImageControlTypeId) {
                point_conflict="favorite_search_open_point_content_conflict";
                return inside;
            }
            if(role==UIA_ListControlTypeId || role==UIA_DataGridControlTypeId ||
               role==UIA_WindowControlTypeId || role==UIA_PaneControlTypeId ||
               role==UIA_GroupControlTypeId) {
                point_conflict="favorite_search_open_point_container_conflict";
                // Actual main Pane and Chats List can contain the whole
                // row. A passive in-row Pane/Group is also harmless. Do
                // not require a point-provider COM identity for these.
                return contains || (inside && (role==UIA_PaneControlTypeId || role==UIA_GroupControlTypeId));
            }
            point_conflict="favorite_search_open_point_action_conflict";
            return false;
        };
        HWND hit_host=nullptr;
        POINT client_point{};
        const char *reason="favorite_search_open_target_unverified";
        const auto gui_safe=[&]() {
            GUITHREADINFO gui{}; gui.cbSize=sizeof(gui);
            const DWORD thread=GetWindowThreadProcessId(c.hwnd,nullptr);
            // The native mouse action targets the exact proved host point,
            // not whichever UIA editor currently has focus. Require actual foreground
            // identity and a nonbusy native queue, not a keyboard caret.
            reason="favorite_search_open_point_gui_state";
            if(!thread || !IsWindowEnabled(c.hwnd) || !IsWindowVisible(c.hwnd) ||
               !GetGUIThreadInfo(thread,&gui) || (gui.hwndActive && gui.hwndActive!=c.hwnd) ||
               (gui.hwndFocus && !room_owns_hwnd(c,gui.hwndFocus)) ||
               gui.hwndCapture || gui.hwndMenuOwner || gui.hwndMoveSize ||
               (gui.flags&(GUI_INMOVESIZE|GUI_INMENUMODE|GUI_SYSTEMMENUMODE|GUI_POPUPMENUMODE)))
                return false;
            const HWND popup=GetLastActivePopup(c.hwnd);
            if(popup && popup!=c.hwnd && IsWindowVisible(popup)) {
                reason="favorite_search_open_point_popup_conflict";
                RECT popup_rect{},intersection{}; wchar_t popup_class[64]{};
                DWORD popup_pid=0;
                // An off-row inactive owned surface cannot receive the
                // re-proved mouse hit. A blocking modal/foreign/overlap
                // still vetoes. The root must remain positively enabled
                // and foreground with its actual native queue active.
                const bool tooltip=GetClassNameW(popup,popup_class,ARRAYSIZE(popup_class)) &&
                    !_wcsicmp(popup_class,L"tooltips_class32") &&
                    (GetWindowLongPtrW(popup,GWL_EXSTYLE)&WS_EX_NOACTIVATE);
                const bool inactive_owned=GetAncestor(popup,GA_ROOTOWNER)==c.hwnd &&
                    GetWindowThreadProcessId(popup,&popup_pid) && popup_pid==c.pid &&
                    gui.hwndActive==c.hwnd && IsWindowEnabled(c.hwnd) &&
                    (!gui.hwndFocus || room_owns_hwnd(c,gui.hwndFocus));
                if(!GetWindowRect(popup,&popup_rect) || IsRectEmpty(&popup_rect) ||
                   IntersectRect(&intersection,&popup_rect,&selected_rect) ||
                   !(tooltip || inactive_owned)) return false;
            }
            return true;
        };
        auto prove=[&]() {
            reason="favorite_search_open_target_unverified";
            if(!fresh_unique(false) || !exact_value(expected_filter) || !typed_input_idle()) return false;
            auto current=all_controls(c);
            if(count(current.get())<1 || count(current.get())>4096) return false;
            const auto latest=semantic_main_name_scope(c,current.get());
            if(!latest.verified() || latest.kind!=2 || !EqualRect(&scope.header,&latest.header)) return false;
            std::vector<std::pair<RECT,CONTROLTYPEID>> actual;
            bool actual_tail_seen=false;
            LONG actual_tail_top=0;
            Ptr<IUIAutomationElement> selected; int panes=0;
            for(int i=0;i<count(current.get());++i) {
                auto item=at(current.get(),i); CONTROLTYPEID role=0; RECT r{};
                if(!item || item->get_CurrentControlType(&role)!=S_OK) {
                    if(recent_open) reason="recent_row_inventory_role_unverified";
                    return false;
                }
                const int offscreen=explicit_bool(item.get(),UIA_IsOffscreenPropertyId);
                const bool list_item=role==UIA_ListItemControlTypeId || role==UIA_DataItemControlTypeId;
                if(offscreen==1 || (list_item && recent_hidden(item.get(),offscreen))) continue;
                const bool located=item->get_CurrentBoundingRectangle(&r)==S_OK && !IsRectEmpty(&r);
                if(located && PtInRect(&r,point) && !at_selected_point(item.get(),role,r)) {
                    reason=point_conflict;return false;
                }
                if(role==UIA_ListControlTypeId || role==UIA_DataGridControlTypeId) {
                    if(located && scoped_diagnostic_name_member(c,item.get(),r) && r.top>=rect.bottom &&
                       r.left>=c.bounds.left+chat_rail(width) && r.right-r.left>=width/3) {
                        if(!EqualRect(&r,&pane_rect)) return false;
                        ++panes;
                    }
                    continue;
                }
                if(!list_item) continue;
                if(item->get_CurrentBoundingRectangle(&r)!=S_OK) {
                    if(recent_open) reason="recent_row_inventory_bounds_unavailable";
                    return false;
                }
                if(recent_open) {
                    const auto geometry=favorite_recent_row_geometry(r,pane_rect);
                    if(geometry==FavoriteRecentRowGeometry::not_visible) continue;
                    if(geometry==FavoriteRecentRowGeometry::ambiguous) {
                        reason="recent_row_inventory_geometry_conflict";return false;
                    }
                    if(geometry==FavoriteRecentRowGeometry::tail_sliver) {
                        if(actual_tail_seen) {reason="recent_row_inventory_multiple_slivers";return false;}
                        actual_tail_seen=true;
                        actual_tail_top=r.top;
                        continue;
                    }
                } else if(IsRectEmpty(&r)) return false;
                if(!ordinary_name_member(c,item.get(),r,role,true)) {
                    if(recent_open) reason="recent_row_inventory_scope_unverified";
                    return false;
                }
                if(r.left<pane_rect.left || r.top<pane_rect.top || r.right>pane_rect.right || r.bottom>pane_rect.bottom) {
                    if(recent_open) reason="recent_row_inventory_geometry_conflict";
                    return false;
                }
                if((!recent_open || is_selected_row(r,role)) && !native_owned_point(c,result_title_point(r))) {
                    if(recent_open) reason="recent_row_inventory_selected_point_unverified";
                    return false;
                }
                if(actual.size()>=row_limit) {
                    if(recent_open) reason="recent_row_inventory_count_unverified";
                    return false;
                }
                actual.emplace_back(r,role);
                if(!visible_witnesses.empty()) {
                    const auto witness=std::find_if(visible_witnesses.begin(),visible_witnesses.end(),
                        [&](const VisibleWitness &candidate) {
                            return candidate.role==role && EqualRect(&candidate.rect,&r);
                        });
                    if(witness==visible_witnesses.end()) {
                        reason=recent_open?"recent_row_inventory_witness_changed":"favorite_search_open_visible_rows_changed";return false;
                    }
                    ListNameProviderReceipt member_receipt; bool member_action_label=false;
                    const auto member_label=read_scoped_list_name(c,item.get(),r,member_receipt,member_action_label);
                    if(!label_matches_digest(member_label.text.get(),witness->digest.c_str())) {
                        reason=recent_open?"recent_row_inventory_label_changed":"favorite_search_open_visible_rows_changed";return false;
                    }
                }
                if(role==selected_role && EqualRect(&r,&selected_rect)) {
                    if(selected) return false;
                    selected=std::move(item);
                }
            }
            std::sort(actual.begin(),actual.end(),[](const auto &x,const auto &y){return x.first.top<y.first.top;});
            if(actual_tail_seen && std::any_of(actual.begin(),actual.end(),[&](const auto &item){return item.first.bottom>actual_tail_top;})) {
                reason=recent_open?"recent_row_inventory_overlap":"favorite_search_open_visible_rows_changed";return false;
            }
            if(panes!=1 || !selected || actual.size()!=rows.size()) {
                if(recent_open) reason="recent_row_inventory_count_unverified";
                return false;
            }
            for(size_t i=0;i<rows.size();++i)
                if(actual[i].second!=rows[i].second || !EqualRect(&actual[i].first,&rows[i].first)) return false;
            ListNameProviderReceipt receipt; bool action_label=false;
            const auto label=read_scoped_list_name(c,selected.get(),selected_rect,receipt,action_label);
            if(!label_equal(label.text.get())) {reason="favorite_search_open_label_changed";return false;}

            if(!gui_safe()) return false;
            const HWND host=WindowFromPoint(point);
            reason="favorite_search_open_point_provider_conflict";
            IUIAutomationElement *observed_raw=nullptr;
            const HRESULT observed_status=c.uia->ElementFromPoint(point,&observed_raw);
            Ptr<IUIAutomationElement> observed(observed_raw);
            if(observed && observed_status==S_OK) {
                RECT r{}; CONTROLTYPEID role=0;
                if(observed->get_CurrentControlType(&role)!=S_OK ||
                   observed->get_CurrentBoundingRectangle(&r)!=S_OK) return false;
                if(!at_selected_point(observed.get(),role,r)) {reason=point_conflict;return false;}
            }
            reason="favorite_search_open_point_host_unverified";
            if(!room_owns_hwnd(c,host) || !native_composer_control_safe(host) ||
               (hit_host && hit_host!=host) || !native_owned_point(c,point)) return false;
            reason="favorite_search_open_point_disabled";
            if(explicit_bool(selected.get(),UIA_IsEnabledPropertyId)==0) return false;
            POINT local=point; RECT client{};
            reason="favorite_search_open_point_client_geometry";
            if(!ScreenToClient(host,&local) || !GetClientRect(host,&client) ||
               !PtInRect(&client,local) || local.x<0 || local.y<0 || local.x>32767 || local.y>32767) return false;
            // An actual selected row and root point are already independently
            // proved. Treat positive contrary MSAA controls as vetoes;
            // unavailable MSAA role/bounds do not manufacture identities.
            VARIANT child{},role{},state{}; IAccessible *raw_acc=nullptr;
            const HRESULT acc_hr=AccessibleObjectFromPoint(point,&raw_acc,&child);
            Ptr<IAccessible> acc(raw_acc);
            bool msaa_conflict=false;
            if(acc_hr==S_OK && acc) {
                HWND owner=nullptr;
                if(WindowFromAccessibleObject(acc.get(),&owner)==S_OK && owner &&
                   !room_owns_hwnd(c,owner)) msaa_conflict=true;
                if(acc->get_accRole(child,&role)==S_OK && role.vt==VT_I4) {
                    if(role.lVal==ROLE_SYSTEM_PUSHBUTTON || role.lVal==ROLE_SYSTEM_CHECKBUTTON ||
                       role.lVal==ROLE_SYSTEM_RADIOBUTTON || role.lVal==ROLE_SYSTEM_COMBOBOX ||
                       role.lVal==ROLE_SYSTEM_LINK || role.lVal==ROLE_SYSTEM_MENUITEM) msaa_conflict=true;
                    if(role.lVal==ROLE_SYSTEM_LISTITEM) {
                        LONG x=0,y=0,w=0,h=0;
                        if(acc->accLocation(&x,&y,&w,&h,child)==S_OK && w>0 && h>0) {
                            const RECT r{x,y,x+w,y+h};
                            if(!EqualRect(&r,&selected_rect)) {
                                // A distinct provider can expose the same
                                // row with extra list-padding. Accept only
                                // a full containing row in the same pane
                                // with the exact confirmed raw label.
                                BSTR raw_label=nullptr;
                                const bool same_row=r.left<=selected_rect.left && r.top<=selected_rect.top &&
                                    r.right>=selected_rect.right && r.bottom>=selected_rect.bottom &&
                                    r.left>=pane_rect.left && r.top>=pane_rect.top &&
                                    r.right<=pane_rect.right && r.bottom<=pane_rect.bottom &&
                                    acc->get_accName(child,&raw_label)==S_OK && label_equal(raw_label);
                                SysFreeString(raw_label);
                                if(!same_row) msaa_conflict=true;
                            }
                        }
                    }
                }
                if(acc->get_accState(child,&state)==S_OK && state.vt==VT_I4 &&
                   (state.lVal&(STATE_SYSTEM_PROTECTED|STATE_SYSTEM_UNAVAILABLE))) msaa_conflict=true;
            }
            VariantClear(&state);VariantClear(&role);VariantClear(&child);
            if(msaa_conflict) {reason="favorite_search_open_point_msaa_conflict";return false;}
            if(hit_host && (local.x!=client_point.x || local.y!=client_point.y)) {
                reason="favorite_search_open_point_client_geometry";return false;
            }
            hit_host=host;client_point=local;
            reason="favorite_search_open_target_unverified";
            return exact_value(expected_filter) && c.guard() && WindowFromPoint(point)==host && typed_input_idle();
        };
        if(!prove()) return blocked(reason);
        typed_control_reply("ready");
        if(std::getchar()!='1') return blocked("favorite_search_open_ack_missing");
        if(!prove()) return blocked(reason);
        // Live Wine accepted synchronous WM_LBUTTON* delivery without
        // opening a room. Use the real native cursor and Windows input
        // queue instead. Preserve the proved row/host and re-enumerate
        // after hover, before *any* button press.
        const HWND target=hit_host;
        const auto same_host=[&]() {
            unsigned long long now=0;
            POINT local=point; RECT client{};
            return c.bound() && window_process_start(c.pid,now) && now==started &&
                room_owns_hwnd(c,target) && native_composer_control_safe(target) &&
                ScreenToClient(target,&local) && GetClientRect(target,&client) &&
                PtInRect(&client,local) && local.x==client_point.x && local.y==client_point.y;
        };
        const auto observe_pointer=[&]() {
            using O=FavoritePointerObservation;
            POINT cursor{}; RECT clip{};
            reason="favorite_search_open_cursor_root_changed";
            if(!c.guard()) return O::blocked;
            reason="favorite_search_open_cursor_host_changed";
            if(!same_host() || hit_host!=target) return O::blocked;
            reason="favorite_search_open_cursor_clip_unverified";
            if(!GetClipCursor(&clip) || !PtInRect(&clip,point)) return O::blocked;
            reason="favorite_search_open_cursor_hit_changed";
            if(WindowFromPoint(point)!=target || !native_owned_point(c,point)) return O::blocked;
            reason="favorite_search_open_cursor_input_busy";
            if(!typed_input_idle()) return O::blocked;
            reason="favorite_search_open_cursor_read_unverified";
            if(!GetCursorPos(&cursor)) return O::blocked;
            reason="favorite_search_open_cursor_position_unverified";
            if(cursor.x!=point.x || cursor.y!=point.y) return O::position_pending;
            return O::ready;
        };
        const auto same_pointer=[&]() {return observe_pointer()==FavoritePointerObservation::ready;};
        if(!c.guard() || !same_host() || WindowFromPoint(point)!=target || !typed_input_idle())
            return blocked("favorite_search_open_point_host_unverified");
        RECT clip{};
        // Never clear an unexplained clip, warping outside a restriction,
        // or alter the X11 pointer/window. A valid target must be in the
        // native current cursor bounds; a failed warp is not a click.
        if(!GetClipCursor(&clip) || !PtInRect(&clip,point))
            return blocked("favorite_search_open_cursor_clip_unverified");
        if(!SetCursorPos(point.x,point.y))
            return blocked("favorite_search_open_cursor_move_unconfirmed");
        Sleep(50);
        if(!favorite_pointer_settle(observe_pointer,[](DWORD delay){Sleep(delay);})) return blocked(reason);
        if(!prove()) return blocked(reason);
        // Once the fresh row/overlap evidence has been acquired, a new
        // pointer change is evidence to stop, not to move again or wait.
        if(!same_pointer()) return blocked(reason);

        INPUT click[2]{};
        click[0].type=click[1].type=INPUT_MOUSE;
        click[0].mi.dwFlags=MOUSEEVENTF_LEFTDOWN;
        click[1].mi.dwFlags=MOUSEEVENTF_LEFTUP;
        const auto dispatch_pair=[&]() {
            const UINT sent=SendInput(ARRAYSIZE(click),click,sizeof(INPUT));
            if(sent==1) SendInput(1,&click[1],sizeof(INPUT)); // release only, never retry a down
            return sent==ARRAYSIZE(click);
        };
        const auto main_left=[&]() {
            return GetForegroundWindow()!=c.hwnd && same_host();
        };
        // The entire exact raw row, query, list and overlapping UIA/MSAA
        // controls were proved after hover immediately before the first
        // click. Selecting it can naturally remove the Edit's caret or
        // focus-related Value provider. Requiring a second UIA query
        // within one physical double-click is not a valid precondition.
        // Do not re-enumerate, refocus, retype, or reposition here. Stop
        // on a changed actual Win32 root, host, point, popup, or input.
        const auto interclick=[&]() {
            using Post=FavoriteMousePost;
            reason="favorite_search_open_interclick_root_changed";
            if(!c.guard()) return Post::blocked;
            reason="favorite_search_open_interclick_host_changed";
            if(!same_host() || hit_host!=target) return Post::blocked;
            RECT clip{};POINT cursor{};
            reason="favorite_search_open_interclick_clip_changed";
            if(!GetClipCursor(&clip) || !PtInRect(&clip,point)) return Post::blocked;
            reason="favorite_search_open_interclick_cursor_changed";
            if(!GetCursorPos(&cursor) || cursor.x!=point.x || cursor.y!=point.y) return Post::blocked;
            reason="favorite_search_open_interclick_hit_changed";
            if(WindowFromPoint(point)!=target || !native_owned_point(c,point)) return Post::blocked;
            reason="favorite_search_open_interclick_input_busy";
            if(!physical_modifiers_idle()) return Post::blocked;
            for(const int key:{VK_RBUTTON,VK_MBUTTON,VK_XBUTTON1,VK_XBUTTON2,int('F')})
                if(GetAsyncKeyState(key)&0x8000) return Post::blocked;

            reason="favorite_search_open_interclick_gui_changed";
            GUITHREADINFO gui{}; gui.cbSize=sizeof(gui);
            const DWORD thread=GetWindowThreadProcessId(c.hwnd,nullptr);
            if(!thread || !IsWindowEnabled(c.hwnd) || !IsWindowVisible(c.hwnd) ||
               !GetGUIThreadInfo(thread,&gui) || (gui.hwndActive && gui.hwndActive!=c.hwnd) ||
               (gui.hwndFocus && !room_owns_hwnd(c,gui.hwndFocus)) ||
               gui.hwndMenuOwner || gui.hwndMoveSize ||
               (gui.flags&(GUI_INMOVESIZE|GUI_INMENUMODE|GUI_SYSTEMMENUMODE|GUI_POPUPMENUMODE)))
                return Post::blocked;
            // A foreign capture is never ours. A capture inside the same
            // proved root, or our just-queued button-up still processing,
            // must settle before a second press; never release a real
            // foreign input or dispatch a second click while captured.
            reason="favorite_search_open_interclick_capture_conflict";
            if(gui.hwndCapture && !room_owns_hwnd(c,gui.hwndCapture)) return Post::blocked;
            reason="favorite_search_open_interclick_release_unconfirmed";
            if(gui.hwndCapture || (GetAsyncKeyState(VK_LBUTTON)&0x8000)) return Post::release_pending;
            if(!gui_safe()) {
                reason=std::strcmp(reason,"favorite_search_open_point_popup_conflict")==0?
                    "favorite_search_open_interclick_popup_conflict":"favorite_search_open_interclick_gui_changed";
                return Post::blocked;
            }
            // The checks above may take native calls. Check actual identity
            // and cursor again without any UIA/COM provider call.
            reason="favorite_search_open_interclick_root_changed";
            if(!c.guard()) return Post::blocked;
            reason="favorite_search_open_interclick_hit_changed";
            if(!same_host() || WindowFromPoint(point)!=target || !native_owned_point(c,point))
                return Post::blocked;
            reason="favorite_search_open_interclick_cursor_changed";
            if(!GetCursorPos(&cursor) || cursor.x!=point.x || cursor.y!=point.y) return Post::blocked;
            reason="favorite_search_open_interclick_input_busy";
            if(!typed_input_idle()) return Post::blocked;
            return Post::ready;
        };
        if(!gui_safe()) return blocked(reason);
        // An actual native gesture, with no WM_LBUTTON message fallback.
        // Do not falsify event timestamps, adjust the double-click setting
        // or retry a click after an uncertain transport.
        const auto gesture=favorite_mouse_gesture(
            []{return GetDoubleClickTime();},[]{return GetTickCount64();},
            [](DWORD delay){Sleep(delay);},same_pointer,main_left,interclick,dispatch_pair);
        switch(gesture) {
        case FavoriteMouseResult::cursor_changed:
            return blocked(reason);
        case FavoriteMouseResult::first_uncertain:
            return blocked("favorite_search_open_first_click_unconfirmed");
        case FavoriteMouseResult::first_dispatched:
            return typed_control_reply("favorite_search_open_first_click_dispatched");
        case FavoriteMouseResult::after_first_changed:
            return blocked(reason);
        case FavoriteMouseResult::release_unconfirmed:
            return blocked("favorite_search_open_interclick_release_unconfirmed");
        case FavoriteMouseResult::interval_unverified:
            return blocked("favorite_search_open_double_window_unverified");
        case FavoriteMouseResult::interval_elapsed:
            return blocked("favorite_search_open_double_window_elapsed");
        case FavoriteMouseResult::double_uncertain:
            return blocked("favorite_search_open_double_click_unconfirmed");
        case FavoriteMouseResult::double_dispatched:
            // Queue acceptance is not room opening. Python independently
            // verifies the actual separate room, exact title/full identity.
            return typed_control_reply("favorite_search_open_double_click_dispatched");
        }
        return blocked("favorite_search_open_dispatch_unconfirmed");
    }
    // The visual/provider tree alone does not prove there are no hidden
    // duplicate results. Require an authoritative Grid row count, or the
    // actual owned MSAA list child count AND each child's exact rectangle.
    const long long standard_count=standard_list_count();
    bool count_proved=standard_count>=0 && standard_count==static_cast<long long>(rows.size());
    if(standard_count>=0 && !count_proved) return blocked("favorite_search_complete_count_unverified");
    auto grid=pattern<IUIAutomationGridPattern>(pane.get(),UIA_GridPatternId,IID_IUIAutomationGridPattern);
    int grid_rows=0,grid_cols=0;
    if(grid) {
        if(grid->get_CurrentRowCount(&grid_rows)!=S_OK || grid->get_CurrentColumnCount(&grid_cols)!=S_OK ||
           grid_cols!=1 || grid_rows!=int(rows.size())) return blocked("favorite_search_complete_count_unverified");
        count_proved=true;
    }
    if(!count_proved) {
        VARIANT row_count{},column_count{};
        const bool known=pane->GetCurrentPropertyValueEx(UIA_GridRowCountPropertyId,TRUE,&row_count)==S_OK &&
            pane->GetCurrentPropertyValueEx(UIA_GridColumnCountPropertyId,TRUE,&column_count)==S_OK &&
            V_VT(&row_count)==VT_I4 && V_VT(&column_count)==VT_I4;
        if(known) count_proved=V_I4(&row_count)==int(rows.size()) && V_I4(&column_count)==1;
        VariantClear(&column_count); VariantClear(&row_count);
        if(known && !count_proved) return blocked("favorite_search_complete_count_unverified");
    }
    if(!count_proved) {
        auto legacy=pattern<IUIAutomationLegacyIAccessiblePattern>(pane.get(),UIA_LegacyIAccessiblePatternId,IID_IUIAutomationLegacyIAccessiblePattern);
        IAccessible *raw=nullptr; int child_id=-1;
        if(!legacy || legacy->GetIAccessible(&raw)!=S_OK || !raw) { if(raw) raw->Release(); return blocked("favorite_search_complete_count_unverified"); }
        Ptr<IAccessible> acc(raw); HWND owner=nullptr; LONG children=0;
        if(legacy->get_CurrentChildId(&child_id)!=S_OK || child_id!=CHILDID_SELF ||
           WindowFromAccessibleObject(acc.get(),&owner)!=S_OK || !room_owns_hwnd(c,owner) ||
           acc->get_accChildCount(&children)!=S_OK || children!=LONG(rows.size())) return blocked("favorite_search_complete_count_unverified");
        std::vector<bool> matched(rows.size(),false);
        for(LONG id=1;id<=children;++id) {
            VARIANT child; VariantInit(&child); V_VT(&child)=VT_I4; V_I4(&child)=id;
            LONG x=0,y=0,w=0,h=0;
            if(acc->accLocation(&x,&y,&w,&h,child)!=S_OK) return blocked("favorite_search_complete_count_unverified");
            RECT r{x,y,x+w,y+h}; int index=-1;
            for(size_t i=0;i<rows.size();++i) if(EqualRect(&r,&rows[i].first)) { if(index!=-1) return blocked("favorite_search_complete_count_unverified"); index=int(i); }
            if(index<0 || matched[size_t(index)]) return blocked("favorite_search_complete_count_unverified");
            matched[size_t(index)]=true;
        }
        count_proved=true;
    }
    if(!count_proved || (standard_count>=0 && standard_list_count()!=standard_count))
        return blocked("favorite_search_complete_count_unverified");
    if(!fully_visible()) return blocked("favorite_search_complete_scroll_unverified");
    if(!exact_value(expected_filter) || !c.guard()) return blocked("favorite_search_query_unverified");
    std::sort(rows.begin(),rows.end(),[](const auto &a,const auto &b){return a.first.top<b.first.top;});
    puts("favorite_search_complete_verified");
    for(const auto &item:rows) { const auto &r=item.first; std::printf("%ld,%ld,%ld,%ld,%d\n",r.left,r.top,r.right-r.left,r.bottom-r.top,int(item.second)); }
    return 0;
}

static int act(Client &c,const wchar_t *mode,const wchar_t *name,const wchar_t *expected_text=nullptr) {
    if(!c.guard()) return !wcscmp(mode,L"main_search_shortcut")?typed_control_reply("precondition_unverified:invalid_context"):32;
    if(favorite_search_mode(mode)) return favorite_search_operation(c,mode,name,expected_text);
    if(!wcscmp(mode,L"attach_room_photo")) return attach_photo(c,expected_text);
    if(!wcscmp(mode,L"diagnose_input_compare")) {
        search_clip_quiet=true;
        return diagnose_input_compare(c,name,expected_text);
    }
    if(!wcscmp(mode,L"probe")) return probe(c);
    if(!wcscmp(mode,L"observe_chat_tab_state")) return observe_chat_tab_state(c);
    if(!wcscmp(mode,L"observe_friends_tab_state")) return observe_chat_tab_state(c,true);
    if(!wcscmp(mode,L"keyboard_main_tab")) return keyboard_main_tab(c,expected_text,!wcscmp(name,L"친구"));
    if(!wcscmp(mode,L"main_search_shortcut")) return main_search_shortcut(c,expected_text);
    if(!wcscmp(mode,L"direct_reviewed_open")) return direct_reviewed_open(c,expected_text);
    if(!wcscmp(mode,L"probe_reviewed_owner")) return direct_reviewed_open(c,expected_text,true);
    if(!wcscmp(mode,L"probe_result_hit")) return direct_reviewed_open(c,expected_text,true,true);
    if(!wcscmp(mode,L"inspect_login")) return inspect_login_fields(c);
    if(!wcsncmp(mode,L"login_",6)) return login_operation(c,mode);
    if(!wcscmp(mode,L"observe_main_panel")) return inspect(c,nullptr,false,nullptr,nullptr,false,false,true,true);
    if(!wcscmp(mode,L"inspect_panel")) return inspect(c,nullptr,false,nullptr,nullptr,false,false,true);
    if(!wcscmp(mode,L"inspect_target_panel")) return inspect(c,name,false,nullptr,nullptr,false,false,true);
    if(!wcscmp(mode,L"inspect_names_panel")) return inspect(c,nullptr,false,nullptr,nullptr,true,false,true);
    if(!wcscmp(mode,L"inspect_recent_panel")) return inspect(c,nullptr,false,nullptr,nullptr,true,false,true,false,nullptr,false,false,true);
    if(!wcscmp(mode,L"inspect_names_for_title_panel")) return inspect(c,nullptr,false,nullptr,nullptr,true,false,true,false,name);
    if(!wcscmp(mode,L"inspect")) return inspect(c);
    if(!wcscmp(mode,L"inspect_names")) return inspect(c,nullptr,false,nullptr,nullptr,true);
    if(!wcscmp(mode,L"inspect_main_provider_diagnostics")) return inspect(c,nullptr,false,nullptr,nullptr,true,false,false,false,nullptr,false,true);
    if(!wcscmp(mode,L"diagnostic_uia_action")) return diagnostic_uia_action(c,expected_text);
    if(!wcscmp(mode,L"probe_public_tab_hit")) return probe_public_tab_hit(c,name,expected_text);
    if(!wcscmp(mode,L"inspect_owner") || !wcscmp(mode,L"inspect_target")) return inspect(c,name);
    if(!wcscmp(mode,L"inspect_result_titles")) return inspect(c,name,false,nullptr,expected_text);
    if(!wcscmp(mode,L"inspect_room")) return inspect(c,nullptr,true);
    if(!wcscmp(mode,L"inspect_room_bubbles")) return inspect(c,nullptr,true,nullptr,nullptr,true,true);
    if(!wcscmp(mode,L"inspect_room_bubbles_diagnostics")) return inspect(c,nullptr,true,nullptr,nullptr,true,true,false,false,nullptr,true);
    if(!wcscmp(mode,L"inspect_room_names")) return inspect(c,nullptr,true,nullptr,nullptr,true);
    if(!wcscmp(mode,L"inspect_room_kind")) return inspect_room_kind(c);
    if(!wcscmp(mode,L"probe_room_structure")) return probe_room_structure(c);
    if(!wcscmp(mode,L"inspect_active_window_names")) return inspect_active_window_names(c);
    if(!wcscmp(mode,L"read_visible_bubbles")) return read_visible_bubbles(c,expected_text);
    if(!wcscmp(mode,L"read_visible_bubbles_readonly")) return read_visible_bubbles(c,expected_text,true);
    if(!wcscmp(mode,L"probe_history_bottom")) return probe_history_bottom(c,expected_text);
    if(!wcscmp(mode,L"inspect_chat_tree")) return inspect_chat_tree(c,false);
    if(!wcscmp(mode,L"inspect_chat_controls")) return inspect_chat_tree(c,true);
    if(!wcscmp(mode,L"read_search_value")) return read_search_value(c,name,expected_text);
    if(!wcscmp(mode,L"direct_search_keys")) return direct_search_keys(c,name,expected_text);
    if(!wcscmp(mode,L"inspect_self_review_composer") || !wcscmp(mode,L"self_review_keys") || !wcscmp(mode,L"self_review_send") ||
       !wcscmp(mode,L"inspect_current_review_composer") || !wcscmp(mode,L"current_review_keys") || !wcscmp(mode,L"current_review_send"))
        return self_review_operation(c,mode,expected_text);
    if(!wcscmp(mode,L"draft_qa_probe") || !wcscmp(mode,L"draft_qa_type") ||
       !wcscmp(mode,L"draft_qa_clear") || !wcscmp(mode,L"draft_qa_redraw"))
        return draft_qa_operation(c,mode,expected_text);
    if(!wcscmp(mode,L"inspect_room_composer_sources")) return inspect_room_composer_sources(c,expected_text);
    if(!wcscmp(mode,L"direct_room_keys")) return direct_room_keys(c,expected_text);
    if(!wcscmp(mode,L"direct_room_multiline")) return direct_room_multiline(c,expected_text);
    if(!wcscmp(mode,L"read_room_draft")) return read_room_draft(c,expected_text);
    if(!wcscmp(mode,L"direct_login_account") || !wcscmp(mode,L"direct_login_password"))
        return direct_login_keys(c,!wcscmp(mode,L"direct_login_password"));
    if(!wcscmp(mode,L"replace_search_query"))
        return replace_search_query(c,name,expected_text,SearchWrite::Ordinary);
    if(!wcscmp(mode,L"staged_search_query"))
        return replace_search_query(c,name,expected_text,SearchWrite::Staged);
    if(!wcscmp(mode,L"staged_search_clipboard"))
        return replace_search_query(c,name,expected_text,SearchWrite::NativeClipboard);
    if(!wcscmp(mode,L"staged_search_motion"))
        return replace_search_query(c,name,expected_text,SearchWrite::Motion);
    if(!wcscmp(mode,L"staged_search_focus_probe") || !wcscmp(mode,L"staged_public_search_edit_probe"))
        return observe_search_focus(c,expected_text,!wcscmp(mode,L"staged_public_search_edit_probe"));
    if(!wcscmp(mode,L"focus_main_search") || !wcscmp(mode,L"click_main_chat_tab"))
        return live_main_control(c,expected_text,!wcscmp(mode,L"click_main_chat_tab"));
    if(!wcscmp(mode,L"inspect_message")) return inspect(c,nullptr,true,expected_text);
    if(!wcscmp(mode,L"focus_room_composer")) return composer_focus(c,expected_text,true);
    if(!wcscmp(mode,L"check_room_composer_focus")) return check_room_keyboard_focus(c,expected_text);
    if(!wcscmp(mode,L"probe_room_composer_focus_facts")) return probe_room_composer_focus_facts(c,expected_text);
    if(!wcscmp(mode,L"probe_room_send_button") || !wcscmp(mode,L"invoke_room_send_button") ||
       !wcscmp(mode,L"legacy_room_send_button") || !wcscmp(mode,L"click_uia_room_send_button") ||
       !wcscmp(mode,L"click_room_send_button") || exact_send_button_mode(mode)) return room_send_button(c,mode,expected_text);
    if(!wcscmp(mode,L"tab")) {
        if(chat_view(c)) return 0;
        auto button=chat_zone(c,1);
        if(button) return invoke(c,button.get())?0:33;
        int examined=0;
        auto legacy=msaa_nav(c,1,examined);
        if(legacy.matches==1) return msaa_action(c,legacy,1)?0:33;
        return point_action(c,1)?0:33;
    }
    if(!wcscmp(mode,L"search")) {
        if(!chat_view(c)) return 34;
        if(edit(c,false)) return 0;
        auto button=named_zone(c,L"검색",2);
        if(button) return invoke(c,button.get())?0:35;
        int examined=0; auto legacy=msaa_nav(c,2,examined);
        if(legacy.matches==1) return msaa_action(c,legacy,2)?0:35;
        return point_action(c,2)?0:35;
    }
    if(!wcscmp(mode,L"query")) {
        if(!chat_view(c)) return 34;
        auto e=edit(c,false);
        if(!e || !value(e.get(),L"") || !c.guard()) return 36;
        auto p=pattern<IUIAutomationValuePattern>(e.get(),UIA_ValuePatternId,IID_IUIAutomationValuePattern);
        if(!p || FAILED(e->SetFocus()) || !c.guard() || !focus_is(e.get()) || !value(e.get(),L"")) return 36;
        String requested(SysAllocString(name));
        if(!requested || FAILED(p->SetValue(requested.get()))) return 37;
        return c.guard() && value(e.get(),name)?0:37;
    }
    if(!wcscmp(mode,L"open_selected")) return open_selected_chat(c);
    if(!wcscmp(mode,L"open")) {
        if(!chat_view(c)) return 34;
        auto e=edit(c,false);
        if(!e || !value(e.get(),name)) return 37;
        auto row=self_row(c,name);
        if(!row || !c.guard() || !value(e.get(),name)) return 38;
        return invoke(c,row.get())?0:39;
    }
    auto e=edit(c,true);
    if(!e) return 40;
    if(!wcscmp(mode,L"composer")) {
        if(!value(e.get(),L"") || !c.guard() || FAILED(e->SetFocus())) return 40;
        return c.guard() && focus_is(e.get()) && value(e.get(),L"")?0:40;
    }
    return c.guard() && focus_is(e.get()) && value(e.get(),L"테스트 성공!")?0:41;
}

// Target only the verified foreground Kakao HWND. No accelerator keys,
// coordinate clicks, input, or process termination.
static int native_window_action(const Client &c,const wchar_t *mode) {
    if(!c.guard() || GetAncestor(c.hwnd,GA_ROOT)!=c.hwnd || !IsWindowVisible(c.hwnd)) return 32;
    MONITORINFO monitor{};
    monitor.cbSize=sizeof(monitor);
    const bool have_work=GetMonitorInfoW(MonitorFromWindow(c.hwnd,MONITOR_DEFAULTTONULL),&monitor);
    const RECT work=monitor.rcWork;
    const RECT before=c.bounds;
    auto edge_aligned=[](LONG a,LONG b){ return a-b>=-16 && a-b<=16; };
    const bool covers=have_work && work.right-work.left>=160 && work.bottom-work.top>=160 &&
        edge_aligned(before.left,work.left) && edge_aligned(before.top,work.top) &&
        edge_aligned(before.right,work.right) && edge_aligned(before.bottom,work.bottom);
    if(!wcscmp(mode,L"window_state")) {
        puts(IsZoomed(c.hwnd)?"zoomed":covers?"covering":"normal");
        return 0;
    }
    if(!wcscmp(mode,L"window_maximize")) {
        if(IsZoomed(c.hwnd)||covers) {
            puts("maximized");
            return 0;
        }
        if(!c.guard() || !ShowWindowAsync(c.hwnd,SW_MAXIMIZE)) return 61;
        for(int i=0;i<14;i++) {
            Sleep(75);
            DWORD pid=0;
            if(GetForegroundWindow()!=c.hwnd || !c.bound() || !owner(c.hwnd,pid,c.title) || pid!=c.pid) return 32;
            if(IsZoomed(c.hwnd)) {
                puts("maximized");
                return 0;
            }
        }
        return 62;
    }
    if(!wcscmp(mode,L"window_restore")) {
        const bool zoomed=IsZoomed(c.hwnd)!=FALSE;
        if(!zoomed && !covers) return 60;
        if(!c.guard()) return 32;
        if(zoomed) {
            if(!ShowWindowAsync(c.hwnd,SW_RESTORE)) return 61;
        } else {
            const LONG w=work.right-work.left,h=work.bottom-work.top;
            if(!SetWindowPos(c.hwnd,nullptr,work.left+w/6,work.top+h/8,w*2/3,h*3/4,
                             SWP_NOZORDER|SWP_NOACTIVATE|SWP_ASYNCWINDOWPOS)) return 61;
        }
        for(int i=0;i<14;i++) {
            Sleep(75);
            DWORD pid=0; RECT after{};
            if(GetForegroundWindow()!=c.hwnd || !c.bound() || !owner(c.hwnd,pid,c.title) ||
               pid!=c.pid || !GetWindowRect(c.hwnd,&after)) return 32;
            if(!IsZoomed(c.hwnd) && ((before.right-before.left)-(after.right-after.left)>=16 ||
                                     (before.bottom-before.top)-(after.bottom-after.top)>=16)) {
                puts("restored");
                return 0;
            }
        }
        return 62;
    }
    if(!c.guard() || !PostMessageW(c.hwnd,WM_CLOSE,0,0)) return 61;
    for(int i=0;i<16;i++) {
        Sleep(75);
        DWORD pid=0;
        if(!IsWindow(c.hwnd) || !IsWindowVisible(c.hwnd) ||
           (GetWindowThreadProcessId(c.hwnd,&pid) && pid!=c.pid)) {
            puts("closed");
            return 0;
        }
    }
    return 62;
}

// Independent read-only context probe for window switching. Unlike Client,
// this may inspect an inactive top-level window, but it cannot activate it or
// enter UIA. Bind the server-selected XID to exactly one Wine HWND.
struct WindowContextScan {
    unsigned long long xid;
    HWND match=nullptr;
    unsigned matches=0;
    unsigned visited=0;
};

static BOOL CALLBACK scan_window_context(HWND win,LPARAM arg) {
    auto &scan=*reinterpret_cast<WindowContextScan *>(arg);
    if(++scan.visited>4096) return FALSE;
    if(whole_window_xid(win)!=scan.xid) return TRUE;
    // Count contradictory matches too, even if their title/executable does
    // not qualify: filtering before uniqueness could mask a conflicting HWND.
    ++scan.matches;
    scan.match=win;
    return scan.matches<=1;
}

struct WindowContextReceipt {
    HWND hwnd=nullptr;
    HWND foreground=nullptr;
    DWORD pid=0;
    unsigned long long process_start=0;
    RECT rect{};
};

static bool window_process_start(DWORD pid,unsigned long long &value) {
    HANDLE process=OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION,FALSE,pid);
    if(!process) return false;
    FILETIME created{},exited{},kernel{},user{};
    const bool ok=GetProcessTimes(process,&created,&exited,&kernel,&user)!=FALSE;
    CloseHandle(process);
    if(!ok) return false;
    value=(static_cast<unsigned long long>(created.dwHighDateTime)<<32)|created.dwLowDateTime;
    return value!=0;
}

static bool read_window_context(unsigned long long xid,const wchar_t *title,WindowContextReceipt &receipt) {
    WindowContextScan scan{xid};
    const HWND active=GetForegroundWindow();
    if(!EnumWindows(scan_window_context,reinterpret_cast<LPARAM>(&scan)) ||
       scan.matches!=1 || !scan.match) return false;
    const HWND win=scan.match;
    DWORD pid=0,again=0;
    RECT rect{},confirm{};
    unsigned long long started=0,restarted=0;
    if(GetAncestor(win,GA_ROOT)!=win || !owner(win,pid,title) ||
       whole_window_xid(win)!=xid || !GetWindowRect(win,&rect) ||
       !window_process_start(pid,started)) return false;
    const auto width=static_cast<long long>(rect.right)-rect.left;
    const auto height=static_cast<long long>(rect.bottom)-rect.top;
    if(width<=0 || height<=0 || width>32768 || height>32768) return false;
    // A process/window replacement, resize or active-window change during
    // this observation invalidates it, even when its display title matches.
    if(!owner(win,again,title) || again!=pid ||
       !window_process_start(again,restarted) || restarted!=started ||
       whole_window_xid(win)!=xid || GetAncestor(win,GA_ROOT)!=win ||
       !GetWindowRect(win,&confirm) || !EqualRect(&rect,&confirm) ||
       GetForegroundWindow()!=active) return false;
    receipt={win,active,pid,started,rect};
    return true;
}

// Typed window operations select an already inventoried exact Kakao HWND,
// not a browser-supplied action target or an arbitrary Win32 handle.
static bool exact_window_mode(const wchar_t *mode) {
    return !wcscmp(mode,L"window_maximize_exact") || !wcscmp(mode,L"window_restore_exact") ||
           !wcscmp(mode,L"window_activate_exact") || !wcscmp(mode,L"window_raise_exact");
}

static int exact_window_action(const wchar_t *mode,const wchar_t *title,const wchar_t *encoded) {
    unsigned long long xid=0,unexpected_main=0,hwnd=0,pid=0,start=0,source=0;
    long x=0,y=0,w=0,h=0; wchar_t trailing=0;
    if(!context_xid(L"KAKAO_EXPECTED_XID",xid) || !xid ||
       !context_xid(L"KAKAO_MAIN_CONTEXT_XID",unexpected_main) || unexpected_main ||
       !title || !*title || wcslen(title)>120 || !encoded || wcslen(encoded)>145 ||
       swscanf(encoded,L"%llu,%llu,%llu,%ld,%ld,%ld,%ld,%llu%lc",&hwnd,&pid,&start,&x,&y,&w,&h,&source,&trailing)!=8 ||
       !hwnd || hwnd>UINTPTR_MAX || !pid || pid>0xffffffffULL || !start || !source || source>0xffffffffULL ||
       x< -32768 || y< -32768 || x>32768 || y>32768 || w<=0 || h<=0 || w>32768 || h>32768)
        return typed_control_reply("precondition_unverified");
    const bool main=!wcscmp(title,L"KakaoTalk") || !wcscmp(title,L"카카오톡");
    if(!main && reserved_room_title(title)) return typed_control_reply("precondition_unverified");
    for(const wchar_t *p=title;*p;++p)
        if(*p<32 || (*p>=127 && *p<=159)) return typed_control_reply("precondition_unverified");
    const bool activate=!wcscmp(mode,L"window_activate_exact"),raise=!wcscmp(mode,L"window_raise_exact");
    const bool maximize=!wcscmp(mode,L"window_maximize_exact"),restore=!wcscmp(mode,L"window_restore_exact");
    if((!activate && source!=xid) || (activate && source==xid)) return typed_control_reply("precondition_unverified");
    const RECT expected{x,y,x+w,y+h};
    const HWND target=reinterpret_cast<HWND>(static_cast<uintptr_t>(hwnd));
    WindowContextReceipt first{};
    MONITORINFO work{}; work.cbSize=sizeof(work);
    bool zoomed=false,covering=false,same_owner_activation=false;
    WindowContextReceipt first_source{};
    DWORD first_source_thread=0;
    wchar_t first_source_title[128]{};
    const auto same_target=[&](const WindowContextReceipt &r) {
        return r.hwnd==target && r.pid==pid && r.process_start==start && IsWindowVisible(target) && !IsIconic(target);
    };
    const auto source_matches=[&](HWND foreground) {
        return foreground && GetAncestor(foreground,GA_ROOT)==foreground && IsWindowVisible(foreground) &&
               whole_window_xid(foreground)==source && GetForegroundWindow()==foreground;
    };
    // Wine 11.8 server/queue.c:set_foreground_window can reject an
    // unrelated helper's foreground request when the foreground process has
    // newer user input. Its win32u/window.c routes SWP_ASYNCWINDOWPOS to
    // the target owning thread, where an activating SetWindowPos calls
    // set_foreground_window as the already foreground *application*.
    // Select that method up front ONLY for a proved same-owner pair; never
    // replay a rejected foreground request, attach input threads, synthesize
    // keyboard/mouse input, or bypass a native modal/capture restriction.
    const auto same_owner_source=[&](HWND foreground,bool initial,bool &same_owner) {
        same_owner=false;
        if(!activate) return true;
        DWORD source_pid=0;
        const DWORD thread=GetWindowThreadProcessId(foreground,&source_pid);
        if(!thread || !source_pid || !source_matches(foreground)) return false;
        if(source_pid!=pid) return initial || !same_owner_activation;
        wchar_t caption[128]{};
        WindowContextReceipt observed{};
        if(!GetWindowTextW(foreground,caption,ARRAYSIZE(caption)) ||
           !read_window_context(source,caption,observed) || observed.hwnd!=foreground ||
           observed.foreground!=foreground || observed.pid!=pid || observed.process_start!=start ||
           !IsWindowEnabled(foreground) || IsIconic(foreground) || !IsWindowEnabled(target)) return false;
        GUITHREADINFO gui{}; gui.cbSize=sizeof(gui);
        const auto no_foreign_gui=[&](HWND window) {
            DWORD gui_pid=0;
            return !window || (GetWindowThreadProcessId(window,&gui_pid) && gui_pid==pid);
        };
        // The action is only visual activation of an exact native root.
        // A same-process stale focus wrapper is not keyboard authorization
        // or proof of a different active foreground. Foreign GUI state
        // and capture/menu/move-size still veto.
        if(!GetGUIThreadInfo(thread,&gui) || !no_foreign_gui(gui.hwndActive) ||
           !no_foreign_gui(gui.hwndFocus) ||
           gui.hwndCapture || gui.hwndMenuOwner || gui.hwndMoveSize ||
           (gui.flags&(GUI_INMOVESIZE|GUI_INMENUMODE|GUI_SYSTEMMENUMODE|GUI_POPUPMENUMODE))) return false;
        const HWND popup=GetLastActivePopup(target);
        // The current separately verified Kakao room can be the main's
        // last active owned popup. It is not a blocking modal if both
        // roots are enabled. Any other visible target popup blocks.
        if(popup && popup!=target && IsWindowVisible(popup) && popup!=foreground) return false;
        if(initial) {
            first_source=observed; first_source_thread=thread;
            wcscpy(first_source_title,caption);
        } else if(!same_owner_activation || first_source_thread!=thread ||
                  first_source.hwnd!=observed.hwnd || first_source.pid!=observed.pid ||
                  first_source.process_start!=observed.process_start ||
                  !EqualRect(&first_source.rect,&observed.rect) ||
                  wcscmp(first_source_title,caption)) return false;
        same_owner=true;
        return source_matches(foreground) && typed_input_idle();
    };
    bool source_context_unverified=false;
    const auto observe=[&](bool initial) {
        source_context_unverified=false;
        WindowContextReceipt observed{};
        if(!read_window_context(xid,title,observed) || !same_target(observed) ||
           !EqualRect(&expected,&observed.rect) || !source_matches(observed.foreground) || !typed_input_idle()) return false;
        MONITORINFO now{}; now.cbSize=sizeof(now);
        const bool current_zoom=IsZoomed(target)!=FALSE;
        const bool have_work=GetMonitorInfoW(MonitorFromWindow(target,MONITOR_DEFAULTTONULL),&now)!=FALSE;
        const RECT a=now.rcWork;
        const bool covers=have_work && a.right-a.left>=160 && a.bottom-a.top>=160 &&
            tab_delta(a.left,expected.left)<=16 && tab_delta(a.top,expected.top)<=16 &&
            tab_delta(a.right,expected.right)<=16 && tab_delta(a.bottom,expected.bottom)<=16;
        if(maximize && (current_zoom || covers)) return false;
        if(restore && !current_zoom && !covers) return false;
        bool same_owner=false;
        if(!same_owner_source(observed.foreground,initial,same_owner)) {
            source_context_unverified=true;return false;
        }
        if(initial) {
            first=observed; work=now; zoomed=current_zoom; covering=covers;
            same_owner_activation=same_owner;
        } else if(observed.foreground!=first.foreground || current_zoom!=zoomed || covers!=covering ||
                same_owner!=same_owner_activation ||
                (covering && !EqualRect(&now.rcWork,&work.rcWork))) return false;
        return source_matches(observed.foreground) && typed_input_idle();
    };
    if(!observe(true)) return typed_control_reply(source_context_unverified?
        "precondition_unverified:window_same_owner_context_unverified":"precondition_unverified");
    typed_control_reply("ready");
    if(std::getchar()!='1' || !observe(false)) return typed_control_reply(source_context_unverified?
        "predispatch_changed:window_same_owner_context_unverified":"predispatch_changed");
    BOOL issued=FALSE;
    if(activate && same_owner_activation)
        issued=SetWindowPos(target,HWND_TOP,0,0,0,0,SWP_NOMOVE|SWP_NOSIZE|SWP_ASYNCWINDOWPOS);
    else if(activate) issued=SetForegroundWindow(target);
    else if(raise) issued=SetWindowPos(target,HWND_TOP,0,0,0,0,SWP_NOMOVE|SWP_NOSIZE|SWP_NOACTIVATE|SWP_ASYNCWINDOWPOS);
    else if(maximize) issued=ShowWindowAsync(target,SW_MAXIMIZE);
    else if(restore && zoomed) issued=ShowWindowAsync(target,SW_RESTORE);
    else if(restore && covering) {
        const RECT a=work.rcWork; const LONG width=a.right-a.left,height=a.bottom-a.top;
        issued=SetWindowPos(target,nullptr,a.left+width/6,a.top+height/8,width*2/3,height*3/4,
                             SWP_NOZORDER|SWP_NOACTIVATE|SWP_ASYNCWINDOWPOS);
    }
    if(!issued && !activate) return typed_control_reply("dispatch_unconfirmed");
    // One action only. Observe the same native identity; geometry and X11
    // stacking/foreground are independently checked by the Python caller.
    // Visual foreground/raise is not keyboard authorization. Wine may
    // report no keyboard focus or the previous focused child for a visible
    // active toplevel; actual search and message actions independently
    // check native keyboard/caret ownership before any character. Observe
    // an exact stable foreground twice even if SetForegroundWindow returned
    // false while Wine's X11 WM processed the single activation request.
    bool previous_foreground=false;
    const char *activation_reason=same_owner_activation?
        (issued?"window_same_owner_foreground_unconfirmed":"window_same_owner_windowpos_rejected"):
        (issued?"window_foreground_unconfirmed":"window_activation_rejected");
    for(int i=0;i<24;++i) {
        WindowContextReceipt after{};
        const HWND active=GetForegroundWindow();
        if(active!=target && (!activate || active!=first.foreground || !source_matches(active)))
            return typed_control_reply("dispatch_unconfirmed");
        if(active!=target && same_owner_activation) {
            DWORD active_pid=0; unsigned long long active_start=0;
            if(GetWindowThreadProcessId(active,&active_pid)!=first_source_thread ||
               active_pid!=pid || !window_process_start(active_pid,active_start) || active_start!=start)
                return typed_control_reply("dispatch_unconfirmed:window_same_owner_source_changed");
        }
        if(read_window_context(xid,title,after) && same_target(after) && after.foreground==target) {
            if(activate || raise) {
                if(!EqualRect(&expected,&after.rect)) return typed_control_reply("dispatch_unconfirmed:window_geometry_changed");
                GUITHREADINFO gui{}; gui.cbSize=sizeof(gui);
                const DWORD thread=GetWindowThreadProcessId(target,nullptr);
                const HWND popup=GetLastActivePopup(target);
                const bool gui_known=thread && GetGUIThreadInfo(thread,&gui);
                bool modal_safe=!popup || popup==target || !IsWindowVisible(popup);
                if(!modal_safe && gui_known && gui.hwndActive==target && IsWindowEnabled(target) &&
                   (!gui.hwndFocus || GetAncestor(gui.hwndFocus,GA_ROOT)==target)) {
                    DWORD popup_pid=0; unsigned long long popup_start=0;
                    // An inactive, same-owner, enabled-root owned top-level
                    // can remain visible (e.g. another Kakao conversation).
                    // Do not require its disappearance or activate it.
                    modal_safe=GetAncestor(popup,GA_ROOT)==popup &&
                        GetAncestor(popup,GA_ROOTOWNER)==target &&
                        GetWindowThreadProcessId(popup,&popup_pid) && popup_pid==pid &&
                        window_process_start(popup_pid,popup_start) && popup_start==start &&
                        GetForegroundWindow()==target;
                }
                if(gui_known && IsWindowEnabled(target) &&
                   !gui.hwndCapture && !gui.hwndMenuOwner && !gui.hwndMoveSize &&
                   !(gui.flags&(GUI_INMOVESIZE|GUI_INMENUMODE|GUI_SYSTEMMENUMODE|GUI_POPUPMENUMODE)) &&
                   modal_safe && GetForegroundWindow()==target) {
                    if(previous_foreground) return typed_control_reply(same_owner_activation?
                        "window_action_sent:window_same_owner_activation_verified":"window_action_sent");
                    previous_foreground=true;
                } else {
                    previous_foreground=false;
                    activation_reason="window_foreground_modal_or_busy";
                }
            }
            if(maximize && IsZoomed(target)) return typed_control_reply("window_action_sent");
            if(restore && !IsZoomed(target) && ((w-(after.rect.right-after.rect.left)>=16) ||
                (h-(after.rect.bottom-after.rect.top)>=16))) return typed_control_reply("window_action_sent");
        } else previous_foreground=false;
        Sleep(75);
    }
    return typed_control_reply(activate || raise?
        (!std::strcmp(activation_reason,"window_same_owner_windowpos_rejected")?"dispatch_unconfirmed:window_same_owner_windowpos_rejected":
         !std::strcmp(activation_reason,"window_same_owner_foreground_unconfirmed")?"dispatch_unconfirmed:window_same_owner_foreground_unconfirmed":
         !std::strcmp(activation_reason,"window_activation_rejected")?"dispatch_unconfirmed:window_activation_rejected":
         !std::strcmp(activation_reason,"window_foreground_modal_or_busy")?"dispatch_unconfirmed:window_foreground_modal_or_busy":
         "dispatch_unconfirmed:window_foreground_unconfirmed"):"dispatch_unconfirmed");
}

static int probe_window_context(const wchar_t *title) {
    unsigned long long xid=0,unexpected_main=0;
    if(!context_xid(L"KAKAO_EXPECTED_XID",xid) || !xid ||
       !context_xid(L"KAKAO_MAIN_CONTEXT_XID",unexpected_main) || unexpected_main ||
       !title || !*title || wcslen(title)>120) return 30;
    const bool main=!wcscmp(title,L"KakaoTalk") || !wcscmp(title,L"카카오톡");
    if(!main && reserved_room_title(title)) return 30;
    for(const wchar_t *p=title;*p;++p)
        if(*p<32 || (*p>=127 && *p<=159)) return 30;
    WindowContextReceipt first{},second{};
    if(!read_window_context(xid,title,first) || !read_window_context(xid,title,second) ||
       first.hwnd!=second.hwnd || first.foreground!=second.foreground ||
       first.pid!=second.pid || first.process_start!=second.process_start ||
       !EqualRect(&first.rect,&second.rect)) return 32;
    const RECT &r=second.rect;
    std::printf("{\"x11_window\":%llu,\"hwnd\":%llu,\"pid\":%lu,\"rect\":[%ld,%ld,%ld,%ld],"
                "\"foreground\":%s,\"process_start\":\"%llu\"}\n",
        xid,static_cast<unsigned long long>(reinterpret_cast<uintptr_t>(second.hwnd)),
        static_cast<unsigned long>(second.pid),r.left,r.top,r.right-r.left,r.bottom-r.top,
        second.foreground==second.hwnd?"true":"false",second.process_start);
    return 0;
}


// Status-only observer for a mapped main window (front or behind). It cannot use
// Client::guard/owns, because those deliberately require foreground input
// ownership. Do NOT construct an actionable Client, read any Edit Value,
// call a point/keyboard/focus API, or expose any private Name or tree here.
static bool same_window_context(const WindowContextReceipt &a,const WindowContextReceipt &b) {
    return a.hwnd==b.hwnd && a.foreground==b.foreground && a.pid==b.pid &&
        a.process_start==b.process_start && EqualRect(&a.rect,&b.rect);
}

static bool main_status_member(const WindowContextReceipt &w,IUIAutomationElement *root,
                                     IUIAutomationElement *e,const RECT &r) {
    if(!e || IsRectEmpty(&r) || r.left<w.rect.left || r.top<w.rect.top ||
       r.right>w.rect.right || r.bottom>w.rect.bottom ||
       explicit_bool(e,UIA_IsOffscreenPropertyId)==1) return false;
    BOOL off=FALSE;
    if(e->get_CurrentIsOffscreen(&off)==S_OK && off) return false;
    UIA_HWND native=nullptr;
    if(e->get_CurrentNativeWindowHandle(&native)==S_OK && native) {
        const HWND hwnd=reinterpret_cast<HWND>(native);
        DWORD pid=0;
        return GetAncestor(hwnd,GA_ROOT)==w.hwnd && GetWindowThreadProcessId(hwnd,&pid) && pid==w.pid;
    }
    int pid=0,root_pid=0;
    if(e->get_CurrentProcessId(&pid)==S_OK && pid>0 && DWORD(pid)!=w.pid &&
       !(root->get_CurrentProcessId(&root_pid)==S_OK && root_pid>0 && root_pid==pid))
        return false;
    // Exactly the same root-descendant/geometry read scope as the public
    // foreground panel probe, without ever substituting a point hit.
    return true;
}

// Account status only. Do not expand the navigation/action label set.
// Read only fixed labels of a List/DataGrid container, never its items.
static int account_list_kind(BSTR name) {
    if(same(name,L"친구 탭") || same(name,L"채팅 탭")) return 0;
    if(friends_name(name) || same(name,L"Friends list") || same(name,L"Friends List")) return 1;
    if(chat_name(name) || same(name,L"채팅방 목록") || same(name,L"채팅방목록") ||
       same(name,L"Chat list") || same(name,L"Chat List") || same(name,L"Chats list")) return 2;
    return 0;
}

struct MainAccountReceipt {
    int state=0,kind=0;
    RECT header{},list{},account{},password{},button{};
};

static MainAccountReceipt read_main_account(IUIAutomation *uia,const WindowContextReceipt &w) {
    MainAccountReceipt result;
    if(!IsWindowVisible(w.hwnd) || IsIconic(w.hwnd)) return result;
    IUIAutomationElement *root_raw=nullptr;
    if(uia->ElementFromHandle(w.hwnd,&root_raw)!=S_OK || !root_raw) return result;
    Ptr<IUIAutomationElement> root(root_raw);
    UIA_HWND native=nullptr;
    if(root->get_CurrentNativeWindowHandle(&native)==S_OK && native) {
        if(reinterpret_cast<HWND>(native)!=w.hwnd) return result;
    } else {
        // Wine can omit root properties. ElementFromHandle already binds
        // this read to the exact verified HWND. Reject conflicting metadata.
        RECT bounds{};
        int pid=0;
        if((root->get_CurrentBoundingRectangle(&bounds)==S_OK && !IsRectEmpty(&bounds) &&
            !EqualRect(&bounds,&w.rect)) ||
           (root->get_CurrentProcessId(&pid)==S_OK && pid>0 && DWORD(pid)!=w.pid)) return result;
    }
    IUIAutomationCondition *condition_raw=nullptr;
    if(uia->CreateTrueCondition(&condition_raw)!=S_OK || !condition_raw) return result;
    Ptr<IUIAutomationCondition> condition(condition_raw);
    IUIAutomationElementArray *all_raw=nullptr;
    if(root->FindAll(TreeScope_Descendants,condition.get(),&all_raw)!=S_OK || !all_raw) return result;
    Ptr<IUIAutomationElementArray> all(all_raw);
    const int n=count(all.get());
    if(n<0) return result;
    const LONG width=w.rect.right-w.rect.left,height=w.rect.bottom-w.rect.top;
    if(width<300 || height<460 || width>1600 || height>1600) return result;
    int header_kind=0,list_kind=0,edits=0,accounts=0,passwords=0,buttons=0,protected_edits=0;
    RECT header{},named_list{};
    std::vector<RECT> lists;
    std::vector<std::pair<RECT,Ptr<IUIAutomationElement>>> possible_login_buttons;
    for(int i=0;i<n;++i) {
        auto e=at(all.get(),i);
        RECT r{}; CONTROLTYPEID role=0;
        if(!e || e->get_CurrentControlType(&role)!=S_OK) return {};
        if(e->get_CurrentBoundingRectangle(&r)!=S_OK) {
            // A protected field with unknown geometry must never coexist
            // with a positive sign-in receipt.
            if(role==UIA_EditControlTypeId && login_password_kind(e.get())==1) return {};
            continue;
        }
        if(!main_status_member(w,root.get(),e.get(),r)) continue;
        if(role==UIA_EditControlTypeId) {
            const int kind=login_password_kind(e.get());
            if(kind==1) ++protected_edits;
            BOOL enabled=FALSE,focusable=FALSE;
            if(e->get_CurrentIsEnabled(&enabled)==S_OK && enabled &&
               e->get_CurrentIsKeyboardFocusable(&focusable)==S_OK && focusable) {
                ++edits;
                if(kind==0) {++accounts;result.account=r;}
                if(kind==1) {++passwords;result.password=r;}
            }
            continue; // Never read an Edit Name, Value or Text.
        }
        BOOL password=FALSE;
        if(explicit_bool(e.get(),UIA_IsPasswordPropertyId)==1 ||
           (e->get_CurrentIsPassword(&password)==S_OK && password)) continue;
        const LONG x=r.left-w.rect.left,y=r.top-w.rect.top,h=r.bottom-r.top,rw=r.right-r.left;
        if((role==UIA_ListControlTypeId || role==UIA_DataGridControlTypeId) &&
           x>=chat_rail(width) && x<width/2 && rw>=width/3 && h>=14) {
            const auto label=diagnostic_name(e.get(),[](BSTR value){return account_list_kind(value)!=0;});
            const int kind=account_list_kind(label.text.get());
            if(kind) {
                if(list_kind && list_kind!=kind) return {};
                if(!list_kind || r.top<named_list.top) named_list=r;
                list_kind=kind;
            }
            lists.push_back(r);
            continue;
        }
        if((role==UIA_TextControlTypeId || role==UIA_TabItemControlTypeId ||
            role==UIA_HeaderControlTypeId || role==UIA_HeaderItemControlTypeId) &&
           x>=chat_rail(width) && x<width*3/5 && y>=0 && y<70 && h>=8 && h<=48) {
            const auto name=diagnostic_name(e.get(),public_main_name);
            const int kind=friends_name(name.text.get())?1:chat_name(name.text.get())?2:0;
            if(kind) {
                if(header_kind && header_kind!=kind) return {};
                header_kind=kind;
                header=r;
            }
        } else if(role==UIA_ButtonControlTypeId) {
            possible_login_buttons.emplace_back(r,std::move(e));
        }
    }
    // A named pane proves the view by itself. An unnamed provider list
    // still needs the corresponding public content heading (not the rail).
    if(list_kind) {
        if(header_kind && header_kind!=list_kind) return {};
        result.kind=list_kind;
        result.list=named_list;
    } else if(header_kind) {
        for(const RECT &r:lists) {
            if(r.left<=header.left+16 && r.right>header.left &&
               r.top>=header.bottom && r.top<=header.bottom+120 &&
               (!result.kind || r.top<result.list.top)) {
                result.kind=header_kind;
                result.header=header;
                result.list=r;
            }
        }
    }
    const bool signed_in=result.kind!=0 && protected_edits==0;
    const bool form=edits==2 && accounts==1 && passwords==1 && protected_edits==1 &&
        result.account.bottom<=result.password.top;
    // No reason to read button Names on a signed-in chat list. Only a proved
    // login-form geometry authorizes the exact public login button check.
    if(form) for(const auto &candidate:possible_login_buttons) {
        const RECT &r=candidate.first;
        if(r.top<result.password.bottom || r.right<=result.password.left ||
           r.left>=result.password.right) continue;
        IUIAutomationElement *e=candidate.second.get();
        if(name_is(e,L"로그인") || name_is(e,L"Login") || name_is(e,L"Log in")) {
            ++buttons;result.button=r;
        }
    }
    const bool login=form && buttons==1;
    if(signed_in && !login) result.state=1;
    else if(login && !result.kind && !header_kind) result.state=2;
    return result;
}

static int probe_main_account(const wchar_t *title,bool foreground) {
    unsigned long long xid=0,unexpected_main=0;
    if(!context_xid(L"KAKAO_EXPECTED_XID",xid) || !xid ||
       !context_xid(L"KAKAO_MAIN_CONTEXT_XID",unexpected_main) || unexpected_main ||
       (wcscmp(title,L"KakaoTalk") && wcscmp(title,L"카카오톡"))) return 30;
    WindowContextReceipt before{},between{},after{};
    if(!read_window_context(xid,title,before) || (before.foreground==before.hwnd)!=foreground ||
       !IsWindowVisible(before.hwnd) || IsIconic(before.hwnd)) return 32;
    if(FAILED(CoInitializeEx(nullptr,COINIT_MULTITHREADED))) return 31;
    int status=32;
    {
        IUIAutomation *raw=nullptr;
        if(CoCreateInstance(CLSID_CUIAutomation,nullptr,CLSCTX_INPROC_SERVER,
                           IID_IUIAutomation,reinterpret_cast<void **>(&raw))==S_OK && raw) {
            Ptr<IUIAutomation> uia(raw);
            const auto first=read_main_account(uia.get(),before);
            if(read_window_context(xid,title,between) && same_window_context(before,between)) {
                const auto second=read_main_account(uia.get(),between);
                if(read_window_context(xid,title,after) && same_window_context(before,after) &&
                   IsWindowVisible(after.hwnd) && !IsIconic(after.hwnd) &&
                   first.state==second.state && first.kind==second.kind &&
                   EqualRect(&first.header,&second.header) && EqualRect(&first.list,&second.list) &&
                   EqualRect(&first.account,&second.account) && EqualRect(&first.password,&second.password) &&
                   EqualRect(&first.button,&second.button)) {
                    const RECT &r=after.rect;
                    std::printf("{\"state\":\"%s\",\"hwnd\":%llu,\"pid\":%lu,\"process_start\":\"%llu\","
                                "\"rect\":[%ld,%ld,%ld,%ld]}\n",
                       second.state==1?"logged_in":second.state==2?"login_required":"unknown",
                       static_cast<unsigned long long>(reinterpret_cast<uintptr_t>(after.hwnd)),
                       static_cast<unsigned long>(after.pid),after.process_start,r.left,r.top,
                       r.right-r.left,r.bottom-r.top);
                    status=0;
                }
            }
        }
    }
    CoUninitialize();
    return status;
}

static int run_command(int argc,wchar_t **argv) {
    // These helpers inspect and operate the server's Wine desktop only.
    HMODULE ntdll=GetModuleHandleW(L"ntdll.dll");
    if(!ntdll || !GetProcAddress(ntdll,"wine_get_version")) return 125;
    if((argc!=3 && argc!=4) || !*argv[2]) return 30;
    const wchar_t *mode=argv[1];
    const bool foreground_account=!wcscmp(mode,L"probe_foreground_main_account");
    if(foreground_account || !wcscmp(mode,L"probe_background_main_account")) {
        if(argc!=3) return 30;
        SetProcessDPIAware();
        return probe_main_account(argv[2],foreground_account);
    }
    if(exact_window_mode(mode)) {
        if(argc!=4) return 30;
        SetProcessDPIAware();
        return exact_window_action(mode,argv[2],argv[3]);
    }
    if(!wcscmp(mode,L"probe_window_context")) {
        if(argc!=3) return 30;
        SetProcessDPIAware();
        return probe_window_context(argv[2]);
    }
    bool message_mode=!wcscmp(mode,L"inspect_message");
    const bool direct_open_mode=!wcscmp(mode,L"direct_reviewed_open") || !wcscmp(mode,L"probe_reviewed_owner") || !wcscmp(mode,L"probe_result_hit");
    const bool clip_room=!wcscmp(mode,L"release_verified_room_clip") || !wcscmp(mode,L"probe_verified_room_clip");
    const bool clip_main=!wcscmp(mode,L"release_verified_clip") || !wcscmp(mode,L"probe_verified_clip");
    const bool clip_mode=clip_room || clip_main;
    const bool search_clipboard_mode=!wcscmp(mode,L"staged_search_clipboard");
    const bool direct_search_mode=!wcscmp(mode,L"direct_search_keys");
    const bool replace_search_mode=favorite_search_mode(mode) || direct_search_mode || !wcscmp(mode,L"replace_search_query") || !wcscmp(mode,L"staged_search_query") ||
                                   search_clipboard_mode || !wcscmp(mode,L"staged_search_motion") ||
                                   !wcscmp(mode,L"staged_search_focus_probe") ||
                                   !wcscmp(mode,L"staged_public_search_edit_probe") || !wcscmp(mode,L"read_search_value");
    const bool main_diag_mode=!wcscmp(mode,L"inspect_main_provider_diagnostics");
    const bool names_title_mode=!wcscmp(mode,L"inspect_names_for_title_panel");
    const bool recent_panel_mode=!wcscmp(mode,L"inspect_recent_panel");
    const bool result_title_mode=!wcscmp(mode,L"inspect_result_titles");
    const bool diagnostic_action=!wcscmp(mode,L"diagnostic_uia_action");
    const bool input_compare=!wcscmp(mode,L"diagnose_input_compare");
    if(input_compare && wcscmp(argv[2],L"keys") && wcscmp(argv[2],L"keys_korean") &&
       wcscmp(argv[2],L"paste_ascii") && wcscmp(argv[2],L"paste_korean")) return 30;
    const bool public_tab_probe=!wcscmp(mode,L"probe_public_tab_hit");
    const bool main_search_focus=!wcscmp(mode,L"focus_main_search") || !wcscmp(mode,L"click_main_chat_tab");
    const bool keyboard_tab=!wcscmp(mode,L"keyboard_main_tab");
    const bool search_shortcut=!wcscmp(mode,L"main_search_shortcut");
    if(search_shortcut && wcscmp(argv[2],L"채팅")) return 30;
    if((keyboard_tab || public_tab_probe) && wcscmp(argv[2],L"친구") && wcscmp(argv[2],L"채팅")) return 30;
    const bool chat_tree_mode=!wcscmp(mode,L"inspect_chat_tree") || !wcscmp(mode,L"inspect_chat_controls");
    const bool visible_bubbles_mode=!wcscmp(mode,L"read_visible_bubbles") || !wcscmp(mode,L"read_visible_bubbles_readonly");
    const bool history_bottom_mode=!wcscmp(mode,L"probe_history_bottom");
    const bool room_structure_mode=!wcscmp(mode,L"probe_room_structure");
    const bool active_name_mode=!wcscmp(mode,L"inspect_active_window_names");
    const bool room_kind_mode=!wcscmp(mode,L"inspect_room_kind") || room_structure_mode;
    const bool room_bubbles_mode=!wcscmp(mode,L"inspect_room_bubbles") || !wcscmp(mode,L"inspect_room_bubbles_diagnostics");
    const bool room_names_mode=room_bubbles_mode || !wcscmp(mode,L"inspect_room_names");
    const bool self_review_mode=!wcscmp(mode,L"inspect_self_review_composer") || !wcscmp(mode,L"self_review_keys") || !wcscmp(mode,L"self_review_send") ||
       !wcscmp(mode,L"inspect_current_review_composer") || !wcscmp(mode,L"current_review_keys") || !wcscmp(mode,L"current_review_send");
    const bool draft_qa_mode=!wcscmp(mode,L"draft_qa_probe") || !wcscmp(mode,L"draft_qa_type") ||
        !wcscmp(mode,L"draft_qa_clear") || !wcscmp(mode,L"draft_qa_redraw");
    const bool direct_room_mode=!wcscmp(mode,L"attach_room_photo") || draft_qa_mode || self_review_mode || !wcscmp(mode,L"inspect_room_composer_sources") || !wcscmp(mode,L"direct_room_keys") || !wcscmp(mode,L"direct_room_multiline") || !wcscmp(mode,L"read_room_draft");
    const bool edit_focus_mode=direct_room_mode || !wcscmp(mode,L"probe_room_composer_focus_facts") || !wcscmp(mode,L"focus_room_composer") || !wcscmp(mode,L"check_room_composer_focus");
    const bool send_button_mode=!wcscmp(mode,L"probe_room_send_button") ||
        !wcscmp(mode,L"invoke_room_send_button") || !wcscmp(mode,L"legacy_room_send_button") ||
        !wcscmp(mode,L"click_uia_room_send_button") || !wcscmp(mode,L"click_room_send_button") || exact_send_button_mode(mode);
    const bool accepts_extra=input_compare||diagnostic_action||public_tab_probe||visible_bubbles_mode||history_bottom_mode||keyboard_tab||search_shortcut||message_mode||edit_focus_mode||send_button_mode||replace_search_mode||
                             result_title_mode||main_search_focus||direct_open_mode||clip_mode;
    if(accepts_extra!=(argc==4)) return 30;
    if(message_mode && (!*argv[3] || wcslen(argv[3])>1024)) return 30;
    if(result_title_mode && (wcslen(argv[3])!=32 || wcsspn(argv[3],L"0123456789abcdef")!=32)) return 30;
    const bool native_window=!wcscmp(mode,L"window_state") || !wcscmp(mode,L"window_maximize") ||
        !wcscmp(mode,L"window_restore") ||
        !wcscmp(mode,L"window_close");
    // The Python caller supplies the exact, already-verified foreground title.
    bool generic=active_name_mode || names_title_mode || input_compare || visible_bubbles_mode || history_bottom_mode || clip_room || chat_tree_mode || replace_search_mode || result_title_mode || native_window || room_kind_mode || room_names_mode || edit_focus_mode || send_button_mode || !wcscmp(mode,L"inspect_target") || !wcscmp(mode,L"inspect_target_panel") || !wcscmp(mode,L"inspect_room") || message_mode;
    if((names_title_mode || replace_search_mode || result_title_mode) ? !valid_search_query(argv[2]) : wcslen(argv[2])>(generic?120:32)) return 30;
    for(const wchar_t *p=argv[2]; *p;p++) {
        if(generic) {
            if(*p<32 || (*p>=127 && *p<=159)) return 30;
        } else if(!((*p>=0x3131 && *p<=0x318e)||(*p>=0xac00 && *p<=0xd7a3))) return 30;
    }
    bool composer=active_name_mode || visible_bubbles_mode || history_bottom_mode || chat_tree_mode || room_kind_mode || room_names_mode || edit_focus_mode || send_button_mode || !wcscmp(mode,L"composer") || !wcscmp(mode,L"draft") || !wcscmp(mode,L"inspect_room") || message_mode;
    const bool direct_login_mode=!wcscmp(mode,L"direct_login_account") || !wcscmp(mode,L"direct_login_password");
    const bool login_mode=direct_login_mode || !wcscmp(mode,L"login_form") || !wcscmp(mode,L"login_fields") || !wcscmp(mode,L"login_account") ||
        !wcscmp(mode,L"login_check_account") || !wcscmp(mode,L"login_password") ||
        !wcscmp(mode,L"login_check_password") || !wcscmp(mode,L"login_verify_account") ||
        !wcscmp(mode,L"login_submit") || !wcscmp(mode,L"login_status");
    if((clip_main && wcscmp(argv[2],L"채팅")) ||
       ((clip_room || composer) && reserved_room_title(argv[2]))) return 30;
    if(!clip_mode && !native_window && !composer && !login_mode && !replace_search_mode && !result_title_mode && !names_title_mode && !recent_panel_mode && !main_search_focus && !direct_open_mode && !input_compare && !diagnostic_action && !public_tab_probe && wcscmp(mode,L"tab") && wcscmp(mode,L"search") &&
        wcscmp(mode,L"query") && wcscmp(mode,L"open_selected") && wcscmp(mode,L"open") && wcscmp(mode,L"probe") &&
        wcscmp(mode,L"observe_chat_tab_state") && wcscmp(mode,L"observe_friends_tab_state") && !keyboard_tab && !search_shortcut && wcscmp(mode,L"inspect") && !main_diag_mode && wcscmp(mode,L"inspect_names") && wcscmp(mode,L"observe_main_panel") && wcscmp(mode,L"inspect_panel") && wcscmp(mode,L"inspect_target_panel") && wcscmp(mode,L"inspect_names_panel") && wcscmp(mode,L"inspect_login") && wcscmp(mode,L"inspect_owner") && wcscmp(mode,L"inspect_target")) return 30;
    if(search_clipboard_mode) search_clip_step("foreground");
    SetProcessDPIAware();
    Client c{GetForegroundWindow(),0,(composer||native_window||clip_room)?argv[2]:nullptr,{}, {},{}};
    if(!context_xid(L"KAKAO_EXPECTED_XID",c.expected_xid) ||
       !context_xid(L"KAKAO_MAIN_CONTEXT_XID",c.main_context_xid) ||
       ((active_name_mode || room_structure_mode || room_bubbles_mode || input_compare || names_title_mode || recent_panel_mode || direct_search_mode || direct_room_mode || direct_login_mode || main_diag_mode || search_shortcut || favorite_search_mode(mode) || exact_send_button_mode(mode) || !wcscmp(mode,L"read_visible_bubbles_readonly")) && !c.expected_xid) ||
       (c.main_context_xid && (!room_names_mode || !c.expected_xid || c.main_context_xid==c.expected_xid))) return 30;
    if(!owner(c.hwnd,c.pid,c.title) || !GetWindowRect(c.hwnd,&c.bounds) || !c.guard())
        return search_shortcut?typed_control_reply("precondition_unverified:invalid_context"):32;
    if(native_window) return native_window_action(c,mode);
    // X11 clip ownership is Win32 evidence, independent of UIA support.
    if(clip_mode) return verify_clip(c,argv[3],!wcsncmp(mode,L"release_",8));
    if(search_clipboard_mode) search_clip_step("initialize_com");
    if(FAILED(CoInitializeEx(nullptr,COINIT_MULTITHREADED))) return search_shortcut?typed_control_reply("precondition_unverified:member_tree"):31;
    int result=31;
    IUIAutomation *uia=nullptr;
    if(search_clipboard_mode) search_clip_step("create_uia");
    if(SUCCEEDED(CoCreateInstance(CLSID_CUIAutomation,nullptr,CLSCTX_INPROC_SERVER,
                                  IID_IUIAutomation,reinterpret_cast<void **>(&uia))) && uia) {
        c.uia.reset(uia);
        IUIAutomationElement *root=nullptr;
        if(search_clipboard_mode) search_clip_step("acquire_uia_root");
        if(SUCCEEDED(uia->ElementFromHandle(c.hwnd,&root)) && root) {
            c.root.reset(root);
            // Dispatch with the same arity rule already proved above.
            result=act(c,mode,argv[2],accepts_extra?argv[3]:nullptr);
        }
    }
    if(search_clipboard_mode) search_clip_step("finish_com");
    c.root.reset();
    c.uia.reset();
    CoUninitialize();
    if(search_shortcut && result==31) return typed_control_reply("precondition_unverified:member_tree");
    return result;
}

// Private inherited pipes only. Never dispatch input, clipboard or window actions.
// Each worker inherits one immutable XID. Keep COM warm, but reacquire the
// foreground HWND, UIA root and all elements on every observation.
static bool read_exact(void *dst,unsigned count) {
    char *cursor=static_cast<char *>(dst);
    while(count) {
        int n=_read(_fileno(stdin),cursor,count);
        if(n<=0) return false;
        cursor+=n;
        count-=static_cast<unsigned>(n);
    }
    return true;
}

int wmain(int argc,wchar_t **argv) {
    if(argc!=2 || wcscmp(argv[1],L"serve_observations")) return run_command(argc,argv);
    unsigned long long xid=0;
    if(!context_xid(L"KAKAO_EXPECTED_XID",xid) || !xid ||
       _setmode(_fileno(stdin),_O_BINARY)==-1 || _setmode(_fileno(stdout),_O_BINARY)==-1) return 30;
    SetProcessDPIAware();
    if(FAILED(CoInitializeEx(nullptr,COINIT_MULTITHREADED))) return 31;
    for(;;) {
        uint16_t sizes[3]{};
        if(!read_exact(sizes,sizeof sizes)) break;
        wchar_t fields[3][513]{};
        wchar_t *params[]={argv[0],fields[0],fields[1],fields[2],nullptr};
        for(int i=0;i<3;++i) {
            if(sizes[i]>512 || !read_exact(fields[i],sizes[i]*sizeof(wchar_t)) ||
               wcslen(fields[i])!=sizes[i]) return 30;
        }
        const auto mode=fields[0];
        const bool panel=!wcscmp(mode,L"probe_window_context") || !wcscmp(mode,L"inspect_panel") ||
            !wcscmp(mode,L"inspect_names_panel") || !wcscmp(mode,L"inspect_recent_panel") || !wcscmp(mode,L"inspect_names_for_title_panel") ||
            !wcscmp(mode,L"inspect_target_panel") || !wcscmp(mode,L"probe_room_structure") ||
            !wcscmp(mode,L"inspect_room_kind");
        const bool search=!wcscmp(mode,L"favorite_search_read") || !wcscmp(mode,L"favorite_search_empty") ||
            !wcscmp(mode,L"favorite_search_relocated_read") || !wcscmp(mode,L"favorite_search_complete") ||
            !wcscmp(mode,L"favorite_search_visible");
        if(!sizes[1] || !(sizes[2]?search:panel)) return 30;
        const int status=run_command(sizes[2]?4:3,params);
        // Probe output is text without NUL. A truncated frame is never accepted.
        if(std::putchar(0)==EOF || std::fwrite(&status,sizeof status,1,stdout)!=1 ||
           std::fflush(stdout)!=0) break;
    }
    CoUninitialize();
    return 0;
}
