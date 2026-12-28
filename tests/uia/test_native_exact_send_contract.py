"""Static contract checks; actual Win32/Wine event execution is not simulated."""
from pathlib import Path
import unittest

SOURCE = (Path(__file__).resolve().parents[2] / 'native/kakao-accessibility.cpp').read_text()


class NativeExactSendContractTests(unittest.TestCase):
    def setUp(self):
        self.mode = SOURCE.split('static bool exact_send_button_mode(', 1)[1].split('static int room_send_button(', 1)[0]
        self.body = SOURCE.split('static int room_send_button(', 1)[1].split('static int probe_room_composer_focus_facts(', 1)[0]

    def test_separate_explicit_modes_bound_to_private_stdin_and_xid(self):
        for mode in ('invoke_room_send_button_exact', 'legacy_room_send_button_exact', 'click_uia_room_send_button_exact'):
            self.assertIn(f'L"{mode}"', self.mode)
        self.assertIn('if(exact && (!c.expected_xid || !expected.read(512,true))) return 104;', self.body)
        self.assertIn('exact_send_button_mode(mode)) return room_send_button', SOURCE)
        self.assertIn('exact_send_button_mode(mode) || !wcscmp(mode,L"read_visible_bubbles_readonly")) && !c.expected_xid', SOURCE)
        self.assertIn('if(accepts_extra!=(argc==4)) return 30;', SOURCE)
        self.assertNotIn('printf("%ls',self.body)
        self.assertNotIn('write_bubble_string',self.body)

    def test_actual_exact_owned_value_guard_not_name_or_trim(self):
        guard = self.body.split('const auto exact_body=[&] {', 1)[1].split('};', 1)[0]
        self.assertIn('if(!exact) return true;', guard)  # legacy unaffected
        self.assertIn('if(!editor_ready()) return false;', guard)
        self.assertIn('auto actual=focused.value();', guard)
        self.assertIn('room_text_matches(actual.get(),expected.text)', guard)
        self.assertIn('SecureZeroMemory(actual.get()', guard)
        self.assertIn('return matches && editor_ready() && physical_modifiers_idle()', guard)
        self.assertNotIn('Name', guard)
        self.assertNotIn('trim', guard)

    def test_semantic_guard_at_each_event_boundary(self):
        self.assertIn('if(!exact_body()) return 104;\n        if(FAILED(invocation->Invoke())) return 84;', self.body)
        self.assertIn('if(!fresh_legacy) return 99;\n        if(!exact_body()) return 104;\n        if(FAILED(fresh_legacy->DoDefaultAction())) return 84;', self.body)

    def test_point_pre_down_only_no_retry_or_up_suppression_on_body_change(self):
        point = self.body.split('bool before_down=true;', 1)[1].split('if(rc)', 1)[0]
        self.assertIn('if(!send_button_point(c,button.get(),observed,list.get())) return false;', point)
        self.assertIn('if(before_down) {\n                if(!exact_body()) return false;\n                before_down=false;', point)
        native_click = SOURCE.split('static int click_room_native_point(', 1)[1].split('static int focus_composer_at_hit(', 1)[0]
        self.assertLess(native_click.index('if(!ready()'), native_click.index('WM_LBUTTONDOWN'))
        self.assertEqual(native_click.count('WM_LBUTTONDOWN'), 1)
        self.assertEqual(native_click.count('WM_LBUTTONUP'), 1)
        self.assertEqual(point.count('click_room_native_point'), 1)
        self.assertEqual(self.body.count('invocation->Invoke()'), 1)
        self.assertEqual(self.body.count('fresh_legacy->DoDefaultAction()'), 1)
