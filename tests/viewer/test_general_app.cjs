const test=require("node:test"),assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const html=fs.readFileSync(new URL("../../index.html",require("node:url").pathToFileURL(__filename)),"utf8");
const source=html.slice(html.indexOf("    // General app controller;"),html.indexOf("    // End general app controller."));
class Node{
  constructor(){this.value="";this.textContent="";this.events={};this.children=[];this.dataset={};}
  addEventListener(n,f){this.events[n]=f;}
  fire(n,event={preventDefault(){}}){return this.events[n]?.(event);}
  append(...x){this.children.push(...x);} replaceChildren(){this.children=[];}
  setAttribute(n,v){this[n]=v;}
  querySelectorAll(){return this.children.flatMap(c=>c.children).filter(x=>x.type==="button");}
}
const room="R".repeat(32),row="S".repeat(32),session="T".repeat(32),req="12345678-1234-4123-8123-123456789abc";
const expiry=()=>Math.floor(Date.now()/1000)+300;
function fixture(registered=false,reply={}){
  const nodes={},calls=[],stored={},get=id=>nodes[id]??=new Node();
  const routes={
    "/device/check":()=>({registered,expires_at:expiry()}),
    "/enroll":()=>({registered:true,expires_at:expiry()}),
    "/session":()=>({session_token:session,expires_at:expiry()}),
    "/status":()=>({installation:{client_ready:true,label:"완료"},account_state:"logged_in"}),
    "/rooms":(body)=>body?{state:"opened",room_id:room,name:"테스트 방"}:{state:"recent",favorite_scope:"device",rooms:[{id:row,name:"테스트 방",label:"테스트 방",can_open:true,favorite:false}],favorites:[]},
    ["/room?room_id="+room]:()=>({state:"room",room_id:room,name:"테스트 방",messages:[{status:"read",direction:"incoming",text:"<test>",timestamp:"오후 1:00"}]}),
    "/action":body=>body.action==="draft"?{state:"draft_verified"}:{state:"dispatched_unconfirmed"},
    ["/send/"+req]:()=>({state:"outgoing_bubble_verified"}),...reply};
  const world={Date,URL,location:{origin:"https://app.bluewaikiki.top"},apiBase:"https://api.bluewaikiki.top/kakao_talk",
    localStorage:{getItem:k=>stored[k]||null,setItem:(k,v)=>stored[k]=v,removeItem:k=>delete stored[k]},
    document:{getElementById:get,createElement:()=>new Node()},window:{confirm:()=>true,addEventListener(){}},
    crypto:{randomUUID:()=>req},clearTimeout(){},setTimeout(){},
    fetch:async(url,opts)=>{const path=url.split("/v1/desktop-app")[1],body=opts.body?JSON.parse(opts.body):undefined;
      calls.push({path,body,opts});const d=routes[path]?.(body);return {ok:!!d,status:d?200:404,json:async()=>d||{detail:{code:"not_found"}}};}};
  vm.createContext(world);vm.runInContext(source,world);return {el:s=>get("app-"+s),calls,stored,world};
}
const flush=()=>new Promise(r=>setImmediate(r));
test("general starts default, cookie-only device check then enroll and scoped session",async()=>{
  assert.match(html,/<main id="general-app">/);assert.match(html,/<main id="developer-app"[^>]*hidden>/);
  const f=fixture();await flush();assert.deepEqual(f.calls.map(x=>x.path),["/device/check"]);
  f.el("register-code").value="synthetic-code";await f.el("enroll").fire("click");
  assert.deepEqual(f.calls.map(x=>x.path),["/device/check","/enroll","/session","/status","/rooms"]);
  for(const c of f.calls){assert.equal(c.opts.credentials,"include");assert.equal(c.opts.redirect,"error");assert.equal(c.opts.headers["X-Kakao-App-Browser"],"1");assert.equal(c.opts.headers["X-Kakao-Device-Authorization"],undefined);}
  assert.equal(f.calls[3].opts.headers.Authorization,"Bearer "+session);
  assert.deepEqual(f.calls[2].body,{});assert.equal(f.el("login-form").hidden,true);
  assert.equal(f.el("register-code").value,"");assert.deepEqual(f.stored,{});
});
test("room selection, exact staging then one send, receipt query only, no guessed date",async()=>{
  const f=fixture(true);await flush();await f.el("connect").fire("click");
  await f.el("recent").children[0].children[0].fire("click");
  assert.equal(f.el("messages").children[0].children[0].textContent,"<test>");
  assert.equal(f.el("messages").children[0].children[1].textContent,"오후 1:00");
  f.el("compose").value="test\ntext";await f.el("stage").fire("click");
  assert.equal(f.calls.filter(x=>x.path==="/action").length,0);
  f.el("compose").value="test";await f.el("stage").fire("click");
  assert.equal(f.calls.at(-1).body.action,"draft");assert.equal(f.el("send").disabled,false);
  await f.el("send").fire("click");assert.deepEqual(f.calls.find(x=>x.body?.action==="send").body,{action:"send",room_id:room,request_id:req,text:"test"});
  assert.equal(f.el("send").disabled,true);assert.equal(Object.values(f.stored).at(0),req);
  await f.el("send").fire("click");assert.equal(f.calls.filter(x=>x.body?.action==="send").length,1);
  await f.el("check-send").fire("click");assert.equal(f.calls.filter(x=>x.path==="/send/"+req).length,1);assert.deepEqual(f.stored,{});
});
test("one explicit login installs then starts then submits once; repeated status cannot repeat stages",async()=>{
  let stage="wine",submitted=false;
  const f=fixture(true,{
    "/status":()=>({installation:{client_ready:stage==="ready",label:"준비",wine_install_available:stage==="wine",kakao_install_available:stage==="kakao",package_installed:stage==="stopped",stage:stage==="stopped"?"installed_client_stopped":""},account_state:submitted?"logged_in":stage==="ready"?"login_required":"unknown"}),
    "/wine/install":()=>({state:"accepted"}),"/kakao/install":()=>({state:"accepted"}),
    "/lifecycle":()=>({state:"accepted"}),"/kakao/login":()=>{submitted=true;return {state:"logged_in"};}
  });
  await flush();await f.el("connect").fire("click");
  assert.equal(f.el("login-form").hidden,false);
  f.el("login-account").value="test-id";f.el("login-password").value="test-password";
  await f.el("login-form").fire("submit");
  assert.equal(f.el("login-password").value,"");
  await f.el("status-refresh").fire("click"); // same wine state; no repeat
  assert.equal(f.calls.filter(c=>c.path==="/wine/install").length,1);
  stage="kakao";await f.el("status-refresh").fire("click");await f.el("status-refresh").fire("click");
  stage="stopped";await f.el("status-refresh").fire("click");await f.el("status-refresh").fire("click");
  stage="ready";await f.el("status-refresh").fire("click");await f.el("status-refresh").fire("click");
  for(const path of ["/wine/install","/kakao/install","/lifecycle","/kakao/login"])assert.equal(f.calls.filter(c=>c.path===path).length,1);
  assert.deepEqual(f.calls.find(c=>c.path==="/kakao/login").body,{username:"test-id",password:"test-password"});
  assert.equal(f.el("login-form").hidden,true);assert.equal(f.el("kakao-logout").disabled,true);
  assert.deepEqual(f.stored,{});
});

test("device issuance, listing and administrative revocation are terminal-only",()=>{
  assert.match(html,/서버 터미널에서 관리자가 발급한 일회용 등록 코드/);
  assert.doesNotMatch(html,/app-device-admin|X-Kakao-Control-Authorization/);
});
test("device favorite stale rows explicitly rebind and remove by durable ID only",async()=>{
  const favorite="F".repeat(32),fresh="G".repeat(32),other="H".repeat(32);
  let rebound=false,removed=false;
  const f=fixture(true,{"/rooms":body=>{
    if(body?.action==="rebind"){assert.deepEqual(body,{action:"rebind",id:fresh,favorite_id:favorite});rebound=true;return {state:"rebound"};}
    if(body?.action==="unfavorite"){assert.equal(body.id,favorite);removed=true;return {state:"unfavorited"};}
    return {state:"recent",favorite_scope:"device",rooms:[{id:fresh,name:"테스트",label:"테스트 · 최신 미리보기",can_open:true,favorite:rebound,favorite_id:rebound?favorite:undefined},{id:other,name:"다른 방",can_open:true}],favorites:removed?[]:[{id:favorite,name:"테스트",can_open:rebound,favorite:true}]};}});
  await flush();await f.el("connect").fire("click");
  assert.equal(f.calls.filter(c=>c.body?.action==="rebind").length,0);
  let li=f.el("favorites").children[0];
  assert.match(li.children[0].textContent,/재확인 필요/);
  assert.equal(li.children[0].disabled,true);
  await li.children[0].fire("click");assert.equal(f.calls.filter(c=>c.body?.action==="open").length,0);
  assert.equal(li.children[2].textContent,"재연결");
  await li.children[2].fire("click");assert.equal(rebound,true);
  await f.el("recent").children[0].children[1].fire("click");assert.equal(removed,true);
  assert.deepEqual(f.stored,{});
});
test("ambiguous same-name recent rows never offer stale favorite rebind and stale removal uses saved ID",async()=>{
  const favorite="F".repeat(32),other="G".repeat(32);let removed=false;
  const f=fixture(true,{"/rooms":body=>{
    if(body?.action==="unfavorite"){assert.equal(body.id,favorite);removed=true;return {state:"unfavorited"};}
    return {state:"recent",favorite_scope:"device",rooms:[{id:row,name:"테스트",can_open:true},{id:other,name:"테스트",can_open:false}],favorites:removed?[]:[{id:favorite,name:"테스트",can_open:false,favorite:true}]};
  }});
  await flush();await f.el("connect").fire("click");
  const li=f.el("favorites").children[0];assert.match(li.children[2].textContent,/유일하게 확인된 방이 없습니다/);
  await li.children[1].fire("click");assert.equal(removed,true);
  assert.equal(f.calls.filter(c=>c.body?.action==="rebind").length,0);
});
