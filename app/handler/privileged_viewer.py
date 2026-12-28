"""Short-lived, browser-only capability bound to a live registered app session.

The normal app session cannot be used as Developer or Screen authorization.
The Screen credential is separate and is never returned in a JSON body.
"""
from __future__ import annotations

import hashlib
import re
import secrets
import time
from dataclasses import dataclass
from threading import Lock

from fastapi import HTTPException

from app.handler.app_device_auth import device_registry
from app.handler.app_viewer_session import AppViewer, app_viewers

DEVICE_COOKIE = "__Host-kakao_app_device"
SCREEN_COOKIE = "__Host-kakao_screen_session"
APP_ORIGIN = "https://app.bluewaikiki.top"
SCREEN_ORIGIN = "https://api.bluewaikiki.top"
TTL_SECONDS = 900
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}", re.ASCII)


def invalid():
    return HTTPException(status_code=401, detail={"code": "privileged_viewer_session_expired"})


def _hash(kind, value):
    return hashlib.sha256((kind+"\0"+value).encode("ascii")).hexdigest()


@dataclass(frozen=True)
class PrivilegedViewer:
    parent: AppViewer
    developer_digest: str
    screen_digest: str
    expires: int


class PrivilegedViewers:
    def __init__(self, registry=None, viewers=None):
        self.registry = device_registry if registry is None else registry
        self.viewers = app_viewers if viewers is None else viewers
        self._records = {}
        self._lock = Lock()

    def create(self, parent):
        if not isinstance(parent, AppViewer) or not parent.browser:
            raise HTTPException(status_code=403, detail={"code":"privileged_browser_required"})
        with self._lock:
            self.viewers.check(parent,parent.app_authorization)
            now = int(time.time())
            expiry = min(now+TTL_SECONDS,parent.expires,parent.principal.expiry)
            if expiry <= now:
                raise invalid()
            developer,screen = secrets.token_urlsafe(32),secrets.token_urlsafe(32)
            record = PrivilegedViewer(parent,_hash("developer",developer),_hash("screen",screen),expiry)
            self._records = {owner:value for owner,value in self._records.items() if value.expires>now}
            self._records[parent.principal.subject] = record
            return {"session_token":developer,"expires_at":expiry}, screen

    @staticmethod
    def _token(header):
        if not isinstance(header,str) or not header.startswith("Bearer ") or not _TOKEN.fullmatch(header[7:]):
            raise invalid()
        return header[7:]

    def _validate(self, record):
        # Must hold _lock; replacement, revocation, parent logout, expiry
        # and any loss of the durable app binding all fail closed.
        if (record is None or self._records.get(record.parent.principal.subject)!=record
                or record.expires <= time.time() or not record.parent.browser):
            raise invalid()
        self.viewers.check(record.parent,record.parent.app_authorization)
        return record

    def developer(self, principal, authorization):
        digest=_hash("developer",self._token(authorization))
        with self._lock:
            record=self._records.get(principal.subject)
            if (record is None or record.parent.principal!=principal
                    or not secrets.compare_digest(record.developer_digest,digest)):
                raise invalid()
            return self._validate(record)

    def check_developer(self, record, authorization):
        digest=_hash("developer",self._token(authorization))
        with self._lock:
            if not secrets.compare_digest(record.developer_digest,digest):
                raise invalid()
            return self._validate(record)

    def screen(self, device_cookie, screen_cookie):
        if not isinstance(screen_cookie,str) or not _TOKEN.fullmatch(screen_cookie):
            raise invalid()
        principal=self.registry.authorize("Bearer "+device_cookie if isinstance(device_cookie,str) else None)
        digest=_hash("screen",screen_cookie)
        with self._lock:
            record=self._records.get(principal.subject)
            if (record is None or record.parent.principal!=principal
                    or not secrets.compare_digest(record.screen_digest,digest)):
                raise invalid()
            return self._validate(record)

    def check_screen(self, record):
        with self._lock:
            return self._validate(record)

    def has_live(self):
        """Any valid manual/screen grant can control this shared desktop."""
        with self._lock:
            for record in tuple(self._records.values()):
                try:
                    self._validate(record)
                except HTTPException as exc:
                    if exc.status_code!=401:
                        raise
                    continue
                return True
            return False

    def logout(self, record, authorization):
        digest=_hash("developer",self._token(authorization))
        with self._lock:
            if not secrets.compare_digest(record.developer_digest,digest):
                raise invalid()
            self._validate(record)
            self._records.pop(record.parent.principal.subject,None)


privileged_viewers = PrivilegedViewers()
