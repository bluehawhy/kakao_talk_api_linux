"""Owner-only chat Control View metadata, never raw conversation content."""
from contextlib import nullcontext
import json
import unittest
from unittest.mock import Mock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from app.uia import chat_tree
from app import main
from app.desktop.desktop_control import DesktopError
from app.handler.internal_draft import Focus


BOUNDS = [0, 0, 1280, 800]
TREE = {"bounds": BOUNDS, "complete": True, "rows": [
    [-1, 50032, 0, 0, 1280, 800, 1, 0, 0, 0, 0],
    [0, 50030, 10, 100, 1240, 576, 1, 0, 1, 1, 4],
]}


class ChatTreeTests(unittest.TestCase):
    def test_schema_and_privacy(self):
        # 목적/방법: 숫자 트리는 유지하고 허가되지 않은 텍스트와 잘못 연결된 행은 거부한다.
        data = chat_tree.parse(json.dumps(TREE), BOUNDS)
        self.assertEqual(data["view"], "ControlView")
        self.assertTrue(data["complete"])
        self.assertEqual(data["rows"], TREE["rows"])
        for bad in ({**TREE, "text": "private"}, {**TREE, "rows": [[1, *TREE["rows"][0][1:]]]}):
            with self.assertRaises(ValueError):
                chat_tree.parse(json.dumps(bad), BOUNDS)
        with self.assertRaisesRegex(DesktopError,"geometry_mismatch"):
            chat_tree.parse(json.dumps(TREE),[10,0,1280,800])

    @patch.dict("os.environ", {"KAKAO_WEB_AUTO_SELF_CHAT_NAME":"본인"})
    def test_owner_scope_and_changed_window(self):
        # 목적/방법: 다른 방은 건드리지 않고 같은 창의 기하 변경도 거부한다.
        hybrid=Mock()
        hybrid.desktop.window_geometry.return_value={"width":1280,"height":800}
        with patch.object(chat_tree,"desktop_transaction",return_value=nullcontext()), \
             patch.object(chat_tree,"current_focus",return_value=Focus(17,17,"다른 방",51,"start")) as focus, \
             patch.object(chat_tree,"_geometry",side_effect=[BOUNDS,[20,*BOUNDS[1:]]]), \
             patch.object(chat_tree,"_run",return_value=json.dumps(TREE)) as run:
            with self.assertRaisesRegex(DesktopError,"self_room_required"):
                chat_tree.inspect(hybrid,Mock())
            run.assert_not_called()
            focus.return_value=Focus(17,17,"본인",51,"start")
            with self.assertRaisesRegex(DesktopError,"window_changed"):
                chat_tree.inspect(hybrid,Mock())
            hybrid.desktop.click.assert_not_called()
            hybrid.desktop.scroll.assert_not_called()

    def test_endpoint_requires_auth_and_uses_no_store(self):
        # 목적/방법: 인증 없이 진단을 호출할 수 없고 접근성 응답을 캐시하지 않는다.
        def auth(header):
            if header!="Bearer fixture":
                raise HTTPException(401)
        client=TestClient(main.app)
        path="/v1/desktop/chat-send/uia-tree"
        with patch.object(main,"authorize_viewer_session",side_effect=auth), \
             patch.object(chat_tree,"inspect",return_value={"rows":[]}) as probe:
            self.assertEqual(client.get(path).status_code,401)
            probe.assert_not_called()
            result=client.get(path,headers={"Authorization":"Bearer fixture"})
            self.assertEqual(result.status_code,200)
            self.assertEqual(result.headers["cache-control"],"no-store")

    @patch.dict("os.environ", {"KAKAO_WEB_AUTO_SELF_CHAT_NAME":"본인"})
    def test_standard_walker_failure_uses_same_room_flat_metadata(self):
        # 목적/방법: 표준 Walker 실패 시 동일 창을 재확인하고 평면 조회를 명시적으로 표시한다.
        from app.desktop.desktop_control import DesktopCommandError
        hybrid=Mock()
        hybrid.desktop.window_geometry.return_value={"width":1280,"height":800}
        with patch.object(chat_tree,"desktop_transaction",return_value=nullcontext()), \
             patch.object(chat_tree,"current_focus",return_value=Focus(17,17,"본인",51,"start")), \
             patch.object(chat_tree,"_geometry",return_value=BOUNDS), \
             patch.object(chat_tree,"_run",side_effect=[
                 DesktopCommandError("fixture",kind="exit",returncode=38),json.dumps(TREE)]) as run:
            result=chat_tree.inspect(hybrid,Mock())
            self.assertEqual(result["view"],"FlatDescendants")
            self.assertFalse(result["complete"])
            self.assertEqual([x.args[2] for x in run.call_args_list],["inspect_chat_tree","inspect_chat_controls"])
            self.assertEqual(hybrid._guard_room.call_count,3)
            run.reset_mock(side_effect=True)
            run.side_effect=DesktopCommandError("fixture",kind="exit",returncode=32)
            with self.assertRaisesRegex(DesktopError,"accessibility_window_changed"):
                chat_tree.inspect(hybrid,Mock())
            run.assert_called_once()
