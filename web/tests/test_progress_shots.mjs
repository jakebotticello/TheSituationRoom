// P36-32: the Progress tab as the owner sees it. Opens the fixtures page with the Progress tab showing 3 rings, then 10 rings with long
// labels, at a 1920x1080 window, checks the ring count, and writes two PNGs per count into the worktree root: the whole page and
// the card alone. For orch to read before the freeze. Run through run_page.mjs, never against the live daemon:
//   node web/tests/run_page.mjs test_progress_shots.mjs http://127.0.0.1:8799/web/index.html?fixtures=1
import {writeFileSync} from "node:fs";
import path from "node:path";
import {fileURLToPath} from "node:url";
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: the progress shots require fixtures=1");
const OUT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(target.webSocketDebuggerUrl);
let id = 0; const pending = new Map();
ws.addEventListener("message", (m) => { const it = JSON.parse(m.data); if (it.id && pending.has(it.id)) { const p = pending.get(it.id); pending.delete(it.id); it.error ? p.reject(new Error(it.error.message)) : p.resolve(it.result); } });
await new Promise((r) => ws.addEventListener("open", r));
const send = (method, params = {}) => new Promise((resolve, reject) => { const n = ++id; pending.set(n, {resolve, reject}); ws.send(JSON.stringify({id: n, method, params})); });
const js = async (expression) => {
  const out = await send("Runtime.evaluate", {expression, awaitPromise: true, returnByValue: true});
  if (out.exceptionDetails) throw new Error(out.exceptionDetails.exception?.description || out.exceptionDetails.text);
  return out.result.value;
};
await send("Runtime.enable");
await send("Network.enable"); await send("Network.setCacheDisabled", {cacheDisabled: true});
await send("Emulation.setDeviceMetricsOverride", {width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false});

const checks = [];
for (const n of [3, 10]) {
  await send("Page.navigate", {url: `${base}&progress=${n}`}); await sleep(3500);
  const rings = await js(`document.querySelectorAll('.signal-summary .progress-ring').length`);
  const box = await js(`(() => { const b = document.querySelector('.signal-summary').getBoundingClientRect(); return {x: b.x, y: b.y, width: b.width, height: b.height}; })()`);
  checks.push({name: `${n} rings are drawn in the Control card`, ok: rings === n, got: rings});
  const page = await send("Page.captureScreenshot", {format: "png"});
  writeFileSync(path.join(OUT, `shot_progress_${n}_page.png`), Buffer.from(page.data, "base64"));
  const card = await send("Page.captureScreenshot", {format: "png", clip: {...box, scale: 2}});
  writeFileSync(path.join(OUT, `shot_progress_${n}.png`), Buffer.from(card.data, "base64"));
  console.log(`wrote shot_progress_${n}.png (card ${Math.round(box.width)}x${Math.round(box.height)}) and shot_progress_${n}_page.png`);
}
await send("Target.closeTarget", {targetId: target.id}).catch(() => {});
ws.close();
for (const c of checks) console.log(`${c.ok ? "PASS" : "FAIL"} ${c.name}${c.ok ? "" : ` (got ${JSON.stringify(c.got)})`}`);
process.exit(checks.every((c) => c.ok) ? 0 : 1);
