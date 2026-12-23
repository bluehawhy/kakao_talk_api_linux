const test=require("node:test"), assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const html=fs.readFileSync(new URL("../index.html",`file://${__filename}`),"utf8");
const script=[...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m=>m[1]).find(s=>s.includes('const el = id => document.getElementById("uia-inspect-"'));
class Node {
  constructor(){this.children=[];this.events={};this.attrs={};this.style={setProperty:(key,value)=>this.style[key]=value};this.scrolls=0}
  addEventListener(n,f){this.events[n]=f}
  fire(n){return this.events[n]?.()}
  append(...x){this.children.push(...x)}
  replaceChildren(){this.children=[]}
  setAttribute(n,v){this.attrs[n]=v}
  removeAttribute(n){delete this[n]}
  scrollIntoView(){this.scrolls++}
  close(){this.open=false;this.fire("close")}
  showModal(){this.open=true}
}
function fixture(api){
  const nodes={}, get=n=>nodes[n]??=new Node(), revoked=[], requests=[];
  const world={window:new Node(),screenRefreshButton:new Node(),ocrNotice:new Node(),token:"",atob,Uint8Array,Blob,
    document:{getElementById:get,createElement:()=>new Node(),createElementNS:()=>new Node()},
    URL:{createObjectURL:()=>"blob:fixture",revokeObjectURL:x=>revoked.push(x)},
    api:async (path,options)=>{requests.push(path);return api(path,options)},expireSession:()=>{}};
  world.window.matchMedia=()=>({matches:true});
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
  assert.equal(f.el("selection").textContent,"선택한 위치: #2");
  assert.equal(f.el("frame").scrolls,1);
  assert.equal(f.el("rows").children[1].children[0].children[0].attrs["aria-pressed"],"true");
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

test("unverified native main view shows a geometry map and offers only an explicit capture",async()=>{
  // 목적/방법: 미확인 범위에서 서버 캡처가 없던 모바일 화면을 재현하고,
  // 잘못 도착한 PNG도 자동으로 노출하지 않는다.
  const f=fixture(path=>path.includes("/names?")?
    {...example,name_scope:"main_unverified",names:[]}:{
      ...example,bounds:[4,2,1280,800],visual_ticket:"never used",self_open_ticket:"never used"});
  f.session("short");await f.el("button").fire("click");
  assert.equal(f.el("frame").hidden,false);
  assert.equal(f.el("frame").attrs["data-preview"],"geometry");
  assert.equal(f.el("image").hidden,true);
  assert.equal(f.el("image").src,undefined);
  assert.match(f.el("preview-note").textContent,/메인 화면을 확인하지 못해/);
  assert.equal(f.el("preview-button").hidden,false);
  assert.equal(f.requests.length,1);
  await f.el("preview-button").fire("click");
  assert.deepEqual(f.requests,["/v1/desktop/chat-send/accessibility/names?image=true","/v1/desktop/screenshot?accessibility_overlay=true"]);
  assert.equal(f.el("svg").attrs.viewBox,"0 0 1280 800");
  assert.equal(f.el("frame").attrs["data-preview"],"screenshot");
  assert.equal(f.el("image").hidden,false);
  assert.match(f.el("preview-note").textContent,/Name 원문은 조회하지 않으며/);
  assert.equal(f.el("rows").children[0].children[4].textContent,"원문 미조회");
  assert.equal(f.el("open").hidden,true);
  assert.equal(f.el("confirm-empty").hidden,true);
  assert.equal(f.el("preview-button").hidden,true);
});

test("failed read-only capture retains clearly labelled previous geometry, with zero image pixels",async()=>{
  const f=fixture(path=>{
    if(path.includes("/names?"))return {...example,name_scope:"main_unverified",png:undefined};
    throw Object.assign(Error(),{code:"accessibility_frame_changed"});
  });
  f.session("short");await f.el("button").fire("click");
  await f.el("preview-button").fire("click");
  assert.match(f.el("preview-note").textContent,/이전 조회의 위치도를/);
  assert.equal(f.el("rows").children.length,2);
  assert.equal(f.el("preview-button").disabled,false);
  assert.equal(f.el("image").src,undefined);
});

test("a failed image decode leaves the exact geometry map instead of a broken image",async()=>{
  const f=fixture(()=>example);
  f.session("short");await f.el("button").fire("click");
  f.el("image").fire("error");
  assert.equal(f.el("frame").attrs["data-preview"],"geometry");
  assert.equal(f.el("image").src,undefined);
  assert.equal(f.el("preview-button").hidden,false);
  assert.deepEqual(f.revoked,["blob:fixture"]);
});
