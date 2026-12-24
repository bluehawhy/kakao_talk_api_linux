"""Locally accessible viewer, using the saved startup configuration.

Each viewer component gets its own process group so that disabling it also
terminates any WebSocket connection workers, not just the listener.
"""
from __future__ import annotations

import os
from pathlib import Path
import signal
import socket
import subprocess
import time

from app.runtime.settings import InvalidSettings, load_settings

STATE = Path("/tmp/kakao-debug-state")
PASSFILE = Path(os.environ.get("KAKAO_SETTINGS_DIR", "/data/settings")) / ".debug-vnc-pass"
stop_requested = False


def request_stop(signum: int, frame: object) -> None:
    global stop_requested
    stop_requested = True


def state(value: str) -> None:
    STATE.write_text(value + "\n", encoding="utf-8")


def terminate(process: subprocess.Popen[bytes] | None) -> None:
    if process is None:
        return
    # The process may have already exited while workers in its group remain.
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait()


def port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.2):
            return True
    except OSError:
        return False


def main() -> None:
    global stop_requested
    os.umask(0o077)
    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    try:
        enabled = load_settings()["desktop_enabled"]
    except (OSError, InvalidSettings):
        state("configuration_error")
        return
    state("starting" if enabled else "stopped")
    vnc: subprocess.Popen[bytes] | None = None
    web: subprocess.Popen[bytes] | None = None
    started = 0.0
    ready = False
    try:
        while not stop_requested:
            if enabled and PASSFILE.is_file() and PASSFILE.stat().st_size:
                if vnc is None:
                    state("starting")
                    try:
                        vnc = subprocess.Popen(
                            ["x11vnc", "-display", os.environ["DISPLAY"], "-localhost", "-rfbport", "5900", "-rfbauth", str(PASSFILE), "-forever", "-shared", "-noxdamage"],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=True,
                        )
                        web = subprocess.Popen(
                            ["websockify", "--web", "/usr/share/novnc", "0.0.0.0:6080", "127.0.0.1:5900"],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=True,
                        )
                    except OSError:
                        print("Diagnostic viewer could not start.", flush=True)
                        terminate(web)
                        terminate(vnc)
                        web = vnc = None
                        state("failed")
                        return
                    started = time.monotonic()
                assert web is not None
                if vnc.poll() is not None or web.poll() is not None:
                    print("Diagnostic viewer failed; saved configuration remains unchanged.", flush=True)
                    state("failed")
                    return
                elif ready or (port_open(5900) and port_open(6080)):
                    ready = True
                    state("enabled")
                elif time.monotonic() - started > 6:
                    print("Diagnostic viewer startup timed out; saved configuration remains unchanged.", flush=True)
                    state("failed")
                    return
            else:
                terminate(web)
                terminate(vnc)
                web = vnc = None
                ready = False
                state("password_required" if enabled else "stopped")
            time.sleep(0.5)
    finally:
        terminate(web)
        terminate(vnc)
        if stop_requested:
            state("stopped")


if __name__ == "__main__":
    main()
