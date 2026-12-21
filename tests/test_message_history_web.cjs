const test=require("node:test"),assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const html=fs.readFileSync(new URL("../index.html",`file://${__filename}`),"utf8");
const composed=[...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m=>m[1]).find(s=>s.includes('const key="kakao-web-send-pending-v1"'));
const script=composed.slice(composed.indexOf('    (() => {\n      const el = (id) => document.getElementById("web-chat-send-"'));
class Node {
  constructor(){this.children=[];this.events={};this.value="";}
  addEventListener(n,f){this.events[n]=f}
  fire(n,event={preventDefault(){}}){return this.events[n]?.(event)}
  replaceChildren(){this.children=[]}
  append(item){this.children.push(item)}
}
function fixture(api){
  const nodes={},get=n=>nodes[n]??=new Node(),calls=[];
  const world={token:"",window:new Node(),document:{getElementById:get,createElement:()=>new Node()},
    sessionStorage:{getItem:()=>null,setItem(){},removeItem(){}},
    crypto:{randomUUID:()=>"11111111-1111-4111-8111-111111111111"},
    setTimeout:f=>queueMicrotask(f),
    api:async(path,options)=>{const body=options?.body?JSON.parse(options.body):null;calls.push({path,body});return api(path,body)},
    expireSession:()=>{world.token="";world.window.fire("kakao-chat-session")}};
  vm.runInNewContext(script,world);
  return {calls,node:n=>get("web-chat-send-"+n),session:t=>{world.token=t;world.window.fire("kakao-chat-session")}};
}
const opened={state:"opened",room_name:"확인한 방",ticket:"room-ticket-fixture"};
test("login does not read and open-room archive request never contains name",async()=>{
  // 목적/방법: 화면 연결만으로 읽지 않고, 선택 후 저장 결과는 티켓으로만 조회한다.
  const f=fixture((path,b)=>b.action==="open"?opened:{state:"archive",items:[{text:"저장 본문"}]});
  f.session("token");assert.equal(f.calls.length,0);
  await f.node("archive").fire("click");assert.equal(f.calls.length,0);
  f.node("room").value="확인한 방";await f.node("open").fire("click");
  f.node("room").value="입력창에만 있는 다른 방";
  await f.node("archive").fire("click");
  assert.deepEqual(f.calls.map(x=>x.body),[
    {action:"open",name:"확인한 방",uia_only:undefined},
    {action:"archive",ticket:"room-ticket-fixture"}
  ].map(x=>JSON.parse(JSON.stringify(x))));
  assert.equal(f.node("current").textContent,"현재 채팅방: 확인한 방");
  assert.equal(f.node("read-results").children[0].textContent,"저장 본문");
});
test("explicit bubble read stays bound to the current chat and polls once per status",async()=>{
  // 목적/방법: 화면에서 이미 연 방을 선택해 이름 없이 한 번 읽고, 진행상태와 같은 방의 저장 결과만 본다.
  const f=fixture((p,b)=>b?.action==="attach"?opened:b?.action==="read"?{state:"running"}:
    b?.action==="archive"?{state:"archive",items:[{text:"새로 읽은 본문"}]}:{state:"complete",saved:1});
  f.session("token");await f.node("attach").fire("click");
  await f.node("read").fire("click");
  assert.deepEqual(f.calls.map(x=>x.body),[
    {action:"attach"},{action:"read",ticket:"room-ticket-fixture",request_id:"11111111-1111-4111-8111-111111111111",confirm_read:true},
    null,{action:"archive",ticket:"room-ticket-fixture"}
  ]);
  assert.match(f.node("status").textContent,/새로 저장 1개/);
});
test("logout clears data and ignores late archive response",async()=>{
  // 목적/방법: 인증 종료 후 늦게 응답한 본문이 표시되지 않는다.
  let respond;const f=fixture((p,b)=>b.action==="attach"?opened:new Promise(r=>respond=r));
  f.session("token");await f.node("attach").fire("click");
  const pending=f.node("archive").fire("click");
  f.session("");respond({state:"archive",items:[{text:"private"}]});
  await pending;assert.equal(f.node("read-results").children.length,0);assert.equal(f.node("read").disabled,true);
});
