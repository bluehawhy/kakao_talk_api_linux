"""Classify scoped list Names for room opening, without exporting row text.

A Wine UIA row may expose "title, preview, time" instead of a standalone
title. The first field is useful only when this observed format is complete
and unambiguous. It is selection evidence, never permission to click.
"""
from __future__ import annotations

import os
import re

# Use the observed KakaoTalk time format, not an arbitrary delimiter prefix.
# Unknown provider formats stay unresolved and retain the existing OCR path.
_TIME = re.compile(r"(?:(?:오전|오후) (?:0?[1-9]|1[0-2])|(?:[01]?\d|2[0-3])):[0-5]\d")


def classify_name(text, expected, *, self_badge=False):
    """Return exact/different/unknown from a full bounded read-only Name.

    Do not guess a title boundary when a title or preview contains additional
    comma separators, or accept a search term occurring in the message preview.
    Keep exact Unicode comparison; no fuzzy matching or emoji removal here.
    """
    if (not isinstance(text, str) or not text or len(text) > 128 or
            not text.isprintable() or text.strip() != text):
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
    if text in allowed:
        return "exact"
    def compare(title):
        if title in allowed:
            return "exact"
        if any(title.startswith(value+" ") and title[len(value)+1:].isdigit()
               for value in allowed):
            return "unknown"  # A participant count can be a separate UI badge.
        return "different"

    fields = text.split(", ")
    if len(fields) == 3 and _TIME.fullmatch(fields[2]):
        title, preview, _ = fields
        if (not title or not preview or title.strip() != title or
                preview.strip() != preview or "," in title or "," in expected):
            return "unknown"
        return compare(title)
    # Plain standalone names can be compared only without a possible
    # provider delimiter. For an unrecognized composite, use localized OCR.
    if "," not in text and not any(c in text for c in (":", "|", "·")):
        return compare(text)
    return "unknown"


def result_name_states(rows, named_rows, names, expected):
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
    states = {}
    for geometry, row in original.items():
        evidence = by_id.get(by_geometry[geometry][0], {})
        state = ("unknown" if evidence.get("status") != "read" or
                 evidence.get("source") not in {"uia_current_name", "legacy_iaccessible"}
                 else classify_name(evidence.get("name"), expected, self_badge=bool(row[10]&4096)))
        states[geometry] = state
    return states
