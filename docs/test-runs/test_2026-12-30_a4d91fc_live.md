# 2026-12-30 — a4d91fc 운영 실기 검수

- Desktop `a4d91fcc6c95aa1386bbcb11cf6b81d7c634fbd5` release `af7b614332ad011d`: 성공 171.5초. API `b86bfc9` release `837adb9b115298e1`, Web `b86bfc9` release `4a70215325db167e`, Viewer 기존 `90d1d57` release `42a9d3ea749a274e`. 변경 없는 운영 구성은 유지. `/data/wine` persistent mount 유지.
- healthz HTTP200/process_running/complete/client_ready=true. 공개 Web HTTP200 SHA256 `8834a301499295b25f8fc4b5a38f1481abdd311ad412abf0718f45ccfc39bedc` 일치. 미인증 status POST/rooms refresh POST/favorites GET 3/3 401. 실제 계정 로그인/최근 목록은 별도 등록 웹에서 확인.

## 정확 배포 소스 자동 회귀

Python 1607 PASS + 2 기존 SKIP = 1609 (62.663초), JavaScript 298/298, localhost 관련 40/40, Qt Release/offscreen 120/120, native Windows x64 strict `-Wall -Wextra -Werror` compile, 격리 Chromium + 실제 localhost FastAPI(초기 fast1/fallback1, recent5, room-read2, 명시 작성 연결/외부 요청0/발신0) PASS. 이 결과는 실제 운영 말풍선/전송 검증과 별개다.

## 등록 웹 실제 연결 및 속도

- 등록 브라우저에서 첫 계정 확인 후 recent5 표시 PASS, 약21.7초. 메인이 Friends여서 정상 fallback; backend initial status 3087ms, guarded Ctrl+F ACK1, 검색 Edit reveal verified, 동일 Names 후보6 두 번, recent5 확인. 실제 계정 로그인 확인. 등록/즐겨찾기 유지.
- 이전 배포 `b86bfc9`에서 실제 main Chats가 이미 전경/최상단·빈 검색어일 때 새로고침 recent5는 브라우저 4.376초, backend 3108ms (또렷한 first snapshot1188ms, second1056ms). 초기 최적화 PASS. 현재 배포의 cold Friends fallback과 조건이 다르므로 직접 비교하여 4.376초를 모든 첫 접속 성능이라고 주장하지 않는다.

## 실제 즐겨찾기 A/B 두 방 열기 및 전환

사용자가 정한 두 즐겨찾기만 일반 웹에서 선택. 2026-12-29 18:13–18:15 UTC/2026-12-30 03:13–03:15 KST 고정 서버 로그와 일반 UI 현상, 개인 이름·메시지 내용 제외.

| 동작순서 | 실제 웹에서 제목과 말풍선 표시 | 전체 정리 완료 | 실제 읽기 |
|---|---:|---:|---|
| A 최초 새 검색/열기 | 30.8초 | 42.0초 | 2행 / 본문1, provider_conflict1 |
| B 최초 새 검색/열기 | 약33.3초 | 약45.2초 | 9행 / 본문9 |
| 기존 A | 7.20초 | — | 2행 / 본문1, 미확인1 |
| 기존 B | 6.46초 | — | 9행 / 본문9 |
| 기존 A | 6.94초 | — | 2행 / 본문1, 미확인1 |
| 기존 B | 6.03초 | — | 9행 / 본문9 |

실제 A/B 최초 모두 native 행 double-click/별도 foreground 및 search cleanup verified. A는 독립 restore 1264×784→853×600, rendered count2; B는 maximize 요청 모드 자체 불일치지만 같은 verified normal geometry 853×600→861×634, `same_room_changed_normal`, rendered count8. B 부모 UIA 행 9개 모두 확인됨. A의 본문 분리 미확인 1행을 복구된 텍스트로 계산하지 않았다. 기존 창 전환 4/4는 pinned read_only/`favorite_reactivated complete verified`, backend reuse stage 3220/3561/2887/3185ms (브라우저 말풍선 표시까지는 위 별도 시간); 동명 선택 모달/팝업 없음. 사용자의 실제 두 방 제목·표시 확인, 안정 frame의 재조회 PASS. 새 passive/렌더 실패 cleanup-only receipt 분기 자체는 이 성공 흐름에서 직접 발생하지 않았으며 해당 분기의 소스 회귀 성공과 구분한다. 이번 검수 중 창 수동 닫기/실제 타자·전송 0회.

## 자기 방 E 시험 — 차단 유지

정확한 본인 프로필은 이전의 실제 Friends 화면에서 확인됐으며, 이번에는 재배포 후 깨끗한 main Chats/빈 검색어가 UIA로 확인된 뒤 명시 정확 developer Open 요청을 했다. 그러나 legacy `current-action open` → `search_focus_unverified`, native `focus_scope_missing`/ACK0. 이후 상태 읽기도 search_result_observation_unavailable, 별도 search-only 요청 역시 같은 가드에서 차단. 이전 query 잔류만의 문제가 아님을 분리했다. 실제 self room 열기/본인 작성·메시지 1회 전송 및 전송 후 최신 목록 갱신은 **미실행**. 다른 사용자/방에 보내지 않았다. 이 보고서 시점의 실제 시험 총 발신 0회. 별도로 검증된 favorite native 빈 Edit/caret/Value 경로를 명시 developer search에 공유하는 수정이 필요하다.
