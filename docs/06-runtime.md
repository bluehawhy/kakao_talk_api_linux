# 실행 기반과 현재 제한

> 상태: 초기 코드. Docker 이미지 빌드, Wine과 실제 카카오톡 실행은 아직 검증되지 않았습니다. 이 버전은 사용 가능한 카카오톡 API 완성본이 아닙니다.

## 현재 구현

- 세 Function용 Dockerfile을 분리했습니다. `api`는 공개 인증·프록시, `kakao-viewer`는 noVNC와 VNC 비밀번호, `kakao-desktop`은 Xvfb·Wine·카카오톡을 담당합니다.
- KakaoTalk Function은 `/data/wine`에 Wine 환경을 보관합니다. 설치 파일이 없으면 GitHub의 최신 공개 릴리스에서 `KakaoTalk_Setup.exe`를 받습니다. `KAKAO_INSTALLER_URL`로 주소를 바꿀 수 있습니다.
- Viewer Function은 `/data/settings`에 화면 설정과 VNC 비밀번호를 보관합니다. 기본 설정은 켜짐이며 최초 비밀번호 설정 전에는 연결을 열지 않습니다.
- 화면 켜기·끄기 API는 설정을 Viewer 볼륨에 저장하고 Viewer Function만 재시작합니다. KakaoTalk Function은 재시작하지 않습니다.
- `GET /healthz`와 `GET /v1/install`에서 런타임과 번호가 붙은 설치 진행 단계 확인. Wine Mono 창의 제목과 ‘설치’ 버튼을 OCR로 확인해 누르는 인증 API 포함. 대시보드 공개 URL처럼 `PUBLIC_API_URL`에 프로젝트 경로가 포함되면 접두어를 제거해 내부 API 경로로 전달합니다. `GET /v1/session`은 프로세스 단계와 로그인 상태 `unknown` 반환.
- 한국 시간 기준 화면 날짜 표기를 해석하고 오늘부터 3일 전까지 판별하는 함수. 실제 카톡 화면과의 연결은 미구현.
- 내부 X11 화면 캡처, 창 확인, 마우스·키보드, 클립보드 및 협력 작업 간 잠금 기능. 상세는 [기본 화면 조작](07-desktop-control.md)을 참고하세요.

## 미구현

카카오톡 로그인·모바일 인증 상태 확인, 채팅방 목록·식별·이동, 메시지 전송 및 전후 비교, 작업 큐 및 결과 API는 구현되지 않았습니다. 관련 경로 `POST /v1/session/login`, `GET /v1/chats`, `POST /v1/chats/open`, `POST /v1/messages`는 `503 automation_unavailable`을 반환합니다. 인증정보나 메시지를 넣어도 카톡에 전달하지 않습니다.

## 설치 진행 단계와 Wine Mono 창

설치 순서는 런타임 상태와 별도 단계 값으로 함께 기록합니다. `GET /healthz`는 공개 상태 확인용이고, `GET /v1/install`은 제어 토큰이 필요합니다. Wine 초기화(1/6), Wine 의존성 설치(2/6), Wine 준비 완료(3/6), 카카오톡 설치 파일 다운로드(4/6), 카카오톡 설치(5/6), 카카오톡 실행(6/6) 순으로 표시합니다. 로그에도 해당 작업 이름이 남습니다.

```bash
curl http://127.0.0.1:8000/healthz
curl -H "Authorization: Bearer $KAKAO_CONTROL_TOKEN" http://127.0.0.1:8000/v1/install
```

웹 뷰어에서는 VNC 비밀번호 로그인 후 1시간 세션 토큰을 받습니다. **Wine 설치 시작**과 **카카오톡 설치 시작** 버튼은 서로 다른 API 요청을 보내며, Wine 준비가 완료되어야 카카오톡 설치 버튼이 활성화됩니다. 설치 중에는 아래 OCR 조건에 맞는 버튼을 한 단계씩 자동 클릭합니다. 별도 OCR 인식·후보 선택·수동 클릭 기능은 화면 점검용입니다.

```bash
curl -sS -H "Authorization: Bearer $KAKAO_CONTROL_TOKEN" \
  http://127.0.0.1:8000/v1/desktop/ocr
```

Wine Mono 설치 버튼 클릭은 OCR 결과에서 버튼과 좌표를 확인한 뒤 아래 API를 호출합니다.

```bash
curl -X POST -H "Authorization: Bearer $KAKAO_CONTROL_TOKEN" \
  http://127.0.0.1:8000/v1/install/wine-mono
```

응답의 `click_dispatched`는 마우스 클릭 전송 결과이며 설치 완료를 보장하지 않습니다. `transition_verified`가 `false`이면 화면 전환 확인을 하지 않았다는 뜻입니다. 런타임 및 설치 단계를 다시 조회하세요. 화면 OCR에는 한국어·영어 Tesseract가 필요합니다. 웹에서 줄 단위 인식 결과와 전체 창 인식 결과를 선택하고, 전체 문장과 단어별 좌표를 확인할 수 있습니다. API의 오류 응답과 설치 로그를 함께 보면 실패한 단계와 이유를 구분할 수 있습니다.

## 실행 시도

1. Windows용 공식 설치 파일을 GitHub 릴리스에 `KakaoTalk_Setup.exe`라는 이름으로 첨부합니다. 컨테이너는 `https://github.com/bluehawhy/kakao_talk_api_linux/releases/latest/download/KakaoTalk_Setup.exe`에서 최신 **공개(published)** 릴리스 파일을 받습니다. 초안(draft) 릴리스는 다운로드 대상이 아닙니다.
2. 12자 이상의 임의 제어 토큰을 안전하게 준비하고 `KAKAO_CONTROL_TOKEN` 환경변수 또는 접근 권한을 제한한 `.env` 파일에 설정합니다. 이 토큰은 화면 설정 API에서만 사용하는 비밀값이며 소스에 올리지 않습니다.
3. 로컬 개발은 `docker compose up --build -d`로 세 컨테이너를 실행하고 `curl http://127.0.0.1:8000/healthz`를 확인합니다. Dashboard Function 배포에서는 각 Function과 영구 경로를 먼저 구성합니다. 설정 API 호출 시 같은 토큰을 사용합니다. 로컬 Compose를 프로젝트 경로 뒤에 두는 프록시로 공개한다면 `PUBLIC_API_URL`에 전체 공개 URL(예: `https://api.example.com/kakao_talk`)을 설정합니다. 대시보드 플랫폼 배포에서는 프로젝트의 공개 URL을 자동 주입합니다. GitHub 저장소가 비공개라면 직접 다운로드 URL은 쓸 수 없으므로 인증된 다운로드 구성이 필요합니다.

최초 컨테이너 시작 시에는 자동으로 Wine 환경 준비를 시작하고 `wine_ready`에서 대기합니다. Wine이 준비되면 `POST /v1/kakao/install`을 호출해 카카오톡 설치를 시작합니다. 같은 컨테이너를 단순 재시작할 때는 보관된 설치 파일을 재사용하며, 새 이미지로 재배포되어 컨테이너가 교체되면 최신 공개 릴리스 파일을 다시 받을 수 있습니다. `KAKAO_INSTALLER_URL`을 지정하면 기본 주소를 덮어쓸 수 있습니다.

`DELETE /v1/wine/data`로 Wine 데이터를 삭제하면 컨테이너가 재시작된 뒤 `install_required` 상태에서 대기합니다. Wine 준비는 `POST /v1/wine/install`, KakaoTalk 설치는 Wine 준비가 끝난 뒤 `POST /v1/kakao/install`로 시작합니다. 다운로드 실패 시 API는 계속 실행되고 런타임 상태와 로그에 `installer_download_failed`를 기록합니다. Wine과 KakaoTalk 호환성, 실행 경로, 한글 입력은 별도 확인이 필요합니다. API 포트는 기본적으로 호스트의 localhost에만 바인딩됩니다. 외부에 연결할 경우 설치자가 인증과 HTTPS를 구성해야 합니다.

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

`202` 응답은 Viewer 설정 저장과 Viewer Function 재시작 예약을 뜻합니다. API와 KakaoTalk Function은 계속 실행됩니다. Viewer 재시작으로 화면 연결만 잠시 끊기며, 다시 연결한 뒤 `GET /v1/desktop`으로 적용 상태를 확인하세요.

## Function 배포 구성과 데이터 분리

세 Function을 같은 프로젝트의 사설 네트워크에 둡니다. API Function만 공개 API 진입점으로 지정합니다. Dashboard에서 Function 네트워크 별칭 지원이 반영된 버전이 필요합니다.

| Function 이름 | Dockerfile | 컨테이너 포트 | 영구 경로 |
|---|---|---:|---|
| `api` | `Dockerfile` | 8000 | 없음 |
| `kakao-viewer` | `Dockerfile.viewer` | 6080 | `/data/settings` |
| `kakao-desktop` | `Dockerfile.desktop` | 8100 | `/data/wine` |

각 Function의 빌드 컨텍스트는 저장소 루트 `.`입니다. `KAKAO_CONTROL_TOKEN`은 동일한 12자 이상의 비밀값을 세 Function에 런타임으로 전달합니다. API는 사설 네트워크 별칭 `fn-kakao-desktop`, `fn-kakao-viewer`를 사용합니다. KakaoTalk 컨테이너의 Xvfb 화면은 프로젝트 사설 네트워크에서 Viewer가 연결합니다. VNC 원본 포트는 외부에 공개하지 않습니다.

- Viewer Function은 `/data/settings`에 `settings.json`과 `.debug-vnc-pass`를 저장합니다. Viewer 재배포나 화면 켜기·끄기로 재시작해도 값이 유지됩니다.
- KakaoTalk Function은 `/data/wine`에 Wine prefix와 KakaoTalk 설치 상태를 저장합니다. API·Viewer 업데이트와 별개입니다.
- API Function에는 영구 볼륨을 연결하지 않습니다.

### 기존 API 볼륨 데이터 옮기기

현재 단일 API Function에 이미 `/data/settings`와 `/data/wine` 마운트가 있다면, 새 Function으로 전환하기 전에 서버에서 백업합니다. 컨테이너 이름을 실제 API 컨테이너로 바꾸세요.

```sh
OLD_API=bwp-프로젝트ID-api-function-1
docker exec "$OLD_API" tar -C /data/settings -czf - . > kakao-settings-backup.tgz
docker exec "$OLD_API" tar -C /data/wine -czf - . > kakao-wine-backup.tgz
```

새 `kakao-viewer`와 `kakao-desktop` Function을 만든 뒤 각각 영구 경로를 연결하고 백업을 복원합니다.

```sh
VIEWER=bwp-프로젝트ID-kakao-viewer-function-1
KAKAO=bwp-프로젝트ID-kakao-desktop-function-1
docker exec -i "$VIEWER" tar -C /data/settings -xzf - < kakao-settings-backup.tgz
docker exec -i "$KAKAO" tar -C /data/wine -xzf - < kakao-wine-backup.tgz
```

각 컨테이너에서 파일 복원을 확인한 뒤 API Function을 새 Gateway 이미지로 업데이트합니다. 기존 API 볼륨은 새 배포와 로그인이 정상인지 확인할 때까지 삭제하지 않습니다. 볼륨 이동을 건너뛰면 새 Function에서 기존 VNC 비밀번호와 Wine 로그인 데이터를 찾을 수 없습니다.
## 우분투 데스크톱에서 화면 보기

가상 화면은 우분투의 **웹브라우저 탭 또는 창**에서 볼 수 있습니다. VNC 비밀번호는 카카오 계정 비밀번호와 별개이며 Viewer Function의 `/data/settings/.debug-vnc-pass` 파일에 저장됩니다.

VNC 비밀번호는 Viewer Function 안에서 설정합니다. 카카오 계정 비밀번호와 다르며 `/data/settings/.debug-vnc-pass`에 저장됩니다. Viewer 재배포 뒤에도 볼륨에 남아 있으므로 이미 저장되어 있으면 다시 입력할 필요가 없습니다.

```sh
VIEWER=bwp-프로젝트ID-kakao-viewer-function-1
docker exec -it "$VIEWER" debug-desktop password
```

명령은 비밀번호와 재입력을 받아 확인 후 저장합니다. 파일 내용을 표시하지 않고 저장 상태만 확인하려면:

```sh
docker exec "$VIEWER" sh -c 'test -s /data/settings/.debug-vnc-pass && echo "비밀번호 파일 저장됨" || echo "비밀번호 파일 없음"'
```

우분투 데스크톱 브라우저에서 공개 앱의 카카오 화면 페이지를 열어 noVNC에 연결합니다. Viewer의 6080 포트를 인터넷에 직접 공개하지 말고 API 프록시를 통하도록 둡니다.
화면 설정을 끄면 Viewer Function 재시작 후 VNC·WebSocket 전달이 중단되며 브라우저 탭이 열려 있어도 연결이 끊어집니다. KakaoTalk Function은 재시작되지 않으므로 카카오톡 로그인 상태와 `/data/wine` 데이터는 유지됩니다. 화면 설정과 카카오톡 데이터는 서로 다른 Function 볼륨에 보관됩니다.

표준 VNC 비밀번호는 최대 첫 8바이트만 사용하고 저장 파일도 강력한 비밀 저장소가 아니므로 다른 비밀번호를 재사용하지 마세요. 디버그 포트는 호스트 localhost에만 바인딩되며 VNC 원본 포트는 게시하지 않습니다. 해당 화면에는 대화가 표시될 수 있으므로 인터넷에 직접 공개하지 마세요. 외부 API 접근의 HTTPS와 추가 접근 통제는 설치자가 구성해야 합니다.

## 다음 작업

실제 카카오톡 PC 화면에서 로그인·모바일 인증, 채팅 목록의 날짜·방 식별 정보와 보내기 전후 표시를 확인해 GUI 어댑터를 구현해야 합니다. 목록을 잘못 인식하거나 전송 확인이 불가능하면 전송을 중단하거나 불확실한 결과로 반환해야 합니다.


## 카카오톡 설치 화면 자동 진행

설치 단계가 `kakao_installation`이면 웹 화면이 `POST /v1/install/advance`를 자동 호출합니다. 자동 OCR 확인은 60초마다 한 번 실행합니다. OCR은 현재 창을 읽고, **첫 번째 OCR 줄의 제목 키워드**, 필요한 경우 본문 문구, **마지막 OCR 줄의 버튼 키워드**가 한 단계 규칙과 모두 일치할 때만 해당 버튼을 클릭합니다. 버튼 순서를 미리 재생하지 않습니다. 클릭 뒤 다음 창의 제목과 화면 변경을 검증한 후 새 화면을 다시 판별합니다. 설치 진행 화면이면 다음 60초 OCR까지 대기합니다. OCR 줄이 등록된 규칙과 맞지 않으면 조작하지 않고 멈춥니다. 클릭은 전송됐지만 다음 화면을 확인하지 못한 경우에도 중복 클릭을 막기 위해 자동 진행을 멈춥니다. 설치 단계가 `complete`가 되거나 런타임이 `process_running`으로 카카오톡 실행을 확인하면 자동 OCR 루프를 종료합니다. 웹 화면의 일반 상태 표시는 5초마다 갱신되지만 설치창 OCR은 실행하지 않습니다.

현재 확인한 규칙은 다음과 같습니다.

| OCR 제목 줄 | 추가 확인 | OCR 마지막 줄 | 처리 |
|---|---|---|---|
| `KakaoTalk Setup` | 현재 사용자 설치 안내 문구 | `OK` | `OK` 클릭 후 다음 창 검증 |
| `Installer Language` | — | `OK` | 한국어 선택 후 `OK` 클릭 |
| `KakaoTalk Setup` | 사용권 계약 문구 | `동의함` | `동의함` 클릭 |

그 밖의 설치 화면은 화면 제목·본문·마지막 줄 버튼이 확인된 뒤에만 규칙으로 추가합니다.

```bash
curl -X POST \
  -H "Authorization: Bearer $KAKAO_CONTROL_TOKEN" \
  https://api.example.com/kakao_talk/v1/install/advance
```

응답의 `action`은 `button_clicked`입니다. 사용권 화면에서 동의 버튼을 누르는 동작도 설치 진행 API 호출로 실행됩니다. 버튼 클릭 응답은 화면 동작을 시도했다는 뜻이며, 설치 성공은 `GET /v1/install`의 단계와 화면에서 별도로 확인합니다.
