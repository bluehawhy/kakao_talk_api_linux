#!/bin/sh
set -eu

STATE=/tmp/kakao-runtime-state
INSTALL_STAGE=/tmp/kakao-install-stage
set_state() {
  printf '%s\n' "$1" > "${STATE}.tmp"
  mv "${STATE}.tmp" "$STATE"
}
set_install_stage() {
  printf '%s\n' "$1" > "${INSTALL_STAGE}.tmp"
  mv "${INSTALL_STAGE}.tmp" "$INSTALL_STAGE"
  echo "Installation stage: $1"
}
cleanup() {
  [ -z "${debug_pid:-}" ] || kill "$debug_pid" 2>/dev/null || true
  [ -z "${api_pid:-}" ] || kill "$api_pid" 2>/dev/null || true
  [ -z "${bootstrap_pid:-}" ] || kill "$bootstrap_pid" 2>/dev/null || true
  [ -z "${wm_pid:-}" ] || kill "$wm_pid" 2>/dev/null || true
  [ -z "${xvfb_pid:-}" ] || kill "$xvfb_pid" 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 143' INT TERM
rm -f /tmp/kakao-debug-state
set_state starting
Xvfb "$DISPLAY" -screen 0 1280x800x24 -nolisten tcp &
xvfb_pid=$!
sleep 2
if ! kill -0 "$xvfb_pid" 2>/dev/null; then
  echo 'Virtual display failed to start.' >&2
  exit 1
fi
openbox >/dev/null 2>&1 &
wm_pid=$!
python -m app.debug_supervisor &
debug_pid=$!
# Take the viewer's startup snapshot before accepting configuration changes.
for i in 1 2 3 4 5; do
  [ ! -f /tmp/kakao-debug-state ] || break
  sleep 1
done
# Start HTTP before Wine installation completes so failures remain observable.
uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}" --no-access-log &
api_pid=$!
bootstrap_wine() {
  set_state initializing
  set_install_stage wine_initialization
  if ! wineboot --init; then
    set_state install_failed
    set_install_stage failed_wine_initialization
    echo 'Wine initialization failed.' >&2
  else
    if [ ! -f "$WINEPREFIX/.kakao-dependencies-ready" ]; then
      set_state installing_dependencies
      set_install_stage wine_dependencies
      echo 'Installing KakaoTalk Wine dependencies.'
      if ! winetricks -q cjkfonts vcrun2022 riched20 msftedit; then
        set_state install_failed
        set_install_stage failed_wine_dependencies
        echo 'KakaoTalk Wine dependency installation failed.' >&2
        return
      fi
      touch "$WINEPREFIX/.kakao-dependencies-ready"
    fi
    exe="$WINEPREFIX/drive_c/Program Files/Kakao/KakaoTalk/KakaoTalk.exe"
    installer=/opt/installer/KakaoTalk_Setup.exe
    installer_url="${KAKAO_INSTALLER_URL:-https://github.com/bluehawhy/kakao_talk_api_linux/releases/latest/download/KakaoTalk_Setup.exe}"
    mkdir -p /opt/installer
    new_installer=0
    if [ ! -s "$installer" ] && [ ! -f "$exe" ]; then
      set_state downloading_installer
      set_install_stage installer_download
      echo "Downloading KakaoTalk installer from ${KAKAO_INSTALLER_URL:+configured URL}${KAKAO_INSTALLER_URL:-the latest published GitHub release}."
      if ! curl --fail --location --silent --show-error --retry 3 --retry-delay 2 \
        --connect-timeout 20 --max-time 900 "$installer_url" --output "${installer}.tmp"; then
        rm -f "${installer}.tmp"
        set_state installer_download_failed
        set_install_stage failed_installer_download
        echo 'KakaoTalk installer download failed. Ensure a published release contains KakaoTalk_Setup.exe.' >&2
        return
      fi
      if [ ! -s "${installer}.tmp" ]; then
        rm -f "${installer}.tmp"
        set_state installer_download_failed
        set_install_stage failed_installer_download
        echo 'Downloaded KakaoTalk installer is empty.' >&2
        return
      fi
      mv "${installer}.tmp" "$installer"
      new_installer=1
    fi
    if [ ! -f "$exe" ] || [ "$new_installer" -eq 1 ]; then
      set_state installing
      set_install_stage kakao_installation
      echo 'Running KakaoTalk installer interactively with ko_KR.UTF-8.'
      if LANG=ko_KR.UTF-8 wine "$installer"; then
        installer_status=0
      else
        installer_status=$?
      fi
      echo "KakaoTalk installer exited with status ${installer_status}."
      wineserver -w || true
      if [ ! -f "$exe" ]; then
        set_state install_failed
        set_install_stage failed_kakao_installation
        echo 'KakaoTalk installation did not produce the expected executable.' >&2
      fi
    fi
    if [ -f "$exe" ]; then
      set_install_stage launching
      set_state launching
      wine "$exe" &
      wine_pid=$!
      # Process existence is not proof of login or working automation.
      set_state process_running
      wait "$wine_pid" || true
      set_state process_exited
      set_install_stage complete
    fi
  fi
}
bootstrap_wine &
bootstrap_pid=$!

# Keep monitoring the API even if Wine initialization or installation blocks.
while kill -0 "$api_pid" 2>/dev/null; do
  if ! kill -0 "$xvfb_pid" 2>/dev/null; then
    echo 'Virtual display exited.' >&2
    exit 1
  fi
  sleep 3
done
wait "$api_pid"
