# Caddy 없이 localhost에서 실행하기

기준: 2026-12-29 KST, main `7a38dd93edfe0bee4b65a388d73037e4de9ac5a8`.

**Caddy는 이 저장소의 필수 구성 요소가 아닙니다.** Docker Compose는 Caddy 없이 Desktop, Gateway API, Viewer 세 서비스를 띄우고, 정적 웹은 Python HTTP 서버 등으로 제공할 수 있습니다. 다만 현재 소스는 일반 브라우저 기기 등록·채팅, 개발자 도구 및 화면 연결의 인증을 운영 HTTPS origin에 고정합니다. 따라서 현 구현에서 localhost는 **로컬 서버 및 웹 UI 개발/검수 경로**이지, 등록 웹의 전체 실사용 인증을 대체하는 설계가 아닙니다. Caddy를 설치하지 않는 것과 웹 인증을 없애는 것은 별개입니다.

| 목표 | 현재 지원 |
| --- | --- |
| Caddy 없이 같은 컴퓨터에서 Compose 실행 및 서비스 상태/로그 확인 | 가능: 루프백 API 8000 |
| 로컬 웹 정적 UI 확인, 합성 테스트 | 가능: 루프백 웹 8080 |
| 서버 관리자 로컬 터미널 기기 관리 | 가능: 동일 Compose Desktop에서 기존 인증된 관리 방식 |
| localhost HTTP의 실제 등록 웹/개발자/화면 연결 | 미지원: 운영 origin 및 앱 경로 검증에서 차단 |
| localhost HTTPS만 추가한 실제 등록 웹 | 여전히 미지원: HTTPS 여부 외 허용 origin/API 주소도 다름 |
| Qt 일반 API | 유효한 신뢰 HTTPS API 필요. 현재 Compose의 HTTP 8000 주소는 Qt에서 허용하지 않음. 대체 HTTPS endpoint 및 실제 등록은 별도 구성/검수 필요 |

## 1. 로컬 Compose 준비 (별도 개발 환경)

Docker와 Compose 플러그인이 준비된 로컬 Linux 호스트의 저장소 루트에서 진행합니다. 실제 운영 데이터를 건드리지 않는 별도 환경을 사용하세요. `compose.yaml`은 영구 Wine 볼륨 이름을 고정하므로 **운영 서버의 활성 배포와 같은 Docker 호스트에서 개발용 Compose를 무심코 실행하면 안 됩니다.** 별도 호스트/검수 Docker 환경과 볼륨을 확인한 뒤 시작합니다.

1. 세 서비스에 동일한 `KAKAO_CONTROL_TOKEN`(32~512자의 공백 없는 인쇄 가능 ASCII)을 보호된 런타임 환경 변수로 설정합니다. 새 격리 테스트 환경에는 새로운 난수 비밀값을 만들되, 기존 사용 데이터/전송 원장이 있는 환경에서는 관리 비밀을 임의로 교체하지 않습니다. 실제 값을 화면, 채팅, Git 또는 로그에 넣지 않습니다. 일반 앱 등록 토큰이나 화면 세션과는 다른 값입니다.
2. 기존 운영 환경변수를 그대로 복사하지 않습니다. 일반 로컬 Compose의 Gateway 주소는 프로젝트 접두어 없는 `http://127.0.0.1:8000`입니다. `PUBLIC_API_URL` 환경변수에 프로젝트 path를 별도로 구성하는 경우 Gateway와 Desktop의 prefix 처리 및 실제 클라이언트 주소가 일치해야 합니다. 아래 예시는 prefix가 없는 기본 Compose입니다.
3. 세 Function을 빌드·실행하고 읽기 진단으로 상태를 확인합니다.

```bash
docker compose up --build -d
docker compose ps
curl -fsS http://127.0.0.1:8000/healthz
docker compose logs -f kakao-desktop
```

| 서비스 | 실제 접근 |
| --- | --- |
| Gateway API | 호스트 `127.0.0.1:8000` → 컨테이너 8000 (HTTP) |
| Desktop API | 사설 Docker 네트워크 `fn-kakao-desktop:8100`, 외부 공개 안 함 |
| Viewer API | 사설 Docker 네트워크 `fn-kakao-viewer:6080`, 외부 공개 안 함 |
| Xvfb/X11 화면 및 RFB | 프로젝트 내부 및 Viewer loopback. 원본 포트를 호스트에 공개하지 않음 |

처음 실행 시 Wine 초기화·설치 또는 사용자 확인이 필요한 설치 마법사가 있을 수 있습니다. `/healthz` 응답은 서비스의 상태이지 로그인·전송 성공 증명이 아닙니다. 한국시간, 설치 실패 처리, 영구 볼륨과 보안 설정은 [런타임 안내](06-runtime.md)를 따릅니다. 중지 시 `docker compose down`을 사용하고 `-v`를 사용하지 않습니다.

## 2. 로컬 정적 웹 접속

저장소 루트의 다른 터미널에서 빌드하고 **dist 폴더만** loopback으로 제공합니다. 저장소 전체나 영구 데이터 디렉터리를 정적 서버의 루트로 열지 않습니다.

```bash
npm run build
python3 -m http.server 8080 --bind 127.0.0.1 --directory dist
```

같은 컴퓨터의 브라우저에서:

- [http://127.0.0.1:8080/?api=http%3A%2F%2F127.0.0.1%3A8000](http://127.0.0.1:8080/?api=http%3A%2F%2F127.0.0.1%3A8000)

`index.html`의 `apiBase` 선택기는 loopback에서만 `?api=`를 읽고, HTTP/HTTPS loopback API 주소(사용자정보·쿼리·프래그먼트 없음)만 허용합니다. **api 인자를 빼면 운영 API 주소가 기본값**이므로 로컬 검수 시 반드시 명시합니다. 이 옵션은 주소 선택기이지 인증 우회 옵션이 아닙니다. 로컬 웹은 등록 폼과 UI 구조를 확인하는 데 사용하고 실제 운영 계정/코드를 입력하지 않습니다.

`localhost`와 `127.0.0.1`은 서로 다른 호스트/origin이며, localhost가 IPv6 `::1`로 해석될 수 있습니다. 위 Compose와 정적 HTTP 서버는 IPv4 127.0.0.1에 바인딩하므로 한 가지 주소를 일관되게 사용합니다. API/웹이 서버 컴퓨터에 있다면 휴대폰이나 다른 컴퓨터의 localhost는 그 장치 자체를 뜻합니다. 이 예시는 외부 IP나 전체 LAN에 서비스를 공개하지 않습니다.

## 3. 인증과 화면 연결의 현재 제한

- Gateway CORS는 `http://localhost:8080`, `http://127.0.0.1:8080`를 허용하지만 출처/기기 등록 검증을 대신하지 않습니다. Desktop은 등록 브라우저에 정확히 `https://app.bluewaikiki.top` origin을 요구합니다. 프론트의 `authHeaders`, `privilegedHeaders`, `safeBuildOrigin`도 운영 웹 및 `https://api.bluewaikiki.top/kakao_talk` API를 정확하게 검증합니다. 따라서 localhost 등록·채팅/개발자/Windows 웹 빌드 버튼이 인증 동작을 막는 것은 현재 의도된 경계입니다.
- 브라우저 기기/화면 쿠키는 각각 Secure, HttpOnly, SameSite=Strict, API 호스트 전용 __Host- 쿠키이며 등록 웹/단기 권한과 결합합니다. 브라우저마다 loopback Secure 쿠키 처리 예외가 있을 수 있지만, 현재 앱의 고정 origin/API 검사를 만족하는 것은 아닙니다. localhost와 127.0.0.1의 쿠키나 http/https origin을 서로 대체할 수 없습니다.
- 보호된 화면의 HTML은 `/viewer/managed.html`, WebSocket은 `/viewer/registered-websockify`를 Gateway를 통해 이용합니다. 서버는 화면의 origin `https://api.bluewaikiki.top`, 실제 등록 쿠키와 별도 화면 쿠키, 단기 권한, 사설 서비스 인증을 확인합니다. localhost는 이 origin에 맞지 않습니다. 애초에 폐기된 raw WebSocket/VNC 포트를 직접 연결하거나 비밀번호·쿠키·인증 헤더를 복제하지 않습니다.
- 실제 카카오톡 계정 자격증명은 웹 API가 아니라 승인된 실제 GUI에서 사용자가 직접 입력합니다. 로컬 웹 미리보기에서 로그인을 우회하거나 관리 토큰을 일반 앱 토큰으로 사용하지 않습니다.
- Qt의 `secureBase()`는 HTTPS만 허용하며 신뢰할 수 있는 TLS 검증 및 명시 API 경로를 사용합니다. 현재 `http://127.0.0.1:8000` 직접 등록/접속은 지원하지 않습니다. 자체 신뢰 TLS endpoint 뒤에 Gateway API를 연결한 일반 native 경로는 구성 가능성이 있지만 현 Compose에는 TLS termination이 없고 이 문서 검수에서 그 실제 연결을 시험하지 않았습니다. Qt의 화면 로그인 안내도 운영 웹을 가리킵니다.

확인 가능한 미등록 GET 진단:

```bash
# 실제 등록 없이 HTTP API 인증 경계 확인 (기대 HTTP 401)
curl -i http://127.0.0.1:8000/v1/desktop-app/device/check

# 현재 localhost browser origin은 신뢰 origin이 아님 (기대 HTTP 403)
curl -i -H 'Origin: http://127.0.0.1:8080' -H 'X-Kakao-App-Browser: 1' \
  http://127.0.0.1:8000/v1/desktop-app/device/check
```

이 예시는 실제 등록/채팅/초안/발송이 아니라 실패 경계를 확인합니다. 소스 전체 관리 경계를 통과한 로컬 실사용 인증을 검증한 것으로 보고하지 않습니다.

## 4. 로컬 서버 터미널의 Python 기기 관리

동일 로컬 프로젝트의 권한 있는 서버 터미널에서:

```bash
docker compose exec kakao-desktop python -m app.handler.app_device_auth
# 또는 저장소의 기존 동적 스크립트 명시 Compose 모드
bash scripts/kakao-device-manager.sh --compose
```

1 등록 코드 발급 / 2 기기 목록 / 3 삭제 및 명시 확인 / 4 종료입니다. 표준 로컬 환경에서는 관리 CLI 확인만 하고, 실제 사용할 등록 웹/HTTPS native 경로가 준비되기 전에는 불필요한 코드를 발급하지 않습니다. 실제 기기 권한 삭제도 승인된 대상만 합니다. 브라우저 등록 해제와 서버 장치 삭제의 차이와 스크립트 검사 조건은 [등록 안내](qt-desktop-device-registration.md)를 참고하세요.

## 5. 실제 localhost 전체 서비스가 필요할 때

Caddy 이외의 신뢰 가능한 HTTPS 구성도 원칙적으로 가능합니다. 다만 **localhost에 TLS만 더하는 것으로 현재 등록 웹이 동작하지 않습니다.** 전체 로컬 설치를 실사용할 때는 개발 작업으로 웹 origin/API base·Gateway/desktop allowlist·등록 쿠키·개발자 단기 인증·Viewer frame-ancestors·WebSocket 정확 origin 검증을 일관된 명시 서버 설정으로 분리하고, 테스트된 신뢰 TLS를 구성해야 합니다. 등록/철회, 실제 카카오 화면, 입력·전송 가드는 그대로 유지해야 합니다. 호스트 이름을 흉내 내거나 검증/HTTPS/인증을 제거하는 방식은 권장하지 않습니다. 현재 main에는 이 로컬 origin 인증 설정화가 구현되어 있지 않습니다.

[현재 운영 방식](06-runtime.md) · [API 인증](02-api.md) · [Qt 빌드](qt-desktop-build.md) · [일반 검수](05-testing.md)
