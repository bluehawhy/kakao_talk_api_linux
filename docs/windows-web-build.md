# 일반 웹의 Windows 앱 받기 및 사용자 지정 파일 이름 빌드

일반 카카오톡 화면 내 작은 **Windows 앱 받기·빌드** 접이식 컨트롤입니다. 화면 연결과 개발자 도구는 기본 닫힌 별도 두 구획이며, 일반 사용자용 카카오 계정 아이디/비밀번호 폼은 없습니다.

## 현재 공개 기본 ZIP vs 최신 소스 (2026-12-29 KST)

| 항목 | 확인 결과 |
|---|---|
| 최신 main 소스 | `7a38dd93edfe0bee4b65a388d73037e4de9ac5a8` |
| 공개 기본 ZIP 상태 | `available=true`, `KakaoDesktop-win-x64.zip` |
| ZIP 소스 커밋 | `1d70f5fb84e814902b294a2139a69f8df8e75449` (최신 소스와 다름) |
| ZIP 크기 | 21,152,890 bytes |
| SHA256 | `cd5441cafbd614b083bc0ff44de4ca8e0843d67adcd4b29238a03411101a3937` |

공개 [기본 ZIP 상태 API](https://api.bluewaikiki.top/kakao_talk/v1/desktop-app/windows-download/default/status)를 실제 조회한 결과이며, [1d70f5f 실제 Windows CI·재검증 보고서](test-runs/test_2026-12-28_1d70f5f_windows.md)와 일치합니다. 이전 [3cee2b6 Windows CI 보고서](test-runs/test_2026-12-28_3cee2b6_windows.md)의 ZIP은 별개의 파일입니다. 이번 문서 갱신은 배포 상태 메타데이터만 조회했고 ZIP 본문을 다시 다운로드/해시하거나 실행하지 않았습니다. 최신 소스와 운영 API/웹을 갱신해도 이 기본 ZIP은 관리자 터미널에서 새 검증 ZIP으로 교체하기 전까지 그대로 유지됩니다.

현재 기본 ZIP과 최신 소스의 기능이 동일하지 않습니다. 기본 ZIP에도 직접 계정 로그인 제거가 포함되어 있으나, 이후 공유 즐겨찾기·멀티라인·최신 상태 판정 등 변경은 [현재 소스 문서](qt-desktop-build.md)를 참고하고 새 Windows 패키지 설치 및 실제 Windows 기기 접속은 별도 검수하세요.

## 다운로드 두 가지

1. 기본 ZIP: 서버 운영자가 **검증된 기본 Windows x64 배포 ZIP**을 터미널에서 별도 설치한 경우에만 미등록 브라우저도 받습니다. 공개 GET은 지정된 로컬 파일만 읽습니다. 웹 로그인 전 설치 가능한 bootstrap이며 익명 CI 빌드·임의 파일 조회·GitHub API 호출은 제공하지 않습니다.
2. 내 파일 이름으로 빌드: 등록 기기 → 앱 서버 연결 → 서버 관리자가 부여한 기기별 Windows 빌드 권한 → basename 입력 → 실제 Windows CI 신규 빌드 → 진행/결과 조회 → 검증된 ZIP 다운로드. 서버 토큰/권한 설정이 없으면 빌드 버튼은 사용할 수 없습니다. 이번 문서 갱신에는 승인 앱 세션이 필요한 `/windows-build/availability`나 실제 사용자 지정 build dispatch를 수행하지 않았으므로 현재 운영 토큰/기기별 grant 활성 여부는 미확인입니다. 공개 ZIP 제공 여부만으로 사용자 지정 빌드 가능 여부를 판단하지 않습니다. 직접 GitHub artifact 링크나 기존 EXE 이름 변경만으로 빌드 성공이라고 표시하지 않습니다.

이름은 확장자를 제외하고 입력합니다(예: `Glass 채팅 QA`). NFC 한글 음절/영문/숫자로 시작하며 공백(내부만), 밑줄, 하이픈을 포함해 최대 40자. 점, 경로, 제어 문자, Windows 예약 장치명, 뒤 공백은 허용하지 않습니다. 사용자 이름은 공개 저장소의 CI 입력과 결과 파일에 들어가므로 개인정보나 비밀번호를 넣지 않습니다.

실제로 MSVC가 생성하는 파일은 `<basename>.exe`, 배포 ZIP은 `<basename>-win-x64.zip`입니다. ZIP 내부 폴더에 같은 이름의 EXE와 Qt 런타임 DLL·플러그인·가이드가 들어갑니다. 압축만 풀고 실행하며 DLL을 분리하지 않습니다. 바이너리는 사용자 계정·서버 토큰·등록 코드가 포함되지 않은 공개 소스에서 빌드합니다. 배포 코드 서명은 별도입니다.

## 서버 운영자 설정

### A. 실제 CI 작업 권한 설정(선택)

고정 공개 저장소 `bluehawhy/kakao_talk_api_linux`의 `main` 브랜치 `desktop-app-windows.yml`만 dispatch합니다. 기존 BlueWaikiki 서버의 Linux 빌드 워커는 Windows MSVC 실행 환경이 아니므로 Windows GitHub Actions runner를 사용합니다.

1. 해당 저장소로 제한된 GitHub fine-grained token 또는 적절한 설치 토큰에 **Actions read/write, Contents read, Metadata read** 최소 권한을 줍니다. 클라이언트에 전달하거나 공개 Git에 저장하지 않습니다.
2. Kakao Desktop Function의 서버 런타임 시크릿 `KAKAO_WINDOWS_BUILD_GITHUB_TOKEN`에 설정합니다. 일반 웹 JS, Qt, Docker 빌드 인자에는 넣지 않습니다. 토큰 미설정/폐기 또는 권한 부족 시 요청을 차단하거나 실패를 표시합니다.
3. 서버 운영자만 아래 명령으로 이미 등록된 기기에 한시적 빌드 권한을 부여·해제합니다. 별도의 등록 기기 권한과 앱 연결이 모두 필요합니다. 일반 웹 HTTP에서 관리자 권한을 발급하지 않습니다.

```bash
docker compose exec kakao-desktop python -m app.handler.app_device_auth
docker compose exec -T kakao-desktop python -m app.handler.windows_build_store list
docker compose exec -T kakao-desktop python -m app.handler.windows_build_store grant --device-id "<device_id>" --hours 24
docker compose exec -T kakao-desktop python -m app.handler.windows_build_store revoke --device-id "<device_id>"
```

개별 배포 Function은 동일하게 `docker exec -it <실제-kakao-desktop-컨테이너> python -m app.handler.windows_build_store ...` 형식을 사용합니다. 권한은 기본 24시간(기기 만료 시점 이하)이며 명시적으로 철회할 수 있습니다. 기존 관리자 SSH/OTP에 의해 보호된 서버 쉘에서만 실행합니다.

### B. 미등록 사용자 기본 ZIP 등록(선택)

1. 검수 완료된 실제 Windows default artifact의 안쪽 ZIP과 manifest의 SHA256·소스 커밋을 확인합니다. 운영자가 서버의 비공개 임시 경로로 ZIP을 전달합니다(서버 API는 외부 URL이나 경로를 받지 않음).
2. 동일 데이터 볼륨의 일반 서비스 사용자 권한으로 아래 명령 실행. 정확한 checksum 및 Windows x64 PE 구조, Qt 필수 DLL/Windows platform/TLS 플러그인, CRC/경로/압축 한도와 파일 종류를 검증한 후 원자적으로 활성화합니다.

```bash
docker compose exec -T kakao-desktop python -m app.handler.windows_bootstrap install \
  --archive "/data/wine/approved/KakaoDesktop-win-x64.zip" \
  --sha256 "<검증된 64자리 sha256>" --commit "<검증된 40자리 소스 commit>"
docker compose exec -T kakao-desktop python -m app.handler.windows_bootstrap status
```

기본 위치 `/data/wine/kakao-app-bootstrap`(디렉터리 0700, ZIP/manifest 0600). 동일 소유자 검증 및 현재 파일 무결성 검사. 공개 기본 다운로드는 로컬 파일만 제공하고 1분당 16회 제한을 적용합니다. 운영자가 신뢰할 수 없는 EXE나 다른 프로젝트 artifact를 등록하지 않습니다.

## 좁은 HTTP 계약

공개 prefix `/v1/desktop-app` 아래에만 추가합니다. 다른 앱/VNC 및 개발자 API에는 빌드 권한을 전달하지 않습니다.

| 요청 | 접근 | 반환/동작 |
|---|---|---|
| GET /windows-download/default/status | 미등록 포함 공개 | 관리자가 등록한 기본 파일 유무, SHA256, 크기, 소스 커밋 |
| GET /windows-download/default | 미등록 포함 공개 | 고정 기본 ZIP, 없으면 404 |
| GET /windows-build/availability | 앱 기기·세션 | configured/allowed boolean, 고정 오류 코드 |
| POST /windows-build | 앱 기기·세션 + 빌드 grant | `{request_id:UUID4,basename}` 단일 CI 요청 |
| GET /windows-build/{request_id} | 같은 기기+세션+grant | 영속 상태, 확증된 run/artifact ID. 조회는 재실행하지 않음 |
| GET /windows-build/{request_id}/download | 같은 기기+세션+grant 및 성공 job | 이름/커밋/manifest/checksum/ZIP/PE 검증 후 실제 ZIP 스트리밍 |

- 각 요청은 클라이언트가 생성한 UUID4와 이름을 원래 소유 기기에 바인딩. 동일 ID 재호출은 기존 상태만 반환하고 이름 혼용을 거부합니다. 네트워크 실패/서버 재시작/불명확한 dispatch에서 같은 ID로 재발송하지 않습니다.
- dispatch 전 SQLite 원자적 예약, GitHub POST 전 불명확 상태를 영속 기록, 등록/권한을 재검증합니다. 서버 전체 작업 예약 1건, 기기별 rolling 24시간 4건·전체 8건 제한, 45분 뒤 미확인 terminal timeout(원격 CI를 취소했다고 주장하지 않음). 실패·불명확 요청 ID를 재사용하지 않습니다.
- fixed repo/ref/workflow 및 dispatch 전 main commit SHA를 저장합니다. Run 이름 `KakaoDesktop build <UUID4>`, 정확한 workflow_dispatch event, 최초 실행 attempt, repository/branch/head SHA, unique run ID 확인. GitHub run 성공 전 결과를 내주지 않습니다. 일치하지 않는 다른 CI 결과를 선택하지 않습니다.
- artifact 이름 `KakaoDesktop-<UUID4>`, run ID/commit/branch 일치. outer ZIP은 지정 이름 ZIP과 manifest 두 파일만. manifest에는 이름, UUID4, commit, ZIP SHA256, EXE/ZIP 이름만 저장. 압축 및 압축 해제 크기 제한, 경로/중복/심볼릭 링크/예약된 이름/허용 파일 확장자/암호 ZIP 차단, CRC, 단일 이름 EXE, Windows x64 PE 헤더, 필수 Qt DLL/Windows platform/TLS 플러그인 확인. GitHub signed storage HTTPS 리다이렉트에 서버 토큰을 전달하지 않습니다.
- 공개 CI runner의 실제 Windows 빌드에 대해서는 성공이 확인된 경우만 표시하며, 다운로드 요청에서 실제 검증된 inner ZIP을 돌려줍니다. 사용자의 새 앱 등록/로그인은 별도 운영 검수입니다.

## 검수와 배포

`feat/kakao-glass-windows`의 push CI에는 기본 Windows 빌드와 **고정 합성 한글/공백 파일명** Windows 검수 matrix가 별도 있습니다. 후자는 기능 브랜치 push에서만 수행되며 운영 사용자의 실제 API workflow_dispatch 요청과 구분합니다. 빌드 대상 경로 변경이 있는 일반 main push/PR은 기본 artifact만, 운영 workflow_dispatch는 승인된 본인 basename/UUID4 한 건만 빌드합니다.

서버 토큰을 제공하지 않는 소스 검수에서는 외부 GitHub dispatch를 모의하며 실제 server-token runtime 연결은 관리자 설정 및 신규 API/웹 배포 후 별도 검수합니다. 기본 ZIP 설치는 웹 빌드 자체가 자동으로 수행하지 않습니다. 실제 사용자 물리 Windows 실행 및 운영 카카오 계정 로그인/발송은 해당 승인 후 따로 확인합니다.
