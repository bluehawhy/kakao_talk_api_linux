#!/bin/sh
# KakaoTalk device management: run only on the authorized server terminal.
# No automatic registration or credential input. Opens the existing menu.
if [ "$#" -gt 0 ]; then
  if [ "$#" -eq 1 ] && [ "$1" = '--compose' ]; then
    if ! docker compose exec kakao-desktop python -m app.handler.app_device_auth; then
      printf '%s\n' 'Docker Compose 기기 관리 메뉴 실행에 실패했습니다. 프로젝트 폴더를 확인해 주세요.' >&2
      exit 1
    fi
    exit 0
  fi
  printf '%s\n' '사용법: bash kakao-device-manager.sh [--compose]' >&2
  exit 2
fi
(
  if ! cid=$(docker ps --no-trunc \
    --filter 'status=running' \
    --filter 'label=com.bluewaikiki.project.slug=kakao_talk' \
    --filter 'label=com.bluewaikiki.function.name=kakao-desktop' \
    --filter 'label=com.docker.compose.service=function' \
    --format '{{.ID}}'); then
    printf '%s\n' 'Docker 컨테이너 조회에 실패했습니다.' >&2
    exit 1
  fi
  case "$cid" in
    ''|*[!0123456789abcdef]*)
      printf '%s\n' '실행 중인 카카오톡 Desktop 컨테이너가 정확히 1개인지 확인해 주세요.' >&2
      exit 1 ;;
  esac
  if [ "${#cid}" -ne 64 ]; then
    printf '%s\n' '카카오톡 Desktop 컨테이너의 전체 ID를 확인할 수 없습니다.' >&2
    exit 1
  fi
  if ! verified=$(docker inspect --type=container \
    --format '{{.State.Running}}|{{index .Config.Labels "com.bluewaikiki.project.slug"}}|{{index .Config.Labels "com.bluewaikiki.function.name"}}|{{index .Config.Labels "com.docker.compose.service"}}' "$cid"); then
    printf '%s\n' 'Docker 컨테이너 상세 정보 조회에 실패했습니다.' >&2
    exit 1
  fi
  if [ "$verified" != 'true|kakao_talk|kakao-desktop|function' ]; then
    printf '%s\n' '카카오톡 Desktop 컨테이너의 라벨과 실행 상태를 확인해 주세요.' >&2
    exit 1
  fi
  if ! docker exec -it "$cid" python -m app.handler.app_device_auth; then
    printf '%s\n' '기기 관리 메뉴 실행에 실패했습니다.' >&2
    exit 1
  fi
)
