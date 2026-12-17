// UIA-only self-chat navigation. No screen capture, OCR, clipboard or send key.
// Every action is scoped to the foreground signed-in Kakao desktop executable.
// Exit codes are diagnostic categories only: never output accessible text.
#ifndef _WIN32_WINNT
#define _WIN32_WINNT 0x0601
#endif
#include <windows.h>
#include <oleauto.h>
#include <uiautomationclient.h>
#include <cwchar>
#include <memory>

template<class T> struct Release { void operator()(T *p) const { if(p) p->Release(); } };
template<class T> using Ptr = std::unique_ptr<T, Release<T>>;
struct FreeString { void operator()(OLECHAR *p) const { SysFreeString(p); } };
using String = std::unique_ptr<OLECHAR, FreeString>;

static bool same(BSTR value, const wchar_t *expected) {
    return value && SysStringLen(value)==wcslen(expected)
        && wmemcmp(value,expected,SysStringLen(value))==0;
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

struct Client {
    HWND hwnd;
    DWORD pid=0;
    const wchar_t *title;
    RECT bounds{};
    Ptr<IUIAutomation> uia;
    Ptr<IUIAutomationElement> root;

    bool guard() const {
        DWORD current=0; RECT now{};
        return GetForegroundWindow()==hwnd && owner(hwnd,current,title) &&
            current==pid && GetWindowRect(hwnd,&now) && EqualRect(&now,&bounds);
    }
    bool visible(IUIAutomationElement *e, RECT &r) const {
        BOOL off=TRUE, enabled=FALSE, password=TRUE; int process=0;
        return e && SUCCEEDED(e->get_CurrentProcessId(&process)) && DWORD(process)==pid &&
            SUCCEEDED(e->get_CurrentIsOffscreen(&off)) && !off &&
            SUCCEEDED(e->get_CurrentIsEnabled(&enabled)) && enabled &&
            SUCCEEDED(e->get_CurrentIsPassword(&password)) && !password &&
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
    if(!c.guard() || !c.visible(e,r)) return false;
    auto p=pattern<IUIAutomationInvokePattern>(e,UIA_InvokePatternId,IID_IUIAutomationInvokePattern);
    return p && c.guard() && SUCCEEDED(p->Invoke());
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
        if(!in_zone) continue;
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
static Ptr<IUIAutomationElement> named_zone(const Client &c,const wchar_t *name,int zone) {
    auto a=c.names(c.root.get(),name);
    const int n=count(a.get());
    Ptr<IUIAutomationElement> found;
    const LONG w=c.bounds.right-c.bounds.left;
    for(int i=0;i<n;i++) {
        auto e=at(a.get(),i); RECT r{}; CONTROLTYPEID type=0;
        if(!c.visible(e.get(),r) || !name_is(e.get(),name) ||
           FAILED(e->get_CurrentControlType(&type))) continue;
        LONG x=r.left-c.bounds.left,y=r.top-c.bounds.top;
        bool matches=false;
        if(zone==0) matches=(x>=w/7 && x<w*3/5 && y>=0 && y<76 &&
                             (type==UIA_TextControlTypeId || type==UIA_HeaderControlTypeId));
        if(zone==1) matches=(x<w/7 && y>=50 && y<145 &&
                             (type==UIA_ButtonControlTypeId || type==UIA_TabItemControlTypeId));
        if(zone==2) matches=(x>=w*65/100 && y>=0 && y<76 && type==UIA_ButtonControlTypeId);
        if(matches) { if(found) return {}; found=std::move(e); }
    }
    return found;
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

static int act(Client &c,const wchar_t *mode,const wchar_t *name) {
    if(!c.guard()) return 32;
    if(!wcscmp(mode,L"tab")) {
        if(named_zone(c,L"채팅",0)) return 0;
        auto button=named_zone(c,L"채팅",1);
        return button && invoke(c,button.get())?0:33;
    }
    if(!wcscmp(mode,L"search")) {
        if(!named_zone(c,L"채팅",0)) return 34;
        if(edit(c,false)) return 0;
        auto button=named_zone(c,L"검색",2);
        if(!button) button=named_zone(c,L"채팅 검색",2);
        return button && invoke(c,button.get())?0:35;
    }
    if(!wcscmp(mode,L"query")) {
        if(!named_zone(c,L"채팅",0)) return 34;
        auto e=edit(c,false);
        if(!e || !value(e.get(),L"") || !c.guard()) return 36;
        auto p=pattern<IUIAutomationValuePattern>(e.get(),UIA_ValuePatternId,IID_IUIAutomationValuePattern);
        if(!p || FAILED(e->SetFocus()) || !c.guard() || !focus_is(e.get()) || !value(e.get(),L"")) return 36;
        String requested(SysAllocString(name));
        if(!requested || FAILED(p->SetValue(requested.get()))) return 37;
        return c.guard() && value(e.get(),name)?0:37;
    }
    if(!wcscmp(mode,L"open")) {
        if(!named_zone(c,L"채팅",0)) return 34;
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

int wmain(int argc,wchar_t **argv) {
    if(argc!=3 || !*argv[2] || wcslen(argv[2])>32) return 30;
    // Fixed smoke test only; configured owner name is independently enforced in Python.
    for(const wchar_t *p=argv[2]; *p;p++)
        if(!((*p>=0x3131 && *p<=0x318e)||(*p>=0xac00 && *p<=0xd7a3))) return 30;
    const wchar_t *mode=argv[1];
    bool composer=!wcscmp(mode,L"composer") || !wcscmp(mode,L"draft");
    if(!composer && wcscmp(mode,L"tab") && wcscmp(mode,L"search") &&
        wcscmp(mode,L"query") && wcscmp(mode,L"open")) return 30;
    SetProcessDPIAware();
    Client c{GetForegroundWindow(),0,composer?argv[2]:nullptr,{}, {},{}};
    if(!owner(c.hwnd,c.pid,c.title) || !GetWindowRect(c.hwnd,&c.bounds)) return 32;
    if(FAILED(CoInitializeEx(nullptr,COINIT_MULTITHREADED))) return 31;
    int result=31;
    IUIAutomation *uia=nullptr;
    if(SUCCEEDED(CoCreateInstance(CLSID_CUIAutomation,nullptr,CLSCTX_INPROC_SERVER,
                                  IID_IUIAutomation,reinterpret_cast<void **>(&uia))) && uia) {
        c.uia.reset(uia);
        IUIAutomationElement *root=nullptr;
        if(SUCCEEDED(uia->ElementFromHandle(c.hwnd,&root)) && root) {
            c.root.reset(root);
            result=act(c,mode,argv[2]);
        }
    }
    c.root.reset();
    c.uia.reset();
    CoUninitialize();
    return result;
}
