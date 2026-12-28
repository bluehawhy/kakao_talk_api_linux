"""Independent, revocable Kakao desktop enrollment; no viewer/admin fallback."""
from __future__ import annotations

import hashlib
import os
import re
import secrets
import sqlite3
import stat
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException

CODE_TTL = 300
TOKEN_TTL = 30 * 24 * 3600
RATE_WINDOW = 300
GLOBAL_ATTEMPTS = 60
PEER_ATTEMPTS = 12
MAX_PENDING_CODES = 16
MAX_DEVICES = 128
MAX_FAVORITES = 20
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_CODE = re.compile(r"[A-HJ-NP-Z2-9]{16}", re.ASCII)
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}", re.ASCII)
_ID = re.compile(r"[a-f0-9]{32}", re.ASCII)
_FAVORITE_ID = re.compile(r"[A-Za-z0-9_-]{32}", re.ASCII)
_FAVORITE_KINDS = frozenset({"unknown", "one_to_one", "group", "self"})


@dataclass(frozen=True)
class DevicePrincipal:
    subject: str
    grant_id: str
    expiry: int
    token_digest: str


def _failure(status, code):
    return HTTPException(status_code=status, detail={"code": code})


def _digest(kind, value):
    return hashlib.sha256((kind + "\x00" + value).encode("utf-8")).hexdigest()


class DeviceRegistry:
    def __init__(self, directory=None):
        self.directory = Path(directory if directory is not None else
                              os.environ.get("KAKAO_APP_DEVICES_DIR", "/data/wine/kakao-app-devices"))
        self.path = self.directory / "registry.sqlite3"

    @contextmanager
    def _database(self):
        try:
            self.directory.mkdir(mode=0o700, parents=False, exist_ok=True)
            info = self.directory.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.geteuid():
                raise OSError("insecure device registry directory")
            fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            try:
                info = os.fstat(fd)
                if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077
                        or info.st_uid != os.geteuid() or info.st_nlink != 1):
                    raise OSError("insecure device registry file")
            finally:
                os.close(fd)
            conn = sqlite3.connect(self.path, timeout=5.0, isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA secure_delete=ON")
            try:
                conn.executescript("""
                    CREATE TABLE IF NOT EXISTS codes(
                        digest TEXT PRIMARY KEY, label TEXT NOT NULL, expires INTEGER NOT NULL);
                    CREATE TABLE IF NOT EXISTS devices(
                        id TEXT PRIMARY KEY, digest TEXT UNIQUE NOT NULL,
                        label TEXT NOT NULL, created INTEGER NOT NULL, expires INTEGER NOT NULL);
                    CREATE TABLE IF NOT EXISTS viewer_bindings(
                        digest TEXT PRIMARY KEY, device_id TEXT NOT NULL UNIQUE, expires INTEGER NOT NULL);
                    CREATE TABLE IF NOT EXISTS favorites(
                        id TEXT PRIMARY KEY, device_id TEXT NOT NULL, name TEXT NOT NULL,
                        kind TEXT NOT NULL CHECK(kind IN ('unknown','one_to_one','group','self')),
                        created_at INTEGER NOT NULL);
                    CREATE INDEX IF NOT EXISTS favorites_device ON favorites(device_id);
                    CREATE TABLE IF NOT EXISTS shared_favorites(
                        id TEXT PRIMARY KEY, name TEXT NOT NULL,
                        kind TEXT NOT NULL CHECK(kind IN ('unknown','one_to_one','group','self')),
                        created_at INTEGER NOT NULL);
                    CREATE TABLE IF NOT EXISTS favorite_import_receipts(
                        source TEXT PRIMARY KEY, shared_id TEXT NOT NULL);
                    CREATE TABLE IF NOT EXISTS favorite_migrations(
                        migration TEXT PRIMARY KEY);
                    CREATE TABLE IF NOT EXISTS attempts(
                        peer TEXT NOT NULL, attempted INTEGER NOT NULL);
                    CREATE INDEX IF NOT EXISTS attempts_time ON attempts(attempted);
                """)
                conn.execute("BEGIN IMMEDIATE")
                try:
                    yield conn
                except BaseException:
                    conn.rollback()
                    raise
                else:
                    conn.commit()
            finally:
                conn.close()
        except (OSError, sqlite3.Error, ValueError):
            raise _failure(503, "app_device_registry_unavailable") from None

    @staticmethod
    def _favorite_source(device_id, source_id):
        return _digest("shared-favorite-import-v1", device_id+"\x00"+source_id)

    @staticmethod
    def _insert_shared_favorite(conn, name, kind, created_at):
        favorite_id=secrets.token_urlsafe(24)
        conn.execute("INSERT INTO shared_favorites VALUES(?,?,?,?)",
                     (favorite_id,name,kind,created_at))
        return {"id":favorite_id,"name":name,"kind":kind,"created_at":created_at}

    @classmethod
    def _migrate_shared_favorites(cls, conn):
        # A single transaction preserves every legacy record, even if the
        # previous per-device limits created more than the shared limit.
        # The import receipts outlive deletion: old browser snapshots cannot
        # resurrect a shared item. IDs in local storage aren't command targets.
        if conn.execute("SELECT 1 FROM favorite_migrations WHERE migration='device-to-shared-v1'").fetchone():
            return
        rows=conn.execute("SELECT id,device_id,name,kind,created_at FROM favorites ORDER BY created_at,id").fetchall()
        for row in rows:
            key=cls._favorite_source(row["device_id"],row["id"])
            item=cls._insert_shared_favorite(conn,row["name"],row["kind"],row["created_at"])
            conn.execute("INSERT INTO favorite_import_receipts VALUES(?,?)",(key,item["id"]))
        # Leave legacy rows untouched for rollback/backup verification.
        # No new-version action reads them except this one migration;
        # its durable marker and receipt tombstones prevent reimport.
        conn.execute("INSERT INTO favorite_migrations VALUES('device-to-shared-v1')")

    @classmethod
    def _prune(cls, conn, now):
        cls._migrate_shared_favorites(conn)
        conn.execute("DELETE FROM codes WHERE expires <= ?", (now,))
        conn.execute("DELETE FROM devices WHERE expires <= ?", (now,))
        conn.execute("DELETE FROM viewer_bindings WHERE expires <= ? OR device_id NOT IN (SELECT id FROM devices)", (now,))
        conn.execute("DELETE FROM attempts WHERE attempted <= ?", (now - RATE_WINDOW,))

    def issue(self, label):
        if (not isinstance(label, str) or not 1 <= len(label.strip()) <= 64
                or not label.isprintable()):
            raise _failure(400, "app_device_label_invalid")
        label = label.strip()
        now = int(time.time())
        raw = "".join(secrets.choice(_ALPHABET) for _ in range(16))
        with self._database() as conn:
            self._prune(conn, now)
            if conn.execute("SELECT COUNT(*) FROM codes").fetchone()[0] >= MAX_PENDING_CODES:
                raise _failure(409, "app_device_codes_limit")
            conn.execute("INSERT INTO codes VALUES(?,?,?)", (_digest("code", raw), label, now + CODE_TTL))
        return {"code": "-".join(raw[i:i+4] for i in range(0, 16, 4)), "expires_at": now + CODE_TTL}

    def exchange(self, code, peer):
        now = int(time.time())
        peer_hash = _digest("peer", peer if isinstance(peer, str) and len(peer) <= 256 else "unknown")
        raw = code.upper().replace("-", "") if isinstance(code, str) and len(code) <= 19 else ""
        result = None
        with self._database() as conn:
            self._prune(conn, now)
            if (conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] >= GLOBAL_ATTEMPTS
                    or conn.execute("SELECT COUNT(*) FROM attempts WHERE peer=?", (peer_hash,)).fetchone()[0] >= PEER_ATTEMPTS):
                raise _failure(429, "app_device_rate_limited")
            conn.execute("INSERT INTO attempts VALUES(?,?)", (peer_hash, now))
            row = (conn.execute("SELECT label FROM codes WHERE digest=? AND expires>?",
                                (_digest("code", raw), now)).fetchone() if _CODE.fullmatch(raw) else None)
            # A failed guess must commit its rate-limit attempt, too.
            if row is not None:
                if conn.execute("SELECT COUNT(*) FROM devices").fetchone()[0] >= MAX_DEVICES:
                    # No device token minted or code consumed. This failure counts.
                    result = False
                else:
                    token, device_id = secrets.token_urlsafe(32), secrets.token_hex(16)
                    conn.execute("DELETE FROM codes WHERE digest=?", (_digest("code", raw),))
                    conn.execute("INSERT INTO devices VALUES(?,?,?,?,?)",
                                 (device_id, _digest("token", token), row["label"], now, now+TOKEN_TTL))
                    result = {"device_token": token, "device_id": device_id,
                              "expires_at": now+TOKEN_TTL, "label": row["label"]}
        if result is False:
            raise _failure(409, "app_device_limit")
        if result is None:
            raise _failure(401, "app_device_code_invalid")
        return result

    def authorize(self, device_authorization):
        if not isinstance(device_authorization, str) or not device_authorization.startswith("Bearer "):
            raise _failure(401, "app_device_grant_required")
        token = device_authorization[7:]
        if not _TOKEN.fullmatch(token):
            raise _failure(401, "app_device_grant_invalid")
        digest = _digest("token", token)
        now = int(time.time())
        with self._database() as conn:
            selected = conn.execute("SELECT id,expires FROM devices WHERE digest=? AND expires>?",
                                    (digest, now)).fetchone()
        if selected is None:
            raise _failure(401, "app_device_grant_invalid")
        return DevicePrincipal(selected["id"], selected["id"], selected["expires"], digest)

    def list_devices(self):
        with self._database() as conn:
            self._prune(conn, int(time.time()))
            return [dict(row) for row in conn.execute(
                "SELECT id AS device_id,label,created AS created_at,expires AS expires_at FROM devices ORDER BY created DESC,id")]

    def revoke(self, device_id):
        if not isinstance(device_id, str) or not _ID.fullmatch(device_id):
            raise _failure(400, "app_device_id_invalid")
        with self._database() as conn:
            if conn.execute("DELETE FROM devices WHERE id=? AND expires>?",
                            (device_id, int(time.time()))).rowcount != 1:
                raise _failure(404, "app_device_not_found")
            conn.execute("DELETE FROM viewer_bindings WHERE device_id=?", (device_id,))
            self._migrate_shared_favorites(conn)


    @staticmethod
    def _valid_favorite(name,kind):
        return (isinstance(name,str) and 1<=len(name)<=120 and name.strip()==name
                and not any(not ch.isprintable() and ch!="\u200d" for ch in name)
                and isinstance(kind,str) and kind in _FAVORITE_KINDS)

    def list_favorites(self, principal):
        """The owner's shared labels, never a durable Kakao room identifier."""
        now=int(time.time())
        with self._database() as conn:
            self._assert_principal(conn,principal,now)
            self._prune(conn,now)
            return [dict(row) for row in conn.execute(
                "SELECT id,name,kind,created_at FROM shared_favorites ORDER BY created_at,id")]

    def add_favorite(self, principal, name, kind="unknown"):
        """Called only after a verified current native row selection."""
        if not self._valid_favorite(name,kind):
            raise _failure(400,"app_favorite_invalid")
        now=int(time.time())
        with self._database() as conn:
            self._assert_principal(conn,principal,now)
            self._prune(conn,now)
            if conn.execute("SELECT 1 FROM shared_favorites WHERE name=?",(name,)).fetchone():
                raise _failure(409,"app_favorite_rebind_unverified")
            if conn.execute("SELECT COUNT(*) FROM shared_favorites").fetchone()[0]>=MAX_FAVORITES:
                raise _failure(409,"app_favorites_full")
            return self._insert_shared_favorite(conn,name,kind,now)

    def import_favorites(self, principal, entries):
        """Atomically import one old browser snapshot; never trust its kind."""
        if not isinstance(entries,list) or len(entries)>MAX_FAVORITES:
            raise _failure(400,"app_favorite_import_invalid")
        seen=set()
        for entry in entries:
            if (not isinstance(entry,dict) or set(entry)!={"id","name","kind"}
                    or not isinstance(entry["id"],str)
                    or re.fullmatch(r"[A-Za-z0-9_-]{20,80}",entry["id"]) is None
                    or entry["id"] in seen or not self._valid_favorite(entry["name"],entry["kind"])):
                raise _failure(400,"app_favorite_import_invalid")
            seen.add(entry["id"])
        now=int(time.time())
        with self._database() as conn:
            self._assert_principal(conn,principal,now)
            self._prune(conn,now)
            pending=[]
            for entry in entries:
                key=self._favorite_source(principal.subject,entry["id"])
                if not conn.execute("SELECT 1 FROM favorite_import_receipts WHERE source=?",(key,)).fetchone():
                    pending.append((key,entry))
            count=conn.execute("SELECT COUNT(*) FROM shared_favorites").fetchone()[0]
            if pending and count+len(pending)>MAX_FAVORITES:
                raise _failure(409,"app_favorites_full")
            for key,entry in pending:
                item=self._insert_shared_favorite(conn,entry["name"],"unknown",now)
                conn.execute("INSERT INTO favorite_import_receipts VALUES(?,?)",(key,item["id"]))
            return {"state":"migrated","imported":len(pending),"already_handled":len(entries)-len(pending)}

    def update_favorite_kind(self, principal, favorite_id, kind):
        """Record independently verified kind once; conflict fails closed."""
        if (not isinstance(favorite_id,str) or not _FAVORITE_ID.fullmatch(favorite_id)
                or not isinstance(kind,str) or kind not in _FAVORITE_KINDS-{"unknown"}):
            raise _failure(400,"app_favorite_invalid")
        now=int(time.time())
        with self._database() as conn:
            self._assert_principal(conn,principal,now)
            self._prune(conn,now)
            row=conn.execute("SELECT id,name,kind,created_at FROM shared_favorites WHERE id=?",(favorite_id,)).fetchone()
            if row is None:
                raise _failure(404,"app_favorite_not_found")
            result=dict(row)
            if row["kind"]=="unknown":
                changed=conn.execute("UPDATE shared_favorites SET kind=? WHERE id=? AND kind='unknown'",
                                     (kind,favorite_id)).rowcount
                if changed!=1:
                    raise _failure(409,"app_favorite_kind_conflict")
                result["kind"]=kind
            elif row["kind"]!=kind:
                raise _failure(409,"app_favorite_kind_conflict")
            return result

    def delete_favorite(self, principal, favorite_id):
        if not isinstance(favorite_id,str) or not _FAVORITE_ID.fullmatch(favorite_id):
            raise _failure(400,"app_favorite_invalid")
        now=int(time.time())
        with self._database() as conn:
            self._assert_principal(conn,principal,now)
            self._prune(conn,now)
            if conn.execute("DELETE FROM shared_favorites WHERE id=?",(favorite_id,)).rowcount!=1:
                raise _failure(404,"app_favorite_not_found")
            # Keep source receipts as tombstones; they contain only hashed
            # source identity and the old opaque shared ID, no room text.

    remove_favorite = delete_favorite

    @staticmethod
    def _viewer_digest(viewer_authorization):
        if not isinstance(viewer_authorization, str) or not viewer_authorization.startswith("Bearer "):
            raise _failure(401, "app_viewer_binding_required")
        token = viewer_authorization[7:]
        if not _TOKEN.fullmatch(token):
            raise _failure(401, "app_viewer_binding_required")
        return _digest("viewer", token)

    @staticmethod
    def _assert_principal(conn, principal, now):
        if not isinstance(principal, DevicePrincipal):
            raise _failure(401, "app_device_grant_invalid")
        valid = conn.execute(
            "SELECT 1 FROM devices WHERE id=? AND digest=? AND expires=? AND expires>?",
            (principal.subject, principal.token_digest, principal.expiry, now)).fetchone()
        if not valid:
            raise _failure(401, "app_device_grant_invalid")

    def bind_viewer(self, principal, viewer_authorization, expires_at):
        """Only call with an independent, newly issued viewer-service receipt."""
        digest = self._viewer_digest(viewer_authorization)
        now = int(time.time())
        if type(expires_at) is not int or not now < expires_at <= now + 3600:
            raise _failure(503, "app_viewer_receipt_invalid")
        with self._database() as conn:
            self._prune(conn, now)
            self._assert_principal(conn, principal, now)
            if conn.execute("SELECT 1 FROM viewer_bindings WHERE digest=?", (digest,)).fetchone():
                raise _failure(409, "app_viewer_binding_conflict")
            conn.execute("DELETE FROM viewer_bindings WHERE device_id=?", (principal.subject,))
            conn.execute("INSERT INTO viewer_bindings VALUES(?,?,?)",
                         (digest, principal.subject, min(expires_at, principal.expiry)))

    def validate_viewer(self, principal, viewer_authorization):
        digest = self._viewer_digest(viewer_authorization)
        now = int(time.time())
        with self._database() as conn:
            self._assert_principal(conn, principal, now)
            if not conn.execute(
                    "SELECT 1 FROM viewer_bindings WHERE digest=? AND device_id=? AND expires>?",
                    (digest, principal.subject, now)).fetchone():
                raise _failure(401, "app_viewer_binding_required")

    def unbind_viewer(self, principal, viewer_authorization):
        digest = self._viewer_digest(viewer_authorization)
        now = int(time.time())
        with self._database() as conn:
            self._assert_principal(conn, principal, now)
            conn.execute("DELETE FROM viewer_bindings WHERE digest=? AND device_id=?",
                         (digest, principal.subject))


device_registry = DeviceRegistry()


def authorize_app_device(device_authorization):
    return device_registry.authorize(device_authorization)


def interactive_console(registry=None, read=None, write=None):
    """Korean terminal menu; only issued codes and active device metadata shown."""
    from datetime import datetime, timezone

    registry = device_registry if registry is None else registry
    read = input if read is None else read
    write = print if write is None else write

    def formatted_time(value):
        return datetime.fromtimestamp(value, tz=timezone.utc).isoformat()

    def show_devices():
        devices = registry.list_devices()
        if not devices:
            write("등록된 활성 기기가 없습니다.")
        for index, device in enumerate(devices, 1):
            write(f"{index}. {device['label']} | 활성 | ID: {device['device_id']}")
            write(f"   등록: {formatted_time(device['created_at'])} / 만료: {formatted_time(device['expires_at'])}")
        return devices

    while True:
        try:
            write("\n카카오톡 데스크톱 앱 기기 관리")
            write("1. 등록코드 발급\n2. 등록 기기 목록\n3. 등록 기기 삭제\n4. 종료")
            choice = read("선택: ").strip()
            if choice == "1":
                label = read("새 기기 이름 (빈칸은 취소): ").strip()
                if not label:
                    write("취소했습니다.")
                    continue
                result = registry.issue(label)
                write("등록코드: " + result["code"])
                write("만료 시각 (UTC): " + formatted_time(result["expires_at"]))
                write("5분 이내 본인 앱에 입력하세요. 한 번만 사용 가능합니다.")
            elif choice == "2":
                show_devices()
            elif choice == "3":
                devices = show_devices()
                if not devices:
                    continue
                selection = read("삭제할 기기 목록 번호 또는 정확한 ID (빈칸은 취소): ").strip()
                if not selection:
                    write("취소했습니다.")
                    continue
                if selection.isascii() and selection.isdecimal() and len(selection) <= 3:
                    index = int(selection)
                    selected = devices[index-1] if 1 <= index <= len(devices) else None
                else:
                    selected = next((d for d in devices if d["device_id"] == selection), None)
                if selected is None:
                    write("유효한 기기를 선택해 주세요.")
                    continue
                write(f"삭제 대상: {selected['label']} (ID: {selected['device_id']})")
                if read("권한을 해제하려면 '예'를 입력하세요 (그 외 취소): ").strip() != "예":
                    write("취소했습니다.")
                    continue
                registry.revoke(selected["device_id"])
                write("선택한 기기의 권한을 해제했습니다.")
            elif choice == "4":
                write("종료합니다.")
                return 0
            else:
                write("1~4 중에서 선택해 주세요.")
        except (EOFError, KeyboardInterrupt):
            write("\n종료합니다.")
            return 0
        except HTTPException as exc:
            code = exc.detail.get("code") if isinstance(exc.detail, dict) else None
            messages = {
                "app_device_codes_limit": "발급 대기 중인 등록코드가 너무 많습니다. 만료 후 다시 시도하세요.",
                "app_device_label_invalid": "기기 이름은 1~64자의 표시 가능한 문자로 입력하세요.",
                "app_device_not_found": "기기가 존재하지 않거나 이미 만료/해제되었습니다.",
                "app_device_registry_unavailable": "기기 등록 저장소를 확인할 수 없습니다.",
            }
            write(messages.get(code, "기기 관리 작업을 완료하지 못했습니다."))


def main(argv=None):
    """Server-terminal-only device management; no network admin interface."""
    import argparse
    import json
    import sys

    class SafeParser(argparse.ArgumentParser):
        def error(self, _message):
            # argparse's default diagnostics can include unrecognized arguments.
            self.exit(2, "app_device_cli_invalid_arguments\n")

    parser = SafeParser(description="Manage Kakao desktop app device access on the server.")
    commands = parser.add_subparsers(dest="action", required=True)
    issue = commands.add_parser("issue", help="Issue a five-minute, single-use code.")
    issue.add_argument("--name", required=True, help="Non-sensitive device label.")
    commands.add_parser("list", help="List active devices, never device tokens.")
    revoke = commands.add_parser("revoke", help="Revoke an enrolled device and viewer binding.")
    revoke.add_argument("--device-id", required=True, help="Device ID from list (not a token).")
    arguments = sys.argv[1:] if argv is None else list(argv)
    if not arguments:
        if sys.stdin.isatty() and sys.stdout.isatty():
            return interactive_console()
        parser.print_help(sys.stderr)
        return 2
    args = parser.parse_args(arguments)
    try:
        if args.action == "issue":
            result = device_registry.issue(args.name)
        elif args.action == "list":
            result = device_registry.list_devices()
        else:
            device_registry.revoke(args.device_id)
            result = {"revoked": True}
    except HTTPException as exc:
        # Fixed internal codes only: never print user arguments, a database error,
        # an enrollment code, or a device token in diagnostics.
        code = exc.detail.get("code") if isinstance(exc.detail, dict) else None
        print(code if isinstance(code, str) and code.startswith("app_device_")
              else "app_device_cli_failed", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
