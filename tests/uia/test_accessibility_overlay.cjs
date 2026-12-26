const test=require("node:test"), assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const html=fs.readFileSync(new URL("../../index.html",require("node:url").pathToFileURL(__filename)),"utf8");
const script=[...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m=>m[1]).find(s=>s.includes('const el = id => document.getElementById("uia-inspect-"'));
const identityScript=[...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m=>m[1]).find(s=>s.includes("const uiaRoomIdentity="));
const withBinding=data=>data?.name_scope&&data.context_binding===undefined?{...data,context_binding:{
  scope:data.name_scope==="verified_chat_room"?"room":"main",foreground:true,
  x11_window:data.window_identity?.x11?.window_id||101,
  hwnd:data.window_identity?.win32?.active?.hwnd||201,win32_pid:data.window_identity?.win32?.active?.pid||301}}:data;
class Node {
  constructor(){this.children=[];this.events={};this.attrs={};this.style={setProperty:(key,value)=>this.style[key]=value};this.scrolls=0}
  addEventListener(n,f){this.events[n]=f}
  fire(n){return this.events[n]?.()}
  append(...x){this.children.push(...x)}
  replaceChildren(){this.children=[]}
  setAttribute(n,v){this.attrs[n]=v}
  removeAttribute(n){delete this[n]}
  scrollIntoView(){this.scrolls++}
  close(){this.open=false;this.fire("close")}
  showModal(){this.open=true}
}
function fixture(api){
  const nodes={}, get=n=>nodes[n]??=new Node(), revoked=[], requests=[], requestOptions=[];
  const world={window:new Node(),screenRefreshButton:new Node(),ocrNotice:new Node(),token:"",atob,Uint8Array,Blob,
    document:{getElementById:get,createElement:()=>new Node(),createElementNS:()=>new Node()},
    URL:{createObjectURL:()=>"blob:fixture",revokeObjectURL:x=>revoked.push(x)},
    api:async (path,options)=>{requests.push(path);requestOptions.push(options);const data=await api(path,options);return path.includes("/names?")?withBinding(data):data},expireSession:()=>{}};
  world.window.matchMedia=()=>({matches:true});
  get("uia-diagnostic-scope").value="main";vm.runInNewContext(identityScript,world);vm.runInNewContext(script,world);
  return {world,requests,requestOptions,revoked,el:n=>get("uia-inspect-"+n),scope:(v,event="change",active=null)=>{get("uia-diagnostic-scope").value=v;if(active)get("uia-diagnostic-scope")._uiaActiveWindow=active;world.window.fire("kakao-uia-foreground")},session:t=>{world.token=t;world.window.fire("kakao-chat-session")}};
}
const example={total:2,bounds:[0,0,400,640],png:"AA==",name_scope:"signed_in_main",names:[
  {id:1,status:"read",source:"uia_current_name",name:"채팅"},
  {id:2,status:"read",source:"legacy_iaccessible",name:"시험  <b>합성</b>"},
],rows:[
  [1,12,40,30,30,50000,1,1,0,1,32],
  [2,100,200,200,45,50007,1,0,0,0,256]
]};
test("maps actual image coordinates, toggles rows and highlights without clicking desktop",async()=>{
  // 목적/방법: 실제 좌표 viewBox, 메뉴만 보기 및 읽기 전용 강조를 검증한다.
  const f=fixture((path,options)=>{
    assert.equal(options.method,"POST");
    return {...example,visual_ticket:"ignored",self_open_ticket:"ignored"};
  }); f.session("short");
  await f.el("button").fire("click");
  assert.equal(f.requests[0],"/v1/desktop/chat-send/accessibility/names?image=true&scope=auto");
  assert.equal(f.el("svg").attrs.viewBox,"0 0 400 640");
  assert.equal(f.el("rows").children.length,2);
  assert.equal(f.el("rows").children[0].children[4].textContent,"읽음 · “채팅” · UIA CurrentName");
  assert.equal(f.el("rows").children[1].children[4].textContent,"읽음 · “시험  <b>합성</b>” · LegacyIAccessible (MSAA)");
  assert.equal(f.el("confirm-empty").hidden,true);
  assert.equal(f.el("open").hidden,true);
  f.el("nav").fire("click"); assert.equal(f.el("rows").children.length,1);
  f.el("all").fire("click"); assert.equal(f.el("rows").children.length,2);
  f.el("rows").children[1].children[0].children[0].fire("click");
  assert.equal(f.el("svg").children.length,3);
  assert.equal(f.el("selection").textContent,"선택한 위치: #2");
  assert.equal(f.el("frame").scrolls,1);
  assert.equal(f.el("rows").children[1].children[0].children[0].attrs["aria-pressed"],"true");
  assert.equal(f.requests.length,1);
  f.el("dialog").close(); assert.deepEqual(f.revoked,["blob:fixture"]);
});
test("logout invalidates a pending capture",async()=>{
  // 목적/방법: 인증이 만료된 후 늦게 응답한 그림은 표시하지 않는다.
  let resolve; const f=fixture(()=>new Promise(r=>resolve=r)); f.session("short");
  const pending=f.el("button").fire("click"); f.session("");resolve(example);await pending;
  assert.equal(f.el("image").src,undefined);assert.equal(f.el("button").disabled,true);
});

test("old verification controls still require the separate legacy comparison request",async()=>{
  // 목적/방법: 원문 조회로는 동작하지 않으며, 사용자가 기존 판정을 명시 선택하면 예전 흐름을 유지한다.
  const f=fixture((path)=>({...example,visual_ticket:"test",self_open_ticket:"test"}));
  f.session("short");
  await f.el("button").fire("click");
  assert.equal(f.el("open").hidden,true);
  await f.el("mode").fire("click");
  assert.deepEqual(f.requests,["/v1/desktop/chat-send/accessibility/names?image=true&scope=auto","/v1/desktop/screenshot?accessibility_overlay=true"]);
  assert.equal(f.el("open").hidden,false);
  assert.equal(f.el("rows").children[0].children[4].textContent,"원문 미조회");
});

test("unverified native main view shows a geometry map and offers only an explicit capture",async()=>{
  // 목적/방법: 미확인 범위에서 서버 캡처가 없던 모바일 화면을 재현하고,
  // 잘못 도착한 PNG도 자동으로 노출하지 않는다.
  const f=fixture(path=>path.includes("/names?")?
    {...example,name_scope:"main_unverified",names:[]}:{
      ...example,bounds:[4,2,1280,800],visual_ticket:"never used",self_open_ticket:"never used"});
  f.session("short");await f.el("button").fire("click");
  assert.equal(f.el("frame").hidden,false);
  assert.equal(f.el("frame").attrs["data-preview"],"geometry");
  assert.equal(f.el("image").hidden,true);
  assert.equal(f.el("image").src,undefined);
  assert.match(f.el("preview-note").textContent,/메인 화면을 확인하지 못해/);
  assert.equal(f.el("preview-button").hidden,false);
  assert.equal(f.requests.length,1);
  await f.el("preview-button").fire("click");
  assert.deepEqual(f.requests,["/v1/desktop/chat-send/accessibility/names?image=true&scope=auto","/v1/desktop/screenshot?accessibility_overlay=true"]);
  assert.equal(f.el("svg").attrs.viewBox,"0 0 1280 800");
  assert.equal(f.el("frame").attrs["data-preview"],"screenshot");
  assert.equal(f.el("image").hidden,false);
  assert.match(f.el("preview-note").textContent,/Name 원문은 조회하지 않으며/);
  assert.equal(f.el("rows").children[0].children[4].textContent,"원문 미조회");
  assert.equal(f.el("open").hidden,true);
  assert.equal(f.el("confirm-empty").hidden,true);
  assert.equal(f.el("preview-button").hidden,true);
});

test("failed read-only capture retains clearly labelled previous geometry, with zero image pixels",async()=>{
  const f=fixture(path=>{
    if(path.includes("/names?"))return {...example,name_scope:"main_unverified",png:undefined};
    throw Object.assign(Error(),{code:"accessibility_frame_changed"});
  });
  f.session("short");await f.el("button").fire("click");
  await f.el("preview-button").fire("click");
  assert.match(f.el("preview-note").textContent,/이전 조회의 위치도를/);
  assert.equal(f.el("rows").children.length,2);
  assert.equal(f.el("preview-button").disabled,false);
  assert.equal(f.el("image").src,undefined);
});

test("a failed image decode leaves the exact geometry map instead of a broken image",async()=>{
  const f=fixture(()=>example);
  f.session("short");await f.el("button").fire("click");
  f.el("image").fire("error");
  assert.equal(f.el("frame").attrs["data-preview"],"geometry");
  assert.equal(f.el("image").src,undefined);
  assert.equal(f.el("preview-button").hidden,false);
  assert.deepEqual(f.revoked,["blob:fixture"]);
});

const room={bounds:[0,0,380,640],total:2,png:"AA==",name_scope:"verified_chat_room",room_frame_stable:true,
  rows:[[1,0,4,320,30,50020,1,0,0,0,0],[2,10,480,300,100,50004,1,1,0,0,24]],
  names:[{id:1,status:"blocked_policy",source:null,name:null},{id:2,status:"blocked_policy",source:null,name:null}],
  room_edit_diagnostics:[{id:2,stage:"ownership_rejected",position_ok:true,width_ok:true,navigation:true,
    visible:true,visibility_state:"visible",native_hwnd:false,native_root:null,native_pid:null,uia_pid:true,
    hit_root:true,hit_pid:false,uia_same:false,uia_owned:false,eligible:false}]};
test("verified current room comparison shows ownership rejection, screenshot, and no legacy actions on mobile",async()=>{
  // 목적/방법: 현재 대화창의 실패 단계 및 개별 소유권 상태만 표시하며, 레거시 조회·클릭을 하지 않는다.
  const f=fixture(()=>({...room,visual_ticket:"ignored",self_open_ticket:"ignored"}));f.scope("room");
  f.session("viewer");await f.el("button").fire("click");
  assert.equal(f.el("frame").attrs["data-preview"],"screenshot");
  assert.equal(f.el("dialog").open,true);
  assert.equal(f.el("rows").children.length,2);
  assert.match(f.el("summary").textContent,/현재 대화창 읽기 전용.*입력칸 1개 · 적격 0개/);
  const cell=f.el("rows").children[1].children[5].textContent;
  assert.match(cell,/창 소유권 검증 실패/);
  assert.match(cell,/Native HWND 아니요 · Root 미확인 · PID 미확인/);
  assert.match(cell,/Hit Root 일치 · Hit PID 불일치/);
  assert.equal(f.el("mode").hidden,true);assert.equal(f.el("preview-button").hidden,true);
  assert.equal(f.el("confirm-empty").hidden,true);assert.equal(f.el("open").hidden,true);
  await f.el("mode").fire("click");await f.el("preview-button").fire("click");
  f.el("rows").children[1].children[0].children[0].fire("click");
  assert.equal(f.el("frame").scrolls,1);assert.equal(f.requests.length,1);
});
test("changed verified room frame shows geometry only and explicitly says why",async()=>{
  const f=fixture(()=>({...room,room_frame_stable:false}));f.scope("room");
  f.session("viewer");await f.el("button").fire("click");
  // Even a stray PNG cannot be rendered when the server has not proved a stable frame.
  assert.equal(f.el("frame").attrs["data-preview"],"geometry");
  assert.equal(f.el("image").src,undefined);
  assert.match(f.el("preview-note").textContent,/화면 내용이 변해 스크린샷을 표시하지 않았어요/);
  assert.match(f.el("status").textContent,/화면 내용이 변해 좌표와 진단만/);
  assert.equal(f.el("preview-button").hidden,true);
});
test("unstable room diagnostic image remains visible without action proof",async()=>{
  const {png,...nativeRoom}=room;
  const f=fixture(()=>({...nativeRoom,requested_scope:"room",frame_stable:false,room_frame_stable:false,
    diagnostic_png:"AA==",diagnostic_preview_reason:"pixels_changed",
    action_ticket:"must-not-be-used-123456",visual_ticket:"ignored",self_open_ticket:"ignored",
    room_bubble_reads:[{id:2,proof:"value_readonly",name:"",value:"합성 본문",text:null}]}));
  f.scope("room");f.session("viewer");await f.el("button").fire("click");
  assert.equal(f.el("frame").attrs["data-preview"],"screenshot");
  assert.match(f.el("preview-note").textContent,/조회 전후 화면 내용이 달라짐.*좌표는 참고용/);
  assert.match(f.el("rows").children[1].children[4].textContent,/Value: 합성 본문/);
  assert.match(f.el("status").textContent,/화면 일치 미확인 · 읽기 전용 · 동작 불가/);
  assert.equal(f.el("open").hidden,true);assert.equal(f.el("confirm-empty").hidden,true);
});

test("comparison API failure is visible immediately below the button, even without an opened dialog",async()=>{
  const f=fixture(()=>{throw Object.assign(Error(),{code:"accessibility_snapshot_unavailable",detail:{reason:"native_timeout"}})});
  f.session("viewer");await f.el("button").fire("click");
  assert.notEqual(f.el("dialog").open,true);
  assert.match(f.el("status").textContent,/accessibility_snapshot_unavailable · native_timeout/);
  assert.doesNotMatch(f.el("status").textContent,/메인 창을 열고/);
  assert.equal(f.el("button").disabled,false);
  assert.match(html,/<button id="uia-inspect-button"[^>]*aria-describedby="uia-inspect-status"[^>]*>[^<]+<\/button>\s*<\/div>\s*<p id="uia-inspect-status"[^>]*role="status"/);
});

test("read-only current room identity separates X11 XID from Win32 HWND and shows selected Edit ancestors safely",async()=>{
  const ref={state:"same_process",hwnd:48879,pid:555,class_name:"KakaoWindow",rect:[1,2,380,640],is_active:true};
  const foreign={state:"foreign_process",hwnd:999999,pid:999998,class_name:"NEVER-SHOW-FOREIGN",rect:[3,4,380,640],is_active:false};
  const absent={state:"absent"};
  const wi={x11:{window_id:123456,pid:444,rect:[1,2,380,640]},
    win32:{active:ref,root:ref,root_owner:absent,uia_root:{role:50032,native_window:ref,pid_state:"same"}}};
  const hit={id:2,center:[150,530],native_window:ref,uia_pid_state:"unavailable",hit:foreign,root:foreign,parent:{state:"unavailable"},
    owner:absent,root_owner:{state:"not_sampled"},hit_root_same:false,hit_pid_same:null,uia_compare:"element_from_point_unavailable"};
  const f=fixture(()=>({...room,window_identity:wi,room_edit_hits:[hit]}));f.scope("room");
  f.session("viewer");await f.el("button").fire("click");
  assert.equal(f.el("identity").hidden,false);
  assert.match(f.el("identity-text").textContent,/X11 활성 XID 123456 \(0x1E240\).*Linux PID 444/);
  assert.match(f.el("identity-text").textContent,/Win32 활성: HWND 48879 \(0xBEEF\).*KakaoWindow.*Win32 PID 555/);
  assert.match(f.el("identity-text").textContent,/UIA 루트 역할 50032 · UIA PID 일치/);
  assert.equal(f.el("hit-detail").hidden,true);
  assert.match(f.el("rows").children[1].children[5].textContent,/Hit Root 불일치 · Hit PID 미확인 · UIA 요소 ElementFromPoint 제공 안 됨/);
  f.el("rows").children[1].children[0].children[0].fire("click");
  const shown=f.el("hit-text").textContent;
  assert.equal(f.el("hit-detail").hidden,false);
  assert.match(shown,/#2 · 실제 화면 절대 좌표 150, 530/);
  assert.match(shown,/WindowFromPoint: 다른 프로세스 · ID 비공개/);
  assert.match(shown,/Hit Parent: 제공 안 됨/);
  assert.match(shown,/Hit Owner: 없음/);
  assert.match(shown,/Hit Root Owner: 미검사/);
  assert.doesNotMatch(shown,/999999|999998|NEVER-SHOW-FOREIGN/);
  assert.equal(f.requests.length,1);
  f.el("rows").children[1].children[0].children[0].fire("click");
  assert.equal(f.el("hit-detail").hidden,true);
  assert.equal(f.el("hit-text").textContent,"");
  f.el("dialog").close();
  assert.equal(f.el("identity").hidden,true);assert.equal(f.el("identity-text").textContent,"");
});
test("main comparison discards unexpected room identity and hit fields",async()=>{
  const f=fixture(()=>({...example,room_edit_hits:[{id:1}]}));
  f.session("viewer");await f.el("button").fire("click");
  assert.match(f.el("identity-text").textContent,/조회 범위: 카카오톡 메인 창/);
  assert.equal(f.el("hit-detail").hidden,true);
});

test("scope switch cancels pending main comparison and never falls back on room activation failure",async()=>{
  let finish,first=true;const f=fixture(()=>first?(first=false,new Promise(r=>finish=r)):
    Promise.reject(Object.assign(Error(),{code:"accessibility_room_not_active"})));
  f.session("viewer");const pending=f.el("button").fire("click");
  f.scope("room");finish(example);await pending;
  assert.notEqual(f.el("dialog").open,true);
  await f.el("button").fire("click");
  assert.deepEqual(f.requests,["/v1/desktop/chat-send/accessibility/names?image=true&scope=auto","/v1/desktop/chat-send/accessibility/names?image=true&scope=auto"]);
  assert.match(f.el("status").textContent,/열린 대화창.*활성화되지 않았어요/);
  assert.notEqual(f.el("dialog").open,true);
});
test("comparison rejects missing or contradictory requested context binding before showing pixels or rows",async()=>{
  for(const data of [
    {...example,context_binding:null},
    {...example,context_binding:{scope:"room",foreground:true,x11_window:1,hwnd:2,win32_pid:3}},
    {...example,context_binding:{scope:"main",foreground:false,x11_window:1,hwnd:2,win32_pid:3}},
    {...example,context_binding:{scope:"main",foreground:true,x11_window:1,hwnd:2,win32_pid:3},
      window_identity:{x11:{window_id:4},win32:{active:{state:"same_process",is_active:true,hwnd:2,pid:3}}}},
  ]){
    const f=fixture(()=>data);f.session("viewer");await f.el("button").fire("click");
    assert.match(f.el("status").textContent,/accessibility_scope_mismatch/);
    assert.notEqual(f.el("dialog").open,true);assert.equal(f.el("image").src,undefined);
    assert.equal(f.requests.length,1);
  }
});

test("coordinates distinguish overlay aligned, X11 relative, and absolute; malformed rows fail closed",async()=>{
  const c={x11_origin:[100,200],aligned_origin:[110,205],rows:example.rows.map(([id,x,y,w,h])=>({
    id,window_relative:[x+10,y+5,w,h],absolute:[x+110,y+205,w,h]}))};
  for(const invalid of [false,true]){
    const data={...example,bounds:[110,205,400,640],coordinate_context:{...c,rows:invalid?[...c.rows].reverse():c.rows}};
    const f=fixture(()=>data);f.session("viewer");await f.el("button").fire("click");
    if(invalid)assert.match(f.el("status").textContent,/accessibility_scope_mismatch/);
    else assert.match(f.el("rows").children[0].children[2].textContent,/정렬: 12, 40, 30, 30\n창 상대: 22, 45, 30, 30\n절대: 122, 245, 30, 30/);
  }
});

test("read-only list Name is shown independently of unconfirmed hit and server action candidate",async()=>{
  const f=fixture(()=>({...example,rows:[
    [1,12,40,30,30,50000,1,1,0,1,48],
    [2,100,200,200,45,50007,1,0,0,0,0]],
    names:[{id:1,status:"empty",name:"",source:"uia_current_name"},
      {id:2,status:"read",name:"가상 이름",source:"uia_current_name"}],
    action_ticket:"fixture_ticket_123456789",actionable:[{id:1,kind:"chats_tab"}]}));
  f.session("viewer");await f.el("button").fire("click");
  const [buttonRow,listRow]=f.el("rows").children;
  assert.match(buttonRow.children[4].textContent,/읽음 · 빈 이름/);
  assert.match(buttonRow.children[3].textContent,/서버 동작 후보/);
  assert.match(listRow.children[4].textContent,/읽음 · “가상 이름”/);
  assert.match(listRow.children[3].textContent,/동작 후보 아님/);
  assert.match(listRow.children[5].textContent,/HitRoot 미확인 · HitPID 미확인/);
  assert.match(f.el("summary").textContent,/Name 읽음 1개 · 동작 후보 1개/);
  assert.match(f.el("preview-note").textContent,/일반 목록은 Name 미제공이어도 가리지 않습니다/);
  assert.equal(f.requests.length,1);
});

test("mobile input event immediately clears main inactive error and room query uses actual selected scope",async()=>{
  let first=true;const f=fixture(()=>first?(first=false,Promise.reject(Object.assign(Error(),{code:"accessibility_main_not_active"}))):
    Promise.reject(Object.assign(Error(),{code:"accessibility_room_not_active"})));
  f.session("viewer");await f.el("button").fire("click");
  assert.match(f.el("status").textContent,/카카오톡 메인 창.*accessibility_main_not_active/);
  f.scope("room","input");
  assert.match(f.el("status").textContent,/이전 접근성 비교를 지웠어요/);
  assert.doesNotMatch(f.el("status").textContent,/accessibility_main_not_active/);
  f.scope("room","change");
  await f.el("button").fire("click");
  assert.match(f.requests[1],/scope=auto$/);
  assert.match(f.el("status").textContent,/열린 대화창.*accessibility_room_not_active/);
});
test("late main failure cannot replace room selection notice",async()=>{
  let reject;
  const f=fixture(()=>new Promise((_,r)=>reject=r));
  f.session("viewer");const pending=f.el("button").fire("click");
  f.scope("room","input");reject(Object.assign(Error(),{code:"accessibility_main_not_active"}));await pending;
  assert.match(f.el("status").textContent,/이전 접근성 비교를 지웠어요/);
  assert.doesNotMatch(f.el("status").textContent,/accessibility_main_not_active/);
});

test("active manual room can be inspected even when no switch target is saved",async()=>{
  const f=fixture(()=>({...room,requested_scope:"room",switch_room_title:null,
    active_window:{scope:"room",title:"가상 대화창",x11_window:101,hwnd:201}}));
  f.session("viewer");f.scope("room");await f.el("button").fire("click");
  assert.equal(f.el("dialog").open,true);
  assert.match(f.el("summary").textContent,/현재 대화창 읽기 전용/);
});
test("explicit mismatched requested_scope is rejected on result and error",async()=>{
  for(const error of [false,true]){
    const f=fixture(()=>{if(error)throw Object.assign(Error(),{code:"accessibility_main_not_active",detail:{requested_scope:"main"}});
      return {...room,requested_scope:"main"};});
    f.session("viewer");f.scope("room");await f.el("button").fire("click");
    assert.match(f.el("status").textContent,/accessibility_scope_mismatch/);
    assert.notEqual(f.el("dialog").open,true);
  }
});

test("verified readonly bubble exposes three provider fields as text, never an action",async()=>{
  const f=fixture(()=>({...room,room_bubble_reads:[{id:2,proof:"value_readonly",name:"",
    value:"합성 <b>본문</b>",text:null}]}));f.scope("room");
  f.session("viewer");await f.el("button").fire("click");
  const cell=f.el("rows").children[1].children[4].textContent;
  assert.match(cell,/읽기 전용 말풍선/);
  assert.match(cell,/Name: \(빈 값\)/);
  assert.match(cell,/Value: 합성 <b>본문<\/b>/);
  assert.match(cell,/Text: 미제공/);
  assert.equal(f.el("confirm-empty").hidden,true);
  assert.equal(f.el("open").hidden,true);
});

test("unstable room frame never displays even a stray bubble text receipt",async()=>{
  const f=fixture(()=>({...room,room_frame_stable:false,room_bubble_reads:[{id:2,proof:"value_readonly",
    name:"불안정",value:"불안정",text:"불안정"}]}));f.scope("room");
  f.session("viewer");await f.el("button").fire("click");
  assert.doesNotMatch(f.el("rows").children[1].children[4].textContent,/불안정/);
});

test("native-only room receipt shows provider text and sampled location map, not painted pixels",async()=>{
  const {png,...nativeRoom}=room;
  const f=fixture(()=>({...nativeRoom,requested_scope:"room",frame_stable:false,room_frame_stable:false,
    room_bubble_reads:[{id:2,proof:"value_readonly",name:"",value:"합성 본문",text:null}]}));
  f.scope("room");f.session("viewer");await f.el("button").fire("click");
  assert.equal(f.el("frame").attrs["data-preview"],"geometry");
  assert.equal(f.el("image").src,undefined);
  assert.match(f.el("rows").children[1].children[4].textContent,/Value: 합성 본문/);
  assert.match(f.el("status").textContent,/화면 미결합 · 읽기 전용 · 동작 불가/);
  assert.equal(f.el("preview-button").hidden,true);
});

test("provider text diagnostics distinguish explicit absence, blank default, errors, and visible static Text",async()=>{
  const unavailable={status:"unavailable",hr:-2147467263,type:0,length:-1};
  const empty={status:"empty",hr:0,type:8,length:0};
  const read={status:"read",hr:0,type:8,length:6};
  const sources={uia_name_property:{status:"unavailable",hr:0,type:13,length:-1},uia_current_name:empty,
    uia_value_property:unavailable,uia_value_pattern:unavailable,legacy_name:empty,legacy_value:unavailable,
    uia_text:{status:"conflict",hr:0,type:8,length:0},msaa_name:{status:"unsafe",hr:-2147467263,type:0,length:-1},msaa_value:unavailable};
  const f=fixture(()=>({...room,rows:[...room.rows,[3,10,195,85,18,50020,1,0,0,0,0]],total:3,
    room_bubble_reads:[{id:2,proof:"value_readonly",name:"",value:null,text:null}],
    room_text_reads:[{id:3,proof:"static_text",name:"오전 6:56",value:null,text:null}],
    room_provider_diagnostics:[{id:2,sources},{id:3,sources:{...sources,uia_name_property:read}}]}));
  f.scope("room");f.session("viewer");await f.el("button").fire("click");
  const bubble=f.el("rows").children[1].children[4].textContent;
  assert.match(bubble,/UIA Name 속성 \(명시\): 공급자 미지원/);
  assert.match(bubble,/UIA CurrentName \(기본값 포함\): 빈 값 \(기본값일 수 있음\)/);
  assert.match(bubble,/Legacy Name: 명시적 빈 값/);
  assert.match(bubble,/ValuePattern: 미구현·미지원 · 0x80004001/);
  assert.match(bubble,/TextPattern: 공급자 또는 범위 불일치/);
  assert.match(bubble,/MSAA Name: 보호된 입력값·안전 검증 실패/);
  assert.match(f.el("rows").children[2].children[4].textContent,/읽기 전용 일반 텍스트.*\nName: 오전 6:56/);
  assert.match(f.el("summary").textContent,/일반 텍스트 1개 · 공급자 진단 2개/);
  assert.equal(f.el("open").hidden,true);assert.equal(f.el("confirm-empty").hidden,true);
  f.scope("main");assert.equal(f.el("rows").children.length,0);
});

test("signed-in main displays ordinary static/header providers but never writable or hidden rows",async()=>{
  const metadata={status:"read",hr:0,type:8,length:4};
  const sources=Object.fromEntries(["uia_name_property","uia_current_name","uia_value_property","uia_value_pattern","legacy_name","legacy_value","uia_text","msaa_name","msaa_value"].map(k=>[k,metadata]));
  const row=(id,role,visible)=>[id,10,70+id*40,120,24,role,visible,0,0,0,0];
  const projection=(id,name)=>({id,proof:"static_text",name,value:null,text:null});
  const f=fixture(()=>({...example,total:4,rows:[row(1,50020,1),row(2,50034,1),row(3,50004,1),row(4,50035,0)],
    main_text_reads:[projection(1,"친구 이름"),projection(2,"일반 헤더"),projection(3,"보호 원문"),projection(4,"숨은 원문")],
    main_provider_diagnostics:[1,2,3,4].map(id=>({id,sources}))}));
  f.session("viewer");await f.el("button").fire("click");
  assert.match(f.el("rows").children[0].children[4].textContent,/친구 이름.*\nValue: 미제공/);
  assert.match(f.el("rows").children[1].children[4].textContent,/일반 헤더.*\nValue: 미제공/);
  assert.doesNotMatch(f.el("rows").children[2].children[4].textContent,/보호 원문|공급자별 읽기 진단/);
  assert.doesNotMatch(f.el("rows").children[3].children[4].textContent,/숨은 원문|공급자별 읽기 진단/);
  assert.match(f.el("summary").textContent,/일반 텍스트 2개 · 공급자 진단 2개/);
  assert.match(f.el("rows").children[1].children[3].textContent,/동작 후보 아님/);
});

test("explicit provider scope reads static text with old visibility getter unavailable but never confers actions",async()=>{
  const meta={status:"read",hr:0,type:8,length:4};
  const sources=Object.fromEntries(["uia_name_property","uia_current_name","uia_value_property","uia_value_pattern","legacy_name","legacy_value","uia_text","msaa_name","msaa_value"].map(k=>[k,meta]));
  const receipt={id:9,role:50020,offscreen:0,password:0,offscreen_hr:-2147467263,password_hr:0,offscreen_getter:-1,password_getter:0};
  for(const scope of ["main","room"]){
    for(const mode of ["good","good-getter","wrong-role","contradiction","duplicate","foreign","missing"]){
      const row=[9,12,160,120,24,50020,0,0,0,0,0],read={id:9,proof:"static_text",name:"확인 텍스트",value:null,text:null};
      const receipts=mode==="good-getter"?[{...receipt,offscreen_hr:0,offscreen_getter:0}]:mode==="wrong-role"?[{...receipt,role:50034}]:mode==="contradiction"?[{...receipt,offscreen_getter:1,offscreen_hr:0}]:mode==="duplicate"?[receipt,receipt]:[receipt];
      const data={...(scope==="main"?example:room),requested_scope:"auto",rows:[row],total:1,names:[],
        [scope+"_text_reads"]:[read],[scope+"_provider_diagnostics"]:[{id:9,sources}],
        ...(mode==="missing"?{}:{[scope+"_provider_scope"]:receipts})};
      if(mode==="foreign")data.context_binding={scope:scope==="main"?"room":"main",foreground:true,x11_window:101,hwnd:201,win32_pid:301};
      const f=fixture(()=>data);f.scope(scope);f.session("viewer");await f.el("button").fire("click");
      const cell=f.el("rows").children[0]?.children[4]?.textContent||"";
      if(mode.startsWith("good")){
        assert.match(cell,/확인 텍스트/);
        assert.match(cell,/공급자별 읽기 진단/);
        assert.match(f.el("rows").children[0].children[5].textContent,mode==="good"?/기존 표시 getter 미지원/:/별도 속성·getter 확인/);
        assert.match(f.el("summary").textContent,/일반 텍스트 1개 · 공급자 진단 1개/);
      }else assert.doesNotMatch(cell,/확인 텍스트|공급자별 읽기 진단/);
    }
  }
});

test('comparison holds read scope until completion or logout',async()=>{
  let resolve;
  const f=fixture(()=>new Promise(r=>resolve=r));f.session('viewer');
  const pending=f.el('button').fire('click');
  assert.equal(vm.runInContext('uiaRoomIdentity.readPending()',f.world),true);
  resolve(example);await pending;
  assert.equal(vm.runInContext('uiaRoomIdentity.readPending()',f.world),false);
  assert.equal(f.el('dialog').open,true);
  const next=f.el('button').fire('click');f.session('');
  resolve(example);await next;
  assert.equal(vm.runInContext('uiaRoomIdentity.readPending()',f.world),false);
});

test('read-only list names without coordinate ownership show complete provider evidence',async()=>{
  const name='합성 방, 줄바꿈\n미리보기\u200b, 어제';
  const unavailable={status:'unavailable',hr:-2147467263,type:-1,length:-1};
  const read={status:'read',hr:0,type:8,length:name.length};
  const unsafe={status:'unsafe',hr:-2147467259,type:-1,length:-1};
  const sources={uia_current_name:unavailable,uia_name_property:read,legacy_iaccessible:unavailable,msaa_name:unavailable};
  const blocked={uia_current_name:unsafe,uia_name_property:unsafe,legacy_iaccessible:unsafe,msaa_name:unsafe};
  const data={...example,total:2,rows:[[20,82,114,304,70,50007,0,0,0,0,0],[21,82,184,304,70,50007,0,0,0,0,0]],
    names:[{id:20,status:'read',source:'uia_name_property',name},{id:21,status:'blocked_policy',source:'uia_current_name',name:null}],
    list_name_provider:[{id:20,scope:'verified',sources},{id:21,scope:'blocked',sources:blocked}]};
  const f=fixture(()=>data);f.session('viewer');await f.el('button').fire('click');
  let cell=f.el('rows').children[0].children[4].textContent;
  assert.ok(cell.includes(name));assert.match(cell,/목록 Name 공급자 · 읽기 범위 확인/);
  assert.match(cell,/UIA Name 속성 \(명시\): 읽음 · 0x00000000/);
  cell=f.el('rows').children[1].children[4].textContent;
  assert.match(cell,/읽기 범위 차단/);assert.match(cell,/보호된 입력값/);
  assert.equal(f.el('open').hidden,true);
  data.list_name_provider=[];await f.el('button').fire('click');
  assert.ok(!f.el('rows').children[0].children[4].textContent.includes(name));
});

test("verified exact unknown window displays facts and names read-only without action or unmasked image",async()=>{
  const active={scope:"popup_or_unverified",title:"합성 창",x11_window:101,hwnd:201};
  const facts={provider_available:true,element_count:2,visible_count:2,header_count:0,edit_count:1,history_count:0,button_count:0,
    room_structure_verified:false,native_edit_probe:"missing",password_geometry_complete:true};
  const data={...example,name_scope:"verified_kakao_window",context_binding:{scope:"window",x11_window:101,hwnd:201,win32_pid:301,foreground:true},
    active_window:active,requested_scope:"auto",password_ids:[1],operation_facts:facts,frame_stable:true};
  const f=fixture(()=>data);f.scope("window","change",active);f.session("short");
  assert.equal(f.el("button").disabled,false);
  await f.el("button").fire("click");
  assert.equal(f.el("dialog").open,true);assert.match(f.el("summary").textContent,/창 종류 미확인 · 읽기 전용/);
  assert.match(f.el("summary").textContent,/대화창 구조 미확인/);
  assert.equal(f.el("mode").hidden,true);assert.equal(f.el("open").hidden,true);assert.equal(f.el("confirm-empty").hidden,true);
  assert.doesNotMatch(f.el("rows").children[0].children[4].textContent,/채팅/);
  assert.match(f.el("rows").children[1].children[4].textContent,/합성/);
  delete data.png;data.frame_stable=false;data.diagnostic_png="AA==";data.diagnostic_preview_reason="pixels_changed";
  await f.el("button").fire("click");
  assert.equal(f.el("frame").attrs["data-preview"],"screenshot");
  assert.match(f.el("preview-note").textContent,/좌표는 참고용/);
  facts.password_geometry_complete=false;await f.el("button").fire("click");
  assert.equal(f.el("frame").attrs["data-preview"],"geometry");assert.equal(f.el("preview-button").hidden,true);
  data.active_window={...active,hwnd:999};await f.el("button").fire("click");
  assert.match(f.el("status").textContent,/accessibility_scope_mismatch/);
});

test("unknown exact window provider unavailable reports failure without guessing dialog type",async()=>{
  const active={scope:"popup_or_unverified",title:"합성 창",x11_window:101,hwnd:201};
  const f=fixture(()=>{throw Object.assign(Error("provider"),{code:"accessibility_provider_unavailable"})});
  f.scope("window","change",active);f.session("short");
  await f.el("button").fire("click");
  assert.match(f.el("status").textContent,/공급자 또는 트리를 제공하지 않았어요/);
  assert.equal(f.el("dialog").open,undefined);
  assert.equal(f.requests.length,1);
});

// Synthetic handles only. In the real browser a polling response can observe
// the room before the deferred Open or history job reports completion.
const observedRoom={scope:"room",title:"합성 방",x11_window:101,hwnd:201};
const receipt={...room,requested_scope:"auto",active_window:observedRoom};
test("late open/history completion during comparison rechecks the exact foreground and shows the original sample without an action proof",async()=>{
  let resolveNames,accepts=0;const f=fixture(path=>path.endsWith("/active")?
    {state:"verified",readable:true,active_window:observedRoom}:new Promise(r=>resolveNames=r));
  f.world.uiaNumberActions={begin:()=>1,accept:()=>accepts++};
  f.session("viewer");f.scope("room","observe",observedRoom);
  const pending=f.el("button").fire("click");
  f.world.window.fire("kakao-chat-window-changed");resolveNames(receipt);await pending;
  assert.equal(f.el("dialog").open,true);assert.equal(f.el("frame").attrs["data-preview"],"screenshot");
  assert.equal(f.el("rows").children.length,2);assert.equal(accepts,0);
  assert.deepEqual(f.requests,["/v1/desktop/chat-send/accessibility/names?image=true&scope=auto","/v1/desktop/chat-send/accessibility/active"]);
  f.world.window.fire("kakao-chat-window-changed");assert.equal(f.el("dialog").open,true);
  f.scope("room","observe",{...observedRoom,hwnd:202});
  assert.equal(f.el("dialog").open,false);assert.equal(f.el("image").src,undefined);
});
test("one room can be reclassified after Open; exact handles and fresh native scope proof remain mandatory",async()=>{
  let resolveNames;const unknown={...observedRoom,scope:"popup_or_unverified"};
  const f=fixture(path=>path.endsWith("/active")?
    {state:"verified",readable:true,active_window:observedRoom}:new Promise(r=>resolveNames=r));
  f.session("viewer");f.scope("window","observe",unknown);const pending=f.el("button").fire("click");
  f.scope("room","observe",observedRoom);resolveNames(receipt);await pending;
  assert.equal(f.el("dialog").open,true);assert.match(f.el("title").textContent,/열린 대화창/);
  assert.equal(f.el("rows").children.length,2);assert.equal(f.el("frame").attrs["data-preview"],"screenshot");
});
test("a same-title foreign handle, unreadable foreground, or second in-flight change never publishes old pixels",async()=>{
  for(const state of ["other-xid","other-hwnd","not-readable","unverified","new-hint","logout"]){
    let resolveNames,resolveActive;const f=fixture(path=>new Promise(r=>{if(path.endsWith("/active"))resolveActive=r;else resolveNames=r;}));
    f.session("viewer");f.scope("room","observe",observedRoom);
    const pending=f.el("button").fire("click");f.world.window.fire("kakao-chat-window-changed");
    resolveNames(receipt);await new Promise(r=>setImmediate(r));
    if(state==="new-hint")f.world.window.fire("kakao-chat-window-changed");
    if(state==="logout")f.session("");
    resolveActive({state:"verified",readable:state!=="not-readable",active_window:
      state==="other-xid"?{...observedRoom,x11_window:102}:state==="other-hwnd"?{...observedRoom,hwnd:202}:
      state==="unverified"?null:observedRoom});
    await pending;
    assert.notEqual(f.el("dialog").open,true,state);assert.equal(f.el("image").src,undefined,state);
    assert.equal(f.el("rows").children.length,0,state);
  }
});
test("same-handle room classification in auto response can mature within the server read before the next poll",async()=>{
  const f=fixture(()=>receipt);f.session("viewer");
  f.scope("window","observe",{...observedRoom,scope:"popup_or_unverified"});await f.el("button").fire("click");
  assert.equal(f.el("dialog").open,true);assert.match(f.el("title").textContent,/열린 대화창/);
  assert.equal(f.el("frame").attrs["data-preview"],"screenshot");assert.equal(f.requests.length,1);
});

test("previously confirmed exact room shows generic capture with honest provider-unavailable label and zero action rights",async()=>{
  const active={...observedRoom,room_evidence:"previously_verified_exact"};
  const data={...example,name_scope:"verified_kakao_window",
    context_binding:{scope:"window",x11_window:active.x11_window,hwnd:active.hwnd,win32_pid:301,foreground:true},
    active_window:active,requested_scope:"auto",room_read_fallback:"room_provider_unavailable",
    operation_facts:{provider_available:true,element_count:2,visible_count:2,header_count:1,edit_count:0,history_count:0,button_count:0,
      room_structure_verified:false,native_edit_probe:"missing",password_geometry_complete:true},
    password_ids:[],frame_stable:true,action_ticket:"a".repeat(32),actionable:[{id:1,kind:"chat_tab"}]};
  const f=fixture(()=>data);let accept=0;f.world.uiaNumberActions={begin:()=>1,accept:()=>accept++};
  f.session("viewer");f.scope("room","observe",active);
  await f.el("button").fire("click");
  assert.equal(f.el("dialog").open,true);assert.equal(f.el("frame").attrs["data-preview"],"screenshot");
  assert.match(f.el("title").textContent,/열린 대화창 · 전용 공급자 미제공/);
  assert.match(f.el("status").textContent,/말풍선 진단 미제공/);assert.equal(accept,0);
  assert.match(f.el("summary").textContent,/room_provider_unavailable/);
  data.active_window={...active,hwnd:202};await f.el("button").fire("click");
  assert.match(f.el("status").textContent,/accessibility_scope_mismatch/);
});
