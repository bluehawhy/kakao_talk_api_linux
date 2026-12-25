"""Classify scoped list Names for room opening, without exporting row text.

A Wine UIA row may expose "title, preview, time" instead of a standalone
title. Compare the literal first title field without parsing the rest.
It is selection evidence, never permission to click.
"""
from __future__ import annotations

import os


_DELIMITER = ", "
_SELF_LABEL = "나와의 채팅"


def _title_text(value):
    # Preserve exact Unicode, including a literal ZWJ emoji sequence.
    return bool(value) and all(ch.isprintable() or ch=="\u200d" for ch in value)


def _bounded_name(text):
    if (not isinstance(text,str) or not text or len(text)>2048 or
            not all(ch.isprintable() or ch in "\r\n\t\u200d" for ch in text)):
        return False
    # Match the native bound in UTF-16 code units, not Python code points.
    # Invalid surrogates cannot enter a literal comparison.
    try:
        return len(text.encode("utf-16-le"))//2<=2048
    except UnicodeEncodeError:
        return False


def classify_name(text, expected, *, self_badge=False):
    """Compare only the literal title field of a verified list row.

    A comma-space separates the displayed title from the rest of the Name.
    Preview, time, badges and other trailing fields are not interpreted. A
    duplicate first field in separate rows remains ambiguous at selection.
    An exact independently read title node may resolve an unknown boundary.
    """
    if not _bounded_name(text):
        return "unknown"
    allowed={expected,"나 "+expected} if self_badge else {expected}
    if text in allowed and _title_text(text):
        return "exact"  # Also permits an exact standalone comma title.
    title,separator,rest=text.partition(_DELIMITER)
    if not _title_text(title) or title.strip()!=title:
        return "unknown"
    if not separator:
        # Standalone Names are comparable, not partial searches.
        if "," in expected or "," in title or any(c in title for c in (":","|","·")):
            return "unknown"
    elif title==_SELF_LABEL:
        # The only reserved extra title field: known owner's self-chat.
        self_name=os.environ.get("KAKAO_WEB_AUTO_SELF_CHAT_NAME")
        owner=rest.partition(_DELIMITER)[0]
        if not _title_text(owner) or owner.strip()!=owner or "," in owner:
            return "unknown"
        if self_name:
            return ("exact" if owner==expected else "different") if owner==self_name else "unknown"
        return "exact" if self_badge and owner==expected else "unknown"
    elif "," in expected:
        return "unknown"  # Never guess a comma-containing requested title boundary.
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
                       unresolved_composites=None):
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
    label_counts={"exact":0,"different":0,"unavailable":0,"conflict":0}
    states = {}
    unresolved = {"provider_unread":0,"unsupported_source":0,"ambiguous_format":0}
    shapes = {}
    for geometry, row in original.items():
        idx=by_geometry[geometry][0]
        evidence = by_id.get(idx, {})
        if evidence.get("status") != "read":
            state="unknown"
            unresolved["provider_unread"]+=1
        elif evidence.get("source") not in {"uia_current_name","legacy_iaccessible"}:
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
        # No readable unknown row is waived for literal matching. The
        # optional legacy unresolved_composites set remains empty so both
        # strict send and standalone Open retain unknown/duplicate blockers.
        states[geometry]=state
    if any(unresolved.values()):
        print("KAKAO_RESULT_NAMES_UNRESOLVED",unresolved,shapes,flush=True)
    if title_labels is not None:
        print("KAKAO_RESULT_TITLE_LABELS",label_counts,flush=True)
    return states
