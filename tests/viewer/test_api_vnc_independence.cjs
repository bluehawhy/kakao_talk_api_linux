const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const html=fs.readFileSync(new URL('../../index.html',require('node:url').pathToFileURL(__filename)),'utf8');
const headersSource=html.slice(html.indexOf("    // Match the server's explicitly authorized manual routes;"),html.indexOf("    function validPrivilegeReceipt"));
const apiSource=html.slice(html.indexOf('    async function api(path,options={})'),html.indexOf('    // A deferred public-tab/open request'));
const viewerEvents=html.slice(html.indexOf('    window.addEventListener("message", event => {\n      if (event.origin !== apiOrigin'),html.indexOf('    async function refreshStatus()'));
function fixture(){
  let feed,requests=[],states=[],expired=0;
  const frame={contentWindow:{}};
  const env={token:'viewer',apiBase:'https://api.bluewaikiki.top/kakao_talk',apiOrigin:'https://api.bluewaikiki.top',location:{origin:'https://app.bluewaikiki.top'},frame,
    fetch:async(path,options)=>{requests.push({path,options});return {ok:true,json:async()=>({state:'verified'})};},
    window:{addEventListener:(name,handler)=>{if(name==='message')feed=handler;}},
    expireSession:()=>{expired++;env.token='';},status:(kind,text)=>states.push({kind,text})};
  vm.createContext(env);vm.runInContext(headersSource+apiSource,env);vm.runInContext(viewerEvents,env);
  return {env,requests,states,expired:()=>expired,phase:(phase,origin=env.apiOrigin,source=frame.contentWindow)=>feed({origin,source,data:{type:'kakao-viewer-state',phase}})};
}
test('VNC disconnect, retry, security failure and transport failure do not revoke authenticated API access',async()=>{
  const f=fixture();
  for(const phase of ['retrying','disconnected','security_failed','viewer_unavailable']){
    f.phase(phase);
    assert.equal(f.env.token,'viewer');
    assert.equal((await f.env.api('/v1/desktop/chat-send/accessibility/active')).state,'verified');
  }
  assert.equal(f.expired(),0);
  assert.ok(f.requests.every(r=>r.options.headers.Authorization==='Bearer viewer'&&r.options.headers['X-Kakao-App-Browser']==='1'&&r.options.credentials==='include'&&r.options.redirect==='error'));
  assert.match(f.states.at(-1).text,/API 세션 유지/);
});
test('an actual expiry from trusted VNC frame stops API requests; an untrusted frame does not',async()=>{
  const f=fixture();
  f.phase('expired','https://fake.invalid');
  f.phase('expired',f.env.apiOrigin,{});
  assert.equal(f.expired(),0);
  f.phase('expired');assert.equal(f.expired(),1);
  await assert.rejects(f.env.api('/v1/desktop/chat-send/accessibility/active'),/viewer_session_required/);
  assert.equal(f.requests.length,0);
});
test('server 401 ends API session independently of VNC, but stale 401 cannot end a new session',async()=>{
  const f=fixture();let release;
  f.env.fetch=()=>new Promise(resolve=>release=resolve);
  const pending=f.env.api('/v1/desktop/chat-send/accessibility/active');
  f.env.token='new-viewer';
  const rejected={ok:false,status:401,json:async()=>({detail:{code:'viewer_session_expired'}})};
  release(rejected);await assert.rejects(pending,/viewer_session_expired/);
  assert.equal(f.env.token,'new-viewer');assert.equal(f.expired(),0);
  f.env.fetch=async()=>rejected;
  await assert.rejects(f.env.api('/v1/desktop/chat-send/accessibility/active'),/viewer_session_expired/);
  assert.equal(f.env.token,'');assert.equal(f.expired(),1);
});
