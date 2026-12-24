const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { runInNewContext } = require("node:vm");

const read = path => readFileSync(join(__dirname, "..", "..", path), "utf8");
const managed = read("app/viewer/viewer_managed.html").split("<script>")[1].split("</script>")[0];
const client = read("app/viewer/viewer_client.js").replace('import UI from "./app/ui.js";', "");
const settle = () => new Promise(resolve => setImmediate(resolve));

function managedHarness() {
  let now = 1_000_000;
  let id = 0;
  const timers = new Map(), intervals = [];
  const handlers = {}, messages = [], frames = [], credentials = [];
  const outer = {postMessage: (message, origin) => messages.push([message, origin])};
  const location = new URL("https://api.example/kakao_talk/viewer/managed.html?parentOrigin=https://app.example");
  const state = {};
  const env = {
    URL, URLSearchParams, AbortController, location,
    parent: outer, navigator: {onLine:true},
    Date: {now: () => now},
    setTimeout: (cb, delay) => {timers.set(++id, {cb, delay}); return id;},
    clearTimeout: id => timers.delete(id),
    setInterval: cb => intervals.push(cb),
    fetch: async (url, init) => {
      credentials.push([url, init.headers.Authorization, init.cache]);
      return {ok:true, json:async () => ({vnc_password:"fixture!", expires_at:now / 1000 + 1800})};
    },
    window: {addEventListener: (type, fn) => handlers[type] = fn},
    document: {
      referrer:"https://app.example/",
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
    connect: (origin = "https://app.example", source = outer) => handlers.message({
      origin, source, data:{type:"kakao-viewer-session", token:"fixture-token"},
    }),
    feed: (phase, frame = frames.at(-1)) => handlers.message({
      origin:"https://api.example", source:frame, data:{type:"kakao-vnc-event", phase},
    }),
    phase: () => messages.at(-1)?.[0].phase, messages, frames, credentials, timers,
    fire: delay => {
      const option = [...timers].find(([,item]) => item.delay === delay);
      assert.ok(option, "timer " + delay + " not found");
      timers.delete(option[0]);
      option[1].cb();
    },
    idle: delta => { now += delta; intervals.forEach(cb => cb()); },
  };
}

test("managed frame starts only from its parent and sends one password without URL/storage", async () => {
  const h = managedHarness();
  h.connect("https://wrong.example"); h.connect("https://app.example", {});
  await settle();
  assert.equal(h.credentials.length, 0);
  h.connect(); await settle();
  const frame = h.frames[0];
  assert.deepEqual(h.credentials[0], ["/kakao_talk/v1/desktop/session/credentials", "Bearer fixture-token", "no-store"]);
  assert.ok(!frame.src.includes("fixture"));
  const src = new URL(frame.src);
  assert.equal(src.searchParams.get("path"), "kakao_talk/viewer/websockify");
  assert.equal(src.searchParams.get("autoconnect"), "false");
  assert.equal(src.searchParams.get("encrypt"), "true");
  h.connect(); h.feed("boot"); h.feed("boot");
  assert.equal(h.credentials.length, 1);
  assert.equal(frame.sent.length, 1);
  assert.equal(frame.sent[0][0].password, "fixture!");
  assert.ok(h.messages.every(message => !JSON.stringify(message).includes("fixture")));
});

test("connected without a first paint times out and retries once; a quiet canvas never reconnects", async () => {
  const h = managedHarness();
  h.connect(); await settle();
  h.feed("boot"); h.feed("connected");
  assert.equal(h.phase(), "frame_pending");
  const first = h.frames[0];
  h.fire(16000);
  assert.equal(h.phase(), "retrying");
  assert.equal(first.removed, true);
  h.feed("frame", first);
  assert.equal(h.phase(), "retrying");
  h.fire(1500); await settle();
  assert.equal(h.frames.length, 2);
  h.feed("boot"); h.feed("connected"); h.feed("frame");
  assert.equal(h.phase(), "ready");
  assert.ok(![...h.timers.values()].some(timer => timer.delay === 16000));
  h.idle(31000);
  assert.equal(h.phase(), "quiet");
  assert.equal(h.frames.length, 2);
  h.feed("frame");
  assert.equal(h.phase(), "ready");
  h.feed("disconnected");
  assert.equal(h.phase(), "disconnected");
  assert.ok(![...h.timers.values()].some(timer => timer.delay === 1500));
});

test("clean close or credential rejection never automatically reconnect", async () => {
  for (const [phase, expected] of [["closed", "disconnected"], ["credentials_required", "security_failed"]]) {
    const h = managedHarness();
    h.connect(); await settle();
    h.feed("boot"); h.feed(phase);
    assert.equal(h.phase(), expected);
    assert.ok(![...h.timers.values()].some(timer => timer.delay === 1500));
  }
});

test("stock UI takes the first credential directly and only reports real RFB/canvas events", () => {
  const calls = [], messages = [], handlers = {};
  const rfb = {addEventListener: (key, fn) => handlers[key] = fn};
  const UI = {connect: (...args) => calls.push(args), rfb};
  const parent = {postMessage: (e, origin) => messages.push([e.phase, origin])};
  let receive;
  let now = 0;
  const canvasProto = {drawImage() { return "painted"; }};
  const env = {
    UI, parent, location: {origin:"https://api.example"},
    performance: {now: () => now},
    MutationObserver: class {observe() {} disconnect() {}},
    document: {documentElement: {classList:{contains: () => false}}},
    window: {addEventListener: (_, fn) => {receive = fn;}},
    CanvasRenderingContext2D: {prototype:canvasProto},
  };
  runInNewContext(client, env);
  assert.equal(messages.at(-1)[0], "boot");
  const msg = {origin:"https://api.example", source:parent, data:{type:"kakao-vnc-start",password:"fixture!"}};
  receive({...msg, source:{}}); receive(msg); receive(msg);
  assert.deepEqual(calls, [[null,"fixture!"]]);
  const live = {canvas:{closest: () => true}};
  const hidden = {canvas:{closest: () => false}};
  canvasProto.drawImage.call(live);
  assert.equal(messages.at(-1)[0], "boot");
  handlers.connect(); canvasProto.drawImage.call(hidden);
  assert.equal(messages.at(-1)[0], "connected");
  canvasProto.drawImage.call(live); canvasProto.drawImage.call(live);
  assert.equal(messages.filter(x => x[0] === "frame").length, 1);
  now += 1000; canvasProto.drawImage.call(live);
  assert.equal(messages.filter(x => x[0] === "frame").length, 2);
  handlers.disconnect({detail:{clean:true}});
  assert.equal(messages.at(-1)[0], "closed");
});
