const test=require("node:test"), assert=require("node:assert/strict"), fs=require("node:fs"),vm=require("node:vm");
const html=fs.readFileSync(new URL("../index.html",`file://${__filename}`),"utf8");
const start=html.indexOf('    (() => {\n      const name=document.getElementById("web-active-chat-room");');
const end=html.indexOf('    (() => {\n      const el = (id) => document.getElementById("web-chat-send-"',start);
const script=html.slice(start,end);
test("the search field mirrors the active room without overwriting typed searches",async()=>{
  const status={textContent:""}, handlers={},requests=[];
  const field={value:"",addEventListener:(k,f)=>handlers[k]=f};
  let interval,response={state:"open",room_name:"새 채팅방🩷"};
  const world={token:"",window:{addEventListener:(k,f)=>handlers[k]=f},
    document:{getElementById:id=>id==="web-active-chat-room"?status:field,addEventListener:(k,f)=>handlers[k]=f},
    setInterval:f=>interval=f,api:async(...args)=>{requests.push(args);return response;}};
  vm.runInNewContext(script,world);
  await interval();
  assert.equal(requests.length,0);
  world.token="viewer";handlers["kakao-chat-session"]();
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(field.value,"새 채팅방🩷");
  field.value="다른 방 검색";handlers.input();
  await interval();assert.equal(field.value,"다른 방 검색");
  response={state:"none"};handlers["kakao-chat-window-closed"]();
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(field.value,"");
  assert.ok(requests.every(r=>r.length===1&&r[0]==="/v1/desktop/chat-send/current-room"));
  assert.doesNotMatch(html,/id="web-active-chat-check"|id="kakao-window-maximize"|id="kakao-window-close"/);
  assert.equal((html.match(/id="fullscreen"/g)||[]).length,1);
});
