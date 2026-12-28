const test=require("node:test"), assert=require("node:assert/strict"), fs=require("node:fs"),vm=require("node:vm");
const html=fs.readFileSync(new URL("../../index.html",require("node:url").pathToFileURL(__filename)),"utf8");
class N{
  constructor(){this.events={};this.value="";this.checked=false;}
  addEventListener(key,handler){(this.events[key]??=[]).push(handler);}
  fire(key,event={preventDefault(){}}){
    const results=(this.events[key]||[]).map(handler=>handler(event));
    return results.length<=1?results[0]:Promise.all(results);
  }
  replaceChildren(){}
  removeAttribute(key){delete this[key];}
  showModal(){this.open=true;}
  close(){this.open=false;this.fire("close");}
  dispatchEvent(e){return this.fire(e.type,e);}
  reportValidity(){return true;}
}
function fixture(script,reply,pending=null) {
  const nodes={},get=id=>nodes[id]??=new N(),requests=[];
  const storage=new Map(pending?[["kakao-web-send-pending-v1",pending]]:[]);
  const world={window:new N(),Event:class{constructor(type){this.type=type;}},document:{getElementById:get},
    sessionStorage:{getItem:key=>storage.get(key)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)},
    crypto:{randomUUID:()=>"a7ce1884-351b-45ba-a884-d28668e7542f"},
    token:"fixture",api:async (path,options)=>{const body=options?.body?JSON.parse(options.body):null;requests.push({path,body});return reply(body);},
    kakaoLoginButton:get("kakao-login-button"),kakaoAccountInput:get("kakao-account"),
    kakaoPasswordInput:get("kakao-password"),kakaoLoginNotice:get("kakao-login-notice")};
  vm.runInNewContext(html.slice(html.indexOf("    // A deferred public-tab"),html.indexOf("    function supportedButton")),world);
  vm.runInNewContext(script,world);
  return {get,requests,window:world.window,storage};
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
test("only Open uses the typed room; an unsubmitted browser draft cannot send a native message",async()=>{
  // 목적/방법: 웹에 새 문구가 있을 때 실제 작성란 전송을 방지하고
  // 입력 성공과 명시적 전송을 분리한다. 폼 Enter는 여전히 보내지 않는다.
  const s=[...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(x=>x[1]).find(x=>x.includes('const key="kakao-web-send-pending-v1"'));
  const a=s.indexOf('    (() => {\n      const el = (id) => document.getElementById("web-chat-send-"');
  const f=fixture(s.slice(a),b=>({open:{state:"opened"},draft:{state:"draft_verified"},
    send:{state:"dispatched_unconfirmed"}})[b.action]);
  for(const id of ["open","read","archive","button"]){
    assert.equal(f.get("web-chat-send-"+id).disabled,false);
  }
  assert.equal(f.get("web-chat-send-draft").disabled,true);
  f.get("web-chat-send-form").fire("submit");assert.equal(f.requests.length,0);
  f.get("web-chat-send-room").value="정확한 방";
  f.get("web-chat-send-text").value="웹 입력칸에만 있는 초안";
  f.get("web-chat-send-text").fire("input");
  assert.equal(f.get("web-chat-send-draft").disabled,false);
  assert.equal(f.get("web-chat-send-button").disabled,true);
  await f.get("web-chat-send-button").fire("click");
  assert.equal(f.requests.length,0);
  assert.match(f.get("web-chat-send-status").textContent,/먼저 메시지 입력.*보내지 않았어요/);
  await f.get("web-chat-send-draft").fire("click");
  assert.match(f.get("web-chat-send-status").textContent,/아직 보내지 않았어요/);
  assert.deepEqual(f.requests.map(x=>x.body),[{action:"draft",text:"웹 입력칸에만 있는 초안"}]);
  assert.equal(f.get("web-chat-send-text").value,"");
  assert.equal(f.get("web-chat-send-button").disabled,false);
  await f.get("web-chat-send-button").fire("click");
  await f.get("web-chat-send-open").fire("click");
  assert.match(f.get("web-chat-send-status").textContent,/화면도 확인했어요/);
  assert.doesNotMatch(f.get("web-chat-send-status").textContent,/최대화/);
  assert.deepEqual(f.requests.map(x=>x.body),[
    {action:"draft",text:"웹 입력칸에만 있는 초안"},
    {action:"send",request_id:"a7ce1884-351b-45ba-a884-d28668e7542f"},
    {action:"open",name:"정확한 방"}
  ]);
  assert.ok(f.requests.every(r=>r.path.endsWith("/current-action")||r.path.endsWith("/current-action?deferred=true")));
  assert.doesNotMatch(html,/id="web-chat-send-attach"/);
});

test("native empty and value unavailable are shown separately; draft failure keeps unsent text blocked",async()=>{
  const s=[...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(x=>x[1]).find(x=>x.includes('const key="kakao-web-send-pending-v1"'));
  const a=s.indexOf('    (() => {\n      const el = (id) => document.getElementById("web-chat-send-"');
  let error="current_draft_unverified_empty";
  const f=fixture(s.slice(a),()=>{throw Object.assign(Error("fixture"),{code:error});});
  await f.get("web-chat-send-button").fire("click");
  assert.match(f.get("web-chat-send-status").textContent,/실제 카카오톡 작성란이 비어/);
  assert.equal(f.get("web-chat-send-button").disabled,false);
  error="current_draft_unverified_value_unavailable";
  await f.get("web-chat-send-button").fire("click");
  assert.match(f.get("web-chat-send-status").textContent,/UIA에서 실제 작성란의 값을 확인하지 못했어요/);
  f.get("web-chat-send-text").value="합성 새 문구";
  f.get("web-chat-send-text").fire("input");
  assert.match(f.get("web-chat-send-draft-state").textContent,/먼저 메시지 입력/);
  error="hybrid_composer_not_empty";
  await f.get("web-chat-send-draft").fire("click");
  assert.match(f.get("web-chat-send-status").textContent,/덮어쓰지 않았어요/);
  assert.equal(f.get("web-chat-send-text").value,"합성 새 문구");
  assert.equal(f.get("web-chat-send-button").disabled,true);
  const before=f.requests.length;
  await f.get("web-chat-send-button").fire("click");
  assert.equal(f.requests.length,before);
});

test("missing pending ID requires explicit recovery and no typing or send before verified response",async()=>{
  const s=[...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(x=>x[1]).find(x=>x.includes('const key="kakao-web-send-pending-v1"'));
  const a=s.indexOf('    (() => {\n      const el = (id) => document.getElementById("web-chat-send-"');
  const prior="11111111-1111-4111-8111-111111111111",key="kakao-web-send-pending-v1";
  for(const state of ["exact","empty"]){
    const f=fixture(s.slice(a),packet=>{
      if(packet===null)throw Object.assign(Error("missing"),{code:"request_not_found"});
      if(packet.confirmed_before_dispatch)return {state:"pending_recovered",draft_state:state,delivery_verified:false};
      if(packet.action==="draft")return {state:"draft_verified"};
      if(packet.action==="send")return {state:"dispatched_unconfirmed"};
      assert.fail("unexpected operation");
    },prior);
    const e=id=>f.get("web-chat-send-"+id);
    assert.equal(e("button").disabled,true);
    await e("status-button").fire("click");
    assert.equal(e("recovery").hidden,false);
    assert.equal(e("button").disabled,true);
    assert.equal(f.storage.get(key),prior);
    e("room").value="synthetic-room";e("text").value="synthetic new draft";
    e("room").fire("input");e("text").fire("input");
    await e("recovery-button").fire("click");
    await e("draft").fire("click");
    await e("button").fire("click");
    assert.equal(f.requests.length,1);
    e("recovery-agree").checked=true;e("recovery-agree").fire("change");
    assert.equal(e("recovery-button").disabled,false);
    await e("recovery-button").fire("click");
    assert.deepEqual(f.requests[1],{path:"/v1/desktop/chat-send/recover-pending",body:{
      request_id:prior,name:"synthetic-room",text:"synthetic new draft",confirmed_before_dispatch:true}});
    assert.equal(f.storage.has(key),false);
    assert.equal(e("recovery").hidden,true);
    assert.match(e("status").textContent,/아직 보내지 않았어요/);
    assert.equal(f.requests.length,2);
    if(state==="empty"){
      assert.equal(e("text").value,"synthetic new draft");
      assert.equal(e("button").disabled,true);
      await e("draft").fire("click");
      assert.deepEqual(f.requests[2].body,{action:"draft",text:"synthetic new draft"});
    }
    assert.equal(e("text").value,"");
    assert.equal(e("button").disabled,false);
    await e("button").fire("click");
    assert.equal(f.requests.at(-1).body.action,"send");
    assert.notEqual(f.requests.at(-1).body.request_id,prior);
  }
});

test("unknown attempt or recovery failure never clears the pending ID",async()=>{
  const s=[...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(x=>x[1]).find(x=>x.includes('const key="kakao-web-send-pending-v1"'));
  const a=s.indexOf('    (() => {\n      const el = (id) => document.getElementById("web-chat-send-"');
  const prior="11111111-1111-4111-8111-111111111111",key="kakao-web-send-pending-v1";
  for(const missing of [false,true]){
    const f=fixture(s.slice(a),packet=>{
      if(packet===null&&!missing)return {state:"dispatch_unknown",delivery_verified:false};
      if(packet===null)throw Object.assign(Error("missing"),{code:"request_not_found"});
      throw Object.assign(Error("attempted"),{code:"pending_send_outcome_unknown"});
    },prior);
    const e=id=>f.get("web-chat-send-"+id);
    await e("status-button").fire("click");
    assert.equal(e("recovery").hidden,!missing);
    e("room").value="synthetic-room";e("text").value="synthetic";
    e("recovery-agree").checked=true;
    await e("recovery-button").fire("click");
    assert.equal(f.requests.length,missing?2:1);
    assert.equal(f.storage.get(key),prior);
    assert.equal(e("button").disabled,true);
  }
});
test("an opened but unpainted room is not reported as a successful render",async()=>{
  const s=[...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(x=>x[1]).find(x=>x.includes('const key="kakao-web-send-pending-v1"'));
  const a=s.indexOf('    (() => {\n      const el = (id) => document.getElementById("web-chat-send-"');
  const f=fixture(s.slice(a),()=>({state:"opened_render_unconfirmed",reason:"content_unverified"}));
  await f.get("web-chat-send-open").fire("click");
  assert.match(f.get("web-chat-send-status").textContent,/열었지만 화면이 표시됐는지 확인하지 못했어요/);
  assert.deepEqual(f.requests.map(item=>item.body),[{action:"open"}]);
});

test("window button labels follow confirmed status and retain the mode after failed transitions",async()=>{
  // 목적/방법: 이미 최대화된 창, 복원 실패, 이미 복원된 창, 최대화 실패를 양쪽 버튼에서 검증한다.
  const start=html.indexOf('    (() => {\n      const button=document.getElementById("web-chat-send-maximize");');
  const script=html.slice(start,html.indexOf('    ocrButton.addEventListener',start));
  const replies=[
    {state:"observed",mode:"maximized"},
    {state:"blocked",mode:"maximized",reason:"window_restore_not_applied"},
    {state:"unchanged",mode:"normal"},
    {state:"blocked",mode:"normal",reason:"window_maximize_not_applied"},
    {state:"changed",mode:"maximized"}
  ];
  const f=fixture(script,()=>replies.shift());
  f.window.fire("kakao-chat-session");
  await new Promise(resolve=>setImmediate(resolve));
  const one=f.get("web-chat-send-maximize"), two=one;
  assert.equal(one.textContent,"카카오톡 창 복원");
  await two.fire("click");
  assert.equal(one.textContent,"카카오톡 창 복원");
  assert.match(f.get("web-chat-window-status").textContent,/줄어들지 않았어요/);
  await one.fire("click");
  assert.equal(two.textContent,"카카오톡 창 최대화");
  await two.fire("click");
  assert.equal(two.textContent,"카카오톡 창 최대화");
  assert.match(f.get("web-chat-window-status").textContent,/최대화되지 않았어요/);
  await one.fire("click");
  assert.equal(two.textContent,"카카오톡 창 복원");
  assert.deepEqual(f.requests.map(r=>r.body),[null,{action:"restore"},{action:"restore"},{action:"maximize"},{action:"maximize"}]);
});


test("close is explicit and independent of maximizing",async()=>{
  const start=html.indexOf('    (() => {\n      const button=document.getElementById("web-chat-send-maximize");');
  const script=html.slice(start,html.indexOf('    ocrButton.addEventListener',start));
  const f=fixture(script,()=>({state:"closed"}));
  assert.equal(f.requests.length,0);
  await f.get("web-chat-close-window").fire("click");
  assert.deepEqual(f.requests,[{path:"/v1/desktop/chat-send/close-active",body:null}]);
  assert.match(f.get("web-chat-window-status").textContent,/창을 닫았어요/);
});

test("open receipt distinguishes actual resized dimensions from fresh bubble paint",async()=>{
  const s=[...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(x=>x[1]).find(x=>x.includes('const key="kakao-web-send-pending-v1"'));
  const a=s.indexOf('    (() => {\n      const el = (id) => document.getElementById("web-chat-send-"');
  const replies=[
    {state:"opened_render_unconfirmed",redraw:{resize_confirmed:true,before:[380,640],after:[1280,800],count:0,reason:"flat_blue"}},
    {state:"opened",redraw:{resize_confirmed:true,before:[1280,800],after:[380,640],count:3,reason:"detected_shapes"}}
  ];
  const f=fixture(s.slice(a),()=>replies.shift());
  await f.get("web-chat-send-open").fire("click");
  assert.match(f.get("web-chat-send-status").textContent,/크기 변경 380×640 → 1280×800/);
  assert.match(f.get("web-chat-send-status").textContent,/파란 배경만/);
  await f.get("web-chat-send-open").fire("click");
  assert.match(f.get("web-chat-send-status").textContent,/크기 변경 1280×800 → 380×640/);
  assert.match(f.get("web-chat-send-status").textContent,/말풍선 윤곽 3개 확인/);
  assert.equal(f.requests.length,2);
});


test("composer OCR only reports a visual match and never sends or replays",async()=>{
  const s=[...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(x=>x[1]).find(x=>x.includes('const key="kakao-web-send-pending-v1"'));
  const a=s.indexOf('    (() => {\n      const el = (id) => document.getElementById("web-chat-send-"');
  const text="일반 메시지??",room="합성방";
  const preview=stage=>({state:"preview",stage,target:"current",room_name:room,test_text:text,ticket:stage+"-proof",png:"aGVsbG8=",history_state:"complete"});
  let drafts=0;
  const f=fixture(s.slice(a),b=>{
    if(b.action==="draft"&&drafts++===0)return preview("draft");
    if(b.action==="draft")return {state:"draft_attempted",input_dispatch:"keys_attempted",value_verification:"unavailable",composer_ocr:"match",send_dispatched:false};
    throw new Error("unexpected action");
  });
  f.get("web-chat-send-text").value=text;
  await f.get("web-chat-send-draft").fire("click");
  assert.equal(f.requests.length,1);
  assert.equal(f.get("current-caret-dialog").open,true);
  assert.equal(f.get("current-caret-confirm").disabled,true);
  f.get("current-caret-image").fire("load");
  f.get("current-caret-agree").checked=true;
  f.get("current-caret-agree").fire("change");
  await f.get("current-caret-confirm").fire("click");
  assert.match(f.get("web-chat-send-status").textContent,/작성란 OCR이 입력 문구와 일치.*UIA 원문은 확인되지/);
  await f.get("current-caret-confirm").fire("click");
  assert.deepEqual(f.requests.map(x=>x.body.action),["draft","draft"]);
});

test("ordinary draft offers a one-use current-room review when Value is absent",async()=>{
  const s=[...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(x=>x[1]).find(x=>x.includes('const key="kakao-web-send-pending-v1"'));
  const a=s.indexOf('    (() => {\n      const el = (id) => document.getElementById("web-chat-send-"');
  const text="일반 메시지??",room="합성방";
  const preview=stage=>({state:"preview",stage,target:"current",room_name:room,test_text:text,ticket:stage+"-proof",png:"aGVsbG8=",history_state:"complete"});
  let drafts=0;
  const f=fixture(s.slice(a),b=>{
    if(b.action==="draft"&&drafts++===0)return preview("draft");
    if(b.action==="draft")return {state:"draft_attempted",input_dispatch:"keys_attempted",value_verification:"provider_unavailable_before_input",send_dispatched:false};
    if(b.action==="preview_send")return preview("send");
    if(b.action==="send")return {state:"outgoing_bubble_verified"};
  });
  f.get("web-chat-send-text").value=text;
  await f.get("web-chat-send-draft").fire("click");
  assert.equal(f.requests.length,1);
  assert.equal(f.get("current-caret-dialog").open,true);
  assert.equal(f.get("current-caret-confirm").disabled,true);
  f.get("current-caret-image").fire("load");
  f.get("current-caret-agree").checked=true;
  f.get("current-caret-agree").fire("change");
  await f.get("current-caret-confirm").fire("click");
  assert.equal(f.requests.length,2);
  assert.deepEqual(f.requests[1].body,{action:"draft",ticket:"draft-proof",confirmed:true,identity_confirmed:true});
  assert.equal(f.requests[1].path,"/v1/desktop/chat-send/current-caret-review?deferred=true");
  assert.match(f.get("web-chat-send-status").textContent,/키 입력을 한 번 실행.*아직 보내지.*UIA가 작성란 값을 제공하지 않아/);
  assert.doesNotMatch(f.get("web-chat-send-status").textContent,/정확한 메시지가 입력됐/);
  await f.get("current-caret-confirm").fire("click");
  assert.equal(f.requests.length,2);
  await f.get("web-chat-send-button").fire("click");
  assert.deepEqual(f.requests[2].body,{action:"preview_send"});
  assert.equal(f.get("current-caret-confirm").disabled,true);
  f.get("current-caret-image").fire("load");
  f.get("current-caret-agree").checked=true;
  f.get("current-caret-agree").fire("change");
  await f.get("current-caret-confirm").fire("click");
  assert.equal(f.requests.length,4);
  assert.equal(f.requests[3].path,"/v1/desktop/chat-send/current-caret-review");
  assert.deepEqual(f.requests[3].body,{action:"send",ticket:"send-proof",confirmed:true,identity_confirmed:true,request_id:"a7ce1884-351b-45ba-a884-d28668e7542f"});
  assert.match(f.get("web-chat-send-status").textContent,/새로 보낸 말풍선/);
});

test("lost reviewed-draft job response never repeats native input or implies send",async()=>{
  const script=[...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(x=>x[1]).find(x=>x.includes('const key="kakao-web-send-pending-v1"'));
  const a=script.indexOf('    (() => {\n      const el = (id) => document.getElementById("web-chat-send-"');
  let first=true;
  const f=fixture(script.slice(a),b=>{
    if(first){first=false;return {state:"preview",stage:"draft",target:"current",room_name:"합성방",
      test_text:"합성 문구",ticket:"one-use-fixture",png:"aGVsbG8="};}
    throw Object.assign(Error("response lost"),{code:"service_unavailable"});
  });
  f.get("web-chat-send-text").value="합성 문구";
  await f.get("web-chat-send-draft").fire("click");
  f.get("current-caret-image").fire("load");
  f.get("current-caret-agree").checked=true;
  f.get("current-caret-agree").fire("change");
  await f.get("current-caret-confirm").fire("click");
  assert.match(f.get("web-chat-send-status").textContent,/입력 응답을 확인하지 못했어요.*작성란부터 확인.*전송하지는 않았어요.*다시 입력하지/);
  await f.get("current-caret-confirm").fire("click");
  assert.equal(f.requests.length,2);
  assert.equal(f.requests[1].path,"/v1/desktop/chat-send/current-caret-review?deferred=true");
});
