# 테스트 계획 및 검수 기준 (2026-12-29 KST)

현재 기준 소스: `7a38dd93edfe0bee4b65a388d73037e4de9ac5a8`. 과거 검수 기록은 [test-runs/](test-runs/)에 별도 보존합니다. 소스 검수, 테스트 환경에서 실제 브라우저/Qt 실행, 운영 Wine 실환경 검수, 물리 Windows 환경 검수는 서로 다른 증거입니다. 한 가지 검수로 나머지를 통과 처리하지 않습니다.

## 1. 전체 코드 회귀

저장소 루트에서 수행합니다. 아래 테스트는 합성 계정/창/대화, 임시 DB와 모의 native 경로를 사용하며 운영 계정·발송과 분리합니다.

```sh
python -m pip install -r requirements.txt
python -m unittest discover -s tests
npm test
npm run build
```

- Python은 `tests/{api,desktop,handler,history,install,ocr,runtime,selftest,uia,viewer}/` 하위 패키지를 모두 발견합니다. JavaScript는 `npm test`가 모든 하위 `test_*.cjs` 파일을 찾습니다. 발견된 수·통과·실패·skip을 각각 기록합니다.
- Qt/C++는 [Qt 빌드 안내](qt-desktop-build.md)에 따라 해당 환경에서 실제 빌드 후 CTest 및 QtTest를 실행합니다. Linux 실행 파일이나 Windows x64 helper cross-compile을 실제 Windows GUI 실행으로 보고하지 않습니다.
- 웹은 빌드 산출물과 실제 HTML 제어를 합성 API로 검수합니다. 다운로드 스크립트 등 공개 파일은 원본과 바이트 일치, 등록 및 API 접속은 인증 경계, 화면 연결은 RFB 모의/실제 도구에 따른 차이를 따로 기록합니다.

| 범위 | 주 검수 파일 또는 경로 | 통과 기준 |
| --- | --- | --- |
| 등록·세션 | `tests/api/test_native_app_http.py`, `test_registered_privilege_http.py`, `tests/handler/test_app_device_auth.py`, `tests/viewer/test_viewer_transport.py` | 등록 코드 1회 사용, 기기와 세션 일치, 별도 개발자·화면 권한, 미등록·만료·철회·잘못된 origin 거절, 기존 비밀번호/raw 경로 폐기 |
| 시간대 | `tests/install/test_wine_timezone.py`, `native/kakao-clock-probe.c` | Desktop의 Seoul zoneinfo, 필요할 때만 KST-9 fallback, Linux의 겨울·여름 +540분, 명시 관리자 override 유지 (실제 Win32/CRT는 별도 확인), 읽기 전용 probe 실패/timeout에도 기존 실행 계속 |
| 최근·즐겨찾기 | `tests/handler/test_app_rooms.py`, native 앱 HTTP/웹/Qt 테스트 | 실제 UIA 후보 검증 상한 16개, 표시 최근 최대 5개(미확인 목록≠0건), 동일 이름 구분, 공유 서버 즐겨찾기 명시 검색·후보 확인·owned query 정리·탭 및 최근 목록 검증·동일 창 안전한 열기 (tests/handler/test_app_favorite_search.py), visible 밖 임의 추정 금지, 양쪽 UI 카운트와 서버 일치 |
| 말풍선·작성란 | `tests/history/test_visible_bubbles.py`, `tests/handler/test_current_chat.py`, UIA/작성란 테스트 | provider 원문, 방향·시간·링크/미디어 구분, 작성란 empty·Value/Text·포커스, exact/partial/unavailable 구분; 임의 원문·날짜 보완 금지 |
| 입력/전송 | `tests/api/test_draft_qa_http.py`, `tests/handler/test_web_chat_send.py`, `test_room_send_button.py`, `test_strict_direct_send.py` | 서버 작성란 원문과 별도 전송 요청, 동일 방·중복 guard·1회 실행·결과 재조회; 불명확하면 미확인 표시, 자동 재전송 금지 |
| OCR 경계 | `tests/runtime/test_ocr_policy.py`, `tests/ocr/test_chat_ocr.py` | 운영/UIA-only에서는 캡처 엔진·subprocess·OCR 클릭 이전 차단, legacy 알고리즘은 합성 fixture만 |
| 사진·파일 | `app/handler/app_photos.py`, `app/handler/app_media.py`, 앱 API/프론트 및 `app/history/visible_bubbles.py` | UIA/소유권·MIME·크기·첨부·요청 원장 검증, 저장과 전송 분리, 방 preview 접근 범위, 파일 보호. 기존 시험으로 실제 전송 성공을 주장하지 않음 |

## 2. 실웹·실환경 검수

기본 대상은 소유자가 명시 승인한 테스트용 자기 채팅방(익명 `SELF`)입니다. 다른 방은 그 회차에 직접 승인한 읽기·열기 범위만 사용합니다. 입력·삭제·전송·알림 유발은 각각 의도가 다른 동작이므로 승인 범위를 혼동하지 않습니다. 재설치, 계정 로그아웃/로그인, 초기화, 기존 작성란 변경은 별도 승인 없이 실행하지 않습니다. 실전송·사진 첨부는 사전 명시 승인된 경우에만 실행합니다.

등록 코드 발급 후 운영 HTTPS 웹에서 1회 등록하고, 이미 등록된 기기는 별도 화면 비밀번호 없이 화면/개발자 도구를 엽니다. 실제 계정 인증이 필요한 경우 사용자만 실제 카카오톡 창에서 수동으로 입력·모바일 인증을 수행합니다. 테스트 문서에 등록 코드, 계정 정보, 토큰, 실제 방명, 메시지 원문, 캡처 원본은 남기지 않습니다.

| ID | 항목 | 실제 판정 기준 |
| --- | --- | --- |
| LIVE-01 | 실행·계정 상태 | 실제 프로세스·정확한 창 목록·활성/뒤에 있는 창 구분. 실행 중과 로그인 상태는 별개. 최신 소스의 정확한 창 inventory 확인은 UIA 계정 미확인 시 읽기 전용 화면을 유지하지만 자동 조작의 로그인 증거가 아님. 양쪽 증거 불충분 시 미확인 |
| LIVE-02 / 02-1 | 주 창 최대화·복원·재최대화 | 같은 native 창과 실제 좌표·크기 변화를 확인. 웹 전체화면/가려진 창을 종료로 오판하지 않음. 기존 상태이면 전환 성공 아님 |
| LIVE-03 / 03-1 | 실제 채팅 탭 전환 | 동일 주 창·친구 탭→채팅 탭 UIA 증거; 목록이 비었거나 검색 필드가 미확인이면 구분 |
| LIVE-03-2 / 03-3 | 검색 작성란 입력·결과 | 승인된 검색어를 실제 작성란에 정확히 한 번 입력하고 UIA 목록 Name 전체/제목 필드를 독립 확인. 0/복수/미확인을 구분, 이 단계에서 방을 열지 않음 |
| LIVE-04 / 04-1 | 정확한 방 열기·전환 | 승인된 각 방의 현재 UIA 행·창·정확 제목, 필요한 유형/소유권을 검증. 동명·불확실 경계에서 열기 차단, 실패 방에서 후속 조작 금지 |
| LIVE-05 | 대화창 최대화·복원 | 같은 방 창의 실제 좌표·크기 및 소유권, 주 창과 분리 |
| LIVE-06 / 06-1 | 가시 말풍선 원문 | UIA Name/Value/Text와 별도 방향·시각, 링크 본문과 카드 등 증거를 교차 확인. 미제공/미분류/복합 구조의 partial을 표시. 오래된 DB 저장 기능이나 OCR 실행은 이번 기준 아님 |
| LIVE-07 | 메시지 입력만 | 비어 있는 실제 작성란·포커스 확인 후 1회 입력, 정확한 UIA 원문 재조회. 새 말풍선이 없어야 통과. 숫자 반복 QA에서 한 번 입력→확인→삭제→empty 확인이며 전송 금지 |
| LIVE-08 | 명시 승인된 단일 전송 | 동일 방·정확 원문·내용 중복 확인·UIA 버튼 1회 실행, 새 exact outgoing 말풍선 1건 재확인. 점검 응답만으로 통과 아님; 미확인 상태 재전송 금지 |
| LIVE-09 | 수신/알림 | 기존 자동 OCR 수집은 일시 중단된 상태. 설치된 실환경의 독립 구조/표시 검증과 실제 상대의 수신/읽음은 별개. 승인 없는 알림 발신 유도 없음 |
| LIVE-10 | 최근·공유 즐겨찾기 | 검증된 최대 5행; 동명 방, 다른 행 변동, 현재 표시 범위 밖 항목 구분. 서로 다른 등록 브라우저/Qt의 목록 조회·허용된 명시 CRUD와 영속 유지 확인 |
| LIVE-11 | KST 표시 | Linux +0900, Win32 offset +540 / bias -540, CRT 현재·겨울·여름 값 및 DST 로그를 각각 확인. 기존 UI에서 기존 말풍선의 시각을 확인하고 원래 표시값에 +9h를 또 더하지 않음 |
| LIVE-12 | 사진·파일 | 별도 승인된 테스트 파일의 staging/upload, 실제 선택·전송, 동일 방의 신규 고유 매체 말풍선을 독립 검수. 일반 파일 보관/다운로드나 화면 사진 미리보기와 실전송을 구분 |

선행 단계가 막히면 종속 단계는 미실행, 독립 읽기만 범위 내 진행합니다. 현재 UIA-only 운영에서는 OCR을 쓰거나 자동으로 fallback하지 않습니다. 화면을 보고 원문을 대조할 수는 있으나 독립 육안 확인과 UIA 반환 상태는 별개 기록입니다.

## 3. 알려진 이전 검수와 현재 한계

- 이전 50040c 실제 자기 채팅방 10회 전송 결과는 [별도 실사용 기록](https://github.com/bluehawhy/kakao_talk_api_linux/blob/75bed899a0af5c5990e3766d19720a56a41f3334/docs/test-runs/test_2026-12-28_50040c_live.md)에 있습니다. 이전 버전의 10회 결과는 이번 버전 전송 성공과 같지 않습니다. 다른 별도 단일 실제 전송의 기록도 [4b7b5fc](test-runs/test_2026-12-28_4b7b5fc_live.md)에 있습니다.
- [시간대 및 최근 5개 복귀 검수](test-runs/test_2026-12-28_2ac95e4.md)는 소스 회귀·격리 브라우저/Qt 및 cross-compile을 기록했습니다. 후속 실제 운영에서 Win32 +540분 및 기존 UI의 +9시간 보정 표시를 확인했으나 구 CRT 진단은 미제공되어 현재/겨울/여름 CRT 수치를 확인한 것으로 보고하지 않습니다. 메시지 전송으로 시간을 확인하지 않았습니다.
- 현재 소스에는 사진 말풍선 및 사진 첨부/전송, 파일·영상 등 사설 media 저장·카탈로그 경로가 있습니다. 최신 실제 이미지/파일 전송 검수로 인정할 증거는 아직 없습니다. 앱에 표시되는 최대 5개는 **상한**이며 보이는/검증된 행이 적으면 실제 개수만 반환합니다.

- 현재 문서 갱신 및 공개/localhost 검수: [7a38dd9 문서 갱신 보고서](test-runs/test_2026-12-29_7a38dd9_docs.md).

- localhost 별도 기능 및 안전 경계 합성 검수: [17fac88 로컬 전용 보고서](test-runs/test_2026-12-29_17fac88.md).

## 4. 결과 문서 기록

`docs/test-runs/test_YYYY-MM-DD_<검수한 소스의 짧은 SHA>.md`를 새로 추가합니다(KST). 과거 기록을 수정하거나 삭제하지 않습니다. 일시/전체 소스 SHA/비교 기준/운영 API·Desktop·Viewer·web 각 실제 배포 버전/실행 환경/최초 실패 단계와 고정 코드/실행 수·통과·실패·skip·미실행을 기록합니다. 테스트 기록을 추가한 커밋의 SHA를 검수 소스 SHA로 쓰지 않습니다.

실웹은 LIVE ID별 성공·실패·미실행을 구분하며 원인이 불명확하거나 신구 실환경 증거 부족 시 회귀 판정을 보류합니다. 코드상 구현, 합성 검수, 실제 UIA 응답, 독립 눈으로 본 화면, 실제 새 발신 말풍선, 상대 수신/읽음은 서로 다른 증거입니다.
