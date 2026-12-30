"""Local launcher-only web views; production index.html is never modified.

The host must authenticate the local HttpOnly session before serving the
rendered app/screen; rendering is not an authorization decision.
"""
from __future__ import annotations

import hashlib

LOCAL_ORIGIN = "http://127.0.0.1:8080"
LOCAL_API_BASE = LOCAL_ORIGIN + "/local/api"
# Re-audit every production frontend change before accepting its rendered copy.
SOURCE_SHA256 = "868d350466080154ac00d4cd6235a033f63b1c45292965c6b1c4f55cca56ae5f"


def _once(source: str, anchor: str, replacement: str) -> str:
    if source.count(anchor) != 1:
        raise ValueError("local_web_source_drift")
    return source.replace(anchor, replacement, 1)


def _block(source: str, start: str, end: str, replacement: str) -> str:
    if source.count(start) != 1 or source.count(end) != 1:
        raise ValueError("local_web_source_drift")
    a, b = source.index(start), source.index(end)
    if b <= a:
        raise ValueError("local_web_source_drift")
    return source[:a] + replacement + source[b:]


_LOCAL_CSS = """
    /* This copy is rendered exclusively by the authenticated local launcher. */
    #app-register-code,#app-enroll,#app-forget,#app-registration-guide,
    #app-windows-build-panel,#app-developer-disclosure,#app-screen-disclosure,
    #general-app .app-security-note { display:none!important; }
    #local-screen-panel {
      width:min(1180px,calc(100% - 20px));margin:0 auto 24px;padding:14px;
      background:#f7faffdd;border:1px solid white;border-radius:18px;
      color:#20324a;color-scheme:light;box-shadow:0 4px 18px #60758d12;
    }
    #local-screen-panel .controls { justify-content:space-between;gap:9px; }
    #local-screen-panel button { border:1px solid #bdcddd;background:#fff;color:#20324a;
      border-radius:11px;min-height:44px;padding:8px 12px;font-size:13px;font-weight:650; }
    #local-screen-panel button:disabled { opacity:.55; }
    #local-screen-panel button:focus-visible { outline:3px solid #527ca8;outline-offset:2px; }
    #local-screen-panel p { font-size:13px;line-height:1.55; }
    #local-screen-frame iframe { width:100%;height:min(75vh,740px);min-height:300px;
      position:static;display:block;border:0;border-radius:12px;background:#090b10; }
"""
_LOCAL_PANEL = """
  <section id="local-screen-panel" aria-label="로컬 화면 연결">
    <div class="controls">
      <h2>로컬 화면 연결</h2>
      <div class="controls">
        <button type="button" id="local-client-start" hidden disabled>카카오톡 실행</button>
        <button type="button" id="local-screen-start" disabled>화면 열기</button>
        <button type="button" id="local-screen-stop" hidden disabled>화면 닫기 · 채팅으로 돌아가기</button>
      </div>
    </div>
    <p id="local-screen-status" role="status" aria-live="polite">서버 연결이 확인되면 실제 카카오톡 창을 열 수 있습니다.</p>
    <p id="local-client-status" role="status" aria-live="polite"></p>
    <div id="local-screen-frame"></div>
  </section>
"""
_LOCAL_SCREEN_CONTROLLER = """
      // The local companion, not the browser, owns the remote grant and
      // exclusive screen lease. General chat is locked while opening/active.
      let localScreenActive=false,localScreenBusy=false,localScreenToken="",localStartProof=null;
      const localClientStart=document.getElementById("local-client-start"),
        localClientStatus=document.getElementById("local-client-status");
      const localScreenStart=document.getElementById("local-screen-start"),
        localScreenStop=document.getElementById("local-screen-stop"),
        localScreenStatus=document.getElementById("local-screen-status"),
        localScreenFrame=document.getElementById("local-screen-frame");
      function rememberLocalStartStatus(data){
        localStartProof=null;
        if(data?.installation?.package_installed===true&&data.client_process_state==="stopped"&&
           data.account_state_reason==="uia_unverified"&&data.account_state==="unknown"&&session){
          localStartProof={session,until:Date.now()+60000};
        }
      }
      function canStartLocalClient(connected){
        return !!(connected&&mode==="general"&&!localScreenActive&&!localScreenBusy&&!room&&!roomNeedsReview&&
          !staged&&!uncertain&&!pending&&!pendingBroken&&!photo&&!ui.compose.value&&localStartProof&&
          localStartProof.session===session&&localStartProof.until>Date.now());
      }
      function syncLocalScreen(connected){
        localClientStart.hidden=!(connected&&localStartProof&&localStartProof.session===session);
        localClientStart.disabled=busy||!canStartLocalClient(connected);
        localScreenStart.disabled=!connected||busy||localScreenBusy||localScreenActive;
        localScreenStop.hidden=!localScreenActive;
        localScreenStop.disabled=localScreenBusy||!localScreenActive;
      }
      localClientStart.addEventListener("click",()=>{
        const connected=!!session&&sessionExpiry>Date.now()/1000&&!!device&&expires>Date.now()/1000;
        if(localClientStart.disabled||busy||!canStartLocalClient(connected)){
          if(localStartProof&&localStartProof.until<=Date.now()){localClientStatus.textContent="상태 확인을 다시 눌러 실행 여부를 확인해 주세요.";sync();}
          return;
        }
        return run(async()=>{
          if(!canStartLocalClient(connected))return;
          localStartProof=null;sync();
          const id=crypto.randomUUID();
          localClientStatus.textContent="카카오톡 실행을 요청 중입니다.";
          try{
            const receipt=await request("/lifecycle",{action:"start",request_id:id,confirm:"KAKAO_CLIENT_ONLY"});
            if(receipt?.action!=="start"||receipt.request_id!==id||receipt.status!=="queued")throw Error("local_client_start_unconfirmed");
            localClientStatus.textContent="실행 요청이 접수되었습니다. 실행·로그인은 아직 확인되지 않았습니다. 잠시 뒤 상태 확인을 눌러 주세요.";
          }catch(_){
            localClientStatus.textContent="실행 요청 결과를 확인하지 못했습니다. 자동으로 다시 실행하지 않습니다. 상태 확인을 눌러 주세요.";
          }
        });
      });
      async function localScreenRequest(action,keepalive=false){
        if(location.origin!=="http://127.0.0.1:8080"||!["start","stop"].includes(action)||
           (action==="start"&&!safeId(localScreenToken)))throw Error("local_screen_session_required");
        const response=await fetch("/local/screen/"+action,{
          method:"POST",headers:{"Content-Type":"application/json","X-Kakao-Local-Request":"1",
            ...(action==="start"?{Authorization:"Bearer "+localScreenToken}:{})},body:"{}",credentials:"same-origin",
          cache:"no-store",redirect:"error",keepalive
        });
        const result=await response.json().catch(()=>null);
        if(!response.ok||result?.state!==(action==="start"?"started":"stopped")||
           (action==="start"&&(!Number.isSafeInteger(result.expires_at)||result.expires_at<=Date.now()/1000||
            result.expires_at>sessionExpiry||result.expires_at>expires)))throw Error("local_screen_unverified");
        return result;
      }
      localScreenStart.addEventListener("click",async()=>{
        if(localScreenStart.disabled||busy||mode!=="general"||!session||
           sessionExpiry<=Date.now()/1000||!device||expires<=Date.now()/1000)return;
        if((ui.compose.value||photo||staged||uncertain||pending||pendingBroken)&&
           !window.confirm("화면 조작 후 채팅 화면이 다시 열립니다. 웹에 남긴 문구나 선택한 사진은 사라질 수 있으며, 서버 작성란과 미확인 전송 기록은 자동 삭제하지 않습니다. 계속할까요?"))return;
        localScreenActive=true;localScreenBusy=true;localScreenToken=session;
        mode="local-screen";app.inert=true;sync();
        localScreenStatus.textContent="화면 권한을 확인 중입니다.";
        try{
          await localScreenRequest("start");
          const frame=document.createElement("iframe");
          frame.title="로컬 카카오톡 가상 데스크톱";frame.allow="fullscreen";
          frame.src="/local/screen";localScreenFrame.replaceChildren(frame);
          localScreenStatus.textContent="화면 권한 확인 완료 · 일반 채팅은 잠겨 있습니다.";
        }catch(_){
          localScreenFrame.replaceChildren();
          localScreenStatus.textContent="화면 연결 결과를 확인하지 못했습니다. 화면 닫기를 눌러 종료를 확인하세요. 일반 채팅은 계속 잠겨 있습니다.";
        }finally{localScreenBusy=false;sync();}
      });
      localScreenStop.addEventListener("click",async()=>{
        if(localScreenStop.disabled||!localScreenActive)return;
        localScreenBusy=true;localScreenFrame.replaceChildren();sync();
        localScreenStatus.textContent="화면 연결을 종료 중입니다.";
        try{
          await localScreenRequest("stop");
          localScreenActive=false;
          location.reload();
        }catch(_){
          localScreenStatus.textContent="종료 결과를 확인하지 못했습니다. 화면 닫기를 다시 확인하거나 로컬 실행기를 종료하세요.";
        }finally{localScreenBusy=false;sync();}
      });
      window.addEventListener("pagehide",()=>{
        localScreenFrame.replaceChildren();
        if(localScreenActive&&localScreenToken)localScreenRequest("stop",true).catch(()=>{});
      });
"""


def render_local_web(source: str) -> str:
    """Transform the exact current frontend anchors or fail without serving."""
    if not isinstance(source, str) or hashlib.sha256(source.encode("utf-8")).hexdigest() != SOURCE_SHA256:
        raise ValueError("local_web_source_drift")
    source = _once(source, "  </style>\n</head>", _LOCAL_CSS + "  </style>\n</head>")
    source = _once(source, '<span class="app-top-label">개인용 · 등록 기기 전용</span>',
                   '<span class="app-top-label">개인용 · 로컬 연결</span>')
    source = _once(source, '<details id="app-developer-disclosure" class="app-dev-disclosure">',
                   _LOCAL_PANEL + '<details hidden inert id="app-developer-disclosure" class="app-dev-disclosure">')
    source = _once(source, '<details id="app-screen-disclosure" class="app-dev-disclosure">',
                   '<details hidden inert id="app-screen-disclosure" class="app-dev-disclosure">')
    source = _once(source, '<details id="app-windows-build-panel" class="app-build-panel"',
                   '<details hidden inert id="app-windows-build-panel" class="app-build-panel"')
    source = _block(source, "    const apiBase = (() => {", "    const apiOrigin = new URL(apiBase).origin;",
                    f'    const apiBase = "{LOCAL_API_BASE}";\n')
    source = _block(source, "    function privilegedHeaders(value){", "    function validPrivilegeReceipt(data){",
                    '    function privilegedHeaders(){throw Error("local_manual_route_disabled");}\n')
    source = _block(source, "      async function requestManualPrivilege(){", "      function syncManualMode(){",
                    '      async function requestManualPrivilege(){return;}\n')
    # These production panels remain present for legacy DOM initializers only.
    source = _block(source, "      function syncManualMode(){", "      function safeBuildOrigin(){",
                    '      function syncManualMode(){developerDisclosure.open=false;screenDisclosure.open=false;}\n')
    source = _block(source, "      function safeBuildOrigin(){", "      async function buildFetch(",
                    '      function safeBuildOrigin(){throw Error("local_remote_build_disabled");}\n')
    source = _block(source, "      function authHeaders(path){", "      async function request(path,body,binaryHeaders=null,signal=null){", """
      function authHeaders(path){
        if(location.origin!=="http://127.0.0.1:8080"||apiBase!==location.origin+"/local/api")
          throw Error("local_origin_required");
        const local={"X-Kakao-Local-Request":"1"};
        if(path==="/device/check")return local;
        if(path==="/enroll"||path==="/device/forget"||path==="/privileged/session"||path==="/favorites/migrate")
          throw Error("local_route_disabled");
        if(!device||expires<=Date.now()/1000){forgetDevice();disconnectLocal();connectionPhase="error";sync();throw Error("device_expired");}
        if(path==="/session")return local;
        if(!session||sessionExpiry<=Date.now()/1000){disconnectLocal();connectionPhase="error";sync();throw Error("session_expired");}
        return {...local,Authorization:"Bearer "+session};
      }
""")
    source = _once(source, 'credentials:"include",cache:"no-store",redirect:"error"});\n        if(!response.ok)throw Error("media_missing");',
                   'credentials:"same-origin",cache:"no-store",redirect:"error"});\n        if(!response.ok)throw Error("media_missing");')
    source = _once(source, '...(body!==undefined?{body:binaryHeaders?body:JSON.stringify(body)}:{}),...(signal?{signal}:{}),cache:"no-store",redirect:"error",credentials:"include"});}',
                   '...(body!==undefined?{body:binaryHeaders?body:JSON.stringify(body)}:{}),...(signal?{signal}:{}),cache:"no-store",redirect:"error",credentials:"same-origin"});}')
    source = _block(source, "      async function migrateFavorites(){", "      function favoritePartialHint(data){",
                    "      async function migrateFavorites(){return false;}\n")
    status_anchor = ('        const d=await readAppStatus(bootstrap).catch(error=>{\n'
                     '          if(session===boundSession&&epoch===boundEpoch&&session){\n'
                     '            if(bootstrap){initialRecentAttempted=true;initialRecentIntent=null;}\n'
                     '            account="unknown";windowOnly=false;markAccountUnverified();\n'
                     '          }\n'
                     '          throw error;\n'
                     '        }).finally(()=>{if(session===boundSession&&epoch===boundEpoch)initialBootstrapInFlight=false;}),i=d.installation||{},reason=d.account_state_reason;\n'
                     '        if(session!==boundSession||epoch!==boundEpoch||!session)return;')
    source = _once(source, status_anchor,
                   '        localStartProof=null;\n'+status_anchor+'\n        rememberLocalStartStatus(d);')
    source = _once(source, '      if(typeof createWindowsBuildPanel==="function"){',
                   '      if(false&&typeof createWindowsBuildPanel==="function"){')
    source = _once(source, '      ui.compose.addEventListener("input",sync);',
                   _LOCAL_SCREEN_CONTROLLER + '      ui.compose.addEventListener("input",sync);')
    source = _once(source, '        windowsBuildPanel?.setConnected(connected&&mode==="general");',
                   '        syncLocalScreen(connected);')
    # These functions are only called after the local screen declarations and
    # event initialization above. All auth/session/room/pending guards remain.
    source = _once(source, '        ui.enroll.hidden=ui["register-code"].hidden=registrationGuide.hidden=registered||checkingDevice;',
                   '        ui.enroll.hidden=ui["register-code"].hidden=registrationGuide.hidden=true;')
    source = _once(source, 'ui.forget.hidden=!registered;',
                   'ui.forget.hidden=true;')
    source = _once(source, 'badge.textContent={error:"서버 연결 오류",connected:"서버 연결 완료",connecting:"연결 확인 중",disconnected:"서버 연결 해제",unregistered:"기기 등록 필요"}[state];',
                   'badge.textContent={error:"로컬 연결 오류",connected:"로컬 연결 완료",connecting:"연결 확인 중",disconnected:"로컬 연결 해제",unregistered:"로컬 실행기 연결 필요"}[state];')
    source = _once(source, '      say("브라우저 등록 상태 확인 중…");sync();',
                   '      say("로컬 실행기 연결 확인 중…");sync();')
    source = _once(source, '            say("등록된 브라우저 · 서버 자동 연결 중…");sync();',
                   '            say("로컬 실행기 · 서버 연결 중…");sync();')
    source = _once(source, 'say("등록 코드를 입력해 주세요.");',
                   'say("로컬 실행기 연결이 만료되었습니다. 실행기에서 다시 열어 주세요.");')
    source = _once(source, '<p id="app-status" role="status" aria-live="polite">등록 코드를 입력해 주세요.</p>',
                   '<p id="app-status" role="status" aria-live="polite">로컬 실행기 연결 확인 중…</p>')
    source = _once(source, '아래 개발자 도구에서 서버 설치·실행 상태를 확인한 뒤 상태 확인을 다시 눌러주세요.',
                   '로컬 실행기 또는 관리자가 서버 설치·실행 상태를 확인한 뒤 상태 확인을 다시 눌러주세요.')
    source = _once(source, '아래 개발자 도구에서 서버의 설치 상태를 확인해 주세요.',
                   '관리자가 서버의 카카오톡 설치 상태를 확인해 주세요.')
    source = _once(source, '개발자 도구의 ‘열린 카카오톡 창’에서 메인 창을 선택한 뒤 도구를 닫고 상태를 확인해 주세요.',
                   '아래 로컬 화면 연결에서 실제 메인 창을 확인하고 화면을 닫아 주세요.')
    source = _once(source, '아래 개발자 도구에서 카카오톡 실행 상태를 확인하고, 실제 창이 열린 뒤 상태 확인을 다시 눌러주세요.',
                   '실행 버튼이 표시되면 카카오톡 실행을 요청할 수 있습니다. 실제 창이 열린 뒤 상태 확인을 다시 눌러주세요.')
    return source


def bootstrap_page() -> str:
    """Unauthenticated launch page: one-use capability never reaches an URL query."""
    return """<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer"><title>카카오톡 로컬 연결</title>
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:linear-gradient(135deg,#d8e9fa,#ede4f5);color:#20324a;font:16px system-ui}main{width:min(420px,calc(100% - 48px));box-sizing:border-box;background:#ffffffdf;border:1px solid white;border-radius:20px;padding:22px;box-shadow:0 15px 44px #56708d25}p{line-height:1.6}</style>
</head><body><main><h1>로컬 연결</h1><p id="status" role="status" aria-live="polite">실행기 연결을 확인합니다.</p></main>
<script>
(async()=>{
  const status=document.getElementById("status");
  let capability=location.hash.slice(1);
  history.replaceState(null,"",location.pathname);
  if(location.origin!=="http://127.0.0.1:8080"||!(/^[A-Za-z0-9_-]{43}$/).test(capability)){
    capability="";status.textContent="실행기에서 로컬 웹을 다시 열어 주세요.";return;
  }
  try{
    const bytes=JSON.stringify({capability});capability="";
    const response=await fetch("/local/bootstrap",{method:"POST",
      headers:{"Content-Type":"application/json","X-Kakao-Local-Request":"1"},
      body:bytes,credentials:"same-origin",cache:"no-store",redirect:"error"});
    const result=await response.json().catch(()=>null);
    if(!response.ok||result?.state!=="ready")throw Error("bootstrap_rejected");
    location.replace("/");
  }catch(_){status.textContent="실행기 연결을 확인하지 못했습니다. 실행기에서 다시 열어 주세요.";}
})();
</script></body></html>"""


def screen_page() -> str:
    """Authenticated local lease frame, same-origin WebSocket only."""
    return """<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="referrer" content="no-referrer">
<title>로컬 카카오톡 화면</title><style>html,body{margin:0;width:100%;height:100%;background:#090b10;color:#e8eef5;font:14px system-ui}#display{width:100%;height:100%;overflow:hidden}#state{position:absolute;z-index:2;left:10px;top:10px;padding:8px 10px;border-radius:8px;background:#171c28ec;max-width:calc(100% - 40px);pointer-events:none}</style>
</head><body><p id="state" role="status" aria-live="polite">로컬 화면 연결 중</p><div id="display"></div>
<script type="module">
const state=document.getElementById("state");
if(location.origin==="http://127.0.0.1:8080"&&window.parent!==window){
  let rfb=null,finished=false;
  const stop=text=>{finished=true;state.hidden=false;state.textContent=text;if(rfb){const old=rfb;rfb=null;try{old.disconnect();}catch(_){}}};
  try{
    const {default:RFB}=await import("/local/assets/core/rfb.js");
    rfb=new RFB(document.getElementById("display"),"ws://127.0.0.1:8080/local/screen/ws");
    rfb.scaleViewport=true;rfb.resizeSession=false;
    rfb.addEventListener("connect",()=>{state.hidden=true;});
    rfb.addEventListener("credentialsrequired",()=>stop("추가 화면 인증이 필요합니다. 화면을 닫고 실행기를 확인해 주세요."));
    rfb.addEventListener("securityfailure",()=>stop("화면 권한을 확인하지 못했습니다."));
    rfb.addEventListener("disconnect",()=>{if(finished)return;state.hidden=false;state.textContent="화면 연결이 종료되었습니다. 위의 화면 닫기를 눌러 채팅으로 돌아가세요.";});
    window.addEventListener("pagehide",()=>{if(rfb){rfb.disconnect();rfb=null;}});
  }catch(_){stop("로컬 화면 연결을 확인하지 못했습니다.");}
}else{state.textContent="실행기의 로컬 화면에서만 연결할 수 있습니다.";}
</script></body></html>"""
