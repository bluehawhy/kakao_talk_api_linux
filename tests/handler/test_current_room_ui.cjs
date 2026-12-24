const test=require("node:test"), assert=require("node:assert/strict"), fs=require("node:fs"),vm=require("node:vm");
const html=fs.readFileSync(new URL("../../index.html",require("node:url").pathToFileURL(__filename)),"utf8");
const start=html.indexOf('    (() => {\n      const name=document.getElementById("web-active-chat-room");');
const end=html.indexOf('    (() => {\n      const el = (id) => document.getElementById("web-chat-send-"',start);
const script=html.slice(start,end);

function fixture(){
  let hidden=true,interval,response={state:"open",room_name:"실제로 열린 방 A"};
  const status={textContent:"",classList:{toggle:(name,v)=>{assert.equal(name,"sr-only");hidden=v;}}};
  const handlers={},requests=[];
  const field={value:"",addEventListener:(k,f)=>handlers[k]=f};
  const world={token:"",window:{addEventListener:(k,f)=>handlers[k]=f},
    document:{getElementById:id=>id==="web-active-chat-room"?status:field,addEventListener:(k,f)=>handlers[k]=f},
    setInterval:f=>interval=f,api:async(...args)=>{requests.push(args);return response;}};
  vm.runInNewContext(script,world);
  return {field,status,handlers,requests,get hidden(){return hidden;},poll:()=>interval(),
    type(text){field.value=text;handlers.input();},
    response(value){response=value;},
    async connect(){world.token="viewer";handlers["kakao-chat-session"]();await new Promise(resolve=>setImmediate(resolve));}
  };
}

test("one field mirrors current chat and clears after a web close",async()=>{
  const f=fixture();
  await f.poll();assert.equal(f.requests.length,0);
  await f.connect();assert.equal(f.field.value,"실제로 열린 방 A");assert.equal(f.hidden,true);
  f.response({state:"none"});f.handlers["kakao-chat-window-closed"]();
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(f.field.value,"");assert.equal(f.hidden,true);
  assert.ok(f.requests.every(r=>r.length===1&&r[0]==="/v1/desktop/chat-send/current-room"));
  assert.doesNotMatch(html,/id="web-active-chat-check"|id="kakao-window-maximize"|id="kakao-window-close"/);
  assert.equal((html.match(/id="fullscreen"/g)||[]).length,1);
});

test("a failed search keeps the query but visibly names the separately verified active room",async()=>{
  const f=fixture();await f.connect();
  f.type("없는 방 B");assert.equal(f.hidden,false);assert.match(f.status.textContent,/실제로 열린 방 A/);
  // An unsuccessful Open emits no window-changed event. Its next read-only
  // poll still sees room A; the attempted query must not become the target.
  await f.poll();assert.equal(f.field.value,"없는 방 B");
  assert.equal(f.hidden,false);assert.match(f.status.textContent,/실제로 열린 방 A.*이 방에서 실행/);
});

test("desktop-side close and an unknown target never promote typed text into a destination",async()=>{
  const f=fixture();await f.connect();f.type("다른 방 B");
  f.response({state:"none"});await f.poll();
  assert.equal(f.field.value,"다른 방 B");assert.equal(f.hidden,false);
  assert.match(f.status.textContent,/열린 채팅방이 없어요.*검색어/);
  f.response({state:"unknown"});await f.poll();
  assert.equal(f.hidden,false);assert.match(f.status.textContent,/확인하지 못했어요/);
  assert.doesNotMatch(f.status.textContent,/방 A|방 B/);
});

test("a pending status refresh cannot overwrite edits made while it is running",async()=>{
  const f=fixture();await f.connect();
  let respond;
  f.response(new Promise(resolve=>{respond=resolve;}));
  const pending=f.poll();
  f.type("아직 입력하는 중");
  respond({state:"open",room_name:"바뀐 실제 방 C"});
  await pending;
  assert.equal(f.field.value,"아직 입력하는 중");assert.equal(f.hidden,false);
  assert.match(f.status.textContent,/바뀐 실제 방 C/);
});
