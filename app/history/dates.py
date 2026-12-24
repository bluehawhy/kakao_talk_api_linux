"""Interpret only the calendar labels that are safe to identify unambiguously."""

from datetime import date, datetime, timedelta
import re
from zoneinfo import ZoneInfo

KOREA = ZoneInfo("Asia/Seoul")
TIME_LABEL = re.compile(r"^(?:(?:오전|오후|AM|PM)\s*)?\d{1,2}:\d{2}$", re.I)
KOREAN_DATE = re.compile(r"^(?:(\d{4})년\s*)?(\d{1,2})월\s*(\d{1,2})일$")
DOT_DATE = re.compile(r"^(?:(\d{4})[./-]\s*)?(\d{1,2})[./-]\s*(\d{1,2})\.?$")


def parse_chat_date(label: str, now: datetime | None = None) -> date | None:
    """Return local date for a known label, or None when it cannot be determined.

    A date without a year is interpreted as the most recent matching date. Never
    turn an invalid or unfamiliar label into a successful match.
    """
    if now is None:
        now = datetime.now(KOREA)
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    today = now.astimezone(KOREA).date()
    value = " ".join(label.strip().split())
    if value == "오늘":
        return today
    if value == "어제":
        return today - timedelta(days=1)
    if TIME_LABEL.fullmatch(value):
        try:
            hour, minute = map(int, re.search(r"(\d{1,2}):(\d{2})$", value).groups())
            is_12h = bool(re.search(r"오전|오후|AM|PM", value, re.I))
            if minute > 59 or (not is_12h and hour > 23) or (is_12h and not 1 <= hour <= 12):
                return None
            return today
        except (AttributeError, ValueError):
            return None
    match = KOREAN_DATE.fullmatch(value) or DOT_DATE.fullmatch(value)
    if not match:
        return None
    year, month, day = match.groups()
    try:
        result = date(int(year) if year else today.year, int(month), int(day))
        if not year and result > today:
            result = date(today.year - 1, int(month), int(day))
        return result
    except ValueError:
        return None


def is_recent_chat(chat_date: date, now: datetime | None = None) -> bool:
    if now is None:
        now = datetime.now(KOREA)
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    today = now.astimezone(KOREA).date()
    return today - timedelta(days=3) <= chat_date <= today
