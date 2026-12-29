"""Favorite title search orchestration: synthetic owned candidate, never blind open."""
from contextlib import nullcontext
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch

from app.handler.app_rooms import AppRooms
from app.handler.named_chat import NamedChatError
from app.desktop.desktop_control import DesktopError
from tests.handler.test_app_rooms import Registry,frame


class FavoriteSearchTests(unittest.TestCase):
    def setUp(self):
        self.registry=Registry()
        self.record=self.registry.add_favorite("device","Alpha","group")
        self.fid=self.record["id"]
        self.current=Mock()
        self.current._drafts={}
        self.current._recovery_rooms=set()
        self.service=AppRooms(self.current,registry=self.registry)
        self.auth=Mock()
        self.guard=Mock()
        self.focus=SimpleNamespace(window=11,title="Alpha")
        self.target=SimpleNamespace(focus=self.focus,native=SimpleNamespace(foreground=True))
        self.active=Mock()
        self.active.shell="synthetic-main"
        self.active.view.return_value="chats"
        self.active.ensure_tab.return_value=1
        self.service._refresh_main=Mock(return_value=self.active)
        self.service._main=Mock(return_value=self.active)
        self.service._empty_foreground=Mock()
        # Legacy search fixtures start with no separately verified
        # windows; exact reuse is exercised with real Target objects below.
        self.service._favorite_existing_target=Mock(return_value=None)
        self.service._favorite_departed_room=Mock(return_value=None)
        self.cleanup_main=SimpleNamespace(scope="main",focus=SimpleNamespace(window=100,title="KakaoTalk"),
                                         native=SimpleNamespace(foreground=True))
        self.service._favorite_main_source=Mock(return_value=self.cleanup_main)
        self.service._favorite_reactivate=Mock()
        self.current.hybrid.select_open.side_effect=self.select
        self.current._finish_open.return_value={"state":"opened","room_kind":"group","room_kind_source":"uia_type"}
        self.receipt=SimpleNamespace(label="Alpha, preview",name="Alpha",candidate=object())
        self.row=[1,70,100,300,55,50007]
        self.enterContext(patch("app.handler.app_rooms.desktop_transaction",return_value=nullcontext()))
        self.enterContext(patch("app.handler.app_rooms._measure",return_value=self.target))
        self.begin=self.enterContext(patch("app.uia.favorite_search.begin_search",return_value=self.receipt))
        self.verify=self.enterContext(patch("app.uia.favorite_search.verify_search",return_value=({},self.row)))
        self.clear=self.enterContext(patch("app.uia.favorite_search.clear_search"))
        snap=("shell","native","geometry",tuple(__import__("app.handler.app_rooms",fromlist=["project"]).project(frame())))
        self.service._snapshot=Mock(return_value=(frame(),snap))

    def select(self,*args,**kw):
        kw["selection_guard"]()
        return self.focus

    def action(self,action,ticket,*,fid=None,owner="owner"):
        return self.service.action(owner,action,ticket,self.auth,principal="device",favorite_id=fid,refresh_guard=self.guard)

    def candidate(self):
        return self.action("favorite_open",self.fid)["confirmation_id"]

    def test_confirm_only_after_candidate_then_clear_refresh_and_reactivate(self):
        nonce=self.candidate()
        self.current.hybrid.select_open.assert_not_called()
        result=self.action("favorite_confirm",nonce,fid=self.fid)
        self.assertEqual(result["state"],"opened")
        self.assertEqual(result["favorite_id"],self.fid)
        self.assertEqual(result["recent"]["list_state"],"read")
        self.assertEqual(self.current.hybrid.select_open.call_count,1)
        self.clear.assert_called_once_with(self.active,self.current.hybrid,self.receipt)
        self.assertEqual(self.active.ensure_tab.call_args_list[0].args,("friends",))
        self.assertEqual(self.active.ensure_tab.call_args_list[1].args,("chats",))
        self.service._favorite_reactivate.assert_called_once_with(self.target,self.auth)
        self.assertEqual(self.service._session("owner").active,(result["room_id"],self.focus))
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            self.action("favorite_confirm",nonce,fid=self.fid)
        self.assertEqual(self.current.hybrid.select_open.call_count,1)

    def test_visible_only_receipt_needs_distinct_explicit_confirmation(self):
        self.receipt.visibility="visible_only"
        result=self.action("favorite_open",self.fid)
        self.assertEqual(result["state"],"favorite_visible_candidate")
        self.assertEqual(result["verification"],"visible_only")
        nonce=result["confirmation_id"]
        refused=self.action("favorite_confirm",nonce,fid=self.fid)
        self.assertEqual(refused["state"],"favorite_blocked")
        self.current.hybrid.select_open.assert_not_called()
        opened=self.action("favorite_confirm_visible",nonce,fid=self.fid)
        self.assertEqual(opened["state"],"opened")
        self.current.hybrid.select_open.assert_called_once()
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            self.action("favorite_confirm_visible",nonce,fid=self.fid)

    def test_regular_candidate_cannot_be_confirmed_as_visible_only(self):
        nonce=self.candidate()
        refused=self.action("favorite_confirm_visible",nonce,fid=self.fid)
        self.assertEqual(refused["state"],"favorite_blocked")
        self.current.hybrid.select_open.assert_not_called()
        self.assertEqual(self.action("favorite_cancel",nonce,fid=self.fid)["state"],"favorite_cancelled")

    def test_cross_session_and_wrong_nonce_are_not_authorized(self):
        nonce=self.candidate()
        for owner,token in [("other",nonce),("owner","other")]:
            with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
                self.action("favorite_confirm",token,fid=self.fid,owner=owner)
        for other in ("owner","other"):
            with self.assertRaisesRegex(NamedChatError,"app_favorite_search_pending"):
                self.action("favorite_open",self.fid,owner=other)
        self.current.hybrid.select_open.assert_not_called()
        self.clear.assert_not_called()
        self.assertEqual(self.service._session("owner").favorite_search[0],nonce)

    def test_partial_clear_failure_does_not_publish_room_or_recent(self):
        nonce=self.candidate()
        self.clear.side_effect=DesktopError("fixture")
        result=self.action("favorite_confirm",nonce,fid=self.fid)
        self.assertEqual((result["state"],result["stage"]),("favorite_partial","clear_search"))
        self.assertNotIn("room_id",result)
        self.assertNotIn("recent",result)
        self.service._favorite_reactivate.assert_not_called()
        self.assertFalse(self.service._session("owner").ready)
        self.current.hybrid.select_open.assert_called_once()

    def test_same_room_survives_failed_cleanup_activation_read_only_without_recent_or_rebind(self):
        self.current._finish_open.return_value={"state":"opened","room_kind":"unknown",
                                                "room_kind_source":"metadata_missing"}
        nonce=self.candidate()
        self.current.focus.return_value=self.focus
        self.service._refresh_main.side_effect=NamedChatError("app_main_activation_unverified")
        with patch("app.handler.app_rooms._x11_foreground",return_value=self.focus.window), \
             patch("app.handler.app_rooms._installed_main_mapping",return_value=True):
            result=self.action("favorite_confirm",nonce,fid=self.fid)
        self.assertEqual((result["state"],result["stage"],result["reason"]),
                         ("favorite_opened_read_only","clear_search","app_favorite_clear_unverified"))
        self.assertEqual((result["name"],result["room_kind"],result["room_access"]),
                         ("Alpha","unknown","read_only"))
        self.assertNotIn("recent",result)
        session=self.service._session("owner")
        self.assertFalse(session.ready)
        self.assertEqual(session.favorites,{})
        self.assertEqual(session.tickets,{})
        self.assertEqual(session.active,(result["room_id"],self.focus,"read_only"))
        self.assertEqual(self.registry.entries["device"][self.fid]["kind"],"group")
        self.clear.assert_not_called()
        self.service._favorite_reactivate.assert_not_called()
        self.current.hybrid.select_open.assert_called_once()
        self.current.hybrid._snapshot_native_composer.assert_not_called()
        self.current.focus.return_value=self.focus
        self.assertEqual(self.service.guard_room("owner",result["room_id"],self.auth,allow_read_only=True),self.focus)
        with self.assertRaisesRegex(NamedChatError,"app_room_read_only"):
            self.service.guard_room("owner",result["room_id"],self.auth)

    def test_same_room_survives_known_kind_cleanup_failure_without_durable_kind_update(self):
        self.record["kind"]="unknown"
        nonce=self.candidate()
        self.current.focus.return_value=self.focus
        self.clear.side_effect=DesktopError("fixture")
        with patch("app.handler.app_rooms._x11_foreground",return_value=self.focus.window), \
             patch("app.handler.app_rooms._installed_main_mapping",return_value=True):
            result=self.action("favorite_confirm",nonce,fid=self.fid)
        self.assertEqual((result["state"],result["room_kind"],result["room_access"]),
                         ("favorite_opened_read_only","group","read_only"))
        self.assertEqual(self.registry.entries["device"][self.fid]["kind"],"unknown")
        self.assertNotIn("recent",result)
        self.clear.assert_called_once()

    def test_unavailable_native_composer_does_not_block_existing_read_only_history(self):
        self.current.focus.return_value=self.focus
        nonce=self.candidate()
        # The native composer is unverified or contains a user's own draft,
        # so leaving/clearing is forbidden. Viewing the already opened
        # exact history does not discard or inspect that draft.
        self.service._empty_foreground.side_effect=DesktopError("fixture composer")
        self.current.hybrid._snapshot_native_composer.side_effect=DesktopError("must not inspect composer for read")
        with patch("app.handler.app_rooms._x11_foreground",return_value=self.focus.window), \
             patch("app.handler.app_rooms._installed_main_mapping",return_value=True):
            result=self.action("favorite_confirm",nonce,fid=self.fid)
        self.assertEqual((result["state"],result["stage"],result["room_access"]),
                         ("favorite_opened_read_only","clear_search","read_only"))
        self.current.hybrid._snapshot_native_composer.assert_not_called()
        self.clear.assert_not_called()
        self.service._favorite_reactivate.assert_not_called()

    def test_cleanup_failure_foreign_foreground_or_draft_never_publishes_partial_read(self):
        for scenario in ("foreign","mapping","pending","record"):
            with self.subTest(scenario=scenario):
                self.record["kind"]="group"
                self.service._session("other").draft_pending=False
                self.current.hybrid._snapshot_native_composer.side_effect=None
                self.current.focus.return_value=self.focus
                self.service._refresh_main.side_effect=None
                self.service._refresh_main.return_value=self.active
                nonce=self.candidate()
                def failed(*args,**kw):
                    if scenario=="pending":
                        self.service._session("other").draft_pending=True
                    elif scenario=="record":
                        self.record["kind"]="self"
                    raise DesktopError("fixture")
                self.clear.side_effect=failed
                with patch("app.handler.app_rooms._x11_foreground",return_value=99 if scenario=="foreign" else self.focus.window), \
                     patch("app.handler.app_rooms._installed_main_mapping",return_value=scenario!="mapping"):
                    result=self.action("favorite_confirm",nonce,fid=self.fid)
                self.assertEqual((result["state"],result["stage"]),("favorite_partial","clear_search"))
                self.assertNotIn("room_id",result)
                self.assertIsNone(self.service._session("owner").active)
        self.service._favorite_reactivate.assert_not_called()

    def test_cleanup_failed_on_exact_our_main_returns_once_and_reads_only(self):
        self.current._finish_open.return_value={"state":"opened","room_kind":"unknown",
                                                "room_kind_source":"metadata_missing"}
        nonce=self.candidate()
        self.current.focus.return_value=self.focus
        foreground=[self.cleanup_main.focus.window]
        self.clear.side_effect=DesktopError("fixture")
        def measure(scope,name,desktop):
            return self.cleanup_main if scope=="main" else self.target
        def reactivate(target,authorize,*,source_target,operation_guard):
            self.assertIs(target,self.target)
            self.assertIs(source_target,self.cleanup_main)
            operation_guard()
            foreground[0]=self.focus.window
        self.service._favorite_reactivate.side_effect=reactivate
        with patch("app.handler.app_rooms._measure",side_effect=measure), \
             patch("app.handler.app_rooms._x11_foreground",side_effect=lambda:foreground[0]), \
             patch("app.handler.app_rooms._installed_main_mapping",return_value=True):
            result=self.action("favorite_confirm",nonce,fid=self.fid)
        self.assertEqual((result["state"],result["stage"],result["room_kind"],result["room_access"]),
                         ("favorite_opened_read_only","clear_search","unknown","read_only"))
        self.assertNotIn("recent",result)
        self.assertEqual(self.service._session("owner").active,(result["room_id"],self.focus,"read_only"))
        self.assertEqual(self.registry.entries["device"][self.fid]["kind"],"group")
        self.clear.assert_called_once()
        self.service._favorite_reactivate.assert_called_once()
        self.current.hybrid.select_open.assert_called_once()
        self.service._snapshot.assert_not_called()

    def test_failed_return_never_replays_or_publishes_inactive_room(self):
        nonce=self.candidate()
        self.current.focus.return_value=self.focus
        self.clear.side_effect=DesktopError("fixture")
        self.service._favorite_reactivate.side_effect=DesktopError("dispatched_unconfirmed")
        with patch("app.handler.app_rooms._measure",side_effect=lambda scope,*args:self.cleanup_main if scope=="main" else self.target), \
             patch("app.handler.app_rooms._x11_foreground",return_value=self.cleanup_main.focus.window), \
             patch("app.handler.app_rooms._installed_main_mapping",return_value=True):
            result=self.action("favorite_confirm",nonce,fid=self.fid)
        self.assertEqual(result["state"],"favorite_partial")
        self.assertNotIn("room_id",result)
        self.service._favorite_reactivate.assert_called_once()
        self.clear.assert_called_once()
        self.current.hybrid.select_open.assert_called_once()

    def test_no_return_from_changed_main_or_after_original_reactivation_attempt(self):
        self.current.focus.return_value=self.focus
        for stage in ("clear_search","reactivate"):
            with self.subTest(stage=stage):
                self.service._favorite_reactivate.reset_mock()
                self.clear.side_effect=DesktopError("fixture") if stage=="clear_search" else None
                self.service._favorite_reactivate.side_effect=DesktopError("already attempted")
                nonce=self.candidate()
                with patch("app.handler.app_rooms._measure",side_effect=lambda scope,*args:SimpleNamespace() if scope=="main" else self.target), \
                     patch("app.handler.app_rooms._x11_foreground",return_value=self.cleanup_main.focus.window), \
                     patch("app.handler.app_rooms._installed_main_mapping",return_value=True):
                    result=self.action("favorite_confirm",nonce,fid=self.fid)
                self.assertEqual((result["state"],result["stage"]),("favorite_partial",stage))
                self.assertNotIn("room_id",result)
                self.assertEqual(self.service._favorite_reactivate.call_count,0 if stage=="clear_search" else 1)

    def test_pinned_native_cleanup_source_and_reactivation_scope_are_live(self):
        from dataclasses import replace
        from app.desktop.window_switch import Target,Native
        from app.handler.internal_draft import Focus
        main=Target("main",Focus(100,100,"KakaoTalk",20,"linux-start"),
                    Native(1000,200,"win-start",(440,80,400,640),True),(440,80,400,640))
        target=Target("room",Focus(11,11,"Alpha",20,"linux-start"),
                      Native(1011,200,"win-start",(213,100,853,600),True),(213,100,853,600))
        self.active.shell=SimpleNamespace(id=100,pid=20,process_start="linux-start",title="KakaoTalk")
        self.active.identity=(1000,200)
        self.active.geometry=main.rect
        self.service._favorite_main_source=AppRooms._favorite_main_source.__get__(self.service)
        self.service._favorite_reactivate=AppRooms._favorite_reactivate.__get__(self.service)
        foreground=[100]
        observed_main=[main]
        mutations=[]
        def measure(scope,name,desktop):
            current=observed_main[0] if scope=="main" else target
            return replace(current,native=replace(current.native,foreground=foreground[0]==current.focus.window))
        def control(action,current,source,guard):
            # Emulate native pre-ACK server guard with an independent fresh
            # measurement; the source can change after the first receipt.
            guard()
            self.assertEqual(current.identity(),target.identity())
            if action=="activate":
                foreground[0]=11
            mutations.append(action)
            return True
        with patch("app.handler.app_rooms._measure",side_effect=measure), \
             patch("app.handler.app_rooms._x11_foreground",side_effect=lambda:foreground[0]), \
             patch("app.handler.app_rooms._installed_main_mapping",return_value=True), \
             patch("app.handler.app_rooms._require_control",side_effect=control), \
             patch("app.handler.app_rooms._stacking",return_value=[100,11]):
            captured=self.service._favorite_main_source(self.active,self.auth)
            self.assertEqual(captured,main)
            self.service._favorite_reactivate(target,self.auth,source_target=captured,operation_guard=self.guard)
            self.assertEqual(mutations,["activate","raise"])
            foreground[0]=100
            observed_main[0]=replace(main,native=replace(main.native,hwnd=999))
            with self.assertRaisesRegex(NamedChatError,"app_favorite_room_changed"):
                self.service._favorite_reactivate(target,self.auth,source_target=captured,operation_guard=self.guard)
            self.assertEqual(mutations,["activate","raise"])
            with self.assertRaisesRegex(NamedChatError,"app_main_activation_unverified"):
                self.service._favorite_main_source(self.active,self.auth)

    def test_mismatch_kind_never_clears_or_reactivates(self):
        nonce=self.candidate()
        self.current._finish_open.return_value={"state":"opened","room_kind":"one_to_one","room_kind_source":"uia_type"}
        result=self.action("favorite_confirm",nonce,fid=self.fid)
        self.assertEqual(result["state"],"favorite_partial")
        self.clear.assert_not_called()
        self.service._favorite_reactivate.assert_not_called()

    def test_cancel_is_exact_owned_clear_only(self):
        nonce=self.candidate()
        result=self.action("favorite_cancel",nonce,fid=self.fid)
        self.assertEqual(result["state"],"favorite_cancelled")
        self.clear.assert_called_once()
        self.current.hybrid.select_open.assert_not_called()

    def test_any_pending_draft_prevents_begin(self):
        self.service._session("other").draft_pending=True
        with self.assertRaisesRegex(NamedChatError,"app_recent_draft_pending"):
            self.candidate()
        self.begin.assert_not_called()

    def test_unknown_kind_even_saved_unknown_is_partial(self):
        self.record["kind"]="unknown"
        nonce=self.candidate()
        self.current._finish_open.return_value={"state":"opened","room_kind":"unknown"}
        result=self.action("favorite_confirm",nonce,fid=self.fid)
        self.assertEqual((result["state"],result["reason"]),("favorite_partial","app_favorite_rebind_unverified"))
        self.clear.assert_not_called()

    def test_metadata_missing_allows_only_exact_read_only_favorite_after_full_cleanup(self):
        for saved_kind in ("group","unknown"):
            with self.subTest(saved_kind=saved_kind):
                self.record["kind"]=saved_kind
                self.current._finish_open.return_value={"state":"opened","room_kind":"unknown",
                                                        "room_kind_source":"metadata_missing"}
                result=self.action("favorite_confirm",self.candidate(),fid=self.fid)
                self.assertEqual((result["state"],result["room_kind"],result["room_access"]),
                                 ("opened","unknown","read_only"))
                self.assertEqual(result["recent"]["list_state"],"read")
                saved=next(f for f in result["recent"]["favorites"] if f["id"]==self.fid)
                self.assertEqual(saved["kind"],saved_kind)
                self.assertFalse(saved["can_open"])
                self.assertEqual(self.registry.entries["device"][self.fid]["kind"],saved_kind)
                session=self.service._session("owner")
                self.assertEqual(session.active,(result["room_id"],self.focus,"read_only"))
                self.assertNotIn(self.fid,session.favorites)
                self.current.focus.return_value=self.focus
                self.current.focus.reset_mock()
                with self.assertRaisesRegex(NamedChatError,"app_room_read_only"):
                    self.service.guard_room("owner",result["room_id"],self.auth)
                self.current.focus.assert_not_called()  # no native inspection/action for write
                self.assertEqual(self.service.guard_room("owner",result["room_id"],self.auth,
                                                       allow_read_only=True),self.focus)
                self.assertEqual(self.service.room_access("owner",result["room_id"]),"read_only")
                self.service.bind_previews("owner",result["room_id"],["fixture-preview"])
                self.service.guard_preview("owner",result["room_id"],"fixture-preview",self.auth)
                with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
                    self.service.guard_room("other-owner",result["room_id"],self.auth,allow_read_only=True)
                self.current.focus.return_value=SimpleNamespace(window=99,title="Different")
                with self.assertRaisesRegex(NamedChatError,"app_room_changed"):
                    self.service.guard_room("owner",result["room_id"],self.auth,allow_read_only=True)
                self.assertIsNone(session.active)
        self.assertEqual(self.clear.call_count,2)
        self.assertEqual(self.service._favorite_reactivate.call_count,2)

    def test_metadata_conflict_or_incomplete_type_still_blocks_any_room_receipt(self):
        for kind,source in (("unknown","conflict"),("unknown",None),
                            ("one_to_one","uia_type"),("group","invalid")):
            with self.subTest(kind=kind,source=source):
                self.current._finish_open.return_value={"state":"opened","room_kind":kind,"room_kind_source":source}
                result=self.action("favorite_confirm",self.candidate(),fid=self.fid)
                self.assertEqual((result["state"],result["reason"]),("favorite_partial","app_favorite_rebind_unverified"))
                self.assertNotIn("room_id",result)
                self.assertIsNone(self.service._session("owner").active)
        self.clear.assert_not_called()
        self.service._favorite_reactivate.assert_not_called()

    def test_read_only_candidate_partial_cleanup_still_never_publishes(self):
        self.current._finish_open.return_value={"state":"opened","room_kind":"unknown",
                                                "room_kind_source":"metadata_missing"}
        self.clear.side_effect=DesktopError("fixture")
        result=self.action("favorite_confirm",self.candidate(),fid=self.fid)
        self.assertEqual((result["state"],result["stage"]),("favorite_partial","clear_search"))
        self.assertNotIn("room_id",result)
        self.assertNotIn("room_access",result)
        self.assertIsNone(self.service._session("owner").active)

    def test_cancel_only_receipt_cannot_confirm(self):
        from app.uia.favorite_search import SearchBlocked
        receipt=SimpleNamespace(candidate=None)
        self.begin.side_effect=SearchBlocked("fixture",receipt)
        result=self.action("favorite_open",self.fid)
        self.assertTrue(result["can_cancel"])
        self.assertTrue(self.service.favorite_search_active())
        rejected=self.action("favorite_confirm",result["confirmation_id"],fid=self.fid)
        self.assertEqual(rejected["state"],"favorite_blocked")
        self.current.hybrid.select_open.assert_not_called()
        self.clear.assert_not_called()
        self.assertTrue(rejected["can_cancel"])
        self.action("favorite_cancel",result["confirmation_id"],fid=self.fid)
        self.clear.assert_called_once()

    def test_known_candidate_blocks_other_room_actions(self):
        nonce=self.candidate()
        self.assertTrue(self.service.favorite_search_active())
        with self.assertRaisesRegex(NamedChatError,"app_favorite_search_pending"):
            self.service.guard_room("owner","old-token",self.auth)
        with self.assertRaisesRegex(NamedChatError,"app_favorite_search_pending"):
            self.service.list("other",self.auth,principal="device")
        self.action("favorite_cancel",nonce,fid=self.fid)
        self.assertFalse(self.service.favorite_search_active())

    def test_native_inflight_busy_receipt_survives_before_and_after_nonce(self):
        seen=[]
        def begin(*args):
            seen.append(self.service.favorite_search_active())
            self.assertIsNone(self.service._session("owner").favorite_search)
            return self.receipt
        self.begin.side_effect=begin
        nonce=self.candidate()
        def clear(*args):
            seen.append(self.service.favorite_search_active())
            self.assertIsNone(self.service._session("owner").favorite_search)
        self.clear.side_effect=clear
        self.assertEqual(self.action("favorite_cancel",nonce,fid=self.fid)["state"],"favorite_cancelled")
        self.assertEqual(seen,[True,True])
        self.assertFalse(self.service.favorite_search_active())

    def test_changed_recent_snapshot_never_reactivates_or_publishes(self):
        nonce=self.candidate()
        self.service._snapshot.side_effect=[({},("first",)),({},("second",))]
        result=self.action("favorite_confirm",nonce,fid=self.fid)
        self.assertEqual((result["state"],result["stage"]),("favorite_partial","recent"))
        self.assertNotIn("recent",result)
        self.service._favorite_reactivate.assert_not_called()

    def test_tab_transition_failed_stops_without_retry(self):
        nonce=self.candidate()
        self.active.ensure_tab.side_effect=[1,0]
        result=self.action("favorite_confirm",nonce,fid=self.fid)
        self.assertEqual((result["state"],result["stage"]),("favorite_partial","refresh_tabs"))
        self.assertNotIn("room_id",result)
        self.service._snapshot.assert_not_called()
        self.service._favorite_reactivate.assert_not_called()
        self.assertEqual(self.active.ensure_tab.call_count,2)
        self.current.hybrid.select_open.assert_called_once()

    def test_original_opened_window_vanished_stops_no_reopen(self):
        nonce=self.candidate()
        self.service._favorite_reactivate.side_effect=NamedChatError("app_favorite_room_changed")
        result=self.action("favorite_confirm",nonce,fid=self.fid)
        self.assertEqual((result["state"],result["stage"],result["reason"]),
                         ("favorite_partial","reactivate","app_favorite_room_changed"))
        self.assertNotIn("room_id",result)
        self.assertNotIn("recent",result)
        self.current.hybrid.select_open.assert_called_once()

    def test_two_existing_favorites_switch_a_b_a_b_without_close_or_send(self):
        # Actual Python reactivation/stack proof executes; only the Wine/X11
        # observation and event boundary is synthetic. Both windows exist
        # throughout all four cycles and retain their independent identities.
        from dataclasses import replace
        from app.desktop.window_switch import Target,Native
        from app.handler.internal_draft import Focus
        from app.handler.app_rooms import project
        other=self.registry.add_favorite("device","Beta","group")
        ids={"Alpha":self.fid,"Beta":other["id"]}
        targets={name:Target("room",Focus(xid,xid,name,20,"synthetic-pid-start"),
                    Native(hwnd,200,"synthetic-native-start",(0,0,400,640),True),(0,0,400,640))
                 for name,xid,hwnd in (("Alpha",11,101),("Beta",12,102))}
        foreground=[100]
        query=[""]
        selected=[None]
        log=[]
        windows={100,11,12}
        def main(*a,**kw):
            foreground[0]=100
            return self.active
        self.service._refresh_main.side_effect=main
        self.service._favorite_reactivate=AppRooms._favorite_reactivate.__get__(self.service)
        def begin(active,hybrid,name):
            self.assertEqual(query[0],"")
            query[0]=name
            log.append(("search",name))
            return SimpleNamespace(name=name,label=name+", synthetic result",candidate=object())
        def verify(active,hybrid,receipt):
            self.assertEqual(query[0],receipt.name)
            return {},self.row
        def select(shell,data,row,name,**kw):
            kw["selection_guard"]()
            foreground[0]=targets[name].focus.window
            self.assertIn(foreground[0],windows)
            selected[0]=name
            log.append(("open",name))
            return targets[name].focus
        def clear(active,hybrid,receipt):
            self.assertEqual(foreground[0],100)
            self.assertEqual(query[0],receipt.name)
            query[0]=""
            log.append(("clear",receipt.name))
        def tab(name):
            self.assertEqual(query[0],"")
            log.append(("tab",name))
            return 1
        def snapshot(active):
            self.assertEqual(foreground[0],100)
            self.assertEqual(query[0],"")
            names=[selected[0],"Beta" if selected[0]=="Alpha" else "Alpha","Gamma","Delta","Epsilon"]
            data=frame(tuple(name+", synthetic current preview" for name in names))
            log.append(("snapshot",selected[0]))
            return data,("main","native-main",(0,0,400,640),project(data))
        def measure(scope,name,desktop):
            self.assertEqual(scope,"room")
            target=targets[name]
            self.assertIn(target.focus.window,windows)
            return replace(target,native=replace(target.native,foreground=foreground[0]==target.focus.window))
        def control(action,target,source,guard):
            guard()
            self.assertIn(action,{"activate","raise"})
            self.assertEqual(source,foreground[0])
            self.assertEqual(target.identity(),targets[selected[0]].identity())
            self.assertIn(target.focus.window,windows)
            if action=="activate": foreground[0]=target.focus.window
            log.append((action,selected[0]))
            return True
        self.begin.side_effect=begin;self.verify.side_effect=verify
        self.current.hybrid.select_open.side_effect=select
        self.clear.side_effect=clear
        self.active.ensure_tab.side_effect=tab
        self.service._snapshot.side_effect=snapshot
        room_ids=set()
        with patch("app.handler.app_rooms._measure",side_effect=measure), \
                patch("app.handler.app_rooms._x11_foreground",side_effect=lambda:foreground[0]), \
                patch("app.handler.app_rooms._require_control",side_effect=control), \
                patch("app.handler.app_rooms._installed_main_mapping",return_value=True), \
                patch("app.handler.app_rooms._stacking",side_effect=lambda:[v for v in sorted(windows) if v!=foreground[0]]+[foreground[0]]):
            for name in ("Alpha","Beta","Alpha","Beta"):
                start=len(log)
                result=self.action("favorite_open",ids[name])
                self.assertEqual(result["state"],"favorite_candidate")
                opened=self.action("favorite_confirm",result["confirmation_id"],fid=ids[name])
                self.assertEqual(opened["state"],"opened")
                self.assertEqual(opened["name"],name)
                self.assertEqual(opened["recent"]["rooms"][0]["name"],name)
                self.assertEqual(len(opened["recent"]["rooms"]),5)
                self.assertEqual(self.service._session("owner").active[1],targets[name].focus)
                self.assertEqual(foreground[0],targets[name].focus.window)
                self.assertEqual(query[0],"")
                self.assertEqual(log[start:],[("search",name),("open",name),("clear",name),
                    ("tab","friends"),("tab","chats"),("snapshot",name),("snapshot",name),
                    ("activate",name),("raise",name)])
                room_ids.add(opened["room_id"])
        self.assertEqual(len(room_ids),4)
        self.assertEqual(windows,{100,11,12})
        self.current.hybrid.desktop.close.assert_not_called()
        self.current.hybrid.desktop.close_window.assert_not_called()
        self.current.send.assert_not_called()
        self.current.draft.assert_not_called()
        self.assertEqual(self.current.hybrid.select_open.call_count,4)
        self.assertEqual(self.clear.call_count,4)

    def test_expired_confirmation_does_not_clear_or_open(self):
        nonce=self.candidate()
        self.service.clock=lambda:10**12
        self.assertFalse(self.service.favorite_search_active())
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            self.action("favorite_confirm",nonce,fid=self.fid)
        self.clear.assert_not_called()
        self.current.hybrid.select_open.assert_not_called()
