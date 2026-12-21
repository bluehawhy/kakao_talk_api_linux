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
test("send, draft, maximize and open work independently without naming a recipient",async()=>{
  // 목적/방법: 로그인 직후 전송을 먼저 요청하고, 폼 Enter나 다른 작업이 메시지를 보내지 않는지 검증한다.
  const s=[...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(x=>x[1]).find(x=>x.includes('const key="kakao-web-send-pending-v1"'));
  const a=s.indexOf('    (() => {\n      const el = (id) => document.getElementById("web-chat-send-"');
  const f=fixture(s.slice(a),b=>({open:{state:"opened"},draft:{state:"draft_verified"},
    send:{state:"dispatched_unconfirmed"},maximize:{state:"maximized"}})[b.action]);
  for(const id of ["open","read","archive","draft","button","maximize"]){
    assert.equal(f.get("web-chat-send-"+id).disabled,false);
  }
  f.get("web-chat-send-form").fire("submit");assert.equal(f.requests.length,0);
  f.get("web-chat-send-text").value="웹 입력칸에만 있는 초안";
  await f.get("web-chat-send-button").fire("click");
  await f.get("web-chat-send-draft").fire("click");
  assert.match(f.get("web-chat-send-status").textContent,/아직 보내지 않았어요/);
  await f.get("web-chat-send-maximize").fire("click");
  await f.get("web-chat-send-open").fire("click");
  assert.deepEqual(f.requests.map(x=>x.body),[
    {action:"send",request_id:"a7ce1884-351b-45ba-a884-d28668e7542f"},
    {action:"draft",text:"웹 입력칸에만 있는 초안"},
    {action:"maximize"},{action:"open"}
  ]);
  assert.ok(f.requests.every(r=>r.path.endsWith("/current-action")));
  assert.doesNotMatch(html,/id="web-chat-send-room"|id="web-chat-send-attach"/);
});
