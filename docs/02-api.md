# API

> 기준 소스: main 7a38dd9 (2026-12-29 KST). FastAPI 경로 및 현재 지원 범위를 정리합니다. 실제 공급자·운영 성공은 [검수 기록](test-runs/)을 참고하세요.

## 호출 및 인증 경계

공개 웹 URL은 `https://<웹_URL>/<서비스명>/`, 공개 API 기준 주소는 `https://<API_URL>/<서비스명>` 형식입니다. Origin은 path 없는 `https://<웹_URL>` 및 `https://<API_URL>`로 구분합니다. 현재 소스는 운영 배포 환경의 origin과 기본 주소를 고정하고 있으므로 이 표기의 URL을 바꿔 입력하는 것만으로는 다른 서버에 등록되지 않습니다. API Gateway는 일반 앱·채팅·명시된 개발자 요청을 Desktop으로 전달하고, 등록 화면은 Viewer와 Desktop에서 독립 검증합니다. 서버 내부 주소·도구를 외부 앱 인증으로 호출할 수 있는 것은 아닙니다. [Caddy 없는 localhost 전용 실행기](local-without-caddy.md)는 독립 격리 서버에서 짧은 실제 native 기기 자격을 준비해 같은 머신에서만 코드 입력을 생략합니다. 이 공개 Gateway의 일반/개발자/화면 브라우저 인증은 고정 운영 origin을 그대로 요구합니다. 다른 도메인·서비스명에 배포할 때는 웹 `index.html`의 API 기준 주소/정확 origin, `app/main.py`·`app/gateway.py`의 등록 브라우저/CORS 검증 및 `PUBLIC_API_URL`의 경로 접두어, `app/handler/privileged_viewer.py`·`app/handler/manual_viewer_policy.py` 및 `app/viewer/screen_transport.py`의 단기 권한·화면 WebSocket/프레임 origin, Viewer의 관리 페이지/클라이언트, Qt의 기본 HTTPS 주소를 일관되게 점검해야 합니다. 문서 변경은 실제 운영 주소 설정이나 인증 코드 변경을 의미하지 않습니다.

- 웹: 정확한 origin, X-Kakao-App-Browser: 1, credentials:include. 등록 기기 쿠키 __Host-kakao_app_device (API 호스트 전용 Secure/HttpOnly/SameSite=Strict). 일반 앱 세션 발급 뒤 Authorization: Bearer로 앱 토큰 전달.
- Qt/native: X-Kakao-Device-Authorization: Bearer로 유효 기기 토큰 전달, 일반 앱 세션 발급 뒤 Authorization: Bearer도 전달. 웹 쿠키 인증과 구분합니다.
- 기기 코드 발급/철회는 서버 관리자가 별도 승인된 터미널 방식으로 수행합니다. 코드 5분, 권한 30일, 앱 세션 최대 1시간. 유효 기기와 세션뿐 아니라 각 실행 단계의 실제 UIA/창 소유권을 다시 확인합니다.
- API는 카카오 계정 아이디/비밀번호를 직접 받지 않습니다. 실제 GUI에서 사용자 직접 로그인·모바일 인증을 수행하고, 서버 연결 해제와 카카오 계정 로그아웃은 별개입니다.
- 일반 사용자 요청의 OCR 기반 자동화는 managed 환경의 handler에서 uia_only_ocr_disabled(409)로 차단됩니다. 공개 Gateway의 허용 목록이 먼저 거부하면 403 등 별도 권한 오류가 발생합니다. UIA/Win32 증거 경로를 사용하며 사진의 잘라낸 화면 이미지 확인은 OCR 텍스트 판독이 아닙니다.

## 일반 앱 API

아래 경로는 특별히 표시하지 않으면 /v1/desktop-app 하위입니다. 유효 등록 기기 및 별도 앱 세션을 모두 요구하며 기기 등록/확인/세션 발급 등은 각자 필요한 인증이 다릅니다. 반환 데이터는 no-store입니다. 구체적 구현은 [일반 앱](desktop-app.md)을 참고하세요.

| 메서드 | 경로 | 요청·응답 |
| --- | --- | --- |
| POST | /enroll | JSON {code}. 일회용 코드 교환. 웹: 등록 쿠키·registered·expires_at·favorite_scope_id, native: 기기 토큰 등 등록 정보 |
| GET | /device/check | 기기 유효 여부·만료. 등록 웹에는 비밀이 아닌 local migration scope ID도 반환 |
| POST | /device/forget | 웹 등록 인증/화면 쿠키 제거와 해당 앱 연결 무효화, 서버의 공유 즐겨찾기는 삭제하지 않음 |
| POST | /session | 빈 JSON {}. 등록 기기에서 일반 앱 세션 발급; session_token, expires_at (웹은 scope ID 포함). 새 세션은 기존 같은 기기 세션 무효화 |
| POST | /session/logout | 앱 서버 연결 해제 및 관련 단기 권한 종료; 카카오 계정 로그아웃 아님 |
| GET | /status | 설치/실행 및 정확한 UIA 로그인 상태. account_state, account_state_reason, account_state_source, client_process_state, client_window_state 등 |
| GET/POST | /lifecycle | 조회 또는 action:start 요청만 지원; 종료·재시작은 이 앱 경로에서 거부 |
| POST | /wine/install, /kakao/install | 등록 앱의 기존 설치 요청 별칭, 현재 설치 단계·실행 환경·작업 충돌 검증; 202는 접수. 일반 웹은 독립 개발자 설치 도구 제공 |
| POST | /kakao/logout | {confirm:boolean}의 명시 확인 경로가 존재하나 검증된 실제 로그아웃 동작이 없어 차단 |
| GET | /rooms | 현재 검증된 최근 5개와 공유 즐겨찾기. foreground_only=true이면 가려진 창을 자동 재활성화하지 않음 |
| POST | /rooms | {action:"open" 또는 "favorite" 또는 "unfavorite",id}; 재연결만 {action:"rebind",id,favorite_id}. action에 따른 검증된 결과 |
| POST | /favorites/migrate | 등록 웹 전용 {scope_id,items:[{id,name,kind}]} 최대 20개, 기존 로컬 자료 이전. 결과 state:migrated, imported, already_handled. 로컬 ID는 이전 수신 확인 전용 |
| GET | /room?room_id=… | 해당 세션의 실제 활성 방에서 가시 말풍선 조회. messages, read_state, media_count 등 |
| POST | /action | {action:"draft",room_id,text} 또는 {action:"send",room_id,text,request_id:UUID4}. 작성/전송 분리 |
| GET | /send/{request_id} | 해당 등록 기기의 요청 원장 상태만 확인; 새 전송 없음 |
| POST | /photo | 현재 방 검증 후 사진 전송; 원시 이미지 바이트와 X-Kakao-Room-Id, X-Kakao-Request-Id(UUID4), Content-Type 필요 |
| GET/POST | /media | 파일 보관함 목록/원시 파일 업로드. 자동 채팅 첨부 아님 |
| GET | /media/{id} | 공유 보관 파일 다운로드. preview는 X-Kakao-Room-Id로 최신 해당 방 조회 권한 추가 검증 |
| GET | /windows-download/default/status, /windows-download/default | 예외적으로 공개 읽기 전용: 운영자가 설치한 검증 기본 ZIP 상태/다운로드 |
| GET | /windows-build/availability | 등록 기기별 별도 서버 승인 및 설정 확인 |
| POST | /windows-build | {request_id:UUID4,basename}; 별도 승인 기기의 실제 Windows CI 빌드 요청, 202는 접수 |
| GET | /windows-build/{request_id}, /windows-build/{request_id}/download | 본인 기기의 요청 상태/검증된 성공 ZIP (원격 빌드 원본 확인 및 실행 ID 일치) |

### 최근 목록과 즐겨찾기

- 정상 채팅 탭/검색 상태 및 두 번의 일치된 UIA 목록을 검증합니다. 최근 최대 5개만 반환합니다. 좁은 일반 패널 또는 명시적 검색창이 필요한 경우 검증된 범위만 사용합니다. 닫힌 검색창을 공개 단축키로 한 번 펼쳐 확인하는 경우에도 텍스트 입력·삭제·전송은 하지 않습니다.
- /rooms 응답 state:recent, list_state:read 또는 unverified, rooms, favorites, favorite_scope:shared. unverified일 때 list_reason을 구분하고 최근 배열은 비워 반환하며 즐겨찾기 메타데이터는 재확인 필요(can_open:false)로 표시합니다.
- recent의 id는 현재 등록 기기+세션의 정확한 행 티켓입니다. name/label/favorite/can_open 및 필요 시 favorite_id를 반환합니다. 공유 favorite ID는 영구 저장된 설정 ID이며 새 세션에서 자동 연결되지 않습니다.
- open 동작은 정확한 현재 행·원문·유일한 실제 이름·동일 네이티브 창·실제 포인터 소유권을 다시 확인합니다. 이미 유효한 즐겨찾기 티켓이 있으면 최신 실제 증거로 선택 행을 재검증하며, 관련 없는 목록 미리보기 변화만으로 행을 추측하지 않습니다.
- rebind는 사용자가 지정한 정확한 현재 행과 공유 즐겨찾기의 동일성 확인입니다. 알려진 방 종류가 있다면 실제 열어서 독립 UIA/MSAA 종류까지 일치해야 합니다. 동명, 선택 행의 검증되지 않은 변화, 저장 종류에 대한 현시점 확인 실패 및 선택 증거 부재 시 차단합니다. 최근 목록 밖 이름만으로 자동 검색·열기하는 기능은 구현되어 있지 않습니다.
- 공유 목록은 유효 등록 기기 전체에서 조회/변경 가능(신규 최대20, 이전 기존 초과분 보존). 기존 원본/브라우저 로컬 이전 정책은 [데이터 저장](03-database.md) 참고.

### 대화 읽기, 작성, 전송

현재 선택된 room_id와 실제 활성 창의 Focus가 일치할 때만 읽거나 작성/전송할 수 있습니다. 응답 메시지에는 확인된 방향(direction), 본문(text), status, 시각(timestamp), 날짜(date) 등 실제 확인 가능한 값을 제공합니다. 일반 메시지 본문으로 확정되지 않는 안정된 UIA 부모 Name은 별도의 raw_parent_name 진단 문자열로 반환할 수 있으며 이를 일반 본문·중복 검사·발신 증거로 취급하지 않습니다. 미분류/미확인 항목을 숨기거나 전체 대화가 읽혔다고 간주하지 않습니다. 사진·파일·동영상은 검증한 UIA 표시 종류(바이너리 형식 증명은 아님)로 구분합니다.

메시지 text는 줄바꿈 포함 최대 512 Unicode 문자/2048 UTF-8 바이트, CRLF를 LF로 정규화하며 나머지 원문을 유지합니다. 단일 줄은 기존 직접 입력, 줄바꿈은 선택한 정확한 쓰기 가능한 UIA/표준 멀티라인 Edit의 전용 안전 경로가 있는 경우만 입력합니다. 확인되지 않으면 실패하며 클립보드/Enter로 대체하여 전송하지 않습니다.

draft는 기존 작성란의 빈 값·포커스 등 확인 뒤 정확한 원문 입력을 검증합니다. send는 확인된 초안의 동일 원문 및 방, 중복 발신, 전송 버튼의 소유권/상태/포커스 검증을 요구합니다. 같은 요청 ID는 재발송하지 않습니다. 결과 예: draft_verified(작성란 확인), blocked/not_dispatched/already_present(미발송 또는 중복 차단), dispatch_unknown/dispatched_unconfirmed(불확실, 조회만), outgoing_bubble_verified(새 발신 표시 확인). delivery_verified:false는 실제 수신/읽음 증거가 없음을 뜻합니다.

### 사진 및 보관함

- photo는 JPEG/PNG/WebP 정지 이미지 한 장, 10 MiB 및 2천만 화소 제한. 원본은 서버에 보관하고 긴 변 최대 2560픽셀 변환 및 메타데이터 제거한 PNG를 전송용 파일로 사용합니다. 원본의 EXIF 등은 삭제된다는 보장이 없습니다.
- 정확한 방과 빈 작성란을 검증하고 임시 파일 경로/파일 선택창/확인창에서 같은 방 소유권·파일명을 확인한 뒤 한 번만 제출합니다. photo_review 또는 전송 결과 미확인 시 실제 화면을 수동 확인합니다. 새 사진 발신 말풍선은 이전 발신 앵커와 이미지 비율·축소 이미지 비교로 확인하며 읽음/수신은 증명하지 않습니다. 임시 전송 파일은 약 5분 뒤 정리됩니다.
- GET /room 응답 status:photo에 선택적 preview_id가 있습니다. 사진 영역이 가려졌거나 전후 화면이 달라지면 데이터가 생략됩니다. GET /media/{id}의 X-Kakao-Room-Id를 포함한 조회에서 현재 활성 방 및 최신 읽기 결과의 preview ID를 확인합니다. 사진 미리보기는 원본 사진이 아닙니다.
- status:file/video의 유형 및 검증된 메타데이터와 보관함의 원본 파일을 이름/시각만으로 연결하지 않습니다. 일반 파일/영상의 자동 카카오톡 전송 경로는 없습니다.
- POST /media에는 원시 파일과 URL 인코딩 X-Kakao-Filename(생략 시 기본 이름)을 전달합니다. 최대 100 MiB, 보관함은 중복 제외 총10 GiB 및 여유 공간 정책. GET /media는 origin이 preview가 아닌 파일을 최대40개, next가 있으면 ?before={next}로 다음 페이지. 파일의 표시 종류는 확장자 기준 photo/video/file입니다. 저장함은 채팅 발송하는 API가 아닙니다.
- 모든 파일 조회/업로드는 기존 등록 기기 및 앱 세션 필요. Content-Disposition 파일 다운로드 및 no-store, nosniff 등 보호 헤더가 적용되며 공개 정적 경로 없음. [데이터 저장](03-database.md)의 영구 저장/수집 정책 참고.

## 개발자 및 등록 화면 연결

| 경로 | 인증·기능 |
| --- | --- |
| POST /v1/desktop-app/privileged/session | 정확한 웹 origin, 등록 쿠키, 일반 앱 Bearer, 빈 JSON {}. 최대15분 별도 개발자 토큰 및 별도 화면 쿠키 발급 |
| GET /v1/desktop/privileged/validate, POST /v1/desktop/privileged/logout | 동일 기기 및 개발자 권한 재검증/종료 |
| /v1/desktop/chat-send/accessibility/* 등 | 명시된 개발자 UIA 창·검색·작성란·원문·원소 동작·읽기/전송·진단. 실제 허용 메서드/경로는 app/handler/manual_viewer_policy.py |
| WebSocket /viewer/registered-websockify | API origin 및 등록/별도 화면 쿠키; 내부 검증 및 스트림 중 재검증 |
| POST /v1/wine/install, /v1/kakao/install, /v1/kakao/reinstall | 독립 개발자 설치 버튼 및 지원되는 설치 패키지 재설치. 실제 설치 단계/충돌 검증 필요 |
| GET /v1/desktop/notification-previews | 권한 있는 개발자에게 기존 설정·감시 상태 및 보존 자료 조회; 신규 OCR 기반 본문 수집은 중단 |

화면 쿠키 __Host-kakao_screen_session은 API 호스트 전용 Secure/HttpOnly/SameSite=Strict. 내부 RFB 인증을 서버에서 처리하며 암호/쿠키 값을 JSON, URL, JS 저장소로 반환하지 않습니다. 일반/개발자/화면 토큰은 서로 대체하지 않으며 새 일반 세션·철회·종료·만료에 따라 무효화합니다. Wine 데이터 초기화/삭제, 별도 채팅 아카이브 접근, 제어 토큰 전용 관리 작업은 개발자 허용 목록 밖입니다.

재설치의 JSON {confirm:"REINSTALL_KAKAO",request_id:UUID4}. 같은 ID 재작업 금지, 충돌 409, 202는 접수. 설치 상태 reinstall_status 확인. 검증된 설치 경로의 프로그램만 교체하고 사용자 데이터/Wine 환경은 보존합니다. 별도 DELETE /v1/wine/data 경로와 다른 작업이며 공개 앱 권한에서 사용할 수 없습니다.

## 폐기·내부·호환 경로 및 오류

- 직접 카카오 자격증명 POST /v1/session/login, /v1/session/login/step, /v1/desktop-app/kakao/login 및 구 비밀번호 기반 /v1/desktop/session 이하: 410 폐기. 구 raw /viewer/websockify 및 내부 인증/전달 경로는 공개 Gateway를 통해 접근할 수 없습니다.
- 초기 설계의 GET /v1/chats, POST /v1/chats/open, POST /v1/messages는 Desktop의 503 미지원 스텁이며 현재 공개 Gateway 허용 목록 밖입니다. 4일 날짜별 방 조회와 가장 최근 동명 방 자동 선택은 현행 기능이 아닙니다.
- /internal/v1/chat/*, /internal/v1/self-chat/* 및 내부 검증 경로는 기존 제어 권한을 사용하는 별도 내부 기능이며 일반 앱으로 호출하지 않습니다. 기존 별도 메시지 이력/로그인 구현 코드가 남아 있어도 일반 앱 인증으로 해당 기능 사용을 의미하지 않습니다.
- GET /v1/desktop/chat-send/app-rooms와 POST 별칭은 일반 앱 기기/세션 인증을 적용합니다. 신규 연동은 /v1/desktop-app/rooms 사용.
- GET /healthz는 서비스 상태 확인용이며 카카오톡 로그인 성공을 증명하지 않습니다. 401 권한 만료/없음, 403 권한·origin 거부, 409 창/행/작업/상태 충돌 또는 증거 미확인, 410 폐기, 413 크기 초과, 422 잘못된 요청, 503 공급자/서버 저장소 불가, 507 보관 공간 부족 등을 구분합니다. 구체적인 고정 detail.code 및 state로 판단하고 HTTP 성공/202만으로 실제 발송을 단정하지 않습니다.

지속적 저장 정책은 [데이터 저장](03-database.md), 일반 앱의 인증/설치·Windows 빌드 절차는 [일반 앱](desktop-app.md), [기기 등록](qt-desktop-device-registration.md), [Windows 빌드](windows-web-build.md)를 참고하세요.
