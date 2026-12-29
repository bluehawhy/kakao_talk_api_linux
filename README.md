# KakaoTalk API Linux

Ubuntu 서버 Docker/Wine 가상 데스크톱에서 실행 중인 PC 카카오톡을 등록된 기기의 웹 또는 Qt 클라이언트로 이용하는 개인 프로젝트입니다. **카카오의 공식 메신저 API 또는 공식 Linux 앱이 아닙니다.** 실제 PC 앱의 UIA(Windows 접근성)와 창 소유권을 확인해 동작하며, 제공되지 않는 정보나 불확실한 조작은 성공으로 처리하지 않습니다.

- 웹: `https://<웹_URL>/<서비스명>/`
- 공개 Gateway: `https://<API_URL>/<서비스명>`

URL은 배포 환경의 실제 HTTPS 호스트와 서비스 경로로 바꿉니다. 현재 소스의 운영 주소·등록 브라우저 origin 검증은 특정 배포 설정에 고정되어 있으므로 다른 도메인/서비스명은 [API 구성 경계](docs/02-api.md)를 확인한 뒤 관련 설정을 일관되게 변경·검수해야 합니다. 주소만 바꿔 인증 검증을 우회하지 않습니다.
- 운영 문서 및 배포 상태 조회 기준(2026-12-29 KST): 소스 `7a38dd93edfe0bee4b65a388d73037e4de9ac5a8`. 이후 main `bfd5c531` 계정 상태 보완과 별도 localhost 신규 기능의 [합성 검수 기록](docs/test-runs/test_2026-12-29_17fac88.md)을 구분합니다.
- 이전 운영 문서 기준 소스의 Desktop·Gateway API·웹 배포 메타데이터를 확인했습니다. 후속 수동 목록 갱신·상태 헤더 개선은 별도의 소스/검수 기록으로 구분합니다. Viewer는 등록 기기 기반 화면 권한이 적용된 `90d1d57` 버전입니다. 최신 버전의 모든 실기기 기능을 다시 시험한 것은 아닙니다.
- 현재 기본 Windows ZIP은 공개 메타데이터상 **`1d70f5f` 빌드**입니다. 웹/서버 최신 소스와 동일한 패키지라고 간주하지 마세요.

## 1. 웹 시작하기

1. 서버 관리자만 인증된 서버 터미널에서 기기 등록 코드를 발급합니다. 다음 두 가지 중 실제 배포 방식에 맞는 경로를 사용합니다. 이미 저장소를 클론해 두었다면 해당 프로젝트 루트로 이동하세요.
2. **방법 A — GitHub 저장소의 관리 스크립트 실행 (독립 Function 배포)**:

   ```bash
   git clone https://github.com/bluehawhy/kakao_talk_api_linux.git
   cd kakao_talk_api_linux
   bash scripts/kakao-device-manager.sh
   ```

   스크립트는 설정된 프로젝트·Function·서비스 Docker 라벨과 실행 중인 컨테이너의 정확한 ID를 재확인하며, 대상이 없거나 여러 개이면 실행하지 않습니다. 다른 프로젝트 slug에 배포했다면 실제 라벨과 설정이 일치하도록 검증하거나 아래 Compose 방식을 사용합니다.

   **방법 B — 실제 Docker Compose 파일이 있는 디렉터리에서 직접 실행**:

   ```bash
   cd "<Compose 파일이 있는 디렉터리>"
   docker compose config --services
   docker compose ps
   docker compose exec kakao-desktop python -m app.handler.app_device_auth
   ```

   기본 저장소의 Compose 서비스명은 `kakao-desktop`입니다. 관리 도구가 생성한 다른 Compose 프로젝트라면 해당 프로젝트의 실제 파일·프로젝트명·Desktop 서비스명을 확인한 뒤 실행합니다. 컨테이너 이름을 추정하거나 고정하지 않습니다. 기본 저장소라면 `bash scripts/kakao-device-manager.sh --compose`도 같은 방법입니다.

3. 기기 관리 메뉴: **1 등록 코드 발급 / 2 기기 목록 / 3 기기 삭제(확인 후 철회) / 4 종료**. 코드는 5분, 한 번만 유효합니다. 발급 코드나 비밀 토큰을 메신저·스크린샷·공개 로그에 남기지 마세요.
4. 웹에 코드를 입력하고 **기기 등록 및 연결**을 누릅니다. 유효한 같은 브라우저 프로필에서는 페이지 새로고침 시 자동 연결됩니다. 다른 브라우저·프로필은 별도 등록합니다.
5. 카카오톡 로그인이 필요하면 아래 **화면 연결**을 열어 실제 카카오톡 창에 직접 로그인하고 모바일 인증을 완료합니다. 웹과 Qt는 카카오 계정의 아이디/비밀번호를 수집하거나 API로 전달하지 않습니다.
6. 일반 채팅, **개발자 도구**, **화면 연결**은 별도의 영역입니다. 개발자 도구와 화면 연결은 기본적으로 닫혀 있습니다. 서버 연결 해제는 실제 카카오 계정 로그아웃이 아니며, 기기 등록 해제와도 구분합니다. 이 브라우저 등록 해제는 해당 쿠키와 연결 세션을 없앱니다. 서버에 남은 장치 권한 자체의 철회는 관리자 터미널에서 합니다.

[서버 터미널 기기 관리](docs/qt-desktop-device-registration.md)

## 2. 현재 일반 채팅

일반 웹은 반투명 글라스 UI를 사용합니다. 최근 목록에서 방을 선택하고, 검증된 말풍선을 읽으며, 실제 작성란을 확인한 후 명시적으로 전송할 수 있습니다.

| 기능 | 현재 구현과 제한 |
| --- | --- |
| 계정/창 상태 | 설치 파일, 프로세스, 메인/대화창 존재, 실제 UIA 로그인 증거를 구분합니다. UIA 로그인을 확인할 수 없지만 실제 창이 검증되면, 웹에서 이미 표시한 내용은 읽기 전용으로 남기고 방 열기·입력·전송 등 조작을 잠급니다. 복구 후 목록과 방을 다시 확인하며 이전 ticket을 재사용하지 않습니다. |
| 최근 채팅 | **목록 새로고침**을 누를 때만 현재 검증된 카카오톡 메인 창을 상단으로 활성화하고 UIA의 최근 행 최대 5개를 다시 읽습니다. 자동 로그인 상태 확인/창 가림으로 기존 목록을 비우지 않으며 갱신 실패 시 이전 목록은 읽기 전용으로 보존합니다. 화면·공급자 제한으로 5개 미만일 수 있습니다. 최근 목록만 독립 스크롤됩니다. |
| 즐겨찾기 | 같은 서버의 등록 기기 전체와 Qt가 공유하는 서버 SQLite 보관함. 신규 최대 20개, 제목과 별표만 표시합니다. 과거 기기별 저장 및 브라우저 로컬 저장을 안전하게 이전합니다. 안정적인 내부 방 ID가 아닙니다. 이미 명시적으로 검증한 실제 같은 대화창이 열려 있으면 새 등록 브라우저/세션에서도 서버의 정확한 native identity를 다시 확인하여 즉시 활성화합니다(다른 세션의 기존 증거는 읽기 전용). 새로 발견한 미확인 창·검색 후보만 화면 안에서 확인/취소하고 브라우저 팝업은 사용하지 않습니다. 신규 검색으로 열면 작업 검색어만 정리, 친구→채팅 탭 갱신, 최근 최대 5개 재검증 후 원래 방을 활성화합니다. 최근 목록 밖도 검증 가능할 때만 허용하며 자동 검색/자동 전송은 없습니다. [검색 검증](docs/favorite-search.md). |
| 대화 표시 | 동일 활성 방에 현재 보이는 UIA 말풍선의 원문·확인된 방향·실제 시각을 표시합니다. 날짜가 제공되지 않으면 추정하지 않습니다. 복합 행은 서버 판독에서 본문/카드 분리가 증명될 때만 구분하고 일반 앱에는 확인된 본문을 표시합니다. 안정적인 부모 Name만 읽히면 원문(본문 미분류)으로 표시합니다. 확인할 수 없는 것은 미확인입니다. 전 대화 내역 또는 수신 알림을 실시간 수집하는 기능이 아닙니다. |
| 텍스트 입력·전송 | 최대 512자, 줄바꿈 허용. 일반 웹/로컬 웹은 **전송** 버튼 한 번으로 서버에 단일 요청: 빈 작성란 확인 → 정확한 native 입력/원문 검증 → 검증된 전송 버튼 1회 → 실제 빈 작성란 및 신규 마지막 발신 원문 확인. 처리 중 중복 클릭 차단, 불확실 시 동일 요청 상태만 조회합니다. Qt의 기존 입력 확인/별도 전송 API는 호환 유지. 기존 초안 덮어쓰기/불확실 자동 재전송 없음. |
| 사진 및 서버 보관함 (웹) | UIA로 실제 사진 영역·소유 창이 확인된 때만 보이는 사진 미리보기를 제공합니다. PNG/JPEG/WebP 최대 10MiB 사진을 선택·검토 후 실제 카카오톡 파일 선택 UI에 한 번 요청할 수 있습니다. 사진/파일/영상은 서버 파일 보관함에 업로드·다운로드할 수 있습니다(최대 100MiB/파일). 카카오톡 다운로드 전용 폴더에서 완성된 파일을 별도 보관합니다. 일반 파일·영상 보관함 업로드는 채팅 전송이 아닙니다. 사진 원본 수신 자동 동기화, 모든 첨부 채팅 전송 또는 전체 대화 저장을 보장하지 않으며 실제 사진 전송 검수는 미완료입니다. |
| Windows Qt | Windows x64 C++/Qt 소스 및 빌드 워크플로를 제공합니다. 웹과 별도의 클라이언트로 같은 기기 등록/최근/즐겨찾기/텍스트 API를 사용합니다. 웹 사진·보관함·개발자/화면 UI 전체를 동일하게 제공하지 않으며 로그인 자체는 웹 화면에서 진행합니다. |

전송은 현재 방의 X11/Win32 신원, 접근성 작성란·정확한 원문·포커스, 마지막 발신 메시지와 중복 요청을 서버에서 다시 검증합니다. 서버 원클릭 경로는 요청 ID를 영속 예약하고 실제 native 이벤트 직전 같은 작성란의 원문을 재확인합니다. 전송 버튼을 호출한 뒤에는 작성란이 비워지지 않았거나 발신 말풍선이 늦게 나타나도 버튼을 다시 누르지 않습니다. 빈 작성란과 새 발신 말풍선 원문을 모두 확인하지 못하면 동일 ID의 **전송 결과 확인**만 사용하세요. 새 발신 말풍선 확인은 상대방의 기기 수신·읽음 증거가 아닙니다. 원문 또는 방 소유권이 불분명하면 전송하지 않습니다.

[일반 앱 사용·검수 상세](docs/desktop-app.md) · [서버 원클릭 전송 API](docs/02-api.md#일반-웹의-서버-원클릭-전송) · [공용 전송 안전 흐름](docs/18-unified-hybrid-send.md) · [UIA 운영 정책](docs/20-uia-only-actions.md)

## 3. 개발자 도구와 화면 연결

등록 기기 권한의 범위 안에서 창 선택·최대화/복원·검색·방 열기·UIA 비교/트리/작성란 진단·입력 및 설치/실행 상태 제어를 개발자 도구로 제공합니다. 카카오톡 검색창 Ctrl+F, 최대화·복원·정확한 창 전환·앞으로 올리기는 typed Win32 native helper로 수행하며 Linux X11의 실제 foreground/stack/geometry를 별도로 확인합니다. 일치하지 않거나 결과 불확실 시 X11으로 무조건 재실행하지 않습니다. [네이티브 제어와 X11 구분](docs/native-control.md). 개별 접근성 요소 번호와 액션 티켓은 그 조회에서만 유효하며 읽기 가능한 요소라는 이유로 클릭/전송 권한을 부여하지 않습니다. 원래 좌표가 화면에 잘린 경우 표시용 좌표와 실제 조작 가능한 좌표를 분리합니다. [클릭·키보드·검색·창 제어 API 명세](docs/02-api.md#개발자-및-등록-화면-연결)에서 실제 호출과 제한을 확인하세요.

**화면 연결**은 실제 카카오톡 데스크톱을 보는 별도 접이식 패널입니다. 등록된 브라우저와 단기 세션을 검증하며 별도 VNC 비밀번호 입력은 없습니다. 인증된 실제 화면에서는 계정 로그인 등 사용자가 직접 조작할 수 있습니다. 가상 화면 연결이 끊어진 것과 카카오톡 프로세스 정지는 구분합니다.

인증은 서버 발급 일회용 등록 및 기기 권한(30일), 브라우저 HttpOnly 쿠키, 최대 1시간 일반 앱 세션, 별도 최대 15분 개발자·화면 권한으로 이루어집니다. 기기 철회/만료와 origin/경로 권한을 서버가 검증합니다. 공개 raw VNC WebSocket·구형 비밀번호 세션 및 직접 카카오 로그인 API는 차단/폐기했습니다. Wine 삭제/초기화·제어 토큰 전용 관리·과거 별도 아카이브 경로는 일반 앱 권한으로 열지 않습니다.

[개발자 창 조작](docs/07-desktop-control.md) · [접근성 기준](docs/20-uia-only-actions.md) · [무전송 작성란 QA](docs/21-draft-qa.md)

## 4. 설치·배포 구성 (운영자)

| Function | Dockerfile | 역할 | 영구 데이터 |
| --- | --- | --- | --- |
| `api` | `Dockerfile` | 공개 API Gateway·권한/경로 검사·프록시 | 없음 |
| `kakao-desktop` | `Dockerfile.desktop` | Xvfb·Wine 11.8 staging·KakaoTalk·UIA·채팅·기기 등록·미디어 | `/data/wine` |
| `kakao-viewer` | `Dockerfile.viewer` | noVNC 화면 및 인증 릴레이 | `/data/settings` |
| Web | `npm run build` | 정적 `index.html`, 기기등록 스크립트 | 빌드 산출물 |

세 Function은 사설 Docker 네트워크 별칭(`fn-api`, `fn-kakao-desktop`, `fn-kakao-viewer`)을 사용하며 공개 Gateway만 외부 진입점으로 둡니다. 등록 화면의 내부 검증에는 동일한 런타임 관리 비밀값(`KAKAO_CONTROL_TOKEN`: 32~512자 인쇄 가능 공백 없는 ASCII)이 필요합니다. 코드, 브라우저, 로그에 값 자체를 넣지 않습니다. Viewer 내부 passfile은 서버에서만 관리합니다. 보안 경로 변경은 [운영 배포 절차](docs/06-runtime.md)의 순서를 지킵니다.

영구 Wine 데이터와 등록·즐겨찾기·전송 원장·미디어 저장소는 일반 업데이트 시 유지합니다. Wine 실행 파일/실제 프로세스/창/계정 로그인은 별도 증거로 확인합니다. 실행 파일 및 이미 준비된 Wine prefix가 있으면 재사용하며 자동 재설치나 자동 초기화를 하지 않습니다.

### 한국시간

컨테이너 기본 `/etc/localtime`은 Asia/Seoul이며 Wine의 IANA 환경변수 해석 문제를 피합니다. 호스트 시스템의 시간대를 변경하거나 웹에서 메시지 시각에 임의로 9시간을 더하지 않습니다. 이전 `fae161f` 운영 검수에서 Linux +0900, Wine Win32 +540분·Korea Standard Time·DST 없음 및 기존 동일 메시지의 표시 시각 +9시간 변경을 확인했습니다. 기존 CRT 부가 진단은 미확인 상태이며 최신 main에 별도의 진단 수정은 포함되지 않았습니다.

### 로컬 실행 (별도 개발/검수 환경)

접근 제한된 런타임 설정에서 필요한 내부 비밀을 준비한 뒤 저장소 루트에서 실행합니다. 실제 운영 계정이 없는 합성/검수 환경을 사용하세요.

```bash
docker compose up --build -d
docker compose ps
curl http://127.0.0.1:8000/healthz
docker compose logs -f kakao-desktop
```

로컬 Gateway는 루프백 8000에만 연결됩니다. 새 Caddy 없는 전용 로컬 모드는 격리 Compose 및 같은 머신의 실제 loopback 실행기로 등록 코드 입력을 생략하고 로컬 일반 채팅과 별도 화면 연결을 제공합니다. 기존 공개 웹/Qt의 기기 등록 및 HTTPS 인증은 그대로 유지합니다. 일반 Compose/정적 웹만 실행하는 것은 여전히 검수용입니다. 중지 시 `docker compose down`을 사용하고 데이터 볼륨 삭제 옵션은 사용하지 않습니다. **[Caddy 없는 localhost 실행·인증 제한 및 터미널 안내](docs/local-without-caddy.md)**

## 5. 소스/검수

```text
app/main.py          # Desktop HTTP API
app/gateway.py       # 공개 Gateway
app/viewer_agent.py  # Viewer
app/desktop/         # 프로세스와 창·좌표 소유권·UIA 네이티브 연결
app/handler/         # 등록·세션·최근·즐겨찾기·메시지·미디어·Windows 빌드
app/history/         # 화면 말풍선 읽기, 레거시 별도 아카이브
app/install/         # 설치·재설치
app/ocr/             # 운영에서 차단되는 OCR 레거시/독립 진단
app/runtime/ app/uia/ app/viewer/ app/selftest/
docker/              # 컨테이너 시작·진단 스크립트
native/              # Wine/Win32 UIA helper C/C++ 소스와 Wine 패치
index.html           # 일반 웹과 접이식 개발자/화면
desktop-app/         # C++ Qt 프로젝트
scripts/             # 기기 관리 및 패키징
tests/               # 합성 Python·JavaScript 등의 회귀
docs/                # 현재 안내와 내부/레거시 참고
docs/test-runs/      # 날짜·커밋별 보존 검수 기록
```

```bash
PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s tests -q
npm test
npm run build
```

운영 메시지 전송, 사진 첨부, 로그인, 방 선택/읽음 또는 삭제 작업은 합성 테스트와 다릅니다. 기존 실사용 검수에는 실제 최근 5개·즐겨찾기·본인방 10건 단일 발신 말풍선 확인 및 시간대 확인이 있습니다. 새 버전의 실제 전송은 별도 승인을 받아 검수하며 실패 원인을 기록하고 재전송/자동 우회하지 않습니다. 개별 기록은 변경하지 않습니다. [테스트 계획](docs/05-testing.md), [운영 단계별 체크리스트](docs/11-desktop-acceptance.md), [검수 기록 폴더](docs/test-runs/).

## 6. 문서 위치

| 분류 | 문서 |
| --- | --- |
| 제품·사용 | [개요](docs/01-overview.md), [일반 웹/Qt 사용](docs/desktop-app.md), [웹 화면 설계](docs/04-design.md) |
| 개발/API | [API](docs/02-api.md), [저장 데이터](docs/03-database.md), [현재 전송 구현](docs/18-unified-hybrid-send.md) |
| 운영/인증 | [배포·런타임](docs/06-runtime.md), [Caddy 없는 로컬 실행](docs/local-without-caddy.md), [기기등록 콘솔](docs/qt-desktop-device-registration.md), [개발자 창 제어](docs/07-desktop-control.md) |
| Windows | [Qt 빌드](docs/qt-desktop-build.md), [웹에서 Windows 빌드 및 다운로드](docs/windows-web-build.md) |
| 검수 | [테스트](docs/05-testing.md), [실사용 체크](docs/11-desktop-acceptance.md), [UIA 운영 경계](docs/20-uia-only-actions.md), [OCR 정책](docs/uia-only-ocr-policy.md), [작성란 무전송 QA](docs/21-draft-qa.md), [기존 검수 기록](docs/test-runs/) |
| 기존 개발 참고 (일반 사용자 경로가 아님) | [OCR](docs/10-chat-ocr.md), [내부 작성란](docs/12-internal-draft.md), [내부 self API](docs/13-internal-self-chat-api.md), [내부 named API](docs/14-named-chat-api.md), [등록 검색 경로](docs/15-closed-chat-search.md), [본인방 웹 검수](docs/16-web-self-room.md), [알림 저장](docs/17-notification-previews.md), [별도 메시지 아카이브](docs/19-message-history.md) |

이전 검수 기록에는 해당 당시의 UI와 경로가 남아 있습니다. 현재 사용 방법과 권한은 위 날짜 기준 문서 및 실제 코드를 따릅니다.
