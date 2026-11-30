"""Opt-in local viewer for the container's Xvfb display.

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

FLAG = Path("/tmp/kakao-debug-enabled")
STATE = Path("/tmp/kakao-debug-state")
PASSFILE = Path(os.environ["WINEPREFIX"]) / ".debug-vnc-pass"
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
    FLAG.unlink(missing_ok=True)
    state("stopped")
    vnc: subprocess.Popen[bytes] | None = None
    web: subprocess.Popen[bytes] | None = None
    started = 0.0
    ready = False
    try:
        while not stop_requested:
            if FLAG.exists() and PASSFILE.is_file() and PASSFILE.stat().st_size:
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
                        FLAG.unlink(missing_ok=True)
                        terminate(web)
                        terminate(vnc)
                        web = vnc = None
                        state("stopped")
                        continue
                    started = time.monotonic()
                assert web is not None
                if vnc.poll() is not None or web.poll() is not None:
                    print("Diagnostic viewer failed; it has been disabled.", flush=True)
                    FLAG.unlink(missing_ok=True)
                elif ready or (port_open(5900) and port_open(6080)):
                    ready = True
                    state("enabled")
                elif time.monotonic() - started > 6:
                    print("Diagnostic viewer startup timed out; it has been disabled.", flush=True)
                    FLAG.unlink(missing_ok=True)
            else:
                terminate(web)
                terminate(vnc)
                web = vnc = None
                ready = False
                state("stopped")
            time.sleep(0.5)
    finally:
        FLAG.unlink(missing_ok=True)
        terminate(web)
        terminate(vnc)
        state("stopped")


if __name__ == "__main__":
    main()
