"""Synthetic action safety checks. No real click, keys, clipboard, or sending."""
from contextlib import nullcontext
from io import BytesIO
import base64
import unittest
from unittest.mock import Mock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image

from app.uia import accessibility_actions as actions
from app import main
from app.handler.closed_room_target import Shell
from app.desktop.desktop_control import DesktopError
from app.handler.named_chat import NamedChatError


def png():
    out=BytesIO()
    Image.new("RGB",(400,640),"white").save(out,format="PNG")
    return out.getvalue()


class ByNumberTests(unittest.TestCase):
    def setUp(self):
        self.control=Mock()
        self.now=20
        self.svc=actions.Diagnostics(self.control,clock=lambda:self.now)
        self.shell=Shell(10,15,"4","카카오톡",400,640)
        self.frame={"name_scope":"signed_in_main","bounds":[0,0,400,640],
                    "_native_geometry":(0,0,400,640),"_native_shell":self.shell,
                    "rows":[[4,6,82,56,56,50019,0,1,1,0,48]],
                    "names":[{"id":4,"name":"채팅","status":"read","source":"uia_current_name"}],
                    "actionable":[{"id":4,"kind":"chats_tab"}],"png":base64.b64encode(png()).decode()}
        self.auth=Mock()
        self.live=Mock()
        self.live._view.return_value="chats"
        self.live._number_view.side_effect=lambda *_a,**_k:self.live._view(self.frame)
        self.live._number_search_focus.side_effect=lambda *_a,**_k:self.live._owned_search_focus(self.frame)
        self.control.screenshot_png.return_value=png()
        self.control.click_positioned.side_effect=lambda guard:guard()
        self.enterContext(patch.object(actions,"desktop_transaction",return_value=nullcontext()))
        self.enterContext(patch.object(actions,"shell_identity",return_value=self.shell))
        self.enterContext(patch.object(actions,"_geometry",return_value=(0,0,400,640)))
        self.inspect=self.enterContext(patch.object(actions.overlay,"inspect",return_value=self.frame))
        self.mock_pointer=self.enterContext(patch.object(actions,"confirm_pointer",return_value=None))
        self.move=self.enterContext(patch.object(actions,"settle_pointer",return_value=None))
        self.press=self.enterContext(patch.object(actions.tab_keyboard,"press",return_value=("space_sent",5,6)))
        self.raw_focus=self.enterContext(patch.object(actions.keyboard_focus,"raw_x11_focus",return_value=10))

    def call(self,key,mode="mouse",viewer="A",idx=4):
        return self.svc.activate(mode,idx,key,viewer,self.auth,self.live)

    def test_native_only_sample_refuses_numbered_action_receipt(self):
        self.assertIsNone(self.svc.issue({**self.frame,"frame_stable":False},"A"))
        without_image={k:v for k,v in self.frame.items() if k!="png"}
        self.assertIsNone(self.svc.issue(without_image,"A"))

    def test_one_verified_mouse_click_and_no_replay(self):
        # 목적/방법: 키보드 없이 서버가 계산한 현재 좌표에 한 번 클릭하고 토큰을 재사용하지 못한다.
        key=self.svc.issue(self.frame,"A")
        self.assertEqual(self.call(key)["state"],"tab_verified")
        self.assertEqual(self.move.call_args.args[:2],((34,110),10))
        self.assertEqual(self.call(key)["reason"],"snapshot_expired")
        self.control.click_positioned.assert_called_once()
        self.press.assert_not_called()

    def retry_pair(self):
        self.frame["rows"].append([3,6,22,56,56,50019,0,1,3,0,48])
        self.frame["names"].append({"id":3,"name":"친구","status":"read","source":"uia_current_name"})
        self.frame["actionable"].append({"id":3,"kind":"friends_tab"})

    def test_tab_retry_second_and_third_success_and_cap(self):
        # 목적/방법: 확정된 다른 탭에서만 정확한 같은 번호를 새로 증명,
        # 10초 확인 간격 뒤 2/3번째 클릭 또는 최대 3회 중단.
        self.retry_pair()
        for views,expected,count,waits in (
            (["chats"],"tab_verified",1,0),
            (["friends","friends","friends","chats"],"tab_verified",2,1),
            (["friends"]*6+["chats"],"tab_verified",3,2),
            (["friends"]*7,"dispatched",3,2)):
            with self.subTest(count=count,state=expected):
                self.control.click_positioned.reset_mock()
                self.live._view.side_effect=views
                self.now=20
                clock=[100.0]
                def delay(seconds):clock[0]+=seconds
                with patch.object(actions,"park_from_rail",return_value=None), \
                     patch.object(actions.time,"monotonic",side_effect=lambda:clock[0]), \
                     patch.object(actions.time,"sleep",side_effect=delay) as sleep:
                    receipt=self.call(self.svc.issue(self.frame,"A"))
                self.assertEqual(receipt["state"],expected)
                self.assertEqual(receipt["attempt_count"],count)
                self.assertEqual(self.control.click_positioned.call_count,count)
                self.assertEqual([c.args[0] for c in sleep.call_args_list],[10.0]*waits)

    def test_tab_retry_late_landing_or_unknown_stops_without_second_click(self):
        self.retry_pair()
        for view,state in (("chats","tab_verified"),("unknown","unconfirmed")):
            with self.subTest(view=view),patch.object(actions,"park_from_rail",return_value=None), \
                 patch.object(actions.time,"sleep"):
                self.control.click_positioned.reset_mock();self.live._view.side_effect=["friends",view]
                result=self.call(self.svc.issue(self.frame,"A"))
                self.assertEqual(result["state"],state)
                self.assertEqual(result["attempt_count"],1)
                self.control.click_positioned.assert_called_once()

    def test_tab_retry_never_after_unknown_dispatch_or_changed_identity(self):
        self.retry_pair()
        with patch.object(actions,"park_from_rail",return_value=None),patch.object(actions.time,"sleep") as sleep:
            self.live._view.return_value="unknown"
            self.live._view.side_effect=None
            result=self.call(self.svc.issue(self.frame,"A"))
            self.assertEqual(result["attempt_count"],1);sleep.assert_not_called()
            self.control.click_positioned.reset_mock()
            self.live._view.return_value="friends"
            self.control.click_positioned.side_effect=lambda guard:(guard(),(_ for _ in ()).throw(DesktopError("dispatch_uncertain")))
            result=self.call(self.svc.issue(self.frame,"A"))
            self.assertEqual(result["attempt_count"],1);sleep.assert_not_called()
            self.control.click_positioned.assert_called_once()
            self.control.click_positioned.side_effect=lambda guard:guard()
            self.control.click_positioned.reset_mock()
            with patch.object(actions.tab_retry,"same_named_target",side_effect=DesktopError("tab_retry_target_unverified")):
                result=self.call(self.svc.issue(self.frame,"A"))
            self.assertEqual(result["attempt_count"],1)
            self.control.click_positioned.assert_called_once()

    def test_mouse_tab_ticket_readonly_whitelist_and_session(self):
        key=self.svc.issue(self.frame,"A")
        self.assertTrue(self.svc.is_mouse_tab_ticket("mouse",4,key,"A"))
        self.assertFalse(self.svc.is_mouse_tab_ticket("keyboard",4,key,"A"))
        self.assertFalse(self.svc.is_mouse_tab_ticket("mouse",4,key,"B"))
        self.assertFalse(self.svc.is_mouse_tab_ticket("mouse",13,key,"A"))
        self.assertEqual(self.call(key)["state"],"tab_verified")
        self.assertFalse(self.svc.is_mouse_tab_ticket("mouse",4,key,"A"))

    def test_scope_expiry_session_and_number_not_eligible(self):
        # 목적/방법: 세션이 다르거나 번호가 모호하거나 만료된 요청은 좌표 이동도 금지한다.
        key=self.svc.issue(self.frame,"A")
        self.assertEqual(self.call(key,viewer="B")["reason"],"snapshot_expired")
        self.assertEqual(self.call(key,idx=21)["reason"],"row_not_actionable")
        key=self.svc.issue(self.frame,"A")
        self.now+=91
        self.assertEqual(self.call(key)["reason"],"snapshot_expired")
        self.move.assert_not_called()
        self.control.click_positioned.assert_not_called()

    def add_non_action_row(self):
        self.frame["rows"].append([13,280,32,32,32,50000,1,1,3,0,48])
        self.frame["names"].append({"id":13,"name":None,"status":"unavailable","source":None})

    def test_known_diagnostic_only_number_can_be_checked_in_both_modes_but_never_activated(self):
        # 목적/방법: #13이 표시되지만 Name/동작 증거가 없으면 읽기 전용으로만
        # 확인한다. 네이티브 키·포인터·검색·전송은 어느 쪽도 호출하지 않는다.
        self.add_non_action_row()
        self.frame["actionable"].clear()
        for mode in ("keyboard","mouse"):
            key=self.svc.issue(self.frame,"A")
            with self.subTest(mode=mode), patch.object(actions,"_run") as launch:
                self.assertEqual(self.call(key,mode=mode,idx=13),
                                 actions._result("blocked","element_name_unavailable"))
                self.assertEqual(self.call(key,mode=mode,idx=13)["reason"],"snapshot_expired")
                launch.assert_not_called()
        self.assertEqual(self.inspect.call_count,2)
        self.raw_focus.assert_not_called()
        self.move.assert_not_called()
        self.press.assert_not_called()
        self.control.click_positioned.assert_not_called()
        self.live._snapshot.assert_not_called()

    def test_diagnostic_only_number_never_auto_upgrades_when_same_id_becomes_a_candidate(self):
        # 목적/방법: 새 화면에서 같은 #13이 검증된 검색 버튼이 되어도,
        # 이전 '검증 요청' 티켓으로는 actual dispatch하지 않는다.
        self.add_non_action_row()
        key=self.svc.issue(self.frame,"A")
        self.frame["names"][-1].update(name="검색",status="read",source="uia_current_name")
        self.frame["actionable"].append({"id":13,"kind":"search_button"})
        self.assertEqual(self.call(key,idx=13)["reason"],"snapshot_row_changed")
        self.move.assert_not_called()
        self.control.click_positioned.assert_not_called()

    def test_read_only_number_checks_current_row_and_window(self):
        self.add_non_action_row()
        key=self.svc.issue(self.frame,"A")
        self.frame["rows"][-1][1]+=1
        self.assertEqual(self.call(key,idx=13)["reason"],"snapshot_row_changed")
        key=self.svc.issue(self.frame,"A")
        self.frame["_native_geometry"]=(1,0,400,640)
        self.assertEqual(self.call(key,idx=13)["reason"],"window_changed")
        self.move.assert_not_called()
        self.control.click_positioned.assert_not_called()

    def test_actual_target_changed_and_pointer_changed_fail_closed(self):
        # 목적/방법: 같은 번호의 원문이 바뀌거나 마지막 포인터 소유권이 바뀌면 디스패치 안 함.
        key=self.svc.issue(self.frame,"A")
        self.frame["names"][0]["name"]="채팅 (2)"
        self.assertEqual(self.call(key)["reason"],"snapshot_row_changed")
        self.control.click_positioned.assert_not_called()
        key=self.svc.issue(self.frame,"A")
        self.mock_pointer.return_value="owner"
        result=self.call(key)
        self.assertEqual(result["reason"],"pointer_owner_unverified")
        self.assertFalse(result["action_attempted"])

    def test_keyboard_uses_frozen_exact_rect_and_never_falls_back_to_mouse(self):
        # 목적/방법: 키보드 기능은 같은 행의 정확 좌표를 바인딩하며 미확정 키를 반복하지 않는다.
        key=self.svc.issue(self.frame,"A")
        self.press.return_value=("space_delivery_unconfirmed",5,6)
        self.assertEqual(self.call(key,mode="keyboard")["state"],"unconfirmed")
        self.assertEqual(self.press.call_args.kwargs["expected_rect"],(6,82,62,138))
        self.press.assert_called_once()
        self.control.click_positioned.assert_not_called()
        self.move.assert_not_called()

    def test_numbered_mouse_reobserves_one_transient_frame_without_replaying_move_or_click(self):
        # 목적/방법: 실제 after_pointer 프레임 변화가 있어도 새로 안정된
        # 정확한 행을 한번 더 조회할 뿐, 마우스 명령을 반복하지 않는다.
        key=self.svc.issue(self.frame,"A")
        self.inspect.side_effect=[self.frame,DesktopError("accessibility_frame_changed"),self.frame]
        with patch.object(actions.time,"sleep") as delay:
            result=self.call(key)
        self.assertEqual(result["state"],"tab_verified")
        self.assertTrue(result["action_attempted"])
        self.assertEqual(self.inspect.call_count,3)
        delay.assert_called_once_with(.15)
        self.move.assert_called_once()
        self.control.click_positioned.assert_called_once()

    def test_neutral_motion_requires_fresh_original_ticket_target_before_click(self):
        # 목적/방법: neutral 이동 후에도 번호/Name/좌표가 같아야 한다.
        # 바뀐 target을 새로 승인하지 않으며 키보드로 우회하지 않는다.
        from copy import deepcopy
        changed=deepcopy(self.frame)
        changed["rows"][0][2]+=1
        for second,reason in ((self.frame,None),(changed,"snapshot_row_changed")):
            with self.subTest(reason=reason),patch.object(actions,"park_from_rail",return_value=(200,9)):
                self.control.click_positioned.reset_mock()
                self.inspect.side_effect=[self.frame,second,self.frame] if reason is None else [self.frame,second]
                result=self.call(self.svc.issue(self.frame,"A"))
                self.assertEqual(result["reason"],reason)
                self.assertEqual(result["action_attempted"],reason is None)
                self.assertEqual(self.control.click_positioned.call_count,int(reason is None))

    def test_ambiguous_third_rail_never_moves_or_clicks(self):
        self.frame["rows"].extend([[3,6,22,56,56,50019,0,1,3,0,48],
                                  [6,6,142,56,44,50019,0,1,3,0,48]])
        self.frame["names"].extend([{"id":3,"name":"친구","status":"read","source":"uia_current_name"},
                                    {"id":6,"name":"친구","status":"read","source":"uia_current_name"}])
        self.frame["actionable"].append({"id":3,"kind":"friends_tab"})
        result=self.call(self.svc.issue(self.frame,"A"))
        self.assertEqual(result["reason"],"neutral_pointer_unverified")
        self.assertFalse(result["action_attempted"])
        self.move.assert_not_called()
        self.control.click_positioned.assert_not_called()

    def test_real_neutral_helper_and_numbered_button_reprove_before_single_click(self):
        # 목적/방법: 실제 helper 및 Diagnostics.activate의 연결을 검사한다.
        # (1) rail 밖에서 시작, (2) 직전 rail의 stale clip부터 복구.
        # 매번 동일 번호의 fresh UIA→neutral→fresh UIA→target→fresh UIA→click.
        from app.handler.auto_self_room import settle_pointer, confirm_pointer
        self.frame["rows"].append([3,6,22,56,56,50019,0,1,3,0,48])
        self.frame["names"].append({"id":3,"name":"친구","status":"read","source":"uia_current_name"})
        self.frame["actionable"].append({"id":3,"kind":"friends_tab"})
        # Actual signed-in desktop has a third TabItem (More) with the same
        # generic label code as Friends. It must not defeat the exact pair.
        self.frame["rows"].append([6,6,142,56,44,50019,0,1,3,0,48])
        self.frame["names"].append({"id":6,"name":"더보기","status":"read","source":"uia_current_name"})
        for old,stale in (((200,400),False),((34,50),True)):
            with self.subTest(stale=stale):
                events=[]
                current=[old]
                path=[(1,18874373) if stale else (1,10,11)]
                def observe(**kwargs):
                    self.assertTrue(kwargs.get("require_idle"))
                    return current[0],path[0]
                def launch(*cmd,**kwargs):
                    self.assertEqual(cmd[:2],("xdotool","mousemove"))
                    current[0]=(int(cmd[2]),int(cmd[3]))
                    events.append(("move",current[0]))
                    return b""
                def clip(xid,point,guard):
                    self.assertEqual(xid,10)
                    self.assertEqual(point,old)
                    self.assertEqual(current[0],old)
                    guard()
                    events.append(("clip",point))
                    path[0]=(1,10,11)
                    guard()
                    return True
                def fresh(*args,**kwargs):
                    events.append(("snapshot",current[0]))
                    return self.frame
                def dispatch(*,guard):
                    guard()
                    events.append(("click",current[0]))
                self.move.side_effect=settle_pointer
                self.mock_pointer.side_effect=confirm_pointer
                self.inspect.side_effect=fresh
                self.control.click_positioned.side_effect=dispatch
                with patch.object(actions,"_pointer_path",side_effect=observe),patch.object(actions,"_run",side_effect=launch), \
                     patch("app.uia.ownership_probe.release_matching_clip",side_effect=clip),patch.object(actions.time,"sleep"):
                    result=self.call(self.svc.issue(self.frame,"A"))
                expected=[("snapshot",old)]+([("clip",old)] if stale else [])+[
                    ("move",(200,9)),("snapshot",(200,9)),("move",(34,110)),
                    ("snapshot",(34,110)),("click",(34,110))]
                self.assertEqual(events,expected)
                self.assertEqual(result,{**actions._result("tab_verified",attempted=True),"attempt_count":1})

    def _rendered_public_pair(self):
        from PIL import ImageDraw
        self.frame["rows"].extend([[3,6,22,56,56,50019,0,1,3,0,48],
                                  [6,6,142,56,44,50019,0,1,3,0,48]])
        self.frame["names"].extend([{"id":3,"name":"친구","status":"read","source":"uia_current_name"},
                                    {"id":6,"name":"더보기","status":"read","source":"uia_current_name"}])
        self.frame["actionable"].append({"id":3,"kind":"friends_tab"})
        pre=Image.new("RGB",(400,640),"white")
        d=ImageDraw.Draw(pre)
        d.rectangle((26,100,40,120),fill="black")  # selected tab icon
        d.rectangle((81,36,101,50),fill="black")   # public view heading
        def encoded(im):
            out=BytesIO();im.save(out,format="PNG");return out.getvalue()
        self.frame["png"]=base64.b64encode(encoded(pre)).decode()
        return pre,encoded

    def test_scope_repaint_requires_native_exact_target_receipt_once_before_click(self):
        # Real case: exact public #4, old sibling hover black rect appears
        # after neutral + target motion, broad Name scope temporarily false.
        from PIL import ImageDraw
        from copy import deepcopy
        pre,encoded=self._rendered_public_pair()
        repaint=pre.copy();ImageDraw.Draw(repaint).rectangle((12,47,55,77),fill="black")
        lost=deepcopy(self.frame);lost["name_scope"]="main_unverified"
        self.control.screenshot_png.return_value=encoded(repaint)
        self.inspect.side_effect=[self.frame,DesktopError("accessibility_frame_changed"),lost]
        with patch.object(actions,"park_from_rail",return_value=None),patch.object(actions.time,"sleep"), \
             patch.object(actions,"_run",return_value=b"tab_target_verified\n") as launch:
            result=self.call(self.svc.issue(self.frame,"A"))
        self.assertEqual(result,{**actions._result("tab_verified",attempted=True),"attempt_count":1})
        launch.assert_called_once_with("wine","/opt/kakao/kakao-accessibility.exe","probe_public_tab_hit","채팅",
                                      "6,82,62,138,50019",timeout=4,expected_xid=self.frame["_native_shell"].id)
        self.control.click_positioned.assert_called_once()
        self.move.assert_called_once()

    def test_final_redraw_native_refusal_or_target_change_never_dispatches(self):
        from PIL import ImageDraw
        pre,encoded=self._rendered_public_pair()
        for failure in ("native","target","heading","after_probe"):
            self.control.click_positioned.reset_mock();self.move.reset_mock()
            latest=pre.copy();ImageDraw.Draw(latest).rectangle((220,500,240,520),fill="blue")
            changed=latest.copy();ImageDraw.Draw(changed).point((29,111),fill="red")
            if failure=="target": latest=changed
            if failure=="heading": ImageDraw.Draw(latest).point((90,40),fill="red")
            self.control.screenshot_png.side_effect=[encoded(latest),encoded(changed if failure=="after_probe" else latest)]
            with self.subTest(failure=failure),patch.object(actions,"park_from_rail",return_value=None), \
                 patch.object(actions,"_run",return_value=b"target_unverified" if failure=="native" else b"tab_target_verified") as probe:
                result=self.call(self.svc.issue(self.frame,"A"))
            self.assertEqual(result["state"],"blocked")
            self.assertFalse(result["action_attempted"])
            self.assertEqual(probe.call_count,int(failure in {"native","after_probe"}))
            self.move.assert_called_once()

    def test_final_unrelated_body_redraw_still_needs_fresh_native_target_receipt(self):
        from PIL import ImageDraw
        pre,encoded=self._rendered_public_pair()
        latest=pre.copy();ImageDraw.Draw(latest).rectangle((220,500,240,520),fill="blue")
        self.control.screenshot_png.return_value=encoded(latest)
        with patch.object(actions,"park_from_rail",return_value=None), \
             patch.object(actions,"_run",return_value=b"tab_target_verified") as probe:
            result=self.call(self.svc.issue(self.frame,"A"))
        self.assertEqual(result,{**actions._result("tab_verified",attempted=True),"attempt_count":1})
        probe.assert_called_once()

    def test_old_clip_and_target_settle_share_one_recovery_budget(self):
        # 목적/방법: 새 neutral branch가 old pointer 복구를 소비한 후
        # target에서 새 overlay가 나타나도 둘째 clip 요청/클릭은 안 한다.
        self.mock_pointer.side_effect=[None,"owner"]
        self.move.return_value="owner"
        with patch("app.uia.ownership_probe.release_matching_clip",return_value=True) as release:
            def parked(frame,xid,point,*,guard,observe,move,capture,exact_rail,recovery):
                self.assertTrue(exact_rail)
                self.assertEqual(point,(34,110))
                self.assertTrue(recovery.attempt(xid,(34,50),guard))
                return (200,9)
            with patch.object(actions,"park_from_rail",side_effect=parked):
                result=self.call(self.svc.issue(self.frame,"A"))
        release.assert_called_once()
        self.assertEqual(release.call_args.args[:2],(10,(34,50)))
        self.assertEqual(result,{**actions._result("blocked","pointer_owner_unverified"),"attempt_count":0})
        self.control.click_positioned.assert_not_called()

    def test_retry_requires_exact_row_and_idle_pointer_and_never_accepts_persistent_repaint(self):
        # 목적/방법: 둘째 읽기에서 다른 행/프레임이면 실제 클릭 없이
        # 종료하며, 선택되지 않은 상태를 성공으로 판정하지 않는다.
        from copy import deepcopy
        changed=deepcopy(self.frame)
        changed["rows"][0][2]+=1
        for after,reason in ((changed,"snapshot_row_changed"),
                             (DesktopError("accessibility_frame_changed"),"accessibility_frame_changed")):
            with self.subTest(reason=reason),patch.object(actions.time,"sleep"):
                self.inspect.side_effect=[self.frame,DesktopError("accessibility_frame_changed"),after]
                result=self.call(self.svc.issue(self.frame,"A"))
                self.assertEqual(result["reason"],reason)
                self.assertFalse(result["action_attempted"])
        self.assertEqual(self.move.call_count,2)
        self.control.click_positioned.assert_not_called()

    def test_held_mouse_button_blocks_motion_and_click(self):
        # 목적/방법: 기존 다른 뷰어의 버튼 누름을 발견하면 drag/wheel
        # 없이 즉시 중단한다. 포인터 위치를 맞춘다고 이동하지 않는다.
        from app.handler.auto_self_room import AutoSelfError
        self.move.side_effect=lambda *args,observe,**kw:observe()
        with patch.object(actions,"_pointer_path",side_effect=AutoSelfError("pointer_button_held")) as p, \
             patch.object(actions,"_run") as dispatch:
            result=self.call(self.svc.issue(self.frame,"A"))
            p.assert_called_once_with(require_idle=True)
            dispatch.assert_not_called()
        self.assertEqual(result,{**actions._result("blocked","pointer_button_held"),"attempt_count":0})
        self.control.click_positioned.assert_not_called()

    def test_keyboard_prekey_failure_is_logged_and_never_redirected_to_mouse(self):
        self.press.return_value=("tab_set_focus_unsupported",None,10)
        with patch("builtins.print") as log:
            result=self.call(self.svc.issue(self.frame,"A"),mode="keyboard")
        self.assertEqual(result,actions._result("blocked","tab_set_focus_unsupported"))
        self.assertTrue(any("KAKAO_UIA_NUMBER_RESULT" in x.args and
                            "tab_set_focus_unsupported" in x.args for x in log.call_args_list))
        self.press.assert_called_once()
        self.move.assert_not_called()
        self.control.click_positioned.assert_not_called()

    def test_keyboard_native_selected_flag_needs_actual_main_view(self):
        self.press.return_value=("target_already_selected",None,10)
        self.live._view.return_value="friends"
        result=self.call(self.svc.issue(self.frame,"A"),mode="keyboard")
        self.assertEqual(result,actions._result("blocked","tab_selection_unconfirmed"))
        self.live._view.return_value="chats"
        self.assertEqual(self.call(self.svc.issue(self.frame,"A"),mode="keyboard")["state"],"tab_already_selected")
        self.move.assert_not_called()
        self.control.click_positioned.assert_not_called()

    def test_same_window_without_native_main_scope_is_not_reported_as_geometry_change(self):
        key=self.svc.issue(self.frame,"A")
        self.frame["name_scope"]="main_unverified"
        self.assertEqual(self.call(key),{**actions._result("blocked","main_scope_unverified"),"attempt_count":0})
        self.move.assert_not_called()
        self.control.click_positioned.assert_not_called()

    def test_input_only_never_sends_and_newline_blocked_before_focus(self):
        # 목적/방법: 입력 요청은 열린 방의 정확한 draft만 호출하고 개행·엔터·Send는 수행하지 않는다.
        current=Mock()
        focus=object()
        current.focus.return_value=focus
        self.assertEqual(self.svc.input("예시\n텍스트","A",self.auth,current,self.live)["reason"],"invalid_input")
        current.focus.assert_not_called()
        self.assertEqual(self.svc.input("예시 텍스트","A",self.auth,current,self.live)["state"],"input_verified")
        current.draft_focused.assert_called_once_with("예시 텍스트",self.auth,viewer="A",expected_focus=focus)
        current.send.assert_not_called()
        self.assertEqual(self.svc.input("예시","A",self.auth,current,self.live)["reason"],"rate_limited")

    def test_input_only_exact_preexisting_search_never_activates_search_or_sends(self):
        # 목적/방법: 방이 아닌 경우 실제 열린 검색칸에만 기존 검증 루틴을 사용하고 새 창을 열지 않는다.
        current=Mock()
        current.focus.side_effect=NamedChatError("not_a_chat_window")
        self.enterContext(patch.object(actions,"_run",return_value=b"10"))
        self.live._number_input.side_effect=actions.LiveSearchError("search_focus_unverified")
        self.assertEqual(self.svc.input("검색용","A",self.auth,current,self.live)["reason"],"search_focus_unverified")
        self.live._number_input.side_effect=None
        self.live.tabs={}
        self.live._number_input.return_value={"state":"query_verified"}
        self.assertEqual(self.svc.input("검색용","B",self.auth,current,self.live)["state"],"input_verified")
        self.live._number_input.assert_called_with(self.shell,(0,0,400,640),self.auth,"검색용")
        self.live._query.assert_not_called()
        self.live._snapshot.assert_not_called()
        self.assertEqual(self.live.tabs,{})
        self.live._existing_search.assert_not_called()
        self.live._tab.assert_not_called()
        current.draft.assert_not_called()
        current.send.assert_not_called()

    def test_http_does_not_echo_credentials_coordinates_or_invalid_ticket(self):
        # 목적/방법: 브라우저와 동일한 서버 경로 strict schema 및 세션 검사에 민감 원문을 반사하지 않는다.
        client=TestClient(main.app)
        body={"mode":"mouse","id":4,"ticket":"a"*24}
        def auth(value):
            if value!="Bearer fixture":
                raise HTTPException(401,detail={"code":"viewer_session_required"})
        with patch.object(main,"authorize_viewer_session",side_effect=auth), \
                patch.object(main,"_uia_diagnostics") as service:
            path="/v1/desktop/chat-send/accessibility/by-number"
            self.assertEqual(client.post(path,json=body).status_code,401)
            service.activate.assert_not_called()
            headers={"Authorization":"Bearer fixture"}
            bad=client.post(path,json={**body,"x":300,"password":"not-echoed"},headers=headers)
            self.assertEqual(bad.status_code,422)
            self.assertEqual(bad.headers["Cache-Control"],"no-store")
            self.assertNotIn("not-echoed",bad.text)
            service.activate.return_value=actions._result("tab_verified",attempted=True)
            self.assertEqual(client.post(path,json=body,headers=headers).json()["state"],"tab_verified")
            service.activate.assert_called_once()


class PublicGatewayTests(unittest.TestCase):
    def test_all_new_accessibility_paths_route_to_desktop_not_viewer(self):
        # 목적/방법: 공개 게이트웨이와 본체 진입점을 함께 검증한다. Viewer의 catch-all로 떨어지면 실패.
        from app import gateway
        for endpoint in ("names","input","by-number"):
            path=f"/v1/desktop/chat-send/accessibility/{endpoint}"
            with self.subTest(path=path):
                self.assertEqual(gateway.upstream_for(path.lstrip("/")),gateway.DESKTOP_URL)
                self.assertTrue(any(getattr(r,"path",None)==path and "POST" in getattr(r,"methods",())
                                    for r in main.app.routes))


class VerifiedTabFrameTests(unittest.TestCase):
    def test_other_tab_only_can_repaint_without_reauthorizing_target(self):
        # 목적/방법: 운영 diff가 났던 친구 탭만 바뀌면 채팅 탭 번호를 유지,
        # 선택 탭·그 외 영역·소유권 의심/누락/중복은 기존대로 차단.
        from PIL import ImageDraw
        data={"name_scope":"signed_in_main","bounds":[0,0,400,640],"rows":[
            [3,6,22,56,56,50019,0,1,3,0,48],
            [4,6,82,56,56,50019,0,1,1,0,48],
        ],"actionable":[{"id":3,"kind":"friends_tab"},{"id":4,"kind":"chats_tab"}]}
        pre=Image.new("RGB",(400,640),"white")
        neighbour=pre.copy()
        ImageDraw.Draw(neighbour).rectangle((12,47,55,77),fill="blue")
        self.assertTrue(actions.overlay.same_tab_action_frame(pre,neighbour,data,4))
        self.assertFalse(actions.overlay.same_tab_action_frame(pre,neighbour,data,3))
        changed=neighbour.copy()
        ImageDraw.Draw(changed).point((25,111),fill="black")
        self.assertFalse(actions.overlay.same_tab_action_frame(pre,changed,data,4))
        elsewhere=neighbour.copy()
        ImageDraw.Draw(elsewhere).point((315,200),fill="black")
        self.assertFalse(actions.overlay.same_tab_action_frame(pre,elsewhere,data,4))
        self.assertFalse(actions.overlay.same_tab_action_frame(pre,neighbour,{**data,"actionable":data["actionable"][1:]},4))
        data["rows"][0][10]=16
        self.assertFalse(actions.overlay.same_tab_action_frame(pre,neighbour,data,4))
