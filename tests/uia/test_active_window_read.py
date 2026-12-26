from contextlib import nullcontext
from dataclasses import replace
from io import BytesIO
import base64
import json
from unittest import TestCase
from unittest.mock import Mock, patch

from PIL import Image
from fastapi.testclient import TestClient

from app import main
from app.uia import active_window_read as active
from app.desktop.window_switch import Target, Native
from app.handler.internal_draft import Focus
from app.desktop.desktop_control import DesktopCommandError, DesktopError

TARGET=Target("popup_or_unverified",Focus(20,20,"합성 미분류 창",42,"123"),
              Native(21,32,"123",(10,10,100,80),True),(10,10,96,75))


def fixture():
    return {"bounds":[10,10,100,80],"total":2,
            "rows":[[1,0,0,50,10,50020,1,0,0,0,0],[2,20,30,45,20,50004,1,0,0,0,0]],
            "names":[{"id":1,"status":"read","source":"uia_current_name","name":"일반 원문\u200b"},
                     {"id":2,"status":"read","source":"uia_current_name","name":"must not publish"}],
            "password_ids":[2],
            "context_binding":{"scope":"window","x11_window":20,"hwnd":21,"win32_pid":32,"foreground":True},
            "operation_facts":{"provider_available":True,"element_count":2,"visible_count":2,
                               "edit_count":0,"header_count":0,"button_count":0,"history_count":0,
                               "room_structure_verified":False,"native_edit_probe":"missing",
                               "password_geometry_complete":True}}


def png(color):
    out=BytesIO()
    Image.new("RGB",(200,200),color).save(out,format="PNG")
    return out.getvalue()


class ActiveWindowReadTests(TestCase):
    def test_read_unknown_keeps_name_and_masks_password_and_outside_client(self):
        control=Mock()
        control.screenshot_png.return_value=png("red")
        guard=Mock()
        with patch.object(active,"_run",return_value=json.dumps(fixture()).encode()) as run:
            result=active.inspect(TARGET,Mock(),guard,image=True,control=control)
        self.assertEqual(guard.call_count,3)
        self.assertEqual(run.call_args.kwargs["expected_xid"],20)
        self.assertEqual(run.call_args.args[2],"inspect_active_window_names")
        self.assertEqual(result["name_scope"],"verified_kakao_window")
        self.assertEqual(result["active_window"]["scope"],"popup_or_unverified")
        self.assertFalse(result["operation_facts"]["room_structure_verified"])
        self.assertEqual(result["names"][0]["name"],"일반 원문\u200b")
        self.assertEqual(result["names"][1]["name"],None)
        self.assertNotIn("actionable",result)
        self.assertTrue(result["frame_stable"])
        self.assertEqual(result["image_observed_rect"],[0,0,96,75])
        with Image.open(BytesIO(base64.b64decode(result["png"]))) as img:
            self.assertEqual(img.getpixel((0,0)),(255,0,0))
            self.assertEqual(img.getpixel((20,30)),(219,228,236))
            self.assertEqual(img.getpixel((99,79)),(219,228,236))

    def test_diagnostic_preview_survives_repaint_and_one_failed_capture(self):
        for complete,frames,reason in (
                (False,[png("red"),png("red")],"password_geometry_unverified"),
                (True,[png("red"),png("blue")],"pixels_changed"),
                (True,[DesktopError("capture_unavailable"),png("blue")],"before_unavailable"),
                (True,[png("blue"),DesktopError("capture_unavailable")],"after_unavailable"),
                (True,[DesktopError("capture_unavailable"),DesktopError("capture_unavailable")],"capture_unavailable")):
            with self.subTest(complete=complete,reason=reason):
                data=fixture();data["operation_facts"]["password_geometry_complete"]=complete
                control=Mock();control.screenshot_png.side_effect=frames
                with patch.object(active,"_run",return_value=json.dumps(data).encode()):
                    result=active.inspect(TARGET,Mock(),Mock(),image=True,control=control)
                self.assertNotIn("png",result);self.assertFalse(result["frame_stable"])
                self.assertNotIn("actionable",result)
                self.assertEqual(result["diagnostic_preview_reason"],reason)
                self.assertEqual(result["names"][0]["name"],"일반 원문\u200b")
                if complete and reason!="capture_unavailable":
                    with Image.open(BytesIO(base64.b64decode(result["diagnostic_png"]))) as img:
                        self.assertEqual(img.getpixel((0,0)),(0,0,255))
                        self.assertEqual(img.getpixel((20,30)),(219,228,236))
                        self.assertEqual(img.getpixel((99,79)),(219,228,236))
                else:
                    self.assertNotIn("diagnostic_png",result)

    def test_foreign_or_changed_receipt_and_action_bits_rejected(self):
        for field in ("hwnd","x11_window","win32_pid"):
            data=fixture();data["context_binding"][field]+=1
            with self.assertRaises(ValueError):active.parse(json.dumps(data).encode(), TARGET)
        data=fixture();data["rows"][0][9]=1
        with self.assertRaises(ValueError):active.parse(json.dumps(data).encode(),TARGET)
        data=fixture();data["names"][0]["name"]="\ud800"
        with self.assertRaises(ValueError):active.parse(json.dumps(data).encode(),TARGET)

    def test_provider_failure_and_rebound_before_return(self):
        with patch.object(active,"_run",side_effect=DesktopCommandError("wine",kind="exit",returncode=31)):
            with self.assertRaisesRegex(DesktopError,"accessibility_provider_unavailable"):
                active.inspect(TARGET,Mock(),Mock())
        guard=Mock(side_effect=[None, None, DesktopError("accessibility_window_changed")])
        with patch.object(active,"_run",return_value=json.dumps(fixture()).encode()):
            with self.assertRaisesRegex(DesktopError,"accessibility_window_changed"):
                active.inspect(TARGET,Mock(),guard)

    def test_auto_route_uses_exact_unknown_inspection_no_pin_or_tickets(self):
        client=TestClient(main.app)
        path="/v1/desktop/chat-send/accessibility/names?scope=auto"
        with patch.object(main,"authorize_viewer_session"), patch.object(main,"desktop_transaction",return_value=nullcontext()), \
             patch.object(main._window_switch,"active_target",return_value=TARGET), \
             patch.object(main._window_switch,"recheck_read_only_target"), \
             patch.object(active,"_run",return_value=json.dumps(fixture()).encode()), \
             patch.object(main.uia_overlay,"inspect") as old, \
             patch.object(main._uia_diagnostics,"issue") as issue:
            result=client.post(path,headers={"Authorization":"Bearer synthetic"})
        self.assertEqual(result.status_code,200)
        self.assertEqual(result.json()["name_scope"],"verified_kakao_window")
        self.assertNotIn("action_ticket",result.json())
        issue.assert_not_called();old.assert_not_called()
