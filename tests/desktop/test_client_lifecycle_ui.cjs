const {test} = require("node:test");
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {runInNewContext} = require("node:vm");
const html = readFileSync(require("node:path").join(__dirname,"../../index.html"),"utf8");
const start = html.indexOf("    // Separate app lifecycle");
const end = html.indexOf("    async function requestInstall(",start);
const script = html.slice(start,end);
async function fixture(state, confirmation=true) {
  const nodes = {};
  const calls = [];
  const result = {state,window_ready:state==="running",available:true,busy:false};
  const context = {
    document:{getElementById(id){return nodes[id]??=( {disabled:true,addEventListener(event,fn){this[event]=fn;}} );}},
    window:{confirm:()=>confirmation,addEventListener(){}},
    token:"session",crypto:{randomUUID:()=>"uuid"},
    setTimeout:()=>0,clearTimeout:()=>{},
    api:async(path,opts)=>{calls.push({path,opts});return result;}
  };
  runInNewContext(script,context);
  await new Promise(resolve=>setImmediate(resolve));
  return {nodes,calls,result};
}
test("stopped client can launch but cannot stop or restart", async()=>{
  const {nodes,calls}=await fixture("stopped");
  assert.equal(nodes["client-start"].disabled,false);
  assert.equal(nodes["client-stop"].disabled,true);
  assert.equal(nodes["client-restart"].disabled,true);
  await nodes["client-start"].click();
  const posts=calls.filter(c=>c.opts?.method==="POST");
  assert.equal(posts.length,1);
  assert.equal(posts[0].path,"/v1/kakao/lifecycle");
  assert.equal(JSON.parse(posts[0].opts.body).action,"start");
});
test("running client can stop/restart, confirmation cancellation dispatches nothing", async()=>{
  const {nodes,calls}=await fixture("running",false);
  assert.equal(nodes["client-start"].disabled,true);
  assert.equal(nodes["client-stop"].disabled,false);
  assert.equal(nodes["client-restart"].disabled,false);
  await nodes["client-restart"].click();
  assert.equal(calls.filter(c=>c.opts?.method==="POST").length,0);
});
test("unknown process disables all mutations", async()=>{
  const {nodes}=await fixture("unknown");
  for(const action of ["start","stop","restart"]) assert.equal(nodes["client-"+action].disabled,true);
});
