"""Read-only, viewer-authenticated UIA geometry compared to a stable X11 frame.

Explicit Name diagnostics may return scoped labels, never native handles.
The numbered rows are diagnostic
and must never become click targets. Existing send ownership guards are unchanged.
"""
from __future__ import annotations

import base64
from io import BytesIO
import json
import os
import re

from PIL import Image, ImageChops, ImageDraw

from app.handler.auto_self_room import _geometry, _main_shell
from app.handler.closed_room_target import NativeSearch, Shell, shell_identity
from app.handler.internal_draft import current_focus
from app.handler.internal_room_target import assert_unique_room
from app.uia import snapshot_geometry
from app.uia.room_bubble_diagnostics import (
    ProviderValidationError, clipped_edit_masks, containing_text_ids,
    validate_main_provider, validate_room_bubbles,
)
from app.desktop.desktop_control import DesktopError, DesktopControl, _run, desktop_transaction


TITLE_SCOPE_REASONS=frozenset({
    "verified","focus_unverified","caret_unverified","native_chat_view_unverified",
    "search_edit_ambiguous","search_edit_missing","search_edit_owner_or_safety_unverified",
    "search_edit_enabled_unverified","search_edit_nonpassword_unverified","search_edit_win32_hit_unverified",
})
TITLE_CHAT_PROVEN=frozenset({"uia_header","msaa_header","msaa_selected_tab"})
TITLE_CHAT_UNPROVEN=frozenset({"msaa_ambiguous","msaa_tab_not_selected","no_native_chats_proof","msaa_unavailable",
                              "uia_visibility_unavailable","uia_visibility_and_msaa_unavailable"})


PUBLIC_MAIN_NAMES=frozenset({
    "채팅","채팅 탭","채팅 목록","채팅목록","Chats","Chat","친구","친구 탭","친구 목록","친구목록",
    "Friends","검색","검색하기","검색 버튼","채팅 검색","채팅방 검색","채팅방검색","채팅방 검색하기",
    "채팅 검색하기","채팅방 찾기","대화 검색","채팅방 참여자 검색","Search","Search chats","Find chat",
    "통합검색 Ctrl+F",
    "더보기","설정","새 채팅","오픈채팅","새로운 채팅","채팅방, 참여자 검색","채팅방 및 참여자 검색",
    "More","Settings","New chat","Open Chat",
})
PUBLIC_ROOM_NAMES=PUBLIC_MAIN_NAMES|frozenset({
    "전송","Send","파일 첨부","사진","이모티콘","메시지 입력","메시지 입력창",
    "Attach file","Photo","Emoticon","Type a message","닫기","Close",
})
PUBLIC_LOGIN_NAMES=frozenset({
    "카카오계정","카카오 계정","카카오계정 (이메일 또는 전화번호)","카카오계정(이메일 또는 전화번호)",
    "이메일 또는 전화번호","아이디","비밀번호","Kakao Account","Email or phone number","Password",
})
NAME_SOURCES=frozenset({"uia_current_name","legacy_iaccessible"})
LIST_NAME_SOURCES=NAME_SOURCES|frozenset({"uia_name_property","msaa_name"})
LIST_PROVIDER_STATES=frozenset({"read","empty","unavailable","type_mismatch","rejected","unsafe","conflict"})
NAME_STATES=frozenset({"read","empty","unavailable","blocked_policy","blocked_scope","owner_unverified"})
PUBLIC_NAME_ROLES=frozenset({50000,50004,50019,50020,50034,50035})
LEGACY_LIST_ACTION_BLOCK=re.compile(
    r"비밀\s*번호|인증\s*(?:번호|코드)|일회용\s*(?:번호|코드)|보안\s*(?:번호|코드)|"
    r"(?:access|refresh|session|bearer|api)[ _-]*(?:token|key)|"
    r"password|passcode|verification[ _-]*code|(?<![a-z])otp(?![a-z])|(?<![0-9])[0-9]{6,8}(?![0-9])|"
    r"gh[pousr]_[A-Za-z0-9_]{12,}|eyJ[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{8,}", re.I,
)


def _valid_list_name(name, *, limit=2048):
    """Complete ordinary read-only BSTR text, never normalized or truncated.

    UIA Names can contain NBSP, format characters, or even embedded NUL.
    Preserve valid Unicode scalars exactly; JSON serialization escapes
    control text and the authenticated viewer renders literal textContent.
    """
    if type(name) is not str or not name:
        return False
    try:
        return len(name.encode("utf-16-le"))//2<=limit
    except UnicodeEncodeError:
        return False


def _valid_action_list_name(name):
    """Keep the preexisting conservative numbered-action label conditions."""
    return _valid_list_name(name,limit=128) and all(
        ch.isprintable() or ch in "\r\n\t\u200d" for ch in name)


def _list_provider_receipts(data,rows,list_rows):
    """Fixed Name provider outcomes for scoped list rows, no text in metadata."""
    if "list_name_provider" not in data:
        return {}
    values=data["list_name_provider"]
    if not isinstance(values,list) or len(values)>256 or "context_binding" not in data:
        raise ValueError("invalid list Name provider")
    by_id={r[0]:r for r in rows}
    result={}
    for item in values:
        if (not isinstance(item,dict) or set(item)!={"id","scope","sources"} or
                type(item["id"]) is not int or item["id"] in result or
                type(item["scope"]) is not str or item["scope"] not in {"verified","blocked"} or
                not isinstance(item["sources"],dict) or set(item["sources"])!=LIST_NAME_SOURCES):
            raise ValueError("invalid list Name provider")
        idx=item["id"];row=by_id.get(idx)
        if row is None or row[5] not in {50007,50029}:
            raise ValueError("invalid list Name provider")
        verified=item["scope"]=="verified"
        if verified and (data.get("name_scope")!="signed_in_main" or idx not in list_rows or
                         (row[10]&1 and row[10]&6!=6)):
            raise ValueError("invalid list Name provider scope")
        for source in item["sources"].values():
            if (not isinstance(source,dict) or set(source)!={"status","hr","type","length"} or
                    type(source["status"]) is not str or source["status"] not in LIST_PROVIDER_STATES or
                    any(type(source[k]) is not int for k in ("hr","type","length")) or
                    not -(2**31)<=source["hr"]<2**31 or not -1<=source["type"]<=65535 or
                    not -1<=source["length"]<2**31 or
                    (not verified and (source["status"]!="unsafe" or source["length"]!=-1)) or
                    (source["status"]=="unsafe" and source["length"]!=-1) or
                    (source["status"]=="read" and (not 1<=source["length"]<=2048 or source["hr"]!=0 or source["type"]!=8)) or
                    (source["status"]=="empty" and (source["length"]!=0 or source["hr"]!=0 or source["type"]!=8))):
                raise ValueError("invalid list Name provider")
        result[idx]=item
    return result


def _verify_list_name_projection(entry,receipt):
    """New source must be same verified structural list row, not a capability."""
    status=entry["status"];source=entry["source"]
    if receipt is None:
        if source not in NAME_SOURCES and source is not None:
            raise ValueError("invalid scoped list Name source")
        return
    if receipt["scope"]!="verified":
        if status in {"read","empty"} or source is not None:
            raise ValueError("invalid list Name provider scope")
        return
    if status not in {"read","empty"}:
        return
    if source not in LIST_NAME_SOURCES or type(entry["name"]) is not str:
        raise ValueError("invalid scoped list Name source")
    info=receipt["sources"][source]
    length=len(entry["name"].encode("utf-16-le",errors="surrogatepass"))//2
    if (info["status"]!=status or info["length"]!=length or
            any(value["status"]=="conflict" for value in receipt["sources"].values())):
        raise ValueError("invalid list Name provider projection")


def _raw_name_ids(data,rows,*,room,list_rows=frozenset()):
    """Read-only native ordinary Name scope. Never an action capability."""
    if "raw_name_scope" not in data:
        return set()
    raw=data["raw_name_scope"]
    if (not isinstance(raw,list) or any(type(idx) is not int for idx in raw) or
            len(raw)!=len(set(raw)) or "context_binding" not in data):
        raise ValueError("invalid ordinary Name scope")
    if data["name_scope"] not in {"signed_in_main","verified_chat_room"}:
        if raw:
            raise ValueError("invalid ordinary Name scope")
        return set()
    by_id={r[0]:r for r in rows}
    if not isinstance(data["names"],list):
        raise ValueError("invalid UIA Name metadata")
    states={n["id"]:n.get("status") for n in data["names"]
            if isinstance(n,dict) and type(n.get("id")) is int}
    for idx in raw:
        row=by_id.get(idx)
        if (row is None or states.get(idx) not in {"read","empty"} or
                (row[5] not in {50000,50019,50020,50034,50035} and
                 (room or idx not in list_rows or row[5] not in {50007,50029})) or
                (row[10]&1 and row[10]&6!=6)):
            raise ValueError("invalid ordinary Name scope")
    return set(raw)


def _password_preview_scope(data,rows,key):
    """Validate all Edit password/protected evidence, return positively protected IDs."""
    if key not in data:
        return None
    values=data[key]
    edits={r[0] for r in rows if r[5]==50004}
    if (not isinstance(values,list) or len(values)!=len(edits) or
            any(not isinstance(v,list) or len(v)!=4 or any(type(x) is not int for x in v) or
                v[0] not in edits or any(n not in {-1,0,1} for n in v[1:]) for v in values)
            or {v[0] for v in values}!=edits):
        raise ValueError("invalid preview password metadata")
    return {v[0] for v in values if 1 in v[1:]}


def _ordinary_preview_masks(data,origin,crop,key):
    """Only actual password/protected fields in verified signed-in screenshots."""
    protected=_password_preview_scope(data,data["rows"],key) or set()
    if key=="room_password_meta":
        protected.update(r[0] for r in data.get("room_edit_meta",[]) if r[2]==1)
    allowed={r[0] for r in data["rows"] if r[5]==50004 and r[0] not in protected}
    return clipped_edit_masks(data,origin,crop,allowed,ordinary_preview=True)


def _parse_names(entries, ids, eligible, *, login=False, room=False, list_rows=frozenset(),
                 redact_unknown=False, ordinary=frozenset(), list_provider=None):
    """Reject unexpected text as well as claims outside the reported scope."""
    if not isinstance(entries,list) or len(entries)!=len(ids):
        raise ValueError("invalid UIA Name metadata")
    seen=set()
    total_units=0
    list_provider=list_provider or {}
    allowed=PUBLIC_LOGIN_NAMES if login else PUBLIC_ROOM_NAMES if room else PUBLIC_MAIN_NAMES
    for e in entries:
        if (not isinstance(e,dict) or set(e)!={"id","status","source","name"} or
                type(e["id"]) is not int or e["id"] not in ids or e["id"] in seen or
                type(e["status"]) is not str or e["status"] not in NAME_STATES or
                (e["source"] is not None and (type(e["source"]) is not str or e["source"] not in LIST_NAME_SOURCES))):
            raise ValueError("invalid UIA Name evidence")
        idx,status,source,name=(e[k] for k in ("id","status","source","name"))
        _verify_list_name_projection(e,list_provider.get(idx))
        if idx not in eligible and (status not in {"blocked_scope","blocked_policy","owner_unverified"} or source):
            if not redact_unknown:
                raise ValueError("UIA Name outside authorized scope")
            e.update(status="blocked_policy",source=None,name=None)
            seen.add(idx)
            continue
        if status=="read":
            ordinary_read=(idx in list_rows or idx in ordinary) and _valid_list_name(name)
            public_label=(type(name) is str and 1<=len(name)<=128 and
                          (name in allowed or (not login and not room and
                           re.fullmatch(r"채팅(?=[ 0-9()▼▾]*[0-9▼▾])[ 0-9()▼▾]+",name))))
            if not source or not (ordinary_read or public_label):
                if not redact_unknown:
                    raise ValueError("invalid scoped UIA Name")
                e.update(status="blocked_policy",source=source,name=None)
        elif status=="empty":
            if name!="" or not source:
                raise ValueError("unproved empty UIA Name")
        elif name is not None or (status!="blocked_policy" and source):
            raise ValueError("invalid UIA Name state")
        if e["status"]=="read":
            total_units+=len(e["name"].encode("utf-16-le"))
            if total_units>16384:
                raise ValueError("invalid UIA Name metadata")
        seen.add(idx)
    return entries


WINDOW_REF_STATES=frozenset({"same_process","foreign_process","unavailable","absent","not_sampled"})
WINDOW_REF_KEYS=frozenset({"state","hwnd","pid","class_name","rect","is_active"})
PROVIDER_PID_STATES=frozenset({"same","different","unavailable"})
UIA_COMPARE_STATES=frozenset({"same","different","element_from_point_unavailable",
                              "compare_unavailable","not_sampled"})
ROOM_HIT_KEYS=frozenset({"id","center","native_window","uia_pid_state","hit","root","parent","owner",
                         "root_owner","hit_root_same","hit_pid_same","uia_compare"})
RELATED_WINDOW_KEYS=("hit","root","parent","owner","root_owner")


def _diagnostic_ref(ref, *, pid=None, hwnd=None):
    """Validate fixed structural results; foreign/unknown windows have no data."""
    if (not isinstance(ref,dict) or set(ref)!=WINDOW_REF_KEYS or type(ref["state"]) is not str or
            ref["state"] not in WINDOW_REF_STATES):
        raise ValueError("invalid room window reference")
    if ref["state"]!="same_process":
        if any(ref[k] is not None for k in WINDOW_REF_KEYS-{"state"}):
            raise ValueError("room window reference outside verified process")
        return
    ident,process,kind,rect,active=(ref[k] for k in ("hwnd","pid","class_name","rect","is_active"))
    if (type(ident) is not int or not 1<=ident<=2**53-1 or
            type(process) is not int or not 1<=process<=2**32-1 or type(active) is not bool or
            (pid is not None and process!=pid) or (hwnd is not None and active!=(ident==hwnd)) or
            (kind is not None and (type(kind) is not str or not re.fullmatch(r"[A-Za-z0-9_#.:{} -]{1,96}",kind))) or
            (rect is not None and (not isinstance(rect,list) or len(rect)!=4 or
             any(type(v) is not int for v in rect) or
             not (-32768<=rect[0]<=32768 and -32768<=rect[1]<=32768 and
                  1<=rect[2]<=16384 and 1<=rect[3]<=16384)))):
        raise ValueError("invalid room window reference")


def _win32_identity_evidence(data, key):
    identity=data.get(key)
    fields={"active","root","root_owner","uia_root"}
    if not isinstance(identity,dict) or set(identity)!=fields:
        raise ValueError("invalid room Win32 identity")
    active=identity["active"]
    _diagnostic_ref(active)
    if (active["state"]!="same_process" or not active["is_active"] or active["rect"]!=data["bounds"]):
        raise ValueError("room Win32 identity geometry mismatch")
    pid,hwnd=active["pid"],active["hwnd"]
    for key in ("root","root_owner"):
        _diagnostic_ref(identity[key],pid=pid,hwnd=hwnd)
    uia=identity["uia_root"]
    if (not isinstance(uia,dict) or set(uia)!={"role","native_window","pid_state"} or
            (uia["role"] is not None and (type(uia["role"]) is not int or not 1<=uia["role"]<=100000)) or
            type(uia["pid_state"]) is not str or uia["pid_state"] not in PROVIDER_PID_STATES):
        raise ValueError("invalid room UIA root")
    _diagnostic_ref(uia["native_window"],pid=pid,hwnd=hwnd)
    return identity


def _context_binding_evidence(data, *, room):
    key="room_win32_identity" if room else "main_win32_identity"
    identity=_win32_identity_evidence(data,key)
    binding=data.get("context_binding")
    if (not isinstance(binding,dict) or set(binding)!={"scope","x11_window","hwnd","win32_pid","foreground"} or
            binding["scope"]!=("room" if room else "main") or binding["foreground"] is not True or
            type(binding["x11_window"]) is not int or not 0<binding["x11_window"]<=0xffffffff or
            type(binding["hwnd"]) is not int or binding["hwnd"]!=identity["active"]["hwnd"] or
            type(binding["win32_pid"]) is not int or binding["win32_pid"]!=identity["active"]["pid"] or
            identity["root"]["state"]!="same_process" or not identity["root"]["is_active"]):
        raise ValueError("invalid window context binding")
    candidate=data.get("companion_main")
    if candidate is not None:
        if (not room or not isinstance(candidate,dict) or
                set(candidate)!={"x11_window","hwnd","pid","rect","foreground"} or
                type(candidate["x11_window"]) is not int or not 0<candidate["x11_window"]<=0xffffffff or
                candidate["x11_window"]==binding["x11_window"] or
                type(candidate["hwnd"]) is not int or not 0<candidate["hwnd"]<=9007199254740991 or
                candidate["hwnd"]==binding["hwnd"] or type(candidate["pid"]) is not int or
                not 0<candidate["pid"]<=0xffffffff or candidate["foreground"] is not False or
                not isinstance(candidate["rect"],list) or len(candidate["rect"])!=4 or
                any(type(v) is not int for v in candidate["rect"]) or
                not (-32768<=candidate["rect"][0]<=32768 and -32768<=candidate["rect"][1]<=32768 and
                     1<=candidate["rect"][2]<=16384 and 1<=candidate["rect"][3]<=16384)):
            raise ValueError("invalid companion main context")
    return binding


def _room_identity_evidence(data):
    identity=_win32_identity_evidence(data,"room_win32_identity")
    pid,hwnd=identity["active"]["pid"],identity["active"]["hwnd"]
    rows={r[0]:r for r in data["rows"] if r[5]==50004}
    hits=data.get("room_edit_hits")
    if not isinstance(hits,list) or len(hits)!=len(rows):
        raise ValueError("invalid room Edit hit metadata")
    seen=set()
    bx,by,_,_=data["bounds"]
    for hit in hits:
        if (not isinstance(hit,dict) or set(hit)!=ROOM_HIT_KEYS or type(hit["id"]) is not int or
                hit["id"] not in rows or hit["id"] in seen or
                type(hit["uia_pid_state"]) is not str or hit["uia_pid_state"] not in PROVIDER_PID_STATES or
                type(hit["uia_compare"]) is not str or hit["uia_compare"] not in UIA_COMPARE_STATES or
                any(hit[k] is not None and type(hit[k]) is not bool for k in ("hit_root_same","hit_pid_same"))):
            raise ValueError("invalid room Edit hit metadata")
        seen.add(hit["id"])
        for key in ("native_window",*RELATED_WINDOW_KEYS):
            _diagnostic_ref(hit[key],pid=pid,hwnd=hwnd)
        _,x,y,w,h,_,_,nav,_,_,flags=rows[hit["id"]]
        if (hit["uia_pid_state"]=="same")!=bool(flags&8):
            raise ValueError("room Edit evidence inconsistent")
        native=hit["native_window"]
        if ((native["state"]=="same_process" and (flags&5)!=5) or
                (native["state"]=="foreign_process" and (not flags&1 or flags&4)) or
                (native["state"]=="absent" and flags&1) or native["state"]=="not_sampled"):
            raise ValueError("room Edit evidence inconsistent")
        if nav:
            center=hit["center"]
            if (not isinstance(center,list) or len(center)!=2 or any(type(v) is not int for v in center) or
                    center!=[bx+x+w//2,by+y+h//2] or hit["uia_compare"]=="not_sampled" or
                    hit["hit"]["state"]=="not_sampled"):
                raise ValueError("invalid room Edit hit center")
            if ((hit["hit_root_same"] is True)!=bool(flags&16) or
                    (hit["hit_pid_same"] is True)!=bool(flags&32) or
                    (hit["uia_compare"]=="same")!=bool(flags&64)):
                raise ValueError("room Edit evidence inconsistent")
            state=hit["hit"]["state"]
            if ((state=="same_process" and hit["hit_pid_same"] is not True) or
                    (state=="foreign_process" and hit["hit_pid_same"] is not False)):
                raise ValueError("room Edit evidence inconsistent")
            if state!="same_process" and any(hit[k]["state"]!="not_sampled" for k in RELATED_WINDOW_KEYS[1:]):
                raise ValueError("room Edit foreign ancestry not allowed")
            root=hit["root"]
            if root["state"]=="same_process" and root["is_active"]!=hit["hit_root_same"]:
                raise ValueError("room Edit evidence inconsistent")
        elif (hit["center"] is not None or any(hit[k] is not None for k in ("hit_root_same","hit_pid_same")) or
              hit["uia_compare"]!="not_sampled" or any(hit[k]["state"]!="not_sampled" for k in RELATED_WINDOW_KEYS)):
            raise ValueError("unexpected room Edit hit probe")


def parse(raw, *, room=False, result_titles=False, include_names=False, allow_bubbles=False,
          include_panel=False, allow_provider_diagnostics=False):
    # The room-only ancestry report is bounded by the 256-row cap.
    if len(raw) > (524288 if include_names and (room or allow_provider_diagnostics) else
                   262144 if include_names else 65536):
        raise ValueError("oversized")
    data = json.loads(raw)
    optional={"name_evidence","client_bounds","search_caret"}
    if include_panel and not room:
        optional.add("panel")
    if include_names and not result_titles:
        optional.update(("names","name_scope","actionable","context_binding"))
        optional.add("companion_main" if room else "main_win32_identity")
        if not room:
            optional.update(("list_names_read_only","list_name_provider"))
            if allow_provider_diagnostics:
                optional.update(("main_text_reads","main_provider_diagnostics","main_provider_scope",
                                 "raw_name_scope","main_password_meta"))
            if include_panel:
                optional.add("title_labels")
        if room:
            optional.update(("room_edit_meta","room_native_edit_probe","room_native_edit_rect","room_win32_identity","room_edit_hits"))
            if allow_bubbles:
                optional.update(("room_bubble_boundary","room_bubble_reads"))
                if allow_provider_diagnostics:
                    optional.update(("room_text_reads","room_provider_diagnostics","room_provider_scope",
                                     "raw_name_scope","room_password_meta","room_omitted_rows","room_clipped_history"))
    if result_titles and not room:
        optional.update(("result_title_evidence","result_title_scope",
                         "result_title_scope_reason","result_title_chat_view_proof"))
    if (not isinstance(data,dict) or not {"bounds","total","rows"}<=data.keys()<=
            {"bounds","total","rows"}|optional or
            result_titles!=("result_title_evidence" in data) or
            include_names!=("names" in data and "name_scope" in data)):
        raise ValueError("invalid schema")
    bounds, total, rows = data["bounds"], data["total"], data["rows"]
    if (not isinstance(bounds, list) or len(bounds) != 4 or
            not all(type(x) is int for x in bounds) or
            not (-64 <= bounds[0] <= 10000 and -64 <= bounds[1] <= 10000 and
                 1 <= bounds[2] <= 4096 and 1 <= bounds[3] <= 4096) or
            type(total) is not int or not 0 <= total <= 256 or
            not isinstance(rows, list) or len(rows) > total):
        raise ValueError("invalid bounds")
    if "client_bounds" in data:
        client = data["client_bounds"]
        if (not isinstance(client,list) or len(client)!=4 or
                any(type(v) is not int for v in client) or
                not (-64<=client[0]<=10000 and -64<=client[1]<=10000 and
                     1<=client[2]<=4096 and 1<=client[3]<=4096)):
            raise ValueError("invalid client bounds")
    ids = set()
    for row in rows:
        if (not isinstance(row, list) or len(row) != 11 or
                not all(type(x) is int and x >= 0 for x in row)):
            raise ValueError("invalid row")
        idx,x,y,w,h,role,visible,nav,label,actions,flags = row
        if (idx in ids or not 1 <= idx <= total or w < 1 or h < 1 or
                x+w > bounds[2] or y+h > bounds[3] or role > 100000 or
                visible > 1 or nav > 1 or label > 5 or actions > 7 or flags > 1048575 or
                (flags & 524288 and (room or not nav or label not in {4,5} or role not in {50007,50029})) or
                (flags & 262144 and (not room or visible != 1 or not nav or role != 50004 or
                                     (flags & 55) != 55 or not flags & 1536)) or
                (flags & 131072 and (not room or not nav or role != 50004 or not flags & 1024)) or
                (not nav and (label or actions or flags & 130800)) or
                (label==4)!=(bool(flags&2048)) or (label==5)!=(bool(flags&8192)) or
                (flags&8192 and role not in {50007,50029}) or
                (flags&6144 and (role not in {50007,50029} or label!=4)) or
                (flags&65536 and (not flags&2048 or role not in {50007,50029} or label!=4)) or
                (flags & 1536 and (role != 50004 or flags & 1536 == 1536))):
            raise ValueError("invalid row values")
        ids.add(idx)
    if "room_omitted_rows" in data:
        omitted=data["room_omitted_rows"]
        expected=set(range(1,total+1))-ids
        seen=set()
        reasons={"element_unavailable","bounds_unavailable","empty_bounds","outside_window","clipped_window"}
        if not isinstance(omitted,list) or len(omitted)!=len(expected):
            raise ValueError("invalid room omitted row diagnostics")
        for entry in omitted:
            if (not isinstance(entry,list) or len(entry)!=2 or type(entry[0]) is not int or
                    entry[0] not in expected or entry[0] in seen or type(entry[1]) is not str or entry[1] not in reasons):
                raise ValueError("invalid room omitted row diagnostics")
            seen.add(entry[0])
    if "room_clipped_history" in data:
        records=data["room_clipped_history"]
        clip_ids={idx for idx,reason in data.get("room_omitted_rows",[]) if reason=="clipped_window"}
        known=set()
        width,height=bounds[2:]
        boundary=data.get("room_bubble_boundary")
        def rect_ok(rect):
            return (isinstance(rect,list) and len(rect)==4 and all(type(v) is int and abs(v)<=8192 for v in rect)
                    and rect[2]>0 and rect[3]>0)
        def contain(box,inside):
            x,y,w,h=box; l,t,iw,ih=inside
            return x<=l and y<=t and l+iw<=x+w and t+ih<=y+h
        if not isinstance(records,list) or len(records)>8:
            raise ValueError("invalid clipped history evidence")
        for entry in records:
            if (not isinstance(entry,dict) or set(entry)!={"id","role","state","raw","visible","pane","text"}
                    or type(entry["id"]) is not int or entry["id"] not in clip_ids or entry["id"] in known
                    or type(entry["role"]) is not int or not 0<=entry["role"]<=100000
                    or type(entry["state"]) is not str or entry["state"] not in
                    {"geometry_unverified","scope_changed","provider_unavailable","visible_text_range"}
                    or not rect_ok(entry["raw"])):
                raise ValueError("invalid clipped history evidence")
            known.add(entry["id"])
            if entry["state"] in {"geometry_unverified","scope_changed"}:
                if any(entry[k] is not None for k in ("visible","pane","text")):
                    raise ValueError("invalid clipped history evidence")
                continue
            raw,visible,pane=entry["raw"],entry["visible"],entry["pane"]
            if (entry["role"] not in {50004,50020} or type(boundary) is not int or
                    not rect_ok(visible) or not rect_ok(pane) or not contain([0,0,width,height],pane)
                    or not 24<=pane[1]<=height//3 or pane[2]<width*2//3 or pane[3]<height//4
                    or not boundary-height//5<=pane[1]+pane[3]<=boundary+2
                    or raw[1]>=0 or raw[1]<-4096 or raw[0]<0 or raw[0]+raw[2]>width
                    or not 84<=raw[1]+raw[3]<=boundary or not contain(raw,visible) or not contain(pane,visible)
                    or not contain([0,76,width,boundary-76],visible) or visible[2]<8 or visible[3]<8):
                raise ValueError("invalid clipped history scope")
            expected_visible=snapshot_geometry.intersection(raw,[0,76,width,boundary-76])
            if expected_visible is None or snapshot_geometry.intersection(expected_visible,pane)!=visible:
                raise ValueError("invalid clipped history scope")
            value=entry["text"]
            if entry["state"]=="visible_text_range":
                from app.uia.room_bubble_diagnostics import _text_units
                if not isinstance(value,str) or not value.strip() or not _text_units(value):
                    raise ValueError("invalid clipped history text")
            elif value is not None:
                raise ValueError("invalid clipped history text")
    if include_panel:
        panel=data.get("panel")
        if (room or not isinstance(panel,dict) or set(panel)!={"xid","hwnd","pid","nodes"} or
                not all(type(panel[k]) is int and 0<panel[k]<=0xffffffff for k in ("xid","pid")) or
                type(panel["hwnd"]) is not int or not 0<panel["hwnd"]<=2**53-1 or
                not isinstance(panel["nodes"],list) or len(panel["nodes"])>len(rows)):
            raise ValueError("invalid active panel")
        seen=set()
        roles={r[0]:r[5] for r in rows}
        for entry in panel["nodes"]:
            if (not isinstance(entry,list) or len(entry)!=2 or any(type(i) is not int for i in entry) or
                    entry[0] in seen or entry[0] not in ids or entry[1] not in (1,2,3,4,5) or
                    roles[entry[0]] not in ({50008,50028} if entry[1]==3 else
                    {50000,50019} if entry[1] in (4,5) else {50019,50020,50034,50035})):
                raise ValueError("invalid active panel node")
            seen.add(entry[0])
    if "context_binding" in data:
        _context_binding_evidence(data,room=room)
    elif "main_win32_identity" in data or "companion_main" in data:
        raise ValueError("missing window context binding")
    if include_names and room:
        if data["name_scope"]!="verified_chat_room" or data.get("actionable",[])!=[]:
            raise ValueError("invalid UIA room scope")
        if (type(data.get("room_native_edit_probe")) is not str or
                data["room_native_edit_probe"] not in {"missing","ambiguous","unique_geometry"}):
            raise ValueError("invalid UIA room native edit probe")
        snapshot_geometry.validate_native_edit(data)
        meta=data.get("room_edit_meta")
        edits={r[0] for r in rows if r[5]==50004}
        if (not isinstance(meta,list) or len(meta)!=len(edits) or
                any(not isinstance(r,list) or len(r)!=4 or
                    any(type(v) is not int for v in r) or r[0] not in edits or
                    any(v not in (-1,0,1) for v in r[1:]) for r in meta) or
                {r[0] for r in meta}!=edits):
            raise ValueError("invalid UIA room Edit metadata")
        _room_identity_evidence(data)
        # Read-only evidence cannot supply a synthetic composer or action proof.
        if data.get("name_evidence") or any(r[10]&(512|1024|2048|4096|8192|16384|32768|65536|131072|262144|524288)
                                          or r[8] or r[9] for r in rows):
            raise ValueError("unexpected private or action evidence in room")
        width,height=bounds[2:]
        password={r[0]:r[2] for r in meta}
        eligible={idx for idx,x,y,w,h,role,*_ in rows if
                  (role==50004 and y>=height*65//100 and w>=width//3 and password.get(idx)==0) or
                  (role==50000 and (y<=76 or y>=height*65//100) and 10<=w<=width*2//3 and 10<=h<=80)}
        ordinary=_raw_name_ids(data,rows,room=True)
        _password_preview_scope(data,rows,"room_password_meta")
        _parse_names(data["names"],ids,eligible|ordinary,room=True,redact_unknown=True,ordinary=ordinary)
        if "raw_name_scope" in data:
            data["raw_name_scope"]=[n["id"] for n in data["names"] if n["id"] in ordinary and n["status"] in {"read","empty"}]
        if allow_bubbles:
            validate_room_bubbles(data,rows,meta)
        data["actionable"]=[]
    elif include_names:
        scope=data["name_scope"]
        if scope not in ("signed_in_main","main_unverified"):
            raise ValueError("invalid UIA Name scope")
        state_rows=[r for r in rows if r[10]&1536]
        if state_rows:
            # The internal signed-in Chats Name panel is the ONLY Name
            # mode that may carry one boolean search Edit state. No raw
            # search text, widened reading scope or action ticket.
            width,height=bounds[2:]
            rail=min(width/7,68)
            search_top=max(108,min(156,height*.18))
            structural=[r for r in rows if r[5]==50004 and r[7] and
                        r[1]>=rail and 25<=r[2]<=search_top and 12<=r[4]<=48 and
                        r[3]>=min(width/8,120)]
            panel=data.get("panel",{})
            nodes=panel.get("nodes",[])
            if (not include_panel or scope!="signed_in_main" or "context_binding" not in data or
                    len(state_rows)!=1 or len(structural)!=1 or state_rows[0]!=structural[0] or
                    sum(k==2 for _,k in nodes)!=1 or any(k==1 for _,k in nodes) or
                    not any(k==3 for _,k in nodes) or
                    state_rows[0][10]&1 and state_rows[0][10]&6!=6 or
                    state_rows[0][10]&16384):
                raise ValueError("invalid scoped search state")
        eligible=set()
        list_rows=set()
        width=bounds[2]
        rail=min(width//7,68)
        lists=[(x,y,x+w,y+h) for _,x,y,w,h,role,*_ in rows
               if role in {50008,50028} and x>=rail and y>=75]
        for idx,x,y,w,h,role,*_ in rows:
            rail_slot=role in {50000,50019} and x<rail and y<150 and 10<=w<=68 and 10<=h<=72
            header_slot=role in PUBLIC_NAME_ROLES and x>=rail and y<=100 and 4<=h<=48 and w<=width*2/3
            row_slot=(role in {50007,50029} and x>=rail and y>=110 and w>=width//3 and 14<=h<=110
                      and any(lx<=x and ly<=y and x+w<=rx and y+h<=by for lx,ly,rx,by in lists))
            if scope=="signed_in_main":
                if row_slot:
                    list_rows.add(idx)
                if rail_slot or header_slot or row_slot:
                    eligible.add(idx)
        ordinary=_raw_name_ids(data,rows,room=False,list_rows=list_rows)
        list_provider=_list_provider_receipts(data,rows,list_rows)
        _password_preview_scope(data,rows,"main_password_meta")
        _parse_names(data["names"],ids,eligible|ordinary,list_rows=list_rows,
                     redact_unknown=scope=="signed_in_main",ordinary=ordinary,list_provider=list_provider)
        if "raw_name_scope" in data:
            data["raw_name_scope"]=[n["id"] for n in data["names"] if n["id"] in ordinary and n["status"] in {"read","empty"}]
        validate_main_provider(data,rows)
        if "title_labels" in data:
            # Internal target-relative, read-only comparison: never raw
            # title text, preview, or a click capability. Same root binding
            # and actual structural list role are mandatory for every row.
            labels=data["title_labels"]
            if (scope!="signed_in_main" or "context_binding" not in data or
                    not isinstance(labels,list) or len(labels)>min(12,len(list_rows))):
                raise ValueError("invalid scoped title labels")
            seen_titles=set();by_id={r[0]:r for r in rows}
            for label in labels:
                if (not isinstance(label,list) or len(label)!=2 or any(type(i) is not int for i in label) or
                        label[0] not in list_rows or label[0] in seen_titles or label[1] not in (0,1,2,3) or
                        (label[1] in (1,2) and by_id[label[0]][10]&1 and by_id[label[0]][10]&6!=6)):
                    raise ValueError("invalid scoped title label")
                seen_titles.add(label[0])
        read_only=data.get("list_names_read_only",[])
        if "list_names_read_only" in data and (
                scope!="signed_in_main" or "context_binding" not in data or
                not isinstance(read_only,list) or any(type(i) is not int or i not in list_rows for i in read_only)
                or len(set(read_only))!=len(read_only) or
                any(row[0] in read_only and row[10]&1 and row[10]&6!=6 for row in rows)):
            raise ValueError("invalid scoped read-only list Name")
        read_only=set(read_only)
        if scope=="main_unverified" and any(e["status"]!="blocked_scope" for e in data["names"]):
            raise ValueError("UIA Name scope unverified")
        action_rows=data.get("actionable",[])
        by_id={r[0]:r for r in rows}
        evidence={n["id"]:n for n in data["names"]}
        if not isinstance(action_rows,list) or len(action_rows)>len(ids) or (scope!="signed_in_main" and action_rows):
            raise ValueError("invalid UIA action metadata")
        checked=[]
        seen=set()
        for item in action_rows:
            if (not isinstance(item,dict) or set(item)!={"id","kind"} or type(item["id"]) is not int or
                item["id"] not in ids or item["id"] in seen or item["kind"] not in
                ("friends_tab","chats_tab","search_button","search_edit","list_item")):
                raise ValueError("invalid UIA action entry")
            idx,kind=item["id"],item["kind"]
            seen.add(idx)
            _,x,y,w,h,role,*_=by_id[idx]
            name=evidence[idx]
            if idx in ordinary or name["source"] in LIST_NAME_SOURCES-NAME_SOURCES:
                continue  # Newly disclosed or fallback Name never grants an action.
            if name["status"]=="blocked_policy" and (kind!="search_edit" or name["source"] is not None):
                continue  # A masked Name never grants a labelled action.
            if kind=="list_item" and (name["status"]!="read" or idx in read_only or
                    not _valid_action_list_name(name["name"]) or
                    LEGACY_LIST_ACTION_BLOCK.search(name["name"])):
                # A Name read from the verified window subtree without the
                # independent point/ownership proof is not an action capability.
                continue
            if kind=="search_edit":
                valid=role==50004 and x>=rail and 58<=y<=125 and 12<=h<=48 and w>=min(width//8,120)
            elif kind=="list_item":
                valid=idx in list_rows
            elif kind=="search_button":
                valid=role==50000 and x>=rail and y<=76 and 12<=w<=72 and 12<=h<=64
            else:
                valid=role in {50000,50019} and x<rail and y<150 and 10<=w<=68 and 10<=h<=72
            # Broad ordinary Name is not permission to dispatch a new
            # label: preserve the old public Name grammar for controls.
            public_action=name["status"]=="read" and type(name["name"]) is str and (
                name["name"] in PUBLIC_MAIN_NAMES or
                re.fullmatch(r"채팅(?=[ 0-9()▼▾]*[0-9▼▾])[ 0-9()▼▾]+",name["name"]))
            if valid and (kind in {"search_edit","list_item"} or public_action):
                checked.append(item)
            # An invalid optional capability is discarded. No action can be
            # authorised by this row, but other read-only Names remain useful.
        data["actionable"]=checked
    if "search_caret" in data:
        caret=data["search_caret"]
        if room or not isinstance(caret,list) or len(caret)!=5 or any(type(v) is not int for v in caret):
            raise ValueError("invalid search caret")
        row_id,x,y,w,h=caret
        candidates=[r for r in rows if r[0]==row_id and r[5]==50004 and r[7]
                    and (not r[10]&1 or (r[10]&6)==6)
                    and r[1]<=x<x+w<=r[1]+r[3] and r[2]<=y<y+h<=r[2]+r[4]]
        if not (1<=w<=3 and 6<=h<=32 and len(candidates)==1):
            raise ValueError("invalid search caret")
    evidence=data.get("name_evidence",[])
    candidates={r[0] for r in rows if r[10]&2048 and r[10]&48==48}
    seen=set()
    if not isinstance(evidence,list) or len(evidence)>len(candidates):
        raise ValueError("invalid name evidence")
    for ev in evidence:
        if (not isinstance(ev,list) or len(ev)!=7 or not all(type(v) is int for v in ev)):
            raise ValueError("invalid name evidence")
        idx,direct,msaa,children,title,badge,legacy_badge=ev
        if (idx not in candidates or idx in seen or not 0<=direct<=12 or not 0<=msaa<=12 or
                not -1<=children<=256 or any(v not in (0,1) for v in (title,badge,legacy_badge))):
            raise ValueError("invalid name evidence")
        seen.add(idx)
    if result_titles:
        titles=data["result_title_evidence"]
        scope=data.get("result_title_scope")
        if type(scope) is not bool or not scope and titles:
            raise ValueError("invalid result title scope")
        reason_present="result_title_scope_reason" in data
        view_present="result_title_chat_view_proof" in data
        if reason_present!=view_present:
            raise ValueError("incomplete result title scope diagnostic")
        if reason_present:
            reason=data["result_title_scope_reason"]
            view=data["result_title_chat_view_proof"]
            if type(reason) is not str or reason not in TITLE_SCOPE_REASONS or (reason=="verified")!=scope:
                raise ValueError("invalid result title scope diagnostic")
            allowed_view=({"not_sampled"} if reason in {"focus_unverified","caret_unverified"}
                          else TITLE_CHAT_UNPROVEN if reason=="native_chat_view_unverified"
                          else TITLE_CHAT_PROVEN)
            if type(view) is not str or view not in allowed_view:
                raise ValueError("invalid result title scope chat proof")
        eligible={r[0]:r for r in rows if r[5] in {50007,50029} and r[7] and r[8] in {4,5}
                  and r[10]&524288 and (not r[10]&1 or r[10]&6==6)}
        if not isinstance(titles,list) or len(titles)>min(len(eligible),12):
            raise ValueError("invalid result title metadata")
        seen=set()
        for row in titles:
            if (not isinstance(row,list) or len(row)!=9 or any(type(v) is not int for v in row[:7])
                    or not isinstance(row[7],list) or len(row[7])!=4 or
                    any(type(v) is not int for v in row[7]) or not isinstance(row[8],str)):
                raise ValueError("invalid result title row")
            idx,*states,source,exact,rect,digest=row
            if (idx not in eligible or idx in seen or any(not 0<=v<=5 for v in states)
                    or not -1<=source<=4 or exact not in (0,1)):
                raise ValueError("invalid result title provenance")
            x,y,w,h=rect
            _,rx,ry,rw,rh,*_=eligible[idx]
            if source>0:
                if (states[source-1]!=4 or not re.fullmatch("[0-9a-f]{64}",digest) or
                        not (rx<=x<x+w<=rx+rw and ry<=y<y+h<=ry+rh*58/100 and 6<=h<=32)):
                    raise ValueError("invalid exact result title evidence")
            elif exact or digest or any(rect):
                raise ValueError("unproven result title receipt")
            seen.add(idx)
    return data


def align_snapshot(data, geometry, *, room_comparison=False):
    """Preserve strict geometry everywhere except the bound read-only room view."""
    if room_comparison and (data.get("name_scope") != "verified_chat_room" or
                            data.get("context_binding", {}).get("scope") != "room" or
                            data.get("actionable") != []):
        raise ValueError("invalid UIA room scope")
    x, y = data["bounds"][:2]
    result = {k: v for k, v in data.items() if k not in {"client_bounds", "room_native_edit_rect"}}
    viewport = result["bounds"] = snapshot_geometry.aligned_bounds(data, geometry)
    left, top, width, height = viewport
    right, bottom = left + width, top + height
    rows, clipped = snapshot_geometry.project_rows(data, viewport, room_comparison=room_comparison)
    result["rows"] = rows
    caret=result.pop("search_caret",None)
    if caret is not None and any(r[0]==caret[0] for r in rows):
        ax,ay=x+caret[1],y+caret[2]
        if ax>=left and ay>=top and ax+caret[3]<=right and ay+caret[4]<=bottom:
            result["search_caret"]=[caret[0],ax-left,ay-top,*caret[3:]]
    retained={row[0] for row in rows}
    for field in ("room_bubble_reads","room_text_reads","room_provider_diagnostics",
                  "main_text_reads","main_provider_diagnostics","main_provider_scope","room_provider_scope"):
        if field in result:
            result[field]=[item for item in result[field] if item["id"] in retained]
    if data.get("name_scope")=="verified_chat_room":
        # User-facing verified crop: only positive protected evidence masks.
        result["_room_preview_password_rects"]=_ordinary_preview_masks(
            data,(x,y),result["bounds"],"room_password_meta")
        if "room_password_meta" in data:
            result["_room_mask_rects"]=result["_room_preview_password_rects"]
        else:
            # Keep conservative legacy masks for internal consumers; the
            # authenticated comparison image uses password-only evidence.
            approved={item["id"] for item in result.get("room_bubble_reads",[])}
            result["_room_mask_rects"]=clipped_edit_masks(data,(x,y),result["bounds"],approved)
    elif data.get("name_scope")=="signed_in_main":
        result["_main_mask_rects"]=_ordinary_preview_masks(data,(x,y),result["bounds"],"main_password_meta")
    if "raw_name_scope" in result:
        result["raw_name_scope"]=[idx for idx in result["raw_name_scope"] if idx in retained]
    for field in ("main_password_meta","room_password_meta"):
        if field in result:
            result[field]=[item for item in result[field] if item[0] in retained]
    if "names" in result:
        result["names"]=[name for name in result["names"] if name["id"] in retained]
    if room_comparison:
        result["_clipped_rows"] = clipped
        result["_containing_text"] = {idx: parent for idx, parent in containing_text_ids(data).items()
                                      if idx in retained and parent in retained}
        result["room_edit_meta"] = [item for item in data["room_edit_meta"] if item[0] in retained]
        result["room_edit_hits"] = [item for item in data["room_edit_hits"] if item["id"] in retained]
        snapshot_geometry.include_native_edit(result, data.get("room_native_edit_rect"))
    if "actionable" in result:
        result["actionable"]=[item for item in result["actionable"] if item["id"] in retained]
    if "list_names_read_only" in result:
        result["list_names_read_only"]=[i for i in result["list_names_read_only"] if i in retained]
    if "list_name_provider" in result:
        result["list_name_provider"]=[item for item in result["list_name_provider"] if item["id"] in retained]
    if "title_labels" in result:
        result["title_labels"]=[label for label in result["title_labels"] if label[0] in retained]
    if "name_evidence" in result:
        result["name_evidence"]=[ev for ev in result["name_evidence"] if ev[0] in retained]
    if "result_title_evidence" in result:
        title_rows=[]
        for ev in result["result_title_evidence"]:
            if ev[0] not in retained:
                continue
            ax,ay,w1,h1=ev[7]
            title_rows.append([*ev[:7],[x+ax-left,y+ay-top,w1,h1] if ev[5]>0 else ev[7],ev[8]])
        result["result_title_evidence"]=title_rows
    return result


class ScreenBoundsError(ValueError):
    """The requested client rectangle is not fully present in the screenshot."""


def _crop(png, rect):
    x,y,w,h = rect
    with Image.open(BytesIO(png)) as image:
        if not (0 <= x < x+w <= image.width and 0 <= y < y+h <= image.height):
            raise ScreenBoundsError("out of screen")
        return image.crop((x,y,x+w,y+h)).convert("RGB")


def same_frame(first, second, data):
    """Allow only a cursor-sized change within a verified top Edit rectangle.

    Never ignore a general layout change, unread count, list row, or dialog.
    A blinking caret can otherwise prevent every search-field observation.
    """
    if first.size!=second.size:
        return False
    delta=ImageChops.difference(first,second).getbbox()
    if delta is None:
        return True
    left,top,right,bottom=delta
    if right-left>3 or bottom-top>32 or bottom-top<6:
        return False
    search_top=max(108,min(156,data["bounds"][3]*.18))
    edits=[r for r in data["rows"] if r[5]==50004 and r[7]
           and (r[10]&48)==48 and (not r[10]&1 or (r[10]&6)==6) and 25<=r[2]<=search_top
           and r[1]<=left<right<=r[1]+r[3] and r[2]<=top<bottom<=r[2]+r[4]]
    if len(edits)==1:
        return True
    caret=data.get("_native_search_caret",data.get("search_caret"))
    if len(edits)>1 or caret is None:
        return False
    row_id,cx,cy,cw,ch=caret
    # The GUI-thread caret must match the observed ink difference, not
    # merely be somewhere in a relative Edit box from a weak UIA provider.
    candidates=[r for r in data["rows"] if r[0]==row_id and r[5]==50004 and r[7]
                and (not r[10]&1 or (r[10]&6)==6)
                and r[1]<=left<right<=r[1]+r[3] and r[2]<=top<bottom<=r[2]+r[4]]
    return (len(candidates)==1 and abs(left-cx)<=1 and abs(right-(cx+cw))<=1 and
            abs(top-cy)<=2 and abs(bottom-(cy+ch))<=2)


_TAB_OPPOSITE={"friends_tab":"chats_tab","chats_tab":"friends_tab"}


def same_tab_action_frame(first,second,data,target_id):
    """Allow strictly the other proved rail tab's repaint, not the target.

    Only numbered mouse tab operations use this. All other operations keep the
    full-frame rule. Authentication, Win32/X11 ownership, geometry and the
    exact target identity are checked separately and remain mandatory.
    """
    if first.size!=second.size:
        return False
    if same_frame(first,second,data):
        return True
    if data.get("name_scope")!="signed_in_main":
        return False
    roles={a["id"]:a["kind"] for a in data.get("actionable",())}
    other=_TAB_OPPOSITE.get(roles.get(target_id))
    if not other:
        return False

    def rectangle(row):
        _,x,y,w,h,role,_,_,_,_,flags=row
        if (role not in {50000,50019} or not (0<=x<min(data["bounds"][2]//7,68) and 0<=y<150)
                or not 10<=w<=68 or not 10<=h<=72 or flags&48!=48 or (flags&1 and flags&6!=6)):
            return None
        return x,y,x+w,y+h

    selected=[rectangle(r) for r in data["rows"] if r[0]==target_id]
    siblings=[rectangle(r) for r in data["rows"] if roles.get(r[0])==other]
    if len(selected)!=1 or len(siblings)!=1 or not selected[0] or not siblings[0]:
        return False
    ax,ay,ar,ab=selected[0]
    lx,ly,rx,by=siblings[0]
    if max(ax,lx)<min(ar,rx) and max(ay,ly)<min(ab,by):
        return False
    diff=ImageChops.difference(first,second).getbbox()
    if diff is None:
        return True
    x,y,r,b=diff
    return lx<=x<r<=rx and ly<=y<b<=by


def same_tab_target_frame(first,second,data,target_id):
    """Scope a redraw check to a currently proved PUBLIC tab and view heading.

    This is never sufficient to authorize a click: only the numbered mouse
    route can combine it with a new native exact target/point receipt. Do not
    use it on result rows, Edit, credentials or chat send controls. The sibling
    rail can repaint independently; selected target/heading cannot.
    """
    from app.desktop.pointer_neutral import _rail
    if first.size!=second.size or first.size!=tuple(data["bounds"][2:]) or data.get("name_scope")!="signed_in_main":
        return False
    rail=_rail(data)
    chosen=[r for r in rail if r[0]==target_id]
    if len(chosen)!=1:
        return False
    row=chosen[0]
    expected="chats_tab" if row[8]==1 else "friends_tab"
    if [a["kind"] for a in data.get("actionable",()) if a["id"]==target_id]!=[expected]:
        return False
    x,y,w,h=row[1:5]
    width,height=first.size
    target=(max(0,x-2),max(0,y-2),min(width,x+w+2),min(height,y+h+2))
    left=min(width//7,68)
    heading=(left,20,min(width,left+110),min(height,74))
    for area in (target,heading):
        a,b=first.crop(area),second.crop(area)
        lo,hi=a.convert("L").getextrema()
        # A flat unpainted surface isn't evidence of a present native tab.
        if hi-lo<12 or ImageChops.difference(a,b).getbbox() is not None:
            return False
    return True


def room_edit_diagnostics(data):
    """Replicate the existing sequential composer filter, without reading its Value.

    False and unprobed are deliberately different: the legacy inspector does
    not perform hit/equality checks on rows outside its navigation predicate.
    These receipts are observations, not action-time ownership permissions.
    """
    width,height=data["bounds"][2:]
    meta={r[0]:r[1:] for r in data["room_edit_meta"]}
    out=[]
    for idx,x,y,w,h,role,visible,nav,label,actions,flags in data["rows"]:
        if role!=50004:
            continue
        off,password,enabled=meta[idx]
        position=y>=height*.65
        wide=w>=width/3
        owned=(flags&48)==48 and (not flags&1 or (flags&6)==6)
        stage=("native_geometry_only" if idx == data.get("_native_edit_id") else
               "clipped_read_only" if idx in data.get("_clipped_rows", {}) else
               "navigation_rejected" if not nav else "position_rejected" if not position else
               "width_rejected" if not wide else "ownership_rejected" if not owned else "eligible")
        out.append({
            "id":idx,"stage":stage,"position_ok":position,"width_ok":wide,
            **({"containing_text_id":data["_containing_text"][idx]} if idx in data.get("_containing_text", {}) else {}),
            "navigation":bool(nav),"visible":bool(visible),
            "visibility_state":{-1:"unavailable",0:"visible",1:"offscreen"}[off],
            "password":None if password<0 else bool(password),
            "enabled":None if enabled<0 else bool(enabled),
            "native_hwnd":bool(flags&1),"native_root":bool(flags&2) if flags&1 else None,
            "native_pid":bool(flags&4) if flags&1 else None,"uia_pid":bool(flags&8),
            "hit_root":bool(flags&16) if nav else None,"hit_pid":bool(flags&32) if nav else None,
            "uia_same":bool(flags&64) if nav else None,"uia_owned":bool(flags&128) if nav else None,
            "eligible":stage=="eligible",
        })
    return out


def inspect(authorize, control=None, *, target_name=None, native_context=False, result_title_key=None,
            native_timeout=16, include_names=False, tab_target=None, allow_current_room=False, scope=None,
            read_bubbles=False, allow_unpainted_read=False, expected_room_focus=None,
            provider_diagnostics=False, diagnostic_preview=False, room_comparison=False, room_frames=None):
    if room_comparison and not (scope == "room" and allow_current_room and allow_unpainted_read):
        raise ValueError("invalid room comparison request")
    control = control or DesktopControl()
    if diagnostic_preview and not (allow_unpainted_read and include_names and scope in {"main","room"}):
        raise ValueError("invalid diagnostic preview scope")
    # Actions and implicit probes retain all original frame guards. Only an
    # explicitly bound current-window Name or internal main target query
    # may omit the painted frame. No room target strings or title digests.
    numeric_main_read = (allow_unpainted_read and scope=="main" and native_context
                         and not include_names and isinstance(target_name,str) and bool(target_name)
                         and tab_target is None and result_title_key is None and not allow_current_room)
    if allow_unpainted_read and not numeric_main_read and (scope not in {"main","room"} or
                                 not include_names or not native_context or tab_target is not None):
        raise ValueError("invalid unpainted UIA read")
    if expected_room_focus is not None and (scope!="room" or not include_names or
            not native_context or not allow_unpainted_read or not allow_current_room or
            target_name is not None or result_title_key is not None or tab_target is not None):
        raise ValueError("invalid exact room scope")
    if provider_diagnostics and (scope not in {"main","room"} or
            (scope=="room" and not read_bubbles) or not include_names or
            not native_context or not allow_unpainted_read):
        raise ValueError("invalid provider diagnostic scope")
    if read_bubbles and (scope!="room" or not include_names):
        raise ValueError("invalid window scope")
    if scope not in (None,"main","room") or (scope is not None and
            (not (include_names or numeric_main_read) or not native_context or tab_target is not None)):
        raise ValueError("invalid window scope")
    if tab_target is not None and (not include_names or not native_context or
                                   type(tab_target) is not int or not 1<=tab_target<=256):
        raise ValueError("invalid tab frame request")
    if allow_current_room and (not include_names or target_name is not None or
                               result_title_key is not None or tab_target is not None):
        raise ValueError("invalid room comparison request")
    # Never activate any window; the owner chooses the current visible window.
    # Room comparisons are explicit read-only queries, not action-context probes.
    # Two screenshots and independent Win32/X11 geometry prevent stale overlays.
    with desktop_transaction(timeout=2):
        authorize()
        xid = int(_run("xdotool", "getactivewindow", timeout=1))
        focus=None
        companion=None
        if scope=="room":
            # Explicit room selection never attempts the main probe first.
            try:
                focus=current_focus()
                if focus.window!=xid:
                    raise DesktopError("accessibility_room_not_active")
            except (DesktopError,ValueError,OSError,KeyError):
                raise DesktopError("accessibility_room_not_active") from None
            try:
                # A focused Kakao window can still have an ambiguous title,
                # changed process/root, or unavailable geometry. This differs
                # from selecting the wrong foreground window; don't say that
                # the main window needs activation and never fall back to it.
                if expected_room_focus is not None:
                    if focus!=expected_room_focus or current_focus()!=focus:
                        raise DesktopError("accessibility_room_context_unverified")
                else:
                    assert_unique_room(focus.title,focus)
                geo=control.window_geometry(focus.window)
                shell=Shell(focus.window,focus.pid,focus.process_start,focus.title,geo["width"],geo["height"])
            except (DesktopError,ValueError,OSError,KeyError):
                raise DesktopError("accessibility_room_context_unverified") from None
        else:
            try:
                shell = shell_identity(xid, focused=True)
            except DesktopError:
                if scope=="main":
                    raise DesktopError("accessibility_main_not_active") from None
                if not allow_current_room:
                    raise
                try:
                    focus=current_focus()
                    if focus.window!=xid:
                        raise DesktopError("accessibility_room_scope_unverified")
                    assert_unique_room(focus.title,focus)
                    geo=control.window_geometry(focus.window)
                    shell=Shell(focus.window,focus.pid,focus.process_start,focus.title,geo["width"],geo["height"])
                except (DesktopError,ValueError,OSError,KeyError):
                    raise DesktopError("accessibility_room_scope_unverified") from None
        if scope=="main":
            try:
                if _main_shell(adaptive=True)!=shell:
                    raise DesktopError("accessibility_main_context_unverified")
            except (DesktopError,ValueError,OSError):
                raise DesktopError("accessibility_main_context_unverified") from None
        elif scope=="room":
            # Resolve the main independently, including when it is behind the
            # room. No activation, screenshot or tree is taken of that target.
            try:
                other=_main_shell(adaptive=True)
                if other.id!=focus.window:
                    companion=(other,_geometry(other))
            except (DesktopError,ValueError,OSError):
                pass

        def unchanged():
            if focus is None:
                return shell_identity(xid, focused=True)==shell
            try:
                # Recheck current keyboard focus, exact unique title, PID and
                # process start without activating or reopening any window.
                if expected_room_focus is not None:
                    return current_focus()==focus==expected_room_focus
                assert_unique_room(focus.title,focus)
                return True
            except (DesktopError,ValueError,OSError):
                return False

        g1 = _geometry(shell)
        def screenshot():
            try:
                return control.screenshot_png()
            except (DesktopError, ValueError, OSError):
                if not allow_unpainted_read:
                    raise
                return None
        before = screenshot()
        owner=os.environ.get("KAKAO_WEB_AUTO_SELF_CHAT_NAME","")
        args=(("inspect_target",target_name) if target_name is not None else
              ("inspect_owner",owner) if NativeSearch.unicode_keys(owner) else ("inspect","가"))
        if include_names:
            if target_name is not None or result_title_key is not None:
                raise ValueError("invalid UIA Name query")
            args=(("inspect_room_bubbles_diagnostics" if provider_diagnostics else
                   "inspect_room_bubbles" if read_bubbles else "inspect_room_names",focus.title)
                  if focus is not None else ("inspect_main_provider_diagnostics" if provider_diagnostics else
                                             "inspect_names","가"))
        if result_title_key is not None:
            if not native_context or target_name is None or not re.fullmatch("[0-9a-f]{32}",result_title_key):
                raise ValueError("invalid result title probe")
            args=("inspect_result_titles",target_name,result_title_key)
        binding_options={"expected_xid":xid}
        if companion is not None:
            binding_options["main_xid"]=companion[0].id
        try:
            data=parse(_run("wine","/opt/kakao/kakao-accessibility.exe",*args,timeout=native_timeout,**binding_options),
                       result_titles=result_title_key is not None,include_names=include_names,room=focus is not None,
                       allow_bubbles=read_bubbles,allow_provider_diagnostics=provider_diagnostics)
        except ProviderValidationError as exc:
            print("KAKAO_UIA_PROVIDER_VALIDATION",exc.reason,"id",exc.idx,"field",exc.field,flush=True)
            raise
        if not provider_diagnostics and ({"room_text_reads","room_provider_diagnostics",
                                          "main_text_reads","main_provider_diagnostics"}&data.keys()):
            raise ValueError("unexpected provider diagnostics")
        binding=data.get("context_binding")
        # Numeric target reads have no public Name binding receipt; the
        # native inspect_target command is still bound to expected_xid, and
        # shell_identity/_main_shell and geometry are independently checked.
        if ((scope is not None and binding is None and not numeric_main_read) or
                (binding is not None and binding["x11_window"]!=xid)):
            raise DesktopError("accessibility_context_binding_unverified")
        g2 = _geometry(shell)
        if not unchanged() or g1 != g2:
            raise DesktopError("accessibility_window_changed")
        raw_native_ids={row[0] for row in data["rows"]}
        raw_native_total=data["total"]
        raw_omitted=data.pop("room_omitted_rows",None)
        raw_clipped=data.pop("room_clipped_history",[])
        native_bounds=tuple(data["bounds"])
        data = align_snapshot(data, g1, room_comparison=room_comparison)
        if provider_diagnostics and read_bubbles and focus is not None:
            # Numeric tree indices and fixed enum reasons, never labels,
            # provider text, coordinates, titles, or hidden element properties.
            projected={row[0] for row in data["rows"]}
            print("KAKAO_UIA_ROOM_OMISSIONS",{
                "native":raw_omitted,
                "unknown_native_ids":sorted(set(range(1,raw_native_total+1))-raw_native_ids)
                    if raw_omitted is None else [],
                "outside_projection":sorted(raw_native_ids-projected),
                "clipped_projection":sorted(raw_native_ids & set(data.get("_clipped_rows",{})))},flush=True)
            print("KAKAO_UIA_CLIPPED_HISTORY",{"rows":[{key:record[key] for key in ("id","role","state","raw","visible","pane")}
                                                      for record in raw_clipped]},flush=True)
            # No projected row or action is created. History alone may
            # compare two independent exact native receipts to stable pixels.
            data["_clipped_history"]=[{**record,"native_bounds":native_bounds} for record in raw_clipped
                                     if record["state"]=="visible_text_range"]

        rect = data["bounds"]
        def try_crop(frame):
            if frame is None:
                return None
            try:
                return _crop(frame,rect)
            except (DesktopError, ValueError, OSError):
                if not allow_unpainted_read:
                    raise
                return None
        first=try_crop(before)
        second=try_crop(screenshot())
        has_frames=first is not None and second is not None
        whole_frame=has_frames and (ImageChops.difference(first,second).getbbox() is None if focus is not None else
                                    same_frame(first,second,data))
        neighbour=(has_frames and not whole_frame and tab_target is not None and
                   same_tab_action_frame(first,second,data,tab_target))
        if (not unchanged() or _geometry(shell) != g1):
            raise DesktopError("accessibility_window_changed")
        if focus is None and not (whole_frame or neighbour) and not allow_unpainted_read:
            delta=ImageChops.difference(first,second).getbbox() if has_frames and first.size==second.size else None
            print("KAKAO_UIA_OVERLAY frame_changed", {"delta": delta, "edit_candidates":sum(r[5]==50004 for r in data["rows"]),
                   "native_search_caret": "search_caret" in data}, flush=True)
            raise DesktopError("accessibility_frame_changed")
        if neighbour:
            print("KAKAO_UIA_NUMBER_FRAME sibling_rail_redraw_verified",flush=True)
        if allow_unpainted_read:
            data["frame_stable"]=whole_frame
            if not whole_frame:
                # Names/readonly values come from the verified HWND sample,
                # not screenshots. Do not turn that sample into click proof
                # or pair it with another frame's pixels.
                data["actionable"]=[]
                print("KAKAO_UIA_OVERLAY native_only_frame_unavailable",flush=True)
        authorize()
        if binding is not None:
            selected_key="room_win32_identity" if focus is not None else "main_win32_identity"
            identity=data[selected_key]
            selected={"state":"verified","x11":{"window_id":xid,"pid":shell.pid,"rect":list(g1)},
                      "win32":{"hwnd":binding["hwnd"],"pid":binding["win32_pid"],
                               "rect":identity["active"]["rect"],"foreground":True}}
            scopes={"main":{"state":"unverified","x11":None,"win32":None},
                    "room":{"state":"unverified","x11":None,"win32":None}}
            scopes[binding["scope"]]=selected
            native_main=data.pop("companion_main",None)
            if focus is not None and companion is not None and native_main is not None:
                other,other_geo=companion
                # Require both independent namespaces to retain their exact
                # identities. Win32 and Linux PIDs are intentionally NOT equal.
                try:
                    win_rect=native_main["rect"]
                    # Overlay still aligns each window independently. No
                    # shared scaling, clipping or foreground-hit assumptions.
                    agree=max(abs(a-b) for a,b in zip(win_rect,other_geo))<=48
                    if (native_main["x11_window"]==other.id and agree and
                            _main_shell(adaptive=True)==other and _geometry(other)==other_geo and
                            unchanged() and _geometry(shell)==g1):
                        scopes["main"]={"state":"verified",
                            "x11":{"window_id":other.id,"pid":other.pid,"rect":list(other_geo)},
                            "win32":{k:native_main[k] for k in ("hwnd","pid","rect","foreground")}}
                except (DesktopError,ValueError,OSError):
                    pass
            data["window_contexts"]=scopes
            data["coordinate_context"] = snapshot_geometry.coordinate_context(data, g1)
            # Private internal title/identity proof, published only in the
            # explicitly authorized scope response; no names in logs.
            data["_native_scope_title"]=shell.title
            if focus is not None:
                data["_native_room_focus"]=focus
            print("KAKAO_UIA_CONTEXT",{"binding":binding,"windows":scopes},flush=True)
            if focus is None:
                data["window_identity"]={"x11":selected["x11"],"win32":data.pop("main_win32_identity")}
        if provider_diagnostics and "main_provider_diagnostics" in data:
            print("KAKAO_UIA_MAIN_PROVIDER",{"rows":data["main_provider_diagnostics"]},flush=True)
        if provider_diagnostics and "list_name_provider" in data:
            print("KAKAO_UIA_LIST_NAME_PROVIDER",{"rows":data["list_name_provider"]},flush=True)
        if focus is not None:
            data["room_edit_diagnostics"]=room_edit_diagnostics(data)
            data.pop("room_edit_meta")
            data["window_identity"]={"x11":{"window_id":focus.window,"pid":focus.pid,"rect":list(g1)},
                                     "win32":data.pop("room_win32_identity")}
            # The provider's metadata is a read-only sample even when the
            # frame repaints. Never overlay it on a different image, never
            # issue a ticket, and tell the user why only geometry is shown.
            data["room_frame_stable"]=whole_frame
            if read_bubbles and not whole_frame and not allow_unpainted_read:
                # Legacy strict sample: no bubble values on a changed frame.
                # Explicit native-only reads have a verified active-window
                # binding and omit the screenshot instead.
                data["room_bubble_reads"]=[]
                if "room_text_reads" in data:
                    data["room_text_reads"]=[]
            if read_bubbles and "room_provider_diagnostics" in data:
                # Validated enums and numeric receipts only, never actual
                # provider Name/Value/Text or a private chat label.
                print("KAKAO_UIA_ROOM_PROVIDER",{"rows":data["room_provider_diagnostics"]},flush=True)
            print("KAKAO_UIA_ROOM comparison",{"rows":len(data["rows"]),
                  "total":data["total"],"frame_stable":whole_frame,
                  "native_edit_probe":data["room_native_edit_probe"],
                  "edit_diagnostics":data["room_edit_diagnostics"]},flush=True)
            # Keep only fixed structural evidence for verified same-process
            # references; no title, Name, message, credentials or foreign ID.
            sampled=[h for h in data["room_edit_hits"] if h["center"] is not None]
            print("KAKAO_UIA_ROOM_IDENTITY",{"window_identity":data["window_identity"],
                  "sampled_count":len(sampled),"edit_hits":sampled[:24],
                  "not_sampled_ids":[h["id"] for h in data["room_edit_hits"] if h["center"] is None],
                  "log_truncated":len(sampled)>24},flush=True)
        # A caret blink need not invalidate a separately compared photo crop.
        # Keep these two local samples out of the serialized UIA response.
        if (room_frames is not None and focus is not None and has_frames and
                scope=="room" and read_bubbles and provider_diagnostics and
                binding and binding.get("foreground") is True):
            room_frames.extend((first,second))
        if whole_frame or (focus is None and neighbour):
            stream = BytesIO()
            second.save(stream, format="PNG")
            data["png"] = base64.b64encode(stream.getvalue()).decode("ascii")
        if diagnostic_preview and not whole_frame:
            # Separate diagnostic pixels from stable action-proof PNG. The
            # exact active window and geometry have already been rechecked.
            # A repaint or one missing sample is a warning, not a visibility gate.
            sample=second if second is not None else first
            reason=("pixels_changed" if has_frames else
                    "before_unavailable" if second is not None else
                    "after_unavailable" if first is not None else "capture_unavailable")
            data["diagnostic_preview_reason"]=reason
            if sample is not None and data.get("name_scope") in {"signed_in_main","verified_chat_room"}:
                stream=BytesIO()
                sample.save(stream,format="PNG")
                raw=dict(data,png=base64.b64encode(stream.getvalue()).decode("ascii"))
                try:
                    data["diagnostic_png"]=(public_room_preview(raw) if focus is not None else public_name_preview(raw))
                except (DesktopError,ValueError,OSError):
                    data["diagnostic_preview_reason"]="password_mask_unavailable"
            elif sample is not None:
                data["diagnostic_preview_reason"]="password_geometry_unverified"
            print("KAKAO_UIA_DIAGNOSTIC_PREVIEW",data["diagnostic_preview_reason"],
                  "image_present", "diagnostic_png" in data,flush=True)
        caret=data.pop("search_caret",None)
        titles=data.pop("result_title_evidence",None)
        title_scope=data.pop("result_title_scope",None)
        title_reason=data.pop("result_title_scope_reason",None)
        title_chat_view=data.pop("result_title_chat_view_proof",None)
        if titles is not None:
            data["_result_title_evidence"]=titles
            data["_result_title_scope"]=title_scope
            data["_result_title_scope_reason"]=title_reason
            data["_result_title_chat_view_proof"]=title_chat_view
        if caret is not None and has_frames and not same_frame(first,second,data):
            print("KAKAO_UIA_OVERLAY native_caret_frame_verified",flush=True)
        if native_context and focus is None:
            if caret is not None:
                data["_native_search_caret"]=caret
            # Internal action proof only. The public diagnostic never receives
            # native window handles, process identifiers or internal geometry.
            data["_native_shell"]=shell
            data["_native_geometry"]=g1
        return data


def public_name_preview(data):
    """Actual verified main pixels; mask only positively protected password Edit."""
    masks=data.get("_main_mask_rects")
    if masks is None:
        masks=_ordinary_preview_masks(data,data["bounds"][:2],data["bounds"],"main_password_meta")
    if not masks:
        return data["png"]
    image=_crop(base64.b64decode(data["png"]),[0,0,*data["bounds"][2:]])
    draw=ImageDraw.Draw(image)
    for x,y,w,h in masks:
        draw.rectangle((x,y,x+w-1,y+h-1),fill="#dbe4ec")
    stream=BytesIO()
    image.save(stream,format="PNG")
    return base64.b64encode(stream.getvalue()).decode("ascii")


def public_room_preview(data):
    """Stable room crop; preserve ordinary pixels, mask positively protected password Edit."""
    image=_crop(base64.b64decode(data["png"]),[0,0,*data["bounds"][2:]])
    draw=ImageDraw.Draw(image)
    masks=data.get("_room_preview_password_rects")
    if masks is None:
        masks=_ordinary_preview_masks(data,data["bounds"][:2],data["bounds"],"room_password_meta")
    for x,y,w,h in masks:
        draw.rectangle((x,y,x+w-1,y+h-1),fill="#dbe4ec")
    stream=BytesIO()
    image.save(stream,format="PNG")
    return base64.b64encode(stream.getvalue()).decode("ascii")


def inspect_login(authorize):
    """Metadata/public Name only; never read values, capture or issue tickets."""
    with desktop_transaction(timeout=2):
        authorize()
        xid = int(_run("xdotool", "getactivewindow", timeout=1))
        shell = shell_identity(xid, focused=True)
        geometry = _geometry(shell)
        raw = _run("wine", "/opt/kakao/kakao-accessibility.exe", "inspect_login", "가", timeout=16)
        if len(raw) > 16384:
            raise ValueError("oversized login metadata")
        data = json.loads(raw)
        if not isinstance(data,dict) or set(data) not in ({"bounds","edits"},{"bounds","edits","edit_names"}):
            raise ValueError("invalid login metadata")
        bounds, edits = data["bounds"], data["edits"]
        if (not isinstance(bounds, list) or len(bounds) != 4 or
                any(type(v) is not int for v in bounds) or
                not (0 <= bounds[0] <= 10000 and 0 <= bounds[1] <= 10000 and
                     1 <= bounds[2] <= 4096 and 1 <= bounds[3] <= 4096) or
                not isinstance(edits, list) or len(edits) > 256):
            raise ValueError("invalid login geometry")
        for row in edits:
            if (not isinstance(row, list) or len(row) != 8 or
                    any(type(v) is not int for v in row)):
                raise ValueError("invalid login field")
            x, y, w, h, password, enabled, focusable, focused = row
            if (not (x >= 0 and y >= 0 and w > 0 and h > 0 and
                     x + w <= bounds[2] and y + h <= bounds[3]) or
                    password not in (-1, 0, 1) or
                    any(v not in (0, 1) for v in (enabled, focusable, focused))):
                raise ValueError("invalid login field")
        if shell_identity(xid, focused=True) != shell or _geometry(shell) != geometry:
            raise DesktopError("accessibility_window_changed")
        if any(abs(a - b) > 16 for a, b in zip(bounds, geometry)):
            raise DesktopError("accessibility_geometry_mismatch")
        authorize()
        eligible = [r for r in edits if r[5] and r[6]]
        verified = False
        if len(eligible) == 2 and sorted(r[4] for r in eligible) == [0, 1]:
            first, second = sorted(eligible, key=lambda r: r[1])
            # Duplicate or overlapping provider rectangles are not distinct fields.
            verified = first[1] + first[3] <= second[1]
        result={"bounds": bounds, "fields_verified": verified, "edits": [
            {"bounds": r[:4], "is_password": None if r[4] < 0 else bool(r[4]),
             "enabled": bool(r[5]), "focusable": bool(r[6]), "focused": bool(r[7])}
            for r in edits
        ]}
        if "edit_names" in data:
            ids=set(range(1,len(edits)+1))
            eligible_ids={i for i,r in enumerate(edits,1) if verified and r[5] and r[6]}
            entries=_parse_names(data["edit_names"],ids,eligible_ids,login=True)
            for item in entries:
                row=result["edits"][item["id"]-1]
                row["name_evidence"]={k:item[k] for k in ("status","source","name")}
                row["value_mask"]="*" if row["is_password"] is True else None
                row["input_state"]="not_read"
        return result
