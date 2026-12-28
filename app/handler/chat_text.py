"""Canonical room-message text, distinct from search/login/tickets."""
from __future__ import annotations


def normalize_line_endings(text: str) -> str:
    """Only CRLF becomes LF; a lone CR cannot be treated as a line break."""
    if not isinstance(text,str):
        raise ValueError("invalid room text")
    text=text.replace("\r\n","\n")
    if "\r" in text:
        raise ValueError("invalid room text")
    return text


def canonical_message(text: str, *, allow_blank=False) -> str:
    text=normalize_line_endings(text)
    if (not allow_blank and not text.strip() or len(text)>512 or
            not all(ch.isprintable() or ch in {"\u200d","\n"} for ch in text)):
        raise ValueError("invalid room text")
    try:
        if len(text.encode("utf-8"))>2048:
            raise ValueError("invalid room text")
    except UnicodeError:
        raise ValueError("invalid room text") from None
    return text


def room_message_field(value):
    """Pydantic before-validator: preserve strict type and canonical length."""
    return normalize_line_endings(value) if isinstance(value,str) else value
