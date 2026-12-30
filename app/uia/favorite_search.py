"""Private one-use favorite search evidence; never a visible-count guess."""
from dataclasses import dataclass, replace
import hashlib
import re
import time
import subprocess

from app.desktop.desktop_control import DesktopError, _run, native_context_env
from app.desktop.window_switch import Target, _native_probe, _measure
from app.handler.app_account import _installed_main_mapping
from app.handler.internal_draft import Focus
from app.handler.hybrid_room import _uia_result_choice
from app.uia.automatic_navigation import (search_text_for_room, _filtered_list_observation,
                                          _without_literal_result_flags, _fresh_filtered_list)
from app.uia.tab_keyboard import _line


_NATIVE_REASONS=frozenset({
    "favorite_search_window_unverified","favorite_search_edit_unverified",
    "favorite_search_query_unverified","favorite_search_writer_unverified",
    "favorite_search_relocated_edit_unverified",
    "favorite_search_focus_unverified",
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
    "favorite_search_setfocus_failed","favorite_search_postfocus_unverified","favorite_search_predispatch_changed",
    "favorite_search_write_uncertain","favorite_search_complete_unverified",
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
})

def _native_reason(value,default):
    if isinstance(value,bytes):
        try: value=value.decode("ascii")
        except UnicodeError: return default
    return value if isinstance(value,str) and value in _NATIVE_REASONS else default


@dataclass(frozen=True)
class SearchReceipt:
    shell: object
    identity: tuple
    native: object
    geometry: tuple
    name: str
    label: str | None
    query: str
    edit: tuple
    baseline: tuple = ()
    entries: tuple = ()
    candidate: tuple | None = None
    visibility: str = "complete"
    departed_room: Target | None = None


class SearchBlocked(DesktopError):
    def __init__(self, code, receipt=None):
        self.code, self.receipt = code, receipt
        super().__init__(code)


def _native(active):
    active.guard()
    s=active.shell
    try:
        receipt=_native_probe(Focus(s.id,s.id,s.title,s.pid,s.process_start))
    except (DesktopError,OSError,ValueError) as exc:
        raise SearchBlocked('favorite_search_window_unverified') from exc
    active.guard()
    if not receipt.foreground or (receipt.hwnd,receipt.pid)!=active.identity:
        raise SearchBlocked('favorite_search_window_unverified')
    return receipt


def _bind(active, receipt):
    active.guard()
    if active.shell!=receipt.shell or active.geometry!=receipt.geometry:
        raise SearchBlocked('favorite_search_window_changed')
    active._check_identity(receipt.identity)
    if _native(active)!=receipt.native:
        raise SearchBlocked('favorite_search_window_changed')


def _rect(data, row):
    ox,oy=data['bounds'][:2]
    x,y,w,h=row[1:5]
    return ox+x,oy+y,ox+x+w,oy+y+h


def _command(active, mode, query, data, row):
    active.guard()
    spec=','.join(map(str,_rect(data,row)))
    try:
        result=_run('wine','/opt/kakao/kakao-accessibility.exe',mode,query,spec,
                    timeout=8,expected_xid=active.shell.id)
    except (DesktopError,OSError,ValueError) as exc:
        raise SearchBlocked('favorite_search_native_unconfirmed') from exc
    active.guard()
    return result.strip()


def _edit(active, query=None):
    data=active.snapshot_names()
    row=active._structural_search_edit(data,recent=True)
    if data.get('_native_view')!='chats' or row is None:
        raise SearchBlocked('favorite_search_edit_unverified')
    return data,row


def _departed_spec(active,receipt):
    """Freshly rebind the server-owned departed room; no browser IDs/title."""
    prior=receipt.departed_room
    if prior is None:
        return ""
    _bind(active,receipt)
    try:
        if (not isinstance(prior,Target) or prior.scope!="room" or not prior.native.foreground or
                prior.focus.window==active.shell.id or prior.native.hwnd==receipt.native.hwnd or
                (prior.focus.pid,prior.focus.process_start)!=(active.shell.pid,active.shell.process_start) or
                (prior.native.pid,prior.native.process_start)!=(receipt.native.pid,receipt.native.process_start)):
            raise SearchBlocked("favorite_search_departed_room_unverified")
        actual=_measure("room",prior.focus.title,active.control)
        if (actual.identity()!=prior.identity() or actual.rect!=prior.rect or
                actual.native.rect!=prior.native.rect or actual.native.foreground or not _installed_main_mapping(actual)):
            raise SearchBlocked("favorite_search_departed_room_unverified")
        _bind(active,receipt)
    except (DesktopError,OSError,ValueError) as exc:
        raise SearchBlocked("favorite_search_departed_room_unverified") from exc
    x,y,w,h=prior.native.rect
    digest=hashlib.sha256(prior.focus.title.encode("utf-16-le","surrogatepass")).hexdigest()
    return ";" + ",".join(map(str,(prior.focus.window,prior.native.hwnd,prior.native.pid,
                                    prior.native.process_start,x,y,x+w,y+h))) + ";" + digest


def _write(active, mode, receipt, data, row):
    _bind(active,receipt)
    # The departed window is a one-operation input-context witness, never
    # a destination and never accepted for query clear or result open.
    departure=_departed_spec(active,receipt) if mode=="favorite_search_write" else ""
    from app.handler.favorite_request import bounded_room_timeout
    budget=bounded_room_timeout(30.0 if departure else 22.0)
    if budget<=0:
        raise SearchBlocked('favorite_search_native_unconfirmed')
    deadline=time.monotonic_ns()+int(budget*1_000_000_000)
    child=None
    try:
        child=subprocess.Popen(['wine','/opt/kakao/kakao-accessibility.exe',mode,receipt.query,
                                ','.join(map(str,_rect(data,row)))+departure],stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,bufsize=0,
                               env=native_context_env(active.shell.id))
        method=_line(child.stdout,deadline,time.monotonic_ns)
        if method not in {"wine_uia_value","wine_uia_setfocus","wine_uia_caret","wine_native_search_point","wine_native_search_recover_point","wine_native_search_departed_point"}:
            raise SearchBlocked(_native_reason(method,'favorite_search_native_unverified'))
        print("KAKAO_WINE_UIA", "clear" if mode in {"favorite_search_clear","favorite_search_relocated_clear"} else "write", method, flush=True)
        ready=_line(child.stdout,deadline,time.monotonic_ns)
        if ready!='ready':
            raise SearchBlocked(_native_reason(ready,'favorite_search_native_unverified'))
        _bind(active,receipt)  # live authorization after expensive native proof
        if departure and _departed_spec(active,receipt)!=departure:
            raise SearchBlocked("favorite_search_departed_room_unverified")
        if time.monotonic_ns()>=deadline or child.stdin.write(b'1')!=1:
            raise SearchBlocked('favorite_search_native_unconfirmed')
        child.stdin.close()
        result=_line(child.stdout,deadline,time.monotonic_ns)
        # Fixed, private-text-free substage signals distinguish incomplete
        # key dispatch from missing or conflicting final Value evidence.
        # Keep the existing external uncertain-write behavior: no receipt,
        # cancellation authority, retry, or another input transport.
        if result in {"favorite_search_write_dispatch_incomplete",
                      "favorite_search_write_postvalue_conflict",
                      "favorite_search_write_postvalue_unverified"}:
            print("KAKAO_WINE_UIA search_write_unconfirmed",result,flush=True)
            raise SearchBlocked("favorite_search_write_uncertain")
        if result!='favorite_search_value_verified':
            raise SearchBlocked(_native_reason(result,'favorite_search_native_unconfirmed'))
        _bind(active,receipt)
    except (OSError,ValueError) as exc:
        raise SearchBlocked('favorite_search_native_unconfirmed') from exc
    finally:
        if child is not None:
            child.stdin.close()
            try: child.wait(timeout=.1)
            except subprocess.TimeoutExpired:
                if child.poll() is None: child.kill()
                child.wait()
            child.stdout.close()


def _own_value(active, hybrid, receipt):
    _bind(active,receipt)
    data,row=_edit(active)
    if tuple(row[1:6])!=receipt.edit or row[10]&1536==512:
        raise SearchBlocked('favorite_search_query_changed')
    value=_command(active,'favorite_search_read',receipt.query,data,row)
    if value!=b'favorite_search_value_verified':
        raise SearchBlocked(_native_reason(value,'favorite_search_query_unverified'))
    return data,row


def _enumerated(active, receipt, data, row, entries, *, visible=False):
    mode='favorite_search_visible' if visible else 'favorite_search_complete'
    verified=b'favorite_search_visible_verified' if visible else b'favorite_search_complete_verified'
    failure='favorite_search_visible_unverified' if visible else 'favorite_search_complete_unverified'
    raw=_command(active,mode,receipt.query,data,row)
    lines=raw.splitlines()
    if not lines or lines[0]!=verified or not 1<=len(lines)-1<=12:
        raise SearchBlocked(_native_reason(raw,failure))
    absolute=[]
    for line in lines[1:]:
        if not re.fullmatch(rb'-?\d{1,6},-?\d{1,6},\d{1,5},\d{1,5},500(?:07|29)',line):
            raise SearchBlocked(failure)
        absolute.append(tuple(map(int,line.split(b','))))
    ox,oy=data['bounds'][:2]
    expected=tuple((ox+key[0],oy+key[1],*key[2:]) for key,_ in entries)
    if tuple(absolute)!=expected or len(set(absolute))!=len(absolute):
        raise SearchBlocked(failure)


def _complete(active, receipt, data, row, entries):
    _enumerated(active,receipt,data,row,entries)


def _row_digest(label):
    return hashlib.sha256(label.encode('utf-16-le','surrogatepass')).hexdigest()


def _known_visible_entries(entries):
    return (0<len(entries)<=12 and len({key for key,_ in entries})==len(entries) and
            sum(state=="exact" for _,state in entries)==1 and
            all(state in {"exact","different"} for _,state in entries))


def _visible_row_digests(raw,entries):
    """Digest every positively classified raw row, never just the winner."""
    hashes=[]
    for key,_ in entries:
        rows=[r for r in raw['rows'] if tuple(r[1:6])==key]
        if len(rows)!=1:
            return ()
        names=[e for e in raw['names'] if e.get('id')==rows[0][0]]
        if (len(names)!=1 or names[0].get('status')!='read' or
            names[0].get('source') not in {'uia_current_name','uia_name_property','legacy_iaccessible','msaa_name'}):
            return ()
        label=names[0].get('name')
        if (not isinstance(label,str) or not label or
                len(label.encode('utf-16-le','surrogatepass'))>8192):
            return ()
        hashes.append((key,_row_digest(label)))
    if len({digest for _,digest in hashes})!=len(hashes):
        return ()
    return tuple(hashes)


def _bound_visible_digests(data,entries):
    witnesses=data.get('_favorite_visible_row_digests')
    if (not _known_visible_entries(entries) or not isinstance(witnesses,tuple) or
            len(witnesses)!=len(entries) or any(not isinstance(w,tuple) or len(w)!=2 for w in witnesses) or
            tuple(w[0] for w in witnesses)!=tuple(key for key,_ in entries) or
            any(not isinstance(w[1],str) or not re.fullmatch(r'[0-9a-f]{64}',w[1]) for w in witnesses) or
            len({w[1] for w in witnesses})!=len(witnesses)):
        raise SearchBlocked('favorite_search_visible_labels_unverified')
    return witnesses


def _visible(active, receipt, data, row, entries):
    # Explicitly NOT proof of all results. Every currently visible row
    # is positively classified, with one exact name and only positively
    # different Names otherwise. Hidden same-name rows remain possible.
    if not _known_visible_entries(entries):
        raise SearchBlocked('favorite_search_visible_unverified')
    if len(entries)>1:
        _bound_visible_digests(data,entries)
    _enumerated(active,receipt,data,row,entries,visible=True)

def _named(active, receipt):
    raw=active.snapshot_names(receipt.name)
    row=active._structural_search_edit(raw,recent=True)
    if row is None or tuple(row[1:6])!=receipt.edit or raw.get('_native_view')!='chats':
        raise SearchBlocked('favorite_search_edit_unverified')
    if raw.get('name_scope')!='signed_in_main' or row[10]&1536!=1024:
        raise SearchBlocked('favorite_search_query_unverified')
    raw=_without_literal_result_flags(raw,receipt.name,receipt.query)
    raw={**raw,'_favorite_search_edit':tuple(row[1:6])}
    entries=_filtered_list_observation(raw,receipt.name)
    if not entries or any(v not in {'exact','different'} for _,v in entries) or sum(v=='exact' for _,v in entries)!=1:
        raise SearchBlocked('favorite_search_results_ambiguous')
    candidate=next(key for key,state in entries if state=='exact')
    rows=[r for r in raw['rows'] if tuple(r[1:6])==candidate]
    if len(rows)!=1:
        raise SearchBlocked('favorite_search_results_unverified')
    names=[e for e in raw['names'] if e.get('id')==rows[0][0]]
    if (len(names)!=1 or names[0].get('status')!='read' or
        names[0].get('source') not in {'uia_current_name','uia_name_property','legacy_iaccessible','msaa_name'} or
        not isinstance(names[0].get('name'),str) or not names[0]['name']):
        raise SearchBlocked('favorite_search_label_unverified')
    label=names[0]['name']
    data={k:v for k,v in raw.items() if k not in {'names','actionable','action_notes','list_names_read_only','title_labels','list_name_provider'}}
    data['_favorite_visible_row_digests']=_visible_row_digests(raw,entries)
    return data,row,entries,label


def _baseline(active,receipt):
    """Two stable known empty-query observations, never visible-count guess."""
    def sample():
        _bind(active,receipt)
        named=active._named_search(receipt.name,recent=True)
        if named is None:
            raise SearchBlocked('favorite_search_baseline_unverified')
        _,row,entries=named
        if (row is None or tuple(row[1:6])!=receipt.edit or row[10]&1536!=512 or
                not entries or any(state not in {'exact','different'} for _,state in entries)):
            raise SearchBlocked('favorite_search_baseline_unverified')
        return entries
    first=sample()
    if sample()!=first:
        raise SearchBlocked('favorite_search_baseline_unverified')
    return first


def _result(active,hybrid,receipt):
    _own_value(active,hybrid,receipt)
    data,row,entries,label=_named(active,receipt)
    # A ValuePattern setter can update the Edit without applying the filter
    # in Wine. Complete geometry of a stale recent pane is not complete
    # SEARCH results. Require independently witnessed semantic transition:
    # on this identical viewport a contraction or a newly exact known match.
    if not _fresh_filtered_list(receipt.baseline,entries):
        raise SearchBlocked('favorite_search_filter_unverified')
    visibility="complete"
    try:
        _complete(active,receipt,data,row,entries)
    except SearchBlocked as exc:
        # Only provider completeness limitations, never an ambiguous row,
        # mismatched query/geometry, or unknown list/pane, can reach this.
        if exc.code not in {"favorite_search_complete_scroll_unverified",
                            "favorite_search_complete_count_unverified",
                            "favorite_search_complete_walker_unavailable"}:
            raise
        _visible(active,receipt,data,row,entries)
        visibility="visible_only"
    # Bracket native enumeration with the same actual visible label and list.
    fresh=_named(active,receipt)
    if fresh[2]!=entries or fresh[3]!=label:
        raise SearchBlocked('favorite_search_results_changed')
    if visibility=="visible_only" and len(entries)>1:
        if _bound_visible_digests(data,entries)!=_bound_visible_digests(fresh[0],entries):
            raise SearchBlocked('favorite_search_results_changed')
    selected=active.existing_result(receipt.name,fresh[:3])
    row=_uia_result_choice(selected) if selected is not None else None
    if row is None:
        raise SearchBlocked('favorite_search_results_unverified')
    _own_value(active,hybrid,receipt)
    proof=selected.get('_query_list_proof')
    if proof is None:
        raise SearchBlocked('favorite_search_results_unverified')
    selected={**selected,'_query_list_proof':replace(proof,favorite_filtered=True)}
    return {**selected,'_uia_exact_result':tuple(row[1:6]),
            '_favorite_result_visibility':visibility,
            '_favorite_row_digest':_row_digest(label)},row,entries,label


def begin_search(active, hybrid, name, *, departed_room=None, selection=None):
    query=search_text_for_room(name)
    try:
        data,row=_edit(active)
    except SearchBlocked as exc:
        if exc.code!='favorite_search_edit_unverified': raise
        frame=active.snapshot_names()
        if frame.get('_native_view')!='chats' or active._structural_search_edit(frame,recent=True) is not None:
            raise
        baseline=(active.shell,active.identity,active.geometry)
        active._request_search_focus()  # exactly one typed guarded reveal
        # Read-only delayed provider observation; no further key, click,
        # activation, resize or search write unless one exact Edit appears.
        for attempt in range(3):
            if (active.shell,active.identity,active.geometry)!=baseline:
                raise SearchBlocked('favorite_search_window_changed')
            data=active.snapshot_names()
            if (active.shell,active.identity,active.geometry)!=baseline:
                raise SearchBlocked('favorite_search_window_changed')
            if data.get('_native_view')!='chats':
                raise SearchBlocked('favorite_search_edit_unverified')
            row=active._structural_search_edit(data,recent=True)
            if row is not None:
                break
            if attempt==2:
                raise SearchBlocked('favorite_search_edit_unverified')
            time.sleep(.15)

    if row[10]&1536!=512:
        raise SearchBlocked('favorite_search_empty_unverified')
    receipt=SearchReceipt(active.shell,active.identity,_native(active),active.geometry,name,None,query,tuple(row[1:6]),
                          departed_room=departed_room)
    _bind(active,receipt)
    receipt=replace(receipt,baseline=_baseline(active,receipt))
    _write(active,'favorite_search_write',receipt,data,row)  # uncertain writes never yield cancel authority
    # No later verify, cancel, clear or room open receives the departure proof.
    receipt=replace(receipt,departed_room=None)
    try:
        # Check immediately. Only a still-unfiltered pane can be observed
        # again, never repeat the input or retry conflicting evidence.
        until=time.monotonic()+.35
        try:
            data,row,entries,label=_result(active,hybrid,receipt)
        except SearchBlocked as exc:
            if exc.code!='favorite_search_filter_unverified' or time.monotonic()>=until:
                raise
            time.sleep(.15)
            data,row,entries,label=_result(active,hybrid,receipt)
        if selection is not None:
            selection.append((data,row))
        return replace(receipt,entries=entries,candidate=tuple(row[1:6]),label=label,
                       visibility=data.get('_favorite_result_visibility','complete'))
    except (DesktopError,OSError,ValueError) as exc:
        raise SearchBlocked(getattr(exc,'code','favorite_search_results_unverified'),receipt) from None


def verify_search(active, hybrid, receipt):
    if not isinstance(receipt,SearchReceipt) or receipt.candidate is None:
        raise SearchBlocked('favorite_search_results_unverified')
    data,row,entries,label=_result(active,hybrid,receipt)
    if (entries!=receipt.entries or label!=receipt.label or tuple(row[1:6])!=receipt.candidate or
            data.get('_favorite_result_visibility','complete')!=receipt.visibility):
        raise SearchBlocked('favorite_search_results_changed')
    return data,row


def clear_search(active, hybrid, receipt):
    if not isinstance(receipt,SearchReceipt):
        raise SearchBlocked('favorite_search_query_unverified')
    _bind(active,receipt)
    data,row=_edit(active)
    if row[10]&1536==512:
        # The app itself may clear the search when opening its selected
        # room. The trusted native panel flag is an explicit empty
        # Value/Text observation, not a placeholder. Recheck this same
        # unique public Edit in an independent native no-input operation
        # and another fresh panel. A moved empty Edit is harmless; it
        # never authorizes deleting content at its new position.
        value=_command(active,'favorite_search_empty',receipt.query,data,row)
        if value!=b'favorite_search_empty_verified':
            raise SearchBlocked(_native_reason(value,'favorite_search_query_unverified'))
        _bind(active,receipt)
        _,fresh=_edit(active)
        if tuple(fresh[1:6])!=tuple(row[1:6]) or fresh[10]&1536!=512:
            raise SearchBlocked('favorite_search_clear_unconfirmed')
        _bind(active,receipt)
        print("KAKAO_APP_FAVORITE_NATIVE clear_search already_empty_verified no_write",flush=True)
        return
    mode='favorite_search_clear'
    if tuple(row[1:6])!=receipt.edit:
        # Opening a room can move the search Edit from a compact toolbar
        # into an expanded header. Same main root is still mandatory.
        # The native reader requires the public search label, unique
        # owned writable Edit and exact old query across fresh trees.
        # This is not a general coordinate remapping or search selection.
        value=_command(active,'favorite_search_relocated_read',receipt.query,data,row)
        if value!=b'favorite_search_value_verified':
            raise SearchBlocked(_native_reason(value,'favorite_search_query_unverified'))
        _bind(active,receipt)
        fresh,edit=_edit(active)
        if tuple(edit[1:6])!=tuple(row[1:6]) or edit[10]&1536==512:
            raise SearchBlocked('favorite_search_query_changed')
        receipt=replace(receipt,edit=tuple(edit[1:6]))
        data,row=fresh,edit
        mode='favorite_search_relocated_clear'
        print("KAKAO_APP_FAVORITE_NATIVE clear_search relocated_owned_query_verified",flush=True)
    else:
        data,row=_own_value(active,hybrid,receipt)
    # Independent native pre/post-ACK checks still require the actual
    # exact previous query, now at this proven slot; never erase another.
    _write(active,mode,receipt,data,row)
    _bind(active,receipt)
    fresh,edit=_edit(active)
    if tuple(edit[1:6])!=receipt.edit or edit[10]&1536!=512:
        raise SearchBlocked('favorite_search_clear_unconfirmed')
    _bind(active,receipt)


def dispatch_open(shell,data,row,guard):
    """Open ONLY the server-confirmed current native row. No blind replay."""
    from app.uia.automatic_navigation import FilteredListProof
    proof=data.get('_query_list_proof')
    digest=data.get('_favorite_row_digest')
    if (not isinstance(proof,FilteredListProof) or not proof.favorite_filtered or
            proof.shell!=shell or tuple(row[1:6])!=data.get('_uia_exact_result') or
            data.get('_favorite_result_visibility') not in {'complete','visible_only'} or
            not isinstance(digest,str) or not re.fullmatch(r'[0-9a-f]{64}',digest) or row[5] not in {50007,50029}):
        raise SearchBlocked('favorite_search_open_target_unverified')
    ox,oy=data['bounds'][:2]
    ex,ey,ew,eh,_role=proof.edit
    x,y,w,h=row[1:5]
    edit=(ox+ex,oy+ey,ox+ex+ew,oy+ey+eh)
    target=(ox+x,oy+y,ox+x+w,oy+y+h,row[5])
    spec=','.join(map(str,edit))+';'+','.join(map(str,target))+';'+digest
    if data['_favorite_result_visibility']=='visible_only' and (not _known_visible_entries(proof.entries) or
            [key for key,state in proof.entries if state=='exact']!=[tuple(row[1:6])]):
        raise SearchBlocked('favorite_search_open_target_unverified')
    if data['_favorite_result_visibility']=='visible_only' and len(proof.entries)>1:
        witnesses=_bound_visible_digests(data,proof.entries)
        exact=[key for key,state in proof.entries if state=='exact']
        if exact!=[tuple(row[1:6])] or dict(witnesses).get(exact[0])!=digest:
            raise SearchBlocked('favorite_search_open_target_unverified')
        # Carry only exact geometry and digests into the native helper so
        # a different row changing in-place after the fresh Python proof
        # cannot evade the known-different classification before clicking.
        fields=[]
        for (x,y,w,h,role),checksum in witnesses:
            fields.append(','.join(map(str,(ox+x,oy+y,ox+x+w,oy+y+h,role,checksum))))
        spec+=';'+'|'.join(fields)
    _dispatch_native_row(shell,'favorite_search_open',proof.search_text,spec,guard,
                         tag="KAKAO_APP_FAVORITE_NATIVE")


def dispatch_recent_open(shell,data,row,guard):
    """Open the exact unfiltered, registered recent row by native gesture.

    Carry the entire positively classified current visible row set as only
    geometry+raw-name digests. The native mode independently requires an
    actually EMPTY search field and the same signed-in Chats pane. It never
    writes or clears a filter and never falls back to the X11 click path.
    """
    from app.uia.automatic_navigation import ActiveMain, FilteredListProof, _only_exact_recent
    proof=data.get('_query_list_proof')
    key=tuple(row[1:6])
    if (not isinstance(proof,FilteredListProof) or not proof.recent_panel or not proof.existing or
            proof.favorite_filtered or proof.unread_candidates or proof.shell!=shell or
            data.get('_native_shell')!=shell or data.get('_native_identity')!=proof.identity or
            data.get('_native_geometry')!=proof.geometry or
            key!=data.get('_uia_exact_result') or not _only_exact_recent(proof.entries,key) or
            dict(proof.entries)!=data.get('_open_result_names') or row[5] not in {50007,50029} or
            data.get('name_scope')!='signed_in_main' or data.get('_native_view')!='chats'):
        raise SearchBlocked('favorite_search_open_target_unverified')
    edit=ActiveMain._structural_search_edit(data,recent=True)
    if edit is None or tuple(edit[1:6])!=proof.edit or edit[10]&1536!=512:
        raise SearchBlocked('favorite_search_query_unverified')
    from app.handler.hybrid_room import candidate_result_rows
    geometries=tuple(tuple(candidate[1:6]) for candidate in sorted(candidate_result_rows(data),key=lambda r:(r[2],r[1])))
    if tuple(geometry for geometry,_ in proof.entries)!=geometries:
        raise SearchBlocked('favorite_search_open_visible_rows_changed')
    witnesses=_visible_row_digests(data,proof.entries)
    if not witnesses or tuple(geometry for geometry,_ in witnesses)!=geometries:
        raise SearchBlocked('favorite_search_open_visible_rows_changed')
    digest=dict(witnesses).get(key)
    if proof.recent_target is not None:
        # The selected exact composite row receipt is still the same
        # approved one, not just a title at a new coordinate.
        reviewed_key,label=proof.recent_target
        if reviewed_key!=key or not isinstance(label,str) or _row_digest(label)!=digest:
            raise SearchBlocked('favorite_search_open_label_changed')
    ox,oy=data['bounds'][:2]
    ex,ey,ew,eh,_=proof.edit
    x,y,w,h=row[1:5]
    edit_rect=(ox+ex,oy+ey,ox+ex+ew,oy+ey+eh)
    target=(ox+x,oy+y,ox+x+w,oy+y+h,row[5])
    fields=[]
    for (x,y,w,h,role),checksum in witnesses:
        fields.append(','.join(map(str,(ox+x,oy+y,ox+x+w,oy+y+h,role,checksum))))
    spec=','.join(map(str,edit_rect))+';'+','.join(map(str,target))+';'+digest+';'+'|'.join(fields)
    # A fixed public mode argument, never a private room title/preview or
    # pretend query. The native operation positively checks empty Value.
    _dispatch_native_row(shell,'recent_row_open','채팅',spec,guard,tag="KAKAO_APP_RECENT_NATIVE")


# Private, fixed categories identify where the current unfiltered native
# inventory differs from the previously projected rows. Keep the existing
# public failure contract and do not turn a rejected proof into a retry.
_RECENT_INVENTORY_REASONS=frozenset({
    "recent_row_inventory_role_unverified",
    "recent_row_inventory_bounds_unavailable",
    "recent_row_inventory_geometry_conflict",
    "recent_row_inventory_multiple_slivers",
    "recent_row_inventory_scope_unverified",
    "recent_row_inventory_selected_point_unverified",
    "recent_row_inventory_count_unverified",
    "recent_row_inventory_overlap",
    "recent_row_inventory_witness_changed",
    "recent_row_inventory_label_changed",
})


def _native_row_reason(mode,value,default):
    if mode=="recent_row_open" and isinstance(value,str) and value in _RECENT_INVENTORY_REASONS:
        return value,"favorite_search_visible_unverified"
    reason=_native_reason(value,default)
    return reason,reason


def _dispatch_native_row(shell,mode,query,spec,guard,*,tag):
    guard()
    from app.handler.favorite_request import bounded_room_timeout
    budget=bounded_room_timeout(22.0)
    if budget<=0:
        raise SearchBlocked('favorite_search_open_dispatch_unconfirmed')
    deadline=time.monotonic_ns()+int(budget*1_000_000_000)
    child=None
    try:
        child=subprocess.Popen(['wine','/opt/kakao/kakao-accessibility.exe',mode,
                                query,spec],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL,bufsize=0,env=native_context_env(shell.id))
        ready=_line(child.stdout,deadline,time.monotonic_ns)
        if ready!='ready':
            diagnostic,reason=_native_row_reason(mode,ready,'favorite_search_open_target_unverified')
            print(tag,"row_open_preflight_blocked ack 0",diagnostic,flush=True)
            raise SearchBlocked(reason)
        print(tag,"row_open_preflight_verified ack 0",flush=True)
        guard()
        if time.monotonic_ns()>=deadline or child.stdin.write(b'1')!=1:
            raise SearchBlocked('favorite_search_open_dispatch_unconfirmed')
        print(tag,"row_open_acknowledged ack 1",flush=True)
        child.stdin.close()
        result=_line(child.stdout,deadline,time.monotonic_ns)
        gesture={"favorite_search_open_first_click_dispatched":"first_click",
                 "favorite_search_open_double_click_dispatched":"double_click"}.get(result)
        if gesture is None:
            diagnostic,reason=_native_row_reason(mode,result,'favorite_search_open_dispatch_unconfirmed')
            print(tag,"row_open_dispatched_unconfirmed ack 1",diagnostic,flush=True)
            raise SearchBlocked(reason)
        print(tag,"row_open_dispatched native_mouse",gesture,flush=True)
        # The caller must independently verify the actual new foreground
        # room's exact title, process/start/XID and stored kind before
        # exposing any messages; a click receipt is not a room receipt.
    except (OSError,ValueError) as exc:
        raise SearchBlocked('favorite_search_open_dispatch_unconfirmed') from exc
    finally:
        if child is not None:
            child.stdin.close()
            try: child.wait(timeout=.1)
            except subprocess.TimeoutExpired:
                if child.poll() is None: child.kill()
                child.wait()
            child.stdout.close()
