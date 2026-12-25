const test=require("node:test"),assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const html=fs.readFileSync(new URL("../../index.html",require("node:url").pathToFileURL(__filename)),"utf8");
const script=[...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m=>m[1]).find(x=>x.includes('getElementById("self-caret-"+n)'));
class Node{
  constructor(){this.events={};this.checked=false;this.open=false;}
  addEventListener(e,f){this.events[e]=f;}
  fire(e){return this.events[e]?.();}
  removeAttribute(n){delete this[n];}
  showModal(){this.open=true;}
  close(){this.open=false;this.fire("close");}
}
const preview=stage=>({state:"preview",stage,room_name:"self",test_text:"테스트 전달",ticket:"opaque",png:"AA==",facts:{source:"<not-html>"}});
function fixture(reply){
  const nodes={},get=id=>nodes[id]??=new Node(),requests=[],reads={pending:0,started:0,released:0};
  const world={document:{getElementById:get},window:new Node(),token:"viewer",Blob,Uint8Array,atob,
    URL:{createObjectURL:()=>"blob:review",revokeObjectURL:()=>{}},crypto:{randomUUID:()=>"uuid"},
    uiaRoomIdentity:{beginRead:()=>{reads.pending++;reads.started++;return ()=>{reads.pending--;reads.released++;};}},
    api:async(path,opts)=>{assert.equal(reads.pending,1);const body=JSON.parse(opts.body);requests.push(body);return reply(body);}};
  vm.runInNewContext(script,world);
  return {el:n=>get("self-caret-"+n),requests,reads,window:world.window};
}
test("preview requires loaded image and explicit affirmative review before exactly one input",async()=>{
  const f=fixture(b=>b.action==="preview_draft"?preview("draft"):{state:"draft_attempted"});
  await f.el("draft").fire("click");
  assert.equal(f.el("confirm").disabled,true);
  await f.el("confirm").fire("click");assert.equal(f.requests.length,1);
  f.el("image").fire("load");assert.equal(f.el("confirm").disabled,true);
  f.el("agree").checked=true;f.el("agree").fire("change");
  assert.equal(f.el("confirm").disabled,false);
  await f.el("confirm").fire("click");await f.el("confirm").fire("click");
  assert.deepEqual(f.requests,[{action:"preview_draft"},{action:"draft",ticket:"opaque",confirmed:true}]);
  assert.deepEqual(f.reads,{pending:0,started:2,released:2});
  assert.equal(f.el("draft").disabled,true);assert.match(f.el("status").textContent,/다시 입력하지/);
});
test("foreground change consumes the UI review and prevents stale confirmed send",async()=>{
  const f=fixture(()=>preview("send"));
  await f.el("send").fire("click");f.el("image").fire("load");f.el("agree").checked=true;f.el("agree").fire("change");
  f.window.fire("kakao-uia-foreground");await f.el("confirm").fire("click");
  assert.deepEqual(f.requests,[{action:"preview_send"}]);assert.equal(f.el("confirm").disabled,true);
});
test("confirmed send transmits fixed stage only, never auto repeats uncertain result",async()=>{
  const f=fixture(b=>b.action==="preview_send"?preview("send"):{state:"dispatch_unknown"});
  await f.el("send").fire("click");f.el("image").fire("load");f.el("agree").checked=true;f.el("agree").fire("change");
  await f.el("confirm").fire("click");await f.el("send").fire("click");
  assert.deepEqual(f.requests,[{action:"preview_send"},{action:"send",ticket:"opaque",confirmed:true,request_id:"uuid"}]);
  assert.match(f.el("status").textContent,/전송 여부 미확인/);assert.equal(f.el("send").disabled,true);
});

test("explicit foreground change while a preview is pending rejects its result and releases read lock",async()=>{
  let finish;const f=fixture(()=>new Promise(resolve=>{finish=resolve;}));
  const pending=f.el("draft").fire("click");assert.equal(f.reads.pending,1);
  f.window.fire("kakao-uia-foreground");finish(preview("draft"));await pending;
  assert.equal(f.el("dialog").open,false);assert.equal(f.el("confirm").disabled,true);
  assert.equal(f.reads.pending,0);
});
test("definite pre-dispatch draft block allows a fresh explicit preview, unknown result does not",async()=>{
  const f=fixture(b=>{if(b.action==="preview_draft")return preview("draft");return {state:"draft_blocked",reason:"self_review_composer"};});
  await f.el("draft").fire("click");f.el("image").fire("load");f.el("agree").checked=true;f.el("agree").fire("change");
  await f.el("confirm").fire("click");assert.equal(f.el("draft").disabled,false);assert.match(f.el("status").textContent,/입력 전 차단/);
  await f.el("draft").fire("click");assert.equal(f.requests.length,3);assert.equal(f.el("confirm").disabled,true);
});

test("unconfirmed network error never unlocks attempted draft",async()=>{
  const f=fixture(b=>{if(b.action==="preview_draft")return preview("draft");throw Object.assign(Error(),{code:"self_review_composer"});});
  await f.el("draft").fire("click");f.el("image").fire("load");f.el("agree").checked=true;f.el("agree").fire("change");
  await f.el("confirm").fire("click");assert.equal(f.el("draft").disabled,true);assert.match(f.el("status").textContent,/결과 미확인/);
});
