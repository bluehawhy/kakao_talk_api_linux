"""Paired, in-memory read access. Never grants viewer or Kakao control."""
import hashlib
import hmac
import secrets
import threading
import time


class ScreenGrant:
    REQUEST_SECONDS = 300
    OTP_SECONDS = 180
    ACCESS_SECONDS = 7200

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.pending = None
        self.active = None

    @staticmethod
    def digest(value):
        return hashlib.sha256(value.encode()).digest()

    def begin(self):
        with self.lock:
            now = self.clock()
            if self.pending and self.pending['deadline'] > now:
                raise ValueError('screen_request_pending')
            ident = secrets.token_hex(4)
            proof = secrets.token_urlsafe(32)
            self.pending = dict(id=ident, proof=self.digest(proof), deadline=now+self.REQUEST_SECONDS,
                                code=None, code_deadline=0, tries=0)
            return dict(request_id=ident, proof=proof, expires_in=self.REQUEST_SECONDS)

    def approve(self, ident):
        with self.lock:
            now = self.clock()
            p = self.pending
            if not p or p['deadline'] <= now or p['id'] != ident or p['code'] is not None:
                raise ValueError('screen_request_unavailable')
            code = secrets.token_hex(5)
            p['code'] = self.digest(code)
            p['code_deadline'] = min(p['deadline'], now+self.OTP_SECONDS)
            return dict(otp=code, expires_in=int(p['code_deadline']-now))

    def redeem(self, ident, proof, code):
        with self.lock:
            now = self.clock()
            p = self.pending
            if (not p or p['id'] != ident or p['code_deadline'] <= now
                    or not hmac.compare_digest(p['proof'], self.digest(proof))):
                raise ValueError('screen_otp_invalid')
            if not hmac.compare_digest(p['code'], self.digest(code)):
                p['tries'] += 1
                if p['tries'] >= 3:
                    self.pending = None
                raise ValueError('screen_otp_invalid')
            self.pending = None
            token = secrets.token_urlsafe(32)
            self.active = (self.digest(token), now+self.ACCESS_SECONDS)
            return dict(token=token, expires_in=self.ACCESS_SECONDS)

    def remaining(self, token):
        with self.lock:
            if not self.active or not hmac.compare_digest(self.active[0], self.digest(token)):
                return 0
            return max(0, int(self.active[1]-self.clock()))

    def revoke(self):
        with self.lock:
            self.pending = self.active = None
