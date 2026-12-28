"""Source-level native contract; no actual Win32/Wine input is executed."""
import unittest
from pathlib import Path

SOURCE=(Path(__file__).resolve().parents[2]/'native/kakao-accessibility.cpp').read_text()


class NativeTypedControlContractTests(unittest.TestCase):
    def setUp(self):
        self.search=SOURCE.split('static int main_search_shortcut(',1)[1].split('// The same candidate classification',1)[0]
        self.window=SOURCE.split('static int exact_window_action(',1)[1].split('static int probe_window_context(',1)[0]

    def test_search_is_exact_chats_shortcut_with_two_phase_guard(self):
        for proof in ('c.expected_xid', 'latest.kind!=2','same_semantic_main_scope(scope,latest)',
                      'login_password_kind(e.get())!=0','EqualRect(&r,&expected)',
                      'win32_owned_search_hit(c,current,expected)','focus!=current',
                      'window_process_start(c.pid,now)','composer_gui_focus(c)!=current',
                      'typed_input_idle()','prior_focused.get(),selected.get()'):
            self.assertIn(proof,self.search)
        self.assertLess(self.search.index('typed_control_reply("ready")'),self.search.index("std::getchar()!='1'"))
        self.assertLess(self.search.index('!observe(false)'),self.search.index('const UINT delivered=SendInput'))
        self.assertIn("INPUT events[]={search_key(VK_CONTROL),search_key('F'),search_key('F',0,KEYEVENTF_KEYUP),search_key(VK_CONTROL,0,KEYEVENTF_KEYUP)}",self.search)
        self.assertEqual(self.search.count('const UINT delivered=SendInput'),1)
        for forbidden in ('SetFocus(', 'SetValue(', 'DoDefaultAction(', 'SetCursorPos(', 'PostMessageW(', 'mouse_event('):
            self.assertNotIn(forbidden,self.search)

    def test_closed_only_root_and_semantic_button_fallbacks_are_pre_ack(self):
        self.assertIn('root_focus=closed && !gui.hwndCaret && ordinary_native && gui.hwndFocus==c.hwnd && gui.hwndActive==c.hwnd',self.search)
        self.assertIn('if(selected || !closed || !ordinary_native || gui.hwndCaret)',self.search)
        self.assertIn('c.uia->CompareElements(c.root.get(),selected.get(),&same_root)==S_OK && same_root',self.search)
        self.assertIn('password==1 || explicit_bool(selected.get(),UIA_IsOffscreenPropertyId)==1',self.search)
        self.assertIn('root_focus && ordinary_role && password<0',self.search)
        self.assertIn('rect_status!=S_OK || !scoped_diagnostic_name_member(c,selected.get(),selected_rect)',self.search)
        self.assertIn('method==Method::root_shortcut?"shortcut_sent:root_focus_verified":"shortcut_sent"',self.search)
        self.assertIn('!room_owns_hwnd(c,reinterpret_cast<HWND>(concrete))',self.search)
        self.assertIn('if(!search || !win32_owned_search_hit(c,current,expected)',self.search)
        self.assertIn('method!=chosen',self.search)
        self.assertIn('if(method==Method::button)',self.search)
        self.assertIn('!exact_diagnostic_hit(c,e,r)',self.search)
        self.assertIn('!name_is(e,L"검색")',self.search)
        self.assertEqual(self.search.count('invocation->Invoke()'),1)
        self.assertLess(self.search.index('!observe(false)'),self.search.index('invocation->Invoke()'))
        self.assertIn('if(invocation->Invoke()!=S_OK) return report("dispatch_unconfirmed","invoke_transport")',self.search)
        self.assertIn('return typed_control_reply("search_button_invoked")',self.search)
        self.assertIn('std::printf("%s:%s\\n",stage,reason)',self.search)

    def test_window_exact_identity_source_and_ack_before_single_action(self):
        for proof in ('read_window_context(xid,title,observed)', 'r.hwnd==target && r.pid==pid && r.process_start==start',
                      'IsWindowVisible(target) && !IsIconic(target)', 'EqualRect(&expected,&observed.rect)',
                      'whole_window_xid(foreground)==source', 'observed.foreground!=first.foreground',
                      'GetForegroundWindow()==foreground', '(!activate && source!=xid)', 'activate && source==xid'):
            self.assertIn(proof,self.window)
        ack=self.window.index("std::getchar()!='1'")
        for event in ('SetForegroundWindow(target)', 'ShowWindowAsync(target,SW_MAXIMIZE)', 'ShowWindowAsync(target,SW_RESTORE)',
                      'SetWindowPos(target,HWND_TOP,0,0,0,0,SWP_NOMOVE|SWP_NOSIZE|SWP_NOACTIVATE|SWP_ASYNCWINDOWPOS)'):
            self.assertEqual(self.window.count(event),1)
            self.assertLess(ack,self.window.index(event))
        for forbidden in ('AttachThreadInput', 'SendInput(', 'HWND_TOPMOST', 'SW_MINIMIZE', 'TerminateProcess', 'PostMessageW('):
            self.assertNotIn(forbidden,self.window)
        self.assertLess(self.window.index('if(!issued)'),self.window.index('for(int i=0;i<14;++i)'))
        self.assertIn('same_target(after) && after.foreground==target', self.window)

    def test_modes_are_only_explicitly_routed(self):
        for mode in ('window_maximize_exact','window_restore_exact','window_activate_exact','window_raise_exact'):
            self.assertIn(f'L"{mode}"',SOURCE.split('static bool exact_window_mode(',1)[1].split('static int exact_window_action(',1)[0])
        self.assertIn('if(exact_window_mode(mode)) {', SOURCE)
        self.assertIn('return exact_window_action(mode,argv[2],argv[3]);', SOURCE)
        self.assertIn('if(search_shortcut && wcscmp(argv[2],L"채팅")) return 30;', SOURCE)
        self.assertIn('|| search_shortcut || favorite_search_mode(mode) || exact_send_button_mode(mode)', SOURCE)
        self.assertIn('if(favorite_search_mode(mode)) return favorite_search_operation(c,mode,name,expected_text);', SOURCE)
        self.assertIn('return main_search_shortcut(c,expected_text);', SOURCE)
