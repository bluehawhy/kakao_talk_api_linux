const { readdirSync } = require("node:fs");
const { join } = require("node:path");
const { spawnSync } = require("node:child_process");

// Explicit file list works on Windows, macOS and Linux, regardless of shell globbing.
function testFiles(directory) {
  return readdirSync(directory, { withFileTypes: true }).flatMap(entry => {
    const path = join(directory, entry.name);
    if (entry.isDirectory()) return testFiles(path);
    return /^test_.*\.cjs$/.test(entry.name) ? [path] : [];
  });
}
const files = testFiles(__dirname).sort();
if (!files.length) throw new Error("No JS regression files discovered.");
const result = spawnSync(process.execPath, ["--test", ...files], { stdio: "inherit" });
if (result.error) throw result.error;
process.exitCode = result.status ?? 1;
