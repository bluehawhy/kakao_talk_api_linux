const test=require("node:test"),assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const page=fs.readFileSync(new URL("../../index.html",require("node:url").pathToFileURL(__filename)),"utf8");
const source=page.slice(page.indexOf("    // A deferred public-tab"),page.indexOf("    function supportedButton"));
const id="x".repeat(32), path="/v1/desktop/chat-send/navigation";
function fixture(handle){
  const calls=[];
  const world={token:"session",setTimeout:fn=>fn(),api:async(p,o)=>{calls.push({p,o});return handle(p,o);}};
  vm.createContext(world);vm.runInContext(source,world);
  return {world,calls,run:()=>world.tabJob(path,{action:"chat_tab"},()=>true)};
}
test("one POST, bounded GETs and server attempts displayed",async()=>{
  const f=fixture(p=>p===path+"?deferred=true"||f.calls.length===2?{job_state:"running",job_id:id}:{state:"navigation_verified",attempt_count:2});
  const result=await f.run();
  assert.equal(f.calls.length,3);
  assert.equal(f.calls[0].o.method,"POST");
  for(const call of f.calls.slice(1)){assert.equal(call.p,"/v1/desktop/chat-send/tab-job/"+id);assert.equal(call.o,undefined);}
  assert.match(f.world.tabAttemptReceipt(result),/2회/);
});
test("network uncertainty never re-POSTs; changed session stops polls",async()=>{
  const f=fixture(()=>{throw new Error("lost response");});
  await assert.rejects(f.run());assert.equal(f.calls.length,1);
  const g=fixture(()=>({job_state:"running",job_id:id}));
  g.world.setTimeout=fn=>{g.world.token="different";fn();};
  await assert.rejects(g.run());assert.equal(g.calls.length,1);
});
test("failed status read never re-submits",async()=>{
  const f=fixture(()=>{if(f.calls.length===1)return {job_state:"running",job_id:id};throw new Error("lost");});
  await assert.rejects(f.run());assert.equal(f.calls.length,2);
  assert.equal(f.calls.filter(c=>c.o?.method==="POST").length,1);
});
