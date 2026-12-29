# 즐겨찾기 검색과 최근 목록 복귀

일반 웹·Qt·로컬호스트의 **저장된 즐겨찾기 제목을 사용자가 직접 클릭한 경우**에만 동작합니다. 최근 목록에 없거나 기존 행 티켓이 만료되었다는 이유만으로 검색을 막지 않습니다. 저장된 ID는 서버 SQLite의 즐겨찾기 설정 ID이며 카카오 자체의 영구 방 ID가 아니므로, 이름이 동일하다는 사실만으로 연결하지 않습니다. GET /rooms, 로그인 상태 조회 및 페이지 자동 연결은 기존처럼 읽기 전용입니다.

## 서버 순서

1. 등록 기기/앱 세션, 서버 단일 desktop transaction, 전송 작업·알려진 미해결 초안·현재 작성란·개발자/화면 권한·설치/라이프사이클 충돌을 검사합니다. 정확한 설치 PE·메인 XID/HWND/PID/프로세스 시작·윈도우 기하를 증명한 뒤 같은 메인 창을 활성화합니다. 필요한 경우 닫힌 확인된 Chats 검색칸을 네이티브 고정 Ctrl+F(정확한 Main root 포커스 보완 포함) 또는 동일 루트의 실제 고유 검색 버튼 Invoke/독립 UIA·X11 및 native exact point click 중 ACK 전에 확정한 한 동작으로 표시합니다. 실제 확인된 통합검색 Ctrl+F Name은 지원하고, 별도 통합검색 버튼과 추정 좌표는 선택하지 않습니다. 실제 Win32 메인 root foreground·active·focus가 동일하고 caret·팝업·capture·menu·보호/편집/외부 창 충돌이 없으며, 같은 signed-in Chats 헤더에서 유일한 활성 `통합검색 Ctrl+F` 버튼이 광고하는 고정 단축키는 UIA focused wrapper의 루트 멤버십이 누락·중복되더라도 네이티브 Ctrl+F를 한 번 요청합니다. 이 앱 단축키 경로는 마우스 위치나 ElementFromPoint 결과를 근거로 사용하지 않습니다. 포인트 경로의 검증은 그대로 유지합니다. 성공 receipt 이후 같은 루트에서 최대 3회 읽기만 하여 Edit가 나타났는지 확인합니다. 반복 키/클릭이나 resize는 하지 않습니다.
2. 저장한 제목에서 기존 검색 규칙으로 만든 검색어를 사용합니다. 비밀번호가 아닌 정확한 빈 Edit(실제로 관측한 compact 헤더 placeholder 포함) 및 같은 창의 안정적인 입력 전 목록을 두 번 확인하고 UIA Value/문서/MSAA의 가능한 독립 실제 값들이 일치해야 합니다. native READY/ACK 이후 writable ValuePattern SetValue 한 번이 우선이며, 미제공인 경우 실제 동일 Edit의 정확한 Win32·UIA focus/caret/hit과 안전한 정리 수단이 확보되었을 때만 한 번의 직접 Unicode 입력을 사용합니다. 필요한 경우 정확 소유·유일·keyboard-focusable 검색 Edit의 포커스를 얻습니다. 실제 compact public placeholder 검색칸은 Wine 11.8 UIA SetFocus가 E_NOTIMPL인 것을 확인했으므로 ACK 전에 live Edit 중심의 정확 native focus click을 선택합니다. 실제 native host/clip, 같은 루트의 유일한 Edit 및 주변 전체 UIA tree 점 겹침, 반환된 UIA/MSAA 점 증거의 긍정적 충돌 부재를 모두 검사합니다. 기존 임의 좌표를 사용하지 않으며, 해당 Win32 HWND에만 WM_LBUTTONDOWN/UP을 한 번 전달합니다. X11 마우스 위치 변경이나 클릭을 실행하지 않습니다. 현재 실제 메인 활성 root와 input 상태, 다른 편집란·보호·팝업/외부 창 부재 및 아래의 이전 포커스 조건을 먼저 확인하고, 요청 뒤 최대 네 번 읽기 위주로 실제 caret/alias·동일 prevalue를 증명해야만 입력합니다. 포커스 클릭/요청 실패 또는 미확인이면 대체 클릭/두 번째 요청/문자 입력 없이 중단합니다. 기존 검색어가 있거나 값이 불확실하면 건드리지 않습니다. clipboard, 임의 키 입력, 반복 입력 또는 실패 후 대체 경로는 없습니다.
3. 입력 전후 동일 viewport에서 실제 목록의 행 수 감소 또는 알려진 비일치에서 정확한 후보가 새로 나타나는 변화가 필요합니다. Edit 값만 바뀌고 이전 목록이 그대로인 경우 차단합니다. 실제 UIA 목록이 완전한지 확인합니다. ScrollPattern에서 양축 비스크롤/100% 뷰/NoScroll 값을 앞뒤 확인하고, Grid 행수 또는 같은 소유 MSAA 목록의 자식 수와 모든 사각형이 실제 UIA 행에 일치해야 합니다. 일부 노출/숨은 결과/잘린 행/원문 미확인/중복 후보는 선택할 수 없습니다. 유일한 정확 후보의 읽힌 raw Name과 행 기하, 동일 검색어를 앞뒤 캡처로 확인합니다. 실제 compact y<58 검색란은 favorite 전용 비어 있지 않은 검색어 proof에서만 적용하고, 최근 목록의 빈 검색어 조건과 분리합니다. 최종 선택에도 별도 정확 소유 query/완전한 결과 selection guard가 필요합니다. 이름만 추정하거나 OCR을 사용하지 않습니다.
4. 사용자가 반환된 실제 후보 원문을 보고 명시적으로 확인합니다. 동일 등록 세션의 단일 120초 후보 토큰을 소비하고 검색어/전체 결과/정확 행/저장 정보·권한을 다시 확인합니다. 기존 검증된 UIA/Win32/X11 소유권 확인 뒤 한 번만 열고, 실제 방의 exact title/별도 창 신원/독립 UIA 또는 MSAA 방 종류를 확인합니다. 저장 종류가 있다면 같아야 하며 미확인 종류는 차단합니다.
5. 처음 열린 방의 실제 XID/HWND/PID/start/기하를 보관합니다. 정확한 메인 창을 다시 활성화하고, 이 작업이 성공적으로 썼다고 확인한 **그 검색어만**, 동일 Edit에 여전히 완전히 일치할 때 조건부 SetValue로 비웁니다. 해당 setter가 미제공된 경우 실제 standard Edit의 정확한 WM_SETTEXT, positive TextPattern 선택 증거 후 한 번 삭제, 또는 짧은 소유 query(최대32 UTF16 단위)에 한해 End 후 매 Backspace마다 예상 prefix와 동일 Edit/실제 focus·caret를 확인하는 최대5초의 native 시퀀스 중 사전에 선택된 한 경로만 사용합니다. 첫 불일치·timeout은 즉시 중단하고 다른 방법으로 반복하지 않습니다. 실제 빈 값 재확인이 필요합니다. 다른 검색어·검색 이력 전체·메시지·초안에는 변경을 가하지 않습니다.
6. 친구 → 채팅 탭 각각 한 번의 검증된 전환을 확인합니다. 최근 목록의 독립 원문·행·유일성 증거로 두 번 동일한 스냅샷을 얻으면 최대 5개를 준비합니다. 실제 검증 수가 적으면 확인된 수만 표시합니다.
7. 처음 열린 실제 방을 다시 동일 Win32/X11 신원으로 활성화하여 전경/stack/geometry를 독립 검증합니다. 최초 방이 사라지거나 동명 창/기하/소유권이 달라지면 중단합니다. 새 목록과 방 토큰을 함께 반환한 뒤 클라이언트가 말풍선을 읽습니다. 메시지 입력·전송은 전혀 수행하지 않습니다.

## 검색칸으로 포커스를 옮기는 조건

Wine이 보고한 이전 UIA 요소가 목록 등 비편집 요소이고 위치가 잘리거나 창 트리에서 찾을 수 없을 때는 Win32 메인 창 또는 해당 검색칸과 같은 부모·자식 관계의 창이 포커스를 가져야 합니다. 커서가 있다면 검색칸 내부에서 소유권이 확인돼야 합니다. 이때도 실제 검색칸이 하나뿐인지, 해당 위치가 같은 창에 속하는지 ACK 전후에 확인합니다. 다른 편집란, 비밀번호, 외부 창, 겹치지 않는 위치, 중복된 포커스 후보가 확인되면 중단합니다. 서로 다른 FindAll의 COM proxy 동등성이 아니라 정확한 메인 root, 유일한 live Edit의 geometry·public Name·native HWND(제공되는 경우), 같은 Chats 구조 및 독립 prevalue로 검색 슬롯을 재확인합니다. 이전 proxy에서 새 객체로 교체해 실제 최신 Edit에 SetFocus/SetValue를 호출합니다. 서로 다른 concrete HWND, label, geometry, 중복 Edit, 보호 또는 read-only 상태는 계속 차단합니다. 이 검증은 선택된 검색칸에 대한 한 번의 포커스 획득 동작까지만 허용합니다. Wine 11.8의 SetFocus는 구현되지 않은 stub입니다. 정확히 관측된 compact 헤더의 알려진 public placeholder에는 네이티브 점 동작을 사용합니다. 점 조회가 비어 있거나 큰 비편집 wrapper를 반환하는 경우에도 실제 같은 root의 유일한 Edit 중심을 다른 버튼·입력칸·항목이 덮지 않는지 독립 조회합니다. 의미 있는 외부/다른 입력칸/MSAA 점 역할 충돌은 차단합니다. 그 조건이 없으면 ACK 전에 중단합니다. 키 입력은 실제 커서와 검색칸 소유권·값 검증이 모두 성공해야 가능합니다. 포커스 조회가 비편집 컨테이너를 가리키거나 공급자가 누락한 경우에는 실제 Win32 소유 focus/caret가 유일한 검색칸 안에 있는지 확인합니다. UIA가 다른 편집기·외부 창·보호 컨트롤을 보고하면 중단합니다. 같은 검색칸의 완전히 일치하는 실제 값은 입력 전후 모두 필요합니다.

## 예외와 복구

- 후보는 입력이 검증되었을 때만 보관합니다. 결과 목록이 완전하지 않더라도 정확한 작업 검색어 입력이 확정된 경우에 한해, 사용자에게 그 검색어를 정리할지 별도 확인할 수 있습니다. 확인하지 않으면 유지합니다. 만료·세션 변경·응답 유실 뒤 자동 정리하지 않습니다.
- 검색 실행 중 또는 후보가 유효한 동안 다른 목록/방 조작·일반 보내기와 새 개발자/화면 lease를 차단합니다. 로컬호스트의 별도 화면도 같은 상태를 확인합니다. 시간이 만료되면 작업 임의 반복 대신 화면에서 수동으로 확인하고 남은 검색어를 직접 정리해야 할 수 있습니다. 다른 수동/외부 GUI를 원자적으로 통제할 수 있다는 뜻은 아닙니다. 이전 NativeDraft 증거가 남은 상태는 단순 만료만으로 해제하지 않으므로, 정확한 기존 작성란과 미해결 전송 상태의 명시 확인이 필요할 수 있습니다.
- 로그의 KAKAO_APP_FAVORITE result/native_blocked에는 고정 상태·단계·원인 코드만 남깁니다. 이름·원문·query·토큰은 기록하지 않습니다. favorite_search_baseline_unverified/filter_unverified/complete_pane_unverified/complete_scroll_unverified/complete_rows_unverified/complete_count_unverified 같은 공급자 증명 부족은 별도로 구분합니다.
- 방 열림 후 검색 정리·탭·최근 목록·재활성화가 실패하면 고정 stage/reason의 부분 결과입니다. 새 room_id를 받지 못하며, 클라이언트의 이전 목록은 읽기 전용으로 남습니다. 재실행이나 방 닫기/검색어 추정 삭제는 없습니다.
- 요청은 동기 방식이며 후보 확인은 별도 명시 POST입니다. 신규 세 action에만 서버 단계 deadline 105초, Gateway/로컬 HTTP 120초, Qt 125초를 사용합니다. 다른 API의 timeout 변경 없습니다. 전체 상위 프록시 지연 경계/Wine 실제 실행 시간을 검수하지 않았고, 서버 연결이 도중 끊기는 경우 비동기 작업 조회는 아직 제공하지 않습니다. 불확실 응답은 동작하지 않았다는 증거가 아니며 자동 반복하지 않습니다.
- 오래된 open/rebind API의 현재 행 티켓 방식은 호환용으로 유지합니다. 새 일반 UI의 저장 즐겨찾기 제목 클릭은 위 흐름입니다. 자동 검색이나 자동 발송은 없습니다.

## 소스 및 실기 검수

- app/handler/app_rooms.py: 서버 순서와 owner/session/티켓/목록/방 검증
- app/uia/favorite_search.py, native/kakao-accessibility.cpp: 안전한 조건부 검색값/완전한 결과 proof
- app/main.py, app/gateway.py, app/handler/favorite_request.py, app/local_mode/host.py: 등록/권한, 명시 액션과 bounded transport
- index.html, desktop-app/src/mainwindow.cpp, app/local_mode/web.py: 명시 후보 확인/취소·부분 결과·최근 목록 동시 반영
- [API](02-api.md#최근-목록과-즐겨찾기) · [네이티브 제어](native-control.md) · [검수](05-testing.md)

새 기능은 합성 UIA/서버/브라우저/Qt 테스트, Windows x64 native 교차컴파일과 분리해서 검수해야 합니다. 실제 Wine가 정확한 Value/문서/MSAA 읽기와 안전한 입력·정리 수단, 완전한 목록의 ScrollPattern 및 수/소유권 증거를 제공하지 않으면, 검색 가능하거나 화면에 한 행이 보이더라도 차단됩니다. 실제 운영 KakaoTalk에서 이 세부 제공자 지원, 탭 전환 후 최신 목록, 원래 방 재활성화 여부는 별도 실기 검수 대상입니다.
