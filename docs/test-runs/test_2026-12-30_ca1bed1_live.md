# 2026-12-30 14:38–14:45 KST 운영 실기 — ca1bed1

## 적용 범위
- Desktop source `ca1bed1f3ce713879468e5b5709bbb2c44a4745d`, release `fc24bac4caaeb97a` success; Web source `23333b4` release `57d25392dabee496` 유지. API/Viewer 변경 없음.
- PR #124 [격리 검수](test_2026-12-30_f8c6133.md). 실제 Wine, 등록 브라우저, 사용자 요청에 따라 발신 제외.
- 현행 방은 개인 정보와 대화 본문을 제외하여 A(즐겨찾기 첫 방), B(즐겨찾기 둘째 방), C(최근 목록 동일 이름 미연결 방)로 기록.

| 검수 | 판정 | 결과 |
|---|---|---|
| 최초 상태 | PARTIAL/PASS | Desktop 재시작 즉후 계정 확인 대기. 명시 상태 확인 후 로그인 확인, 최근 5/즐겨찾기 5 표시, 목록 처리 15.8초. |
| C 최근 직접 열기 | FAIL | 선택 UI 없음, 실제 native preflight 진행, 15.49초 이내 실패. |
| A 신규 검색 | PASS READ | 제목 32.81초 이내; 말풍선 9/9 35.76초 이내; 전체 UI 49.0초, 정리 완료. |
| B 신규 검색 | PASS DISPLAY / partial body | 제목 30.47초 이내; 1개 판독 불가 행 34.43초 이내; 전체 UI 46.4초, 검색어 정리 성공. |
| 기존 A/B 재선택 | PASS DISPLAY | 5.931/7.497초 이내, 9개/1개(판독 불가); 이전 0개 표시 회귀 해결. |
| B 정확한 작성 연결 | PASS | 정확한 이름·독립 화면에서 확인된 미리보기 일치, 명시 후보 확인 후 정리 완료/작성란 활성화. |
| A 정확한 작성 연결 | PASS | 독립 실제 읽은 대화 미리보기 일치, 정확 후보 확인, 정리 후 작성란 활성화. |
| A→B→A 작성 연결 재검증 | PASS | B 7.378초/A 6.726초, 제목·말풍선 표시, 양쪽 모두 작성란 활성화 및 추가 확인 UI 없음. |
| 웹 한글/줄바꿈 입력·삭제 | PASS | 양쪽 작성란 빈 값→정확한 시험 입력→빈 값, 전송 버튼 비활성 확인. Native draft dispatch나 실제 발송은 미실행. |
| 메시지 전송 | SKIP | 사용자 범위 제외; 0건. |

## 실패 원인/추가 개선

- C: `KAKAO_APP_RECENT_OPEN recent_snapshot 900 exact_row 2033 native_select 3201` (ms), visible 6개와 exact 1개 Python 검증은 성공. `KAKAO_APP_RECENT_NATIVE row_open_preflight_blocked ack 0 favorite_search_visible_unverified`; native gesture 전 단계에서 실패, 실제 dispatch 없음. 이전 90초 확인 대기와는 다름.
- A/B 검색어 정리: `favorite_cleanup_auto favorite_cleaned complete verified` 2/2. A owned_search_clear 2549ms, room_return 11909ms; B 2575ms, 10154ms. A/B 기존 창 재전환에서 네이티브 유효 foreground 유지.
- 실제 B 화면은 큰 발신 텍스트와 링크 미리보기. UIA scoped body는 공급되지 않았으므로 1개 unresolved로 표시; 이전 false empty를 회피하나 본문을 복원한 것은 아님. 실제 원문 미수록. UIA role 50004의 preview 하위 Value만 제공되며 큰 본문 요소는 tree에서 확인되지 않음. UIA/OCR 외삽 금지.
- 방 종류는 자동 native metadata가 unknown인 상태에서도 사용자가 허용한 검수 범위의 독립 미리보기 일치 확인 후 명시 연결함. Server `write_evidence exact_search_row`, cleanup_write success. 임의 제목 일치만으로 작성 권한을 부여하지 않았음. 동일 세션 재선택 유지; 다른 세션·재시작 후 연결 상태는 이 회차 미검수.
- 다음 회차: C native preflight의 정확한 빈 검색란·가시 행 검증 실패 진단/수정, B 누락 본문 제공자 검토. 전송 제외.

**결과:** Desktop 배포 성공, 이전 B 정리 실패/빈 말풍선 표시 및 A/B 작성 연결·기존 창 쓰기 활성화는 개선 확인. C 열기 및 B 원문 확인은 남음.
