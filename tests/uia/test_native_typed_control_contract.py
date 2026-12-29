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
        self.assertEqual(self.search.count('const UINT delivered=SendInput(ARRAYSIZE(events)'),1)
        for forbidden in ('SetFocus(', 'SetValue(', 'DoDefaultAction(', 'SetCursorPos(', 'PostMessageW(', 'mouse_event('):
            self.assertNotIn(forbidden,self.search)

    def test_closed_only_root_and_semantic_button_fallbacks_are_pre_ack(self):
        self.assertIn('root_focus=closed && !gui.hwndCaret && ordinary_native && gui.hwndFocus==c.hwnd && gui.hwndActive==c.hwnd',self.search)
        self.assertIn('if(selected || !closed || !ordinary_native || gui.hwndCaret)',self.search)
        self.assertIn('c.uia->CompareElements(c.root.get(),selected.get(),&same_root)==S_OK && same_root',self.search)
        self.assertIn('if(password==1 || (selected->get_CurrentIsPassword(&protected_property)==S_OK && protected_property)) return fail("focus_password")',self.search)
        self.assertIn('explicit_bool(selected.get(),UIA_IsOffscreenPropertyId)==1',self.search)
        self.assertIn('root_focus && ordinary_role && password<0',self.search)
        self.assertIn('rooted && scoped',self.search)
        self.assertIn('if(matches>1) {',self.search)
        self.assertIn('method==Method::root_shortcut?"shortcut_sent:root_focus_verified":"shortcut_sent"',self.search)
        self.assertIn('!room_owns_hwnd(c,reinterpret_cast<HWND>(concrete))',self.search)
        self.assertIn('!search || !win32_owned_search_hit(c,current,expected)',self.search)
        self.assertIn('method!=chosen',self.search)
        self.assertIn('if(method==Method::button)',self.search)
        self.assertIn('!exact_diagnostic_hit(c,e,r)',self.search)
        self.assertIn('search_name(expected_name)',self.search)
        aliases=SOURCE.split('static bool search_name(BSTR n)',1)[1].split('// Do not confuse',1)[0]
        self.assertIn('same(n,L"통합검색 Ctrl+F")',aliases)
        self.assertNotIn('same(n,L"통합검색")',aliases)
        self.assertEqual(self.search.count('invocation->Invoke()'),1)
        self.assertLess(self.search.index('!observe(false)'),self.search.index('invocation->Invoke()'))
        self.assertIn('if(invocation->Invoke()!=S_OK) return report("dispatch_unconfirmed","invoke_transport")',self.search)
        self.assertIn('return typed_control_reply("search_button_invoked")',self.search)
        self.assertIn('std::printf("%s:%s\\n",stage,reason)',self.search)

    def test_point_plan_requires_rooted_focus_or_independent_exact_root_and_x11_handshake(self):
        self.assertIn('const bool rooted=concrete || root_member || matches==1',self.search)
        self.assertIn('if(!selected) return fail("button_invoke_unavailable")',self.search)
        self.assertIn('if(!closed || !ordinary_native || gui.hwndCaret || !no_modal())',self.search)
        self.assertIn('ready_button_point,%ld,%ld,%ld,%ld,%ld,%ld',self.search)
        self.assertIn('method!=chosen',self.search)
        self.assertIn('::same(prior_button_name.get(),button_name.get())',self.search)
        click=self.search.split('if(method==Method::button_point) {',2)[2]
        self.assertIn('point_safe(prior_button.get(),prior_button_rect,true)',click)
        self.assertIn('GetCursorPos(&cursor)',click)
        self.assertIn('room_owns_hwnd(c,WindowFromPoint(point))',click)
        self.assertIn('MOUSEEVENTF_LEFTDOWN',click)
        self.assertIn('MOUSEEVENTF_LEFTUP',click)
        self.assertEqual(click.count('SendInput(ARRAYSIZE(click),click,sizeof(INPUT))'),1)
        self.assertIn('return typed_control_reply("search_button_clicked")',click)
        self.assertLess(self.search.index('!observe(false)'),self.search.index('const UINT delivered=SendInput(ARRAYSIZE(click)'))

    def test_hidden_or_clipped_nonedit_without_verified_root_accelerator_chooses_button(self):
        self.assertIn('benign_button=closed && ordinary_native && ordinary_role && rooted && !gui.hwndCaret',self.search)
        branch=self.search.split('} else if(focus_offscreen || focus_clipped || !rect_available) {',1)[1].split('} else if(root_focus',1)[0]
        self.assertIn('if(benign_button)',branch)
        self.assertIn('choose_button=true',branch)
        self.assertNotIn('Method::root_shortcut',branch)
        self.assertIn('return fail("focus_editable")',self.search)
        guard=self.search.split('const auto button_problem=',1)[1].split('const auto point_safe=',1)[0]
        self.assertIn('login_password_kind(e)',guard)
        self.assertIn('get_CurrentIsPassword(&protected_property)',guard)
        self.assertIn('native_composer_control_safe(hit)',guard)
        self.assertIn('CompareElements(e,point_element.get(),&equal)!=S_OK',guard)

    def test_independent_point_does_not_authorize_keyboard_or_invoke_from_unknown_focus(self):
        context=self.search.split('const bool point_context=',1)[1].split('IUIAutomationElement *raw=',1)[0]
        self.assertIn('root_focus && room_owns_hwnd(c,current)',context)
        for requirement in ('!gui.hwndCapture','!gui.hwndMenuOwner','!gui.hwndMoveSize','no_modal()'):
            self.assertIn(requirement,context)
        gate=self.search.split('const auto use_independent_point=',1)[1].split('const char *scope_failure=',1)[0]
        self.assertIn('focus_scope_foreign_geometry',gate)
        self.assertIn('!ordinary_role',gate)
        self.assertIn('!point_context',gate)
        self.assertIn('independent_point=true',gate)
        self.assertNotIn('Method::',gate)
        self.assertLess(self.search.index('return fail("focus_password")'),self.search.index('const auto use_independent_point='))
        self.assertLess(self.search.index('return fail("focus_editable")'),self.search.index('const auto use_independent_point='))
        self.assertLess(self.search.index('return fail("focus_foreign")'),self.search.index('const auto use_independent_point='))
        self.assertIn('UIA_IsTextEditPatternAvailablePropertyId)==1',self.search)
        self.assertIn('focus_scope_native_focus',self.search)
        self.assertIn('focus_scope_multiple',self.search)
        self.assertIn('focus_scope_missing',self.search)
        route=self.search.split('if(independent_point) {',1)[1].split('} else if(pattern<IUIAutomationInvokePattern>',1)[0]
        self.assertIn('::same(button_name.get(),L"통합검색 Ctrl+F")',route)
        self.assertIn('point_safe(button.get(),button_rect,false)',route)
        self.assertIn('chosen=Method::button_point',route)
        self.assertNotIn('Method::root_shortcut',route)
        self.assertIn('prior_independent_point!=independent_point',self.search)
        self.assertIn('if(!independent_point && !root_accelerator && (bool(prior_focused)!=bool(selected)',self.search)
        self.assertIn('c.uia->CompareElements(prior_button.get(),button.get(),&same)',self.search)
        self.assertIn('prior_independent_point && gui.hwndActive!=c.hwnd',self.search)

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
        self.assertLess(self.window.index('if(!issued && !activate)'),self.window.index('for(int i=0;i<24;++i)'))
        self.assertIn('if(previous_foreground)',self.window)
        self.assertIn('window_foreground_modal_or_busy',self.window)
        self.assertIn('window_activation_rejected',self.window)
        self.assertIn('same_target(after) && after.foreground==target', self.window)

    def test_same_owner_activation_is_preselected_not_a_replay(self):
        source=self.window.split('const auto same_owner_source=',1)[1].split('bool source_context_unverified',1)[0]
        for evidence in ('GetWindowThreadProcessId(foreground,&source_pid)',
                         'read_window_context(source,caption,observed)', 'observed.hwnd!=foreground',
                         'observed.foreground!=foreground', 'observed.pid!=pid', 'observed.process_start!=start',
                         'IsWindowEnabled(foreground)', 'IsWindowEnabled(target)',
                         'GetGUIThreadInfo(thread,&gui)', 'no_foreign_gui',
                         'gui.hwndCapture', 'gui.hwndMenuOwner','gui.hwndMoveSize',
                         'first_source_thread!=thread', 'EqualRect(&first_source.rect,&observed.rect)'):
            self.assertIn(evidence,source)
        gesture='SetWindowPos(target,HWND_TOP,0,0,0,0,SWP_NOMOVE|SWP_NOSIZE|SWP_ASYNCWINDOWPOS)'
        self.assertEqual(self.window.count(gesture),1)
        self.assertLess(self.window.index('same_owner!=same_owner_activation'),
                        self.window.index("std::getchar()!='1'"))
        self.assertLess(self.window.index("std::getchar()!='1'"),self.window.index(gesture))
        self.assertIn('if(activate && same_owner_activation)',self.window)
        self.assertIn('else if(activate) issued=SetForegroundWindow(target);',self.window)
        self.assertIn('window_same_owner_source_changed',self.window)
        self.assertIn('window_same_owner_context_unverified',self.window)
        self.assertIn('window_same_owner_activation_verified',self.window)
        self.assertIn('window_same_owner_windowpos_rejected',self.window)
        self.assertIn('window_same_owner_foreground_unconfirmed',self.window)

    def test_public_integrated_accelerator_uses_exact_native_root_not_point_provider(self):
        # The fixed existing app shortcut is authorized only with verified
        # native root focus, unique actual button, and all conflict vetoes.
        verify=self.search.split('RECT accelerator_rect{};',1)[1].split('for(int i=0;i<n;++i)',2)[1]
        self.assertIn('L"통합검색 Ctrl+F"',verify)
        self.assertIn('scoped_diagnostic_name_member',verify)
        self.assertIn('UIA_IsEnabledPropertyId)==1',verify)
        self.assertIn('UIA_IsOffscreenPropertyId)==0',verify)
        self.assertIn('accelerator_count==1 && accelerator_valid',verify)
        gate=self.search.split('if(point_context && accelerator_unique && ordinary_role && !disjoint)',1)[1].split('} else if(matches>1)',1)[0]
        self.assertIn('chosen=Method::root_shortcut; root_accelerator=true',gate)
        self.assertNotIn('ElementFromPoint',gate)
        for veto in ('return fail("focus_password")','return fail("focus_foreign")',
                     'return fail("focus_editable")','return fail("focus_edit")'):
            self.assertLess(self.search.index(veto),self.search.index('if(point_context && accelerator_unique'))
        self.assertIn('!EqualRect(&prior_accelerator_rect,&accelerator_rect)',self.search)
        self.assertIn('prior_root_accelerator!=root_accelerator',self.search)
        self.assertIn('shortcut_sent:root_accelerator_verified',self.search)

    def test_modes_are_only_explicitly_routed(self):
        for mode in ('window_maximize_exact','window_restore_exact','window_activate_exact','window_raise_exact'):
            self.assertIn(f'L"{mode}"',SOURCE.split('static bool exact_window_mode(',1)[1].split('static int exact_window_action(',1)[0])
        self.assertIn('if(exact_window_mode(mode)) {', SOURCE)
        self.assertIn('return exact_window_action(mode,argv[2],argv[3]);', SOURCE)
        self.assertIn('if(search_shortcut && wcscmp(argv[2],L"채팅")) return 30;', SOURCE)
        self.assertIn('|| search_shortcut || favorite_search_mode(mode) || exact_send_button_mode(mode)', SOURCE)
        self.assertIn('if(favorite_search_mode(mode)) return favorite_search_operation(c,mode,name,expected_text);', SOURCE)
        self.assertIn('return main_search_shortcut(c,expected_text);', SOURCE)
