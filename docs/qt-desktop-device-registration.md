# 일반 웹 및 Qt 앱 전용 기기 등록: 서버 터미널 관리

기기 등록 코드 생성과 등록 기기 조회·해제는 **서버 터미널에서만** 합니다. 관리자용 웹 화면 또는 HTTP API를 제공하지 않습니다. 권한 있는 서버 운영자가 기존 SSH/터미널 접근·OTP 정책을 그대로 거쳐 실행합니다.

## 두 가지 실행 방법

권한 있는 서버 터미널에서 운영자가 직접 실행합니다. GitHub 저장소를 통한 스크립트 또는 현재 배포의 Docker Compose를 사용하는 방법이 있습니다. 독립 로컬 실행기에서 등록 코드 입력을 생략하려면 [Caddy 없는 localhost 안내](local-without-caddy.md)를 따릅니다.

### A. GitHub 클론 경로에서 실행

```bash
git clone https://github.com/bluehawhy/kakao_talk_api_linux.git
cd kakao_talk_api_linux
bash scripts/kakao-device-manager.sh
```

이미 클론한 저장소가 있으면 호환되는 프로젝트 루트로 바로 이동합니다. 스크립트는 현재 정의된 프로젝트 slug·Function·서비스 라벨이 일치하는 실행 중인 컨테이너를 정확히 하나 찾고 전체 ID와 라벨을 다시 검사합니다. 대상이 없거나 여럿이면 종료합니다. 다른 서비스명 또는 사용자 정의 라벨을 배포했다면 실제 설정과 스크립트를 일관되게 검증하거나 B 방법을 사용합니다.

### B. 실제 Docker Compose 파일 경로에서 실행

Compose 파일과 기존 배포에 필요한 런타임 설정이 있는 디렉터리에서:

```bash
cd "<Compose 파일이 있는 디렉터리>"
docker compose config --services
docker compose ps
docker compose exec kakao-desktop python -m app.handler.app_device_auth
```

기본 저장소의 Desktop 서비스명은 `kakao-desktop`입니다. 플랫폼이 생성한 Compose 프로젝트라면 실제 실행 중인 KakaoTalk Desktop에 해당하는 프로젝트/파일/서비스를 확인합니다. 예를 들어 파일이나 프로젝트명이 다를 때는 실제 확인한 값을 넣어 다음과 같이 명시할 수 있습니다.

```bash
docker compose -f "<Compose 파일>" -p "<프로젝트명>" config --services
docker compose -f "<Compose 파일>" -p "<프로젝트명>" ps
docker compose -f "<Compose 파일>" -p "<프로젝트명>" exec "<Desktop 서비스명>" python -m app.handler.app_device_auth
```

이름만 추정한 다른 컨테이너에는 실행하지 않습니다. TTY가 필요한 대화형 메뉴에는 `-T`를 붙이지 않습니다. 기본 저장소에서는 `bash scripts/kakao-device-manager.sh --compose`로도 같은 메뉴를 엽니다.

한국어 메뉴의 1번은 등록코드 발급, 2번은 활성 기기 목록, 3번은 기기 삭제, 4번은 종료입니다. 삭제하려면 번호 또는 정확한 ID로 기기를 선택하고 표시된 대상을 확인한 뒤 명시적으로 **예**를 입력해야 합니다. 빈칸·다른 응답·EOF·Ctrl+C로 취소할 수 있습니다.

### 명시적 CLI 하위 명령 (기본 Compose 예)

필요 시 권한 있는 관리 터미널에서 실제 Compose 파일의 서비스명으로 다음 개별 하위 명령을 사용합니다. 대화형 메뉴를 우회해 자동으로 기기를 삭제하지 않습니다.

```bash
docker compose exec -T kakao-desktop python -m app.handler.app_device_auth issue --name "Windows PC"
docker compose exec -T kakao-desktop python -m app.handler.app_device_auth list
docker compose exec -T kakao-desktop python -m app.handler.app_device_auth revoke --device-id "<list에서 확인한 device_id>"
```

- `issue`는 5분간 유효한 일회용 코드를 stdout에 한 번만 출력합니다. 해당 코드는 등록할 본인 앱에 곧바로 입력하고 복사·공유·저장하지 않습니다. 터미널 출력이나 세션 녹화에 접근 가능한 사람에게도 코드가 노출될 수 있으므로 접근이 제한된 관리 터미널을 사용합니다.
- 등록 성공 시 코드는 원자적으로 소모되고 새로운 기기 토큰을 발급합니다. 코드를 다시 사용할 수 없습니다.
- `list`는 현재 등록 기기 ID/별칭/등록 및 만료 Unix epoch를 JSON으로 반환합니다. 코드·토큰·해시는 반환하지 않습니다.
- `revoke`는 지정 기기의 권한과 연결된 앱 세션 증명을 해제합니다. 서버의 등록 기기 공유 즐겨찾기 및 사설 보관함 파일은 삭제하지 않으며 다른 유효 등록 기기는 계속 사용할 수 있습니다. 브라우저는 무효화된 등록의 로컬 저장 namespace를 더 이상 로드하거나 표시하지 않습니다(브라우저 사이트 데이터 삭제 시 로컬 저장분도 제거). 해당 등록 브라우저의 개발자 및 화면 연결 권한도 무효화되며 실행 중 화면 스트림을 종료합니다.
- 서버의 등록 정보는 기본 `/data/wine/kakao-app-devices` (Wine prefix 외부)에 유지됩니다. 배포 시 필요하다면 `KAKAO_APP_DEVICES_DIR` 환경변수로 사설 영구 저장 경로를 지정합니다. 디렉터리 0700, SQLite 파일 0600과 프로세스 소유자가 일치해야 하며 불일치 시 인증을 거부합니다.
- 등록 코드는 5분, 기기 토큰은 30일 유효하며 서버에는 해시만 저장합니다. 등록 브라우저는 일반 채팅·개발자 도구·화면 연결에서 별도 화면 비밀번호 없이 사용하며, 내부 단기 권한(최대 15분)과 화면 전용 HttpOnly 쿠키로 접근 범위를 구분합니다. Qt 일반 앱 토큰 자체는 개발자나 화면 권한으로 사용할 수 없습니다. 실제 등록은 배포 후 승인된 환경에서 검증해야 합니다.

## 일반 웹 / Qt에서 실제 접속하는 방법

기기 권한과 카카오 계정 로그인 상태는 서로 별개입니다.

1. 서버 터미널 관리 메뉴에서 일회용 코드를 발급받고 등록할 브라우저 또는 Qt 앱에 한 번만 입력합니다. 브라우저 프로필과 Qt 앱은 각각 등록 주체이며 하나의 코드를 다른 환경에 복사해 재사용할 수 없습니다.
2. 일반 웹은 유효 등록 쿠키가 있으면 페이지 재방문 시 앱 세션을 자동 확인합니다. Qt는 등록 기기 토큰을 사용해 서버 연결 버튼을 누릅니다. Windows에서 DPAPI로 해당 사용자·서버 URL에 결합해 보관하고 Linux에서는 메모리만 사용합니다. 앱 세션(최대 1시간)은 영구 저장하지 않습니다.
3. 서버가 UIA로 로그인 상태를 확인합니다. 로그인 또는 모바일 인증이 필요하면 운영 웹(`https://<웹_URL>/<서비스명>/`)의 독립된 실제 카카오톡 화면 연결에서 직접 진행합니다. 웹/Qt에 카카오 아이디와 비밀번호를 제출하는 별도 HTTP 폼은 없습니다(옛 경로는 410).
4. 서버 연결 해제는 일반 앱 세션을 종료하는 기능이며, 카카오 계정 로그아웃이나 기기 등록 자체 철회가 아닙니다. 앱의 로컬 등록 해제 역시 서버 터미널의 권한 철회를 대신하지 않습니다. 더 이상 사용하지 않는 기기는 터미널에서 목록을 확인한 뒤 철회하세요.

등록 만료 후에도 공유 즐겨찾기/미디어는 등록 권한과 별개로 보존됩니다. 실제 새 기기의 등록 시험은 운영자 승인 후 별도로 진행합니다. 문서 갱신 과정에서 코드를 발급하거나 기기를 등록·삭제하지 않았습니다.
