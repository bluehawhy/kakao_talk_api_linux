"""Regression of favorite search: read-only final proof, no Unicode replay."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.uia import favorite_search as f

ROOT = Path(__file__).resolve().parents[2]


class FavoriteSearchWritePostproofTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("c++"), "host C++ compiler unavailable")
    def test_native_postproof_waits_for_two_exact_reads_and_never_replays_partial_input(self):
        with tempfile.TemporaryDirectory() as temp:
            exe=Path(temp)/"favorite-write-test"
            subprocess.run(["c++","-std=c++17","-Wall","-Wextra","-Werror",
                            str(ROOT/"tests/native/favorite_search_write_test.cpp"),"-o",str(exe)],
                           check=True,timeout=30)
            subprocess.run([str(exe)],check=True,timeout=3)

    def test_native_writer_requires_complete_dispatch_before_read_only_proof(self):
        src=(ROOT/"native/kakao-accessibility.cpp").read_text()
        method=src.split("static int favorite_search_operation(",1)[1].split("static int act(",1)[0]
        write=method.split("size_t complete_units=0;",1)[1].split("if(!pane)",1)[0]
        for token in ("if(keyboard_guard()) return true",
                      "if(same_edit() || !typed_input_idle()", "win32_owned_search_hit(c,focus,rect)",
                      "!fresh_unique(false)", "SysAllocStringLen(query,static_cast<UINT>(complete_units))",
                      "exact_value(prefix.get())", "return exact && keyboard_guard()",
                      "favorite_search_full_dispatch(rc,complete_units,wcslen(query))",
                      "favorite_search_write_dispatch_incomplete", "favorite_search_settle(",
                      "fresh_unique(false,false)", "value_observation(next,query)"):
            self.assertIn(token,write)
        self.assertEqual(write.count("direct_unicode_keys("),1)
        self.assertLess(write.index("favorite_search_full_dispatch("),write.index("favorite_search_settle("))
        post=write.split("favorite_search_settle(",1)[1]
        for prohibited in ("SendInput(", "SetFocus(", "SetValue(", "keyboard_guard(", "direct_unicode_keys("):
            self.assertNotIn(prohibited,post)
        self.assertIn("window_process_start(c.pid,now)",post)
        self.assertIn("!c.guard()",post)
        self.assertIn("favorite_search_write_postvalue_conflict",post)

    def test_focus_only_msaa_value_is_bounded_same_slot_and_only_fills_missing_data(self):
        src=(ROOT/"native/kakao-accessibility.cpp").read_text()
        helper=src.split("static String named_panel_focused_search_value(",1)[1].split("static NamedPanelSearchState",1)[0]
        for token in ("named_panel_search_safe(c,edit,rect)", "composer_hit(c,edit,rect)",
                      "composer_gui_focus(c)", "win32_owned_search_hit(c,focus,rect)",
                      "native!=focus && !IsChild(native,focus)", "focused_by_msaa(c,focus,rect,&raw)"):
            self.assertIn(token,helper)
        self.assertEqual(helper.count("win32_owned_search_hit(c,focus,rect)"),2)
        panel=src.split("static NamedPanelSearchState named_panel_search_state(",1)[1].split("static int inspect",1)[0]
        self.assertIn("if(!value && !document) value=named_panel_focused_search_value",panel)
        scoped=src.split("auto value_observation=",1)[1].split("auto exact_value=",1)[0]
        self.assertIn("if(!matched && !pending && !conflict)",scoped)
        self.assertIn("named_panel_focused_search_value(c,edit.get(),rect)",scoped)

    def test_native_categorical_failures_remain_uncertain_and_no_second_ack(self):
        active=Mock()
        active.shell=SimpleNamespace(id=12)
        row=[1,80,65,250,25,50004,0,1,0,0,512]
        data={"bounds":[0,0,800,600]}
        receipt=f.SearchReceipt(active.shell,(100,200),None,(0,0,800,600),"Synthetic",None,"Synthetic",tuple(row[1:6]))
        for category in ("favorite_search_write_dispatch_incomplete",
                         "favorite_search_write_postvalue_unverified",
                         "favorite_search_write_postvalue_conflict"):
            with self.subTest(category=category):
                child=Mock(); child.stdin.write.return_value=1
                with patch.object(f,"_bind"),patch.object(f.subprocess,"Popen",return_value=child) as launch, \
                     patch.object(f,"_line",side_effect=["wine_uia_caret","ready",category]), \
                     patch("builtins.print") as log,self.assertRaises(f.SearchBlocked) as exc:
                    f._write(active,"favorite_search_write",receipt,data,row)
                self.assertEqual(exc.exception.code,"favorite_search_write_uncertain")
                self.assertIsNone(exc.exception.receipt)
                launch.assert_called_once()
                child.stdin.write.assert_called_once_with(b"1")
                log.assert_any_call("KAKAO_WINE_UIA search_write_unconfirmed",category,flush=True)
