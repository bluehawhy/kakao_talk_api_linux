"""Verified single paste into the one owned native search Edit; fixed receipts only."""
import subprocess
from app.desktop.desktop_control import DesktopError, native_context_env

class SearchClipboardError(DesktopError):
    def __init__(self,reason,attempted=True):
        super().__init__(reason)
        self.reason,self.attempted=reason,attempted


_CLIPBOARD_PROGRESS=frozenset((
    b"foreground",b"initialize_com",b"create_uia",b"acquire_uia_root",b"initial_target",b"find_edit",
    b"verify_edit",b"verify_native_focus",b"ready_for_lease",b"create_owner",b"publish_open",
    b"publish_empty",b"publish_unicode",b"publish_close",b"publish_sequence",b"verify_open",
    b"verify_owner",b"verify_unicode",b"verify_close",b"guard_select",b"dispatch_select",
    b"verify_after_select",b"guard_paste",b"dispatch_paste",b"focus_after_paste",b"cleanup_open",
    b"cleanup_empty",b"cleanup_close",b"destroy_owner",b"finish_com",
    b"preflight_foreground",b"preflight_uia_composer_hit",b"preflight_enabled",
    b"preflight_password",b"preflight_readonly",b"preflight_win32_focus_hit",
    b"preflight_modifier",b"lease_released",
)) | frozenset(
    b"guard_"+action+b"_"+check
    for action in (b"select",b"paste")
    for check in (b"foreground",b"uia_geometry",b"enabled",b"password",
                  b"clipboard_owner",b"clipboard_owner_final",b"win32_focus_hit",b"modifier")
)


def _clipboard_progress_line(line):
    prefix=b"search_clip_step "
    marker=line[len(prefix):] if line.startswith(prefix) else b""
    return marker if marker in _CLIPBOARD_PROGRESS else None


def _clipboard_last_progress(raw):
    # Wine stdout is never returned or logged. Only a known complete line
    # can report a stage, including when the subprocess is killed on timeout.
    for line in reversed((raw or b"")[-8192:].splitlines(keepends=True)):
        if line.endswith(b"\n"):
            marker=_clipboard_progress_line(line.rstrip(b"\r\n"))
            if marker is not None:
                return marker.decode("ascii")
    return "unavailable"


def paste_search_once(xid,rect,query,*,timeout):
    try:
        proc=subprocess.run(
            ["wine","/opt/kakao/kakao-accessibility.exe","staged_search_clipboard",query,rect],
            stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
            timeout=timeout,check=False,env=native_context_env(xid))
    except subprocess.TimeoutExpired as exc:
        error=SearchClipboardError("native_search_clipboard_unconfirmed",True)
        error.clipboard_progress=_clipboard_last_progress(exc.output)
        raise error from None
    except OSError:
        raise SearchClipboardError("native_search_clipboard_unconfirmed",True) from None
    if proc.returncode in {30,31,32,90,91,92,93,94,95,96}:
        return "prekey","native_target_refused"
    if proc.returncode or len(proc.stdout)>8192:
        raise SearchClipboardError("native_search_clipboard_unconfirmed",True)
    lines=proc.stdout.splitlines()
    receipts=[(i,line) for i,line in enumerate(lines)
              if line and _clipboard_progress_line(line) is None]
    stages={
        b"prekey":{b"focus_unverified",b"clipboard_publish_failed",b"clipboard_payload_unverified",
                   b"focus_or_lease_changed",b"provider_changed"},
        b"attempted":{b"selection_unconfirmed",b"clipboard_payload_unverified_after_select",
                      b"focus_or_lease_changed_after_select",b"paste_unconfirmed",
                      b"focus_changed_after_paste",b"paste_sent"},
    }
    parts=receipts[0][1].split() if len(receipts)==1 else []
    if len(parts)!=3 or parts[0]!=b"search_clipboard" or parts[2] not in stages.get(parts[1],set()):
        raise SearchClipboardError("native_search_clipboard_unconfirmed",True)
    if (parts[2]==b"paste_sent" and not any(
            _clipboard_progress_line(line)==b"lease_released" for line in lines[receipts[0][0]+1:])):
        # A paste receipt printed before native cleanup is not a safe
        # point at which to resume querying the active UIA provider.
        raise SearchClipboardError("native_search_clipboard_unconfirmed",True)
    return parts[1].decode("ascii"),parts[2].decode("ascii")
