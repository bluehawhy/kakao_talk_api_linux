const test=require("node:test"),assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const page=fs.readFileSync(new URL("../../index.html",require("node:url").pathToFileURL(__filename)),"utf8");
const messageNormalizer=page.slice(page.indexOf("    // Shared chat message normalization:"),page.indexOf("    // End shared chat message normalization."));
const source=page.slice(page.indexOf("    // Strict direct sending is intentionally"),page.indexOf("    // Open review is deliberately"));
class Node {
  constructor(){this.value="";this.handlers={};}
  addEventListener(k,fn){(this.handlers[k]??=[]).push(fn);}
  async fire(k){for(const f of this.handlers[k]||[])await f({});}
}
function setup(responder){
  const nodes=new Map,requests=[],storage=new Map;
  const node=id=>{if(!nodes.has(id))nodes.set(id,new Node);return nodes.get(id);};
  const room=node("web-chat-send-room"),text=node("web-chat-send-text"),window=new Node;
  room.value="합성방";text.value="검증 문구.";
  vm.runInNewContext(messageNormalizer+source,{document:{getElementById:node},window,token:"viewer",
    sessionStorage:{getItem:k=>storage.get(k),setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)},
    crypto:{randomUUID:()=>"fixture-uuid"},expireSession:()=>{},
    api:async(path,input)=>{const data=JSON.parse(input.body);requests.push([path,data]);return responder(data);}});
  return {node,room,text,window,requests,storage};
}
test("check and draft are independent of the one-shot exact send",async()=>{
  const f=setup(data=>({state:{check:"preflight_verified",draft:"draft_verified",send:"dispatch_unknown"}[data.stage],ticket:data.stage}));
  const c=f.node("strict-direct-check"),d=f.node("strict-direct-draft"),s=f.node("strict-direct-send");
  assert.equal(d.disabled,true);
  assert.equal(s.disabled,true);
  await c.fire("click");
  await d.fire("click");
  assert.equal(s.disabled,false);
  await s.fire("click");
  assert.deepEqual(f.requests.map(([url,r])=>[url,r.stage,r.name,r.text,r.request_id,r.ticket]),[
    ["/v1/desktop/chat-send/strict-direct","check","합성방","검증 문구.","fixture-uuid",undefined],
    ["/v1/desktop/chat-send/strict-direct","draft","합성방","검증 문구.","fixture-uuid","check"],
    ["/v1/desktop/chat-send/strict-direct","send","합성방","검증 문구.","fixture-uuid","draft"]
  ]);
  await s.fire("click");
  await c.fire("click");
  assert.equal(f.requests.length,3);
  assert.match(f.node("strict-direct-status").textContent,/불확실/);
});
test("changed recipient or text invalidates the current proof",async()=>{
  const f=setup(d=>({state:"preflight_verified",ticket:"synthetic"}));
  await f.node("strict-direct-check").fire("click");
  f.room.value="다른 방";await f.room.fire("input");
  await f.node("strict-direct-draft").fire("click");
  assert.equal(f.requests.length,1);
});
test("not independently confirmed direct means no draft or send",async()=>{
  const f=setup(()=>{throw {code:"send_proof_direct_unverified"};});
  await f.node("strict-direct-check").fire("click");
  assert.equal(f.node("strict-direct-draft").disabled,true);
  assert.equal(f.node("strict-direct-send").disabled,true);
  assert.match(f.node("strict-direct-status").textContent,/1:1/);
});

test("diagnostic sends only the room name and reports geometry even when type is unknown",async()=>{
  const f=setup(()=>({state:"diagnosed",room_kind:"unknown",composer_proven:true,
                         viewport_proven:false,history_bottom:"unavailable"}));
  await f.node("strict-direct-diagnose").fire("click");
  assert.deepEqual(f.requests,[["/v1/desktop/chat-send/strict-direct/diagnose",{name:"합성방"}]]);
  assert.match(f.node("strict-direct-status").textContent,/방 유형 미확인.*입력칸 확인.*맨 아래 미확인/);
  assert.equal(f.node("strict-direct-draft").disabled,true);
  assert.equal(f.node("strict-direct-send").disabled,true);
});
test("strict-direct exact ticket chain keeps normalized multiline literal and rejects invalid controls",async()=>{
  const f=setup(data=>({state:{check:"preflight_verified",draft:"draft_verified",send:"dispatch_unknown"}[data.stage],ticket:data.stage}));
  const c=f.node("strict-direct-check"),d=f.node("strict-direct-draft"),s=f.node("strict-direct-send");
  f.text.value="합성\t문구";await f.text.fire("input");assert.equal(c.disabled,true);
  f.text.value="  합성😀\r\n\r\n끝\n ";await f.text.fire("input");assert.equal(c.disabled,false);
  await c.fire("click");await d.fire("click");await s.fire("click");
  assert.deepEqual(f.requests.map(x=>x[1].text),Array(3).fill("  합성😀\n\n끝\n "));
});
