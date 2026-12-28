# 카카오톡 Qt 데스크톱 클라이언트 빌드

Qt 6 (최소 6.5, CI 6.8.3), C++17, CMake 3.21 이상이 필요합니다. 서버에서 카카오톡을 실행하는 기존 Ubuntu/Wine API를 사용하며, 클라이언트는 카카오톡 설치 파일 자체를 포함하지 않습니다.

> 2026-12-29 KST main 소스는 `7a38dd93edfe0bee4b65a388d73037e4de9ac5a8`입니다. 공개 기본 ZIP은 아래 소스보다 오래된 `1d70f5f` 기반입니다. 새 기능이 기존 ZIP에도 적용된 것으로 간주하지 마세요. [Caddy 없는 localhost](local-without-caddy.md)는 현재 직접 HTTP Qt 연결을 지원하지 않으며 앱은 HTTPS를 요구합니다.

## Windows x64

Visual Studio 2022(C++ 데스크톱 개발 워크로드), Qt 6.8.3 MSVC 2022 64-bit SDK, CMake를 설치합니다.
PowerShell에서 저장소 루트 기준:

```powershell
$qt = "C:/Qt/6.8.3/msvc2022_64"
cmake -S desktop-app -B build/desktop -G "Visual Studio 17 2022" -A x64 -DCMAKE_PREFIX_PATH="$qt" -DBUILD_TESTING=ON
cmake --build build/desktop --config Release --parallel
$env:Path = "$qt/bin;$env:Path"
ctest --test-dir build/desktop -C Release --output-on-failure
New-Item -ItemType Directory -Force dist/KakaoDesktop
Copy-Item build/desktop/Release/KakaoDesktop.exe dist/KakaoDesktop/
& "$qt/bin/windeployqt.exe" --release --compiler-runtime --no-translations dist/KakaoDesktop/KakaoDesktop.exe
```

GitHub Actions의 **Qt desktop (Windows x64)** 워크플로는 해당 desktop-app·빌드 계약·workflow 경로에 변경이 있는 push/PR에서 기존 `KakaoDesktop-win-x64` Artifact를 유지합니다.

### 지정 이름으로 새로운 Windows 빌드

수동 `workflow_dispatch`에는 확장자를 제외한 `basename`과 UUIDv4 형식의 고유 `request_id`(소문자/하이픈)를 함께 전달합니다. 이름은 NFC 정규형, 최대 40자이며 첫 문자는 ASCII 영문·숫자 또는 완성형 한글, 이후에는 이 문자와 ASCII 공백·밑줄·하이픈만 허용합니다. 마지막 공백, 확장자, 경로, 마침표, Windows 예약명(CON/PRN/AUX/NUL/COM1–9/LPT1–9)은 허용되지 않습니다. 서버와 CI가 같은 Python 검증 코드를 사용하며, 셸에 입력을 코드로 치환하지 않습니다.

사용 예(개발 PC에서 동일한 이름으로 직접 새 빌드: Python 3 추가 필요):

```powershell
$qt = "C:/Qt/6.8.3/msvc2022_64"
$basename = "카카오톡 채팅"
cmake -S desktop-app -B build/desktop-named -G "Visual Studio 17 2022" -A x64 "-DCMAKE_PREFIX_PATH=$qt" "-DKAKAO_DESKTOP_BASENAME=$basename" -DBUILD_TESTING=ON
cmake --build build/desktop-named --config Release --parallel
```

CI의 실행명은 `KakaoDesktop build <request_id>`, Artifact 이름은 `KakaoDesktop-<request_id>`입니다. 매 요청마다 CMake의 `OUTPUT_NAME`을 사용해 이름이 반영된 EXE를 새로 컴파일하고 테스트합니다. 과거 EXE를 이름만 바꾸지 않습니다. `windeployqt`를 실제 `<basename>.exe`에 적용하고 Qt DLL 및 플랫폼/TLS 플러그인을 함께 패키징합니다.

GitHub Artifact ZIP을 풀면 `<basename>-win-x64.zip`과 `manifest.json`이 있습니다. manifest는 `basename`, `request_id`, `commit_sha`, `zip_sha256`, `exe_name`, `zip_name`을 제공하여 빌드 요청·소스 버전·ZIP의 SHA-256 일치를 검사할 수 있습니다. 포함된 내부 ZIP도 풀고, DLL들과 동일한 폴더 안의 `<basename>.exe`를 실행합니다. EXE만 분리하지 않습니다. 이 워크플로는 운영 서버에 배포하거나 로그인·메시지 전송하지 않습니다.

`feat/kakao-glass-windows` 브랜치 push에만 추가 matrix 검증이 실행됩니다. 합성 이름 `Glass 채팅 QA`로 동일한 검증·신규 MSVC 빌드·windeployqt·ZIP/manifest 생성 과정을 수행하여 `KakaoDesktop-named-ci-proof` Artifact를 생성합니다. 실제 사용자 요청, 운영 API dispatch, 일반 main push와는 무관한 이름 지정 CI smoke test입니다.

## Linux

Qt 6 base 개발 패키지(Widgets, Network, Test 포함)와 CMake를 준비합니다.

```sh
cmake -S desktop-app -B build/desktop -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=ON
cmake --build build/desktop --parallel
ctest --test-dir build/desktop --output-on-failure
./build/desktop/KakaoDesktop
```

독립 설치형 Qt SDK라면 구성 명령에 `-DCMAKE_PREFIX_PATH=/path/to/Qt/6.8.3/gcc_64`를 추가합니다.
테스트는 offscreen Qt 플랫폼과 가짜 응답을 이용하고 실제 카카오톡 설치·로그인·전송은 수행하지 않습니다.

Windows ZIP은 실행 시 해당 PC의 Qt 런타임을 별도로 설치하지 않아도 되도록 `windeployqt`로 묶습니다. 별도 설치 관리자 및 코드 서명은 이번 범위에서 제공하지 않습니다. Qt와 포함 런타임의 라이선스 조건을 준수해 배포해야 합니다.

## 인증 및 검수 유의 사항

- 등록 코드는 서버 운영자가 터미널에서 발급하고 앱에서 한 번만 교환합니다. 정확한 발급 명령은 서버 운영 문서를 참고합니다. 앱은 기본 HTTPS API 주소를 제시하며, 등록 전 다른 유효 HTTPS 서버 주소를 지정할 수 있습니다. 장기 등록 토큰을 정확한 서버 URL에 결합하고 리다이렉트를 거부합니다. 기기 권한으로 짧은 세션을 발급받습니다. 별도 화면 연결 비밀번호 입력은 요구하지 않습니다.
- Windows에서는 OS의 DPAPI (현재 사용자 범위, 서버 URL에 바인딩)를 이용해 등록 토큰만 암호화 저장합니다. Linux에서는 평문 저장 대신 메모리에만 등록 토큰을 유지합니다. 카카오톡 계정 및 비밀번호를 앱에서 입력받지 않습니다. 세션 토큰은 저장하지 않습니다. 카카오톡 로그인은 서버 가상 화면에 연결한 뒤 사용자가 직접 진행합니다.
- 소스 회귀 테스트는 실제 QWidget 동작 및 모의 API로 기기 등록 → 세션/상태 확인(최근 자동 조회 없음) → 사용자가 목록 새로고침 버튼을 눌러 정확한 카카오톡 메인 창 전경 활성화 API 요청 → 최근 최대 5개 (확인된 수만) → 제목만 표시한 즐겨찾기 → 최근/즐겨찾기 행 클릭으로 정확한 방 자동 선택 (일반 화면에 수동 방 열기·검색 버튼 없음), 동일 행 반복 클릭 방지, 저장된 즐겨찾기 해제·명시 검색/후보 확인/취소/부분 실패·동일 방 재활성화 응답 → 읽기 → 초안 확인 → 단 한 번의 전송 요청 → 결과 미확인 시 잠금, 방 변경 시 전송 차단을 검증합니다. 설치가 필요한 상태에서는 명시적인 설치/실행 요청으로 Wine 설치·Kakao 설치·실행을 각각 최대 한 번 요청하고 상태만 확인하는 모의 검수, 계정 입력·자동 로그인 API 제외 및 수동 로그인 상태 확인 검수와 실제 API 클라이언트의 HTTPS/허용 엔드포인트/토큰 요구 조건 및 로컬 기기 저장도 테스트합니다.
- 여러 줄 입력: 512 유니코드 스칼라, CRLF→LF만 정규화, 허용되지 않은 제어 문자·공백만인 메시지는 금지. 한글·조합 이모지·빈 줄·끝 공백/줄바꿈을 보존합니다. Enter는 줄바꿈이고 정확한 본문 검증 뒤 별도 버튼으로 전송합니다.
- 사진 미리보기·파일 보관함·사진 업로드/첨부는 현재 Qt 소스에 연결하지 않았습니다. 웹/Qt 차이는 [일반 앱](desktop-app.md)을 참고합니다.
- [최근 5개 복귀 소스 검수](test-runs/test_2026-12-28_2ac95e4.md): Linux(Qt 6.8.3/GCC 14.2)에서 C++ 빌드, CTest 1/1, QtTest 13/13(12→5, 3→3, 독립 목록 스크롤, 이전 즐겨찾기 21개 유지 포함) 통과. 별도 실제 Windows CI [1d70f5f 보고서](test-runs/test_2026-12-28_1d70f5f_windows.md)는 기본 및 합성 한글 파일명 MSVC/CTest/ZIP 검증 성공을 기록합니다. 이는 최신 main의 Windows 패키지 빌드나 운영 실기기 검수와 다릅니다.
- 2026-12-29 KST 공개 기본 ZIP 상태 실제 조회 결과: `1d70f5fb84e814902b294a2139a69f8df8e75449`, 21,152,890 bytes, SHA256 `cd5441cafbd614b083bc0ff44de4ca8e0843d67adcd4b29238a03411101a3937`. 기존 CI 보고서와 일치합니다. 문서 갱신에서는 바이너리 재다운로드/재해시·등록·실제 Windows 실행은 하지 않았습니다. 최신 기능을 Windows에서 쓰려면 해당 버전의 새 CI ZIP을 검증해 운영 기본 패키지를 별도 교체해야 합니다. [다운로드 운영 절차](windows-web-build.md).
- 물리 Windows 실행·운영 서버 인증·계정 로그인·사진/문자 송수신 및 최신 main Windows CI 검수는 이번 문서 갱신에서 수행하지 않았습니다.
