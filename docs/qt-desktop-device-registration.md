# Qt 앱 전용 기기 등록: 서버 터미널 관리

기기 등록 코드 생성과 등록 기기 조회·해제는 **서버 터미널에서만** 합니다. 관리자용 웹 화면 또는 HTTP API를 제공하지 않습니다. 권한 있는 서버 운영자가 기존 SSH/터미널 접근·OTP 정책을 그대로 거쳐 실행합니다.

## 대화형 메뉴

권한 있는 서버 터미널에서 인자 없이 실행합니다. Docker Compose에서는 TTY가 필요하므로 `-T`를 붙이지 않습니다.

```bash
docker compose exec kakao-desktop python -m app.handler.app_device_auth
```

독립 Function 배포의 경우:

```bash
docker exec -it <actual-kakao-desktop-container-name> python -m app.handler.app_device_auth
```

한국어 메뉴의 1번은 등록코드 발급, 2번은 활성 기기 목록, 3번은 기기 삭제, 4번은 종료입니다. 삭제하려면 번호 또는 정확한 ID로 기기를 선택하고 표시된 대상을 확인한 뒤 명시적으로 **예**를 입력해야 합니다. 빈칸·다른 응답·EOF·Ctrl+C로 취소할 수 있습니다. 비대화형 실행에서는 아래 명시적 하위 명령을 사용하며, 인자 없이 자동으로 코드 발급하거나 기기를 삭제하지 않습니다.

## 로컬 Docker Compose

저장소 루트에서 실행합니다. 이름은 기기를 구별하는 일반 별칭이며 비밀번호나 등록 코드를 입력하지 않습니다.

```bash
docker compose exec -T kakao-desktop python -m app.handler.app_device_auth issue --name "Windows PC"
docker compose exec -T kakao-desktop python -m app.handler.app_device_auth list
docker compose exec -T kakao-desktop python -m app.handler.app_device_auth revoke --device-id "<list에서 확인한 device_id>"
```

## 개별 프로젝트 Function이 배포된 서버

실제 실행 중인 Kakao Desktop 컨테이너 이름을 먼저 확인하고, 아래 예시의 플레이스홀더를 바꿉니다. 컨테이너에 설정된 일반 서비스 사용자로 실행해야 동일한 등록 저장소에 접근할 수 있습니다.

```bash
docker exec -it <actual-kakao-desktop-container-name> python -m app.handler.app_device_auth issue --name "Windows PC"
docker exec -it <actual-kakao-desktop-container-name> python -m app.handler.app_device_auth list
docker exec -it <actual-kakao-desktop-container-name> python -m app.handler.app_device_auth revoke --device-id "<device_id>"
```

- `issue`는 5분간 유효한 일회용 코드를 stdout에 한 번만 출력합니다. 해당 코드는 등록할 본인 앱에 곧바로 입력하고 복사·공유·저장하지 않습니다. 터미널 출력이나 세션 녹화에 접근 가능한 사람에게도 코드가 노출될 수 있으므로 접근이 제한된 관리 터미널을 사용합니다.
- 등록 성공 시 코드는 원자적으로 소모되고 새로운 기기 토큰을 발급합니다. 코드를 다시 사용할 수 없습니다.
- `list`는 현재 등록 기기 ID/별칭/등록 및 만료 Unix epoch를 JSON으로 반환합니다. 코드·토큰·해시는 반환하지 않습니다.
- `revoke`는 지정 기기의 권한, 연결된 앱 세션 증명 및 기기별 즐겨찾기를 해제합니다. 기존 웹 뷰어 인증 정책에는 영향을 주지 않습니다.
- 서버의 등록 정보는 기본 `/data/wine/kakao-app-devices` (Wine prefix 외부)에 유지됩니다. 배포 시 필요하다면 `KAKAO_APP_DEVICES_DIR` 환경변수로 사설 영구 저장 경로를 지정합니다. 디렉터리 0700, SQLite 파일 0600과 프로세스 소유자가 일치해야 하며 불일치 시 인증을 거부합니다.
- 등록 코드는 5분, 기기 토큰은 30일 유효하며 서버에는 해시만 저장합니다. 앱 전용 기기 토큰은 기존 Viewer 인증과 별도입니다. 실제 등록은 배포 후 승인된 환경에서 검증해야 합니다.
