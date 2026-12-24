"""Bounded in-memory jobs for explicitly permitted tab/open actions.

No persisted queue, replay or arbitrary callable exposed to clients. A running
job remains the active job even after its deadline until the worker unwinds.
The caller's existing desktop transaction and per-dispatch authorization
continue to apply inside the worker.
"""
from dataclasses import dataclass
import hashlib
import hmac
import json
import secrets
from threading import Lock, Thread
import time

from fastapi import HTTPException, Response
from fastapi.responses import JSONResponse

from app.runtime.ocr_policy import automated_uia_only, OcrDisabled
from app.uia import tab_retry

NO_STORE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


def _response(code, status):
    return JSONResponse({"detail": {"code": code}}, status_code=status, headers=NO_STORE)


def _session(authorization):
    return hashlib.sha256(authorization.encode()).digest()


@dataclass
class _Job:
    owner: bytes
    deadline: float
    expires: float
    result: Response | None = None


class TabJobs:
    def __init__(self, clock=time.monotonic, *, runtime=120, retention=300, capacity=8):
        self.clock = clock
        self.runtime = runtime
        self.retention = retention
        self.capacity = capacity
        self.lock = Lock()
        self.jobs = {}
        self.active = None

    def _prune(self, now):
        for key, job in list(self.jobs.items()):
            if key != self.active and job.expires <= now:
                del self.jobs[key]

    @staticmethod
    def _pending(key):
        return JSONResponse({"job_state": "running", "job_id": key}, status_code=202, headers=NO_STORE)

    def start(self, authorization, operation):
        """Caller has authenticated and whitelisted the typed route beforehand."""
        owner = _session(authorization)
        with self.lock:
            now = self.clock()
            self._prune(now)
            if self.active is not None:
                return _response("tab_job_busy", 409)
            if len(self.jobs) >= self.capacity:
                return _response("tab_job_capacity", 429)
            key = secrets.token_urlsafe(24)
            job = _Job(owner, now + self.runtime, now + self.runtime + self.retention)
            self.jobs[key] = job
            self.active = key

        def guard():
            if self.clock() >= job.deadline:
                raise HTTPException(status_code=409, detail={"code": "tab_job_deadline"})

        def run():
            result = _response("tab_job_result_unavailable", 409)
            receipt=[0]
            try:
                guard()
                with automated_uia_only(), tab_retry.operation_policy(retry=True,receipt=receipt):
                    result = operation(guard)
                if not isinstance(result, Response):
                    result = JSONResponse(result, headers=NO_STORE)
                # Every whitelisted handler returns a bounded JSON response.
                if len(result.body) > 12 * 1024 * 1024 or result.background is not None:
                    result = _response("tab_job_result_unavailable", 409)
            except OcrDisabled as exc:
                result = _response(exc.code, 409)
            except HTTPException as exc:
                result = JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=NO_STORE)
            except Exception:
                # Ambiguous outcome: never repeat a worker operation. Do not
                # expose exception text, arguments, credentials or image data.
                result = _response("tab_job_result_unavailable", 409)
            finally:
                # Record attempted public tab dispatches even if a later
                # stage or authorization fails. Never log response content.
                if receipt[0]:
                    try:
                        payload=json.loads(result.body)
                        if isinstance(payload,dict):
                            details=payload.get("detail")
                            recipient=details if isinstance(details,dict) else payload
                            recipient["tab_attempt_count"]=receipt[0]
                            result=JSONResponse(payload,status_code=result.status_code,headers=NO_STORE)
                    except (TypeError,ValueError,AttributeError):
                        result=_response("tab_job_result_unavailable",409)
                with self.lock:
                    job.result = result
                    job.expires = self.clock() + self.retention
                    self.active = None

        try:
            Thread(target=run, name="kakao-tab-job", daemon=True).start()
        except (RuntimeError, OSError):
            with self.lock:
                self.jobs.pop(key, None)
                self.active = None
            return _response("tab_job_unavailable", 503)
        return self._pending(key)

    def poll(self, key, authorization):
        with self.lock:
            self._prune(self.clock())
            job = self.jobs.get(key)
            if job is None or not hmac.compare_digest(job.owner, _session(authorization)):
                return _response("tab_job_not_found", 404)
            if job.result is None:
                return self._pending(key)
            # Polls are read-only and can return the identical completed
            # response (including its original HTTP status).
            return job.result
