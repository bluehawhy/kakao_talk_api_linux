const test=require("node:test"),assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const html=fs.readFileSync(new URL("../index.html",`file://${__filename}`),"utf8");
const script=[...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m=>m[1]).find(s=>s.includes('document.getElementById("history-"'));
class Node {
  constructor(){this.children=[];this.events={};this.value="";}
  addEventListener(n,f){this.events[n]=f}
  fire(n,event={preventDefault(){}}){return this.events[n]?.(event)}
  replaceChildren(){this.children=[]}
  append(item){this.children.push(item)}
  get childElementCount(){return this.children.length}
  reportValidity(){return !!this.value||true}
}
function fixture(api){
  const nodes={},get=n=>nodes[n]??=new Node(),calls=[],timers=[];
  const world={token:"",window:new Node(),document:{getElementById:get,createElement:()=>new Node()},
    crypto:{randomUUID:()=>"11111111-1111-4111-8111-111111111111"},
    setTimeout:f=>{timers.push(f);return timers.length},clearTimeout:()=>{},
    api:async(path,options)=>{calls.push({path,options});return api(path,options)},
    expireSession:()=>{world.token="";world.window.fire("kakao-chat-session")}};
  vm.runInNewContext(script,world);
  return {calls,timers,node:n=>get("history-"+n),session:t=>{world.token=t;world.window.fire("kakao-chat-session")}};
}
test("screen login and page load are not implicit history sync",async()=>{
  // 목적/방법: 웹 초기화/로그인/저장 조회만으로는 서버 캡처가 발생하지 않아야 한다.
  const f=fixture(()=>({items:[{text:"저장본문",ocr_confidence:99}]}));
  assert.equal(f.node("sync").disabled,true);assert.equal(f.calls.length,0);
  f.session("token");assert.equal(f.calls.length,0);
  f.node("room").value="테스트방";await f.node("latest").fire("click");
  assert.deepEqual(f.calls.map(x=>x.path),["/v1/desktop/chat-history/latest"]);
  assert.equal(f.node("results").children[0].textContent,"저장본문 · OCR 99%");
});
test("explicit button syncs one request and polls same receipt without issuing duplicate POST",async()=>{
  // 목적/방법: 이름과 UUID를 명시한 요청 1회, 응답 상태만 폴링, 저장 개수 표시.
  const replies=[{state:"running"},{state:"running"},{state:"complete",mode:"fallback_gap",saved:10}];
  const f=fixture(()=>replies.shift());f.session("token");f.node("room").value="테스트방";
  await f.node("form").fire("submit");
  assert.equal(f.node("sync").disabled,true);
  await f.timers[0]();
  assert.deepEqual(f.calls.map(x=>x.path),["/v1/desktop/chat-history/sync","/v1/desktop/chat-history/11111111-1111-4111-8111-111111111111","/v1/desktop/chat-history/11111111-1111-4111-8111-111111111111"]);
  assert.deepEqual(JSON.parse(f.calls[0].options.body),{name:"테스트방",request_id:"11111111-1111-4111-8111-111111111111",confirm_read:true});
  assert.match(f.node("status").textContent,/10개 추가/);
});
test("logout clears data and ignores late archive response",async()=>{
  // 목적/방법: 인증이 종료되면 DB 본문이 늦게 도착해도 화면에 추가하지 않는다.
  let respond;const f=fixture(()=>new Promise(r=>respond=r));
  f.session("token");f.node("room").value="테스트방";const pending=f.node("latest").fire("click");
  f.session("");respond({items:[{text:"private",ocr_confidence:99}]});
  await pending;assert.equal(f.node("results").children.length,0);assert.equal(f.node("sync").disabled,true);
});
