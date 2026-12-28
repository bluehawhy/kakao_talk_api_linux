const assert=require("node:assert/strict");
const test=require("node:test");
const fs=require("node:fs");
const vm=require("node:vm");
const html=fs.readFileSync(new URL("../../index.html",require("node:url").pathToFileURL(__filename)),"utf8");
const first=html.indexOf('    (() => {\n      const el=id=>document.getElementById("visible-bubbles-"+id);');
const next=html.indexOf('    (() => {\n      const name=document.getElementById("web-active-chat-room");',first);
const script=html.slice(first,next);

class Node {
  constructor(){this.children=[];this.events={};this.style={};}
  addEventListener(name,f){this.events[name]=f;}
  fire(name){return this.events[name]?.();}
  replaceChildren(...items){this.children=items.flatMap(i=>i.fragment?i.children:[i]);}
  append(...items){this.children.push(...items);}
}
function harness(respond){
  const nodes={},win=new Node(),calls=[];
  const el=id=>nodes[id]??=new Node();
  const world={token:"",AbortController,window:win,
    document:{getElementById:el,createElement:()=>new Node(),
      createDocumentFragment:()=>Object.assign(new Node(),{fragment:true})},
    api:async(path,options)=>{calls.push({path,options});return respond(path);},
    expireSession:()=>{world.token="";win.fire("kakao-chat-session");}};
  vm.runInNewContext(script,world);
  const session=value=>{world.token=value;win.fire("kakao-chat-session");};
  return {el:s=>el("visible-bubbles-"+s),win,calls,session};
}
const room={state:"open",room_name:"fake exact room"};

test("visible reader sends verified current room only and renders ordered escaped text",async()=>{
  // 목적: 대상 입력값이 아니라 실제 현재 방만 한 번 보내고 말풍선 결과를 스크롤·저장 없이 표시.
  const f=harness(path=>path.endsWith("current-room")?room:
    {room_name:room.room_name,items:[
      {direction:"incoming",text:"<script>fixture</script>",source:"uia",status:"read"},
      {direction:"outgoing",text:"rough",source:"ocr",status:"read",ocr_score:94.5,ocr_profile:"english_confirmed"},
      {direction:"outgoing",text:null,source:null,status:"provider_conflict"}]});
  assert.equal(f.el("read").disabled,true);
  f.session("fixture");assert.equal(f.calls.length,0);
  await f.el("read").fire("click");
  assert.deepEqual(f.calls.map(x=>x.path),["/v1/desktop/chat-send/current-room","/v1/desktop/chat-send/visible-bubbles"]);
  assert.deepEqual(JSON.parse(f.calls[1].options.body),{room_name:"fake exact room"});
  assert.equal(f.el("items").children[0].children[1].textContent,"<script>fixture</script>");
  assert.match(f.el("items").children[1].children[0].textContent,/보낸 말 · 읽지 못함/);
  assert.notEqual(f.el("items").children[1].children[1].textContent,"rough");
  assert.match(f.el("items").children[0].children[0].textContent,/받은 말 · 접근성/);
  assert.match(f.el("items").children[2].children[0].textContent,/읽지 못함/);
  assert.match(f.el("status").textContent,/3개 중 1개/);
  f.el("clear").fire("click");assert.equal(f.el("items").children.length,0);
});

test("changed room and logout suppress in-flight private result",async()=>{
  // 방법: 실제 방 변경 이벤트로 작업을 취소하고 늦은 응답이 표시되지 않는지 확인.
  let reply,waiting;
  const reached=new Promise(r=>{waiting=r});
  const f=harness(path=>path.endsWith("current-room")?room:new Promise(r=>{reply=r;waiting();}));
  f.session("fixture");
  const pending=f.el("read").fire("click");
  await reached;
  f.win.fire("kakao-current-room-observed");
  reply({room_name:room.room_name,items:[{direction:"outgoing",source:"uia",status:"read",text:"private"}]});
  await pending;
  assert.equal(f.calls[1].options.signal.aborted,true);
  assert.equal(f.el("items").children.length,0);
  f.session("");assert.equal(f.el("read").disabled,true);
});

test("UIA media-only and mixed results preserve known photo count without inventing text",async()=>{
 for(const items of [[],[{direction:"outgoing",source:"uia",status:"read",text:"fixed"}]]){
  const f=harness(path=>path.endsWith("current-room")?room:{room_name:room.room_name,items,media_count:2,surface:"uia_media_rows"});
  f.session("fixture");await f.el("read").fire("click");assert.match(f.el("status").textContent,/사진 항목 2개/);
  assert.match(f.el("status").textContent,/사진 내용은 읽지 않습니다/);
  if(items.length===0){assert.match(f.el("status").textContent,/대화가 없다는 뜻은 아니에요/);assert.equal(f.el("clear").hidden,false);}
  else assert.match(f.el("status").textContent,/1개 중 1개/);
  assert.equal(f.el("items").children.length,items.length);
 }
});
test("media count from malformed result is not displayed as evidence",async()=>{
 for(const media_count of ["2",-1,25,1.5]){
  const f=harness(path=>path.endsWith("current-room")?room:{room_name:room.room_name,items:[],media_count});f.session("fixture");await f.el("read").fire("click");assert.doesNotMatch(f.el("status").textContent,/사진 항목/);
 }
});
test("parsed timestamp and outgoing unread count display as separate metadata, not message body",async()=>{
 const f=harness(path=>path.endsWith("current-room")?room:{room_name:room.room_name,items:[
   {direction:"outgoing",source:"uia",status:"read",text:"fixed",timestamp:"오후 3:21",unread_count:1},
   {direction:"incoming",source:"uia",status:"read",text:"incoming",timestamp:"08:00",unread_count:5},
   {direction:"outgoing",source:"uia",status:"read",text:"other",timestamp:"<script>",unread_count:"7"}]});
 f.session("fixture");await f.el("read").fire("click");const rows=f.el("items").children;
 assert.equal(rows[0].children[1].textContent,"fixed");assert.match(rows[0].children[2].textContent,/오후 3:21/);assert.match(rows[0].children[2].textContent,/1/);
 assert.equal(rows[1].children[2].textContent,"시간: 08:00");assert.equal(rows[2].children.length,2);
});

test("link preview is separate escaped metadata and does not append to original message",async()=>{
 const body="합성 메시지\nhttps://example.com/fixture\n";
 const preview={title:"<img src=x onerror=evil()>...",domain:"example.com",title_truncated:true};
 const f=harness(path=>path.endsWith("current-room")?room:{room_name:room.room_name,items:[
   {direction:"outgoing",source:"uia",status:"read",text:body,timestamp:"오후 7:21",link_preview:preview},
   {direction:"outgoing",source:null,status:"provider_conflict",text:null,link_preview:preview},
   {direction:"outgoing",source:"uia",status:"read",text:"plain",link_preview:{title:"bad",domain:42}}]});
 f.session("fixture");await f.el("read").fire("click");
 const rows=f.el("items").children;
 assert.equal(rows[0].children[1].textContent,body);
 assert.equal(rows[0].children[2].textContent,"시간: 오후 7:21");
 assert.equal(rows[0].children[3].textContent,"링크 미리보기: "+preview.title+"\n도메인: example.com");
 assert.equal(rows[1].children.length,2);
 assert.equal(rows[2].children.length,2);
 assert.match(f.el("status").textContent,/3개 중 2개/);
});

test("verified card description remains separate escaped text and does not alter body",async()=>{
 const body="합성 원문\nhttps://example.com/fixture\n";
 const desc="<script>synthetic</script>...";
 const f=harness(path=>path.endsWith("current-room")?room:{room_name:room.room_name,items:[
  {direction:"incoming",source:"uia",status:"read",text:body,link_preview:{
    title:"합성 제목",domain:"example.com",title_truncated:false,description:desc,description_truncated:true}}]});
 f.session("fixture");await f.el("read").fire("click");
 const children=f.el("items").children[0].children;
 assert.equal(children[1].textContent,body);
 assert.equal(children[2].textContent,"링크 미리보기: 합성 제목\n설명: "+desc+"\n도메인: example.com");
});

test("unclassified parent is counted but no text, sender or clipping is invented",async()=>{
 const f=harness(path=>path.endsWith("current-room")?room:{
  room_name:room.room_name,items:[{direction:null,source:null,status:"provider_conflict",text:null}],
  state:"partial",unclassified_count:1,clipped:true});
 f.session("fixture");await f.el("read").fire("click");
 assert.match(f.el("status").textContent,/1개 중 0개.*미분류/);
 assert.doesNotMatch(f.el("status").textContent,/말풍선을 찾지 못했어요|화면 가장자리/);
 const row=f.el("items").children[0];
 assert.match(row.children[0].textContent,/방향 미확인/);
 assert.match(row.children[1].textContent,/서로 달라/);
});


test("verified repeated parent literal remains explicitly unparsed and not a successful read",async()=>{
 const raw="합성 발신자, <b>합성 링크</b>\n오전 9:08";
 const f=harness(path=>path.endsWith("current-room")?room:{room_name:room.room_name,state:"partial",items:[
  {direction:"incoming",source:null,status:"provider_conflict",text:null,raw_parent_name:raw},
  {direction:null,source:null,status:"provider_conflict",text:null}] ,unclassified_count:1});
 f.session("fixture");await f.el("read").fire("click");
 assert.match(f.el("status").textContent,/2개 중 0개/);
 assert.match(f.el("items").children[0].children[0].textContent,/접근성 원문\(본문 분리 미확인\)/);
 assert.equal(f.el("items").children[0].children[1].textContent,raw);
 assert.match(f.el("items").children[1].children[1].textContent,/서로 달라/);
});
