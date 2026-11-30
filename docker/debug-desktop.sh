#!/bin/sh
# Operated via docker compose exec; no control endpoint is exposed over HTTP.
set -eu
umask 077
FLAG=/tmp/kakao-debug-enabled
STATE=/tmp/kakao-debug-state
PASSFILE="$WINEPREFIX/.debug-vnc-pass"

case "${1:-status}" in
  password)
    if [ -e "$FLAG" ] || [ "$(cat "$STATE" 2>/dev/null || true)" != stopped ]; then
      echo '먼저 debug-desktop disable로 화면 연결을 종료하세요.' >&2
      exit 1
    fi
    mkdir -p "$WINEPREFIX"
    x11vnc -storepasswd "$PASSFILE"
    if [ ! -s "$PASSFILE" ]; then
      echo '비밀번호 파일을 만들지 못했습니다.' >&2
      exit 1
    fi
    chmod 600 "$PASSFILE"
    echo '비밀번호를 저장했습니다.'
    ;;
  enable)
    if [ ! -s "$PASSFILE" ]; then
      echo '먼저 debug-desktop password로 비밀번호를 설정하세요.' >&2
      exit 1
    fi
    touch "$FLAG"
    for i in 1 2 3 4 5 6 7 8 9 10; do
      if [ "$(cat "$STATE" 2>/dev/null || true)" = enabled ]; then
        echo '화면 연결이 켜졌습니다: http://127.0.0.1:6080/vnc.html'
        exit 0
      fi
      sleep 1
    done
    rm -f "$FLAG"
    echo '화면 연결을 시작하지 못했습니다. 컨테이너 로그를 확인하세요.' >&2
    exit 1
    ;;
  disable)
    rm -f "$FLAG"
    for i in 1 2 3 4 5 6 7 8 9 10; do
      if [ "$(cat "$STATE" 2>/dev/null || true)" = stopped ]; then
        echo '화면 연결이 꺼졌습니다. 카카오톡 실행 환경은 유지됩니다.'
        exit 0
      fi
      sleep 1
    done
    echo '화면 연결 종료를 확인하지 못했습니다. 컨테이너 로그를 확인하세요.' >&2
    exit 1
    ;;
  status)
    printf '화면 연결 상태: %s\n' "$(cat "$STATE" 2>/dev/null || printf unknown)"
    ;;
  *)
    echo '사용법: debug-desktop {password|enable|disable|status}' >&2
    exit 2
    ;;
esac
