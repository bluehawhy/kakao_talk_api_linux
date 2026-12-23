const test=require("node:test"), assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const html=fs.readFileSync(new URL("../index.html",`file://${__filename}`),"utf8");
const script=[...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m=>m[1]).find(s=>s.includes('const el = id => document.getElementById("uia-inspect-"'));
class Node {
  constructor(){this.children=[];this.events={};this.attrs={};this.style={}}
  addEventListener(n,f){this.events[n]=f}
  fire(n){return this.events[n]?.()}
  append(...x){this.children.push(...x)}
  replaceChildren(){this.children=[]}
  setAttribute(n,v){this.attrs[n]=v}
  removeAttribute(n){delete this[n]}
  close(){this.open=false;this.fire("close")}
  showModal(){this.open=true}
}
function fixture(api){
  const nodes={}, get=n=>nodes[n]??=new Node(), revoked=[], requests=[];
  const world={window:new Node(),screenRefreshButton:new Node(),ocrNotice:new Node(),token:"",atob,Uint8Array,Blob,
    document:{getElementById:get,createElement:()=>new Node(),createElementNS:()=>new Node()},
    URL:{createObjectURL:()=>"blob:fixture",revokeObjectURL:x=>revoked.push(x)},
    api:async (path,options)=>{requests.push(path);return api(path,options)},expireSession:()=>{}};
  vm.runInNewContext(script,world);
  return {world,requests,revoked,el:n=>get("uia-inspect-"+n),session:t=>{world.token=t;world.window.fire("kakao-chat-session")}};
}
const example={total:2,bounds:[0,0,400,640],png:"AA==",name_scope:"signed_in_main",names:[
  {id:1,status:"read",source:"uia_current_name",name:"채팅"},
  {id:2,status:"read",source:"legacy_iaccessible",name:"시험  <b>합성</b>"},
],rows:[
  [1,12,40,30,30,50000,1,1,0,1,32],
  [2,100,200,200,45,50007,1,0,0,0,256]
]};
test("maps actual image coordinates, toggles rows and highlights without clicking desktop",async()=>{
  // 목적/방법: 실제 좌표 viewBox, 메뉴만 보기 및 읽기 전용 강조를 검증한다.
  const f=fixture((path,options)=>{
    assert.equal(options.method,"POST");
    return {...example,visual_ticket:"ignored",self_open_ticket:"ignored"};
  }); f.session("short");
  await f.el("button").fire("click");
  assert.equal(f.requests[0],"/v1/desktop/chat-send/accessibility/names?image=true");
  assert.equal(f.el("svg").attrs.viewBox,"0 0 400 640");
  assert.equal(f.el("rows").children.length,2);
  assert.equal(f.el("rows").children[0].children[4].textContent,"“채팅” · UIA CurrentName");
  assert.equal(f.el("rows").children[1].children[4].textContent,"“시험  <b>합성</b>” · LegacyIAccessible (MSAA)");
  assert.equal(f.el("confirm-empty").hidden,true);
  assert.equal(f.el("open").hidden,true);
  f.el("nav").fire("click"); assert.equal(f.el("rows").children.length,1);
  f.el("all").fire("click"); assert.equal(f.el("rows").children.length,2);
  f.el("rows").children[1].children[0].children[0].fire("click");
  assert.equal(f.el("svg").children.length,3);
  assert.equal(f.requests.length,1);
  f.el("dialog").close(); assert.deepEqual(f.revoked,["blob:fixture"]);
});
test("logout invalidates a pending capture",async()=>{
  // 목적/방법: 인증이 만료된 후 늦게 응답한 그림은 표시하지 않는다.
  let resolve; const f=fixture(()=>new Promise(r=>resolve=r)); f.session("short");
  const pending=f.el("button").fire("click"); f.session("");resolve(example);await pending;
  assert.equal(f.el("image").src,undefined);assert.equal(f.el("button").disabled,true);
});

test("old verification controls still require the separate legacy comparison request",async()=>{
  // 목적/방법: 원문 조회로는 동작하지 않으며, 사용자가 기존 판정을 명시 선택하면 예전 흐름을 유지한다.
  const f=fixture((path)=>({...example,visual_ticket:"test",self_open_ticket:"test"}));
  f.session("short");
  await f.el("button").fire("click");
  assert.equal(f.el("open").hidden,true);
  await f.el("mode").fire("click");
  assert.deepEqual(f.requests,["/v1/desktop/chat-send/accessibility/names?image=true","/v1/desktop/screenshot?accessibility_overlay=true"]);
  assert.equal(f.el("open").hidden,false);
  assert.equal(f.el("rows").children[0].children[4].textContent,"원문 미조회");
});
