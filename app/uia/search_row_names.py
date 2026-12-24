"""Classify scoped list Names for room opening, without exporting row text.

A Wine UIA row may expose "title, preview, time" instead of a standalone
title. The first field is useful only when this observed format is complete
and unambiguous. It is selection evidence, never permission to click.
"""
from __future__ import annotations

from datetime import date
import os
import re

# Use the observed KakaoTalk time format, not an arbitrary delimiter prefix.
# Unknown provider formats stay unresolved; UIA-only opening never guesses.
_TIME = re.compile(r"(?:(?:오전|오후) (?:0?[1-9]|1[0-2])|(?:[01]?[0-9]|2[0-3])):[0-5][0-9]")
_PARTICIPANTS = re.compile(r"[1-9][0-9]{0,5}명")
_UNREAD = re.compile(r"새로운 메시지 [1-9][0-9]{0,5}개")
_DATE = re.compile(r"(?:(?P<year>[0-9]{2}|[0-9]{4})\. )?(?P<month>[0-9]{1,2})\. (?P<day>[0-9]{1,2})\.")


def _timestamp_kind(value):
    if _TIME.fullmatch(value):
        return "time"
    match=_DATE.fullmatch(value)
    if match:
        try:
            # No displayed year: February 29 is possible in a leap year.
            year=match["year"]
            # Kakao also renders complete dates as YY. MM. DD.
            date(2000+int(year) if year and len(year)==2 else int(year or 2000),
                 int(match["month"]), int(match["day"]))
        except ValueError:
            return None
        return "date"
    return None


def _title_text(value):
    # Native scoped Name parsing permits an exact ZWJ emoji sequence. A
    # joiner must remain part of the title, never stripped or normalized.
    return bool(value) and all(ch.isprintable() or ch=="\u200d" for ch in value)


def classify_name(text, expected, *, self_badge=False):
    """Return exact/different/unknown from a full bounded read-only Name.

    Do not guess a generic title boundary when a title or preview contains
    additional comma separators, or accept search terms in a message preview.
    A reserved configured self-chat prefix has a known separate title field.
    Keep exact Unicode comparison; no fuzzy matching or emoji removal here.
    """
    if (not isinstance(text, str) or not text or len(text) > 128 or
            not all(ch.isprintable() or ch in "\r\n\t\u200d" for ch in text)
            or text.strip() != text):
        return "unknown"
    allowed = {expected, "나 " + expected} if self_badge else {expected}
    # Observed Wine self-search Name is two complete fields, with a
    # reserved self label. Never interpret this as a generic comma prefix;
    # only the configured self-chat or an independently observed self badge
    # identifies it. The final opened HWND must still have the exact title.
    self_name=os.environ.get("KAKAO_WEB_AUTO_SELF_CHAT_NAME")
    if ((self_badge or expected==self_name) and text=="나와의 채팅, "+expected):
        return "exact"
    if text.startswith("나와의 채팅, ") and text.count(", ")==1:
        # A known self-row is also a negative title witness for switching
        # away from self. Unknown two-field names are not guessed as previews.
        return "different" if self_badge or (self_name and text=="나와의 채팅, "+self_name) else "unknown"
    if text in allowed and _title_text(text):
        return "exact"
    def compare(title):
        if title in allowed:
            return "exact"
        if any(title.startswith(value+" ") and title[len(value)+1:].isdigit()
               for value in allowed):
            return "unknown"  # A participant count can be a separate UI badge.
        return "different"

    fields = text.split(", ")
    # Actual self-chat result supplies the reserved self label, user name,
    # preview, and timestamp. Only known self identity authorizes this
    # reserved variant. Additional preview commas are safe only with the
    # configured exact self name, not an arbitrary same-prefix group title.
    if (len(fields)>=4 and fields[0]=="나와의 채팅" and
            _timestamp_kind(fields[-1])):
        title=fields[1]
        preview=", ".join(fields[2:-1])
        if (not _title_text(title) or title.strip()!=title or "," in title
                or not preview or preview.strip()!=preview):
            return "unknown"
        if self_name and title==self_name:
            return "exact" if title==expected else "different"
        if len(fields)==4 and self_badge and title==expected:
            return "exact"
        return "unknown"
    # Observed Kakao result formats: complete title, explicit participant
    # badge (N명) OR unread badge (새로운 메시지 N개), preview, timestamp.
    # Never reinterpret other extra fields or guess a comma-rich boundary.
    if (len(fields)==4 and (_PARTICIPANTS.fullmatch(fields[1]) or
                           _UNREAD.fullmatch(fields[1])) and _timestamp_kind(fields[3])):
        title,_,preview,_=fields
        if (not _title_text(title) or not preview or title.strip()!=title or
                preview.strip()!=preview or "," in title or "," in expected):
            return "unknown"
        return compare(title)
    if len(fields) == 3 and _timestamp_kind(fields[2]):
        title, preview, _ = fields
        if (not _title_text(title) or not preview or title.strip() != title or
                preview.strip() != preview or "," in title or "," in expected):
            return "unknown"
        return compare(title)
    # Plain standalone names can be compared only without a possible
    # provider delimiter. An unrecognized composite remains unresolved.
    if _title_text(text) and "," not in text and not any(c in text for c in (":", "|", "·")):
        return compare(text)
    return "unknown"



def _unresolved_shape(text, expected):
    """Bounded structural counters only; never log room/preview text."""
    if not isinstance(text, str) or not text:
        return "empty"
    if len(text)>128 or not all(ch.isprintable() or ch in "\r\n\t\u200d" for ch in text):
        return "invalid_chars_or_length"
    if text.strip()!=text:
        return "outer_whitespace"
    fields=text.split(", ")
    if fields[0]=="나와의 채팅":
        prefix="self_reserved"
    elif fields[0]==expected:
        prefix="exact_first_field"
    else:
        prefix="other_first_field"
    count=min(len(fields),7)
    tail=_timestamp_kind(fields[-1]) or ("participant_tail" if _PARTICIPANTS.fullmatch(fields[-1]) else "other_tail")
    return f"{prefix}_fields{count}_{tail}"

def _readable_unresolved_composite(text):
    """Complete readable composite but no proved boundary for its title."""
    if not isinstance(text,str) or not text or len(text)>128 or text.strip()!=text:
        return False
    if not all(ch.isprintable() or ch in "\r\n\t\u200d" for ch in text):
        return False
    fields=text.split(", ")
    # A complete four-field Name ending in the observed explicit group
    # count badge may have no timestamp. A title boundary is still unknown;
    # this is only readable composite evidence for standalone Open.
    complete_tail=(_timestamp_kind(fields[-1]) is not None or
                   (len(fields)==4 and _PARTICIPANTS.fullmatch(fields[-1]) is not None))
    return (len(fields)>=4 and fields[0]!="나와의 채팅" and
            _title_text(fields[0]) and complete_tail and
            all(field and field.strip()==field for field in fields))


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
    # descendant. It resolves otherwise ambiguous whole-row delimiters;
    # the raw Name alone must never pick a group by its first participant.
    labels=dict(title_labels or ())
    if len(labels)!=len(title_labels or ()) or any(value not in (0,1,2,3) for value in labels.values()):
        return None
    label_counts={"exact":0,"different":0,"unavailable":0,"conflict":0}
    states = {}
    unresolved = {"provider_unread":0,"unsupported_source":0,"ambiguous_format":0}
    shapes = {}
    for geometry, row in original.items():
        readable_unresolved=False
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
                readable_unresolved=_readable_unresolved_composite(evidence.get("name"))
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
        if (state=="unknown" and label==0 and readable_unresolved and
                unresolved_composites is not None):
            unresolved_composites.add(geometry)
        states[geometry]=state
    if any(unresolved.values()):
        print("KAKAO_RESULT_NAMES_UNRESOLVED",unresolved,shapes,flush=True)
    if title_labels is not None:
        print("KAKAO_RESULT_TITLE_LABELS",label_counts,flush=True)
    return states
