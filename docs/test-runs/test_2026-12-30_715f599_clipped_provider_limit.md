# 2026-12-30 — 잘린 말풍선 UIA 공급자 한계, 운영 변경 없음

대상 운영 Desktop `715f599ede7745cbff7105dd5f7c669c657590c4`, release `099d7dc9f5df594a`. [실기 검수](test_2026-12-30_715f599_live.md) 이후 추가로 확인했다. 실제 채팅 원문과 사용자 이름은 기록하지 않는다.

- 일반 최근 C: 정확한 단체방 전체 제목으로 클릭 1회, native ACK1, foreground 검증 및 방 열기 성공. 웹 UI 20.5초, 말풍선 3행(실제 본문 read1, 미확인 2), 웹 한글/줄바꿈 입력·삭제 성공. 이후 실제 창에서 참가자 4명과 대화가 렌더링된 상태도 확인했다.
- 즐겨찾기 B: 검색·열기·검색어 정리 성공, 실제 긴 노란 발신 말풍선은 위쪽 일부가 잘려 있었다. Native UIA ID11(Text, 링크 미리보기와 본문을 포함한 큰 parent), ID12(Edit, 잘린 본문과 거의 일치하는 geometry) 모두 `clipped_window`로 누락. 기존 native visible-range 경로에서 독립 scope가 검증되지 않아 body 읽기가 차단됐다.
- 정확히 선택된 B의 실제 history 영역에서 수동 viewer 휠 위로 두 번을 시도했지만 표시 내용과 스크롤바가 이동하지 않았다. 별도 안전한 단일 네이티브 wheel API는 없으며, 기존 xdotool scroll은 OCR 레거시 archive 경로이므로 재사용하지 않았다. 화면 연결 종료, 대화 전송 없음.

## 결정적인 기술적 근거

운영 Dockerfile.desktop은 Wine 11.8 태그의 uiautomationcore 및 프로젝트의 `native/patches/wine-11.8-edit.patch`를 빌드한다. 고정된 [Wine 11.8 COM UIA client 소스](https://github.com/wine-mirror/wine/blob/wine-11.8/dlls/uiautomationcore/uia_com_client.c#L2098-L2117)를 직접 확인했다. `uia_element_GetCurrentPatternAs`와 `uia_element_GetCurrentPattern`은 조건과 무관하게 E_NOTIMPL을 반환한다. 현재 프로젝트의 Wine patch는 별도 읽기 전용 property와 제한된 numeric edit 기능을 추가하지만 해당 COM getter를 구현하지 않는다. 현재 native helper의 TextPattern 획득은 이 getter를 사용하므로, 기하와 소유권이 모두 일치하더라도 IUIAutomationTextPattern.GetVisibleRanges 호출에 도달할 수 없다.

안전하게 만든 별도 후보 코드는 실제 렌더된 노란 fragment, 정확한 UIA root, 소유권/비밀번호/읽기 전용 Edit 역할, visible rectangle 및 2회 일치하는 literal range를 요구했다. 격리 집중 시험은 28개 통과, 기존 환경 제한 1개 제외. 그러나 위 고정 런타임의 불가능성이 확인되었으므로 이 후보 소스는 **커밋·배포하지 않았다**. 원문을 임의로 만들거나 카드 값으로 합성, OCR, 무제한 스크롤 또는 새로운 일반 읽기 동작에 적용하지 않는다. 운영에는 기존 판독 불가 표시가 유지된다.

서버 재시작 후 즐겨찾기 등록은 유지되지만, 실제 네이티브 창 작성 연결 권한은 새 인스턴스에서 재검증이 필요하다. 이 환경 UIA는 장기 유지되는 명확한 방 ID와 전체 후보 유일성 증거를 공급하지 못하며 제목·미리보기 또는 그 해시만으로 자동 복원하지 않는다. 기존 명시적 exact row 연결은 작동했다.

**최종 상태:** C 최근 선택 오류 해결, 즐겨찾기 검색/정리/같은 세션 전환 및 입력·삭제 검증 유지. B 실제 잘린 본문과 일부 충돌 본문은 native 공급자 한계로 판독 미확인. Wine provider bridge의 별도 안전성/기능 연구 없이는 추가 운영 수정이 효과 있다고 주장할 수 없다. 이 추가 검수에서는 코드 커밋 및 운영 재배포·실제 발신 0회.
