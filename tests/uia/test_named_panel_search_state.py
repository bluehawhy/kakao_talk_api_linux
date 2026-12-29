"""Native contract and actual parsed Name-panel path; no live Wine actions."""
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from app.desktop.desktop_control import DesktopCommandError, DesktopError
from app.handler.app_rooms import project
from app.handler.named_chat import NamedChatError
from app.handler.closed_room_target import Shell
from app.uia.automatic_navigation import ActiveMain
from app.uia.accessibility_overlay import parse


def native_receipt(flags):
    bounds=[0,0,400,640]
    active={"state":"same_process","hwnd":300,"pid":424,"class_name":"EVA_Window",
            "rect":bounds,"is_active":True}
    return {"bounds":bounds,"total":5,
        "rows":[[1,88,36,50,25,50019,0,1,1,0,48],
                [2,70,70,300,25,50004,0,1,0,0,flags],
                [3,68,114,332,435,50008,0,0,0,0,0],
                [4,70,120,300,60,50007,0,0,0,0,0],
                [5,70,180,300,60,50007,0,0,0,0,0]],
        "panel":{"xid":123,"hwnd":300,"pid":424,"nodes":[[1,2],[3,3]]},
        "name_scope":"signed_in_main","actionable":[],
        "names":[{"id":1,"status":"read","source":"uia_current_name","name":"채팅"},
                 {"id":2,"status":"blocked_policy","source":None,"name":None},
                 {"id":3,"status":"blocked_policy","source":None,"name":None},
                 {"id":4,"status":"read","source":"uia_current_name","name":"Synthetic A, preview"},
                 {"id":5,"status":"read","source":"uia_current_name","name":"Synthetic B, preview"}],
        "context_binding":{"scope":"main","x11_window":123,"hwnd":300,"win32_pid":424,"foreground":True},
        "main_win32_identity":{"active":active,"root":active,"root_owner":active,
            "uia_root":{"role":50032,"native_window":active,"pid_state":"same"}}
    }


class NamedPanelSearchStateTests(unittest.TestCase):
    def test_actual_parser_and_active_main_name_modes_accept_exact_boolean_only(self):
        shell=Shell(123,456,"789","카카오톡",400,640)
        with patch("app.uia.automatic_navigation._geometry",return_value=(0,0,400,640)), \
                patch("app.uia.automatic_navigation.shell_identity",return_value=shell), \
                patch("app.uia.automatic_navigation._run") as run:
            active=ActiveMain(shell,Mock(),Mock())
            for name,mode in ((None,"inspect_names_panel"),("Synthetic A","inspect_names_for_title_panel")):
                for flags,reason in ((512,None),(0,"app_search_value_unverified"),(1024,"app_clear_chat_search")):
                    run.return_value=json.dumps(native_receipt(flags)).encode()
                    data=active.snapshot_names(name)
                    self.assertEqual(run.call_args.args[2],mode)
                    self.assertIsNone(next(e["name"] for e in data["names"] if e["id"]==2))
                    if reason is None:
                        self.assertEqual(len(project(data)),2)
                    else:
                        with self.assertRaisesRegex(NamedChatError,reason):
                            project(data)

    def test_bootstrap_mode_binds_chat_rows_and_refuses_missing_empty_proof(self):
        shell=Shell(123,456,"789","카카오톡",400,640)
        with (patch("app.uia.automatic_navigation._geometry",return_value=(0,0,400,640)),
              patch("app.uia.automatic_navigation.shell_identity",return_value=shell),
              patch("app.uia.automatic_navigation._run") as run):
            active=ActiveMain(shell,Mock(),Mock())
            run.return_value=json.dumps(native_receipt(512)).encode()
            data=active.snapshot_recent_names()
            self.assertEqual(run.call_args.args[2:4],("inspect_recent_panel","가"))
            self.assertEqual(run.call_args.kwargs["expected_xid"],123)
            self.assertEqual(data["_native_identity"],(300,424))
            self.assertEqual(data["_native_shell"],shell)
            self.assertEqual(len(project(data)),2)
            # Defensive Python projection cannot publish an unproven empty
            # filter even if a malformed/stale native response slipped through.
            for flags,reason in ((0,"app_search_value_unverified"),(1024,"app_clear_chat_search")):
                run.return_value=json.dumps(native_receipt(flags)).encode()
                with self.assertRaisesRegex(NamedChatError,reason):
                    project(active.snapshot_recent_names())
            receipt=native_receipt(512)
            receipt["context_binding"]["hwnd"]=999
            run.return_value=json.dumps(receipt).encode()
            with self.assertRaises(DesktopError):
                active.snapshot_recent_names()

    def test_bootstrap_fixed_native_refusals_are_mode_local_and_one_shot(self):
        shell=Shell(123,456,"789","카카오톡",400,640)
        with (patch("app.uia.automatic_navigation._geometry",return_value=(0,0,400,640)),
              patch("app.uia.automatic_navigation.shell_identity",return_value=shell),
              patch("app.uia.automatic_navigation._run") as run):
            active=ActiveMain(shell,Mock(),Mock())
            for code,reason in ((92,"navigation_uia_unavailable"),(93,"initial_recent_not_chats"),
                                (94,"initial_recent_search_unverified"),(95,"app_clear_chat_search"),
                                (96,"app_room_list_changed"),
                                (30,"navigation_native_probe_failed")):
                run.reset_mock()
                run.side_effect=DesktopCommandError("fixed native response",kind="exit",returncode=code)
                with self.assertRaisesRegex(DesktopError,reason):
                    active.snapshot_recent_names()
                run.assert_called_once()
            # Legacy Name modes keep their pre-existing interpretation.
            for code in (93,94,95,96):
                run.side_effect=DesktopCommandError("fixed native response",kind="exit",returncode=code)
                with self.assertRaisesRegex(DesktopError,"navigation_native_probe_failed"):
                    active.snapshot_names()

    def test_bootstrap_native_gates_private_names_and_terminal_output(self):
        source=(Path(__file__).resolve().parents[2]/"native"/"kakao-accessibility.cpp").read_text()
        inspect=source.split("static int inspect(const Client &c",1)[1]
        gate=inspect.split("if(recent_only) {",1)[1].split("int scoped_rows",1)[0]
        for marker in ("!semantic_scope.verified() || !c.guard()) return 92",
                       "semantic_scope.kind==1) return 93",
                       "semantic_scope.kind!=2) return 92",
                       "before_search.flags==1024) return 95",
                       "before_search.index<0 || before_search.flags!=512) return 94"):
            self.assertIn(marker,gate)
        for forbidden in ("printf","SetValue","SetFocus","Invoke(","SendInput"):
            self.assertNotIn(forbidden,gate)
        self.assertLess(inspect.index("if(recent_only && !search_state_confirmed) return 96"),
                        inspect.index(r'std::printf("{\"bounds\"'))
        terminal=inspect.split("bool search_state_confirmed=false;",1)[1].split("if(recent_only && !search_state_confirmed)",1)[0]
        self.assertIn("same_semantic_main_scope",terminal)
        self.assertIn("before_search.flags==after.flags",terminal)
        self.assertIn("search_state_confirmed=true",terminal)
        self.assertIn("if(!stable) return recent_only?96:92;",inspect)
        self.assertIn('if(!wcscmp(mode,L"inspect_recent_panel")) return inspect(c,nullptr,false,nullptr,nullptr,true,false,true,false,nullptr,false,false,true);',source)
        self.assertIn('names_title_mode || recent_panel_mode || direct_search_mode',source)
        self.assertIn('!names_title_mode && !recent_panel_mode',source)
        self.assertIn('!wcscmp(mode,L"inspect_names_panel") || !wcscmp(mode,L"inspect_recent_panel")',source)

    def test_boolean_proof_outside_exact_chat_panel_or_duplicate_is_rejected(self):
        def rejected(data,include_panel=True):
            with self.assertRaisesRegex(ValueError,"invalid scoped search state"):
                parse(json.dumps(data).encode(),include_names=True,include_panel=include_panel)
        data=native_receipt(512)
        data.pop("panel")
        rejected(data,False)
        data=native_receipt(512)
        data["panel"]["nodes"][0][1]=1
        rejected(data)
        data=native_receipt(512)
        data["rows"].append([6,71,72,290,25,50004,0,1,0,0,0])
        data["total"]=6
        data["names"].append({"id":6,"status":"blocked_policy","source":None,"name":None})
        rejected(data)
        data=native_receipt(512)
        data["rows"][1][10]|=1  # native HWND but no positive root/PID
        rejected(data)

    def test_native_contract_scopes_value_state_and_rechecks_before_emitting(self):
        source=(Path(__file__).resolve().parents[2]/"native"/"kakao-accessibility.cpp").read_text()
        helper=source.split("struct NamedPanelSearchState",1)[1].split("static int inspect(",1)[0]
        for marker in ("scope.kind!=2","if(chosen) return {}","UIA_IsPasswordPropertyId)!=0",
                       "positive_secure_edit","scoped_diagnostic_name_member",
                       "STATE_SYSTEM_PROTECTED","accessible_value(chosen.get())",
                       "SysStringLen","SecureZeroMemory","if(!named_panel_search_safe"):
            self.assertIn(marker,helper)
        for forbidden in ("printf","SetValue","SetFocus","Invoke(","SendInput"):
            self.assertNotIn(forbidden,helper)
        inspect=source.split("static int inspect(const Client &c",1)[1]
        self.assertIn("named_chat_panel=include_names && panel && !panel_only && !room",inspect)
        self.assertIn("before_search.index==after.index",inspect)
        self.assertIn("before_search.flags==after.flags",inspect)
        self.assertIn("rows[i][10]|=before_search.flags",inspect)

if __name__=="__main__":
    unittest.main()
