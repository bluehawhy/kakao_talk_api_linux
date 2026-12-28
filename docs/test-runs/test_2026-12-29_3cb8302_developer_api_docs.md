# 2026-12-29 — 공개 개발자 API 호출 계약 및 문서 검수

- 기준 main: `3cb8302c03c8fca7a0239a3bf74989215c41c08a`
- 문서 전용 변경: [README](../../README.md), [API](../02-api.md#개발자-및-등록-화면-연결), [창 제어](../07-desktop-control.md), [UIA-only](../20-uia-only-actions.md). 기존 역사 검수 기록과 제품 소스·설정·운영 배포는 변경하지 않았습니다.

## 확인한 내용

- 공개 Gateway의 개발자 허용 목록과 Desktop 실제 route/method, Pydantic 요청 모델과 단계별 불필요한/필수 필드 조건, 작동 handler의 고정 상태·오류를 대조했습니다.
- 51개 정적 method/path 허용 쌍의 문서 언급을 확인했습니다. 목록의 GET `/v1/desktop/chat-send/accessibility/names`는 Desktop 실제 GET 구현이 없는 예외입니다. POST+query가 실제 호출입니다. 동적 tab-job 및 UUID 요청 조회, 등록 화면의 공개 WS 경로도 별도로 확인했습니다.
- 일반 좌표 클릭·임의 키 API가 아니라 활성 창·UIA 번호 ticket·정확한 포커스와 소유권이 검증된 mouse/keyboard 행동, 검색 Edit 및 작성란 직접 입력만 지원하는 점을 명시했습니다. `/v1/desktop/click` OCR 설치 경로, 이전 검색 키 진단 stage 및 구 OCR 방 리뷰는 운영 UIA-only에서 차단됨을 분리했습니다.
- 현재 방/strict direct 및 사람 확인 caret, 무전송 숫자 QA, 설치/실행과 보호된 수동 화면, 독립 일반 멀티라인/사진/보관함 계약과 등록 웹 제한을 구분했습니다. 문서에는 실제 방 이름·발화·인증 토큰·개인 운영 도메인을 추가하지 않았습니다.

## 검수 결과

| 검수 | 결과 |
| --- | --- |
| allowlist/route AST 비교 | 51/51 정적 허용 항목 문서 언급. 실제 GET names 미구현 단일 예외를 명시 |
| JSON 예시 구문 | 8/8 parse 성공, 예시를 실제 서버에 제출하지 않음 |
| Markdown 링크 | 변경 API/창/UIA 및 README/보고서의 로컬 참조 확인 |
| 기존 관련 Python 합성 단위·HTTP 테스트 | 155/155 통과 (3.581초) |
| 제품 소스 비교 및 git diff --check | 제품/배포 설정 0 변경, 공백 오류 0 |
| 실제 환경 | 문서 요청만 수행. 실제 운영 계정, HTTP 행동 요청, 창 조작, 사진/메시지 전송, 설치/실행 등 운영 기능 검수 없음 |

합성 테스트 범위: 등록 개발자 HTTP 권한·일반/검수 HTTP·draft QA·UIA 번호 행동 및 navigation·검색 결과와 UIA 트리·작성란 공급자 진단·LIVE 검색·입력 비교·비동기 검수·strict direct·reviewed caret. 제품 엔드포인트는 기존 코드 그대로이며 실제 Wine/Kakao 공급자 및 수신/읽음 확인을 새로 주장하지 않습니다.
