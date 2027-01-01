"""Actual AppRooms entry-point tests with synthetic independent Wine boundaries.

No message text is submitted to the composer, native input, or send.
"""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock

from app.handler.named_chat import NamedChatError
from tests.handler.test_app_rooms import frame
from tests.handler import test_app_favorite_existing as existing


class FavoriteRecentWriteTests(TestCase):
    # Reuse the established simulated Wine window/stack/guard boundaries,
    # without collecting the prior suite's test cases a second time.
    setUp=existing.ExistingFavoriteTests.setUp
    target=staticmethod(existing.ExistingFavoriteTests.target)
    by_xid=existing.ExistingFavoriteTests.by_xid
    measure=existing.ExistingFavoriteTests.measure
    control=existing.ExistingFavoriteTests.control
    action=existing.ExistingFavoriteTests.action
    pin=existing.ExistingFavoriteTests.pin

    def recent_fixture(self, labels=("Alpha, exact preview, now","Beta, second preview, now")):
        self.records["Alpha"]["kind"]="unknown"
        self.recent_frame=frame(labels)
        self.main_active=Mock(shell="synthetic-shell",identity=(self.main.native.hwnd,self.main.native.pid),
                              geometry=self.main.rect)
        self.main_active.snapshot_names.side_effect=lambda *a,**kw:self.recent_frame
        self.main_active.existing_result.side_effect=lambda name,observed,**kw:observed[0].copy()
        def main(auth,*,activate=False):
            if activate:
                self.foreground=self.main.focus.window
                self.stack.remove(self.foreground);self.stack.append(self.foreground)
            return self.main_active
        self.service._main=Mock(side_effect=main)
        def select(shell,data,row,name,*,authorize,selection_guard):
            selection_guard()
            room=self.rooms[name]
            self.foreground=room.focus.window
            self.stack.remove(self.foreground);self.stack.append(self.foreground)
            return room.focus
        self.current.hybrid.select_open.side_effect=select
        self.current._finish_open.side_effect=lambda *a,**kw:{"state":"opened","room_kind":"unknown","room_kind_source":"metadata_missing"}
        rows=self.service.list("owner",self.auth,principal="device")["rooms"]
        return {r["name"]:r["id"] for r in rows}

    def link(self,ticket,*,name="Alpha",owner="owner",principal="device"):
        return self.service.action(owner,"favorite_open_recent",ticket,self.auth,principal=principal,
              favorite_id=self.records[name]["id"],refresh_guard=self.guard)

    def open_recent(self,ticket,owner="owner"):
        return self.service.action(owner,"open",ticket,self.auth,principal="device",refresh_guard=self.guard)

    def assert_no_message_work(self):
        self.current.draft.assert_not_called()
        self.current.send.assert_not_called()
        self.current.hybrid._snapshot_native_composer.assert_not_called()

    def test_exact_explicit_recent_selection_missing_kind_fresh_cross_session_write_token(self):
        tickets=self.recent_fixture()
        fid=self.records["Alpha"]["id"]
        # Even a previously verified visible/read-only pin must NOT be
        # promoted just because current metadata is missing.
        self.pin("Alpha","unknown",True)
        old_select=self.current.hybrid.select_open.side_effect
        def guarded_select(*a,**kw):
            self.assertTrue(self.service.favorite_search_active())
            return old_select(*a,**kw)
        self.current.hybrid.select_open.side_effect=guarded_select
        result=self.link(tickets["Alpha"])
        self.assertFalse(self.service.favorite_search_active())
        self.assertEqual((result["state"],result["favorite_id"],result["write_evidence"],result["room_kind"],result["bound_kind"]),
                         ("opened",fid,"exact_recent_row","unknown","unknown"))
        self.assertNotIn("room_access",result)
        self.assertEqual(self.service.guard_room("owner",result["room_id"],self.auth),self.rooms["Alpha"].focus)
        self.assertEqual(self.registry.list_favorites("device")[0]["kind"],"unknown")
        self.assertTrue(self.session.favorite_windows[fid].recent_row)
        self.assertTrue(self.service._shared_favorite_windows[fid].read_only)
        self.assertTrue(self.service._shared_favorite_windows[fid].recent_row)
        # A different registered viewer obtains same native identity proof,
        # NOT the original token, only after fresh native verification.
        self.foreground=self.rooms["Beta"].focus.window
        self.stack.remove(self.foreground);self.stack.append(self.foreground)
        self.events.clear()
        reused=self.action("Alpha",owner="other")
        self.assertEqual((reused["state"],reused["write_evidence"],reused["bound_kind"],reused["room_kind"]),
                         ("favorite_reactivated","exact_recent_row","unknown","unknown"))
        self.assertNotIn("room_access",reused)
        self.assertNotIn("confirmation_id",reused)
        self.assertNotEqual(result["room_id"],reused["room_id"])
        self.assertEqual(self.events,[("activate","Alpha"),("raise","Alpha")])
        self.assertEqual(self.service.guard_room("other",reused["room_id"],self.auth),self.rooms["Alpha"].focus)
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            self.service.guard_room("owner",result["room_id"],self.auth)
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            self.service.guard_room("owner",reused["room_id"],self.auth)
        self.current.hybrid.select_open.assert_called_once()
        self.begin.assert_not_called();self.clear.assert_not_called()
        self.assert_no_message_work()

    def test_plain_recent_open_never_promotes_unlinked_readonly_pin(self):
        tickets=self.recent_fixture()
        self.pin("Alpha","unknown",True)
        result=self.open_recent(tickets["Alpha"])
        self.assertEqual(result["state"],"opened") # ordinary exact row policy unchanged
        self.assertNotIn("write_evidence",result)
        self.assertNotIn("favorite_id",result)
        self.assertTrue(self.service._shared_favorite_windows[self.records["Alpha"]["id"]].read_only)
        self.assertFalse(self.service._shared_favorite_windows[self.records["Alpha"]["id"]].recent_row)
        self.assertEqual(self.action("Alpha",owner="other")["room_access"],"read_only")
        self.assert_no_message_work()

    def test_existing_explicit_rebind_then_actual_recent_open_proves_association(self):
        tickets=self.recent_fixture()
        fid=self.records["Alpha"]["id"]
        reply=self.service.action("owner","rebind",tickets["Alpha"],self.auth,principal="device",favorite_id=fid)
        self.assertEqual(reply,{"state":"rebind","favorite_id":fid})
        self.current.hybrid.select_open.assert_not_called()
        result=self.open_recent(tickets["Alpha"])
        self.assertEqual(result["write_evidence"],"exact_recent_row")
        self.assertNotIn("room_access",result)
        self.assert_no_message_work()

    def test_bound_known_kind_requires_independent_first_type_and_vetoes_conflict(self):
        tickets=self.recent_fixture()
        self.records["Alpha"]["kind"]="group"
        with self.assertRaisesRegex(NamedChatError,"app_favorite_rebind_unverified"):
            self.link(tickets["Alpha"])
        self.assertIsNone(self.session.active)
        self.assertNotIn(self.records["Alpha"]["id"],self.service._shared_favorite_windows)
        tickets=self.recent_fixture()
        self.records["Alpha"]["kind"]="group"
        self.current._finish_open.side_effect=lambda *a,**kw:{"state":"opened","room_kind":"group","room_kind_source":"uia_member_count"}
        first=self.link(tickets["Alpha"])
        self.assertEqual(first["bound_kind"],"group")
        self.current._finish_open.side_effect=lambda *a,**kw:{"state":"opened","room_kind":"unknown","room_kind_source":"metadata_missing"}
        reused=self.action("Alpha",owner="other")
        self.assertEqual((reused["state"],reused["room_kind"],reused["bound_kind"]),("favorite_reactivated","unknown","group"))
        self.assertNotIn("room_access",reused)
        self.current._finish_open.side_effect=lambda *a,**kw:{"state":"opened","room_kind":"one_to_one","room_kind_source":"uia_type"}
        blocked=self.action("Alpha",owner="third")
        self.assertEqual((blocked["state"],blocked["reason"]),("favorite_blocked","app_favorite_rebind_unverified"))
        self.assertNotIn("room_id",blocked)
        self.assertNotIn(self.records["Alpha"]["id"],self.service._shared_favorite_windows)
        self.assert_no_message_work()

    def test_incomplete_or_conflicting_header_is_not_positive_missing_type(self):
        for receipt in ({"state":"opened","room_kind":"unknown"},
                        {"state":"opened","room_kind":"unknown","room_kind_source":"conflict"}):
            with self.subTest(receipt=receipt):
                tickets=self.recent_fixture()
                self.current._finish_open.side_effect=lambda *a,**kw:receipt
                with self.assertRaisesRegex(NamedChatError,"app_favorite_rebind_unverified"):
                    self.link(tickets["Alpha"])
                self.assertIsNone(self.session.active)
                self.assertNotIn(self.records["Alpha"]["id"],self.service._shared_favorite_windows)
        self.assert_no_message_work()

    def test_link_rejects_noncomposite_duplicate_wrong_record_and_borrowed_ticket(self):
        for labels in (("Alpha","Beta, preview"),("Alpha, 3명","Beta, preview"),
                       ("Alpha, preview","Alpha, second preview")):
            with self.subTest(labels=labels):
                tickets=self.recent_fixture(labels)
                with self.assertRaises(NamedChatError):
                    self.link(tickets["Alpha"])
        tickets=self.recent_fixture()
        with self.assertRaisesRegex(NamedChatError,"app_favorite_rebind_unverified"):
            self.link(tickets["Alpha"],name="Beta")
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            self.link(tickets["Alpha"],owner="another")
        self.current.hybrid.select_open.assert_not_called()
        self.assert_no_message_work()

    def test_new_link_does_not_publish_if_actual_native_root_cannot_be_proven(self):
        tickets=self.recent_fixture()
        self.service._favorite_existing_target=Mock(return_value=None)
        with self.assertRaisesRegex(NamedChatError,"app_favorite_rebind_unverified"):
            self.link(tickets["Alpha"])
        self.assertIsNone(self.session.active)
        self.assertNotIn(self.records["Alpha"]["id"],self.service._shared_favorite_windows)
        self.assert_no_message_work()

    def test_explicit_link_has_current_record_guard_before_dispatch(self):
        tickets=self.recent_fixture()
        def changed(*a,selection_guard,**kw):
            self.records["Alpha"]["created_at"]=99
            selection_guard()
            self.fail("changed favorite record must not dispatch")
        self.current.hybrid.select_open.side_effect=changed
        with self.assertRaisesRegex(NamedChatError,"app_favorite_rebind_unverified"):
            self.link(tickets["Alpha"])
        self.current._finish_open.assert_not_called()
        self.assertIsNone(self.session.active)
        self.assert_no_message_work()

    def test_strong_pin_does_not_follow_recreated_native_window(self):
        tickets=self.recent_fixture()
        self.link(tickets["Alpha"])
        self.rooms["Alpha"]=replace(self.rooms["Alpha"],native=replace(self.rooms["Alpha"].native,hwnd=7777))
        result=self.action("Alpha",owner="other")
        self.assertEqual(result["state"],"favorite_existing_candidate")
        self.assertNotIn("room_id",result)
        self.assertNotIn(self.records["Alpha"]["id"],self.service._shared_favorite_windows)
        self.assert_no_message_work()

    def blocked_prepare(self,code="favorite_search_write_uncertain",receipt=None):
        from app.uia.favorite_search import SearchBlocked
        self.service._favorite_target_for_auto_open=Mock(return_value=None)
        self.begin.side_effect=SearchBlocked(code,receipt)
        return self.action("Alpha",action="favorite_prepare_auto")

    def test_failed_query_write_retains_only_owner_exact_recent_for_explicit_click(self):
        tickets=self.recent_fixture(("Alpha, exact preview, now","Beta"))
        foreign=self.service.list("other",self.auth,principal="device")["rooms"][0]["id"]
        before=self.service._main.call_count
        result=self.blocked_prepare()
        self.assertEqual(result,{"state":"favorite_blocked","stage":"search",
            "reason":"app_favorite_search_unverified","favorite_id":self.records["Alpha"]["id"],
            "recent_revalidate":True})
        self.assertFalse(self.session.ready)
        self.assertIsNone(self.session.active)
        self.assertEqual(self.service._main.call_count,before)
        self.current.hybrid.select_open.assert_not_called()
        self.assertEqual(set(self.session.tickets),{tickets["Alpha"]})
        for owner,ticket in (("other",foreign),("other",tickets["Alpha"]),("owner",tickets["Beta"])):
            with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
                self.open_recent(ticket,owner)
        opened=self.open_recent(tickets["Alpha"])
        self.assertEqual(opened["state"],"opened")
        self.assertNotIn("favorite_id",opened)
        self.assertNotIn("write_evidence",opened)
        self.begin.assert_called_once()
        self.clear.assert_not_called()
        self.assert_no_message_work()

    def test_failed_query_then_changed_or_still_filtered_stale_click_never_selects(self):
        for changed in ("filtered","different_preview"):
            with self.subTest(changed=changed):
                tickets=self.recent_fixture()
                self.assertTrue(self.blocked_prepare()["recent_revalidate"])
                if changed=="filtered":
                    self.recent_frame["rows"][0][10]=1024
                else:
                    self.recent_frame=frame(("Alpha, updated preview, now","Beta, second preview, now"))
                with self.assertRaises(NamedChatError):
                    self.open_recent(tickets["Alpha"])
                self.assertIsNone(self.session.active)
                self.assertFalse(self.session.revalidate_recent)
        self.current.hybrid.select_open.assert_not_called()
        self.clear.assert_not_called()
        self.assert_no_message_work()

    def test_failed_prepare_without_safe_pre_open_receipt_keeps_controls_stale(self):
        from unittest.mock import sentinel
        for code,receipt in (("favorite_search_results_unverified",sentinel.receipt),
                             ("favorite_search_query_unverified",None)):
            with self.subTest(code=code):
                self.session.favorite_search=None
                self.recent_fixture()
                result=self.blocked_prepare(code,receipt)
                self.assertNotIn("recent_revalidate",result)
                self.assertFalse(self.session.revalidate_recent)
                self.assertFalse(self.session.ready)
                self.assertFalse(self.session.tickets)
        self.current.hybrid.select_open.assert_not_called()
        self.assert_no_message_work()

    def test_no_revalidation_marker_without_eligible_recent_labels(self):
        self.recent_fixture(("Alpha","Beta, 3명"))
        self.assertNotIn("recent_revalidate",self.blocked_prepare())
        self.assertFalse(self.session.revalidate_recent)
        self.assert_no_message_work()

    def test_direct_favorite_retains_composite_recent_rows_for_explicit_recheck_only(self):
        tickets=self.recent_fixture()
        self.link(tickets["Alpha"])
        self.pin("Beta")
        # B's known type still must match actual header metadata if using
        # legacy (non recent-row) pin; this test focuses on retained recent.
        self.current._finish_open.side_effect=lambda *a,**kw:{"state":"opened","room_kind":"group","room_kind_source":"uia_type"}
        before=self.service._main.call_count
        reopened=self.action("Beta")
        self.assertTrue(reopened["recent_revalidate"])
        self.assertFalse(self.session.ready)
        self.assertTrue(self.session.revalidate_recent)
        self.assertEqual(self.service._main.call_count,before) # no automatic recent refresh
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            self.service.action("owner","favorite",tickets["Beta"],self.auth,principal="device")
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            self.link(tickets["Alpha"])  # stale row cannot mutate favorite linkage
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            self.open_recent(tickets["Alpha"],owner="other")
        # User chooses the old Alpha display row. Other preview and row
        # order changed; selected complete raw Name unchanged.
        self.recent_frame=frame(("Beta, changed preview","Alpha, exact preview, now"))
        self.current._finish_open.side_effect=lambda *a,**kw:{"state":"opened","room_kind":"unknown","room_kind_source":"metadata_missing"}
        reply=self.open_recent(tickets["Alpha"])
        self.assertTrue(reply["recent_revalidate"])
        self.assertEqual(reply["write_evidence"],"exact_recent_row")
        self.assertNotIn("room_access",reply)
        self.assertEqual(self.main_active.existing_result.call_args.kwargs["recent_target"],
                         ((70,170,300,60,50007),"Alpha, exact preview, now"))
        self.assertTrue(self.session.revalidate_recent)
        self.assert_no_message_work()

    def test_retained_stale_row_changed_or_ambiguous_no_open_or_repeat(self):
        for labels in (("Alpha, changed preview","Beta, second preview, now"),
                       ("Alpha, exact preview, now","Alpha, other preview"),
                       ("Beta, second preview, now",)):
            with self.subTest(labels=labels):
                tickets=self.recent_fixture()
                self.pin("Beta")
                self.current._finish_open.side_effect=lambda *a,**kw:{"state":"opened","room_kind":"group","room_kind_source":"uia_type"}
                self.assertTrue(self.action("Beta")["recent_revalidate"])
                self.recent_frame=frame(labels)
                self.current.hybrid.select_open.reset_mock()
                with self.assertRaisesRegex(NamedChatError,"app_room_list_changed|room_ambiguous"):
                    self.open_recent(tickets["Alpha"])
                self.current.hybrid.select_open.assert_not_called()
                self.assertFalse(self.session.revalidate_recent)
                with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
                    self.open_recent(tickets["Alpha"])
        self.assert_no_message_work()

    def test_retained_stale_row_blocks_protected_pending_draft_and_manual_state(self):
        tickets=self.recent_fixture()
        self.pin("Beta")
        self.current._finish_open.side_effect=lambda *a,**kw:{"state":"opened","room_kind":"group","room_kind_source":"uia_type"}
        self.assertTrue(self.action("Beta")["recent_revalidate"])
        for attr in ("draft_pending","pending_request"):
            with self.subTest(attr=attr):
                other=self.service._session("other")
                setattr(other,attr,True if attr=="draft_pending" else "unresolved")
                with self.assertRaisesRegex(NamedChatError,"app_recent_draft_pending|app_recent_send_pending"):
                    self.open_recent(tickets["Alpha"])
                setattr(other,attr,False if attr=="draft_pending" else None)
        self.guard.side_effect=NamedChatError("app_recent_manual_active")
        with self.assertRaisesRegex(NamedChatError,"app_recent_manual_active"):
            self.open_recent(tickets["Alpha"])
        self.current.hybrid.select_open.assert_not_called()
        self.assert_no_message_work()

    def test_stale_native_main_incarnation_change_never_dispatches(self):
        tickets=self.recent_fixture()
        self.pin("Beta")
        self.current._finish_open.side_effect=lambda *a,**kw:{"state":"opened","room_kind":"group","room_kind_source":"uia_type"}
        self.assertTrue(self.action("Beta")["recent_revalidate"])
        self.main_active.identity=(8888,self.main.native.pid)
        with self.assertRaisesRegex(NamedChatError,"app_room_list_changed"):
            self.open_recent(tickets["Alpha"])
        self.current.hybrid.select_open.assert_not_called()
        self.assertFalse(self.service.favorite_search_active())
        self.assert_no_message_work()

    def test_writable_token_always_rechecks_native_incarnation_before_action(self):
        tickets=self.recent_fixture()
        result=self.link(tickets["Alpha"])
        self.rooms["Alpha"]=replace(self.rooms["Alpha"],native=replace(self.rooms["Alpha"].native,hwnd=4242))
        with self.assertRaisesRegex(NamedChatError,"app_room_changed"):
            self.service.guard_room("owner",result["room_id"],self.auth)
        self.assertIsNone(self.session.active)
        self.assert_no_message_work()

    def test_autoprepare_exact_starred_row_does_not_ask_again_or_search(self):
        tickets=self.recent_fixture()
        fid=self.records["Alpha"]["id"]
        self.registry.delete_favorite("device",fid)
        saved=self.service.action("owner","favorite",tickets["Alpha"],self.auth,principal="device")
        self.records["Alpha"]=next(r for r in self.registry.list_favorites("device") if r["id"]==saved["favorite_id"])
        self.pin("Alpha","unknown",True) # display-only proof must not block stronger actual row selection
        result=self.action("Alpha","favorite_prepare_auto")
        self.assertEqual((result["state"],result["write_evidence"],result["room_kind"]),("favorite_reactivated","exact_recent_row","unknown"))
        self.assertTrue(result["recent_revalidate"])
        self.assertEqual(self.service.guard_room("owner",result["room_id"],self.auth),self.rooms["Alpha"].focus)
        self.current.hybrid.select_open.assert_called_once()
        self.begin.assert_not_called();self.clear.assert_not_called();self.assert_no_message_work()

    def test_existing_unlinked_group_confirm_once_compares_whole_row_and_same_window(self):
        name="North, East, West";label=name+", 4명, synthetic preview, 12:15"
        self.records[name]=self.registry.add_favorite("device",name,"unknown")
        self.rooms[name]=self.target("room",name,13,1013,(213,100,853,600));self.stack.insert(0,13)
        self.recent_fixture((label,"Beta, independent preview, now"))
        candidate=self.action(name,"favorite_prepare_auto")
        self.assertEqual(candidate["recent_match"],label)
        self.assertNotIn("room_id",candidate)
        self.current.hybrid.select_open.assert_not_called()
        opened=self.action(name,"favorite_confirm_write",candidate["confirmation_id"])
        self.assertEqual(opened["name"],name)
        self.assertEqual(opened["write_evidence"],"exact_recent_row")
        self.assertNotIn("room_access",opened)
        self.assertEqual(self.service.guard_room("owner",opened["room_id"],self.auth),self.rooms[name].focus)
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            self.action(name,"favorite_confirm_write",candidate["confirmation_id"])
        reused=self.action(name,"favorite_prepare_auto",owner="reloaded-browser")
        self.assertNotIn("confirmation_id",reused)
        self.assertEqual(reused["write_evidence"],"exact_recent_row")
        self.assertNotEqual(opened["room_id"],reused["room_id"])
        self.begin.assert_not_called();self.current.hybrid.select_open.assert_called_once()
        self.assert_no_message_work()

    def test_legacy_unlinked_window_does_not_upgrade_on_readonly_confirm(self):
        self.recent_fixture()
        answer=self.action("Alpha","favorite_prepare_auto")
        res=self.action("Alpha","favorite_confirm_existing",answer["confirmation_id"])
        self.assertEqual(res["room_access"],"read_only")
        self.assertNotIn("write_evidence",res);self.assert_no_message_work()

    def test_truncated_legacy_or_duplicate_name_is_not_an_exact_recent_candidate(self):
        for labels in [("Alpha, East, West, 4명, group preview","Beta, preview"),
                       ("Alpha, preview","Alpha, another preview"),("Alpha, 3명","Beta, preview")]:
            with self.subTest(labels=labels):
                self.recent_fixture(labels)
                c=self.action("Alpha","favorite_prepare_auto")
                self.assertNotIn("recent_match",c)
                r=self.action("Alpha","favorite_confirm_write",c["confirmation_id"])
                self.assertNotIn("room_id",r)
                self.action("Alpha","favorite_cancel",c["confirmation_id"])
        self.current.hybrid.select_open.assert_not_called();self.assert_no_message_work()

    def test_new_write_choice_wrong_owner_replay_changed_row_or_incarnation_fail_closed(self):
        self.recent_fixture()
        c=self.action("Alpha","favorite_prepare_auto")
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            self.action("Alpha","favorite_confirm_write",c["confirmation_id"],owner="other")
        self.recent_frame=frame(("Alpha, changed preview","Beta, second preview, now"))
        with self.assertRaisesRegex(NamedChatError,"app_room_list_changed"):
            self.action("Alpha","favorite_confirm_write",c["confirmation_id"])
        self.current.hybrid.select_open.assert_not_called()
        self.assertIsNone(self.session.active)
        self.recent_fixture()
        c=self.action("Alpha","favorite_prepare_auto")
        select=self.current.hybrid.select_open.side_effect
        def replace_window(*a,**kw):
            result=select(*a,**kw)
            room=self.rooms["Alpha"]
            self.rooms["Alpha"]=replace(room,native=replace(room.native,hwnd=9011))
            return result
        self.current.hybrid.select_open.side_effect=replace_window
        with self.assertRaisesRegex(NamedChatError,"app_favorite_room_changed"):
            self.action("Alpha","favorite_confirm_write",c["confirmation_id"])
        self.assertIsNone(self.session.active)
        self.assertNotIn(self.records["Alpha"]["id"],self.service._shared_favorite_windows)
        self.assert_no_message_work()

    def test_restart_retains_durable_favorite_not_previous_window_authority(self):
        self.link(self.recent_fixture()["Alpha"])
        # A fresh Desktop service and newly authenticated session. No old
        # write tokens, window pins or recent tickets cross the restart.
        self.service=type(self.service)(self.current,registry=self.registry)
        self.session=self.service._session("owner")
        self.recent_fixture()
        c=self.action("Alpha","favorite_prepare_auto")
        self.assertIn("recent_match",c);self.assertNotIn("room_id",c)
        self.assertFalse(self.service._shared_favorite_windows)
