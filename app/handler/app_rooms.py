"""Session-bound recent chat rows; no durable Kakao room ID is exposed by UIA."""
from dataclasses import dataclass, field
import hashlib
import secrets
import time

from app.desktop.desktop_control import desktop_transaction, DesktopError, _run
from app.handler.auto_self_room import _main_shell
from app.handler.closed_room_target import shell_identity
from app.handler.hybrid_room import candidate_result_rows
from app.handler.named_chat import NamedChatError
from app.uia.automatic_navigation import ActiveMain, _filtered_list_observation
from app.uia.search_row_names import _bounded_name, _title_text, _NAME_SOURCES


def reject(code):
    raise NamedChatError(code)


@dataclass(frozen=True)
class Entry:
    geometry: tuple
    name: str
    label: str


def project(frame):
    """Exact-root UIA Name and row geometry only; never skip an unread row."""
    if frame.get("_native_view") != "chats":
        reject("app_chat_list_required")
    edit = ActiveMain._structural_search_edit(frame)
    if edit is None or not edit[10] & 512 or edit[10] & 1024:
        reject("app_clear_chat_search")
    rows = sorted(candidate_result_rows(frame), key=lambda r: (r[2], r[1]))
    if not rows or len(rows) > 12:
        reject("app_recent_unverified")
    names = {v["id"]: v for v in frame.get("names", [])}
    if len(names) != len(frame.get("names", [])):
        reject("app_recent_unverified")
    entries = []
    previous_bottom = -1
    for row in rows:
        if row[2] < previous_bottom:
            reject("app_recent_unverified")
        previous_bottom = row[2]+row[4]
        evidence=names.get(row[0], {})
        label=evidence.get("name")
        if (evidence.get("status")!="read" or evidence.get("source") not in _NAME_SOURCES
                or not _bounded_name(label)):
            reject("app_recent_unverified")
        name=label.partition(", ")[0]
        if not _title_text(name) or name.strip()!=name or len(name)>120:
            reject("app_recent_unverified")
        entries.append(Entry(tuple(row[1:6]), name, label))
    return tuple(entries)


@dataclass
class Session:
    expiry: float
    snapshot: tuple | None = None
    tickets: dict = field(default_factory=dict)
    favorites: dict = field(default_factory=dict)
    active: tuple | None = None
    ready: bool = False


class AppRooms:
    def __init__(self, current, *, clock=time.monotonic):
        self.current=current
        self.clock=clock
        self.sessions={}

    def _session(self, owner):
        now=self.clock()
        self.sessions={key:s for key,s in self.sessions.items() if s.expiry>=now}
        key=hashlib.sha256(owner.encode()).digest()
        if key not in self.sessions:
            if len(self.sessions)>=64:
                reject("app_rooms_busy")
            self.sessions[key]=Session(now+3600)
        return self.sessions[key]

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
                _run("xdotool","windowactivate","--sync",str(shell.id),timeout=3)
        shell=shell_identity(shell.id, focused=True)
        active=ActiveMain(shell,authorize,self.current.hybrid.desktop)
        if activate:
            active.ensure_tab("chats")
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
                "can_open":valid and sum(e.name==entry.name for e in entries)==1}

    def list(self,owner,authorize):
        with desktop_transaction(timeout=5):
            authorize()
            session=self._session(owner)
            session.active=None
            session.ready=False
            active=self._main(authorize,activate=True)
            _,snapshot=self._snapshot(active)
            _,second=self._snapshot(active)
            if snapshot!=second:
                reject("app_room_list_changed")
            if session.snapshot!=snapshot:
                session.tickets={}
                session.snapshot=snapshot
            entries=snapshot[-1]
            session.ready=True
            for entry in entries[:5]:
                if entry not in session.tickets.values():
                    session.tickets[secrets.token_urlsafe(24)]=entry
            recent=[self._wire(ticket,e,entries,ticket in session.favorites)
                    for e in entries[:5] for ticket,value in session.tickets.items() if value==e]
            favorites=[self._wire(ticket,e,entries,True,valid=session.tickets.get(ticket)==e)
                       for ticket,e in session.favorites.items()]
            return {"state":"recent","rooms":recent,"favorites":favorites,"favorite_scope":"session"}

    def action(self,owner,action,ticket,authorize):
        with desktop_transaction(timeout=5):
            authorize()
            session=self._session(owner)
            if action=="unfavorite":
                if ticket not in session.favorites:
                    reject("app_room_ticket_expired")
                del session.favorites[ticket]
                return {"state":"unfavorite"}
            entry=session.tickets.get(ticket)
            if entry is None or not session.ready:
                reject("app_room_ticket_expired")
            active=self._main(authorize,activate=True)
            fresh,snapshot=self._snapshot(active)
            if snapshot!=session.snapshot:
                reject("app_room_list_changed")
            if action=="favorite":
                if len(session.favorites)>=20 and ticket not in session.favorites:
                    reject("app_favorites_full")
                session.favorites[ticket]=entry
                return {"state":"favorite"}
            if action!="open" or sum(e.name==entry.name for e in snapshot[-1])!=1:
                reject("room_ambiguous")
            # Ask the existing independent exact-title provider, then select
            # the same reviewed row by geometry; never search again by title.
            named=active.snapshot_names(entry.name)
            if project(named)!=snapshot[-1]:
                reject("app_room_list_changed")
            states=_filtered_list_observation(named,entry.name)
            if states is None or states.count((entry.geometry,"exact"))!=1 or any(
                    state!="different" for geo,state in states if geo!=entry.geometry):
                reject("room_ambiguous")
            selected=active.existing_result(entry.name,(named,ActiveMain._structural_search_edit(named),states))
            if selected is None:
                reject("app_recent_unverified")
            selected["_uia_exact_result"]=entry.geometry
            row=next(r for r in candidate_result_rows(selected) if tuple(r[1:6])==entry.geometry)
            def check():
                _,latest=self._snapshot(active)
                if latest!=snapshot:
                    reject("app_room_list_changed")
            # Consume before attempted selection, never auto-retry.
            session.active=None
            session.ready=False
            focus=self.current.hybrid.select_open(active.shell,selected,row,entry.name,
                                                   authorize=authorize,selection_guard=check)
            result=self.current._finish_open(focus,authorize)
            if result["state"]!="opened":
                reject("app_room_open_unconfirmed")
            room_id=secrets.token_urlsafe(24)
            session.active=(room_id,focus)
            return {"state":"opened","room_id":room_id,"name":focus.title}

    def guard_room(self,owner,room_id,authorize):
        """Caller holds desktop transaction; verify opaque token and actual Focus."""
        authorize()
        session=self._session(owner)
        if session.active is None or not secrets.compare_digest(room_id,session.active[0]):
            reject("app_room_ticket_expired")
        expected=session.active[1]
        actual=self.current.focus(authorize)
        if expected!=actual:
            session.active=None
            reject("app_room_changed")
        self.current.hybrid._guard_room(expected,authorize)
        return expected
