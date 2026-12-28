# 실행 기반과 현재 제한

> 상태: 설치 상태 확인과 자동 진행은 `kakao-desktop` 서버가 담당합니다. 새 배포 후 Wine 및 카카오톡 실행 흐름은 실제 환경에서 확인해야 합니다.

## 현재 구현

- 세 Function용 Dockerfile을 분리했습니다. `api`는 공개 인증·프록시, `kakao-viewer`는 noVNC와 내부 RFB 인증, `kakao-desktop`은 Xvfb·Wine·카카오톡을 담당합니다.
- KakaoTalk Function은 `/data/wine`에 Wine 환경을 보관합니다. 설치 파일이 없으면 GitHub의 최신 공개 릴리스에서 `KakaoTalk_Setup.exe`를 받습니다. `KAKAO_INSTALLER_URL`로 주소를 바꿀 수 있습니다.
- Viewer Function은 `/data/settings`에 화면 설정과 사설 RFB passfile을 보관합니다. 기본 설정은 켜짐이며 최초 passfile을 자동 생성하고 기존 개인 파일을 보존합니다. 형식/권한이 잘못된 파일은 연결을 차단합니다. 브라우저는 별도 화면 비밀번호를 입력하지 않습니다.
- 화면 켜기·끄기 API는 설정을 Viewer 볼륨에 저장하고 Viewer Function만 재시작합니다. KakaoTalk Function은 재시작하지 않습니다.
- 공개 `GET /healthz` 및 등록 앱 상태와 내부 설치 로그에서 런타임과 번호가 붙은 설치 진행 단계를 확인합니다. `kakao-desktop` 서버가 Wine Mono와 KakaoTalk 설치 창을 OCR로 확인하고 버튼을 자동 진행합니다. 브라우저 기기 등록과 단기 세션은 일반 채팅·개발자 도구·화면 조작에 사용하며, 서버 자체 설치 감시에는 필요하지 않습니다. 대시보드 공개 URL처럼 `PUBLIC_API_URL`에 프로젝트 경로가 포함되면 접두어를 제거해 내부 API 경로로 전달합니다. `GET /v1/session`은 프로세스 단계와 로그인 상태 `unknown`을 반환합니다.
- 카카오 계정의 직접 웹 로그인 폼과 HTTP 제출은 폐기했습니다. 기존 화면 연결의 카카오톡 실제 창에서 사용자가 로그인 및 모바일/QR 인증을 직접 진행합니다.
- 내부 X11 화면 캡처, 창 확인, 마우스·키보드, 클립보드 및 협력 작업 간 잠금 기능. 상세는 [기본 화면 조작](07-desktop-control.md)을 참고하세요.

## 구현 범위

등록 일반 앱의 현재 UIA 목록·대화 읽기·전송 범위는 [일반 앱 API](desktop-app.md)를 참고하세요. 초기 설계의 구 `/v1/chats` 계열은 공개 접근을 허용하지 않습니다. 실제 설치 및 계정 인증 검수는 운영 환경에서 별도 진행합니다.

## 설치 진행 단계와 Wine Mono 창

### 카카오톡 화면 시간대 (한국 표준시)

Desktop 컨테이너 이미지 자체의 `/etc/localtime`을 `/usr/share/zoneinfo/Asia/Seoul`로 연결하고 `/etc/timezone`도 맞춥니다. 호스트 시간·시간대, 기존 Wine 데이터/계정, 보낸 메시지 시간 원문은 바꾸지 않습니다. Wine 11.8의 Windows CRT는 Linux IANA 형식 `TZ=Asia/Seoul`을 숫자 offset으로 잘못 해석할 수 있기 때문에, 기본 한국 환경의 해당 변수를 제거해 Win32의 시스템 시간대를 따르게 합니다. 외부 마운트로 localtime 링크가 다르면 한국 고정 POSIX `KST-9`로 fallback합니다. 다른 명시적인 관리자 TZ override는 보존합니다(Windows CRT와 호환되는 POSIX 형식이어야 하며 다른 IANA override의 CRT 호환성을 보장하지 않습니다).

새 부팅 때 `KAKAO_TIMEZONE` 로그의 `linux_offset=+0900` 및 `KAKAO_WINE_CLOCK`의 `win32_offset_min=540`, `win32_bias_min=-540`, `msvcrt_now_min=540`, `ucrt_now_min=540`, 겨울·여름 offset 540 및 `kst_verified=1`을 확인합니다. `korea_key=1`은 Win32의 Korea Standard Time 매핑을 뜻합니다. Clock probe는 로그인/창 활성화/레지스트리 변경 없이 읽기만 하며, 제한 시간 8초 및 미확인 기록으로 종료하고 일반 앱 시작을 막지 않습니다.

```sh
docker compose logs kakao-desktop | grep -E 'KAKAO_TIMEZONE|KAKAO_WINE_CLOCK'
# 기본 Asia/Seoul 이미지로 실제 Windows 시간을 추가 확인 (읽기 전용)
docker compose exec -T kakao-desktop env -u TZ wine /opt/kakao/kakao-clock-probe.exe --expect-kst
```

설치 진단은 `kakao-desktop` 로그에서 확인할 수 있습니다. `KAKAO_INSTALL_DISCOVERY`는 시작 모드, 확인된 실행 파일 이름, 기존 설치 재사용·Wine 복구·재시도 차단·설치 검증을 구분합니다. `KAKAO_INSTALLER_UI`는 설치 단계, OCR 버튼 후보 수와 제외 사유, 클릭 요청/확인 여부, 이후 창 관찰과 시간 초과를 JSON으로 기록합니다. `transition_observed` 중 `known_next_step`은 알려진 다음 단계이고, `changed_title_unmapped`는 창만 바뀌었음을 뜻합니다. 설치 OCR 진단에는 화면·OCR 원문, 창 제목, 사용자 경로, 자격 증명을 남기지 않습니다.

설치가 완료되면 기존 설치 버튼이 **재설치**로 바뀝니다. 화면 세션으로 연결한 뒤 버튼을 눌러 확인하면 `POST /v1/kakao/reinstall`에 요청합니다. 완료 화면에서 확인창을 자동으로 열지 않습니다. 재설치는 `Program Files` 또는 `Program Files (x86)` 아래의 `Kakao/KakaoTalk`에 있는 단일 Windows 패키지와 사용자별 `AppData/Local/Programs/Kakao/KakaoTalk`의 검증된 최신 Qt 설치본만 대상으로 합니다. `Programs` 밖의 카카오톡 캐시와 프로필은 설치 파일로 취급하지 않습니다. 사용자 지정 경로, 심볼릭 링크, 실행 중인 카카오톡 프로세스를 안전하게 확인할 수 없는 경우에는 이동·삭제하지 않습니다. Wine 환경과 사용자 프로필을 삭제하지 않지만 카카오톡 로그인이나 PC 인증은 다시 필요할 수 있습니다.

설치 파일을 먼저 확인한 다음 기존 프로그램만 같은 볼륨에 임시 보관하고 설치 마법사를 시작합니다. 새 실행 파일을 확인한 뒤 기존 프로그램 백업을 제거합니다. 실패하면 기존 프로그램을 복구하며, 안전하게 복구할 수 없거나 정리가 남으면 파일을 보존한 채 추가 재설치를 차단합니다. 설치 프로그램이 시간 초과된 경우 다음 깨끗한 데스크톱 시작에서 복구를 시도합니다. 운영 로그에서 `KAKAO_REINSTALL` 상태와 사유를 확인할 수 있습니다. `KAKAO_REINSTALL_PATH`에는 실제 설치 경로나 사용자 이름 없이 지원하는 설치 유형 또는 거절 사유만 기록합니다.

마침 입력은 설치 도구의 창이 닫힌 것을 확인해야 완료로 기록합니다. 실행 파일은 설치됐지만 별도의 설치 도구 창이 남으면 화면에 확인이 필요하다고 표시하고, 같은 프로그램을 바로 중복 실행하지 않습니다. 재설치 후 확인된 “현재 사용자에게만 설치” 안내에 한해 재설치 한 건당 한 번만 OK를 누릅니다. 정확한 창·문구·버튼이 아니거나 안내가 반복되면 화면에서 직접 확인해야 합니다. 카카오톡 창이 보였다는 판정은 계정 로그인이나 PC 인증 완료 판정과 별개입니다. 이 단계에서는 화면이나 OCR 원문을 로그에 저장하지 않습니다.

런처 프로세스가 창을 표시하지 않은 채 오래 남아 있으면 서버는 실행 시작 이후 최소 60초를 기다린 뒤 설치기와 클라이언트 창이 둘 다 없는지 연속 확인합니다. 확인되면 실행 시간 초과 상태로 표시하고, 새로 확인한 사용자 요청에 한해 재설치를 시도할 수 있습니다. 화면 상태를 읽을 수 없거나 설치 창이 나타나면 재시도를 막습니다. 실제 재설치에서는 기존 Wine 프로세스의 파일 식별 검사를 계속 적용하며, 창이 없다는 이유로 프로세스가 종료됐다고 판단하거나 자동으로 다시 실행하지 않습니다.

설치 순서는 런타임 상태와 별도 단계 값으로 함께 기록합니다. `GET /healthz`는 공개 상태 확인용이며 일반 앱 상태 확인은 기기 등록 후 사용합니다. Wine 초기화(1/6), 의존성 설치(2/6), 준비 완료(3/6), 카카오톡 설치 파일 다운로드(4/6), 설치(5/6), 실행(6/6) 순입니다.

```sh
curl http://127.0.0.1:8000/healthz
docker compose logs kakao-desktop
```

개발자 도구와 화면 연결은 유효 등록 브라우저에서 자동으로 발급되는 최대 15분의 단기 권한을 사용합니다. 별도 화면 비밀번호는 받지 않습니다. UIA 검증·실제 창 조작 및 승인된 설치 경로는 기존 안전 가드를 유지합니다. 내부 설치 감독 루프는 웹 페이지/세션에 의존하지 않습니다. 예전 비밀번호 세션과 제어 토큰으로 공개 API를 호출하는 방식은 폐기되었으므로 운영 상태는 등록 웹 UI 또는 사설 서버 로그로 확인합니다.

## 실행 시도

1. Windows용 공식 설치 파일을 GitHub 릴리스에 `KakaoTalk_Setup.exe`라는 이름으로 첨부합니다. 컨테이너는 `https://github.com/bluehawhy/kakao_talk_api_linux/releases/latest/download/KakaoTalk_Setup.exe`에서 최신 **공개(published)** 릴리스 파일을 받습니다. 초안(draft) 릴리스는 다운로드 대상이 아닙니다.
2. 32~512자 인쇄 가능한 공백 없는 ASCII의 임의 제어 토큰을 안전하게 준비하고 `KAKAO_CONTROL_TOKEN` 환경변수 또는 접근 권한을 제한한 `.env` 파일에 설정합니다. 세 Function 모두 동일한 서버 내부 서비스 인증 비밀값을 받으며 공개 웹/Qt에 노출하지 않고 소스에 올리지 않습니다.
3. 로컬 개발은 `docker compose up --build -d`로 세 컨테이너를 실행하고 `curl http://127.0.0.1:8000/healthz`를 확인합니다. Dashboard Function 배포에서는 각 Function과 영구 경로를 먼저 구성합니다. 서버 내부 설정에만 같은 토큰을 사용합니다. 로컬 Compose를 프로젝트 경로 뒤에 두는 프록시로 공개한다면 `PUBLIC_API_URL`에 전체 공개 URL(예: `https://api.example.com/kakao_talk`)을 설정합니다. 대시보드 플랫폼 배포에서는 프로젝트의 공개 URL을 자동 주입합니다. GitHub 저장소가 비공개라면 직접 다운로드 URL은 쓸 수 없으므로 인증된 다운로드 구성이 필요합니다.

컨테이너가 시작될 때 서버는 영구 Wine prefix에서 신버전 `bin/KakaoTalkUI.exe`를 우선 확인하고 구버전 `KakaoTalk.exe`도 지원합니다. `drive_c`의 Program Files, Program Files (x86), 사용자 AppData/Local 및 별도 Kakao·KakaoTalk 설치 디렉터리에서 Windows 실행 파일 표식(`MZ`)이 있는 일반 파일만 실행하며 심볼릭 링크를 따라가지 않습니다. 최초 설치 또는 명시적 설치 요청 때만 설치를 시작하며, 마법사 종료 후 최대 30초 동안 실행 파일을 확인합니다. 확인에 실패해도 재시작 시 설치를 자동 반복하지 않습니다. 설치 마법사 창은 실행 중인 클라이언트로 간주하지 않습니다. 의존성 준비 표식, 레지스트리, 필수 DLL 및 실행 파일이 있으면 Wine 초기화·설치를 건너뜁니다. 파일이 누락돼도 시작할 때 영구 데이터를 지우지 않습니다. 명시적으로 승인한 Wine 데이터 삭제만 초기화를 허용합니다. 설치 창은 서버의 OCR 감독 루프가 60초 간격으로 읽고, 알려진 제목·본문·버튼 조합만 처리합니다. 이 흐름은 브라우저의 세션이나 설치 버튼 요청에 의존하지 않습니다. `KAKAO_INSTALLER_URL`을 지정하면 기본 공개 릴리스 다운로드 주소를 덮어쓸 수 있습니다.

Wine 데이터 삭제·초기화는 등록 브라우저의 개발자 권한이나 공개 Gateway로 실행할 수 없습니다. 데이터 삭제 후 별도 설치·복구는 안전한 서버 관리 절차와 기존 명시 확인을 따릅니다. 설치 실패 시 상태와 서버 로그에 실패 단계가 기록되며, 화면의 **설치 재시도** 버튼은 오류 복구용입니다. Wine과 KakaoTalk 호환성, 실행 경로, 한글 입력은 별도 확인이 필요합니다. API 포트는 기본적으로 호스트의 localhost에만 바인딩됩니다. 외부에 연결할 경우 설치자가 인증과 HTTPS를 구성해야 합니다.

상태 `process_running`은 Wine 프로세스가 시작된 것으로 관찰되었다는 의미일 뿐 카카오톡 로그인이나 정상 작동을 보장하지 않습니다. 볼륨에는 민감한 카카오톡 데이터가 포함될 수 있습니다.

## 화면 설정과 재시작

Viewer Function의 기본 화면 설정은 켜짐입니다. 내부 passfile이 없으면 자동 생성하며 사설 파일 권한이나 형식이 안전하지 않을 경우 `configuration_error` 상태로 연결을 차단합니다. 화면 설정 변경은 서버 관리 범위이며 등록 개발자 세션을 제어 토큰으로 승격하거나 공개 제어 API에 사용할 수 없습니다. Viewer 설정을 변경해 재시작하면 화면만 끊기고 Desktop 및 Wine 데이터는 유지됩니다.

## Function 배포 구성과 데이터 분리

세 Function을 같은 프로젝트의 사설 네트워크에 둡니다. API Function만 공개 API 진입점으로 지정합니다. Dashboard에서 Function 네트워크 별칭 지원이 반영된 버전이 필요합니다.

| Function 이름 | Dockerfile | 컨테이너 포트 | 영구 경로 |
|---|---|---:|---|
| `api` | `Dockerfile` | 8000 | 없음 |
| `kakao-viewer` | `Dockerfile.viewer` | 6080 | `/data/settings` |
| `kakao-desktop` | `Dockerfile.desktop` | 8100 | `/data/wine` |

각 Function의 빌드 컨텍스트는 저장소 루트 `.`입니다. `KAKAO_CONTROL_TOKEN`은 동일한 32~512자 인쇄 가능한 공백 없는 ASCII 비밀값을 세 Function에 런타임으로 전달합니다. API와 Viewer는 사설 Desktop 인증 별칭 `http://fn-kakao-desktop:8100`을 사용합니다. Gateway의 Viewer 사설 대상은 `fn-kakao-viewer:6080`입니다. 해당 Function별 별칭은 플랫폼 네트워크 구성에 제공됩니다. KakaoTalk 컨테이너의 Xvfb 화면은 프로젝트 사설 네트워크에서 Viewer가 연결합니다. VNC 원본 포트는 외부에 공개하지 않습니다.

- Viewer Function은 `/data/settings`에 `settings.json`과 `.debug-vnc-pass`를 저장합니다. Viewer 재배포나 화면 켜기·끄기로 재시작해도 값이 유지됩니다. 이 passfile은 서버 내부 RFB 인증에서만 사용하며 브라우저에는 노출하지 않습니다.
- KakaoTalk Function은 `/data/wine`에 Wine prefix와 KakaoTalk 설치 상태를 저장합니다. API·Viewer 업데이트와 별개입니다.
- API Function에는 영구 볼륨을 연결하지 않습니다.

### 등록 기기 화면 연결 버전으로 전환

세 Function과 웹을 **모두 동일 변경의 호환 버전**으로 배포합니다. 공개 Gateway만 먼저 업데이트하거나 HTML만 교체해서 기존 password/raw 연동을 그대로 사용하는 방식은 지원하지 않습니다.

1. 사설 연결과 영구 볼륨, 세 Function의 동일한 `KAKAO_CONTROL_TOKEN` 런타임 설정을 확인합니다. 비밀값 자체를 기록·출력하지 않습니다. 사용자에게 짧은 화면 연결 중단이 발생할 수 있습니다.
2. **Viewer부터 갱신**하여 구 pass/password API와 raw WS를 중단하고 새 내부 등록 화면 인증 경로를 실행합니다. Viewer 6080과 localhost VNC 5900을 공개하지 않습니다.
3. **Desktop을 갱신**하여 구 raw WS를 폐기하고 기존 기기 등록 DB의 새 단기 권한·사설 검증기가 활성화됐는지 확인합니다.
4. **Gateway, 웹 정적 자원 순으로 갱신**합니다. 기존 공개 비밀번호/자격증명 경로 및 raw WS가 실패하는지, 기기 미등록·만료·철회 시 화면·개발자 요청이 실패하는지 먼저 확인하고 등록된 브라우저의 정상 접근을 검수합니다.

일부 Function이 이전 버전이거나 내부 접근 실패·서비스 토큰 불일치 시 새 권한을 발급하거나 화면을 우회 연결하지 않습니다. 기존 raw 연결을 다시 활성화하는 부분 롤백은 피합니다.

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

각 컨테이너에서 파일 복원을 확인한 뒤 API Function을 새 Gateway 이미지로 업데이트합니다. 기존 API 볼륨은 새 배포와 로그인이 정상인지 확인할 때까지 삭제하지 않습니다. 볼륨 이동을 건너뛰면 기존 Viewer 내부 passfile 및 Wine 로그인·등록 기기 데이터를 찾을 수 없습니다.
## 우분투 데스크톱에서 화면 보기

운영 HTTPS 브라우저에서 [등록 기기 안내](qt-desktop-device-registration.md)에 따라 한 번 등록한 후 **화면 연결** 패널을 엽니다. 기존 UIA 계정 로그인 상태가 확인되지 않은 경우 실제 카카오톡 창에서 사용자가 로그인/모바일 인증을 진행합니다. 화면 연결 자체의 비밀번호 입력 단계는 없습니다.

Viewer는 `/data/settings/.debug-vnc-pass` (사설 권한 0600)의 VNC 인증을 localhost의 x11vnc 앞에서 서버 내부적으로 처리합니다. 공개 Gateway의 새 등록 WebSocket은 기기, 단기 화면 쿠키 및 일반/개발자 세션 상태를 연결 전과 유지 중 재검증합니다. 세션 만료·철회·종료 시 화면 연결을 종료합니다. Viewer 6080 또는 VNC 5900 포트의 외부 직접 공개 및 구 raw WS 경로 사용을 피하세요. 로컬 HTTP에서는 운영 브라우저 origin 인증을 우회하지 않고 모의 테스트만 진행합니다.

화면 설정을 끄면 Viewer의 VNC·WebSocket 전달이 중단되고 브라우저 연결이 끊깁니다. KakaoTalk Function과 로그인 상태, 영구 Wine 데이터는 유지됩니다.

## 다음 작업

실제 카카오톡 PC 화면에서 로그인·모바일 인증, 채팅 목록의 날짜·방 식별 정보와 보내기 전후 표시를 확인해 GUI 어댑터를 구현해야 합니다. 목록을 잘못 인식하거나 전송 확인이 불가능하면 전송을 중단하거나 불확실한 결과로 반환해야 합니다.


## 카카오톡 설치 화면 서버 자동 진행

`kakao-desktop`의 서버 감독 루프가 설치 단계를 확인하고 60초 간격으로 OCR을 실행합니다. OCR은 현재 창의 제목과 마지막 버튼 줄, 필요한 본문 문구를 단계별 규칙과 비교한 뒤 일치할 때만 버튼을 누릅니다. 순서가 정해진 맹목 클릭은 하지 않습니다. 설치 진행 화면은 다음 확인까지 대기하고, 알 수 없는 창은 조작하지 않고 로그에 남깁니다. 설치가 완료되면 컨테이너 시작 흐름이 설치된 실행 파일을 열어 로그인 화면으로 이동합니다. 웹 페이지는 5초마다 상태만 읽고 설치 버튼을 누르거나 OCR 감독 루프를 시작하지 않습니다.

현재 확인한 규칙은 다음과 같습니다.

| OCR 창 제목 | 추가 확인 | OCR 마지막 줄 | 처리 |
|---|---|---|---|
| `KakaoTalk Setup` | 현재 사용자 설치 안내 문구 | `OK` | `OK` 클릭 후 다음 창 검증 |
| `Installer Language` | — | `OK` | 한국어 선택 후 `OK` 클릭 |
| `KakaoTalk Setup` | 사용권 계약 문구 | `동의함` | `동의함` 클릭 |

그 밖의 설치 화면은 규칙이 추가되기 전까지 서버가 조작하지 않고 로그에 남깁니다. `GET /v1/install`과 `GET /healthz`로 현재 진행 단계와 실패 상태를 확인할 수 있습니다.

### 확인 창과 실행 준비는 별도 상태

설치 EXE 존재나 Wine 런처 종료만으로 설치 창이 닫혔다고 판단하지 않는다.
`package_installed`는 설치 파일 검증, `client_ready`는 설치 창이 사라진 뒤
카카오톡 창을 확인한 결과다. 기존 작업이 완료로 기록됐더라도 설치 창이
보이면 화면 확인 상태로 되돌린다. 재설치 중이나 알 수 없는 창에는 자동
입력을 보내지 않는다. 알려진 단일 OK 안내는 버튼을 찾은 뒤 입력 직전에만
한 번의 자동 클릭을 기록한다. 그 뒤에는 이미 시작한 흐름의 확인된 안내/마침만 진행하고,
새 설치·라이선스·설치 경로 선택은 진행하지 않는다.

설치 창과 로그인 창이 함께 남으면 실제 X11 포커스가 확인된 카카오톡 창에
있을 때만 로그인 창을 우선한다. 설치 창이 앞에 있거나 포커스가 불명확하면
계속 설치 확인 상태로 둔다. 창 판정에 로그인 화면 OCR은 사용하지 않는다.

## 운영 로그: 동작별 실패 확인

`kakao-desktop` 로그에서 `KAKAO_OP`를 필터하면 JSON으로 된 `step`, `event`, 선택 필드인 `reason`을 확인할 수 있습니다. 각 필드는 고정 코드만 허용합니다. 채팅방 이름, 메시지, 화면·OCR 원문, 로그인 정보, 인증 토큰, 요청 ID와 실제 예외 메시지는 이 로그에 쓰지 않습니다.

| 단계 | 볼 로그 | 판정 기준 |
| --- | --- | --- |
| 설치·재설치 | `step=install`, 기존 `KAKAO_INSTALL_DISCOVERY` / `KAKAO_INSTALLER_UI` / `KAKAO_REINSTALL` | 작업 수락·설치창 클릭·실행 확인은 서로 다른 상태입니다. |
| 로그인 | `step=login` | 직접 HTTP 로그인 제출은 폐기했습니다. 사용자가 실제 카카오톡 창에서 인증하며 UIA 계정 상태는 별도로 확인합니다. |
| 방 검색 | `step=search`, 기존 `KAKAO_AUTO_SELF`의 OCR 사유 | Win32 값 확인 실패를 전경 창·키보드 포커스·접근성 객체·컨트롤 종류/상태·위치·값 없음/불일치·시간 초과로 나눕니다. 검색어가 정확해도 방 이름과 '나' 배지, 새 창을 따로 검증합니다. |
| 대화 읽기 | `step=read` | OCR 검증 완료, 불완전, 권한 부족, 읽기 중, 화면 사용 불가를 구분합니다. |
| 메시지 전송 (웹에서 호출하는 서버 API) | `step=send` | 대상 탐색 → 새 창 확인 → 본문 확인 → 1회 전송 예약을 구분합니다. `dispatched_unconfirmed`는 수신 확인이 아니며, `dispatch_unknown`이면 같은 요청을 재전송하지 않습니다. |
| 안 읽은 알림 | `step=notice` | 배너 제목/배지, 채팅 탭, 정확한 방 이름(없음·낮은 신뢰도·동명), 미리보기, 행 배지, 캡처 중 화면 변경을 따로 기록합니다. 채팅방을 열거나 읽음 처리하지 않습니다. |

예: `KAKAO_OP {"step":"notice","event":"rejected","reason":"row_unread_badge_missing"}`. 알림 조회 API의 `collector.last_rejected`는 배너가 사라진 뒤에도 현재 프로세스에서 가장 최근의 실패 사유와 발생 시각을 반환합니다. 로그를 추가하면서 OCR 신뢰도 기준, 전송 대상 허용 범위, 알림 보존 정책은 변경하지 않았습니다.

### 한 실행에서 멈춘 단계 찾기

`KAKAO_TRACE`는 작업 시작·종료(`run_started`, `run_finished`)와 각 단계의 시작·완료·거절·예외(`phase_started`, `phase_completed`, `phase_rejected`, `phase_failed`)를 남깁니다. 같은 실행의 `KAKAO_TRACE`, `KAKAO_OP`, 검색·설치 상세 로그은 서버가 새로 생성한 `trace_id`로 묶입니다. `seq`로 순서를, `elapsed_ms`로 실행 시작 후 경과 시간, `took_ms`로 단계 소요 시간을 확인할 수 있습니다. 이 ID는 클라이언트 요청 ID나 사용자·채팅방 식별자가 아닙니다.

예를 들어 전송 시작 → 방 검색 → 검색어와 결과 검증 → 실패로 끝났다면, `run_finished.failed_phase=verify_query_and_result`이고 `dispatch` 단계는 시작하지 않습니다. 같은 실행의 `KAKAO_OP`에는 접근성 값 확인, `KAKAO_AUTO_SELF`에는 OCR 판정 사유가 남습니다. `dispatched_unconfirmed`와 `dispatch_unknown`은 수신 성공과 별개입니다.

설치 수락과 실제 백그라운드 재설치는 별도 실행입니다. 앱 재시작이나 컨테이너 경계를 넘겨 같은 ID를 이어 붙이지 않습니다. 알림은 실제 배너를 검사할 때만 실행 로그를 남기고 대기 중에는 남기지 않습니다.
