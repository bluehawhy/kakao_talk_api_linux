const test=require("node:test"),assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const html=fs.readFileSync(new URL("../../index.html",require("node:url").pathToFileURL(__filename)),"utf8");
const scripts=[...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m=>m[1]);
const broker=scripts.find(s=>s.includes("const uiaNumberActions="));
const tree=scripts.find(s=>s.includes('document.getElementById("uia-tree-"'));
const withBinding=data=>data?.name_scope&&data.context_binding===undefined?{...data,context_binding:{
  scope:data.name_scope==="verified_chat_room"?"room":"main",foreground:true,
  x11_window:data.window_identity?.x11?.window_id||101,
  hwnd:data.window_identity?.win32?.active?.hwnd||201,win32_pid:data.window_identity?.win32?.active?.pid||301}}:data;
class Node {
  constructor(){this.events={};this.value="";this.open=false}
  addEventListener(n,f){(this.events[n]??=[]).push(f)}
  fire(n){return this.events[n]?.reduce((last,f)=>f(),undefined)}
  showModal(){this.open=true}
  close(){this.open=false;this.fire("close")}
}
const snapshot={bounds:[0,0,400,640],total:2,rows:[
  [1,1,1,30,30,50000,1,1,0,0,48],[2,1,1,30,30,50007,1,1,0,0,48]],
  name_scope:"signed_in_main",names:[{id:1,status:"read",source:"uia_current_name",name:"가상 이름"}],
  action_ticket:"fixture_ticket_123456789",actionable:[{id:2,kind:"list_item"}]};
function fixture(handler){
  const nodes={},el=n=>nodes[n]??=new Node(),requests=[];
  const world={window:new Node(),screenRefreshButton:new Node(),token:"",
    document:{getElementById:el},navigator:{clipboard:{writeText:async()=>{}}},
    api:async(path,options)=>{requests.push({path,options});const data=await handler(path,options);return path.includes("/names?")?withBinding(data):data},
    expireSession:()=>{world.token="";world.window.fire("kakao-chat-session")}};
  el("uia-diagnostic-scope").value="main";vm.createContext(world);vm.runInContext(html.slice(html.indexOf("    // A deferred public-tab"),html.indexOf("    function supportedButton")),world);vm.runInContext(broker,world);vm.runInContext(scripts.find(s=>s.includes("const uiaRoomIdentity=")),world);vm.runInContext(tree,world);
  return {world,requests,el,session:t=>{world.token=t;world.window.fire("kakao-chat-session")}};
}
test("auth-bound tree ticket survives dialog close, authorizes only listed ID, and is consumed before dispatch",async()=>{
  const f=fixture(path=>path.includes("/names?scope=auto")?snapshot:{state:"verified",action_attempted:true});
  f.session("viewer");await f.el("uia-tree-button").fire("click");
  assert.equal(JSON.parse(f.el("uia-tree-json").value).action_ticket,undefined);
  f.el("uia-tree-dialog").close();
  const input=f.el("uia-number-keyboard"),click=f.el("uia-number-keyboard-click");
  input.value="1";input.fire("input");assert.equal(click.disabled,true);
  await click.fire("click");assert.equal(f.requests.length,1);
  input.value="2";input.fire("input");assert.equal(click.disabled,false);
  await click.fire("click");
  assert.deepEqual(JSON.parse(f.requests[1].options.body),{mode:"keyboard",id:2,ticket:snapshot.action_ticket});
  assert.equal(f.requests[1].path,"/v1/desktop/chat-send/accessibility/by-number");
  assert.match(f.el("uia-number-status").textContent,/verified.*동작 요청 1회/);
  await click.fire("click");assert.equal(f.requests.length,2);
  assert.equal(click.disabled,true);
});
test("mobile-like number input explains missing IDs and submits observed unverified IDs without treating them as clickable",async()=>{
  const data={...snapshot,total:13,
    rows:[...snapshot.rows,[13,280,32,32,32,50000,1,1,3,0,48]],
    action_notes:[[1,"element_action_unverified"],[2,"candidate"],[13,"element_owner_unverified"]]};
  const f=fixture(path=>path.includes("/names?scope=auto")?data:{
    state:"blocked",reason:"element_owner_unverified",action_attempted:false});
  f.session("viewer");await f.el("uia-tree-button").fire("click");f.el("uia-tree-dialog").close();
  const input=f.el("uia-number-keyboard"),click=f.el("uia-number-keyboard-click");
  input.value="999";input.fire("input");assert.equal(click.disabled,true);
  assert.match(f.el("uia-number-keyboard-hint").textContent,/정수/);
  input.value="14";input.fire("input");assert.equal(click.disabled,true);
  assert.match(f.el("uia-number-keyboard-hint").textContent,/최신 트리에 없는/);
  input.value="2";input.fire("input");assert.equal(click.textContent,"클릭");
  assert.match(f.el("uia-number-keyboard-hint").textContent,/목록 항목/);
  input.value="13";input.fire("input");assert.equal(click.disabled,false);assert.equal(click.textContent,"검증 요청");
  assert.match(f.el("uia-number-keyboard-hint").textContent,/소유권.*실제 클릭하지/);
  await click.fire("click");
  assert.deepEqual(JSON.parse(f.requests[1].options.body),{mode:"keyboard",id:13,ticket:snapshot.action_ticket});
  assert.match(f.el("uia-number-status").textContent,/#13 검증 결과.*동작 없음/);
  assert.equal(click.disabled,true);
  await click.fire("click");assert.equal(f.requests.length,2);
});

test("a tree with no candidates still enables a read-only diagnostic for a known number",async()=>{
  const data={...snapshot,actionable:[],action_notes:[[1,"element_name_empty"],[2,"element_owner_unverified"]]};
  const f=fixture(()=>data);f.session("viewer");await f.el("uia-tree-button").fire("click");
  f.el("uia-tree-dialog").close();
  const input=f.el("uia-number-mouse"),click=f.el("uia-number-mouse-click");
  input.value="1";input.fire("input");assert.equal(click.textContent,"검증 요청");assert.equal(click.disabled,false);
  assert.match(f.el("uia-number-eligible").textContent,/실행할 동작 후보가 없어요/);
  assert.match(f.el("uia-number-mouse-hint").textContent,/Name이 비어/);
});

test("normal JSON omits Name and ticket; refresh and logout invalidate a selected ID",async()=>{
  for(const event of ["refresh","logout"]){
    const f=fixture(()=>snapshot);f.session("viewer");
    await f.el("uia-tree-normal").fire("click");
    const json=JSON.parse(f.el("uia-tree-json").value);
    assert.equal(json.names,undefined);assert.equal(json.action_ticket,undefined);
    f.el("uia-tree-dialog").close();
    f.el("uia-number-mouse").value="2";f.el("uia-number-mouse").fire("input");
    assert.equal(f.el("uia-number-mouse-click").disabled,false);
    if(event==="refresh")f.world.screenRefreshButton.fire("click");else f.session("");
    await f.el("uia-number-mouse-click").fire("click");
    assert.equal(f.requests.length,1);
    assert.equal(f.el("uia-number-mouse-click").disabled,true);
  }
});
test("input uses only exact text and separate no-send endpoint; uncertain results never replay",async()=>{
  const f=fixture(()=>{throw Object.assign(new Error("timeout"),{code:"input_unconfirmed"})});
  const field=f.el("uia-number-text"),button=f.el("uia-number-input");
  field.value=" synthetic input. ";await button.fire("click");assert.equal(f.requests.length,0);
  f.session("viewer");field.value=" synthetic input. ";field.fire("input");
  await button.fire("click");
  assert.deepEqual(JSON.parse(f.requests[0].options.body),{text:" synthetic input. "});
  assert.equal(f.requests[0].path,"/v1/desktop/chat-send/accessibility/input");
  assert.equal(field.value,"");assert.match(f.el("uia-number-status").textContent,/input_unconfirmed/);
  await button.fire("click");assert.equal(f.requests.length,1);
});
test("an expired or closed pending tree cannot resurrect an action ticket",async()=>{
  let resolve;const f=fixture(()=>new Promise(r=>resolve=r));f.session("viewer");
  const pending=f.el("uia-tree-button").fire("click");f.el("uia-tree-dialog").close();
  resolve(snapshot);await pending;
  const input=f.el("uia-number-keyboard");input.value="2";input.fire("input");
  assert.equal(f.el("uia-number-keyboard-click").disabled,true);
});

test("legacy search controls remain inert and absence of live DOM does not bind handlers",()=>{
  const template=html.match(/<template id="legacy-live-search-template">([\s\S]*?)<\/template>/);
  assert.ok(template&&template[1].includes('id="live-search-tab"'));
  assert.doesNotMatch(html.replace(template[0],""),/id="live-search-tab"/);
  const legacy=scripts.find(s=>s.includes('getElementById("live-search-"+id)'));
  assert.doesNotThrow(()=>vm.runInNewContext(legacy,{document:{getElementById:()=>null}}));
});
test("input can be requested without any tree and preserves a definitely blocked draft",async()=>{
  const f=fixture(()=>({state:"blocked",reason:"tab_set_focus_unsupported",action_attempted:false}));
  f.session("viewer");
  const field=f.el("uia-number-text"),button=f.el("uia-number-input");
  field.value="synthetic";field.fire("input");
  assert.equal(button.disabled,false);
  await button.fire("click");
  assert.equal(field.value,"synthetic");assert.match(f.el("uia-number-status").textContent,/E_NOTIMPL/);
  assert.equal(f.requests.length,1);
});

test("current room report cannot enable numeric action even with an erroneously attached ticket",async()=>{
  const f=fixture(()=>({...snapshot,name_scope:"verified_chat_room"}));
  f.el("uia-diagnostic-scope").value="room";f.world.window.fire("kakao-uia-foreground");
  f.session("viewer");await f.el("uia-tree-button").fire("click");f.el("uia-tree-dialog").close();
  assert.match(f.el("uia-number-eligible").textContent,/대화창.*읽기 전용/);
  for(const mode of ["keyboard","mouse"]){
    const field=f.el("uia-number-"+mode),button=f.el("uia-number-"+mode+"-click");
    field.value="2";field.fire("input");
    assert.equal(button.disabled,true);await button.fire("click");
  }
  assert.equal(f.requests.length,1);
});

test("changing main to room invalidates numbered action token without a new lookup",async()=>{
  const f=fixture(()=>snapshot);f.session("viewer");
  await f.el("uia-tree-button").fire("click");f.el("uia-tree-dialog").close();
  const input=f.el("uia-number-mouse"),button=f.el("uia-number-mouse-click");
  input.value="2";input.fire("input");assert.equal(button.disabled,false);
  f.el("uia-diagnostic-scope").value="room";f.world.window.fire("kakao-uia-foreground");
  assert.equal(input.value,"");assert.equal(button.disabled,true);
  await button.fire("click");assert.equal(f.requests.length,1);
});

test("unknown exact foreground permits diagnostic only and cannot dispatch number actions or input",async()=>{
  const active={scope:"popup_or_unverified",title:"합성 창",x11_window:101,hwnd:201};
  const f=fixture(()=>({...snapshot,name_scope:"verified_kakao_window",active_window:active,
    context_binding:{scope:"window",x11_window:101,hwnd:201,win32_pid:301,foreground:true},password_ids:[]}));
  f.session("viewer");
  const scope=f.el("uia-diagnostic-scope");scope.value="window";scope._uiaActiveWindow=active;f.world.window.fire("kakao-uia-foreground");
  await f.el("uia-tree-button").fire("click");
  assert.match(f.el("uia-tree-json").value,/verified_kakao_window/);
  const input=f.el("uia-number-keyboard"),click=f.el("uia-number-keyboard-click");
  input.value="2";input.fire("input");assert.equal(click.disabled,true);await click.fire("click");
  const text=f.el("uia-number-text"),send=f.el("uia-number-input");
  text.value="must not dispatch";text.fire("input");
  assert.equal(text.disabled,true);assert.equal(send.disabled,true);await send.fire("click");
  assert.equal(f.requests.length,1);
});

test("previously confirmed room hint cannot enable a write or numbered action",async()=>{
  const active={scope:"room",title:"합성 방",x11_window:101,hwnd:201,room_evidence:"previously_verified_exact"};
  const f=fixture(()=>({...snapshot,name_scope:"verified_chat_room",active_window:active,
    context_binding:{scope:"room",x11_window:101,hwnd:201,win32_pid:301,foreground:true}}));
  f.session("viewer");const scope=f.el("uia-diagnostic-scope");
  scope.value="room";scope._uiaActiveWindow=active;f.world.window.fire("kakao-uia-foreground");
  await f.el("uia-tree-button").fire("click");f.el("uia-tree-dialog").close();
  const text=f.el("uia-number-text"),send=f.el("uia-number-input");
  text.value="read only";text.fire("input");
  assert.equal(text.disabled,true);assert.equal(send.disabled,true);await send.fire("click");
  assert.equal(f.requests.length,1);
});
