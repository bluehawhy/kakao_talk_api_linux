# 카카오톡 Qt 데스크톱 클라이언트 빌드

Qt 6 (최소 6.5, CI 6.8.3), C++17, CMake 3.21 이상이 필요합니다. 서버에서 카카오톡을 실행하는 기존 Ubuntu/Wine API를 사용하며, 클라이언트는 카카오톡 설치 파일 자체를 포함하지 않습니다.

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

GitHub Actions의 **Qt desktop (Windows x64)** 워크플로도 동일한 빌드·테스트 후 `KakaoDesktop-win-x64` Artifact를 생성합니다. 다운로드한 ZIP을 풀고 포함된 `KakaoDesktop-win-x64.zip`도 풀어서, DLL들과 동일한 폴더 안의 `KakaoDesktop.exe`를 실행합니다. EXE만 분리하지 않습니다. 이 워크플로는 운영 서버에 배포하거나 로그인·메시지 전송하지 않습니다.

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

- 등록 코드는 서버 운영자가 터미널에서 발급하고 앱에서 한 번만 교환합니다. 정확한 발급 명령은 서버 운영 문서를 참고합니다. 앱은 HTTPS 주소를 고정하고 기기 권한으로 짧은 세션을 발급받습니다. 별도 화면 연결 비밀번호 입력은 요구하지 않습니다.
- Windows에서는 OS의 DPAPI (현재 사용자 범위, 서버 URL에 바인딩)를 이용해 등록 토큰만 암호화 저장합니다. Linux에서는 평문 저장 대신 메모리에만 등록 토큰을 유지합니다. 카카오톡 비밀번호와 세션 토큰 저장은 하지 않습니다.
- 소스 회귀 테스트는 실제 QWidget 동작 및 모의 API로 기기 등록 → 세션 → 최근 5개 → 즐겨찾기 → 최근/즐겨찾기 행 클릭으로 정확한 방 자동 선택 (일반 화면에 수동 방 열기·검색 버튼 없음), 동일 행 반복 클릭 방지, 저장된 즐겨찾기 해제·명시 재연결 → 읽기 → 초안 확인 → 단 한 번의 전송 요청 → 결과 미확인 시 잠금, 방 변경 시 전송 차단을 검증합니다. 설치가 필요한 상태에서는 한 번의 로그인 확인으로 Wine 설치·Kakao 설치·실행을 각각 최대 한 번 요청하고 상태 조회를 거쳐 로그인 제출도 한 번만 수행하는 모의 검수, 로그인 확인 시 계정 입력란 숨김·미검증 로그아웃 비활성 검수와 실제 API 클라이언트의 HTTPS/허용 엔드포인트/토큰 요구 조건 및 로컬 기기 저장도 테스트합니다.
- 현재 Linux(Qt 6.8.3/GCC 14.2)에서 C++ 빌드, CTest 1/1, QtTest 10/10, 실제 프로그램 offscreen 시작 확인까지 완료했습니다. Windows CI에서 MSVC 빌드와 DPAPI 검수, EXE 및 DLL 패키징 성공 여부를 별도 확인해야 합니다. 운영 서버 기기 등록/로그인/전송 및 물리 Windows 조작은 이번 소스 검수에서 수행하지 않았습니다.
