# 실행 기반과 운영

> 운영 조회 기준: main `7a38dd9` (2026-12-29 KST); 계정 상태 판정 소스는 후속 `bfd5c531` 포함. 서버 설치, 등록 기기 인증, UIA 기반 상태 확인과 가상 화면 제공은 구현 상태입니다. 운영 배포와 특정 기능의 실제 검수는 구분합니다.

## 1. 현재 실행 구조

| Function | 이미지/구성 | 사설 통신 | 영구 저장 |
| --- | --- | --- | --- |
| `api` | `Dockerfile`, Python 3.12 / FastAPI Gateway | 8000, Desktop·Viewer 프록시 | 없음 |
| `kakao-desktop` | `Dockerfile.desktop`, Xvfb 1280×800×24, Openbox, Wine 11.8 staging amd64 WoW64, Fcitx5 한글 입력 | 8100, X11 가상 화면 | `/data/wine` |
| `kakao-viewer` | `Dockerfile.viewer`, x11vnc, noVNC, Python 3.12 | 6080, Desktop 인증·가상 화면 | `/data/settings` |

각 Function은 저장소 루트에서 빌드하며 같은 프로젝트의 사설 네트워크에 둡니다. Gateway만 공개 API 진입점입니다. Desktop과 Viewer의 HTTP, X11 TCP, VNC 원본 포트는 외부에 공개하지 않습니다. Xvfb의 TCP 연결은 프로젝트 내부 Viewer용이며, 서버 자체 Wayland 데스크톱이나 사용자의 물리 화면을 제어하지 않습니다.

- Wine은 이미지에 고정된 11.8 staging 경로를 사용합니다. 64비트 일반 Wine prefix `WINEARCH=win64`를 만들며, WoW64 런타임으로 32비트 클라이언트도 지원합니다. 빌드 시 Wine UIA 보완 모듈(32/64비트), 네이티브 접근성·입력·시계 진단용 Windows 실행 파일을 준비합니다. Native Win32 C/C++ 원본과 Wine 패치는 `native/`로 분리되어 있으며 Dockerfile.desktop이 종전과 같은 출력 경로 `/opt/kakao/`로 helper를 빌드합니다. `docker/`는 컨테이너 기동·진단 셸 스크립트입니다. Docker/Wine 런타임 자체를 없애는 변경이 아닙니다. [네이티브 제어](native-control.md).
- Desktop의 Wine prefix와 프로그램/계정 데이터는 영구 볼륨에 유지됩니다. 등록 기기 DB, 즐겨찾기, 전송 기록과 앱의 서버측 저장 역시 영구 데이터이므로 백업·접근 권한 관리가 필요합니다. 브라우저 세션이나 화면 새로고침이 Wine 데이터를 초기화하지 않습니다.
- Viewer는 영구 `settings.json`과 내부 RFB passfile을 사용합니다. 화면 설정 기본값은 켜짐이며 passfile이 없으면 내부 인증용 파일을 자동 생성합니다. 기존 안전한 파일을 보존하고, 형식/권한이 잘못된 파일은 화면 연결을 차단합니다.
- 공개 `GET /healthz`는 서비스/설치 진단이며 로그인 완료 증명이 아닙니다. 카카오톡 계정 상태와 실행 상태의 최신 판정은 등록 후 `GET /v1/desktop-app/status`에서 확인합니다.

## 2. 설치·실행 운영 절차

서버 관리자는 필요한 Function을 다음 설정으로 배포합니다.

1. Windows용 공식 설치 파일을 필요할 때 저장소의 공개 릴리스에 `KakaoTalk_Setup.exe`로 첨부합니다. 기본 다운로드는 최신 공개(published) 릴리스 파일이며 초안은 대상이 아닙니다. `KAKAO_INSTALLER_URL`을 별도로 설정하면 덮어쓸 수 있습니다.
2. 32~512자의 공백 없는 인쇄 가능한 ASCII 임의 서비스 인증값을 `KAKAO_CONTROL_TOKEN`으로 세 Function **모두 동일하게** 런타임에 설정합니다. 공개 웹/Qt·빌드 로그·저장소에 값을 넣지 않습니다. 이 값은 Gateway/Viewer/Desktop 간 사설 서비스 인증과 서버 관리에 사용하며, 일반 앱·개발자 Bearer를 대신하지 않습니다. 새 Windows 이름 지정 빌드 기능은 별도의 기기별 승인과 Desktop 서버에만 설정하는 `KAKAO_WINDOWS_BUILD_GITHUB_TOKEN`이 필요합니다. 이 선택 기능의 토큰이 없으면 일반 채팅 연결을 막는 대신 빌드 요청만 차단합니다.
3. 로컬 개발 환경의 일반 Docker Compose는 `docker compose up --build -d`로 실행합니다. 실제 운영에서는 플랫폼의 Function 배포 절차와 영구 볼륨을 유지합니다. 배포 간 볼륨 이름이 바뀌지 않도록 확인하고, 기존 데이터를 삭제하거나 초기화하지 않습니다.
4. 표준 사설 네트워크 별칭은 `fn-api`, `fn-kakao-desktop`, `fn-kakao-viewer`입니다. Gateway/Viewer가 Desktop의 사설 인증 경로를 사용할 수 있어야 하고, Viewer는 Desktop의 Xvfb 디스플레이에 연결할 수 있어야 합니다. `PUBLIC_API_URL`에 공개 URL의 프로젝트 접두어가 있으면 내부 HTTP 경로로 전달할 때 제거합니다. 등록 브라우저 인증은 현재 운영 App/API HTTPS Origin에 정확히 제한되므로 로컬 Compose를 바로 완전한 등록 웹 운영 환경으로 간주하지 않습니다. [Caddy 없이 localhost에서 실행](local-without-caddy.md)의 독립 Compose 및 루프백 실행기, 일반 기능/화면 권한과 운영 인증 분리를 참고하세요. 기존 Compose와 병합하지 않습니다.

로컬 Compose의 비민감한 읽기 진단 예:

```sh
curl -fsS http://127.0.0.1:8000/healthz
docker compose logs kakao-desktop
```

### 설치 단계와 복구

설치 단계는 Wine 초기화(1/6), 의존성 설치(2/6), 준비 완료(3/6), 카카오톡 설치 파일 다운로드(4/6), 설치(5/6), 실행(6/6)입니다. 서버의 설치 감독 루프는 브라우저 등록·페이지·단기 세션 없이도 동작합니다. 과거 알려진 설치창의 OCR 자동 클릭 코드는 남아 있으나 현재 관리 컨테이너의 UIA-only 정책에서 OCR 실행 전에 차단됩니다. 실제 설치 마법사가 추가 조작을 요구하면 승인된 운영자가 화면에서 직접 확인하며, OCR 실패를 설치 완료로 간주하지 않습니다.

시작 시 영구 Wine prefix의 의존성 표식, 레지스트리, 필수 DLL을 검사하고 준비가 완료된 환경을 재사용합니다. 신버전 `bin/KakaoTalkUI.exe`와 구버전 `KakaoTalk.exe` 중 확인된 패키지를 사용합니다. 실행 대상은 지원된 설치 경로의 일반 파일(MZ 표식 포함)이며 Wine 심볼릭 링크를 탐색하지 않습니다. 최초 설치 또는 명시적 복구 요청만 설치를 시작합니다. 실패한 설치를 재시작할 때마다 자동 반복하지 않습니다.

설치 파일 존재, 설치 창 종료, 프로세스 실행, 카카오톡 창 확인, 로그인 확인은 각각 별도 증거입니다. 설치 마법사가 열려 있거나 결과가 미확인이라면 같은 프로그램을 중복 실행하지 않습니다. 실행이 늦거나 창이 일시적으로 없어도 즉시 프로세스 종료로 판단하지 않습니다.

재설치는 등록 개발자 세션의 명시적인 확인 요청(`POST /v1/kakao/reinstall`)으로 수행합니다. 현재 지원되는 시스템 설치 디렉터리 또는 검증된 사용자별 Qt 설치 패키지만 같은 볼륨에 임시 보관하여 교체합니다. 설치 파일·프로세스·경로 확인 실패 때 이동/삭제하지 않습니다. 실패 시 복구하며 복구 불명확 상태에서는 추가 요청을 차단합니다. Wine prefix·계정 프로필은 보존하지만 카카오톡 자체 재인증이 필요할 수 있습니다. Wine 데이터 삭제/초기화는 일반 등록 브라우저나 공개 Gateway의 허용 기능이 아닙니다.

## 3. 카카오톡 표시 시간 (한국 표준시)

Desktop 이미지의 자체 `/etc/localtime` 및 `/etc/timezone`을 `Asia/Seoul`로 설정합니다. 기본 IANA `TZ=Asia/Seoul` 등의 값은 Wine 11.8 CRT 해석 차이를 피하기 위해 시작 시 제거하고 시스템 시간대를 사용합니다. 외부 마운트로 localtime이 달라졌을 때는 POSIX `KST-9`로 fallback하며, 별도의 명시적 관리자 TZ override는 유지합니다. 호스트 시간, Wine 데이터와 송신 메시지의 원래 날짜/시간을 변경하지 않습니다. UIA 결과는 화면 원문을 유지하며 읽기 단계에서 임의로 +9시간 보정하지 않습니다.

부팅 시 고정 형식 `KAKAO_TIMEZONE`과 `KAKAO_WINE_CLOCK` 로그를 읽습니다. Windows clock probe는 로그인·창 조작·레지스트리 변경 없이 읽기만 하며 기본 8초(종료 신호 후 최대 2초 정리)로 제한하고 실패해도 일반 클라이언트 시작을 막지 않습니다.

**확인된 운영 사실과 남은 진단 한계:**

- 이전 배포 `fae161f` 실검수에서 Linux +0900, Win32 `win32_offset_min=540`, `win32_bias_min=-540`, `korea_key=1`(Korea Standard Time), `dst_rules=0`, `clock_consistent=1`이 확인되었습니다. 기존 대화의 실제 표시도 한국 표준시 UTC+9와 일치했습니다.
- 그런데 현재 main의 CRT 진단은 offset 범위를 ±24**분**으로 잘못 제한하는 검사식 때문에 정상 540분도 `msvcrt=unavailable`, `ucrt=unavailable`로 나올 수 있습니다. 따라서 `kst_verified=0`/probe 미확인은 CRT 분기까지 성공한 증거가 아닙니다. Linux/Win32/화면 확인과 독립적으로 보고하고 CRT 진단은 미확인 상태로 유지합니다. 후속 수정은 이 문서의 기준 main에서 완료된 것으로 보지 않습니다.

```sh
# 로컬 Compose의 기본 KST 설정에서만 사용하는 읽기 진단 예
docker compose logs kakao-desktop | grep -E 'KAKAO_TIMEZONE|KAKAO_WINE_CLOCK'
docker compose exec -T kakao-desktop env -u TZ WINEDEBUG=-all timeout --foreground --signal=TERM --kill-after=2s 8s /opt/wine-11.8-staging-amd64-wow64/bin/wine /opt/kakao/kakao-clock-probe.exe --expect-kst
```

위 추가 진단은 운영자가 동일한 준비 완료 Wine prefix 및 기본 korea_localtime 모드를 확인한 뒤 직접 실행할 수 있는 예시입니다. 명시적 관리자 override가 있는 환경에는 그대로 적용하지 않습니다. 현재 기준의 probe 자체 한계 때문에 종료 코드만으로 화면 시간이 잘못됐다고 단정하거나 Wine 시간대·기존 기록을 변경하지 않습니다.

## 4. 등록 기기와 화면 연결

권한 있는 서버 관리자는 두 방법 중 실제 배포 방식에 맞게 기기 관리자 메뉴를 엽니다. 코드 발급은 승인된 서버 터미널에서만 진행합니다.

**방법 A: GitHub 저장소의 스크립트**

```sh
git clone https://github.com/bluehawhy/kakao_talk_api_linux.git
cd kakao_talk_api_linux
bash scripts/kakao-device-manager.sh
```

이미 클론된 호환 소스가 있으면 해당 저장소 루트로 이동해 스크립트를 실행합니다.

**방법 B: Docker Compose 직접 실행**

```sh
cd "<Compose 파일이 있는 디렉터리>"
docker compose config --services
docker compose ps
docker compose exec kakao-desktop python -m app.handler.app_device_auth
```

기본 저장소의 서비스명은 `kakao-desktop`입니다. 플랫폼이 생성한 Compose라면 실제 Desktop Function의 프로젝트·Compose 파일·서비스명을 확인해 명시적으로 사용합니다. 기본 소스의 `bash scripts/kakao-device-manager.sh --compose`도 동일한 기능입니다. 별도 Caddy 없는 로컬 전용 실행기는 등록 코드를 수동 입력하지 않는 방식이므로 [로컬 전용 안내](local-without-caddy.md)를 사용합니다.

운영 모드는 실행 중인 Desktop 컨테이너를 프로젝트 slug, Function 이름, Compose 서비스 라벨과 **전체 64자리 컨테이너 ID**로 검색합니다. 컨테이너가 정확히 하나이고 재검사한 상태·라벨이 일치할 때만 기존 `python -m app.handler.app_device_auth` 메뉴를 엽니다. 컨테이너 이름을 임의로 고정하지 않습니다. 메뉴는 등록 코드 발급, 활성 기기 목록, 명시적 재확인 후 등록 기기 삭제, 종료를 제공합니다. 코드(5분·일회용), 기기 토큰(최대 30일)과 세션 인증값은 다른 사람이나 로그·스크린샷에 공유하지 않습니다. 상세는 [등록 일반 앱](desktop-app.md)을 참고하세요.

- 등록 브라우저의 HttpOnly 기기 쿠키와 최대 1시간 일반 앱 세션은 일반 채팅용입니다. 유효 등록 브라우저의 일반 세션에서 **별도 최대 15분** 개발자 및 화면 권한을 발급합니다. 일반 앱의 Bearer를 개발자 권한으로 직접 재사용하지 않습니다.
- 개발자 HTTP 요청은 고정 App Origin과 기기 쿠키, 전용 단기 인증, 허용된 API 목록을 검증합니다. 서버 내부 서비스 인증값으로 공개 API를 호출하는 옛 방식은 지원하지 않습니다.
- 화면은 고정 API Origin의 `/viewer/managed.html`과 별도 HttpOnly 화면 쿠키를 사용합니다. 공개 `/viewer/registered-websockify`가 새 권한, Origin, 기기 쿠키를 검증한 후 사설 Viewer에 연결합니다. Gateway/Viewer 모두 유휴 상태에도 약 1초 간격으로 Desktop의 실시간 권한을 확인하고 만료·철회·세션 교체·검증 실패 때 연결을 닫습니다. VNC 인증은 Viewer 내부 loopback(5900)에서만 수행하며 원본 passfile/비밀번호를 브라우저 URL·JSON·postMessage로 전달하지 않습니다.
- 옛 VNC 비밀번호 세션/credentials API와 raw WebSocket은 폐기했습니다. 별도 화면 비밀번호 입력은 필요하지 않습니다. 카카오 계정 ID/비밀번호 제출 HTTP 폼도 폐기했으며, 실제 카카오톡 창에서 사용자가 로그인 및 모바일/QR 인증을 직접 진행합니다.
- 화면 설정 변경은 서버 관리 범위입니다. Viewer만 재시작하면 화면 연결은 끊기지만 Desktop과 Wine 데이터는 유지됩니다. 사용자 계정 로그인 상태와 화면 세션 연결 여부는 다른 상태입니다.

### 호환 배포
등록 기기 화면 경로를 전환할 때 세 Function과 웹을 호환 가능한 버전으로 함께 갱신합니다. 구 raw WS를 다시 활성화하는 부분 롤백은 지원하지 않습니다. Viewer(신규 내부 인증, raw 폐기) → Desktop(등록 권한 검증) → Gateway(공개 라우팅) → 웹 정적 자원 순서로 전환 검증합니다. 일부 서비스가 호환되지 않거나 공유 서비스 인증 설정이 없으면 연결을 차단합니다. 볼륨·기기 DB는 백업하고 그대로 유지합니다.

## 5. 실행·로그인 상태 판정의 최신 변경

일반 앱 상태 API는 설치/라이프사이클 진행 중에는 UIA 계정 확인을 건너뛰고, 시작·종료·재설치 상태가 조회 중 바뀌면 결과를 미확인으로 반환합니다. 안정된 설치 상태에서 아래 순서로 읽기 전용 판정을 수행합니다.

1. 메인 창이 앞에 있거나 다른 창에 가려져 있어도 친구 목록 또는 채팅방 목록을 확인하면 `logged_in`으로 판단합니다. UIA 목록 자체에 친구·채팅 이름이 있으면 별도 제목이 필요 없습니다. 이름 없는 목록은 해당 본문 제목 아래에 하나 이상 있어야 합니다. 왼쪽 탭 이름만으로는 로그인으로 판단하지 않습니다. 전면 대화창의 검증된 구조도 기존과 같이 로그인 근거로 사용합니다. 실제 로그인 폼이 확인되면 `login_required`이며 로그인 증거가 충돌하면 미확인으로 둡니다.
2. 계정 상태를 읽지 못한 경우 창 선택기의 검증된 목록을 다시 조회하여 `main`, `background_main`, `room` 중 해당 상태를 확인합니다. 창을 강제로 활성화하거나 최대화하지 않습니다. 부분 스캔에서 목록이 비었다고 창 부재로 확정하지 않습니다.
3. 확인된 창도 없다면 설치된 PE 실행 파일의 `/proc` 매핑 device/inode를 검사하여 `running`, `stopped`, `unknown`을 구별합니다. 실제 실행을 확인해도 로그인 성공으로 승격하지 않습니다.

일반 앱 응답의 `client_process_state`, `client_window_state`, `account_state`, `account_state_reason`, `account_state_source` 및 `installation.readiness_source`를 확인합니다. UIA 계정 증거가 없으면 `client_ready=false`를 유지하고 설치 단계의 과거 표기를 `reported_label`로 보존한 채 현재 상태에 맞는 화면 설명만 갱신합니다. 이 읽기는 상태 파일을 바꾸지 않고 프로세스를 다시 시작하지 않습니다. 창이 보이지 않는다는 이유만으로 '실행 안 됨'을 확정하는 이전 문제를 보완하는 소스 변경입니다.

운영 배포 메타데이터 확인 결과 Desktop/Gateway/웹은 `7a38dd9`, Viewer는 호환 버전 `90d1d57`입니다. 이는 배포 커밋 확인이며, 등록된 사용자 UI에서 뒤쪽 창/최대화 전환 상태 판정을 재검수한 결과는 아직 아닙니다. 실제 운영 검수는 별도 기록으로 구분합니다.

## 6. 운영 장애 읽기 진단

| 로그 | 확인할 내용 |
| --- | --- |
| `KAKAO_TIMEZONE`, `KAKAO_WINE_CLOCK` | Linux/Win32 시간대와 독립 CRT 진단 상태; 위 한계 참고 |
| `KAKAO_INSTALL_DISCOVERY`, `KAKAO_INSTALLER_UI` | 설치 파일 발견, 재사용/실패, 설치 단계, OCR 자동 조작 차단 및 수동 확인 필요 여부 |
| `KAKAO_REINSTALL`, `KAKAO_REINSTALL_PATH` | 재설치 단계 및 복구 상태; 경로 유형/거절 사유 |
| `KAKAO_APP_STATUS` | UIA 미확인 시 실제 프로세스 및 창 상태 분리 |
| `KAKAO_TRACE`, `KAKAO_OP` | 고정된 작업/단계/실패 코드와 실행 경과; 사용자 데이터나 토큰을 추적하지 않음 |
| `KAKAO_VISIBLE_BUBBLES` | 전체/읽음/미확인·미분류 수, provider 상태, 프레임 진단 |
| `KAKAO_CURRENT_DRAFT`, `KAKAO_CURRENT_CHAT_ACTION` | 작성란 증명, 전송 전 차단, 실제 실행과 결과 미확인 분리 |

로그는 권한 있는 서버 관리자가 읽습니다. 계정값, 등록 토큰, 실제 방 이름, 메시지 원문·OCR 원본을 공개 문서나 일반 로그에 복제하지 않습니다. `dispatched_unconfirmed`는 사용자의 발신 말풍선 증명이나 상대방의 수신·읽음과 별개이며 결과 미확인 요청을 자동 재전송하지 않습니다.
