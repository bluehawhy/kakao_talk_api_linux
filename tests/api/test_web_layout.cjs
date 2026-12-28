const test = require("node:test"), assert = require("node:assert/strict"), fs = require("node:fs");
const html = fs.readFileSync(new URL("../../index.html", require("node:url").pathToFileURL(__filename)), "utf8");
const markup = html.split("<script>")[0];

function fold(id) {
  const pattern = new RegExp('<details\\b([^>]*\\bid="'+id+'"[^>]*)>([\\s\\S]*?)</details>');
  const match = markup.match(pattern);
  assert.ok(match, id + "는 details로 존재해야 한다");
  assert.doesNotMatch(match[1], /\bopen(?:\s|=|$)/);
  return match[2];
}
function hasId(text, id) { assert.ok(text.includes('id="'+id+'"'), id); }

test("main chat stays accessible by default and notice remains separate", () => {
  // 목적/방법: 서버 연결·일반 전송·단계별 전송·알림 조회를 기본 화면에서 이용할 수 있는지 확인한다.
  const head = markup.slice(0, markup.indexOf('id="screen-panel"'));
  for (const id of ["screen-privilege-status","web-chat-send-text","web-chat-send-button",
    "web-chat-send-open","web-chat-send-room","web-chat-send-archive","web-chat-send-status","notice-archive-refresh"]) hasId(head,id);
  assert.ok(head.indexOf('id="web-chat-send-form"') < head.indexOf('id="notice-archive"'));
  assert.doesNotMatch(html, /notice-archive-probe|notification-previews\/probe|알림 감지 테스트/);
  hasId(head,"notice-archive-refresh");
});

test("one default-open native chat disclosure contains all three functional sections",()=>{
  // 목적/방법: 기본 열린 네이티브 details의 summary가 유일한 바깥 접기 조작이며
  // 화면 크기나 접힘 상태와 무관하게 기존 form과 상태/기능 ID를 그대로 유지한다.
  const start=markup.indexOf('id="chat-panel"'),end=markup.indexOf('id="notice-archive"');
  assert.ok(start>=0 && end>start);
  const panel=markup.slice(start,end);
  assert.match(panel,/^id="chat-panel"[^>]*\bopen>/);
  assert.match(panel,/^id="chat-panel"[^>]*>\s*<summary><span id="web-chat-send-title">카카오톡 채팅/);
  assert.match(panel,/채팅창 제어 · 말풍선 읽기 · 채팅 보내기/);
  for(const id of ["web-chat-send-form","chat-open-title","chat-read-current-title","chat-send-current-title",
    "web-chat-send-room","visible-bubbles-read","web-chat-send-draft","web-chat-send-button","web-chat-send-status"])
    hasId(panel,id);
  assert.doesNotMatch(panel,/<template|\binert\b|id="diagnostics-panel"/);
  assert.match(html,/@media \(max-width:620px\)\s*\{[\s\S]*?#chat-panel \.chat-section \.controls > button \{[^}]*min-width:0/);
  // 브라우저 기본 summary 동작을 이용하고, 접기/펼치기 이벤트로 API를 호출하지 않는다.
  const code=html.slice(html.indexOf("<script>"));
  assert.doesNotMatch(code,/chat-panel/);
});

test("viewer, settings and developer tools start collapsed, with all existing controls",() => {
  // 목적/방법: 화면과 설정·개발자 도구는 기본 접힘이며 기존 실제 버튼들이 해당 영역에 남는지 확인한다.
  const viewer=fold("screen-panel"), settings=fold("settings-panel"), dev=fold("diagnostics-panel");
  for (const id of ["screen","screen-capture-button","screen-refresh-button","fullscreen"]) hasId(viewer,id);
  for (const id of ["install-button"]) hasId(settings,id);
  assert.doesNotMatch(settings,/kakao-login-form|kakao-account|kakao-password/);
  // 카카오톡 설정은 개발자 도구 아래 맨 마지막 카드이며 모달이나 footer와 분리한다.
  assert.ok(markup.indexOf('id="diagnostics-panel"') < markup.indexOf('id="settings-panel"'));
  assert.ok(markup.indexOf('id="settings-panel"') < markup.indexOf("<footer"));
  const afterSettings=markup.slice(markup.indexOf('id="settings-panel"'),markup.indexOf('<dialog id="reinstall-dialog"'));
  assert.doesNotMatch(afterSettings,/<details\b[^>]*\bid="(?:screen|diagnostics|chat)-panel"/);

  for (const id of ["uia-tree-button","uia-tree-search","uia-inspect-button","uia-nav-chat",
    "uia-nav-search","uia-nav-query","uia-hybrid-draft","uia-hybrid-send","ocr-button","chat-read-panel",
    "api-self-status-refresh"]) hasId(dev,id);
  assert.match(dev, /id="self-test-panel" style="display:none!important" inert/);
});

test("dialog targets remain independent and every element ID is unique",() => {
  // 목적/방법: 닫힌 details에 모달이 갇혀 검증이 멈추지 않으며 모든 JS 대상 ID가 유일한지 확인한다.
  const after=markup.slice(markup.indexOf('id="diagnostics-panel"'));
  const ids=[...markup.matchAll(/\bid="([^"]+)"/g)].map(m=>m[1]);
  assert.equal(ids.length,new Set(ids).size);
  for (const id of ["screen-capture-dialog","uia-tree-dialog","bubble-preview-dialog","reinstall-dialog"])
    assert.ok(after.indexOf('id="'+id+'"') > after.indexOf("</details>"));
});

test("notice view makes only read-only archive requests after explicit refresh",async()=>{
  // 목적/방법: 테스트 버튼 제거 후 로그인만으로 요청하지 않고 저장 결과 조회만 수행한다.
  const vm=require("node:vm");
  const script=[...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m=>m[1]).find(s=>s.includes('document.getElementById("notice-archive"'));
  class Node {
    constructor(){this.children=[];this.events={};this.textContent="";}
    addEventListener(n,f){(this.events[n]??=[]).push(f)}
    async fire(n){for(const f of this.events[n]??[])await f();}
    replaceChildren(){this.children=[]}
    append(...items){this.children.push(...items)}
    get childElementCount(){return this.children.length}
  }
  const nodes={},get=n=>nodes[n]??=new Node(),calls=[];
  const world={token:"",window:new Node(),document:{getElementById:get,createElement:()=>new Node()},
    api:async(path,options)=>{calls.push({path,options});return {enabled:true,items:[]}},expireSession:()=>{}};
  const end=script.indexOf('    (() => {\n      const name=document.getElementById("web-active-chat-room");');
  vm.runInNewContext(end<0?script:script.slice(0,end),world);
  assert.equal(calls.length,0);
  world.token="fixture";await world.window.fire("kakao-chat-session");
  assert.equal(calls.length,0);
  await get("notice-archive-refresh").fire("click");
  assert.deepEqual(calls,[{path:"/v1/desktop/notification-previews",options:undefined}]);
  assert.match(get("notice-archive-state").textContent,/아직 저장된 미리보기/);
  world.token="";await world.window.fire("kakao-chat-session");
  assert.equal(get("notice-archive").hidden,true);
  assert.equal(get("notice-archive-refresh").disabled,true);
});
