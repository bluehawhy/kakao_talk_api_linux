# 2026-12-28 Qt Windows x64 실제 CI 빌드·패키징 검수 — 3cee2b6

## 소스 기준

- 커밋: `3cee2b6c22fbc4c7f93e45a51cad542449b7d611`, feature branch `feat/registered-kakao-web-qt`.
- 소스/API 전체 회귀: [test_2026-12-28_3cee2b6.md](test_2026-12-28_3cee2b6.md).
- [Windows CI 실제 run 52230656895](https://github.com/bluehawhy/kakao_talk_api_linux/actions/runs/52230656895), MSVC Windows x64 표준 runner, Qt 6.8.3.
- [GitHub Actions ZIP artifact 18024301248](https://github.com/bluehawhy/kakao_talk_api_linux/actions/runs/52230656895/artifacts/18024301248), 이름 KakaoDesktop-win-x64.

## 확인 결과

| 구간 | 실제 확인 | 판정 |
|---|---|---|
| Qt SDK 설치 | Qt Windows MSVC2022 x64 구성 | PASS |
| CMake/MSVC | Configure 및 Release C++ 빌드 | PASS |
| Windows CTest | GUI offscreen 모의 API 테스트, Windows DPAPI 보안 저장 조건부 검수 포함 | PASS |
| 패키징 | windeployqt 및 필수 Qt, Windows platform, TLS backend, 가이드 파일 확인 | PASS |
| CI 전체 | Windows job 및 artifact upload | SUCCESS |
| 실제 artifact 재다운로드 | 승인된 GitHub connector를 통한 해당 run ZIP 다운로드 | PASS |
| 압축 무결성 | 내부 ZIP CRC 오류 없음, 모든 엔트리가 KakaoDesktop 폴더 하위에만 존재 | PASS |
| 플랫폼 | EXE 및 확인한 필수 DLL의 MZ/PE 헤더와 x86-64 machine 값 검사 | PASS |

## 사용자 제공용 단일 압축 ZIP

CI artifact는 바깥 ZIP 안에 배포 ZIP을 포함한다. 사용자 제공용은 안쪽 배포 ZIP을 그대로 추출한 파일이며 추가 바이너리 수정이나 실행은 하지 않았다.

- 사용자 파일명: `KakaoDesktop-win-x64-3cee2b6.zip`
- 크기: 21,911,994 bytes, 20 archive entries
- SHA256: `71fdbabfea80fe2eb76ee6050b61b2f67a7a229293d50bcaa8ffab8a4cb87df3`

| 패키지 내 파일 | 크기(bytes) |
|---|---:|
| KakaoDesktop/KakaoDesktop.exe | 183,296 |
| KakaoDesktop/Qt6Core.dll | 6,159,496 |
| KakaoDesktop/Qt6Gui.dll | 9,285,768 |
| KakaoDesktop/Qt6Widgets.dll | 6,500,488 |
| KakaoDesktop/Qt6Network.dll | 1,755,784 |
| KakaoDesktop/platforms/qwindows.dll | 907,912 |
| KakaoDesktop/tls/qschannelbackend.dll | 254,600 |
| KakaoDesktop/qt-desktop-build.md | 4,367 |

실행 방법: ZIP을 풀고 KakaoDesktop 폴더 내 KakaoDesktop.exe를 실행한다. DLL과 플랫폼 플러그인을 함께 유지한다. 별도의 설치 관리자 및 배포용 코드 서명은 포함하지 않았다. 사용자 PC에 Qt SDK를 따로 설치할 필요가 없도록 필요한 Qt 런타임을 함께 배포한다.

## 별도 미검수

- 사용자 물리 Windows PC에서 실제 화면 실행·시스템 보안 알림·TLS 연결·DPAPI 저장/복원 확인은 미수행. CI는 실제 Windows runner의 빌드 및 합성 UI 테스트이며 물리 기기 통합 검수를 대신하지 않는다.
- 운영 서버의 새 API/웹 배포, 터미널에서의 실제 등록 코드 발급/사용, 실제 카카오톡 로그인, 최근 채팅 목록·즐겨찾기·메시지 입력/발송은 미수행. 신규 API 배포 및 등록 기기 승인 후 사용 가능하다.
- 기존 카카오 계정 로그아웃 안전 경로는 검증되지 않았으므로 앱에서 해당 동작은 비활성화한다. 일반 앱 서버 연결 해제는 별개 기능이다.
- 운영 main 변경, 실제 로그인, 메시지 전송을 하지 않았다.
