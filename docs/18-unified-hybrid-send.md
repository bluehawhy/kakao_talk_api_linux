# 공통 채팅방 열기·입력·전송 (현재 UIA-only)

기준: 2026-12-29, 일반 웹 원클릭 서버 전송 및 기존 Qt 단계별 호환. 과거 파일명 unified-hybrid-send의 하이브리드/OCR 설명을 현재 운영 경계로 갱신했습니다. 일반 웹/Qt는 같은 Desktop의 검증된 현재 방 및 작성란 서비스를 사용합니다. 실제 카카오톡 내부 방 ID/공식 전송 API를 사용하는 것이 아닙니다.

## 일반 앱의 순서

1. 유효한 기기 등록과 현재 앱 세션을 검증합니다. 웹은 새로고침 시 자동 연결하고, 실제 카카오톡 계정 로그인과 창의 존재는 구분합니다. 현재 로그인 증명이 불분명하면 연결 중 이미 표시된 목록과 대화를 읽기 전용으로 유지하고 이전 티켓을 잠급니다. 새 조작은 잠그며 복구 후 목록/방을 다시 확인합니다.
2. `GET /v1/desktop-app/rooms`는 현재 실제 UIA 채팅 목록에서 증명한 최대 5개 및 서버 공용 즐겨찾기를 반환합니다. 자동 목록 조회는 하지 않습니다. 명시 목록 새로고침 `POST /v1/desktop-app/rooms/refresh {}`로 정확한 메인 창을 상단 활성화 후 조회하고, GET은 이미 활성 메인 읽기만 제공합니다. 다른 창 위에 있을 때 자동 활성화하지 않습니다.
3. 사용자가 최근 행 또는 즐겨찾기를 명시 선택하면 `POST /v1/desktop-app/rooms`의 해당 action으로 실제 열린 창을 확인합니다. 이전 동일 행과 새 snapshot의 제목·정확한 raw Name/필요한 위치·역할·소유권이 일치하고 현재 유일성이 유지될 때만 선택합니다. 다른 행 갱신은 해당 목표 행이 독립 검증되면 허용할 수 있으나, 현재 목표 자체 변경·모호한 동명·누락은 명시 재확인/차단합니다. 즐겨찾기 제목 클릭은 별도의 명시 검색·후보 확인·검색어 정리·목록 갱신·원래 방 재활성화 절차를 사용합니다. 저장분을 이름만으로 실제 방의 영구 ID에 결합하지 않습니다. [검색 흐름](favorite-search.md).
4. `GET /v1/desktop-app/room?room_id=…`는 현재 선택된 동일 실제 방의 보이는 말풍선만 확인합니다. 다른 방을 누르거나 과거 메시지를 수집하지 않습니다. UIA 원문을 분리할 수 없는 경우 명시 미확인/검증된 raw parent 원문으로 구분합니다.
5. 웹/Qt에서 512자 이내의 문구를 구성합니다. CRLF는 LF로 정규화하고, 단독 CR·제어문자·공백만 있는 문구는 거부합니다. 웹 Enter는 줄바꿈입니다. 서버 작성란과 브라우저 입력값은 별개입니다.
6. **일반 웹 원클릭 전송**: 명시 전송 버튼은 `POST /v1/desktop-app/send-flow` 하나(`room_id,text,request_id:UUID4`)만 보내며 서버가 먼저 ID를 영속 예약합니다. 접수 HTTP202는 발송 성공이 아닙니다. 서버가 실제 빈 작성란, 정확한 활성 방/포커스가 증명된 경우에만 Win32 Unicode 키 또는 동일 영역의 검증된 multiline writer로 한 번 입력합니다. 독립 Value/Text 원문과 비교하고 기존 초안을 덮어쓰지 않습니다.
7. 서버는 실제 동일 원문, 키보드 포커스, UIA 버튼, 현재 방 소유권, 이전 발신 순서 및 중복 원장을 새로 검증하고 native helper 이벤트 직전에 정확한 본문을 다시 확인합니다. 이전 발신/초안 검증 불가하면 차단합니다. 실제 native 호출은 한 번뿐입니다. 최초 실행 전의 확실한 plan 거부일 때 동일 방·초안·발신 앵커를 다시 증명하고 제한적 새 계획을 할 수 있지만, 실행 이후 미초기화/늦은 말풍선만으로 재클릭하지 않습니다.
8. `GET /v1/desktop-app/send-flow/{request_id}`에서 고정 단계/상태와 두 boolean의 확인 결과를 조회합니다. **같은 작성란 실제 빈 값과 이전 앵커 대비 새 마지막 발신 원문 정확 일치**가 동시에 확인될 때만 웹 작성 내용 제거/대화 갱신을 수행합니다. 미확정·404/timeout에서는 기존 문구·ID를 보존하고 같은 ID 조회만 합니다.
9. **기존 Qt 및 호환**: 명시 입력 확인 `POST /v1/desktop-app/action` action=draft → 별도 확인된 `action=send` (같은 room_id/text 및 새 request_id) → `GET /v1/desktop-app/send/{request_id}`. 새 웹 flow와 동일 UUID namespace의 발송 기록을 사용하며 기존 staged API/사진 경로는 제거하지 않았습니다.
10. `delivery_verified:false`는 실제 상대 기기 도착·읽음 증거가 없음을 뜻합니다. [원클릭 상세명세](22-server-send-flow.md).

### 전송 버튼 및 결과 증명

실제 전송 버튼은 정확한 Name/role/활성 상태와 독립 소유권으로 검증합니다. 실행 방식은 `uia`(Invoke), UIA Legacy의 명시 DefaultAction(`uia_legacy`), 유일한 실제 UIA 전송 버튼과 검증된 정확한 소유 영역의 중심 클릭(`uia_point`) 순으로 계획합니다. 다른 버튼/인접 옵션/다른 창/경합/모호한 후보는 차단합니다. 선택한 방식이 불확실해지면 다른 방식으로 재시도하지 않습니다.

| 상태 예시 | 의미 |
| --- | --- |
| `draft_verified` | 서버 작성란이 정확히 일치, 아직 전송하지 않음 |
| `blocked` | 검증 단계에서 차단된 요청. 원장/상태를 확인; 기존 작성란을 임의 덮어쓰지 않음 |
| `dispatch_unknown`, `dispatched_unconfirmed` | 한 번의 실행 시도 결과/표시 미확인. 조회만, 자동 재전송 없음 |
| `outgoing_bubble_verified` | 동일 방의 새 발신 말풍선 증명. 상대방 수신/읽음은 확인되지 않으며 응답 `delivery_verified=false` |
| `current_draft_unverified_*`, `current_send_button_unverified`, `send_history_text_unverified` | 빈 값/미제공/원문/포커스/위치/버튼/최근 발신 증명 실패를 분리. 화면과 상태를 확인 후 명시적으로 새 검수 |
| `app_room_list_changed`, `app_room_changed` | 대상 증거가 갱신되지 않았거나 실제 방이 바뀜. 목록/방을 다시 확인 |

브라우저는 입력/전송이 진행되는 동안 중복 클릭을 잠그며, 웹 입력 text·정확한 서버 작성란·pending receipt를 구분합니다. 동일한 활성 방의 실제 빈 작성란 등 명시 증거를 통해 복구 가능한 경우만 이전 입력 단계 잠금을 해제합니다. 개발자 경로의 이전 요청 복구(`/v1/desktop/chat-send/recover-pending`)는 미확정 발송 기록을 임의 삭제하거나 재전송하는 기능이 아닙니다.

## 창 위치 및 복합 말풍선

`current_chat.py`, `room_send_button.py`, `strict_send_proof.py`, `hybrid_room.py`, `visible_bubbles.py`가 동일 HWND/XID·PID·포커스와 콘텐츠 증거를 각각 확인합니다. 화면 최대화로 실제 Edit가 X11 영역을 벗어나면 검증된 동일 방만 정상 영역의 큰 크기로 맞추고 다시 읽습니다. 이전 좌표 또는 다른 창을 재사용하지 않습니다. 읽기 전용 UIA의 보이는 부분/부모 Name/링크 카드/사진 미리보기는 엄격한 전송 증명으로 승격하지 않습니다.

## 개발자 경로 및 기존 하이브리드 호환

등록 브라우저의 별도 개발자 권한은 현재 방 열기·최대화·draft/send 등 명시된 동작(`POST /v1/desktop/chat-send/current-action`) 및 승인된 개별 진단만 허용합니다. 방 선택과 검색은 별개이며 검색 결과 수와 정확한 방 제목/실제 창을 다시 확인합니다. 창을 연 후 확인된 `room_kind`만 제공하고, 종류가 불명확하면 `unknown`입니다. 방 제목·참여 인원으로 종류나 내부 ID를 추정하지 않습니다. 과거 `open-review` 등의 OCR 이미지 검토 handler는 남아 있으나 OCR 의존 경로는 관리 컨테이너에서 `uia_only_ocr_disabled`로 막힙니다. 과거 OCR/붙여넣기/Enter 자동 전송 설명은 현재 일반 웹 동작이 아닙니다. 오직 [UIA-only 정책](uia-only-ocr-policy.md)의 증명을 사용합니다.

사진 첨부는 텍스트와 별도의 `POST /v1/desktop-app/photo` 경로이며, 파일 선택 UI와 현재 방의 정확한 증명·원장을 사용합니다. 사진 선택/파일 대화상자 제출은 새 사진 발신의 확정이 아닙니다. 세부 사진 및 서버 보관함은 [현재 API](02-api.md)와 [일반 앱 사용](desktop-app.md)에서 설명합니다.

로그는 고정 단계·실패 코드(`KAKAO_CURRENT_DRAFT`, `KAKAO_CURRENT_SEND`, `KAKAO_CURRENT_CHAT_ACTION` 등)와 증거 종류를 남기고 원문·실제 방 이름·인증값은 남기지 않습니다.
