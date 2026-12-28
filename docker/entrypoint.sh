#!/bin/sh
set -eu

# The container image owns /etc/localtime (Asia/Seoul). Wine 11.8's
# Windows CRT cannot interpret the Linux IANA string TZ=Asia/Seoul;
# it can calculate a zero offset even while the Linux clock is +0900.
# Let both Win32 and CRT use the image's real system zone, not a TZ override.
# A Korean POSIX fallback is needed only if an external mount replaced the
# expected localtime link. Preserve other explicitly configured TZ values.
configure_timezone() {
  case "${TZ:-}" in
    ""|Asia/Seoul|:Asia/Seoul|ROK|:ROK)
      localtime_target=$(readlink -f /etc/localtime 2>/dev/null || true)
      seoul_target=$(readlink -f /usr/share/zoneinfo/Asia/Seoul 2>/dev/null || true)
      if [ -n "$seoul_target" ] && [ "$localtime_target" = "$seoul_target" ]; then
        unset TZ
        KAKAO_TIMEZONE_MODE=korea_localtime
      else
        TZ=KST-9
        export TZ
        KAKAO_TIMEZONE_MODE=korea_posix
      fi ;;
    KST-9)
      KAKAO_TIMEZONE_MODE=korea_posix ;;
    *)
      KAKAO_TIMEZONE_MODE=admin_override ;;
  esac
  linux_offset=$(date '+%z' 2>/dev/null || true)
  case "$linux_offset" in
    [+-][0-9][0-9][0-9][0-9]) ;;
    *) linux_offset=unknown ;;
  esac
  printf 'KAKAO_TIMEZONE mode=%s linux_offset=%s\n' "$KAKAO_TIMEZONE_MODE" "$linux_offset"
  if [ "$KAKAO_TIMEZONE_MODE" != admin_override ] && [ "$linux_offset" != +0900 ]; then
    echo 'KAKAO_TIMEZONE warning=linux_kst_unverified' >&2
  fi
}
configure_timezone

# Dashboard runtime variables can override the Docker image PATH. Keep every
# Wine command on the pinned staging build used to create this image.
WINE_RUNTIME_BIN=/opt/wine-11.8-staging-amd64-wow64/bin
# Create a normal 64-bit prefix. The bundled Wine 11 WoW64 runtime supports
# 32-bit applications in this prefix; WINEARCH=wow64 is for switching an
# existing prefix to new WoW64 mode, not for choosing the prefix architecture.
WINEARCH=win64
export WINEARCH
if [ -x "$WINE_RUNTIME_BIN/wine" ]; then
  PATH="$WINE_RUNTIME_BIN:${PATH:-/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin}"
  WINE="$WINE_RUNTIME_BIN/wine"
  WINE64="$WINE_RUNTIME_BIN/wine"
  WINEBOOT="$WINE_RUNTIME_BIN/wineboot"
  WINESERVER="$WINE_RUNTIME_BIN/wineserver"
  WINELOADER="$WINE"
  XMODIFIERS="@im=fcitx"
  GTK_IM_MODULE=fcitx
  QT_IM_MODULE=fcitx
  export PATH WINE WINE64 WINEBOOT WINESERVER WINELOADER XMODIFIERS GTK_IM_MODULE QT_IM_MODULE
  echo "Using $(wine --version) from $WINE_RUNTIME_BIN."
  echo "Wine tools: wineboot=$WINEBOOT wineserver=$WINESERVER."
else
  echo "Pinned Wine 11.8 runtime is missing: $WINE_RUNTIME_BIN" >&2
  exit 1
fi

STATE=/tmp/kakao-runtime-state
INSTALL_STAGE=/tmp/kakao-install-stage
INSTALL_MODE=/data/wine/.kakao-install-mode
set_state() {
  printf '%s\n' "$1" > "${STATE}.tmp"
  mv "${STATE}.tmp" "$STATE"
  echo "$(date '+%Y-%m-%dT%H:%M:%S%z') Runtime state: $1"
}
set_install_stage() {
  printf '%s\n' "$1" > "${INSTALL_STAGE}.tmp"
  mv "${INSTALL_STAGE}.tmp" "$INSTALL_STAGE"
  echo "$(date '+%Y-%m-%dT%H:%M:%S%z') Installation stage: $1"
}
set_install_mode() {
  printf '%s\n' "$1" > "${INSTALL_MODE}.tmp"
  mv "${INSTALL_MODE}.tmp" "$INSTALL_MODE"
}
wine_prefix_ready() {
  [ -s "$WINEPREFIX/system.reg" ] && [ -f "$WINEPREFIX/.kakao-dependencies-ready" ] || return 1
  for arch in system32 syswow64; do
    for dll in kernel32.dll ntdll.dll; do
      [ -s "$WINEPREFIX/drive_c/windows/$arch/$dll" ] || return 1
    done
  done
}

find_kakao_executable() (
  drive="$WINEPREFIX/drive_c"
  [ -d "$drive" ] && [ ! -L "$drive" ] || return 0
  # The Qt client is installed as bin/KakaoTalkUI.exe. Prefer it over
  # legacy clients, even when an upgrade left both executables behind.
  # Check the Windows MZ header before accepting a candidate. GNU
  # find -P never follows Wine's links to the host (including user folders).
  for pattern in '*/bin/KakaoTalkUI.exe' '*/KakaoTalk.exe'; do
    match=$(find -P "$drive" -xdev -maxdepth 12 -ipath "$pattern" \
      \( -ipath "$drive/Program Files/*" -o -ipath "$drive/Program Files (x86)/*" \
         -o \( -ipath "$drive/users/*/AppData/Local/*" ! -ipath '*/Local/Temp/*' \) \
         -o \( ! -ipath "$drive/users/*" ! -ipath "$drive/windows/*" \
                \( -ipath '*/Kakao/*' -o -ipath '*/KakaoTalk/*' \) \) \) \
      -type f -size +0c -exec sh -c 'test "$(head -c 2 -- "$1")" = MZ' sh {} \; \
      -print -quit 2>/dev/null || true)
    if [ -n "$match" ]; then
      printf '%s\n' "$match"
      return 0
    fi
  done
)

kakao_client_visible() {
  # "KakaoTalk Setup" / "카카오톡 설치" are not the running client.
  xdotool search --onlyvisible --name '^[[:space:]]*(KakaoTalk( Login)?|카카오톡( 로그인)?)[[:space:]]*$' >/dev/null 2>&1
}
kakao_setup_visible() {
  xdotool search --onlyvisible --name '^[[:space:]]*(KakaoTalk Setup|카카오톡 설치|Installer Language)[[:space:]]*$' >/dev/null 2>&1
}
cleanup() {
  for pid in "${api_pid:-}" "${bootstrap_pid:-}" "${wm_pid:-}" "${xvfb_pid:-}"; do
    [ -z "$pid" ] || kill "$pid" 2>/dev/null || true
  done
  for pid in "${api_pid:-}" "${bootstrap_pid:-}" "${wm_pid:-}" "${xvfb_pid:-}"; do
    [ -z "$pid" ] || wait "$pid" 2>/dev/null || true
  done
}
trap cleanup EXIT
trap 'exit 143' INT TERM
rm -f /tmp/kakao-debug-state
set_state starting
# Remove a stale display lock left by an interrupted restart.
display_number=${DISPLAY#*:}
display_number=${display_number%%.*}
lock_file="/tmp/.X${display_number}-lock"
socket_file="/tmp/.X11-unix/X${display_number}"
if [ -e "$lock_file" ]; then
  old_pid=$(tr -cd '0-9' < "$lock_file" 2>/dev/null || true)
  old_name=""
  if [ -n "$old_pid" ]; then
    old_name=$(ps -p "$old_pid" -o comm= 2>/dev/null || true)
  fi
  if [ "$old_name" = "Xvfb" ]; then
    kill "$old_pid" 2>/dev/null || true
    sleep 1
    kill -0 "$old_pid" 2>/dev/null && kill -KILL "$old_pid" 2>/dev/null || true
  fi
  rm -f "$lock_file" "$socket_file"
fi
# X11 is reachable only on this project's private Function network.
Xvfb "$DISPLAY" -screen 0 1280x800x24 -listen tcp -ac &

xvfb_pid=$!
sleep 2
if ! kill -0 "$xvfb_pid" 2>/dev/null; then
  echo 'Virtual display failed to start.' >&2
  exit 1
fi
# Keep one Openbox workspace and disable the root-window wheel bindings that
# switch workspaces when a noVNC user scrolls over the desktop background.
openbox_config=/tmp/kakao-openbox-rc.xml
cp /etc/xdg/openbox/rc.xml "$openbox_config"
python - "$openbox_config" <<'PY'
import sys
import xml.etree.ElementTree as ET

path = sys.argv[1]
tree = ET.parse(path)
root = tree.getroot()
# Openbox's shipped XML can use a default namespace.
ns = root.tag.split("}")[0] + "}" if root.tag.startswith("{") else ""
def tag(name):
    return ns + name

desktops = root.find(tag("desktops"))
if desktops is None:
    desktops = ET.SubElement(root, tag("desktops"))
number = desktops.find(tag("number"))
if number is None:
    number = ET.SubElement(desktops, tag("number"))
number.text = "1"
names = desktops.find(tag("names"))
if names is not None:
    for name in list(names)[1:]:
        names.remove(name)
mouse = root.find(tag("mouse"))
if mouse is not None:
    for context in mouse.findall(tag("context")):
        if context.get("name") != "Root":
            continue
        for binding in list(context.findall(tag("mousebind"))):
            actions = [binding.get("action", "")] + [action.get("name", "") for action in binding.findall(tag("action"))]
            if binding.get("button") in {"Up", "Down"} and any(action.startswith("Desktop") for action in actions):
                context.remove(binding)

keyboard = root.find(tag("keyboard"))
if keyboard is None:
    keyboard = ET.SubElement(root, tag("keyboard"))
for binding in list(keyboard.findall(tag("keybind"))):
    if binding.get("key") == "C-A-F10":
        keyboard.remove(binding)
binding = ET.SubElement(keyboard, tag("keybind"), {"key": "C-A-F10"})
ET.SubElement(binding, tag("action"), {"name": "ToggleMaximize"})
if ns:
    ET.register_namespace("", ns[1:-1])
tree.write(path, encoding="UTF-8", xml_declaration=True)
PY
echo 'Openbox configured with one workspace and no root-window scroll switching.'
openbox --config-file "$openbox_config" >/dev/null 2>&1 &
wm_pid=$!
# Run Fcitx in the same Xvfb session so VNC users can compose Korean input.
if command -v dbus-launch >/dev/null 2>&1 && command -v fcitx5 >/dev/null 2>&1; then
  eval "$(dbus-launch --sh-syntax)"
  fcitx5 -d --replace
  sleep 1
  if command -v fcitx5-remote >/dev/null 2>&1 && fcitx5-remote -n >/dev/null 2>&1; then
    echo "Fcitx 5 started for X display $DISPLAY with the Hangul input method configured."
  else
    echo "Fcitx 5 started, but its input method status could not be confirmed." >&2
  fi
else
  echo "Fcitx 5 or dbus-launch is unavailable; Korean IME support is disabled." >&2
fi
# Capture pending intent before HTTP starts; the API worker owns recovery.
reinstall_pending_at_boot=0
if python -m app.install.reinstall pending; then
  reinstall_pending_at_boot=1
fi
# Start HTTP before Wine installation completes so failures remain observable.
uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8100}" --no-access-log &
api_pid=$!
wine_process_snapshot() {
  python - <<'PY'
from pathlib import Path

needles = ("wine", "wineserver", "winedevice", "rundll32", "strace", "timeout")
seen = 0
for proc in sorted(Path("/proc").iterdir(), key=lambda item: int(item.name) if item.name.isdigit() else -1):
    if not proc.name.isdigit():
        continue
    try:
        raw = (proc / "cmdline").read_bytes()
        cmdline = raw.replace(bytes([0]), b" ").decode(errors="replace").strip()
        comm = (proc / "comm").read_text(errors="replace").strip()
        if not any(word in (comm + " " + cmdline).lower() for word in needles):
            continue
        fields = {}
        for line in (proc / "status").read_text(errors="replace").splitlines():
            if ":" in line:
                key, value = line.split(":", 1)
                if key in ("Name", "State", "PPid", "Threads", "VmRSS"):
                    fields[key] = value.strip()
        try:
            wchan = (proc / "wchan").read_text(errors="replace").strip()
        except OSError:
            wchan = "unavailable"
        # Reading /proc/<pid>/syscall requires ptrace permission and creates
        # noisy kernel audit messages on this host. Keep snapshots non-invasive.
        syscall = "not collected (ptrace disabled)"
        try:
            exe = str((proc / "exe").resolve())
        except OSError:
            exe = "unavailable"
        try:
            cwd = str((proc / "cwd").resolve())
        except OSError:
            cwd = "unavailable"
        print(
            "pid={} name={} state={} ppid={} threads={} rss={} wchan={} syscall={} exe={} cwd={} cmd={}".format(
                proc.name, fields.get("Name", comm), fields.get("State", "?"),
                fields.get("PPid", "?"), fields.get("Threads", "?"),
                fields.get("VmRSS", "?"), wchan, syscall, exe, cwd, cmdline[:350]
            ),
            flush=True,
        )
        try:
            fds = []
            for fd in sorted((proc / "fd").iterdir(), key=lambda item: int(item.name) if item.name.isdigit() else -1)[:12]:
                try:
                    fds.append("{}->{}".format(fd.name, fd.resolve()))
                except OSError:
                    pass
            if fds:
                print("  fds=" + " | ".join(fds), flush=True)
        except OSError:
            pass
        seen += 1
        if seen >= 30:
            print("Process snapshot truncated at 30 matching processes.", flush=True)
            break
    except (OSError, PermissionError):
        pass
if seen == 0:
    print("No matching Wine/bootstrap processes found.", flush=True)
PY
}

# Run once on the existing ready Wine prefix before the ordinary launch.
# A diagnostic failure does not block the application, change a registry
# value, reset the prefix, or dispatch any GUI action.
log_wine_clock() {
  if [ ! -r /opt/kakao/kakao-clock-probe.exe ]; then
    echo 'KAKAO_WINE_CLOCK probe=unavailable'
    return
  fi
  set --
  if [ "${KAKAO_TIMEZONE_MODE:-admin_override}" != admin_override ]; then
    set -- --expect-kst
  fi
  if timeout --foreground --signal=TERM --kill-after=2s 8s wine /opt/kakao/kakao-clock-probe.exe "$@"; then
    echo 'KAKAO_WINE_CLOCK probe=complete'
  else
    echo 'KAKAO_WINE_CLOCK probe=unverified'
  fi
}

launch_kakao() {
  exe="$1"
  set_install_mode installed
  executable_size=$(wc -c < "$exe" | tr -d '[:space:]')
  echo "KAKAO_INSTALL_RESULT=success executable=${exe##*/} bytes=$executable_size installer_exit=${installer_status:-not_run}"
  echo "KakaoTalk executable confirmed as a non-empty file in the Wine prefix."
  log_wine_clock
  if kakao_client_visible; then
    echo "KakaoTalk window is already open; skipping a duplicate launch."
    set_state launching
    set_install_stage launching
    return
  fi
  echo "Launching KakaoTalk from its confirmed Wine path."
  set_install_stage launching
  set_state launching
  wine "$exe" &
  wine_pid=$!
  wait "$wine_pid" || true
  # The Wine launcher can exit before its GUI. Do not finalize a still-visible
  # wizard or overwrite stage from the reinstall worker / UI supervisor.
  if [ "$(cat "$INSTALL_MODE" 2>/dev/null || true)" = installed ]; then
    case "$(cat "$INSTALL_STAGE" 2>/dev/null || true)" in
      launching|complete)
        if kakao_setup_visible; then
          set_state launch_unconfirmed
          set_install_stage reinstall_confirmation_required
        elif ! kakao_client_visible; then
          # A Wine launcher exit plus no visible title is not evidence
          # that the installed PE stopped. The Python supervisor can verify
          # the actual process identity separately.
          set_state launch_unconfirmed
          set_install_stage installed_client_unverified
        fi ;;
    esac
  fi
}

bootstrap_wine() {
  # Capture the persisted install intent before startup changes the mode.
  startup_install_mode=auto
  if [ -r "$INSTALL_MODE" ]; then
    startup_install_mode=$(cat "$INSTALL_MODE" 2>/dev/null || printf 'auto')
  fi
  case "$startup_install_mode" in
    auto|install_required|install_requested|wine_requested|wine_ready|kakao_requested|installing|install_failed|installed) ;;
    *) startup_install_mode=auto ;;
  esac
  echo "$(date '+%Y-%m-%dT%H:%M:%S%z') Persistent KakaoTalk install mode at startup: $startup_install_mode."
  # A desktop image update is not an install/reset request. Reuse the
  # verified prefix even after a false "install_failed" on an older image.
  exe=$(find_kakao_executable)
  if [ -s "$exe" ] && wine_prefix_ready; then
    echo "KAKAO_INSTALL_DISCOVERY decision=reuse startup_mode=$startup_install_mode executable=${exe##*/} wine_ready=1"
    echo 'Reusing the existing Wine prefix and KakaoTalk client.'
    launch_kakao "$exe"
    return
  fi

  if [ -s "$exe" ]; then
    echo "KAKAO_INSTALL_DISCOVERY decision=repair_wine startup_mode=$startup_install_mode executable=${exe##*/} wine_ready=0"
  else
    echo "KAKAO_INSTALL_DISCOVERY decision=check_after_wine startup_mode=$startup_install_mode executable=missing"
  fi

  # Repair missing Wine files in place. Never delete the persistent prefix
  # here; only the authenticated DELETE_WINE_DATA operation may reset it.
  if [ "$startup_install_mode" = auto ] && [ -f "$WINEPREFIX/system.reg" ]; then
    startup_install_mode=existing_prefix
  fi
  prefix_syswow64="$WINEPREFIX/drive_c/windows/syswow64"
  # Wine 11 prefix bootstrap can time out if the Z: drive is not the
  # filesystem root. Set it explicitly before wineboot creates its devices.
  prefix_dosdevices="$WINEPREFIX/dosdevices"
  mkdir -p "$prefix_dosdevices"
  # On a blank prefix, wineboot can start the wine.inf SetupAPI import before
  # the Windows destination tree exists. SetupAPI then reports error=3 for
  # every system DLL and waits until the bootstrap timeout. Pre-create the
  # standard drive mapping and destination directories so wine.inf can copy
  # the 64-bit and WoW64 files into place.
  mkdir -p \
    "$WINEPREFIX/drive_c/windows/system32/drivers" \
    "$WINEPREFIX/drive_c/windows/syswow64" \
    "$WINEPREFIX/drive_c/windows/system" \
    "$WINEPREFIX/drive_c/windows/Fonts" \
    "$WINEPREFIX/drive_c/users/app"
  ln -sfn ../drive_c "$prefix_dosdevices/c:"
  ln -sfn / "$prefix_dosdevices/z:"
  echo "Wine prefix Z: target: $(readlink -e "$prefix_dosdevices/z:" || echo unavailable)"
  set_install_mode installing
  set_state initializing
  set_install_stage wine_initialization
  wineboot_log=/tmp/kakao-wineboot.log
  rm -f "$wineboot_log"
  wineboot_monitor_log=/tmp/kakao-wineboot-processes.log
  rm -f "$wineboot_monitor_log"
  wineboot_started=$(date +%s)
  echo "$(date '+%Y-%m-%dT%H:%M:%S%z') Starting Wine initialization without ptrace tracing (600s max)."
  echo "Wine initialization config: binary=$WINEBOOT version=$(wine --version) prefix=$WINEPREFIX display=$DISPLAY arch=$WINEARCH lang=$LANG."
  echo 'Wine prefix bootstrap temporarily disables winegstreamer to avoid a known prefix-creation hang in some environments.'
  WINEARCH="$WINEARCH" WINEDEBUG=+timestamp,+pid,+tid,err+all WINEDLLOVERRIDES=winegstreamer= \
    timeout --signal=TERM --kill-after=10s 600s \
    "$WINEBOOT" --init >"$wineboot_log" 2>&1 &
  wineboot_pid=$!
  (
    while kill -0 "$wineboot_pid" 2>/dev/null; do
      echo "--- process snapshot $(date '+%Y-%m-%dT%H:%M:%S%z') ---"
      wine_process_snapshot
      sleep 10
    done
  ) >>"$wineboot_monitor_log" 2>&1 &
  wineboot_monitor_pid=$!
  if wait "$wineboot_pid"; then
    wineboot_status=0
  else
    wineboot_status=$?
  fi
  kill "$wineboot_monitor_pid" 2>/dev/null || true
  wait "$wineboot_monitor_pid" 2>/dev/null || true
  wineboot_elapsed=$(($(date +%s) - wineboot_started))
  echo "$(date '+%Y-%m-%dT%H:%M:%S%z') Wine initialization process finished: exit=$wineboot_status elapsed=$wineboot_elapsed s."
  if [ "$wineboot_status" -eq 0 ]; then
    for loader_dll in kernel32.dll ntdll.dll; do
      if [ ! -e "$prefix_syswow64/$loader_dll" ]; then
        echo "Wine initialization reported success but 32-bit $loader_dll is missing: $prefix_syswow64/$loader_dll" >&2
        wineboot_status=53
      fi
    done
  fi
  if [ "$wineboot_status" -eq 0 ]; then
    echo 'Wine prefix initialization completed.'
    echo 'Wine initialization log (last 80 lines):'
    tail -n 80 "$wineboot_log" || true
  else
    echo "$(date '+%Y-%m-%dT%H:%M:%S%z') Wine prefix initialization failed (exit=$wineboot_status elapsed=$wineboot_elapsed s); stopping remaining Wine processes." >&2
    echo 'Wine initialization log (last 160 lines):' >&2
    tail -n 160 "$wineboot_log" >&2 || true
    echo 'Wine loader error details:' >&2
    python - "$wineboot_log" <<'PY' >&2
from pathlib import Path
import re
import sys

log = Path(sys.argv[1])
patterns = re.compile(
    r"(err:|warn:.*(?:dll|module)|could not load|failed to load|not found|"
    r"c0000135|kernel32|ntdll)",
    re.IGNORECASE,
)
try:
    lines = log.read_text(errors="replace").splitlines()
except OSError as exc:
    print(f"Could not read Wine loader log: {type(exc).__name__}", flush=True)
else:
    matches = [line for line in lines if patterns.search(line)]
    print(f"Matching loader lines: {len(matches)}", flush=True)
    for line in matches[-240:]:
        print(line, flush=True)

runtime_root = Path("/opt/wine-11.8-staging-amd64-wow64")
for relative in (
    "lib/wine/x86_64-windows/ntdll.dll",
    "lib/wine/x86_64-windows/kernel32.dll",
    "lib/wine/i386-windows/ntdll.dll",
    "lib/wine/i386-windows/kernel32.dll",
):
    path = runtime_root / relative
    try:
        stat = path.stat()
        print(f"Bundled Wine DLL present: {path} ({stat.st_size} bytes)", flush=True)
    except OSError as exc:
        print(f"Bundled Wine DLL unavailable: {path} ({type(exc).__name__})", flush=True)

prefix = Path("/data/wine/wine64/drive_c/windows")
for subdir in ("system32", "syswow64"):
    directory = prefix / subdir
    try:
        names = sorted(child.name for child in directory.iterdir() if child.name.lower() in {"kernel32.dll", "ntdll.dll", "start.exe"})
        print(f"Wine prefix {subdir} loader files: {names}", flush=True)
    except OSError as exc:
        print(f"Wine prefix {subdir} unavailable: {type(exc).__name__}", flush=True)

wine_loader = runtime_root / "bin/wine"
if wine_loader.is_file():
    import subprocess
    result = subprocess.run(
        ["ldd", str(wine_loader)],
        capture_output=True,
        text=True,
        check=False,
    )
    missing = [line for line in (result.stdout + result.stderr).splitlines() if "not found" in line]
    print("ELF direct dependencies: " + ("; ".join(missing) if missing else "no missing direct dependencies reported"), flush=True)
else:
    print(f"Wine loader not found for ldd check: {wine_loader}", flush=True)
PY
    echo 'Wine initialization ran without ptrace tracing; see the Wine log and process snapshots above.' >&2
    echo 'Wine process snapshots collected during initialization:' >&2
    if [ -s "$wineboot_monitor_log" ]; then
      tail -n 180 "$wineboot_monitor_log" >&2 || true
    else
      echo 'No periodic process snapshots were captured.' >&2
    fi
    echo 'Wine process snapshot at failure:' >&2
    wine_process_snapshot >&2
    python - <<'PY' >&2
from pathlib import Path

prefix = Path("/data/wine/wine64")
try:
    names = sorted(child.name for child in prefix.iterdir())
    print("Wine prefix {}: entries={}".format(prefix, names[:80]), flush=True)
except OSError as exc:
    print("Wine prefix {}: {}".format(prefix, type(exc).__name__), flush=True)
PY
    timeout --signal=TERM --kill-after=5s 15s "$WINESERVER" -k >/dev/null 2>&1 || true
    timeout --signal=TERM --kill-after=5s 30s "$WINESERVER" -w >/dev/null 2>&1 || true
    set_install_mode install_failed
    set_state install_failed
    set_install_stage failed_wine_initialization
    echo 'Wine initialization failed.' >&2
    return
  fi
    echo 'Applying the X11 input style from the KakaoTalk Wine 11.8 setup.'
    if ! wine reg add 'HKEY_CURRENT_USER\Software\Wine\X11 Driver' /v InputStyle /t REG_SZ /d root /f; then
      echo 'Could not set the Wine X11 InputStyle registry value.' >&2
    fi
    if [ ! -f "$WINEPREFIX/.kakao-dependencies-ready" ]; then
      set_state installing_dependencies
      set_install_stage wine_dependencies
      echo 'Installing KakaoTalk Wine dependencies.'
      if ! winetricks -q cjkfonts vcrun2022 riched20 msftedit; then
        set_install_mode install_failed
        set_state install_failed
        set_install_stage failed_wine_dependencies
        echo 'KakaoTalk Wine dependency installation failed.' >&2
        return
      fi
      touch "$WINEPREFIX/.kakao-dependencies-ready"
    fi
    set_state wine_ready
    set_install_stage wine_ready
    set_install_mode wine_ready
    echo 'Wine environment is ready; checking the persistent prefix for KakaoTalk.'
    exe=$(find_kakao_executable)
    if [ ! -s "$exe" ]; then
      case "$startup_install_mode" in
        existing_prefix|wine_ready|installing|install_failed|installed)
          set_install_mode install_failed
          set_state install_failed
          set_install_stage failed_kakao_installation
          echo "KAKAO_INSTALL_DISCOVERY decision=retry_suppressed startup_mode=$startup_install_mode executable=missing" >&2
          echo "KAKAO_INSTALL_RESULT=failed reason=executable_missing startup_mode=$startup_install_mode retry_suppressed=1" >&2
          echo "No valid bin/KakaoTalkUI.exe or KakaoTalk.exe found after a previous '$startup_install_mode' state. Suppressing automatic installer retry on service restart; use the explicit reinstall action to try again." >&2
          return
          ;;
      esac
    fi
    installer=/opt/installer/KakaoTalk_Setup.exe
    installer_url="${KAKAO_INSTALLER_URL:-https://github.com/bluehawhy/kakao_talk_api_linux/releases/latest/download/KakaoTalk_Setup.exe}"
    mkdir -p /opt/installer
    new_installer=0
    if [ ! -s "$installer" ] && [ ! -s "$exe" ]; then
      set_install_mode installing
      set_state downloading_installer
      set_install_stage installer_download
      echo "Downloading KakaoTalk installer from ${KAKAO_INSTALLER_URL:+configured URL}${KAKAO_INSTALLER_URL:-the latest published GitHub release}."
      if ! curl --fail --location --silent --show-error --retry 3 --retry-delay 2 \
        --connect-timeout 20 --max-time 900 "$installer_url" --output "${installer}.tmp"; then
        rm -f "${installer}.tmp"
        set_install_mode install_failed
        set_state installer_download_failed
        set_install_stage failed_installer_download
        echo 'KakaoTalk installer download failed. Ensure a published release contains KakaoTalk_Setup.exe.' >&2
        return
      fi
      if [ ! -s "${installer}.tmp" ]; then
        rm -f "${installer}.tmp"
        set_install_mode install_failed
        set_state installer_download_failed
        set_install_stage failed_installer_download
        echo 'Downloaded KakaoTalk installer is empty.' >&2
        return
      fi
      mv "${installer}.tmp" "$installer"
      new_installer=1
    fi
    if [ ! -s "$exe" ] || [ "$new_installer" -eq 1 ]; then
      set_install_mode installing
      set_state installing
      set_install_stage kakao_installation
      echo "KAKAO_INSTALL_DISCOVERY decision=run_setup startup_mode=$startup_install_mode executable=missing"
      echo 'Running KakaoTalk installer interactively with ko_KR.UTF-8.'
      if LANG=ko_KR.UTF-8 wine "$installer"; then
        installer_status=0
      else
        installer_status=$?
      fi
      echo "KakaoTalk installer exited with status ${installer_status}."
      # The setup wizard may leave Wine processes alive after Finish.
      # Include the final check at 30s, rather than stopping after 14 sleeps.
      waited=0
      while :; do
        exe=$(find_kakao_executable)
        [ ! -s "$exe" ] || break
        [ "$waited" -lt 30 ] || break
        sleep 2
        waited=$((waited + 2))
      done
      if [ ! -s "$exe" ]; then
        echo "KAKAO_INSTALL_DISCOVERY decision=verification_failed startup_mode=$startup_install_mode executable=missing waited_seconds=$waited" >&2
        set_install_mode install_failed
        set_state install_failed
        set_install_stage failed_kakao_installation
        echo "KAKAO_INSTALL_RESULT=failed reason=executable_not_found installer_exit=$installer_status waited_seconds=$waited" >&2
        echo "No valid bin/KakaoTalkUI.exe or KakaoTalk.exe found in the Wine prefix after installation." >&2
      else
        echo "KAKAO_INSTALL_DISCOVERY decision=verified_after_setup startup_mode=$startup_install_mode executable=${exe##*/} waited_seconds=$waited"
      fi
    else
      echo "KAKAO_INSTALL_DISCOVERY decision=reuse_after_wine startup_mode=$startup_install_mode executable=${exe##*/}"
    fi
    if [ -s "$exe" ]; then
      launch_kakao "$exe"
    fi
}
# Reconcile persistent Wine/KakaoTalk data on every container start. A blank
# prefix or explicit install request may install KakaoTalk; a prior failed,
# interrupted, or completed attempt is not retried just because the service
# restarted. Browser sessions are only used to view the desktop.
if [ "$reinstall_pending_at_boot" -eq 0 ]; then
  bootstrap_wine &
  bootstrap_pid=$!
fi

while kill -0 "$api_pid" 2>/dev/null; do
  if ! kill -0 "$xvfb_pid" 2>/dev/null; then
    echo 'Virtual display exited.' >&2
    exit 1
  fi
  sleep 3
done
wait "$api_pid"
