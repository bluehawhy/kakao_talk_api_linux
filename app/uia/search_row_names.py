"""Classify scoped list Names for room opening, without exporting row text.

A Wine UIA row may expose "title, preview, time" instead of a standalone
title. Read the title field, accounting for reserved Kakao row prefixes.
It is selection evidence, never permission to click.
"""
from __future__ import annotations

import os
import re


_DELIMITER = ", "
_SELF_LABEL = "나와의 채팅"
_MEMBER_COUNT = re.compile(r"[1-9][0-9]{0,5}명")
_COUNTED_AMBIGUOUS = object()
_NAME_SOURCES = frozenset({"uia_current_name","uia_name_property","legacy_iaccessible","msaa_name"})
_NAME_STATES = frozenset({"read","empty","unavailable","blocked_scope","blocked_policy","owner_unverified"})


def _provider_unread(evidence,row,label,provider):
    """Only a genuinely unread scoped Name, never a contradictory read."""
    status,source,name=(evidence.get(k) for k in ("status","source","name"))
    if (row[5] not in {50007,50029} or label!=0 or row[10]&65536 or
            (row[10]&1 and row[10]&6!=6)):
        return False
    if not (status=="unavailable" and source is None and name is None or
            status=="empty" and source in _NAME_SOURCES and name==""):
        return False
    if provider is not None:
        if provider.get("scope")!="verified" or set(provider.get("sources",{}))!=_NAME_SOURCES:
            return False
        states=tuple(item.get("status") for item in provider["sources"].values())
        # An unsafe fallback (e.g. MSAA point identity unavailable) cannot
        # certify absence on its own. Other positively read or conflicting
        # provider evidence cannot be waived by the Open-only path.
        if not any(s in {"empty","unavailable"} for s in states) or any(s not in {"empty","unavailable","unsafe"} for s in states):
            return False
    return True


def _title_text(value):
    # Preserve exact Unicode, including a literal ZWJ emoji sequence.
    return bool(value) and all(ch.isprintable() or ch=="\u200d" for ch in value)


def _bounded_name(text):
    if not isinstance(text,str) or not text or len(text)>2048:
        return False
    # Match the native bound in UTF-16 code units, not Python code points.
    # Preview controls/format/spacing are irrelevant to the literal first
    # field. Only invalid surrogates or incomplete/overlong Name are refused
    # here; the actual title separately requires valid title text.
    try:
        return len(text.encode("utf-16-le"))//2<=2048
    except UnicodeEncodeError:
        return False


def _counted_participant_title(text):
    """Bound a normal Kakao participant-list title by its count field.

    Live provider evidence: A, B, C, 4명, preview, time opens a
    window literally titled A, B, C. Accept only the unambiguous
    auto-generated participant-list form with N-1 literal name fields
    before one canonical count field; self/open-chat prefix formats
    have their own grammar. No prefix/fuzzy match, no splitting of a
    custom comma title on the strength of an arbitrary preview number.
    This is a row title candidate, not a new native room identity:
    the separate exact foreground/window proof after selecting the full
    raw Name still must match the entire title byte-for-byte.
    """
    fields=text.split(_DELIMITER)
    if fields[0] in {_SELF_LABEL,"오픈채팅"}:
        return None
    markers=[(i,int(field[:-1])) for i,field in enumerate(fields)
             if i>=1 and _MEMBER_COUNT.fullmatch(field)]
    if not any(2<=i<len(fields)-1 for i,_ in markers):
        # A count-looking TERMINAL preview token is not the observed
        # explicit ", N명, " group boundary. Preserve ordinary legacy
        # literal-first classification rather than inventing a title.
        return None
    if len(markers)!=1:
        return _COUNTED_AMBIGUOUS
    i,count=markers[0]
    if not (2<=i<=32 and count==i+1 and all(
            _title_text(field) and field==field.strip()
            and field not in {_SELF_LABEL,"오픈채팅"} and not _MEMBER_COUNT.fullmatch(field)
            for field in fields[:i])):
        return _COUNTED_AMBIGUOUS
    return _DELIMITER.join(fields[:i])


def unresolved_counted_display_title(text):
    """Display-only legacy first field for a structurally ambiguous row.

    A composite Name with unescaped preview commas cannot certify all
    custom titles. Keep the row visible but unselectable rather than
    hiding the entire list or silently binding its apparent prefix.
    """
    if not _bounded_name(text) or _counted_participant_title(text) is not _COUNTED_AMBIGUOUS:
        return None
    first=text.partition(_DELIMITER)[0]
    return first if _title_text(first) and first==first.strip() else None


def list_room_title(text, *, self_badge=False):
    """Return the literal display name, never a type, preview or member count."""
    if not _bounded_name(text):
        return None
    counted=_counted_participant_title(text)
    if counted is _COUNTED_AMBIGUOUS:
        return None
    if counted is not None:
        return counted
    title,separator,rest=text.partition(_DELIMITER)
    if separator and title=="오픈채팅":
        title,sep,tail=rest.partition(_DELIMITER)
        count=tail.partition(_DELIMITER)[0]
        if not sep or "," in title or not re.fullmatch(r"[1-9][0-9]{0,5}명",count):
            return None
    elif separator and title==_SELF_LABEL:
        title=rest.partition(_DELIMITER)[0]
        owner=os.environ.get("KAKAO_WEB_AUTO_SELF_CHAT_NAME")
        if "," in title or (title!=owner if owner else not self_badge):
            return None
    return title if _title_text(title) and title.strip()==title else None


def classify_name(text, expected, *, self_badge=False):
    """Compare only the literal title field of a verified list row.

    A comma-space separates the displayed title from the rest of the Name.
    Preview and time are never used to infer the title. A
    duplicate first field in separate rows remains ambiguous at selection.
    An exact independently read title node may resolve an unknown boundary.
    """
    if not _bounded_name(text):
        return "unknown"
    allowed={expected,"나 "+expected} if self_badge else {expected}
    if text in allowed and _title_text(text):
        return "exact"  # Also permits an exact standalone comma title.
    counted=_counted_participant_title(text)
    if counted is _COUNTED_AMBIGUOUS:
        first=unresolved_counted_display_title(text)
        if first is None or first in {value.partition(_DELIMITER)[0] for value in allowed}:
            return "unknown"
        return "different"
    if counted is not None:
        if counted==expected:
            return "exact"
        # A first fragment alone is not the counted full title. The
        # independent native Text title can resolve such an ambiguity.
        # With no such witness, a preview imitating a participant count
        # must not silently eliminate another possible exact recipient.
        if counted.startswith(expected+_DELIMITER) or expected.startswith(counted+_DELIMITER):
            return "unknown"
        return "different"
    title=list_room_title(text,self_badge=self_badge)
    separator=_DELIMITER in text
    if title is None:
        return "unknown"
    if not separator:
        # A literal unrelated standalone name cannot be the requested
        # comma-list title. An identical first fragment is ambiguous.
        if "," in expected:
            return "unknown" if expected.startswith(title+_DELIMITER) else "different"
        if "," in title or any(c in title for c in (":","|","·")):
            return "unknown"
    elif text.startswith(_SELF_LABEL+_DELIMITER):
        return "exact" if title==expected else "different"
    elif "," in expected:
        # Non-counted comma-containing title boundaries are not guessed.
        # Different first fields are an independent nonmatch; equal first
        # fields need a separately scoped native literal title.
        return "unknown" if title==expected.partition(_DELIMITER)[0] else "different"
    if title in allowed:
        return "exact"
    if any(title.startswith(value+" ") and title[len(value)+1:].isdigit() for value in allowed):
        return "unknown"  # Possible separate participant count badge.
    return "different"


def _unresolved_shape(text, expected):
    """Bounded structural counters only; no private text or preview grammar."""
    if not isinstance(text,str) or not text:
        return "empty"
    if not _bounded_name(text):
        return "invalid_chars_or_length"
    fields=text.split(_DELIMITER)
    prefix=("self_reserved" if fields[0]==_SELF_LABEL else
            "exact_first_field" if fields[0]==expected else "other_first_field")
    return f"{prefix}_fields{min(len(fields),7)}"


def result_name_states(rows, named_rows, names, expected, *, title_labels=None,
                       unresolved_composites=None,unread_candidates=None,list_name_provider=None):
    """Match fresh root-descendant rows by unique geometry, not old IDs.

    This function consumes only the Name entries already validated by the
    read-only scoped inspector. Unknown ownership does not block reading;
    the caller separately checks actual dispatch ownership and final title.
    """
    def key(row):
        return tuple(row[1:6])

    by_geometry = {key(row): row for row in named_rows}
    original = {key(row): row for row in rows}
    if (len(original) != len(rows) or len(by_geometry) != len(named_rows) or
            original.keys() != by_geometry.keys()):
        return None
    by_id = {entry["id"]: entry for entry in names}
    if len(by_id) != len(names):
        return None
    # Optional same-capture native proof of a unique, complete title Text
    # descendant. It resolves unknown boundaries but never overrides a
    # contradictory literal first field; duplicate candidates still block.
    labels=dict(title_labels or ())
    if len(labels)!=len(title_labels or ()) or any(value not in (0,1,2,3) for value in labels.values()):
        return None
    if list_name_provider is not None and (not isinstance(list_name_provider,list) or
            any(not isinstance(entry,dict) or type(entry.get("id")) is not int or
                not isinstance(entry.get("sources"),dict) or
                any(not isinstance(value,dict) for value in entry["sources"].values())
                for entry in list_name_provider)):
        return None
    providers={entry["id"]:entry for entry in list_name_provider or ()}
    if len(providers)!=len(list_name_provider or ()):
        return None
    label_counts={"exact":0,"different":0,"unavailable":0,"conflict":0}
    provider_counts={state:0 for state in _NAME_STATES}
    provider_counts.update(missing=0,invalid=0)
    states = {}
    unresolved = {"provider_unread":0,"unsupported_source":0,"ambiguous_format":0}
    shapes = {}
    for geometry, row in original.items():
        idx=by_geometry[geometry][0]
        evidence = by_id.get(idx, {})
        status=evidence.get("status")
        provider_counts[status if status in _NAME_STATES else "missing" if not evidence else "invalid"]+=1
        if status != "read":
            state="unknown"
            unresolved["provider_unread"]+=1
        elif evidence.get("source") not in _NAME_SOURCES:
            state="unknown"
            unresolved["unsupported_source"]+=1
        else:
            state=classify_name(evidence.get("name"),expected,self_badge=bool(row[10]&4096))
            if state=="unknown":
                unresolved["ambiguous_format"]+=1
                shape=_unresolved_shape(evidence.get("name"),expected)
                shapes[shape]=shapes.get(shape,0)+1
        label=labels.get(idx,0)
        if label in (1,2):
            title_state="exact" if label==1 else "different"
            if state in {"exact","different"} and state!=title_state:
                # Independent provider disagreement is not permission to
                # choose either. Preserve the ambiguous result and stop.
                state="unknown"
                label_counts["conflict"]+=1
            else:
                state=title_state
                label_counts[title_state]+=1
        elif label==3:
            state="unknown"
            label_counts["conflict"]+=1
        else:
            label_counts["unavailable"]+=1
        # The legacy unresolved-composite waiver remains empty. Only a
        # separate open-only receipt can cover a genuinely absent Name;
        # it binds both the row geometry and observed Name state/source.
        provider=providers.get(idx)
        if (unread_candidates is not None and state=="unknown" and
                (list_name_provider is None or provider is not None) and
                _provider_unread(evidence,row,label,provider)):
            provider_states=tuple(sorted((key,value.get("status")) for key,value in provider["sources"].items())) if provider is not None else ()
            unread_candidates.add((geometry,status,evidence.get("source"),provider_states))
        states[geometry]=state
    if any(unresolved.values()):
        print("KAKAO_RESULT_NAMES_UNRESOLVED",unresolved,shapes,provider_counts,flush=True)
    if title_labels is not None:
        print("KAKAO_RESULT_TITLE_LABELS",label_counts,flush=True)
    return states
