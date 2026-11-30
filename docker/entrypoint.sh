#!/bin/sh
set -eu

STATE=/tmp/kakao-runtime-state
set_state() {
  printf '%s\n' "$1" > "${STATE}.tmp"
  mv "${STATE}.tmp" "$STATE"
}
cleanup() {
  [ -z "${debug_pid:-}" ] || kill "$debug_pid" 2>/dev/null || true
  [ -z "${api_pid:-}" ] || kill "$api_pid" 2>/dev/null || true
  [ -z "${wine_pid:-}" ] || kill "$wine_pid" 2>/dev/null || true
  [ -z "${wm_pid:-}" ] || kill "$wm_pid" 2>/dev/null || true
  [ -z "${xvfb_pid:-}" ] || kill "$xvfb_pid" 2>/dev/null || true
}
trap cleanup EXIT INT TERM
set_state starting
Xvfb "$DISPLAY" -screen 0 1280x800x24 -nolisten tcp &
xvfb_pid=$!
# Start HTTP immediately so setup failures are observable through /healthz.
uvicorn app.main:app --host 0.0.0.0 --port 8000 --no-access-log &
api_pid=$!
sleep 2
if ! kill -0 "$xvfb_pid" 2>/dev/null; then
  echo 'Virtual display failed to start.' >&2
  exit 1
fi
openbox >/dev/null 2>&1 &
wm_pid=$!
python -m app.debug_supervisor &
debug_pid=$!
set_state initializing
if ! wineboot --init; then
  set_state install_failed
  echo 'Wine initialization failed.' >&2
else
  exe="$WINEPREFIX/drive_c/Program Files/Kakao/KakaoTalk/KakaoTalk.exe"
  if [ ! -f "$exe" ]; then
    if [ ! -r /opt/installer/KakaoTalk_Setup.exe ]; then
      set_state installer_missing
      echo 'Place official KakaoTalk_Setup.exe in the installer directory and restart.' >&2
    else
      set_state installing
      wine /opt/installer/KakaoTalk_Setup.exe /S || true
      wineserver -w || true
      if [ ! -f "$exe" ]; then
        set_state install_failed
        echo 'KakaoTalk installation did not produce the expected executable.' >&2
      fi
    fi
  fi
  if [ -f "$exe" ]; then
    set_state launching
    wine "$exe" &
    wine_pid=$!
    # Process existence is not proof of login or working automation.
    if kill -0 "$wine_pid" 2>/dev/null; then
      set_state process_running
    else
      set_state process_exited
    fi
  fi
fi

while kill -0 "$api_pid" 2>/dev/null; do
  if [ -n "${wine_pid:-}" ] && ! kill -0 "$wine_pid" 2>/dev/null; then
    set_state process_exited
    wine_pid=
  fi
  if ! kill -0 "$xvfb_pid" 2>/dev/null; then
    echo 'Virtual display exited.' >&2
    exit 1
  fi
  sleep 3
done
wait "$api_pid"
