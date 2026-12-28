"""Native contract and actual parsed Name-panel path; no live Wine actions."""
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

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
