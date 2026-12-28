"""Server-only VNC authentication and browser-facing RFB 3.8 handshake."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import secrets
import stat

from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
from cryptography.hazmat.primitives.ciphers import Cipher, modes

from app.viewer.screen_transport import MAX_FRAME, ScreenDenied

RFB_38 = b"RFB 003.008\n"
HANDSHAKE_TIMEOUT = 5.0
# Standard VNC password-file obfuscation key. Not a service credential.
_FILE_KEY = bytes([23, 82, 107, 6, 35, 78, 88, 7])


def _reverse_bits(data: bytes) -> bytes:
    return bytes(int(f"{value:08b}"[::-1], 2) for value in data)


def _des(key: bytes, data: bytes, *, decrypt: bool = False) -> bytes:
    # VNC's mandated single DES; repeated-key 3DES yields the same DES
    # primitive. VNC's original d3des uses reversed bits in the key.
    cipher = Cipher(TripleDES(_reverse_bits(key) * 3), modes.ECB())
    operation = cipher.decryptor() if decrypt else cipher.encryptor()
    return operation.update(data) + operation.finalize()


def password_from_file(path: Path) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_size != 8:
            raise ScreenDenied()
        data = os.read(fd, 9)
        if len(data) != 8:
            raise ScreenDenied()
    finally:
        os.close(fd)
    password = _des(_FILE_KEY, data, decrypt=True)
    if not password.rstrip(b"\0"):
        raise ScreenDenied()
    return password


def ensure_internal_password(path: Path) -> None:
    """Preserve an existing private passfile; initialize only if missing."""
    try:
        password_from_file(path)
        return
    except FileNotFoundError:
        pass
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    password = secrets.token_urlsafe(12)[:8].encode("ascii")
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        password_from_file(path)
        return
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(_des(_FILE_KEY, password))
            file.flush()
            os.fsync(file.fileno())
    except OSError:
        path.unlink(missing_ok=True)
        raise


def challenge_response(password: bytes, challenge: bytes) -> bytes:
    if len(password) != 8 or len(challenge) != 16:
        raise ScreenDenied()
    return _des(password, challenge)


async def authenticate_upstream(reader, writer, passfile: Path) -> None:
    """Only VNC-authenticated RFB 3.8 is accepted; no fallback to insecure types."""
    async with asyncio.timeout(HANDSHAKE_TIMEOUT):
        if await reader.readexactly(12) != RFB_38:
            raise ScreenDenied()
        writer.write(RFB_38)
        await writer.drain()
        count = (await reader.readexactly(1))[0]
        if not 1 <= count <= 32:
            raise ScreenDenied()
        types = await reader.readexactly(count)
        if 2 not in types:
            raise ScreenDenied()
        writer.write(b"\x02")
        await writer.drain()
        nonce = await reader.readexactly(16)
        writer.write(challenge_response(password_from_file(passfile), nonce))
        await writer.drain()
        if await reader.readexactly(4) != b"\0\0\0\0":
            raise ScreenDenied()


class BrowserBytes:
    """Bounded binary message buffer across browser RFB handshake fragments."""
    def __init__(self, websocket):
        self.websocket = websocket
        self.pending = bytearray()

    async def receive(self) -> bytes:
        message = await self.websocket.receive()
        if message["type"] == "websocket.disconnect":
            return b""
        data = message.get("bytes")
        if not isinstance(data, bytes) or not data or len(data) > MAX_FRAME:
            raise ScreenDenied()
        return data

    async def exact(self, size: int) -> bytes:
        while len(self.pending) < size:
            chunk = await self.receive()
            if not chunk or len(self.pending) + len(chunk) > MAX_FRAME:
                raise ScreenDenied()
            self.pending.extend(chunk)
        result = bytes(self.pending[:size])
        del self.pending[:size]
        return result

    async def next(self) -> bytes:
        if self.pending:
            result = bytes(self.pending)
            self.pending.clear()
            return result
        return await self.receive()


async def authenticate_browser(websocket, browser: BrowserBytes) -> None:
    """Offer None only inside an already authenticated, scoped WS relay."""
    async with asyncio.timeout(HANDSHAKE_TIMEOUT):
        await websocket.send_bytes(RFB_38)
        if await browser.exact(12) != RFB_38:
            raise ScreenDenied()
        await websocket.send_bytes(b"\x01\x01")
        if await browser.exact(1) != b"\x01":
            raise ScreenDenied()
        await websocket.send_bytes(b"\0\0\0\0")
