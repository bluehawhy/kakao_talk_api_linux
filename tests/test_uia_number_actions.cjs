const test=require("node:test"),assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const html=fs.readFileSync(new URL("../index.html",`file://${__filename}`),"utf8");
const scripts=[...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m=>m[1]);
const broker=scripts.find(s=>s.includes("const uiaNumberActions="));
const tree=scripts.find(s=>s.includes('document.getElementById("uia-tree-"'));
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
  action_ticket:"fixture_ticket_123456789",actionable:[{id:2,kind:"row"}]};
function fixture(handler){
  const nodes={},el=n=>nodes[n]??=new Node(),requests=[];
  const world={window:new Node(),screenRefreshButton:new Node(),token:"",
    document:{getElementById:el},navigator:{clipboard:{writeText:async()=>{}}},
    api:async(path,options)=>{requests.push({path,options});return handler(path,options)},
    expireSession:()=>{world.token="";world.window.fire("kakao-chat-session")}};
  vm.createContext(world);vm.runInContext(broker,world);vm.runInContext(tree,world);
  return {world,requests,el,session:t=>{world.token=t;world.window.fire("kakao-chat-session")}};
}
test("auth-bound tree ticket survives dialog close, authorizes only listed ID, and is consumed before dispatch",async()=>{
  const f=fixture(path=>path.endsWith("/names")?snapshot:{state:"verified",action_attempted:true});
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
