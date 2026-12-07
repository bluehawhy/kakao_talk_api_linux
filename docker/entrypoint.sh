#!/bin/sh
set -eu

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

def child(parent, name):
    return next((node for node in parent if node.tag.rsplit("}", 1)[-1] == name), None)

desktops = child(root, "desktops")
number = child(desktops, "number") if desktops is not None else None
if number is None:
    raise SystemExit("Openbox configuration has no desktop count")
number.text = "1"
names = child(desktops, "names")
if names is not None:
    children = list(names)
    for name in children[1:]:
        names.remove(name)

mouse = child(root, "mouse")
root_context = next(
    (node for node in mouse if node.tag.rsplit("}", 1)[-1] == "context" and node.get("name") == "Root"),
    None,
) if mouse is not None else None
if root_context is not None:
    for binding in list(root_context):
        if binding.tag.rsplit("}", 1)[-1] != "mousebind":
            continue
        actions = [binding.get("action", "")] + [
            action.get("name", "") for action in binding
            if action.tag.rsplit("}", 1)[-1] == "action"
        ]
        if binding.get("button") in {"Up", "Down"} and any(action.startswith("Desktop") for action in actions):
            root_context.remove(binding)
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

find_kakao_executable() {
  preferred_exe="$WINEPREFIX/drive_c/Program Files/Kakao/KakaoTalk/KakaoTalk.exe"
  if [ -f "$preferred_exe" ]; then
    printf '%s\n' "$preferred_exe"
    return 0
  fi
  candidate_exe=$(find "$WINEPREFIX/drive_c" -iname 'KakaoTalk.exe' -print -quit 2>/dev/null || true)
  # Wine/Windows installers can leave the launcher as a symlink. Match the
  # filename regardless of inode type, then follow it when checking usability.
  if [ -n "$candidate_exe" ] && [ -f "$candidate_exe" ]; then
    printf '%s\n' "$candidate_exe"
  fi
}
bootstrap_wine() {
  prefix_windows="$WINEPREFIX/drive_c/windows"
  prefix_system32="$prefix_windows/system32"
  prefix_syswow64="$prefix_windows/syswow64"
  kakao_exe=$(find_kakao_executable)
  if [ -z "$kakao_exe" ]; then
    kakao_exe="$WINEPREFIX/drive_c/Program Files/Kakao/KakaoTalk/KakaoTalk.exe"
  else
    echo "Detected KakaoTalk executable in Wine prefix: $kakao_exe"
  fi

  current_mode="${install_mode:-auto}"
  kakao_install_complete=0
  if [ -f "$kakao_exe" ] &&
    [ "$current_mode" != "install_required" ] &&
    [ "$current_mode" != "install_failed" ]; then
    # KakaoTalk.exe is the durable installation marker. Older entrypoint
    # versions may have changed the saved mode back to "installing" during
    # Wine bootstrap, so do not trust that mode over the installed file.
    kakao_install_complete=1
  fi
  if [ "$kakao_install_complete" -eq 1 ]; then
    echo "KakaoTalk is already installed; skipping Wine bootstrap and restoring its login window: $kakao_exe"
    set_install_mode installed
    set_install_stage complete
    set_state launching
    LANG=ko_KR.UTF-8 wine "$kakao_exe" &
    wine_pid=$!
    login_visible=0
    for attempt in $(seq 1 120); do
      if xdotool search --onlyvisible --name '^(카카오톡|KakaoTalk)$' >/dev/null 2>&1; then
        login_visible=1
        break
      fi
      if ! kill -0 "$wine_pid" 2>/dev/null; then
        break
      fi
      sleep 1
    done
    if [ "$login_visible" -eq 1 ]; then
      set_state process_running
      echo "KakaoTalk login window is visible after restart: $kakao_exe"
      while xdotool search --onlyvisible --name '^(카카오톡|KakaoTalk)$' >/dev/null 2>&1; do
        sleep 3
      done
      wait "$wine_pid" 2>/dev/null || true
      set_state process_exited
      echo 'KakaoTalk login window closed.'
    elif kill -0 "$wine_pid" 2>/dev/null; then
      set_state launching
      echo "KakaoTalk process is still starting, but its login window was not detected within 120 seconds: $kakao_exe" >&2
      wait "$wine_pid" 2>/dev/null || true
      set_state process_exited
    else
      wait "$wine_pid" 2>/dev/null || true
      login_visible=0
      for attempt in $(seq 1 15); do
        if xdotool search --onlyvisible --name '^(카카오톡|KakaoTalk)$' >/dev/null 2>&1; then
          login_visible=1
          break
        fi
        sleep 1
      done
      if [ "$login_visible" -eq 1 ]; then
        set_state process_running
        echo "KakaoTalk login window appeared after the Wine launcher exited: $kakao_exe"
        while xdotool search --onlyvisible --name '^(카카오톡|KakaoTalk)$' >/dev/null 2>&1; do
          sleep 3
        done
        set_state process_exited
      else
        set_state process_exited
        echo "KakaoTalk Wine launcher exited before its login window appeared: $kakao_exe" >&2
      fi
    fi
    return
  fi

  if [ "$WINEPREFIX" = "/data/wine/wine64" ] && [ ! -f "$kakao_exe" ]; then
    prefix_has_metadata=0
    if [ -f "$WINEPREFIX/system.reg" ] || [ -f "$WINEPREFIX/user.reg" ] || [ -f "$WINEPREFIX/userdef.reg" ]; then
      prefix_has_metadata=1
    fi
    prefix_incomplete=0
    if [ "$prefix_has_metadata" -eq 1 ]; then
      for required_dll in \
        "$prefix_system32/kernel32.dll" \
        "$prefix_system32/ntdll.dll" \
        "$prefix_syswow64/kernel32.dll" \
        "$prefix_syswow64/ntdll.dll"; do
        if [ ! -e "$required_dll" ]; then
          prefix_incomplete=1
          break
        fi
      done
    fi
    if [ "$prefix_incomplete" -eq 1 ]; then
      echo "$(date '+%Y-%m-%dT%H:%M:%S%z') Detected incomplete Wine prefix: registry metadata exists but required Windows DLLs are missing; KakaoTalk is not installed."
      echo 'Removing only the incomplete Wine prefix before a clean initialization retry.'
      rm -rf -- "$WINEPREFIX"
      mkdir -p "$WINEPREFIX"
    fi
  fi
  if [ "$current_mode" != "installing" ] && [ "$current_mode" != "kakao_requested" ]; then
    # Persist an in-progress mode before bootstrap so the dashboard does not
    # offer another Wine/Kakao start button while this automatic flow runs.
    set_install_mode wine_requested
    install_mode=wine_requested
    current_mode=wine_requested
  fi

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
    current_mode="${install_mode:-auto}"
    if [ "$current_mode" = "installing" ] || [ "$current_mode" = "kakao_requested" ]; then
      echo 'Resuming KakaoTalk setup after container restart; preserving the existing Wine prefix.'
      set_install_mode installing
      current_mode=installing
    elif [ "$current_mode" = "installed" ]; then
      echo 'Installed mode has no KakaoTalk executable; retrying the KakaoTalk installation.'
      set_install_mode installing
      current_mode=installing
    else
      echo 'Wine environment is ready; automatically continuing with KakaoTalk installation.'
      set_install_mode installing
      current_mode=installing
    fi
    exe=$(find_kakao_executable)
    if [ -z "$exe" ]; then
      exe="$WINEPREFIX/drive_c/Program Files/Kakao/KakaoTalk/KakaoTalk.exe"
      if [ "$current_mode" = "installed" ]; then
        echo "Installed marker exists but KakaoTalk.exe was not found; retrying KakaoTalk setup."
        set_install_mode installing
        current_mode=installing
      fi
    else
      echo "Detected KakaoTalk executable: $exe"
    fi
    installer=/opt/installer/KakaoTalk_Setup.exe
    installer_url="${KAKAO_INSTALLER_URL:-https://lk.kakaocdn.net/talkpc/talk/qwin64/KakaoTalk_Setup.exe}"
    mkdir -p /opt/installer
    new_installer=0
    if [ "$current_mode" = "installing" ] && [ ! -s "$installer" ] && [ ! -f "$exe" ]; then
      set_state downloading_installer
      set_install_stage installer_download
      echo "Downloading KakaoTalk installer from $installer_url."
      if ! curl --fail --location --silent --show-error --retry 3 --retry-delay 2 \
        --connect-timeout 20 --max-time 900 "$installer_url" --output "${installer}.tmp"; then
        rm -f "${installer}.tmp"
        set_install_mode install_failed
        set_state installer_download_failed
        set_install_stage failed_installer_download
        echo 'KakaoTalk installer download failed. Ensure the configured KakaoTalk download URL is reachable.' >&2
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
    if [ "$current_mode" = "installing" ] && { [ ! -f "$exe" ] || [ "$new_installer" -eq 1 ]; }; then
      set_state installing
      set_install_stage kakao_installation
      echo 'Running KakaoTalk installer interactively with ko_KR.UTF-8.'
      if LANG=ko_KR.UTF-8 wine "$installer"; then
        installer_status=0
      else
        installer_status=$?
      fi
      echo "KakaoTalk installer exited with status ${installer_status}."
      # wineserver -w waits for every Wine process, including KakaoTalk if
      # the installer launches it from its Finish screen. The installer
      # command above has already returned, so do not wait on the whole server.
      if [ "$installer_status" -eq 0 ]; then
        set_install_mode installed
        set_install_stage complete
        if xdotool search --onlyvisible --name '^(카카오톡|KakaoTalk)$' >/dev/null 2>&1; then
          set_state process_running
          echo 'KakaoTalk login window is visible; installer exited successfully and installation is complete.'
        else
          set_state launching
          echo 'KakaoTalk installer finished; launching the installed KakaoTalk login window.'
        fi
        exe=$(find_kakao_executable)
        if [ -n "$exe" ]; then
          echo "KakaoTalk executable found after installer exit: $exe"
        fi
      else
        login_visible=0
        for attempt in $(seq 1 60); do
          if xdotool search --onlyvisible --name '^(카카오톡|KakaoTalk)$' >/dev/null 2>&1; then
            login_visible=1
            break
          fi
          sleep 1
        done
        exe=$(find_kakao_executable)
        if [ "$login_visible" -eq 1 ] || [ -n "$exe" ]; then
          set_install_mode installed
          set_install_stage complete
          if [ "$login_visible" -eq 1 ]; then
            set_state process_running
            echo 'KakaoTalk login window detected after installer exit; installation stage is complete.'
          else
            echo "KakaoTalk executable found after installer exit: $exe"
          fi
        else
          set_install_mode install_failed
          set_state install_failed
          set_install_stage failed_kakao_installation
          echo 'KakaoTalk installer exited unsuccessfully without a visible login window or discoverable KakaoTalk.exe.' >&2
          return
        fi
      fi
    fi
    exe=$(find_kakao_executable)
    if [ -n "$exe" ] && [ -f "$exe" ]; then
      set_install_mode installed
      set_install_stage complete
      if xdotool search --onlyvisible --name '^(카카오톡|KakaoTalk)$' >/dev/null 2>&1; then
        echo 'KakaoTalk login window is already visible; skipping duplicate launch.'
        set_state process_running
      else
        set_state launching
        wine "$exe" &
        wine_pid=$!
        for attempt in $(seq 1 60); do
          if xdotool search --onlyvisible --name '^(카카오톡|KakaoTalk)$' >/dev/null 2>&1; then
            break
          fi
          if ! kill -0 "$wine_pid" 2>/dev/null; then
            break
          fi
          sleep 1
        done
        if xdotool search --onlyvisible --name '^(카카오톡|KakaoTalk)$' >/dev/null 2>&1; then
          set_state process_running
          echo 'KakaoTalk login window detected; installation stage is complete.'
        elif kill -0 "$wine_pid" 2>/dev/null; then
          set_state process_running
          echo 'KakaoTalk process is running; the installation remains complete while its window initializes.'
        else
          set_state process_exited
          echo 'KakaoTalk process exited before its login window appeared.' >&2
        fi
        wait "$wine_pid" || true
        set_state process_exited
      fi
    fi
}
install_mode=auto
if [ -r "$INSTALL_MODE" ]; then
  install_mode=$(cat "$INSTALL_MODE")
fi
case "$install_mode" in
  install_required)
    echo 'Wine data is cleared; automatically starting Wine and KakaoTalk installation.'
    bootstrap_wine &
    bootstrap_pid=$!
    ;;
  install_failed)
    existing_kakao_exe=$(find_kakao_executable)
    if [ -n "$existing_kakao_exe" ]; then
      echo "Recovering completed KakaoTalk installation from existing executable: $existing_kakao_exe"
      install_mode=installed
      set_install_mode installed
      bootstrap_wine &
      bootstrap_pid=$!
    elif [ -f "$WINEPREFIX/.kakao-dependencies-ready" ]; then
      echo "Wine dependencies are ready; resuming KakaoTalk installation after the prior failure."
      install_mode=installing
      set_install_mode installing
      bootstrap_wine &
      bootstrap_pid=$!
    else
      echo 'Wine/KakaoTalk installation previously failed; retrying the complete installation flow.'
      bootstrap_wine &
      bootstrap_pid=$!
    fi
    ;;
  installed)
    bootstrap_wine &
    bootstrap_pid=$!
    ;;
  *)
    bootstrap_wine &
    bootstrap_pid=$!
    ;;
esac

while kill -0 "$api_pid" 2>/dev/null; do
  if ! kill -0 "$xvfb_pid" 2>/dev/null; then
    echo 'Virtual display exited.' >&2
    exit 1
  fi
  sleep 3
done
wait "$api_pid"
