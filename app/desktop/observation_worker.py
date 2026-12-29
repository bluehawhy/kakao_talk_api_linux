"""Bounded Wine readers. Never pool or replay a mutating command."""

import atexit
import os
import select
import struct
import subprocess
import threading
import time
from collections import OrderedDict

_PANEL = {"probe_window_context", "inspect_panel", "inspect_names_panel", "inspect_recent_panel",
          "inspect_names_for_title_panel", "inspect_target_panel",
          "probe_room_structure", "inspect_room_kind"}
_SEARCH = {"favorite_search_read", "favorite_search_empty", "favorite_search_relocated_read",
           "favorite_search_complete", "favorite_search_visible"}
_PROGRAM = ("wine", "/opt/kakao/kakao-accessibility.exe")
_workers = OrderedDict()
_lock = threading.Lock()
_retry_after = 0.0


def _close(child):
    child.stdin.close()
    child.stdout.close()
    if child.poll() is None:
        child.kill()
    try:
        child.wait(timeout=.2)
    except subprocess.TimeoutExpired:
        pass


@atexit.register
def shutdown():
    with _lock:
        while _workers:
            _close(_workers.popitem()[1])


def _exchange(child, packet, deadline):
    # One request in flight. The bounded packet fits Linux PIPE_BUF.
    if child.stdin.write(packet) != len(packet):
        raise BrokenPipeError
    data = bytearray()
    marker = -1
    while len(data) <= 4 * 1024 * 1024:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([child.stdout], [], [], remaining)[0]:
            raise TimeoutError
        chunk = os.read(child.stdout.fileno(), 65536)
        if not chunk:
            raise BrokenPipeError
        if marker < 0 and b'\0' in chunk:
            marker = len(data) + chunk.index(0)
        data.extend(chunk)
        if marker >= 0 and len(data) >= marker + 5:
            if len(data) != marker + 5:
                raise OSError("invalid observation frame")
            return struct.unpack_from('<i', data, marker + 1)[0], bytes(data[:marker])
    raise OSError("oversized observation")


def observe(args, env, timeout):
    global _retry_after
    if (args[:2] != _PROGRAM or not env or 'KAKAO_MAIN_CONTEXT_XID' in env or
            env.get('KAKAO_UIA_WORKER') != '1' or time.monotonic() < _retry_after or
            not (len(args) == 4 and args[2] in _PANEL or len(args) == 5 and args[2] in _SEARCH)):
        return None
    fields = [v.encode('utf-16-le') for v in args[2:]]
    if any(not v or len(v) > 1024 for v in fields) or any('\0' in v for v in args[2:]):
        return None
    if len(fields) == 2:
        fields.append(b'')
    packet = struct.pack('<3H', *(len(v)//2 for v in fields)) + b''.join(fields)
    key = (env['KAKAO_EXPECTED_XID'], env.get('DISPLAY'), env.get('WINEPREFIX'))
    if not _lock.acquire(blocking=False):
        return None
    started = time.monotonic()
    try:
        child = _workers.pop(key, None)
        if child is None or child.poll() is not None:
            if child is not None:
                _close(child)
            if len(_workers) >= 4:
                _close(_workers.popitem(last=False)[1])
            try:
                child = subprocess.Popen((*_PROGRAM, 'serve_observations'), env=env, bufsize=0,
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            except OSError as exc:
                _retry_after = time.monotonic() + 60
                print('KAKAO_UIA_WORKER unavailable', type(exc).__name__, flush=True)
                return None  # pure read only, bounded legacy fallback
            print('KAKAO_UIA_WORKER started', flush=True)
        try:
            status, output = _exchange(child, packet, started + timeout)
        except OSError as exc:
            _close(child)
            _retry_after = time.monotonic() + 60
            print('KAKAO_UIA_WORKER unavailable', type(exc).__name__, flush=True)
            if isinstance(exc, TimeoutError):
                raise subprocess.TimeoutExpired(_PROGRAM, timeout) from exc
            # Legacy helper or broken pipe. Only pure reads may fall back.
            return None
        _workers[key] = child
        return subprocess.CompletedProcess(_PROGRAM, status, output)
    finally:
        _lock.release()
