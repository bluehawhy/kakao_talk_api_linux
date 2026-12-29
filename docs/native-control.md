# 네이티브 소스와 카카오톡 창·키보드 제어 경계

이 문서는 Wine에서 실행하는 Windows 코드와 Linux 컨테이너/창 관리자 코드를 분리하는 현재 구현을 설명합니다. 실제 Wine 공급자 및 카카오톡 계정에서 신규 동작을 보장하는 검수 기록은 아닙니다. [운영 단계별 검수](05-testing.md)와 구분합니다.

## 폴더와 빌드

| 경로 | 목적 |
| --- | --- |
| `native/kakao-accessibility.cpp` | Wine 안의 Windows EXE 핵심: UIA/Win32 창/프로세스/기하/Name·Value·Text 관측, 검색과 채팅 입력·소유권·창 조작·전송·사진 관련 고정 명령 |
| `native/kakao-photo.inc` | 위 C++ helper의 사진 선택·전송 UI 검증 부분(동일 폴더 include) |
| `native/kakao-chat-tab.c` | 공개 카카오톡 탭의 제한된 네이티브 입력 helper |
| `native/kakao-clock-probe.c` | Wine Win32/CRT 시간대 확인만 수행하는 읽기 전용 진단 |
| `native/patches/wine-11.8-edit.patch` | pinned Wine의 Edit/UIA 공급자 보완 패치 |
| `docker/entrypoint.sh`, `docker/debug-desktop.sh` | Docker/Wine/Xvfb 컨테이너 시작·설치/진단 |
| `Dockerfile.desktop` | native 소스 컴파일, patched Wine/build 분리, 기존 `/opt/kakao/kakao-accessibility.exe`, `kakao-chat-tab.exe`, `kakao-clock-probe.exe` 배치. 패키지 인자와 실행 경로는 호환 유지 |
| `app/desktop/native_control.py` | 사용자가 전달한 arbitrary key/handle이 아니라 서버가 이미 확인한 target으로 네이티브 고정 동작 실행·ACK 교환 |
| `app/desktop/window_switch.py`, `window_inventory.py`, `window_maximize.py`, `desktop_control.py` | Python에서 Win32/X11 창 identity, actual foreground/stack/geometry, 정확한 작업 영역과 결과 증명. Linux 창 관리자·스크린샷·독립 소유권 측정 유지 |
| `app/uia/automatic_navigation.py`, `app/handler/app_rooms.py` | 현재 Chats 검색 구조 및 명시 최근 목록, 같은 검증 창에서 UIA Name·실제 결과 확인 |

소스 분리로 Docker 구동이나 Wine 자체를 없애지 않습니다. `native/`는 Qt 클라이언트가 아니라 **서버의 Wine Windows helper**입니다. 별도의 `desktop-app/`는 Qt Windows 앱/HTTPS 클라이언트입니다.

## 허용하는 네이티브 동작

다음은 server-private helper 모드이며 공개 API에서 임의 명령·HWND/PID·좌표·키를 받을 수 없습니다. 공개 HTTP 계약은 [API 명세](02-api.md#개발자-및-등록-화면-연결)를 사용합니다.

| 고정 native 동작 | 실제 기능과 검증 |
| --- | --- |
| `main_search_shortcut` | signed-in Chats 구조에서 검색 Edit 없음(closed) 또는 검증된 고유 non-password Edit의 exact geometry/focus 재확인(refocus). 원래 foreground/root/owner, Windows PID 시작 신원/기하, Win32·UIA focus 및 물리 키/마우스 idle. Python 같은 XID/스냅샷 재검증 ACK 후 Ctrl+F 한 번의 SendInput, 일부 전달 시 키 해제만. 닫힌 검색에서 정확한 Win32 main root가 실제 active/focus이고 caret/capture/menu/이동 없음, 안전한 비편집 UIA 역할 또는 UIA focus 미제공 외에는 모순이 없는 경우만 root 증거로 보완합니다. 닫힌 검색에서 같은 실제 Win32 root가 foreground·active·focus이고 편집·보호·외부·modal 충돌이 없을 때, UIA tree에서 고유한 활성 통합검색 Ctrl+F 버튼을 확인하면 그 앱의 고정 단축키를 우선합니다. UIA 비편집 wrapper의 멤버십 누락/중복이나 점 조회 미제공은 이 단축키의 수신 대상 불명확을 의미하지 않습니다. 실제 공개 검색 버튼 Name/role/활성·owner·hit이 정확히 하나면 ACK 전에 별도 단일 Invoke 또는 exact point 방법만 선택합니다. 실제 확인된 고정 Name 통합검색 Ctrl+F는 포함하되 이웃의 통합검색은 포함하지 않습니다. Point 방법은 일반 UIA actionable 버튼 동일 rect와 X11 pointer path/idle을 Python에서 독립 확인해 ACK 후 native actual cursor·Win32/UIA 동일 element를 다시 검증하고 mouse down/up 한 번만 실행합니다. 보호/편집 focus·foreign·modal 모순은 차단합니다. ACK 이후 대체 또는 반복 없음. 이후 새 UIA 검색 Edit·값·결과를 독립적으로 확인. |
| `window_maximize_exact` | 같은 검증된 foreground HWND에 ShowWindowAsync(SW_MAXIMIZE) 한 번. Win32 IsZoomed 및 실제 X11 workarea/EWMH/기하 검증, 불명확하면 성공 단정하지 않음. |
| `window_restore_exact` | 실제 maximized는 SW_RESTORE, 별도 증명된 covering geometry는 제한적 SetWindowPos 한 번. 같은 identity 및 native 크기/상태, 실제 X11 새 기하 확인. |
| `window_activate_exact` | 실제 유일한 대상 XID와 정확한 HWND/PID/start/rect, source foreground 일치, 설치 PE 및 실제 visible 증명. ACK 이후 SetForegroundWindow 한 번. Win32 전경 창의 정확한 HWND/기하를 연속 두 번 확인하고 X11 활성 창을 독립 검증합니다. 창 표시/활성화 성공은 키 입력 권한을 부여하지 않습니다. |
| `window_raise_exact` | 같은 검증된 active target을 SetWindowPos(HWND_TOP, 크기·위치 변경 없음, 영구 topmost 아님) 한 번. 활성화와 동일한 Win32 전경 창 검증 후 X11 창 순서와 활성 창을 확인합니다. |
| 기존 `window_close` | 검증된 현재 창에 WM_CLOSE 한 번; 닫기와 프로세스 kill 구분. |
| favorite 검색 read/write/clear/complete/visible/open | 동일 Chats의 exact non-password 검색 Edit(실제 compact placeholder 포함), UIA Value/문서/MSAA의 가능한 독립 실제 값 전부 일치, native READY/ACK 후 writable ValuePattern SetValue 우선. 없으면 정확한 Win32/UIA Edit focus·caret·owner를 확인한 empty Unicode 입력만 허용하며, 안전한 정리 수단(실제 standard Edit, 양성 선택 증거 또는 최대32 UTF16 단위의 exact prefix Backspace)이 확보되어야 합니다. 정리는 소유 query 값 일치, 단일 선택 삭제 또는 매 단계 예상 prefix/동일 caret을 독립 확인하며 첫 불일치/5초 제한 시 중단. 실제 비어 있음 독립 검증. 완전한 검색 목록은 실제 ScrollPattern 양축 비스크롤 및 Grid/소유 MSAA 행 수·기하, 또는 정확한 표준 native 목록의 스크롤·개수로 검증. 전체 증명이 없다면 온전히 노출된 한 행뿐인 경우 별도 visible-only 증명·명시 경고 확인만 허용. [검색 흐름](favorite-search.md). |
| 기존 일반 메시지 writer와 one-tap send | exact UIA/Win32 직접 Unicode 및 멀티라인 writer/전송 버튼. 일반 웹의 서버 원클릭은 이벤트 직전 STDIN의 정확 원문과 실제 Edit 재비교, 전송 후 빈 작성란+새 마지막 발신 원문을 모두 검증. [서버 전송](22-server-send-flow.md). |

실제 최소화(SW_MINIMIZE)는 이 변경에서 구현하지 않았습니다. 현재 공개 `window-mode`는 maximize/restore만 지원하며, restore는 최소화된 비가시 창을 임의로 선택하는 동작이 아닙니다. hidden/iconic 창의 고유한 안전한 목록·복원 신원 증거가 확보된 후 별도 확장할 수 있습니다.

## 창 전환과 검색 포커스

서버용 접근성·채팅 탭 EXE는 시작할 때 ntdll의 `wine_get_version`을 확인합니다. Wine 런타임이 확인되지 않으면 창 조회·조작 전에 종료 코드 125를 반환합니다. 즐겨찾기 입력과 정리는 실제 UIA 트리와 기존 값을 확인한 후에만 `wine_uia_value`, `wine_native_search_point`, `wine_uia_setfocus`, `wine_uia_caret` 중 하나를 알립니다. 이 기록은 선택된 방법을 뜻하며 이후 별도 READY/ACK와 실제 값 재확인이 필요합니다. 서버 로그의 `KAKAO_WINE_WINDOW`는 활성화·올리기 명령의 결과, ACK 시도 여부 및 허용 목록의 고정 원인 코드만 남깁니다.

- 활성화·올리기 명령은 각각 한 번만 실행합니다. Win32 전경 창의 실제 신원/geometry를 75ms 간격 최대 24회 관측해 두 번 연속 동일한 경우 성공합니다. SetForegroundWindow가 실패 BOOL을 반환해도 한 번의 요청에 대한 WM의 지연된 전경 결과는 읽기만 합니다. 화면 활성화와 키보드 포커스는 별개입니다. 이후 검색어/일반 메시지 입력은 이전과 동일하게 실제 편집기와 caret 소유권을 검증해야 합니다. 메뉴·마우스 캡처·이동 중인 상태나 별도 팝업은 활성화 성공으로 인정하지 않습니다.
- 검색 버튼 중앙에서 UIA가 요소를 반환하지 않거나 상위 창·패널만 반환할 때는 고유한 `통합검색 Ctrl+F` 버튼에 한해 MSAA로 실제 위치를 다시 확인합니다. 같은 소유 창 안에서 버튼 역할, 표시·활성 상태, 이름, 사각형이 전부 일치해야 합니다. UIA 위치 조회가 비어 있고 MSAA에서도 대상이 없거나 창 자체만 확인되면 메인 UIA 트리를 새로 읽습니다. 대상 중심점에 툴바 한 개와 동일한 버튼 한 개만 있고 Win32 소유권까지 일치해야 합니다. 다른 버튼이 잡히면 중단합니다. 기존 X11 포인터 검증과 ACK는 그대로 적용합니다.
- 실제 Wine 11.8의 UIA client SetFocus는 E_NOTIMPL stub입니다. 따라서 고유 compact 검색 Edit의 정확한 public placeholder 및 실제 owned native HWND, 현재 live UIA tree의 중심점 점유·동명/보호/다른 컨트롤·MSAA 충돌을 검증한 native focus click을 ACK 전에 선택합니다. 실제 Win32 메시지 쌍은 그 HWND에 한 번만 전달하며 X11 cursor/키를 제어하지 않습니다. 별개의 native caret 및 검색값 proof 후에만 직접 Unicode 입력을 합니다.
- Wine 11.8의 GetCurrentPattern/As 및 RawViewWalker, ElementFromPoint, CompareElements도 미구현입니다. 실제 검색값과 완전히 노출된 한 행만 검증할 수 있는 경우에는 전체 결과 유일성을 주장하지 않고 별도 사용자 확인을 요구합니다. 확인 후 native helper는 동일 query·목록 geometry·원문 digest·같은 Win32 창과 실제 점 소유권을 재확인하고 해당 HWND의 정확 client 좌표에 WM_LBUTTONDOWN/UP, WM_LBUTTONDBLCLK/UP 동작을 한 번만 전달합니다. 전역 cursor 움직임, X11 pointer·키 입력, 다른 행/방으로 대체 클릭은 없습니다. 첫 클릭 이후 실제 전경 방이 바뀌면 두 번째 클릭을 생략하며 동일 초기에 검증한 HWND가 아니면 진행하지 않습니다. 이후 실제 별도 방 신원과 저장 kind를 독립 검증합니다.
- 즐겨찾기 검색의 이전 포커스와 대상 Edit 검증은 [즐겨찾기 검색](favorite-search.md)을 참고하세요.

## 명확한 행동과 미확인 처리

- Native process는 server-owned 정확 target과 state를 다시 확인하고 제한된 `ready`를 반환합니다. Python이 현시점 권한, source/target, X11 신원·UIA/geometry를 다시 증명한 경우에만 ACK 1회. 실제 input/control 직전 helper가 다시 같은 상태·owner/idle을 확인합니다.
- 고정 receipt는 검색 `shortcut_sent`, 창 `window_action_sent` 또는 `precondition_unverified/predispatch_changed/not_authorized/dispatch_unconfirmed` 등 코드만 제공합니다. Native 반환만으로 실제 foreground, stack, geometry, 검색 Edit의 상태를 확정하지 않습니다.
- 검색 reveal 로그 KAKAO_SEARCH_FOCUS native_receipt에 고정 outcome, ACK 전송 시도 여부, reason만 기록합니다. shortcut_sent:root_focus_verified는 보완된 root 증명, search_button_invoked/search_button_clicked는 각각 고유 실제 버튼 Invoke 또는 독립 정확 point 단일 클릭입니다. precondition_unverified, predispatch_changed, dispatch_unconfirmed 및 edit_visibility/focus_password/focus_foreign/focus_edit/focus_scope/button_missing/button_provider/button_pointer/key_transport/invoke_transport 등의 reason은 실패 단계이며, 임의 원문이나 창 제목을 기록하지 않습니다. 검색 Edit가 늦게 표시될 수 있어 일반 최근/즐겨찾기 흐름은 성공 receipt 후 같은 root/Chats에서 최대 3회 조회만 수행하고 반복 제스처는 하지 않습니다.
- UIA focused element의 멤버십 누락/중복과 owner 충돌을 구분합니다. 실제 Win32 root의 foreground·active·focus가 일치하고 known non-edit/no caret/no modal이며 다른 창·보호·writable Value/TextEdit·분리된 focus 사각형 증거가 없을 때에만 고유 실제 `통합검색 Ctrl+F` 버튼의 exact UIA point + X11 pointer/ACK를 독립 허용합니다. 이 예외를 Ctrl+F/Invoke의 권한으로 사용하지 않습니다. 고정 진단 `focus_scope_missing/multiple/member/native_focus/foreign_geometry`, `button_enabled_unverified`, `button_point_identity` 등으로 차단 원인을 분리합니다. ACK 후 point 계획·정확 버튼 ID·rect·실제 focus HWND·Win32 위치와 UIA 또는 위 MSAA 버튼 증거를 다시 확인하고 단일 클릭만 수행합니다.

- 새 native 모드 거부/timeout/불명확 또는 실제 X11 기하·foreground·stack 불일치 시 기존 X11 click/keyboard/WM 명령을 자동 fallback하여 재실행하지 않습니다. 실제 창 전환/raise·Win32 foreground 제한과 Wine provider 미제공은 안전한 미확인일 수 있습니다. 현재 foreground가 Wine 밖의 Linux 창(예: 네이티브 터미널)이라 Win32 source XID 증명에 실패하면 활성화도 차단될 수 있습니다. 이는 다른 카카오톡 대화창이 foreground인 경우와 다르며 실환경 성공을 보장하지 않습니다.
- 단순 창 존재/stack 검증 실패는 계정 로그아웃·프로세스 종료 증거가 아닙니다. 상태 조회 자체는 기존처럼 읽기 전용. 최근 목록 메인 활성화는 사용자의 명시 버튼 요청에만 수행하며 등록 기기·앱 세션·진행 전송/초안·설치/개발자·화면 충돌 가드를 유지합니다.
- 기존 Linux 기능(wmctrl/X11 geometry fitting·Openbox WM repaint·설치/비카카오 창 관리·X11 독립 관측)과 비활성 OCR/레거시 진단 코드는 용도가 다르므로 보존합니다. 정상 일반 카카오톡 검색·텍스트 입력의 오류를 과거 raw key/clipboard 진단으로 우회하지 않습니다. 공개 임의 키 입력/좌표/handle API를 추가하지 않았습니다.
- 이 프로젝트는 Wine/Windows PC 앱의 접근성 자동화이며, 외부 OS 프로세스 및 사용자의 수동 화면 입력을 완전히 통제하는 원자적 서버 API가 아닙니다. 실제 Native GUI에서 Ctrl+F/SetForegroundWindow/ShowWindowAsync가 동작하는지는 운영과 동일한 Wine 환경의 별도 승인된 실기 검수가 필요합니다.

[창 제어](07-desktop-control.md) · [UIA-only 동작](20-uia-only-actions.md) · [설치 및 시간대](06-runtime.md) · [API 계약](02-api.md)
