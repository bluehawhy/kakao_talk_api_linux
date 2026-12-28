const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const html=fs.readFileSync(new URL('../../index.html',require('node:url').pathToFileURL(__filename)),'utf8');
const source=html.slice(html.indexOf("    // Match the server's explicitly authorized manual routes;"),html.indexOf('    function destroyViewerFrame()'));
function fixture(origin='https://app.bluewaikiki.top',base='https://api.bluewaikiki.top/kakao_talk'){
  const world={Date,location:{origin},apiBase:base};
  vm.runInNewContext(source,world);return world;
}
test("manual panels have no password form, legacy login request, postMessage secret or restored bearer",()=>{
  assert.doesNotMatch(html,/vnc-password|viewer-login-form|viewerPasswordKeyboard|passwordKeyboard|\/v1\/desktop\/session(?:["\/])/);
  assert.doesNotMatch(html,/sessionStorage\.(?:setItem|getItem)\("kakaoViewerToken"/);
  assert.doesNotMatch(html,/kakao-viewer-session|postMessage\(\{type:"kakao-viewer-session"/);
  assert.match(html,/id="screen-privilege-retry"/);assert.match(html,/id="developer-privilege-retry"/);
});
test("developer headers require exact production origin and distinct bearer",()=>{
  const f=fixture();assert.equal(f.privilegedHeaders("fixture").Authorization,"Bearer fixture");
  assert.equal(f.privilegedHeaders("fixture")["X-Kakao-App-Browser"],"1");
  assert.throws(()=>f.privilegedHeaders(""),/viewer_session_required/);
  for(const args of [["https://evil.invalid"],["https://app.bluewaikiki.top","https://evil.invalid"]])
    assert.throws(()=>fixture(...args).privilegedHeaders("fixture"),/browser_origin_required/);
});
test("privilege receipt requires 43 URL-safe characters and bounded expiry",()=>{
  const f=fixture(),now=Math.floor(Date.now()/1000),session_token="S".repeat(43);
  assert.equal(f.validPrivilegeReceipt({session_token,expires_at:now+900}),true);
  for(const d of [{session_token,expires_at:now},{session_token,expires_at:now+3600},{session_token:"old",expires_at:now+900},{session_token:"!".repeat(43),expires_at:now+900}])
    assert.equal(f.validPrivilegeReceipt(d),false);
});

test("manual route whitelist distinguishes user-approved chat actions and excluded history or destructive operations",()=>{
  const f=fixture();
  for(const [method,path,body] of [["GET","/v1/desktop/screenshot?bind_window=true"],["POST","/v1/kakao/reinstall","{}"],["POST","/v1/desktop/chat-send/current-action",'{"action":"send"}']])assert.equal(f.manualRouteAllowed(path,method,body),true);
  for(const [method,path,body] of [["DELETE","/v1/wine/data"],["PUT","/v1/desktop"],["POST","/v1/desktop/chat-ocr"],["POST","/v1/desktop/chat-history/reviewed/save"],["POST","/v1/desktop/chat-history/latest"],["POST","/v1/desktop/chat-history/reviewed/page"],["GET","/v1/desktop/chat-history/00000000-0000-0000-0000-000000000001"],["POST","/v1/desktop/chat-send/current-action",'{"action":"read"}'],["POST","/v1/desktop/chat-send/current-action",'{"action":"archive"}'],["GET","/v1/desktop/unknown"]])assert.equal(f.manualRouteAllowed(path,method,body),false);
});

test("excluded persisted history requests stop before fetch, live UIA remains authorized",async()=>{
  const f=fixture(),calls=[];
  Object.assign(f,{token:"S".repeat(43),fetch:async(...args)=>{calls.push(args);return {ok:true,json:async()=>({})};}});
  const apiSource=html.slice(html.indexOf("    async function api(path,options={})"),html.indexOf("    // A deferred public-tab/open request"));
  vm.runInNewContext(apiSource,f);
  for(const [path,options] of [
    ["/v1/desktop/chat-history/latest",{method:"POST"}],
    ["/v1/desktop/chat-history/reviewed/page",{method:"POST"}],
    ["/v1/desktop/chat-history/00000000-0000-0000-0000-000000000001",{}],
    ["/v1/desktop/chat-send/current-action",{method:"POST",body:'{"action":"archive"}'}],
    ["/v1/desktop/chat-send/current-action",{method:"POST",body:'{"action":"read"}'}],
  ])await assert.rejects(f.api(path,options),/privileged_route_not_allowed/);
  assert.equal(calls.length,0);
  await f.api("/v1/desktop/chat-send/visible-bubbles",{method:"POST",body:"{}"});
  assert.equal(calls.length,1);
  await f.api("/v1/desktop/chat-send/00000000-0000-0000-0000-000000000001");
  assert.equal(calls.length,2);
});
test("persisted history buttons remain disabled while live UIA read stays available",()=>{
  const f=fixture(),ids=["web-chat-send-read","web-chat-send-archive","chat-read-archive","chat-read-archive-older","chat-read-review-save","visible-bubbles-read"];
  const buttons=Object.fromEntries(ids.map(id=>[id,{disabled:false}]));
  f.document={getElementById:id=>buttons[id]};
  f.enforceManualRestrictions();
  for(const id of ids.slice(0,-1)){assert.equal(buttons[id].disabled,true);assert.match(buttons[id].title,/저장된 대화 기록/);}
  assert.equal(buttons["visible-bubbles-read"].disabled,false);
});
