const test=require("node:test"),assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const html=fs.readFileSync(new URL("../../index.html",require("node:url").pathToFileURL(__filename)),"utf8");
const script=[...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m=>m[1])
  .find(s=>s.includes('const el=id=>document.getElementById("draft-qa-"+id)'));
class Node {
 constructor(){this.events={};this.value="";this.valueAsNumber=1;this.children=[];this.checked=false;this.disabled=true;}
 addEventListener(n,f){(this.events[n]??=[]).push(f);}
 fire(n){return this.events[n]?.reduce((v,f)=>f(),undefined);}
 replaceChildren(){this.children=[];}
 appendChild(n){this.children.push(n);}
}
function fixture(handler){
 const nodes={},el=n=>nodes[n]??=new Node(),calls=[];
 const world={window:new Node(),token:"",document:{getElementById:el,createElement:()=>new Node()},
  crypto:{randomUUID:()=>String(calls.length+1)},tabJob:async(p,b,current)=>{
    assert.equal(current(),true);calls.push({p,b});return handler(b);}};
 vm.createContext(world);vm.runInContext(script,world);
 const e=n=>el("draft-qa-"+n);
 e("room").value="합성 방";e("start").valueAsNumber=1;e("end").valueAsNumber=100;
 const session=t=>{world.token=t;world.window.fire("kakao-chat-session");};
 const tick=()=>{e("confirm").checked=true;e("confirm").fire("change");};
 return{e,calls,session,tick,world};
}
const complete=n=>({number:n,state:"complete",send_dispatched:false,input_dispatch:"keys_attempted",uia_before:"empty",uia_after:"exact",ocr:"exact",cleanup_verified:true,cleanup_uia:"empty",cleanup_ocr:"empty"});
test("numeric-only sequence, explicit confirmation, no generic send and exactly one job per number",async()=>{
 const f=fixture(b=>complete(b.number));
 assert.equal(f.e("run").disabled,true);
 f.session("owner");assert.equal(f.e("run").disabled,true);
 f.tick();await f.e("run").fire("click");
 assert.equal(f.calls.length,100);
 assert.deepEqual(f.calls.map(c=>c.b.number),Array.from({length:100},(_,i)=>i+1));
 assert.ok(f.calls.every(c=>c.p==="/v1/desktop/chat-send/draft-qa"&&c.b.confirmed===true&&!Object.hasOwn(c.b,"text")&&!Object.hasOwn(c.b,"send")));
 assert.match(f.e("status").textContent,/100 \/ 100/);
 assert.equal(f.e("run").disabled,true);
});
test("blocked or unverified cleanup stops before next numeric request",async()=>{
 const f=fixture(b=>b.number===1?complete(1):({...complete(2),state:"needs_review",cleanup_verified:false,reason:"qa_target_changed"}));
 f.session("owner");f.tick();await f.e("run").fire("click");
 assert.equal(f.calls.length,2);assert.match(f.e("status").textContent,/중지.*qa_target_changed/);
});
test("response loss is never retried and send flag cannot be accepted",async()=>{
 const f=fixture(()=>{throw new Error("lost");});f.session("owner");f.tick();await f.e("run").fire("click");
 assert.equal(f.calls.length,1);assert.match(f.e("status").textContent,/자동 재시도 없음/);
 const g=fixture(b=>({...complete(b.number),send_dispatched:true}));g.session("owner");g.tick();await g.e("run").fire("click");
 assert.equal(g.calls.length,1);assert.match(g.e("status").textContent,/중지/);
});
