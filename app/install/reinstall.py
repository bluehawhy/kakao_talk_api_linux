"""Persistent, package-only KakaoTalk reinstall for the dedicated desktop."""
from __future__ import annotations

from dataclasses import dataclass
import fcntl
from functools import lru_cache
import json
import os
from pathlib import Path
import select
import signal
import shutil
import subprocess
import sys
import time
import uuid

from app.runtime.operation_log import legacy_line


INSTALLER = Path("/opt/installer/KakaoTalk_Setup.exe")
INSTALLER_URL = (
    "https://github.com/bluehawhy/kakao_talk_api_linux/releases/latest/download/KakaoTalk_Setup.exe"
)
PACKAGE_PATHS = tuple(
    Path("drive_c", program_files, "Kakao", "KakaoTalk")
    for program_files in ("Program Files", "Program Files (x86)")
)
CLIENT_PATHS = (Path("bin/KakaoTalkUI.exe"), Path("KakaoTalk.exe"))
LOCAL_PROGRAMS_SLOT = len(PACKAGE_PATHS)
LOCAL_PROGRAMS_TAIL = Path("AppData", "Local", "Programs", "Kakao", "KakaoTalk")
# These files are present in the published Qt installer payload. A lone
# executable in the user profile is never sufficient to move a directory.
QT_MARKERS = (Path("version.info"), Path("bin/qt.conf"), Path("bin/CrashReporter.exe"))
ACTIVE = {"queued", "staged", "installing"}
TERMINAL = {"complete", "failed", "recovery_required"}


class ReinstallError(RuntimeError):
    """A safe, non-sensitive failure code."""


def write_atomic(path: Path, text: str) -> None:
    temp = path.with_name(path.name + ".tmp")
    with temp.open("w", encoding="utf-8") as file:
        file.write(text)
        file.flush()
        os.fsync(file.fileno())
    temp.replace(path)
    sync_dir(path.parent)


def sync_dir(path: Path) -> None:
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def move_package(source: Path, target: Path) -> None:
    if target.exists() or target.is_symlink():
        raise ReinstallError("recovery_conflict")
    source.rename(target)
    sync_dir(source.parent)
    sync_dir(target.parent)


def safe_directory(path: Path) -> bool:
    return path.is_absolute() and path.is_dir() and path.resolve() == path


def pe_file(path: Path) -> bool:
    if not path.is_file() or path.resolve() != path:
        return False
    with path.open("rb") as file:
        header = file.read(64)
        if len(header) != 64 or header[:2] != b"MZ":
            return False
        offset = int.from_bytes(header[60:64], "little")
        if offset < 64:
            return False
        file.seek(offset)
        return file.read(4) == b"PE\x00\x00"


class PackagePathError(ReinstallError):
    def __init__(self, reason: str) -> None:
        super().__init__("unsupported_package_path")
        self.reason = reason


@dataclass(frozen=True)
class Package:
    slot: int
    root: Path
    client: Path


def mount_paths() -> tuple[Path, ...]:
    mounts = []
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        mount = line.split()[4]
        for escaped, literal in (("\\040", " "), ("\\011", "\t"), ("\\012", "\n"), ("\\134", "\\")):
            mount = mount.replace(escaped, literal)
        mounts.append(Path(mount))
    return tuple(mounts)


def reject_mount_crossing(prefix: Path, package: Path, mounts: tuple[Path, ...]) -> None:
    if any(
        mount != prefix and mount.is_relative_to(prefix)
        and (package.is_relative_to(mount) or mount.is_relative_to(package))
        for mount in mounts
    ):
        raise PackagePathError("mount_boundary")


def windows_path(
    base: Path, relative: Path, *, directory: bool = True, mounts: tuple[Path, ...] = (),
) -> Path | None:
    """Resolve allowlisted parts case-insensitively, never through a symlink."""
    current = base
    for i, part in enumerate(relative.parts):
        matches = [child for child in current.iterdir() if child.name.casefold() == part.casefold()]
        if not matches:
            return None
        if len(matches) != 1:
            raise PackagePathError("case_collision")
        current = matches[0]
        if current in mounts:
            raise PackagePathError("mount_boundary")
        if current.is_symlink() or ((i < len(relative.parts) - 1 or directory) and not current.is_dir()):
            raise PackagePathError("unsafe_component")
        if part.isascii() and not current.name.isascii():
            raise PackagePathError("unsafe_component")
    return current


def profile_name(name: str) -> bool:
    return (
        bool(name) and name not in {".", ".."} and len(name) <= 255
        and not any(ord(char) < 32 or char in "/:\\" for char in name)
        and name.casefold() not in {"public", "default", "default user", "all users"}
    )


def journal_path(job: dict) -> Path:
    slot = job["slot"]
    if type(slot) is not int or not 0 <= slot <= LOCAL_PROGRAMS_SLOT:
        raise ValueError("invalid package slot")
    if "package_relative" not in job:
        if slot == LOCAL_PROGRAMS_SLOT:
            raise ValueError("missing package path")
        return PACKAGE_PATHS[slot]  # Older journal format, exact original spelling.
    value = job["package_relative"]
    relative = Path(value)
    if relative.is_absolute() or relative.as_posix() != value:
        raise ValueError("invalid package path")
    parts = relative.parts
    if slot == LOCAL_PROGRAMS_SLOT:
        if len(parts) != len(LOCAL_PROGRAMS_TAIL.parts) + 3 or not profile_name(parts[2]):
            raise ValueError("invalid profile")
        expected = ("drive_c", "users", parts[2], *LOCAL_PROGRAMS_TAIL.parts)
    else:
        expected = PACKAGE_PATHS[slot].parts
    if len(parts) != len(expected) or any(
        actual.casefold() != canonical.casefold() or canonical.isascii() and not actual.isascii()
        for actual, canonical in zip(parts, expected)
    ):
        raise ValueError("invalid package path")
    return relative


def find_package_client(root: Path, *, qt_only: bool = False) -> Path | None:
    modern = windows_path(root, CLIENT_PATHS[0], directory=False)
    if modern is not None and pe_file(modern):
        markers = [windows_path(root, name, directory=False) for name in QT_MARKERS]
        if all(path is not None and path.is_file() and path.stat().st_size > 0 for path in markers) and pe_file(markers[-1]):
            return modern
        if qt_only:
            raise PackagePathError("qt_payload_incomplete")
    if not qt_only:
        legacy = windows_path(root, CLIENT_PATHS[1], directory=False)
        if legacy is not None and pe_file(legacy):
            return legacy
        if modern is not None:
            raise PackagePathError("qt_payload_incomplete")
    return None


def installed_package(prefix: Path, *, diagnostic: bool = False) -> Package:
    """Find one verified app-only root, never a cache or a profile directory."""
    try:
        if not safe_directory(prefix):
            raise PackagePathError("unsafe_prefix")
        mounts = mount_paths()
        found = []

        def inspect(root: Path, slot: int, *, qt_only: bool = False) -> None:
            if root.stat().st_dev != prefix.stat().st_dev:
                raise PackagePathError("mount_boundary")
            reject_mount_crossing(prefix, root, mounts)
            client = find_package_client(root, qt_only=qt_only)
            if client is not None:
                found.append(Package(slot, root, client))

        for index, location in enumerate(PACKAGE_PATHS):
            root = windows_path(prefix, location, mounts=mounts)
            if root is not None:
                inspect(root, index)
        users = windows_path(prefix, Path("drive_c", "users"), mounts=mounts)
        if users is not None:
            profiles = [child for child in users.iterdir() if profile_name(child.name)]
            for profile in profiles:
                # Wine creates several aliases at this level; don't traverse them.
                if profile.is_symlink() or not profile.is_dir():
                    continue
                if profile in mounts:
                    raise PackagePathError("mount_boundary")
                root = windows_path(profile, LOCAL_PROGRAMS_TAIL, mounts=mounts)
                if root is not None:
                    if sum(child.name.casefold() == profile.name.casefold() for child in profiles) != 1:
                        raise PackagePathError("case_collision")
                    inspect(root, LOCAL_PROGRAMS_SLOT, qt_only=True)
        if len(found) != 1:
            raise PackagePathError("multiple_packages" if found else "no_approved_package")
        if diagnostic:
            layout = "local_programs_qt" if found[0].slot == LOCAL_PROGRAMS_SLOT else "program_files"
            legacy_line(f"KAKAO_REINSTALL_PATH decision=accepted layout={layout}")
        return found[0]
    except PackagePathError as exc:
        if diagnostic:
            legacy_line(f"KAKAO_REINSTALL_PATH decision=rejected reason={exc.reason}")
        raise


@lru_cache(maxsize=4)
def _cached_probe(prefix: Path, _time_slot: int) -> bool:
    try:
        installed_package(prefix)
    except (OSError, ReinstallError):
        return False
    return True


def package_supported(prefix: Path) -> bool:
    """Read-only health probe. Reinstall requests never use this cached result."""
    return _cached_probe(prefix, int(time.monotonic() // 10))


def stop_client(client: Path, *, expect_running: bool = False, proc: Path = Path("/proc")) -> None:
    """Close only a positively identified Wine KakaoTalk PE process."""
    stat = client.stat()
    handles = []
    try:
        # Verify every matching name before signaling any process. Match the
        # PE mapping's actual device/inode (not command text or a window title).
        for process in proc.iterdir():
            if not process.name.isdecimal():
                continue
            try:
                comm = (process / "comm").read_text().strip().casefold()
                if comm not in {"kakaotalkui.exe", "kakaotalk.exe"}:
                    continue
                fd = os.pidfd_open(int(process.name))
                try:
                    mappings = (process / "maps").read_text(errors="replace")
                    for line in mappings.splitlines():
                        columns = line.split(None, 5)
                        if len(columns) == 6 and columns[4] == str(stat.st_ino):
                            major, minor = (int(part, 16) for part in columns[3].split(":"))
                            if (major, minor) == (os.major(stat.st_dev), os.minor(stat.st_dev)):
                                break
                    else:
                        raise ReinstallError("client_identity_unverified")
                except BaseException:
                    os.close(fd)
                    raise
                handles.append(fd)
            except (FileNotFoundError, ProcessLookupError):
                continue
            except PermissionError as exc:
                raise ReinstallError("client_identity_unverified") from exc
        if expect_running and not handles:
            raise ReinstallError("client_identity_unverified")
        poll = select.poll()
        for fd in handles:
            poll.register(fd, select.POLLIN)
            try:
                signal.pidfd_send_signal(fd, signal.SIGTERM)
            except ProcessLookupError:
                pass
        remaining = set(handles)
        deadline = time.monotonic() + 15
        while remaining and time.monotonic() < deadline:
            for fd, _ in poll.poll(max(0, int((deadline - time.monotonic()) * 1000))):
                remaining.discard(fd)
                poll.unregister(fd)
        if remaining:
            raise ReinstallError("client_stop_timeout")
        # If Wine presented a different process name or relaunched itself,
        # stop rather than guessing which application owns a visible window.
        result = subprocess.run(
            ["xdotool", "search", "--onlyvisible", "--name", "^(KakaoTalk|카카오톡)[[:space:]]*$"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5, check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            raise ReinstallError("client_identity_unverified")
    finally:
        for fd in handles:
            os.close(fd)


class Reinstall:
    def __init__(self, prefix: Path) -> None:
        self.prefix = prefix
        self.directory = prefix.parent / ".kakao-reinstall"
        self.record = self.directory / "current.json"

    def status(self) -> dict | None:
        if self.directory.is_symlink() or self.record.is_symlink():
            raise ReinstallError("invalid_reinstall_journal")
        try:
            job = json.loads(self.record.read_text())
        except FileNotFoundError:
            return None
        except (ValueError, OSError) as exc:
            raise ReinstallError("invalid_reinstall_journal") from exc
        try:
            valid = (
                str(uuid.UUID(job["id"], version=4)) == job["id"]
                and job["status"] in ACTIVE | TERMINAL
                and bool(journal_path(job))
            )
        except (KeyError, TypeError, ValueError, AttributeError):
            valid = False
        if not valid:
            raise ReinstallError("invalid_reinstall_journal")
        return job

    def _save(self, job: dict, status: str, reason: str | None = None) -> dict:
        current = {**job, "status": status, "reason": reason}
        write_atomic(self.record, json.dumps(current) + "\n")
        legacy_line(f"KAKAO_REINSTALL status={status} reason={reason or 'none'}")
        return current

    def _has_retained_packages(self) -> bool:
        if not self.directory.exists():
            return False
        # A failed cleanup/rollback needs operator review before another
        # backup can grow the volume. Ignore receipt and other small files.
        return any(
            work.is_symlink() or any((work / name).exists() or (work / name).is_symlink()
                                     for name in ("previous-package", "failed-new-package"))
            for work in self.directory.iterdir() if work.is_dir() or work.is_symlink()
        )

    def _remove_verified_backup(self, work: Path) -> None:
        previous = work / "previous-package"
        if not safe_directory(work) or not safe_directory(previous) or not shutil.rmtree.avoids_symlink_attacks:
            raise ReinstallError("backup_cleanup_deferred")
        # Check for nested mounts, including same-device bind mounts.
        reject_mount_crossing(self.directory.parent, previous, mount_paths())
        fd = os.open(work, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
        try:
            shutil.rmtree("previous-package", dir_fd=fd)
            os.fsync(fd)
        finally:
            os.close(fd)

    def enqueue(self, request_id: str, mode: str) -> tuple[dict, bool]:
        current = self.status()
        if current and current["id"] == request_id:
            return current, False
        receipt = self.directory / (request_id + ".json")
        if receipt.is_file() and not receipt.is_symlink():
            return json.loads(receipt.read_text()), False
        if current and current["status"] in ACTIVE | {"recovery_required"}:
            raise ReinstallError("reinstall_busy")
        if mode != "installed":
            raise ReinstallError("reinstall_not_available")
        if self._has_retained_packages():
            raise ReinstallError("retained_packages_require_review")
        package = installed_package(self.prefix, diagnostic=True)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if current:
            write_atomic(self.directory / (current["id"] + ".json"), json.dumps(current) + "\n")
        job = self._save({
            "id": request_id, "slot": package.slot,
            "package_relative": package.root.relative_to(self.prefix).as_posix(),
        }, "queued")
        return job, True

    def claim_post_reinstall_notice(self, request_id: str) -> bool:
        """Persist at most one automatic OK attempt for a verified reinstall."""
        job = self.status()
        if not job or job["id"] != request_id or job["status"] != "complete":
            return False
        work = self.directory / job["id"]
        if not safe_directory(work):
            return False
        marker = work / "post-install-notice-attempted"
        try:
            fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            return False
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        sync_dir(work)
        return True


    def _installer(self) -> Path:
        if not pe_file(INSTALLER):
            temp = INSTALLER.with_suffix(".download")
            if temp.is_symlink():
                raise ReinstallError("installer_download_failed")
            try:
                result = subprocess.run(
                    ["curl", "--fail", "--location", "--silent", "--retry", "3",
                     "--connect-timeout", "20", "--max-time", "900",
                     os.environ.get("KAKAO_INSTALLER_URL") or INSTALLER_URL,
                     "--output", str(temp)],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=920,
                )
                if result.returncode or not pe_file(temp):
                    raise ReinstallError("installer_download_failed")
                temp.replace(INSTALLER)
            finally:
                temp.unlink(missing_ok=True)
        return INSTALLER

    def _run_setup(self, installer: Path) -> None:
        try:
            result = subprocess.run(
                ["wine", str(installer)], env={**os.environ, "LANG": "ko_KR.UTF-8"},
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=1200,
            )
        except subprocess.TimeoutExpired as exc:
            # Wine can leave the installer child behind. Don't touch either
            # package again until a clean desktop start can safely recover it.
            raise ReinstallError("installer_timeout") from exc
        if result.returncode:
            raise ReinstallError("installer_failed")

    def work(self, install_update, *, recovery: bool = False, expect_running: bool = False) -> Path | None:
        """Run in a worker thread; return the verified executable to relaunch."""
        try:
            job = self.status()
        except (OSError, ReinstallError):
            return None
        if not job or (job["status"] not in ACTIVE and not (
            recovery and job["status"] == "recovery_required"
        )):
            return None
        lock_path = self.directory / "worker.lock"
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return None
            return self._work_locked(install_update, recovery=recovery, expect_running=expect_running)
        finally:
            os.close(fd)

    def _work_locked(self, install_update, *, recovery: bool, expect_running: bool) -> Path | None:
        job = self.status()
        if not job or (job["status"] not in ACTIVE and not (
            recovery and job["status"] == "recovery_required"
        )):
            return None
        work = self.directory / job["id"]
        relative = journal_path(job)
        package = self.prefix / relative
        previous = work / "previous-package"
        # All swaps stay within the persistent Wine volume. Never wipe a
        # prefix, follow a symlink, or traverse/delete a package's contents.
        if not safe_directory(self.directory) or not safe_directory(package.parent):
            self._save(job, "recovery_required", "unsafe_package_directory")
            install_update("recovery_required")
            return None
        work.mkdir(mode=0o700, exist_ok=True)
        if not safe_directory(work) or previous.is_symlink():
            self._save(job, "recovery_required", "unsafe_package_directory")
            install_update("recovery_required")
            return None
        reason = "reinstall_interrupted"
        client_stopped = previous.exists()
        try:
            if job["status"] == "queued" and not previous.exists():
                current = installed_package(self.prefix)
                if current.slot != job["slot"] or current.root != package:
                    raise ReinstallError("package_changed")
                original_inode = current.client.stat().st_ino
                installer = self._installer()  # Download before stopping or moving anything.
                checked = installed_package(self.prefix)
                if checked != current or checked.client.stat().st_ino != original_inode:
                    raise ReinstallError("package_changed")
                reject_mount_crossing(self.directory.parent, work, mount_paths())
                install_update("stopping")
                stop_client(current.client, expect_running=expect_running)
                client_stopped = True
                checked = installed_package(self.prefix)
                if checked != current or checked.client.stat().st_ino != original_inode:
                    raise ReinstallError("package_changed")
                reject_mount_crossing(self.directory.parent, work, mount_paths())
                move_package(package, previous)
                job = self._save(job, "staged")
                install_update("installing")
                job = self._save(job, "installing")
                self._run_setup(installer)
                end = time.monotonic() + 30
                while True:
                    try:
                        new_install = installed_package(self.prefix)
                        break
                    except ReinstallError:
                        if time.monotonic() >= end:
                            raise ReinstallError("new_package_not_verified")
                        time.sleep(2)
                install_update("installed")
                self._save(job, "complete")
                try:
                    self._remove_verified_backup(work)
                except (OSError, ReinstallError):
                    legacy_line("KAKAO_REINSTALL event=backup_cleanup_deferred")
                return new_install.client
        except (ReinstallError, OSError, subprocess.SubprocessError) as exc:
            reason = str(exc) if isinstance(exc, ReinstallError) else "reinstall_io_error"

        if reason == "installer_timeout":
            self._save(job, "recovery_required", reason)
            install_update("recovery_required")
            return None
        try:
            if previous.exists():
                if not safe_directory(previous):
                    raise ReinstallError("unsafe_package_directory")
                mounts = mount_paths()
                reject_mount_crossing(self.directory.parent, previous, mounts)
                reject_mount_crossing(self.prefix, package, mounts)
                partial_source = windows_path(self.prefix, relative, mounts=mounts)
                if partial_source is not None:
                    reject_mount_crossing(self.prefix, partial_source, mounts)
                    partial = work / "failed-new-package"
                    if partial.exists() or partial.is_symlink():
                        raise ReinstallError("recovery_conflict")
                    # If this package launched despite a failed verification,
                    # don't move it while it is in use.
                    active = next(
                        (path for name in CLIENT_PATHS
                         if (path := windows_path(partial_source, name, directory=False)) is not None and pe_file(path)),
                        None,
                    )
                    if active:
                        stop_client(active)
                    move_package(partial_source, partial)
                move_package(previous, package)
            old_install = installed_package(self.prefix)
            install_update("installed")
            self._save(job, "failed", reason)
            return old_install.client if client_stopped else None
        except (ReinstallError, OSError, subprocess.SubprocessError):
            self._save(job, "recovery_required", reason)
            install_update("recovery_required")
            return None


def instance() -> Reinstall:
    return Reinstall(Path(os.environ.get("WINEPREFIX", "/data/wine/wine64")))


if __name__ == "__main__" and sys.argv[1:] == ["pending"]:
    try:
        current = instance().status()
        raise SystemExit(0 if current and current["status"] in ACTIVE | {"recovery_required"} else 1)
    except ReinstallError:
        raise SystemExit(0)  # A corrupt journal must suppress normal bootstrap.
