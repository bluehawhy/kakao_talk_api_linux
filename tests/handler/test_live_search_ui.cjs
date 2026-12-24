const test=require("node:test"), assert=require("node:assert/strict"), fs=require("node:fs"), vm=require("node:vm");
const html=fs.readFileSync(require("node:path").join(__dirname,"../../index.html"),"utf8");
const script=[...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(x=>x[1]).find(x=>x.includes('getElementById("live-search-"+id)'));
class Node{
  constructor(){this.events={};this.value="";this.disabled=false;}
  addEventListener(name,fn){this.events[name]=fn;}
  fire(name){return this.events[name]?.();}
}
function setup(reply) {
  const nodes={}, get=id=>nodes[id]??=new Node(),calls=[];
  const context={document:{getElementById:get},window:new Node(),screenRefreshButton:new Node(),expireSession(){},
    crypto:{randomUUID:()=> "e1bde43a-ef95-4d26-8d80-22d8769bcc0a"},token:"viewer",
    api:async (path,options)=>{assert.ok(["/v1/desktop/chat-send/live-search","/v1/desktop/chat-send/live-search?deferred=true"].includes(path));
      const body=JSON.parse(options.body);calls.push(body);return reply(body);}};
  vm.runInNewContext(html.slice(html.indexOf("    // A deferred public-tab"),html.indexOf("    function supportedButton")),context);
  vm.runInNewContext(script,context);
  return {get:id=>get("live-search-"+id),calls,context};
}
test("requires explicit separate requests for tab, query and read-only results",async()=>{
  // 목적/방법: 탭이 이미 열려 있으면 전환 통과 문구가 없고, 검색어 타이핑/결과 확인의 요청이 자동으로 실행되지 않는다.
  const f=setup(b=>({tab:{state:"already_on_chats",tab_ticket:"tab"},
    query:{state:"query_verified",query_ticket:"query"},results:{state:"results_exact",visible_rows:1,exact_rows:[1]}})[b.stage]);
  f.get("query").value="합성 검색";
  await f.get("write").fire("click");
  assert.equal(f.calls.length,0);
  await f.get("tab").fire("click");
  assert.match(f.get("status").textContent,/전환 검수는 미실행/);
  f.get("query").fire("input");
  await f.get("write").fire("click");
  assert.match(f.get("status").textContent,/결과 검수는 아직/);
  assert.equal(f.calls.length,2);
  f.get("kind").value="group";
  await f.get("results").fire("click");
  assert.deepEqual(f.calls,[{stage:"tab"},{stage:"query",tab_ticket:"tab",query:"합성 검색",request_id:"e1bde43a-ef95-4d26-8d80-22d8769bcc0a"},
    {stage:"results",tab_ticket:"tab",query_ticket:"query",expected_kind:"group"}]);
  assert.match(f.get("status").textContent,/방은 열지 않았어요/);
});
test("failed query and session change discard dependent result evidence",async()=>{
  // 목적/방법: 입력 검증 실패, 계정 세션 교체 이후에는 이전 UI 결과를 보고 새 동작을 요청하지 못하는지 확인한다.
  const f=setup(b=>{if(b.stage==="tab")return {state:"tab_verified",tab_ticket:"tab"};throw {code:"search_focus_unverified"};});
  await f.get("tab").fire("click");
  f.get("query").value="합성 검색";
  f.get("query").fire("input");
  await f.get("write").fire("click");
  await f.get("results").fire("click");
  assert.equal(f.calls.length,2);
  assert.equal(f.get("results").disabled,true);
  assert.match(f.get("status").textContent,/자동 재시도하지 않아요/);
  f.context.window.fire("kakao-chat-session");
  assert.equal(f.get("query").value,"");
  assert.equal(f.get("write").disabled,true);
});

test("a repaint is setup, not tab success or automatic click",async()=>{
  // 목적/방법: 화면을 복구한 결과로 티켓이나 자동 클릭이 생기지 않고, 다음 명시 클릭만 탭 전환을 요청한다.
  let attempts=0;
  const f=setup(()=>++attempts===1 ? {state:"repaint_ready",after:"friends"} :
    {state:"tab_verified",after:"chats",tab_ticket:"tab"});
  await f.get("tab").fire("click");
  assert.match(f.get("status").textContent,/화면만 복구/);
  assert.equal(f.get("write").disabled,true);
  f.get("query").value="합성 검색";
  await f.get("write").fire("click");
  assert.equal(f.calls.length,1);
  await f.get("tab").fire("click");
  assert.equal(f.calls.length,2);
  assert.match(f.get("status").textContent,/실제 전환/);
});

test("keyboard motion requires its own click and discards old proofs",async()=>{
  // 목적/방법: 별도 키보드 검수의 요청에 검색어나 결과 티켓이 없고
  // 이전 입력·결과 증표를 사용해 추가 동작을 하지 않는지 확인한다.
  const f=setup(b=>({tab:{state:"already_on_chats",tab_ticket:"tab"},
    query:{state:"query_verified",query_ticket:"query"},
    motion:{state:"keyboard_motion_verified",focus_restored:false}})[b.stage]);
  await f.get("motion").fire("click");
  assert.equal(f.calls.length,0);
  await f.get("tab").fire("click");
  f.get("query").value="합성 검색";
  f.get("query").fire("input");
  await f.get("write").fire("click");
  await f.get("motion").fire("click");
  assert.deepEqual(f.calls[2],{stage:"motion",tab_ticket:"tab",
    request_id:"e1bde43a-ef95-4d26-8d80-22d8769bcc0a"});
  assert.match(f.get("status").textContent,/입력이나 전송은 하지 않았어요/);
  assert.equal(f.get("results").disabled,true);
  assert.equal(f.get("motion").disabled,true);
  await f.get("results").fire("click");
  assert.equal(f.calls.length,3);
});

test("Wine Tab, X11 Tab and literal X11 ASCII are independent explicit stages",async()=>{
  // 목적/방법: 각 버튼이 한 건의 독립 요청만 하며, 특정 진단이 실패해도
  // 다른 전송 경로나 검색어 입력으로 자동 넘어가지 않는지 본다.
  const f=setup(b=>({tab:{state:"already_on_chats",tab_ticket:"tab"},
    motion_x11:{state:"keyboard_motion_inconclusive"},
    ascii_x11:{state:"keyboard_ascii_verified"}})[b.stage]);
  await f.get("ascii-x11").fire("click");
  assert.equal(f.calls.length,0);
  await f.get("tab").fire("click");
  await f.get("motion-x11").fire("click");
  await f.get("ascii-x11").fire("click");
  assert.deepEqual(f.calls.map(c=>c.stage),["tab","motion_x11"]);
  assert.match(f.get("status").textContent,/확인하지 못했어요/);
  await f.get("tab").fire("click");
  f.get("query").value="무관한 내용";
  await f.get("ascii-x11").fire("click");
  assert.deepEqual(f.calls[3],{stage:"ascii_x11",tab_ticket:"tab",
    request_id:"e1bde43a-ef95-4d26-8d80-22d8769bcc0a"});
  assert.match(f.get("status").textContent,/방을 열거나 전송하지/);
});

test("X11 search Edit refocus is explicit and never falls back to another key stage",async()=>{
  // 목적/방법: 검색창 재포커스는 명시 버튼만 시작하고, 해당 검수 실패로
  // 기존 X11 입력이나 결과 검수가 연쇄 실행되지 않는지 확인한다.
  const f=setup(b=>{
    if(b.stage==="tab") return {state:"already_on_chats",tab_ticket:"tab"};
    throw {code:"server_keyboard_post_click_empty_unverified",
      detail:{keyboard_preflight:{focus_click_attempted:true,key_attempted:false}}};
  });
  await f.get("ascii-focus-x11").fire("click");
  assert.equal(f.calls.length,0);
  await f.get("tab").fire("click");
  f.get("query").value="무관한 내용";
  await f.get("ascii-focus-x11").fire("click");
  assert.deepEqual(f.calls[1],{stage:"ascii_focus_x11",tab_ticket:"tab",
    request_id:"e1bde43a-ef95-4d26-8d80-22d8769bcc0a"});
  await f.get("ascii-x11").fire("click");
  await f.get("results").fire("click");
  assert.equal(f.calls.length,2);
  assert.match(f.get("status").textContent,/자동 재시도하지 않아요/);
  assert.match(f.get("status").textContent,/a는 누르지 않았어요/);
});

test("editing an existing search is explicit and field/list change is only partial",async()=>{
  // 목적/방법: 기존 검색어를 바꿀 수 있는 버튼은 경고 제목으로 구별한다.
  // 두 버튼은 다른 명시 요청이며 저장이나 검색결과 선택으로 이어지지 않는다.
  assert.match(html,/id="live-search-ascii-append-x11"[^>]*>[^<]*검색어 바뀔 수 있음/);
  assert.match(html,/id="live-search-ascii-focus-append-x11"[^>]*>[^<]*검색어 바뀔 수 있음/);
  const f=setup(b=>({tab:{state:"already_on_chats",tab_ticket:"tab"},
    ascii_append_x11:{state:"keyboard_ascii_partial"},
    ascii_focus_append_x11:{state:"keyboard_ascii_verified"}})[b.stage]);
  await f.get("ascii-append-x11").fire("click");
  assert.equal(f.calls.length,0);
  await f.get("tab").fire("click");
  f.get("query").value="전달하지 않는 기존 UI 문구";
  await f.get("ascii-append-x11").fire("click");
  assert.deepEqual(f.calls[1],{stage:"ascii_append_x11",tab_ticket:"tab",
    request_id:"e1bde43a-ef95-4d26-8d80-22d8769bcc0a"});
  assert.match(f.get("status").textContent,/a 입력과 실제 검색 목록 변화는 확인하지 못했어요/);
  await f.get("results").fire("click");
  await f.get("ascii-focus-append-x11").fire("click");
  assert.equal(f.calls.length,2);
  await f.get("tab").fire("click");
  await f.get("ascii-focus-append-x11").fire("click");
  assert.equal(f.calls[3].stage,"ascii_focus_append_x11");
  assert.match(f.get("status").textContent,/^검색창에서/);
});

test("owned result changes do not claim input text or grant an open action",async()=>{
  // 목적/방법: 결과 행 변화가 확인돼도 검색칸 a는 확인되지 않았다고
  // 알리고, 방 열기나 별도 결과 요청을 자동 실행하지 않는다.
  const f=setup(b=>({tab:{state:"already_on_chats",tab_ticket:"tab"},
    ascii_append_x11:{state:"keyboard_search_results_changed"}})[b.stage]);
  await f.get("tab").fire("click");
  await f.get("ascii-append-x11").fire("click");
  assert.match(f.get("status").textContent,/실제 검색 목록이 달라진 건 확인/);
  assert.match(f.get("status").textContent,/검색칸에 a가 들어갔는지는 확인하지 못했어요/);
  await f.get("results").fire("click");
  assert.equal(f.calls.length,2);
});

test("title scan reads only current rows and never triggers search or room actions",async()=>{
  // 목적/방법: 읽기만 버튼이 입력값을 서버 비교 기준으로만 보내고
  // 새 검색 실행, 결과 열기 또는 메시지 전송 요청으로 이어지지 않는다.
  const f=setup(b=>({tab:{state:"already_on_chats",tab_ticket:"tab"},
    title_scan:{state:"visible_result_title_scan",visible_rows:7,verified_titles:5,exact_rows:[2],
      visible_titles_complete:false}})[b.stage]);
  await f.get("tab").fire("click");
  f.get("query").value="비교 기준";
  f.get("query").fire("input");
  await f.get("title-scan").fire("click");
  assert.deepEqual(f.calls,[{stage:"tab"},{stage:"title_scan",tab_ticket:"tab",query:"비교 기준"}]);
  assert.match(f.get("status").textContent,/7건 중 제목 5건 확인/);
  assert.match(f.get("status").textContent,/미확인 제목 있음/);
  assert.match(f.get("status").textContent,/검색어를 입력하거나 방을 열지 않았어요/);
  assert.equal(f.get("results").disabled,true);
});

test("keyboard tab directions call only their fixed authenticated stage, not legacy click",async()=>{
  const f=setup(b=>b.stage==="keyboard_chats"?
    {state:"keyboard_tab_verified",after:"chats",chat_list_ready:false,
     input_timeline:{first_rendered_target_capture_ms:[155,180]}}:
    {state:"keyboard_tab_already_selected",after:"friends"});
  f.get("query").value="웹 검색값";
  await f.get("keyboard-chats").fire("click");
  assert.match(f.get("status").textContent,/키보드로 채팅 탭 전환.*155~180ms.*목록 준비: 미확인/);
  assert.equal(f.get("write").disabled,true);
  await f.get("keyboard-friends").fire("click");
  assert.match(f.get("status").textContent,/이미 친구 탭.*키를 보내거나 전환 시간을 측정하지 않았어요/);
  assert.deepEqual(f.calls.map(x=>[x.stage,Object.keys(x).sort()]),
    [["keyboard_chats",["request_id","stage"]],["keyboard_friends",["request_id","stage"]]]);
});
