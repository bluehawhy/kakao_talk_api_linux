const test=require("node:test"),assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const html=fs.readFileSync(new URL("../../index.html",require("node:url").pathToFileURL(__filename)),"utf8");
const script=[...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m=>m[1])
  .find(s=>s.includes('getElementById("input-compare-case")'));
class Node {
  constructor(){this.events={};this.value="keys";}
  addEventListener(n,f){(this.events[n]??=[]).push(f);}
  fire(n){return this.events[n]?.reduce((last,f)=>f(),undefined);}
}
const path="/v1/desktop/chat-send/accessibility/input-compare";
function fixture(handler){
  const nodes={},el=n=>nodes[n]??=new Node(),requests=[];
  const world={window:new Node(),token:"",document:{getElementById:el},setTimeout:fn=>fn(),
    api:async(p,o)=>{requests.push({p,o});return handler(p,o);},expireSession:()=>{world.token="";world.window.fire("kakao-chat-session");}};
  vm.createContext(world);
  vm.runInContext(html.slice(html.indexOf("    // A deferred public-tab"),html.indexOf("    function supportedButton")),world);
  vm.runInContext(script,world);
  return {world,el,requests,session:t=>{world.token=t;world.window.fire("kakao-chat-session");}};
}
test("four fixed synthetic cases only, authenticated control and bounded polling",async()=>{
  const id="a".repeat(32);
  const f=fixture(p=>p.endsWith("?deferred=true")?{job_state:"running",job_id:id}:
    {state:"input_comparison_observed",kakao:{after:{value:0}},notepad:{after:{value:1}}});
  const choice=f.el("input-compare-case"),button=f.el("input-compare-run");
  assert.equal(button.disabled,true);await button.fire("click");assert.equal(f.requests.length,0);
  f.session("owner");assert.equal(button.disabled,false);
  for(const c of ["keys","keys_korean","paste_ascii","paste_korean"]){
    const n=f.requests.length;choice.value=c;await button.fire("click");
    assert.deepEqual(JSON.parse(f.requests[n].o.body),{case:c});
    assert.equal(f.requests[n].p,path+"?deferred=true");
    assert.equal(f.requests[n+1].p,"/v1/desktop/chat-send/tab-job/"+id);
    assert.equal(f.requests[n+1].o,undefined);
    assert.match(f.el("input-compare-status").textContent,/불일치.*미제공/);
  }
  const n=f.requests.length;choice.value="custom";await button.fire("click");assert.equal(f.requests.length,n);
});
test("uncertain request is not repeated and logout drops old comparison",async()=>{
  let resolve;
  const f=fixture(()=>new Promise(r=>resolve=r));f.session("owner");
  const button=f.el("input-compare-run");
  const pending=button.fire("click");assert.equal(button.disabled,true);
  await button.fire("click");assert.equal(f.requests.length,1);
  f.session("");resolve({state:"input_comparison_observed",kakao:{after:{value:1}}});await pending;
  assert.equal(f.el("input-compare-result").hidden,true);
  const g=fixture(()=>{throw Error("lost response");});g.session("owner");await g.el("input-compare-run").fire("click");
  assert.equal(g.requests.length,1);assert.match(g.el("input-compare-status").textContent,/자동 재시도하지/);
});
