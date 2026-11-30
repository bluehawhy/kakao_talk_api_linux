# 실행 기반과 현재 제한

> 상태: 초기 코드. Docker 이미지 빌드, Wine과 실제 카카오톡 실행은 아직 검증되지 않았습니다. 이 버전은 사용 가능한 카카오톡 API 완성본이 아닙니다.

## 현재 구현

- Docker 이미지에 Wine, 독립 Xvfb 화면 및 경량 창 관리자를 설치하는 초안.
- 별도 볼륨에 Wine 환경을 보관하고, 설치 파일이 없으면 GitHub의 최신 공개 릴리스에서 `KakaoTalk_Setup.exe`를 받아 카카오톡 설치·실행을 시도합니다. `KAKAO_INSTALLER_URL`로 다운로드 주소를 바꿀 수 있습니다.
- noVNC 화면 설정 및 상태 API. 기본 설정은 켜짐이며 최초 화면 연결 비밀번호 설정 전에는 연결을 열지 않습니다.
- 설정은 `kakao-settings` 볼륨에 저장하고 API 변경 후 Compose 재시작 정책으로 컨테이너를 다시 실행합니다.
- `GET /healthz`와 `GET /v1/install`에서 런타임과 번호가 붙은 설치 진행 단계 확인. Wine Mono 창의 제목과 ‘설치’ 버튼을 OCR로 확인해 누르는 인증 API 포함. 대시보드 공개 URL처럼 `PUBLIC_API_URL`에 프로젝트 경로가 포함되면 접두어를 제거해 내부 API 경로로 전달합니다. `GET /v1/session`은 프로세스 단계와 로그인 상태 `unknown` 반환.
- 한국 시간 기준 화면 날짜 표기를 해석하고 오늘부터 3일 전까지 판별하는 함수. 실제 카톡 화면과의 연결은 미구현.
- 내부 X11 화면 캡처, 창 확인, 마우스·키보드, 클립보드 및 협력 작업 간 잠금 기능. 상세는 [기본 화면 조작](07-desktop-control.md)을 참고하세요.

## 미구현

카카오톡 로그인·모바일 인증 상태 확인, 채팅방 목록·식별·이동, 메시지 전송 및 전후 비교, 작업 큐 및 결과 API는 구현되지 않았습니다. 관련 경로 `POST /v1/session/login`, `GET /v1/chats`, `POST /v1/chats/open`, `POST /v1/messages`는 `503 automation_unavailable`을 반환합니다. 인증정보나 메시지를 넣어도 카톡에 전달하지 않습니다.

## 설치 진행 단계와 Wine Mono 창

설치 순서는 런타임 상태와 별도 단계 값으로 함께 기록합니다. `GET /healthz`는 공개 상태 확인용이고, `GET /v1/install`은 제어 토큰이 필요합니다. 1단계 Wine 초기화, 2단계 Wine 의존성, 3단계 설치 파일 다운로드, 4단계 카카오톡 설치, 5단계 카카오톡 실행 순으로 표시합니다. 로그에도 해당 작업 이름이 남습니다.

```bash
curl http://127.0.0.1:8000/healthz
curl -H "Authorization: Bearer $KAKAO_CONTROL_TOKEN" http://127.0.0.1:8000/v1/install
```

Wine Mono 설치 관리자 창이 화면에 나타나면 아래 요청으로 버튼을 누릅니다. API는 활성 창 제목이 Wine Mono인지 확인한 다음, 창 하단 오른쪽에서 OCR이 ‘설치(I)’ 또는 ‘Install(I)’ 글자를 찾아 해당 버튼 위치를 클릭합니다. 제목이나 버튼이 확인되지 않으면 조작하지 않습니다.

```bash
curl -X POST -H "Authorization: Bearer $KAKAO_CONTROL_TOKEN" \
  http://127.0.0.1:8000/v1/install/wine-mono
```

응답은 버튼 클릭 시도 결과입니다. 설치가 끝났다는 뜻은 아니므로 런타임 및 설치 단계를 다시 조회하세요. 한국어·영어 Tesseract OCR이 설치된 새 이미지가 필요합니다. API의 오류 응답과 설치 로그를 함께 보면 실패한 단계와 이유를 구분할 수 있습니다.

## 실행 시도

1. Windows용 공식 설치 파일을 GitHub 릴리스에 `KakaoTalk_Setup.exe`라는 이름으로 첨부합니다. 컨테이너는 `https://github.com/bluehawhy/kakao_talk_api_linux/releases/latest/download/KakaoTalk_Setup.exe`에서 최신 **공개(published)** 릴리스 파일을 받습니다. 초안(draft) 릴리스는 다운로드 대상이 아닙니다.
2. 12자 이상의 임의 제어 토큰을 안전하게 준비하고 `KAKAO_CONTROL_TOKEN` 환경변수 또는 접근 권한을 제한한 `.env` 파일에 설정합니다. 이 토큰은 화면 설정 API에서만 사용하는 비밀값이며 소스에 올리지 않습니다.
3. `docker compose up --build -d` 실행 후 `curl http://127.0.0.1:8000/healthz`를 확인합니다. 설정 API 호출 시 같은 토큰을 사용합니다. 로컬 Compose를 프로젝트 경로 뒤에 두는 프록시로 공개한다면 `PUBLIC_API_URL`에 전체 공개 URL(예: `https://api.example.com/kakao_talk`)을 설정합니다. 대시보드 플랫폼 배포에서는 프로젝트의 공개 URL을 자동 주입합니다. GitHub 저장소가 비공개라면 직접 다운로드 URL은 쓸 수 없으므로 인증된 다운로드 구성이 필요합니다.

새 컨테이너가 시작될 때 설치 파일이 내부에 없으면 최신 공개 릴리스에서 다운로드한 뒤 설치를 시도합니다. 같은 컨테이너를 단순 재시작할 때는 보관된 파일을 재사용하며, 새 이미지로 재배포되어 컨테이너가 교체되면 최신 릴리스 파일을 다시 받습니다. `KAKAO_INSTALLER_URL`을 지정하면 기본 주소를 덮어쓸 수 있습니다. 다운로드 실패 시 API는 계속 실행되고 런타임 상태와 로그에 `installer_download_failed`를 기록합니다. Wine 32비트와 사일런트 설치를 시도하지만 공식 설치 파일 버전·Wine 호환성, 실행 경로, 한글 입력은 별도 확인이 필요합니다. API 포트는 기본적으로 호스트의 localhost에만 바인딩됩니다. 외부에 연결할 경우 설치자가 인증과 HTTPS를 구성해야 합니다.

상태 `process_running`은 Wine 프로세스가 시작된 것으로 관찰되었다는 의미일 뿐 카카오톡 로그인이나 정상 작동을 보장하지 않습니다. 볼륨에는 민감한 카카오톡 데이터가 포함될 수 있습니다.

## 화면 설정과 재시작

별도 클라이언트 앱에서 화면 설정 API를 호출합니다. 최초 볼륨 생성 시 설정은 **켜짐**이며, 화면 전용 비밀번호가 없으면 실제 연결을 열지 않고 `password_required` 상태로 대기합니다.

토큰을 시작 시 사용한 값과 동일하게 현재 셸에 설정한 뒤 호출합니다. 예를 들어 Bash에서 토큰을 화면에 출력하지 않고 입력하려면:

```bash
read -r -s -p '화면 제어 토큰: ' KAKAO_CONTROL_TOKEN
echo
export KAKAO_CONTROL_TOKEN
```

```bash
# 저장된 설정과 실제 화면 연결 상태 조회
curl -H "Authorization: Bearer $KAKAO_CONTROL_TOKEN" http://127.0.0.1:8000/v1/desktop

# 끄기
curl -X PUT -H "Authorization: Bearer $KAKAO_CONTROL_TOKEN" \
  -H 'Content-Type: application/json' -d '{"enabled":false}' \
  http://127.0.0.1:8000/v1/desktop

# 켜기
curl -X PUT -H "Authorization: Bearer $KAKAO_CONTROL_TOKEN" \
  -H 'Content-Type: application/json' -d '{"enabled":true}' \
  http://127.0.0.1:8000/v1/desktop
```

`202` 응답은 설정 저장과 재시작 예약을 의미합니다. 저장 후 Compose의 `restart: unless-stopped` 정책으로 컨테이너를 재시작하므로 API·카카오톡이 잠시 중단됩니다. 실제 적용 여부는 재접속 후 `GET /v1/desktop`에서 확인하세요. 시작 직후 요청하면 Docker 재시작 정책을 위한 대기 때문에 재시작이 지연될 수 있습니다. 정책을 제거하거나 다른 방식으로 실행하면 자동 재시작이 보장되지 않습니다.

## 우분투 데스크톱에서 화면 보기

가상 화면은 우분투의 **웹브라우저 탭 또는 창**에서 볼 수 있습니다. VNC 비밀번호는 카카오 계정 비밀번호와 별개이며, 컨테이너의 `/data/settings/.debug-vnc-pass` 파일에 저장됩니다. 컨테이너를 교체해도 남도록 해당 경로에 영구 볼륨이 연결되어 있어야 합니다.

먼저 컨테이너와 마운트를 확인합니다.

```sh
CONTAINER=bwp-6c6111a6991775cb-api-function-1
docker inspect "$CONTAINER" --format '{{json .Mounts}}'
```

출력된 마운트 목록에 `Destination`이 `/data/settings`인 항목이 있어야 합니다. 목록이 `[]`이거나 `/data/settings`가 없으면 비밀번호가 컨테이너 임시 파일시스템에 저장될 수 있으니, 영구 볼륨을 연결한 뒤 진행하세요.

화면 연결이 실행 중이면 먼저 화면 설정 API로 끄고 컨테이너 재시작이 끝날 때까지 기다립니다. 그런 다음 아래 명령을 실행하세요. x11vnc가 비밀번호와 재입력을 받아 일치 여부를 확인하고, 확인되면 파일을 저장합니다.

```sh
docker exec -it "$CONTAINER" debug-desktop password
```

저장됐는지 파일 내용은 출력하지 않고 확인합니다.

```sh
docker exec "$CONTAINER" sh -c 'test -s /data/settings/.debug-vnc-pass && echo "비밀번호 파일 저장됨" || echo "비밀번호 파일 없음"'
```

컨테이너를 재시작하거나 재배포한 뒤에도 같은 확인 명령이 `비밀번호 파일 저장됨`을 출력해야 영구 저장된 것입니다. 그 다음 우분투 데스크톱 브라우저에서 `http://127.0.0.1:6080/vnc.html`을 열고 Connect 및 VNC 비밀번호를 입력합니다. 화면 켜기 API가 브라우저 창을 자동으로 여는 것은 아닙니다. SSH로만 접속했거나 로그인 화면만 켜진 상태라면 우분투 데스크톱 창이 자동으로 표시되지 않습니다.

화면 설정을 끄면 재시작 후 VNC·WebSocket 전달이 중단되며 브라우저 탭이 열려 있어도 연결이 끊어집니다. 컨테이너 재시작으로 카카오톡도 재시작되므로 필요할 경우 다시 인증해야 합니다. 화면 설정과 카카오톡 데이터는 각각 별도 볼륨에 보관됩니다.

표준 VNC 비밀번호는 최대 첫 8바이트만 사용하고 저장 파일도 강력한 비밀 저장소가 아니므로 다른 비밀번호를 재사용하지 마세요. 디버그 포트는 호스트 localhost에만 바인딩되며 VNC 원본 포트는 게시하지 않습니다. 해당 화면에는 대화가 표시될 수 있으므로 인터넷에 직접 공개하지 마세요. 외부 API 접근의 HTTPS와 추가 접근 통제는 설치자가 구성해야 합니다.

## 다음 작업

실제 카카오톡 PC 화면에서 로그인·모바일 인증, 채팅 목록의 날짜·방 식별 정보와 보내기 전후 표시를 확인해 GUI 어댑터를 구현해야 합니다. 목록을 잘못 인식하거나 전송 확인이 불가능하면 전송을 중단하거나 불확실한 결과로 반환해야 합니다.
