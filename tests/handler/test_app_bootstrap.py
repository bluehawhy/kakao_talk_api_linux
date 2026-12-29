"""First verified account status shares exact read-only recent observation."""
from contextlib import nullcontext
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, patch

from app.desktop.desktop_control import DesktopError, DesktopCommandError
from app.desktop.window_switch import Focus, Native, Target
from app.handler.app_rooms import AppRooms
from app.handler.closed_room_target import Shell
from app.handler.named_chat import NamedChatError
from app.handler.app_account import account_state
from tests.handler.test_app_rooms import Registry, frame


class InitialRecentTests(TestCase):
    def setUp(self):
        self.service=AppRooms(Mock(),registry=Registry())
        self.authorize=Mock();self.protect=Mock()
        self.focus=Focus(100,100,"카카오톡",20,"123")
        self.shell=Shell(100,20,"123",self.focus.title,400,640)
        self.target=Target("main",self.focus,Native(1234,208,"456",(0,0,400,640),True),(0,0,400,640))
        self.enterContext(patch("app.handler.app_rooms.desktop_transaction",return_value=nullcontext()))
        self.mapping=self.enterContext(patch("app.handler.app_rooms._installed_main_mapping",return_value=True))
        self.fg=self.enterContext(patch("app.handler.app_rooms._x11_foreground",return_value=100))
        self.stack=self.enterContext(patch("app.handler.app_rooms._stacking",return_value=(50,100)))
        self.measure=self.enterContext(patch("app.handler.app_rooms._measure",return_value=self.target))
        self.enterContext(patch("app.handler.app_rooms.shell_identity",return_value=self.shell))
        self.active=self.enterContext(patch("app.handler.app_rooms.ActiveMain",wraps=None)).return_value
        # Keep the real projection's structural search predicate; the only
        # class method mocked is the constructed native snapshot receiver.
        from app.uia.automatic_navigation import ActiveMain as RealActive
        import app.handler.app_rooms as module
        module.ActiveMain._structural_search_edit.side_effect=RealActive._structural_search_edit
        self.active.geometry=self.target.rect;self.active.shell=self.shell
        self.active.identity=(self.target.native.hwnd,self.target.native.pid)
        self.active.snapshot_recent_names.return_value=frame(tuple(f"Room {i}, preview, now" for i in range(5)))
        self.native=self.enterContext(patch("app.handler.app_rooms._require_control"))

    def capture(self,owner="viewer",target=None):
        result=self.service.capture_initial_recent(owner,target or self.target,self.authorize,
                                                    refresh_guard=self.protect,principal="registered")
        self.native.assert_not_called()
        self.service.current.draft.assert_not_called();self.service.current.send.assert_not_called()
        self.active.ensure_tab.assert_not_called();self.active._request_search_focus.assert_not_called()
        return result

    def test_fast_receipt_has_five_exact_recent_tickets_and_no_second_attempt(self):
        result=self.capture();self.assertEqual(result["initial_recent_state"],"ready")
        receipt=result["initial_recent"];self.assertEqual(receipt["list_state"],"read")
        self.assertEqual(len(receipt["rooms"]),5);self.assertTrue(all(r["can_open"] for r in receipt["rooms"]))
        self.assertEqual(self.active.snapshot_recent_names.call_count,2)
        self.assertEqual(self.capture()["initial_recent_state"],"consumed")
        self.assertEqual(self.active.snapshot_recent_names.call_count,2)
        self.assertEqual(self.capture("new-viewer")["initial_recent_state"],"ready")
        self.assertEqual(self.active.snapshot_recent_names.call_count,4)

    def test_duplicate_title_remains_nonactionable(self):
        data=frame(("Same, first, now","Same, second, now","Other, preview, now"))
        self.active.snapshot_recent_names.return_value=data
        result=self.capture();self.assertEqual(result["initial_recent_state"],"ready")
        self.assertEqual([r["can_open"] for r in result["initial_recent"]["rooms"]],[False,False,True])

    def test_known_foreign_behind_main_and_first_unavailable_fallback_without_action(self):
        cases=("behind","friends","unknown_search","scope_unavailable")
        for i,case in enumerate(cases):
            with self.subTest(case=case):
                self.stack.return_value=(50,100);self.active.snapshot_recent_names.side_effect=None
                if case=="behind":self.stack.return_value=(100,50)
                else:self.active.snapshot_recent_names.side_effect=DesktopError({"friends":"initial_recent_not_chats",
                     "unknown_search":"initial_recent_search_unverified","scope_unavailable":"navigation_uia_unavailable"}[case])
                owner=f"viewer-{i}";result=self.capture(owner)
                self.assertEqual(result["initial_recent_state"],"fallback");self.assertNotIn("initial_recent",result)
                final=self.service.complete_initial_status(owner,self.authorize,result=result,refresh_guard=self.protect)
                self.assertEqual(final["initial_recent_state"],"fallback")
                self.assertEqual(self.capture(owner)["initial_recent_state"],"consumed")

    def test_hidden_query_change_and_second_read_failure_block_without_retry(self):
        for i,case in enumerate(("nonempty","changed_after_first","late_friend","hidden_query","native_changed","stack_changed","guard")):
            with self.subTest(case=case):
                self.active.snapshot_recent_names.side_effect=None;self.measure.return_value=self.target
                self.stack.side_effect=None;self.stack.return_value=(50,100);self.protect.side_effect=None
                normal=frame(("Alpha, one, now","Beta, two, now"))
                self.active.snapshot_recent_names.return_value=normal
                if case=="nonempty":self.active.snapshot_recent_names.side_effect=DesktopError("app_clear_chat_search")
                elif case=="changed_after_first":self.active.snapshot_recent_names.side_effect=[normal,frame(("Alpha, changed, now","Beta, two, now"))]
                elif case=="late_friend":self.active.snapshot_recent_names.side_effect=[normal,DesktopError("initial_recent_not_chats")]
                elif case=="hidden_query":self.active.snapshot_recent_names.side_effect=DesktopError("app_room_list_changed")
                elif case=="native_changed":self.measure.return_value=replace(self.target,native=replace(self.target.native,hwnd=4321))
                elif case=="stack_changed":self.stack.side_effect=[(50,100),(100,50)]
                elif case=="guard":self.protect.side_effect=NamedChatError("app_recent_manual_active")
                owner=f"veto-{i}";result=self.capture(owner)
                self.assertEqual(result["initial_recent_state"],"blocked");self.assertNotIn("initial_recent",result)
                self.assertFalse(self.service._session(owner).ready)
                self.assertFalse(self.service._session(owner).tickets)
                final=self.service.complete_initial_status(owner,self.authorize,result=result)
                self.assertEqual(final["initial_recent_state"],"blocked")
                self.assertEqual(self.capture(owner)["initial_recent_state"],"consumed")

    def test_unresolved_query_or_draft_blocks_before_any_name_read(self):
        session=self.service._session("viewer");session.draft_pending=True
        self.assertEqual(self.capture()["initial_recent_reason"],"app_recent_draft_pending")
        self.active.snapshot_recent_names.assert_not_called()
        self.assertTrue(session.draft_pending)
        session.draft_pending=False
        with patch.object(self.service,"favorite_search_active",return_value=True):
            self.assertEqual(self.capture()["initial_recent_reason"],"app_favorite_search_pending")
        self.active.snapshot_recent_names.assert_not_called()

    def test_status_login_probe_uses_bootstrap_only_after_explicit_negative_form(self):
        callback=Mock(return_value=True);current=self.service.current
        with (patch("app.handler.app_account.desktop_transaction",return_value=nullcontext()),
              patch("app.handler.app_account._x11_foreground",return_value=100),
              patch("app.handler.app_account._measure",return_value=self.target),
              patch("app.handler.app_account.shell_identity",return_value=self.shell),
              patch("app.handler.app_account.ActiveMain") as active,
              patch("app.handler.app_account._run",side_effect=DesktopCommandError("read",kind="exit",returncode=50)) as run):
            self.assertEqual(account_state(current,self.authorize,initial_recent=callback),"logged_in")
            callback.assert_called_once_with(self.target);active.assert_not_called();run.assert_called_once()
            callback.reset_mock();run.side_effect=None
            active.return_value.view.return_value=None
            self.assertEqual(account_state(current,self.authorize,initial_recent=callback),"login_required")
            callback.assert_not_called()
