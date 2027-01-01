# API

> 기준 소스: main `3cb8302` (2026-12-29 KST). FastAPI 경로 및 현재 지원 범위를 정리합니다. 실제 공급자·운영 성공은 [검수 기록](test-runs/)을 참고하세요.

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
| POST | /status | JSON `{}`. 인증된 새 앱 세션 최초 로그인 확인 전용. 기본 상태 응답 + `initial_recent_state` (`ready`와 표준 `initial_recent` 목록, `fallback`, `blocked`, `consumed`)를 반환. 로그인 미확인 시 marker 생략. 정상 활성 메인 Chats·빈 검색·정확 native/행 원문 두 표본 확인으로 읽기 전용 최근 조회; 기존 상태 GET/수동 갱신과 분리. |
| GET/POST | /lifecycle | 조회 또는 action:start 요청만 지원; 종료·재시작은 이 앱 경로에서 거부 |
| POST | /wine/install, /kakao/install | 등록 앱의 기존 설치 요청 별칭, 현재 설치 단계·실행 환경·작업 충돌 검증; 202는 접수. 일반 웹은 독립 개발자 설치 도구 제공 |
| POST | /kakao/logout | {confirm:boolean}의 명시 확인 경로가 존재하나 검증된 실제 로그아웃 동작이 없어 차단 |
| GET | /rooms | 읽기 전용: 이미 활성화된 정확한 메인 채팅 목록의 최근 최대5개와 공유 즐겨찾기. `foreground_only=true` 호환 query 포함 모두 창 활성화/탭 변경/검색창 펼침 없음. |
| POST | /rooms/refresh | JSON `{}`. 등록 기기+앱 세션의 최초 1회 로그인 확인 후 목록 조회 또는 **명시적 목록 새로고침** 실행: 정확한 메인 창을 검증해 상단 활성화·필요한 채팅 탭/검색 구조 확인 후 최근 목록을 갱신. `/rooms`와 같은 목록 응답. |
| POST | /rooms | 기존 {action:"open"/"favorite"/"unfavorite",id}, {action:"rebind",id,favorite_id}; 정확 recent 행 연결 및 열기 {action:"favorite_open_recent",id,favorite_id}; 명시 즐겨찾기 열기 {action:"favorite_prepare_auto",id}, 선택/정리 {action:"favorite_select_auto"/"favorite_cleanup_auto",id,favorite_id}; 읽기 전용 실제 창의 명시 작성 연결 {action:"favorite_bind_search",id}, 선택/정리 {action:"favorite_select_write"/"favorite_cleanup_write",id,favorite_id}; 기존 favorite_open_auto/favorite_open 및 favorite_confirm_write/confirm/confirm_visible/confirm_existing/cancel 호환. 아래 상태 계약 참고 |
| GET | /favorites | 등록된 앱 세션의 저장 즐겨찾기 메타데이터만 조회. 최근 목록/창 활성화·검색/메시지 정보 조회 없음 |
| POST | /favorites/migrate | 등록 웹 전용 {scope_id,items:[{id,name,kind}]} 최대 20개, 기존 로컬 자료 이전. 결과 state:migrated, imported, already_handled. 로컬 ID는 이전 수신 확인 전용 |
| GET | /room?room_id=… | 해당 세션의 실제 활성 방에서 가시 말풍선 조회. messages, read_state, media_count 등 |
| POST | /send-flow | **일반 웹/localhost 원클릭 텍스트 전송**: `{room_id,text,request_id:UUID4}`. 서버가 영속 ID 예약 후 순차 작성·검증·전송·빈 작성란+신규 발신 확인, HTTP202 접수/상태. |
| GET | /send-flow/{request_id} | 같은 등록 기기의 flow 상태/가능한 읽기 전용 사후 확인. 동일 ID 재발송 없음. |
| POST | /action | 기존 Qt/호환 단계별 `{action:"draft",room_id,text}` 또는 `{action:"send",room_id,text,request_id:UUID4}`. 작성/전송 분리 |
| GET | /send/{request_id} | 기존 텍스트/사진의 해당 기기 요청 원장 상태 확인; 새 전송 없음 |
| POST | /photo | 현재 방 검증 후 사진 전송; 원시 이미지 바이트와 X-Kakao-Room-Id, X-Kakao-Request-Id(UUID4), Content-Type 필요 |
| GET/POST | /media | 파일 보관함 목록/원시 파일 업로드. 자동 채팅 첨부 아님 |
| GET | /media/{id} | 공유 보관 파일 다운로드. preview는 X-Kakao-Room-Id로 최신 해당 방 조회 권한 추가 검증 |
| GET | /windows-download/default/status, /windows-download/default | 예외적으로 공개 읽기 전용: 운영자가 설치한 검증 기본 ZIP 상태/다운로드 |
| GET | /windows-build/availability | 등록 기기별 별도 서버 승인 및 설정 확인 |
| POST | /windows-build | {request_id:UUID4,basename}; 별도 승인 기기의 실제 Windows CI 빌드 요청, 202는 접수 |
| GET | /windows-build/{request_id}, /windows-build/{request_id}/download | 본인 기기의 요청 상태/검증된 성공 ZIP (원격 빌드 원본 확인 및 실행 ID 일치) |

### 최근 목록과 즐겨찾기

- 일반 웹/Qt의 새 앱 세션 최초 Step 2 로그인 확인은 인증된 `POST /status {}`를 FIFO의 한 요청으로 처리합니다. 실제 보호 로그인 폼이 배제되고 정확한 설치 메인이 전경/최상단이며 Chats와 검색어 빈 값이 양성 확인되면 두 번 같은 native 최근 행을 확인해 `ready`와 `initial_recent`(표준 목록)를 같이 반환하므로 추가 목록 요청이 없습니다. 이름 중복 행은 기존과 같이 조작 불가입니다. Friends/가려진 창 또는 첫 정상 조회 불가의 `fallback`에서 기존 최초 한 번 목록 요청만 허용합니다. 알려진 검색어, 표본/신원 변경, 실행·수동 화면·미확인 전송/초안 충돌은 `blocked`(고정 `initial_recent_reason`), 이미 사용/만료한 첫 조회는 `consumed`; 목록을 내주거나 자동 재시도하지 않습니다. 로그인 미확인은 marker 없이 상태만 반환하며 다음 명시 상태 확인에서 이어갈 수 있습니다. 첫 확정 실행은 성공·실패·취소 여부와 무관하게 자동 재시도하지 않습니다. 이후 상태 확인/방 전환은 목록을 자동 갱신하지 않습니다. 사용자가 **목록 새로고침**을 누르면 `POST /v1/desktop-app/rooms/refresh`에 빈 객체 `{}`를 보내고, 정확한 메인 X11 XID·설치 PE 프로세스/PID/시작시각·네이티브 HWND/PID/기하/foreground와 실제 top-level 창 증거를 전후 검증합니다. 정상 채팅 탭/검색 상태 및 두 번의 일치된 UIA 목록만 최근 최대5개를 반환합니다. 최초 조회/명시 refresh에서만 필요한 채팅 탭 이동이나 닫힌 검색창을 공개 단축키로 한 번 펼칠 수 있으며 검색어 입력·삭제·기존 대화창 닫기·전송은 하지 않습니다. `GET /rooms`는 활성 메인에서의 읽기 전용 관측(기존 foreground_only query 무관), 다른 창 활성화나 탭/검색 상태 변경 없음.
- `GET /rooms`, `POST /rooms/refresh`의 목록 응답은 `state:recent,list_state:read/unverified,rooms,favorites,favorite_scope:shared`. unverified일 때 `list_reason` 구분, 서버는 최근 배열을 비워 반환하고 공유 즐겨찾기 메타데이터는 can_open:false입니다. 클라이언트는 현재 연결 세션의 이전 성공 목록/대화 표시를 보존하되 이전 행의 조작을 잠그고 사용자 명시 새로고침으로 새 증거를 확인합니다. 연결 해제·기기/세션 무효화·재등록 시 이전 목록을 지웁니다.
- 새 명시 refresh는 서버의 실제 desktop transaction을 사용하며 활성 설치/재시작 및 live 개발자·화면 grant, 알려진 미해결 전송/현재 작성란 상태가 충돌하면 차단합니다. 주요 오류: `app_recent_manual_active`, `app_recent_lifecycle_busy`, `app_recent_send_pending`, `app_recent_draft_pending`, `app_main_activation_unverified`. 실제 이전 초안/연결 증거를 임의 삭제하거나 전송하지 않습니다. 이런 차단 시 HTTP409 또는 unverified 목록 응답으로 판단; 기존 UI를 유지하며 사용자가 원인을 해소 후 명시 refresh. 서버 재시작 뒤 메모리의 과거 방/초안 티켓을 자동 복원하는 기능은 아니며 기존 영속 전송 원장과 실제 작성란 가드는 유지합니다.
- recent의 id는 현재 등록 기기+세션의 정확한 행 티켓입니다. name/label/favorite/can_open 및 필요 시 favorite_id를 반환합니다. 공유 favorite ID는 영구 저장된 설정 ID입니다. 새 세션에서도 사용자가 직접 클릭하고 서버의 동일 native 창 검증 증거가 재확인될 때만 즉시 활성화합니다(검색/기존 미확인 창의 공유 pin은 읽기 전용이며 별도의 정확 recent 또는 fresh search 행 명시 연결 증거만 fresh 쓰기 토큰 허용). 자동/백그라운드 활성화는 없습니다.
- open 동작은 정확한 현재 행·원문·유일한 실제 이름·동일 네이티브 창·실제 포인터 소유권을 다시 확인합니다. 이미 유효한 즐겨찾기 티켓이 있으면 최신 실제 증거로 선택 행을 재검증하며, 관련 없는 목록 미리보기 변화만으로 행을 추측하지 않습니다. 검증된 기존 창 전환 직후 `recent_revalidate:true`는 이전에 정상 표시한 composite 원문 행의 **명시 open** 재검증 가능 상태입니다. 새 목록이 아닙니다. 동일 메인 root·전체 원문·유일성·기하를 새로 확인한 경우에만 열고, 성공한 open은 이 상태를 유지한다면 같은 불리언을 반환합니다. 불일치·사라짐·중복·세션/권한 변경 시 차단하고 목록 새로고침을 안내합니다. 이 상태에서 favorite 추가/재연결 mutation 및 과거 durable ID를 과거 행 티켓으로 여는 동작은 허용하지 않습니다.
- 기존 open/rebind는 호환용 정확한 현재 행 티켓 경로를 유지합니다. 새 일반 웹/Qt는 즐겨찾기 클릭 시 이미 검증한 동일 native 창이 존재하면 명시 검색 없이 먼저 활성화합니다. 별도 창이 없으면 정확한 새 검색 결과를 한 번의 명시 클릭에서 읽기 전용으로 엽니다. 연결되지 않은 실제 동일 이름 창은 인라인 확인이 필요하며 작성 연결은 별도 사용자 선택입니다. 웹·Qt에서는 모달 팝업 대신 화면 안의 확인/취소 버튼을 사용합니다. 자동/백그라운드 검색은 없으며 전체 목록 공급자가 미지원이면 현재 온전히 노출된 정확 후보 한 개와 다른 이름으로 긍정 확인된 나머지 행만 별도 경고와 확인으로 열 수 있습니다. 실제 query/원문/신원·종류 충돌은 계속 차단하며, 종류 메타데이터만 누락된 경우는 읽기 전용 조건을 적용합니다.

#### 즐겨찾기 검색 → 방 열기 → 최근 목록 복귀

같은 등록 기기와 앱 세션이 필요합니다. 모두 기존 `POST /v1/desktop-app/rooms`이며 임의 검색어·HWND·좌표를 받지 않습니다. 기존 클라이언트의 open/rebind는 유지합니다. 아래 ID는 형식만 설명하는 합성 예입니다.

```json
{"action":"favorite_prepare_auto","id":"FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF"}
```

서버는 먼저 현재 유효 등록 기기·앱 세션, 공유 저장 레코드의 exact ID/이름/종류, 같은 설치 Kakao native 프로세스와 열린 창 인벤토리, 중복 이름 부재, foreground/다른 작업 가드를 검증합니다. 이전에 명시 확인하여 실제 창과 렌더 구조까지 검증한 exact native XID/HWND/Linux·Win32 PID/start와 record 증거가 일치하면 검색 없이 곧바로 동일 창을 네이티브 활성화하고 새 room_id를 발급합니다. 이 휘발성 pin은 Desktop 프로세스 메모리에만 보존하며 다른 등록 브라우저의 세션 token이나 write 권한을 전달하지 않습니다. 동일 세션의 검증된 기존 권한 및 아래 명시 recent 또는 fresh search 행 연결의 강한 증거를 제외하면 공유 pin의 결과는 읽기 전용입니다. 기존 room_id, 초안 및 전송 토큰 자체는 결코 공유하지 않습니다.

```json
{"state":"favorite_reactivated","favorite_id":"FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF","room_id":"RRRRRRRRRRRRRRRRRRRRRRRRRRRRRRRR","name":"합성 대화방","room_kind":"unknown","room_access":"read_only"}
```

기존 저장 방에 대한 강한 작성 증거가 없으면 최근 목록을 확인하고 해당 실제 행을 선택한 다음 화면 내 **연결해 열기**를 명시 선택합니다. 일반 열기와 취소는 연결하지 않습니다. 서버는 현재 fresh recent의 opaque row ticket과 exact favorite ID만 받으며 임의 이름·좌표·ID 추측을 허용하지 않습니다.

```json
{"action":"favorite_open_recent","id":"TTTTTTTTTTTTTTTTTTTTTTTTTTTTTTTT","favorite_id":"FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF"}
```

실제 전체 composite Name(제목/인원수뿐인 행 제외), 모든 후보의 유일성, 동일 native 메인 root, 클릭 직전 재검증, 실제 별도 창 열기·foreground/stack·paint, XID/HWND/Linux·Win32 PID/start와 동일 저장 레코드를 확인합니다. 이미 저장된 kind가 알려져 있으면 최초 연결/일반 recent OPEN에서 독립적으로 확인된 현재 종류도 일치해야 합니다. 저장 kind unknown이고 완료된 header 검사의 긍정적 metadata_missing인 경우 추정 종류 없이 그대로 unknown으로만 연결할 수 있습니다. 종류 충돌/검사 실패는 차단합니다.

```json
{"state":"opened","favorite_id":"FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF","room_id":"RRRRRRRRRRRRRRRRRRRRRRRRRRRRRRRR","name":"합성 대화방","room_kind":"unknown","write_evidence":"exact_recent_row","bound_kind":"unknown"}
```

이후 정확히 같은 native incarnation의 `favorite_reactivated`에서 `write_evidence:"exact_recent_row",bound_kind`가 확인되면 다른 유효 등록 세션도 fresh write room_id를 받을 수 있습니다. 신규 `opened`에서 `room_kind`와 `bound_kind`는 동일해야 합니다. 직접 재활성화에서만 현재 종류 unknown이면서 이전 동일 native 창에서 독립 증명된 bound_kind가 알려져 있을 수 있습니다. 이 경우 저장 kind를 임의 추정·갱신하지 않습니다. 미확인 기존 창 확인/visible-only 검색의 읽기 전용 pin은 자동 승격하지 않습니다. 이 증거는 현재 Desktop 프로세스 메모리에 한하고 목록 상태·방 신원·권한이 바뀌면 다시 확인합니다. 실제 native 작성 및 전송에 적용되는 별도의 입력·원문·미해결 전송·중복 가드는 그대로 유지합니다.


이미 열린 정확한 이름의 고유 창은 있으나 현재 레코드와 연결하는 강한 증거가 없다면 `favorite_existing_candidate`, `verification:"existing_window"`, `favorite_id`, `confirmation_id`, `name`을 반환합니다. 아직 어떤 창도 활성화하지 않았습니다. 명시적으로 화면 내 해당 창을 확인했을 때만 `favorite_confirm_existing` (id=confirmation_id, favorite_id=저장 ID)을 요청하며 읽기 전용으로 제한합니다. 실제 chat 구조를 native로 검증하는 단계에서 본문 해석 실패와 창 식별을 분리합니다. 동일 native scope/행/원문 재확인을 거친 unresolved 부모 Name이나 긍정적으로 증명된 media 행은 실제 chat 구조 증거로 인정할 수 있으나, 원문 자체를 `status:read`로 변환하거나 어떤 내용도 추정하지 않습니다. 본문 미확인/사진은 GET /room의 partial 데이터·원문 구분·placeholder로 표시합니다. 동일 foreground·렌더·방 종류 증거 및 권한 가드 불충족은 계속 차단합니다. 취소는 동일 `favorite_cancel`이고 기존 창 확인에는 검색어 변경이 없습니다. 동명·권한 변경·새 native incarnation은 자동 연결하지 않습니다. 서버가 재시작하면 과거 native pin은 소멸합니다.

**이미 열린 방 + 현재 최근 5개의 정확한 행:** `favorite_prepare_auto`가 기존의 강한 native pin을 찾지 못했더라도, 서버에 남은 최근 행 ticket과 이 세션의 명시적인 별/재연결 기록이 모두 같으면 정확한 행을 다시 열어 검증합니다. 그렇지 않고 단일 전체 원문 행만 있으면 위 기존 창 후보에 선택 필드 `recent_match`(현재 표시된 행의 전체 라벨)를 포함합니다. 새 클라이언트는 자기 목록의 정확한 행을 비교해 한 번만 **연결해 열기**를 제시합니다. 명시 선택하면 같은 confirmation_id와 favorite_id로 `favorite_confirm_write`, 취소하면 `favorite_cancel`입니다. 예전 클라이언트가 `favorite_confirm_existing`을 보내면 그대로 읽기 전용입니다. 확인 시점에 저장 기록·전체 원문·행 유일성·방 종류·실제 native 창의 incarnation·foreground까지 다시 일치해야 `favorite_reactivated`, `write_evidence:"exact_recent_row"`, `bound_kind`, `recent_revalidate:true`와 새 room_id를 반환합니다. 이름만 맞거나 행이 바뀌면 작성 권한을 주지 않습니다. API 호출 자체가 메시지를 입력하거나 보내지는 않습니다.

열린 창이 없으면 `favorite_prepare_auto`에서 정확한 메인 창의 빈 검색란·소유 query·완전하거나 온전히 노출된 유일한 정확 raw 후보를 증명하고 `favorite_ready, confirmation_id, favorite_id`를 반환합니다. 이어 같은 등록 세션이 `favorite_select_auto`와 해당 30초 단일 nonce를 보내면 새 current row/query/native host/point를 검증한 후 한 번만 열고, `favorite_reactivated, room_access:"read_only", cleanup:true, room_id, name, favorite_id, room_kind`를 반환합니다. 자동 후보의 nonce는 선택 또는 취소 이외의 legacy 명시 확인에 사용할 수 없습니다. UI는 말풍선을 먼저 읽고 `favorite_cleanup_auto`에 정확한 **room_id**와 favorite_id를 보내 작업 소유 query만 정리하고 정확 창을 복귀시킵니다. 성공은 `favorite_cleaned`; 별도 최근 갱신은 사용자가 선택합니다. 전체 결과 미확인은 화면 밖 동명이 없다는 증거가 아니며 자동 결과는 읽기 전용입니다. 기존 단일 요청 favorite_open_auto는 호환용입니다.

**선택적 작성 연결:** 현재 검증된 read-only 방에서 사용자가 **작성 연결**을 선택해야 `favorite_bind_search`를 실행합니다. 정확 composite 원문 행(제목/인원수뿐인 행 제외), 현재 native XID·HWND·PID/start, 저장 record와 노출 유일 후보 검증 후 `favorite_write_candidate, verification, confirmation_id, favorite_id, name, label`을 반환합니다. 사용자가 실제 원문을 비교하고 확인하면 같은 nonce의 `favorite_select_write` 한 번만 허용합니다. 실제 선택된 원문 행과 이전에 검증된 **동일 native 창 incarnation**, foreground/stack/paint/종류를 재검증한 후에도 `favorite_reactivated, room_access:"read_only", cleanup_write:true, verification, room_id, favorite_id, name, room_kind` 중간 조회 토큰만 발급합니다. 해당 정확 room_id의 말풍선을 읽은 뒤 `favorite_cleanup_write`를 호출하면 저장 record·동일 window identity·종류와 실제 소유 query의 정리·복귀를 모두 검증하고 `favorite_reactivated, write_evidence:"exact_search_row", bound_kind, room_kind, verification, room_id, favorite_id, name`의 **새** 토큰을 발급합니다. 사용 가능한 워크플로는 새 토큰의 정확한 읽기까지 성공해야 작성란을 활성화합니다. 종류/창 변경·동명·불완전 증거·timeout은 쓰기 권한을 부여하지 않습니다. 서버는 known kind의 일치를 요구하고 unknown metadata_missing은 unknown으로 유지합니다. 기존 favorite_confirm_write는 호환용입니다.

기존 `favorite_open` API의 두 단계 명시 검색 확인 방식은 호환용이며 완전히 확인된 유일한 실제 결과는 다음처럼 반환하고 아직 방을 열지 않습니다.

```json
{"state":"favorite_candidate","verification":"complete","favorite_id":"FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF","confirmation_id":"CCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCC","name":"합성 대화방","label":"합성 대화방, 합성 미리보기"}
```

사용자가 실제 반환 원문을 비교하여 명시 확인할 때만 다음 요청을 보냅니다. 취소는 같은 ID의 `action:"favorite_cancel"`입니다. 명시 사용자 확인 후보 토큰은 같은 앱 세션에서 120초간 유효하고 한 번만 소비합니다. 자동 준비 continuation nonce는 30초이며 명시 확인 시간과 분리합니다. Web/Qt의 화면 내 선택 영역은 세션 만료 또는 자체 보수적 제한 시간(Web 최대 90초, Qt 최대 110초)에 종료하며 자동 승인·자동 삭제는 없습니다.

```json
{"action":"favorite_confirm","id":"CCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCC","favorite_id":"FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF"}
```

Wine 11.8에서 전체 검색 목록의 Scroll/Grid/RawViewWalker 같은 공급자 증명이 미제공될 경우, 동일 검색어로 실제 온전히 노출된 행 중 **정확 이름의 후보가 오직 한 개**이고 나머지 모든 노출 행이 긍정적으로 다른 이름이며 미확인/중복/충돌이 0일 때 별도 상태가 나올 수 있습니다: `favorite_visible_candidate`, `verification:"visible_only"`. 전체 결과의 유일성을 의미하지 않으며 화면 밖에 같은 이름이 있을 수 있다는 경고와 raw label을 보여 준 뒤 명시 확인한 클라이언트는 `favorite_confirm_visible`을 사용해야 합니다. 기존 `favorite_confirm`으로 이 토큰을 열 수 없고 그 반대도 금지됩니다. 오래된 클라이언트는 해당 상태를 열지 못합니다. 후보 확인에 실패하면 `favorite_cancel`만 할 수 있습니다. 동일한 query/실제 행/원문이 변경되면 두 상태 모두 차단됩니다.

- 완료 `state:"opened",favorite_id,room_id,name,room_kind,recent`: 독립 실제 방 종류 일치, 이 작업의 검색어만 정확히 비운 증거, 친구 → 채팅 탭 각각의 전환 증거, 최근 목록의 두 동일한 검증 스냅샷, 처음 열린 동일 방의 실제 전경/stack 증거가 모두 확보되어야 room_id를 발급합니다. `recent`는 위 목록 응답과 동일한 구조입니다. 이후 명시 방 읽기 GET으로 말풍선을 가져옵니다.
- 취소 `state:"favorite_cancelled",favorite_id`: 작업이 소유한 정확한 검색어만 명시 취소로 정리했습니다.
- `state:"favorite_blocked"` 또는 `"favorite_partial"`, `favorite_id,stage,reason`: 선택 미확인 또는 일부 처리 후 다음 단계 실패. 방 토큰을 발급하지 않고 자동 재시도하지 않습니다. `stage`는 search/search_recheck/open/clear_search/refresh_tabs/recent/reactivate, 원인은 app_favorite_search_unverified/app_favorite_open_unconfirmed/app_favorite_clear_unverified/app_favorite_refresh_unverified/app_favorite_room_changed/app_favorite_rebind_unverified 등 고정 코드입니다. 후보를 읽지 못했지만 이 작업의 입력만 확실하면 명시 취소에 한해 confirmation_id와 can_cancel:true가 제공될 수 있습니다.
- 만료/권한 변경/다른 작업·초안·검색어/목록 부재/중복 등은 앞 단계에서 차단합니다. HTTP 401/409/422 및 정상 응답의 단계별 미확인 상태를 구분합니다. 기존 검색어나 초안, 실패 후 불확실한 입력은 자동 삭제하지 않습니다. 검색 후보가 남은 동안 일반 조작, 메시지 전송과 새 화면 권한을 제한합니다. 만료되었다고 자동 초기화하지 않으므로 검색어를 직접 정리해야 할 수 있습니다. 상태의 `favorite_search_active`는 실행 중인 명시 즐겨찾기 작업/최근 행의 강한 연결 또는 재검증, 활성 후보 존재의 읽기 전용 불리언입니다. 자동/작성 연결 작업에서 첫 native 버튼 누르기 전의 명확한 포인터 차단 또는 순수 조회단계 차단은 이미 확인된 소유 query의 cancel-only receipt를 제공할 수 있습니다. 임의 삭제/자동 반복은 하지 않으며 첫 click/불확실한 dispatch 이후에는 이 권한도 발급하지 않습니다. `KAKAO_APP_FAVORITE_LATENCY`에는 고정 단계명과 경과 ms만 남깁니다.

개발자 `POST /v1/desktop/chat-send/current-action`의 명시적인 이름 열기(`action:open,name`)에서 미개방 방은 일반 즐겨찾기의 검증된 native 빈 검색 Edit·caret/Value·정확 행 경로를 공유합니다. 기존 열려 있는 정확 창의 native 활성화는 유지합니다. 전체 후보가 유일한 정확 결과만 자동 선택하며, 전체 목록 확인이 미제공일 때는 서버에 설정된 정확 본인 이름과 실제 `나와의 채팅, <이름>` UIA 원문 표시가 일치하고 보이는 다른 모든 이름이 다른 경우만 별도 self 선택 근거로 허용합니다. 일반 이름의 불완전한 전체 유일성은 방 클릭하지 않고 차단합니다. 클릭 직전 native query/row/digest 및 실제 별도 창과 원래 설치 프로세스를 검증하고, 성공한 정확 원래 query만 다시 main에서 native clear한 후 같은 HWND/XID/PID/start의 실제 방을 활성화합니다. 미확인 클릭/정리/전환의 자동 재시도 및 fallback 없음. `search_cleanup_verified`, `search_verification`, 조건부 `self_search_verified`는 검색/정리 증거이며 실제 `room_kind`를 추정하거나 발신 grant를 의미하지 않습니다. 실제 유형 충돌 또는 미완전 유형 검사(명시 metadata_missing 제외)는 self 열기 차단입니다. 초안·전송 검증 경로는 별개입니다.

**대기열 및 한도:** 등록 앱의 rooms/refresh/room/status 요청은 서버에서 한 번에 하나씩 처리하며 브라우저의 일반 목록/방 요청은 FIFO로 대기합니다. 새 작업이 실제 시작하면 각 요청의 서버 실행 예산은 최대 30초(서버 대기 포함)이며 favorite transport는 Gateway/localhost 35초, Qt 40초(통신 여유)입니다. 사람의 인라인 선택 시간은 실행 타이머와 구분합니다. 단계별 timeout/연결 끊김은 미동작의 증거가 아니므로 자동 재시도 없이 후속 대기 조작을 중지합니다. 명시 같은 세션 새로고침은 남은 기존창 확인을 안전하게 폐기하거나 아직 dispatch되지 않은 정확한 소유 query를 기존 검증으로만 정리할 수 있습니다. 다른 세션의 nonce, 증명 미확인 검색어, 불확실 dispatch는 건드리지 않습니다. 정확한 자동 선택 room Focus가 독립 확인됐지만 오직 화면 렌더 실패인 경우의 `favorite_partial`에는 `cleanup_pending:true`가 있을 수 있습니다. 새 room_id나 발신 권한이 아닌 원래 query의 120초 동일 viewer cleanup-only receipt이며 다음 명시 목록 refresh에서만 원래 main/검색 Edit 값이 재확인될 때 지웁니다. 읽기/다른 viewer 요청/불확실 dispatch는 정리하지 않습니다. cleanup 대기에는 수동 화면 grant도 차단합니다. [검색 검증 및 실환경 한계](favorite-search.md).

### 대화 읽기, 작성, 전송

현재 선택된 room_id와 실제 활성 창의 Focus가 일치할 때만 읽거나 작성/전송할 수 있습니다. 응답 메시지에는 확인된 방향(direction), 본문(text), status, 시각(timestamp), 날짜(date) 등 실제 확인 가능한 값을 제공합니다. 일반 메시지 본문으로 확정되지 않는 안정된 UIA 부모 Name은 별도의 raw_parent_name 진단 문자열로 반환할 수 있으며 이를 일반 본문·중복 검사·발신 증거로 취급하지 않습니다. 미분류/미확인 항목을 숨기거나 전체 대화가 읽혔다고 간주하지 않습니다. 사진·파일·동영상은 검증한 UIA 표시 종류(바이너리 형식 증명은 아님)로 구분합니다.

메시지 text는 줄바꿈 포함 최대 512 Unicode 문자/2048 UTF-8 바이트, CRLF를 LF로 정규화하며 나머지 원문을 유지합니다. 단일 줄은 기존 직접 입력, 줄바꿈은 선택한 정확한 쓰기 가능한 UIA/표준 멀티라인 Edit의 전용 안전 경로가 있는 경우만 입력합니다. 확인되지 않으면 실패하며 클립보드/Enter로 대체하여 전송하지 않습니다.

기존 Qt/호환 API의 draft는 작성란의 빈 값·포커스 등 확인 뒤 정확한 원문 입력을 검증합니다. send는 확인된 초안의 동일 원문 및 방, 중복 발신, 전송 버튼의 소유권/상태/포커스 검증을 요구합니다. 같은 요청 ID는 재발송하지 않습니다. 결과 예: draft_verified(작성란 확인), blocked/not_dispatched/already_present(미발송 또는 중복 차단), dispatch_unknown/dispatched_unconfirmed(불확실, 조회만), outgoing_bubble_verified(새 발신 표시 확인). delivery_verified:false는 실제 수신/읽음 증거가 없음을 뜻합니다.

### 일반 웹의 서버 원클릭 전송

`POST /v1/desktop-app/send-flow`는 등록 기기 및 유효 일반 앱 세션에서 사용합니다. `room_id`는 해당 세션의 정확한 활성 방 ticket(20~80 URL-safe), `text`는 위 RoomMessageText 규칙, `request_id`는 사용자 명시 전송 클릭당 새 UUID4. 요청 형식(가상 값, 실제 전송 실행 예제가 아님):

```json
{"room_id":"<현재 검증된 방 ID>","text":"합성 확인 줄 1\n합성 확인 줄 2","request_id":"123e4567-e89b-42d3-a456-426614174009"}
```

- 서버는 기존 영속 전송 ID namespace의 요청과 새 flow 상태를 한 트랜잭션에 예약한 뒤 작업을 접수합니다. 동일 ID로 같은 payload가 들어오면 상태만 반환하며, 기존 단계별/사진 요청과 같거나 payload 다름이면 새 동작하지 않습니다. 작업은 한 worker·desktop transaction과 반복 유효 권한·방 소유권 검증으로 수행합니다.
- 접수 `HTTP202`, 내용은 `state,stage,reason,composer_empty_verified,outgoing_verified,delivery_verified:false`. 진행 상태는 `queued/running/verifying`, 단계는 `queued/input/verify_draft/prepare_send/dispatch/verify_result/complete` 및 실행 중단 확인 대기 `interrupted`. GET `/v1/desktop-app/send-flow/{request_id}`가 같은 상태를 읽고 유효 동일 방의 사후 읽기 검증을 제한적으로 수행할 수 있습니다. `404`·timeout·불명확 응답은 미발송 증거가 아니며 재전송하지 않습니다.
- 서버가 기존 native 작성란의 빈 값을 확인하고 정확한 본문을 입력·Value/Text 재검증합니다. 정확한 활성 방/소유권·기존 초안·직전 발신 원문·중복 미확인 요청을 검사합니다. 검증한 메시지 본문은 native 전송 helper의 별도 UTF-8 표준입력으로 전달하여 같은 Edit의 원문을 실제 Invoke/Legacy/point down 직전에 다시 확인합니다. 원문·토큰은 로그나 영속 원장에 기록하지 않습니다.
- 버튼 선택 단계에서 실제 native 전송 실행 전에 실패했다는 명확한 증거가 있고 같은 방·초안·최신 발신 앵커가 변하지 않은 경우만 제한된 새 계획을 허용합니다. 실행 호출 뒤에는 timeout/불확실/작성란 미초기화만으로 클릭하지 않습니다. 버튼을 호출한 전송의 자동 반복은 없습니다. 성공은 동일 작성란의 실제 빈 값과 이전 발신 대비 새 마지막 발신 원문 정확 일치를 함께 확인했을 때만 기록합니다. 이전 메시지만 일치하거나 두 결과 중 하나만 확인되면 전송 완료로 판단하지 않습니다.
- 일반 웹은 전송 UUID 및 flow 식별을 저장(원문 저장 없음)한 뒤 한 번만 POST하고 제한된 같은 ID의 GET으로 진행 표시를 확인합니다. `outgoing_bubble_verified`이며 두 boolean이 모두 true일 때만 작성 중인 문구 제거·대화 읽기를 허용합니다. 미확정·응답 실패·404는 전송 버튼 잠금 및 기존 표시를 보존하고 **전송 결과 확인**으로 동일 ID 조회만 합니다. 같은 세션 및 실제 방에 대한 읽기 전용 확인 없이 새 ID로 밀어 넣지 않습니다. 세션 변경/브라우저 종료/서버 재시작으로 이전 native 증거를 잃으면 미확정으로 남을 수 있습니다.
- 알려진 진행 작업 및 화면/개발자 권한·설치/실행 작업과 충돌하면 안전하게 차단합니다. 로컬 companion도 작업 진행 중 별도 화면 열기를 막으며, 검증된 터미널 상태나 적절한 수동 확인 뒤 필요한 경우 기존 안전 경계에서 처리합니다. 인증된 일반 등록 브라우저/Qt 헤더와 동일한 권한 검증을 사용하되 기존 Qt는 단계별 API를 사용합니다.

| 종료/조회 결과 | 의미와 다음 동작 |
| --- | --- |
| `outgoing_bubble_verified` + `composer_empty_verified:true` + `outgoing_verified:true` | 같은 실제 방의 새 마지막 발신 원문 + 같은 작성란 빈 값. 상대 기기 수신/읽음 아님. |
| `blocked / already_present` | 서버 단계 차단/중복. 독립적인 작성란 empty proof가 true인 경우만 기존 문구를 유지한 채 사용자가 새 요청을 결정할 수 있음. false/미확인이면 native 작성란을 임의 지우거나 자동 재요청하지 않음. |
| `dispatched_unconfirmed / dispatch_unknown` | 실제 발송 여부/결과 불확실, 동일 ID 조회·수동 확인만. 작성란 빈 값만 또는 말풍선 일부만 true여도 재전송 금지. |
| `queued / running / verifying` | 진행/확인 중, 더 누르지 않음. |

중단된 작업은 새로 실행하지 않으며 기존 OS desktop transaction 잠금과 원장으로 더 이상 수행할 수 없음을 확인한 후 상태를 정리합니다. 다른 작업 때문에 명시적으로 `server_send_busy`(409)가 반환되면 새 요청 접수 전 차단이지만 일반적인 404/통신 실패를 미실행 근거로 사용하지 않습니다. `GET /status`의 `server_send_active`는 진행 작업 검증이며 로그인 상태와 별개입니다.

[서버 원클릭 전송 상세](22-server-send-flow.md)와 [공용 전송 UIA 안전 흐름](18-unified-hybrid-send.md)에 따라 이 경로 추가로 기존 `/action` / `/send/{request_id}` 단계별 API, 사진 첨부 및 보관함 계약이 삭제되지는 않습니다.

### 사진 및 보관함

- photo는 JPEG/PNG/WebP 정지 이미지 한 장, 10 MiB 및 2천만 화소 제한. 원본은 서버에 보관하고 긴 변 최대 2560픽셀 변환 및 메타데이터 제거한 PNG를 전송용 파일로 사용합니다. 원본의 EXIF 등은 삭제된다는 보장이 없습니다.
- 정확한 방과 빈 작성란을 검증하고 임시 파일 경로/파일 선택창/확인창에서 같은 방 소유권·파일명을 확인한 뒤 한 번만 제출합니다. photo_review 또는 전송 결과 미확인 시 실제 화면을 수동 확인합니다. 새 사진 발신 말풍선은 이전 발신 앵커와 이미지 비율·축소 이미지 비교로 확인하며 읽음/수신은 증명하지 않습니다. 임시 전송 파일은 약 5분 뒤 정리됩니다.
- GET /room 응답 status:photo에 선택적 preview_id가 있습니다. 사진 영역이 가려졌거나 전후 화면이 달라지면 데이터가 생략됩니다. GET /media/{id}의 X-Kakao-Room-Id를 포함한 조회에서 현재 활성 방 및 최신 읽기 결과의 preview ID를 확인합니다. 사진 미리보기는 원본 사진이 아닙니다.
- status:file/video의 유형 및 검증된 메타데이터와 보관함의 원본 파일을 이름/시각만으로 연결하지 않습니다. 일반 파일/영상의 자동 카카오톡 전송 경로는 없습니다.
- POST /media에는 원시 파일과 URL 인코딩 X-Kakao-Filename(생략 시 기본 이름)을 전달합니다. 최대 100 MiB, 보관함은 중복 제외 총10 GiB 및 여유 공간 정책. GET /media는 origin이 preview가 아닌 파일을 최대40개, next가 있으면 ?before={next}로 다음 페이지. 파일의 표시 종류는 확장자 기준 photo/video/file입니다. 저장함은 채팅 발송하는 API가 아닙니다.
- 모든 파일 조회/업로드는 기존 등록 기기 및 앱 세션 필요. Content-Disposition 파일 다운로드 및 no-store, nosniff 등 보호 헤더가 적용되며 공개 정적 경로 없음. [데이터 저장](03-database.md)의 영구 저장/수집 정책 참고.

## 개발자 및 등록 화면 연결

일반 앱의 방 ID/작성·전송 API와 개발자 도구의 창·요소 단위 검수를 구분합니다. 일반 앱 세션 또는 native(Qt) 기기 토큰만으로 아래 개발자 HTTP API를 호출할 수 없습니다. 이 절의 계약은 [공개 허용 목록](../app/handler/manual_viewer_policy.py), [Desktop 라우트·요청 모델](../app/main.py), [Gateway](../app/gateway.py), [웹 개발자 호출](../index.html)의 교집합을 기준으로 합니다. 허용 목록에 남아 있어도 실제 핸들러가 없거나 OCR 정책으로 차단되는 경로는 별도로 표시합니다.

### 1. 등록 브라우저의 권한 및 호출 예

| 메서드 | 경로 | 요청 및 주요 응답 |
| --- | --- | --- |
| POST | `/v1/desktop-app/privileged/session` | 등록 웹 쿠키, **일반 앱** Bearer, JSON `{}`. `session_token`(개발자), `expires_at`(Unix 초), 별도 화면 cookie를 발급(최대15분). |
| GET | `/v1/desktop/privileged/validate` | **개발자** Bearer로 재검증. `{valid:true,expires_at:…}`. |
| POST | `/v1/desktop/privileged/logout` | 개발자 권한 종료. `{logged_out:true}`, 화면 쿠키 만료; 카카오 계정 로그아웃 아님. |
| GET | `/v1/desktop/viewer-status` | 공개 Gateway에서는 개발자 권한 필요. `enabled,state,runtime,installation`; 실제 계정 인증 증거와 다름. |
| GET | `/healthz` | 공개, `status,runtime,installation`. 설치/실행 단계만 확인하며 로그인 성공을 뜻하지 않음. |

등록된 실제 웹 origin에서 HTTPS로 보내며 `X-Kakao-App-Browser: 1`, `credentials: include`, 해당 단계의 `Authorization: Bearer …`가 필요합니다. `Origin`과 쿠키는 브라우저가 제공하며, 운영 일반 앱 session_token으로 개발자 세션을 발급한 뒤 응답의 **별도 개발자 session_token**을 다음 호출에 사용합니다. 서버는 기기+부모 앱 세션+개발자 세션, 실제 origin 및 사용 시점의 창 소유권을 다시 검사합니다. 쿠키와 토큰을 코드/문서·URL·로그·localStorage에 넣지 않습니다. 웹용 개발자 인증을 native/CORS 우회 또는 임의 Origin 헤더로 대체하는 API는 없습니다. [등록 인증 구현](../app/handler/privileged_viewer.py).

공개 상태 요청 예(자신의 실제 배포 URL로 바꾼 뒤 사용):

```bash
curl --fail --silent --show-error "https://<API_URL>/<서비스명>/healthz"
```

이미 등록되어 유효한 일반 앱 세션을 보유한 **해당 웹 애플리케이션 코드 안에서**, 개발자 권한을 명시적으로 요청하고 읽기 전용 창 목록/원문을 확인하는 요청 형태 예:

```javascript
// apiBase 및 appSessionToken은 기존 웹 세션의 메모리 변수.
// 임의 웹 페이지/터미널에서 브라우저 자격을 복제해 호출하는 예제가 아님.
const appHeaders = {
  "X-Kakao-App-Browser": "1",
  "Authorization": "Bearer " + appSessionToken,
  "Content-Type": "application/json"
};
const response = await fetch(apiBase + "/v1/desktop-app/privileged/session", {
  method: "POST", credentials: "include", headers: appHeaders, body: "{}"
});
if (!response.ok) throw new Error("개발자 권한 확인 실패");
const { session_token: developerSessionToken } = await response.json();
const developerHeaders = {
  ...appHeaders, "Authorization": "Bearer " + developerSessionToken
};
const windows = await fetch(apiBase + "/v1/desktop/chat-send/accessibility/windows", {
  credentials: "include", headers: developerHeaders
});
const snapshot = await fetch(apiBase +
  "/v1/desktop/chat-send/accessibility/names?scope=auto&image=false&bubbles=true", {
  method: "POST", credentials: "include", headers: developerHeaders
});
// 응답은 실제 사용자의 인증된 UI에서만 표시. 원문/화면을 로그로 남기지 않음.
```

아래 JSON은 **형식 설명용 가상 값**입니다. 실제 action_ticket, 창 ID, 방 이름, 요청 UUID는 현재의 검증된 서버 응답과 고유한 사용자 요청에서만 사용하며, 문서 예를 복사하여 실제 조작을 실행하지 않습니다. UUID4는 재발송 ID가 아니라 한 번의 요청 결과를 추적하는 고유 식별자입니다. 본문 모델이 있는 요청에는 표에 표시한 필수 필드를 사용합니다. 모델의 지정 외 필드 또는 실제 단계의 잘못된 조합은 422로 거부됩니다.

### 2. 창 선택·크기·화면·UIA 조회

이 절과 다음 절의 짧은 경로는 **`/v1/desktop/chat-send`** 바로 아래입니다. `/v1/desktop/screenshot`만 전체 경로를 표시합니다.

| 메서드 | 경로 | 요청 파라미터 | 주요 응답/제약 |
| --- | --- | --- | --- |
| GET | `/accessibility/windows` | 없음 | `state,windows,complete,active_window_id`. 창 행 `id,title,scope,active,x11_window,hwnd`; 목록 미확인/잠금은 빈 목록 또는 `busy/unverified`. |
| GET | `/accessibility/active` | 없음 | 현재 활성 `state,active_window,switch_room_title`; 창 활성화하지 않음. |
| POST | `/accessibility/windows/activate` | `{window_id:string}`(목록 반환의 64자리 소문자 hex ID) | `activated/already_active`, 실제 `active_window,active_window_id,raise_requested,above_verified_windows`. 좌표·임의 XID·이름으로 선택하지 않음. 정확한 Win32 native 활성화·raise 및 X11 foreground/stack 검증; 불확실 시 자동 재요청 없음. |
| POST | `/accessibility/activate?scope=main` 또는 `?scope=room` | query `scope` 필수 enum, body 선택 `{room_title:string}`(room만 1~120자, main에서는 생략) | 이전에 독립 확인된 정확한 창만 전경으로. 제목을 URL에 넣지 않음. |
| GET | `/window-mode` | 없음 | `state:observed,mode:normal/partial/maximized,stage,geometry:{before,after,workarea}`. |
| POST | `/window-mode` | `{action:"maximize"}` 또는 `{action:"restore"}` | 정확 Win32 native 최대화/복원 및 동일 실제 창의 X11 기하 전후 검증, 위 응답 및 필요시 `reason`. 차단도 HTTP 200의 `state:blocked`; native 오류 `window_native_action_unconfirmed`, 실제 크기/상태 미전환 `window_maximize_not_applied/window_restore_not_applied`. 자동 wmctrl fallback 없음. |
| POST | `/maximize-active` | 없음 | 검증된 전경 카카오톡 창 `maximized/already_maximized`; 임의 프로그램 최대화 아님. 동일 native/X11 창 증거로 한 번 최대화 요청. |
| POST | `/close-active` | 없음 | 정확한 전경 카카오톡 창에 한 번 닫기 요청, 확인되면 `{state:"closed"}`; 프로세스 강제 종료 아님. |
| GET | `/v1/desktop/screenshot` | 선택 query: `bind_window=false`, `accessibility_overlay=false`, `login_fields=false` (boolean) | 기본 `image/png`; bind는 `X-Kakao-Window-Id`, `X-Kakao-Window-Region=x,y,width,height`. overlay는 UIA JSON/PNG base64와 가능 시 visual_ticket, login_fields는 로그인 필드 메타데이터 JSON(자격증명 값 아님). |
| POST | `/accessibility/names` | 선택 query `scope=auto/main/room`, `image=false`, `bubbles=true`; body 없음 | 현재 창 원문/UIA 비교. `bounds,total,rows,name_scope,names`, 가능한 context/provider, room text 및 선택적 png/action_ticket/actionable. 고유 창과 source를 구분; 방 읽기에 행동 ticket 없음. **이 경로 실제 handler는 POST**. GET은 allowlist에 남아 있어도 실제 조회 계약으로 사용하지 않음. |
| GET | `/accessibility/composer` | 없음 | 활성 방의 작성란 진단 유일 확인 시 `active_window,row_id,bounds,edit_geometry`, 그 외 `state:candidates,candidates,reason` 등; 제공값/값 상태/포커스 증거(읽기 전용). 작성·포커스·전송 없음. |
| GET | `/uia-tree` | 없음 | **서버 설정의 검증된 자기 채팅방 전용** 구조 `view,bounds,complete,columns,rows`; 다른 일반 방의 원문은 `POST /accessibility/names?scope=room`. |
| GET | `/bubble-preview` | 없음 | 검증된 현재 방 말풍선 영역 PNG(실제 원본 사진/전체 기록 아님). 읽기 준비 과정에서 동일 창 적합 크기 재검증 가능. |
| POST | `/visible-bubbles` | `{room_name:string}`(1~120자, 실제 활성 방과 일치) | `room_name,state,items,clipped,limited,surface,clipped_or_limited`; 현재 보이는 원문/방향/시각만 제공, `read/partial/no_detected_text` 및 공급자 미확인 상태 구분. |
| GET | `/current-room` | 없음 | `{state:"open",room_name,…}` 및 가능한 방 유형, 또는 `{state:"none"}`. 방 열기·본문 읽기·전송 자체를 실행하지 않음. |

UIA 읽기 `bounds=[x,y,width,height]`, 행 `rows=[id,x,y,width,height,control_type,visible,nav,label,actions,flags]`(좌표는 bounds에 대한 상대 위치), `names`의 id/status/source/name을 같은 스냅샷에서 대응합니다. 원문 미제공·충돌은 빈 문자열과 다릅니다. 프레임이 불안정할 때 읽기 전용 Name을 제공하더라도 화면 좌표 및 행동 근거로 사용하지 않습니다. 클릭 가능 여부는 행의 flags나 좌표를 직접 판단하지 않고 서버가 발급한 `actionable`과 현재 `action_ticket`을 사용합니다. `/uia-tree`는 다른 columns 스키마이므로 두 종류의 rows를 섞지 않습니다. 일반 스크린샷에는 사용자의 실제 화면이 포함될 수 있으므로 보호된 UI에서만 처리합니다. 비밀번호 필드 메타데이터와 일반 원문은 별도 정책입니다. [창·UIA 상세](07-desktop-control.md).

### 3. 클릭·키보드 입력 및 검색 (UIA 경로)

| 메서드 | 경로 (`/v1/desktop/chat-send` 하위) | 요청 | 성공/차단 및 실행 범위 |
| --- | --- | --- | --- |
| POST | `/accessibility/by-number` | `{mode:"mouse" 또는 "keyboard",id:integer(1~256),ticket:string(20~80 URL-safe)}`. 선택 query `deferred=false`. | 이전 **메인** names 스냅샷에서 발급한 행동 티켓, 같은 세션/창과 현재 행의 role·Name·기하·새 포인터/포커스 증거. mouse는 확인된 대상의 중심점, keyboard는 지원 대상의 네이티브 UIA 동작 또는 친구/채팅 탭의 SetFocus/Space. 응답 `state,reason,action_attempted` 등. 실제 방 전송 버튼 클릭 API가 아님. |
| POST | `/accessibility/input` | `{text:string}` 1~512자(메인 검색칸 최대32자), 실제 printable 텍스트만. | 현재 확인된 검색 Edit 또는 활성 방의 작성란 포커스 및 빈/정확한 원문 증거. `input_verified/blocked/unconfirmed`, `reason,action_attempted`. 줄바꿈·제어키 입력 거부, 임의 다른 창·직접 전송 없음; 일반 멀티라인은 일반 앱 draft/별도 검증 경로. 세션별 입력 간격 제한. |
| POST | `/accessibility/input-compare?deferred=true` | `{case:"keys" 또는 "keys_korean" 또는 "paste_ascii" 또는 "paste_korean"}` | 이미 열린 정확한 검색 Edit에 한정된 고정 합성 입력/임시 Notepad 비교(QA). 클립보드 비교 case도 별도 진단일 뿐 일반 입력 fallback 아님. `input_comparison_observed,case,same_active_main,kakao,notepad,restored,cleanup` 및 provider 증거, 원문 없음. 일반 메시지 전송 금지. |
| POST | `/navigation` | `{action:"chat_tab" 또는 "search_button" 또는 "query_self"}`, 선택 `visual_ticket`(20~80자, query_self만). 선택 `deferred=false`; queue는 chat_tab만. | 고정 공개 메뉴/설정된 자기 채팅 검색만, 자유 키 입력 아님. `state` 등 관측 증거, UIA/창 변경 시 409. |
| POST | `/live-search` | 단계별 JSON 아래 참고. | 독립 검수: tab → query → results. 실제 방 열기와 전송은 하지 않음. |
| POST | `/search-count` | `{query:string(1~120),observe_only:boolean=false}`, printable 비공백. 선택 `deferred=false` (검색 실행만 허용). | observe_only는 기존 결과만 읽으며 query 값을 새로 확인하지 않음. 그 외 검증된 검색 직접 입력 후 결과 읽기. `count,candidate_rows,query_uia_verified,query_evidence,full_match_ids,candidate_only_ids,unknown_name_count,result_state,query_render_state` 등. 미제공을 실제 결과 0으로 착각하지 않음, 검색 결과를 자동 열지 않음. |

번호 티켓은 최대90초이며 한 번 사용하면 소진됩니다. 새 조회/창 활성화·기하 변경 뒤 이전 번호를 재사용하지 않습니다. 허용 종류는 `friends_tab/chats_tab/search_button/search_edit/list_item`의 검증된 후보입니다. 조회 결과의 `actionable`에 없는 행은 새 클릭/입력이 허용되지 않습니다. 예시:

```json
{"mode":"mouse","id":3,"ticket":"<현재 메인 스냅샷 action_ticket>"}
```

```json
{"mode":"keyboard","id":4,"ticket":"<새 메인 스냅샷 action_ticket>"}
```

```json
{"text":"합성 입력 검수"}
```

형태가 같아도 실제 값/소유권 증거 없이 실행하지 않습니다. synthetic 예 `{"state":"blocked","reason":"snapshot_expired","action_attempted":false}`는 행동하지 않은 차단, `{"state":"input_verified","reason":null,"action_attempted":true}`는 입력 증거 확인이지 메시지 발송이 아닙니다. `snapshot_row_changed`, `pointer_owner_unverified`, `keyboard_focus_changed`, `invalid_input`, `rate_limited` 등의 차단을 구분합니다. `action_attempted:true`이면서 `unconfirmed`이면 실제 결과와 같은 창을 다시 확인하고 불명확한 행동을 자동 재실행하지 않습니다. 이미 선택된 탭 또는 같은 검색 원문이면 행동 없이 성공할 수 있습니다. [번호 행동 검증](../app/uia/accessibility_actions.py).

**네이티브 키·창 전환:** 기존 공개 method/path는 그대로이며 사용자 명시 refresh/검색에서 필요한 Ctrl+F는 `native/` helper의 닫힌 검색창 또는 정확 unique non-password search Edit 재포커스 전용 동작입니다. 공개 특수키 파라미터를 추가하지 않고 Win32·UIA 포커스와 독립 X11 owner를 ACK 전후 확인합니다. 창 전환/최대화·복원도 typed native 명령 뒤 실제 X11 foreground/stack/geometry를 재확인하며 결과 불확실 후 blind fallback/retry하지 않습니다. `window-mode`의 기존 enum은 maximize/restore이며 **실제 최소화(SW_MINIMIZE)** 동작은 숨은 창의 안전한 복원/선택 계약이 없어 구현하지 않았습니다. Win32 source foreground 증명을 제공하지 않는 외부 X11 창에서의 활성화도 실패할 수 있습니다. [네이티브 제어](native-control.md).

**특수키·좌표에 대한 지원 범위:** 현재 공개 HTTP에는 임의 `keydown`, `type(keys)`, 좌표 click/drag/scroll 같은 범용 명령 API가 없습니다. 직접 Enter로 보내거나 Escape/Delete/Tab/Shift 조합을 임의 호출하는 경로도 제공하지 않습니다. 검증된 탭 이동/검색/닫기/창 크기/메시지 전송 API를 사용합니다. 개발자 권한에서 사용자 직접 마우스·키보드·특수키 조작이 필요한 경우 아래 등록 화면 연결을 이용합니다. 서버 내부 `DesktopControl.press(keys)`, `click(x,y)`, `scroll(direction,steps)` 등의 Python 함수는 외부 HTTP 계약이 아닙니다. `POST /v1/desktop/click`은 구형 OCR 설치 버튼 경로로 현 운영에서 차단되며, 일반 좌표 클릭으로 쓰지 않습니다.

#### 명시적 UIA 검색 단계

`/live-search`는 아래 4가지 단계만 실제 운영 UIA handler가 수행합니다. 불필요한/누락된 필드 거부, 티켓은 같은 검증 창 및 개발자 세션 내에서 사용합니다. `tab`만 선택 `?deferred=true` 가능.

| stage | JSON 필수 및 선택 항목 | 주요 응답 |
| --- | --- | --- |
| `tab` | stage만 | `tab_verified/already_on_chats,after,tab_ticket`; 필요 시 검증된 친구→채팅 탭. |
| `query` | `stage,tab_ticket,query`(printable 1~32자), `request_id:UUID4` | `query_verified,evidence,query_ticket`. 정확한 검색값 또는 독립 필터 목록 수신 확인. |
| `results` | `stage,tab_ticket,query_ticket`, 선택 `expected_kind:"direct" 또는 "group"` | `results_exact/results_duplicate/results_unconfirmed/result_kind_unconfirmed,visible_rows,exact_rows,client_size`; 목록만으로 방 종류 확정하지 않음. |
| `title_scan` | `stage,tab_ticket,query` | `visible_result_title_scan,action_attempted:false,verified_titles,visible_titles_complete,visible_rows,exact_rows`; 보이는 정확한 제목 읽기만. |

합성 요청 구조:

```json
{"stage":"tab"}
```

```json
{"stage":"query","tab_ticket":"<직전 tab_ticket>","query":"QA 합성방","request_id":"123e4567-e89b-42d3-a456-426614174001"}
```

```json
{"stage":"results","tab_ticket":"<tab_ticket>","query_ticket":"<직전 query_ticket>"}
```

구형 `motion/motion_x11/ascii_x11/ascii_focus_x11/ascii_append_x11/ascii_focus_append_x11/keyboard_friends/keyboard_chats`는 요청 모델에 남아 있어도 운영 `run_uia`에서 `uia_only_ocr_disabled`로 차단(409)합니다. 이 단계로 임의 특수키·ASCII를 실행하지 않습니다. [검색 구현](../app/handler/live_search_check.py).

### 4. 개발자 도구의 정확한 방 열기·작성·1회 전송·판정 원장

일반 웹/Qt 연동의 권장 경로는 위 일반 앱 `/v1/desktop-app/rooms`, `/room`, `/action`입니다. 아래는 실제 활성 창을 대상으로 한 명시적 개발자 검수용이며 권한/전송 증거는 더 이상 완화하지 않습니다. 모두 `/v1/desktop/chat-send` 하위.

| 메서드 | 경로 | JSON 계약/응답 |
| --- | --- | --- |
| POST | `/current-action` | `{action:"open",name?:string(1~120)}`: 이름을 넣으면 UIA 검증 검색 및 정확한 결과/방 열기, 생략은 확인된 현재 선택 행(임의 이름 추측 없음). `{action:"maximize"}`: 활성 창 최대화. `{action:"draft",text:RoomMessageText}`만 작성, `{action:"send",request_id:UUID4}`만 별도 전송(이미 검증된 동일 방·작성란; 다른 본문 전달 금지). 이름은 open에만, text는 draft에만, request_id는 send에 필수. `read/archive` enum은 개발자 권한에서 403. `deferred=true`는 open만. `state` 및 증거로 결과 판단. |
| POST | `/strict-direct/diagnose` | `{name:string(1~120)}` → `state:diagnosed,room_kind,kind_source,composer_proven,viewport_proven,history_bottom`; 실제 활성 방 읽기 진단. |
| POST | `/strict-direct` | 모든 stage에서 `name:string(1~120),text:RoomMessageText,request_id:UUID4`, `stage:"check"`에는 ticket 없어야 함, `stage:"draft"/"send"`에는 각각 직전 `ticket`(32~64 URL-safe) 필수. `preflight_verified → draft_verified → outgoing_bubble_verified` 또는 차단/중복/미확인. 1:1 방·맨 아래 발신 증거·작성란 등 strict 검증 사용, 일반 경로로 자동 우회 금지. |
| POST | `/current-caret-review` | `preview_draft`: action,text; `draft`: action,ticket,confirmed:true,identity_confirmed:true; `preview_send`: action만; `send`: action,ticket,confirmed:true,identity_confirmed:true,request_id:UUID4, 필요 시 history_confirmed:true. 티켓 20~80 URL-safe, text 1~512자. 실제 화면/방 검토 후 명시 확인, 확인 이후 본문 교체 금지. `?deferred=true`는 draft만. |
| POST | `/recover-pending` | `{request_id:UUID4,name:string(1~120),text:RoomMessageText,confirmed_before_dispatch:true}`. 과거 요청이 실제 dispatch 이전 차단됐다는 운영자 확인과 새 동일성 증거가 있을 때 해당 ID 차단 기록; 입력·전송하지 않음. 불확실한 이전 전송을 성공/미발송으로 임의 인정하지 않음. |
| GET | `/{request_id}` | UUID4 요청 원장 상태 조회: `{state,delivery_verified:false}` 또는 fixed error. 새 발신 없음. |
| POST | `/draft-qa?deferred=true` | `{room:string(1~120),number:integer(1~100),request_id:UUID4,confirmed:true}`. 정확한 이미 열린 활성 방에서 숫자만 입력·UIA 확인/OCR 별도 검수·삭제·빈 작성란 확인; **전송하지 않음**. [무전송 QA](21-draft-qa.md). |

RoomMessageText는 일반 텍스트 계약(512 Unicode 문자/2048 UTF-8 바이트, 허용 줄바꿈 정규화 및 정확한 원문)을 적용합니다. current-action의 draft 경로는 필요 시 수동 caret review를 반환할 수 있습니다. 다음은 독립 테스트 fixture용 요청 **형식**이며 실제 전송 실행 예제가 아닙니다.

```json
{"action":"open","name":"QA 합성방"}
```

```json
{"action":"draft","text":"QA 줄 1\nQA 줄 2"}
```

작성 성공은 `draft_verified`, 발신 말풍선 확인은 `outgoing_bubble_verified`; 실제 상대 수신/읽음 증명과 다릅니다. 다른 방·초안·직전 발신 검증 실패면 중단합니다. 결과 애매하면 관련 요청 ID 조회만 사용하며 클릭·전송 POST 재실행을 하지 않습니다. `current_draft_unverified`, `send_history_text_unverified`, `current_send_button_unverified`, `strict_direct_previous_send_unknown` 등을 구분합니다. [공용 전송 설계](18-unified-hybrid-send.md).

#### 비동기 검수 작업 (deferred)

일부 명시된 검수에만 query `?deferred=true` 지원: 번호 행동의 mouse 탭 선택, input-compare(필수), navigation의 chat_tab, live-search의 tab, search-count의 실제 검색, current-action의 open, current-caret-review의 draft, draft-qa(필수). 구형 open-review/start는 OCR 정책 차단. 요청은 한 번 제출하며 `HTTP 202 {"job_state":"running","job_id":"…"}`를 반환합니다. **GET `/v1/desktop/chat-send/tab-job/{job_id}`**(서버 발급 32자리 URL-safe)만 같은 개발자 세션으로 polling. 진행 중 202, 완료 시 원래 응답/HTTP 상태를 반환합니다. 최대120초 작업, 완료 결과 약300초 유지, in-memory 단일 활성 작업. `tab_job_busy(409)`, `tab_job_capacity(429)`, `tab_job_not_found(404)`, `tab_job_deadline(409)`, `tab_job_action_not_allowed(422)` 등을 구분하며 요청 유실/timeout 시 새 POST를 자동 제출하지 않습니다. `send`는 이 큐에 넣지 않습니다. [작업 구현](../app/handler/tab_jobs.py).

### 5. 설치·실행·등록 화면

| 메서드 | 경로 | 요청 및 주요 응답 |
| --- | --- | --- |
| POST | `/v1/wine/install` | 개발자 권한, 요청 body 없음. 유효 설치 대기 단계의 Wine 준비 요청, 202 접수 `accepted,operation,restart_pending`. |
| POST | `/v1/kakao/install` | 개발자 권한, body 없음. Wine 준비 확인 후 카카오톡 설치 접수(202). |
| POST | `/v1/kakao/reinstall` | `{confirm:"REINSTALL_KAKAO",request_id:UUID4}`. 지원 설치 패키지·상태 검증, 202 접수 `accepted,operation,status`; 결과는 install stage/reinstall_status 등 조회. |
| GET | `/v1/kakao/lifecycle` | 개발자 권한, body 없음. `state,window_ready,available,busy,operation`. |
| POST | `/v1/kakao/lifecycle` | `{action:"start" 또는 "stop" 또는 "restart",request_id:UUID4,confirm:"KAKAO_CLIENT_ONLY"}`. 202 `request_id,action,status:queued`; 동일 요청 ID에서 다른 action이면 409. 실제 설치 PE 소유권 및 현재 작업 상태 검증. |
| GET | `/viewer/managed.html` | 공개 Gateway가 전달하는 등록 화면용 HTML 클라이언트. 이 HTML 자체만으로 실제 화면 인증·프레임을 제공하는 것이 아님. |
| WebSocket | `wss://<API_URL>/<서비스명>/viewer/registered-websockify` | API origin의 관리 iframe에 등록 기기 및 screen cookie 모두 필요. binary RFB relay, 양쪽 서비스에서 연결 전/중 권한 검증. 임의 JSON 키보드 API가 아님. |

화면 세션은 privileged/session 발급에서 동시에 만들어집니다. 화면 쿠키 `__Host-kakao_screen_session`은 API 호스트 전용 Secure/HttpOnly/SameSite=Strict이며 브라우저가 관리합니다. 관리 HTML을 자신의 웹 안에서 사용하면 사용자가 직접 마우스/키보드·특수키·계정 로그인/모바일 인증을 조작할 수 있습니다. WebSocket의 HTTP Origin은 path 없는 **API origin**이며 등록 웹 origin을 임의로 전송하지 않습니다. Cookie/권한 없는 WS, 만료·철회·다른 origin은 거부하고(연결 전 HTTP403 또는 연결 후 close1008), 실제 RFB 비밀번호를 JSON/URL/JS로 보내지 않습니다. 정상 종료 close1000, transport 장애 close1011 등을 구분합니다. 내부 VNC port와 `/internal/registered-websockify`는 외부 클라이언트에서 호출하지 않습니다. [운영 및 권한](06-runtime.md).

설치와 실행 요청은 화면/UIA 계정 확인을 의미하지 않습니다. 현재 설치 진행 중 또는 `launching`에서 일반 앱 status의 `account_state_reason=lifecycle_unverified`가 반환되면 계정 UIA 검사 이전 대기 상태입니다. `complete/process_running` 뒤 독립 친구/채팅 목록 또는 실제 방 구조/로그인 폼으로 계정 상태를 확인합니다. UIA 확인 실패 시 `uia_unverified`; 창 존재·프로세스와 실제 로그인은 별도. [상태 판정 상세](06-runtime.md#5-실행로그인-상태-판정의-최신-변경).

재설치는 같은 ID 재작업 금지, 충돌 409. 검증된 설치 경로의 프로그램만 교체하고 사용자 데이터/Wine 환경은 보존합니다. 기존 독립 `DELETE /v1/wine/data`, 로그/데이터 삭제, 제어 토큰 전용 관리 등은 개발자/화면/일반 등록 인증으로 수행할 수 없습니다.

### 6. 별도 고정 대상 검수 및 폐기/제한 경로

일반 앱에서 사용하는 API가 아닌 개발자 QA 호환 경로입니다. 실제 자기 방 테스트·기존 설정된 대상·증거에 한정됩니다. 임의 입력이나 다른 방 전송으로 재사용하지 않습니다. 이 절의 모델에 존재한다는 사실이 특정 실기 공급자 성공을 뜻하지 않습니다.

| 메서드 | 전체 경로 | 요청·응답/정책 |
| --- | --- | --- |
| POST | `/v1/desktop/chat-send/hybrid-self` | `action:open/preview_draft/draft/preview_send/send`, 단계 선택 ticket(20~80자), send에 request_id:UUID4. 고정 자기 방 설정 및 단계 증거, snapshot의 self_open_ticket 등 실제 티켓 필요. |
| POST | `/v1/desktop/chat-send/self-caret-review` | 고정 자기 방/설정 대상의 `action:preview_draft/draft/preview_send/send/preview_reconcile/reconcile`, action별 ticket(20~80 URL-safe)·confirmed:true, send UUID4, 선택 target:"heart"이면 확인 단계 identity_confirmed:true와 필요시 send history_confirmed:true. preview는 action과 선택 target만. 실제 확인 후 제한된 QA이며 사용자 본문 지정 API 아님. |
| POST | `/v1/desktop/self-room/preview`, `/v1/desktop/self-room/enroll`, `/v1/desktop/self-room/open` | 구형 자기 방 등록/고정 위치 검수. preview stage:"entry"/"result"/"visible" → ticket+png. enroll: stage,name(1~120),ticket(32자),rect:[x,y,w,h],point:[x,y](캡처 내부 상대 정수),clicks:1/2,confirm:true → enrolled. open은 body 없음 → foreground_verified. 같은 캡처·창·등록 대상 증거만; result 준비는 검색 입력을 포함할 수 있음. 범용 좌표 click/키보드 API가 아님. |
| POST | `/v1/desktop/self-test/prepare`, `/v1/desktop/self-test/send` | prepare `{confirm_self_chat:true}` → draft_verified,ticket. send는 같은 확인과 ticket(30~60자) 필수 → send_dispatched 또는 409. 이전 자기 방 엄격 확인, 고정 시험용 경로. |
| GET | `/v1/desktop/api-self-test/status` | 기존 자기 방 API 검수 ledger/latest 및 readiness. 새 시험 실행 없음. |
| GET | `/v1/desktop/notification-previews` | 권한 있는 개발자에 기존 감시/보존 자료 `enabled,items,watch,collector`, 새 OCR 수집 중단(collector.state:paused). POST probe/전체 메시지 아카이브는 공개 허용 목록 밖. |

아래는 허용 목록에 남은 구형 API 또는 서버 내부 동작의 의도적 차단입니다.

| 메서드·경로 | 요청 구조와 현재 상태 |
| --- | --- |
| GET `/v1/desktop/ocr` | 구 OCR 화면 조회, 운영 UIA-only에서 409 `uia_only_ocr_disabled`. |
| POST `/v1/desktop/click` | `{text:string,x:integer,y:integer}` 구 OCR 설치 버튼 확인용(지원 라벨과 최신 OCR 중심 일치 조건). 일반 좌표 클릭 아님. 운영에서는 OCR 금지로 409, 지원 라벨 밖은 400. |
| POST `/v1/desktop/wine-mono/install` | 구 OCR 설치 버튼 경로; 운영 409 `uia_only_ocr_disabled`. 등록 화면에서 사용자가 직접 확인. |
| POST `/v1/desktop/chat-send/open-review/start`, `/v1/desktop/chat-send/open-review/retry-input`, `/v1/desktop/chat-send/open-review/confirm` | 구 OCR 방 열기 리뷰. start:{name,ignore_emoji?:boolean=false,existing_only?:boolean=false}; retry-input:{name,request_id:UUID4}; confirm:{name,ignore_emoji?,ticket:32~64자,index:0~5,confirmed:boolean,query_confirmed:boolean,direct_only?:boolean=false,diagnose_only?:boolean=false}. 이름 1~120자. 운영 409 `uia_only_ocr_disabled`; 현재 UIA current-action open 또는 일반 rooms 사용. |
| `GET /v1/desktop/chat-send/accessibility/names` | 허용 목록에 남아 있으나 Desktop 실제 핸들러는 POST. GET을 실행 가능한 조회 계약으로 사용하지 않음. |
| `/v1/desktop/chat-send/step`, `/review`, `POST /v1/desktop/chat-send`, `/v1/desktop/chat-history/*`, `/v1/desktop/chat-ocr` | 예전 자동화/저장·전체 이력 등 구현이 일부 남아 있어도 공개 개발자 허용 목록 밖(403). |
| `/v1/desktop/session/*`, `/v1/session/login*`, `/v1/desktop-app/kakao/login` | 구 비밀번호 세션/직접 계정 로그인 폐기(410). |
| `/internal/*`, `/viewer/internal*`, `/viewer/websockify`, `/v1/wine/data` | 내부/레거시 화면·위험 관리 기능. 공개 Gateway에서 내부 경로 404, 구 WS 거부, 관리자 관리 API 403. 등록 토큰·제어 토큰을 혼용하지 않음. |

오류는 HTTP 코드와 실제 응답의 `detail.code`, `state/reason/action_attempted`를 함께 판정합니다. 정상 HTTP200에서도 `blocked/unconfirmed`가 있을 수 있고, HTTP202는 접수/진행일 뿐 실제 행동 성공이 아닙니다. 등록 누락/만료 401, 잘못된 origin·권한 또는 정확한 경로 아님 403, 현재 증거/창/작업 불일치 409, 요청 모델·단계 불일치 422, 서비스/공급자 장애 502/503를 구별합니다. 특히 모호한 timeout 뒤 실제 입력/클릭/전송을 자동 반복하지 않습니다.

## 폐기·내부·호환 경로 및 오류

- 직접 카카오 자격증명 POST /v1/session/login, /v1/session/login/step, /v1/desktop-app/kakao/login 및 구 비밀번호 기반 /v1/desktop/session 이하: 410 폐기. 구 raw /viewer/websockify 및 내부 인증/전달 경로는 공개 Gateway를 통해 접근할 수 없습니다.
- 초기 설계의 GET /v1/chats, POST /v1/chats/open, POST /v1/messages는 Desktop의 503 미지원 스텁이며 현재 공개 Gateway 허용 목록 밖입니다. 4일 날짜별 방 조회와 가장 최근 동명 방 자동 선택은 현행 기능이 아닙니다.
- /internal/v1/chat/*, /internal/v1/self-chat/* 및 내부 검증 경로는 기존 제어 권한을 사용하는 별도 내부 기능이며 일반 앱으로 호출하지 않습니다. 기존 별도 메시지 이력/로그인 구현 코드가 남아 있어도 일반 앱 인증으로 해당 기능 사용을 의미하지 않습니다.
- GET /v1/desktop/chat-send/app-rooms와 POST 별칭은 일반 앱 기기/세션 인증을 적용합니다. 신규 연동은 /v1/desktop-app/rooms 사용.
- GET /healthz는 서비스 상태 확인용이며 카카오톡 로그인 성공을 증명하지 않습니다. 401 권한 만료/없음, 403 권한·origin 거부, 409 창/행/작업/상태 충돌 또는 증거 미확인, 410 폐기, 413 크기 초과, 422 잘못된 요청, 503 공급자/서버 저장소 불가, 507 보관 공간 부족 등을 구분합니다. 구체적인 고정 detail.code 및 state로 판단하고 HTTP 성공/202만으로 실제 발송을 단정하지 않습니다.

[개발자 API 문서 검수 기록](test-runs/test_2026-12-29_3cb8302_developer_api_docs.md). 지속적 저장 정책은 [데이터 저장](03-database.md), 일반 앱의 인증/설치·Windows 빌드 절차는 [일반 앱](desktop-app.md), [기기 등록](qt-desktop-device-registration.md), [Windows 빌드](windows-web-build.md)를 참고하세요.
