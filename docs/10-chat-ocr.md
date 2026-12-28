# 말풍선 OCR: 과거 진단 기록 및 현재 정책

**현재 운영은 UIA-only입니다.** 이 문서의 OCR 후보 읽기는 과거 별도 진단 설계 및 합성 단위 테스트에 대한 설명입니다. 사용자용 채팅 읽기·작성란 확인·전송, 설치/검색 자동화의 실환경 보완 수단으로 사용하지 않습니다.

## 현재 읽기 및 진단

1. 등록된 기기로 일반 앱의 최근 채팅(최대 5개)에서 확인된 대상 방을 명시적으로 선택합니다.
2. `GET /v1/desktop-app/room?room_id=...`의 동일 활성 방 증거 및 가시 UIA 원문을 확인합니다. 개발자 도구에서 현재 창의 UIA 원본·비교 및 가시 말풍선 조회를 사용할 수 있습니다.
3. UIA Name/Value/TextPattern, readonly Edit, 부모 컨테이너와 타임스탬프·방향 등의 제공 근거를 구분합니다. `read`/부분 읽기/미제공·충돌·미분류를 구별하며, 날짜·시각·카드의 본문을 추정하지 않습니다. 이미지/링크 카드와 텍스트는 검증된 구조에서 구분합니다.
4. 일반 화면과 UIA 위치도, 원본 캡처를 독립 육안 대조할 수 있습니다. 이 작업은 OCR 실행이 아니며, UIA 미제공을 OCR이나 임의 문자열로 대체하지 않습니다. 검수 목적의 캡처에서 비밀번호 마스킹 정책을 유지합니다.

## 과거 OCR 설계 (운영 미지원)

`app/ocr/chat_ocr.py` 및 `tests/ocr/test_chat_ocr.py`는 과거 밝은 테마 말풍선의 색상 영역, OCR 후보·side·좌표, 신뢰도, 동일 창/세션/영역 비교 규칙을 검수하는 합성 fixture를 보존합니다.

- 과거 후보 상태는 `baseline`, `unchanged`, `appended`, `uncertain`을 구분했습니다. 같은 순서의 끝부분이 추가로 보인 상태도 새로 도착한 메시지·읽음·전송 성공을 의미하지 않습니다.
- `POST /v1/desktop/chat-ocr`, 기존 OCR 읽기·클릭·영역 선택·OCR 기반 검토 저장·스크롤 병합 저장 경로는 현재 등록 개발자 권한에서 제외되거나 UIA-only 정책에서 차단됩니다. 인증과 경로가 통과한 legacy handler가 OCR을 요청하면 `uia_only_ocr_disabled` (409)으로 거절하며, 공개 Gateway 단계에서는 먼저 403 등 접근 거절이 나올 수 있습니다.
- 기존 저장 기록은 임의 삭제하지 않으며 새로운 등록 개발자 권한은 별도 저장 대화 아카이브의 조회·저장을 제공하지 않습니다. 이전 후보·화면·본문·토큰을 공개 로그나 테스트 보고서에 남기지 않습니다.

## 회귀 검수

```sh
python -m unittest discover -s tests -p 'test_chat_ocr.py'
python -m unittest discover -s tests -p 'test_ocr_policy.py'
python -m unittest discover -s tests -p 'test_visible_bubbles.py'
```

첫 명령은 합성 후보·반복/역스크롤·창 바인딩(환경에 따라 합성 영문 Tesseract 시험 포함)의 과거 알고리즘 회귀입니다. 실제 카카오톡 스킨 또는 한글 OCR 인식률의 최신 실사용 검수는 아닙니다. 두 번째는 UIA-only에서 OCR 엔진·subprocess·OCR 설치 클릭을 실행하기 전에 멈추는 정책을 검수합니다. 세 번째는 기존 합성 구조/말풍선 회귀이며, 현재 실웹의 provider 정확성은 독립 증거로 평가합니다. 운영 테스트는 [현재 검수 계획](05-testing.md)만 따릅니다.
