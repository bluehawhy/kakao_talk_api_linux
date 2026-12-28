# 2026-12-28 글라스 Qt Windows x64 실제 CI 기본 및 지정 이름 검수 — 1d70f5f

## 실제 CI 결과

- 소스 commit: `1d70f5fb84e814902b294a2139a69f8df8e75449`, feature branch `feat/kakao-glass-windows`.
- [소스 및 브라우저/Qt 회귀 보고서](test_2026-12-28_1d70f5f.md).
- [GitHub Actions run 52233565475](https://github.com/bluehawhy/kakao_talk_api_linux/actions/runs/52233565475), Windows 2022 x64 / MSVC2022 / Qt 6.8.3.
- `windows (default)` 및 `windows (named-proof)` 두 job이 모두 SUCCESS. feature branch에서만 합성 지정 이름 matrix가 활성화되며 기존 main push 또는 임의 사용자 주문과 구분된다.

| 검수 단계 | 기본 job | 지정 한글 이름 job |
|---|---|---|
| build contract 검증 및 테스트 | PASS | PASS |
| 실제 native CMake configure / fresh MSVC build | PASS | PASS |
| 실제 Windows CTest | PASS | PASS |
| named EXE 및 Qt 런타임 windeployqt | PASS | PASS |
| ZIP 및 manifest artifact 업로드 | PASS | PASS |
| 승인된 connector로 실제 artifact 재다운로드 | PASS | PASS |
| 새 서버 패키지 검증 로직 `verify_package`로 실제 ZIP 검사 | PASS | PASS |

## 검증된 ZIP

### 기본 Windows 설치 패키지

- [Artifact 18023779774 — KakaoDesktop-win-x64](https://github.com/bluehawhy/kakao_talk_api_linux/actions/runs/52233565475/artifacts/18023779774)
- CI outer ZIP: `KakaoDesktop-win-x64.zip` + `manifest.json`
- 내부 ZIP: 21,152,890 bytes, 20 entries
- SHA256: `cd5441cafbd614b083bc0ff44de4ca8e0843d67adcd4b29238a03411101a3937`
- 핵심 파일: `KakaoDesktop/KakaoDesktop.exe` 204,288 bytes 및 Qt6Core/Gui/Widgets/Network DLL, platforms/qwindows.dll, tls/qschannelbackend.dll, 빌드 가이드 포함.

### 지정 한글 파일 이름 합성 검수 패키지

- [Artifact 18025496839 — KakaoDesktop-named-ci-proof](https://github.com/bluehawhy/kakao_talk_api_linux/actions/runs/52233565475/artifacts/18025496839)
- 합성 basename: `Glass 채팅 QA`; 요청 UUID4 `916390c8-d4c8-4936-b8fc-aad6d2768890`.
- CI outer ZIP: `Glass 채팅 QA-win-x64.zip` + `manifest.json`
- 내부 ZIP: 21,153,015 bytes, 20 entries
- SHA256: `58a722278cafc94b0cc9b53a869420cb12eaa6942677c5630244345c66e7b632`
- 실제 native EXE: `Glass 채팅 QA/Glass 채팅 QA.exe` 204,288 bytes. 실행파일의 이름을 단순 사후 변경한 것이 아니라 신규 MSVC CMake target output 이름으로 실제 빌드했다.

두 artifact는 실제 재다운로드한 outer ZIP을 대상으로 manifest의 소스 commit / basename / 요청 UUID / EXE·ZIP 이름 / SHA256 및 ZIP CRC, 압축·경로·파일 종류, x64 PE, 필수 Qt DLL 및 TLS plugin 검사를 통과했다. 사용자는 안쪽 배포 ZIP 한 번만 풀고 그 폴더의 EXE를 실행할 수 있다. Qt DLL과 플랫폼 플러그인은 함께 유지한다. 코드 서명·설치 관리자·물리 사용자 Windows PC의 실제 설치 검수는 이번 범위가 아니다.

## 기본 다운로드 등록의 실제 검수 및 운영 적용 구분

새 코드의 실제 `BootstrapStore.install` → `info` → `download`를 위 최종 기본 artifact로 격리 임시 저장소에서 직접 실행·검증했다. 운영 저장소에 파일을 설치한 것은 아니다.

승인된 운영 배포 이후, 관리자만 신뢰된 안쪽 ZIP을 Desktop 컨테이너 경로로 전달하고 다음 실행:
```bash
docker compose exec -T kakao-desktop mkdir -p /data/wine/approved
docker compose cp ./KakaoDesktop-win-x64.zip kakao-desktop:/data/wine/approved/KakaoDesktop-win-x64.zip
docker compose exec -T kakao-desktop python -m app.handler.windows_bootstrap install \
  --archive /data/wine/approved/KakaoDesktop-win-x64.zip \
  --sha256 cd5441cafbd614b083bc0ff44de4ca8e0843d67adcd4b29238a03411101a3937 \
  --commit 1d70f5fb84e814902b294a2139a69f8df8e75449
docker compose exec -T kakao-desktop python -m app.handler.windows_bootstrap status
```

공개 기본 다운로드는 이 설치 이후 활성화되며 사용자 지정 빌드는 별도로 등록기기·앱 세션·서버 터미널 빌드 권한·Desktop 런타임 GitHub Actions 서버 인증 설정이 모두 필요하다. [운영 및 API 상세](../windows-web-build.md).

본 검수에서는 사용자 물리 Windows 기기·새 운영 웹/API 배포·실제 계정 로그인 및 메시지 발송·실제 운영 GitHub token dispatch/등록·기본 artifact 운영 설치를 실행하지 않았다. 기본 및 이름 지정 합성 CI 빌드 성공은 운영 런타임 주문 API 연결 성공을 대신하지 않는다.
