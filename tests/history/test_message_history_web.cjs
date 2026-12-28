const test=require("node:test"),assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const html=fs.readFileSync(new URL("../../index.html",require("node:url").pathToFileURL(__filename)),"utf8");
const messageNormalizer=html.slice(html.indexOf("    // Shared chat message normalization:"),html.indexOf("    // End shared chat message normalization."));
const composed=[...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m=>m[1]).find(s=>s.includes('const key="kakao-web-send-pending-v1"'));
const script=composed.slice(composed.indexOf('    (() => {\n      const el = (id) => document.getElementById("web-chat-send-"'));
class Node {
  constructor(){this.children=[];this.events={};this.value="";}
  addEventListener(n,f){(this.events[n]??=[]).push(f)}
  fire(n,event={preventDefault(){}}){
    // Like the browser, keep independent listeners for session cleanup.
    const handlers=(this.events[n]||[]).map(f=>f(event));
    return handlers.length<=1?handlers[0]:Promise.all(handlers);
  }
  replaceChildren(){this.children=[]}
  append(item){this.children.push(item)}
}
function fixture(api){
  const nodes={},get=n=>nodes[n]??=new Node(),calls=[],events=[];
  const world={token:"",window:new Node(),document:{getElementById:get,createElement:()=>new Node()},
    Event:class {constructor(type){this.type=type;}},
    sessionStorage:{getItem:()=>null,setItem(){},removeItem(){}},
    crypto:{randomUUID:()=>"11111111-1111-4111-8111-111111111111"},
    setTimeout:f=>queueMicrotask(f),
    api:async(path,options)=>{const body=options?.body?JSON.parse(options.body):null;calls.push({path,body});return api(path,body)},
    expireSession:()=>{world.token="";world.window.fire("kakao-chat-session")}};
  world.window.dispatchEvent=event=>{events.push(event.type);return world.window.fire(event.type,event);};
  vm.runInNewContext(messageNormalizer+script,world);
  return {calls,events,node:n=>get("web-chat-send-"+n),session:t=>{world.token=t;world.window.fire("kakao-chat-session")}};
}
test("archive is independent and connection does not auto-read",async()=>{
  // 목적/방법: 연결 직후 이름이나 티켓 없이 저장 결과 버튼을 실행할 수 있다.
  const f=fixture(()=>({state:"archive",items:[{text:"저장 본문"}]}));
  f.session("token");assert.equal(f.calls.length,0);
  await f.node("archive").fire("click");
  assert.deepEqual(f.calls.map(x=>x.body),[{action:"archive"}]);
  assert.equal(f.node("read-results").children[0].textContent,"저장 본문");
});
test("explicit bubble read polls the same request without fetching another active room",async()=>{
  // 목적/방법: 읽기를 첫 동작으로 실행하고 완료 후 현재 창을 다시 조회하지 않는다.
  const f=fixture((p,b)=>b?.action==="read"?{state:"running"}:{state:"complete",saved:1});
  f.session("token");await f.node("read").fire("click");
  assert.deepEqual(f.calls.map(x=>x.body),[
    {action:"read",request_id:"11111111-1111-4111-8111-111111111111"},null
  ]);
  assert.match(f.node("status").textContent,/새로 저장 1개/);
  assert.deepEqual(f.events,["kakao-chat-window-changed"]);
});
test("logout clears data and ignores late archive response",async()=>{
  // 목적/방법: 인증 종료 후 늦게 응답한 본문이 표시되지 않는다.
  let respond;const f=fixture(()=>new Promise(r=>respond=r));
  f.session("token");
  const pending=f.node("archive").fire("click");
  f.session("");respond({state:"archive",items:[{text:"private"}]});
  await pending;assert.equal(f.node("read-results").children.length,0);assert.equal(f.node("read").disabled,true);
});


test("blue render still unavailable explicitly says nothing was saved",async()=>{
  // 목적/방법: 복원 실패 결과를 성공 0건으로 표시하지 않고 창 상태를 다시 알린다.
  const f=fixture((p,b)=>b?.action==="read"?{state:"running"}:
    {state:"blocked",reason:"history_blue_render_unverified"});
  f.session("token");await f.node("read").fire("click");
  assert.match(f.node("status").textContent,/창을 복원한 뒤에도.*저장하지 않았어요/);
  assert.deepEqual(f.events,["kakao-chat-window-changed"]);
});

test("changed region and ambiguous wheel failures explain why nothing was saved",async()=>{
  // 목적/방법: 실제 말풍선 읽기 완료 확인에서만 오류를 표시하고 새 읽기를 재호출하지 않는다.
  const reasons={
    history_region_changed:/말풍선 화면이 바뀌어.*이번 요청에서 저장한 메시지는 없어요/,
    history_scroll_unconfirmed:/스크롤이 끝났는지 확인되지 않아 다시 실행하지 않았어요.*이번 요청에서 저장한 메시지는 없어요/
  };
  for(const [reason,message] of Object.entries(reasons)){
    let reads=0;
    const f=fixture((p,b)=>{
      if(b?.action==="read"){reads++;return {state:"running"};}
      return {state:"blocked",reason};
    });
    f.session("token");await f.node("read").fire("click");
    assert.match(f.node("status").textContent,message);
    assert.equal(reads,1);
  }
});
