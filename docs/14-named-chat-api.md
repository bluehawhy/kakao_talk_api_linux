# 특정 이름의 기존 대화창 열기·검수·전송

이 API는 Kakao 공식 채팅방 API가 아니라 관리 중인 PC 앱을 조작하는 **컨테이너 내부 전용** 기능입니다. `127.0.0.1:8100`의 데스크톱 컨테이너와 기존 관리용 Bearer 인증이 필요합니다. 공개 게이트웨이에서는 `/internal/`이 차단됩니다. 웹 뷰어, 웹 로그인 세션, MCP는 호출에 사용하지 않습니다.

## 순서

1. 관리자가 동의받고 검증한 대상 방의 정확한 창 제목만 `KAKAO_ALLOWED_CHAT_NAMES` JSON 배열에 넣습니다. 기본값은 빈 목록입니다.
2. 이미 한 번 생성된 카카오톡 대화창에서 `POST /internal/v1/chat/open`으로 `{"name":"정확한 제목"}`을 요청하면, 같은 제목의 카카오톡 창이 하나일 때에만 앞으로 엽니다. 닫힌 방은 [등록된 검색 결과 경로](15-closed-chat-search.md)가 있을 때만 다시 열 수 있습니다. 이름은 카카오의 안정적인 방 식별자가 아닙니다.
3. 운영자가 해당 대화방과 빈 작성란에 놓인 커서를 확인한 뒤, 같은 데스크톱 컨테이너에서 그 창을 1회 지정합니다. 코드 유효 시간은 3분입니다.

   ```sh
   python -m app.handler.named_chat --name "$ROOM_TITLE" --window-id "$WINDOW_ID" --confirm-bound-chat
   ```

4. `POST /internal/v1/chat/prepare`: `request_id`(UUID v4), `name`, `text`, `arm`을 보냅니다. 한 줄만 지원합니다. 방·포커스·프로세스가 바뀌지 않았고 같은 한글 초안을 작성란에서 되읽었을 때에만 `draft_verified`와 90초짜리 `ticket`을 줍니다.
5. `POST /internal/v1/chat/send`: 같은 `request_id`·`name`·`text`와 `ticket`을 보냅니다. 승인한 초안과 현재 앱의 작성란을 다시 비교하고, 창이 여전히 하나이며 포커스·프로세스가 같은지 확인한 뒤 Enter를 1회 시도합니다.
6. 타임아웃 때는 `GET /internal/v1/chat/requests/{request_id}`로 조회하세요. 내용을 보내기 전에 요청 ID를 디스크에 먼저 기록합니다. 동일 ID의 재호출과 서버 재시작이 두 번째 전송을 만들지 않습니다. 임의로 새 요청 ID를 만들어 재시도하지 마세요.

| 상태 | 의미 / 다음 행동 |
| --- | --- |
| `room_not_found` / `room_ambiguous` | 보이는 창이 없거나 동명 후보가 있습니다. 동명 후보이면 검색으로 우회하지 않습니다. |
| `closed_room_not_enrolled` / `search_results_changed` | 닫힌 방에 유효한 등록이 없거나 검색 결과 화면이 달라졌습니다. 선택하거나 전송하지 않습니다. |
| `chat_not_allowed` / `allowlist_invalid` | 대상 미등록 또는 설정 형식 오류. 허용 목록을 확인합니다. |
| `draft_blocked_or_unconfirmed` / `desktop_blocked` | 창·작성란·한글 붙여넣기 확인에 실패. 초안이 일부 들어갔을 수 있으니 먼저 화면을 확인합니다. |
| `request_id_payload_conflict` | 사용했던 ID로 다른 방 또는 다른 문구를 요청함. 조작하지 않습니다. |
| `blocked` / `preparation_lost` | 전송하지 않았거나 재시작 후 초안 승인을 복구할 수 없음. 초안을 직접 확인합니다. |
| `dispatch_unknown` | 키 전달 전후 응답이 끊겼을 수 있음. 다른 기기에서 실제 수신 확인 전에는 재시도하지 않습니다. |
| `dispatched_unconfirmed` | 전송 키는 1회 전달했습니다. 카카오 서버나 기기의 수신을 증명하지는 않습니다. |
| `request_store_unavailable` | 중복 방지 기록을 안전하게 사용할 수 없으므로 전송하지 않습니다. |

본문·방 제목·승인 코드는 DB에 저장하지 않습니다. 해시와 상태만 남깁니다. 검수하는 동안 다른 사용자가 같은 가상 데스크톱에서 방·클립보드·작성란을 조작하지 않아야 합니다. 카카오톡의 별도 수신 확인 기능과 같은 의미의 API 상태는 제공하지 않습니다.
