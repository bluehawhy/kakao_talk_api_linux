# 이름 기반 내부 대화창 API (레거시 호환 참고)

기준: 2026-12-29, main `7a38dd9`. 일반 웹/Qt 사용자는 [등록 앱의 방 선택 및 API](02-api.md)를 이용합니다. 여기서는 기존 `app.handler.named_chat.NamedChat`와 서버 내부 검수용 allowlist/원장을 설명합니다. 등록 브라우저 또는 Qt에서 불러야 하는 API가 아니며 공개 Gateway에서는 `/internal/`을 404로 차단합니다.

## 경계 및 흐름

- Desktop 컨테이너의 정확한 루프백 요청과 관리 Bearer 인증이 필요합니다. `KAKAO_ALLOWED_CHAT_NAMES`는 운영자가 별도로 지정한 정확한 제목의 JSON 배열이며 기본 빈 목록입니다.
- `POST /internal/v1/chat/open`은 같은 제목의 실제 유일한 창만 열거나, 해당 방이 닫힌 경우 기존에 등록된 [내부 검색 경로](15-closed-chat-search.md)를 사용합니다. 동명 창이나 불명확한 대상은 차단합니다.
- 운영자의 로컬 지정 도구 `app.handler.named_chat`에서 정확한 기존 창을 별도로 검증·지정합니다. 지정 자체가 내부 방 ID 증명은 아닙니다.
- `POST /internal/v1/chat/prepare`: `request_id` UUIDv4, `name`, `text`, `arm`. 실제 빈 작성란을 한 번 입력한 뒤 정확히 되읽은 경우에만 `draft_verified` 및 90초 ticket을 반환합니다. 현재 공용 입력기는 LF 줄바꿈 정규화를 포함하나 해당 내부 경로의 실기 다중 줄 전송은 이번 검수 대상이 아닙니다.
- `POST /internal/v1/chat/send`: 동일 ID·방·본문·ticket 및 실제 작성란/포커스를 재검증하고 레거시 시험 전송 키를 최대 한 번 실행합니다. 일반 앱 UIA 버튼 경로와 구분합니다.
- `GET /internal/v1/chat/requests/{request_id}`: 상태만 조회. 저장한 ID의 재호출은 새 전송을 만들지 않습니다. 불확실한 응답에서 새 UUID를 만들어 다시 보내지 않습니다.

| 상태 | 의미 및 다음 행동 |
| --- | --- |
| `room_not_found` / `room_ambiguous` | 실제 유일 창 미확인. 동명 창이면 다른 검색으로 우회하지 않음 |
| `closed_room_not_enrolled` / `search_results_changed` | 닫힌 방의 검증된 등록 또는 화면 증거가 없음 |
| `chat_not_allowed` / `allowlist_invalid` | 내부 허용 목록/설정 실패 |
| `draft_blocked_or_unconfirmed` / `desktop_blocked` | 작성란 확인/입력 단계 실패. 일부 키가 실행됐을 수 있으므로 먼저 실제 상태 확인 |
| `request_id_already_used` / `request_id_payload_conflict` | 동일 요청 재사용/다른 payload 사용 금지 |
| `blocked` / `preparation_lost` | 전송 차단 또는 승인 복구 불가. 새 입력보다 실제 작성란과 기존 요청부터 확인 |
| `dispatch_unknown` / `dispatched_unconfirmed` | 전송 여부 또는 표시 미확인. 기존 요청 상태와 카카오톡 실제 상태 확인, 재실행 금지 |
| `request_store_unavailable` | 중복 방지 기록 사용 불가로 전송 금지 |

내부 전용 원장은 `/data/wine/.kakao-named-send-v1.sqlite3`에 요청 ID·해시·상태를 기록합니다. 원문·승인 코드는 저장하지 않습니다. 새 일반 앱 원장과 인증·방 ticket은 [현재 API/저장 설계](03-database.md), [공용 전송](18-unified-hybrid-send.md)을 참조하세요. 과거 내부 경로가 남아 있다는 사실이 최신 일반 웹과 동일한 기능/보안 검수를 마쳤다는 뜻은 아닙니다.
