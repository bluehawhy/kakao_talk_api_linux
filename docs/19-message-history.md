# 별도 메시지 아카이브 (레거시 보존 참고)

기준: 2026-12-29, main `7a38dd9`. 현재 일반 웹과 Qt의 [대화 조회](desktop-app.md)는 인증된 선택 방에서 화면에 현재 보이는 UIA 말풍선만 읽습니다. 지속적인 전체 대화 내역 DB 동기화 기능과 다릅니다. 사진/파일/영상의 별도 서버 보관함도 이전 OCR 메시지 아카이브와 별개입니다.

## 현재 운영 경계

과거 OCR로 읽은 대화 내역을 저장/조회하는 handler와 DB는 호환 및 보존 목적으로 코드에 남아 있습니다. 일반 등록 기기의 app route와 등록 브라우저 개발자 허용 경로에 해당 DB 접근 권한을 부여하지 않습니다. 따라서 공개 Gateway의 기존 `/v1/desktop/chat-history/*` 및 `/v1/desktop/chat-ocr`는 일반/개발자 경로로 열리지 않습니다. 또한 기존 OCR 신규 동기화·검토 저장 handler는 관리 컨테이너에서 `require_legacy_ocr()`에 의해 `uia_only_ocr_disabled`로 차단됩니다. 페이지 로딩·DB 조회·알림 수신으로 자동 동기화하지 않습니다.

| 과거 handler | 역할 및 현 상태 |
| --- | --- |
| `POST /v1/desktop/chat-history/sync` | 명시적 방·UUID·읽음 동의로 OCR 동기화하던 경로. 현재 신규 OCR 저장 차단 |
| `GET /v1/desktop/chat-history/{request_id}` | 이전 저장 작업 상태 조회용 handler. 공개 일반 경로 아님 |
| `POST /v1/desktop/chat-history/latest` | DB 내 이전 저장된 수신 메시지 조회 handler. 공개 일반/개발자 경로 아님 |
| `POST /v1/desktop/chat-ocr`, `/v1/desktop/chat-history/reviewed/save` | 검토 티켓 기반 OCR 후보/사용자 확인 저장. 현재 운영 OCR 차단 |
| `POST /v1/desktop/chat-history/reviewed/page` | 이전 자기 방 검토 보관함 페이지 조회용 handler. 공개 일반 경로 아님 |

기존 개발자 `current-action` 에서 `read`/`archive`는 별도 제한됩니다. 옛 viewer Bearer만으로 이 보관함을 읽거나 새로 저장할 수 있다고 가정하지 않습니다. 공개 auth 정책 및 경로를 완화하거나 이전 API를 현재 일반 메시지 읽기로 사용하지 않습니다.

## 저장 기록의 의미

기존 DB `/data/wine/.kakao-received-history-v1/received.sqlite3`에는 과거 명시적으로 저장한 수신 메시지, 관측 시각·OCR 신뢰도 등, 별도 자기 방의 사람이 확인한 기존 발신 메시지가 있을 수 있습니다. 기준 메시지 위치/중복/스크롤 증명 등으로 제한된 OCR 저장은 원본 메시지 전체 또는 발신 시각 보장이 아닙니다. 동일 이름의 방을 영구적으로 식별하거나 그룹 발신자를 추정하지 않습니다. 빈 곳을 임의로 메우지 않으며 DB와 관련 사용자 자료는 서버 운영 범위 안에서 보존합니다. 이 문서 갱신에서 기존 DB를 조회하거나 데이터를 새로 수집/삭제하지 않았습니다.

현재 저장소의 구분은 [데이터베이스](03-database.md), 현재 UIA 원문 읽기와 OCR 차단은 [운영 UIA 기준](20-uia-only-actions.md), 과거 알림 저장은 [알림 미리보기](17-notification-previews.md)를 참조하세요.
