# 서버 내부 기본 화면 조작

> Docker의 Xvfb 화면을 대상으로 하는 초기 구현입니다. 실제 Docker·Wine·카카오톡과 한글 입력은 아직 검증하지 않았습니다.

`app.desktop_control.DesktopControl`은 추후 로그인·채팅 자동화에서 사용할 내부 도구입니다. 임의 화면 조작을 위한 외부 HTTP API는 제공하지 않습니다. 이 모듈만으로 카카오톡의 현재 화면을 인식하거나 로그인, 채팅방 선택 및 메시지를 전송하지 않습니다.

## 제공 기능

| 함수 | 역할 |
| --- | --- |
| `screen_size()` | 가상 화면 크기 확인 |
| `screenshot_png()` | 전체 가상 화면 캡처를 PNG 바이트로 반환 |
| `active_window()` | 활성 창의 ID와 제목 확인 |
| `window_geometry(window_id)` | 창의 위치와 크기 확인 |
| `activate_window(window_id)` | 창 활성화 |
| `click(x, y, button=1, count=1)` | 화면 절대 좌표 클릭·더블클릭 |
| `scroll(direction, steps=1)` | 현재 포인터 위치에서 스크롤 |
| `press(keys)` | 키 또는 조합 입력. 예: `Return`, `ctrl+a` |
| `set_clipboard(text)`, `get_clipboard()` | 텍스트 클립보드 쓰기·읽기 |
| `paste_text(text)` | 클립보드에 텍스트를 넣고 붙여넣기. Enter는 누르지 않음 |
| `copy_selection()` | 현재 선택 영역 복사 후 클립보드 변경 확인 |

## 사용 예

```python
from app.desktop_control import DesktopControl, desktop_transaction

desktop = DesktopControl()
with desktop_transaction():
    window = desktop.active_window()
    bounds = desktop.window_geometry(window["id"])
    png = desktop.screenshot_png()
```

여러 단계를 이어서 조작할 때는 `desktop_transaction()`으로 감싸 다른 협력 작업이 중간에 끼어들지 않게 합니다. 개별 함수 호출도 같은 스레드·프로세스 간 잠금을 사용합니다. 잠금 시간 초과 또는 외부 명령 실패는 `DesktopError` 계열 예외로 전달됩니다.

## 주의 및 한계

- 좌표는 **컨테이너 가상 화면의 절대 좌표**입니다. 화면 크기 안의 좌표만 허용하며 클릭·키 입력의 정상 종료만으로 카톡이 동작을 수락했다고 판단하지 않습니다. 사용 전 대상 창과 화면 상태, 사용 후 결과를 확인해야 합니다.
- 잠금은 이 모듈을 사용하는 작업 사이에만 적용됩니다. noVNC에서 사용자가 직접 조작하거나 다른 프로그램이 화면·클립보드를 변경하는 경우는 막지 못합니다.
- 복사는 클립보드에 임시 마커를 넣고 변경을 확인합니다. 시간 내 바뀌지 않으면 실패합니다. 복사·붙여넣기는 **기존 클립보드를 덮어쓰며 자동 복원하지 않습니다.** 클립보드에 남은 내용은 다른 X11 클라이언트가 읽을 수 있습니다.
- 캡처는 메모리로 반환하며 파일에 저장하거나 로그에 남기지 않습니다. 클립보드 내용도 로그에 남기지 않습니다. 호출자가 결과를 안전하게 처리해야 합니다.
- `xdotool`, `xclip`, `scrot`은 컨테이너 이미지에서 설치합니다. 서버의 기존 Wayland 데스크톱을 직접 제어하는 용도는 아닙니다.
- 컨테이너 이미지 빌드, 스크린샷, 실제 클릭·한글 클립보드와 Wine의 호환성을 해당 서버에서 확인해야 합니다. 카톡별 인식과 전송 검증은 이후 별도 작업입니다.

### 접근성 요소 비교 (읽기 전용)

카카오톡 메인 창을 활성화한 상태에서 웹의 **접근성 요소 비교**를 누르면
서버가 UI Automation의 요소 좌표 및 역할을 수집하고 동일한 스크린샷 위에
번호를 표시한다. 메뉴 후보만 보기와 모든 요소 보기, 개별 번호 강조를 지원한다.
프레임 전후의 픽셀과 창 식별·좌표가 달라지면 결과를 반환하지 않는다.
창 크기 변경 후 다시 수집해 두 스냅샷의 역할 및 위치를 비교할 수 있다.

기존 뷰어 토큰으로 인증하며 이미지와 진단 결과는 저장하지 않는다.
접근성 이름은 공개 메뉴 후보의 채팅/검색/기타/없음으로만 분류하며,
방 이름·메시지·입력값·원시 핸들·AutomationId 문자열은 반환하지 않는다.
번호, 좌표, 역할, ID 존재 여부는 진단용이며 전송을 허용하는 근거가 아니다.
소유권 검증에 실패한 후보도 주황색으로 표시되지만 클릭 대상이 되지 않는다.
API: `GET /v1/desktop/screenshot?accessibility_overlay=true`.
