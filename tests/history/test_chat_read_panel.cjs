const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const page = fs.readFileSync(new URL("../../index.html", require("node:url").pathToFileURL(__filename)), "utf8");
const script = [...page.matchAll(/<script>([\s\S]*?)<\/script>/g)]
  .map((match) => match[1]).find((script) => script.includes('const el = (s) => document.getElementById("chat-read-"'));

class Node {
  constructor() { this.children = []; this.events = {}; this.value = ""; }
  addEventListener(name, fn) { this.events[name] = fn; }
  fire(name, event) { return this.events[name]?.(event); }
  removeAttribute(name) { delete this[name]; }
  replaceChildren() { this.children = []; }
  appendChild(child) { this.children.push(child); }
  get childElementCount() { return this.children.length; }
  get valueAsNumber() { return this.value === "" ? NaN : Number(this.value); }
  close() { this.open = false; this.fire("close"); }
  showModal() { this.open = true; }
}

function fixture(api) {
  const elements = {};
  const get = (name) => elements[name] ??= new Node();
  const window = new Node(), screenRefreshButton = new Node(), screenshotRequests = [], ocrRequests = [];
  const world = {
    window, screenRefreshButton, token: "", apiBase: "https://test.invalid/kakao_talk",
    document: {getElementById: get, createElement: () => new Node()},
    URL: {createObjectURL: () => "blob:test", revokeObjectURL: (url) => { world.revoked.push(url); }},
    revoked: [],
    fetch: async (url, options) => {
      screenshotRequests.push({url, options});
      return {ok: true, headers: new Map([["X-Kakao-Window-Id", "91"], ["X-Kakao-Window-Region", "100,200,300,300"]]), blob: async () => ({})};
    },
    api: async (url, options) => {
      ocrRequests.push({url, body: JSON.parse(options.body)});
      return api?.();
    }
  };
  vm.runInNewContext('const privilegedHeaders=value=>({Authorization:"Bearer "+value,"X-Kakao-App-Browser":"1"});'+script, world);
  const el = (name) => get("chat-read-" + name);
  el("shot").naturalWidth = 640;
  el("shot").naturalHeight = 600;
  el("shot").getBoundingClientRect = () => ({left: 10, top: 10, width: 320, height: 300});
  const session = (token) => { world.token = token; window.fire("kakao-chat-session"); };
  return {el, world, session, screenRefreshButton, screenshotRequests, ocrRequests};
}

test("real image coordinates, pinned region, baseline, and repeat visible as new", async () => {
  // 목적: 축소된 사진에서 선택한 영역의 실제 픽셀과 창 ID를 보냅니다.
  // 방법: 두 점과 모의 서버 응답 세 개로 기준·변경 없음·반복 문구를 검증합니다.
  const replies = [
    {state:"baseline", candidates:[{text:"같은 문장"}], observation:"first"},
    {state:"unchanged", candidates:[{text:"같은 문장"}], observation:"second"},
    {state:"appended", new_candidates:[{text:"같은 문장"}], observation:"third"}
  ];
  const f = fixture(() => replies.shift());
  assert.equal(f.el("panel").hidden, true);
  f.session("short-viewer-session");
  await f.el("prepare").fire("click");
  assert.equal(f.screenshotRequests[0].url.endsWith("?bind_window=true"), true);
  assert.equal(f.screenshotRequests[0].options.cache, "no-store");
  f.el("shot").fire("click", {clientX: 70, clientY: 120});
  f.el("shot").fire("click", {clientX: 150, clientY: 220});
  f.el("apply").fire("click");
  assert.equal(f.el("dialog").open, false);
  assert.deepEqual(f.world.revoked, ["blob:test"]);
  await f.el("run").fire("click");
  assert.deepEqual(f.ocrRequests[0].body, {region:{x:120,y:220,width:160,height:200}, window_id:91, previous:null});
  await f.el("run").fire("click");
  assert.equal(f.ocrRequests[1].body.previous, "first");
  assert.equal(f.el("results").hidden, true);
  await f.el("run").fire("click");
  assert.equal(f.el("results").children[0].textContent, "같은 문장");
  f.screenRefreshButton.fire("click");
  assert.equal(f.el("run").disabled, true);
  assert.equal(f.el("results").hidden, true);
});

test("out-of-window coordinates are rejected and logout drops pending results", async () => {
  // 목적: 활성 창 밖에 있는 글자와 로그아웃 뒤 늦게 도착한 결과를 노출하지 않습니다.
  // 방법: 잘못된 좌표를 거부하고 정상 요청을 보낸 직후 로그아웃합니다.
  let respond;
  const f = fixture(() => new Promise((resolve) => { respond = resolve; }));
  f.session("short-viewer-session");
  await f.el("prepare").fire("click");
  const coords = (values) => ["x","y","width","height"].forEach((axis, i) => f.el(axis).value = String(values[i]));
  coords([0,0,100,100]);
  f.el("apply").fire("click");
  assert.equal(f.el("run").disabled, true);
  coords([100,200,150,100]);
  f.el("apply").fire("click");
  const pending = f.el("run").fire("click");
  f.session("");
  respond({state:"appended", new_candidates:[{text:"보이면 안 됨"}], observation:"late"});
  await pending;
  assert.equal(f.el("results").hidden, true);
  assert.equal(f.el("panel").hidden, true);
});

test("legacy capture ignores a response that arrives after logout", async () => {
  // 목적: 로그인 종료 이후 늦게 도착한 기존 화면 캡처를 아무도 볼 수 없어야 합니다.
  // 방법: 가짜 PNG 응답을 지연시켜 로그아웃 뒤 도착시키고 팝업·이미지 생성 여부를 봅니다.
  const source = page.slice(
    page.indexOf('    screenCaptureButton.addEventListener("click"'),
    page.indexOf('    screenRefreshButton.addEventListener("click"')
  );
  let reply, created = 0;
  const world = {
    screenCaptureButton: new Node(), screenCaptureImage: new Node(), screenCaptureDialog: new Node(),
    ocrNotice: new Node(), token:"synthetic", apiBase:"https://test.invalid", frame:{},document:{getElementById:()=>({open:true})},
    fetch: () => new Promise((resolve) => { reply = resolve; }),
    URL: {createObjectURL: () => { created++; return "blob:synthetic"; }, revokeObjectURL: () => {}},
    screenCaptureUrl: null
  };
  vm.runInNewContext('const privilegedHeaders=value=>({Authorization:"Bearer "+value,"X-Kakao-App-Browser":"1"});'+source, world);
  const pending = world.screenCaptureButton.fire("click");
  world.token = "";
  reply({ok:true, blob:async () => ({})});
  await pending;
  assert.equal(created, 0);
  assert.equal(world.screenCaptureDialog.open, undefined);
});

test("reviewed self chat displays originals, sends only explicit corrected texts, and pages archive", async () => {
  // 목적/방법: 읽기와 DB 저장을 분리하고 개별 OCR 오타를 고쳐도 반복 줄이 합쳐지지 않는다.
  const replies=[
    {state:"baseline", candidates:[{text:"1651",side:"right"},{text:"1651",side:"right"}],
      review:{ticket:"synthetic-review",images:["AAA=","AAA="]}},
    {state:"complete",saved:2,mode:"initial"},
    {items:[{text:"TEST",direction:"outgoing"}],next_before:24},
    {items:[{text:"이전 수신",direction:"incoming"}],next_before:null}
  ];
  const f=fixture(()=>replies.shift());
  f.session("short-viewer-session");
  await f.el("prepare").fire("click");
  ["x","y","width","height"].forEach((axis,i)=>f.el(axis).value=String([120,220,160,200][i]));
  f.el("apply").fire("click");
  await f.el("review-run").fire("click");
  assert.equal(f.ocrRequests.length,1);
  assert.equal(f.ocrRequests[0].body.review_save,true);
  const [first,second]=f.el("review-fields").children;
  assert.equal(first.children[0].src,"data:image/png;base64,AAA=");
  assert.equal(first.children[1].value,"1651");
  await f.el("review-save").fire("click");
  assert.equal(f.ocrRequests.length,1);
  first.children[1].value=second.children[1].value="TEST";
  f.el("review-confirm").checked=true;
  f.el("review-confirm").fire("change");
  await f.el("review-save").fire("click");
  assert.deepEqual(f.ocrRequests[1],{url:"/v1/desktop/chat-history/reviewed/save",body:{
    ticket:"synthetic-review",confirm:true,texts:["TEST","TEST"]}});
  assert.equal(f.el("review").hidden,true);
  await f.el("archive").fire("click");
  assert.match(f.el("archive-results").children[0].textContent,/보낸 메시지 · TEST/);
  await f.el("archive-older").fire("click");
  assert.deepEqual(f.ocrRequests[3].body,{limit:20,before:24});
  assert.match(f.el("archive-results").children[0].textContent,/받은 메시지 · 이전 수신/);
  assert.equal(f.el("archive-older").disabled,true);
  f.session("");
  assert.equal(f.el("archive-results").childElementCount,0);
});
