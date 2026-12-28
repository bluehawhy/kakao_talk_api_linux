const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { runInNewContext } = require("node:vm");
const read = path => readFileSync(join(__dirname, "..", "..", path), "utf8");
const managed = read("app/viewer/viewer_managed.html").split("<script>")[1].split("</script>")[0];
const client = read("app/viewer/viewer_client.js").replace('import UI from "./app/ui.js";', "");
const api = "https://api.bluewaikiki.top", app = "https://app.bluewaikiki.top";

function managedHarness(origin = api) {
  let now = 1_000_000, id = 0;
  const timers = new Map(), intervals = [];
  const handlers = {}, messages = [], frames = [];
  const outer = {postMessage: (message, origin) => messages.push([message, origin])};
  const location = new URL(origin + "/kakao_talk/viewer/managed.html?password=ignore&parentOrigin=https://wrong.invalid");
  const state = {};
  const env = {
    URL, location,parent:outer,
    Date: {now: () => now},
    setTimeout: (cb, delay) => {timers.set(++id, {cb, delay}); return id;},
    clearTimeout: id => timers.delete(id),
    setInterval: cb => intervals.push(cb), clearInterval: () => {},
    fetch: () => {throw Error("browser must never request credentials")},
    window: {addEventListener: (type, fn) => handlers[type] = fn},
    document: {
      getElementById: () => state,
      body: {appendChild: frame => frames.push(frame)},
      createElement: () => ({
        sent: [],
        get contentWindow() { return this; },
        postMessage(message, origin) { this.sent.push([message, origin]); },
        remove() { this.removed = true; },
      }),
    },
  };
  runInNewContext(managed, env);
  return {
    feed: (phase, frame = frames.at(-1), origin = api) => handlers.message({
      origin, source:frame, data:{type:"kakao-vnc-event", phase},
    }),
    forged: () => handlers.message({origin:app, source:outer, data:{type:"kakao-viewer-session",token:"legacy"}}),
    phase: () => messages.at(-1)?.[0].phase, messages, frames, timers,
    fire: delay => {
      const option = [...timers].find(([,item]) => item.delay === delay);
      assert.ok(option); timers.delete(option[0]); option[1].cb();
    },
    idle: delta => { now += delta; intervals.forEach(cb => cb()); },
  };
}
test("managed screen opens only fixed cookie WS, ignores parent/query credentials", () => {
  assert.equal(managedHarness("https://wrong.invalid").frames.length,0);
  const h = managedHarness();
  assert.equal(h.frames.length,1);
  const frame = h.frames[0], src = new URL(frame.src);
  assert.equal(src.searchParams.get("path"), "kakao_talk/viewer/registered-websockify");
  assert.equal(src.searchParams.get("autoconnect"), "false");
  assert.equal(src.searchParams.get("encrypt"), "true");
  assert.ok(!src.searchParams.has("password"));
  h.forged();
  h.feed("boot",frame,"https://wrong.invalid");
  assert.equal(frame.sent.length,0);
  h.feed("boot",{});h.feed("boot");h.feed("boot");
  assert.equal(frame.sent.length,1);
  assert.equal(JSON.stringify(frame.sent[0][0]), '{"type":"kakao-vnc-start"}');
  assert.ok(h.messages.every(item => item[1]===app));
});
test("first paint timeout, quiet and disconnect never attempt automatic reauthorization", () => {
  const h=managedHarness(), first=h.frames[0];
  h.feed("boot");h.feed("connected");
  assert.equal(h.phase(),"frame_pending");
  h.fire(16000);
  assert.equal(h.phase(),"viewer_unavailable");assert.equal(first.removed,true);
  h.feed("frame",first);
  assert.equal(h.frames.length,1);
  const active=managedHarness();
  active.feed("boot");active.feed("connected");active.feed("frame");
  assert.equal(active.phase(),"ready");active.idle(31000);
  assert.equal(active.phase(),"quiet");
  active.feed("frame");assert.equal(active.phase(),"ready");
  active.feed("disconnected");assert.equal(active.phase(),"disconnected");
  assert.equal(active.frames.length,1);
});
test("credential rejection closes without password prompt or reconnect", () => {
  for(const phase of ["credentials_required","security_failed","closed"]){
    const h=managedHarness();h.feed("boot");h.feed(phase);
    assert.equal(h.phase(),phase==="closed"?"disconnected":"security_failed");
    assert.equal(h.frames[0].removed,true);
    assert.equal(h.frames.length,1);
  }
});
test("stock noVNC uses explicit null credential and real frame events only", () => {
  const calls=[],messages=[],handlers={};let disconnects=0;
  const rfb={addEventListener:(key,fn)=>handlers[key]=fn,disconnect(){disconnects++;}};
  const UI={connect:(...args)=>calls.push(args),rfb};
  const parent={postMessage:(e,origin)=>messages.push([e.phase,origin])};
  let receive,now=0;
  const canvasProto={drawImage(){return "painted";}};
  const env={UI,parent,location:{origin:api},performance:{now:()=>now},
    MutationObserver:class{observe(){}disconnect(){}},
    document:{documentElement:{classList:{contains:()=>false}}},
    window:{addEventListener:(_,fn)=>receive=fn},
    CanvasRenderingContext2D:{prototype:canvasProto}};
  runInNewContext(client,env);
  const msg={origin:api,source:parent,data:{type:"kakao-vnc-start"}};
  receive({...msg,source:{}});receive({...msg,data:{...msg.data,password:"ignored"}});
  assert.deepEqual(calls,[]);
  receive(msg);receive(msg);assert.deepEqual(calls,[[null,null]]);
  const live={canvas:{closest:()=>true}},hidden={canvas:{closest:()=>false}};
  canvasProto.drawImage.call(live);assert.equal(messages.at(-1)[0],"boot");
  handlers.connect();canvasProto.drawImage.call(hidden);
  assert.equal(messages.at(-1)[0],"connected");
  canvasProto.drawImage.call(live);canvasProto.drawImage.call(live);
  assert.equal(messages.filter(x=>x[0]==="frame").length,1);
  now+=1000;canvasProto.drawImage.call(live);
  assert.equal(messages.filter(x=>x[0]==="frame").length,2);
  handlers.credentialsrequired();assert.equal(disconnects,1);
});
