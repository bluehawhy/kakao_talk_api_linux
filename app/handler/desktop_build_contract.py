"""Shared, dependency-free Windows desktop build name and artifact contract.

The CI runner and build API use the same validation, not shell interpolation.
Contains no network, credentials or deployment operations.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import unicodedata
from collections.abc import Mapping
import uuid
from zipfile import ZIP_DEFLATED, ZipFile

_NAME = re.compile(r"[A-Za-z0-9가-힣][A-Za-z0-9가-힣 _-]{0,39}")
_RESERVED = re.compile(r"(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", re.IGNORECASE | re.ASCII)
_COMMIT = re.compile(r"[0-9a-f]{40}")
DEFAULT_BASENAME = "KakaoDesktop"
DEFAULT_ARTIFACT = "KakaoDesktop-win-x64"
NAMED_PROOF_BRANCH = "feat/kakao-glass-windows"
NAMED_PROOF_ARTIFACT = "KakaoDesktop-named-ci-proof"
NAMED_PROOF_BASENAME = "Glass 채팅 QA"
NAMED_PROOF_REQUEST = "916390c8-d4c8-4936-b8fc-aad6d2768890"


def validate_basename(value: str) -> str:
    """Require a canonical NFC basename in the allowed portable character set."""
    if (not isinstance(value, str) or unicodedata.normalize("NFC", value) != value
            or _NAME.fullmatch(value) is None or value.endswith(" ")
            or _RESERVED.fullmatch(value) is not None):
        raise ValueError("invalid_desktop_build_basename")
    return value


def validate_request_id(value: str) -> str:
    """Require the canonical lowercase hyphenated UUIDv4 used by the build API."""
    if not isinstance(value, str) or len(value) != 36:
        raise ValueError("invalid_desktop_build_request_id")
    try:
        parsed = uuid.UUID(value)
    except (ValueError, AttributeError) as exc:
        raise ValueError("invalid_desktop_build_request_id") from exc
    if str(parsed) != value or parsed.version != 4 or parsed.variant != uuid.RFC_4122:
        raise ValueError("invalid_desktop_build_request_id")
    return value


def artifact_names(basename: str, request_id: str = "") -> dict[str, str]:
    """Metadata and names safe to pass as literal process arguments."""
    basename = validate_basename(basename)
    if request_id:
        validate_request_id(request_id)
    elif basename != DEFAULT_BASENAME:
        raise ValueError("desktop_build_request_id_required")
    return {
        "basename": basename,
        "request_id": request_id,
        "exe_name": f"{basename}.exe",
        "zip_name": f"{basename}-win-x64.zip",
        "artifact_name": f"KakaoDesktop-{request_id}" if request_id else DEFAULT_ARTIFACT,
    }


def prepare_environment(environ: Mapping[str, str]) -> dict[str, str]:
    """Validate raw workflow inputs before writing GitHub Actions environment."""
    event = environ.get("GITHUB_EVENT_NAME", "")
    proof = environ.get("CI_BUILD_MODE") == "named-proof"
    if proof:
        if event != "push" or environ.get("GITHUB_REF_NAME") != NAMED_PROOF_BRANCH:
            raise ValueError("invalid_desktop_build_proof_branch")
        basename = validate_basename(NAMED_PROOF_BASENAME)
        request_id = validate_request_id(NAMED_PROOF_REQUEST)
    elif event == "workflow_dispatch":
        basename = validate_basename(environ.get("RAW_BUILD_BASENAME", ""))
        request_id = validate_request_id(environ.get("RAW_BUILD_REQUEST_ID", ""))
    elif event in {"push", "pull_request"}:
        basename, request_id = DEFAULT_BASENAME, ""
    else:
        raise ValueError("invalid_desktop_build_event")
    names = artifact_names(basename, request_id)
    if proof:
        names["artifact_name"] = NAMED_PROOF_ARTIFACT
    return {"BUILD_" + key.upper(): val for key, val in names.items()}


def package_artifact(payload_parent: Path, output: Path, basename: str,
                     request_id: str, commit_sha: str) -> dict[str, str]:
    names = artifact_names(basename, request_id)
    if _COMMIT.fullmatch(commit_sha) is None:
        raise ValueError("invalid_desktop_build_commit")
    payload = payload_parent / basename
    if not payload.is_dir() or payload.is_symlink():
        raise ValueError("desktop_build_payload_missing")
    required = (names["exe_name"], "Qt6Core.dll", "Qt6Gui.dll", "Qt6Widgets.dll",
                "Qt6Network.dll", "platforms/qwindows.dll", "qt-desktop-build.md")
    if any(not (payload / rel).is_file() or (payload / rel).stat().st_size <= 0 for rel in required):
        raise ValueError("desktop_build_required_file_missing")
    if not any(path.is_file() and path.stat().st_size > 0 for path in (payload / "tls").glob("*.dll")):
        raise ValueError("desktop_build_tls_missing")
    # Fresh staging only; never accept a renamed old executable or a second
    # unexpected executable. The build calls windeployqt on the named file.
    executables = [p for p in payload.iterdir() if p.suffix.lower() == ".exe"]
    if {p.name for p in executables} != {names["exe_name"]}:
        raise ValueError("desktop_build_unexpected_executable")
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        raise ValueError("desktop_build_output_not_empty")
    zip_path = output / names["zip_name"]
    with ZipFile(zip_path, "x", compression=ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(payload.rglob("*")):
            if path.is_symlink():
                raise ValueError("desktop_build_payload_symlink")
            if path.is_file():
                archive.write(path, path.relative_to(payload_parent).as_posix())
    digest = hashlib.sha256()
    with zip_path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    manifest = {key: names[key] for key in ("basename", "request_id", "exe_name", "zip_name")}
    manifest.update(commit_sha=commit_sha, zip_sha256=digest.hexdigest())
    (output / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    check = sub.add_parser("validate-name")
    check.add_argument("basename")
    sub.add_parser("prepare")
    pack = sub.add_parser("package")
    pack.add_argument("--payload-parent", type=Path, required=True)
    pack.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.action == "validate-name":
            validate_basename(args.basename)
        elif args.action == "prepare":
            values = prepare_environment(os.environ)
            # Only allowlisted ASCII/Hangul, spaces, digits, underscore, hyphen.
            # The UUID and fixed variable names cannot embed line delimiters.
            with Path(os.environ["GITHUB_ENV"]).open("a", encoding="utf-8", newline="\n") as file:
                for key, value in values.items():
                    file.write(f"{key}={value}\n")
            with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8", newline="\n") as file:
                file.write(f"artifact_name={values['BUILD_ARTIFACT_NAME']}\n")
        else:
            request_id = os.environ.get("BUILD_REQUEST_ID", "")
            if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
                validate_request_id(request_id)
            package_artifact(args.payload_parent, args.output, os.environ["BUILD_BASENAME"],
                             request_id, os.environ["GITHUB_SHA"])
    except (OSError, ValueError, KeyError):
        # Never reflect arbitrary inputs nor credentials in CI error strings.
        print("Desktop build input or artifact validation failed.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
