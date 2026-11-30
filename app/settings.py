"""Persistent desktop configuration; readers never accept malformed state."""

from __future__ import annotations

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import tempfile
from uuid import uuid4

SETTINGS_DIR = Path(os.environ.get("KAKAO_SETTINGS_DIR", "/data/settings"))
SETTINGS_FILE = SETTINGS_DIR / "settings.json"


class InvalidSettings(ValueError):
    pass


@contextmanager
def locked():
    SETTINGS_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(SETTINGS_DIR / ".settings.lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _write(value: dict) -> None:
    fd, name = tempfile.mkstemp(prefix=".settings-", dir=SETTINGS_DIR)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(value, out, ensure_ascii=False)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, SETTINGS_FILE)
        directory = os.open(SETTINGS_DIR, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def _read() -> dict:
    try:
        with SETTINGS_FILE.open(encoding="utf-8") as source:
            value = json.load(source)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise InvalidSettings("설정 파일을 읽을 수 없습니다.") from exc
    if not isinstance(value, dict) or type(value.get("desktop_enabled")) is not bool or not isinstance(value.get("revision"), str) or not value["revision"]:
        raise InvalidSettings("설정 파일 형식이 올바르지 않습니다.")
    return value


def load_settings() -> dict:
    with locked():
        if not SETTINGS_FILE.exists():
            _write({"desktop_enabled": True, "revision": uuid4().hex})
        return _read()


def update_desktop(enabled: bool) -> tuple[dict, bool]:
    if type(enabled) is not bool:
        raise ValueError("enabled must be a boolean")
    with locked():
        if not SETTINGS_FILE.exists():
            _write({"desktop_enabled": True, "revision": uuid4().hex})
        current = _read()
        if current["desktop_enabled"] == enabled:
            return current, False
        current["desktop_enabled"] = enabled
        current["revision"] = uuid4().hex
        _write(current)
        return current, True
