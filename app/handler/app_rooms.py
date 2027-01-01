"""Session-bound recent chat rows; no durable Kakao room ID is exposed by UIA."""
from contextlib import contextmanager, ExitStack
from dataclasses import dataclass, field, replace
import hashlib
import re
import secrets
import time

from app.desktop.desktop_control import desktop_transaction, DesktopError, _run
from app.handler.auto_self_room import _main_shell
from app.handler.app_device_auth import device_registry
from app.handler.closed_room_target import shell_identity
from app.handler.hybrid_room import candidate_result_rows
from app.desktop.window_switch import Target, Native, _require_control, _measure, _x11_foreground, _stacking
from app.handler.internal_room_target import RoomTargetError, _client_ids, _window_title
from app.handler.app_account import _installed_main_mapping
from app.handler.named_chat import NamedChatError
from app.uia.automatic_navigation import ActiveMain, _filtered_list_observation, RECENT_CANDIDATE_LIMIT
from app.uia.search_row_names import list_room_title, unresolved_counted_display_title, _NAME_SOURCES


RECENT_VISIBLE_LIMIT=5
# Access is only retained for this short-lived registered viewer session.
# No stored display title is a durable native room ID.
_VERIFIED_KINDS=frozenset({
    ("one_to_one","uia_type"),("one_to_one","msaa_type"),
    ("group","uia_type"),("group","uia_member_count"),("group","msaa_type"),("group","msaa_member_count"),
    ("self","uia_type"),("self","msaa_type")
})


def reject(code):
    raise NamedChatError(code)


@dataclass(frozen=True)
class Entry:
    geometry: tuple
    name: str
    label: str
    selectable: bool = True


_SAFE_LIST_REASONS=frozenset({
    "app_chat_list_required","app_search_edit_missing","app_search_edit_ambiguous",
    "app_search_value_unverified","app_clear_chat_search","app_recent_rows_unverified",
    "app_recent_geometry_unverified","app_recent_name_unverified","app_room_list_changed",
    "app_recent_unverified","app_room_ticket_expired","room_ambiguous",
    "app_favorite_rebind_unverified","app_room_open_unconfirmed","invalid_app_room_request",
    "self_chat_window_unverified","navigation_uia_unavailable","navigation_window_changed",
    "navigation_native_frame_invalid","navigation_native_probe_failed",
    "navigation_target_unverified","navigation_target_ambiguous","navigation_pointer_unverified",
    "search_focus_unverified",
    "tab_native_context_unverified","tab_native_state_conflict","tab_native_state_changed",
    "tab_native_transition_unconfirmed","chat_view_unverified","search_client_changed",
    "render_resize_unconfirmed","render_restore_unconfirmed",
    "app_favorite_search_pending","app_favorite_deadline","app_main_activation_unverified","app_recent_draft_pending","app_recent_send_pending","app_recent_manual_active","app_recent_lifecycle_busy",
})


def _safe_list_reason(exc):
    code=getattr(exc,"code",str(exc))
    return code if isinstance(code,str) and code in _SAFE_LIST_REASONS else "app_recent_unverified"

_FAVORITE_NATIVE_CAUSES=frozenset({
    "favorite_search_empty_unverified","favorite_search_baseline_unverified",
    "favorite_search_filter_unverified","favorite_search_complete_unverified",
    "favorite_search_complete_pane_unverified","favorite_search_complete_scroll_unverified",
    "favorite_search_complete_rows_unverified","favorite_search_complete_count_unverified",
    "favorite_search_complete_walker_unavailable",
    "favorite_search_visible_unverified","favorite_search_visible_labels_unverified",
    "favorite_search_open_visible_rows_changed","favorite_search_open_target_unverified",
    "favorite_search_open_label_changed","favorite_search_open_point_unverified",
    "favorite_search_open_dispatch_unconfirmed",
    "favorite_search_open_point_scope_conflict",
    "favorite_search_open_point_row_conflict",
    "favorite_search_open_point_action_conflict",
    "favorite_search_open_point_content_conflict",
    "favorite_search_open_point_container_conflict",
    "favorite_search_open_point_gui_state",
    "favorite_search_open_point_popup_conflict",
    "favorite_search_open_point_provider_conflict",
    "favorite_search_open_point_host_unverified",
    "favorite_search_open_point_disabled",
    "favorite_search_open_point_client_geometry",
    "favorite_search_open_point_msaa_conflict",
    "favorite_search_open_ack_missing",
    "favorite_search_open_cursor_clip_unverified",
    "favorite_search_open_cursor_move_unconfirmed",
    "favorite_search_open_cursor_position_unverified",
    "favorite_search_open_cursor_root_changed",
    "favorite_search_open_cursor_host_changed",
    "favorite_search_open_cursor_hit_changed",
    "favorite_search_open_cursor_input_busy",
    "favorite_search_open_cursor_read_unverified",
    "favorite_search_open_first_click_unconfirmed",
    "favorite_search_open_double_window_unverified",
    "favorite_search_open_double_window_elapsed",
    "favorite_search_open_double_click_unconfirmed",
    "favorite_search_open_first_down_unconfirmed",
    "favorite_search_open_first_up_unconfirmed",
    "favorite_search_open_after_first_changed",
    "favorite_search_open_interclick_root_changed",
    "favorite_search_open_interclick_host_changed",
    "favorite_search_open_interclick_clip_changed",
    "favorite_search_open_interclick_cursor_changed",
    "favorite_search_open_interclick_hit_changed",
    "favorite_search_open_interclick_input_busy",
    "favorite_search_open_interclick_gui_changed",
    "favorite_search_open_interclick_capture_conflict",
    "favorite_search_open_interclick_release_unconfirmed",
    "favorite_search_open_interclick_popup_conflict",
    "favorite_search_open_double_down_unconfirmed",
    "favorite_search_open_double_up_unconfirmed",
    "favorite_search_results_unverified","favorite_search_results_ambiguous",
    "favorite_search_results_changed","favorite_search_label_unverified",
    "favorite_search_window_unverified","favorite_search_window_changed",
    "favorite_search_edit_unverified","favorite_search_native_unverified",
    "favorite_search_native_unconfirmed","favorite_search_query_changed",
    "favorite_search_query_unverified","favorite_search_clear_unconfirmed",
    "favorite_search_relocated_edit_unverified",
    "favorite_search_writer_unverified","favorite_search_focus_unverified",
    "favorite_search_focus_acquisition_unverified","favorite_search_focus_acquisition_unconfirmed",
    "favorite_search_focus_context_unverified","favorite_search_focusability_unverified",
    "favorite_search_focus_modal_unverified","favorite_search_focus_foreign_caret",
    "favorite_search_departed_room_unverified","favorite_search_focus_departed_caret_unverified",
    "favorite_search_focus_departed_caret_other_root",
    "favorite_search_focus_caret_scope_unverified","favorite_search_focus_recovery_pointer_unverified",
    "favorite_search_focus_caret_native_editor","favorite_search_focus_caret_hit_conflict",
    "favorite_search_focus_caret_tree_unverified","favorite_search_focus_caret_slot_conflict",
    "favorite_search_focus_recovery_dispatch_unconfirmed","favorite_search_focus_recovery_postfocus_unverified",
    "favorite_search_focus_native_unverified","favorite_search_focus_foreign_edit",
    "favorite_search_focus_uia_unavailable","favorite_search_focus_password_unverified",
    "favorite_search_focus_membership_unverified","favorite_search_focus_foreign_window",
    "favorite_search_focus_foreign_geometry","favorite_search_focus_compare_failed",
    "favorite_search_focus_ambiguous","favorite_search_focus_root_unverified",
    "favorite_search_focus_target_unverified",
    "favorite_search_native_point_unverified",
    "favorite_search_native_point_state_unverified",
    "favorite_search_native_point_host_unverified",
    "favorite_search_native_point_provider_conflict",
    "favorite_search_native_point_provider_unavailable",
    "favorite_search_native_point_tree_unverified",
    "favorite_search_native_point_overlap",
    "favorite_search_native_point_msaa_conflict",
    "favorite_search_native_point_dispatch_unconfirmed",
    "favorite_search_native_point_postfocus_unverified",
    "favorite_search_focus_role_unverified","favorite_search_setfocus_unsupported",
    "favorite_search_setfocus_failed","favorite_search_postfocus_unverified",
    "favorite_search_predispatch_changed","favorite_search_write_uncertain",
})

def _favorite_native_cause(stage,exc):
    code=getattr(exc,"code",None)
    reason=code if isinstance(code,str) and code in _FAVORITE_NATIVE_CAUSES else "favorite_search_unverified"
    print("KAKAO_APP_FAVORITE native_blocked",stage,reason,flush=True)


def project(frame):
    """Exact-root UIA Name and row geometry only; never skip an unread row."""
    row_count=0
    def fail(code):
        print("KAKAO_APP_ROOMS projection blocked",code,"candidate_rows",row_count,flush=True)
        reject(code)
    if frame.get("_native_view") != "chats":
        fail("app_chat_list_required")
    try:
        edit = ActiveMain._structural_search_edit(frame,recent=True)
    except DesktopError as exc:
        if str(exc)=="search_field_ambiguous":
            fail("app_search_edit_ambiguous")
        raise
    if edit is None:
        fail("app_search_edit_missing")
    state=edit[10]&1536
    if state==1024:
        fail("app_clear_chat_search")
    if state!=512:
        fail("app_search_value_unverified")
    rows = sorted(candidate_result_rows(frame), key=lambda r: (r[2], r[1]))
    row_count=len(rows)
    if not rows or len(rows) > RECENT_CANDIDATE_LIMIT:
        fail("app_recent_rows_unverified")
    names = {v["id"]: v for v in frame.get("names", [])}
    if len(names) != len(frame.get("names", [])):
        fail("app_recent_name_unverified")
    entries = []
    previous_bottom = -1
    _,_,width,height=frame["bounds"]
    for row in rows:
        x,y,w,h=row[1:5]
        if row[2] < previous_bottom or not (0<=x<x+w<=width and 0<=y<y+h<=height):
            fail("app_recent_geometry_unverified")
        previous_bottom = row[2]+row[4]
        evidence=names.get(row[0], {})
        label=evidence.get("name")
        if evidence.get("status")!="read" or evidence.get("source") not in _NAME_SOURCES:
            fail("app_recent_name_unverified")
        name=list_room_title(label,self_badge=bool(row[10]&4096))
        selectable=name is not None
        if not selectable:
            name=unresolved_counted_display_title(label)
        if not name or len(name)>120:
            fail("app_recent_name_unverified")
        entries.append(Entry(tuple(row[1:6]),name,label,selectable))
    print("KAKAO_APP_ROOMS projection verified candidate_rows",row_count,flush=True)
    return tuple(entries)


def composite_row_receipt(entry):
    """Non-title literal evidence; never treat a bare title as a moved room."""
    if not entry.selectable:
        return False
    label=entry.label
    for prefix in ("나와의 채팅, ","오픈채팅, ",""):
        start=prefix+entry.name+", "
        if not label.startswith(start):
            continue
        remainder=label[len(start):]
        first,separator,tail=remainder.partition(", ")
        if prefix=="오픈채팅, " or first.endswith("명") and first[:-1].isdecimal():
            # The member count alone describes the row kind, not its preview.
            if not separator:
                return False
            remainder=tail
        evidence=remainder.strip(" ,\r\n\t")
        # A bare member count supplies type metadata only, not independent
        # non-title conversation evidence. Do not follow a relocation by it.
        return bool(evidence) and not (evidence.endswith("명") and evidence[:-1].isdecimal())
    return False


def exact_recent_target(entries,name,label,geometry):
    """Same live target row, uniquely named, with all projected rows readable."""
    matches=[e for e in entries if e.name==name]
    if len(matches)>1:
        reject("room_ambiguous")
    if len(matches)!=1 or not matches[0].selectable or matches[0].label!=label or matches[0].geometry!=geometry:
        reject("app_room_list_changed")
    return matches[0]


def refreshed_target(prior,fresh,entry):
    """Map a reviewed row to current geometry only by exact composite Name.

    The session's root/process/viewport is unchanged; all rows are still
    read independently. Allow ONLY vertical repositioning of the selected
    row with an unchanged complete Name and unique title in both captures.
    Name-only rows retain the original whole-snapshot guard.
    """
    if prior is None or prior[:3]!=fresh[:3]:
        reject("app_room_list_changed")
    exact_recent_target(prior[-1],entry.name,entry.label,entry.geometry)
    matches=[e for e in fresh[-1] if e.name==entry.name]
    if len(matches)>1:
        reject("room_ambiguous")
    if len(matches)!=1:
        reject("app_room_list_changed")
    candidate=matches[0]
    if (candidate.label!=entry.label or
            candidate.geometry[:1]+candidate.geometry[2:]!=entry.geometry[:1]+entry.geometry[2:] or
            (prior!=fresh and not composite_row_receipt(entry))):
        reject("app_room_list_changed")
    return candidate


@dataclass(frozen=True)
class FavoriteWindow:
    record: dict
    target: Target
    kind: str
    read_only: bool
    # A user explicitly associated the durable favorite ID with a complete
    # recent-row receipt and this exact native window opened after dispatch.
    # This is native identity evidence, not a transferable room token.
    recent_row: bool = False
    # Independently selected, explicitly linked exact composite search
    # row leading back to the already verified same native incarnation.
    search_row: bool = False


@dataclass(frozen=True)
class ExistingFavorite:
    target: Target
    source: Target
    # Opaque, previously displayed complete recent row. Old clients can
    # still confirm the window for reading without authorizing this link.
    recent_ticket: str | None = None
    recent_entry: Entry | None = None


@dataclass(frozen=True)
class FavoriteWriteCandidate:
    search: object
    pin: FavoriteWindow
    target: Target


@dataclass(frozen=True)
class PreparedFavoriteAuto:
    # A transport continuation is not an explicit legacy confirmation.
    search: object


@dataclass(frozen=True)
class OwnedFavoriteQuery:
    search: object
    favorite_id: str
    record: dict
    expiry: float
    room_id: str | None = None
    target: Target | None = None
    # Only an explicitly selected fresh composite raw row may carry a
    # deferred write proof, never an automatic title-only candidate.
    write_kind: str | None = None
    verification: str | None = None


@dataclass
class Session:
    expiry: float
    snapshot: tuple | None = None
    tickets: dict = field(default_factory=dict)
    favorites: dict = field(default_factory=dict)
    favorite_records: dict = field(default_factory=dict)
    kinds: dict = field(default_factory=dict)
    active: tuple | None = None
    ready: bool = False
    # Old exact recent rows are display receipts only until a new explicit
    # row selection fully revalidates the selected composite Name/root.
    revalidate_recent: bool = False
    # One explicit initial status bootstrap per authenticated viewer, never
    # a polling permission or a cached native observation.
    initial_status_consumed: bool = False
    previews: set = field(default_factory=set)
    draft_pending: bool = False
    pending_request: str | None = None
    server_flow_request: str | None = None
    owned_query: OwnedFavoriteQuery | None = None
    favorite_search: tuple | None = None
    favorite_windows: dict = field(default_factory=dict)
    active_window_receipt: tuple | None = None


class AppRooms:
    def __init__(self, current, *, clock=time.monotonic, registry=None):
        self.current=current
        self.clock=clock
        self.sessions={}
        self._favorite_running=False
        self.registry=device_registry if registry is None else registry
        # Favorites belong to the authenticated owner's shared registry,
        # not a browser profile. Remember only exact, positively verified
        # *running* native-window associations in this desktop process.
        # No room token/draft capability or raw result label is shared.
        self._shared_favorite_windows={}

    def _session(self, owner):
        now=self.clock()
        self.sessions={key:s for key,s in self.sessions.items() if s.expiry>=now}
        key=hashlib.sha256(owner.encode()).digest()
        if key not in self.sessions:
            if len(self.sessions)>=64:
                reject("app_rooms_busy")
            self.sessions[key]=Session(now+3600)
        return self.sessions[key]

    def favorite_search_active(self,*,include_owned=False):
        """A manual lease includes split cleanup; interim GET may still read."""
        if self._favorite_running:
            return True
        now=self.clock()
        return any(s.expiry>=now and (s.favorite_search is not None and now<=s.favorite_search[-1] or
                   include_owned and s.owned_query is not None and now<=s.owned_query.expiry)
                   for s in tuple(self.sessions.values()))

    def _expire_favorite_searches(self):
        # Under the desktop transaction only. Expiring an opaque receipt
        # never clicks, types, clears a query or grants a room capability.
        now=self.clock()
        for other in self.sessions.values():
            if other.favorite_search is not None and now>other.favorite_search[-1]:
                other.favorite_search=None
            if other.owned_query is not None and now>other.owned_query.expiry:
                other.owned_query=None

    def _abandon_favorite_for_refresh(self,session,records):
        # Explicit same-session refresh is a choice to leave a pending
        # candidate. Existing-window candidates need NO desktop action.
        # An undispatched search may be cleared only by the existing
        # exact native owned-query verifier, never by its text alone.
        if any(other is not session and other.favorite_search is not None
               for other in self.sessions.values()):
            reject("app_favorite_search_pending")
        previous=session.favorite_search
        if previous is None:
            return
        _,fid,record,receipt,expiry=previous
        if records.get(fid)!=record or self.clock()>expiry:
            reject("app_favorite_search_pending")
        if isinstance(receipt,ExistingFavorite):
            session.favorite_search=None
            return
        if isinstance(receipt,(PreparedFavoriteAuto,FavoriteWriteCandidate)):
            receipt=receipt.search
        from app.uia.favorite_search import SearchReceipt
        if not isinstance(receipt,SearchReceipt):
            reject("app_favorite_search_pending")
        session.favorite_search=None
        session.owned_query=OwnedFavoriteQuery(receipt,fid,record.copy(),expiry)

    @contextmanager
    def _favorite_operation(self):
        # Called only under the shared desktop transaction. Retain the busy
        # receipt even before issuing a candidate or after consuming its
        # nonce, so a restarted local host cannot grant a manual screen mid-work.
        if self._favorite_running:
            reject("app_favorite_search_pending")
        self._favorite_running=True
        try:
            yield
        finally:
            self._favorite_running=False

    def _main(self, authorize, *, activate=False):
        shell=_main_shell(adaptive=True)
        authorize()
        if activate:
            # Explicit user gesture, not an automatic background reactivation.
            try:
                shell_identity(shell.id, focused=True)
            except DesktopError:
                authorize()
                if shell_identity(shell.id)!=shell:
                    reject("app_room_list_changed")
                desktop=self.current.hybrid.desktop
                source=_x11_foreground()
                chosen=_measure("main",None,desktop)
                if chosen.focus.window!=shell.id:
                    reject("app_room_list_changed")
                def preactivation():
                    authorize()
                    if _measure("main",None,desktop)!=chosen or _x11_foreground()!=source:
                        reject("app_room_list_changed")
                _require_control("activate",chosen,source,preactivation)
        shell=shell_identity(shell.id, focused=True)
        active=ActiveMain(shell,authorize,self.current.hybrid.desktop)
        if activate:
            active.ensure_tab("chats")
        return active

    def note_draft_attempt(self,owner):
        session=self._session(owner)
        session.draft_pending=True
        session.server_flow_request=None

    def begin_server_send(self,owner,request_id,focus):
        """Caller holds the desktop transaction and verified room identity."""
        session=self._session(owner)
        if self.favorite_search_active():
            reject("app_favorite_search_pending")
        if any(other.pending_request not in (None,request_id) for other in self.sessions.values()):
            reject("app_recent_send_pending")
        if any(other is not session and other.draft_pending and other.active is not None
               and other.active[1]==focus for other in self.sessions.values()):
            reject("app_recent_draft_pending")
        self.note_draft_attempt(owner)
        session.server_flow_request=request_id
        self.note_send_state(owner,request_id,"dispatching")

    def note_server_send_result(self,owner,request_id,state,*,cleared=False):
        """A read-only receipt must not release an unrelated later draft."""
        session=self._session(owner)
        if session.server_flow_request!=request_id:
            return
        self.note_send_state(owner,request_id,state,attempt=False)
        if state=="outgoing_bubble_verified" or state in {"blocked","already_present"} and cleared:
            session.draft_pending=False
            session.server_flow_request=None

    def note_send_state(self,owner,request_id,state,*,attempt=True):
        session=self._session(owner)
        if not attempt and session.pending_request!=request_id:
            # Request IDs are device-namespaced by the authenticated API;
            # a later session can resolve the identical previously known ID.
            sessions=[other for other in self.sessions.values() if other.pending_request==request_id]
            if not sessions:
                return
            for other in sessions:
                if state=="outgoing_bubble_verified":
                    other.pending_request=None
                    other.draft_pending=False
                elif state in {"blocked","not_dispatched","already_present"}:
                    other.pending_request=None
            return
        if session.pending_request not in (None,request_id):
            return
        if attempt and session.server_flow_request not in (None,request_id):
            session.server_flow_request=None
        if state in {"dispatching","dispatch_unknown","dispatched_unconfirmed","photo_review"}:
            session.pending_request=request_id
        elif state=="outgoing_bubble_verified":
            if session.pending_request in (None,request_id):
                session.pending_request=None
                session.draft_pending=False
        elif state in {"blocked","not_dispatched","already_present"} and session.pending_request==request_id:
            session.pending_request=None

    def _guard_recent_refresh(self,session,authorize,*,allow_owned_candidate=False):
        if self.favorite_search_active() and not (allow_owned_candidate and
                not self._favorite_running and session.favorite_search is not None and
                not any(other is not session and other.favorite_search is not None for other in self.sessions.values())):
            reject("app_favorite_search_pending")
        if session.pending_request is not None or any(
                other is not session and other.pending_request is not None for other in self.sessions.values()):
            reject("app_recent_send_pending")
        # A different active app session may be typing in the same shared
        # native desktop. Compare only its already-known foreground identity;
        # never inspect another room's contents or change its draft.
        other_drafts=[other.active[1] for other in self.sessions.values()
                      if other is not session and other.draft_pending and other.active is not None]
        if other_drafts:
            # Even if the current room's UIA provider is unavailable, the
            # exact known XID may still contain the other session's draft.
            try:
                foreground=_x11_foreground()
            except (DesktopError,OSError,ValueError):
                reject("app_recent_draft_pending")
            if any(focus.window==foreground for focus in other_drafts):
                reject("app_recent_draft_pending")
        if session.draft_pending:
            # Explicit navigation must not discard the only app binding for an
            # uncertain/staged draft. A manual clear can release this guard
            # only after the exact active native Edit is proven empty.
            if session.active is None:
                reject("app_recent_draft_pending")
            focus=session.active[1]
            try:
                if self.current.focus(authorize)!=focus:
                    reject("app_recent_draft_pending")
                self.current.hybrid._snapshot_native_composer(
                    focus,authorize,require="empty",max_attempts=1,allow_focus_recovery=False)
            except (NamedChatError,DesktopError,OSError,ValueError):
                reject("app_recent_draft_pending")
            session.draft_pending=False

    def _refresh_main(self,authorize):
        """Positive inactive main identity, then one guarded activation/raise."""
        desktop=self.current.hybrid.desktop
        authorize()
        source=_x11_foreground()
        chosen=_measure("main",None,desktop)
        if not _installed_main_mapping(chosen) or _measure("main",None,desktop)!=chosen or _x11_foreground()!=source:
            reject("app_main_activation_unverified")
        xid=chosen.focus.window
        if source!=xid:
            def preactivation():
                authorize()
                if _measure("main",None,desktop)!=chosen or _x11_foreground()!=source:
                    reject("app_main_activation_unverified")
            try:
                _require_control("activate",chosen,source,preactivation)
            except DesktopError as exc:
                raise NamedChatError("app_main_activation_unverified") from exc
        def guard():
            authorize()
            observed=_measure("main",None,desktop)
            if (observed.identity()!=chosen.identity() or observed.rect!=chosen.rect or
                    observed.native.rect!=chosen.native.rect or not observed.native.foreground or
                    _x11_foreground()!=xid or not _installed_main_mapping(observed)):
                reject("app_main_activation_unverified")
        guard()
        try:
            if not _require_control("raise",_measure("main",None,desktop),xid,guard):
                reject("app_main_activation_unverified")
        except DesktopError as exc:
            raise NamedChatError("app_main_activation_unverified") from exc
        guard()
        stack=_stacking()
        if xid not in stack or (source!=xid and (source not in stack or stack.index(xid)<=stack.index(source))):
            reject("app_main_activation_unverified")
        shell=shell_identity(xid,focused=True)
        if (shell.id,shell.pid,shell.process_start,shell.title)!=(xid,chosen.focus.pid,chosen.focus.process_start,chosen.focus.title):
            reject("app_main_activation_unverified")
        active=ActiveMain(shell,authorize,desktop)
        active._check_identity((chosen.native.hwnd,chosen.native.pid))
        # No resize recovery on a manual list refresh. Use the existing
        # authenticated one-gesture Chats navigation only if positively signed in.
        active.resizes=2
        if active.view() not in {"friends","chats"}:
            reject("app_chat_list_required")
        active.ensure_tab("chats")
        guard()
        return active

    @staticmethod
    def _snapshot(active):
        frame=active.snapshot_names()
        rows=project(frame)
        return frame,(active.shell,active.identity,active.geometry,rows)

    @staticmethod
    def _wire(ticket,entry,entries,favorite,*,valid=True):
        # UIA provides no durable room identifier. Do not guess that a
        # same-title group/direct row is equivalent to another occurrence.
        return {"id":ticket,"name":entry.name,"label":entry.label,"favorite":favorite,
                "can_open":valid and entry.selectable and sum(e.name==entry.name for e in entries)==1}

    @staticmethod
    def _initial_status_result(state,reason=None,recent=None):
        result={"initial_recent_state":state}
        if reason is not None:
            result["initial_recent_reason"]=reason
        if state=="ready":
            result["initial_recent"]=recent
        return result

    def _initial_status_consumed(self,session):
        return bool(session.initial_status_consumed or session.snapshot is not None or session.tickets or
                    session.ready or session.revalidate_recent or session.active is not None)

    def complete_initial_status(self,owner,authorize,*,result=None,refresh_guard=None):
        """Consume first positively verified login even when fast read was unavailable."""
        with desktop_transaction(timeout=.3):
            authorize()
            session=self._session(owner)
            if self._initial_status_consumed(session):
                session.initial_status_consumed=True
                return self._initial_status_result("consumed")
            session.initial_status_consumed=True
            if result is not None and result.get("initial_recent_state")=="blocked":
                return result
            try:
                if refresh_guard is not None:
                    refresh_guard()
                authorize()
                self._expire_favorite_searches()
                if self.favorite_search_active(include_owned=True) or session.owned_query is not None:
                    reject("app_favorite_search_pending")
                if session.draft_pending:
                    reject("app_recent_draft_pending")
                self._guard_recent_refresh(session,authorize)
            except (NamedChatError,DesktopError,OSError,ValueError) as exc:
                authorize()
                return self._initial_status_result("blocked",_safe_list_reason(exc))
            return result or self._initial_status_result("fallback")

    def capture_initial_recent(self,owner,target,authorize,*,principal=None,refresh_guard=None):
        """Read two exact Chats snapshots in the status transaction, without native actions.

        Called only after the account probe has excluded the protected login
        form and measured the same actual foreground main Native target. A
        regular status poll never calls this. No previous-session snapshot,
        query clearing, tab switch or foreground/raise command is permitted.
        """
        started=time.monotonic()
        phase="eligibility"
        def mark(name):
            nonlocal started
            now=time.monotonic()
            print("KAKAO_APP_BOOTSTRAP_LATENCY",name,int((now-started)*1000),flush=True)
            started=now
        def end(state,reason=None,recent=None):
            print("KAKAO_APP_BOOTSTRAP",state,phase,reason or "none",flush=True)
            return self._initial_status_result(state,reason,recent)
        def protected(session):
            if refresh_guard is not None:
                refresh_guard()
            authorize()
            self._expire_favorite_searches()
            if self.favorite_search_active(include_owned=True) or session.owned_query is not None:
                reject("app_favorite_search_pending")
            if session.draft_pending:
                reject("app_recent_draft_pending")
            self._guard_recent_refresh(session,authorize)
        with desktop_transaction(timeout=.3):
            authorize()
            session=self._session(owner)
            if self._initial_status_consumed(session):
                session.initial_status_consumed=True
                return end("consumed")
            try:
                protected(session)
                desktop=self.current.hybrid.desktop
                if (not isinstance(target,Target) or target.scope!="main" or not target.native.foreground or
                        not _installed_main_mapping(target) or _x11_foreground()!=target.focus.window):
                    return end("fallback")
                # Active and topmost are independent facts. Never raise a
                # covered/reordered main on this read-only fast path.
                stack=_stacking()
                if not stack or stack[-1]!=target.focus.window:
                    return end("fallback")
                shell=shell_identity(target.focus.window,focused=True)
                if (shell.id,shell.pid,shell.process_start,shell.title)!=(target.focus.window,target.focus.pid,
                        target.focus.process_start,target.focus.title):
                    return end("blocked","app_room_list_changed")
                active=ActiveMain(shell,authorize,desktop)
                active._check_identity((target.native.hwnd,target.native.pid))
                if active.geometry!=target.rect:
                    return end("blocked","app_room_list_changed")
                def capture():
                    # Native mode refuses non-Chats and uncertain/nonempty
                    # search state *before* collecting any private row Names.
                    data=active.snapshot_recent_names()
                    return (active.shell,active.identity,active.geometry,project(data))
                mark("eligibility")
                phase="first_snapshot"
                first=capture();mark(phase)
                phase="second_snapshot"
                protected(session)
                second=capture();mark(phase)
                phase="final_identity"
                protected(session)
                if (first!=second or _measure("main",None,desktop)!=target or not _installed_main_mapping(target) or
                        _stacking()!=stack or _x11_foreground()!=target.focus.window):
                    reject("app_room_list_changed")
                protected(session)
                mark(phase)
                phase="publication"
                records=self.registry.list_favorites(principal)
                authorize()
                receipt=self._publish_recent(session,first,records,authorize)
                session.initial_status_consumed=True
                mark(phase)
                return end("ready",recent=receipt)
            except (NamedChatError,DesktopError,OSError,ValueError,KeyError,TypeError) as exc:
                authorize()
                code=getattr(exc,"code",str(exc))
                # Only a pre-dispatch unavailable/other Chats tab observation
                # may use the existing standard initial refresh. A known
                # nonempty query, changed proof, guard or later failed sample
                # never earns an automatic second attempt.
                if phase=="first_snapshot" and code in {"initial_recent_not_chats","initial_recent_search_unverified",
                        "navigation_uia_unavailable","app_chat_list_required","app_search_edit_missing"}:
                    return end("fallback")
                return end("blocked",_safe_list_reason(exc))

    def list(self,owner,authorize,*,principal=None,foreground_only=False,refresh=False,refresh_guard=None):
        with desktop_transaction(timeout=5):
            authorize()
            session=self._session(owner)
            session.ready=False
            session.revalidate_recent=False
            records=self.registry.list_favorites(principal)
            self._expire_favorite_searches()
            if self.favorite_search_active() and (not refresh or session.favorite_search is None or
                    any(other is not session and other.favorite_search is not None for other in self.sessions.values())):
                reject("app_favorite_search_pending")
            # Any observation invalidates the old list action proof on failure.
            # A read-only GET is not a request to leave the selected chat.
            if refresh:
                session.initial_status_consumed=True
                try:
                    if refresh_guard is not None:
                        refresh_guard()
                    self._guard_recent_refresh(session,authorize,allow_owned_candidate=True)
                    self._abandon_favorite_for_refresh(session,{r["id"]:r for r in records})
                except Exception:
                    # Invalidate only list capabilities, including an
                    # authorization/backend failure; preserve room and draft.
                    session.ready=False
                    session.snapshot=None
                    session.tickets.clear()
                    session.favorites.clear()
                    session.favorite_records.clear()
                    session.kinds.clear()
                    raise
                session.active=None
                session.previews.clear()
            session.ready=False
            stage="main"
            try:
                # GET (including legacy foreground_only flag) is read-only.
                # Only explicit authenticated POST /rooms/refresh can activate.
                active=self._refresh_main(authorize) if refresh else self._main(authorize,activate=False)
                if refresh and session.owned_query:
                    from app.uia.favorite_search import clear_search
                    owned=session.owned_query
                    if (self.clock()<=owned.expiry and
                            {r["id"]:r for r in records}.get(owned.favorite_id)==owned.record):
                        # Consume before the possible native clear; never
                        # replay an uncertain mutation automatically.
                        session.owned_query=None
                        clear_search(active,self.current.hybrid,owned.search)
                    else:
                        session.owned_query=None
                stage="first"
                try:
                    _,snapshot=self._snapshot(active)
                except NamedChatError as exc:
                    if not refresh or exc.code!="app_search_edit_missing":
                        raise
                    # The initial exact-root Name capture positively proved
                    # the Chats panel, but there was no structural search Edit.
                    # A normal Kakao list may have its search field collapsed.
                    # Reveal it once using the existing guarded public shortcut.
                    # Never type, clear, resize, click a row, or retry the shortcut.
                    stage="reveal_search"
                    baseline=(active.shell,active.identity,active.geometry)
                    print("KAKAO_APP_ROOMS reveal_search requested",flush=True)
                    active._request_search_focus()
                    stage="revealed_first"
                    # One native action may reveal the Edit asynchronously.
                    # Observe only the same verified root, at most three
                    # fresh captures. Any state other than still-missing
                    # (including nonempty/unknown/ambiguous) aborts at once.
                    for attempt in range(3):
                        if (active.shell,active.identity,active.geometry)!=baseline:
                            reject("app_room_list_changed")
                        try:
                            _,snapshot=self._snapshot(active)
                        except NamedChatError as delayed:
                            if (active.shell,active.identity,active.geometry)!=baseline:
                                reject("app_room_list_changed")
                            if delayed.code!="app_search_edit_missing" or attempt==2:
                                raise
                            time.sleep(.15)
                            continue
                        if snapshot[:3]!=baseline:
                            reject("app_room_list_changed")
                        break
                    print("KAKAO_APP_ROOMS reveal_search verified",flush=True)
                stage="second"
                _,second=self._snapshot(active)
                stage="compare"
                if snapshot!=second:
                    reject("app_room_list_changed")
            except (NamedChatError,DesktopError,OSError,ValueError) as exc:
                reason=_safe_list_reason(exc)
                print("KAKAO_APP_ROOMS list blocked",stage,reason,flush=True)
                # A registered device's saved preferences remain available
                # for deletion when native list evidence is unavailable.
                # No old ticket, inferred name, or guessed room is actionable.
                authorize()
                session.snapshot=None
                session.tickets={}
                session.favorites={}
                session.favorite_records={}
                session.kinds={}
                stale=[{"id":r["id"],"favorite_id":r["id"],"name":r["name"],
                        "label":r["name"],"kind":r["kind"],"favorite":True,"can_open":False} for r in records]
                return {"state":"recent","list_state":"unverified","list_reason":reason,
                        "rooms":[],"favorites":stale,"favorite_scope":"shared"}
            return self._publish_recent(session,snapshot,records,authorize)

    def _publish_recent(self,session,snapshot,records,authorize):
        if session.snapshot!=snapshot:
            # Preserve exact transient bindings across unrelated list
            # changes. A previously bound favorite can remain outside
            # the displayed five ONLY while its same complete row is visible.
            # A vanished, changed or duplicate row still needs rebind.
            prior=session.snapshot
            kept={}
            durable_ids={r["id"] for r in records}
            bound={ticket for fid,ticket in session.favorites.items() if fid in durable_ids}
            if prior is not None and prior[:3]==snapshot[:3]:
                for ticket,entry in session.tickets.items():
                    try:
                        candidate=refreshed_target(prior,snapshot,entry)
                    except NamedChatError:
                        continue
                    if candidate in snapshot[-1][:RECENT_VISIBLE_LIMIT] or ticket in bound:
                        kept[ticket]=candidate
            session.tickets=kept
            session.favorites={fid:ticket for fid,ticket in session.favorites.items() if ticket in kept}
            session.kinds={ticket:kind for ticket,kind in session.kinds.items() if ticket in kept}
            session.snapshot=snapshot
        entries=snapshot[-1]
        session.ready=True
        session.revalidate_recent=False
        for entry in entries[:RECENT_VISIBLE_LIMIT]:
            if entry not in session.tickets.values():
                session.tickets[secrets.token_urlsafe(24)]=entry
        durable={record["id"]:record for record in records}
        # Drop bindings if another request removed a durable preference.
        session.favorites={fid:ticket for fid,ticket in session.favorites.items()
                           if fid in durable and ticket in session.tickets}
        session.favorite_records={fid:record for fid,record in session.favorite_records.items()
                                  if fid in session.favorites and durable.get(fid)==record}
        by_ticket={ticket:fid for fid,ticket in session.favorites.items()}
        recent=[]
        for entry in entries[:RECENT_VISIBLE_LIMIT]:
            for ticket,value in session.tickets.items():
                if value==entry:
                    fid=by_ticket.get(ticket)
                    recent.append({**self._wire(ticket,entry,entries,fid is not None),
                                   **({"favorite_id":fid} if fid is not None else {})})
        favorites=[]
        for fid,record in durable.items():
            ticket=session.favorites.get(fid)
            entry=session.tickets.get(ticket)
            valid=(entry is not None and entry.selectable and entry.name==record["name"] and
                   sum(e.name==entry.name for e in entries)==1)
            # Do not preserve or return a stale private preview. The
            # durable entry is only the user's explicitly saved label.
            favorites.append({"id":fid,"favorite_id":fid,"name":record["name"],
                              "label":record["name"],"kind":record["kind"],
                              "favorite":True,"can_open":valid})
        authorize()
        print("KAKAO_APP_ROOMS list verified visible_rows",len(entries),"recent_rows",len(recent),flush=True)
        return {"state":"recent","list_state":"read","rooms":recent,"favorites":favorites,"favorite_scope":"shared"}

    def action(self,owner,action,ticket,authorize,*,principal=None,favorite_id=None,refresh_guard=None):
        if action in {"favorite_open","favorite_open_auto","favorite_prepare_auto","favorite_select_auto","favorite_cleanup_auto","favorite_bind_search","favorite_confirm_write","favorite_select_write","favorite_cleanup_write",
                      "favorite_confirm","favorite_confirm_visible","favorite_confirm_existing","favorite_cancel"}:
            try:
                result=self._favorite_action(owner,action,ticket,authorize,principal=principal,
                                             favorite_id=favorite_id,refresh_guard=refresh_guard)
            except (NamedChatError,DesktopError,OSError,ValueError) as exc:
                print("KAKAO_APP_FAVORITE blocked",action,_safe_list_reason(exc),flush=True)
                raise
            # All these values are fixed server state/phase/reason enums.
            # Never emit titles, raw provider labels, nonce, room_id or query.
            print("KAKAO_APP_FAVORITE result",action,result["state"],
                  result.get("stage","complete"),result.get("reason","verified"),flush=True)
            return result
        kind=action if action in {"open","favorite","unfavorite","rebind","favorite_open_recent"} else "unknown"
        try:
            result=self._action(owner,action,ticket,authorize,principal=principal,favorite_id=favorite_id,
                                refresh_guard=refresh_guard)
            print("KAKAO_APP_ROOMS action verified",kind,flush=True)
            return result
        except (NamedChatError,DesktopError,OSError,ValueError) as exc:
            print("KAKAO_APP_ROOMS action blocked",kind,_safe_list_reason(exc),flush=True)
            raise

    def _invalidate_list(self,session):
        session.ready=False
        session.revalidate_recent=False
        session.snapshot=None
        session.tickets.clear()
        session.kinds.clear()
        session.favorites.clear()
        session.favorite_records.clear()

    @staticmethod
    def _recent_revalidation_receipt(session):
        """Retain only previously displayed composite rows, never action rights."""
        if (not (session.ready or session.revalidate_recent) or
                session.snapshot is None):
            return None
        entries=session.snapshot[-1]
        tickets={ticket:entry for ticket,entry in session.tickets.items()
                 if entry in entries[:RECENT_VISIBLE_LIMIT] and composite_row_receipt(entry) and
                 sum(other.name==entry.name for other in entries)==1}
        if not tickets:
            return None
        favorites={fid:ticket for fid,ticket in session.favorites.items() if ticket in tickets}
        kinds={ticket:kind for ticket,kind in session.kinds.items() if ticket in tickets}
        records={fid:record.copy() for fid,record in session.favorite_records.items() if fid in favorites}
        return session.snapshot,tickets,kinds,favorites,records

    @staticmethod
    def _retain_recent_revalidation(session,receipt):
        if receipt is None:
            return False
        session.snapshot,session.tickets,session.kinds,session.favorites,session.favorite_records=receipt
        session.ready=False
        session.revalidate_recent=True
        return True

    def _favorite_guard(self,session,authorize,refresh_guard):
        authorize()
        if refresh_guard is None:
            reject("app_recent_manual_active")
        refresh_guard()
        # Unlike ordinary recent refresh, a multi-window favorite operation
        # must not leave any outstanding draft from any registered session.
        if any(s.pending_request is not None for s in self.sessions.values()):
            reject("app_recent_send_pending")
        if any(s.draft_pending for s in self.sessions.values()):
            reject("app_recent_draft_pending")
        if isinstance(getattr(self.current,"_recovery_rooms",None),set) and self.current._recovery_rooms:
            reject("app_recent_draft_pending")
        drafts=getattr(self.current,"_drafts",{})
        if isinstance(drafts,dict) and any(value is not None for value in drafts.values()):
            # A staged developer/native draft may be in a background room;
            # do not inspect or leave it on a multi-window operation.
            reject("app_recent_draft_pending")

    def _empty_foreground(self,authorize):
        desktop=self.current.hybrid.desktop
        source=_x11_foreground()
        main=_measure("main",None,desktop)
        if source==main.focus.window:
            if not main.native.foreground:
                reject("app_main_activation_unverified")
            return
        focus=self.current.focus(authorize)
        if focus.window!=source:
            reject("app_recent_draft_pending")
        self.current.hybrid._snapshot_native_composer(
            focus,authorize,require="empty",max_attempts=1,allow_focus_recovery=False)

    def _favorite_main_source(self,main,authorize):
        """Record the exact verified main we intentionally brought forward."""
        main.guard()
        source=_measure("main",None,self.current.hybrid.desktop)
        shell=main.shell
        if (source.scope!="main" or not source.native.foreground or source.rect!=main.geometry or
                (source.focus.window,source.focus.pid,source.focus.process_start,source.focus.title)!=
                (shell.id,shell.pid,shell.process_start,shell.title) or
                (source.native.hwnd,source.native.pid)!=main.identity or not _installed_main_mapping(source)):
            reject("app_main_activation_unverified")
        main.guard()
        return source

    def _favorite_reactivate(self,target,authorize,*,source_target=None,operation_guard=None):
        desktop=self.current.hybrid.desktop
        source=_x11_foreground()
        def sample():
            authorize()
            if operation_guard is not None:
                operation_guard()
            observed=_measure("room",target.focus.title,desktop)
            if (observed.identity()!=target.identity() or observed.rect!=target.rect or
                    observed.native.rect!=target.native.rect or not _installed_main_mapping(observed)):
                reject("app_favorite_room_changed")
            return observed
        before=sample()
        if source!=target.focus.window:
            def preactivate():
                if sample()!=before or _x11_foreground()!=source:
                    reject("app_favorite_room_changed")
                if source_target is not None and (source_target.scope not in {"main","room"} or
                        source_target.focus.window!=source or not source_target.native.foreground or
                        _measure(source_target.scope,source_target.focus.title if source_target.scope=="room" else None,
                                 desktop)!=source_target or not _installed_main_mapping(source_target)):
                    reject("app_favorite_room_changed")
            _require_control("activate",before,source,preactivate)
        active=sample()
        def guard():
            if sample()!=active or not active.native.foreground or _x11_foreground()!=target.focus.window:
                reject("app_favorite_room_changed")
        guard()
        _require_control("raise",active,target.focus.window,guard)
        guard()
        stack=_stacking()
        if target.focus.window not in stack or (source!=target.focus.window and
                (source not in stack or stack.index(target.focus.window)<=stack.index(source))):
            reject("app_favorite_room_changed")
        self.current.hybrid._guard_room(target.focus,authorize)

    @staticmethod
    def _same_instance(first,second):
        return (first.focus.pid,first.focus.process_start,first.native.pid,first.native.process_start)==(
                second.focus.pid,second.focus.process_start,second.native.pid,second.native.process_start)

    def _favorite_departed_room(self,session,records,authorize):
        """One-operation receipt of the exact favorite room we are leaving.

        The source is an existing *current* favorite token and previous
        complete native-window pin of this registered viewer, not any
        same-title background window. A read-only source is not edited or
        closed by a main activation/search, so do not demand its composer
        Value provider just to switch away. All shared pending/draft/screen
        guards still run before this receipt and each actual operation.
        """
        if not session.active or not session.favorite_windows:
            return None
        focus=session.active[1]
        candidates=[pin for fid,pin in session.favorite_windows.items()
                    if records.get(fid)==pin.record and pin.target.focus==focus]
        if len(candidates)!=1 or _x11_foreground()!=focus.window:
            return None
        pin=candidates[0]
        authorize()
        observed=self._favorite_existing_target(pin.record,authorize)
        if (observed is None or observed.identity()!=pin.target.identity() or
                not observed.native.foreground or self.current.focus(authorize)!=focus):
            reject("app_favorite_room_changed")
        readonly=(len(session.active)==3 and session.active[2]=="read_only" and pin.read_only)
        return observed,readonly

    def _favorite_existing_target(self,record,authorize):
        """Read ONLY identity of a unique existing window, not its content."""
        authorize()
        desktop=self.current.hybrid.desktop
        try:
            target=_measure("room",record["name"],desktop)
        except RoomTargetError as exc:
            if exc.code=="room_not_found":
                return None
            # A same-title duplicate/unavailable inventory is not a safe
            # activation target, nor permission for a blind search retry.
            if exc.code=="room_ambiguous":
                reject("app_favorite_search_ambiguous")
            raise
        main=_measure("main",None,desktop)
        if (target.scope!="room" or target.focus.title!=record["name"] or
                not self._same_instance(main,target) or
                not _installed_main_mapping(main) or not _installed_main_mapping(target) or
                _measure("room",record["name"],desktop)!=target):
            reject("app_favorite_room_changed")
        authorize()
        return target

    def _favorite_closed_inventory(self,record,pins,authorize):
        """Independent exact managed-window absence; never activates/reads a room."""
        desktop=self.current.hybrid.desktop
        deadline=time.monotonic()+5
        old_ids={pin.target.focus.window for pin in pins}
        def stop(reason):
            # Fixed diagnostic only: no title, ID or private Name.
            print("KAKAO_APP_FAVORITE closed_inventory",reason,flush=True)
            return False
        try:
            authorize()
            main=_measure("main",None,desktop)
            source=self._favorite_source(main,authorize)
            if (not isinstance(main,Target) or main.scope!="main" or
                    not _installed_main_mapping(main) or not source.native.foreground or
                    not self._same_instance(main,source)):
                return stop("main_source_unverified")
            def snapshot():
                authorize()
                ids=_client_ids(deadline)
                stack=tuple(_stacking())
                if not ids or len(ids)!=len(set(ids)) or set(ids)!=set(stack):
                    raise RoomTargetError("room_lookup_unavailable")
                names={xid:_window_title(xid,deadline) for xid in ids}
                if any(not isinstance(name,str) or not name for name in names.values()):
                    raise RoomTargetError("room_lookup_unavailable")
                if set(_client_ids(deadline))!=set(ids) or tuple(_stacking())!=stack:
                    raise RoomTargetError("room_lookup_unavailable")
                return names,stack
            first=snapshot()
            if any(xid in first[0] or xid in first[1] for xid in old_ids):
                return stop("old_pin_present")
            if record["name"] in first[0].values():
                return stop("exact_title_present")
            if (main.focus.window not in first[0] or source.focus.window not in first[0] or
                    _x11_foreground()!=source.focus.window):
                return stop("main_source_unverified")
            second=snapshot()
            if first!=second or _measure("main",None,desktop)!=main or self._favorite_source(main,authorize)!=source:
                return stop("inventory_changed")
            if time.monotonic()>deadline:
                return stop("inventory_timeout")
            authorize()
            print("KAKAO_APP_FAVORITE closed_inventory verified_absent",flush=True)
            return True
        except (NamedChatError,DesktopError,OSError,ValueError):
            authorize()
            return stop("inventory_unverified")

    def _favorite_target_for_auto_open(self,record,authorize):
        """Fallback only from a read-only preflight; never after dispatch."""
        fid=record["id"]
        pins=[session.favorite_windows[fid] for session in self.sessions.values() if fid in session.favorite_windows]
        shared=self._shared_favorite_windows.get(fid)
        if shared is not None:
            pins.append(shared)
        try:
            target=self._favorite_existing_target(record,authorize)
        except (NamedChatError,DesktopError,OSError,ValueError) as exc:
            code=getattr(exc,"code",None)
            if not pins or code in {"app_favorite_search_ambiguous","room_ambiguous","invalid_room_name","room_unverified",
                        "app_favorite_deadline","room_queue_timeout"}:
                raise
            authorize()
            if not self._favorite_closed_inventory(record,pins,authorize):
                reject("app_favorite_room_changed")
            return None
        # Ordinary unpinned exact room_not_found already used a stable
        # managed client-list scan. A historic pin must independently prove
        # its old XID is actually gone, rather than renamed or minimized.
        if target is None and pins and not self._favorite_closed_inventory(record,pins,authorize):
            reject("app_favorite_room_changed")
        return target

    def _favorite_source(self,target,authorize):
        """An exact foreground Kakao root from the same verified instance."""
        authorize()
        desktop=self.current.hybrid.desktop
        source_id=_x11_foreground()
        main=_measure("main",None,desktop)
        if main.focus.window==source_id:
            source=main
        else:
            focus=self.current.focus(authorize)
            if focus.window!=source_id:
                reject("app_favorite_room_changed")
            source=_measure("room",focus.title,desktop)
            if source.focus!=focus:
                reject("app_favorite_room_changed")
        if (not source.native.foreground or source.focus.window!=source_id or
                not self._same_instance(main,source) or not self._same_instance(target,source) or
                not _installed_main_mapping(source) or not _installed_main_mapping(main) or
                _x11_foreground()!=source_id):
            reject("app_favorite_room_changed")
        return source

    @staticmethod
    def _favorite_pin_kind(record,kind,read_only,linked_row):
        if kind=="unknown":
            return (record["kind"]=="unknown" if linked_row else read_only)
        return kind in {"one_to_one","group","self"} and record["kind"] in {"unknown",kind}

    @staticmethod
    def _favorite_write_evidence(pin):
        if not isinstance(pin,FavoriteWindow):
            return None
        if pin.recent_row:
            return "exact_recent_row"
        if pin.search_row:
            return "exact_search_row"
        return None

    @staticmethod
    def _matching_favorite_pin(pin,record,target):
        # Geometry/foreground may change when the verified room moves or
        # goes behind another window. Both native identity namespaces,
        # exact stored record (including kind and opaque durable ID), title,
        # and typed evidence must survive; title alone is never a match.
        return (isinstance(pin,FavoriteWindow) and isinstance(pin.target,Target) and
                isinstance(target,Target) and pin.target.scope==target.scope=="room" and pin.target.native.foreground and
                pin.record==record and pin.target.focus.title==target.focus.title==record["name"] and
                pin.target.identity()==target.identity() and
                AppRooms._favorite_pin_kind(record,pin.kind,pin.read_only,pin.recent_row or pin.search_row))

    def _remember_favorite_window(self,session,record,target,kind,read_only,*,recent_row=False,search_row=False):
        # A pin is ephemeral native evidence, never a durable title-only
        # rebind. A positively verified prior open/explicit user selection
        # may survive a browser reconnect but not a new native incarnation.
        if (isinstance(target,Target) and target.scope=="room" and target.native.foreground and
                target.focus.title==record["name"] and
                self._favorite_pin_kind(record,kind,read_only,recent_row or search_row)):
            fid=record["id"]
            previous=self._shared_favorite_windows.get(fid)
            if previous is not None:
                if not self._matching_favorite_pin(previous,record,target):
                    # A later explicit verified association supersedes all
                    # older local pins for the same durable favorite ID.
                    self._forget_favorite_window(fid)
                else:
                    if previous.kind!="unknown":
                        if kind!="unknown" and kind!=previous.kind:
                            self._forget_favorite_window(fid)
                            return False
                        # A missing current type does not erase a prior
                        # positive type on the same native incarnation.
                        kind=previous.kind
                    # A weaker observation of the very same exact
                    # incarnation does not discard the previous explicit
                    # recent-row proof. It does not transfer any room token.
                    recent_row=recent_row or previous.recent_row
                    search_row=search_row or previous.search_row
            session.favorite_windows.pop(fid,None)
            while len(session.favorite_windows)>=20:
                session.favorite_windows.pop(next(iter(session.favorite_windows)))
            session.favorite_windows[fid]=FavoriteWindow(record.copy(),target,kind,read_only,recent_row,search_row)
            self._shared_favorite_windows.pop(fid,None)
            # Bounded to allow old imported registries but never an
            # unbounded store. All entries are memory-only; they share
            # native identity evidence only. A fresh room token
            # still needs every current guard; only exact recent-row
            # association evidence can support a new writable token.
            while len(self._shared_favorite_windows)>=64:
                self._shared_favorite_windows.pop(next(iter(self._shared_favorite_windows)))
            self._shared_favorite_windows[fid]=FavoriteWindow(record.copy(),target,kind,True,recent_row,search_row)
            return True
        return False

    def _forget_favorite_window(self,fid):
        self._shared_favorite_windows.pop(fid,None)
        for other in self.sessions.values():
            other.favorite_windows.pop(fid,None)

    def _invalidate_all_room_bindings(self):
        for other in self.sessions.values():
            self._invalidate_list(other)
            other.active=None
            other.active_window_receipt=None
            other.previews.clear()
            if other.owned_query is not None and other.owned_query.room_id is not None:
                # Unrelated navigation invalidates the pending room/write
                # continuation. Only the exact prior query can remain for
                # explicit refresh during its original bounded lifetime;
                # no new room can inherit the cleanup/write authority.
                q=other.owned_query
                other.owned_query=OwnedFavoriteQuery(q.search,q.favorite_id,q.record,q.expiry)

    def _favorite_topmost(self,target,source,authorize):
        """Independently reject any viewable overlapping window above room.

        A native activation receipt alone is not a z-order observation.
        Hidden/minimized EWMH entries or non-overlapping top panels do not
        cover this room; unknown mapping/geometry is not proof of visibility.
        This is only X11 observation, never an X11 action.
        """
        authorize()
        stack=_stacking()
        xid=target.focus.window
        if xid not in stack or (source.focus.window!=xid and
                (source.focus.window not in stack or stack.index(xid)<=stack.index(source.focus.window))):
            reject("app_favorite_room_changed")
        x,y,w,h=target.rect
        above=stack[stack.index(xid)+1:]
        if len(above)>8:
            reject("app_favorite_room_changed")
        for other in above:
            authorize()
            raw=_run("env","LC_ALL=C","xwininfo","-id",hex(other),timeout=1)
            states=re.findall(rb"^\s*Map State:\s*(IsViewable|IsUnMapped|IsUnviewable)\s*$",raw,re.M)
            if len(states)!=1:
                reject("app_favorite_room_changed")
            if states[0]==b"IsViewable":
                geometry=self.current.hybrid.desktop.window_geometry(other)
                ox,oy,ow,oh=(geometry[key] for key in ("x","y","width","height"))
                if (any(type(v) is not int for v in (ox,oy,ow,oh)) or ow<=0 or oh<=0 or
                        x<ox+ow and ox<x+w and y<oy+oh and oy<y+h):
                    reject("app_favorite_room_changed")
        if _stacking()!=stack or _x11_foreground()!=xid:
            reject("app_favorite_room_changed")
        authorize()

    def _reuse_favorite(self,session,record,target,source,authorize,refresh_guard,principal,*,pin=None,shared=False):
        """One native return to the exact existing window; no search or send.

        A cached pin is from an explicitly verified prior open. A different
        registered viewer revalidates shared exact native proof and gets
        a new token in its own session. Search/visible/existing candidate
        associations stay read-only across sessions; a prior explicit
        exact recent-row association can prove a fresh writable room.
        Without either proof the operator must confirm this candidate.
        """
        fid=record["id"]
        desktop=self.current.hybrid.desktop
        shared_pin=self._shared_favorite_windows.get(fid)
        def permitted():
            self._favorite_guard(session,authorize,refresh_guard)
            records={r["id"]:r for r in self.registry.list_favorites(principal)}
            if records.get(fid)!=record or sum(r["name"]==record["name"] for r in records.values())!=1:
                reject("app_favorite_rebind_unverified")
            if shared:
                if pin is None or not pin.read_only or self._shared_favorite_windows.get(fid)!=pin:
                    reject("app_favorite_room_changed")
            elif pin is not None and session.favorite_windows.get(fid)!=pin:
                reject("app_favorite_room_changed")
            if (self._shared_favorite_windows.get(fid)!=shared_pin or
                    shared_pin is not None and
                    (not shared_pin.read_only or not self._matching_favorite_pin(shared_pin,record,target))):
                reject("app_favorite_room_changed")
        def measured():
            permitted()
            # _measure independently proves unique exact native identity
            # and geometry. The already pinned target binds the main process
            # generation; no repeated background main scan for each read.
            actual=_measure("room",record["name"],desktop)
            if (actual.identity()!=target.identity() or not actual.native.foreground or
                    not _installed_main_mapping(actual)):
                reject("app_favorite_room_changed")
            return actual
        try:
            permitted()
            if self._favorite_existing_target(record,authorize)!=target or self._favorite_source(target,authorize)!=source:
                reject("app_favorite_room_changed")
            if pin is not None and not self._matching_favorite_pin(pin,record,target):
                reject("app_favorite_room_changed")
            # No source composer inspection: a native window switch does
            # not clear/discard its draft. The shared permission guard
            # refuses any staged/pending input/send/manual-viewer activity.
            retained_recent=self._recent_revalidation_receipt(session) if pin is not None else None
            self._invalidate_all_room_bindings()
            self._favorite_reactivate(target,authorize,source_target=source,operation_guard=permitted)
            active=measured()
            if active.rect!=target.rect or active.native.rect!=target.native.rect:
                reject("app_favorite_room_changed")
            # A freshly confirmed unlinked window must first prove it
            # actually is a chat, not an arbitrary same-title popup.
            # Missing List/Document structure in Wine may be resolved by
            # positively scoped native conversation rows, independent of
            # complete message-body readability. An exact repeated raw
            # parent Name or independently proven media-only association
            # corroborates chat structure but never parsed content or write
            # rights. _finish_open still verifies the same actual painted
            # room; type, foreground/stack and ownership fences remain.
            if pin is None:
                from app.history import visible_bubbles
                current=measured()
                structure=_run("wine","/opt/kakao/kakao-accessibility.exe","probe_room_structure",target.focus.title,
                               expected_xid=target.focus.window,timeout=3).strip()
                if measured()!=current:
                    reject("app_favorite_room_changed")
                if structure!=b"room_structure verified":
                    bubbles=visible_bubbles.capture(self.current.hybrid,target.focus.title,permitted,
                                                    expected_focus=target.focus)
                    evidence=visible_bubbles.existing_room_structure_evidence(bubbles,target.focus.title)
                    if evidence is None:
                        reject("app_favorite_open_unconfirmed")
                    measured()
                    print("KAKAO_APP_FAVORITE existing_window_structure",evidence,flush=True)
            # Positive previous pin or independently verified chat structure,
            # then the usual painted-bubble/room-kind verification.
            result=self.current._finish_open(target.focus,permitted,**({"allow_native_display":True} if pin is not None else {}))
            # Only a prior positive exact native pin may survive a current
            # rendering failure. A fresh unlinked same-title window still
            # requires the original positive structure/render evidence.
            # A fallback is strictly read-only, independent of old write
            # association. No bubble body or kind is synthesized.
            partial=(pin is not None and result.get("state")=="opened_render_unconfirmed" and
                     result.get("reason")!="render_window_changed" and
                     (result.get("native_display_verified") is True or
                      result.get("room_kind_source")=="metadata_missing" or
                      (result.get("room_kind"),result.get("room_kind_source")) in _VERIFIED_KINDS))
            if result.get("state")!="opened" and not partial:
                reject("app_favorite_open_unconfirmed")
            kind,kind_source=result.get("room_kind"),result.get("room_kind_source")
            verified=kind if (kind,kind_source) in _VERIFIED_KINDS else "unknown"
            missing=kind=="unknown" and kind_source=="metadata_missing"
            if (not missing and verified=="unknown" or
                    verified!="unknown" and record["kind"] not in {"unknown",verified} or
                    pin is not None and pin.kind!="unknown" and verified!="unknown" and pin.kind!=verified or
                    shared_pin is not None and shared_pin.kind!="unknown" and verified!="unknown" and
                    shared_pin.kind!=verified):
                reject("app_favorite_rebind_unverified")
            active=measured()
            self.current.hybrid._guard_room(active.focus,permitted)
            if measured()!=active:
                reject("app_favorite_room_changed")
            self._favorite_topmost(active,source,permitted)
            if measured()!=active:
                reject("app_favorite_room_changed")
            permitted()
            # Only a strong explicit recent-row association can be used
            # for a fresh write token when metadata is missing or across
            # sessions. A display-only search/visible/existing association
            # never upgrades merely because another header read succeeds.
            evidence=self._favorite_write_evidence(pin)
            strong=bool(not partial and evidence and (record["kind"]=="unknown" or pin.kind==record["kind"]))
            read_only=partial or not strong and (shared or pin is None or pin.read_only or missing or record["kind"]=="unknown")
            # Preserve the previous independently observed type witness to
            # veto contradictions; never infer a current kind from title.
            pin_kind=pin.kind if pin is not None and verified=="unknown" else verified
            if not self._remember_favorite_window(session,record,active,pin_kind,read_only,
                                                  recent_row=strong and pin.recent_row,
                                                  search_row=strong and pin.search_row):
                reject("app_favorite_rebind_unverified")
            room_id=secrets.token_urlsafe(24)
            session.active=(room_id,active.focus,"read_only") if read_only else (room_id,active.focus)
            session.active_window_receipt=(room_id,active)
            print("KAKAO_APP_FAVORITE existing_window_verified",
                  "shared_pinned" if shared else "confirmed" if pin is None else "pinned",
                  "read_only" if read_only else "read_write",flush=True)
            # No background list refresh. A previously displayed composite
            # row can request its own fresh exact revalidation on click.
            retained=self._retain_recent_revalidation(session,retained_recent)
            if strong:
                print("KAKAO_APP_FAVORITE write_evidence",evidence,flush=True)
            return {"state":"favorite_reactivated","favorite_id":fid,"name":active.focus.title,
                    "room_id":room_id,"room_kind":verified,**({"room_access":"read_only"} if read_only else {}),
                    **({"write_evidence":evidence,"bound_kind":pin_kind} if strong else {}),
                    **({"recent_revalidate":True} if retained else {})}
        except (NamedChatError,DesktopError,OSError,ValueError,KeyError) as exc:
            # An attempted native action already invalidated all tokens.
            # A guard failure BEFORE that point must not discard an
            # unrelated current draft or its recovery binding.
            self._forget_favorite_window(fid)
            authorize()
            reason=getattr(exc,"code",None)
            if reason not in {"app_favorite_rebind_unverified","app_favorite_open_unconfirmed"}:
                reason="app_favorite_room_changed"
            print("KAKAO_APP_FAVORITE existing_window_blocked",reason,flush=True)
            # May already have dispatched. No fallback search or retry.
            return {"state":"favorite_blocked","stage":"reactivate","reason":reason,"favorite_id":fid}

    def _retain_failed_render_query(self,session,record,fid,receipt,focus,authorize,refresh_guard,principal,
                                    *,expected_write=None):
        """Preserve only refresh/cancel ownership after a positively opened exact room.

        Native selection returned a verified foreground Focus; rendering did
        not. No room ticket, favorite pin, write credential, automatic clear
        or repeated selection. The next explicit same-viewer list refresh
        independently verifies the original main root and exact query/Edit.
        """
        from app.uia.favorite_search import SearchReceipt
        try:
            self._favorite_guard(session,authorize,refresh_guard)
            if (not isinstance(receipt,SearchReceipt) or not isinstance(receipt.native,Native) or
                    not self._automatic_search_receipt(receipt,record) or focus.title!=record["name"] or
                    self.current.verified_open_focus()!=focus or self.current.focus(authorize)!=focus or
                    {r["id"]:r for r in self.registry.list_favorites(principal)}.get(fid)!=record):
                return False
            desktop=self.current.hybrid.desktop
            room=_measure("room",focus.title,desktop)
            # An explicitly associated search must keep the exact former
            # window incarnation too. A resize may change geometry but a
            # replacement HWND/XID/source never inherits the query receipt.
            if expected_write is not None:
                old_pin,old_target=expected_write
                if (session.favorite_windows.get(fid)!=old_pin or not old_pin.read_only or
                        old_target.identity()!=room.identity() or
                        not self._matching_favorite_pin(old_pin,record,room) or
                        not self._automatic_search_receipt(receipt,record,write=True)):
                    return False
            main=_measure("main",None,desktop)
            shell=receipt.shell
            if (room.focus!=focus or not room.native.foreground or _x11_foreground()!=focus.window or
                    main.scope!="main" or main.native.foreground or not self._same_instance(main,room) or
                    main.native!=replace(receipt.native,foreground=False) or main.rect!=receipt.geometry or
                    (main.native.hwnd,main.native.pid)!=receipt.identity or
                    (main.focus.window,main.focus.pid,main.focus.process_start,main.focus.title)!=(shell.id,shell.pid,shell.process_start,shell.title) or
                    not _installed_main_mapping(main) or not _installed_main_mapping(room)):
                return False
            self.current.hybrid._guard_room(focus,authorize)
            if _measure("main",None,desktop)!=main or _measure("room",focus.title,desktop)!=room:
                return False
            self._favorite_guard(session,authorize,refresh_guard)
            # Retain only the original query's proof. In particular the
            # stale candidate must never be opened or become a room token.
            session.owned_query=OwnedFavoriteQuery(replace(receipt,candidate=None),fid,record.copy(),self.clock()+120)
            print("KAKAO_APP_FAVORITE render_failed_owned_query retained",flush=True)
            return True
        except (NamedChatError,DesktopError,OSError,ValueError,AttributeError,TypeError):
            authorize()
            return False

    def _favorite_partial_read(self,session,target,record,fid,verified_kind,stage,reason,
                               authorize,refresh_guard,principal,cleanup_main=None):
        """Publish the exact verified room only, never the failed list.

        Housekeeping is distinct from the already verified open. If it
        moved us to our pinned main and failed BEFORE reactivation, one
        native return to that exact opened room is part of the original
        confirmed operation. Never return from a foreign/changed source,
        retry a dispatched reactivation, resize, clear, rebind or amend kind.
        Always independently verify the final exact foreground room.
        """
        if target is None or stage not in {"clear_search","refresh_tabs","recent","reactivate"} or reason not in {
                "app_favorite_clear_unverified","app_favorite_refresh_unverified","app_favorite_room_changed"}:
            return None
        def permission_guard():
            self._favorite_guard(session,authorize,refresh_guard)
            if {r["id"]:r for r in self.registry.list_favorites(principal)}.get(fid)!=record:
                reject("app_favorite_rebind_unverified")
        def guard():
            permission_guard()
            if _x11_foreground()!=target.focus.window or self.current.focus(authorize)!=target.focus:
                reject("app_favorite_room_changed")
            actual=_measure("room",target.focus.title,self.current.hybrid.desktop)
            if actual!=target or not actual.native.foreground or not _installed_main_mapping(actual):
                reject("app_favorite_room_changed")
            self.current.hybrid._guard_room(target.focus,authorize)
        try:
            permission_guard()
            source=_x11_foreground()
            if source!=target.focus.window:
                if (stage=="reactivate" or cleanup_main is None or cleanup_main.scope!="main" or
                        source!=cleanup_main.focus.window or not cleanup_main.native.foreground or
                        _measure("main",None,self.current.hybrid.desktop)!=cleanup_main or
                        not _installed_main_mapping(cleanup_main)):
                    return None
                # Native exact activation only, no cleanup retry/other room.
                # If activate/raise fails after dispatch, never replay;
                # the independent final read guard may still prove success.
                try:
                    self._favorite_reactivate(target,authorize,source_target=cleanup_main,
                                              operation_guard=permission_guard)
                    print("KAKAO_APP_FAVORITE partial_return_native_verified",stage,flush=True)
                except (NamedChatError,DesktopError,OSError,ValueError):
                    authorize()
                    print("KAKAO_APP_FAVORITE partial_return_native_unconfirmed",stage,flush=True)
            guard()
            # A read-only token never clears, types, sends, or even focuses
            # an Edit. The navigation guard still protects all tracked
            # pending/staged drafts and external viewer activity. Do not
            # require a private composer Value provider merely to display
            # the existing verified history: it may be unavailable, or the
            # user's existing native draft may remain untouched.
            guard()
        except (NamedChatError,DesktopError,OSError,ValueError):
            authorize()
            return None
        # Keep the previous durable favorites and unresolved query untouched.
        # The list is intentionally invalidated and no recent payload is
        # returned. Only this session may read the already opened room.
        room_id=secrets.token_urlsafe(24)
        session.active=(room_id,target.focus,"read_only")
        if isinstance(target,Target):
            session.active_window_receipt=(room_id,target)
        print("KAKAO_APP_FAVORITE partial_read_only",stage,reason,flush=True)
        return {"state":"favorite_opened_read_only","stage":stage,"reason":reason,"favorite_id":fid,
                "room_id":room_id,"name":target.focus.title,"room_kind":verified_kind,"room_access":"read_only"}

    @staticmethod
    def _automatic_search_receipt(receipt,record,*,write=False):
        from app.uia.favorite_search import SearchReceipt, _known_visible_entries
        # Only a real freshly verified exact native search result can be
        # used in the single-click path. Never accept a count, title or
        # opaque candidate field from a client.
        if (not isinstance(receipt,SearchReceipt) or receipt.name!=record["name"] or
                receipt.visibility not in {"complete","visible_only"} or
                not isinstance(receipt.label,str) or not receipt.label or
                receipt.candidate is None or not _known_visible_entries(receipt.entries) or
                [key for key,state in receipt.entries if state=="exact"]!=[receipt.candidate]):
            return False
        # An optional writing association compares the full actual row,
        # not a bare title or participant badge.
        return not write or composite_row_receipt(Entry(receipt.candidate,receipt.name,receipt.label))

    @staticmethod
    def _existing_recent(session,record):
        """Find an eligible display receipt, not proof of a saved association."""
        if not (session.ready or session.revalidate_recent) or session.snapshot is None:
            return None
        entries=session.snapshot[-1]
        matches=[e for e in entries if e.name==record["name"]]
        if len(matches)!=1 or matches[0] not in entries[:RECENT_VISIBLE_LIMIT] or not composite_row_receipt(matches[0]):
            return None
        row=matches[0]
        tickets=[t for t,e in session.tickets.items() if e==row]
        if len(tickets)!=1:
            return None
        ticket=tickets[0]
        if (session.favorites.get(record["id"],ticket)!=ticket or
            any(fid!=record["id"] and t==ticket for fid,t in session.favorites.items())):
            return None
        return ticket,row

    def _open_existing_recent(self,owner,session,record,receipt,authorize,refresh_guard,principal):
        # This private continuation only runs inside the existing favorite
        # transaction. A current row click must return to the precise native
        # target the user identified, not just to a window with the same title.
        if (receipt.recent_entry is None or not self._favorite_running or
                self._existing_recent(session,record)!=(receipt.recent_ticket,receipt.recent_entry) or
                self._favorite_existing_target(record,authorize)!=receipt.target or
                self._favorite_source(receipt.target,authorize)!=receipt.source):
            reject("app_favorite_room_changed")
        result=self._action(owner,"favorite_open_recent",receipt.recent_ticket,authorize,
                            principal=principal,favorite_id=record["id"],refresh_guard=refresh_guard,
                            _existing=receipt,_expected_record=record)
        # _action returned only after publishing the newly verified exact
        # recent/native binding. Reuse the clients' strict receipt validator.
        return {**result,"state":"favorite_reactivated","recent_revalidate":True}

    def _favorite_action(self,owner,action,ticket,authorize,*,principal,favorite_id,refresh_guard):
        from app.uia.favorite_search import begin_search,verify_search,clear_search,SearchBlocked
        from app.uia import tab_retry
        with desktop_transaction(timeout=5), self._favorite_operation():
            authorize()
            session=self._session(owner)
            self._expire_favorite_searches()
            self._favorite_guard(session,authorize,refresh_guard)
            records={r["id"]:r.copy() for r in self.registry.list_favorites(principal)}
            automatic=action in {"favorite_open_auto","favorite_prepare_auto","favorite_select_auto"}
            if action in {"favorite_cleanup_auto","favorite_cleanup_write"}:
                write_cleanup=action=="favorite_cleanup_write"
                pair=session.active_window_receipt
                owned=session.owned_query
                if (not pair or pair[0]!=ticket or session.active!=(ticket,pair[1].focus,"read_only")
                        or not owned or owned.favorite_id!=favorite_id or owned.record!=records.get(favorite_id)
                        or owned.room_id!=ticket or owned.target!=pair[1]
                        or write_cleanup!=(owned.write_kind is not None)
                        or not self._matching_favorite_pin(session.favorite_windows.get(favorite_id),records[favorite_id],pair[1])
                        or any(s.favorite_search for s in self.sessions.values())):
                    reject("app_room_ticket_expired")
                receipt=owned.search
                target=pair[1]
                started=time.monotonic()
                def cleanup_stage(stage):
                    print("KAKAO_APP_FAVORITE_CLEANUP",stage,int((time.monotonic()-started)*1000),flush=True)
                cleanup_stage("room_receipt")
                if self.clock()>owned.expiry:
                    reject("app_favorite_room_changed")
                # The intervening READ may redraw or resize this room.
                # Geometry drift alone does not authorize a different
                # recipient, nor invalidate an otherwise exact native
                # instance. Pin the CURRENT stable independently checked
                # geometry, both process starts and both window IDs.
                desktop=self.current.hybrid.desktop
                current=_measure("room",target.focus.title,desktop)
                if (current.identity()!=target.identity() or not current.native.foreground or
                        _x11_foreground()!=target.focus.window or self.current.focus(authorize)!=target.focus or
                        not _installed_main_mapping(current) or
                        _measure("room",target.focus.title,desktop)!=current):
                    reject("app_favorite_room_changed")
                self._favorite_topmost(current,current,authorize)
                self.current.hybrid._guard_room(current.focus,authorize)
                if current!=target:
                    cleanup_stage("same_room_geometry_revalidated")
                target=current
                # Same exact read-only room, no composer edit/clear/close.
                # The multi-viewer pending-send/draft/manual guards still
                # protect shared operations. Do not probe the unavailable
                # composer merely to leave this exact source.
                self._favorite_guard(session,authorize,refresh_guard)
                cleanup_stage("main_activation")
                main=self._refresh_main(authorize)
                source=self._favorite_main_source(main,authorize)
                session.owned_query=None # consume before possible mutation
                cleanup_stage("owned_search_clear")
                try:
                    clear_search(main,self.current.hybrid,receipt)
                except SearchBlocked as exc:
                    _favorite_native_cause("cleanup",exc)
                    raise
                self._favorite_guard(session,authorize,refresh_guard)
                cleanup_stage("room_return")
                self._favorite_reactivate(target,authorize,source_target=source)
                self._favorite_topmost(target,source,authorize)
                if not write_cleanup:
                    cleanup_stage("completed")
                    return {"state":"favorite_cleaned","favorite_id":favorite_id}
                # Cleanup is a single-use continuation, not a new search,
                # open or implicit write. Before granting a fresh token,
                # repeat the current exact room and record proof. A changed
                # header, target incarnation, draft or favorite is a veto.
                self._favorite_guard(session,authorize,refresh_guard)
                current=_measure("room",target.focus.title,self.current.hybrid.desktop)
                record=records[favorite_id]
                pin=session.favorite_windows.get(favorite_id)
                if (not current.native.foreground or current.identity()!=target.identity() or
                        current.focus!=target.focus or not _installed_main_mapping(current) or
                        not self._matching_favorite_pin(pin,record,current) or not pin.read_only or
                        {r["id"]:r for r in self.registry.list_favorites(principal)}.get(favorite_id)!=record):
                    reject("app_favorite_room_changed")
                # Type was independently read during the immediately
                # preceding explicit search-row selection. Re-read it now
                # without any additional row selection or key input.
                result=self.current._finish_open(current.focus,authorize)
                actual_kind,actual_source=result.get("room_kind"),result.get("room_kind_source")
                kind=owned.write_kind
                if (result.get("state")!="opened" or not (
                        (actual_kind,actual_source) in _VERIFIED_KINDS and actual_kind==kind or
                        actual_kind==kind=="unknown" and actual_source=="metadata_missing")):
                    reject("app_favorite_rebind_unverified")
                self.current.hybrid._guard_room(current.focus,authorize)
                final=_measure("room",target.focus.title,self.current.hybrid.desktop)
                if (final.identity()!=current.identity() or final.focus!=current.focus or not final.native.foreground or
                        not _installed_main_mapping(final)):
                    reject("app_favorite_room_changed")
                self._favorite_topmost(final,source,authorize)
                self._favorite_guard(session,authorize,refresh_guard)
                if {r["id"]:r for r in self.registry.list_favorites(principal)}.get(favorite_id)!=record:
                    reject("app_favorite_rebind_unverified")
                if record["kind"]=="unknown" and kind!="unknown":
                    self.registry.update_favorite_kind(principal,favorite_id,kind)
                actual_record={r["id"]:r for r in self.registry.list_favorites(principal)}.get(favorite_id)
                if (actual_record!={**record,"kind":kind} or
                        not self._remember_favorite_window(session,actual_record,final,kind,False,search_row=True)):
                    reject("app_favorite_rebind_unverified")
                new_room_id=secrets.token_urlsafe(24)
                session.previews.clear()
                session.active=(new_room_id,final.focus)
                session.active_window_receipt=(new_room_id,final)
                print("KAKAO_APP_FAVORITE write_evidence exact_search_row",flush=True)
                return {"state":"favorite_reactivated","favorite_id":favorite_id,"room_id":new_room_id,
                        "name":final.focus.title,"room_kind":kind,"bound_kind":kind,
                        "write_evidence":"exact_search_row","verification":owned.verification}
            selection=[]  # single-call only, never persist UIA frames in a session
            start_write=action=="favorite_bind_search"
            write_candidate=None
            write_bind=False
            stage_started=time.monotonic()
            def timing(stage):
                nonlocal stage_started
                now=time.monotonic()
                print("KAKAO_APP_FAVORITE_LATENCY",stage,int((now-stage_started)*1000),flush=True)
                stage_started=now
            if action in {"favorite_open","favorite_open_auto","favorite_prepare_auto","favorite_bind_search"}:
                if any(other.favorite_search is not None for other in self.sessions.values()):
                    # This is an unresolved previous search/confirmation,
                    # not a stored-vs-actual room kind mismatch. Preserve
                    # the existing owner's receipt; never clear or retry it.
                    reject("app_favorite_search_pending")
                if favorite_id is not None or ticket not in records:
                    reject("app_favorite_rebind_unverified")
                record=records[ticket]
                if sum(r["name"]==record["name"] for r in records.values())!=1:
                    reject("app_favorite_rebind_unverified")
                # Before exposing the main search UI, locate an exact
                # existing native room. A prior verified association may
                # come from this or another authorized viewer. No token
                # transfers: only exact prior recent-row evidence can
                # support new write access. If the durable record
                # or native incarnation changed, require explicit inline
                # confirmation without performing any native action yet.
                try:
                    target=(self._favorite_target_for_auto_open(record,authorize) if automatic
                            else self._favorite_existing_target(record,authorize))
                except (NamedChatError,DesktopError,OSError,ValueError) as exc:
                    authorize()
                    code=getattr(exc,"code",None)
                    reason=code if code in {"app_favorite_search_ambiguous","app_favorite_rebind_unverified"} else "app_favorite_room_changed"
                    print("KAKAO_APP_FAVORITE existing_preflight blocked",reason,flush=True)
                    return {"state":"favorite_blocked","stage":"reactivate","reason":reason,"favorite_id":ticket}
                try:
                    if start_write:
                        # Explicit one-time link action is allowed only
                        # from a current, positively verified read-only
                        # favorite window. Search afresh even though the
                        # window exists; a historic pin is not a row proof.
                        pin=session.favorite_windows.get(ticket)
                        if (target is None or not self._matching_favorite_pin(pin,record,target) or
                                not pin.read_only or self._favorite_write_evidence(pin) is not None or
                                not session.active or len(session.active)!=3 or session.active[2]!="read_only" or
                                session.active[1]!=target.focus or not target.native.foreground or
                                self._favorite_source(target,authorize)!=target or
                                self.current.focus(authorize)!=target.focus):
                            reject("app_favorite_rebind_unverified")
                        write_candidate=(pin,target)
                    elif target is not None:
                        source=self._favorite_source(target,authorize)
                        pinned_shared=self._shared_favorite_windows.get(ticket)
                        if pinned_shared is not None and (
                                not pinned_shared.read_only or not self._matching_favorite_pin(pinned_shared,record,target)):
                            self._forget_favorite_window(ticket)
                            pinned_shared=None
                        pin=session.favorite_windows.get(ticket)
                        # A stored star/rebind attached to this exact row
                        # may be reopened immediately. Without that positive
                        # link, a complete recent label may be offered once
                        # for explicit comparison, never trusted by title.
                        recent=self._existing_recent(session,record) if action=="favorite_prepare_auto" else None
                        eligible_pins=[p for p in (pin,pinned_shared) if self._matching_favorite_pin(p,record,target)]
                        previous_write=any(self._favorite_write_evidence(p) or not p.read_only for p in eligible_pins)
                        if recent is not None and not previous_write:
                            receipt=ExistingFavorite(target,source,*recent)
                            if (session.favorites.get(ticket)==recent[0] and session.favorite_records.get(ticket)==record):
                                return self._open_existing_recent(owner,session,record,receipt,authorize,refresh_guard,principal)
                            nonce=secrets.token_urlsafe(24)
                            session.favorite_search=(nonce,ticket,record.copy(),receipt,self.clock()+120)
                            return {"state":"favorite_existing_candidate","favorite_id":ticket,"confirmation_id":nonce,
                                    "name":record["name"],"verification":"existing_window","recent_match":recent[1].label}
                        if (self._matching_favorite_pin(pin,record,target) and
                                not (pinned_shared is not None and self._favorite_write_evidence(pinned_shared) and
                                     not self._favorite_write_evidence(pin))):
                            reused=self._reuse_favorite(session,record,target,source,authorize,refresh_guard,principal,pin=pin)
                            timing("existing_reuse")
                            return reused
                        session.favorite_windows.pop(ticket,None)
                        if pinned_shared is not None:
                            reused=self._reuse_favorite(session,record,target,source,authorize,refresh_guard,principal,
                                                        pin=pinned_shared,shared=True)
                            timing("existing_reuse")
                            return reused
                        nonce=secrets.token_urlsafe(24)
                        session.favorite_search=(nonce,ticket,record.copy(),ExistingFavorite(target,source),self.clock()+120)
                        print("KAKAO_APP_FAVORITE existing_window_candidate verified",flush=True)
                        return {"state":"favorite_existing_candidate","favorite_id":ticket,"confirmation_id":nonce,
                                "name":record["name"],"verification":"existing_window"}
                    else:
                        self._forget_favorite_window(ticket)
                except (NamedChatError,DesktopError,OSError,ValueError) as exc:
                    if not start_write:
                        self._forget_favorite_window(ticket)
                    authorize()
                    code=getattr(exc,"code",None)
                    reason=code if code in {"app_favorite_search_ambiguous","app_favorite_rebind_unverified"} else "app_favorite_room_changed"
                    return {"state":"favorite_blocked","stage":"reactivate","reason":reason,"favorite_id":ticket}
                departed=self._favorite_departed_room(session,records,authorize)
                if departed is None or not departed[1]:
                    self._empty_foreground(authorize)
                # The exact verified active read-only source remains open.
                # Revisit its identity after bringing main forward, but
                # never read or mutate the source composer for focus transfer.
                # Save display-only evidence for THIS caller before revoking
                # capabilities. Never treat an unresolved/owned query as clean.
                recent_before=(self._recent_revalidation_receipt(session)
                               if action=="favorite_prepare_auto" and not any(
                                   other.owned_query is not None for other in self.sessions.values()) else None)
                self._invalidate_all_room_bindings()
                try:
                    active=self._refresh_main(authorize)
                except (NamedChatError,DesktopError,OSError,ValueError):
                    authorize()
                    return {"state":"favorite_blocked","stage":"search","reason":"app_main_activation_unverified","favorite_id":ticket}
                timing("main_activation")
                try:
                    receipt=begin_search(active,self.current.hybrid,record["name"],
                                         **({"selection":selection} if automatic else {}),
                                         **({"departed_room":departed[0]} if departed is not None else {}))
                except SearchBlocked as exc:
                    _favorite_native_cause("search",exc)
                    if exc.receipt is None:
                        result={"state":"favorite_blocked","stage":"search","reason":"app_favorite_search_unverified","favorite_id":ticket}
                        # The native query write may have happened; never
                        # clear/retype it, and no room row was dispatched.
                        # Each later explicit recent selection must recheck
                        # the empty search field, exact label and native root.
                        if recent_before is not None and exc.code=="favorite_search_write_uncertain":
                            self._favorite_guard(session,authorize,refresh_guard)
                            if self._retain_recent_revalidation(session,recent_before):
                                result["recent_revalidate"]=True
                        return result
                    nonce=secrets.token_urlsafe(24)
                    session.favorite_search=(nonce,ticket,record.copy(),exc.receipt,self.clock()+120)
                    return {"state":"favorite_blocked","stage":"search","reason":"app_favorite_search_unverified",
                            "favorite_id":ticket,"confirmation_id":nonce,"can_cancel":True}
                timing("search_candidate")
                visibility=getattr(receipt,"visibility","complete")
                if automatic or start_write:
                    if not self._automatic_search_receipt(receipt,record,write=start_write):
                        # A known owned query may be cleared explicitly,
                        # but an invalid/ambiguous candidate never opens.
                        from dataclasses import replace
                        from app.uia.favorite_search import SearchReceipt
                        if isinstance(receipt,SearchReceipt):
                            nonce=secrets.token_urlsafe(24)
                            session.favorite_search=(nonce,ticket,record.copy(),replace(receipt,candidate=None),self.clock()+120)
                            return {"state":"favorite_blocked","stage":"search","reason":"app_favorite_search_unverified",
                                    "favorite_id":ticket,"confirmation_id":nonce,"can_cancel":True}
                        return {"state":"favorite_blocked","stage":"search","reason":"app_favorite_search_unverified",
                                "favorite_id":ticket}
                    if start_write:
                        nonce=secrets.token_urlsafe(24)
                        candidate=FavoriteWriteCandidate(receipt,*write_candidate)
                        session.favorite_search=(nonce,ticket,record.copy(),candidate,self.clock()+120)
                        print("KAKAO_APP_FAVORITE write_candidate verified",flush=True)
                        return {"state":"favorite_write_candidate","favorite_id":ticket,"confirmation_id":nonce,
                                "name":record["name"],"label":receipt.label,"verification":visibility}
                    # Explicit favorite click is sufficient to open one
                    # uniquely visible verified result for display only.
                    # No nonce, no second client call, no write/rebind.
                    if action=="favorite_prepare_auto":
                        nonce=secrets.token_urlsafe(24)
                        # This nonce grants only the auto-select (read-only)
                        # continuation or explicit cancel, never legacy
                        # confirm/write. The candidate itself is server-owned.
                        session.owned_query=OwnedFavoriteQuery(receipt,ticket,record.copy(),self.clock()+120)
                        session.favorite_search=(nonce,ticket,record.copy(),PreparedFavoriteAuto(receipt),self.clock()+30)
                        return {"state":"favorite_ready","favorite_id":ticket,"confirmation_id":nonce}
                    fid=ticket
                else:
                    nonce=secrets.token_urlsafe(24)
                    session.favorite_search=(nonce,ticket,record.copy(),receipt,self.clock()+120)
                    state="favorite_visible_candidate" if visibility=="visible_only" else "favorite_candidate"
                    return {"state":state,"favorite_id":ticket,"confirmation_id":nonce,
                            "name":record["name"],"label":receipt.label,"verification":visibility}
            else:
                previous=session.favorite_search
                if previous is None or not secrets.compare_digest(ticket,previous[0]) or favorite_id!=previous[1]:
                    reject("app_room_ticket_expired")
                _,fid,record,receipt,expiry=previous
                if self.clock()>expiry or records.get(fid)!=record:
                    session.favorite_search=None
                    reject("app_room_ticket_expired")
                if isinstance(receipt,PreparedFavoriteAuto):
                    if action not in {"favorite_select_auto","favorite_cancel"}:
                        return {"state":"favorite_blocked","stage":"search_recheck","reason":"app_favorite_search_unverified",
                                "favorite_id":fid,"confirmation_id":ticket,"can_cancel":True}
                    owned=session.owned_query
                    receipt=receipt.search
                    if (not owned or owned.search is not receipt or owned.favorite_id!=fid or owned.record!=record or
                            self.clock()>owned.expiry or not self._automatic_search_receipt(receipt,record)):
                        reject("app_room_ticket_expired")
                elif action=="favorite_select_auto":
                    reject("app_room_ticket_expired")
                if isinstance(receipt,ExistingFavorite):
                    if action=="favorite_confirm_write" and receipt.recent_entry is not None:
                        session.favorite_search=None # consume before any native action
                        return self._open_existing_recent(owner,session,record,receipt,authorize,refresh_guard,principal)
                    if action not in {"favorite_confirm_existing","favorite_cancel"}:
                        return {"state":"favorite_blocked","stage":"search_recheck","reason":"app_favorite_search_unverified",
                                "favorite_id":fid}
                    session.favorite_search=None
                    if action=="favorite_cancel":
                        return {"state":"favorite_cancelled","favorite_id":fid}
                    return self._reuse_favorite(session,record,receipt.target,receipt.source,authorize,refresh_guard,principal)
                if isinstance(receipt,FavoriteWriteCandidate):
                    if action not in {"favorite_confirm_write","favorite_select_write","favorite_cancel"}:
                        return {"state":"favorite_blocked","stage":"search_recheck","reason":"app_favorite_search_unverified",
                                "favorite_id":fid,"confirmation_id":ticket,"can_cancel":True}
                    write_candidate=(receipt.pin,receipt.target)
                    receipt=receipt.search
                    write_bind=action in {"favorite_confirm_write","favorite_select_write"}
                    if write_bind and not self._automatic_search_receipt(receipt,record,write=True):
                        return {"state":"favorite_blocked","stage":"search_recheck","reason":"app_favorite_search_unverified",
                                "favorite_id":fid,"confirmation_id":ticket,"can_cancel":True}
                elif action in {"favorite_confirm_existing","favorite_confirm_write","favorite_select_write"}:
                    return {"state":"favorite_blocked","stage":"search_recheck","reason":"app_favorite_search_unverified",
                            "favorite_id":fid}
                visibility=getattr(receipt,"visibility","complete")
                if (action!="favorite_cancel" and (receipt.candidate is None or
                        visibility not in {"complete","visible_only"} or
                        not automatic and not write_bind and (action=="favorite_confirm_visible")!=(visibility=="visible_only"))):
                    return {"state":"favorite_blocked","stage":"search_recheck",
                            "reason":"app_favorite_search_unverified","favorite_id":fid,
                            "confirmation_id":ticket,"can_cancel":True}
            # Consume before any possible native mutation; no second dispatch.
            session.favorite_search=None
            if action=="favorite_select_auto":
                # A later native dispatch may be uncertain. No stale
                # query-clear authority survives until open success is
                # independently proven; pre-press failures create their
                # existing explicit cancel-only receipt instead.
                session.owned_query=None
            stage="search_recheck"
            opened=False
            cleanup_preserved=False
            target=None
            cleanup_main=None
            verified_kind="unknown"
            try:
                if not selection:
                    active=self._main(authorize,activate=False)
                active.resizes=2
                if action=="favorite_cancel":
                    session.owned_query=None
                    clear_search(active,self.current.hybrid,receipt)
                    return {"state":"favorite_cancelled","favorite_id":fid}
                def link_guard():
                    if write_bind:
                        old_pin,old_target=write_candidate
                        observed=self._favorite_existing_target(record,authorize)
                        if (session.favorite_windows.get(fid)!=old_pin or
                                observed is None or observed.identity()!=old_target.identity() or
                                not self._matching_favorite_pin(old_pin,record,observed)):
                            reject("app_favorite_rebind_unverified")
                link_guard()
                # Immediate auto-open has no intervening client round trip.
                # Both preflight and pre-ACK guards still revalidate the row.
                if selection:
                    active.guard()
                    data,row=selection.pop()
                else:
                    data,row=verify_search(active,self.current.hybrid,receipt)
                timing("search_recheck")
                def check():
                    self._favorite_guard(session,authorize,refresh_guard)
                    if {r["id"]:r for r in self.registry.list_favorites(principal)}.get(fid)!=record:
                        reject("app_favorite_rebind_unverified")
                    link_guard()
                    if action in {"favorite_select_auto","favorite_select_write"}:
                        # verify_search just rebuilt the entire proof. Native dispatch
                        # independently checks query and row digests around ACK.
                        from app.uia.favorite_search import _bind
                        _bind(active,receipt)
                    else:
                        verify_search(active,self.current.hybrid,receipt)
                stage="open"
                data["_uia_exact_result"]=tuple(row[1:6])
                focus=self.current.hybrid.select_open(active.shell,data,row,record["name"],
                    authorize=authorize,selection_guard=check)
                opened=True
                timing("native_select")
                result=self.current._finish_open(focus,authorize,**({"allow_native_display":True} if automatic else {}))
                timing("render_kind")
                # Positive scoped native display proof may show a selected
                # room read-only even if painted-shape detection fails.
                # Explicit write-bind still requires normal render proof.
                partial=(automatic and result.get("state")=="opened_render_unconfirmed" and
                         result.get("native_display_verified") is True)
                if result.get("state")!="opened" and not partial:
                    if (action in {"favorite_select_auto","favorite_select_write"} and
                            result.get("state")=="opened_render_unconfirmed"):
                        cleanup_preserved=self._retain_failed_render_query(session,record,fid,receipt,focus,
                            authorize,refresh_guard,principal,expected_write=write_candidate if write_bind else None)
                    reject("app_room_open_unconfirmed")
                kind,source=result.get("room_kind"),result.get("room_kind_source")
                verified_kind=kind if (kind,source) in {
                    ("one_to_one","uia_type"),("one_to_one","msaa_type"),
                    ("group","uia_type"),("group","uia_member_count"),("group","msaa_type"),("group","msaa_member_count"),
                    ("self","uia_type"),("self","msaa_type")} else "unknown"
                # A completed native header inspection can report that
                # type metadata is missing (not contradictory). The user
                # explicitly confirmed this exact raw search row, we have
                # the exact separately opened native title/identity, and
                # _finish_open has proved drawn bubbles. This permits
                # reading that *selected* room only, not claiming its
                # durable type or granting any draft/send/rebind proof.
                missing=kind=="unknown" and source=="metadata_missing"
                if (not missing and verified_kind=="unknown" or verified_kind!="unknown" and
                        record["kind"] not in {"unknown",verified_kind}):
                    reject("app_favorite_rebind_unverified")
                read_only=automatic or (missing and not write_bind)
                target=_measure("room",focus.title,self.current.hybrid.desktop)
                if target.focus!=focus or not target.native.foreground:
                    reject("app_favorite_room_changed")
                if write_bind:
                    old_pin,old_target=write_candidate
                    if (target.identity()!=old_target.identity() or old_pin.record!=record or
                            session.favorite_windows.get(fid)!=old_pin or
                            old_pin.kind!="unknown" and verified_kind!="unknown" and old_pin.kind!=verified_kind or
                            record["kind"]!="unknown" and verified_kind!=record["kind"]):
                        # A newly opened different incarnation, contradiction,
                        # or unavailable previously known type cannot grant
                        # a new writable search association.
                        reject("app_favorite_rebind_unverified")
                if automatic or write_bind:
                    if not _installed_main_mapping(target):
                        reject("app_favorite_room_changed")
                    self._favorite_topmost(target,target,authorize)
                # From this point the exact room is already positively
                # opened. Cleanup/navigation may be refused to protect an
                # existing draft; the room can still be read, never changed.
                if action in {"favorite_select_auto","favorite_select_write"}:
                    self._favorite_guard(session,authorize,refresh_guard)
                    self.current.hybrid._guard_room(focus,authorize)
                    if (_measure("room",focus.title,self.current.hybrid.desktop)!=target or
                            not self._remember_favorite_window(session,record,target,verified_kind,True)):
                        reject("app_favorite_room_changed")
                    room_id=secrets.token_urlsafe(24)
                    session.active=(room_id,focus,"read_only")
                    session.active_window_receipt=(room_id,target)
                    session.owned_query=OwnedFavoriteQuery(receipt,fid,record.copy(),self.clock()+120,room_id,target,
                            verified_kind if write_bind else None,visibility)
                    return {"state":"favorite_reactivated","favorite_id":fid,"name":focus.title,
                            "room_id":room_id,"room_kind":verified_kind,"room_access":"read_only",
                            **({"cleanup_write":True,"verification":visibility} if write_bind else {"cleanup":True})}
                stage="clear_search"
                self._favorite_guard(session,authorize,refresh_guard)
                self._empty_foreground(authorize)
                main=self._refresh_main(authorize)
                cleanup_main=self._favorite_main_source(main,authorize)
                clear_search(main,self.current.hybrid,receipt)
                timing("search_cleanup")
                stage="refresh_tabs"
                snapshot=None
                # Only skip the tab round trip if the empty chat list has
                # returned to its known pre-search shape and classification.
                baseline=getattr(receipt,"baseline",())
                if baseline and baseline!=receipt.entries:
                    try:
                        frame,first=self._snapshot(main)
                        if _filtered_list_observation(frame,receipt.name)==baseline:
                            _,second=self._snapshot(main)
                            if first==second:
                                snapshot=first
                    except NamedChatError as exc:
                        if exc.code not in {"app_recent_rows_unverified","app_recent_name_unverified",
                                            "app_search_edit_missing","app_recent_geometry_unverified"}:
                            raise
                if snapshot is None:
                    with tab_retry.operation_policy(retry=False):
                        if main.view()!="chats" or main.ensure_tab("friends")!=1 or main.ensure_tab("chats")!=1:
                            reject("app_room_list_changed")
                    timing("tab_refresh")
                    stage="recent"
                    _,snapshot=self._snapshot(main)
                    _,second=self._snapshot(main)
                    if snapshot!=second:
                        reject("app_room_list_changed")
                else:
                    timing("tabs_skipped_stable_recent")
                timing("recent_projection")
                stage="reactivate"
                self._favorite_guard(session,authorize,refresh_guard)
                self._favorite_reactivate(target,authorize)
                if automatic or write_bind:
                    active_target=_measure("room",focus.title,self.current.hybrid.desktop)
                    if (active_target.identity()!=target.identity() or active_target.focus!=focus or
                            not active_target.native.foreground or not _installed_main_mapping(active_target)):
                        reject("app_favorite_room_changed")
                    self._favorite_topmost(active_target,cleanup_main,authorize)
                    target=active_target
                timing("reactivate")
                # Publication takes place only after the same exact room is
                # foreground again, never from a partial cleanup or reload.
                current_records={r["id"]:r for r in self.registry.list_favorites(principal)}
                if current_records.get(fid)!=record:
                    reject("app_favorite_rebind_unverified")
                if not read_only and record["kind"]=="unknown" and verified_kind!="unknown":
                    self.registry.update_favorite_kind(principal,fid,verified_kind)
                records=list(self.registry.list_favorites(principal))
                staged=Session(session.expiry)
                listing=self._publish_recent(staged,snapshot,records,authorize)
                # Publish only after all guards succeed; a changed preview
                # never grants a title-only favorite binding.
                authorize()
                self.current.hybrid._guard_room(focus,authorize)
                session.snapshot,session.tickets,session.kinds,session.favorites,session.ready=(
                    staged.snapshot,staged.tickets,staged.kinds,staged.favorites,staged.ready)
                session.favorite_records=staged.favorite_records
                session.revalidate_recent=False
                room_id=secrets.token_urlsafe(24)
                # The third element is a server-owned read-only
                # capability marker, never a client-supplied access flag.
                # Ordinary action tokens keep their existing two fields.
                actual_record=next((r for r in records if r["id"]==fid),None)
                evidence={}
                if automatic or write_bind:
                    expected_record={**record,"kind":verified_kind} if write_bind and record["kind"]=="unknown" else record
                    self._favorite_guard(session,authorize,refresh_guard)
                    if (actual_record!=expected_record or
                            _measure("room",focus.title,self.current.hybrid.desktop)!=target or
                            not self._remember_favorite_window(session,actual_record,target,verified_kind,read_only,
                                                               search_row=write_bind)):
                        reject("app_favorite_rebind_unverified")
                    session.active_window_receipt=(room_id,target)
                    if write_bind:
                        evidence={"write_evidence":"exact_search_row","bound_kind":verified_kind}
                        print("KAKAO_APP_FAVORITE write_evidence exact_search_row",flush=True)
                elif actual_record is not None:
                    self._remember_favorite_window(session,actual_record,target,verified_kind,read_only)
                session.active=(room_id,focus,"read_only") if read_only else (room_id,focus)
                if read_only:
                    print("KAKAO_APP_FAVORITE read_only","automatic_search" if automatic else "metadata_missing",flush=True)
                return {"state":"opened","room_id":room_id,"name":focus.title,
                        "room_kind":verified_kind,"favorite_id":fid,"recent":listing,
                        **({"room_access":"read_only"} if read_only else {}),**evidence,
                        **({"verification":visibility} if automatic or write_bind else {})}
            except (NamedChatError,DesktopError,OSError,ValueError) as exc:
                if isinstance(exc,SearchBlocked):
                    _favorite_native_cause(stage,exc)
                timing(stage+"_blocked")
                self._invalidate_list(session)
                session.active=None
                session.active_window_receipt=None
                session.previews.clear()
                # Selection may have dispatched even if immediate open
                # verification failed; never repeat or report a room token.
                authorize()
                reason={"search_recheck":"app_favorite_search_unverified",
                        "open":"app_favorite_open_unconfirmed",
                        "clear_search":"app_favorite_clear_unverified",
                        "refresh_tabs":"app_favorite_refresh_unverified",
                        "recent":"app_favorite_refresh_unverified",
                        "reactivate":"app_favorite_room_changed"}[stage]
                if getattr(exc,"code",None)=="app_favorite_rebind_unverified":
                    reason="app_favorite_rebind_unverified"
                # A positively identified PRE-PRESS failure did not
                # dispatch a row click. Keep only a fresh cancel-only
                # receipt for the operation's proven query; never re-open
                # it or clear without explicit user choice and exact
                # fresh main/Edit/value verification. A first/unconfirmed
                # click or downstream failure is deliberately excluded.
                if (automatic or write_bind) and not opened and isinstance(exc,SearchBlocked) and (
                        stage=="search_recheck" or stage=="open" and exc.code in {
                            "favorite_search_open_cursor_clip_unverified",
                            "favorite_search_open_cursor_move_unconfirmed",
                            "favorite_search_open_cursor_position_unverified",
                            "favorite_search_open_cursor_root_changed",
                            "favorite_search_open_cursor_host_changed",
                            "favorite_search_open_cursor_hit_changed",
                            "favorite_search_open_cursor_input_busy",
                            "favorite_search_open_cursor_read_unverified"}):
                    from dataclasses import replace
                    nonce=secrets.token_urlsafe(24)
                    session.favorite_search=(nonce,fid,record.copy(),replace(receipt,candidate=None),self.clock()+120)
                    return {"state":"favorite_blocked","stage":stage,"reason":reason,"favorite_id":fid,
                            "confirmation_id":nonce,"can_cancel":True}
                # Distinguish a confirmed room surviving a failed cleanup
                # from a failed open. No list/capability upgrade is implied.
                if opened and target is not None:
                    display=self._favorite_partial_read(session,target,record,fid,verified_kind,stage,reason,
                                                        authorize,refresh_guard,principal,cleanup_main)
                    if display is not None:
                        if automatic or write_bind:
                            display["verification"]=visibility
                        return display
                return {"state":"favorite_partial" if opened or stage!="search_recheck" else "favorite_blocked",
                        "stage":stage,"reason":reason,"favorite_id":fid,
                        **({"cleanup_pending":True} if cleanup_preserved else {})}

    def _measure_recent_favorite(self,record,focus,authorize,*,recent_row=False):
        """Independently measure the actual separately opened native root."""
        try:
            target=self._favorite_existing_target(record,authorize)
            if target is not None and target.focus==focus and target.native.foreground:
                if recent_row:
                    self._favorite_topmost(target,target,authorize)
                    self.current.hybrid._guard_room(focus,authorize)
                    if self._favorite_existing_target(record,authorize)!=target:
                        reject("app_favorite_room_changed")
                return target
        except (NamedChatError,DesktopError,OSError,ValueError):
            authorize()
        return None

    def _remember_recent_favorite(self,session,record,focus,kind,authorize):
        """Legacy typed exact recent binding; not a shared write proof."""
        if kind=="unknown" or record["kind"]!=kind or record["name"]!=focus.title:
            return None
        target=self._measure_recent_favorite(record,focus,authorize)
        if target is not None and self._remember_favorite_window(session,record,target,kind,False):
            return target
        return None

    def _action(self,owner,action,ticket,authorize,*,principal=None,favorite_id=None,refresh_guard=None,_existing=None,_expected_record=None):
        # Fixed stage names only. A stalled native call leaves the last
        # started stage visible; no query, label, ID or text is logged.
        started=time.monotonic()
        def trace(stage):
            if action in {"open","favorite_open_recent"}:
                print("KAKAO_APP_RECENT_OPEN",stage,int((time.monotonic()-started)*1000),flush=True)
        trace("waiting_for_desktop")
        with desktop_transaction(timeout=5), ExitStack() as operation:
            authorize()
            trace("ticket_check")
            session=self._session(owner)
            # Browser and native apps share the authenticated owner's durable
            # metadata, never the per-viewer exact row or active-room receipt.
            durable={r["id"]:r.copy() for r in self.registry.list_favorites(principal)}
            joining=isinstance(_existing,ExistingFavorite)
            if joining:
                if durable.get(favorite_id)!=_expected_record:
                    reject("app_favorite_rebind_unverified")
                if (not self._favorite_running or action!="favorite_open_recent" or not favorite_id or
                        any(s.favorite_search or s.owned_query for s in self.sessions.values())):
                    reject("app_favorite_search_pending")
            elif self.favorite_search_active():
                reject("app_favorite_search_pending")
            if action=="unfavorite":
                fid=favorite_id or ticket
                if fid not in durable:
                    reject("app_room_ticket_expired")
                authorize()
                self.registry.delete_favorite(principal,fid)
                session.favorites.pop(fid,None)
                session.favorite_records.pop(fid,None)
                self._forget_favorite_window(fid)
                return {"state":"unfavorite"}
            from_favorite=ticket if action=="open" and ticket in durable else None
            if from_favorite is not None:
                ticket=session.favorites.get(from_favorite)
            entry=session.tickets.get(ticket)
            stale=not session.ready and session.revalidate_recent
            explicit_recent=action=="favorite_open_recent"
            open_actions={"open","rebind","favorite_open_recent"}
            if (entry is None or not entry.selectable or not session.ready and
                    (not stale or (action!="open" and not joining) or from_favorite is not None
                     or not composite_row_receipt(entry))):
                reject("app_room_ticket_expired")
            if (from_favorite is not None and durable[from_favorite]["name"]!=entry.name):
                reject("app_favorite_rebind_unverified")
            if explicit_recent:
                record=durable.get(favorite_id)
                if (record is None or record["name"]!=entry.name or not composite_row_receipt(entry) or
                        sum(r["name"]==entry.name for r in durable.values())!=1 or
                        session.snapshot is None or entry not in session.snapshot[-1][:RECENT_VISIBLE_LIMIT] or
                        favorite_id in session.favorites and session.favorites[favorite_id]!=ticket or
                        any(fid!=favorite_id and linked==ticket and fid in durable
                            for fid,linked in session.favorites.items())):
                    reject("app_favorite_rebind_unverified")
            strong_possible=(action=="open" and from_favorite is None and refresh_guard is not None and
                             composite_row_receipt(entry) and session.snapshot is not None and
                             entry in session.snapshot[-1][:RECENT_VISIBLE_LIMIT] and
                             any(linked==ticket and durable.get(fid)==session.favorite_records.get(fid)
                                     and fid in durable for fid,linked in session.favorites.items()))
            if stale or explicit_recent or strong_possible:
                self._favorite_guard(session,authorize,refresh_guard)
                # Local manual screen must not be granted mid-operation,
                # including a launcher restart. Same bounded busy marker
                # as the favorite native search path; no candidate stored.
                if not joining:
                    operation.enter_context(self._favorite_operation())
                # A failed revalidation is not a new list receipt.
                session.ready=False
                session.revalidate_recent=False
            if action in open_actions:
                # The user explicitly left the old conversation. A rejected
                # new selection must not retain its old action-capable token.
                session.active=None
                session.active_window_receipt=None
            trace("main_activation")
            active=self._main(authorize,activate=True)
            trace("recent_snapshot")
            _,snapshot=self._snapshot(active)
            # Explicit open does not depend on unrelated previews or order.
            # The selected row still requires an exact previously reviewed
            # full label, unique title, same native root and current geometry.
            if action in open_actions:
                previous=entry
                try:
                    entry=refreshed_target(session.snapshot,snapshot,entry)
                except NamedChatError as exc:
                    if action in {"rebind","favorite_open_recent"} and exc.code=="room_ambiguous":
                        reject("app_favorite_rebind_unverified")
                    raise
                if snapshot!=session.snapshot:
                    print("KAKAO_APP_ROOMS target revalidated","relocated",entry.geometry!=previous.geometry,
                          "visible_rows",len(snapshot[-1]),flush=True)
            elif snapshot!=session.snapshot:
                reject("app_room_list_changed")
            scoped_open=action in open_actions and composite_row_receipt(entry)
            if action=="favorite":
                if favorite_id is not None:
                    reject("invalid_app_room_request")
                if sum(e.name==entry.name for e in snapshot[-1])!=1:
                    reject("room_ambiguous")
                bound=next((fid for fid,value in session.favorites.items()
                            if value==ticket and fid in durable),None)
                if bound is None:
                    if any(r["name"]==entry.name for r in durable.values()):
                        reject("app_favorite_rebind_unverified")
                    authorize()
                    record=self.registry.add_favorite(principal,entry.name,session.kinds.get(ticket,"unknown"))
                    bound=record["id"]
                    session.favorites[bound]=ticket
                    session.favorite_records[bound]=record.copy()
                return {"state":"favorite","favorite_id":bound}
            rebind_kind=None
            if action=="rebind":
                record=durable.get(favorite_id)
                if (record is None or record["name"]!=entry.name or
                        sum(e.name==entry.name for e in snapshot[-1])!=1):
                    # Recent row proof has no independently verified room
                    # type. Never guess a stored known type or same-name row.
                    reject("app_favorite_rebind_unverified")
                if favorite_id in session.favorites and session.favorites[favorite_id]!=ticket:
                    reject("app_favorite_rebind_unverified")
                if any(fid!=favorite_id and linked==ticket and fid in durable
                       for fid,linked in session.favorites.items()):
                    reject("app_favorite_rebind_unverified")
                named=active.snapshot_names(entry.name)
                entries=project(named)
                if scoped_open:
                    if (active.shell,active.identity,active.geometry)!=snapshot[:3]:
                        reject("app_room_list_changed")
                    exact_recent_target(entries,entry.name,entry.label,entry.geometry)
                elif entries!=snapshot[-1]:
                    reject("app_room_list_changed")
                states=_filtered_list_observation(named,entry.name)
                if states is None or states.count((entry.geometry,"exact"))!=1 or any(
                        state!="different" for geo,state in states if geo!=entry.geometry):
                    reject("app_favorite_rebind_unverified")
                authorize()
                if record["kind"]=="unknown":
                    session.favorites[favorite_id]=ticket
                    session.favorite_records[favorite_id]=record.copy()
                    return {"state":"rebind","favorite_id":favorite_id}
                # Known kind requires independently opening the explicitly
                # selected exact row, then observing the matching type. No
                # send/draft or automatic title-only selection occurs.
                rebind_kind=record["kind"]
            if ((action not in {"open","favorite_open_recent"} and rebind_kind is None) or
                    (action=="open" and favorite_id is not None) or
                    sum(e.name==entry.name for e in snapshot[-1])!=1):
                reject("room_ambiguous")
            # Ask the existing independent exact-title provider, then select
            # the same reviewed row by geometry; never search again by title.
            trace("exact_row")
            named=active.snapshot_names(entry.name)
            entries=project(named)
            if scoped_open:
                if (active.shell,active.identity,active.geometry)!=snapshot[:3]:
                    reject("app_room_list_changed")
                exact_recent_target(entries,entry.name,entry.label,entry.geometry)
            elif entries!=snapshot[-1]:
                reject("app_room_list_changed")
            states=_filtered_list_observation(named,entry.name)
            if states is None or states.count((entry.geometry,"exact"))!=1 or any(
                    state!="different" for geo,state in states if geo!=entry.geometry):
                reject("room_ambiguous")
            options={"recent_panel":True}
            if scoped_open:
                options["recent_target"]=(entry.geometry,entry.label)
            selected=active.existing_result(entry.name,(named,ActiveMain._structural_search_edit(named,recent=True),states),**options)
            if selected is None:
                reject("app_recent_unverified")
            selected["_uia_exact_result"]=entry.geometry
            row=next(r for r in candidate_result_rows(selected) if tuple(r[1:6])==entry.geometry)
            def check():
                if stale or explicit_recent or strong_possible:
                    self._favorite_guard(session,authorize,refresh_guard)
                current_records={r["id"]:r for r in self.registry.list_favorites(principal)}
                if (explicit_recent and current_records.get(favorite_id)!=record or strong_possible and
                        any(linked==ticket and fid in durable and current_records.get(fid)!=durable[fid]
                            for fid,linked in session.favorites.items())):
                    reject("app_favorite_rebind_unverified")
                if joining:
                    # Foreground is main now. Identity excludes geometry and
                    # foreground, but includes both native IDs and process starts.
                    before=self._favorite_existing_target(record,authorize)
                    if before is None or before.identity()!=_existing.target.identity():
                        reject("app_favorite_room_changed")
                _,latest=self._snapshot(active)
                if scoped_open:
                    if latest[:3]!=snapshot[:3]:
                        reject("app_room_list_changed")
                    exact_recent_target(latest[-1],entry.name,entry.label,entry.geometry)
                elif latest!=snapshot:
                    reject("app_room_list_changed")
            # Consume before attempted selection, never auto-retry.
            session.active=None
            session.ready=False
            trace("native_select")
            focus=self.current.hybrid.select_open(active.shell,selected,row,entry.name,
                                                   authorize=authorize,selection_guard=check)
            trace("render_verify")
            if joining and focus!=_existing.target.focus:
                reject("app_favorite_room_changed")
            result=self.current._finish_open(focus,authorize)
            if result["state"]!="opened":
                reject("app_room_open_unconfirmed")
            # Only the independently observed provider type of this very
            # opened room is persisted. No type inference from row title.
            kind,source=result.get("room_kind"),result.get("room_kind_source")
            verified_kind=kind if (kind,source) in _VERIFIED_KINDS else "unknown"
            missing=kind=="unknown" and source=="metadata_missing"
            authorize()
            self.current.hybrid._guard_room(focus,authorize)
            if rebind_kind is not None:
                if verified_kind!=rebind_kind:
                    session.favorites.pop(favorite_id,None)
                    session.favorite_records.pop(favorite_id,None)
                    reject("app_favorite_rebind_unverified")
                session.favorites[favorite_id]=ticket
                session.favorite_records[favorite_id]=durable[favorite_id].copy()
                session.kinds[ticket]=verified_kind
                self._remember_recent_favorite(session,durable[favorite_id],focus,verified_kind,authorize)
                session.ready=True
                # Rebind only: no action-capable current-room token is
                # issued. The user explicitly opens it from the new list.
                return {"state":"rebind","favorite_id":favorite_id}
            if verified_kind!="unknown":
                session.kinds[ticket]=verified_kind
            else:
                session.kinds.pop(ticket,None)
            # New explicit association is a one-shot comparison of a saved
            # favorite ID and a complete, freshly revalidated recent row.
            # Ordinary row selection alone never rebinds a label-only record.
            links=[fid for fid,linked in session.favorites.items() if linked==ticket and fid in durable]
            if explicit_recent:
                links=[favorite_id]
            if len(links)>1:
                reject("app_favorite_rebind_unverified")
            evidence={}
            target=None
            for fid in links:
                prior_record=durable[fid]
                prior=prior_record["kind"]
                if (prior_record["name"]!=entry.name or
                        {r["id"]:r for r in self.registry.list_favorites(principal)}.get(fid)!=prior_record or
                        prior!="unknown" and verified_kind!=prior or
                        (explicit_recent or strong_possible) and verified_kind=="unknown" and not missing):
                    session.favorites.pop(fid,None)
                    session.favorite_records.pop(fid,None)
                    self._forget_favorite_window(fid)
                    reject("app_favorite_rebind_unverified")
                strong=(scoped_open and (explicit_recent or strong_possible and
                                         session.favorite_records.get(fid)==prior_record)
                        and (verified_kind!="unknown" or missing))
                if strong:
                    self._favorite_guard(session,authorize,refresh_guard)
                    target=self._measure_recent_favorite(prior_record,focus,authorize,recent_row=True)
                    if joining and (target is None or target.identity()!=_existing.target.identity()):
                        self._forget_favorite_window(fid)
                        reject("app_favorite_room_changed")
                    if target is None:
                        self._forget_favorite_window(fid)
                        if explicit_recent:
                            reject("app_favorite_rebind_unverified")
                        strong=False
                    else:
                        previous=self._shared_favorite_windows.get(fid)
                        if (previous is not None and self._matching_favorite_pin(previous,prior_record,target) and
                                previous.kind!="unknown" and verified_kind!="unknown" and previous.kind!=verified_kind):
                            self._forget_favorite_window(fid)
                            reject("app_favorite_rebind_unverified")
                if prior=="unknown" and verified_kind!="unknown":
                    authorize()
                    self.registry.update_favorite_kind(principal,fid,verified_kind)
                actual_record=next((r.copy() for r in self.registry.list_favorites(principal) if r["id"]==fid),None)
                expected_record={**prior_record,"kind":verified_kind}
                if actual_record!=expected_record:
                    reject("app_favorite_rebind_unverified")
                if strong:
                    # Recheck the actual native incarnation and exact
                    # record after all metadata changes, then revoke other
                    # viewers' stale room tokens before publishing a fresh
                    # one. Preserve only the caller's prior list evidence.
                    self._favorite_guard(session,authorize,refresh_guard)
                    if self._favorite_existing_target(actual_record,authorize)!=target:
                        self._forget_favorite_window(fid)
                        reject("app_favorite_room_changed")
                    for other in self.sessions.values():
                        if other is not session:
                            self._invalidate_list(other)
                            other.active=None
                            other.active_window_receipt=None
                            other.previews.clear()
                elif verified_kind!="unknown":
                    self._remember_recent_favorite(session,actual_record,focus,verified_kind,authorize)
                if not explicit_recent and session.favorite_records.get(fid)==prior_record:
                    session.favorite_records[fid]=actual_record.copy()
            authorize()
            self.current.hybrid._guard_room(focus,authorize)
            if target is not None:
                self._favorite_guard(session,authorize,refresh_guard)
                if (self._favorite_existing_target(actual_record,authorize)!=target or
                        {r["id"]:r for r in self.registry.list_favorites(principal)}.get(fid)!=actual_record):
                    self._forget_favorite_window(fid)
                    reject("app_favorite_room_changed")
                if not self._remember_favorite_window(session,actual_record,target,verified_kind,False,recent_row=True):
                    reject("app_favorite_rebind_unverified")
                session.favorites[fid]=ticket
                session.favorite_records[fid]=actual_record.copy()
                evidence={"favorite_id":fid,"write_evidence":"exact_recent_row","bound_kind":verified_kind}
                print("KAKAO_APP_FAVORITE write_evidence exact_recent_row",flush=True)
            room_id=secrets.token_urlsafe(24)
            session.previews.clear()
            session.active=(room_id,focus)
            if target is not None:
                session.active_window_receipt=(room_id,target)
            # Retained display rows still need individual fresh proofs; do
            # not claim the unseen entire recent list was refreshed.
            session.ready=not (stale or joining)
            session.revalidate_recent=stale or joining
            trace("published")
            return {"state":"opened","room_id":room_id,"name":focus.title,
                    "room_kind":verified_kind,**evidence,**({"recent_revalidate":True} if stale else {})}

    def bind_previews(self,owner,room_id,previews):
        session=self._session(owner)
        if not session.active or session.active[0]!=room_id:
            reject("app_room_changed")
        session.previews=set(previews)

    def guard_preview(self,owner,room_id,media_id,authorize):
        self.guard_room(owner,room_id,authorize,allow_read_only=True)
        if media_id not in self._session(owner).previews:
            reject("app_room_changed")

    def _active_session(self,owner,room_id):
        session=self._session(owner)
        if (not isinstance(session.active,tuple) or len(session.active) not in {2,3} or
                (len(session.active)==3 and session.active[2]!="read_only") or
                not secrets.compare_digest(room_id,session.active[0])):
            reject("app_room_ticket_expired")
        return session

    def room_access(self,owner,room_id):
        """Read the already bound capability under the desktop transaction."""
        session=self._active_session(owner,room_id)
        return "read_only" if len(session.active)==3 else "read_write"

    def guard_room(self,owner,room_id,authorize,*,allow_read_only=False):
        """Default is the existing action guard; only GET reads opt in."""
        authorize()
        if self.favorite_search_active():
            reject("app_favorite_search_pending")
        session=self._active_session(owner,room_id)
        if len(session.active)==3 and not allow_read_only:
            # All draft, text/photo send and server flow guards call the
            # default path. Refuse before any composer/input/action lookup.
            reject("app_room_read_only")
        expected=session.active[1]
        actual=self.current.focus(authorize)
        if expected!=actual:
            session.active=None
            reject("app_room_changed")
        self.current.hybrid._guard_room(expected,authorize)
        receipt=session.active_window_receipt
        if receipt is not None and receipt[0]==room_id:
            actual=_measure("room",expected.title,self.current.hybrid.desktop)
            if (actual.identity()!=receipt[1].identity() or not actual.native.foreground or
                    not _installed_main_mapping(actual)):
                session.active=None
                session.active_window_receipt=None
                reject("app_room_changed")
            # Fresh geometry may follow an independently measured user
            # resize, but cannot change the bound HWND, XID or PID/start.
            authorize()
        return expected
