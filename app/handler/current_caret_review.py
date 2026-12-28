"""One short-lived, viewer-bound general-message review on the current room."""
from __future__ import annotations

import time

from app.desktop.desktop_control import desktop_transaction
from app.handler.named_chat import NamedChatError
from app.handler.web_steps import ChatSteps
from app.selftest.caret_review import ReviewedSelfCaret, _session


class CurrentCaretReview:
    def __init__(self, current, clock=time.monotonic):
        self.current = current
        self.clock = clock
        self.active = None

    def run(self, session, action, authorize, *, text=None, ticket=None,
            request_id=None, history_confirmed=False):
        with desktop_transaction(timeout=5):
            authorize()
            owner = _session(session)
            if action == "preview_draft":
                text=ChatSteps.valid_text(text)
                focus = self.current.focus(authorize)
                if self.current.verified_open_focus() != focus:
                    raise NamedChatError("self_review_target")
                service = ReviewedSelfCaret(self.current, self.current.service.ledger,
                                            target="current", room=focus.title, text=text)
                result = service.preview(session, "draft", authorize)
                self.active = (owner, self.clock() + 300, service)
                return result
            active = self.active
            if active is None or active[0] != owner or active[1] <= self.clock():
                raise NamedChatError("self_review_ticket")
            service = active[2]
            if action == "draft":
                return service.draft(session, ticket, authorize, confirmed=True,
                                     identity_confirmed=True)
            if action == "preview_send":
                return service.preview(session, "send", authorize)
            if action == "send":
                return service.send(session, ticket, request_id, authorize, confirmed=True,
                                    identity_confirmed=True, history_confirmed=history_confirmed)
            raise NamedChatError("invalid_chat_request", 422)
