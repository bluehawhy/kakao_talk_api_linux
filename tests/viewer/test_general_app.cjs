const test=require("node:test"),assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const html=fs.readFileSync(new URL("../../index.html",require("node:url").pathToFileURL(__filename)),"utf8");
const messageNormalizer=html.slice(html.indexOf("    // Shared chat message normalization:"),html.indexOf("    // End shared chat message normalization."));
const source=html.slice(html.indexOf("    // General app controller;"),html.indexOf("    // End general app controller."));
class Node{
  constructor(){this.value="";this._textContent="";this.events={};this.children=[];this.dataset={};}
  get textContent(){return this._textContent+this.children.map(c=>c.textContent).join("");}
  set textContent(v){this._textContent=String(v);this.children=[];}
  addEventListener(n,f){this.events[n]=f;}
  fire(n,event={preventDefault(){}}){return this.events[n]?.(event);}
  append(...x){this.children.push(...x);} replaceChildren(){this.children=[];}
  setAttribute(n,v){this[n]=v;}
  querySelectorAll(){return this.children.flatMap(c=>c.children).filter(x=>x.type==="button");}
}
const room="R".repeat(32),row="S".repeat(32),session="T".repeat(32),privilege="P".repeat(43),req="12345678-1234-4123-8123-123456789abc";
const expiry=()=>Math.floor(Date.now()/1000)+300;
const flowReceipt=(state,empty=false,outgoing=false)=>({state,stage:state,delivery_verified:false,composer_empty_verified:empty,outgoing_verified:outgoing});
const flowKey="kakaoPendingSendFlow-v1";
const scope="a".repeat(64),favoriteKey="kakaoGeneralFavorites-v1:"+scope;
function fixture(registered=false,reply={},stored={}){
  const nodes={},calls=[],manual=[],events={},scheduled=[],get=id=>nodes[id]??=new Node();
  const fixtureExpiry=expiry();
  const routes={
    "/device/check":()=>({registered,expires_at:fixtureExpiry,favorite_scope_id:registered?scope:undefined}),
    "/enroll":()=>({registered:true,expires_at:fixtureExpiry,favorite_scope_id:scope}),
    "/session":()=>({session_token:session,expires_at:fixtureExpiry,favorite_scope_id:scope}),
    "/privileged/session":()=>({session_token:privilege,expires_at:expiry()}),
    "/favorites":()=>({state:"favorites",favorite_scope:"shared",favorites:[]}),
    "/status":()=>({installation:{client_ready:true,label:"완료"},account_state:"logged_in"}),
    "/rooms":(body)=>body?{state:"opened",room_id:room,name:"테스트 방"}:{state:"recent",favorite_scope:"shared",list_state:"read",rooms:[{id:row,name:"테스트 방",label:"테스트 방",can_open:true,favorite:false}],favorites:[]},
    ["/room?room_id="+room]:()=>({state:"room",room_id:room,name:"테스트 방",messages:[{status:"read",direction:"incoming",text:"<test>",timestamp:"오후 1:00"}]}),
    "/action":body=>body.action==="draft"?{state:"draft_verified"}:{state:"dispatched_unconfirmed"},
    "/send-flow":()=>flowReceipt("outgoing_bubble_verified",true,true),
    ["/send-flow/"+req]:()=>flowReceipt("outgoing_bubble_verified",true,true),
    ["/send/"+req]:()=>({state:"outgoing_bubble_verified"}),...reply};
  const world={Date,URL,token:"",manualRetryButtons:[get("screen-privilege-retry"),get("developer-privilege-retry")],privilegeCleanup:Promise.resolve(),
    manualStatus:t=>manual.push(["status",t]),validPrivilegeReceipt:d=>typeof d?.session_token==="string"&&/^[A-Za-z0-9_-]{43}$/.test(d.session_token)&&d.expires_at>Math.floor(Date.now()/1000),
    setSession:(v,expiry)=>{world.token=v;manual.push(["grant",v,expiry]);},
    closePrivileged:()=>{manual.push(["close",world.token]);world.token="";return Promise.resolve();},
    queuePrivilegeLogout:v=>{manual.push(["late-logout",v]);return Promise.resolve();},
    destroyViewerFrame:()=>manual.push(["frame-destroy"]),connectViewer:()=>manual.push(["frame-connect"]),
    location:{origin:"https://app.bluewaikiki.top"},apiBase:"https://api.bluewaikiki.top/kakao_talk",
    localStorage:{getItem:k=>stored[k]||null,setItem:(k,v)=>stored[k]=v,removeItem:k=>delete stored[k]},
    document:{getElementById:get,createElement:()=>new Node()},window:{confirm:()=>true,addEventListener(n,f){events[n]=f;}},
    crypto:{randomUUID:()=>req},clearTimeout(){},setTimeout(fn,ms){scheduled.push({fn,ms});if(ms===1200)Promise.resolve().then(fn);},
    fetch:async(url,opts)=>{const rawPath=url.split("/v1/desktop-app")[1],path=rawPath==="/rooms?foreground_only=true"?"/rooms":rawPath,body=opts.body?JSON.parse(opts.body):undefined;
      calls.push({path,rawPath,body,opts});const d=path==="/rooms/refresh"?(routes[path]?.(body)??routes["/rooms"]?.()):routes[path]?.(body);
      if(Number.isInteger(d?.httpStatus))return {ok:false,status:d.httpStatus,json:async()=>d.httpBody};
      return {ok:!!d,status:d?200:404,json:async()=>d||{detail:{code:"not_found"}}};}};
  vm.createContext(world);vm.runInContext(messageNormalizer+source,world);return {el:s=>get("app-"+s),get,calls,stored,world,manual,events,scheduled};
}
const flush=()=>new Promise(r=>setImmediate(r));
async function selectFavorite(f,button=f.el("favorites").children[0].children[0],accept=true){
  const work=button.fire("click");await flush();
  const panel=f.el("favorite-choice");let prompt;
  if(panel.hidden===false){
    prompt=f.el("favorite-choice-text").textContent;
    assert.equal(f.el("favorite-choice-actions").children.length,2);
    assert.equal(f.el("rooms-refresh").disabled,true);
    assert.equal(f.el("send").disabled,true);
    f.el("favorite-choice-actions").children[accept?0:1].fire("click");
  }
  await work;return prompt;
}

test("general starts default, cookie-only device check then enroll and scoped session",async()=>{
  assert.match(html,/<main id="general-app">/);assert.match(html,/<main id="developer-app"[^>]*hidden>/);
  const f=fixture();await flush();assert.deepEqual(f.calls.map(x=>x.path),["/device/check"]);assert.equal(f.el("registration-guide").hidden,false);
  f.el("register-code").value="synthetic-code";await f.el("enroll").fire("click");await flush();
  assert.deepEqual(f.calls.map(x=>x.path),["/device/check","/enroll","/session","/favorites","/status"]);
  for(const c of f.calls){assert.equal(c.opts.credentials,"include");assert.equal(c.opts.redirect,"error");assert.equal(c.opts.headers["X-Kakao-App-Browser"],"1");assert.equal(c.opts.headers["X-Kakao-Device-Authorization"],undefined);}
  assert.equal(f.calls[3].opts.headers.Authorization,"Bearer "+session);
  assert.deepEqual(f.calls[2].body,{});assert.match(f.el("install-status").textContent,/로그인 확인/);
  assert.equal(f.el("register-code").value,"");assert.equal(f.el("registration-guide").hidden,true);assert.equal(f.stored["kakaoGeneralPending-v1"],undefined);
});
test("room selection, one explicit send, exact server receipt clears composer and no guessed date",async()=>{
  let state=flowReceipt("queued"),polls=0;
  const f=fixture(true,{"/send-flow":()=>state,["/send-flow/"+req]:()=>{
    polls++;return polls===1?flowReceipt("running"):flowReceipt("outgoing_bubble_verified",true,true);
  }});await flush();await f.el("rooms-refresh").fire("click");
  await f.el("recent").children[0].children[0].fire("click");
  assert.equal(f.el("messages").children[0].children[0].textContent,"<test>");
  assert.equal(f.el("messages").children[0].children[1].textContent,"오후 1:00");
  f.el("compose").value="test\ttext";await f.el("send").fire("click");
  assert.equal(f.calls.filter(x=>x.path==="/send-flow").length,0);
  f.el("compose").value="test";f.el("compose").fire("input");
  assert.equal(f.el("stage").hidden,true);assert.equal(f.el("send").disabled,false);
  await f.el("send").fire("click");
  assert.deepEqual(f.calls.find(x=>x.path==="/send-flow").body,{room_id:room,request_id:req,text:"test"});
  assert.equal(f.calls.filter(x=>x.path==="/action").length,0);assert.equal(polls,2);
  assert.equal(f.el("compose").value,"");assert.equal(f.stored["kakaoGeneralPending-v1"],undefined);assert.equal(f.stored[flowKey],undefined);
  assert.equal(f.calls.filter(x=>x.path.startsWith("/room?")).length,2);
});
test("general room shows literal repeated UIA parent Name separately from an unread parsed body",async()=>{
  const raw="합성 발신자, <b>합성 카드</b>\n오전 9:08";
  const f=fixture(true,{["/room?room_id="+room]:()=>({state:"room",room_id:room,name:"테스트 방",read_state:"partial",messages:[{direction:"incoming",status:"provider_conflict",text:null,raw_parent_name:raw},{direction:null,status:"provider_conflict",text:null}]})});
  await flush();await f.el("connect").fire("click");await f.el("rooms-refresh").fire("click");await f.el("recent").children[0].children[0].fire("click");
  const rows=f.el("messages").children;assert.equal(rows.length,2);
  assert.match(rows[0].children[0].textContent,/접근성 원문\(본문 분리 미확인\)/);assert.equal(rows[0].children[1].textContent,raw);
  assert.equal(rows[0].children.length,2);assert.equal(rows[1].children[0].textContent,"읽을 수 없는 메시지");
  assert.equal(f.calls.filter(c=>c.path==="/action").length,0);
});
test("account status prompts manual screen login without credential or install requests",async()=>{
  const f=fixture(true,{"/status":()=>({installation:{client_ready:true,label:"준비"},account_state:"login_required"})});
  await flush();await f.el("connect").fire("click");await f.el("status-refresh").fire("click");
  assert.match(f.el("install-status").textContent,/화면 연결에서 직접 진행/);
  assert.doesNotMatch(html,/id="app-login-(?:form|account|password|submit)"|\/kakao\/login/);
  assert.equal(f.calls.filter(c=>c.path.includes("/install")||c.path.includes("/login")).length,0);
});
test("device issuance, listing and administrative revocation are terminal-only",()=>{
  assert.match(html,/서버 터미널에서 관리자가 발급한 일회용 등록 코드/);
  assert.doesNotMatch(html,/app-device-admin|X-Kakao-Control-Authorization/);
});
const serverFavorite="F".repeat(32),localFavorite="L".repeat(32);
const legacy=items=>JSON.stringify({version:1,migrated:true,items});
const listed=(favorites=[],rooms=[{id:row,name:"테스트 방",can_open:true}],state="read")=>({state:"recent",favorite_scope:"shared",list_state:state,rooms,favorites});
test("server favorites shared across browsers with no local storage write, immediate count refresh",async()=>{
  let saved=[];
  const handler=body=>{
    if(body?.action==="favorite"){assert.equal(body.id,row);saved=[{id:serverFavorite,name:"테스트 방",kind:"unknown",can_open:true}];return {state:"favorite",favorite_id:serverFavorite};}
    if(body?.action==="unfavorite"){assert.equal(body.id,serverFavorite);saved=[];return {state:"unfavorite"};}
    if(body)throw Error("unexpected mutation");
    return listed(saved,[{id:row,name:"테스트 방",can_open:true,favorite:!!saved.length,favorite_id:saved.length?serverFavorite:undefined}]);
  };
  const first=fixture(true,{"/rooms":handler});await flush();await first.el("rooms-refresh").fire("click");
  await first.el("recent").children[0].children[1].fire("click");
  assert.equal(first.el("favorites").children.length,1);
  assert.equal(first.el("status").textContent,"최근 채팅 1개 · 즐겨찾기 1개");
  assert.equal(first.stored[favoriteKey],undefined);
  const second=fixture(true,{"/rooms":handler});await flush();await second.el("rooms-refresh").fire("click");
  assert.equal(second.el("favorites").children.length,1);
  await second.el("favorites").children[0].children[1].fire("click");
  assert.equal(second.el("status").textContent,"최근 채팅 1개 · 즐겨찾기 0개");
  await first.el("rooms-refresh").fire("click");assert.equal(first.el("favorites").children.length,0);
});
test("local migration sends scoped metadata only, clears only after full receipt, then fresh authoritative list",async()=>{
  const item={id:localFavorite,name:"테스트 방",kind:"group"},stored={[favoriteKey]:legacy([item])};let imported=false;
  const routes={"/rooms":()=>listed(imported?[{id:serverFavorite,name:item.name,kind:item.kind,can_open:false}]:[]),
    "/favorites/migrate":body=>{assert.deepEqual(body,{scope_id:scope,items:[item]});assert.ok(stored[favoriteKey]);imported=true;return {state:"migrated",imported:1,already_handled:0};}};
  const f=fixture(true,routes,stored);await flush();await f.el("rooms-refresh").fire("click");
  assert.equal(stored[favoriteKey],undefined);assert.equal(f.el("favorites").children.length,1);
  assert.equal(f.el("favorites").children[0].children[0].textContent,"테스트 방");assert.equal(f.el("favorites").children[0].children.length,2);
  assert.equal(f.calls.filter(c=>c.path==="/rooms/refresh").length,1);assert.equal(f.calls.filter(c=>c.rawPath==="/rooms?foreground_only=true").length,1);
  await f.el("rooms-refresh").fire("click");assert.equal(f.calls.filter(c=>c.path==="/favorites/migrate").length,1);
  const reload=fixture(true,routes,stored);await flush();await reload.el("rooms-refresh").fire("click");assert.equal(reload.calls.filter(c=>c.path==="/favorites/migrate").length,0);
});
test("corrupt or incomplete migration preserves original, server favorites still usable",async()=>{
  for(const raw of ["corrupt",legacy([{id:localFavorite,name:"테스트 방",kind:"group"}])]){
    const stored={[favoriteKey]:raw},f=fixture(true,{"/rooms":()=>listed([{id:serverFavorite,name:"서버 방",kind:"unknown",can_open:false}]),"/favorites/migrate":()=>({state:"migrated",imported:0,already_handled:0})},stored);await flush();await f.el("rooms-refresh").fire("click");
    assert.equal(stored[favoriteKey],raw);assert.equal(f.el("favorites").children.length,1);assert.match(f.el("rooms-status").textContent,/원본은 보존/);
    assert.equal(f.calls.filter(c=>c.path==="/favorites/migrate").length,raw==="corrupt"?0:1);
  }
});
test("scope change cannot import metadata belonging to another device",async()=>{
  const stored={[favoriteKey]:legacy([{id:localFavorite,name:"테스트 방",kind:"group"}])},otherScope="b".repeat(64);
  const f=fixture(true,{"/device/check":()=>({registered:true,expires_at:expiry(),favorite_scope_id:otherScope}),"/session":()=>({session_token:session,expires_at:expiry(),favorite_scope_id:otherScope})},stored);await flush();await f.el("rooms-refresh").fire("click");
  assert.equal(f.calls.filter(c=>c.path==="/favorites/migrate").length,0);assert.ok(stored[favoriteKey]);
});
const confirmation="C".repeat(32);
const favoriteCandidate=(id=serverFavorite,name="테스트 방",label="테스트 방, 합성 서버 검색 미리보기")=>({state:"favorite_candidate",favorite_id:id,confirmation_id:confirmation,name,label});
const favoriteOpened=(kind="group",recent=listed([{id:serverFavorite,name:"테스트 방",kind:"group",can_open:false}],[{id:row,name:"테스트 방",label:"테스트 방, 새 합성 목록",can_open:true,favorite:false}]),verification="complete")=>({state:"opened",favorite_id:serverFavorite,room_id:room,name:"테스트 방",room_kind:kind,recent,room_access:"read_only",verification});
const autoRead=()=>({state:"room",room_id:room,name:"테스트 방",room_access:"read_only",messages:[{status:"read",direction:"incoming",text:"synthetic"}]});
const existingCandidate=()=>({state:"favorite_existing_candidate",favorite_id:serverFavorite,confirmation_id:confirmation,name:"테스트 방",verification:"existing_window"});
const existingOpened=()=>({state:"favorite_reactivated",favorite_id:serverFavorite,room_id:room,name:"테스트 방",room_kind:"group",room_access:"read_only"});
test("automatic favorite search uses durable ID; known kind mismatch blocks conversation read",async()=>{
 const f=fixture(true,{"/rooms":body=>{if(body){assert.deepEqual(body,{action:"favorite_prepare_auto",id:serverFavorite});return favoriteOpened("one_to_one");}
 return listed([{id:serverFavorite,name:"테스트 방",kind:"group",can_open:false}],[{id:row,name:"다른 방",label:"다른 방, 합성 최근 미리보기",can_open:true}]);}});
 await flush();await f.el("rooms-refresh").fire("click");
 f.world.window.confirm=()=>{throw Error("unexpected browser modal");};
 assert.equal(await selectFavorite(f),undefined);
 assert.deepEqual(f.calls.filter(c=>c.body?.action).map(c=>c.body.action),["favorite_prepare_auto"]);
 assert.equal(f.calls.filter(c=>c.path.startsWith("/room?")).length,0);
 assert.equal(f.el("recent").dataset.listState,"stale");
});

test("verified visible and complete auto favorites open read-only with no inline or Chrome confirmation",async()=>{
 for(const verification of ["visible_only","complete"]){
  const f=fixture(true,{"/rooms":body=>body?favoriteOpened("group",undefined,verification):listed([{id:serverFavorite,name:"테스트 방",kind:"group",can_open:false}]),["/room?room_id="+room]:autoRead});
  await flush();await f.el("rooms-refresh").fire("click");f.world.window.confirm=()=>{throw Error("unexpected modal");};
  assert.equal(await selectFavorite(f),undefined);
  assert.equal(f.el("messages").children.length,1);
  assert.match(f.el("status").textContent,verification==="visible_only"?/화면 밖 같은 이름/:/전체 검색 결과/);
  assert.equal(f.el("compose").disabled,true);
  assert.deepEqual(f.calls.filter(c=>c.body?.action).map(c=>c.body.action),["favorite_prepare_auto"]);
  assert.equal(f.calls.filter(c=>c.path.startsWith("/room?")).length,1);
 }
});

test("ambiguous server search stops without confirmation; durable favorite remains explicitly removable",async()=>{
  let saved=true;const other="G".repeat(32);
  const f=fixture(true,{"/rooms":body=>{
    if(body?.action==="favorite_prepare_auto")return {state:"favorite_partial",stage:"search",reason:"app_favorite_search_ambiguous"};
    if(body){assert.deepEqual(body,{action:"unfavorite",id:serverFavorite});saved=false;return {state:"unfavorite"};}
    return listed(saved?[{id:serverFavorite,name:"테스트 방",kind:"unknown",can_open:false}]:[],[{id:row,name:"테스트 방",can_open:true},{id:other,name:"테스트 방",can_open:false}]);
  }});await flush();await f.el("rooms-refresh").fire("click");
  let confirmations=0;f.world.window.confirm=()=>{confirmations++;return true;};
  const li=f.el("favorites").children[0];assert.equal(li.children.length,2);await li.children[0].fire("click");
  assert.match(f.el("status").textContent,/검색 결과가 여러 개/);assert.equal(confirmations,0);
  assert.equal(f.calls.filter(c=>c.body?.action==="favorite_confirm").length,0);
  assert.equal(f.el("recent").dataset.listState,"stale");
  await f.el("favorites").children[0].children[1].fire("click");assert.equal(f.el("favorites").children.length,0);
});
test("developer disclosure starts collapsed; opening invalidates unsent room and disables normal workspace",async()=>{
  assert.match(html,/<details id="app-developer-disclosure" class="app-dev-disclosure">/);
  assert.match(html,/id="app-developer-summary"[^>]*aria-expanded="false"/);
  assert.match(html,/<details id="app-screen-disclosure" class="app-dev-disclosure">/);
  assert.match(html,/id="app-screen-summary"[^>]*aria-expanded="false"/);
  assert.ok(html.indexOf('id="app-developer-disclosure"')>html.indexOf('id="general-app"'));
  assert.match(html,/backdrop-filter:blur\(24px\)/);
  const f=fixture(true);await flush();await f.el("connect").fire("click");await f.el("rooms-refresh").fire("click");
  await f.el("recent").children[0].children[0].fire("click");
  f.el("compose").value="safe synthetic draft";f.el("compose").fire("input");
  assert.equal(f.el("send").disabled,false);
  const panel=f.el("developer-disclosure");panel.open=true;await panel.fire("toggle");
  assert.equal(f.get("general-app").inert,true);
  assert.equal(f.get("developer-app").hidden,false);
  assert.equal(f.el("developer-summary")["aria-expanded"],"true");
  await f.el("send").fire("click");
  assert.equal(f.calls.filter(c=>c.body?.action==="send").length,0);
  const screen=f.el("screen-disclosure");screen.open=true;await screen.fire("toggle");
  panel.open=false;await panel.fire("toggle");
  assert.equal(f.get("general-app").inert,true);assert.equal(f.get("developer-app").hidden,true);
  assert.equal(f.el("screen-summary")["aria-expanded"],"true");
  screen.open=false;await screen.fire("toggle");
  assert.equal(f.get("general-app").inert,false);assert.equal(f.get("developer-app").hidden,true);
  assert.equal(f.el("send").disabled,true);
  assert.equal(f.el("developer-summary")["aria-expanded"],"false");
});
test("stale installed timeout stays unknown until fresh UIA account confirmation; unknown status makes no automatic room or write calls",async()=>{
  let observation={installation:{client_ready:false,label:"설치 파일 확인 · 카카오톡 창 대기 시간 초과"},account_state:"unknown",account_state_reason:"uia_unverified",client_process_state:"running"};
  const f=fixture(true,{"/status":()=>observation});
  await flush();await f.el("connect").fire("click");
  assert.match(f.el("install-status").textContent,/카카오톡 창을 확인하지 못했어요/);
  assert.match(f.el("account-help").textContent,/아래 화면 연결에서 실제 카카오톡 창을 열고 상태 확인/);
  assert.equal(f.el("chat-layout").hidden,false);assert.equal(f.el("rooms-refresh").disabled,false);
  const before=f.calls.length;await f.el("status-refresh").fire("click");
  assert.deepEqual(f.calls.slice(before).map(c=>[c.opts.method,c.path]),[["POST","/status"]]);
  observation={installation:{client_ready:true,label:"카카오톡 창 UIA 확인",readiness_source:"fresh_uia"},account_state:"logged_in",account_state_reason:"uia_verified",client_process_state:"running"};
  await f.el("status-refresh").fire("click");
  assert.match(f.el("install-status").textContent,/카카오톡 창 UIA 확인 · 로그인 확인/);
  assert.equal(f.el("chat-layout").hidden,false);
  assert.equal(f.calls.filter(c=>c.path==="/rooms"||c.path==="/rooms/refresh").length,1);
});
test("background verified account or active chat activates main only for the first recent lookup",async()=>{
  for(const source of ["background_main","foreground_room"]){
    const f=fixture(true,{"/status":()=>({installation:{client_ready:true,label:"카카오톡 창 UIA 확인"},account_state:"logged_in",account_state_reason:"uia_verified",account_state_source:source})});
    await flush();
    assert.equal(f.el("chat-layout").hidden,false);
    assert.equal(f.calls.filter(c=>c.path==="/rooms").length,0);
    assert.match(f.el("account-help").textContent,/첫 연결에서만/);
    await f.el("status-refresh").fire("click");
    assert.equal(f.calls.filter(c=>c.path==="/rooms").length,0);
    await f.el("rooms-refresh").fire("click");
    assert.equal(f.calls.filter(c=>c.rawPath==="/rooms/refresh"&&c.opts.method==="POST").length,2);
  }
});
test("foreground main status performs only first verified initial refresh; running and unknown labels remain distinct",async()=>{
  let observation={installation:{client_ready:false,label:"설치 파일 있음 · 카카오톡 실행 중"},account_state:"unknown",account_state_reason:"uia_unverified",client_process_state:"running"};
  const f=fixture(true,{"/status":()=>observation});await flush();
  assert.match(f.el("install-status").textContent,/실행 중.*창을 확인하지 못했어요/);
  assert.doesNotMatch(f.el("install-status").textContent,/실행 안 됨/);
  assert.match(f.el("account-help").textContent,/다른 창에 가려졌거나 트레이/);
  observation={installation:{client_ready:false,label:"설치 파일 있음 · 카카오톡 실행 상태 미확인"},account_state:"unknown",account_state_reason:"uia_unverified",client_process_state:"unknown"};
  await f.el("status-refresh").fire("click");
  assert.match(f.el("install-status").textContent,/실행 상태 미확인/);
  assert.doesNotMatch(f.el("install-status").textContent,/실행 안 됨/);
  observation={installation:{client_ready:true,label:"카카오톡 창 UIA 확인"},account_state:"logged_in",account_state_reason:"uia_verified",account_state_source:"foreground_main"};
  await f.el("status-refresh").fire("click");
  assert.equal(f.calls.filter(c=>c.path==="/rooms"||c.path==="/rooms/refresh").length,1);await flush();await f.el("rooms-refresh").fire("click");assert.equal(f.calls.filter(c=>c.path==="/rooms/refresh"&&c.opts.method==="POST").length,2);
});

test("busy lifecycle, absent package and actual stopped process use distinct read-only guidance",async()=>{
  let observation={installation:{client_ready:false,label:"설치 중"},account_state:"unknown",account_state_reason:"lifecycle_busy"};
  const f=fixture(true,{"/status":()=>observation});
  await flush();await f.el("connect").fire("click");
  assert.match(f.el("install-status").textContent,/작업 진행 중/);
  assert.match(f.el("account-help").textContent,/완료된 뒤/);
  observation={installation:{client_ready:false,label:"설치 필요"},account_state:"unknown",account_state_reason:"package_not_installed"};
  await f.el("status-refresh").fire("click");
  assert.match(f.el("account-help").textContent,/개발자 도구.*설치 상태/);
  observation={installation:{client_ready:false,label:"설치됨"},account_state:"unknown",account_state_reason:"uia_unverified",client_process_state:"stopped"};
  await f.el("status-refresh").fire("click");
  assert.match(f.el("install-status").textContent,/실행되지 않았습니다/);
  assert.deepEqual(f.calls.filter(c=>c.opts.method==="POST").map(c=>c.path),["/session","/status","/status","/status"]);
});
test("loss of fresh account proof invalidates unsent local room without dispatch or retry",async()=>{
  let observation={installation:{client_ready:true,label:"카카오톡 창 UIA 확인"},account_state:"logged_in",account_state_reason:"uia_verified"};
  const f=fixture(true,{"/status":()=>observation});
  await flush();await f.el("connect").fire("click");await f.el("rooms-refresh").fire("click");
  await f.el("recent").children[0].children[0].fire("click");
  f.el("compose").value="synthetic draft";f.el("compose").fire("input");
  assert.equal(f.el("send").disabled,false);
  observation={installation:{client_ready:false,label:"확인 실패"},account_state:"logged_in",account_state_reason:"uia_unverified"}; // contradictory stale account
  await f.el("status-refresh").fire("click");
  assert.equal(f.el("send").disabled,true);assert.equal(f.el("chat-layout").hidden,false);
  assert.equal(f.el("compose").value,"synthetic draft");
  await f.el("send").fire("click");
  assert.equal(f.calls.filter(c=>c.body?.action==="send").length,0);
});

test("status uncertainty preserves a typed unsent draft; fresh login still requires explicit room reread",async()=>{
  let observation={installation:{client_ready:true,label:"카카오톡 창 UIA 확인"},account_state:"logged_in",account_state_reason:"uia_verified"};
  const f=fixture(true,{"/status":()=>observation});
  await flush();await f.el("connect").fire("click");await f.el("rooms-refresh").fire("click");
  await f.el("recent").children[0].children[0].fire("click");
  f.el("compose").value="local unsent text";f.el("compose").fire("input");
  assert.equal(f.el("send").disabled,false);
  observation={installation:{client_ready:false,label:"상태 확인"},account_state:"unknown",account_state_reason:"lifecycle_changed"};
  await f.el("status-refresh").fire("click");
  assert.match(f.el("install-status").textContent,/상태가 바뀌어 다시 확인 필요/);
  assert.equal(f.el("compose").value,"local unsent text");
  const before=f.calls.length;await f.el("send").fire("click");await f.el("room-refresh").fire("click");
  assert.equal(f.calls.length,before);
  observation={installation:{client_ready:false,label:"설치 준비"},account_state:"unknown",account_state_reason:"lifecycle_unverified"};
  await f.el("status-refresh").fire("click");assert.match(f.el("install-status").textContent,/설치\/실행 상태 확인 필요/);
  observation={installation:{client_ready:true,label:"카카오톡 창 UIA 확인"},account_state:"logged_in",account_state_reason:"uia_verified"};
  await f.el("status-refresh").fire("click");
  assert.equal(f.el("compose").value,"local unsent text");assert.equal(f.el("send").disabled,true);
  await f.el("room-refresh").fire("click");assert.equal(f.el("compose").value,"local unsent text");assert.equal(f.el("send").disabled,false);
});
test("unverified recent reason is precise; only proven nonempty asks to clear search and never retries",async()=>{
  const cases=[
    ["app_chat_list_required",/일반 채팅 목록/],
    ["app_search_edit_missing",/검색 입력칸을 찾지 못했어요/],
    ["app_search_edit_ambiguous",/하나로 특정하지 못했어요/],
    ["app_search_value_unverified",/검색어가 있는지 또는 비어 있는지 확인하지 못했습니다/],
    ["app_clear_chat_search",/검색어가 입력된 상태를 확인했어요.*검색어를 지운 뒤/],
    ["app_recent_rows_unverified",/목록의 항목을 확인하지 못했어요/],
    ["app_recent_geometry_unverified",/항목 위치를 확인하지 못했어요/],
    ["app_recent_name_unverified",/방 이름을 확인하지 못했어요/],
    ["app_room_list_changed",/확인 도중 채팅 목록이 바뀌었어요/],
    ["navigation_uia_unavailable",/화면의 상태 또는 이동 결과를 확인하지 못했어요/],
    ["private provider detail",/최근 채팅 목록을 확인하지 못했어요/]
  ];
  for(const [list_reason,expected] of cases){
    const f=fixture(true,{"/rooms":()=>({state:"recent",favorite_scope:"shared",list_state:"unverified",list_reason,rooms:[],favorites:[]})});
    await flush();await f.el("connect").fire("click");await f.el("rooms-refresh").fire("click");
    const text=f.el("rooms-status").textContent;
    assert.match(text,expected,list_reason);
    if(list_reason!=="app_clear_chat_search")assert.doesNotMatch(text,/검색어를 지운/);
    assert.doesNotMatch(text,/private provider detail/);
    assert.equal(f.el("recent").dataset.listState,"unverified");
    assert.equal(f.calls.filter(c=>c.path==="/rooms/refresh").length,1);
    assert.deepEqual(f.calls.filter(c=>c.opts.method==="POST").map(c=>c.path),["/session","/status","/rooms/refresh"]);
  }
});
test("unverified recent cannot open returned stale rows; durable favorite metadata remains without rebind",async()=>{
  const favorite="F".repeat(32);
  const f=fixture(true,{"/rooms":()=>({state:"recent",favorite_scope:"shared",list_state:"unverified",list_reason:"app_search_value_unverified",rooms:[{id:row,name:"미확인",can_open:true}],favorites:[{id:favorite,name:"즐겨찾기",can_open:true,favorite:true}]})});
  await flush();await f.el("connect").fire("click");await f.el("rooms-refresh").fire("click");
  assert.equal(f.el("recent").children.length,0);
  const li=f.el("favorites").children[0];
  assert.equal(li.children[0].textContent,"즐겨찾기");assert.equal(li.children[0].disabled,false);
  assert.equal(li.children.some(c=>c.textContent==="재연결"),false);
  await li.children[0].fire("click");assert.equal(f.calls.filter(c=>c.body?.action==="open"||c.body?.action==="rebind").length,0);
});
test("verified recent caps at five, permits fewer verified rows and clears previous unverified explanation",async()=>{
  let verified=false;
  const f=fixture(true,{"/rooms":()=>({state:"recent",favorite_scope:"shared",list_state:verified?"read":"unverified",list_reason:"app_recent_unverified",rooms:verified?Array.from({length:8},(_,i)=>({id:String(i).padStart(32,"0"),name:"채팅 "+i,can_open:true,favorite:false})):[],favorites:[]})});
  await flush();await f.el("connect").fire("click");await f.el("rooms-refresh").fire("click");assert.notEqual(f.el("rooms-status").textContent,"");
  verified=true;await f.el("rooms-refresh").fire("click");
  assert.equal(f.el("recent").children.length,5);assert.equal(f.el("recent").dataset.listState,"verified");assert.equal(f.el("rooms-status").textContent,"");
});

test("missing or unexpected list_state never exposes native room actions, even with purported rows",async()=>{
  for(const value of [undefined,null,"unknown","verified","READ"]){
    const f=fixture(true,{"/rooms":()=>({state:"recent",favorite_scope:"shared",list_state:value,rooms:[{id:row,name:"미확인",can_open:true}],favorites:[{id:"F".repeat(32),name:"보존된 즐겨찾기",can_open:true,favorite:true}]})});
    await flush();await f.el("connect").fire("click");await f.el("rooms-refresh").fire("click");
    assert.equal(f.el("recent").dataset.listState,"unverified");
    assert.equal(f.el("recent").children.length,0);
    const stale=f.el("favorites").children[0].children[0];
    assert.equal(stale.disabled,false);await stale.fire("click");
    assert.equal(f.calls.filter(c=>c.body?.action==="open").length,0);
    assert.match(f.el("rooms-status").textContent,/최근 채팅 목록을 확인하지 못했어요/);
  }
});
test("shared normalizer preserves Unicode, whitespace and blank lines, rejects invalid scalars and length",()=>{
  const world={};vm.runInNewContext(messageNormalizer,world);
  const norm=world.normalizeChatMessage;
  const message="  한글👩‍💻\r\n\r\n끝\n ";
  assert.equal(norm(message),"  한글👩‍💻\n\n끝\n ");
  assert.equal(norm("😀".repeat(512)),"😀".repeat(512));
  assert.equal(norm("😀".repeat(513)),null);
  assert.equal(norm("😀".repeat(510)+"\r\n끝"),"😀".repeat(510)+"\n끝");
  for(const invalid of ["", " \n ","가\r나","가\t나","가\x00나","가\x7f나","가\u0085나","가\u200b나","가\ud800나","가\udfff나"])assert.equal(norm(invalid),null);
});
test("general multiline textarea preserves exact LF/blank lines; only explicit Send posts",async()=>{
  assert.match(html,/<textarea id="app-compose"[^>]*>/);
  assert.doesNotMatch(html,/<textarea id="app-compose"[^>]*maxlength=/);
  const f=fixture(true);await flush();await f.el("rooms-refresh").fire("click");
  await f.el("recent").children[0].children[0].fire("click");
  f.el("compose").value="  한글👩‍💻\r\n\r\n끝\n ";
  f.el("compose").fire("input");
  assert.equal(f.el("stage").hidden,true);assert.equal(f.el("send").disabled,false);
  await f.el("compose").fire("keydown",{key:"Enter"});
  assert.equal(f.calls.filter(c=>c.path==="/send-flow").length,0);
  const exact="  한글👩‍💻\n\n끝\n ";
  await f.el("send").fire("click");
  assert.equal(f.calls.find(c=>c.path==="/send-flow").body.text,exact);
  assert.equal(f.calls.filter(c=>c.path==="/action").length,0);
  await f.el("send").fire("click");
  assert.equal(f.calls.filter(c=>c.path==="/send-flow").length,1);
});
test("native multiline flow not verified stays protected; local text remains and another send cannot run",async()=>{
  const f=fixture(true,{"/send-flow":()=>null});await flush();await f.el("rooms-refresh").fire("click");
  await f.el("recent").children[0].children[0].fire("click");
  f.el("compose").value="첫 줄\n둘째 줄";await f.el("send").fire("click");
  assert.equal(f.el("compose").value,"첫 줄\n둘째 줄");assert.equal(f.el("compose").disabled,true);
  assert.equal(f.el("send").disabled,true);await f.el("send").fire("click");
  assert.equal(f.calls.filter(c=>c.path==="/send-flow").length,1);
});
test("unregistered manual panel never requests a privilege or iframe",async()=>{
  const f=fixture(false);await flush();const screen=f.el("screen-disclosure");
  screen.open=true;await screen.fire("toggle");await flush();
  assert.equal(f.calls.filter(c=>c.path==="/privileged/session").length,0);
  assert.equal(f.manual.filter(e=>e[0]==="frame-connect").length,0);
  assert.equal(f.get("screen-privilege-retry").disabled,true);
});
test("registered-only panel silently obtains app and shared privilege, closes screen before final revoke",async()=>{
  const f=fixture(true);await flush();
  const developer=f.el("developer-disclosure"),screen=f.el("screen-disclosure");
  developer.open=true;await developer.fire("toggle");await flush();
  assert.deepEqual(f.calls.filter(c=>c.opts.method==="POST").map(c=>c.path),["/session","/status","/privileged/session"]);
  const call=f.calls.find(c=>c.path==="/privileged/session");
  assert.equal(call.opts.headers.Authorization,"Bearer "+session);
  assert.equal(call.opts.headers["X-Kakao-App-Browser"],"1");
  assert.equal(f.world.token,privilege);assert.equal(f.manual.filter(e=>e[0]==="frame-connect").length,0);
  screen.open=true;await screen.fire("toggle");await flush();
  assert.equal(f.calls.filter(c=>c.path==="/privileged/session").length,1);
  assert.ok(f.manual.some(e=>e[0]==="frame-connect"));
  screen.open=false;await screen.fire("toggle");assert.equal(f.world.token,privilege);
  assert.ok(f.manual.some(e=>e[0]==="frame-destroy"));
  developer.open=false;await developer.fire("toggle");
  assert.equal(f.world.token,"");assert.ok(f.manual.some(e=>e[0]==="close"&&e[1]===privilege));
  assert.equal(f.stored["kakaoGeneralPending-v1"],undefined);
});
test("late manual grant after closing is revoked and never attached to UI",async()=>{
  // The ordinary app session already exists; delay only the privilege response.
  let respond;const f=fixture(true,{"/privileged/session":()=>({session_token:privilege,expires_at:expiry()})});
  await flush();await f.el("connect").fire("click");
  const original=f.world.fetch;
  f.world.fetch=async(url,opts)=>{
    if(url.endsWith("/privileged/session")){return new Promise(resolve=>respond=resolve);}
    return original(url,opts);
  };
  const panel=f.el("screen-disclosure");panel.open=true;panel.fire("toggle");await flush();
  panel.open=false;panel.fire("toggle");respond({ok:true,json:async()=>({session_token:privilege,expires_at:expiry()})});await flush();
  assert.equal(f.world.token,"");assert.ok(f.manual.some(e=>e[0]==="late-logout"&&e[1]===privilege));
  assert.equal(f.manual.filter(e=>e[0]==="frame-connect").length,0);
});

test("fewer verified recent rows stay exact; recent scroll is independent of favorites",async()=>{
  const f=fixture(true,{"/rooms":()=>({state:"recent",favorite_scope:"shared",list_state:"read",rooms:[{id:row,name:"테스트",can_open:true}],favorites:[{id:"F".repeat(32),name:"즐겨찾기",kind:"unknown",can_open:false}]})});
  await flush();await f.el("rooms-refresh").fire("click");assert.equal(f.el("recent").children.length,1);assert.equal(f.el("favorites").children.length,1);
  assert.match(html,/id="app-recent-heading">최근 채팅 최대 5개/);
  assert.match(html,/id="app-recent-hint">서버 화면에서 실제 확인된 최근 채팅만 최대 5개 표시합니다/);
  assert.match(html,/<ul id="app-recent" class="app-rooms" tabindex="0" aria-labelledby="app-recent-heading" aria-describedby="app-recent-hint"><\/ul>/);
  assert.match(html,/#general-app #app-recent \{ max-height:290px;overflow-y:auto;overflow-x:hidden/);
  assert.doesNotMatch(html,/#general-app #app-favorites \{[^}]*overflow-y:auto/);
});

test("favorites title plus star only; unlinked existing candidate can be explicitly canceled",async()=>{
 const f=fixture(true,{"/rooms":body=>{
  if(body?.action==="favorite_prepare_auto")return existingCandidate();
  if(body?.action==="favorite_cancel"){assert.deepEqual(body,{action:"favorite_cancel",id:confirmation,favorite_id:serverFavorite});return {state:"favorite_cancelled",favorite_id:serverFavorite};}
  return listed([{id:serverFavorite,name:"테스트 방",kind:"unknown",can_open:false,label:"숨길 합성 미리보기"}],[{id:row,name:"테스트 방",label:"테스트 방, 합성 최근 미리보기",can_open:true}]);
 }});await flush();await f.el("rooms-refresh").fire("click");
 const li=f.el("favorites").children[0];assert.equal(li.children.length,2);assert.equal(li.children[0].textContent,"테스트 방");assert.equal(li.children[1].textContent,"★");
 assert.match(f.el("recent").children[0].children[0].textContent,/합성 최근 미리보기/);
 f.world.window.confirm=()=>{throw Error("unexpected modal");};assert.match(await selectFavorite(f,li.children[0],false),/연결은 확인되지 않았습니다/);
 assert.deepEqual(f.calls.filter(c=>c.body?.action).map(c=>c.body.action),["favorite_prepare_auto","favorite_cancel"]);
 assert.equal(f.calls.filter(c=>c.path.startsWith("/room?")).length,0);
});

test("automatic favorite validates exact identity and atomic recent receipt, rejects legacy candidates and no retries",async()=>{
 for(const variant of ["valid","legacy","legacy_visible","id","recent","partial","verification","write","evidence"]){
  const f=fixture(true,{"/rooms":body=>{
   if(body){
    assert.deepEqual(body,{action:"favorite_prepare_auto",id:serverFavorite});
    if(variant==="legacy")return favoriteCandidate();
    if(variant==="legacy_visible")return {...favoriteCandidate(),state:"favorite_visible_candidate",verification:"visible_only"};
    if(variant==="partial")return {state:"favorite_partial",stage:"refresh",reason:"app_recent_unverified"};
    const d=favoriteOpened("group",variant==="recent"?listed([{id:"X".repeat(32),name:"테스트 방",kind:"group",can_open:false}],[]):undefined);
    if(variant==="id")d.favorite_id="X".repeat(32);
    if(variant==="verification")delete d.verification;
    if(variant==="write")delete d.room_access;
    if(variant==="evidence")d.write_evidence="exact_recent_row";
    return d;
   }
   return listed([{id:serverFavorite,name:"테스트 방",kind:"group",can_open:false}],[{id:row,name:"다른 방",label:"다른 방, 이전 합성 목록",can_open:true}]);
  },["/room?room_id="+room]:autoRead});await flush();await f.el("rooms-refresh").fire("click");
  assert.equal(await selectFavorite(f),undefined);
  assert.deepEqual(f.calls.filter(c=>c.body?.action).map(c=>c.body.action),["favorite_prepare_auto"]);
  assert.equal(f.calls.filter(c=>c.path.startsWith("/room?")).length,variant==="valid"?1:0);
  assert.equal(f.el("recent").dataset.listState,variant==="valid"?"verified":"stale");
  assert.equal(f.el("compose").disabled,true);
 }
});

test("successful favorite auto search updates read-only snapshot and each explicit repeat is one request",async()=>{
 const f=fixture(true,{"/rooms":body=>body?favoriteOpened():listed([{id:serverFavorite,name:"테스트 방",kind:"group",can_open:false}]),["/room?room_id="+room]:autoRead});
 await flush();await f.el("rooms-refresh").fire("click");f.world.window.confirm=()=>{throw Error("unexpected modal");};
 for(let i=0;i<2;i++){assert.equal(await selectFavorite(f),undefined);assert.equal(f.el("recent").children[0].children[1].textContent,"☆");assert.equal(f.el("compose").disabled,true);}
 assert.deepEqual(f.calls.filter(c=>c.body?.action).map(c=>c.body.action),["favorite_prepare_auto","favorite_prepare_auto"]);
 assert.equal(f.calls.filter(c=>c.path==="/rooms/refresh").length,1);
});

test("manual recent refresh retains last successful metadata stale on account/refresh failure, never reuses tickets",async()=>{
  let observation={installation:{label:"확인",client_ready:true},account_state:"logged_in",account_state_reason:"uia_verified"};
  let verified=true;
  const f=fixture(true,{"/status":()=>observation,"/rooms":()=>listed([{id:serverFavorite,name:"테스트 방",kind:"group",can_open:true}],[{id:row,name:"테스트 방",label:"테스트 방, 합성 최근 미리보기",can_open:true,favorite:true,favorite_id:serverFavorite}],verified?"read":"unverified")});
  await flush();assert.equal(f.el("recent").children.length,1);
  await f.el("rooms-refresh").fire("click");assert.equal(f.el("recent").children.length,1);
  assert.match(f.el("recent").children[0].children[0].textContent,/합성 최근 미리보기/);
  observation={installation:{label:"미확인"},account_state:"unknown",account_state_reason:"uia_unverified"};
  await f.el("status-refresh").fire("click");
  assert.equal(f.el("chat-layout").hidden,false);assert.equal(f.el("rooms-refresh").disabled,false);
  assert.equal(f.el("recent").dataset.listState,"stale");
  assert.match(f.el("recent").children[0].children[0].textContent,/합성 최근 미리보기/);assert.equal(f.el("favorites").children[0].children[0].textContent,"테스트 방");
  for(const li of [f.el("recent").children[0],f.el("favorites").children[0]])for(const button of li.children){assert.equal(button.disabled,true);await button.fire("click");}
  observation={installation:{label:"확인",client_ready:true},account_state:"logged_in",account_state_reason:"uia_verified"};
  await f.el("status-refresh").fire("click");assert.equal(f.el("recent").children[0].children[0].disabled,true);
  assert.equal(f.el("favorites").children[0].children[0].disabled,false);
  verified=false;await f.el("rooms-refresh").fire("click");assert.equal(f.el("recent").dataset.listState,"stale");assert.equal(f.el("recent").children.length,1);assert.equal(f.el("favorites").children.length,1);
  assert.equal(f.calls.filter(c=>c.path==="/rooms/refresh").length,3);
  assert.equal(f.calls.filter(c=>["open","favorite","unfavorite","rebind"].includes(c.body?.action)).length,0);
  await f.el("disconnect").fire("click");assert.equal(f.el("recent").children.length,0);assert.equal(f.el("favorites").children.length,0);
});
test("explicit refresh from unknown account independently checks status and does not promote unverified account",async()=>{
  let observation={installation:{label:"미확인"},account_state:"unknown",account_state_reason:"uia_unverified"};
  const f=fixture(true,{"/status":()=>observation});await flush();assert.equal(f.el("rooms-refresh").disabled,false);
  await f.el("rooms-refresh").fire("click");assert.equal(f.el("recent").dataset.listState,"stale");assert.equal(f.el("recent").children[0].children[0].disabled,true);
  observation={installation:{label:"확인"},account_state:"logged_in",account_state_reason:"uia_verified"};
  await f.el("rooms-refresh").fire("click");assert.equal(f.el("recent").dataset.listState,"verified");assert.equal(f.el("recent").children[0].children[0].disabled,false);
  assert.deepEqual(f.calls.filter(c=>["/status","/rooms/refresh"].includes(c.path)).map(c=>c.path),["/status","/rooms/refresh","/status","/rooms/refresh","/status"]);
});

test("manual recent refresh never discards local draft and failure retains conversation read-only",async()=>{
  let verified=true;
  const f=fixture(true,{"/rooms":body=>body?{state:"opened",room_id:room,name:"테스트 방"}:
    listed([],[{id:row,name:"테스트 방",can_open:true,label:"테스트 방, 미리보기"}],verified?"read":"unverified")});
  await flush();await f.el("rooms-refresh").fire("click");await f.el("recent").children[0].children[0].fire("click");
  f.el("compose").value="local unsent";f.el("compose").fire("input");
  const before=f.calls.length;
  await f.el("rooms-refresh").fire("click");assert.equal(f.calls.length,before);
  assert.equal(f.el("compose").value,"local unsent");assert.equal(f.el("room-title").textContent,"테스트 방");
  f.el("compose").value="";verified=false;await f.el("rooms-refresh").fire("click");
  assert.equal(f.el("room-title").textContent,"테스트 방");
  assert.match(f.el("messages").children[0].children[0].textContent,/<test>/);
  assert.equal(f.el("compose").disabled,true);assert.equal(f.el("stage").disabled,true);
  verified=true;await f.el("rooms-refresh").fire("click");
  assert.equal(f.el("room-title").textContent,"채팅방 선택");
});

test("pending flow retains typed text on uncertain receipt; same ID manual check only, no duplicate POST",async()=>{
  let status=flowReceipt("dispatch_unknown"),polls=0;
  const f=fixture(true,{"/send-flow":()=>flowReceipt("dispatch_unknown"),["/send-flow/"+req]:()=>{polls++;return status;}});
  await flush();await f.el("rooms-refresh").fire("click");await f.el("recent").children[0].children[0].fire("click");
  f.el("compose").value="합성 입력";await f.el("send").fire("click");
  assert.equal(polls,8);assert.equal(f.el("compose").value,"합성 입력");assert.equal(f.el("compose").disabled,true);
  assert.equal(f.stored["kakaoGeneralPending-v1"],req);assert.equal(f.stored[flowKey],req);
  assert.ok(!Object.values(f.stored).includes("합성 입력"));await f.el("send").fire("click");
  status=flowReceipt("outgoing_bubble_verified",false,true);await f.el("check-send").fire("click");
  assert.equal(f.stored[flowKey],req);assert.equal(f.el("compose").value,"합성 입력");
  status=flowReceipt("outgoing_bubble_verified",true,true);await f.el("check-send").fire("click");
  assert.equal(f.stored[flowKey],undefined);assert.equal(f.el("compose").value,"");
  assert.equal(f.calls.filter(c=>c.path==="/send-flow").length,1);
});
test("blocked flow unlocks only on positive empty proof, retains typed text and never auto re-sends",async()=>{
  let proof=false;
  const f=fixture(true,{"/send-flow":()=>flowReceipt("blocked"),["/send-flow/"+req]:()=>flowReceipt("blocked",proof,false)});
  await flush();await f.el("rooms-refresh").fire("click");await f.el("recent").children[0].children[0].fire("click");
  f.el("compose").value="합성 보존 문구";await f.el("send").fire("click");
  await f.el("check-send").fire("click");assert.equal(f.stored[flowKey],req);assert.equal(f.el("send").disabled,true);
  proof=true;await f.el("check-send").fire("click");
  assert.equal(f.stored[flowKey],undefined);assert.equal(f.el("compose").value,"합성 보존 문구");assert.equal(f.el("send").disabled,false);
  assert.equal(f.calls.filter(c=>c.path==="/send-flow").length,1);assert.equal(f.calls.filter(c=>c.path.startsWith("/room?")).length,1);
});
test("flow marker reload chooses status-only GET, legacy UUID remains old receipt, mismatched markers never clear",async()=>{
  for(const [stored,path,expectedClear] of [
    [{"kakaoGeneralPending-v1":req,[flowKey]:req},"/send-flow/"+req,true],
    [{[flowKey]:req},"/send-flow/"+req,true],
    [{"kakaoGeneralPending-v1":req},"/send/"+req,true],
    [{"kakaoGeneralPending-v1":req,[flowKey]:"22345678-1234-4123-8123-123456789abc"},"/send/"+req,false]
  ]){
    const f=fixture(true,{},stored);await flush();
    assert.equal(f.calls.filter(c=>c.path.startsWith("/send")).length,0);
    await f.el("check-send").fire("click");assert.equal(f.calls.filter(c=>c.path===path).length,1);
    assert.equal(f.calls.filter(c=>c.path==="/send-flow").length,0);
    assert.equal(f.stored["kakaoGeneralPending-v1"]===undefined,expectedClear);
  }
});
test("flow receipt missing flags, 404, storage failure, and manual mode retain request without unsafe resend",async()=>{
  const f=fixture(true,{"/send-flow":()=>({state:"outgoing_bubble_verified"}),["/send-flow/"+req]:()=>null});
  await flush();await f.el("rooms-refresh").fire("click");await f.el("recent").children[0].children[0].fire("click");
  f.el("compose").value="합성 문구";await f.el("send").fire("click");
  assert.equal(f.stored[flowKey],req);await f.el("check-send").fire("click");assert.equal(f.stored[flowKey],req);
  const panel=f.el("screen-disclosure");panel.open=true;await panel.fire("toggle");
  assert.equal(f.el("compose").value,"합성 문구");assert.equal(f.get("general-app").inert,true);
  panel.open=false;await panel.fire("toggle");
  assert.equal(f.stored[flowKey],req);assert.equal(f.el("compose").value,"합성 문구");
  const broken=fixture(true);await flush();await broken.el("rooms-refresh").fire("click");await broken.el("recent").children[0].children[0].fire("click");
  broken.world.localStorage.setItem=(k,v)=>{if(k==="kakaoGeneralPending-v1")throw Error("full");broken.stored[k]=v;};
  broken.el("compose").value="합성 저장 실패";await broken.el("send").fire("click");
  assert.equal(broken.calls.filter(c=>c.path==="/send-flow").length,0);assert.equal(broken.stored[flowKey],undefined);
});

test("conflicting flow and attachment markers are status-only; orphan photo receipt stays legacy",async()=>{
  const stores=[
    {"kakaoGeneralPending-v1":req,[flowKey]:req,"kakaoPendingPhoto-v1":req},
    {"kakaoGeneralPending-v1":req,[flowKey]:req,"kakaoPendingPhoto-v1":"22345678-1234-4123-8123-123456789abc"}
  ];
  for(const stored of stores){
    const f=fixture(true,{},stored);await flush();await f.el("check-send").fire("click");
    assert.equal(f.calls.filter(c=>c.path==="/send-flow/"+req).length,1);assert.equal(stored[flowKey],req);assert.equal(f.el("send").disabled,true);
    await f.el("photo-resolve").fire("click");assert.equal(stored["kakaoGeneralPending-v1"],req);
  }
  const orphan={"kakaoPendingPhoto-v1":req},f=fixture(true,{},orphan);await flush();await f.el("check-send").fire("click");
  assert.equal(f.calls.filter(c=>c.path==="/send/"+req).length,1);assert.equal(orphan["kakaoPendingPhoto-v1"],undefined);
});

test("stale favorite click is explicit but pending flow or declined local draft prevents search",async()=>{
  const f=fixture(true,{"/rooms":body=>{
    if(body?.action==="open")return {state:"opened",room_id:room,name:"테스트 방",room_kind:"group"};
    if(body?.action==="favorite_prepare_auto")return favoriteCandidate();
    return listed([{id:serverFavorite,name:"테스트 방",kind:"group",can_open:false}],[{id:row,name:"테스트 방",can_open:true}]);
  },"/send-flow":()=>flowReceipt("blocked")});await flush();await f.el("rooms-refresh").fire("click");
  await f.el("recent").children[0].children[0].fire("click");f.el("compose").value="합성 작성 문구";f.el("compose").fire("input");
  f.world.window.confirm=()=>{throw Error("unexpected browser modal");};await selectFavorite(f,undefined,false);
  assert.equal(f.el("compose").value,"합성 작성 문구");assert.equal(f.calls.filter(c=>c.body?.action==="favorite_prepare_auto").length,0);
  await f.el("send").fire("click");
  assert.equal(f.el("favorites").children[0].children[0].disabled,true);
  await selectFavorite(f);
  assert.equal(f.calls.filter(c=>c.body?.action==="favorite_prepare_auto").length,0);
});

test("blocked owned search can be explicitly canceled only; declining preserves query and prior stale display",async()=>{
  for(const [choice,valid] of [[true,true],[false,true],[true,false]]){
    const f=fixture(true,{"/rooms":body=>{
      if(body?.action==="favorite_prepare_auto")return {state:"favorite_blocked",stage:"search",reason:"app_favorite_search_unverified",can_cancel:true,favorite_id:valid?serverFavorite:"X".repeat(32),confirmation_id:confirmation};
      if(body?.action==="favorite_cancel"){assert.deepEqual(body,{action:"favorite_cancel",id:confirmation,favorite_id:serverFavorite});return {state:"favorite_cancelled",favorite_id:serverFavorite};}
      return listed([{id:serverFavorite,name:"테스트 방",kind:"group",can_open:false}],[{id:row,name:"다른 방",label:"다른 방, 이전 합성 목록",can_open:true}]);
    }});await flush();await f.el("rooms-refresh").fire("click");f.world.window.confirm=()=>{throw Error("unexpected browser modal");};
    const prompt=await selectFavorite(f,undefined,choice);
    assert.equal(f.calls.filter(c=>c.body?.action==="favorite_confirm").length,0);
    assert.equal(f.calls.filter(c=>c.body?.action==="favorite_cancel").length,choice&&valid?1:0);
    if(valid)assert.match(prompt,/검색어만 지울까요/);else assert.equal(prompt,undefined);
    assert.equal(f.el("recent").dataset.listState,"stale");assert.match(f.el("recent").children[0].children[0].textContent,/이전 합성 목록/);
    if(valid&&!choice)assert.match(f.el("status").textContent,/120초/);
    assert.equal(f.calls.filter(c=>c.path.startsWith("/room?")).length,0);
  }
});

test("explicit read-only favorite preserves durable kind and bars text/photo writes",async()=>{
  for(const variant of ["valid","missing_marker","known_kind","unexpected_marker","changed_kind","bound","read_mismatch"]){
    const saved={id:serverFavorite,name:"테스트 방",kind:"group",can_open:false};
    const f=fixture(true,{"/rooms":body=>{
      if(body?.action==="favorite_prepare_auto"){
        const result={...favoriteOpened("unknown",listed([{...saved,kind:variant==="changed_kind"?"one_to_one":"group",can_open:variant==="bound"}])),room_access:"read_only"};
        if(variant==="missing_marker")delete result.room_access;
        if(variant==="known_kind")result.room_kind="group";
        if(variant==="unexpected_marker")result.room_access="invalid";
        return result;
      }
      return listed([saved]);
    },["/room?room_id="+room]:()=>({state:"room",room_id:room,name:"테스트 방",...(variant==="read_mismatch"?{}:{room_access:"read_only"}),messages:[{status:"read",direction:"incoming",text:"synthetic"}]})});
    await flush();await f.el("rooms-refresh").fire("click");await selectFavorite(f);
    assert.equal(f.calls.filter(c=>c.path.startsWith("/room?")).length,["valid","known_kind","read_mismatch"].includes(variant)?1:0);
    if(["valid","known_kind"].includes(variant)){
      assert.equal(f.el("room-access").hidden,false);assert.equal(f.el("messages").children.length,1);
      assert.equal(f.el("room-refresh").disabled,false);
      await f.el("room-refresh").fire("click");
      assert.equal(f.calls.filter(c=>c.path.startsWith("/room?")).length,2);
    }else assert.equal(f.el("messages").children.length,0);
    f.el("compose").value="injected";f.el("compose").fire("input");
    assert.equal(f.el("compose").disabled,true);assert.equal(f.el("send").disabled,true);assert.equal(f.el("pick-photo").disabled,true);
    assert.equal(f.el("photo-send").disabled,true);await f.el("send").fire("click");await f.el("photo-send").fire("click");
    assert.equal(f.calls.filter(c=>["/send-flow","/photo","/action"].includes(c.path)).length,0);
  }
});

test("incomplete favorite cleanup displays only exact read-only receipt, keeps stale lists and bars all writes",async()=>{
  for(const variant of ["valid","known","mismatch","bad_stage","bad_reason","recent","marker","id","name","room","read_mismatch"]){
    const saved={id:serverFavorite,name:"테스트 방",kind:"group",can_open:false};
    const f=fixture(true,{"/rooms":body=>{
      if(body?.action==="favorite_prepare_auto"){
        const result={verification:"visible_only",state:"favorite_opened_read_only",stage:"clear_search",reason:"app_favorite_clear_unverified",favorite_id:serverFavorite,name:saved.name,room_id:room,room_kind:"unknown",room_access:"read_only"};
        if(variant==="known")result.room_kind="group";
        if(variant==="mismatch")result.room_kind="self";
        if(variant==="bad_stage")result.stage="open";
        if(variant==="bad_reason")result.reason="app_favorite_room_changed";
        if(variant==="recent")result.recent=null;
        if(variant==="marker")delete result.room_access;
        if(variant==="id")result.favorite_id="X".repeat(32);
        if(variant==="name")result.name="wrong";
        if(variant==="room")result.room_id="invalid";
        return result;
      }
      return listed([saved]);
    },["/room?room_id="+room]:()=>({state:"room",room_id:room,name:saved.name,...(variant==="read_mismatch"?{}:{room_access:"read_only"}),messages:[{status:"read",direction:"incoming",text:"synthetic"}]})});
    await flush();await f.el("rooms-refresh").fire("click");await selectFavorite(f);
    const accepted=["valid","known","read_mismatch"].includes(variant);
    assert.equal(f.calls.filter(c=>c.path.startsWith("/room?")).length,accepted?1:0);
    assert.equal(f.el("recent").dataset.listState,"stale");
    assert.equal(f.el("messages").children.length,["valid","known"].includes(variant)?1:0);
    if(accepted){
      assert.match(f.el("room-access").textContent,/정리 미완료/);
      assert.equal(f.el("favorites").children[0].children[0].disabled,true);
      assert.equal(f.el("favorites").children[0].children[1].disabled,true);
      await f.el("room-refresh").fire("click");
      assert.equal(f.calls.filter(c=>c.path.startsWith("/room?")).length,2);
    }
    f.el("compose").value="injected";f.el("compose").fire("input");
    assert.equal(f.el("compose").disabled,true);assert.equal(f.el("send").disabled,true);assert.equal(f.el("pick-photo").disabled,true);
    await f.el("send").fire("click");await f.el("photo-send").fire("click");
    assert.equal(f.calls.filter(c=>["/send-flow","/photo","/action"].includes(c.path)).length,0);
  }
});

test("pinned favorites switch directly twice, preserving stale recent and selectable favorite rows",async()=>{
  const other="G".repeat(32),secondRoom="Q".repeat(32);
  const favs=[{id:serverFavorite,name:"테스트 방",kind:"group",can_open:false},{id:other,name:"다른 방",kind:"self",can_open:false}];
  const f=fixture(true,{"/rooms":body=>{
    if(!body)return listed(favs);
    assert.equal(body.action,"favorite_prepare_auto");
    const saved=favs.find(x=>x.id===body.id);
    return {state:"favorite_reactivated",favorite_id:saved.id,name:saved.name,room_id:saved.id===other?secondRoom:room,room_kind:saved.kind,room_access:"read_only"};
  },...Object.fromEntries(favs.map((saved,i)=>["/room?room_id="+(i?secondRoom:room),()=>({state:"room",room_id:i?secondRoom:room,name:saved.name,room_access:"read_only",messages:[{status:"read",direction:"incoming",text:saved.name}]})]))});
  await flush();await f.el("rooms-refresh").fire("click");
  f.world.window.confirm=()=>{throw Error("unexpected confirmation");};
  for(const i of [0,1,0]){
    assert.equal(f.el("favorites").children[i].children[0].disabled,false);
    assert.equal(await selectFavorite(f,f.el("favorites").children[i].children[0]),undefined);
    assert.equal(f.el("room-title").textContent,favs[i].name);
    assert.equal(f.el("messages").children.length,1);
    assert.equal(f.el("recent").dataset.listState,"stale");
    assert.equal(f.el("recent").children[0].children[0].disabled,true);
    assert.equal(f.el("compose").disabled,true);
    assert.equal(f.el("send").disabled,true);
  }
  assert.deepEqual(f.calls.filter(c=>c.body?.action).map(c=>c.body.action),["favorite_prepare_auto","favorite_prepare_auto","favorite_prepare_auto"]);
  assert.equal(f.calls.filter(c=>c.path.startsWith("/room?")).length,3);
});
test("existing exact title requires explicit distinct consent, can cancel and may only open read-only",async()=>{
  for(const variant of ["accept","cancel","wrong_verification","candidate_label","candidate_id","candidate_room","writable","mismatch","extra_recent","wrong_marker","wrong_name","read_mismatch"]){
    const saved={id:serverFavorite,name:"테스트 방",kind:"group",can_open:false};
    const f=fixture(true,{"/rooms":body=>{
      if(!body)return listed([saved]);
      if(body.action==="favorite_prepare_auto"){
        const d={state:"favorite_existing_candidate",verification:"existing_window",favorite_id:saved.id,name:saved.name,confirmation_id:confirmation};
        if(variant==="wrong_verification")d.verification="complete";
        if(variant==="candidate_label")d.label="unexpected raw";
        if(variant==="candidate_id")d.favorite_id="X".repeat(32);
        if(variant==="candidate_room")d.room_id=room;
        return d;
      }
      assert.deepEqual(body,{action:variant==="cancel"?"favorite_cancel":"favorite_confirm_existing",id:confirmation,favorite_id:saved.id});
      if(variant==="cancel")return {state:"favorite_cancelled",favorite_id:saved.id};
      const d={state:"favorite_reactivated",favorite_id:saved.id,name:saved.name,room_id:room,room_kind:"group",room_access:"read_only"};
      if(variant==="writable")delete d.room_access;
      if(variant==="mismatch")d.room_kind="self";
      if(variant==="extra_recent")d.recent=null;
      if(variant==="wrong_marker")d.room_access="invalid";
      if(variant==="wrong_name")d.name="wrong";
      return d;
    },["/room?room_id="+room]:()=>({state:"room",name:saved.name,room_id:room,...(variant==="read_mismatch"?{}:{room_access:"read_only"}),messages:[{status:"read",direction:"incoming",text:"synthetic"}]})});
    await flush();await f.el("rooms-refresh").fire("click");let prompts=0;
    f.world.window.confirm=()=>{throw Error("unexpected browser modal");};
    const msg=await selectFavorite(f,undefined,variant!=="cancel");
    if(msg){prompts++;assert.match(msg,/연결은 확인되지 않았습니다/);assert.match(msg,/읽기 전용/);}
    const invalidCandidate=["wrong_verification","candidate_label","candidate_id","candidate_room"].includes(variant);
    assert.equal(prompts,invalidCandidate?0:1);
    assert.equal(f.calls.filter(c=>c.body?.action).length,invalidCandidate?1:2);
    assert.equal(f.calls.filter(c=>c.path.startsWith("/room?")).length,["accept","read_mismatch"].includes(variant)?1:0);
    assert.equal(f.el("messages").children.length,variant==="accept"?1:0);
    f.el("compose").value="injected";await f.el("compose").fire("input");
    assert.equal(f.el("compose").disabled,true);assert.equal(f.el("send").disabled,true);
    await f.el("send").fire("click");await f.el("photo-send").fire("click");
    assert.equal(f.calls.filter(c=>["/send-flow","/photo","/action"].includes(c.path)).length,0);
  }
});
test("direct reactivation requires known exact saved kind for writable capability and no extra receipt fields",async()=>{
  for(const variant of ["valid","unknown_saved","unknown_actual","mismatch","confirmation","recent","invalid_room","wrong_id","wrong_name","bad_marker"]){
    const saved={id:serverFavorite,name:"테스트 방",kind:variant==="unknown_saved"?"unknown":"group",can_open:false};
    const f=fixture(true,{"/rooms":body=>{
      if(!body)return listed([saved]);
      assert.equal(body.action,"favorite_prepare_auto");
      const d={state:"favorite_reactivated",favorite_id:saved.id,name:saved.name,room_id:room,room_kind:"group"};
      if(variant==="unknown_actual")d.room_kind="unknown";
      if(variant==="mismatch")d.room_kind="self";
      if(variant==="confirmation")d.confirmation_id=confirmation;
      if(variant==="recent")d.recent=null;
      if(variant==="invalid_room")d.room_id="invalid";
      if(variant==="wrong_id")d.favorite_id="X".repeat(32);
      if(variant==="wrong_name")d.name="wrong";
      if(variant==="bad_marker")d.room_access="bad";
      return d;
    }});
    await flush();await f.el("rooms-refresh").fire("click");
    f.world.window.confirm=()=>{throw Error("unexpected confirmation");};
    await selectFavorite(f);
    assert.equal(f.calls.filter(c=>c.path.startsWith("/room?")).length,variant==="valid"?1:0);
    assert.equal(f.el("compose").disabled,variant!=="valid");
  }
});
test("inline favorite confirmation expires, ignores stale or duplicate button clicks and never prompts Chrome",async()=>{
  for(const invalidation of ["expiry","session_expiry","pagehide","duplicate"]){
    const f=fixture(true,{"/rooms":body=>{
      if(body?.action==="favorite_prepare_auto")return existingCandidate();
      if(body?.action==="favorite_confirm_existing")return existingOpened();
      if(body?.action==="favorite_cancel")return {state:"favorite_cancelled",favorite_id:serverFavorite};
      return listed([{id:serverFavorite,name:"테스트 방",kind:"group",can_open:false}]);
    }});
    await flush();await f.el("rooms-refresh").fire("click");
    f.world.window.confirm=()=>{throw Error("unexpected browser modal");};
    const work=f.el("favorites").children[0].children[0].fire("click");await flush();
    assert.equal(f.el("favorite-choice").hidden,false);
    assert.match(f.el("favorite-choice-text").textContent,/연결은 확인되지 않았습니다/);
    assert.equal(f.el("favorite-choice-text").children.length,0);
    assert.equal(f.el("favorites").children[0].children[0].disabled,true);
    await f.el("favorites").children[0].children[0].fire("click");
    await f.el("rooms-refresh").fire("click");
    assert.deepEqual(f.calls.filter(c=>c.body?.action).map(c=>c.body.action),["favorite_prepare_auto"]);
    const [oldYes,oldNo]=f.el("favorite-choice-actions").children;
    if(invalidation==="expiry")f.scheduled.findLast(t=>t.ms<=90000&&t.ms>10000).fn();
    else if(invalidation==="session_expiry")f.scheduled.find(t=>t.ms>90000).fn();
    else if(invalidation==="pagehide")f.events.pagehide();
    else {oldYes.fire("click");oldYes.fire("click");oldNo.fire("click");}
    await work;
    assert.equal(f.el("favorite-choice").hidden,true);
    assert.equal(f.el("favorite-choice-actions").children.length,0);
    oldYes.fire("click");await flush();
    if(invalidation==="session_expiry")assert.equal(f.el("chat-layout").hidden,true);
    assert.deepEqual(f.calls.filter(c=>c.body?.action).map(c=>c.body.action),invalidation==="duplicate"?["favorite_prepare_auto","favorite_confirm_existing"]:invalidation==="expiry"?["favorite_prepare_auto","favorite_cancel"]:["favorite_prepare_auto"]);
    if(invalidation==="expiry"){
      const next=f.el("favorites").children[0].children[0].fire("click");await flush();
      oldYes.fire("click");assert.equal(f.el("favorite-choice").hidden,false);
      f.el("favorite-choice-actions").children[1].fire("click");await next;
      assert.equal(f.calls.filter(c=>c.body?.action==="favorite_confirm").length,0);
    }
  }
});

test("confirmed existing favorite partial UIA read displays literal raw parent, photo and unresolved placeholder without sending",async()=>{
  const saved={id:serverFavorite,name:"테스트 방",kind:"group",can_open:false};
  const raw="합성 발신자, <b>합성 접근성 원문</b>\n오전 9:18";
  let opens=0;
  const reactivated=()=>({state:"favorite_reactivated",favorite_id:saved.id,name:saved.name,room_id:room,room_kind:"unknown",room_access:"read_only"});
  const f=fixture(true,{"/rooms":body=>{
    if(!body)return listed([saved]);
    if(body.action==="favorite_prepare_auto"){
      opens++;
      return opens===1?{state:"favorite_existing_candidate",verification:"existing_window",favorite_id:saved.id,name:saved.name,confirmation_id:confirmation}:reactivated();
    }
    assert.deepEqual(body,{action:"favorite_confirm_existing",id:confirmation,favorite_id:saved.id});
    return reactivated();
  },["/room?room_id="+room]:()=>({state:"room",room_id:room,name:saved.name,room_access:"read_only",read_state:"partial",messages:[
    {direction:"incoming",status:"provider_conflict",text:null,raw_parent_name:raw,date:"not-a-verified-date",timestamp:"not-a-verified-time"},
    {direction:"outgoing",status:"photo",text:null,date:null,timestamp:null},
    {direction:null,status:"provider_conflict",text:null,date:null,timestamp:null}
  ]})});
  await flush();await f.el("rooms-refresh").fire("click");
  f.world.window.confirm=()=>{throw Error("unexpected Chrome prompt");};
  assert.match(await selectFavorite(f),/읽기 전용/);
  for(const turn of [1,2]){
    if(turn===2)assert.equal(await selectFavorite(f),undefined);
    const bubbles=f.el("messages").children;
    assert.equal(bubbles.length,3);
    assert.equal(bubbles[0].children[0].textContent,"접근성 원문(본문 분리 미확인)");
    assert.equal(bubbles[0].children[1].textContent,raw);
    assert.equal(bubbles[0].children[1].children.length,0);
    assert.equal(bubbles[0].children.length,2);
    assert.equal(bubbles[1].children[0].textContent,"사진 · 미리보기 없음");
    assert.equal(bubbles[1].children.length,1);
    assert.equal(bubbles[2].children[0].textContent,"읽을 수 없는 메시지");
    assert.equal(bubbles[2].children.length,1);
    assert.match(f.el("room-access").textContent,/읽기 전용/);
    assert.equal(f.el("compose").disabled,true);
    assert.equal(f.el("pick-photo").disabled,true);
    assert.equal(f.el("send").disabled,true);
    assert.equal(f.el("photo-send").disabled,true);
  }
  f.el("compose").value="injected";await f.el("compose").fire("input");
  await f.el("send").fire("click");await f.el("photo-send").fire("click");
  assert.deepEqual(f.calls.filter(c=>c.body?.action).map(c=>c.body.action),["favorite_prepare_auto","favorite_confirm_existing","favorite_prepare_auto"]);
  assert.equal(f.calls.filter(c=>c.path.startsWith("/room?")).length,2);
  assert.equal(f.calls.filter(c=>["/send-flow","/action","/photo"].includes(c.path)).length,0);
});

test("favorite fast reuse leaves only exact recent row opens available for server revalidation, and rejection makes list stale",async()=>{
  const saved={id:serverFavorite,name:"테스트 방",kind:"group",can_open:false},other="G".repeat(32),otherRoom="Q".repeat(32);let ordinary=0;
  const f=fixture(true,{"/rooms":body=>{
    if(!body)return listed([saved],[{id:row,name:saved.name,label:saved.name+", preview",can_open:true,favorite:true,favorite_id:saved.id},{id:other,name:"다른 방",label:"다른 방, preview",can_open:true,favorite:false}]);
    if(body.action==="favorite_prepare_auto")return {state:"favorite_reactivated",favorite_id:saved.id,name:saved.name,room_id:room,room_kind:"unknown",bound_kind:"group",write_evidence:"exact_recent_row",recent_revalidate:true};
    assert.deepEqual(body,{action:"open",id:other});
    ordinary++;
    if(ordinary===1)return {state:"opened",room_id:otherRoom,name:"다른 방",room_kind:"group",recent_revalidate:true};
    throw Error("app_room_list_changed");
  },["/room?room_id="+otherRoom]:()=>({state:"room",room_id:otherRoom,name:"다른 방",messages:[]})});
  await flush();await f.el("rooms-refresh").fire("click");
  f.world.window.confirm=()=>{throw Error("unexpected browser modal");};
  assert.equal(await selectFavorite(f),undefined);
  assert.equal(f.el("recent").dataset.listState,"revalidate");
  assert.equal(f.el("compose").disabled,false);
  const second=()=>f.el("recent").children[1].children;
  assert.equal(second()[0].disabled,false);assert.equal(second()[1].disabled,true);
  await second()[1].fire("click");
  await second()[0].fire("click");
  assert.equal(f.el("room-title").textContent,"다른 방");assert.equal(f.el("recent").dataset.listState,"revalidate");
  await second()[0].fire("click");
  assert.equal(f.el("recent").dataset.listState,"stale");assert.equal(second()[0].disabled,true);
  assert.deepEqual(f.calls.filter(c=>c.body?.action).map(c=>c.body.action),["favorite_prepare_auto","open","open"]);
  assert.equal(f.calls.filter(c=>c.path==="/rooms/refresh").length,1);
});
test("direct recent click has no same-name favorite prompt; separate linkage requires exact-row confirmation",async()=>{
  for(const choice of ["link","link_known","ordinary","cancel","expiry","known_missing","wrong_id","wrong_kind","missing_evidence","readonly","wrong_marker"]){
    const saved={id:serverFavorite,name:"테스트 방",kind:choice==="link"?"unknown":"group",can_open:false};
    const f=fixture(true,{"/rooms":body=>{
      if(!body)return listed([saved],[{id:row,name:saved.name,label:saved.name+", literal <b> row",can_open:true,favorite:false}]);
      if(choice==="ordinary"){assert.deepEqual(body,{action:"open",id:row});return {state:"opened",name:saved.name,room_id:room,room_kind:"group"};}
      assert.deepEqual(body,{action:"favorite_open_recent",id:row,favorite_id:saved.id});
      const result={state:"opened",name:saved.name,room_id:room,room_kind:choice==="link"||choice==="known_missing"?"unknown":"group",favorite_id:saved.id,bound_kind:saved.kind,write_evidence:"exact_recent_row"};
      if(choice==="wrong_id")result.favorite_id="X".repeat(32);
      if(choice==="wrong_kind")result.bound_kind="self";
      if(choice==="missing_evidence")delete result.write_evidence;
      if(choice==="readonly")result.room_access="read_only";
      if(choice==="wrong_marker")result.recent_revalidate=false;
      return result;
    }});
    await flush();await f.el("rooms-refresh").fire("click");
    f.world.window.confirm=()=>{throw Error("unexpected browser modal");};
    const buttons=f.el("recent").children[0].children;
    assert.equal(buttons[2].title,"즐겨찾기 연결");
    assert.equal(buttons[2].disabled,false);
    if(choice==="ordinary"){
      await buttons[0].fire("click");
      assert.notEqual(f.el("favorite-choice").hidden,false);
      assert.deepEqual(f.calls.filter(c=>c.body?.action).map(c=>c.body),[{action:"open",id:row}]);
    }else{
      const work=buttons[2].fire("click");await flush();
      assert.equal(f.el("favorite-choice").hidden,false);
      assert.match(f.el("favorite-choice-text").textContent,/이름만으로 같은 방인지 판단할 수 없어요/);
      assert.match(f.el("favorite-choice-text").textContent,/literal <b> row/);
      const choiceButtons=f.el("favorite-choice-actions").children;
      assert.deepEqual(choiceButtons.map(b=>b.textContent),["연결해 열기","취소"]);
      assert.equal(f.calls.filter(c=>c.body?.action).length,0);
      if(choice==="expiry")f.scheduled.findLast(t=>t.ms>30000&&t.ms<=90000).fn();
      else choiceButtons[choice==="cancel"?1:0].fire("click");
      await work;
    }
    const valid=["link","link_known","ordinary"].includes(choice);
    assert.equal(f.calls.filter(c=>c.path.startsWith("/room?")).length,valid?1:0);
    assert.equal(f.el("compose").disabled,!valid);
    assert.equal(f.el("recent").children[0].children[1].textContent,["link","link_known"].includes(choice)?"★":"☆");
    if(!valid&&!["cancel","expiry"].includes(choice))assert.equal(f.el("recent").dataset.listState,"stale");
    if(["cancel","expiry"].includes(choice)){
      assert.equal(f.calls.filter(c=>c.body?.action).length,0);
      assert.equal(f.el("favorite-choice").hidden,true);
      assert.match(f.el("queue").textContent,/연결 확인을 종료.*방은 열지 않았습니다/);
      assert.doesNotMatch(f.el("queue").textContent,/처리 시간/);
    }
    assert.equal(f.calls.filter(c=>["/send-flow","/photo","/action"].includes(c.path)).length,0);
  }
});
test("direct strong favorite write evidence is exact and never upgrades a read-only or uncertain existing confirmation",async()=>{
  for(const variant of ["valid","bound_unknown","bad_bound","wrong_actual","bad_evidence","readonly","existing_confirm","missing_bound"]){
    const saved={id:serverFavorite,name:"테스트 방",kind:variant==="bound_unknown"?"unknown":"group",can_open:false};
    const f=fixture(true,{"/rooms":body=>{
      if(!body)return listed([saved]);
      if(body.action==="favorite_prepare_auto"&&variant==="existing_confirm")return {state:"favorite_existing_candidate",favorite_id:saved.id,name:saved.name,confirmation_id:confirmation,verification:"existing_window"};
      const result={state:"favorite_reactivated",name:saved.name,room_id:room,room_kind:"unknown",favorite_id:saved.id,bound_kind:"group",write_evidence:"exact_recent_row"};
      if(variant==="bound_unknown")result.bound_kind="unknown";
      if(variant==="bad_bound")result.bound_kind="self";
      if(variant==="wrong_actual")result.room_kind="self";
      if(variant==="bad_evidence")result.write_evidence="title_only";
      if(variant==="readonly")result.room_access="read_only";
      if(variant==="missing_bound")delete result.bound_kind;
      return result;
    }});
    await flush();await f.el("rooms-refresh").fire("click");
    f.world.window.confirm=()=>{throw Error("unexpected browser modal");};
    await selectFavorite(f);
    const valid=["valid","bound_unknown"].includes(variant);
    assert.equal(f.calls.filter(c=>c.path.startsWith("/room?")).length,valid?1:0);
    assert.equal(f.el("compose").disabled,!valid);
    assert.equal(f.calls.filter(c=>["/send-flow","/photo","/action"].includes(c.path)).length,0);
  }
});

test("bound recent row can recover writable unknown kind only by exact evidence after direct reuse",async()=>{
  for(const variant of ["unknown_strong","known_strong","known_missing","no_evidence","no_marker"]){
    const saved={id:serverFavorite,name:"테스트 방",kind:variant==="unknown_strong"?"unknown":"group",can_open:false};
    const strong=["unknown_strong","known_strong"].includes(variant);
    const f=fixture(true,{"/rooms":body=>{
      if(!body)return listed([saved],[{id:row,name:saved.name,label:saved.name+", preview",can_open:true,favorite:true,favorite_id:saved.id}]);
      if(body.action==="favorite_prepare_auto")return {state:"favorite_reactivated",favorite_id:saved.id,name:saved.name,room_id:room,room_kind:saved.kind,...(saved.kind==="unknown"?{bound_kind:"unknown",write_evidence:"exact_recent_row"}:{}),recent_revalidate:true};
      assert.deepEqual(body,{action:"open",id:row});
      return {state:"opened",name:saved.name,room_id:room,room_kind:["known_strong","no_marker"].includes(variant)?"group":"unknown",...(variant!=="no_marker"?{recent_revalidate:true}:{}),...(variant!=="no_evidence"?{favorite_id:saved.id,bound_kind:saved.kind,write_evidence:"exact_recent_row"}:{})};
    }});
    await flush();await f.el("rooms-refresh").fire("click");f.world.window.confirm=()=>{throw Error("unexpected modal");};
    await selectFavorite(f);await f.el("recent").children[0].children[0].fire("click");
    assert.equal(f.el("recent").dataset.listState,strong?"revalidate":"stale");
    assert.equal(f.el("compose").disabled,!strong);
    assert.equal(f.calls.filter(c=>c.path.startsWith("/room?")).length,strong?2:1);
    assert.equal(f.calls.filter(c=>c.path==="/rooms/refresh").length,1);
  }
});

test("bare title and member-count-only preview never expose the separate favorite link; open chat strips its count",async()=>{
  const saved={id:serverFavorite,name:"테스트 방",kind:"unknown",can_open:false};
  for(const [label,wantChoice] of [[saved.name,false],[saved.name+", 3명",false],["오픈채팅, "+saved.name+", 3명",false],["오픈채팅, "+saved.name+", 3명, 4명",false],["오픈채팅, "+saved.name+", 3명, 실제 미리보기",true]]){
    const f=fixture(true,{"/rooms":body=>{
      if(!body)return listed([saved],[{id:row,name:saved.name,label,can_open:true,favorite:false}]);
      assert.deepEqual(body,{action:"open",id:row});
      return {state:"opened",name:saved.name,room_id:room,room_kind:"unknown"};
    }});
    await flush();await f.el("rooms-refresh").fire("click");
    const buttons=f.el("recent").children[0].children;
    assert.equal(buttons.some(b=>b.title==="즐겨찾기 연결"),wantChoice);
    await buttons[0].fire("click");
    assert.notEqual(f.el("favorite-choice").hidden,false);
    assert.equal(f.calls.filter(c=>c.body?.action==="favorite_open_recent").length,0);
  }
});

test("retained recent display disables bare, count-only and duplicate rows without discarding valid composite tickets",async()=>{
  const saved={id:serverFavorite,name:"테스트 방",kind:"group",can_open:false},valid="Q".repeat(32);
  const recentRows=[
    {id:valid,name:"정상 방",label:"정상 방, 실제 미리보기",can_open:true},
    {id:"B".repeat(32),name:"제목만",label:"제목만",can_open:true},
    {id:"C".repeat(32),name:"인원만",label:"오픈채팅, 인원만, 3명",can_open:true},
    {id:"D".repeat(32),name:"중복",label:"중복, 미리보기1",can_open:true},
    {id:"E".repeat(32),name:"중복",label:"중복, 미리보기2",can_open:true}
  ];
  const f=fixture(true,{"/rooms":body=>{
    if(!body)return listed([saved],recentRows);
    if(body.action==="favorite_prepare_auto")return {state:"favorite_reactivated",favorite_id:saved.id,name:saved.name,room_id:room,room_kind:"group",recent_revalidate:true};
    assert.deepEqual(body,{action:"open",id:valid});
    return {state:"opened",name:"정상 방",room_id:valid,room_kind:"group",recent_revalidate:true};
  },["/room?room_id="+valid]:()=>({state:"room",name:"정상 방",room_id:valid,messages:[]})});
  await flush();await f.el("rooms-refresh").fire("click");
  assert.equal(f.el("recent").children[1].children[0].disabled,false); // ordinary verified list unchanged
  await selectFavorite(f);
  assert.equal(f.el("recent").dataset.listState,"revalidate");
  assert.equal(f.el("recent").children.length,5);
  for(const [i,li] of f.el("recent").children.entries()){
    assert.equal(li.children[0].disabled,i!==0);
    assert.equal(li.children[1].disabled,true);
    if(i!==0)await li.children[0].fire("click");
  }
  assert.deepEqual(f.calls.filter(c=>c.body?.action).map(c=>c.body.action),["favorite_prepare_auto"]);
  assert.equal(f.el("recent").dataset.listState,"revalidate");
  await f.el("recent").children[0].children[0].fire("click");
  assert.equal(f.el("room-title").textContent,"정상 방");
  assert.equal(f.el("recent").dataset.listState,"revalidate");
  assert.equal(f.calls.filter(c=>c.path==="/rooms/refresh").length,1);
});

test("delayed automatic favorite result is ignored after session expiry or pagehide, without retry or room read",async()=>{
 for(const cause of ["session_expiry","pagehide"]){
  let finish;
  const f=fixture(true,{"/rooms":body=>body?new Promise(resolve=>finish=resolve):listed([{id:serverFavorite,name:"테스트 방",kind:"group",can_open:false}]),["/room?room_id="+room]:autoRead});
  await flush();await f.el("rooms-refresh").fire("click");f.world.window.confirm=()=>{throw Error("unexpected modal");};
  const work=f.el("favorites").children[0].children[0].fire("click");await flush();
  assert.equal(f.el("favorite-choice").hidden===false,false);
  assert.equal(f.el("favorites").children[0].children[0].disabled,true);
  await f.el("favorites").children[0].children[0].fire("click");
  if(cause==="pagehide")f.events.pagehide();else f.scheduled.find(t=>t.ms>90000).fn();
  finish(favoriteOpened("group",undefined,"visible_only"));await work;
  assert.deepEqual(f.calls.filter(c=>c.body?.action).map(c=>c.body.action),["favorite_prepare_auto"]);
  assert.equal(f.calls.filter(c=>c.path.startsWith("/room?")).length,0);
  assert.equal(f.el("messages").children.length,0);
 }
});

test("optional favorite writing link uses intermediate read-only token and separate exact writable cleanup receipt",async()=>{
 for(const variant of ["valid","unknown_saved","known_missing","mismatch","wrong_evidence","wrong_bound","readonly","cancel","partial","wrong_candidate","count_only","bad_verification","missing_echo","wrong_echo","bad_interim","same_token","bad_final_read"]){
  const saved={id:serverFavorite,name:"테스트 방",kind:variant==="unknown_saved"?"unknown":"group",can_open:false},interim="I".repeat(32),writeRoom="W".repeat(32);
  const autoRecent=listed([saved],[{id:row,name:saved.name,label:saved.name+", preview",can_open:true,favorite:false}]);
  const f=fixture(true,{"/rooms":body=>{
   if(!body)return autoRecent;
   if(body.action==="favorite_prepare_auto")return favoriteOpened("group",autoRecent,"visible_only");
   if(body.action==="favorite_bind_search"){
    const c={state:"favorite_write_candidate",favorite_id:saved.id,name:saved.name,verification:"visible_only",label:saved.name+", literal <b> preview",confirmation_id:confirmation};
    if(variant==="wrong_candidate")c.favorite_id="X".repeat(32);
    if(variant==="count_only")c.label=saved.name+", 3명";
    if(variant==="bad_verification")c.verification="invalid";
    return c;
   }
   if(body.action==="favorite_cancel")return {state:"favorite_cancelled",favorite_id:saved.id};
   if(body.action==="favorite_select_write"){
    assert.deepEqual(body,{action:"favorite_select_write",id:confirmation,favorite_id:saved.id});
    const d={state:"favorite_reactivated",favorite_id:saved.id,name:saved.name,room_id:interim,room_kind:"group",room_access:"read_only",cleanup_write:true,verification:"visible_only"};
    if(variant==="bad_interim")delete d.room_access;
    if(variant==="known_missing")d.room_kind="unknown";
    return d;
   }
   assert.deepEqual(body,{action:"favorite_cleanup_write",id:interim,favorite_id:saved.id});
   assert.equal(f.el("compose").disabled,true);assert.match(f.el("messages").textContent,/interim/);
   if(variant==="partial")return {state:"favorite_partial",stage:"clear_search",reason:"app_favorite_clear_unverified"};
   const d={state:"favorite_reactivated",favorite_id:saved.id,name:saved.name,room_id:writeRoom,room_kind:"group",bound_kind:"group",write_evidence:"exact_search_row",verification:"visible_only"};
   if(variant==="mismatch")d.room_kind=d.bound_kind="self";
   if(variant==="wrong_evidence")d.write_evidence="exact_recent_row";
   if(variant==="wrong_bound")d.bound_kind="self";
   if(variant==="readonly")d.room_access="read_only";
   if(variant==="missing_echo")delete d.verification;
   if(variant==="wrong_echo")d.verification="complete";
   if(variant==="same_token")d.room_id=interim;
   return d;
  },["/room?room_id="+room]:autoRead,["/room?room_id="+interim]:()=>({state:"room",room_id:interim,name:saved.name,room_access:"read_only",messages:[{status:"read",direction:"incoming",text:"interim"}]}),
   ["/room?room_id="+writeRoom]:()=>({state:"room",room_id:writeRoom,name:saved.name,...(variant==="bad_final_read"?{room_access:"read_only"}:{}),messages:[{status:"read",direction:"incoming",text:"linked synthetic"}]})});
  await flush();await f.el("rooms-refresh").fire("click");f.world.window.confirm=()=>{throw Error("unexpected Chrome modal");};
  assert.equal(await selectFavorite(f),undefined);assert.equal(f.el("favorite-bind-write").hidden,false);assert.equal(f.el("compose").disabled,true);
  const work=f.el("favorite-bind-write").fire("click");await flush();
  const invalidCandidate=["wrong_candidate","count_only","bad_verification"].includes(variant);
  const interimAllowed=!invalidCandidate&&!["cancel","bad_interim","known_missing"].includes(variant);
  assert.equal(f.el("favorite-choice").hidden===false,!invalidCandidate);
  if(!invalidCandidate){assert.match(f.el("favorite-choice-text").textContent,/literal <b> preview/);f.el("favorite-choice-actions").children[variant==="cancel"?1:0].fire("click");}
  await work;
  const valid=["valid","unknown_saved"].includes(variant);
  assert.equal(f.el("compose").disabled,!valid);assert.equal(f.el("favorite-bind-write").hidden,true);
  assert.equal(f.calls.filter(c=>c.path==="/room?room_id="+interim).length,interimAllowed?1:0);
  assert.equal(f.calls.filter(c=>c.path==="/room?room_id="+writeRoom).length,valid||variant==="bad_final_read"?1:0);
  assert.deepEqual(f.calls.filter(c=>c.body?.action).map(c=>c.body.action),["favorite_prepare_auto","favorite_bind_search",...(!invalidCandidate?[variant==="cancel"?"favorite_cancel":"favorite_select_write"]:[]),...(interimAllowed?["favorite_cleanup_write"]:[])]);
  assert.equal(f.calls.filter(c=>["/send-flow","/action","/photo"].includes(c.path)).length,0);
 }
});
test("direct exact search-row write receipt can restore independently pinned favorite; ordinary recent requires recent-row evidence",async()=>{
 const saved={id:serverFavorite,name:"테스트 방",kind:"group",can_open:false};
 const f=fixture(true,{"/rooms":body=>{
  if(!body)return listed([saved],[{id:row,name:saved.name,label:saved.name+", preview",can_open:true,favorite:true,favorite_id:saved.id}]);
  if(body.action==="favorite_prepare_auto")return {state:"favorite_reactivated",favorite_id:saved.id,name:saved.name,room_id:room,room_kind:"unknown",bound_kind:"group",write_evidence:"exact_search_row",recent_revalidate:true};
  return {state:"opened",favorite_id:saved.id,name:saved.name,room_id:room,room_kind:"group",bound_kind:"group",write_evidence:"exact_search_row",recent_revalidate:true};
 }});
 await flush();await f.el("rooms-refresh").fire("click");assert.equal(await selectFavorite(f),undefined);
 assert.equal(f.el("compose").disabled,false);assert.equal(f.el("favorite-bind-write").hidden,true);
 await f.el("recent").children[0].children[0].fire("click");
 assert.equal(f.el("recent").dataset.listState,"stale");assert.equal(f.el("compose").disabled,true);
 assert.equal(f.calls.filter(c=>c.path.startsWith("/room?")).length,1);
});

test("queued favorite verifies a single-use selection and reads before cleanup",async()=>{
 const f=fixture(true,{"/rooms":body=>{
   if(!body)return listed([{id:serverFavorite,name:"테스트 방",kind:"group",can_open:false}]);
   if(body.action==="favorite_prepare_auto")return {state:"favorite_ready",favorite_id:serverFavorite,confirmation_id:confirmation};
   if(body.action==="favorite_select_auto"){
     assert.equal(body.id,confirmation);
     return {...existingOpened(),cleanup:true};
   }
   assert.equal(body.id,room);
   assert.equal(f.el("messages").children.length,1);
   return {state:"favorite_cleaned",favorite_id:serverFavorite};
 },["/room?room_id="+room]:autoRead});
 await flush();await f.el("rooms-refresh").fire("click");await selectFavorite(f);
 assert.deepEqual(f.calls.filter(c=>c.body?.action).map(c=>c.body.action),["favorite_prepare_auto","favorite_select_auto","favorite_cleanup_auto"]);
 assert.equal(f.el("compose").disabled,true);
 assert.match(f.el("status").textContent,/검색어 정리 완료/);
});

test("queued human existing-window confirmation survives old 30s request timer, then only explicit choice resumes",async()=>{
 for(const consent of [true,false,null]){
  const f=fixture(true,{"/rooms":body=>{
   if(!body)return listed([{id:serverFavorite,name:"테스트 방",kind:"group",can_open:false}]);
   if(body.action==="favorite_prepare_auto")return existingCandidate();
   if(body.action==="favorite_cancel")return {state:"favorite_cancelled",favorite_id:serverFavorite};
   assert.equal(body.action,"favorite_confirm_existing");return existingOpened();
  },["/room?room_id="+room]:autoRead});
  await flush();await f.el("rooms-refresh").fire("click");
  const work=f.el("favorites").children[0].children[0].fire("click");await flush();
  const oldTimer=f.scheduled.findLast(t=>t.ms===30000);
  oldTimer.fn();await flush(); // stale native request timeout must not dismiss human choice
  assert.equal(f.el("favorite-choice").hidden,false);
  assert.deepEqual(f.calls.filter(c=>c.body?.action).map(c=>c.body.action),["favorite_prepare_auto"]);
  if(consent===null)f.scheduled.findLast(t=>t.ms>30000&&t.ms<=90000).fn();
  else f.el("favorite-choice-actions").children[consent?0:1].fire("click");
  await work;
  assert.equal(f.el("favorite-choice").hidden,true);
  assert.deepEqual(f.calls.filter(c=>c.body?.action).map(c=>c.body.action),["favorite_prepare_auto",consent?"favorite_confirm_existing":"favorite_cancel"]);
 }
});
test("actual queued request timeout rejects late result and discards subsequent native navigation without replay",async()=>{
 let finish;
 const other="G".repeat(32);
 const f=fixture(true,{"/rooms":body=>{
   if(!body)return listed([{id:serverFavorite,name:"테스트 방",kind:"group",can_open:false},{id:other,name:"다른 방",kind:"group",can_open:false}]);
   assert.equal(body.id,serverFavorite);
   return new Promise(resolve=>finish=resolve);
 },["/room?room_id="+room]:autoRead});
 await flush();await f.el("rooms-refresh").fire("click");
 const first=f.el("favorites").children[0].children[0].fire("click");await flush();
 const second=f.el("favorites").children[1].children[0].fire("click");await flush();
 assert.match(f.el("queue").textContent,/대기 1건/);
 f.scheduled.findLast(t=>t.ms===30000).fn();finish(existingOpened());
 await Promise.all([first,second]);await flush();
 assert.deepEqual(f.calls.filter(c=>c.body?.action).map(c=>c.body.action),["favorite_prepare_auto"]);
 assert.equal(f.calls.filter(c=>c.path.startsWith("/room?")).length,0);
 assert.equal(f.el("recent").dataset.listState,"stale");
 assert.match(f.el("status").textContent,/30초 시간 초과.*대기 1건/);
});
test("queued select/read/cleanup each receive independent request deadline; failed cleanup retains read-only warning",async()=>{
 let select,clean;
 const f=fixture(true,{"/rooms":body=>{
  if(!body)return listed([{id:serverFavorite,name:"테스트 방",kind:"group",can_open:false}]);
  if(body.action==="favorite_prepare_auto")return {state:"favorite_ready",favorite_id:serverFavorite,confirmation_id:confirmation};
  if(body.action==="favorite_select_auto")return new Promise(resolve=>select=resolve);
  assert.equal(body.action,"favorite_cleanup_auto");
  return new Promise(resolve=>clean=resolve);
 },["/room?room_id="+room]:autoRead});
 await flush();await f.el("rooms-refresh").fire("click");
 const work=f.el("favorites").children[0].children[0].fire("click");await flush();
 const priorTimer=f.scheduled.filter(t=>t.ms===30000).at(-2);priorTimer.fn();
 select({...existingOpened(),cleanup:true});await flush();
 assert.equal(f.el("messages").children.length,1);
 f.scheduled.findLast(t=>t.ms===30000).fn();
 clean({state:"favorite_cleaned",favorite_id:serverFavorite});await work;
 assert.match(f.el("room-access").textContent,/정리 미완료/);
 assert.equal(f.el("favorite-bind-write").hidden,true);assert.equal(f.el("compose").disabled,true);
 assert.deepEqual(f.calls.filter(c=>c.body?.action).map(c=>c.body.action),["favorite_prepare_auto","favorite_select_auto","favorite_cleanup_auto"]);
});

test("human choice expiry releases only nonmutating existing nonce; unresolved cleanup drops queued work",async()=>{
 for(const variant of ["existing_cancel_failure","owned_search"]){
  const other="G".repeat(32);let finish;
  const f=fixture(true,{"/rooms":body=>{
   if(!body)return listed([{id:serverFavorite,name:"테스트 방",kind:"group",can_open:false},{id:other,name:"다른 방",kind:"group",can_open:false}]);
   if(body.action==="favorite_prepare_auto"){assert.equal(body.id,serverFavorite);return new Promise(resolve=>finish=resolve);}
   assert.deepEqual(body,{action:"favorite_cancel",id:confirmation,favorite_id:serverFavorite});
   throw Error("network_error");
  }});
  await flush();await f.el("rooms-refresh").fire("click");
  const first=f.el("favorites").children[0].children[0].fire("click");await flush();
  const second=f.el("favorites").children[1].children[0].fire("click");await flush();
  finish(variant==="owned_search"?{state:"favorite_blocked",stage:"search",reason:"app_favorite_search_unverified",favorite_id:serverFavorite,confirmation_id:confirmation,can_cancel:true}:existingCandidate());
  await flush();assert.equal(f.el("favorite-choice").hidden,false);
  f.scheduled.findLast(t=>t.ms>30000&&t.ms<=90000).fn();
  await Promise.all([first,second]);await flush();
  assert.deepEqual(f.calls.filter(c=>c.body?.action).map(c=>c.body.action),variant==="owned_search"?["favorite_prepare_auto"]:["favorite_prepare_auto","favorite_cancel"]);
  assert.match(f.el("status").textContent,/대기 1건은 취소/);
  assert.equal(f.el("recent").dataset.listState,"stale");
 }
});

test("favorite B remains queueable while ordinary A is genuinely pending and duplicate B is not replayed",async()=>{
 let finishA,finishB;
 const fav={id:serverFavorite,name:"즐겨찾기 B",kind:"group",can_open:false},roomB="V".repeat(32);
 const f=fixture(true,{"/rooms":body=>{
  if(!body)return listed([fav],[{id:row,name:"테스트 방",label:"테스트 방, preview",can_open:true}]);
  if(body.action==="open"){assert.equal(body.id,row);return new Promise(resolve=>finishA=resolve);}
  assert.deepEqual(body,{action:"favorite_prepare_auto",id:fav.id});return new Promise(resolve=>finishB=resolve);
 },["/room?room_id="+roomB]:()=>({state:"room",room_id:roomB,name:fav.name,room_access:"read_only",messages:[{status:"read",direction:"incoming",text:"B"}]})});
 await flush();await f.el("rooms-refresh").fire("click");
 const a=f.el("recent").children[0].children[0].fire("click");await flush();
 const bButton=f.el("favorites").children[0].children[0];assert.equal(bButton.disabled,false);
 const b=bButton.fire("click");await flush();assert.match(f.el("queue").textContent,/대기 1건/);
 assert.equal(bButton.disabled,true);await bButton.fire("click");
 assert.deepEqual(f.calls.filter(c=>c.body?.action).map(c=>c.body.action),["open"]);
 finishA({state:"opened",room_id:room,name:"테스트 방",room_kind:"group"});await a;await flush();
 assert.deepEqual(f.calls.filter(c=>c.body?.action).map(c=>c.body.action),["open","favorite_prepare_auto"]);
 finishB({state:"favorite_reactivated",favorite_id:fav.id,name:fav.name,room_id:roomB,room_kind:"group",room_access:"read_only"});await b;
 assert.equal(f.el("room-title").textContent,fav.name);assert.equal(f.el("messages").children.length,1);
 assert.equal(f.calls.filter(c=>c.body?.action==="favorite_prepare_auto").length,1);
});

test("two terminal favorite search failures retain only server-marked exact recent receipts without refresh or replay",async()=>{
  const saved={id:serverFavorite,name:"즐겨찾기 A",kind:"group",can_open:false},other={id:"G".repeat(32),name:"즐겨찾기 B",kind:"unknown",can_open:false};
  const recentRows=[
    {id:row,name:"합성 최근 방",label:"합성 최근 방, 실제 미리보기",can_open:true},
    {id:"B".repeat(32),name:"제목만",label:"제목만",can_open:true},
    {id:"C".repeat(32),name:"인원만",label:"오픈채팅, 인원만, 3명",can_open:true},
    {id:"D".repeat(32),name:"중복",label:"중복, 미리보기1",can_open:true},
    {id:"E".repeat(32),name:"중복",label:"중복, 미리보기2",can_open:true}
  ];
  const f=fixture(true,{"/rooms":body=>{
    if(!body)return listed([saved,other],recentRows);
    if(body.action==="favorite_prepare_auto")return {state:"favorite_blocked",stage:"search",reason:"app_favorite_search_unverified",favorite_id:body.id,recent_revalidate:true};
    assert.deepEqual(body,{action:"open",id:row});
    return {state:"opened",name:"합성 최근 방",room_id:room,room_kind:"group",recent_revalidate:true};
  },["/room?room_id="+room]:()=>({state:"room",room_id:room,name:"합성 최근 방",messages:[]})});
  await flush();await f.el("rooms-refresh").fire("click");
  for(let i=0;i<2;i++){
    await selectFavorite(f,f.el("favorites").children[i].children[0]);
    assert.equal(f.el("recent").dataset.listState,"revalidate");
    assert.match(f.el("rooms-status").textContent,/검색.*선택 시 서버에서 다시 검증/);
    assert.match(f.el("queue").textContent,/검색 결과를 확인하지 못했어요/);
    assert.equal(f.el("recent").children.length,5);
    for(const [index,li] of f.el("recent").children.entries()){
      assert.equal(li.children[0].disabled,index!==0);
      assert.equal(li.children[1].disabled,true);
    }
  }
  await f.el("recent").children[0].children[0].fire("click");
  assert.equal(f.el("room-title").textContent,"합성 최근 방");
  assert.deepEqual(f.calls.filter(c=>c.body?.action).map(c=>c.body),[
    {action:"favorite_prepare_auto",id:saved.id},{action:"favorite_prepare_auto",id:other.id},{action:"open",id:row}
  ]);
  assert.equal(f.calls.filter(c=>c.path==="/rooms/refresh").length,1);
});
test("unverified, partial, pending or mismatched favorite failures never enable stale exact recent tickets",async()=>{
  const saved={id:serverFavorite,name:"즐겨찾기 A",kind:"group",can_open:false};
  for(const fields of [{},{recent_revalidate:false},{recent_revalidate:true,cleanup_pending:true},
    {recent_revalidate:true,state:"favorite_partial"},{recent_revalidate:true,favorite_id:"X".repeat(32)},
    {recent_revalidate:true,room_id:room},{recent_revalidate:true,stage:"reactivate"},
    {recent_revalidate:true,confirmation_id:confirmation,can_cancel:true}]){
    const f=fixture(true,{"/rooms":body=>body?{state:"favorite_blocked",stage:"search",reason:"app_favorite_search_unverified",favorite_id:saved.id,...fields}:
      listed([saved],[{id:row,name:"합성 최근 방",label:"합성 최근 방, 미리보기",can_open:true}])});
    await flush();await f.el("rooms-refresh").fire("click");
    await selectFavorite(f,undefined,false);
    assert.equal(f.el("recent").dataset.listState,"stale");
    assert.equal(f.el("recent").children[0].children[0].disabled,true);
    await f.el("recent").children[0].children[0].fire("click");
    assert.deepEqual(f.calls.filter(c=>c.body?.action).map(c=>c.body.action),["favorite_prepare_auto"]);
  }
});
test("actual server or gateway deadline is a visible terminal timeout, not successful elapsed time",async()=>{
  const saved={id:serverFavorite,name:"테스트 방",kind:"unknown",can_open:false};
  for(const [status,code] of [[504,"room_queue_timeout"],[504,"proxy_timeout"],[409,"app_favorite_deadline"]]){
    const f=fixture(true,{"/rooms":body=>{
      if(!body)return listed([saved],[{id:row,name:saved.name,label:saved.name+", 미리보기",can_open:true}]);
      assert.deepEqual(body,{action:"open",id:row});
      return {httpStatus:status,httpBody:{detail:{code}}};
    }});
    await flush();await f.el("rooms-refresh").fire("click");
    await f.el("recent").children[0].children[0].fire("click");
    assert.match(f.el("queue").textContent,/30초 시간 초과.*자동 재시도하지 않았어요/);
    assert.match(f.el("rooms-status").textContent,/30초 시간 초과/);
    assert.match(f.el("status").textContent,/30초 시간 초과/);
    assert.doesNotMatch(f.el("queue").textContent,/처리 시간/);
    assert.equal(f.el("recent").dataset.listState,"stale");
    assert.equal(f.el("compose").disabled,true);
    assert.notEqual(f.el("favorite-choice").hidden,false);
    assert.equal(f.calls.filter(c=>c.body?.action==="open").length,1);
    assert.equal(f.calls.filter(c=>c.path.startsWith("/room?")).length,0);
  }
});
test("ordinary recent rejection keeps actionable sidebar failure and never retries",async()=>{
  const f=fixture(true,{"/rooms":body=>body?{httpStatus:409,httpBody:{detail:{code:"app_room_list_changed"}}}:listed([],[{id:row,name:"테스트 방",label:"테스트 방, 미리보기",can_open:true}])});
  await flush();await f.el("rooms-refresh").fire("click");
  await f.el("recent").children[0].children[0].fire("click");
  assert.match(f.el("queue").textContent,/목록 새로고침/);
  assert.doesNotMatch(f.el("queue").textContent,/처리 시간/);
  assert.match(f.el("rooms-status").textContent,/이름, 내용 또는 위치가 바뀌었어요/);
  assert.equal(f.calls.filter(c=>c.body?.action==="open").length,1);
  assert.equal(f.el("compose").disabled,true);
});

test("existing favorite + exact displayed recent row confirms once; composer requires strict write receipt and fresh room read",async()=>{
 for(const variant of ["ok","cancel","changed_preview","wrong_evidence","wrong_kind","wrong_room"]){
  const saved={id:serverFavorite,name:"테스트 방",kind:"unknown",can_open:false};
  const label=saved.name+", 확인할 최근 미리보기";
  const f=fixture(true,{"/rooms":body=>{
   if(!body)return listed([saved],[{id:row,name:saved.name,label,can_open:true,favorite:false}]);
   if(body.action==="favorite_prepare_auto")return {...existingCandidate(),recent_match:variant==="changed_preview"?label+"변경":label};
   assert.deepEqual(body,{action:variant==="cancel"?"favorite_cancel":"favorite_confirm_write",id:confirmation,favorite_id:saved.id});
   if(variant==="cancel")return {state:"favorite_cancelled",favorite_id:saved.id};
   return {state:"favorite_reactivated",room_id:room,favorite_id:saved.id,name:saved.name,room_kind:"unknown",
       bound_kind:variant==="wrong_kind"?"group":"unknown",write_evidence:variant==="wrong_evidence"?"exact_search_row":"exact_recent_row",recent_revalidate:true};
  },["/room?room_id="+room]:()=>({state:"room",room_id:room,name:variant==="wrong_room"?"다른 방":saved.name,
      messages:[{status:"read",direction:"incoming",text:"synthetic"}]})});
  await flush();await f.el("rooms-refresh").fire("click");
  const msg=await selectFavorite(f,undefined,variant!=="cancel");
  if(variant!=="changed_preview")assert.ok(msg.includes(label));
  assert.equal(f.el("compose").disabled,variant!=="ok",variant);
  assert.equal(f.calls.filter(c=>c.body?.action==="favorite_bind_search").length,0);
  assert.equal(f.calls.filter(c=>c.body?.action==="favorite_confirm_write").length,["changed_preview","cancel"].includes(variant)?0:1);
  assert.equal(f.calls.filter(c=>["/send-flow","/action","/photo"].includes(c.path)).length,0);
 }
});
