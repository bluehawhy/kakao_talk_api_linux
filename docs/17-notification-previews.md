# 알림 미리보기 저장 (운영 중 OCR 본문 수집 중지)

기준: 2026-12-29, main `7a38dd9`. 일반 앱은 [최근 채팅 최대 5개와 현재 UIA 말풍선](desktop-app.md)을 제공합니다. 이 알림 아카이브는 과거 PC 알림창을 읽음 처리 없이 관찰하던 별도 시험 기능입니다. 일반 웹의 실시간 메시지 수신, 대화 전체 내역, 사진/파일 보관함과 다릅니다.

## 최신 운영 상태

`app/main.py:start_notice_archive()`는 컨테이너 관리 모드에서 기존 알림 저장소의 보존 관리와 선택적 **구조적 알림창 관찰**을 유지하지만, 새 본문 OCR 수집기와 알림 목록 OCR 수집기를 시작하지 않습니다.

- `GET /v1/desktop/notification-previews`는 등록 브라우저 개발자 권한의 허용 경로입니다. 기존에 저장한 항목을 읽을 수 있는 경우에도 collector는 `state=paused`, `reason=uia_only_ocr_disabled`, `body_state=uia_unavailable`, `stored_new_preview=false`로 보고합니다.
- `KAKAO_NOTICE_WATCH_ENABLED=1`이면 구조상 알림 후보의 창 종류·앱 소유 여부·크기 등의 메타데이터를 관찰할 수 있습니다. 알림 후보가 확인됐다고 해서 메시지 수신, 본문 저장 또는 읽음 상태가 확인된 것은 아닙니다.
- 기존 수동 probe `POST /v1/desktop/notification-previews/probe` handler는 남아 있지만 현재 Gateway 등록 개발자 허용 POST 목록에 없으므로 일반 공개 호출 경로가 아닙니다.
- 일반 운영에서 OCR을 켜는 대체 경로로 예전 환경변수를 사용하지 않습니다. [UIA-only 정책](uia-only-ocr-policy.md)이 우선합니다.

## 과거 합성/격리 테스트 참고

`app/history/notice_archive.py`, `app/history/wine_list_previews.py`에는 명시 프로필의 X11 별도 알림창, 빠른 배너와 실제 채팅 목록 미리보기 인식을 검수한 구현이 있습니다. 예전 `KAKAO_NOTICE_ARCHIVE_ENABLED`, `KAKAO_NOTICE_PROFILE`, `KAKAO_NOTICE_ALL_CHATS`, `KAKAO_NOTICE_LIST_ENABLED` 설정은 이 레거시 구조를 설명할 때만 참고하며, 운영 컨테이너에서 새 OCR 본문 수집을 활성화하는 방법이 아닙니다.

별도 아카이브는 기존 관찰 시각과 미리보기, 보존 7일/5,000건 조건을 사용합니다. 이미지 원본·전체 대화 내역의 수신 완료를 증명하지 않습니다. 동일 화면·동일 문구 반복, 팝업이 생략된 알림, 짧은 노출과 묶음으로 누락 가능성이 있는 시험 기능입니다. 과거 미리보기 및 DB 결과를 새 메시지의 실제 원문 또는 발신 시각으로 간주하지 않습니다.

실제 알림 수집을 재개하려면 지원되는 UIA 공급자, 소유권, 개인정보 보존 범위와 별도 사용자 동의를 먼저 확인하고 새 검수 기록을 작성해야 합니다.
