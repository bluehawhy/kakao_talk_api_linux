"""Device-specific Windows build grants and persistent idempotent jobs.

Only the server terminal can grant build access. All authenticated operations
check the live enrollment and build grant in the same SQLite transaction.
There is no shell command, credential, or remote error storage.
"""
from __future__ import annotations

import re
import time

from app.handler.app_device_auth import device_registry, _failure
from app.handler.desktop_build_contract import validate_basename, validate_request_id

ACTIVE = frozenset({"reserved", "dispatch_unknown", "queued", "in_progress"})
TERMINAL = frozenset({"succeeded", "failed", "cancelled", "timed_out"})
MAX_ACTIVE_SECONDS = 45 * 60
RATE_SECONDS = 24 * 3600
DEVICE_MAX_PER_DAY = 4
GLOBAL_MAX_PER_DAY = 8
DEFAULT_GRANT_HOURS = 24
MAX_GRANT_HOURS = 30 * 24
_SHA = re.compile(r"[a-f0-9]{40}", re.ASCII)
_DEVICE_ID = re.compile(r"[a-f0-9]{32}", re.ASCII)
_REASONS = frozenset({
    "dispatch_unknown", "dispatch_failed", "workflow_failed", "workflow_cancelled",
    "workflow_timed_out", "run_unverified", "artifact_unverified",
    "run_not_found", "artifact_missing", "artifact_expired", "source_mismatch",
    "timed_out_unconfirmed", "remote_unavailable", "remote_rejected",
    "workflow_unavailable", "workflow_incomplete", "workflow_mismatch",
    "workflow_start_unconfirmed", "remote_timeout", "build_failed",
    "build_cancelled", "build_timed_out", "build_unconfirmed",
    "dispatch_rejected", "dispatch_transport_unknown", "dispatch_accepted_waiting_run", "github_run_mismatch",
    "github_run_ambiguous", "github_run_failed", "github_run_cancelled",
    "github_run_timed_out", "github_artifact_missing", "github_artifact_ambiguous",
})
_ALLOWED = {
    "reserved": {"dispatch_unknown", "queued", "in_progress", "failed", "cancelled", "timed_out"},
    "dispatch_unknown": {"dispatch_unknown", "queued", "in_progress", "succeeded", "failed", "cancelled", "timed_out"},
    "queued": {"queued", "in_progress", "succeeded", "failed", "cancelled", "timed_out"},
    "in_progress": {"in_progress", "succeeded", "failed", "cancelled", "timed_out"},
}


def _valid_request_id(value):
    try:
        return validate_request_id(value) == value
    except ValueError:
        return False


def _valid_basename(value):
    try:
        return validate_basename(value) == value
    except ValueError:
        return False


def _valid_remote_id(value):
    return value is None or (type(value) is int and 1 <= value <= 2**63-1)


class WindowsBuildStore:
    def __init__(self, registry=None, clock=None):
        self.registry = device_registry if registry is None else registry
        self.clock = time.time if clock is None else clock

    def _now(self):
        return int(self.clock())

    @staticmethod
    def _schema(conn):
        conn.execute("""CREATE TABLE IF NOT EXISTS windows_build_grants (
            device_id TEXT PRIMARY KEY, created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS windows_build_jobs (
            request_id TEXT PRIMARY KEY, device_id TEXT NOT NULL, basename TEXT NOT NULL,
            commit_sha TEXT NOT NULL, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('reserved','dispatch_unknown','queued','in_progress',
            'succeeded','failed','cancelled','timed_out')),
            run_id INTEGER, artifact_id INTEGER, reason TEXT
        )""")
        conn.execute("CREATE INDEX IF NOT EXISTS windows_build_jobs_time ON windows_build_jobs(created_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS windows_build_jobs_owner ON windows_build_jobs(device_id,created_at)")

    def _maintain(self, conn, now):
        self._schema(conn)
        conn.execute("DELETE FROM windows_build_grants WHERE expires_at<=? OR device_id NOT IN (SELECT id FROM devices WHERE expires>?)",
                     (now, now))
        # Reservation consumes the ID. An uncertain or abandoned job is never
        # removed, re-reserved or presented as a confirmed remote failure.
        conn.execute("""UPDATE windows_build_jobs SET state='timed_out',updated_at=?,reason='timed_out_unconfirmed'
                       WHERE state IN ('reserved','dispatch_unknown','queued','in_progress')
                       AND created_at<=?""", (now, now - MAX_ACTIVE_SECONDS))

    def _assert_grant(self, conn, principal, now):
        self.registry._assert_principal(conn, principal, now)
        if not conn.execute("SELECT 1 FROM windows_build_grants WHERE device_id=? AND expires_at>?",
                            (principal.subject, now)).fetchone():
            raise _failure(403, "windows_build_grant_required")

    def authorize(self, principal):
        now = self._now()
        with self.registry._database() as conn:
            self._maintain(conn, now)
            self._assert_grant(conn, principal, now)

    def grant(self, device_id, hours=DEFAULT_GRANT_HOURS):
        if (not isinstance(device_id, str) or not _DEVICE_ID.fullmatch(device_id)
                or type(hours) is not int or not 1 <= hours <= MAX_GRANT_HOURS):
            raise _failure(400, "windows_build_grant_invalid")
        now = self._now()
        with self.registry._database() as conn:
            self._maintain(conn, now)
            device = conn.execute("SELECT expires FROM devices WHERE id=? AND expires>?",
                                  (device_id, now)).fetchone()
            if not device:
                raise _failure(404, "windows_build_device_not_found")
            expiry = min(device["expires"], now + hours*3600)
            conn.execute("""INSERT INTO windows_build_grants VALUES(?,?,?)
                          ON CONFLICT(device_id) DO UPDATE SET created_at=excluded.created_at,expires_at=excluded.expires_at""",
                         (device_id, now, expiry))
            return {"device_id": device_id, "created_at": now, "expires_at": expiry}

    def revoke(self, device_id):
        if not isinstance(device_id, str) or not _DEVICE_ID.fullmatch(device_id):
            raise _failure(400, "windows_build_grant_invalid")
        now = self._now()
        with self.registry._database() as conn:
            self._maintain(conn, now)
            if conn.execute("DELETE FROM windows_build_grants WHERE device_id=?", (device_id,)).rowcount != 1:
                raise _failure(404, "windows_build_grant_not_found")

    def list_grants(self, device_id=None):
        if device_id is not None and (not isinstance(device_id, str) or not _DEVICE_ID.fullmatch(device_id)):
            raise _failure(400, "windows_build_grant_invalid")
        now = self._now()
        with self.registry._database() as conn:
            self._maintain(conn, now)
            return [dict(row) for row in conn.execute(
                """SELECT g.device_id,d.label,g.created_at,g.expires_at
                   FROM windows_build_grants g JOIN devices d ON g.device_id=d.id
                   WHERE (? IS NULL OR g.device_id=?) ORDER BY g.created_at,g.device_id""",
                (device_id,device_id))]

    @staticmethod
    def _job(conn, principal, request_id):
        if not _valid_request_id(request_id):
            raise _failure(400, "windows_build_request_invalid")
        row = conn.execute("SELECT * FROM windows_build_jobs WHERE request_id=? AND device_id=?",
                           (request_id, principal.subject)).fetchone()
        if row is None:
            raise _failure(404, "windows_build_job_not_found")
        return dict(row)

    def reserve(self, principal, request_id, basename, commit_sha):
        if (not _valid_request_id(request_id) or not _valid_basename(basename)
                or not isinstance(commit_sha,str) or not _SHA.fullmatch(commit_sha)):
            raise _failure(400, "windows_build_request_invalid")
        now = self._now()
        with self.registry._database() as conn:
            self._maintain(conn, now)
            self._assert_grant(conn, principal, now)
            existing = conn.execute("SELECT * FROM windows_build_jobs WHERE request_id=?", (request_id,)).fetchone()
            if existing is not None:
                if (existing["device_id"] != principal.subject or existing["basename"] != basename
                        or existing["commit_sha"] != commit_sha):
                    raise _failure(409, "windows_build_request_conflict")
                return dict(existing), False
            active = conn.execute("""SELECT 1 FROM windows_build_jobs
                WHERE state IN ('reserved','dispatch_unknown','queued','in_progress') LIMIT 1""").fetchone()
            if active:
                raise _failure(409, "windows_build_busy")
            since = now - RATE_SECONDS
            global_count = conn.execute("SELECT COUNT(*) FROM windows_build_jobs WHERE created_at>?", (since,)).fetchone()[0]
            device_count = conn.execute("SELECT COUNT(*) FROM windows_build_jobs WHERE device_id=? AND created_at>?",
                                        (principal.subject,since)).fetchone()[0]
            if global_count >= GLOBAL_MAX_PER_DAY or device_count >= DEVICE_MAX_PER_DAY:
                raise _failure(429, "windows_build_rate_limited")
            conn.execute("""INSERT INTO windows_build_jobs VALUES(?,?,?,?,?,?,'reserved',NULL,NULL,NULL)""",
                         (request_id,principal.subject,basename,commit_sha,now,now))
            return self._job(conn, principal, request_id), True

    def get(self, principal, request_id):
        now = self._now()
        with self.registry._database() as conn:
            self._maintain(conn, now)
            self._assert_grant(conn, principal, now)
            return self._job(conn, principal, request_id)

    def transition(self, principal, request_id, expected_states, **fields):
        if isinstance(expected_states,str):
            expected_states = (expected_states,)
        if (not isinstance(expected_states,(list,tuple,set,frozenset)) or not expected_states
                or any(not isinstance(s,str) or s not in ACTIVE for s in expected_states)
                or set(fields)-{"state","run_id","artifact_id","reason"} or "state" not in fields):
            raise _failure(400,"windows_build_transition_invalid")
        target=fields["state"]
        if (not isinstance(target,str) or target not in ACTIVE|TERMINAL
                or not _valid_remote_id(fields.get("run_id"))
                or not _valid_remote_id(fields.get("artifact_id"))
                or (fields.get("reason") is not None and
                    (not isinstance(fields["reason"],str) or fields["reason"] not in _REASONS))):
            raise _failure(400,"windows_build_transition_invalid")
        now=self._now()
        with self.registry._database() as conn:
            self._maintain(conn,now)
            self._assert_grant(conn,principal,now)
            current=self._job(conn,principal,request_id)
            if current["state"] not in expected_states or target not in _ALLOWED[current["state"]]:
                raise _failure(409,"windows_build_state_conflict")
            run=fields.get("run_id",current["run_id"])
            artifact=fields.get("artifact_id",current["artifact_id"])
            if ((current["run_id"] is not None and run!=current["run_id"])
                    or (current["artifact_id"] is not None and artifact!=current["artifact_id"])):
                raise _failure(409,"windows_build_state_conflict")
            if ((target in {"queued","in_progress","succeeded"} and run is None)
                    or (target=="succeeded" and artifact is None)
                    or (artifact is not None and target!="succeeded")
                    or (target in {"reserved","dispatch_unknown"} and run is not None)):
                raise _failure(400,"windows_build_transition_invalid")
            reason=fields.get("reason")
            conn.execute("""UPDATE windows_build_jobs SET state=?,run_id=?,artifact_id=?,reason=?,updated_at=?
                         WHERE request_id=? AND device_id=? AND state=?""",
                         (target,run,artifact,reason,now,request_id,principal.subject,current["state"]))
            return self._job(conn,principal,request_id)


windows_build_store=WindowsBuildStore()


def main(argv=None):
    """Admin grant changes are only exposed as server process CLI, not HTTP."""
    import argparse
    import json
    import sys
    from fastapi import HTTPException
    class Parser(argparse.ArgumentParser):
        def error(self,_message):
            self.exit(2,"windows_build_cli_invalid_arguments\n")
    parser=Parser(description="Manage Windows build permission for enrolled Kakao app devices.")
    sub=parser.add_subparsers(dest="action",required=True)
    grant=sub.add_parser("grant")
    grant.add_argument("--device-id",required=True)
    grant.add_argument("--hours",type=int,default=DEFAULT_GRANT_HOURS)
    revoke=sub.add_parser("revoke")
    revoke.add_argument("--device-id",required=True)
    listing=sub.add_parser("list")
    listing.add_argument("--device-id")
    args=parser.parse_args(argv)
    try:
        if args.action=="grant":
            result=windows_build_store.grant(args.device_id,args.hours)
        elif args.action=="revoke":
            windows_build_store.revoke(args.device_id)
            result={"revoked":True}
        else:
            result=windows_build_store.list_grants(args.device_id)
    except HTTPException as exc:
        code=exc.detail.get("code") if isinstance(exc.detail,dict) else None
        print(code if isinstance(code,str) and code.startswith(("windows_build_","app_device_"))
              else "windows_build_cli_failed",file=sys.stderr)
        return 1
    print(json.dumps(result,ensure_ascii=False,separators=(",",":")))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
