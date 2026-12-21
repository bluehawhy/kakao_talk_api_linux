const test=require("node:test"), assert=require("node:assert/strict"), fs=require("node:fs"),vm=require("node:vm");
const html=fs.readFileSync(new URL("../index.html",`file://${__filename}`),"utf8");
class N{
  constructor(){this.events={};this.value="";this.checked=false;}
  addEventListener(key,handler){this.events[key]=handler;}
  fire(key,event={preventDefault(){}}){return this.events[key]?.(event);}
  replaceChildren(){}
  reportValidity(){return true;}
}
function fixture(script,reply) {
  const nodes={},get=id=>nodes[id]??=new N(),requests=[];
  const world={window:new N(),document:{getElementById:get},
    sessionStorage:{getItem:()=>null,setItem(){},removeItem(){}},
    crypto:{randomUUID:()=>"a7ce1884-351b-45ba-a884-d28668e7542f"},
    token:"fixture",api:async (path,options)=>{const body=JSON.parse(options.body);requests.push({path,body});return reply(body);},
    kakaoLoginButton:get("kakao-login-button"),kakaoAccountInput:get("kakao-account"),
    kakaoPasswordInput:get("kakao-password"),kakaoLoginNotice:get("kakao-login-notice")};
  vm.runInNewContext(script,world);
  return {get,requests};
}
test("login fields use three disjoint actions and Enter does not submit",async()=>{
  // 목적/방법: 각 버튼의 정확한 요청 본문과 비밀번호 입력 후에도 명시적 클릭 없이는 미제출임을 확인한다.
  const a=html.indexOf('    (() => {\n      const form=document.getElementById("kakao-login-form")');
  const f=fixture(html.slice(a,html.indexOf('    installButton.addEventListener',a)),b=>({
    account:{state:"account_entered",ticket:"account-ticket"},
    password:{state:"password_entered",ticket:"password-ticket"},submit:{state:"submitted_unconfirmed"}
  })[b.action]);
  f.get("kakao-account").value="a@example.invalid";
  f.get("kakao-password").value="b";
  f.get("kakao-login-form").fire("submit");assert.equal(f.requests.length,0);
  await f.get("kakao-login-account-step").fire("click");
  await f.get("kakao-login-password-step").fire("click");
  assert.deepEqual(f.requests.map(x=>x.body),[
    {action:"account",username:"a@example.invalid"},{action:"password",ticket:"account-ticket",password:"b"}
  ]);
  assert.equal(f.get("kakao-password").value,"");
  assert.match(f.get("kakao-login-notice").textContent,/누르지 않았어요/);
  await f.get("kakao-login-button").fire("click");
  assert.deepEqual(f.requests[2].body,{action:"submit",ticket:"password-ticket",username:"a@example.invalid"});
});
test("chat open and draft never issue the send request",async()=>{
  // 목적/방법: 창 열기·초안 입력과 별개로 전송 버튼을 눌러야 전송 요청이 발생한다.
  const s=[...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(x=>x[1]).find(x=>x.includes('const key="kakao-web-send-pending-v1"'));
  const a=s.indexOf('    (() => {\n      const el = (id) => document.getElementById("web-chat-send-"');
  const f=fixture(s.slice(a),b=>({
    open:{state:"opened",ticket:"room-ticket",room_name:"테스트방"},
    draft:{state:"draft_verified",ticket:"draft-ticket"},
    send:{state:"dispatched_unconfirmed"}
  })[b.action]);
  f.get("web-chat-send-room").value="테스트방";
  f.get("web-chat-send-text").value="보내기 전까지 초안";
  f.get("web-chat-send-form").fire("submit");assert.equal(f.requests.length,0);
  await f.get("web-chat-send-open").fire("click");
  await f.get("web-chat-send-draft").fire("click");
  assert.deepEqual(f.requests.map(x=>x.body.action),["open","draft"]);
  assert.equal(f.requests[0].body.text,undefined);
  assert.match(f.get("web-chat-send-status").textContent,/아직 보내지 않았어요/);
  await f.get("web-chat-send-button").fire("click");
  assert.equal(f.requests[2].body.action,"send");
  assert.equal(f.requests[2].body.ticket,"draft-ticket");
});

test("maximize submits only the opened room ticket and retains the draft step",async()=>{
  // 목적/방법: 최대화에서는 메시지나 전송 ID를 보내지 않고 열린 채팅창 단계만 유지한다.
  const s=[...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m=>m[1]).find(v=>v.includes('const key="kakao-web-send-pending-v1"'));
  const a=s.indexOf('    (() => {\n      const el = (id) => document.getElementById("web-chat-send-"');
  const f=fixture(s.slice(a),b=>({open:{state:"opened",ticket:"room-ticket",room_name:"테스트방"},maximize:{state:"maximized"}})[b.action]);
  f.get("web-chat-send-room").value="테스트방";
  f.get("web-chat-send-text").value="보내지 않는 문구";
  await f.get("web-chat-send-maximize").fire("click");
  assert.equal(f.requests.length,0);
  await f.get("web-chat-send-open").fire("click");
  await f.get("web-chat-send-maximize").fire("click");
  assert.deepEqual(f.requests[1].body,{action:"maximize",ticket:"room-ticket"});
  assert.equal(f.get("web-chat-send-draft").disabled,false);
  assert.equal(f.get("web-chat-send-button").disabled,true);
});
