const test=require("node:test"),assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const html=fs.readFileSync(new URL("../../index.html",require("node:url").pathToFileURL(__filename)),"utf8");
const source=html.slice(html.indexOf("    // Registration guide:"),html.indexOf("    // End registration guide."));
const docker="docker exec -it bwp-6c6111a6991775cb-kakao-desktop-function-1 python -m app.handler.app_device_auth";
const compose="docker compose exec kakao-desktop python -m app.handler.app_device_auth";
class Node{
  constructor(){this.textContent="";this.events={};this.style={};}
  addEventListener(n,f){this.events[n]=f;}
  setAttribute(){}
  focus(){this.focused=true;}
  select(){this.selected=true;}
  setSelectionRange(a,b){this.range=[a,b];}
  remove(){this.removed=true;}
}
function fixture({modern=true,reject=false,legacy=false}={}){
  const nodes={},writes=[],created=[],commands=[];
  const get=id=>nodes[id]??=new Node();
  get("app-register-command-docker").textContent=docker;
  get("app-register-command-compose").textContent=compose;
  const document={getElementById:get,createElement:()=>{const n=new Node();created.push(n);return n;},
    body:{append(){}},execCommand:command=>{commands.push(command);return legacy;}};
  const world={document,window:{isSecureContext:modern},navigator:{clipboard:{writeText:async t=>{writes.push(t);if(reject)throw Error("denied");}}}};
  vm.runInNewContext(source,world);
  return {get,writes,created,commands};
}
test("commands and terminal-only 1–4 menu described with no new admin HTTP endpoints",()=>{
  assert.ok(html.includes(docker));assert.ok(html.includes(compose));
  for(const item of ["1. 등록코드 발급","2. 등록 기기 목록","3. 등록 기기 삭제","4. 종료","5분 이내에 한 번만"])assert.ok(html.includes(item));
  assert.doesNotMatch(source,/fetch\(|localStorage|sessionStorage/);
  assert.doesNotMatch(html,/app-device-admin|X-Kakao-Control-Authorization/);
  assert.match(html,/<details id="app-registration-guide"[^>]*open>/);
});
test("both buttons copy just their exact commands; clipboard access is click-initiated",async()=>{
  const f=fixture();assert.deepEqual(f.writes,[]);
  await f.get("app-copy-command-docker").events.click();
  await f.get("app-copy-command-compose").events.click();
  assert.deepEqual(f.writes,[docker,compose]);assert.equal(f.created.length,0);
  assert.match(f.get("app-register-copy-status").textContent,/복사했습니다/);
});
test("denied Clipboard API falls back to selected command text and restores focus",async()=>{
  const f=fixture({reject:true,legacy:true});
  await f.get("app-copy-command-compose").events.click();
  assert.deepEqual(f.writes,[compose]);assert.deepEqual(f.commands,["copy"]);
  const n=f.created[0];assert.equal(n.value,compose);assert.equal(n.selected,true);assert.equal(n.removed,true);
  assert.equal(f.get("app-copy-command-compose").focused,true);
  assert.match(f.get("app-register-copy-status").textContent,/복사했습니다/);
});
test("when both copy routes fail the page reports manual selection, not success",async()=>{
  const f=fixture({modern:false,legacy:false});
  await f.get("app-copy-command-docker").events.click();
  assert.deepEqual(f.writes,[]);assert.deepEqual(f.commands,["copy"]);
  assert.equal(f.created[0].removed,true);
  assert.match(f.get("app-register-copy-status").textContent,/직접 선택해 복사/);
});
