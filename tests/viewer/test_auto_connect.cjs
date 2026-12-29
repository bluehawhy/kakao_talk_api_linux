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
  const nodes={},calls=[],events={},stored={...initialStorage},get=id=>nodes[id]??=new Node(),el=id=>get("app-"+id);
  const routes={"/device/check":validDevice,"/session":sessionReceipt,"/favorites":()=>({state:"favorites",favorite_scope:"shared",favorites:[]}),"/status":ready,"/rooms":list,"/session/logout":()=>({logged_out:true}),...overrides};
  const world={Date,URL,navigator:navigatorMock,token:"",manualRetryButtons:[get("screen-privilege-retry"),get("developer-privilege-retry")],privilegeCleanup:Promise.resolve(),manualStatus(){},validPrivilegeReceipt:()=>false,setSession(){},closePrivileged:()=>Promise.resolve(),queuePrivilegeLogout:()=>Promise.resolve(),destroyViewerFrame(){},connectViewer(){},
    location:{origin:"https://app.bluewaikiki.top"},apiBase:"https://api.bluewaikiki.top/kakao_talk",localStorage:{getItem:k=>stored[k]??null,setItem:(k,v)=>stored[k]=String(v),removeItem:k=>delete stored[k]},document:{getElementById:get,createElement:()=>new Node()},window:{confirm:()=>true,addEventListener(name,fn){events[name]=fn;}},crypto:{randomUUID:()=>pending},clearTimeout(){},setTimeout(){},
    fetch:async(url,opts)=>{const rawPath=url.split("/v1/desktop-app")[1],path=rawPath==="/rooms?foreground_only=true"?"/rooms":rawPath,body=opts.body?JSON.parse(opts.body):undefined;calls.push({path,rawPath,body,opts,chatHidden:el("chat-layout").hidden});const result=await (path==="/rooms/refresh"?(routes[path]?.(body,opts)??routes["/rooms"]?.(undefined,opts)):routes[path]?.(body,opts));const code=result?.httpStatus|| (result?200:404);return {ok:code>=200&&code<300,status:code,json:async()=>result?.data||result||{detail:{code:"not_found"}}};}};
  vm.createContext(world);vm.runInContext(normalize+general,world);return {el,calls,stored,world,events};
}
const paths=f=>f.calls.map(c=>c.path);
function assertNoOpenOrSend(f){assert.equal(f.calls.filter(c=>c.body?.action||c.path==="/action").length,0);}
test("valid registered cookie auto-connects and loads recent exactly once; duplicate manual click while pending does not stack",async()=>{
  let complete;const f=fixture({"/rooms":()=>new Promise(resolve=>complete=resolve)});await flush();
  assert.deepEqual(paths(f),["/device/check","/session","/favorites","/status","/rooms/refresh"]);
  const refresh=f.el("rooms-refresh").fire("click");await flush();
  assert.deepEqual(paths(f),["/device/check","/session","/favorites","/status","/rooms/refresh"]);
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
  assert.deepEqual(paths(f),["/device/check","/session","/favorites","/status"]);assert.equal(f.el("chat-layout").hidden,false);assert.equal(f.el("rooms-refresh").disabled,false);
  loaded=true;await f.el("status-refresh").fire("click");assert.deepEqual(paths(f),["/device/check","/session","/favorites","/status","/status","/rooms/refresh"]);await flush();assert.equal(f.el("chat-layout").hidden,false);assertNoOpenOrSend(f);
});
test("explicit disconnect remains effective until a manual connect or the next load",async()=>{
  const f=fixture();await flush();await f.el("disconnect").fire("click");await flush();assert.equal(f.el("connect").hidden,false);assert.equal(f.el("chat-layout").hidden,true);assert.equal(f.calls.filter(c=>c.path==="/session").length,1);assert.equal(f.calls.filter(c=>c.path==="/session/logout").length,1);
  await f.el("connect").fire("click");assert.equal(f.calls.filter(c=>c.path==="/session").length,2);assert.equal(f.el("chat-layout").hidden,false);assertNoOpenOrSend(f);
});
test("reload with previous uncertain send auto-connects only to status; no automatic list/open/send or pending removal",async()=>{
  const f=fixture({}, {"kakaoGeneralPending-v1":pending});await flush();assert.deepEqual(paths(f),["/device/check","/session","/favorites","/status"]);assert.equal(f.el("check-send").disabled,false);assert.equal(f.el("send").disabled,true);assert.equal(f.stored["kakaoGeneralPending-v1"],pending);assertNoOpenOrSend(f);
});

test("connection badge reflects transport state, never localized room/account status",async()=>{
  let complete;const target=fixture({"/session":()=>new Promise(resolve=>complete=resolve)});
  await flush();assert.equal(target.el("connection-badge").dataset.state,"connecting");
  complete(sessionReceipt());await flush();assert.equal(target.el("connection-badge").dataset.state,"connected");
  assert.match(target.el("status").textContent,/최근 채팅/);assert.equal(target.el("connection-badge").textContent,"서버 연결 완료");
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
    assert.equal(f.calls.filter(c=>c.path==="/rooms"||c.path==="/rooms/refresh").length,key==="verified"?1:0);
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
  response=ready();await f.el("status-refresh").fire("click");await flush();assert.equal(f.el("account-diagnostic").dataset.state,"verified");assert.equal(f.el("connection-badge").dataset.state,"connected");
  await f.el("disconnect").fire("click");assert.equal(f.el("account-diagnostic").dataset.state,"disconnected");assert.equal(f.el("account-panel").hidden,true);
  assert.equal(f.calls.filter(c=>c.path==="/status").length,3);assertNoOpenOrSend(f);
});
test("successful status header groups title, diagnostic, state and status controls; success help accessible",()=>{
  const header=html.slice(html.indexOf('<div class="app-card-head app-account-line">'),html.indexOf('<p id="app-account-help"'));
  for(const id of ["app-account-diagnostic","app-install-status","app-archive-status","app-status-refresh"])assert.ok(header.includes('id="'+id+'"'));
  assert.match(header,/aria-describedby="app-account-help"/);
  assert.match(html,/#general-app #app-account-help\[data-compact="yes"\].*clip:rect/);
});

const metadataFavorite=(id="F".repeat(32),name="저장된 합성 방",kind="group")=>({id,favorite_id:id,name,label:name,kind,favorite:true,can_open:false});
const metadataList=(items=[metadataFavorite()])=>({state:"favorites",favorite_scope:"shared",favorites:items});
test("initial connection loads metadata before login status, no native rooms action and login guard remains",async()=>{
  let finishStatus,readyNow=false;
  const f=fixture({"/favorites":()=>metadataList(),"/status":()=>readyNow?ready():new Promise(resolve=>finishStatus=resolve),"/rooms/refresh":()=>({...list(),favorites:[metadataFavorite()]})});
  await flush();
  assert.deepEqual(paths(f),["/device/check","/session","/favorites","/status"]);
  assert.equal(f.calls[2].opts.method,"GET");assert.equal(f.calls[2].opts.headers.Authorization,"Bearer "+session);
  assert.equal(f.el("favorites").children[0].children[0].textContent,"저장된 합성 방");
  assert.equal(f.el("favorites").children[0].children[0].disabled,true);
  assert.equal(f.el("recent").children.length,0);assert.notEqual(f.el("recent").dataset.listState,"verified");
  finishStatus({account_state:"login_required",account_state_reason:"uia_verified"});await flush();
  assert.equal(f.el("favorites").children[0].children[0].disabled,true);
  await f.el("favorites").children[0].children[0].fire("click");assertNoOpenOrSend(f);
  readyNow=true;await f.el("status-refresh").fire("click");await flush();
  assert.equal(f.el("favorites").children[0].children[0].disabled,false);
  assert.equal(f.calls.filter(c=>c.path.startsWith("/rooms")).length,1);
});
test("initial saved favorite is usable before manual refresh and reloaded on explicit reconnect",async()=>{
  const id="F".repeat(32),rid="R".repeat(32);let loaded=0;
  const f=fixture({"/favorites":()=>{loaded++;return metadataList([metadataFavorite(id,"저장된 합성 방")]);},
    "/rooms/refresh":()=>({...list(),rooms:[],favorites:[metadataFavorite(id,"저장된 합성 방")]}),
    "/rooms":body=>{assert.deepEqual(body,{action:"favorite_prepare_auto",id});return {state:"favorite_reactivated",favorite_id:id,name:"저장된 합성 방",room_id:rid,room_kind:"group",room_access:"read_only"};},
    ["/room?room_id="+rid]:()=>({state:"room",room_id:rid,name:"저장된 합성 방",room_access:"read_only",messages:[{status:"read",text:"synthetic",direction:"incoming"}]})});
  await flush();assert.equal(f.el("favorites").children[0].children[0].disabled,false);
  await f.el("favorites").children[0].children[0].fire("click");
  assert.equal(f.el("messages").children.length,1);assert.equal(f.el("send").disabled,true);
  assert.equal(f.calls.filter(c=>c.path==="/rooms/refresh").length,1);
  await f.el("disconnect").fire("click");assert.equal(f.el("favorites").children.length,0);
  await f.el("connect").fire("click");await flush();assert.equal(loaded,2);assert.equal(f.calls.filter(c=>c.path==="/rooms/refresh").length,2);
  assert.equal(f.el("favorites").children.length,1);assert.equal(f.el("recent").children.length,0);
});
test("malformed or unavailable initial metadata never proves empty or triggers native reads; 401 fails closed",async()=>{
  const f0=metadataFavorite(),variants=[
    {...metadataList(),rooms:[]},metadataList([f0,f0]),metadataList([{...f0,favorite_id:"X".repeat(32)}]),
    metadataList([{...f0,label:"private preview"}]),metadataList([{...f0,name:"bad\nname"}]),
    metadataList([{...f0,kind:"bad"}]),metadataList([{...f0,can_open:true}]),
    metadataList([{...f0,favorite:false}]),metadataList([{...f0,id:"bad",favorite_id:"bad"}]),
    http(503,{detail:{code:"unavailable"}})];
  for(const result of variants){
    const f=fixture({"/favorites":()=>result,"/status":()=>({account_state:"logged_in"})});await flush();
    assert.equal(f.el("favorites").children.length,0);assert.equal(f.el("chat-layout").hidden,false);
    assert.match(f.el("rooms-status").textContent,/확인하지 못했어요/);
    assert.equal(f.calls.filter(c=>c.path==="/status").length,1);
    assert.equal(f.calls.filter(c=>c.path.startsWith("/rooms")).length,0);
  }
  const denied=fixture({"/favorites":()=>http(401,{detail:{code:"app_session_required"}})});await flush();
  assert.equal(denied.el("chat-layout").hidden,true);assert.equal(denied.calls.filter(c=>c.path==="/status").length,0);
});
test("late initial favorites response cannot render or read native status after page session epoch changes",async()=>{
  let finish;
  const f=fixture({"/favorites":()=>new Promise(resolve=>finish=resolve)});
  await flush();assert.deepEqual(paths(f),["/device/check","/session","/favorites"]);
  f.events.pagehide();finish(metadataList());await flush();
  assert.equal(f.el("favorites").children.length,0);
  assert.deepEqual(paths(f),["/device/check","/session","/favorites"]);
});
test("initial metadata preserves all legacy migrated favorites even above the new-add limit",async()=>{
  const items=Array.from({length:21},(_,i)=>metadataFavorite(String(i).padStart(32,"F"),"저장된 합성 방 "+i));
  const f=fixture({"/favorites":()=>metadataList(items),"/status":()=>({account_state:"logged_in"})});await flush();
  assert.equal(f.el("favorites").children.length,21);
  assert.equal(f.el("favorites").children[20].children[0].textContent,"저장된 합성 방 20");
  assert.match(f.el("rooms-status").textContent,/21개/);
  assert.deepEqual(paths(f),["/device/check","/session","/favorites","/status"]);
  assertNoOpenOrSend(f);
});
test("favorites empty affordance appears only after a verified metadata or manual list receipt",async()=>{
  const selector='#general-app #app-favorites[data-load-state="verified"]:empty::after { content:"최근 채팅 옆 ☆를 눌러 추가하세요."; }';
  assert.ok(html.includes(selector));assert.doesNotMatch(html,/#app-favorites:empty::after \{ content:"최근 채팅 옆/);
  let finish;
  const f=fixture({"/favorites":()=>new Promise(resolve=>finish=resolve),"/status":()=>({account_state:"logged_in"})});
  await flush();assert.equal(f.el("favorites").dataset.loadState,"loading");
  finish(http(503,{detail:{code:"unavailable"}}));await flush();
  assert.equal(f.el("favorites").dataset.loadState,"unverified");
  await f.el("rooms-refresh").fire("click");assert.equal(f.el("favorites").dataset.loadState,"verified");
  await f.el("disconnect").fire("click");assert.equal(f.el("favorites").dataset.loadState,"unverified");
  const empty=fixture();await flush();assert.equal(empty.el("favorites").dataset.loadState,"verified");
  assert.equal(empty.el("favorites").children.length,0);
});

test("initial recent once per authenticated viewer, later status and manual refresh distinct; reconnect resets",async()=>{
 const f=fixture();await flush();assert.equal(f.calls.filter(c=>c.path==="/rooms/refresh").length,1);
 for(let i=0;i<3;i++)await f.el("status-refresh").fire("click");
 assert.equal(f.calls.filter(c=>c.path==="/rooms/refresh").length,1);
 await f.el("rooms-refresh").fire("click");assert.equal(f.calls.filter(c=>c.path==="/rooms/refresh").length,2);
 await f.el("disconnect").fire("click");await f.el("connect").fire("click");await flush();
 assert.equal(f.calls.filter(c=>c.path==="/rooms/refresh").length,3);
 await f.el("status-refresh").fire("click");assert.equal(f.calls.filter(c=>c.path==="/rooms/refresh").length,3);
});
test("initial recent failure is consumed; manual refresh under unknown login is also the single initial attempt",async()=>{
 let healthy=false;
 const failed=fixture({"/rooms/refresh":()=>healthy?list():http(503,{detail:{code:"app_recent_unverified"}})});await flush();
 assert.equal(failed.calls.filter(c=>c.path==="/rooms/refresh").length,1);
 healthy=true;await failed.el("status-refresh").fire("click");
 assert.equal(failed.calls.filter(c=>c.path==="/rooms/refresh").length,1);
 await failed.el("rooms-refresh").fire("click");assert.equal(failed.calls.filter(c=>c.path==="/rooms/refresh").length,2);
 let login=false;
 const manual=fixture({"/status":()=>login?ready():{account_state:"login_required",account_state_reason:"uia_verified"}});await flush();
 await manual.el("rooms-refresh").fire("click");assert.equal(manual.calls.filter(c=>c.path==="/rooms/refresh").length,1);
 login=true;await manual.el("status-refresh").fire("click");await flush();
 assert.equal(manual.calls.filter(c=>c.path==="/rooms/refresh").length,1);
});
test("active server send or favorite search consumes automatic initial attempt without native action; later explicit refresh works",async()=>{
 for(const field of ["server_send_active","favorite_search_active"]){
  let blocked=true;
  const f=fixture({"/status":()=>({...ready(),[field]:blocked})});await flush();
  assert.equal(f.calls.filter(c=>c.path==="/rooms/refresh").length,0);
  blocked=false;await f.el("status-refresh").fire("click");
  assert.equal(f.calls.filter(c=>c.path==="/rooms/refresh").length,0);
  await f.el("rooms-refresh").fire("click");assert.equal(f.calls.filter(c=>c.path==="/rooms/refresh").length,1);
 }
});
test("delayed initial recent response after pagehide cannot repopulate stale viewer or retry",async()=>{
 let finish;
 const f=fixture({"/rooms/refresh":()=>new Promise(resolve=>finish=resolve)});await flush();
 assert.equal(f.calls.filter(c=>c.path==="/rooms/refresh").length,1);
 f.events.pagehide();finish(list());await flush();
 assert.equal(f.el("recent").children.length,0);
 assert.equal(f.calls.filter(c=>c.path==="/rooms/refresh").length,1);
});

test("initial bootstrap ready applies verified recent once without separate refresh; later status GET and manual refresh remain distinct",async()=>{
 const favorite=metadataFavorite();
 const initial={...list(),favorites:[favorite]};
 const f=fixture({"/favorites":()=>metadataList([favorite]),"/status":body=>body?{...ready(),initial_recent_state:"ready",initial_recent:initial}:ready()});
 await flush();
 assert.equal(f.el("recent").children.length,1);assert.equal(f.el("favorites").children.length,1);
 assert.equal(f.el("recent").dataset.listState,"verified");
 assert.equal(f.calls.filter(c=>c.path==="/rooms/refresh").length,0);
 assert.deepEqual(f.calls.filter(c=>c.path==="/status").map(c=>c.opts.method),["POST"]);
 await f.el("status-refresh").fire("click");assert.deepEqual(f.calls.filter(c=>c.path==="/status").map(c=>c.opts.method),["POST","GET"]);
 await f.el("rooms-refresh").fire("click");assert.equal(f.calls.filter(c=>c.path==="/rooms/refresh").length,1);
 await f.el("disconnect").fire("click");await f.el("connect").fire("click");await flush();
 assert.deepEqual(f.calls.filter(c=>c.path==="/status").map(c=>c.opts.method),["POST","GET","POST"]);
 assert.equal(f.calls.filter(c=>c.path==="/rooms/refresh").length,1);
});
test("initial status fallback only once; blocked consumed and invalid ready never fall through to automatic refresh",async()=>{
 for(const variant of ["fallback","blocked","consumed","bad_id","bad_rows","bad_scope","duplicate","payload_on_fallback","unknown"]){
  const d={...ready(),initial_recent_state:variant};
  if(["bad_id","bad_rows","bad_scope","duplicate"].includes(variant)){
   d.initial_recent_state="ready";d.initial_recent=list();
   if(variant==="bad_id")d.initial_recent.rooms[0].id="bad";
   if(variant==="bad_rows")d.initial_recent.rooms=Array(6).fill(d.initial_recent.rooms[0]);
   if(variant==="bad_scope")d.initial_recent.favorite_scope="wrong";
   if(variant==="duplicate")d.initial_recent.rooms.push(d.initial_recent.rooms[0]);
  }
  if(variant==="payload_on_fallback"){d.initial_recent_state="fallback";d.initial_recent=list();}
  const f=fixture({"/status":body=>body?d:ready()});await flush();
  assert.equal(f.calls.filter(c=>c.path==="/rooms/refresh").length,variant==="fallback"?1:0);
  assert.equal(f.el("recent").children.length,variant==="fallback"?1:0);
  await f.el("status-refresh").fire("click");assert.deepEqual(f.calls.filter(c=>c.path==="/status").map(c=>c.opts.method),["POST","GET"]);
  assert.equal(f.calls.filter(c=>c.path==="/rooms/refresh").length,variant==="fallback"?1:0);
 }
});
test("initial POST waits for verified login, ambiguous transport result is consumed, and pagehide rejects late ready receipt",async()=>{
 let logged=false;
 const f=fixture({"/status":body=>logged?{...ready(),initial_recent_state:"ready",initial_recent:list()}:{account_state:"login_required",account_state_reason:"uia_verified"}});
 await flush();assert.equal(f.el("recent").children.length,0);logged=true;await f.el("status-refresh").fire("click");await flush();
 assert.equal(f.el("recent").children.length,1);await f.el("status-refresh").fire("click");assert.deepEqual(f.calls.filter(c=>c.path==="/status").map(c=>c.opts.method),["POST","POST","GET"]);
 assert.equal(f.calls.filter(c=>c.path==="/rooms/refresh").length,0);
 let failed=true;
 const ambiguous=fixture({"/status":body=>failed?http(503,{detail:{code:"unavailable"}}):ready()});await flush();failed=false;
 await ambiguous.el("status-refresh").fire("click");assert.deepEqual(ambiguous.calls.filter(c=>c.path==="/status").map(c=>c.opts.method),["POST","GET"]);
 assert.equal(ambiguous.calls.filter(c=>c.path==="/rooms/refresh").length,0);
 let finish;
 const stale=fixture({"/status":()=>new Promise(resolve=>finish=resolve)});await flush();
 assert.equal(stale.el("rooms-refresh").disabled,true);await stale.el("rooms-refresh").fire("click");
 stale.events.pagehide();finish({...ready(),initial_recent_state:"ready",initial_recent:list()});await flush();
 assert.equal(stale.el("recent").children.length,0);assert.equal(stale.calls.filter(c=>c.path==="/rooms/refresh").length,0);
});
