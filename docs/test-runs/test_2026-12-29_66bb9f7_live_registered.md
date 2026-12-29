# 2026-12-29 실기 검수 후속 · 66bb9f7 (등록 완료)

## 0. 검수 기준

- 운영 동일 소스 `66bb9f7e2c35959b22c657310b1532074083e71c`, PR #111.
- 앞선 [배포 및 인증 차단 기록](test_2026-12-29_66bb9f7_live.md)은 유지한다. 해당 기록의 전체 자동 회귀 및 공개 보호 검사 이후, 사용자가 브라우저 기기 등록을 완료해 **같은 운영 버전에서 실기만 재개**했다. 추가 코드 변경/배포 없음.
- 실제 검수 시간대: 2026-12-29 17:54~18:00 KST (08:54~09:00 UTC). Desktop/API/Web release는 각각 `33e2ab685586b6c1` / `83b187ab508fd53f` / `500c0e471f7e2585`.
- 실제 저장된 즐겨찾기 두 곳은 이 문서에서 방 B와 C로 표기한다. 계정명·상대방 이름·메시지 원문·등록코드·토큰은 보관하지 않는다.
- 운영 메시지 전송은 승인된 범위 밖이므로 제외했다.

## 1. 등록 브라우저 실제 동작

| 단계 | 관찰 결과 | 결과 |
|---|---|---|
| 등록/접속/login | 등록 완료 후 기존 저장 즐겨찾기 4개 자동 표시, 최근 목록 0개 | PASS |
| 방 B 최초 즐겨찾기 한 번 클릭 | 추가 확인/JS popup 없이 서버 자동 검색·native row open; 정확한 제목 표시, 대화 9개. 처음은 읽기 전용 | PASS |
| 방 B 작성 연결 후보 조회 | 1회 요청 후 현재 정확한 검색 행 표시. 원본 후보 제목 + 본문 preview + 시각을 현재 열린 창의 마지막 말풍선과 비교 후 사용자 승인 1회 | PASS |
| 방 B 작성 연결 실행 | 동일 열린 native 방에서 정확한 제목, 말풍선 9개, 작성란과 전송 버튼 사용 가능(빈 작성란 상태의 전송 disable은 정상). 별도 재검색 확인 반복 없음 | PASS |
| 웹 작성란 입력→삭제 | 한글 시험 문구 정확 일치, 텍스트 상태에서 전송 버튼 활성, 이후 직접 삭제해 빈칸 재확인; 전송 버튼 누르지 않음 | PASS |
| 최근 채팅 목록 | 자동 검색 후 명시 실행된 정리/탭 갱신에 의해 최신 5개 표시 및 선택 가능 | PASS |
| 방 C 최근 정확 행을 연결해 열기 | 정확한 선택/제목, 말풍선 6행 표시, 작성란 활성 | PASS (본문 정확도는 4/6) |
| B→C→B 기존 창 직접 전환 3회 | 3/3 정확한 방 제목, 작성란 활성, popup/추가 후보 확인/작성 연결 버튼 없음; B 9행, C 6행, B 9행 | PASS |
| 브라우저 새로고침/새 viewer session | 인증 유지, 처음 즐겨찾기4/최근0, B 클릭 후 직접 활성/9개 및 작성란 활성; 추가 연결 확인 없음 | PASS |
| 실제 native 작성란 QA | 정확한 B 대상 숫자 1..1, 실제 서버 입력→UIA 정확→삭제 및 빈 화면 확인. 전송 0회. OCR unavailable | PASS (UIA/삭제), OCR 미검증 |
| 개발자 모드 종료 후 방 B | 직접 다시 활성, 작성란 활성, 말풍선9, 작성 연결 버튼 숨김, 빈 작성란 상태로 종료 | PASS |

JS confirm/modal 없음. 최초 정확한 새 검색 결과는 작성 권한 없이 바로 열고, 1회 명시적 작성 연결 완료 후 동일 native 창으로 되돌아오는 경우는 새 확인 없이 쓰기 가능. 이 자동 승격은 이름만으로 일어나지 않으며 정확한 현재 row/window proof가 필요하다. 실제 사용자 입력 없이 다른 모호한 동명 후보를 선택하지 않았다.

### 운영 native/접근성 로그

- 최초 자동 열기: `root_accelerator_verified`; 검색 후보 `rows 2 exact 1 different 1 unknown 0`; `row_open_preflight_verified ack 0` → `row_open_acknowledged ack 1` → `row_open_dispatched native_mouse double_click` → `row_open_room_foreground_verified`.
- 첫 room redraw: 실제 같은 room bounds `853x600 → 861x634`, `same_room_changed_normal`, surface flat_blue → detected_shapes count8. 최대화 요청 자체의 mode 결과는 확인되지 않았지만 native same-room geometry/렌더 검증 성공.
- `ROOM_KIND unknown metadata_missing`는 실제 metadata 미확인으로 유지됐다. 정상 1:1 또는 그룹으로 추정/저장하지 않았다.
- `clear_search relocated_owned_query_verified`, 최근 목록 projection 5 두 차례, reactivation/raise ACK1, 실제 `list verified visible_rows 5 recent_rows 5`.
- `read_only automatic_search`, `result favorite_open_auto opened complete verified`. 첫 B `VISIBLE_BUBBLES parent_rows count 9 read 9 unresolved_text 0`, frame_stable True.
- 명시 작성 연결: 새 검색 후보 분류 exact 1/different 1/unknown 0; `write_candidate verified`, `favorite_bind_search favorite_write_candidate complete verified`; 새로운 search recheck와 native double-click/foreground 증명 후 정리된 동일 창에 `write_evidence exact_search_row`, `favorite_confirm_write opened complete verified`.
- 이후 B 기존 pin `existing_window_verified pinned read_write`, 새 viewer session `shared_pinned read_write`, `write_evidence exact_search_row`; C `write_evidence exact_recent_row`; 각 native activation와 read result 정상. 총 다섯 번 existing_reuse 관측 (기존 전환 3 + 재등록된 동일 브라우저 새 viewer 1 + 개발자 모드 이후 1).
- B 표시 9/9 본문 read, unresolved 0. C 표시 6행 중 **본문 read4, provider_conflict2 (incoming)**. 반복 재조회 결과도 4/2이며 원문 경합을 추정하여 채우지 않았다. C의 제목/활성/작성 기능 성공과 전체 말풍선 본문 판독은 별개다.

## 2. 실제 지연 측정

새 `KAKAO_APP_FAVORITE_LATENCY` 운영 로그의 고정 stage elapsed milliseconds를 08:54~09:00 UTC 1분 단위로 조회했다. 아래 서버 합계는 기록된 stage의 합이며 end-to-end 측정이 아니다. 실제 웹 시간은 별도의 GUI 관측 근사치다.

### 방 B 첫 자동 검색+열기

| 서버 stage | 실제 ms |
|---|---:|
| main_activation | 6101 |
| search_candidate | 20790 |
| search_recheck | 5729 |
| native_select | 16032 |
| render_kind | 5067 |
| search_cleanup | 11599 |
| tab_refresh | 9156 |
| recent_projection | 2201 |
| reactivate | 951 |
| **로그 stage 합** | **77626** |

실제 웹 제목 약 80.7초, 9개 말풍선 확인 약 85.4초. 검색 후보 조회(20.790s), native row 선택(16.032s)가 가장 큰 단일 bottleneck이며 두 단계 합36.822초. 검색 정리+탭 갱신도20.755초. 검색 recheck 포함 검색 관련 세 stage42.551초. 추가 사용자 popup/확인 round-trip을 제거했더라도 이 서버의 실제 확인 작업은 현재 남아 있다.

### 한 번의 작성 연결

| 단계 | 실제 stage ms |
|---|---:|
| 작성 연결 후보: main_activation | 2868 |
| 작성 연결 후보: search_candidate | 21963 |
| **후보 단계 합** | **24831** |
| 확인 후: search_recheck | 5958 |
| 확인 후: native_select | 16352 |
| 확인 후: render_kind | 1397 |
| 확인 후: search_cleanup | 10493 |
| 확인 후: tab_refresh | 9378 |
| 확인 후: recent_projection | 2451 |
| 확인 후: reactivate | 993 |
| **확인 이후 단계 합** | **47022** |

웹 후보 약 25.1초, 사용자가 정확한 후보를 명시 선택한 뒤 작성란 활성까지 약 50.2초. 이후 동일 window incarnation/record 검증이 유지되면 매번 이 연결을 반복하지 않는다.

### 기존 열린 방 직접 전환

| 실제 단계 | server existing_reuse | 웹 관측 |
|---|---:|---:|
| 1: B | 3137 ms | 약 6.2s |
| 2: C | 3048 ms | 약 9.2s |
| 3: B | 3193 ms | 약 6.3s |
| 새 viewer session B | 2550 ms | 약 5.7s |
| 개발자 모드 종료 후 B | 2753 ms | 약 6.3s |

실제 server existing_reuse 2.550~3.193초, 웹 화면 확인 5.7~9.2초. 위 stage 이후 추가 말풍선 읽기/재조회나 응답 전송 시간을 포함한다. C 미확인 본문 2개 재조회가 로그에 보이지만 세부 수치가 검증되지 않아 전체 웹 지연을 해당 원인 하나로 단정하지 않는다.

개선 후보: 검색 후보와 native 선택 stage 내부의 반복 UIA/Win32 read 및 각 timeout을 실제 단계별 계측해 중복되는 동일 증명을 줄이는 접근; main 검색어 정리와 탭/최근 projection의 증명 유지 하에 불필요 갱신 최소화; UI의 opened/bubble 응답 분리로 사용자가 느끼는 대기 단축. 정합성 증명 없이 대기시간만 줄이거나 다른 방의 title-only 자동 액션으로 바꾸지 않는다. 현재 버전에서 추가 성능 코드 변경/배포를 하지 않았으므로 개선 효과를 주장하지 않는다.

## 3. 실제 무전송 작성란 검수

- 시험 대상 정확한 B에서 개발자 mode 작성란 숫자 검수 1..1 실행.
- 화면: `검수 완료 · 1 / 1 · UIA 정확 1 · OCR 정확 0 · 전송 0회`; input `keys_attempted`, UIA empty→exact, 직접 값 empty→exact, 삭제 값 empty / 화면 empty.
- server `KAKAO_DRAFT_QA complete none uia exact ocr unavailable cleanup True`.
- 판정: 실제 native 입력 정확/삭제 완료 PASS. **OCR은 unavailable**이므로 비교 정확 검수 미실행, OCR 성공으로 기록하지 않는다.
- 실제 시험 동안 웹 및 desktop 전송 버튼 누르지 않음. 08:54~09:00 UTC Desktop 6개 1분 구간 로그에서 send marker/path 관측0, QA UI 전송0; gateway 해당 구간의 개별 send log는 제공되지 않아 독립적인 DB 전송 이력까지 보증하지 않는다. 검수 행위로 실제 전송0.

## 4. 결론 및 잔여 범위

- PR #111 목표의 핵심 실기 **PASS**: 등록 브라우저에서 단일 정확 후보 자동 열기, 사용자 명시 exact 검색행 작성 연결, 같은 B/C 기존 창 직접 전환, 갱신 뒤 same-instance write evidence, 웹 입력/삭제, 실제 native UIA 입력/삭제. no-send.
- 첫 검색/연결은 여전히 상당히 느리고, 검색 후보·native 선택·후처리 stage가 실제 병목이다. 추가 속도 개선은 별도 변경 범위이다.
- C 본문 provider conflict 2개, OCR unavailable(실기 검수의 보조 OCR), 다른 브라우저 기기/네이티브 창 재생성/진짜 동명·다중 후보 충돌/첫 클릭 이전 cancel-only 장애 경로는 이번 운영 실기에서 별도 재현하지 않았다. 기존 exact source 자동 회귀 범위와 분리해 기록한다.
- 실제 외부 메시지 발송·UIA 전송 확인은 수행하지 않았다. 테스트 완료 후 방 B 작성란 공란을 유지했고, 운영 서비스 재배포/수동 창 닫기 없음.
