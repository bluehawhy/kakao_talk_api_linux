const test=require("node:test"),assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const html=fs.readFileSync(new URL("../../index.html",require("node:url").pathToFileURL(__filename)),"utf8");
const normalize=html.slice(html.indexOf("    // Shared chat message normalization:"),html.indexOf("    // End shared chat message normalization."));
const general=html.slice(html.indexOf("    // General app controller;"),html.indexOf("    // End general app controller."));
class Node{
  constructor(){this.value="";this._text="";this.events={};this.children=[];this.dataset={};}
  get textContent(){return this._text+this.children.map(n=>n.textContent||"").join("");}
  set textContent(v){this._text=String(v);this.children=[];}
  addEventListener(n,f){this.events[n]=f;}
  fire(n,event={preventDefault(){}}){return this.events[n]?.(event);}
  append(...x){this.children.push(...x);}
  replaceChildren(...x){this._text="";this.children=x;}
  setAttribute(n,v){this[n]=v;}
  querySelectorAll(){return this.children.flatMap(c=>c.children).filter(x=>x.type==="button");}
}
const scope="a".repeat(64),session="T".repeat(43),pending="12345678-1234-4123-8123-123456789abc";
const validDevice=()=>({registered:true,expires_at:Math.floor(Date.now()/1000)+1800,favorite_scope_id:scope});
const sessionReceipt=()=>({session_token:session,expires_at:Math.floor(Date.now()/1000)+900,favorite_scope_id:scope});
const ready=()=>({installation:{client_ready:true,label:"UIA 확인"},account_state:"logged_in",account_state_reason:"uia_verified"});
const list=()=>({state:"recent",list_state:"read",favorite_scope:"shared",rooms:[{id:"R".repeat(32),name:"합성 방",label:"합성 방, 합성 미리보기, 오전 9:00",can_open:true}],favorites:[]});
const http=(status,data)=>({httpStatus:status,data});
const flush=()=>new Promise(resolve=>setImmediate(resolve));
function fixture(overrides={},initialStorage={},navigatorMock=undefined){
  const nodes={},calls=[],stored={...initialStorage},get=id=>nodes[id]??=new Node(),el=id=>get("app-"+id);
  const routes={"/device/check":validDevice,"/session":sessionReceipt,"/status":ready,"/rooms":list,"/session/logout":()=>({logged_out:true}),...overrides};
  const world={Date,URL,navigator:navigatorMock,token:"",manualRetryButtons:[get("screen-privilege-retry"),get("developer-privilege-retry")],privilegeCleanup:Promise.resolve(),manualStatus(){},validPrivilegeReceipt:()=>false,setSession(){},closePrivileged:()=>Promise.resolve(),queuePrivilegeLogout:()=>Promise.resolve(),destroyViewerFrame(){},connectViewer(){},
    location:{origin:"https://app.bluewaikiki.top"},apiBase:"https://api.bluewaikiki.top/kakao_talk",localStorage:{getItem:k=>stored[k]??null,setItem:(k,v)=>stored[k]=String(v),removeItem:k=>delete stored[k]},document:{getElementById:get,createElement:()=>new Node()},window:{confirm:()=>true,addEventListener(){}},crypto:{randomUUID:()=>pending},clearTimeout(){},setTimeout(){},
    fetch:async(url,opts)=>{const rawPath=url.split("/v1/desktop-app")[1],path=rawPath==="/rooms?foreground_only=true"?"/rooms":rawPath,body=opts.body?JSON.parse(opts.body):undefined;calls.push({path,rawPath,body,opts,chatHidden:el("chat-layout").hidden});const result=await (path==="/rooms/refresh"?(routes[path]?.(body,opts)??routes["/rooms"]?.(undefined,opts)):routes[path]?.(body,opts));const code=result?.httpStatus|| (result?200:404);return {ok:code>=200&&code<300,status:code,json:async()=>result?.data||result||{detail:{code:"not_found"}}};}};
  vm.createContext(world);vm.runInContext(normalize+general,world);return {el,calls,stored,world};
}
const paths=f=>f.calls.map(c=>c.path);
function assertNoOpenOrSend(f){assert.equal(f.calls.filter(c=>c.body?.action||c.path==="/action").length,0);}
test("valid registered cookie auto-connects once, list only after explicit refresh",async()=>{
  let complete;const f=fixture({"/rooms":()=>new Promise(resolve=>complete=resolve)});await flush();
  assert.deepEqual(paths(f),["/device/check","/session","/status"]);
  const refresh=f.el("rooms-refresh").fire("click");await flush();
  assert.deepEqual(paths(f),["/device/check","/session","/status","/rooms/refresh"]);
  assert.equal(f.calls.at(-1).chatHidden,false,"verified login reveals chat before the list reply");
  assert.equal(f.calls.at(-1).rawPath,"/rooms/refresh");assert.deepEqual(f.calls.at(-1).body,{});
  assert.equal(f.el("chat-layout").hidden,false);assert.equal(f.el("compose").disabled,true);assert.equal(f.el("recent").dataset.listState,"loading");
  assert.equal(f.calls[1].opts.credentials,"include");assert.equal(f.calls[1].opts.headers.Authorization,undefined);
  assert.equal(f.calls[2].opts.headers.Authorization,"Bearer "+session);
  complete(list());await refresh;await flush();assert.equal(f.el("recent").children.length,1);assert.equal(f.el("connect").hidden,true);assert.equal(f.el("registration-guide").hidden,true);
  await f.el("connect").fire("click");assert.equal(f.calls.filter(c=>c.path==="/session").length,1);
  assertNoOpenOrSend(f);assert.equal(JSON.stringify(f.stored).includes(session),false);
});
test("registration check hides code entry while pending, unregistered expired and revoked browser never auto-connect",async()=>{
  let complete;const pendingCheck=fixture({"/device/check":()=>new Promise(resolve=>complete=resolve)});await flush();
  assert.equal(pendingCheck.el("register-code").hidden,true);assert.deepEqual(paths(pendingCheck),["/device/check"]);
  complete(http(401,{detail:{code:"app_device_grant_required"}}));await flush();assert.equal(pendingCheck.el("register-code").hidden,false);assert.equal(pendingCheck.el("chat-layout").hidden,true);assert.deepEqual(paths(pendingCheck),["/device/check"]);
  for(const receipt of [{registered:false},{registered:true,expires_at:1},http(401,{detail:{code:"app_device_revoked"}})]){
    const f=fixture({"/device/check":()=>receipt});await flush();assert.deepEqual(paths(f),["/device/check"]);assert.equal(f.el("chat-layout").hidden,true);assert.equal(f.el("registration-guide").hidden,false);assertNoOpenOrSend(f);
  }
});
test("revocation between cookie check and session fails closed without status or chat read",async()=>{
  const f=fixture({"/session":()=>http(401,{detail:{code:"app_device_grant_required"}})});await flush();
  assert.deepEqual(paths(f),["/device/check","/session"]);assert.equal(f.el("register-code").hidden,false);assert.equal(f.el("chat-layout").hidden,true);assertNoOpenOrSend(f);
});
test("one-time migration rechecks the scoped local state under the browser lock, never restores removed favorites",async()=>{
  let release,lockName;const key="kakaoGeneralFavorites-v1:"+scope;
  const legacy={id:"F".repeat(32),name:"합성 이전 즐겨찾기",kind:"self",label:"합성 미리보기 금지"};
  const f=fixture({"/rooms":list},{[key]:JSON.stringify({version:1,migrated:true,items:[{id:legacy.id,name:legacy.name,kind:legacy.kind}]})},{locks:{request:(name,opts,callback)=>new Promise((resolve,reject)=>{
    lockName=name;assert.equal(opts.mode,"exclusive");release=()=>{try{resolve(callback());}catch(e){reject(e);}};
  })}});
  await flush();const refresh=f.el("rooms-refresh").fire("click");await flush();assert.equal(lockName,key);assert.ok(release);
  // Another same-registration tab completes its migration then removes the prior favorite.
  const emptied=JSON.stringify({version:1,migrated:true,items:[]});f.stored[key]=emptied;
  release();await refresh;await flush();assert.equal(f.stored[key],emptied);assert.equal(f.el("favorites").children.length,0);assert.equal(f.el("recent").children.length,1);assert.equal(f.calls.filter(c=>c.path==="/favorites/migrate").length,0);assertNoOpenOrSend(f);
});
test("changed registration scope between check and session never loads another scope or previous local favorites",async()=>{
  const oldKey="kakaoGeneralFavorites-v1:"+scope,old=JSON.stringify({version:1,migrated:true,items:[{id:"F".repeat(32),name:"이전 합성 방",kind:"unknown"}]});
  const f=fixture({"/session":()=>({...sessionReceipt(),favorite_scope_id:"b".repeat(64)})},{[oldKey]:old});await flush();
  assert.deepEqual(paths(f),["/device/check","/session"]);assert.equal(f.el("chat-layout").hidden,true);assert.equal(f.el("favorites").children.length,0);assert.equal(f.stored[oldKey],old);assert.match(f.el("status").textContent,/등록 정보가 바뀌었어요/);assertNoOpenOrSend(f);
});
test("unverified account never opens or lists chat automatically; manual status confirmation reveals ready workspace",async()=>{
  let loaded=false;const f=fixture({"/status":()=>loaded?ready():{installation:{client_ready:true,label:"대기"},account_state:"login_required",account_state_reason:"uia_verified"}});await flush();
  assert.deepEqual(paths(f),["/device/check","/session","/status"]);assert.equal(f.el("chat-layout").hidden,false);assert.equal(f.el("rooms-refresh").disabled,false);
  loaded=true;await f.el("status-refresh").fire("click");assert.deepEqual(paths(f),["/device/check","/session","/status","/status"]);assert.equal(f.el("chat-layout").hidden,false);assertNoOpenOrSend(f);
});
test("explicit disconnect remains effective until a manual connect or the next load",async()=>{
  const f=fixture();await flush();await f.el("disconnect").fire("click");await flush();assert.equal(f.el("connect").hidden,false);assert.equal(f.el("chat-layout").hidden,true);assert.equal(f.calls.filter(c=>c.path==="/session").length,1);assert.equal(f.calls.filter(c=>c.path==="/session/logout").length,1);
  await f.el("connect").fire("click");assert.equal(f.calls.filter(c=>c.path==="/session").length,2);assert.equal(f.el("chat-layout").hidden,false);assertNoOpenOrSend(f);
});
test("reload with previous uncertain send auto-connects only to status; no automatic list/open/send or pending removal",async()=>{
  const f=fixture({}, {"kakaoGeneralPending-v1":pending});await flush();assert.deepEqual(paths(f),["/device/check","/session","/status"]);assert.equal(f.el("check-send").disabled,false);assert.equal(f.el("send").disabled,true);assert.equal(f.stored["kakaoGeneralPending-v1"],pending);assertNoOpenOrSend(f);
});

test("connection badge reflects transport state, never localized room/account status",async()=>{
  let complete;const target=fixture({"/session":()=>new Promise(resolve=>complete=resolve)});
  await flush();assert.equal(target.el("connection-badge").dataset.state,"connecting");
  complete(sessionReceipt());await flush();assert.equal(target.el("connection-badge").dataset.state,"connected");
  assert.match(target.el("status").textContent,/서버 연결 완료/);assert.equal(target.el("connection-badge").textContent,"서버 연결 완료");
  await target.el("disconnect").fire("click");assert.equal(target.el("connection-badge").dataset.state,"disconnected");
  const unavailable=fixture({"/session":()=>http(503,{detail:{code:"service_unavailable"}})});await flush();
  assert.equal(unavailable.el("connection-badge").dataset.state,"error");
  const unauthorized=fixture({"/status":()=>http(401,{detail:{code:"app_session_required"}})});await flush();
  assert.equal(unauthorized.el("connection-badge").dataset.state,"error");
  const noRegistration=fixture({"/device/check":()=>http(401,{detail:{code:"app_device_grant_required"}})});await flush();
  assert.equal(noRegistration.el("connection-badge").dataset.state,"unregistered");
  const unknownAccount=fixture({"/status":()=>({account_state:"unknown",account_state_reason:"uia_unverified"})});await flush();
  assert.equal(unknownAccount.el("connection-badge").dataset.state,"connected");
  let statusHealthy=false;
  const statusFailure=fixture({"/status":()=>statusHealthy?ready():http(503,{detail:{code:"service_unavailable"}})});await flush();
  assert.equal(statusFailure.el("connection-badge").dataset.state,"error");
  statusHealthy=true;await statusFailure.el("status-refresh").fire("click");
  assert.equal(statusFailure.el("connection-badge").dataset.state,"connected");
  const missingList=fixture({"/rooms":()=>({...list(),list_state:"unverified",rooms:[]})});await flush();await missingList.el("rooms-refresh").fire("click");
  assert.equal(missingList.el("connection-badge").dataset.state,"connected");
  const listFailure=fixture({"/rooms":()=>http(503,{detail:{code:"app_recent_unverified"}})});await flush();await listFailure.el("rooms-refresh").fire("click");
  assert.equal(listFailure.el("connection-badge").dataset.state,"connected");
});
test("compact connection row is keyboard scrollable, native build disclosure preserved",()=>{
  assert.match(html,/<div class="app-connect-line" role="region" aria-label="서버 연결 및 앱 관리" tabindex="0">/);
  assert.match(html,/<span id="app-connection-badge" role="status" aria-live="polite" data-state="connecting">/);
  for(const state of ["connected","error"])assert.ok(html.includes('data-state="'+state+'"'));
  assert.match(html,/<details id="app-windows-build-panel"[^>]*>/);assert.match(html,/<summary class="app-build-summary">/);
});

test("inline account diagnostic uses bounded enum labels, preserves server badge and gates",async()=>{
  const cases=[
    [{installation:{stage:"launching",label:"합성 실행 중"},account_state:"unknown",account_state_reason:"lifecycle_unverified"},"launching","창 확인 중 · 계정 확인 대기"],
    [{installation:{stage:"complete",label:"합성 완료"},account_state:"logged_in",account_state_reason:"uia_verified"},"verified","확인 완료"],
    [{installation:{stage:"complete"},account_state:"login_required",account_state_reason:"uia_verified"},"login_required","로그인 필요"],
    [{installation:{stage:"complete"},account_state:"unknown",account_state_reason:"uia_unverified"},"account_unknown","계정 상태 미확인"],
    [{installation:{stage:"complete"},account_state:"unknown",account_state_reason:"uia_unverified",client_process_state:"running",client_window_state:"main"},"window_only","창 확인 · 계정 미확인"],
    [{installation:{stage:"complete"},account_state:"unknown",account_state_reason:"uia_unverified",client_process_state:"stopped"},"process_stopped","실행 안 됨 · 계정 미확인"],
    [{installation:{stage:"launching"},account_state:"unknown",account_state_reason:"lifecycle_busy"},"lifecycle_busy","설치·실행 작업 중"],
    [{installation:{stage:"complete"},account_state:"unknown",account_state_reason:"lifecycle_changed"},"lifecycle_changed","상태 재확인 필요"],
    [{installation:{stage:"unknown"},account_state:"unknown",account_state_reason:"package_not_installed"},"package_missing","설치 확인 필요"],
    [{installation:{stage:"complete"},account_state:"unknown",account_state_reason:"lifecycle_unverified"},"lifecycle_unverified","실행 상태 미확인"],
    [{installation:{stage:"합성 원본 경로"},account_state:"logged_in",account_state_reason:"합성 원본 오류"},"account_unknown","계정 상태 미확인"]
  ];
  for(const [status,key,text] of cases){
    const f=fixture({"/status":()=>status});await flush();
    assert.equal(f.el("account-diagnostic").dataset.state,key);
    assert.equal(f.el("account-diagnostic").textContent,text);
    assert.equal(f.el("connection-badge").dataset.state,"connected");
    assert.equal(f.el("account-help").dataset.compact,key==="verified"?"yes":"no");
    assert.equal(f.calls.filter(c=>c.path==="/status").length,1);
    assert.equal(f.calls.filter(c=>c.path==="/rooms"||c.path==="/rooms/refresh").length,0);
    assertNoOpenOrSend(f);
    if(key==="launching")assert.match(f.el("install-status").textContent,/창 확인 중 · 계정 확인 대기/);
  }
});
test("status diagnostic updates only on explicit status read; read failure and disconnect distinguished",async()=>{
  let response={installation:{stage:"launching",label:"실행 확인"},account_state:"unknown",account_state_reason:"lifecycle_unverified"};
  const f=fixture({"/status":()=>response});await flush();
  assert.equal(f.el("account-diagnostic").dataset.state,"launching");
  response=http(503,{detail:{code:"service_unavailable"}});
  await f.el("status-refresh").fire("click");assert.equal(f.el("account-diagnostic").dataset.state,"error");assert.equal(f.el("connection-badge").dataset.state,"error");
  response=ready();await f.el("status-refresh").fire("click");assert.equal(f.el("account-diagnostic").dataset.state,"verified");assert.equal(f.el("connection-badge").dataset.state,"connected");
  await f.el("disconnect").fire("click");assert.equal(f.el("account-diagnostic").dataset.state,"disconnected");assert.equal(f.el("account-panel").hidden,true);
  assert.equal(f.calls.filter(c=>c.path==="/status").length,3);assertNoOpenOrSend(f);
});
test("successful status header groups title, diagnostic, state and status controls; success help accessible",()=>{
  const header=html.slice(html.indexOf('<div class="app-card-head app-account-line">'),html.indexOf('<p id="app-account-help"'));
  for(const id of ["app-account-diagnostic","app-install-status","app-archive-status","app-status-refresh"])assert.ok(header.includes('id="'+id+'"'));
  assert.match(header,/aria-describedby="app-account-help"/);
  assert.match(html,/#general-app #app-account-help\[data-compact="yes"\].*clip:rect/);
});
