const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const html=fs.readFileSync(new URL('../../index.html',require('node:url').pathToFileURL(__filename)),'utf8');
const scripts=[...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m=>m[1]);
class Node{
  constructor(){this.events={};this.children=[];this.dataset={};this.value='';this.replacements=0;}
  addEventListener(n,f){(this.events[n]??=[]).push(f);}
  dispatchEvent(event){return this.fire(event.type);}
  fire(n){return this.events[n]?.reduce((last,f)=>f(),undefined);}
  replaceChildren(...children){this.children=children;this.replacements++;}
}
const A='a'.repeat(64),B='b'.repeat(64),main={scope:'main',title:'카카오톡',x11_window:11,hwnd:21},room={scope:'room',title:'합성 방',x11_window:12,hwnd:22};
const list={windows:[{...main,id:A,active:true},{...room,id:B,active:false}]};
function fixture(handler){
  const nodes={},el=n=>nodes[n]??=new Node(),requests=[],events=[];
  const world={document:{getElementById:el,createElement:()=>new Node()},window:new Node(),token:'viewer',
    Event:class{constructor(type){this.type=type;}},setTimeout:()=>1,clearTimeout:()=>{},
    uiaNumberActions:{isBusy:()=>false},expireSession:()=>{world.token='';},
    api:async(path,options)=>{requests.push({path,options});return handler(path,options);}};
  world.window.addEventListener('kakao-uia-foreground',()=>events.push(el('uia-diagnostic-scope').value));
  vm.createContext(world);vm.runInContext(scripts.find(s=>s.includes('const uiaRoomIdentity=')),world);
  vm.runInContext(scripts.find(s=>s.includes('const uiaForeground=')),world);
  return {world,el,requests,events,poll:()=>vm.runInContext('uiaForeground.poll()',world),ready:()=>{
    el('diagnostics-panel').open=true;el('status').dataset.kind='ready';}};
}
test('poll only expanded authenticated fold, observe actual status independently of VNC, no automatic activation',async()=>{
  let current=main;const f=fixture(path=>path.endsWith('/active')?{state:'verified',active_window:current}:list);
  await f.poll();assert.equal(f.requests.length,0);f.ready();await f.poll();
  assert.equal(f.requests.length,2);assert.equal(f.el('uia-diagnostic-scope').value,'main');
  assert.match(f.el('uia-diagnostic-scope').textContent,/카카오톡/);
  assert.equal(f.el('uia-window-list').children.length,3);
  const renders=f.el('uia-window-list').replacements;
  await f.poll();assert.equal(f.requests.length,3);assert.equal(f.el('uia-window-list').replacements,renders);
  current=room;await f.poll();assert.equal(f.el('uia-diagnostic-scope').value,'room');
  assert.deepEqual(f.events,['main','room']);assert.equal(f.el('uia-window-list').replacements,renders);
  assert.ok(f.requests.every(r=>!r.options||r.options.method!=='POST'));
  f.el('status').dataset.kind='error';f.world.window.fire('kakao-viewer-state-changed');
  assert.equal(f.el('uia-diagnostic-scope').value,'room');assert.equal(f.el('uia-window-list').disabled,false);
  current=main;await f.poll();
  assert.equal(f.el('uia-diagnostic-scope').value,'main');assert.equal(f.el('uia-window-list').disabled,false);
  f.world.token='';f.world.window.fire('kakao-chat-session');
  assert.equal(f.el('uia-diagnostic-scope').value,null);assert.equal(f.el('uia-window-list').disabled,true);
  const afterLogout=f.requests.length;await f.poll();assert.equal(f.requests.length,afterLogout);
});
test('explicit selection submits one opaque ID and never derives diagnostic scope from selected room',async()=>{
  let current=main,resolve;
  const f=fixture(path=>path.endsWith('/active')?{state:'verified',active_window:current}:path.endsWith('/windows')?list:new Promise(r=>resolve=r));
  f.ready();await f.poll();const combo=f.el('uia-window-list');combo.value=B;
  const pending=combo.fire('change');assert.equal(f.el('uia-diagnostic-scope').value,null);
  assert.deepEqual(JSON.parse(f.requests.at(-1).options.body),{window_id:B});
  assert.equal(f.requests.at(-1).path,'/v1/desktop/chat-send/accessibility/windows/activate');
  current=room;resolve({state:'activated',active_window_id:B,active_window:{...room,id:B},above_verified_windows:true});await pending;
  await new Promise(r=>setImmediate(r));assert.equal(f.el('uia-diagnostic-scope').value,'room');
  assert.equal(f.requests.filter(r=>r.options?.method==='POST').length,1);
  assert.match(f.el('uia-window-status').textContent,/다른 카카오톡 창보다 위에 있음/);
});
test('late foreground response after logout cannot restore a window',async()=>{
  let resolve;const f=fixture(()=>new Promise(r=>resolve=r));f.ready();const pending=f.poll();
  f.world.token='';f.world.window.fire('kakao-chat-session');resolve({state:'verified',active_window:room});await pending;
  assert.equal(f.el('uia-diagnostic-scope').value,null);assert.equal(f.el('uia-window-list').disabled,true);
});
test('inventory failure does not erase separately verified active window',async()=>{
  const f=fixture(path=>path.endsWith('/active')?{state:'verified',active_window:main}:Promise.reject(Error('unavailable')));
  f.ready();await f.poll();assert.equal(f.el('uia-diagnostic-scope').value,'main');assert.equal(f.el('uia-window-list').disabled,true);
});

test('duplicate title windows use separate opaque IDs and popup only shows observed status',async()=>{
  const C='c'.repeat(64),D='d'.repeat(64),popup={scope:'popup_or_unverified',title:'합성 팝업',x11_window:13,hwnd:23};
  let actual=main;
  const inventory={windows:[{...main,id:A,active:true},{...room,id:B,active:false},
    {...room,x11_window:14,hwnd:24,id:C,active:false},{...popup,id:D,active:false}]};
  const f=fixture(path=>path.endsWith('/active')?{active_window:actual,state:actual===popup?'unverified':'verified'}:inventory);
  f.ready();await f.poll();
  const options=f.el('uia-window-list').children.filter(n=>[B,C].includes(n.value));
  assert.equal(options.length,2);
  assert.notEqual(options[0].textContent,options[1].textContent);
  actual=popup;await f.poll();
  assert.equal(f.el('uia-diagnostic-scope').value,null);
  assert.match(f.el('uia-diagnostic-scope').textContent,/합성 팝업/);
  assert.equal(f.requests.filter(r=>r.options?.method==='POST').length,0);
});

test('a busy desktop lock retains the observed scope instead of emitting a false window change',async()=>{
  let actual={state:'verified',active_window:main}, inv=list;
  const f=fixture(path=>path.endsWith('/active')?actual:inv);
  f.ready();await f.poll();const renders=f.el('uia-window-list').replacements;
  actual={state:'busy',active_window:null};await f.poll();
  assert.equal(f.el('uia-diagnostic-scope').value,'main');
  assert.match(f.el('uia-diagnostic-scope').textContent,/다른 작업 중/);
  assert.equal(f.el('uia-window-list').disabled,true);
  assert.equal(f.el('uia-window-list').replacements,renders);
  assert.deepEqual(f.events,['main']);
  actual={state:'verified',active_window:room};inv={state:'busy',windows:[]};
  await f.poll();assert.equal(f.el('uia-diagnostic-scope').value,'room');
  assert.deepEqual(f.events,['main','room']);
  assert.equal(f.el('uia-window-list').replacements,renders);
  assert.equal(f.el('uia-window-list').disabled,true);
  inv=list;await f.poll();assert.deepEqual(f.events,['main','room']);
  assert.equal(f.el('uia-window-list').disabled,false);
});

test('foreground polls overlapping a fresh read cannot clear its scope; subsequent actual changes still invalidate',async()=>{
  let actual={state:'verified',active_window:main};
  const f=fixture(path=>path.endsWith('/active')?actual:list);f.ready();await f.poll();
  let resolve;actual=new Promise(r=>resolve=r);const pending=f.poll();
  const release=vm.runInContext('uiaRoomIdentity.beginRead()',f.world);
  assert.equal(vm.runInContext('uiaRoomIdentity.readPending()',f.world),true);
  resolve({state:'unverified',active_window:null});await pending;
  const count=f.requests.length;await f.poll();
  assert.equal(f.requests.length,count);
  assert.equal(f.el('uia-diagnostic-scope').value,'main');assert.deepEqual(f.events,['main']);
  release();release();assert.equal(vm.runInContext('uiaRoomIdentity.readPending()',f.world),false);
  actual={state:'verified',active_window:room};await f.poll();
  assert.deepEqual(f.events,['main','room']);assert.equal(f.el('uia-diagnostic-scope').value,'room');
  assert.equal(f.requests.filter(r=>r.options?.method==='POST').length,0);
});

test('only an explicitly readable exact unknown Kakao foreground enables read-only window scope',async()=>{
  const popup={scope:'popup_or_unverified',title:'합성 대화창',x11_window:15,hwnd:23};
  let result={state:'unverified',active_window:popup,readable:true};
  const f=fixture(path=>path.endsWith('/active')?result:list);
  f.ready();await f.poll();
  assert.equal(f.el('uia-diagnostic-scope').value,'window');
  assert.match(f.el('uia-diagnostic-scope').textContent,/창 종류 미확인 · 읽기 전용/);
  result={state:'unverified',active_window:popup,readable:false};await f.poll();
  assert.equal(f.el('uia-diagnostic-scope').value,null);
  result={state:'unverified',active_window:{...popup,hwnd:0},readable:true};await f.poll();
  assert.equal(f.el('uia-diagnostic-scope').value,null);
  assert.equal(f.requests.filter(r=>r.options?.method==='POST').length,0);
});

test('disconnected VNC still allows foreground and explicit window activation; expired API session clears them',async()=>{
  let current=main;
  const f=fixture((path,options)=>{
    if(path.endsWith('/activate')){
      current=room;return {state:'activated',active_window_id:B,active_window:room};
    }
    if(path.endsWith('/windows'))return list;
    return {state:'verified',active_window:current};
  });
  f.el('diagnostics-panel').open=true;f.el('status').dataset.kind='error';
  await f.poll();assert.equal(f.el('uia-diagnostic-scope').value,'main');
  const combo=f.el('uia-window-list');assert.equal(combo.disabled,false);combo.value=B;
  await combo.fire('change');await new Promise(r=>setImmediate(r));
  assert.equal(f.el('uia-diagnostic-scope').value,'room');
  assert.equal(f.requests.filter(r=>r.options?.method==='POST').length,1);
  f.world.token='';f.world.window.fire('kakao-chat-session');
  assert.equal(combo.disabled,true);assert.equal(f.el('uia-diagnostic-scope').value,null);
  const count=f.requests.length;combo.value=B;await combo.fire('change');await f.poll();
  assert.equal(f.requests.length,count);
});

test("completion refresh keeps the already observed room and rejects pre-completion late polls",async()=>{
  let active={state:'verified',readable:true,active_window:room},resolve;
  const f=fixture(path=>path.endsWith('/active')?active:list);f.ready();await f.poll();
  active=new Promise(r=>resolve=r);const pending=f.poll();
  f.world.window.fire('kakao-chat-window-changed');
  assert.equal(f.el('uia-diagnostic-scope').value,'room');assert.deepEqual(f.events,['room']);
  resolve({state:'verified',readable:true,active_window:main});await pending;
  assert.deepEqual(f.events,['room']);
  active={state:'verified',readable:true,active_window:main};await f.poll();
  assert.deepEqual(f.events,['room','main']);
  f.world.window.fire('kakao-chat-window-closed');assert.equal(f.el('uia-diagnostic-scope').value,null);
});

test("historic exact room is available to read with an unverified structure only when the response explicitly says readable",async()=>{
  const previous={...room,room_evidence:"previously_verified_exact"};
  let result={state:"unverified",active_window:previous,readable:true};
  const f=fixture(path=>path.endsWith("/active")?result:list);
  f.ready();await f.poll();
  assert.equal(f.el("uia-diagnostic-scope").value,"room");
  assert.match(f.el("uia-diagnostic-scope").textContent,/이전 동일 창 확인 · 읽기 전용/);
  result={...result,readable:false};await f.poll();
  assert.equal(f.el("uia-diagnostic-scope").value,null);
  assert.equal(f.requests.filter(r=>r.options?.method==="POST").length,0);
});
