"""One explicit developer room search through the verified native Search flow.

No OCR, coordinates from the caller, keyboard fallback, send, draft or room
capability. Only the original query authored by this call may be cleared.
"""
from dataclasses import replace
import os
import time

from app.desktop.desktop_control import DesktopError
from app.desktop.window_switch import Target, _measure, _x11_foreground
from app.handler.app_account import _installed_main_mapping
from app.handler.auto_self_room import _main_shell
from app.handler.internal_room_target import open_registered_room
from app.handler.named_chat import NamedChatError
from app.uia.automatic_navigation import ActiveMain
from app.uia.favorite_search import SearchReceipt, SearchBlocked, begin_search, verify_search, clear_search, _bind


def _reject(code):
    raise NamedChatError(code)


def _same_instance(main,room):
    return (main.focus.pid,main.focus.process_start,main.native.pid,main.native.process_start)==(
            room.focus.pid,room.focus.process_start,room.native.pid,room.native.process_start)


def _matches_shell(target,shell):
    return (target.focus.window,target.focus.pid,target.focus.process_start,target.focus.title)==(
            shell.id,shell.pid,shell.process_start,shell.title)


def _owner_row(receipt,name):
    """Only an independently exposed reserved self marker and configured owner."""
    owner=os.environ.get("KAKAO_WEB_AUTO_SELF_CHAT_NAME","")
    if not owner or name!=owner or not isinstance(receipt.label,str):
        return False
    marker="나와의 채팅, "+owner
    return receipt.label==marker or receipt.label.startswith(marker+", ")


def _verify_candidate(receipt,name):
    if (not isinstance(receipt,SearchReceipt) or receipt.name!=name or receipt.candidate is None or
            not isinstance(receipt.label,str) or not receipt.label or receipt.visibility not in {"complete","visible_only"} or
            not receipt.entries or len({key for key,_ in receipt.entries})!=len(receipt.entries) or
            any(value not in {"exact","different"} for _,value in receipt.entries) or
            [key for key,state in receipt.entries if state=="exact"]!=[receipt.candidate]):
        _reject("current_named_search_unverified")
    self_row=_owner_row(receipt,name)
    configured_self=bool(os.environ.get("KAKAO_WEB_AUTO_SELF_CHAT_NAME")) and name==os.environ.get("KAKAO_WEB_AUTO_SELF_CHAT_NAME")
    if configured_self and not self_row:
        _reject("current_named_self_unverified")
    # The Wine Scroll/complete proof is frequently unavailable. The only
    # visibility-limited automatic exception is the positively marked own
    # room; ordinary names still need the full independent uniqueness proof
    # or the pre-existing human review route, rather than hidden-name guesses.
    if receipt.visibility!="complete" and not self_row:
        _reject("current_named_search_ambiguous")
    return self_row


def open_verified_named(hybrid,name,authorize):
    """Open an absent exact room, clear our verified query, return exact room.

    Called only from the explicit CurrentChat open action while the caller
    owns the existing desktop transaction. Never re-enter a query or repeat
    an uncertain click/clear/return. The current native draft/send flow is
    separate and receives no new authorization from this helper.
    """
    started=time.monotonic()
    def timing(stage):
        nonlocal started
        now=time.monotonic()
        print("KAKAO_CURRENT_NAMED_SEARCH_LATENCY",stage,int((now-started)*1000),flush=True)
        started=now
    desktop=hybrid.desktop
    authorize()
    shell=_main_shell(adaptive=True)
    before=_measure("main",None,desktop)
    if not isinstance(before,Target) or before.scope!="main" or not _matches_shell(before,shell) or not _installed_main_mapping(before):
        _reject("current_named_main_unverified")
    # Same native activation already used by the developer Open path.
    hybrid.native.activate(shell,authorize=authorize)
    active=ActiveMain(shell,authorize,desktop)
    active.ensure_tab("chats")
    main=_measure("main",None,desktop)
    if (main.identity()!=before.identity() or not main.native.foreground or _x11_foreground()!=main.focus.window or
            main.rect!=active.geometry or not _matches_shell(main,active.shell) or not _installed_main_mapping(main)):
        _reject("current_named_main_unverified")
    active._check_identity((main.native.hwnd,main.native.pid))
    timing("main")

    def original_main(receipt,*,foreground):
        authorize()
        current=_measure("main",None,desktop)
        expected_native=replace(main.native,foreground=foreground)
        if (not isinstance(receipt,SearchReceipt) or receipt.shell!=active.shell or receipt.geometry!=main.rect or
                receipt.identity!=(main.native.hwnd,main.native.pid) or receipt.native!=main.native or
                current.identity()!=main.identity() or current.rect!=main.rect or current.native!=expected_native or
                not _installed_main_mapping(current) or (foreground and _x11_foreground()!=current.focus.window)):
            _reject("current_named_main_unverified")
        return current

    def clear_before_selection(receipt):
        # A receipt only exists after begin_search independently proved its
        # own write. No cleanup after any possibly delivered row selection.
        if not isinstance(receipt,SearchReceipt):
            return
        try:
            original_main(receipt,foreground=True)
            clear_search(active,hybrid,receipt)
            print("KAKAO_CURRENT_NAMED_SEARCH preselection_query_cleared",flush=True)
        except (NamedChatError,DesktopError,OSError,ValueError):
            authorize()
            print("KAKAO_CURRENT_NAMED_SEARCH preselection_query_clear_unverified",flush=True)

    receipt=None
    try:
        receipt=begin_search(active,hybrid,name)
        original_main(receipt,foreground=True)
        self_row=_verify_candidate(receipt,name)
        timing("candidate")
        data,row=verify_search(active,hybrid,receipt)
        if tuple(row[1:6])!=receipt.candidate:
            _reject("current_named_search_unverified")
    except SearchBlocked as exc:
        # The native search layer attaches proof only after a fully verified
        # write; failed/uncertain write itself cannot authorize deletion.
        clear_before_selection(receipt if receipt is not None else exc.receipt)
        code=exc.code
        print("KAKAO_CURRENT_NAMED_SEARCH search_blocked",flush=True)
        _reject("current_named_search_ambiguous" if code=="favorite_search_results_ambiguous" else
                "current_named_search_unverified")
    except (NamedChatError,DesktopError,OSError,ValueError):
        clear_before_selection(receipt)
        raise

    def selection_guard():
        authorize()
        # Same split selection boundary as favorites: verify_search just
        # rebuilt the complete row proof. The native dispatcher checks the
        # actual query/row digests around ACK; keep this bound-root recheck
        # rather than repeating expensive Name-tree enumeration mid-ACK.
        _bind(active,receipt)
    # After this call begins, the row may have been dispatched. No generic
    # fallback, no cleanup on uncertainty and no second selection.
    try:
        focus=hybrid.select_open(active.shell,data,row,name,authorize=authorize,selection_guard=selection_guard)
    except (NamedChatError,DesktopError,OSError,ValueError):
        authorize()
        print("KAKAO_CURRENT_NAMED_SEARCH row_open_unconfirmed",flush=True)
        _reject("current_named_open_unconfirmed")
    timing("native_select")

    def measured_room(*,foreground,expected=None):
        authorize()
        if foreground:
            hybrid._guard_room(focus,authorize)
        actual=_measure("room",name,desktop)
        if (actual.scope!="room" or actual.focus!=focus or focus.title!=name or actual.native.foreground!=foreground or
                focus.window==main.focus.window or not _same_instance(main,actual) or not _installed_main_mapping(actual) or
                (foreground and _x11_foreground()!=focus.window) or
                (expected is not None and (actual.identity()!=expected.identity() or actual.rect!=expected.rect or
                     actual.native.rect!=expected.native.rect))):
            _reject("current_named_open_unconfirmed")
        return actual

    opened=measured_room(foreground=True)
    original_main(receipt,foreground=False)
    # The now-separate exact room has been independently confirmed, even
    # before presentation/paint. Only the current invocation's query may be
    # cleared on its original main; never clear somebody else's input.
    try:
        hybrid.native.activate(receipt.shell,authorize=authorize)
        original_main(receipt,foreground=True)
        measured_room(foreground=False,expected=opened)
        clean=ActiveMain(receipt.shell,authorize,desktop)
        clean._check_identity(receipt.identity)
        clear_search(clean,hybrid,receipt)
        original_main(receipt,foreground=True)
        measured_room(foreground=False,expected=opened)
        timing("owned_query_cleanup")
    except (NamedChatError,DesktopError,OSError,ValueError):
        authorize()
        print("KAKAO_CURRENT_NAMED_SEARCH cleanup_unconfirmed",flush=True)
        _reject("current_named_cleanup_unverified")
    # Existing exact native activation is not a second row dispatch. It
    # returns only the same separately verified room incarnation. Never use
    # a title-only lookup to activate a replacement or ambiguous room.
    try:
        def verify_return():
            authorize()
            source=_x11_foreground()
            if source==main.focus.window:
                original_main(receipt,foreground=True)
                measured_room(foreground=False,expected=opened)
            elif source==focus.window:
                original_main(receipt,foreground=False)
                measured_room(foreground=True,expected=opened)
            else:
                _reject("current_named_return_unverified")
        returned=open_registered_room(name,expected=focus,authorize=verify_return)
        if returned!=focus:
            _reject("current_named_return_unverified")
        measured_room(foreground=True,expected=opened)
        original_main(receipt,foreground=False)
        timing("return_foreground")
    except (NamedChatError,DesktopError,OSError,ValueError):
        authorize()
        print("KAKAO_CURRENT_NAMED_SEARCH return_unconfirmed",flush=True)
        _reject("current_named_return_unverified")
    print("KAKAO_CURRENT_NAMED_SEARCH opened_exact",receipt.visibility,"self_marker",int(self_row),flush=True)
    return focus,{"search_cleanup_verified":True,"search_verification":receipt.visibility,
                  **({"self_search_verified":True} if self_row else {})}
