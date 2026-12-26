const test=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs");
const vm=require("node:vm");

const page=fs.readFileSync(new URL("../../index.html",require("node:url").pathToFileURL(__filename)),"utf8");
const source=page.slice(page.indexOf("    // Open review is deliberately"),page.lastIndexOf("  </script>"));
class Node{
  constructor(tag=""){this.tag=tag;this.handlers={};this.children=[];this.value="";this.checked=false;}
  addEventListener(event,handler){(this.handlers[event]??=[]).push(handler);}
  async fire(event,detail){for(const handler of this.handlers[event]||[])await handler({detail});}
  append(...children){this.children.push(...children);}
  replaceChildren(){this.children=[];}
  querySelectorAll(tag){return this.children.flatMap(child=>[...(child.tag===tag?[child]:[]),...child.querySelectorAll(tag)]);}
}
function fixture(handle){
  const nodes=new Map(), requests=[], window=new Node();
  const node=id=>{if(!nodes.has(id))nodes.set(id,new Node());return nodes.get(id);};
  window.dispatchEvent=event=>window.fire(event.type,event.detail);
  const context={token:"synthetic", document:{getElementById:node,createElement:tag=>new Node(tag)},window,
    api:async(path,request)=>{const body=JSON.parse(request.body);requests.push({path,body});return handle(path,body);},
    Event:class{constructor(type){this.type=type;}},expireSession:()=>{},crypto:{randomUUID:()=>"test-id"}};
  vm.runInNewContext(page.slice(page.indexOf("    // A deferred public-tab"),page.indexOf("    function supportedButton")),context);
  vm.runInNewContext(source,context);
  return {window,context,requests,room:node("web-chat-send-room"),el:id=>node("web-open-review-"+id)};
}
const previewResult={state:"review_required",ticket:"fixture ticket",query_png:"AAA=",query_exact:false,
  candidates:[{index:0,title_png:"AAA=",uia_exact:false},{index:1,title_png:"AAB=",uia_exact:false}]};
test("open review requires separate query and title confirmation and calls only open routes",async()=>{
  const f=fixture(path=>path.includes("/start")?previewResult:{state:"opened",room_kind:"one_to_one"});
  f.room.value="합성방🩷";
  await f.window.fire("kakao-open-review-offer",f.room.value);
  await f.el("start").fire("click");
  assert.deepEqual(f.requests,[{path:"/v1/desktop/chat-send/open-review/start?deferred=true",body:{name:"합성방🩷"}}]);
  assert.equal(f.el("query").children[0].alt,"카카오톡 검색 칸의 내용");
  const choose=f.el("results").querySelectorAll("button")[1];
  assert.equal(choose.disabled,true);
  f.el("agree").checked=true;
  await f.el("agree").fire("change");
  assert.equal(choose.disabled,true);
  await choose.fire("click");
  assert.equal(f.requests.length,1);
  f.el("query-agree").checked=true;
  await f.el("query-agree").fire("change");
  assert.equal(choose.disabled,false);
  await choose.fire("click");
  assert.deepEqual(f.requests[1],{path:"/v1/desktop/chat-send/open-review/confirm",body:{
    name:"합성방🩷",ticket:"fixture ticket",index:1,confirmed:true,query_confirmed:true}});
  assert.match(f.el("status").textContent,/1:1 채팅/);
});
test("editing a target or logout clears pending preview and ignores late images",async()=>{
  let release;
  const f=fixture(()=>new Promise(resolve=>{release=resolve;}));
  f.room.value="방 A";
  await f.window.fire("kakao-open-review-offer",f.room.value);
  const pending=f.el("start").fire("click");
  f.room.value="방 B";
  await f.room.fire("input");
  release(previewResult);
  await pending;
  assert.equal(f.el("panel").hidden,true);
  assert.equal(f.el("query").children.length,0);
  assert.equal(f.el("results").children.length,0);
  f.context.token="";
  await f.window.fire("kakao-chat-session");
  assert.equal(f.el("start").hidden,true);
});
test("emoji opt-in is scoped to open-review requests and changes the displayed literal query",async()=>{
  const f=fixture(path=>path.includes("/start")?
    {...previewResult,ignore_emoji:true,query_name:"합성방",candidates:[previewResult.candidates[0]]}:
    {state:"opened",room_kind:"unknown",ignore_emoji:true});
  f.room.value="합성방🩷";
  await f.window.fire("kakao-open-review-offer",f.room.value);
  f.el("ignore-emoji").checked=true;
  await f.el("start").fire("click");
  assert.deepEqual(f.requests[0].body,{name:"합성방🩷",ignore_emoji:true});
  assert.match(f.el("target").textContent,/검색한 글자: 합성방$/);
  assert.match(f.el("instruction").textContent,/이모지 또는 화면의 빈 네모만/);
  assert.equal(f.el("ignore-emoji").disabled,true);
  f.el("query-agree").checked=f.el("agree").checked=true;
  await f.el("results").querySelectorAll("button")[0].fire("click");
  assert.deepEqual(f.requests[1].body,{name:"합성방🩷",ticket:"fixture ticket",index:0,
    confirmed:true,query_confirmed:true,ignore_emoji:true});
  assert.ok(f.requests.every(item=>item.path.includes("/open-review/")));
});

test("direct UIA button is a distinct one-use, confirmed, open-only request",async()=>{
  const f=fixture(path=>path.includes("/start")?{...previewResult,direct_uia_available:true,
    candidates:[previewResult.candidates[0]]}:{state:"opened"});
  f.room.value="합성방";
  await f.window.fire("kakao-open-review-offer",f.room.value);
  await f.el("start").fire("click");
  const buttons=f.el("results").querySelectorAll("button");
  assert.equal(buttons.length,3);
  assert.match(buttons[1].textContent,/UIA 직접 열기/);
  await buttons[1].fire("click");
  assert.equal(f.requests.length,1);
  f.el("agree").checked=f.el("query-agree").checked=true;
  await buttons[1].fire("click");
  assert.equal(f.requests[1].body.direct_only,true);
  assert.equal(f.requests.length,2);
});

test("ownership probe uses distinct read-only request and does not signal an opened room",async()=>{
  const f=fixture(path=>path.includes("/start")?{...previewResult,direct_uia_available:true,
    candidates:[previewResult.candidates[0]]}:{state:"ownership_diagnosed",x11_owned:false,win32_owned:true,uia_owned:false});
  f.room.value="합성방";
  await f.window.fire("kakao-open-review-offer",f.room.value);
  await f.el("start").fire("click");
  const button=f.el("results").querySelectorAll("button")[2];
  assert.match(button.textContent,/창 소유권 비교/);
  f.el("agree").checked=f.el("query-agree").checked=true;
  await button.fire("click");
  assert.equal(f.requests[1].body.diagnose_only,true);
  assert.equal(f.requests[1].body.direct_only,undefined);
  assert.match(f.el("status").textContent,/X11 불일치 · Win32 일치/);
});

const searchReceipt={count:1,unknown_name_count:0,full_match_ids:[20],
  result_state:"exact_matches",query_uia_verified:true};
test("search-only buttons use UIA search or read-current, never an OCR/open/dispatch route",async()=>{
  const f=fixture(()=>searchReceipt);
  f.room.value="합성방🩷";await f.room.fire("input");
  await f.el("retry-input").fire("click");
  assert.deepEqual(f.requests,[{path:"/v1/desktop/chat-send/search-count?deferred=true",body:{query:f.room.value}}]);
  assert.match(f.el("status").textContent,/검색 확인.*일치하는 항목 1개/);
  await f.el("retry-input").fire("click");
  assert.equal(f.requests.length,1);
  await f.el("existing").fire("click");
  assert.deepEqual(f.requests[1],{path:"/v1/desktop/chat-send/search-count",body:{query:f.room.value,observe_only:true}});
  assert.match(f.el("status").textContent,/현재 목록/);
  assert.equal(f.el("panel").hidden,true);
});

test("search failures describe search rather than room opening and are invalidated by later open or switch",async()=>{
  let release;
  const error=Object.assign(Error("unverified"),{code:"search_focus_unverified",detail:{search_stage:"query"}});
  const f=fixture((path,body)=>{if(body.observe_only)return new Promise(resolve=>{release=resolve});throw error;});
  f.room.value="합성방";await f.room.fire("input");
  await f.el("retry-input").fire("click");
  assert.match(f.el("status").textContent,/검색어 입력·확인 실패.*포커스.*search_focus_unverified/);
  assert.doesNotMatch(f.el("status").textContent,/채팅방 열기를 확인하지/);
  await f.window.fire("kakao-chat-open-start");
  assert.equal(f.el("status").textContent,"");
  const pending=f.el("existing").fire("click");
  await f.window.fire("kakao-uia-switch-start");
  release(searchReceipt);await pending;
  assert.equal(f.el("status").textContent,"");
  // Actual independent chat-open button notifies the search widget before its request.
  assert.match(page,/if\(action==="open"\)\{\s*window\.dispatchEvent\(new Event\("kakao-chat-open-start"\)\)/);
});

test("read-current distinguishes no visible rows, no match and unavailable names",async()=>{
  for(const [result,count,unknown,pattern] of [
    ["no_visible_rows",0,0,/보이는 결과 행이 없/],
    ["no_exact_match",2,0,/읽은 2개 행 중.*없/],
    ["incomplete_names",2,1,/판별하지 못한 행 1개/],
    ["names_unavailable",2,2,/0개라는 뜻은 아니/]]){
    const f=fixture(()=>({count,unknown_name_count:unknown,full_match_ids:[],result_state:result}));
    f.room.value="합성방";await f.room.fire("input");await f.el("existing").fire("click");
    assert.match(f.el("status").textContent,pattern);
  }
});

test("UIA exact filter and render evidence are separate even on successful counts",async()=>{
  for(const [state,pattern] of [
    ["unchanged",/이전 검색어 잔상 가능/],["blank",/검색칸 화면이 비어 있음/],
    ["pixels_changed",/화면 글자 일치는 미검증/],["geometry_changed",/픽셀 비교 불가/]]){
    const f=fixture(()=>({...searchReceipt,query_evidence:"fresh_uia_filtered_results",query_render_state:state,query_render_text_verified:false}));
    f.room.value="합성방";await f.room.fire("input");await f.el("retry-input").fire("click");
    assert.match(f.el("status").textContent,/UIA 검색 확인.*새 목록 이름.*일치하는 항목 1개/);
    assert.match(f.el("status").textContent,pattern);
  }
});
