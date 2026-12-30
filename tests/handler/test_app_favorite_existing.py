"""Real server favorite entry point, synthetic independent Wine/X11 boundary."""
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch

from app.desktop.desktop_control import DesktopError
from app.desktop.window_switch import Target,Native
from app.handler.app_rooms import AppRooms
from app.handler.internal_draft import Focus
from app.handler.internal_room_target import RoomTargetError
from app.handler.named_chat import NamedChatError
from tests.handler.test_app_rooms import Registry


class ExistingFavoriteTests(unittest.TestCase):
    def setUp(self):
        self.registry=Registry()
        self.records={name:self.registry.add_favorite("device",name,"group") for name in ("Alpha","Beta")}
        self.current=Mock()
        self.current._drafts={}
        self.current._recovery_rooms=set()
        self.auth=Mock()
        self.guard=Mock()
        self.service=AppRooms(self.current,registry=self.registry)
        self.main=self.target("main","KakaoTalk",100,1000,(440,80,400,640))
        self.rooms={name:self.target("room",name,xid,1000+xid,(213,100,853,600))
                    for name,xid in (("Alpha",11),("Beta",12))}
        self.foreground=100
        self.stack=[11,12,100]
        self.events=[]
        self.current.focus.side_effect=lambda auth:self.by_xid(self.foreground).focus
        self.current._finish_open.side_effect=lambda focus,auth,**kw:{"state":"opened","room_kind":"group","room_kind_source":"uia_type"}
        self.enterContext(patch("app.handler.app_rooms.desktop_transaction",return_value=nullcontext()))
        self.enterContext(patch("app.handler.app_rooms._measure",side_effect=self.measure))
        self.enterContext(patch("app.handler.app_rooms._x11_foreground",side_effect=lambda:self.foreground))
        self.enterContext(patch("app.handler.app_rooms._stacking",side_effect=lambda:list(self.stack)))
        self.enterContext(patch("app.handler.app_rooms._installed_main_mapping",return_value=True))
        self.native=self.enterContext(patch("app.handler.app_rooms._require_control",side_effect=self.control))
        self.native_read=self.enterContext(patch("app.handler.app_rooms._run",return_value=b"room_structure verified"))
        self.begin=self.enterContext(patch("app.uia.favorite_search.begin_search"))
        self.clear=self.enterContext(patch("app.uia.favorite_search.clear_search"))
        self.service._refresh_main=Mock()
        self.service._empty_foreground=Mock()
        self.capture=self.enterContext(patch("app.history.visible_bubbles.capture"))
        self.session=self.service._session("owner")

    @staticmethod
    def target(scope,title,xid,hwnd,rect):
        return Target(scope,Focus(xid,xid,title,20,"42"),Native(hwnd,200,"1001",rect,True),rect)

    def by_xid(self,xid):
        return next(target for target in [self.main,*self.rooms.values()] if target.focus.window==xid)

    def measure(self,scope,name,desktop):
        if scope=="main":
            target=self.main
        elif name not in self.rooms:
            raise RoomTargetError("room_not_found")
        else:
            target=self.rooms[name]
        return replace(target,native=replace(target.native,foreground=target.focus.window==self.foreground))

    def control(self,action,target,source,guard):
        guard()
        self.assertEqual(source,self.foreground)
        self.assertEqual(target.identity(),self.by_xid(target.focus.window).identity())
        if action=="activate":
            self.foreground=target.focus.window
        elif action!="raise":
            self.fail("unexpected native action")
        self.stack.remove(target.focus.window)
        self.stack.append(target.focus.window)
        self.events.append((action,target.focus.title))
        return True

    def action(self,name,action="favorite_open",nonce=None,owner="owner"):
        fid=self.records[name]["id"]
        return self.service.action(owner,action,fid if nonce is None else nonce,self.auth,principal="device",
                                   favorite_id=None if nonce is None else fid,refresh_guard=self.guard)

    def candidate(self,name):
        result=self.action(name)
        self.assertEqual(result["state"],"favorite_existing_candidate")
        self.assertEqual(result["verification"],"existing_window")
        self.assertEqual(result["name"],name)
        self.assertNotIn("label",result)
        self.assertNotIn("room_id",result)
        return result["confirmation_id"]

    def pin(self,name,kind="group",read_only=False):
        self.service._remember_favorite_window(self.session,self.records[name],self.rooms[name],kind,read_only)

    def assert_no_search_or_send(self):
        self.begin.assert_not_called()
        self.clear.assert_not_called()
        self.service._refresh_main.assert_not_called()
        self.service._empty_foreground.assert_not_called()
        self.current.hybrid.select_open.assert_not_called()
        self.current.hybrid._snapshot_native_composer.assert_not_called()
        self.current.hybrid.desktop.close.assert_not_called()
        self.current.hybrid.desktop.close_window.assert_not_called()
        self.current.send.assert_not_called()
        self.current.draft.assert_not_called()

    def test_positive_native_display_without_render_retains_only_exact_readonly_token(self):
        self.pin("Alpha","group",False)
        self.current._finish_open.side_effect=lambda *a,**kw:{"state":"opened_render_unconfirmed",
            "native_display_verified":True,"room_kind":"group","room_kind_source":"msaa_member_count"}
        result=self.action("Alpha")
        self.assertEqual(result["state"],"favorite_reactivated")
        self.assertEqual(result["room_access"],"read_only")
        self.assertNotIn("write_evidence",result)
        self.assertEqual(self.service.guard_room("owner",result["room_id"],self.auth,allow_read_only=True),self.rooms["Alpha"].focus)
        with self.assertRaisesRegex(NamedChatError,"app_room_read_only"):
            self.service.guard_room("owner",result["room_id"],self.auth)
        self.assertTrue(self.current._finish_open.call_args.kwargs["allow_native_display"])
        self.assert_no_search_or_send()

    def test_exact_previously_readonly_room_stays_readonly_when_body_is_unavailable(self):
        self.pin("Alpha","group",True)
        self.current._finish_open.side_effect=lambda *a,**kw:{"state":"opened_render_unconfirmed",
            "reason":"no_qualified_shapes","room_kind":"unknown","room_kind_source":"metadata_missing"}
        result=self.action("Alpha")
        self.assertEqual((result["state"],result["room_access"]),("favorite_reactivated","read_only"))
        self.assertEqual(result["room_kind"],"unknown")
        self.assertNotIn("write_evidence",result)
        self.assert_no_search_or_send()

    def test_two_previously_verified_favorites_actual_entrypoint_a_b_a_b_no_search(self):
        self.pin("Alpha")
        self.pin("Beta","unknown",True)
        def finish(focus,auth,**kw):
            # Missing metadata may never upgrade the prior read-only pin
            # even if the next inspection reports a positive matching type.
            return {"state":"opened","room_kind":"group","room_kind_source":"uia_type"}
        self.current._finish_open.side_effect=finish
        previous=None
        for name in ("Alpha","Beta","Alpha","Beta"):
            before=len(self.events)
            result=self.action(name)
            self.assertEqual(result["state"],"favorite_reactivated")
            self.assertEqual(result["name"],name)
            self.assertEqual(result["favorite_id"],self.records[name]["id"])
            self.assertNotIn("recent",result)
            self.assertNotIn("confirmation_id",result)
            if previous:
                with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
                    self.service.guard_room("owner",previous,self.auth,allow_read_only=True)
            previous=result["room_id"]
            self.assertEqual(self.service.guard_room("owner",previous,self.auth,allow_read_only=True),self.rooms[name].focus)
            self.assertEqual(self.foreground,self.rooms[name].focus.window)
            self.assertEqual(self.stack[-1],self.foreground)
            self.assertEqual(self.events[before:],[("activate",name),("raise",name)])
            if name=="Beta":
                self.assertEqual(result["room_access"],"read_only")
                with self.assertRaisesRegex(NamedChatError,"app_room_read_only"):
                    self.service.guard_room("owner",previous,self.auth)
            else:
                self.assertNotIn("room_access",result)
            self.assertFalse(self.session.ready)
        self.assertEqual(set(self.stack),{100,11,12})
        self.native_read.assert_not_called()
        self.assert_no_search_or_send()

    def test_verified_room_direct_reuse_across_registered_viewers_never_shares_write_token(self):
        # First viewer has an independently proven typed writable favorite.
        # A new registered browser gets the same exact native target, but
        # a *fresh* read-only token and no modal/confirmation receipt.
        self.pin("Alpha")
        fid=self.records["Alpha"]["id"]
        original=self.action("Alpha")
        self.assertNotIn("room_access",original)
        self.assertTrue(self.service._shared_favorite_windows[fid].read_only)
        # Change source foreground realistically without a new search.
        self.foreground=self.rooms["Beta"].focus.window
        self.stack.remove(self.foreground);self.stack.append(self.foreground)
        self.events.clear()
        result=self.service.action("other-device-viewer","favorite_open",fid,self.auth,principal="device-2",
                 favorite_id=None,refresh_guard=self.guard)
        self.assertEqual((result["state"],result["name"],result["room_access"]),
                         ("favorite_reactivated","Alpha","read_only"))
        self.assertNotIn("confirmation_id",result);self.assertNotIn("recent",result)
        self.assertNotEqual(result["room_id"],original["room_id"])
        self.assertEqual(self.events,[("activate","Alpha"),("raise","Alpha")])
        new=self.service._session("other-device-viewer")
        self.assertEqual(new.favorite_windows[fid].target.identity(),self.rooms["Alpha"].identity())
        self.assertTrue(new.favorite_windows[fid].read_only)
        with self.assertRaisesRegex(NamedChatError,"app_room_read_only"):
            self.service.guard_room("other-device-viewer",result["room_id"],self.auth)
        self.assertEqual(self.service.guard_room("other-device-viewer",result["room_id"],self.auth,
                         allow_read_only=True),self.rooms["Alpha"].focus)
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            self.service.guard_room("owner",original["room_id"],self.auth,allow_read_only=True)
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            self.service.guard_room("owner",result["room_id"],self.auth,allow_read_only=True)
        self.native_read.assert_not_called()
        self.assert_no_search_or_send()

    def test_refresh_new_session_after_expiry_reuses_only_same_runtime_confirmed_pin(self):
        # Actual explicit candidate confirmation creates an ephemeral
        # shared identity. Session expiry and a browser reload cannot
        # resurrect an old token but may reuse that exact still-open room.
        nonce=self.candidate("Alpha")
        original=self.action("Alpha","favorite_confirm_existing",nonce)
        self.assertEqual(original["state"],"favorite_reactivated")
        fid=self.records["Alpha"]["id"]
        self.assertIn(fid,self.service._shared_favorite_windows)
        self.service.clock=lambda:self.session.expiry+1
        self.events.clear()
        fresh=self.action("Alpha",owner="reloaded-viewer")
        self.assertEqual((fresh["state"],fresh["room_access"]),("favorite_reactivated","read_only"))
        self.assertNotIn("confirmation_id",fresh)
        self.assertEqual(self.events,[("raise","Alpha")])
        self.assertNotEqual(fresh["room_id"],original["room_id"])
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            self.service.guard_room("reloaded-viewer",original["room_id"],self.auth,allow_read_only=True)
        self.assert_no_search_or_send()

    def test_shared_pin_is_not_title_only_after_recreated_window_or_process(self):
        fid=self.records["Alpha"]["id"]
        old=self.rooms["Alpha"]
        for changed in (replace(old,native=replace(old.native,hwnd=555)),
                        replace(old,focus=replace(old.focus,window=13,keyboard_window=13))):
            with self.subTest(changed=changed):
                # Same visible title, different actual HWND or XID. Old
                # per-session and shared pins must not silently bind it.
                self.pin("Alpha")
                self.rooms["Alpha"]=changed
                result=self.action("Alpha",owner="new-viewer")
                self.assertEqual(result["state"],"favorite_existing_candidate")
                self.assertNotIn("room_id",result)
                self.assertEqual(self.events,[])
                self.assertNotIn(fid,self.service._shared_favorite_windows)
                self.assertNotIn(fid,self.session.favorite_windows)
                self.action("Alpha","favorite_cancel",result["confirmation_id"],owner="new-viewer")
                self.rooms["Alpha"]=old
        self.pin("Alpha")
        # New Kakao process generation across the entire desktop, not
        # just a synthetic mismatched main/room pair.
        for name,target in list(self.rooms.items()):
            self.rooms[name]=replace(target,focus=replace(target.focus,process_start="43"),
                                     native=replace(target.native,process_start="1002"))
        self.main=replace(self.main,focus=replace(self.main.focus,process_start="43"),
                          native=replace(self.main.native,process_start="1002"))
        result=self.action("Alpha",owner="other-viewer")
        self.assertEqual(result["state"],"favorite_existing_candidate")
        self.assertNotIn(fid,self.service._shared_favorite_windows)
        self.native.assert_not_called();self.assert_no_search_or_send()

    def test_shared_pin_requires_current_record_and_positive_type_compatibility(self):
        fid=self.records["Alpha"]["id"]
        self.pin("Alpha")
        self.records["Alpha"]["created_at"]=123456 # changed exact record
        result=self.action("Alpha",owner="other")
        self.assertEqual(result["state"],"favorite_existing_candidate")
        self.assertNotIn(fid,self.service._shared_favorite_windows)
        self.action("Alpha","favorite_cancel",result["confirmation_id"],owner="other")
        self.pin("Alpha")
        self.current._finish_open.side_effect=lambda *a,**kw:{"state":"opened","room_kind":"self","room_kind_source":"uia_type"}
        result=self.action("Alpha",owner="other")
        self.assertEqual((result["state"],result["reason"]),("favorite_blocked","app_favorite_rebind_unverified"))
        self.assertNotIn("room_id",result)
        self.assertNotIn(fid,self.service._shared_favorite_windows)
        self.assertNotIn(fid,self.session.favorite_windows)
        self.assert_no_search_or_send()

    def test_shared_pin_preserves_known_kind_across_missing_metadata_and_never_upgrades(self):
        self.records["Alpha"]["kind"]="unknown"
        self.pin("Alpha","group",True)
        fid=self.records["Alpha"]["id"]
        for actual,source in (("unknown","metadata_missing"),("group","uia_type")):
            self.current._finish_open.side_effect=lambda *a,**kw:{"state":"opened","room_kind":actual,"room_kind_source":source}
            result=self.action("Alpha",owner="other")
            self.assertEqual((result["state"],result["room_access"]),("favorite_reactivated","read_only"))
            self.assertEqual(self.service._shared_favorite_windows[fid].kind,"group")
            self.assertEqual(self.service._session("other").favorite_windows[fid].kind,"group")
        self.current._finish_open.side_effect=lambda *a,**kw:{"state":"opened","room_kind":"self","room_kind_source":"uia_type"}
        result=self.action("Alpha",owner="yet-another")
        self.assertEqual(result["reason"],"app_favorite_rebind_unverified")
        self.assertNotIn(fid,self.service._shared_favorite_windows)
        self.assert_no_search_or_send()

    def test_shared_pins_auth_draft_and_registry_revocation_still_precede_any_action(self):
        from fastapi import HTTPException
        fid=self.records["Alpha"]["id"]
        self.pin("Alpha")
        # Registered principal is not inferred from origin/title/pin.
        self.auth.side_effect=HTTPException(401,detail="revoked")
        with self.assertRaises(HTTPException):
            self.action("Alpha",owner="unauthorized")
        self.auth.side_effect=None
        with patch.object(self.registry,"list_favorites",side_effect=HTTPException(401,detail="revoked")):
            with self.assertRaises(HTTPException):
                self.action("Alpha",owner="revoked-device")
        self.session.draft_pending=True
        with self.assertRaisesRegex(NamedChatError,"app_recent_draft_pending"):
            self.action("Alpha",owner="other")
        self.session.draft_pending=False
        self.session.pending_request="unresolved"
        with self.assertRaisesRegex(NamedChatError,"app_recent_send_pending"):
            self.action("Alpha",owner="other")
        self.session.pending_request=None
        self.native.assert_not_called()
        # Deleting a shared favorite revokes every associated pin. A new
        # same-name favorite with a different immutable ID is unverified.
        self.service.action("new-owner","unfavorite",fid,self.auth,principal="device2")
        self.assertNotIn(fid,self.service._shared_favorite_windows)
        self.assertNotIn(fid,self.session.favorite_windows)
        self.records["Alpha"]=self.registry.add_favorite("device2","Alpha","group")
        result=self.action("Alpha",owner="new-owner")
        self.assertEqual(result["state"],"favorite_existing_candidate")
        self.assertNotIn("room_id",result)
        self.assert_no_search_or_send()

    def test_replaced_shared_pin_invalidates_old_local_receipt_and_ack(self):
        fid=self.records["Alpha"]["id"];self.pin("Alpha")
        old=self.rooms["Alpha"]
        changed=replace(old,native=replace(old.native,hwnd=555))
        # A later explicitly verified same saved record, new native
        # incarnation, supersedes any stale session-local associations.
        other=self.service._session("other")
        self.service._remember_favorite_window(other,self.records["Alpha"],changed,"group",False)
        self.assertNotIn(fid,self.session.favorite_windows)
        self.assertTrue(self.service._shared_favorite_windows[fid].read_only)
        self.rooms["Alpha"]=changed
        def mutate(action,target,source,guard):
            self.service._forget_favorite_window(fid)
            guard()
            self.fail("must not dispatch on replaced shared receipt")
        self.native.side_effect=mutate
        result=self.action("Alpha",owner="third")
        self.assertEqual(result["state"],"favorite_blocked")
        self.assertNotIn("room_id",result)
        self.assertEqual(self.events,[])
        self.current._finish_open.assert_not_called()
        self.assert_no_search_or_send()

    def test_shared_exact_pins_are_bounded_and_not_persistent_or_session_tokens(self):
        self.pin("Alpha")
        for i in range(70):
            title=f"Synthetic-{i}"
            record=self.registry.add_favorite("device",title,"group")
            self.service._remember_favorite_window(self.session,record,
                self.target("room",title,100+i,8000+i,(0,0,400,640)),"group",False)
        self.assertEqual(len(self.service._shared_favorite_windows),64)
        self.assertTrue(all(pin.read_only for pin in self.service._shared_favorite_windows.values()))
        self.assertLessEqual(len(self.session.favorite_windows),20)
        fresh_process=AppRooms(self.current,registry=self.registry)
        self.assertEqual(fresh_process._shared_favorite_windows,{})
        self.assert_no_search_or_send()

    def test_unlinked_existing_requires_distinct_one_use_confirmation_and_read_only(self):
        nonce=self.candidate("Alpha")
        self.assertEqual(self.events,[])
        self.current._finish_open.assert_not_called()
        self.native_read.assert_not_called()
        self.assertEqual(self.action("Alpha","favorite_confirm",nonce)["state"],"favorite_blocked")
        self.assertEqual(self.events,[])
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            self.action("Alpha","favorite_confirm_existing",nonce,owner="other")
        cancelled=self.action("Alpha","favorite_cancel",nonce)
        self.assertEqual(cancelled["state"],"favorite_cancelled")
        self.assertEqual(self.events,[])
        nonce=self.candidate("Alpha")
        result=self.action("Alpha","favorite_confirm_existing",nonce)
        self.assertEqual(result["state"],"favorite_reactivated")
        self.assertEqual(result["room_access"],"read_only")
        self.assertEqual(result["room_kind"],"group")
        self.assertEqual(self.events,[("activate","Alpha"),("raise","Alpha")])
        self.assertEqual(self.session.favorite_windows[self.records["Alpha"]["id"]].read_only,True)
        self.assertEqual(self.registry.list_favorites("device"),list(self.records.values()))
        with self.assertRaisesRegex(NamedChatError,"app_room_ticket_expired"):
            self.action("Alpha","favorite_confirm_existing",nonce)
        with self.assertRaisesRegex(NamedChatError,"app_room_read_only"):
            self.service.guard_room("owner",result["room_id"],self.auth)
        self.assert_no_search_or_send()

    def test_unlinked_provider_structure_missing_uses_positive_scoped_bubble_evidence(self):
        nonce=self.candidate("Beta")
        self.native_read.return_value=b"room_structure unverified"
        self.capture.return_value={"room_name":"Beta","state":"read","surface":"uia_parent_rows",
                                   "items":[{"status":"read","source":"uia","direction":"incoming","text":"synthetic"}]}
        result=self.action("Beta","favorite_confirm_existing",nonce)
        self.assertEqual(result["state"],"favorite_reactivated")
        self.assertEqual(result["room_access"],"read_only")
        self.capture.assert_called_once()
        self.assertEqual(self.capture.call_args.kwargs["expected_focus"],self.rooms["Beta"].focus)
        self.assert_no_search_or_send()

    def test_unlinked_existing_with_repeated_unresolved_parent_opens_read_only_without_faking_body(self):
        nonce=self.candidate("Alpha")
        self.native_read.return_value=b"room_structure unverified"
        literal="합성 발신자, 합성 원문, 오전 9:08"
        item={"status":"provider_conflict","direction":"incoming","source":None,"text":None,"raw_parent_name":literal}
        self.capture.return_value={"room_name":"Alpha","state":"partial","surface":"uia_parent_rows",
                                   "unclassified_count":0,"media_count":1,"items":[item]}
        result=self.action("Alpha","favorite_confirm_existing",nonce)
        self.assertEqual((result["state"],result["room_access"]),("favorite_reactivated","read_only"))
        self.assertEqual(result["room_kind"],"group")
        self.assertIsNone(item["text"])
        self.assertEqual(item["status"],"provider_conflict")
        self.assertEqual(item["raw_parent_name"],literal)
        self.capture.assert_called_once()
        self.assertEqual(self.capture.call_args.kwargs["expected_focus"],self.rooms["Alpha"].focus)
        self.current._finish_open.assert_called_once()
        # The new positive structure evidence cannot elevate a type-known
        # or an unreadable room's write capability in any viewer.
        with self.assertRaisesRegex(NamedChatError,"app_room_read_only"):
            self.service.guard_room("owner",result["room_id"],self.auth)
        other=self.action("Alpha",owner="other")
        self.assertEqual((other["state"],other["room_access"]),("favorite_reactivated","read_only"))
        self.assertNotIn("confirmation_id",other)
        self.capture.assert_called_once()
        self.assert_no_search_or_send()

    def test_unlinked_existing_media_only_structure_opens_without_loading_image_bytes(self):
        nonce=self.candidate("Beta")
        self.native_read.return_value=b"room_structure unverified"
        # Existing no-photo identity capture reports a positively
        # recognized media row count, not photo bytes or fake text items.
        self.capture.return_value={"room_name":"Beta","state":"no_detected_text","surface":"uia_media_rows",
                                   "unclassified_count":0,"media_count":1,"items":[]}
        result=self.action("Beta","favorite_confirm_existing",nonce)
        self.assertEqual((result["state"],result["room_access"]),("favorite_reactivated","read_only"))
        self.current._finish_open.assert_called_once()
        self.assertNotIn("include_photos",self.capture.call_args.kwargs)
        self.assertEqual(self.capture.return_value["items"],[])
        self.assert_no_search_or_send()

    def test_unlinked_conflict_evidence_does_not_bypass_exact_identity_and_type(self):
        for case in ("changed","kind","unpainted"):
            with self.subTest(case=case):
                nonce=self.candidate("Beta")
                self.native_read.return_value=b"room_structure unverified"
                self.current._finish_open.side_effect=None
                self.current._finish_open.return_value={"state":"opened","room_kind":"group","room_kind_source":"uia_type"}
                literal="합성 발신자, 합성 원문, 오전 9:08"
                previous=self.rooms["Beta"]
                result={"room_name":"Beta","state":"partial","surface":"uia_parent_rows","unclassified_count":0,
                        "items":[{"status":"provider_conflict","direction":"incoming","source":None,"text":None,
                                   "raw_parent_name":literal}]}
                def capture(*a,**k):
                    if case=="changed":
                        self.rooms["Beta"]=replace(previous,native=replace(previous.native,hwnd=5000))
                    return result
                self.capture.side_effect=capture
                if case=="kind":
                    self.current._finish_open.return_value={"state":"opened","room_kind":"self","room_kind_source":"uia_type"}
                elif case=="unpainted":
                    self.current._finish_open.return_value={"state":"opened_render_unconfirmed","room_kind":"unknown"}
                returned=self.action("Beta","favorite_confirm_existing",nonce)
                self.assertEqual(returned["state"],"favorite_blocked")
                self.assertNotIn("room_id",returned)
                fid=self.records["Beta"]["id"]
                self.assertNotIn(fid,self.service._shared_favorite_windows)
                self.rooms["Beta"]=previous
                self.foreground=self.main.focus.window
                self.stack=[11,12,100]
        self.assert_no_search_or_send()

    def test_unlinked_popup_without_structure_or_bubbles_never_publishes_room(self):
        nonce=self.candidate("Beta")
        self.native_read.return_value=b"room_structure unverified"
        self.capture.return_value={"room_name":"Beta","state":"partial","surface":"uia_parent_rows",
                                   "unclassified_count":0,"items":[{"status":"provider_conflict","direction":"incoming","text":None}]}
        result=self.action("Beta","favorite_confirm_existing",nonce)
        self.assertEqual(result["state"],"favorite_blocked")
        self.assertEqual(result["reason"],"app_favorite_open_unconfirmed")
        self.assertNotIn("room_id",result)
        self.current._finish_open.assert_not_called()
        self.assertNotIn(self.records["Beta"]["id"],self.session.favorite_windows)
        self.assert_no_search_or_send()

    def test_changed_native_target_after_confirmation_and_duplicate_name_do_not_dispatch(self):
        nonce=self.candidate("Alpha")
        self.rooms["Alpha"]=replace(self.rooms["Alpha"],native=replace(self.rooms["Alpha"].native,hwnd=9999))
        result=self.action("Alpha","favorite_confirm_existing",nonce)
        self.assertEqual(result["state"],"favorite_blocked")
        self.assertEqual(self.events,[])
        self.current._finish_open.assert_not_called()
        self.registry.add_favorite("device","Alpha","self")
        with self.assertRaisesRegex(NamedChatError,"app_favorite_rebind_unverified"):
            self.action("Alpha")
        self.assert_no_search_or_send()

    def test_live_same_title_duplicate_window_never_activates(self):
        with patch.object(self.service,"_favorite_existing_target",wraps=self.service._favorite_existing_target), \
             patch("app.handler.app_rooms._measure",side_effect=RoomTargetError("room_ambiguous")):
            result=self.action("Alpha")
        self.assertEqual(result["reason"],"app_favorite_search_ambiguous")
        self.native.assert_not_called()
        self.assert_no_search_or_send()

    def test_stale_pin_changed_hwnd_needs_new_explicit_confirm_no_direct_dispatch(self):
        self.pin("Alpha")
        self.rooms["Alpha"]=replace(self.rooms["Alpha"],native=replace(self.rooms["Alpha"].native,hwnd=555))
        self.candidate("Alpha")
        self.assertEqual(self.events,[])
        self.assertNotIn(self.records["Alpha"]["id"],self.session.favorite_windows)
        self.assert_no_search_or_send()

    def test_pinned_known_kind_mismatch_and_type_conflict_block_without_new_search(self):
        for value,source in (("self","uia_type"),("unknown","conflict"),("unknown",None)):
            self.pin("Alpha")
            self.current._finish_open.side_effect=lambda *args,**kw:{"state":"opened","room_kind":value,"room_kind_source":source}
            result=self.action("Alpha")
            self.assertEqual(result["state"],"favorite_blocked")
            self.assertEqual(result["reason"],"app_favorite_rebind_unverified")
            self.assertIsNone(self.session.active)
            self.assertNotIn(self.records["Alpha"]["id"],self.session.favorite_windows)
        self.assert_no_search_or_send()

    def test_pinned_metadata_missing_downgrades_and_newly_known_never_upgrades(self):
        self.pin("Alpha")
        for actual,source in (("unknown","metadata_missing"),("group","uia_type")):
            self.current._finish_open.side_effect=lambda *args,**kw:{"state":"opened","room_kind":actual,"room_kind_source":source}
            result=self.action("Alpha")
            self.assertEqual(result["state"],"favorite_reactivated")
            self.assertEqual(result["room_access"],"read_only")
            self.assertEqual(result["room_kind"],actual)
        self.assert_no_search_or_send()

    def test_post_dispatch_native_failure_never_searches_or_publishes(self):
        self.pin("Alpha")
        def failed(action,target,source,guard):
            guard()
            self.events.append((action,target.focus.title))
            raise DesktopError("dispatch_unconfirmed")
        self.native.side_effect=failed
        result=self.action("Alpha")
        self.assertEqual(result["state"],"favorite_blocked")
        self.assertEqual(len(self.events),1)
        self.assertNotIn("room_id",result)
        self.current._finish_open.assert_not_called()
        self.assert_no_search_or_send()

    def test_foreground_source_changed_before_confirm_never_dispatches(self):
        nonce=self.candidate("Alpha")
        self.foreground=12
        self.stack=[11,100,12]
        result=self.action("Alpha","favorite_confirm_existing",nonce)
        self.assertEqual(result["state"],"favorite_blocked")
        self.native.assert_not_called()
        self.assert_no_search_or_send()

    def test_native_token_identity_revalidated_on_room_reads_and_actions(self):
        self.pin("Alpha")
        result=self.action("Alpha")
        self.assertEqual(result["state"],"favorite_reactivated")
        self.rooms["Alpha"]=replace(self.rooms["Alpha"],native=replace(self.rooms["Alpha"].native,hwnd=9999))
        with self.assertRaisesRegex(NamedChatError,"app_room_changed"):
            self.service.guard_room("owner",result["room_id"],self.auth,allow_read_only=True)
        self.assertIsNone(self.session.active)
        self.assert_no_search_or_send()

    def test_viewable_overlapping_window_above_is_not_success(self):
        self.pin("Alpha")
        def cover(focus,auth,**kw):
            self.stack.append(9999)
            return {"state":"opened","room_kind":"group","room_kind_source":"uia_type"}
        self.current._finish_open.side_effect=cover
        self.native_read.return_value=b"  Map State: IsViewable\n"
        self.current.hybrid.desktop.window_geometry.return_value={"x":400,"y":300,"width":200,"height":100}
        result=self.action("Alpha")
        self.assertEqual(result["state"],"favorite_blocked")
        self.assertNotIn("room_id",result)
        self.assert_no_search_or_send()

    def test_explicit_bound_recent_open_can_record_exact_native_pin_but_unverified_cannot(self):
        self.foreground=11
        self.stack=[100,12,11]
        self.service._remember_recent_favorite(self.session,self.records["Alpha"],self.rooms["Alpha"].focus,"group",self.auth)
        self.assertEqual(self.session.favorite_windows[self.records["Alpha"]["id"]].target.identity(),
                         self.rooms["Alpha"].identity())
        self.service._remember_recent_favorite(self.session,self.records["Beta"],self.rooms["Beta"].focus,"unknown",self.auth)
        self.assertNotIn(self.records["Beta"]["id"],self.session.favorite_windows)
        self.assert_no_search_or_send()

    def test_original_search_confirmation_pins_room_for_later_native_reuse(self):
        from app.handler.app_rooms import project
        from tests.handler.test_app_rooms import frame
        initial=self.rooms.pop("Alpha")
        self.stack.remove(initial.focus.window)
        receipt=SimpleNamespace(visibility="complete",label="synthetic verified result",candidate=object())
        self.begin.return_value=receipt
        main=Mock()
        main.view.return_value="chats"
        main.ensure_tab.return_value=1
        self.service._main=Mock(return_value=main)
        def refresh(auth):
            self.foreground=self.main.focus.window
            self.stack.remove(self.foreground)
            self.stack.append(self.foreground)
            return main
        self.service._refresh_main.side_effect=refresh
        self.service._favorite_main_source=Mock(return_value=self.main)
        data=frame()
        snapshot=("main","native","geometry",project(data))
        self.service._snapshot=Mock(return_value=(data,snapshot))
        def opened(shell,data,row,name,*,authorize,selection_guard):
            selection_guard()
            self.rooms[name]=initial
            self.foreground=initial.focus.window
            self.stack.append(self.foreground)
            return initial.focus
        self.current.hybrid.select_open.side_effect=opened
        self.current._finish_open.side_effect=lambda f,a,**kw:{"state":"opened","room_kind":"unknown",
                                                          "room_kind_source":"metadata_missing"}
        with patch("app.uia.favorite_search.verify_search",return_value=({},[1,70,100,300,55,50007])):
            candidate=self.action("Alpha")
            self.assertEqual(candidate["state"],"favorite_candidate")
            result=self.action("Alpha","favorite_confirm",candidate["confirmation_id"])
        self.assertEqual(result["state"],"opened")
        self.assertEqual(result["room_access"],"read_only")
        pin=self.session.favorite_windows[self.records["Alpha"]["id"]]
        self.assertEqual(pin.target.identity(),initial.identity())
        self.assertTrue(pin.read_only)
        self.foreground=self.rooms["Beta"].focus.window
        self.stack.remove(self.foreground);self.stack.append(self.foreground)
        self.events.clear()
        reused=self.action("Alpha")
        self.assertEqual(reused["state"],"favorite_reactivated")
        self.assertEqual(reused["room_access"],"read_only")
        self.assertEqual(self.events,[("activate","Alpha"),("raise","Alpha")])
        self.begin.assert_called_once()
        self.clear.assert_called_once()
        self.current.hybrid.select_open.assert_called_once()

    def test_unknown_saved_kind_preserves_positive_pin_type_during_missing_metadata(self):
        self.records["Alpha"]["kind"]="unknown"
        self.pin("Alpha","group",True)
        self.current._finish_open.side_effect=lambda *args,**kw:{"state":"opened","room_kind":"unknown","room_kind_source":"metadata_missing"}
        result=self.action("Alpha")
        self.assertEqual(result["room_access"],"read_only")
        self.assertEqual(self.session.favorite_windows[self.records["Alpha"]["id"]].kind,"group")
        self.current._finish_open.side_effect=lambda *args,**kw:{"state":"opened","room_kind":"self","room_kind_source":"uia_type"}
        result=self.action("Alpha")
        self.assertEqual(result["state"],"favorite_blocked")
        self.assertEqual(result["reason"],"app_favorite_rebind_unverified")
        self.assert_no_search_or_send()

    def test_new_favorite_search_retains_only_just_departed_exact_readonly_room(self):
        self.pin("Alpha","unknown",True)
        alpha=self.rooms["Alpha"]
        self.foreground=alpha.focus.window
        self.stack=[100,12,11]
        self.session.active=("active-old-receipt",alpha.focus,"read_only")
        del self.rooms["Beta"]
        self.stack.remove(12)
        self.begin.return_value=SimpleNamespace(visibility="complete",label="synthetic",candidate=object())
        def refresh(auth):
            self.foreground=100
            self.stack.remove(100);self.stack.append(100)
            return self.active
        self.active=Mock()
        self.service._refresh_main.side_effect=refresh
        result=self.action("Beta")
        self.assertEqual(result["state"],"favorite_candidate")
        departed=self.begin.call_args.kwargs["departed_room"]
        self.assertEqual(departed.identity(),alpha.identity())
        self.assertTrue(departed.native.foreground)
        self.assertEqual(self.foreground,100)
        self.assertIsNone(self.session.active)
        self.assertEqual(set(self.stack),{100,11})
        self.service._empty_foreground.assert_not_called()
        self.service._refresh_main.assert_called_once()
        self.native.assert_not_called()  # fixture refresh separately simulated
        self.current.hybrid._snapshot_native_composer.assert_not_called()

    def test_writable_departure_preserves_previous_composer_guard(self):
        self.pin("Alpha")
        alpha=self.rooms["Alpha"]
        self.foreground=alpha.focus.window
        self.session.active=("active-old-receipt",alpha.focus)
        del self.rooms["Beta"]
        self.begin.return_value=SimpleNamespace(visibility="complete",label="synthetic",candidate=object())
        result=self.action("Beta")
        self.assertEqual(result["state"],"favorite_candidate")
        self.service._empty_foreground.assert_called_once()
        self.assertEqual(self.begin.call_args.kwargs["departed_room"].identity(),alpha.identity())

    def test_unlinked_or_changed_foreground_pin_does_not_authorize_departed_root(self):
        alpha=self.rooms["Alpha"]
        self.foreground=alpha.focus.window
        self.session.active=("active-old-receipt",alpha.focus,"read_only")
        del self.rooms["Beta"]
        self.begin.return_value=SimpleNamespace(visibility="complete",label="synthetic",candidate=object())
        result=self.action("Beta")
        self.assertEqual(result["state"],"favorite_candidate")
        self.assertNotIn("departed_room",self.begin.call_args.kwargs)
        self.service._empty_foreground.assert_called_once()
        self.action("Beta","favorite_cancel",result["confirmation_id"])
        self.pin("Alpha","unknown",True)
        self.session.active=("active-old-receipt",alpha.focus,"read_only")
        self.rooms["Alpha"]=replace(alpha,native=replace(alpha.native,hwnd=99999))
        with self.assertRaisesRegex(NamedChatError,"app_favorite_room_changed"):
            self.action("Beta")
        self.assertEqual(self.begin.call_count,1)

    def test_no_existing_window_uses_original_verified_search_once(self):
        del self.rooms["Alpha"]
        self.begin.return_value=Mock(visibility="complete",label="fixture",candidate=object())
        result=self.action("Alpha")
        self.assertEqual(result["state"],"favorite_candidate")
        self.begin.assert_called_once()
        self.native.assert_not_called()

if __name__=="__main__":
    unittest.main()
