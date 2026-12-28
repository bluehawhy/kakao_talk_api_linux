"""Purpose-limited sessions issued only to registered/revocable Kakao app devices."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import secrets
from threading import Lock
import time

from fastapi import HTTPException

from app.handler.app_device_auth import DevicePrincipal, device_registry

@dataclass(frozen=True)
class AppViewer:
    principal: DevicePrincipal
    app_authorization: str
    expires: int
    browser: bool = False

    @property
    def owner(self):
        return hashlib.sha256((self.principal.subject+"\0"+self.app_authorization).encode()).hexdigest()


def invalid():
    return HTTPException(status_code=401,detail={"code":"app_viewer_session_expired"})


class AppViewerSessions:
    def __init__(self,registry=device_registry):
        self.registry=registry
        self._sessions={}
        self._lock=Lock()

    def create(self, principal, *, browser=False):
        # Administrator-authorized device enrollment is the independent
        # app access grant. It never issues or exposes a generic VNC session.
        token=secrets.token_urlsafe(32)
        record=AppViewer(principal,"Bearer "+token,min(int(time.time())+3600,principal.expiry),browser=browser is True)
        with self._lock:
            self.registry.bind_viewer(principal,record.app_authorization,record.expires)
            now=int(time.time())
            self._sessions={key:value for key,value in self._sessions.items()
                            if value.expires>now and value.principal.subject!=principal.subject}
            self._sessions[record.owner]=record
        return {"session_token":token,"expires_at":record.expires}

    def get(self,principal,app_authorization):
        if not isinstance(app_authorization,str) or len(app_authorization)!=50 or not app_authorization.startswith("Bearer "):
            raise invalid()
        key=hashlib.sha256((principal.subject+"\0"+app_authorization).encode()).hexdigest()
        with self._lock:
            record=self._sessions.get(key)
            if record is None or record.principal!=principal or record.expires<=time.time():
                raise invalid()
            self.registry.validate_viewer(principal,app_authorization)
            return record

    def check(self,record,viewer_authorization):
        if viewer_authorization!=record.app_authorization or self.get(record.principal,record.app_authorization)!=record:
            raise invalid()

    def logout(self,record):
        with self._lock:
            self.registry.unbind_viewer(record.principal,record.app_authorization)
            self._sessions.pop(record.owner,None)

    def forget(self,principal):
        # Browser forget also invalidates a forgotten parent session; a
        # WebSocket whose cookies were sent before browser logout must stop.
        with self._lock:
            records=[record for record in self._sessions.values()
                     if record.principal==principal]
            for record in records:
                self.registry.unbind_viewer(principal,record.app_authorization)
                self._sessions.pop(record.owner,None)


app_viewers=AppViewerSessions()
