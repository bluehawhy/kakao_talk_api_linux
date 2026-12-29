# 배포 후 전체 회귀 및 일반 웹 실기: 변경된 normal 크기의 실제 렌더링 증명

- 현재 Desktop 운영 커밋: `a5eb6df1309526988d09d284a7e0a0f5c0a91e6a` (PR #104)
- 해당 소스 tree: `486b84f057c1cbd1845bc728f5672b437feef23d`
- 검수 일자: 2026-12-29 KST
- 이전 실제 검수: [9e4d03d 배포 후 전체 회귀 및 두 방 전환](test_2026-12-29_9e4d03d_live.md)
- 수정 전 로컬 검수: [e4a9f6d normal redraw 보완](test_2026-12-29_e4a9f6d.md)
- 개인 방 이름/내용/검색어/기기 및 세션 식별자 대신 test room A/B만 표기.

## 배포 결과

| 대상 | 현재 소스 | 릴리스 | 결과 |
|---|---|---|---|
| Desktop/Wine | `a5eb6df` | `e7e4f19f3f32e94f` | 재배포 성공 |
| Gateway API | `9e4d03d` | `ac6e3153e889293d` | 기존 유지 |
| Web | `9e4d03d` | `3011da43292e01f3` | 기존 유지 |
| Viewer | `90d1d57` | `42a9d3ea749a274e` | 기존 유지 |

이번 변경은 Desktop의 창 모드/말풍선 렌더 검증 Python과 테스트/문서뿐이고 API 라우팅·인증·응답 계약, Web·Qt/native 소스는 바뀌지 않았다. 해당 범위에 맞게 Desktop만 재배포했다. 플러그인에서 각 실제 운영 소스/릴리스 확인 후, 별도 clean checkout의 HEAD/tree가 새 Desktop 운영 버전과 완전히 일치하는 상태에서 전체 테스트를 재실행했다.

## 배포 후 전체 자동 회귀

| 항목 | 결과 |
|---|---|
| Python 전체 | 1,530 실행, 1,528 통과 + 기존 skip 2 (58.853초) |
| Python 집중(창 모드·redraw·즐겨찾기·검색) | 124/124 통과 |
| JavaScript 전체 | 274/274 통과 |
| localhost Web + host | 22/22 통과 |
| Qt6.8.3 Release 새 빌드/offscreen CTest | 43/43 통과, 실패 및 skip 0 |
| Native Windows x64 strict 컴파일 | PE32+ x86-64, `-std=c++17 -O2 -Wall -Wextra -Werror` 통과 |
| Web 빌드 및 source/dist/공개 응답 | byte 및 SHA 일치 |

합성 회귀는 기존 최대화 실패 의미를 유지하고, 독립 native root/identity/actual geometry 검증이 일치하는 변경된 normal 크기에 한해서만 동일 창의 read-only 렌더링 증거를 확인하는 조건을 포함한다. 변경된 모드가 아니라 두 연속 실제 화면의 동일한 말풍선 윤곽만 렌더 성공의 근거다. 동작 재시도나 추가 네이티브 제어 없이 진행한다. 자동 회귀는 실제 등록 브라우저 검수와 별개이며 메시지를 전송하지 않았다.

## 배포 후 공개 read-only smoke

| 대상 | 관측 |
|---|---|
| Health | HTTP 200 status ok. 초기 runtime launching/client_ready false, 이후 HTTP 200 runtime process_running 재확인. 실제 로그인은 별도 브라우저 검수 |
| HTML | HTTP 200, 501,545 bytes, 운영 및 source/dist 정확히 같음 |
| 기기 등록 스크립트 | HTTP 200, 2,032 bytes, 운영 및 source/dist 정확히 같음 |
| 미등록 GET /v1/desktop-app/favorites | HTTP 401 app_device_grant_required, 즐겨찾기 데이터 미노출 |

- HTML SHA256: `39d630756be24ee043f7f4e8733fc34a7d972cbfd2c22989651b3da1947b670d`
- 스크립트 SHA256: `ce973d93be3e0e68ca7e6b6e492bcf397ae6b63729871cf5609ffddea187999b`

## 실제 등록 웹 / Wine

| 검수 단계 | 결과 | 실제 관측 |
|---|---|---|
| 등록 브라우저 접속 즉시 즐겨찾기 | 통과 | 저장 3개, recent 0개 상태에서 나타남. 초기 목록 수동 refresh 미실행 |
| 로그인 및 즐겨찾기 선택 가능 | 통과 | 카카오톡 로그인 확인 후 실제 선택 가능 |
| 방 A 최초 검색 및 별도 창 열기 | 통과 | 6행→정확 후보 1행, 별도 확인, native physical doubleclick 및 foreground 검증 |
| 방 A 최초 렌더 / 정리 / 일반 웹 열기 | 통과 | 1264×784 covering을 native restore로 853×600 normal, `requested_mode_confirmed:true`, detected_shapes 1. 소유 검색어 relocated clear 및 native 재활성화. `favorite_confirm_visible opened complete verified`, 읽기 전용 |
| 방 A 화면 말풍선 내용 | 부분 확인 | 일반 웹 2행 표시. Native parent_rows count2 read0 unresolved_text2, 사진 1 / provider_conflict 1; 안정된 새 frame에서도 같은 결과. **표시 행 2개를 텍스트 읽기 2개로 계산하지 않음.** |
| 방 B 최초 검색 / 다행 후보 | 통과 | 직전 A caret 소유권 회복 `wine_native_search_departed_point`, 5행 exact0→2행 exact1 different1 unknown0, 전체 visible 증거 및 명시 후보 확인 통과 |
| 방 B 최초 별도 창 열기 | 통과 | native preflight/ACK/실제 physical doubleclick 및 `row_open_room_foreground_verified` |
| **방 B 최초 normal-mode 렌더 회귀** | **통과** | 최초 normal 853×600, flat_blue. Native maximize ACK1, 최종 normal 861×634. 공개 요청 모드는 여전히 `state:blocked, mode:normal, reason:window_maximize_not_applied`; 새 `render_resize_verified:true`. Redraw `resize_confirmed:true, requested_mode_confirmed:false, resize_observation:same_room_changed_normal, surface:detected_shapes, count:8, reason:detected_shapes` 확인 |
| **방 B 최초 일반 웹 열기 / 말풍선** | **통과** | 검색어 소유권 확인 및 clear, native 재활성화, `favorite_confirm_visible opened complete verified`. 일반 웹 바로 9/9 읽기, unresolved_text0, frame_stable True. 두 번째 열기 또는 개발자모드 우회 불필요 |
| 기존 열린 두 방 A→B→A→B 전환 | **통과 4/4** | 일반 웹 제목 정확, 말풍선 표시 행 2, 9, 2, 9개; 각 6.0~6.9초. Native exact same-owner activate/raise ACK 및 `existing_window_verified pinned read_only`, `favorite_reactivated complete verified` 확인. 추가 검색/새 창 열기 없음 |
| 최종 화면 및 창 | 통과 | 마지막 B 정확 제목/말풍선 9개, 전송 비활성. 두 별도 방 창 유지 |

**이번 수정의 실제 재현 경로 통과:** 이전 운영에서 853×600→861×634 변경 후 요청한 최대화 모드 미확인만 이유로 B 신규 방 게시가 중단됐었다. 이번에는 동일 조건에서 실제 동일 창 normal-size 변경 증거와 렌더링이 검증되고, 필요한 검색 정리를 마친 후 정상적으로 첫 B 일반 웹에 9/9를 표시했다. 기존 공개 최대화 성공 조건은 완화하지 않았다.

마지막 두 쌍의 직접 전환 로그 관측에서 A는 두 이미지·텍스트 구조 행을 표시했으나 A의 native 본문 읽기는 count 2 / read 0 / unresolved_text 2로 유지됐고, 재시도 frame_stable True에도 사진 1개와 부모·자식 provider 불일치 1개(부모 Name과 자식 Value 비교가 일치하지 않음)를 그대로 기록했다. B는 9/9, unresolved_text 0, frame_stable True. 따라서 **두 방 창 활성화/전환 4/4와 B 최초 열기 렌더 문제 해결은 성공**이며 A의 현재 두 행에 대한 정확한 텍스트 추출은 미확인/별도 한계다. 과거 화면의 A 8개와 동일한 표시 범위라고 단정하지 않는다. 읽기 전용 상태/보호조건을 유지하며 이 보고서에는 메시지 내용을 기록하지 않았다.

추가 검색 또는 조작 없이 현 상태를 유지한다. 사진/본문 provider 충돌은 별도 이슈로 남기며 이 검수에서 다시 수정·배포하지 않았다.

실제 메시지 전송/개별 창 닫기는 검수 범위에 포함하지 않는다.
