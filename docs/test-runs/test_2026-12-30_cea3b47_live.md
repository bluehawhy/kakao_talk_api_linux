# 2026-12-30 — cea3b47 실제 자기 채팅 전송 및 최근 목록 갱신 검수

- 운영 Desktop `cea3b47af41f57267679d444e12d99d3ad1ce65e` release `5a1c336547cf7af4`, 배포 성공 168.3초. `/data/wine` persistent mount 유지.
- API/Web는 기존 `b86bfc9`(API release `837adb9b115298e1`, Web release `4a70215325db167e`), Viewer 기존 `90d1d57` release `42a9d3ea749a274e` 유지. 이번 수정은 Desktop만 배포.
- `/healthz` HTTP200/process_running/complete/client_ready=true. 공개 Web HTTP200, SHA256 `8834a301499295b25f8fc4b5a38f1481abdd311ad412abf0718f45ccfc39bedc` 일치. 등록 없는 status POST, rooms refresh POST, favorites GET 3/3 HTTP401. 계정 로그인/실제 대화는 아래 별도 등록 웹 검수로 확인.

## 배포 이후 정확 소스 자동 검수

| 시험 | 결과 |
|---|---|
| Python 전체 | 1618 PASS + 기존2 SKIP / 총1620 (62.088초) |
| JS 전체 | 298/298 PASS |
| localhost 관련 | 40/40 PASS |
| Qt Release/offscreen | 120/120 PASS |
| Native Windows x64 strict compile | PASS, PE32+, -Wall -Wextra -Werror |
| 격리 실제 Chromium + FastAPI | PASS (최초 fast1·fallback1, recent5, room-read2, favorite/write-link fixture, 실제 외부 요청/발신0) |

## 실제 첫 최근 채팅 목록 조회

등록 브라우저 새로고침 후 최초 recent5 제공 성공. 이번 cold Friends→Chats는 정상 fallback: 서버 initial status 2950ms; 검색 Edit reveal native Ctrl+F ACK1, 후보6 두 독립 표본, 최근5개 확인. 이후 목록 자동 갱신하지 않는 기본 정책 유지. 이전 최적화의 warm Chats 최초 recent5 실측은 [b86bfc9 검수 기록](test_2026-12-30_2998291.md) 및 [a4d91fc 실제 보고서](test_2026-12-30_a4d91fc_live.md): 브라우저 4.376초, 서버3108ms. 이번 cold fallback에 그 수치를 잘못 적용하지 않는다.

## 실제 사용자 승인 자기 방 시험 1회

2026-12-30 03:28–03:34 KST, 실제 등록 웹의 개발자 모드에서 정확 본인 채팅방 E로만 수행. 이름/시험 본문 등 개인 채팅 내용은 수록하지 않고 독립 정확 일치 여부만 기록한다.

1. **정확 본인 방 열기 PASS.** 기존 clean main에서 막혔던 경로 대신 새 native empty Edit/caret/Value 조회 사용. 초기 후보6(정확 일치0), 검색어 실제 native UIA write, 이후 정확 후보1/다른 후보0/미확인0 두 표본. 실제 native row double-click ACK1, 별도 창 foreground verified. 원래 main의 relocated owned query에 native clear verified, 같은 실제 창 native activation/return verified. `KAKAO_CURRENT_NAMED_SEARCH opened_exact visible_only self_marker 1`: 설정된 본인 이름의 실제 예약 self-marker, 같은 exact native 별도 창 증거. `ROOM_OPEN_REDRAW detected_shapes count11`; actual `room_kind unknown metadata_missing`은 독립 header 데이터 부재이지 self 종류를 추정해 부여한 것이 아니다. 이전 실제 본인 profile 확인과 이 reserved row/self-marker 증거, 현재 exact self 제목/네이티브 창을 함께 확인했다. `CURRENT_CHAT_ACTION open opened`.
2. **실제 읽기 PASS.** 독립 UIA native parent rows 11/11, unresolved_text0, frame_stable True. 시험문구가 이전 화면에 없음을 확인. backend stage main819ms, candidate12334ms, native_select10600ms, 원래 query cleanup8253ms, foreground return671ms. 합계 32677ms는 해당 서버 stage 합계이며 완전한 브라우저 체감 시간으로 주장하지 않는다.
3. **실제 빈 작성란 → 정확 시험문구 입력 PASS.** 실제 native Edit 빈 상태를 최초/키 직전 재검증하고 한번 입력, 별도 값 검증 `CURRENT_DRAFT exact_verified`, `CURRENT_CHAT_ACTION draft draft_verified`. 요청한 단일 문구 정확 일치 확인. 입력 단계 발신0.
4. **실제 단일 전송과 독립 화면 검증 PASS.** exact native draft snapshot nonempty/focus/read/exact verified, 이전 부모 outgoing different_visible, native UIA point plan/attempt/dispatched 각 **1회**. Generic developer `CURRENT_CHAT_ACTION send dispatched_unconfirmed` 자체는 전송 동작 수신만 기록하고 일반 앱 app_binding의 자동 후속 확인과 다르다. 이를 전달/발송 실패로 단정하지 않고 **재전송 없이** 동일 실제 self 창을 읽었다. 실제 UIA 11/11 읽음, 이전 화면에 없던 동일 신규 outgoing 시험문구가 **정확히 1개** 나타난 것을 독립 확인. active exact self 작성란 UIA state read, value_state empty, draft_hint none, send_enabled false. 따라서 단일 native 발신 실행 및 동일 자기 방의 새 로컬 outgoing 말풍선 확인 성공. 별도 수신/서버 전달 영수증을 검증한 것은 아니다. 일반 앱 자동 `outgoing_bubble_verified` 원장 상태로 변환하거나 허위로 집계하지 않는다.
5. **전송 뒤 명시 최근 목록 갱신 PASS.** 개발자 모드를 닫은 뒤 목록 새로고침 버튼 1회. 브라우저 5.113초, 사용자 최근 목록5개 모두 활성화. 최상단 self E(나와의 채팅) 표시와 **방금 발신한 시험문구와 정확 일치하는 최근 미리보기**, 새 시각 오전3:31 확인. 고정 서버 로그 native same-owner main activation/raise ACK1, projection5 두 표본, `KAKAO_APP_ROOMS list verified visible_rows 5 recent_rows 5`. 최근 순서와 내용이 실제 갱신됐음을 독립 검증.

**실제 발신 dispatch 1회, 재전송 0회, 타방 전송 0회.** 실기 도구가 관측한 신규 outgoing 한 개와 최근 self preview의 정확 일치로 검수 완료. 시험 본문 및 이름의 원문은 기록하지 않는다.

이전 실제 즐겨찾기 A/B 최초 열기(30.8초/약33.3초)와 기존 창 연속 네 번 전환(7.20/6.46/6.94/6.03초, 4/4) 및 B 9개/A 2개(본문 분리 미확인1)는 이전 운영 버전 `a4d91fc`의 [별도 실기 보고서](test_2026-12-30_a4d91fc_live.md) 참조. 이번 self 시험으로 A/B 본문 미확인 문제까지 해결되었다거나 동일 live 버전에서 그 네 회를 새로 수행했다고 집계하지 않는다. 이 문서 추가만 main 반영하며 운영 재배포 및 추가 발신 없음.
