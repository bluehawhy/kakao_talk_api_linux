const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { runInNewContext } = require("node:vm");

const html = readFileSync(join(__dirname, "..", "..", "index.html"), "utf8");
const start = html.indexOf("    function renderInstallation(value)");
const end = html.indexOf("    function updateOcrHighlight(", start);
assert.ok(start >= 0 && end > start);

function render(value, { token = "mock-session", pending = false } = {}) {
  const context = {
    installButton: {}, installationStatus: {},
    token, installRequestPending: pending, installation: null, value,
  };
  runInNewContext(html.slice(start, end) + "\nrenderInstallation(value);", context);
  return { label: context.installButton.textContent, disabled: context.installButton.disabled,
    status: context.installationStatus.textContent };
}

test("exact issue: installed files and launching mean Reinstall, but locked", () => {
  const v = render({ stage: "launching", label: "카카오톡 실행", package_installed: true,
    success: false, reinstall_available: false });
  assert.deepEqual(v, { label: "재설치", disabled: true, status: "상태: 카카오톡 실행 · 재설치 대기" });
});

test("a stale available flag cannot unlock a pending installer or recovery", () => {
  for (const stage of ["reinstall_checking_window", "reinstall_confirmation_required", "reinstall_launch_unconfirmed"]) {
    assert.equal(render({stage, package_installed: true, reinstall_available: true}).disabled, true);
  }
  assert.equal(render({package_installed: true, reinstall_status: "recovery_required",
    reinstall_available: true}).disabled, true);
});

test("ready or stopped client enables reinstall only when allowed and signed in", () => {
  for (const stage of ["complete", "installed_client_stopped"]) {
    const value = {stage, package_installed: true, reinstall_available: true};
    assert.equal(render(value).label, "재설치");
    assert.equal(render(value).disabled, false);
    assert.equal(render(value, {token: ""}).disabled, true);
    assert.equal(render(value, {pending: true}).disabled, true);
  }
});

test("use the package state before client success or the old API fallback", () => {
  assert.equal(render({package_installed: false, install_mode: "installed", success: true}).label, "설치");
  assert.equal(render({install_mode: "installed", client_ready: false}).label, "재설치");
  assert.equal(render({success: true, reinstall_available: true}).label, "재설치");
  assert.equal(render({install_mode: "wine_ready", kakao_install_available: true}).disabled, false);
  assert.equal(render({install_mode: "install_failed", result: "failed"}).label, "다시 설치");
});
