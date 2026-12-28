const test=require("node:test"),assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const html=fs.readFileSync(new URL("../../index.html",require("node:url").pathToFileURL(__filename)),"utf8");
const start=html.indexOf("    // Windows download panel:");
const source=html.slice(start,html.indexOf("</script>",start));
const id="50ec86c4-4427-4ca2-9953-84f89754f3c7";
class Node{
  constructor(){this.value="";this.textContent="";this.events={};this.disabled=false;this.hidden=false;}
  addEventListener(name,fn){this.events[name]=fn;}
  fire(name){return this.events[name]?.();}
  remove(){}
}
function fixture({grant=true,configured=true,saved="",failStart=false}={}){
  const nodes={},node=id=>nodes[id]??=new Node(),calls=[],data={},savedFiles=[];
  data["kakaoWindowsBuildJob-v1"]=saved;
  node("app-build-basename").value="KakaoDesktop";
  let state="in_progress";
  const storage={getItem:k=>data[k]||null,setItem:(k,v)=>data[k]=v,removeItem:k=>delete data[k]};
  const world={document:{getElementById:node,createElement:()=>{const n=new Node();n.click=()=>savedFiles.push(n.download);return n;},body:{append(){}}},window:{confirm:()=>true},URL:{createObjectURL:()=>"blob:test",revokeObjectURL(){}},crypto:{randomUUID:()=>id},localStorage:storage,setTimeout:()=>1,clearTimeout(){},console};
  vm.createContext(world);vm.runInContext(source,world);
  const done=async(kind,args)=>{calls.push({kind,args});return {request_id:id,basename:"Glass 채팅 QA",state};};
  const panel=world.createWindowsBuildPanel({
    defaultInfo:async()=>({available:true,size_bytes:12345}),defaultDownload:async()=>({size:22}),
    availability:async()=>({configured,allowed:grant}),start:async body=>{calls.push({kind:"start",args:body});if(failStart)throw Error("network_error");return {request_id:id,basename:body.basename,state};},
    status:async job=>done("status",job),download:async job=>{calls.push({kind:"download",args:job});return {size:22};}
  });
  return {panel,el:id=>node("app-build-"+id),calls,data,savedFiles,setState:x=>state=x};
}
const flush=()=>new Promise(r=>setImmediate(r));
test("public bootstrap only and separately authorized real build button",async()=>{
 const f=fixture({grant:false});await flush();assert.equal(f.el("default-download").disabled,false);
 assert.equal(f.el("start").disabled,true);await f.el("default-download").fire("click");
 assert.deepEqual(f.savedFiles,["KakaoDesktop-win-x64.zip"]);assert.equal(f.calls.length,0);
 f.panel.setConnected(true);await flush();assert.equal(f.el("start").disabled,true);
 const missing=fixture({configured:false});missing.panel.setConnected(true);await flush();assert.equal(missing.el("start").disabled,true);
});
test("safe basename, one new CI request, status only, verified named ZIP",async()=>{
 const f=fixture();f.panel.setConnected(true);await flush();
 for(const bad of ["../escape","CON","LPT9","bad.exe","line\nname","끝 ","한".repeat(41)]){
   f.el("basename").value=bad;f.el("basename").fire("input");assert.equal(f.el("start").disabled,true,bad);
   await f.el("start").fire("click");
 }
 assert.equal(f.calls.length,0);
 f.el("basename").value="Glass 채팅 QA";f.el("basename").fire("input");assert.equal(f.el("start").disabled,false);
 await f.el("start").fire("click");assert.equal(f.el("start").disabled,true);
 assert.equal(f.calls.filter(x=>x.kind==="start").length,1);
 assert.equal(f.calls[0].args.basename,"Glass 채팅 QA");assert.equal(f.calls[0].args.request_id,id);
 await f.el("start").fire("click");assert.equal(f.calls.filter(x=>x.kind==="start").length,1);
 assert.equal(f.data["kakaoWindowsBuildJob-v1"],id);
 f.setState("succeeded");await f.el("check").fire("click");
 assert.equal(f.el("download").disabled,false);
 await f.el("download").fire("click");assert.deepEqual(f.savedFiles,["Glass 채팅 QA-win-x64.zip"]);
 f.panel.setConnected(false);assert.equal(f.el("download").disabled,true);
});
test("transport ambiguity preserves request id and never automatically repeats dispatch",async()=>{
 const f=fixture({failStart:true});f.panel.setConnected(true);await flush();
 f.el("basename").value="Glass 채팅 QA";f.el("basename").fire("input");await f.el("start").fire("click");
 assert.equal(f.data["kakaoWindowsBuildJob-v1"],id);
 await f.el("start").fire("click");await f.el("check").fire("click");
 assert.equal(f.calls.filter(x=>x.kind==="start").length,1);assert.equal(f.calls.filter(x=>x.kind==="status").length,1);
 assert.equal(f.el("download").disabled,true);
});
test("production controller wires the build panel to the exact scoped API without password endpoint",()=>{
 assert.match(html,/windowsBuildPanel=createWindowsBuildPanel\(/);
 assert.match(html,/defaultPath="\/windows-download\/default"/);
 assert.match(html,/buildPath="\/windows-build"/);
 assert.match(html,/app-windows-build-panel[^>]*aria-label/);
 assert.doesNotMatch(html,/\/v1\/session\/login|\/kakao\/login/);
});
