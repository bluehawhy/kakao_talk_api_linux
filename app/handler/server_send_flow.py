"""One-click native app send. Durable request fence before the first UI action.

No OCR, plaintext persistence, automatic replay, or post-dispatch retry.
The legacy staged native app and photo routes share the requests ID namespace.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import hmac
import sqlite3
from threading import Lock, Thread
import time

from fastapi import HTTPException

from app.desktop.desktop_control import DesktopError, desktop_transaction
from app.handler.chat_actions import validate_text
from app.handler.current_chat import NativeDraft, _viewer_digest, _DRAFT_SEND_REASONS
from app.handler.internal_draft import DraftRejected, composer_rect, read_native_draft
from app.handler.internal_room_target import RoomTargetError
from app.handler.named_chat import NamedChatError
from app.handler.room_send_button import _BUTTON_REASONS
from app.handler.visual_composer import _digest
from app.runtime.ocr_policy import automated_uia_only
from app.uia import tab_retry

_FAILURES = (NamedChatError, RoomTargetError, DesktopError, DraftRejected, OSError, ValueError, HTTPException)
_ACTIVE = frozenset({"queued", "running", "verifying"})
_BLOCK_REASONS = frozenset({
    "app_room_changed", "app_room_ticket_expired", "app_room_read_only", "strict_direct_room_changed",
    "server_send_existing_draft", "server_send_retry_unverified", "server_send_tail_changed",
    "server_send_deadline", "app_draft_binding_unverified", "app_send_tail_unverified",
    "hybrid_frame_changed", "hybrid_window_geometry_changed", "hybrid_composer_not_empty",
    "hybrid_composer_unverified", "hybrid_draft_unverified", "strict_uia_empty_unverified",
    "strict_uia_draft_unverified", "composer_multiline_writer_unavailable", "current_send_button_unverified",
    "send_history_text_unverified", "strict_direct_previous_send_unknown", "current_draft_unverified",
    "invalid_chat_request", "pending_recovery_room_changed", "request_state_changed",
    "app_recent_send_pending", "app_recent_draft_pending", "server_send_manual_active", "server_send_lifecycle_busy",
}) | frozenset("current_draft_unverified_"+r for r in _DRAFT_SEND_REASONS) | frozenset(
    "current_send_button_unverified_"+r for r in _BUTTON_REASONS)



@dataclass(frozen=True)
class Confirmation:
    owner: str
    room_id: str
    focus: object
    data: dict
    edit: list
    baseline: tuple
    digest: bytes
    expires: float


def _append_verified(before, after, digest):
    """Exactly one new final outgoing, allowing older items to scroll off.

    Reject ambiguous anchors (including repeated same text/time), absent or
    expanded older history, distinct interleavings and missing final evidence.
    """
    if not before or not after or len(after) < 2:
        return False
    prior = tuple(after[:-1])
    anchor = before[-1]
    return (len(prior) <= len(before) and prior == tuple(before[-len(prior):])
            and before.count(anchor) == 1 and after.count(anchor) == 1
            and hmac.compare_digest(after[-1][0], digest))


class ServerSendFlow:
    def __init__(self, current, rooms, *, work_guard=lambda:None):
        self.current, self.rooms = current, rooms
        self.work_guard=work_guard
        self.service = current.service
        self.ledger = self.service.ledger
        self._lock = Lock()
        self._active = None
        self._proofs = {}
        self._blocked_proofs = {}
        self._reconcile_gate = Lock()

    def busy(self):
        return self._active is not None

    @staticmethod
    def _table(conn):
        conn.execute("""CREATE TABLE IF NOT EXISTS server_send_flow(
            id TEXT PRIMARY KEY, payload TEXT NOT NULL, stage TEXT NOT NULL,
            state TEXT NOT NULL, reason TEXT, cleared INTEGER NOT NULL,
            outgoing INTEGER NOT NULL)""")

    def _read(self, key):
        try:
            with closing(self.ledger._connect()) as conn:
                self._table(conn)
                return conn.execute("""SELECT payload,stage,state,reason,cleared,outgoing
                    FROM server_send_flow WHERE id=?""", (key,)).fetchone()
        except sqlite3.Error:
            raise NamedChatError("request_store_unavailable", 503) from None

    def _reserve(self, key, fingerprint):
        # Atomically fence the shared legacy request ID and new metadata.
        # The `prepared` row cannot be dispatched by any public legacy route.
        try:
            with closing(self.ledger._connect()) as conn:
                self._table(conn)
                conn.execute("BEGIN IMMEDIATE")
                if conn.execute("SELECT 1 FROM requests WHERE id=?", (key,)).fetchone():
                    raise NamedChatError("request_id_already_used")
                conn.execute("INSERT INTO requests VALUES(?,?,'prepared')", (key, fingerprint))
                conn.execute("INSERT INTO server_send_flow VALUES(?,?, 'queued','queued',NULL,0,0)", (key, fingerprint))
                conn.commit()
        except sqlite3.Error:
            raise NamedChatError("request_store_unavailable", 503) from None

    def _update(self, key, stage, state, reason=None, *, cleared=False, outgoing=False):
        try:
            with closing(self.ledger._connect()) as conn:
                if conn.execute("""UPDATE server_send_flow SET stage=?,state=?,reason=?,cleared=?,outgoing=?
                    WHERE id=?""", (stage,state,reason,int(cleared),int(outgoing),key)).rowcount != 1:
                    raise NamedChatError("request_state_changed")
        except sqlite3.Error:
            raise NamedChatError("request_store_unavailable", 503) from None

    def _dispatch_reserve(self,key,fingerprint):
        # Replace the immutable submission placeholder with the same canonical
        # room/text fingerprint used by all existing strict send guards.
        # Commit before any possible native send event.
        try:
            with closing(self.ledger._connect()) as conn:
                conn.execute("BEGIN IMMEDIATE")
                row=conn.execute("SELECT payload FROM server_send_flow WHERE id=?",(key,)).fetchone()
                if row is None or conn.execute("""UPDATE requests SET fingerprint=?,state='dispatching'
                    WHERE id=? AND state='prepared' AND fingerprint=?""",(fingerprint,key,row[0])).rowcount!=1:
                    raise NamedChatError("request_state_changed")
                conn.commit()
        except sqlite3.Error:
            raise NamedChatError("request_store_unavailable",503) from None

    def _receipt(self,key,row):
        _,stage,state,reason,cleared,outgoing=row
        if self._active==key and state not in _ACTIVE:
            # A terminal receipt is never published before the worker has
            # released its exclusive desktop work, even after a partial read.
            state,stage="verifying","verify_result"
        if (state in _ACTIVE or state=="dispatched_unconfirmed") and self._active != key:
            previous=self.ledger.read(key,existing_only=True)
            if previous and previous[1]=="outgoing_bubble_verified":
                state,stage,reason,cleared,outgoing="outgoing_bubble_verified","complete",None,1,1
            elif state in _ACTIVE:
                # An absent in-process job is not proof that some other PID
                # has released desktop work. GET fences it under the same
                # OS transaction lock before publishing a terminal state.
                state,stage,reason="running","interrupted","server_send_interrupted"
        return {"state":state,"stage":stage,"reason":reason,"composer_empty_verified":bool(cleared),
                "outgoing_verified":bool(outgoing),"delivery_verified":False}

    def submit(self,key,owner,room_id,text,authorize):
        authorize()
        text=validate_text(text)
        fingerprint=self.service._fingerprint("\0server-send-flow:"+room_id,text)
        with self._lock:
            row=self._read(key)
            if row is not None:
                if not hmac.compare_digest(row[0],fingerprint):
                    raise NamedChatError("request_id_payload_conflict")
                return self._receipt(key,row)
            if self._active is not None:
                raise NamedChatError("server_send_busy")
            self._reserve(key,fingerprint)
            self._active=key
            try:
                Thread(target=self._run,args=(key,owner,room_id,text,authorize),daemon=True,
                       name="kakao-server-send-flow").start()
            except RuntimeError:
                self.ledger.block_unattempted(key)
                self._update(key,"complete","blocked","server_send_worker_unavailable")
                self._active=None
            return self._receipt(key,self._read(key))

    def _guard(self,owner,room_id,auth,expected=None):
        focus=self.rooms.guard_room(owner,room_id,auth)
        if expected is not None and focus!=expected:
            raise NamedChatError("app_room_changed")
        return focus

    def _exact(self,focus,text,auth):
        return self.current.hybrid.verify_accessibility(focus,text,authorize=auth,max_attempts=1)[:2]

    def _tail(self,focus,data,auth):
        tail=self.current._app_tail(focus,data,auth)
        if not tail or tail.count(tail[-1])!=1 or any(not isinstance(item[1],str) or not item[1] for item in tail):
            raise NamedChatError("app_send_tail_unverified")
        return tuple(tail)

    def _read_empty(self,proof,auth):
        h=self.current.hybrid
        self._guard(proof.owner,proof.room_id,auth,proof.focus)
        h._guard_composer_geometry(proof.focus,proof.data,auth)
        data,edit,_=h._snapshot_native_composer(proof.focus,auth,require="empty",max_attempts=1)
        result=(bool(edit[10]&512) and not edit[10]&(1024|16384)
                and h._same_native_composer(proof.data,proof.edit,data,edit)
                and read_native_draft(proof.focus,rect=composer_rect(data,edit))=="")
        self._guard(proof.owner,proof.room_id,auth,proof.focus)
        h._guard_composer_geometry(proof.focus,data,auth)
        return result

    def _blocked_empty(self,key,proof,auth):
        if not self._read_empty(proof,auth):
            return
        # Empty is proved without a native action. Restore no old draft proof;
        # remove only the exact same-owner staged proof whose value was cleared.
        old=self.current._drafts.get(proof.focus)
        if isinstance(old,NativeDraft) and old.viewer==_viewer_digest(proof.owner) and old.digest==proof.digest:
            self.current._drafts.pop(proof.focus,None)
        row=self._read(key)
        if row and row[2] in {"blocked","already_present"}:
            self._update(key,"complete",row[2],row[3],cleared=True)
            self.rooms.note_server_send_result(proof.owner,key,row[2],cleared=True)
            self._blocked_proofs.pop(key,None)

    def _confirm(self,proof,auth):
        h=self.current.hybrid
        self._guard(proof.owner,proof.room_id,auth,proof.focus)
        h._guard_composer_geometry(proof.focus,proof.data,auth)
        cleared=outgoing=False
        try:
            data,edit,_=h._snapshot_native_composer(proof.focus,auth,require="empty",max_attempts=1)
            if (h._same_native_composer(proof.data,proof.edit,data,edit) and edit[10]&512
                    and not edit[10]&(1024|16384)
                    and read_native_draft(proof.focus,rect=composer_rect(data,edit))==""):
                h._guard_composer_geometry(proof.focus,data,auth)
                cleared=True
        except _FAILURES:
            pass
        self._guard(proof.owner,proof.room_id,auth,proof.focus)
        h._guard_composer_geometry(proof.focus,proof.data,auth)
        try:
            after=self._tail(proof.focus,proof.data,auth)
            outgoing=_append_verified(proof.baseline,after,proof.digest)
        except _FAILURES:
            pass
        self._guard(proof.owner,proof.room_id,auth,proof.focus)
        h._guard_composer_geometry(proof.focus,proof.data,auth)
        # Both observations must be contemporaneous in the same room; a second
        # exact empty read catches a changed composer during the history scan.
        if cleared and outgoing:
            try:
                data,edit,_=h._snapshot_native_composer(proof.focus,auth,require="empty",max_attempts=1)
                cleared=(bool(edit[10]&512) and not edit[10]&(1024|16384)
                    and h._same_native_composer(proof.data,proof.edit,data,edit)
                    and read_native_draft(proof.focus,rect=composer_rect(data,edit))=="")
                self._guard(proof.owner,proof.room_id,auth,proof.focus)
                h._guard_composer_geometry(proof.focus,data,auth)
            except _FAILURES:
                cleared=False
        return cleared,outgoing

    def _record_confirmation(self,key,proof,auth):
        cleared,outgoing=self._confirm(proof,auth)
        if cleared and outgoing:
            auth()
            self.ledger.change(key,"dispatched_unconfirmed","outgoing_bubble_verified")
            self._update(key,"complete","outgoing_bubble_verified",cleared=True,outgoing=True)
            self.rooms.note_server_send_result(proof.owner,key,"outgoing_bubble_verified",cleared=True)
            self._proofs.pop(key,None)
            return True
        self._update(key,"complete","dispatched_unconfirmed","server_send_confirmation_pending",cleared=cleared,outgoing=outgoing)
        self.rooms.note_server_send_result(proof.owner,key,"dispatched_unconfirmed")
        return False

    def _run(self,key,owner,room_id,text,authorize):
        deadline=time.monotonic()+90
        def auth():
            if time.monotonic()>=deadline:
                raise NamedChatError("server_send_deadline")
            authorize()
            self.work_guard()
        reserved=False
        try:
            with automated_uia_only(),tab_retry.operation_policy(retry=False),desktop_transaction(timeout=5):
                auth()
                request_row=self.ledger.read(key,existing_only=True)
                if request_row is None or request_row[1]!="prepared":
                    raise NamedChatError("request_state_changed")
                self._update(key,"input","running")
                focus=self._guard(owner,room_id,auth)
                self.rooms.begin_server_send(owner,key,focus)
                # Existing staged proof belongs to the explicit prior draft
                # workflow, not this one-click request. Native paste itself
                # also independently proves an empty Edit before any keys.
                previous=self.current._drafts.get(focus)
                self._blocked_proofs={k:v for k,v in self._blocked_proofs.items() if v.expires>time.monotonic()}
                # Capture exact composer geometry read-only. On failure of
                # the input operation, this lets the same owner later prove
                # manual clearing, even if the initial composer was nonempty.
                empty_proof=None
                try:
                    data,edit,_=self.current.hybrid._snapshot_native_composer(focus,auth,require="known",max_attempts=1)
                    old_digest=previous.digest if isinstance(previous,NativeDraft) else _digest(text)
                    empty_proof=Confirmation(owner,room_id,focus,data,list(edit),(),old_digest,time.monotonic()+180)
                    if len(self._blocked_proofs)<64:
                        self._blocked_proofs[key]=empty_proof
                except _FAILURES:
                    pass
                if isinstance(previous,NativeDraft):
                    # Preserve an old staged draft unless the actual same
                    # native Edit is freshly proved empty by both providers.
                    try:
                        if (empty_proof is None or previous.viewer!=_viewer_digest(owner)
                                or not self._read_empty(empty_proof,auth)):
                            raise NamedChatError("server_send_existing_draft")
                    except _FAILURES:
                        raise NamedChatError("server_send_existing_draft") from None
                self.current.draft(text,auth,viewer=owner,expected_focus=focus)
                self._guard(owner,room_id,auth,focus)
                self._update(key,"verify_draft","running")
                current,edit=self._exact(focus,text,auth)
                self._blocked_proofs={k:v for k,v in self._blocked_proofs.items() if v.expires>time.monotonic()}
                if len(self._blocked_proofs)<64:
                    self._blocked_proofs[key]=Confirmation(owner,room_id,focus,current,list(edit),(),_digest(text),time.monotonic()+180)
                try:
                    baseline=self._tail(focus,current,auth)
                except NamedChatError:
                    # The existing prepare guard may safely fit a clipped
                    # viewport. Without an independent initial baseline no
                    # replan is possible, but a fresh fitted proof may send.
                    baseline=None
                # One retry is permitted *only* when the first pure prepare
                # operation rejected its button plan (no dispatch call was
                # possible), with unchanged exact native draft+tail+geometry.
                self._update(key,"prepare_send","running")
                for attempt in range(2):
                    try:
                        prepared=self.current._prepare_send(key,auth,owner,None,
                            app_binding=(focus,_digest(text)),server_reserved=True)
                        break
                    except NamedChatError as exc:
                        if attempt or baseline is None or not exc.code.startswith("current_send_button_unverified"):
                            raise
                        self._guard(owner,room_id,auth,focus)
                        fresh,new_edit=self._exact(focus,text,auth)
                        if (not self.current.hybrid._same_native_composer(current,edit,fresh,new_edit)
                                or self._tail(focus,fresh,auth)!=baseline):
                            raise NamedChatError("server_send_retry_unverified") from None
                if isinstance(prepared,dict):
                    self._update(key,"complete","already_present","already_present")
                    self.rooms.note_server_send_result(owner,key,"already_present")
                    return
                actual,proof,observed,verified,verified_edit,plan,fingerprint,anchor=prepared
                if actual!=focus or observed!=text or not hmac.compare_digest(proof.digest,_digest(text)):
                    raise NamedChatError("app_draft_binding_unverified")
                h=self.current.hybrid
                final,final_edit=self._exact(focus,text,auth)
                if not h._same_native_composer(verified,verified_edit,final,final_edit):
                    raise NamedChatError("hybrid_frame_changed")
                final_tail=self._tail(focus,final,auth)
                # Fit viewport may change before initial planning; after that
                # no action is allowed unless complete outgoing baseline agrees.
                if (baseline is not None and final_tail!=baseline) or final_tail[-1]!=anchor:
                    raise NamedChatError("server_send_tail_changed")
                recent,recent_edit=self._exact(focus,text,auth)
                if not h._same_native_composer(final,final_edit,recent,recent_edit):
                    raise NamedChatError("hybrid_frame_changed")
                final,final_edit=recent,recent_edit
                h._native_composer_focus(focus,final,final_edit,auth)
                self._guard(owner,room_id,auth,focus)
                if time.monotonic()>=proof.expires:
                    raise NamedChatError("current_draft_unverified")
                self._update(key,"dispatch","running")
                self._dispatch_reserve(key,fingerprint)
                reserved=True
                self._blocked_proofs.pop(key,None)
                self.current._drafts[focus]=None
                auth()
                # Exactly one call. Any exception/timeout here remains unknown.
                self.current.send_button.dispatch(focus,final,final_edit,plan,auth,expected_text=text)
                self.ledger.change(key,"dispatching","dispatched_unconfirmed")
                self.current._recovery_viewers.pop(_viewer_digest(owner),None)
                confirmation=Confirmation(owner,room_id,focus,final,list(final_edit),final_tail,
                                          _digest(text),time.monotonic()+180)
                self._proofs={k:v for k,v in self._proofs.items() if v.expires>time.monotonic()}
                if len(self._proofs)<64:
                    self._proofs[key]=confirmation
                self._update(key,"verify_result","verifying")
                for delay in (.35,.8):
                    time.sleep(delay)
                    auth()
                    if self._record_confirmation(key,confirmation,auth):
                        return
        except Exception as exc:
            # Fixed reasons only; no exception strings, native values or tokens.
            try:
                previous=self.ledger.read(key,existing_only=True)
                if previous and previous[1]=="outgoing_bubble_verified":
                    self._update(key,"complete","outgoing_bubble_verified",cleared=True,outgoing=True)
                elif previous and previous[1]=="dispatched_unconfirmed":
                    self._update(key,"complete","dispatched_unconfirmed","server_send_confirmation_pending")
                elif reserved or previous and previous[1] in {"dispatching","dispatch_unknown"}:
                    if previous and previous[1]=="dispatching":
                        self.ledger.change(key,"dispatching","dispatch_unknown")
                    self._update(key,"complete","dispatch_unknown","server_send_dispatch_unknown")
                else:
                    self.ledger.block_unattempted(key)
                    code=exc.code if isinstance(exc,(NamedChatError,RoomTargetError)) else None
                    reason=code if code in _BLOCK_REASONS else "server_send_blocked"
                    self._update(key,"complete","blocked",reason)
                    proof=self._blocked_proofs.get(key)
                    if proof is not None:
                        try:
                            with desktop_transaction(timeout=1):
                                self._blocked_empty(key,proof,auth)
                        except _FAILURES:
                            pass
                state=self._read(key)
                if state is not None:
                    with desktop_transaction(timeout=1):
                        self.rooms.note_server_send_result(owner,key,state[2],cleared=bool(state[4]))
            except Exception:
                # The committed fence, not a diagnostic write, controls replay.
                pass
        finally:
            with self._lock:
                if self._active==key:
                    self._active=None

    def status(self,key,owner,authorize):
        authorize()
        deadline=time.monotonic()+20
        def auth():
            if time.monotonic()>=deadline:
                raise NamedChatError("server_send_deadline")
            authorize()
        row=self._read(key)
        if row is None:
            raise NamedChatError("request_not_found",404)
        if row[2] in _ACTIVE and self._active!=key:
            try:
                with desktop_transaction(timeout=.3):
                    auth()
                    # An interrupted queued worker must recheck prepared state
                    # after this lock before any native action. A running
                    # worker holds the same lock, so cannot be fenced early.
                    previous=self.ledger.read(key,existing_only=True)
                    if previous and previous[1] in {"prepared","blocked"}:
                        self.ledger.block_unattempted(key)
                        self._update(key,"complete","blocked","server_send_interrupted")
                    elif previous and previous[1]=="dispatching":
                        self.ledger.change(key,"dispatching","dispatch_unknown")
                        self._update(key,"complete","dispatch_unknown","server_send_interrupted")
                    elif previous and previous[1] in {"dispatch_unknown","dispatched_unconfirmed"}:
                        self._update(key,"complete",previous[1],"server_send_interrupted")
                    elif previous and previous[1]=="outgoing_bubble_verified":
                        self._update(key,"complete","outgoing_bubble_verified",cleared=True,outgoing=True)
            except _FAILURES:
                pass
            row=self._read(key)
        receipt=self._receipt(key,row)
        proof=self._proofs.get(key)
        if (receipt["state"]=="dispatched_unconfirmed" and self._active!=key and proof is not None
                and proof.owner==owner and proof.expires>time.monotonic() and self._reconcile_gate.acquire(blocking=False)):
            try:
                with automated_uia_only(),tab_retry.operation_policy(retry=False),desktop_transaction(timeout=1):
                    authorize()
                    current=self.ledger.read(key,existing_only=True)
                    if current and current[1]=="dispatched_unconfirmed":
                        self._record_confirmation(key,proof,auth)
            except _FAILURES:
                pass
            finally:
                self._reconcile_gate.release()
            receipt=self._receipt(key,self._read(key))
        blocked=self._blocked_proofs.get(key)
        if (receipt["state"] in {"blocked","already_present"} and not receipt["composer_empty_verified"]
                and self._active!=key and blocked is not None and blocked.owner==owner
                and blocked.expires>time.monotonic() and self._reconcile_gate.acquire(blocking=False)):
            try:
                with automated_uia_only(),tab_retry.operation_policy(retry=False),desktop_transaction(timeout=1):
                    self._blocked_empty(key,blocked,auth)
            except _FAILURES:
                pass
            finally:
                self._reconcile_gate.release()
            receipt=self._receipt(key,self._read(key))
        return receipt
