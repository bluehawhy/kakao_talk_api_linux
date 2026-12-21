# Kakao Talk API Linux

Ubuntu 서버에서 카카오톡을 실행하고 클라이언트가 API로 로그인·연결 상태 확인, 채팅방 이동, 메시지 전송을 요청하고 결과를 받는 개인 프로젝트입니다.

> **현재 상태: 초기 실행 기반 구현 중.** Docker·Wine 실행 초안, 상태 API와 기본 화면 조작 내부 모듈을 추가했습니다. 로그인·채팅 목록·전송 자동화는 구현되지 않았으며 카카오톡 실기 검증도 진행하지 않았습니다. 카카오의 공식 제품이나 공식 API가 아닙니다.

## Function 구성

프로젝트 배포에서는 다음 세 Function을 같은 프로젝트의 사설 네트워크에 둡니다. API만 공개 진입점으로 사용합니다.

| Function | Dockerfile | 역할 | 영구 데이터 |
|---|---|---|---|
| `api` | `Dockerfile` | 공개 API 인증과 KakaoTalk·Viewer Function으로 요청 전달 | 없음 |
| `kakao-viewer` | `Dockerfile.viewer` | noVNC 웹 화면, VNC 연결과 비밀번호 설정 | `/data/settings` |
| `kakao-desktop` | `Dockerfile.desktop` | Xvfb, Wine, 카카오톡 설치·실행 및 GUI 조작 API | `/data/wine` |

Viewer가 `/data/settings`를, KakaoTalk Function이 `/data/wine`을 각각 소유합니다. API Function은 두 볼륨을 마운트하지 않으므로 API만 업데이트해도 VNC 비밀번호와 Wine/KakaoTalk 데이터는 유지됩니다. 화면 켜기·끄기는 설정을 저장한 뒤 Viewer Function만 재시작하며 KakaoTalk Function은 재시작하지 않습니다. Viewer 이미지를 업데이트해도 저장된 VNC 비밀번호는 그대로 남습니다. Wine 데이터는 KakaoTalk Function의 별도 영구 볼륨에 보관되어 API·Viewer 업데이트와 독립적입니다.

각 Function은 서로 호출할 수 있도록 프로젝트 내부 네트워크 별칭을 사용합니다. BlueWaiKiki Dashboard에서 Function 네트워크 별칭 지원이 적용된 뒤 다음 이름을 설정해야 합니다: `fn-api`, `fn-kakao-viewer`, `fn-kakao-desktop`.

## 설치 완료 판정

`kakao-desktop`은 Wine의 C: 드라이브에서 신버전 `bin/KakaoTalkUI.exe`를 먼저 찾고, 없으면 구버전 `KakaoTalk.exe`를 확인합니다. 설치 마법사 종료 코드나 창 제목만으로 성공을 판단하지 않습니다. 이전에 실행 파일을 찾지 못해 실패로 표시됐더라도, 영구 볼륨에 유효한 실행 파일이 남아 있으면 다음 시작 때 재설치 없이 사용합니다. Wine과 의존성이 준비돼 있으면 초기화 단계도 건너뜁니다. 시작 시 Wine 데이터는 자동 삭제하지 않으며, 초기화는 명시적으로 확인한 삭제 요청으로만 수행합니다. 설치 성공은 로그인 성공과 별개입니다.

회귀 테스트: `python -m unittest discover -s tests` (Linux, GNU find). 임시 디렉터리와 모의 Wine·창 조회를 사용하며 실제 설치나 로그인은 하지 않습니다.

## 목표

- 카카오톡, 가상 화면(Viewer), API를 각각 독립된 Docker Function으로 실행합니다. Wine/Xvfb는 카카오톡 Function, noVNC/VNC는 Viewer Function에서 실행합니다.
- 화면 보기의 기본 설정은 켜짐이며, 설정 변경 시 Viewer Function만 재시작합니다. 최초 KakaoTalk Function 실행은 자동 설치를 시작하며, 설치 데이터 삭제 뒤에는 `POST /v1/wine/install`을 호출해야 재설치가 진행됩니다.
- 서버에서 카카오톡 화면을 조작하고 별도 클라이언트 앱이 API를 호출해 결과를 받습니다.
- 아이디·비밀번호로 로그인하고 모바일 카카오톡에서 PC 인증을 확인합니다.
- 오늘부터 3일 전까지 4개 날짜에 마지막 대화가 있는 방을 종류 구분 없이 카카오톡 표시 순서대로 조회하고, 목록 선택 또는 정확한 이름으로 이동합니다.
- 같은 내용도 요청 순서대로 각각 전송하고 전송 전후 상태를 비교해 결과를 확인합니다.
- 로그인 상태는 가능한 한 유지하고, 해제되면 필요한 인증을 다시 진행합니다.
- 사용자가 직접 관리하는 채팅방 제외 목록, 메시지 수신 및 대화 조회는 나중에 검토합니다.

카카오톡의 Wine 호환성과 로그인·인증, 한글 입력, 화면 자동화 및 결과 확인은 실제 환경에서 검증해야 합니다. 모바일 인증을 포함한 실제 로그인·인증 흐름과 결과 판별 방법은 검증 전입니다.

## 문서

- [프로젝트 개요](docs/01-overview.md)
- [API](docs/02-api.md)
- [데이터베이스](docs/03-database.md)
- [상세 디자인](docs/04-design.md)
- [테스트 계획](docs/05-testing.md)
- [실행 기반과 가상 화면 열기·끄기](docs/06-runtime.md)
- [서버 내부 기본 화면 조작](docs/07-desktop-control.md)

## 로컬 실행 및 카카오톡 화면 보기

Docker Compose로 API, noVNC 화면 뷰어, Wine·카카오톡 데스크톱을 실행하고 같은 컴퓨터의 브라우저에서 가상 화면을 확인할 수 있습니다. 로컬 API 포트는 `127.0.0.1:8000`에만 연결되며, VNC 원본 포트는 외부에 공개하지 않습니다.

### 1. 컨테이너 실행

저장소 루트(`kakao_talk_api_linux`)에서 실행합니다.

```bash
docker compose up --build -d
docker compose ps
curl http://127.0.0.1:8000/healthz
```

처음 실행할 때는 Wine 준비와 카카오톡 설치가 진행될 수 있습니다. 진행 상황과 오류는 다음 명령으로 확인합니다.

```bash
docker compose logs -f kakao-desktop
```

### 2. 가상 화면 비밀번호 설정

별도의 가상 화면 비밀번호를 한 번 설정합니다. 이 비밀번호는 카카오 계정 비밀번호와 다릅니다.

```bash
docker compose exec kakao-viewer debug-desktop password
```

### 3. 로컬 웹 화면 열기

저장소 루트에서 정적 페이지 서버를 실행합니다.

```bash
python3 -m http.server 8080 --bind 127.0.0.1
```

같은 컴퓨터의 브라우저에서 아래 주소를 엽니다.

```text
http://127.0.0.1:8080/?api=http%3A%2F%2F127.0.0.1%3A8000
```

화면 페이지에서 앞서 설정한 가상 화면 비밀번호로 로그인하면 카카오톡 가상 화면이 표시됩니다. 이 페이지는 설치 상태 확인과 OCR 버튼 조작도 제공합니다. 별도 터미널에서 `Ctrl+C`를 누르면 정적 페이지 서버를 종료할 수 있습니다.

API 상태 확인 주소는 `http://127.0.0.1:8000/healthz`입니다. 종료할 때는 저장소 루트에서 다음을 실행합니다.

```bash
docker compose down
```

> 로컬 접속은 Compose가 실행 중인 같은 컴퓨터에서만 가능합니다. 다른 기기나 외부 네트워크에서 보려면 별도 네트워크·인증 설정이 필요합니다. 카카오톡 로그인은 화면에 표시되는 카카오톡에서 진행합니다.

## 진행 순서

1. Docker에서 카카오톡 실행과 로그인·인증 가능성을 확인합니다.
2. 서버의 화면 자동화로 특정 방 이동과 한글 메시지 입력·결과 확인을 검토합니다.
3. 인증된 클라이언트에 API를 제공하고 상태 및 오류 처리 방식을 정합니다.
4. 메시지 수신과 대화 조회는 이후에 별도로 검토합니다.

Docker 실행 초안과 제한은 [실행 기반 문서](docs/06-runtime.md)를 확인하세요. 실기 검증 전이므로 운영에 사용하지 마세요.

- [공통 채팅방 전송 (UIA + OCR)](docs/18-unified-hybrid-send.md)

### 로그인 입력칸 진단

화면 연결 후 **개발자 도구 → 로그인 입력칸 진단**에서 서버에 열린 카카오톡 창의 입력칸을 확인한다.
OCR이나 화면 캡처 없이 UIA가 소유권을 확인한 편집 요소의 좌표, 비밀번호 속성, 활성·포커스 상태만 표시한다.
UIA가 속성을 제공하지 않는 경우 `is_password: null`로 표시하고 입력칸 종류를 추정하지 않는다.
조회는 입력, 버튼 클릭, 로그인 요청을 실행하지 않으며 계정·비밀번호 원문이나 승인 토큰을 반환하지 않는다.
