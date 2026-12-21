const test=require("node:test"), assert=require("node:assert/strict"), fs=require("node:fs"),vm=require("node:vm");
const html=fs.readFileSync(new URL("../index.html",`file://${__filename}`),"utf8");
const start=html.indexOf('    (() => {\n      const name=document.getElementById("web-active-chat-room");');
const end=html.indexOf('    (() => {\n      const el = (id) => document.getElementById("web-chat-send-"',start);
const script=html.slice(start,end);
test("current room updates automatically and manual refresh only reads its title",async()=>{
  const field={textContent:""}, button={addEventListener:(k,f)=>handlers[k]=f}, handlers={}, requests=[];
  let interval, response={state:"open",room_name:"새 채팅방🩷"};
  const world={token:"",window:{addEventListener:(k,f)=>handlers[k]=f},
    document:{getElementById:id=>id.endsWith("room")?field:button,addEventListener:(k,f)=>handlers[k]=f},
    setInterval:f=>interval=f,api:async (...args)=>{requests.push(args);return response;}};
  vm.runInNewContext(script,world);
  await interval();
  assert.equal(requests.length,0);
  world.token="viewer";
  handlers["kakao-chat-session"]();
  await new Promise(resolve=>setImmediate(resolve));
  assert.match(field.textContent,/새 채팅방🩷/);
  response={state:"none"};
  await handlers.click();
  assert.match(field.textContent,/없어요/);
  assert.deepEqual(requests,[["/v1/desktop/chat-send/current-room"],["/v1/desktop/chat-send/current-room"]]);
  world.token="";
  handlers["kakao-chat-session"]();
  assert.doesNotMatch(field.textContent,/새 채팅방/);
});
