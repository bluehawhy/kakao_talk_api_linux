# 2026-12-30 14:56–15:00 KST 운영 실기 — b7cd4a1

- Desktop source `b7cd4a16103476ff4b198f36e25031bb1f5cb07f`, release `65eb61ab72239568` success. Web 23333b4 유지. 이전 [격리 검수](test_2026-12-30_d44396e.md), [이전 실기](test_2026-12-30_ca1bed1_live.md).
- 실제 Wine의 등록 브라우저 UI. 발신 제외, 실제 0회. 개인 이름/내용은 기록하지 않음.

| 항목 | 판정 | 결과 |
|---|---|---|
| 최초 목록 | PASS | 자동 최근 5/즐겨찾기 5, 재시작 직후 22.88초 이내, UI 목록 처리16.4초. |
| C 최근 그룹 방 | PARTIAL | native preflight PASS, ACK 1, double-click 1회. 웹 선택 실패 38.3초 이내. 실제 화면과 developer read-only 진단에서 그룹 전체 제목의 별도 창이 활성화된 사실 확인. |
| B 즐겨찾기 신규 | PASS DISPLAY / partial body | 제목 30.17초 이내, 판독 불가 행1 표시 33.98초 이내, UI 전체 46.1초. 검색어 정리 성공. |
| Desktop 재시작 후 B 작성 연결 유지 | FAIL | 이전 정확한 작성 연결은 이전 세션의 창에 묶였고 이번 방을 다시 열 때 읽기 전용. 자동 권한 추정 금지. |
| B 누락 말풍선 | DIAGNOSED | native 11,12가 두 번 모두 clipped_window로 제외됨. 실제 원문은 이 버전에서 미확인. |
| A/B 재전환 | DEFERRED | 이번 회차 신규 C 및 B 진단 우선. 지난 회차 same-session 전환·입력 PASS 참고. |
| 메시지 전송 | SKIP | 0회. |

## 원인
1. 최근 그룹 C의 UIA 표제는 `<참여자1>, <참여자2>, <참여자3>, 4명, …` 형식의 native ListItem(50007), source uia_current_name 및 property 동일 길이, 검증된 scope; 별도 표제 child 없음. Web의 기존 parser가 첫 쉼표 앞만 표제화하여 전체 제목을 가진 실제 열린 창과 일치하지 않음. Native 로그: preflight_verified ack0 → row_open_acknowledged ack1 → row_open_dispatched double_click → room_foreground_unverified → app_recent_unverified. 이후 actual exact active group window와 main window만 native inventory에 나타남. 다시 클릭하지 않았음. 실제 초기 렌더는 빈 말풍선 및 참여자 수 0, 데이터 준비 전일 수 있음.
2. B actual screenshot의 긴 말풍선은 존재. Native raw row IDs 11/12는 반복 두 프레임 `clipped_window`, unknown_native_ids=[], outside_projection=[], clipped_projection=[]. 부분적으로 잘린 read-only history의 안전한 native source 검증 보완 필요; 실제 값의 출처 확인 전 내용 복원 금지.
3. B 검색어 정리 성공: `owned_search_clear 2404`, `room_return 10709`, `completed 11876` ms. 원래 데이터 및 방 연결 증거가 유지되지 않는 경우 다음 세션에 재확인 필요.

**다음 회차:** 그룹 복합 표제의 손실 없이 정확 행/창 연결 검증, clipped history read-only native proof 개선, 재시작 후 기존 연결을 안전하게 재검증하는 방법 검토. 현재 로그는 정확한 서브단계를 드러냈으나 모든 검수 통과 아님.
