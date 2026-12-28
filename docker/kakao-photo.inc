// Single-file desktop attachment. The server supplies a random identifier,
// never a client path, screen coordinate, window handle or key sequence.
static bool photo_owner(const Client &room,HWND dialog) {
    DWORD pid=0,original=0;
    if(!room.expected_xid || !room.bound() || !owner(room.hwnd,original,room.title) ||
       original!=room.pid || !dialog || dialog==room.hwnd || GetForegroundWindow()!=dialog ||
       !GetWindowThreadProcessId(dialog,&pid) || pid!=room.pid || !IsWindowVisible(dialog)) return false;
    HWND parent=GetWindow(dialog,GW_OWNER);
    for(int i=0;parent && i<4;++i,parent=GetWindow(parent,GW_OWNER)) {
        if(parent==room.hwnd) return true;
        if(!GetWindowThreadProcessId(parent,&pid) || pid!=room.pid) return false;
    }
    return false;
}

static bool photo_dialog(const Client &room,Client &d,wchar_t (&title)[128]) {
    d.hwnd=GetForegroundWindow();
    if(!photo_owner(room,d.hwnd) || !GetWindowTextW(d.hwnd,title,128)) return false;
    d.title=title;
    d.pid=room.pid;
    if(!GetWindowRect(d.hwnd,&d.bounds) || !d.guard()) return false;
    room.uia->AddRef();
    d.uia.reset(room.uia.get());
    IUIAutomationElement *root=nullptr;
    if(FAILED(d.uia->ElementFromHandle(d.hwnd,&root)) || !root) return false;
    d.root.reset(root);
    return d.guard() && photo_owner(room,d.hwnd);
}

static POINT photo_center(const RECT &r) {
    return {r.left+(r.right-r.left)/2,r.top+(r.bottom-r.top)/2};
}

static bool photo_control(const Client &c,IUIAutomationElement *e,RECT &r) {
    BOOL enabled=FALSE;
    return c.guard() && e && e->get_CurrentBoundingRectangle(&r)==S_OK &&
        scoped_diagnostic_name_member(c,e,r) && e->get_CurrentIsEnabled(&enabled)==S_OK &&
        enabled && room_owns_hwnd(c,WindowFromPoint(photo_center(r)));
}

// Qt can enter a nested modal loop during button release. Queue only to the
// window just verified, never send a global Return or retry a click.
static bool photo_button(const Client &c,std::initializer_list<const wchar_t *> labels,bool footer=false) {
    auto buttons=c.types(UIA_ButtonControlTypeId);
    Ptr<IUIAutomationElement> selected;
    RECT target{};
    for(int i=0;i<count(buttons.get());++i) {
        auto button=at(buttons.get(),i);
        RECT r{};
        if(!button || button->get_CurrentBoundingRectangle(&r)!=S_OK ||
           (footer && (r.top<c.bounds.bottom-90 || r.left>c.bounds.left+220))) continue;
        auto name=accessible_name(button.get());
        if(!std::any_of(labels.begin(),labels.end(),[&](auto label){return same(name.get(),label);})) continue;
        if(selected || !photo_control(c,button.get(),r)) return false;
        selected=std::move(button);
        target=r;
    }
    RECT check{};
    if(!selected || !photo_control(c,selected.get(),check) || !EqualRect(&check,&target) ||
       !physical_modifiers_idle()) return false;
    POINT p=photo_center(check);
    HWND hit=WindowFromPoint(p);
    if(!room_owns_hwnd(c,hit) || !ScreenToClient(hit,&p) || !c.guard() ||
       WindowFromPoint(photo_center(check))!=hit) return false;
    LPARAM where=MAKELPARAM(p.x,p.y);
    return PostMessageW(hit,WM_LBUTTONDOWN,MK_LBUTTON,where) &&
           PostMessageW(hit,WM_LBUTTONUP,0,where);
}

static bool photo_filename(const Client &room,const Client &d,const std::wstring &path) {
    auto edits=d.types(UIA_EditControlTypeId);
    Ptr<IUIAutomationElement> field;
    RECT target{};
    for(int i=0;i<count(edits.get());++i) {
        auto e=at(edits.get(),i);
        RECT r{};
        if(!e || e->get_CurrentBoundingRectangle(&r)!=S_OK || r.top<d.bounds.bottom-115 ||
           r.right-r.left<90 || r.bottom-r.top<12) continue;
        if(field || !photo_control(d,e.get(),r) || explicit_bool(e.get(),UIA_IsPasswordPropertyId)!=0 ||
           explicit_bool(e.get(),UIA_ValueIsReadOnlyPropertyId)==1) return false;
        field=std::move(e);
        target=r;
    }
    auto stable=[&] {
        RECT r{};
        return photo_owner(room,d.hwnd) && photo_control(d,field.get(),r) && EqualRect(&r,&target);
    };
    auto exact=[&](const wchar_t *text) {
        auto a=accessible_value(field.get()), b=edit_document(field.get());
        return (a || b) && (!a || same(a.get(),text)) && (!b || same(b.get(),text));
    };
    if(!field || !stable() || !exact(L"")) return false;
    auto writer=pattern<IUIAutomationValuePattern>(field.get(),UIA_ValuePatternId,IID_IUIAutomationValuePattern);
    if(writer) {
        String value(SysAllocString(path.c_str()));
        if(!value || !stable() || writer->SetValue(value.get())!=S_OK) return false;
    } else {
        auto focused=[&] {
            BOOL focus=FALSE;
            return stable() && field->get_CurrentHasKeyboardFocus(&focus)==S_OK && focus;
        };
        if(!focused() || direct_unicode_keys(path.c_str(),false,focused)!=0) return false;
    }
    Sleep(120);
    return stable() && exact(path.c_str()) && photo_owner(room,d.hwnd);
}

static int attach_photo(const Client &room,const wchar_t *id) {
    if(!room.expected_xid || !id || wcslen(id)!=32 || wcsspn(id,L"0123456789abcdef")!=32) return 30;
    const std::wstring file=std::wstring(id)+L".png";
    const std::wstring path=std::wstring(L"Z:\\tmp\\kakao-")+id+L"\\"+file;
    if(GetFileAttributesW(path.c_str())==INVALID_FILE_ATTRIBUTES ||
       !photo_button(room,{L"파일 전송"},true)) return 101;
    for(int i=0;i<32 && GetForegroundWindow()==room.hwnd;++i) Sleep(75);
    Sleep(300);
    wchar_t title[128]{};
    Client picker{};
    if(!photo_dialog(room,picker,title) || (wcscmp(title,L"파일 열기") && wcscmp(title,L"Open")) ||
       !photo_filename(room,picker,path) || !photo_owner(room,picker.hwnd)) return 102;
    // Opening a file can itself dispatch on some client versions.
    if(!photo_button(picker,{L"Open",L"&Open",L"열기",L"열기(&O)"})) return 103;
    for(int i=0;i<35;++i) {
        Sleep(100);
        HWND top=GetForegroundWindow();
        if(top==picker.hwnd || top==room.hwnd) continue;
        if(!photo_owner(room,top)) break;
        Sleep(250);
        Client confirm{};
        wchar_t caption[128]{};
        if(!photo_dialog(room,confirm,caption) || confirm.hwnd!=top) break;
        auto labels=all_controls(confirm);
        int matching=0;
        for(int j=0;j<count(labels.get());++j) {
            auto label=at(labels.get(),j);
            RECT r{};
            if(!label || label->get_CurrentBoundingRectangle(&r)!=S_OK ||
               !scoped_diagnostic_name_member(confirm,label.get(),r)) continue;
            auto name=accessible_name(label.get());
            if(same(name.get(),file.c_str()) || same(name.get(),path.c_str())) ++matching;
        }
        // A generic send button is never sufficient. Leave an unknown
        // confirmation open for the user in the registered desktop viewer.
        if(matching!=1 || !photo_owner(room,top) ||
           !photo_button(confirm,{L"전송",L"보내기"})) break;
        puts("photo submitted");
        return 0;
    }
    puts(room.guard()?"photo selected":"photo review");
    return 0;
}
