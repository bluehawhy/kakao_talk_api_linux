"""Actual AppRooms auto-open and explicit search-link boundaries."""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock,patch

from app.handler.app_rooms import project
from app.handler.named_chat import NamedChatError
from app.handler.internal_room_target import RoomTargetError
from app.desktop.desktop_control import DesktopError
from app.uia.favorite_search import SearchReceipt, SearchBlocked
from tests.handler import test_app_favorite_existing as existing
from tests.handler.test_app_rooms import frame


class FavoriteAutoWriteTests(TestCase):
    setUp=existing.ExistingFavoriteTests.setUp
    target=staticmethod(existing.ExistingFavoriteTests.target)
    by_xid=existing.ExistingFavoriteTests.by_xid
    measure=existing.ExistingFavoriteTests.measure
    control=existing.ExistingFavoriteTests.control
    action=existing.ExistingFavoriteTests.action
    pin=existing.ExistingFavoriteTests.pin

    def fixture(self,*,visibility="visible_only",existing_room=False,known="unknown"):
        self.records["Alpha"]["kind"]=known
        self.original=self.rooms["Alpha"]
        if not existing_room:
            self.rooms.pop("Alpha")
            self.stack.remove(self.original.focus.window)
        self.active=Mock(shell="synthetic-main")
        self.active.view.return_value="chats"
        self.active.ensure_tab.return_value=1
        self.service._main=Mock(return_value=self.active)
        def refresh(auth):
            self.foreground=self.main.focus.window
            self.stack.remove(self.foreground);self.stack.append(self.foreground)
            return self.active
        self.service._refresh_main.side_effect=refresh
        self.service._favorite_main_source=Mock(side_effect=lambda main,auth:self.measure("main",None,None))
        shape=(70,100,300,55,50007)
        self.row=[1,*shape]
        self.receipt=SearchReceipt(self.active.shell,(1,2),object(),(0,0,400,640),"Alpha",
                                   "Alpha, literal preview, now","Alpha",(80,30,100,22,50004),
                                   entries=((shape,"exact"),((70,155,300,55,50007),"different")),
                                   candidate=shape,visibility=visibility)
        self.begin.return_value=self.receipt
        self.verify=self.enterContext(patch("app.uia.favorite_search.verify_search",
                                           return_value=({},self.row)))
        # The independent Wine context boundary is synthetic here. The
        # separate favorite_search tests exercise actual _bind refusal.
        self.bind=self.enterContext(patch("app.uia.favorite_search._bind"))
        data=frame()
        snap=("main","native","geometry",project(data))
        self.service._snapshot=Mock(return_value=(data,snap))
        self.current._finish_open.side_effect=lambda *a,**kw:{"state":"opened","room_kind":"unknown","room_kind_source":"metadata_missing"}
        self.dispatched=0
        def select(shell,data,row,name,*,authorize,selection_guard):
            selection_guard()
            self.dispatched+=1
            self.rooms[name]=self.original
            self.foreground=self.original.focus.window
            if self.foreground in self.stack:self.stack.remove(self.foreground)
            self.stack.append(self.foreground)
            return self.original.focus
        self.current.hybrid.select_open.side_effect=select

    def auto(self,owner="owner"):
        return self.action("Alpha","favorite_open_auto",owner=owner)

    def begin_link(self,owner="owner"):
        return self.action("Alpha","favorite_bind_search",owner=owner)

    def confirm_link(self,nonce,owner="owner"):
        return self.action("Alpha","favorite_confirm_write",nonce,owner=owner)

    def no_message(self):
        self.current.draft.assert_not_called()
        self.current.send.assert_not_called()

    def assert_readonly(self,result,owner="owner"):
        self.assertEqual(result["room_access"],"read_only")
        self.assertNotIn("write_evidence",result)
        self.assertEqual(self.service.guard_room(owner,result["room_id"],self.auth,allow_read_only=True),self.rooms["Alpha"].focus)
        with self.assertRaisesRegex(NamedChatError,"app_room_read_only"):
            self.service.guard_room(owner,result["room_id"],self.auth)

    def split_open(self):
        ready=self.action("Alpha","favorite_prepare_auto")
        self.assertEqual(ready["state"],"favorite_ready")
        # Server-owned transport nonce is not the same thing as an
        # explicit user confirmation, even if the visible row was complete.
        refused=self.action("Alpha","favorite_confirm_visible",ready["confirmation_id"])
        self.assertEqual(refused["state"],"favorite_blocked")
        self.assertEqual(self.dispatched,0)
        selected=self.action("Alpha","favorite_select_auto",ready["confirmation_id"])
        self.assert_readonly(selected)
        self.assertTrue(selected["cleanup"])
        self.assertFalse(self.service.favorite_search_active())
        self.assertTrue(self.service.favorite_search_active(include_owned=True))
        self.assertEqual(self.dispatched,1)
        return selected

    def closed_inventory_fixture(self):
        self.pin("Alpha")
        self.fixture(known="group")
        self.ids=self.enterContext(patch("app.handler.app_rooms._client_ids",side_effect=lambda deadline:tuple(self.stack)))
        self.titles=self.enterContext(patch("app.handler.app_rooms._window_title",side_effect=lambda xid,deadline:self.by_xid(xid).focus.title))

    def test_stale_closed_pin_pure_lookup_failure_recovers_into_readonly_auto_search(self):
        self.closed_inventory_fixture()
        fid=self.records["Alpha"]["id"]
        with patch.object(self.service,"_favorite_existing_target",side_effect=RoomTargetError("room_lookup_unavailable")):
            ready=self.action("Alpha","favorite_prepare_auto")
        self.assertEqual(ready["state"],"favorite_ready")
        self.assertNotIn(fid,self.session.favorite_windows)
        self.assertNotIn(fid,self.service._shared_favorite_windows)
        self.assertGreaterEqual(self.ids.call_count,4)
        self.begin.assert_called_once()
        self.native.assert_not_called()
        self.assertEqual(self.dispatched,0)
        selected=self.action("Alpha","favorite_select_auto",ready["confirmation_id"])
        self.assert_readonly(selected)
        self.assertEqual(self.dispatched,1)
        self.no_message()

    def test_stale_closed_pin_positive_not_found_requires_raw_inventory_and_preserves_readonly(self):
        self.closed_inventory_fixture()
        ready=self.action("Alpha","favorite_prepare_auto")
        self.assertEqual(ready["state"],"favorite_ready")
        self.assertGreaterEqual(self.ids.call_count,4)
        self.assertEqual(self.dispatched,0)
        self.native.assert_not_called()

    def test_unpinned_preflight_error_does_not_broaden_retry_scope(self):
        self.fixture()
        with (patch.object(self.service,"_favorite_existing_target",side_effect=RoomTargetError("room_lookup_unavailable")),
              patch.object(self.service,"_favorite_closed_inventory") as proof):
            blocked=self.action("Alpha","favorite_prepare_auto")
        self.assertEqual(blocked["state"],"favorite_blocked")
        proof.assert_not_called()
        self.begin.assert_not_called()
        self.native.assert_not_called()
        self.no_message()

    def test_stale_pin_inventory_present_or_incomplete_never_searches(self):
        for case in ("old_xid_reused","title_present","partial","changed","read_error","ambiguous"):
            with self.subTest(case=case):
                # Rebuild the isolated state because each blocked attempt
                # deliberately preserves the previous historical pin.
                if case=="old_xid_reused":
                    self.closed_inventory_fixture()
                self.ids.reset_mock();self.titles.reset_mock()
                self.stack=[12,100]
                self.ids.side_effect=lambda deadline:tuple(self.stack)
                self.titles.side_effect=lambda xid,deadline:self.by_xid(xid).focus.title
                if case=="old_xid_reused":
                    self.stack.insert(0,11)
                    self.titles.side_effect=lambda xid,deadline:"Unrelated" if xid==11 else self.by_xid(xid).focus.title
                elif case=="title_present":
                    self.titles.side_effect=lambda xid,deadline:"Alpha" if xid==12 else self.by_xid(xid).focus.title
                elif case=="partial":
                    self.ids.side_effect=lambda deadline:(100,)
                elif case=="changed":
                    self.ids.side_effect=[(12,100),(100,)]
                elif case=="read_error":
                    self.titles.side_effect=RoomTargetError("room_lookup_unavailable")
                error="room_ambiguous" if case=="ambiguous" else "room_lookup_unavailable"
                with patch.object(self.service,"_favorite_existing_target",side_effect=RoomTargetError(error)):
                    result=self.action("Alpha","favorite_prepare_auto")
                self.assertEqual(result["state"],"favorite_blocked")
                self.assertNotIn("room_id",result)
                self.assertIn(self.records["Alpha"]["id"],self.session.favorite_windows)
                if case=="ambiguous":self.ids.assert_not_called()
                self.begin.assert_not_called()
                self.native.assert_not_called()
                self.assertEqual(self.dispatched,0)
        self.no_message()

    def test_split_auto_mode_nonce_cleanup_and_replay(self):
        self.fixture()
        selected=self.split_open()
        self.clear.assert_not_called()
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            self.action("Alpha","favorite_cleanup_write",selected["room_id"])
        self.clear.assert_not_called()
        result=self.action("Alpha","favorite_cleanup_auto",selected["room_id"])
        self.assertEqual(result["state"],"favorite_cleaned")
        self.assertFalse(self.service.favorite_search_active(include_owned=True))
        self.clear.assert_called_once()
        self.assert_readonly(selected)
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            self.action("Alpha","favorite_cleanup_auto",selected["room_id"])
        self.assertEqual(self.dispatched,1)
        self.no_message()

    def test_split_cleanup_revalidates_resized_same_readonly_room_without_composer(self):
        self.fixture()
        selected=self.split_open()
        prior=self.rooms["Alpha"]
        moved=(prior.rect[0],prior.rect[1],prior.rect[2]+8,prior.rect[3]+34)
        self.rooms["Alpha"]=replace(prior,rect=moved,native=replace(prior.native,rect=moved))
        # Missing native editor value should not block leaving this exact
        # READ-ONLY source; cleanup touches only the original main query.
        self.service._empty_foreground.side_effect=AssertionError("no composer probe during exact read-only cleanup")
        result=self.action("Alpha","favorite_cleanup_auto",selected["room_id"])
        self.assertEqual(result["state"],"favorite_cleaned")
        self.clear.assert_called_once_with(self.active,self.current.hybrid,self.receipt)
        self.assertEqual(self.foreground,prior.focus.window)
        self.assert_readonly(selected)
        self.assertEqual(self.dispatched,1)
        self.no_message()

    def test_split_cleanup_vetoes_changed_instance_or_foreground_or_pending_draft(self):
        for scenario in ("hwnd","pid","foreground","draft"):
            with self.subTest(scenario=scenario):
                # Use a fresh instance per scenario: a recent room opening
                # receipt cannot be replayed after an ambiguous transition.
                case=type(self)(self._testMethodName)
                try:
                    case.setUp()
                    case.fixture()
                    selected=case.split_open()
                    prior=case.rooms["Alpha"]
                    if scenario=="hwnd":
                        case.rooms["Alpha"]=replace(prior,native=replace(prior.native,hwnd=555))
                    elif scenario=="pid":
                        case.rooms["Alpha"]=replace(prior,native=replace(prior.native,process_start="9999"))
                    elif scenario=="foreground":
                        case.foreground=case.rooms["Beta"].focus.window
                    else:
                        case.service._session("other").draft_pending=True
                    with case.assertRaises(NamedChatError):
                        case.action("Alpha","favorite_cleanup_auto",selected["room_id"])
                    case.clear.assert_not_called()
                    case.no_message()
                finally:
                    case.doCleanups()

    def test_native_display_evidence_allows_auto_readonly_open_and_cleanup(self):
        self.fixture()
        self.current._finish_open.side_effect=lambda *a,**kw:{"state":"opened_render_unconfirmed",
            "native_display_verified":True,"room_kind":"unknown","room_kind_source":"metadata_missing"}
        selected=self.split_open()
        self.assertTrue(self.current._finish_open.call_args.kwargs["allow_native_display"])
        self.assert_readonly(selected)
        self.assertEqual(self.action("Alpha","favorite_cleanup_auto",selected["room_id"])["state"],"favorite_cleaned")
        self.clear.assert_called_once()
        self.no_message()

    def test_split_auto_wrong_candidate_mode_and_uncertain_dispatch_no_owned_query(self):
        self.fixture()
        initial=self.action("Alpha","favorite_open")
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            self.action("Alpha","favorite_select_auto",initial["confirmation_id"])
        self.action("Alpha","favorite_cancel",initial["confirmation_id"])
        ready=self.action("Alpha","favorite_prepare_auto")
        self.current.hybrid.select_open.side_effect=SearchBlocked("favorite_search_open_first_click_unconfirmed")
        result=self.action("Alpha","favorite_select_auto",ready["confirmation_id"])
        self.assertEqual(result["state"],"favorite_partial")
        self.assertIsNone(self.session.owned_query)
        self.assertNotIn("can_cancel",result)
        self.no_message()

    def test_explicit_refresh_abandons_same_session_existing_candidate_only(self):
        self.fixture(existing_room=True)
        candidate=self.action("Alpha","favorite_prepare_auto")
        self.assertEqual(candidate["state"],"favorite_existing_candidate")
        with self.assertRaisesRegex(NamedChatError,"app_favorite_search_pending"):
            self.service.list("other",self.auth,principal="device",refresh=True,refresh_guard=self.guard)
        result=self.service.list("owner",self.auth,principal="device",refresh=True,refresh_guard=self.guard)
        self.assertEqual(result["list_state"],"read")
        self.clear.assert_not_called()
        self.assertIsNone(self.session.favorite_search)
        self.no_message()

    def test_explicit_refresh_abandons_pending_owned_search_and_never_opens_row(self):
        self.fixture()
        ready=self.action("Alpha","favorite_prepare_auto")
        self.assertEqual(ready["state"],"favorite_ready")
        result=self.service.list("owner",self.auth,principal="device",refresh=True,refresh_guard=self.guard)
        self.assertEqual(result["list_state"],"read")
        self.clear.assert_called_once_with(self.active,self.current.hybrid,self.receipt)
        self.assertIsNone(self.session.favorite_search)
        self.assertIsNone(self.session.owned_query)
        self.assertEqual(self.dispatched,0)
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            self.action("Alpha","favorite_select_auto",ready["confirmation_id"])
        self.no_message()

    def test_split_write_select_is_readonly_and_cleanup_produces_new_write_token(self):
        self.fixture()
        first=self.split_open()
        self.action("Alpha","favorite_cleanup_auto",first["room_id"])
        candidate=self.begin_link()
        self.assertEqual(candidate["state"],"favorite_write_candidate")
        selected=self.action("Alpha","favorite_select_write",candidate["confirmation_id"])
        self.assertEqual((selected["state"],selected["cleanup_write"],selected["verification"]),
                         ("favorite_reactivated",True,"visible_only"))
        self.assert_readonly(selected)
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            self.action("Alpha","favorite_cleanup_auto",selected["room_id"])
        written=self.action("Alpha","favorite_cleanup_write",selected["room_id"])
        self.assertEqual((written["state"],written["write_evidence"],written["bound_kind"],written["verification"]),
                         ("favorite_reactivated","exact_search_row","unknown","visible_only"))
        self.assertNotEqual(written["room_id"],selected["room_id"])
        self.assertNotIn("room_access",written)
        self.assertEqual(self.service.guard_room("owner",written["room_id"],self.auth),self.original.focus)
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            self.action("Alpha","favorite_cleanup_write",selected["room_id"])
        self.assertEqual(self.dispatched,2)
        self.no_message()

    def test_split_write_cleanup_unconfirmed_no_write_pin(self):
        self.fixture()
        first=self.split_open()
        self.action("Alpha","favorite_cleanup_auto",first["room_id"])
        candidate=self.begin_link()
        selected=self.action("Alpha","favorite_select_write",candidate["confirmation_id"])
        self.assert_readonly(selected)
        self.clear.side_effect=SearchBlocked("favorite_search_clear_unconfirmed")
        with self.assertRaisesRegex(SearchBlocked,"favorite_search_clear_unconfirmed"):
            self.action("Alpha","favorite_cleanup_write",selected["room_id"])
        self.assertIsNone(self.session.owned_query)
        self.assertFalse(self.session.favorite_windows[self.records["Alpha"]["id"]].search_row)
        self.assertEqual(self.service.room_access("owner",selected["room_id"]),"read_only")
        self.no_message()

    def test_split_write_cleanup_conflicting_header_no_write_pin(self):
        self.fixture()
        first=self.split_open()
        self.action("Alpha","favorite_cleanup_auto",first["room_id"])
        candidate=self.begin_link()
        selected=self.action("Alpha","favorite_select_write",candidate["confirmation_id"])
        self.current._finish_open.side_effect=lambda *a,**kw:{"state":"opened","room_kind":"group","room_kind_source":"uia_type"}
        with self.assertRaisesRegex(NamedChatError,"app_favorite_rebind_unverified"):
            self.action("Alpha","favorite_cleanup_write",selected["room_id"])
        self.assertFalse(self.session.favorite_windows[self.records["Alpha"]["id"]].search_row)
        self.no_message()

    def test_visible_single_auto_open_one_request_read_only_hidden_duplicates_not_excluded(self):
        self.fixture()
        result=self.auto()
        self.assertEqual((result["state"],result["verification"],result["room_kind"]),("opened","visible_only","unknown"))
        self.assertNotIn("confirmation_id",result)
        self.assertEqual(result["recent"]["list_state"],"read")
        self.assert_readonly(result)
        self.assertEqual(self.dispatched,1)
        self.assertIsNone(self.session.favorite_search)
        self.assertFalse(self.service.favorite_search_active())
        self.assertFalse(self.service._shared_favorite_windows[self.records["Alpha"]["id"]].search_row)
        self.begin.assert_called_once();self.clear.assert_called_once()
        self.no_message()

    def test_complete_auto_open_typed_header_does_not_silently_bind_or_update_unknown(self):
        self.fixture(visibility="complete")
        self.current._finish_open.side_effect=lambda *a,**kw:{"state":"opened","room_kind":"group","room_kind_source":"uia_type"}
        result=self.auto()
        self.assertEqual((result["state"],result["verification"],result["room_kind"]),("opened","complete","group"))
        self.assertEqual(self.records["Alpha"]["kind"],"unknown")
        self.assert_readonly(result)
        self.assertEqual(self.dispatched,1)
        direct=self.auto(owner="other")
        self.assertEqual(direct["state"],"favorite_reactivated")
        self.assert_readonly(direct,owner="other")
        self.assertEqual(self.dispatched,1)  # direct reuse, not a second search
        self.no_message()

    def test_auto_for_known_kind_matching_positive_is_still_read_only(self):
        self.fixture(known="group")
        self.current._finish_open.side_effect=lambda *a,**kw:{"state":"opened","room_kind":"group","room_kind_source":"uia_type"}
        self.assert_readonly(self.auto())
        self.assertEqual(self.records["Alpha"]["kind"],"group")
        self.no_message()

    def test_auto_known_kind_conflict_or_incomplete_header_no_room_token(self):
        for kind,source,known in (("one_to_one","uia_type","group"),("unknown","conflict","unknown"),
                                  ("unknown",None,"unknown")):
            with self.subTest(kind=kind,source=source,known=known):
                # Each previous attempt did not publish a pin. The mock
                # native room is removed only in this isolated fixture.
                if hasattr(self,"original"):
                    self.rooms["Alpha"]=self.original
                    if self.original.focus.window not in self.stack:self.stack.append(self.original.focus.window)
                    self.foreground=100
                self.fixture(known=known)
                self.current._finish_open.side_effect=lambda *a,**kw:{"state":"opened","room_kind":kind,"room_kind_source":source}
                result=self.auto()
                self.assertEqual((result["state"],result["reason"]),("favorite_partial","app_favorite_rebind_unverified"))
                self.assertNotIn("room_id",result)
                self.assertIsNone(self.session.active)
                self.assertNotIn(self.records["Alpha"]["id"],self.service._shared_favorite_windows)
        self.no_message()

    def test_auto_multiple_exact_unknown_or_missing_proof_never_dispatches(self):
        self.fixture()
        shape=self.receipt.candidate
        for entries in (((shape,"exact"),((70,155,300,55,50007),"exact")),
                        ((shape,"exact"),((70,155,300,55,50007),"unknown")),
                        ((shape,"different"),)):
            with self.subTest(entries=entries):
                self.begin.return_value=replace(self.receipt,entries=entries)
                result=self.auto()
                self.assertEqual(result["state"],"favorite_blocked")
                self.assertNotIn("room_id",result)
                self.assertTrue(result["can_cancel"])
                self.assertEqual(self.action("Alpha","favorite_cancel",result["confirmation_id"])["state"],"favorite_cancelled")
        self.current.hybrid.select_open.assert_not_called()
        self.no_message()

    def test_auto_stale_raw_or_geometry_recheck_no_retry(self):
        self.fixture()
        self.verify.side_effect=SearchBlocked("favorite_search_results_changed")
        result=self.auto()
        self.assertEqual((result["state"],result["stage"]),("favorite_blocked","search_recheck"))
        self.assertNotIn("room_id",result)
        self.current.hybrid.select_open.assert_not_called()
        self.begin.assert_called_once()
        self.assertTrue(result["can_cancel"])
        self.assertIsNone(self.session.favorite_search[3].candidate)
        self.no_message()

    def test_auto_prepointer_failure_offers_only_owned_cancel_never_second_open(self):
        self.fixture()
        self.current.hybrid.select_open.side_effect=SearchBlocked("favorite_search_open_cursor_position_unverified")
        result=self.auto()
        self.assertEqual((result["state"],result["stage"]),("favorite_blocked","open"))
        self.assertTrue(result["can_cancel"])
        self.assertNotIn("room_id",result)
        nonce=result["confirmation_id"]
        self.assertIsNone(self.session.favorite_search[3].candidate)
        self.assertEqual(self.action("Alpha","favorite_confirm_visible",nonce)["state"],"favorite_blocked")
        self.clear.assert_not_called()
        self.assertEqual(self.action("Alpha","favorite_cancel",nonce)["state"],"favorite_cancelled")
        self.clear.assert_called_once()
        self.current.hybrid.select_open.assert_called_once()
        self.no_message()

    def test_auto_uncertain_native_dispatch_never_retries(self):
        self.fixture()
        self.current.hybrid.select_open.side_effect=SearchBlocked("favorite_search_open_first_click_unconfirmed")
        result=self.auto()
        self.assertEqual((result["state"],result["stage"]),("favorite_partial","open"))
        self.assertNotIn("room_id",result)
        self.begin.assert_called_once()
        self.current.hybrid.select_open.assert_called_once()
        self.clear.assert_not_called()
        self.assertIsNone(self.session.owned_query)
        self.no_message()

    def render_failure_fixture(self):
        from app.handler.closed_room_target import Shell
        self.fixture()
        shell=Shell(self.main.focus.window,self.main.focus.pid,self.main.focus.process_start,
                    self.main.focus.title,*self.main.rect[2:])
        self.receipt=replace(self.receipt,shell=shell,identity=(self.main.native.hwnd,self.main.native.pid),
                             native=self.main.native,geometry=self.main.rect)
        self.active.shell=shell;self.begin.return_value=self.receipt
        self.current._finish_open.side_effect=lambda focus,auth,**kw:{"state":"opened_render_unconfirmed","room_kind":"unknown"}
        self.current.verified_open_focus.side_effect=lambda:self.rooms["Alpha"].focus

    def explicit_write_render_failure_fixture(self):
        from app.handler.closed_room_target import Shell
        self.fixture()
        first=self.split_open()
        self.action("Alpha","favorite_cleanup_auto",first["room_id"])
        self.clear.reset_mock()
        shell=Shell(self.main.focus.window,self.main.focus.pid,self.main.focus.process_start,
                    self.main.focus.title,*self.main.rect[2:])
        self.receipt=replace(self.receipt,shell=shell,identity=(self.main.native.hwnd,self.main.native.pid),
                             native=self.main.native,geometry=self.main.rect)
        self.active.shell=shell
        self.begin.return_value=self.receipt
        self.current.verified_open_focus.side_effect=lambda:self.rooms["Alpha"].focus
        return self.begin_link()

    def test_write_render_only_failure_keeps_exact_query_no_room_or_write_token(self):
        candidate=self.explicit_write_render_failure_fixture()
        prior=self.rooms["Alpha"]
        def render_failure(*a,**kw):
            geom=(prior.rect[0],prior.rect[1],prior.rect[2]+8,prior.rect[3]+34)
            self.rooms["Alpha"]=replace(prior,rect=geom,native=replace(prior.native,rect=geom))
            return {"state":"opened_render_unconfirmed","room_kind":"unknown"}
        self.current._finish_open.side_effect=render_failure
        result=self.action("Alpha","favorite_select_write",candidate["confirmation_id"])
        self.assertEqual((result["state"],result["stage"],result["cleanup_pending"]),("favorite_partial","open",True))
        self.assertNotIn("room_id",result)
        self.assertIsNone(self.session.active)
        self.assertIsNone(self.session.owned_query.room_id)
        self.assertIsNone(self.session.owned_query.write_kind)
        self.assertIsNone(self.session.owned_query.search.candidate)
        self.assertTrue(self.session.favorite_windows[self.records["Alpha"]["id"]].read_only)
        self.assertFalse(self.session.favorite_windows[self.records["Alpha"]["id"]].search_row)
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            self.action("Alpha","favorite_select_write",candidate["confirmation_id"])
        self.clear.assert_not_called()
        # Never clear as a GET or on behalf of another registered viewer.
        self.service.list("owner",self.auth,principal="device")
        self.service.list("other",self.auth,principal="device",refresh=True,refresh_guard=self.guard)
        self.clear.assert_not_called()
        self.service.list("owner",self.auth,principal="device",refresh=True,refresh_guard=self.guard)
        self.clear.assert_called_once()
        self.assertIsNone(self.session.owned_query)
        self.assertEqual(self.dispatched,2)
        self.no_message()

    def test_write_render_only_failure_never_recovers_replaced_native_incarnation(self):
        candidate=self.explicit_write_render_failure_fixture()
        prior=self.rooms["Alpha"]
        def render_failure(*a,**kw):
            self.rooms["Alpha"]=replace(prior,native=replace(prior.native,hwnd=98765))
            return {"state":"opened_render_unconfirmed","room_kind":"unknown"}
        self.current._finish_open.side_effect=render_failure
        result=self.action("Alpha","favorite_select_write",candidate["confirmation_id"])
        self.assertEqual(result["state"],"favorite_partial")
        self.assertNotIn("cleanup_pending",result)
        self.assertNotIn("room_id",result)
        self.assertIsNone(self.session.owned_query)
        self.clear.assert_not_called()
        self.no_message()

    def test_auto_render_only_failure_retains_query_for_one_explicit_refresh(self):
        self.render_failure_fixture()
        ready=self.action("Alpha","favorite_prepare_auto")
        result=self.action("Alpha","favorite_select_auto",ready["confirmation_id"])
        self.assertEqual((result["state"],result["stage"]),("favorite_partial","open"))
        self.assertTrue(result["cleanup_pending"]);self.assertNotIn("room_id",result)
        self.assertFalse(self.session.favorite_windows);self.assertIsNone(self.session.active)
        owned=self.session.owned_query;self.assertIsNotNone(owned)
        self.assertIsNone(owned.room_id);self.assertIsNone(owned.write_kind);self.assertIsNone(owned.search.candidate)
        self.assertEqual(owned.search.query,self.receipt.query)
        self.clear.assert_not_called()
        # Read-only GET never clears the query. Only explicitly requested
        # same-session refresh consumes the proof and verifies the exact Edit.
        self.service.list("owner",self.auth,principal="device")
        self.clear.assert_not_called();self.assertEqual(self.session.owned_query,owned)
        # A different registered viewer's refresh cannot consume or clear
        # somebody else's proof, even though Favorites are shared.
        self.service.list("other",self.auth,principal="device",refresh=True,refresh_guard=self.guard)
        self.clear.assert_not_called();self.assertEqual(self.session.owned_query,owned)
        self.service.list("owner",self.auth,principal="device",refresh=True,refresh_guard=self.guard)
        self.clear.assert_called_once();self.assertIs(self.clear.call_args.args[2],owned.search)
        self.assertIsNone(self.session.owned_query)
        self.assertEqual(self.dispatched,1);self.current.hybrid.select_open.assert_called_once()
        self.no_message()

    def test_auto_render_only_failure_does_not_retain_changed_main_or_read_uncertainty(self):
        for case in ("main_hwnd","main_geometry","foreign","no_open_proof","wrong_result"):
            with self.subTest(case=case):
                # An independent test instance avoids redispatching the
                # previous opaque receipt or changing another room's proof.
                other=FavoriteAutoWriteTests(methodName="runTest");other.setUp()
                try:
                    other.render_failure_fixture()
                    def finish(focus,auth,**kw):
                        if case=="main_hwnd":other.main=replace(other.main,native=replace(other.main.native,hwnd=8888))
                        elif case=="main_geometry":other.main=replace(other.main,rect=(441,80,400,640))
                        elif case=="foreign":other.foreground=12
                        elif case=="no_open_proof":other.current.verified_open_focus.side_effect=None;other.current.verified_open_focus.return_value=None
                        return {"state":"opened_render_unconfirmed" if case!="wrong_result" else "opening_uncertain","room_kind":"unknown"}
                    other.current._finish_open.side_effect=finish
                    ready=other.action("Alpha","favorite_prepare_auto")
                    result=other.action("Alpha","favorite_select_auto",ready["confirmation_id"])
                    self.assertEqual(result["state"],"favorite_partial")
                    self.assertNotIn("cleanup_pending",result);self.assertNotIn("room_id",result)
                    self.assertIsNone(other.session.owned_query)
                    other.clear.assert_not_called();other.no_message()
                finally:other.doCleanups()

    def test_auto_render_failed_query_changed_on_refresh_is_not_retried(self):
        self.render_failure_fixture()
        ready=self.action("Alpha","favorite_prepare_auto")
        result=self.action("Alpha","favorite_select_auto",ready["confirmation_id"])
        self.assertTrue(result["cleanup_pending"])
        # Existing clear_search refuses a changed value/root; the proof is
        # consumed before the attempt and cannot be replayed.
        self.clear.side_effect=SearchBlocked("favorite_search_query_changed")
        result=self.service.list("owner",self.auth,principal="device",refresh=True,refresh_guard=self.guard)
        self.assertEqual(result["list_state"],"unverified")
        self.assertIsNone(self.session.owned_query)
        self.service.list("owner",self.auth,principal="device",refresh=True,refresh_guard=self.guard)
        self.clear.assert_called_once();self.assertEqual(self.dispatched,1);self.no_message()

    def test_auto_cleanup_partial_readonly_has_verification_no_recent_or_write(self):
        self.fixture()
        self.service._empty_foreground.side_effect=[None,DesktopError("fixture composer")]
        result=self.auto()
        self.assertEqual((result["state"],result["stage"],result["verification"]),
                         ("favorite_opened_read_only","clear_search","visible_only"))
        self.assertNotIn("recent",result)
        self.assert_readonly(result)
        self.assertEqual(self.dispatched,1)
        self.no_message()

    def test_auto_existing_unlinked_requires_existing_confirmation_not_title_only(self):
        self.fixture(existing_room=True)
        result=self.auto()
        self.assertEqual(result["state"],"favorite_existing_candidate")
        self.assertNotIn("room_id",result)
        self.begin.assert_not_called()
        self.native.assert_not_called()
        self.no_message()

    def test_explicit_fresh_search_link_same_incarnation_then_shared_fresh_write(self):
        self.fixture()
        first=self.auto()
        self.assert_readonly(first)
        initial=self.dispatched
        candidate=self.begin_link()
        self.assertEqual((candidate["state"],candidate["verification"]),("favorite_write_candidate","visible_only"))
        self.assertEqual(candidate["label"],self.receipt.label)
        self.assertEqual(self.dispatched,initial)
        nonce=candidate["confirmation_id"]
        refused=self.action("Alpha","favorite_confirm_visible",nonce)
        self.assertEqual(refused["state"],"favorite_blocked")
        self.assertEqual(self.dispatched,initial)
        written=self.confirm_link(nonce)
        self.assertEqual((written["state"],written["verification"],written["write_evidence"],written["bound_kind"],written["room_kind"]),
                         ("opened","visible_only","exact_search_row","unknown","unknown"))
        self.assertNotIn("room_access",written)
        self.assertEqual(self.dispatched,initial+1)
        self.assertEqual(self.service.guard_room("owner",written["room_id"],self.auth),self.original.focus)
        self.assertTrue(self.service._shared_favorite_windows[self.records["Alpha"]["id"]].search_row)
        self.assertFalse(self.service._shared_favorite_windows[self.records["Alpha"]["id"]].recent_row)
        self.assertIsNone(self.session.favorite_search)
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            self.confirm_link(nonce)
        reopened=self.auto(owner="other")
        self.assertEqual((reopened["state"],reopened["write_evidence"]),("favorite_reactivated","exact_search_row"))
        self.assertNotIn("room_access",reopened)
        self.assertNotEqual(reopened["room_id"],written["room_id"])
        self.assertEqual(self.service.guard_room("other",reopened["room_id"],self.auth),self.original.focus)
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            self.service.guard_room("owner",written["room_id"],self.auth)
        self.assertEqual(self.dispatched,initial+1)
        self.no_message()

    def test_write_link_requires_current_readonly_room_no_title_only_binding(self):
        self.fixture(existing_room=True)
        result=self.begin_link()
        self.assertEqual(result["state"],"favorite_blocked")
        self.begin.assert_not_called()
        self.native.assert_not_called()
        self.no_message()

    def test_write_link_bare_title_member_count_and_known_duplicate_block(self):
        self.fixture()
        self.assert_readonly(self.auto())
        for label,entries in (("Alpha",self.receipt.entries),("Alpha, 2명",self.receipt.entries),
                              ("Alpha, preview",((self.receipt.candidate,"exact"),((70,155,300,55,50007),"exact")))):
            with self.subTest(label=label):
                self.begin.return_value=replace(self.receipt,label=label,entries=entries)
                result=self.begin_link()
                self.assertEqual(result["state"],"favorite_blocked")
                self.assertTrue(result["can_cancel"])
                self.action("Alpha","favorite_cancel",result["confirmation_id"])
                self.assert_readonly(self.auto())  # exact existing direct, no search
        self.assertEqual(self.dispatched,1)
        self.assertFalse(self.service._shared_favorite_windows[self.records["Alpha"]["id"]].search_row)
        self.no_message()

    def test_write_link_requires_known_current_kind_if_saved_kind_known(self):
        self.fixture(known="group")
        self.assert_readonly(self.auto())
        candidate=self.begin_link()
        result=self.confirm_link(candidate["confirmation_id"])
        self.assertEqual((result["state"],result["reason"]),("favorite_partial","app_favorite_rebind_unverified"))
        self.assertNotIn("room_id",result)
        self.assertFalse(self.service._shared_favorite_windows[self.records["Alpha"]["id"]].search_row)
        self.no_message()

    def test_write_link_expiry_wrong_nonce_wrong_session_and_changed_native_incarnation(self):
        self.fixture()
        self.assert_readonly(self.auto())
        candidate=self.begin_link()
        nonce=candidate["confirmation_id"]
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            self.confirm_link("incorrect")
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            self.confirm_link(nonce,owner="other")
        # Same title, different native HWND: old pin must not authorize
        # selecting or granting a writable association now.
        self.rooms["Alpha"]=replace(self.original,native=replace(self.original.native,hwnd=55555))
        result=self.confirm_link(nonce)
        self.assertEqual(result["reason"],"app_favorite_rebind_unverified")
        self.assertNotIn("room_id",result)
        self.assertEqual(self.dispatched,1)
        self.no_message()

    def test_write_link_expired_receipt_does_not_dispatch(self):
        self.fixture()
        self.assert_readonly(self.auto())
        candidate=self.begin_link()
        expiry=self.session.favorite_search[-1]
        self.service.clock=lambda:expiry+1
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            self.confirm_link(candidate["confirmation_id"])
        self.assertEqual(self.dispatched,1)
        self.no_message()

    def test_write_link_newly_observed_type_conflict_vetoes_previous_exact_header(self):
        self.fixture()
        self.current._finish_open.side_effect=lambda *a,**kw:{"state":"opened","room_kind":"group","room_kind_source":"uia_type"}
        self.assert_readonly(self.auto())
        self.assertEqual(self.records["Alpha"]["kind"],"unknown")
        candidate=self.begin_link()
        self.current._finish_open.side_effect=lambda *a,**kw:{"state":"opened","room_kind":"one_to_one","room_kind_source":"uia_type"}
        result=self.confirm_link(candidate["confirmation_id"])
        self.assertEqual(result["reason"],"app_favorite_rebind_unverified")
        self.assertNotIn("room_id",result)
        self.assertEqual(self.records["Alpha"]["kind"],"unknown")
        self.no_message()

    def test_write_link_cleanup_failure_degrades_readonly_no_write_pin(self):
        self.fixture()
        self.assert_readonly(self.auto())
        candidate=self.begin_link()
        self.service._empty_foreground.side_effect=DesktopError("fixture composer")
        result=self.confirm_link(candidate["confirmation_id"])
        self.assertEqual((result["state"],result["verification"]),("favorite_opened_read_only","visible_only"))
        self.assert_readonly(result)
        self.assertFalse(self.service._shared_favorite_windows[self.records["Alpha"]["id"]].search_row)
        self.no_message()
