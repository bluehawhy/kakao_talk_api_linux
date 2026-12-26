"""Shared UIA actions. The caller owns the desktop lock, tickets and request state."""
from app.handler.internal_room_target import RoomTargetError
from app.handler.named_chat import NamedChatError
from app.runtime.operation_log import Event, Phase, Step, emit, phase


def validate_room_name(name):
    if (not isinstance(name, str) or not name or len(name) > 120 or
            name.strip() != name or not name.isprintable()):
        raise NamedChatError("invalid_chat_request", 422)


def validate_text(text):
    if (not isinstance(text, str) or not text.strip() or len(text) > 512 or
            not all(c.isprintable() or c == "\u200d" for c in text) or len(text.encode()) > 2048):
        raise NamedChatError("invalid_chat_request", 422)


def open_room(hybrid, name, authorize, *, open_existing=None, open_only=False):
    """Only an absent registered room permits a search. Ambiguity must propagate."""
    if open_existing is not None:
        try:
            return open_existing(name)
        except RoomTargetError as exc:
            if exc.code != "room_not_found":
                raise
    if open_only:
        return hybrid.open_uia(name, authorize=authorize, open_only=True)
    return hybrid.open_uia(name, authorize=authorize)


def enter_verified_draft(hybrid, focus, text, authorize):
    """Enter once, then require an independent read of the same draft."""
    with phase(Phase.ENTER_DRAFT):
        emit(Step.SEND, Event.DRAFT_INPUT_REQUESTED)
        hybrid.paste_accessibility(focus, text, authorize=authorize)
    with phase(Phase.VERIFY_DRAFT):
        hybrid.verify_accessibility(focus, text, authorize=authorize)
        emit(Step.SEND, Event.DRAFT_VERIFIED)
