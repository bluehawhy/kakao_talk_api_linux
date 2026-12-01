#!/bin/sh
# Run this inside the kakao-viewer Function. Password is saved in /data/settings.
set -eu
umask 077
STATE=/tmp/kakao-debug-state
SETTINGS_DIR="${KAKAO_SETTINGS_DIR:-/data/settings}"
PASSFILE="$SETTINGS_DIR/.debug-vnc-pass"

case "${1:-status}" in
  password)
    case "$(cat "$STATE" 2>/dev/null || true)" in
      stopped|password_required|failed) ;;
      *) echo '화면 연결이 실행 중이거나 초기화 중입니다. API로 먼저 끄세요.' >&2; exit 1 ;;
    esac
    mkdir -p "$SETTINGS_DIR"
    temp_file="${PASSFILE}.$$"
    trap 'rm -f "$temp_file"' 0
    x11vnc -storepasswd "$temp_file"
    if [ ! -s "$temp_file" ]; then
      echo '비밀번호 파일을 만들지 못했습니다.' >&2
      exit 1
    fi
    chmod 600 "$temp_file"
    mv -f "$temp_file" "$PASSFILE"
    echo '비밀번호를 저장했습니다. 뷰어 설정 볼륨에 보관됩니다.'
    ;;
  status)
    printf '화면 연결 상태: %s\\n' "$(cat "$STATE" 2>/dev/null || printf unknown)"
    test ! -s "$PASSFILE" || echo 'VNC 비밀번호: 저장됨'
    ;;
  *)
    echo '사용법: debug-desktop {password|status}' >&2
    exit 2
    ;;
esac
