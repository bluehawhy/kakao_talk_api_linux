/* Run only inside the same-origin stock noVNC document in managed mode.
 * Keep noVNC's own viewport, keyboard, touch, clipboard, and menu. */
import UI from "./app/ui.js";

const managedParent = parent !== window && location.origin === "https://api.bluewaikiki.top";
let announced = false;
let started = false;
let connected = false;
let lastPaint = -Infinity;

function report(phase) {
  parent.postMessage({type: "kakao-vnc-event", phase}, location.origin);
}

function announce() {
  if (managedParent && !announced && !document.documentElement.classList.contains("noVNC_loading")) {
    announced = true;
    readiness.disconnect();
    report("boot");
  }
}
const readiness = new MutationObserver(announce);
readiness.observe(document.documentElement, {attributes: true, attributeFilter: ["class"]});
announce();

window.addEventListener("message", event => {
  if (!managedParent || event.origin !== location.origin || event.source !== parent ||
      event.data?.type !== "kakao-vnc-start" || started ||
      Object.keys(event.data).length !== 1) return;
  started = true;
  try {
    // The isolated server relay already performed upstream VNC auth. Browser
    // credentials and credential prompts are never part of this transport.
    UI.connect(null, null);
    const rfb = UI.rfb;
    if (!rfb) { report("failed"); return; }
    rfb.addEventListener("connect", () => {
      connected = true;
      report("connected");
    });
    rfb.addEventListener("disconnect", event => {
      connected = false;
      report(event.detail?.clean ? "closed" : "disconnected");
    });
    rfb.addEventListener("securityfailure", () => { report("security_failed"); rfb.disconnect(); });
    rfb.addEventListener("credentialsrequired", () => { report("credentials_required"); rfb.disconnect(); });
  } catch (_) {
    report("failed");
  }
});

// noVNC's Display flips its backing canvas onto the visible canvas with
// drawImage. Observe only the paint call, not pixels, text, or RFB bytes.
const context = globalThis.CanvasRenderingContext2D?.prototype;
if (context) {
  const drawImage = context.drawImage;
  context.drawImage = function (...args) {
    const result = Reflect.apply(drawImage, this, args);
    if (!connected || !this.canvas.closest?.("#noVNC_container")) return result;
    const now = performance.now();
    if (now - lastPaint >= 1000) {
      lastPaint = now;
      report("frame");
    }
    return result;
  };
}
