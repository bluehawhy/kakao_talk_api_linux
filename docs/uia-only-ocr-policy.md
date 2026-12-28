# UIA-only 운영 정책

운영 관리 컨테이너와 공개 HTTP 처리 및 지연 탭 작업은 **UIA-only**입니다. `app/runtime/ocr_policy.py`의 `automated_uia_only` 및 managed-container 검사를 사용합니다. OCR 알고리즘·엔진은 과거 합성/오프라인 회귀 검수용으로 보존됩니다. 운영 정상 동작이나 UIA 실패 시 OCR fallback으로 호출하지 않습니다.

- 기존 OCR 캡처·클릭·시각 검색 검토·OCR 대화 저장·스크롤 저장·OCR 설치 자동 클릭은 UIA-only에서 `uia_only_ocr_disabled`(409)로 OCR 실행/화면 조작 전에 차단됩니다. 새 Gateway/등록 개발자 권한의 allowlist가 옛 경로를 먼저 거절하면 403 등 별도 인증/범위 오류가 발생할 수 있습니다.
- UIA가 제공한 원문, 안전한 가시 말풍선·부모 구조, 실제 방향·시각과 readonly provider 증거를 독립 검증합니다. 읽기와 클릭/입력/전송 권한을 구분합니다. 불확실한 Name/Value/Text·날짜·발신 방향이나 링크/사진 본문은 추정하지 않습니다. UIA가 제공하지 않았다고 메시지가 없다고 단정하지 않습니다.
- 현재 화면과 UIA 원문·요소의 캡처는 별도 진단용입니다. 운영자는 화면을 육안으로 대조할 수 있으나 OCR을 실행하거나 비밀번호를 노출하지 않습니다. UIA 원문 불일치와 단순 화면 갱신을 구별합니다.
- 기존 저장 기록은 본 변경으로 삭제하지 않습니다. 옛 자동 OCR 알림 수집기는 일시 중단되어 있으며 구조적 팝업 진단과 보존 정책은 이어집니다. 신규 등록 개발자 권한은 별도 저장 대화 아카이브의 조회/저장을 허용하지 않습니다. OCR 설치 자동 진행이 막혀도 설치 완료로 위장하지 않습니다.
- `tests/runtime/test_ocr_policy.py`는 실제 OCR subprocess/capture/설치 클릭 전 차단과 HTTP 및 지연 작업의 정책 유지, 기존 notice/history collector 정지를 검증합니다. `tests/ocr/test_chat_ocr.py`의 OCR 시험은 운영 테스트가 아닌 합성 오프라인 fixture입니다.

실기기 테스트는 [현재 검수 계획](05-testing.md)과 [실제 화면 검수](11-desktop-acceptance.md)를 따릅니다. 입력만 검수하면 전송을 실행하지 않으며, 전송은 해당 회차의 명시 승인과 정확한 새 outgoing 확인이 필요합니다. 실제 UIA/말풍선 원문, 계정, 등록 토큰, 사적인 캡처는 공개 기록에 포함하지 않습니다.
