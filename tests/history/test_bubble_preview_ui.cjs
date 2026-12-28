const test=require("node:test"),assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const html=fs.readFileSync(new URL("../../index.html",require("node:url").pathToFileURL(__filename)),"utf8");
const start=html.indexOf('    (() => {\n      const el=id=>document.getElementById("bubble-preview-"+id)');
const code=html.slice(start,html.indexOf('    (() => {\n      const button=document.getElementById("web-chat-send-maximize");',start));
class N{
  constructor(){this.events={};this.open=false;this.hidden=true}
  addEventListener(name,fn){this.events[name]=fn}
  fire(name){return this.events[name]?.()}
  showModal(){this.open=true}
  close(){this.open=false;this.fire("close")}
  removeAttribute(name){delete this[name]}
}
function fixture(reply){
  const nodes={},req=[],revoked=[],get=id=>nodes[id]??=new N();
  const world={token:"",apiBase:"https://fixture.invalid",window:new N(),AbortController,
    document:{getElementById:get},URL:{createObjectURL:()=>"blob:fixture",revokeObjectURL:value=>revoked.push(value)},
    fetch:async (path,options)=>{req.push({path,options});return reply()},expireSession(){}};
  vm.runInNewContext('const privilegedHeaders=value=>({Authorization:"Bearer "+value,"X-Kakao-App-Browser":"1"});'+code,world);
  return {req,revoked,el:id=>get("bubble-preview-"+id),
          set(value){world.token=value;world.window.fire("kakao-chat-session")}};
}
const image=()=>({ok:true,headers:{get:()=>"image/png"},blob:async()=>({})});
test("bubble preview makes one read-only request and releases pixels on close",async()=>{
  // 목적/방법: 인증 후 버튼 클릭만 GET을 한 번 보내고 닫으면 이미지 URL을 없앤다.
  const f=fixture(image);
  await f.el("open").fire("click");assert.equal(f.req.length,0);
  f.set("fixture-session");await f.el("open").fire("click");
  assert.equal(f.req.length,1);
  assert.match(f.req[0].path,/\/v1\/desktop\/chat-send\/bubble-preview$/);
  assert.equal(f.req[0].options.method,undefined);
  assert.equal(f.el("image").src,"blob:fixture");
  assert.equal(f.el("image").hidden,false);
  f.el("dialog").close();assert.equal(f.el("image").src,undefined);
  assert.deepEqual(f.revoked,["blob:fixture"]);
});
test("late preview results do not restore closed picture",async()=>{
  // 목적/방법: 닫기/세션 종료 후에 응답이 도착해도 이미지를 표시하지 않는다.
  let resolve;
  const f=fixture(()=>new Promise(r=>resolve=r));
  f.set("fixture");const pending=f.el("open").fire("click");
  f.set("");resolve(image());await pending;
  assert.equal(f.el("image").hidden,true);
  assert.equal(f.el("image").src,undefined);
  assert.equal(f.req[0].options.signal.aborted,true);
});
