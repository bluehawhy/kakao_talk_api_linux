"""Terminal-only scoped grant for the isolated localhost development stack.

This module adds no HTTP route and does not weaken device authorization.
The host launcher must verify Docker isolation before invoking the CLI.
"""
from __future__ import annotations

import argparse
import hmac
import json
import os
import secrets
import sys
import time

from fastapi import HTTPException

from app.handler.app_device_auth import MAX_DEVICES, _ID, _TOKEN, _digest, device_registry

LOCAL_INSTANCE = "isolated-v1"
LOCAL_LABEL = "LOCAL"
LOCAL_TTL = 3600


class LocalGrantDenied(Exception):
    """An expected denial containing a fixed, non-sensitive code only."""


def _require_local(secret: str) -> None:
    configured = os.environ.get("KAKAO_LOCAL_BRIDGE_TOKEN", "")
    if (os.environ.get("KAKAO_LOCAL_INSTANCE") != LOCAL_INSTANCE
            or not isinstance(secret, str)
            or _TOKEN.fullmatch(configured) is None
            or _TOKEN.fullmatch(secret) is None
            or not hmac.compare_digest(configured, secret)):
        raise LocalGrantDenied("local_grant_denied")


def _local_table(conn):
    # Separate grant provenance from the user-chosen display label. A normal
    # enrollment may legitimately choose the label LOCAL; it is not ours.
    conn.execute("""CREATE TABLE IF NOT EXISTS local_issued_grants(
        device_id TEXT PRIMARY KEY, digest TEXT NOT NULL)""")
    conn.execute("""DELETE FROM local_issued_grants WHERE NOT EXISTS (
        SELECT 1 FROM devices WHERE devices.id=local_issued_grants.device_id
          AND devices.digest=local_issued_grants.digest)""")
    # Keep a non-secret identity for this isolated local installation. Each
    # launch rotates credentials while existing request UUID namespaces stay
    # queryable; a previous ambiguous dispatch is never cleared on relaunch.
    conn.execute("""CREATE TABLE IF NOT EXISTS local_grant_identity(
        slot INTEGER PRIMARY KEY CHECK(slot=1), device_id TEXT NOT NULL UNIQUE)""")


def issue(secret: str, *, registry=None) -> dict:
    _require_local(secret)
    registry = device_registry if registry is None else registry
    now = int(time.time())
    token = secrets.token_urlsafe(32)
    digest = _digest("token", token)
    with registry._database() as conn:
        registry._prune(conn, now)
        _local_table(conn)
        identity=conn.execute("SELECT device_id FROM local_grant_identity WHERE slot=1").fetchone()
        if identity is None:
            device_id=secrets.token_hex(16)
            conn.execute("INSERT INTO local_grant_identity VALUES(1,?)",(device_id,))
        else:
            device_id=identity["device_id"]
            if not isinstance(device_id,str) or not _ID.fullmatch(device_id):
                raise LocalGrantDenied("local_grant_identity_invalid")
        previous=conn.execute("SELECT digest,label FROM devices WHERE id=?",(device_id,)).fetchone()
        if previous is not None:
            marker=conn.execute("SELECT digest FROM local_issued_grants WHERE device_id=?",(device_id,)).fetchone()
            if (previous["label"]!=LOCAL_LABEL or marker is None
                    or not hmac.compare_digest(previous["digest"],marker["digest"])):
                raise LocalGrantDenied("local_grant_identity_conflict")
            # Rotation invalidates prior device credential and app binding.
            conn.execute("DELETE FROM viewer_bindings WHERE device_id=?",(device_id,))
            conn.execute("UPDATE devices SET digest=?,created=?,expires=? WHERE id=?",
                         (digest,now,now+LOCAL_TTL,device_id))
        else:
            if conn.execute("SELECT COUNT(*) FROM devices").fetchone()[0]>=MAX_DEVICES:
                raise LocalGrantDenied("local_grant_limit")
            conn.execute("INSERT INTO devices VALUES(?,?,?,?,?)",
                         (device_id,digest,LOCAL_LABEL,now,now+LOCAL_TTL))
        conn.execute("INSERT OR REPLACE INTO local_issued_grants VALUES(?,?)",(device_id,digest))
    return {"device_token":token,"device_id":device_id,"expires_at":now+LOCAL_TTL}


def revoke(secret: str, device_id: str, token: str, *, registry=None) -> dict:
    _require_local(secret)
    if not isinstance(device_id,str) or _ID.fullmatch(device_id) is None:
        raise LocalGrantDenied("local_grant_invalid_id")
    if not isinstance(token,str) or _TOKEN.fullmatch(token) is None:
        raise LocalGrantDenied("local_grant_denied")
    expected=_digest("token",token)
    registry=device_registry if registry is None else registry
    now=int(time.time())
    with registry._database() as conn:
        registry._prune(conn,now)
        _local_table(conn)
        # A stale launcher must not revoke a new token for the same identity.
        if conn.execute("""DELETE FROM devices WHERE id=? AND label=? AND expires>? AND digest=?
            AND EXISTS (SELECT 1 FROM local_issued_grants
                WHERE device_id=devices.id AND digest=devices.digest)""",
                        (device_id,LOCAL_LABEL,now,expected)).rowcount!=1:
            raise LocalGrantDenied("local_grant_not_found")
        conn.execute("DELETE FROM local_issued_grants WHERE device_id=?",(device_id,))
        conn.execute("DELETE FROM viewer_bindings WHERE device_id=?",(device_id,))
    return {"revoked":True}


def main(argv=None) -> int:
    class SafeParser(argparse.ArgumentParser):
        def error(self, _message):
            self.exit(2, "local_grant_invalid_arguments\n")

    parser = SafeParser(description="Isolated localhost grant CLI (no HTTP route).")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("issue")
    revoke_parser = commands.add_parser("revoke")
    revoke_parser.add_argument("--device-id", required=True)
    args = parser.parse_args(argv)
    try:
        if sys.stdin.isatty() or sys.stdout.isatty():
            raise LocalGrantDenied("local_grant_pipes_required")
        # Bounded pipe input; issue needs bridge only; revoke additionally
        # proves the precise current grant without putting it into argv.
        raw=sys.stdin.read(89)
        parts=raw.removesuffix("\n").split("\n")
        if args.action=="issue" and len(parts)==1:
            result=issue(parts[0])
        elif args.action=="revoke" and len(parts)==2:
            result=revoke(parts[0],args.device_id,parts[1])
        else:
            raise LocalGrantDenied("local_grant_denied")
    except LocalGrantDenied as exc:
        print(exc, file=sys.stderr)
        return 1
    except (HTTPException, OSError, ValueError, UnicodeError):
        print("local_grant_unavailable", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
