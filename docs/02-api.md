# API

> 상태: 설치 상태 조회와 설치 화면 단계 조작 API가 구현되었습니다. 실제 설치기 화면에서 단계별 검증이 필요합니다.

## 제공할 기능

| 기능 | 요청 및 결과의 목표 | 상태 |
| --- | --- | --- |
| 서비스 연결 | 서비스 접근 및 실행 상태 확인 | 초기 구현 |
| 설치 단계 조회 | 현재 단계 번호·이름 및 런타임 상태 조회 | 초기 구현 |
| 화면 OCR 진단 | 현재 가상 화면의 OCR 결과·신뢰도·단어 좌표 조회, 마우스 동작 없음 | 구현, 서버 화면 확인 필요 |
| 웹 뷰어 로그인 | VNC 비밀번호 확인 후 1시간 세션 토큰 발급 | 구현, 배포 후 확인 필요 |
| 웹 설치 명령 | Wine 준비와 카카오톡 설치를 각각 버튼으로 시작 | 구현, 배포 후 확인 필요 |
| 웹 OCR 버튼 클릭 | 웹에서 OCR 후보를 선택하고 현재 화면 재확인 후 버튼 클릭 | 구현, 배포 후 확인 필요 |
| Wine Mono 설치 버튼 | 별도 요청으로 설치 버튼을 클릭 | 구현, 화면 확인 필요 |
| 카카오톡 경고창 확인 | 현재 사용자 경고 화면에서만 `OK`를 눌러 다음 화면 변화 확인 | 초기 구현, 화면 확인 필요 |
| 화면 설정 | 켜짐·꺼짐 조회 및 변경 후 Viewer Function만 재시작 | 초기 구현, Docker 실환경 검증 필요 |
| 카카오톡 로그인 | 아이디·비밀번호 입력 후 모바일 인증 대기와 로그인 결과 반환 | 미구현, 실제 인증 절차 검증 필요 |
| 채팅 목록 조회 | 오늘부터 3일 전까지 4개 날짜의 모든 종류의 방을 카카오톡 최신 표시 순서대로 반환 | 미구현, 목록과 날짜 판별 방식 검증 필요 |
| 채팅방 이동 | 목록에서 선택하거나 정확히 일치하는 이름으로 이동 후 결과 반환 | 미구현 |
| 메시지 전송 | 지정 방에 텍스트 전송 후 보낸 결과를 재확인해 반환 | 미구현 |
| 채팅방 제외 목록 | 사용자가 방을 직접 제외하고 관리 | 향후 검토 |
| 메시지 수신·대화 내용 조회 | 이후 별도 검토 | 범위 제외 |

서비스 접근 인증과 카카오 계정 로그인은 구분합니다. 프로세스가 실행 중인 상태만으로 카톡 로그인이나 메시지 송수신 가능을 보장하지 않습니다. 카카오 아이디·비밀번호를 받아 로그인하고 모바일 카카오톡에서 사용자가 PC 인증을 확인하는 흐름을 목표로 합니다. 로그인 상태는 가능한 한 유지합니다. 로그인이 풀리면 모바일 인증을 다시 진행하며 카카오가 요구하면 아이디·비밀번호도 다시 입력합니다. 실제 인증 절차와 결과 확인 방법은 검증해야 합니다.

## Wine 환경 준비와 카카오톡 설치

Wine 환경 준비와 카카오톡 설치는 별도 작업입니다. `POST /v1/wine/install`은 Wine prefix와 의존성만 준비하고 `wine_ready`에서 멈춥니다. 이 단계에서 가상 화면에 Wine Mono 설치창이 보이면 아래 Wine Mono API를 호출합니다. Wine 준비 완료 후 `POST /v1/kakao/install`을 호출해야 카카오톡 설치 파일을 내려받고 설치를 시작합니다. `/v1/install`의 `phase`와 `phase_label`은 현재 구간을, `wine_install_available`과 `kakao_install_available`은 각각의 시작 가능 여부를 나타냅니다.

진행 단계는 Wine 초기화(1/6), Wine 의존성 설치(2/6), Wine 준비 완료(3/6), 카카오톡 설치 파일 다운로드(4/6), 카카오톡 설치(5/6), 카카오톡 실행(6/6)입니다.

Wine 준비 완료 후 카카오톡 설치를 시작하려면 다음 요청을 보냅니다.

```http
POST /v1/kakao/install
Authorization: Bearer <KAKAO_CONTROL_TOKEN>
```

Wine이 준비되지 않았으면 `409 wine_environment_not_ready`를 반환합니다.

## Wine Mono 설치 확인

`GET /v1/install`은 Bearer 제어 토큰이 필요한 설치 진행 조회 API입니다. `/healthz`에도 민감 정보 없이 현재 런타임과 설치 단계가 포함됩니다. 6개 단계 중 Wine 초기화(1), Wine 의존성 설치(2), Wine 준비 완료(3), 카카오톡 설치 파일 다운로드(4), 카카오톡 설치(5), 카카오톡 실행(6) 순으로 표시합니다. 실패하면 해당 구간과 실패한 단계명이 표시됩니다. 상세 원인은 컨테이너 로그에서 확인합니다. 설치 창 버튼을 자동으로 누르지 않습니다. 먼저 OCR 결과와 버튼 좌표를 확인한 다음, 별도의 클릭 API를 호출합니다.

### 가상 화면 OCR 확인

웹 뷰어(`/kakao_talk/`)에서 VNC 비밀번호로 로그인하면 1시간 유효한 세션 토큰을 발급합니다. 토큰과 VNC 비밀번호는 서버 프로세스 메모리에만 보관하며, 웹에서 로그아웃하거나 세션이 만료되면 토큰을 폐기합니다. 웹 화면의 **Wine 설치 시작** 버튼은 Wine 환경 준비만 진행하고, Wine 준비가 끝나면 **카카오톡 설치 시작** 버튼을 사용할 수 있습니다. 같은 화면에서 OCR 인식 방식을 고르면 OCR 결과와 좌표가 표시되고, 지원 버튼을 선택해 별도로 클릭 요청을 보낼 수 있습니다. 설치 버튼은 세션 토큰을 검증한 다음 실행하며, API 게이트웨이가 요청을 내부 Function으로 전달하므로 Docker 내부 주소를 브라우저에 노출하지 않습니다.

`GET /v1/desktop/ocr`은 활성 창의 제목, 전체 인식 텍스트, 신뢰도와 원래 화면 기준의 단어 좌표를 반환합니다. 글자가 있는 줄을 위에서 아래로 찾고, 같은 줄에서 간격이 큰 구역은 따로 잘라 인식합니다. 각 줄의 결과는 왼쪽부터 배열합니다. 색이 다른 URL은 글자 영역을 한 번 더 읽어 주소 형태가 확인되면 해당 부분을 교체합니다. 줄을 안정적으로 나누기 어려운 화면에는 전체 창 인식(PSM 6·11·12) 결과를 표시합니다. Wine Mono와 KakaoTalk Setup 설치 창은 영어, 그 외 창은 한국어와 영어 모델을 사용합니다. Wine 설치를 웹에서 시작하면 화면 OCR이 Wine Mono 창과 Install 버튼을 확인해 자동으로 한 번 클릭합니다. Wine 데이터 초기화는 로그인한 1시간 세션과 별도 확인 대화상자로 실행할 수 있습니다. 웹 요청에는 로그인으로 발급된 세션 토큰을 Bearer 인증으로 보냅니다.

```bash
curl -sS -H "Authorization: Bearer <1시간 세션 토큰>" \
  https://api.bluewaikiki.top/kakao_talk/v1/desktop/ocr
```

OCR 결과의 지원 버튼을 선택하고 `POST /v1/desktop/click`으로 클릭을 요청합니다. 서버는 활성 창과 OCR 결과를 새로 확인하고, 현재도 같은 지원 버튼과 좌표가 확인된 경우에만 마우스 입력을 보냅니다. 오래된 OCR 결과나 지원하지 않는 버튼은 거부합니다.

화면에 Wine Mono 설치 창이 떠 있으면 아래 API로 설치 버튼을 누를 수 있습니다.

```bash
curl -X POST -H "Authorization: Bearer $KAKAO_CONTROL_TOKEN" \
  http://127.0.0.1:8000/v1/install/wine-mono
```

요청은 현재 활성 창 제목에 `Wine Mono`가 포함될 때만 처리합니다. 응답의 `click_dispatched`는 마우스 클릭 입력을 보냈다는 의미일 뿐, 버튼이 눌렸다는 증거는 아닙니다. 클릭 뒤 가상 화면과 설치 진행 상태를 다시 확인합니다. 설치 완료 여부는 `GET /v1/install` 및 컨테이너 로그에서 확인합니다. 이 기능은 Docker 이미지에 한국어·영어 Tesseract OCR 패키지가 포함되어야 합니다.

## 카카오톡 현재 사용자 경고 확인

설치 중 `KakaoTalk installation is for the current user only` 및 `Click OK to continue the installation` 문구가 있는 경고창에서만 `OK`를 누르는 단일 단계 API입니다. 다른 설치 화면에서는 버튼을 누르지 않습니다. 요청 뒤 응답의 `next_screen_changed`와 화면을 확인하고, 다음 단계는 별도의 API 호출로 진행합니다.

```bash
curl -X POST \
  -H "Authorization: Bearer $KAKAO_CONTROL_TOKEN" \
  http://127.0.0.1:8000/v1/install/confirm-kakao-warning
```

`GET /v1/install`의 단계가 `kakao_installation`이 아니면 `409 wrong_installation_step`, 지정된 경고창이나 문구가 보이지 않으면 `409 kakao_warning_not_confirmed`를 반환합니다. 클릭 결과가 확인되면 `button_clicked`, 실제로 다음 화면이 달라졌는지는 `next_screen_changed`로 구분합니다.

## 화면 설정 API

`GET /v1/desktop`과 `PUT /v1/desktop`은 모두 `Authorization: Bearer <KAKAO_CONTROL_TOKEN>`을 요구합니다. 토큰은 12자 이상이어야 하며 설정하지 않으면 `503 control_token_not_configured`, 잘못된 토큰은 `401 unauthorized`입니다. 다른 카카오톡 API를 사용 가능하다는 의미는 아닙니다.

`GET`은 저장된 `enabled`(기본 `true`), 설정 `revision`, 시작 시 읽은 `applied_revision`, 실제 화면 전달 `state`, `restart_pending`을 반환합니다. 실제 상태는 `starting`, `enabled`, `stopped`, `password_required`, `failed` 또는 `unknown` 등이 될 수 있습니다. 기본 설정이 켜져 있어도 VNC 비밀번호가 없으면 `password_required`이며 연결을 열지 않습니다.

`PUT` 요청 본문은 `{"enabled":true}` 또는 `{"enabled":false}`입니다. 설정은 Viewer Function의 `/data/settings` 볼륨에 저장하고 `202`와 `enabled`, `revision`, `restart_pending`을 응답합니다. 값이 바뀐 경우 Viewer Function만 재시작하며 API와 KakaoTalk Function은 계속 실행됩니다. 기존과 같은 값을 보내면 재시작하지 않습니다. 재시작 대기 중 추가 변경은 `409 restart_pending`입니다. 설정 저장 실패는 `503 settings_unavailable`입니다.

Viewer Function에는 Docker 재시작 정책이 필요합니다. `202`는 Viewer 설정 저장과 재시작 예약이며, 화면이 준비됐다는 뜻은 아닙니다. 클라이언트는 끊김 이후 `GET`을 다시 호출해 `restart_pending:false`, `revision == applied_revision` 및 실제 `state`를 확인합니다. KakaoTalk Function은 재시작되지 않으므로 Wine 데이터와 로그인 세션은 그대로 유지됩니다.

## 배포 시 Wine 데이터 보존

API Function 설정에서 컨테이너 경로 `/data/wine`을 영구 저장 경로로 지정하세요. Dockerfile의 Wine prefix는 `/data/wine/win64`입니다. 이 볼륨을 유지하면 컨테이너를 다시 배포해도 Wine 환경, 설치된 카카오톡, 로그인 세션을 재사용합니다.

시작 스크립트는 prefix에 카카오톡 실행 파일이 있으면 설치 프로그램 다운로드와 재설치를 건너뜁니다. 영구 저장 경로가 연결되지 않았거나 실행 파일이 없을 때만 최신 공개 설치 프로그램을 내려받아 설치합니다. `/data/settings`는 화면 비밀번호와 설정용으로 별도 영구 저장 경로로 지정해야 합니다.

## Wine 데이터 삭제와 설치 API

Wine 환경이나 카카오톡 설치가 손상됐을 때는 **삭제와 설치를 별도 요청**으로 진행합니다. 기존 데이터를 비운 뒤 자동 설치하지 않으므로, 삭제 결과를 확인하고 별도로 설치를 시작할 수 있습니다.

### 1. Wine 데이터 삭제

`DELETE /v1/wine/data`는 Bearer 제어 토큰과 확인 문자열 `DELETE_WINE_DATA`를 요구합니다.

```bash
curl -X DELETE \
  -H "Authorization: Bearer $KAKAO_CONTROL_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"confirm":"DELETE_WINE_DATA"}' \
  https://api.bluewaikiki.top/kakao_talk/v1/wine/data
```

요청을 접수하면 API가 Wine 프로세스를 종료하고 기본 Wine prefix `/data/wine/wine64`의 내용만 삭제한 뒤 컨테이너를 재시작합니다. 볼륨 객체는 삭제하지 않으며 `/data/settings`의 화면 비밀번호와 설정도 보존합니다. 재시작 후 설치 단계는 `install_required`가 되고 자동 설치는 대기합니다. `202 Accepted`는 삭제 작업 접수를 뜻하므로, 완료 뒤 `GET /v1/install`에서 `install_available:true`를 확인합니다.

Wine 환경과 카카오톡 로그인 세션은 삭제됩니다. 다시 설치한 뒤 카카오 계정 로그인과 모바일 인증을 해야 할 수 있습니다.

### 2. 설치 시작 또는 실패한 설치 재시도

삭제가 끝난 뒤 `POST /v1/wine/install`을 호출하면 컨테이너를 재시작해 Wine 환경만 준비합니다. `wine_ready`가 된 뒤 `POST /v1/kakao/install`을 별도로 호출하면 카카오톡 설치 파일 다운로드와 설치가 시작됩니다.

```bash
curl -X POST \
  -H "Authorization: Bearer $KAKAO_CONTROL_TOKEN" \
  https://api.bluewaikiki.top/kakao_talk/v1/wine/install
```

요청 접수 시 `202 Accepted`와 `restart_pending:true`를 반환합니다. 설치가 이미 진행 중이거나 삭제/설치 전 상태이면 `409`를 반환합니다. 이 요청은 Wine 환경 준비만 시작합니다. Wine 준비 완료 뒤 `/v1/kakao/install`을 별도로 호출해야 KakaoTalk 설치가 시작됩니다.

최초 컨테이너 시작 시 Wine 환경 준비를 진행한 뒤 `wine_ready`에서 대기합니다. 삭제 API로 초기화한 뒤에는 `POST /v1/wine/install` 요청이 있어야 Wine 준비가 시작됩니다. 설치 진행은 `GET /v1/install` 또는 `GET /healthz`에서 확인하고, Wine Mono 창과 카카오톡 설치 창은 서로 다른 단계에서 처리합니다.
## 결과 모델 검토

요청 접수와 실제 작업 완료는 구분합니다. 작업 중, 모바일 인증 대기, 완료, 실패, 결과 확인 불가를 구별하고, 실패 시 원인과 사용자가 취할 조치를 반환하는 방향입니다. 같은 내용의 별도 요청도 순서대로 하나씩 처리하고 매 전송 전후 상태를 비교해 메시지가 새로 표시되었는지 확인합니다. 시간도 참고하지만 시간만으로 동일 메시지를 구분할 수는 없습니다. 화면 표시 확인이 상대방의 수신이나 읽음을 뜻하지는 않습니다. 전송 여부를 확인할 수 없는 경우 성공으로 단정하지 않습니다.

오늘·어제·2일 전·3일 전까지 총 4개 달력 날짜에 마지막 대화가 있는 방을 카카오톡 최신 표시 순서 그대로 반환합니다. 예를 들어 한국 날짜로 11월 30일에 조회하면 11월 27~30일이 포함됩니다. 일반·단체·오픈채팅과 사업체 채널·알림톡 등 방 종류에 따른 자동 제외는 하지 않습니다. 오래된 방은 사용자가 모바일에서 메시지를 보내 최근 목록으로 올립니다. 사용자가 직접 방을 제외하는 기능은 이후 검토합니다. 방은 목록에서 선택하거나 정확히 일치하는 명칭으로 지정합니다. 동명 방은 순서대로 보여주며, 이름만 지정하면 가장 최근에 표시되는 일치 방을 대상으로 합니다. 목록 갱신으로 선택한 대상을 확인할 수 없으면 재조회·재선택을 요청하고 전송하지 않습니다. 목록 식별자와 유효 기간, 화면의 오늘·어제·날짜 표시 해석 및 판독 실패 처리는 실제 PC 카톡 환경에서 검증 후 정합니다. 날짜 기준은 한국 시간으로 검토하고 구현 시 확정합니다. 결과가 불확실한 전송은 자동 재전송하지 않으며 요청 재시도와 의도적인 별도 전송의 구별은 설계합니다.

## 보안 및 개인 정보

- 외부 API의 HTTPS와 접근 인증은 서버 설치자가 자신의 운영 환경에 맞게 구성합니다.
- 아이디·비밀번호는 인증된 HTTPS 연결로만 전달하고 인증 처리에 필요한 최소 시간만 보유하는 방향으로 설계합니다. 비밀번호를 로그·URL·저장소에 남기거나 영구 저장하지 않습니다. 세부 보안 설계와 실행 환경은 검증 전입니다.
- 대화와 메시지 본문, 인증 토큰을 운영 로그에 기록하지 않습니다.
- 서버 내부 GUI 접근은 제한합니다.

## 수신·대화 조회

메시지 수신과 대화 내용 조회는 이번 목표에서 제외하고 나중에 검토합니다. 전송한 메시지의 표시를 확인하는 작업은 전송 결과 검증에 한정합니다. 카카오톡 GUI 자동화는 공식 카카오 대화 API가 아닙니다.
