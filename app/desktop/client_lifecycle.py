"""App-only lifecycle for the existing KakaoTalk Wine package.

No prefix reset, Wine server shutdown, installer or arbitrary command is allowed.
"""
from pathlib import Path
import os
import subprocess
import time

from app.install import reinstall
from app.desktop.desktop_control import DesktopControl, DesktopError, desktop_transaction

CLIENT_NAMES = {"kakaotalkui.exe", "kakaotalk.exe"}


def process_state(client: Path, proc: Path = Path("/proc")) -> str:
    """Identify the executable by actual mapped device/inode, not title alone."""
    stat = client.stat()
    found = False
    for process in proc.iterdir():
        if not process.name.isdecimal():
            continue
        try:
            if (process / "comm").read_text().strip().casefold() not in CLIENT_NAMES:
                continue
            rows = (process / "maps").read_text(errors="replace").splitlines()
            if not any(_matches(row, stat) for row in rows):
                return "unknown"
            found = True
        except (FileNotFoundError, ProcessLookupError):
            continue
        except (OSError, ValueError):
            return "unknown"
    return "running" if found else "stopped"


def _matches(line, stat):
    cols = line.split(None, 5)
    return (len(cols) == 6 and cols[4] == str(stat.st_ino)
            and tuple(int(part, 16) for part in cols[3].split(":"))
            == (os.major(stat.st_dev), os.minor(stat.st_dev)))



def mapped_client_pid(client: Path, pid: int, proc: Path = Path("/proc")) -> bool:
    """Exact installed PE mapping for one already independently verified PID."""
    if type(pid) is not int or pid<=0:
        return False
    try:
        process=proc/str(pid)
        if process.stat().st_uid!=os.geteuid() or (process/"comm").read_text().strip().casefold() not in CLIENT_NAMES:
            return False
        stat=client.stat()
        return any(_matches(row,stat) for row in (process/"maps").read_text(errors="replace").splitlines())
    except (OSError,ValueError):
        return False



def mapped_main_window(client: Path, desktop: DesktopControl) -> bool:
    """Exact mapped EWMH main, including an occluded one; no activation/UIA."""
    # Local import avoids a dependency cycle through window_switch.
    from app.desktop.window_switch import _measure
    try:
        target=_measure("main",None,desktop)
        return mapped_client_pid(client,target.focus.pid) and _measure("main",None,desktop)==target
    except (DesktopError,OSError,ValueError,KeyError):
        return False


def observe(client: Path) -> dict:
    try:
        process = process_state(client)
        desktop=DesktopControl()
        window = desktop.observe_kakao_windows()
        if window=="none" and process=="running" and mapped_main_window(client,desktop):
            window="client"
    except (OSError, DesktopError, ValueError):
        return {"state": "unknown", "window_ready": False}
    if window == "setup" or (window == "client" and process != "running"):
        process = "unknown"
    return {"state": process, "window_ready": process == "running" and window == "client"}


def status(prefix: Path) -> dict:
    try:
        package = reinstall.installed_package(prefix)
        return observe(package.client)
    except (OSError, reinstall.ReinstallError):
        return {"state": "unknown", "window_ready": False}


def wait_state(client: Path, desired: str, *, timeout: float = 25) -> dict:
    deadline = time.monotonic() + timeout
    stable = 0
    last = None
    while time.monotonic() < deadline:
        result = observe(client)
        acceptable = result["state"] == desired and (
            desired == "stopped" or result["window_ready"])
        stable = stable + 1 if acceptable and result == last else int(acceptable)
        if stable >= 2:
            return result
        last = result
        time.sleep(0.75)
    raise reinstall.ReinstallError("client_start_unconfirmed" if desired == "running" else "client_stop_unconfirmed")


def operate(prefix: Path, action: str, mark, guard, invalidate) -> dict:
    with desktop_transaction(timeout=3):
        guard()
        client = reinstall.installed_package(prefix).client
        before = observe(client)
        if before["state"] == "unknown":
            raise reinstall.ReinstallError("client_identity_unverified")
        if action == "start" and before["state"] == "running":
            return before
        if action == "stop" and before["state"] == "stopped":
            return before
        invalidate()
        if action in {"stop", "restart"} and before["state"] == "running":
            guard()
            # The existing package-only stop validates each pidfd against
            # the installed PE inode and never SIGKILLs or stops Wine itself.
            reinstall.stop_client(client, expect_running=True)
            stopped = wait_state(client, "stopped")
            mark("installed_client_stopped", "process_exited")
            if action == "stop":
                return stopped
        if action == "stop":
            return before
        if action not in {"start", "restart"}:
            raise ValueError("unsupported action")
        wait_state(client, "stopped", timeout=5)
        guard()
        mark("launching", "launching")
        try:
            launched = subprocess.Popen(
                ["wine", str(client)], stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            # Reap the launcher independently; Wine can keep running after it exits.
            from threading import Thread
            Thread(target=launched.wait, daemon=True).start()
            result = wait_state(client, "running")
        except (OSError, reinstall.ReinstallError):
            mark("installed_launch_timed_out", "launch_timed_out")
            raise
        mark("complete", "process_running")
        return result
