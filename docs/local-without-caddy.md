# Caddy 없이 localhost 전용 채팅 앱 실행하기

**운영 웹의 기기 등록은 그대로 유지합니다.** 같은 Linux 컴퓨터에서 사용하는 명시적 로컬 모드만 별도의 등록 코드 입력을 생략합니다. Caddy, 공개 역방향 프록시, 운영 서버의 등록 토큰이 필요하지 않습니다. 사용자 앞에서 코드를 발급/복사하는 대신 승인된 로컬 Docker 터미널이 1시간 유효한 실제 로컬 기기 자격을 서버 내부에서 준비하며, 기존 방·작성란·전송 원장 검증은 그대로 사용합니다.

이번 로컬 모드는 최신 구현의 일반 웹과 동일한 실제 FastAPI 경로의 최근 5개·공유 즐겨찾기·대화 읽기·텍스트 입력/전송·사진/보관함을 연결합니다. **새 격리 Docker 볼륨에서는 카카오톡 계정을 처음 직접 로그인해야 합니다.** 별도 로컬 권한의 화면 연결을 제공합니다. 운영 개발자 도구·사용자 지정 Windows 빌드 UI까지 그대로 재현하지는 않습니다. 실기 Docker 및 실제 카카오톡 작동은 별도 검수가 필요합니다.

## 1. 준비 및 실행

같은 기기의 Linux 호스트에 Docker Compose v2, Python 3.12, 브라우저가 필요합니다. 다른 서버나 휴대전화에서 접속하는 방식이 아닙니다. Docker 접근 권한은 운영자 승인 범위에서만 사용합니다.

GitHub에서 새로 클론하거나 이미 내려받은 호환 저장소의 루트로 이동한 다음, 새 로컬 전용 환경을 처음 준비합니다.

```bash
git clone https://github.com/bluehawhy/kakao_talk_api_linux.git
cd kakao_talk_api_linux
python3 -m venv .venv-local
source .venv-local/bin/activate
python -m pip install -r requirements.txt
python -m app.local_mode.launcher run --start
```

실행기가 독립 `compose.local.yaml`의 `kakao-local` 프로젝트를 준비한 뒤 실제 OS의 **127.0.0.1:8080**에 바인딩합니다. 로컬 관리 비밀은 처음 한 번 새로 생성하여 소유자 전용 `~/.local/state/kakao-talk-local/secrets.json`(0600), 상위 전용 디렉터리(0700)에 보관합니다. 운영 환경변수·기존 운영 볼륨의 인증값을 복사하지 않습니다. 비밀값 자체는 출력하지 않습니다.

실행기는 현재 Docker context가 로컬 Unix socket인지와 프로젝트/service 라벨, 실제 컨테이너 ID, 연결된 bridge network의 driver/scope/멤버, 로컬 driver 볼륨의 backing 옵션(임의 bind/NFS 금지), 포트 바인딩과 실제 실행 포트가 정확히 로컬 구성인지를 검사합니다. 하나라도 모호하거나 일치하지 않으면 새 grant를 발급하지 않습니다. `DOCKER_HOST` 또는 별도 `DOCKER_CONTEXT`로 원격 Docker를 지정한 실행은 지원하지 않습니다.

- 빌드 및 Wine 설치는 시간이 걸릴 수 있습니다. 서비스가 이미 실행되고 있으면 이후에는 `python -m app.local_mode.launcher run`으로 접속합니다.
- 브라우저가 자동으로 열리며 한 번만 사용하는 로컬 연결 capability는 URL fragment로 전달한 뒤 즉시 지웁니다. 따로 기기 등록 코드를 입력하지 않습니다. 실행기 자체가 준비한 실제 서버 자격은 브라우저에 반환하지 않습니다.
- 자동으로 브라우저를 열 수 없는 같은 머신의 로컬 터미널에서는 `python -m app.local_mode.launcher run --print-link`를 사용하여 2분 이내 한 번만 유효한 로컬 링크를 직접 열 수 있습니다. 해당 링크를 채팅, 다른 컴퓨터 또는 로그에 공유하지 않습니다.
- 유효한 로컬 연결이 있는 같은 브라우저에서 페이지 새로고침 시 기존 로컬 쿠키와 자동 새 앱 세션을 사용합니다. 실행기 종료 또는 1시간 만료 후에는 실행기를 다시 시작합니다. 짧은 기기 token은 회전하고 이전 앱 세션은 무효화되지만, 로컬 DB의 같은 불투명 기기 ID와 동일한 전송 UUID namespace를 유지합니다. 미확인 요청을 삭제/자동 재전송하지 않습니다.

**종료:** 실행기 터미널에서 Ctrl+C로 종료하세요. 실제 로컬 grant 철회를 시도하며 즉시 철회를 확인하지 못해도 TTL 만료를 넘기지 않습니다. 격리된 서버까지 정지하려면 실행기 종료 후 `python -m app.local_mode.launcher stop`을 실행합니다. Wine/카카오톡 및 로컬 즐겨찾기·전송 원장·미디어 볼륨은 보존하며 삭제 옵션을 사용하지 않습니다.

## 2. 별도 로컬 네트워크와 데이터

| 구성 | 바인딩/역할 |
| --- | --- |
| 호스트 companion | 실제 OS 루프백 `127.0.0.1:8080`, 정적 로컬 웹과 제한 API/화면 중계 |
| 격리 Gateway | `127.0.0.1:18000` 호스트 루프백, 기존 등록 native API 연결 |
| 격리 Viewer | `127.0.0.1:18080` 호스트 루프백, 별도 로컬 화면 서비스. 실제 RFB는 Viewer 내부 5900에만 바인딩 |
| Desktop | 로컬 프로젝트 사설 network `fn-kakao-desktop:8100`; 실제 X11 6000 포함 외부 publish 안 함 |
| 별도 볼륨 | `kakao-local-wine`, `kakao-local-settings`, 별도 `kakao-local-network` |

**기존 compose.yaml과 병합하지 않습니다.** 기존 배포는 Wine 볼륨 이름이 고정되어 있어 단순히 프로젝트 이름만 바꿔 실행하면 운영 자료를 공유할 수 있습니다. 전용 로컬 구성은 별도 이름/라벨/볼륨을 사용하며, 정상 운영 배포에서는 기존 gateway/main/viewer 및 index.html과 기기등록 정책을 그대로 사용합니다.

같은 컴퓨터의 브라우저는 `http://127.0.0.1:8080/`만 사용합니다. localhost는 127.0.0.1과 서로 다른 호스트/origin이며 IPv6로 해석될 수 있으므로 혼용하지 않습니다. 다른 PC·휴대폰의 localhost는 그 장치 자체이며 이 로컬 모드는 연결되지 않습니다.

## 3. 로컬 채팅 및 초기 로그인

- 화면 상단에서 **로컬 연결 완료**와 계정/창 상태를 확인합니다. 실제 UIA 로그인 성공은 독립적으로 확인하며, 최근 목록은 자동 갱신하지 않고 **목록 새로고침** 버튼에서만 정확한 격리 카카오톡 메인 창을 상단 활성화해 최대5개 제공합니다. 목록 조회 실패는 같은 연결의 이전 표시를 보존하고 오래된 방/즐겨찾기 행 조작을 잠급니다. 화면 연결 중 또는 미해결 초안/전송과 충돌하면 갱신하지 않습니다. 기존 방 선택과 UIA 증명·즐겨찾기 재확인·전송 가드를 그대로 사용합니다. 설치된 실행 파일이 있고 실제 중지 상태임이 확인될 때만 명시적으로 카카오톡 실행 버튼을 제공하며 자동 시작/종료/재실행은 하지 않습니다.
- 처음 설치했거나 계정 미확인이면 **로컬 화면 연결 → 화면 열기**를 누르고 실제 카카오톡 창에서 직접 로그인 및 모바일 인증을 합니다. 로컬 화면은 별도의 최대 15분 권한, 같은-origin WS 및 서버의 짧은 기기 자격 재확인으로 제한합니다. 일반 채팅은 화면 연결 중 서버와 UI에서 잠깁니다.
- 화면을 닫으면 기존 앱 세션 및 선택 티켓을 폐기하며 새로 자동 연결/검증합니다. 기존 서버 작성란이나 미확인 전송을 지우거나 재실행하지 않습니다.
- 일반 입력/전송, 사진 첨부/서버 보관함은 이전 구현과 같은 별도 검증 단계입니다. 실제 발송 성공은 새 발신 말풍선 증거가 필요합니다. 더 이상 지원하지 않는 운영 OCR/임의 좌표/재전송은 로컬이라고 허용하지 않습니다.
- 운영 전용 개발자 UIA 도구와 Windows CI 빌드 기능은 이 로컬 UI에서 숨깁니다. Qt는 기존 HTTPS 요구를 유지하므로 로컬 HTTP companion 주소를 Qt 서버 주소로 사용하지 않습니다. 설치/재설치/실행 상태 확인이나 광범위한 개발자 제어가 필요하면 승인된 로컬 터미널 및 실제 격리된 화면에서 직접 확인합니다.

## 4. 인증·네트워크 안전 경계

- 사용자 OS의 실제 IPv4 loopback listener에서 accepted peer가 127.0.0.1인지 확인합니다. 정확 Host/IP·포트·HTTP/WS scheme·Origin과 요청 경계를 적용하고, 프록시 전달 헤더/임의 origin/DNS rebinding/다른 호스트/OPTIONS를 허용하지 않습니다. 공개 URL·공개 라우터·Caddy 뒤에 이 companion을 연결하지 않습니다. 신뢰하지 않는 로컬 프로세스까지 격리하는 시스템은 아닙니다. HTTP host 쿠키는 포트별로 분리되지 않으므로 실행기 사용 중 신뢰할 수 없는 다른 localhost 웹 서비스를 열지 않습니다. 접근 권한이 없는 다른 사용자의 Docker 권한이나 프록시 권한을 허용하지 마세요.
- 별도 로컬 한 번 사용 capability(2분) 소비 후 HttpOnly, host-only, SameSite=Strict 로컬 쿠키를 발급합니다. 그 외 요청은 정확한 로컬 사용자 정의 header 및 쿠키에 묶이고 앱 작업에는 단기 local Bearer도 필요합니다. 실제 device token과 backend Bearer는 companion 메모리에만 있으며 웹에 반환하지 않습니다. 일반 운영 __Host- Secure 쿠키와 구분됩니다. 로컬 과거 전송 ID는 기존 보호 정책대로 보존합니다.
- companion은 정확한 localhost Gateway·Viewer 주소와 경로/메서드/요청 크기만 전달하며 임의 목적지, redirect, 외부 origin, 관리 서비스 인증/forwarded header를 전달하지 않습니다. **운영 origin으로 위조하지 않습니다.** 서버 내부 로컬 CLI는 명시 격리 flag와 비밀, 실제 로컬 registry에서만 1시간 grant를 발급하며 새로운 HTTP 발급/bypass endpoint는 없습니다.
- 화면은 별도 로컬 Viewer 모듈에서 native 기기 자격을 독립 재검증하고 실제 VNC 인증은 Viewer 내부에서만 처리합니다. 브라우저에 실제 VNC passfile/비밀번호/서비스 token을 주지 않습니다. 다른 origin/만료/철회/동시 WS/권한 종료 시 중계가 닫힙니다. 기존 공개 Viewer의 raw /websockify 폐기 경계를 변경하지 않습니다.
- 로컬 mode가 off인 기존 운영 Function은 새로운 companion을 실행하거나 내부 grant CLI를 노출하지 않습니다. 기존 운영 기기 등록/계정 로그인/화면 권한을 제거하지 않았습니다.

## 5. 구형 기본 Compose의 단순 HTTP 개발/정적 화면 검사

전용 로컬 실행기를 사용하지 않고 기존 일반 Compose/정적 웹을 따로 개발 검수할 수도 있습니다. 기존 Compose의 **고정 볼륨 경계를 먼저 확인**하고 운영 환경과 섞지 않습니다. 정적 Web만 테스트하려면:

```bash
npm run build
python3 -m http.server 8080 --bind 127.0.0.1 --directory dist
```

기존 기본 Compose Gateway는 `127.0.0.1:8000`에 바인딩합니다. 정적 페이지 [http://127.0.0.1:8080/?api=http%3A%2F%2F127.0.0.1%3A8000](http://127.0.0.1:8080/?api=http%3A%2F%2F127.0.0.1%3A8000)는 API 주소 선택/화면 검수용입니다. 인자 없이 사용하면 운영 API가 기본값이며 이 구형 페이지의 등록 웹/개발자/화면 인증은 여전히 고정 운영 HTTPS에 제한됩니다. **로컬 등록 생략을 사용하는 경우 위 정적 서버와 기본 Compose 대신 1절의 단독 로컬 실행기만 실행하세요.**

일반 등록 서버를 관리할 때는 [GitHub 클론 경로 또는 실제 Docker Compose 파일 경로의 두 방식](qt-desktop-device-registration.md)을 이용합니다. 이 로컬 전용 실행기 자체는 짧은 grant를 자동 준비하므로 수동 등록 코드 발급이 필요하지 않습니다. 로컬 앱의 실제 일반 채팅/화면 검수는 사용자의 명시 동의 범위 안에서 진행합니다. 이번 코드 검수에는 로컬 Docker 실제 기동과 로그인, VNC 실환경 또는 실전송이 포함되지 않습니다.

[운영 방식](06-runtime.md) · [API 인증](02-api.md) · [Qt 빌드](qt-desktop-build.md) · [일반 검수](05-testing.md)
