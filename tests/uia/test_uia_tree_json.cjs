const test=require("node:test"),assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const html=fs.readFileSync(new URL("../../index.html",require("node:url").pathToFileURL(__filename)),"utf8");
const script=[...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m=>m[1]).find(s=>s.includes('document.getElementById("uia-tree-"'));
const identityScript=[...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m=>m[1]).find(s=>s.includes("const uiaRoomIdentity="));
const withBinding=data=>data?.name_scope&&data.context_binding===undefined?{...data,context_binding:{
  scope:data.name_scope==="verified_chat_room"?"room":"main",foreground:true,
  x11_window:data.window_identity?.x11?.window_id||101,
  hwnd:data.window_identity?.win32?.active?.hwnd||201,win32_pid:data.window_identity?.win32?.active?.pid||301}}:data;
class Node {
  constructor(){this.events={};this.value="";this.open=false}
  addEventListener(n,f){this.events[n]=f}
  fire(n){return this.events[n]?.()}
  showModal(){this.open=true}
  close(){this.open=false;this.fire("close")}
  focus(){this.focused=true}
  select(){this.selected=true}
}
function fixture(response,clipboard=async value=>{}) {
  const nodes={},get=n=>nodes[n]??=new Node(),requests=[],copied=[];
  const world={window:new Node(),screenRefreshButton:new Node(),token:"",
    document:{getElementById:get},navigator:{clipboard:{writeText:async value=>{await clipboard(value);copied.push(value)}}},
    api:async (path,options)=>{requests.push(path);const data=await response(options);return path.includes("/names?")?withBinding(data):data},expireSession:()=>{world.token="";world.window.fire("kakao-chat-session")}};
  get("uia-diagnostic-scope").value="main";vm.runInNewContext(html.slice(html.indexOf("    function searchRenderReceipt"),html.indexOf("    function tabAttemptReceipt")),world);vm.runInNewContext(identityScript,world);vm.runInNewContext(script,world);
  return {requests,copied,el:n=>get("uia-tree-"+n),scope:(v,event="change",active=null)=>{get("uia-diagnostic-scope").value=v;if(active)get("uia-diagnostic-scope")._uiaActiveWindow=active;world.window.fire("kakao-uia-foreground")},session:t=>{world.token=t;world.window.fire("kakao-chat-session")}};
}
const tree={bounds:[1,2,400,600],total:3,name_evidence:[[3,6,0,0,0,0,0]],rows:[[1,10,20,30,40,50004,1,1,0,0,512],[3,0,0,400,600,50007,1,0,0,0,256]]};
test("authenticated viewer copies exact UIA Name snapshots and numeric rows but no tickets or images",async()=>{
  // 목적/방법: 새 읽기 전용 API의 원본 숫자 배열과 접근성 Name·출처만 표시하고 복사한다.
  const report={...tree,name_scope:"signed_in_main",names:[
    {id:1,status:"empty",source:"uia_current_name",name:""},
    {id:3,status:"read",source:"legacy_iaccessible",name:"가상 방  <보기>"},
  ]};
  const f=fixture(options=>{
    assert.equal(options.method,"POST");
    return {...report,names:report.names.map(n=>({...n,value:"discard"})),
      png:"private-png",visual_ticket:"ticket",self_open_ticket:"ticket"};
  });
  assert.equal(f.el("button").disabled,true);
  await f.el("button").fire("click");assert.equal(f.requests.length,0);
  f.session("token");await f.el("button").fire("click");
  assert.deepEqual(f.requests,["/v1/desktop/chat-send/accessibility/names?scope=auto"]);
  assert.deepEqual(JSON.parse(f.el("json").value),withBinding(report));
  assert.equal(f.el("dialog").open,true);
  await f.el("copy").fire("click");assert.deepEqual(JSON.parse(f.copied[0]),withBinding(report));
  f.el("dialog").close();assert.equal(f.el("json").value,"");assert.equal(f.el("copy").disabled,true);
});
test("logout or dialog closure invalidates outstanding snapshots",async()=>{
  // 목적/방법: 세션 종료 또는 모달 닫기 후 늦게 도착한 응답에 원본 데이터가 남지 않도록 검증한다.
  for (const action of ["logout","close"]) {
    let resolve;const f=fixture(()=>new Promise(r=>resolve=r));f.session("token");
    const pending=f.el("button").fire("click");
    if(action==="logout")f.session("");else f.el("dialog").close();
    resolve(tree);await pending;assert.equal(f.el("json").value,"");assert.equal(f.el("copy").disabled,true);
  }
});
test("snapshot errors and clipboard restrictions fail safely",async()=>{
  // 목적/방법: 조회 실패 시 복사 금지, 복사 권한 제한 시 직접 선택 복사를 안내한다.
  const f=fixture(()=>{throw Object.assign(new Error("failed"),{code:"accessibility_window_changed"})});
  f.session("token");await f.el("button").fire("click");
  assert.match(f.el("status").textContent,/accessibility_window_changed/);assert.equal(f.el("copy").disabled,true);
  const g=fixture(()=>({...tree,name_scope:"signed_in_main"}),async()=>{throw Error("denied")});g.session("token");
  await g.el("button").fire("click");await g.el("copy").fire("click");
  assert.equal(g.el("json").selected,true);assert.match(g.el("status").textContent,/직접 복사/);
});

test("search diagnostics sends only the query and displays count and raw tree",async()=>{
  // 목적/방법: 검색어 외 메시지나 전송 요청 없이 UIA 개수를 조회하고 트리 전체를 제공한다.
  const f=fixture(options=>{
    assert.equal(options.method,"POST");
    assert.deepEqual(JSON.parse(options.body),{query:"이"});
    return {count:1,candidate_rows:2,query_uia_verified:false,full_match_ids:[1],candidate_only_ids:[3],tree};
  });
  f.session("token");f.el("query").value="이";await f.el("search").fire("click");
  assert.deepEqual(f.requests,["/v1/desktop/chat-send/search-count"]);
  assert.deepEqual(JSON.parse(f.el("json").value),tree);
  assert.match(f.el("status").textContent,/검색 결과 행 1개/);
  assert.match(f.el("status").textContent,/검색어 미확인/);
  assert.match(f.el("status").textContent,/이름 100% 일치 1개 \(ID 1\)/);
});

test("login diagnostics is read-only and keeps only field metadata",async()=>{
  // 목적/방법: 로그인 요청 없이 전용 조회만 호출하고 원문·토큰·이미지를 표시하지 않는다.
  const fields={bounds:[0,0,400,640],fields_verified:true,edits:[
    {bounds:[80,220,240,30],is_password:false,enabled:true,focusable:true,focused:false},
    {bounds:[80,250,240,30],is_password:true,enabled:true,focusable:true,focused:true},
  ]};
  const f=fixture(()=>({...fields,png:"discard",token:"discard",edits:
    fields.edits.map(field=>({...field,value:"discard"}))}));
  await f.el("login").fire("click");assert.equal(f.requests.length,0);
  f.session("token");await f.el("login").fire("click");
  assert.deepEqual(f.requests,["/v1/desktop/screenshot?login_fields=true"]);
  assert.deepEqual(JSON.parse(f.el("json").value),fields);
  assert.match(f.el("status").textContent,/구분했습니다/);
  f.el("dialog").close();assert.equal(f.el("json").value,"");
});

test("owner chat standard control tree is a read-only separate diagnostic",async()=>{
  // 목적/방법: 인증된 본인 방의 숫자 트리만 표시하고 본문·이미지·동작 토큰을 복사하지 않는다.
  const meta={view:"ControlView",bounds:[0,0,1280,800],complete:true,columns:["parent"],rows:[
    [-1,50032,0,0,1280,800,1,0,0,0,0],[0,50030,0,100,1200,600,1,0,1,1,4],
  ]};
  const f=fixture(()=>({...meta,text:"private",png:"discard"}));
  await f.el("chat").fire("click");assert.equal(f.requests.length,0);
  f.session("token");await f.el("chat").fire("click");
  assert.deepEqual(f.requests,["/v1/desktop/chat-send/uia-tree"]);
  assert.deepEqual(JSON.parse(f.el("json").value),meta);
  assert.match(f.el("status").textContent,/TextPattern 본문 1개/);
  assert.equal(f.el("chat").disabled,false);
});

test("Wine flat fallback is labeled as a list, never a complete standard tree",async()=>{
  // 목적/방법: 평면 응답과 부분 표준 트리를 구별하고 확인된 숫자만 제공한다.
  const rows=[[-1,50032,0,0,1280,800,1,0,0,0,0]];
  const f=fixture(()=>({view:"FlatDescendants",bounds:[0,0,1280,800],complete:false,columns:[],rows,
    standard:{complete:false,bounds:[0,0,1280,800],rows,text:"private"}}));
  f.session("token");
  await f.el("chat").fire("click");
  assert.match(f.el("status").textContent,/하위 요소 목록 1개/);
  assert.deepEqual(JSON.parse(f.el("json").value).standard,{complete:false,bounds:[0,0,1280,800],rows});
});

test("login diagnostics prints one fixed mask and never prints a provider value",async()=>{
  // 목적/방법: 로그인 화면 필드 Name은 제공하되 임의 입력이나 길이 정보가 응답에 들어와도 무시한다.
  const f=fixture(()=>({bounds:[0,0,400,640],fields_verified:true,edits:[
    {bounds:[80,240,260,30],is_password:true,enabled:true,focusable:true,focused:false,
     name_evidence:{status:"read",source:"uia_current_name",name:"비밀번호"},
     value:"secret sample",value_mask:"********",length:8},
  ]}));
  f.session("token");
  await f.el("login").fire("click");
  const data=JSON.parse(f.el("json").value).edits[0];
  assert.equal(data.name_evidence.name,"비밀번호");
  assert.equal(data.value_mask,"*");
  assert.equal(data.input_state,"not_read");
  assert.equal(Object.hasOwn(data,"value"),false);
  assert.equal(Object.hasOwn(data,"length"),false);
});

test("room diagnostics export verified scope and allowlisted metadata in numeric and original trees",async()=>{
  // 목적/방법: 대화창 숫자 배열을 그대로 복사하고 검증 실패 단계·소유권만 보이며 비밀 값은 제외한다.
  const diag={id:1,stage:"ownership_rejected",position_ok:true,width_ok:true,navigation:true,visible:false,
    visibility_state:"offscreen_or_unavailable",native_hwnd:false,native_root:null,native_pid:null,uia_pid:true,
    hit_root:false,hit_pid:true,uia_same:false,uia_owned:false,eligible:false,password:null,enabled:true};
  const f=fixture(()=>({...tree,name_scope:"verified_chat_room",room_frame_stable:false,room_native_edit_probe:"missing",
    names:[{id:1,status:"blocked_policy",source:null,name:null,value:"secret"}],
    room_edit_diagnostics:[{...diag,value:"secret",handle:12345},{...diag,id:3}],
    token:"secret",action_ticket:"never copied",png:"never copied"}));
  f.scope("room");f.session("viewer");
  for(const btn of ["normal","button"]){
    await f.el(btn).fire("click");
    const result=JSON.parse(f.el("json").value);
    assert.equal(result.name_scope,"verified_chat_room");
    assert.equal(result.room_frame_stable,false);
    assert.equal(result.room_native_edit_probe,"missing");
    assert.deepEqual(result.room_edit_diagnostics,[diag]);
    assert.equal(result.png,undefined);assert.equal(result.action_ticket,undefined);
    if(btn==="normal")assert.equal(result.names,undefined);
    else assert.equal(result.names[0].value,undefined);
    assert.match(f.el("status").textContent,/현재 대화창 읽기 전용.*적격 0개/);
    f.el("dialog").close();
  }
});

test("raw room identity and Edit hit paths copy exact same-process IDs, never foreign identifiers or arbitrary fields",async()=>{
  const ref={state:"same_process",hwnd:48879,pid:555,class_name:"KakaoWindow",rect:[1,2,380,640],is_active:true};
  const foreign={state:"foreign_process",hwnd:987654,pid:987653,class_name:"NEVER-COPY-FOREIGN",rect:[3,4,380,640],is_active:false};
  const redacted={state:"foreign_process",hwnd:null,pid:null,class_name:null,rect:null,is_active:null};
  const absent={state:"absent",hwnd:null,pid:null,class_name:null,rect:null,is_active:null};
  const unknown={...absent,state:"unavailable"};
  const identity={x11:{window_id:123456,pid:444,rect:[1,2,380,640]},win32:{active:ref,root:ref,root_owner:absent,
    uia_root:{role:50032,native_window:ref,pid_state:"same"}}};
  const hit={id:1,center:[15,22],native_window:ref,uia_pid_state:"unavailable",hit:foreign,root:foreign,parent:unknown,
    owner:absent,root_owner:{...absent,state:"not_sampled"},hit_root_same:false,hit_pid_same:null,uia_compare:"compare_unavailable"};
  const f=fixture(()=>({...tree,name_scope:"verified_chat_room",window_identity:{...identity,token:"secret"},
    room_edit_hits:[{...hit,private_text:"secret",center:[15,22]},{...hit,id:1},{...hit,id:3},{...hit,id:4}]}));
  f.scope("room");f.session("viewer");
  for(const btn of ["normal","button"]){
    await f.el(btn).fire("click");
    const value=JSON.parse(f.el("json").value);
    assert.deepEqual(value.window_identity,identity);
    assert.deepEqual(value.room_edit_hits,[{...hit,hit:redacted,root:redacted}]);
    assert.doesNotMatch(f.el("json").value,/987654|987653|NEVER-COPY-FOREIGN|secret/);
    f.el("dialog").close();
  }
});
test("main raw tree never exports unexpected room identity fields",async()=>{
  const f=fixture(()=>({...tree,name_scope:"signed_in_main",room_edit_hits:[{id:1}]}));
  f.session("viewer");await f.el("button").fire("click");
  const data=JSON.parse(f.el("json").value);
  assert.equal(data.window_identity,undefined);assert.equal(data.room_edit_hits,undefined);
});

test("room identity client also hides falsely labelled same-process PID mismatch",async()=>{
  const active={state:"same_process",hwnd:100,pid:300,class_name:"EVA_Window",rect:[1,2,380,640],is_active:true};
  const mislabeled={...active,hwnd:999999,pid:999998,class_name:"BADCLASS",is_active:false};
  const f=fixture(()=>({...tree,name_scope:"verified_chat_room",
    window_identity:{x11:{window_id:123,pid:15,rect:[1,2,380,640]},
      win32:{active,root:active,root_owner:mislabeled,uia_root:{role:50032,native_window:active,pid_state:"same"}}},
    room_edit_hits:[{id:1,center:[15,22],native_window:mislabeled,hit:mislabeled,root:mislabeled,parent:mislabeled,owner:mislabeled,
      root_owner:mislabeled,uia_pid_state:"different",hit_root_same:false,hit_pid_same:false,uia_compare:"different"}]}));
  f.scope("room");f.session("viewer");await f.el("button").fire("click");
  const data=JSON.parse(f.el("json").value);
  assert.equal(data.window_identity.win32.root_owner.state,"unavailable");
  assert.equal(data.room_edit_hits[0].hit.hwnd,null);
  assert.doesNotMatch(f.el("json").value,/999999|999998|BADCLASS/);
});

test("explicit main/room scope labels and context binding separate numeric and original JSON",async()=>{
  const f=fixture(()=>({...tree,name_scope:"verified_chat_room",window_contexts:{
    main:{state:"not_found",x11:{window_id:999},win32:{hwnd:999}},
    room:{state:"verified",x11:{window_id:101,pid:12,rect:[0,0,380,640]},
      win32:{hwnd:201,pid:301,rect:[0,0,380,640],foreground:true}}
  }}));
  f.session("token");await f.el("button").fire("click");
  assert.equal(f.el("json").value,"");
  assert.match(f.el("status").textContent,/accessibility_scope_mismatch/);
  f.scope("room");await f.el("button").fire("click");
  const value=JSON.parse(f.el("json").value);
  assert.equal(value.context_binding.scope,"room");
  assert.equal(value.window_contexts.main.x11,null);
  assert.equal(value.window_contexts.main.win32,null);
  assert.equal(value.window_contexts.room.win32.hwnd,201);
  assert.match(f.el("title").textContent,/열린 대화창/);
  assert.deepEqual(f.requests,["/v1/desktop/chat-send/accessibility/names?scope=auto","/v1/desktop/chat-send/accessibility/names?scope=auto"]);
});

test("JSON copies only coordinate context verified against aligned numeric rows",async()=>{
  const c={x11_origin:[0,0],aligned_origin:[1,2],rows:tree.rows.map(([id,x,y,w,h])=>({
    id,window_relative:[x+1,y+2,w,h],absolute:[x+1,y+2,w,h]}))};
  const f=fixture(()=>({...tree,name_scope:"signed_in_main",coordinate_context:{...c,secret:"discard"}}));
  f.session("viewer");await f.el("normal").fire("click");
  assert.deepEqual(JSON.parse(f.el("json").value).coordinate_context,c);
});

test("both raw tree buttons read selected room scope after mobile input",async()=>{
  const f=fixture(()=>({...tree,name_scope:"verified_chat_room"}));
  f.session("viewer");f.scope("room","input");
  for(const btn of ["normal","button"]){
    await f.el(btn).fire("click");
    assert.match(f.requests.at(-1),btn==="normal"?/scope=auto&bubbles=false$/:/scope=auto$/);
    assert.match(f.el("status").textContent,/열린 대화창/);
    f.el("dialog").close();
  }
});

test("room original JSON retains each readonly bubble provider separately; geometry JSON does not",async()=>{
  const f=fixture(()=>({...tree,name_scope:"verified_chat_room",room_frame_stable:true,
    rows:[[1,10,100,120,24,50004,1,0,0,0,0]],total:1,
    names:[{id:1,status:"blocked_policy",source:null,name:null}],
    room_bubble_reads:[{id:1,proof:"value_readonly",name:"",value:"합성",text:null,secret:"ignored"}]}));
  f.scope("room");f.session("viewer");
  await f.el("button").fire("click");
  const raw=JSON.parse(f.el("json").value);
  assert.deepEqual(raw.room_bubble_reads,[{id:1,proof:"value_readonly",name:"",value:"합성",text:null}]);
  f.el("dialog").close();
  await f.el("normal").fire("click");
  assert.equal(JSON.parse(f.el("json").value).room_bubble_reads,undefined);
  assert.match(f.requests.at(-1),/scope=auto&bubbles=false$/);
});

test("explicit bound room native-only receipt retains readonly values without image or tickets",async()=>{
  const bubble={id:1,proof:"value_readonly",name:"",value:"합성 본문",text:null};
  const f=fixture(()=>({...tree,name_scope:"verified_chat_room",requested_scope:"room",
    frame_stable:false,room_frame_stable:false,total:1,rows:[[1,10,100,120,24,50004,1,0,0,0,0]],
    names:[{id:1,status:"blocked_policy",source:null,name:null}],
    room_bubble_reads:[bubble],action_ticket:"discard"}));
  f.scope("room");f.session("viewer");await f.el("button").fire("click");
  const raw=JSON.parse(f.el("json").value);
  assert.equal(raw.frame_stable,false);
  assert.deepEqual(raw.room_bubble_reads,[bubble]);
  assert.equal(raw.png,undefined);assert.equal(raw.action_ticket,undefined);
  assert.match(f.el("status").textContent,/화면과 결합하지 않은 UIA/);
  f.el("dialog").close();await f.el("normal").fire("click");
  assert.equal(JSON.parse(f.el("json").value).room_bubble_reads,undefined);
});

test("provider diagnostics JSON allowlists metadata and text proof, rejects duplicate and wrong roles, geometry excludes text",async()=>{
  const blank={status:"empty",hr:0,type:8,length:0,secret:"must_not_copy"};
  const sources=Object.fromEntries(["uia_name_property","uia_current_name","uia_value_property","uia_value_pattern","legacy_name","legacy_value","uia_text","msaa_name","msaa_value"].map(k=>[k,blank]));
  const item={id:8,proof:"static_text",name:"오전 6:56",value:null,text:null};
  const f=fixture(()=>({...tree,name_scope:"verified_chat_room",room_frame_stable:true,
    rows:[[8,10,150,90,24,50020,1,0,0,0,0],[9,10,200,10,10,50000,1,0,0,0,0],[10,10,250,80,20,50020,1,0,0,0,0]],total:3,
    room_text_reads:[item,{...item,id:9,name:"must_not_copy"},{...item,id:10},{...item,id:10}],
    room_provider_diagnostics:[{id:8,sources},{id:9,sources},{id:10,sources},{id:10,sources}],action_ticket:"must_not_copy"}));
  f.scope("room");f.session("viewer");await f.el("button").fire("click");
  const raw=JSON.parse(f.el("json").value);assert.deepEqual(raw.room_text_reads,[item]);
  assert.equal(raw.room_provider_diagnostics.length,1);assert.equal(raw.room_provider_diagnostics[0].id,8);
  assert.equal(raw.room_provider_diagnostics[0].sources.uia_current_name.length,0);
  assert.doesNotMatch(f.el("json").value,/must_not_copy/);
  f.el("dialog").close();await f.el("normal").fire("click");
  assert.equal(JSON.parse(f.el("json").value).room_text_reads,undefined);
  assert.equal(JSON.parse(f.el("json").value).room_provider_diagnostics,undefined);
});

test("main provider JSON is confined to a verified main and visible ordinary text",async()=>{
  const blank={status:"empty",hr:0,type:8,length:0,secret:"not_copied"};
  const sources=Object.fromEntries(["uia_name_property","uia_current_name","uia_value_property","uia_value_pattern","legacy_name","legacy_value","uia_text","msaa_name","msaa_value"].map(k=>[k,blank]));
  for(const scope of ["signed_in_main","main_unverified"]){
    const f=fixture(()=>({...tree,name_scope:scope,rows:[[1,10,80,120,24,50035,1,0,0,0,0],[2,10,250,80,20,50004,1,0,0,0,0]],total:2,
      main_text_reads:[{id:1,proof:"static_text",name:"일반",value:null,text:null},{id:2,proof:"static_text",name:"not_copied",value:null,text:null}],
      main_provider_diagnostics:[{id:1,sources},{id:2,sources}]}));
    f.session("viewer");await f.el("button").fire("click");const raw=JSON.parse(f.el("json").value);
    if(scope==="signed_in_main"){
      assert.deepEqual(raw.main_text_reads,[{id:1,proof:"static_text",name:"일반",value:null,text:null}]);
      assert.equal(raw.main_provider_diagnostics.length,1);assert.equal(raw.main_provider_diagnostics[0].id,1);
    }else{assert.equal(raw.main_text_reads,undefined);assert.equal(raw.main_provider_diagnostics,undefined);}
    assert.doesNotMatch(f.el("json").value,/not_copied/);
    f.el("dialog").close();await f.el("normal").fire("click");assert.equal(JSON.parse(f.el("json").value).main_text_reads,undefined);
  }
});

test("auto-scoped raw JSON retains independent scope receipt, strips extras and suppresses unverified getters",async()=>{
  const meta={status:"empty",hr:0,type:8,length:0};
  const sources=Object.fromEntries(["uia_name_property","uia_current_name","uia_value_property","uia_value_pattern","legacy_name","legacy_value","uia_text","msaa_name","msaa_value"].map(k=>[k,meta]));
  const receipt={id:1,role:50020,offscreen:0,password:0,offscreen_hr:-2147467263,password_hr:-2147467263,offscreen_getter:-1,password_getter:-1};
  for(const scope of ["main","room"]){
    const f=fixture(()=>({...tree,name_scope:scope==="main"?"signed_in_main":"verified_chat_room",requested_scope:"auto",room_frame_stable:true,
      rows:[[1,10,100,120,24,50020,0,0,0,0,0]],total:1,[scope+"_text_reads"]:[{id:1,proof:"static_text",name:"합성",value:null,text:null}],
      [scope+"_provider_diagnostics"]:[{id:1,sources}],[scope+"_provider_scope"]:[{...receipt,secret:"ignored"}]}));
    f.scope(scope);f.session("viewer");await f.el("button").fire("click");const raw=JSON.parse(f.el("json").value);
    assert.deepEqual(raw[scope+"_provider_scope"],[receipt]);assert.equal(raw[scope+"_text_reads"][0].name,"합성");
    assert.doesNotMatch(f.el("json").value,/ignored/);
    f.el("dialog").close();await f.el("normal").fire("click");assert.equal(JSON.parse(f.el("json").value)[scope+"_provider_scope"],undefined);
  }
});

test("unknown active window raw JSON retains facts and suppresses protected values and actions",async()=>{
  const active={scope:"popup_or_unverified",title:"합성 창",x11_window:101,hwnd:201};
  const data={...tree,name_scope:"verified_kakao_window",context_binding:{scope:"window",x11_window:101,hwnd:201,win32_pid:301,foreground:true},
    active_window:active,requested_scope:"auto",password_ids:[1],operation_facts:{provider_available:true,element_count:3,visible_count:2,
      header_count:0,edit_count:1,history_count:0,button_count:0,room_structure_verified:false,native_edit_probe:"missing",password_geometry_complete:true},
    names:[{id:1,status:"read",source:"uia_current_name",name:"sensitive fixture"},{id:3,status:"read",source:"uia_current_name",name:"ordinary"}],
    action_ticket:"ignored",png:"ignored"};
  const f=fixture(()=>data);f.scope("window","change",active);f.session("token");
  await f.el("button").fire("click");let raw=JSON.parse(f.el("json").value);
  assert.equal(raw.name_scope,"verified_kakao_window");assert.deepEqual(raw.operation_facts,data.operation_facts);
  assert.equal(raw.names[0].name,null);assert.equal(raw.names[1].name,"ordinary");
  assert.equal(raw.action_ticket,undefined);assert.equal(raw.png,undefined);
  await f.el("normal").fire("click");raw=JSON.parse(f.el("json").value);
  assert.equal(raw.names,undefined);assert.equal(raw.operation_facts.element_count,3);
});

test("explicit composer diagnosis exposes provider text only in an active room, never an action ticket",async()=>{
  const active={scope:"room",title:"합성방",x11_window:101,hwnd:201};
  const names=["uia_current_name","uia_name_property","uia_value_property","uia_value_pattern","uia_text","legacy_name","legacy_value","msaa_value","win32_value","child_name"];
  const text="새 문구?? 🩷";
  const sources=names.map(source=>source==="uia_value_property"?{source,status:"read",length:text.length,text}:{source,status:"unavailable",length:-1,text:null});
  const containers=[{role:50033,state:"read",rect:[0,440,410,600],row_id:43,relation:"geometry_contains_edit",sources:sources.slice(0,7)}, {role:50026,state:"read",rect:[10,450,400,510],row_id:44,relation:"geometry_contains_edit",sources:sources.slice(0,7)}];
  const report={state:"read",active_window:active,row_id:45,rect:[10,450,400,510],value_state:"nonempty",focus_proof:"unavailable",pointer:"same_pid_background",send_button_count:1,send_enabled:true,sources,containers};
  const f=fixture(async()=>({...report,action_ticket:"discard",sources:sources.map(x=>({...x,token:"discard"}))}));
  f.session("token");assert.equal(f.el("composer").disabled,true);await f.el("composer").fire("click");assert.equal(f.requests.length,0);
  f.scope("room","change",active);assert.equal(f.el("composer").disabled,false);
  await f.el("composer").fire("click");assert.deepEqual(f.requests,["/v1/desktop/chat-send/accessibility/composer"]);
  assert.deepEqual(JSON.parse(f.el("json").value),report);
  report.provider_calls={value_hr:0,document_hr:-2147024809,text_path:"none"};
  await f.el("composer").fire("click");
  assert.deepEqual(JSON.parse(f.el("json").value).provider_calls,report.provider_calls);
  report.provider_calls.text_path="untrusted";
  await f.el("composer").fire("click");
  assert.match(f.el("status").textContent,/composer_diagnostic_invalid/);
  f.session("");assert.equal(f.el("json").value,"");assert.equal(f.el("composer").disabled,true);
});

test("previously confirmed same room can use generic raw tree when room provider unavailable",async()=>{
  const active={scope:"room",title:"합성 방",x11_window:101,hwnd:201,room_evidence:"previously_verified_exact"};
  const data={...tree,name_scope:"verified_kakao_window",requested_scope:"auto",active_window:active,
    context_binding:{scope:"window",x11_window:101,hwnd:201,win32_pid:301,foreground:true},
    room_read_fallback:"room_provider_unavailable",password_ids:[],
    names:[{id:1,status:"empty",source:"uia_current_name",name:""},{id:3,status:"read",source:"uia_current_name",name:"합성"}],
    operation_facts:{provider_available:true,element_count:3,visible_count:2,header_count:1,edit_count:0,history_count:0,button_count:0,room_structure_verified:false,native_edit_probe:"missing",password_geometry_complete:true}};
  const f=fixture(()=>data);f.session("viewer");f.scope("room","observe",active);await f.el("button").fire("click");
  const raw=JSON.parse(f.el("json").value);
  assert.equal(raw.room_read_fallback,"room_provider_unavailable");
  assert.equal(raw.active_window.scope,"room");assert.equal(raw.context_binding.scope,"window");
  assert.equal(raw.names.length,2);assert.equal(raw.room_bubble_reads,undefined);
  assert.match(f.el("status").textContent,/전용 공급자 미제공/);
});

test("composer ambiguity returns every geometry and the separately validated readable providers",async()=>{
  const active={scope:"room",title:"합성 방",x11_window:101,hwnd:201};
  const allowed=["uia_current_name","uia_name_property","uia_value_property","uia_value_pattern","uia_text","legacy_name","legacy_value","msaa_value","win32_value","child_name"];
  const sources=allowed.map(source=>({source,status:"unavailable",length:-1,text:null}));
  const containers=[50033,50026].map(role=>({role,state:"missing",rect:null,row_id:null,relation:null,sources:[]}));
  const receipt={state:"candidates",active_window:active,bounds:[0,0,800,600],reason:"multiple_or_duplicate_geometry",
    footer_candidate_count:2,native_probe_count:2,candidates:[
    {rect:[20,160,200,190],row_ids:[1],footer_geometry:false,state:"outside_footer_geometry",sources:[]},
    {rect:[10,485,790,549],row_ids:[2,3],footer_geometry:true,state:"read",native_candidate_count:2,
      sources,containers,value_state:"unavailable",focus_proof:"unavailable",pointer:"unavailable",send_button_count:1,send_enabled:true},
    {rect:[15,490,780,542],row_ids:[4],footer_geometry:true,state:"native_candidate_rejected",sources:[]}],action_ticket:"discard"};
  const f=fixture(()=>receipt);f.session("viewer");f.scope("room","observe",active);
  await f.el("composer").fire("click");
  const report=JSON.parse(f.el("json").value);
  assert.equal(report.state,"candidates");assert.equal(report.candidates.length,3);
  assert.deepEqual(report.candidates[1].row_ids,[2,3]);assert.equal(report.candidates[1].sources.length,10);
  assert.equal(report.candidates[2].sources.length,0);assert.equal(report.row_id,undefined);
  assert.equal(report.action_ticket,undefined);assert.match(f.el("status").textContent,/단일 판정 미확인/);
  receipt.candidates[2].sources=[{source:"uia_value_property",status:"read",length:6,text:"hidden"}];
  await f.el("composer").fire("click");
  assert.doesNotMatch(f.el("json").value,/hidden/);assert.match(f.el("status").textContent,/composer_diagnostic_invalid/);
});
test("composer zero-footer response lists visible geometry without a native probe",async()=>{
  const active={scope:"room",title:"합성 방",x11_window:101,hwnd:201};
  const data={state:"candidates",active_window:active,bounds:[0,0,1280,800],reason:"no_footer_geometry",
    footer_candidate_count:0,native_probe_count:0,candidates:[{rect:[90,340,180,357],row_ids:[8],
      footer_geometry:false,state:"outside_footer_geometry",sources:[]}]};
  const f=fixture(()=>data);f.session("viewer");f.scope("room","observe",active);
  await f.el("composer").fire("click");
  assert.deepEqual(JSON.parse(f.el("json").value),data);
  assert.match(f.el("status").textContent,/하단 후보 0곳/);
});

test("native Edit outside the aligned window border is shown as a read-only geometry observation",async()=>{
  const active={scope:"room",title:"합성 방",x11_window:101,hwnd:201};
  const sources=["uia_current_name","uia_name_property","uia_value_property","uia_value_pattern","uia_text","legacy_name","legacy_value","msaa_value","win32_value","child_name"].map(source=>({source,status:"unavailable",length:-1,text:null}));
  const containers=[50033,50026].map(role=>({role,state:"missing",rect:null,row_id:null,relation:null,sources:[]}));
  const data={state:"read",active_window:active,row_id:2,rect:[0,700,1280,784],value_state:"unavailable",
    focus_proof:"unavailable",pointer:"unavailable",send_button_count:1,send_enabled:true,sources,containers,
    bounds:[0,0,1280,800],aligned_bounds:[8,0,1264,800],
    edit_geometry:[{row_ids:[2],rect:[0,700,1280,784],footer_geometry:true,in_aligned_view:false,state:"read"}]};
  const f=fixture(()=>data);f.session("viewer");f.scope("room","observe",active);
  await f.el("composer").fire("click");
  const report=JSON.parse(f.el("json").value);
  assert.deepEqual(report.aligned_bounds,data.aligned_bounds);assert.equal(report.edit_geometry[0].in_aligned_view,false);
  assert.equal(report.sources.length,10);
});
