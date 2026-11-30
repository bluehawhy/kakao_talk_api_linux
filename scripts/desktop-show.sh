#!/bin/sh
set -eu
cd "$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
docker compose exec -T kakao-api debug-desktop enable
url=http://127.0.0.1:6080/vnc.html
if { [ -n "${DISPLAY:-}" ] || [ -n "${WAYLAND_DISPLAY:-}" ]; } && command -v xdg-open >/dev/null 2>&1; then
  xdg-open "$url" >/dev/null 2>&1 || echo "브라우저에서 여세요: $url"
else
  echo "우분투 데스크톱의 브라우저에서 여세요: $url"
fi
