"""Room-open review helpers. Never use pictograph comparison to send."""
from collections import Counter
import unicodedata


# Keep ASCII, ordinary punctuation, letters and spaces as literal name text.
# BMP symbols without an emoji variation are generally ambiguous; plain
# hearts are allowed, but e.g. a plain star/copyright sign remains text.
_HEARTS = frozenset({0x2665,0x2763,0x2764})
_RANGES = (
    (0x1F1E6,0x1F1FF),(0x1F300,0x1F6FF),(0x1F7E0,0x1F7EB),
    (0x1F900,0x1F9FF),(0x1FA70,0x1FAFF),
)
_REPLACEMENTS = frozenset({"\uFFFD","\u25A1"})


def _base(text,index):
    cp=ord(text[index])
    if cp in _HEARTS:
        return True
    if any(first<=cp<=last for first,last in _RANGES):
        return unicodedata.category(text[index])=="So"
    return (index+1<len(text) and text[index+1]=="\uFE0F" and
            (0x2300<=cp<=0x2BFF or cp in {0xA9,0xAE,0x203C,0x2049,0x2122,0x2139}) and
            unicodedata.category(text[index]) in {"So","Po","Sm"})


def _emoji_tail(text,index):
    stop=index+1
    if stop<len(text) and text[stop] in {"\uFE0F","\uFE0E"}:
        stop+=1
    if stop<len(text) and 0x1F3FB<=ord(text[stop])<=0x1F3FF:
        stop+=1
    return stop


def _parts(value,slots=None):
    text=[]
    emojis=Counter()
    i=0
    # A native tofu/replacement glyph is not a free wildcard. Consume at
    # most one per requested emoji at the same literal-text position.
    aliases=Counter(slots or {})
    while i<len(value):
        if _base(value,i):
            emojis[len(text)]+=1
            i=_emoji_tail(value,i)
            while i+1<len(value) and value[i]=="\u200D" and _base(value,i+1):
                i=_emoji_tail(value,i+1)
            continue
        if value[i] in _REPLACEMENTS and aliases[len(text)]>0:
            aliases[len(text)]-=1
        else:
            text.append(value[i])
        i+=1
    return "".join(text),emojis


def emoji_review_query(requested):
    if not isinstance(requested,str) or not requested or len(requested)>120 or requested.strip()!=requested:
        return None
    text,_=_parts(requested)
    if not text or not text.isprintable() or text.strip()!=text or not any(ch.isalnum() for ch in text):
        return None
    # A replacement glyph is evidence only in the *observed* native title,
    # never an operator wildcard typed into a search request.
    if any(ch in _REPLACEMENTS for ch in text):
        return None
    return text


def emoji_review_title_matches(requested,observed):
    expected=emoji_review_query(requested)
    if expected is None or not isinstance(observed,str):
        return False
    _,slots=_parts(requested)
    actual,_=_parts(observed,slots)
    return actual==expected
