// P53-3 (owner room:1457413, revw3 PLAN YES 1458151): the Phase card scrolls, it never expands. A phase with 3, 8 or 300 build items must leave the
// ribbon and every card box exactly as it was at the same width; the nodes of the big one sit in a scrolling track, and the corner picker and the
// "N of M Build Items" footer stay inside the card. Run at every layout: 2560 (the wide single row), 2240 and 1920 (the 24-track masthead),
// 1500 and 1300 (the 3-track masthead), 1081 (the lowest two-row width). The fixtures page, a ledger injected through api.get, never the live daemon:
//   node web/tests/run_page.mjs test_phase_scroll.mjs http://127.0.0.1:8799/web/index.html?fixtures=1
import {CDP_PORT} from "./cdp_port.mjs";
import {isFixturesUrl} from "./fixtures_url.mjs";

const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!isFixturesUrl(base)) { console.error("ABORT: fixtures URL required"); process.exit(2); }
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(target.webSocketDebuggerUrl), pending = new Map(), errors = [];
let id = 0;
ws.addEventListener("message", (m) => { const msg = JSON.parse(m.data);
  if (msg.id && pending.has(msg.id)) { const {res, rej} = pending.get(msg.id); pending.delete(msg.id); msg.error ? rej(new Error(msg.error.message)) : res(msg.result); }
  if (msg.method === "Runtime.exceptionThrown") errors.push(msg.params.exceptionDetails.text); });
await new Promise((r) => ws.addEventListener("open", r));
const send = (method, params = {}) => new Promise((res, rej) => { const i = ++id; pending.set(i, {res, rej}); ws.send(JSON.stringify({id: i, method, params})); });
await send("Runtime.enable"); await send("Page.enable");
await send("Network.enable"); await send("Network.setCacheDisabled", {cacheDisabled: true});

// One ledger with a single phase of n items, none observed; the page repaints from it, and the boxes and the track are read back.
const READ = (n) => `(async () => {
  const {api, room} = await import('/web/room.js');
  window.__get ||= api.get;
  const ledger = {phases: [{id: 1, name: 'Scroll', observations: Array.from({length: ${n}}, (_, i) => ({name: 'Item ' + (i + 1), description: 'd', acceptance: 'Check ' + (i + 1)}))}], passed: [], observed: []};
  api.get = async (path) => path === '/api/phases' ? ledger : window.__get(path);
  room.emit('phases', {});
  await new Promise((r) => setTimeout(r, 400));
  const box = (e) => { const b = e.getBoundingClientRect(); return [Math.round(b.left), Math.round(b.top), Math.round(b.right), Math.round(b.bottom)]; };
  const sel = ['#projectProgress', '#walk', '#buildTelemetry', '#usage', '.agents-card', '.desk-card', '.hours-card'];
  const cards = sel.map((s) => { const e = document.querySelector(s); return e && e.getBoundingClientRect().width > 0 ? box(e) : null; });
  const walk = document.querySelector('#walk'), track = walk.querySelector('.progress-track'), pick = walk.querySelector('.phase-pick'), foot = walk.querySelector('.progress-gauge > b');
  const w = box(walk), cs = getComputedStyle(track);
  return {cards, ribbon: box(document.querySelector('.status-ribbon')), nodes: walk.querySelectorAll('.progress-node').length,
    overflowY: cs.overflowY, scrolls: track.scrollHeight > track.clientHeight + 1, contain: getComputedStyle(walk).contain,
    pickInside: (() => { const p = box(pick); return p[0] >= w[0] && p[2] <= w[2] && p[3] <= w[3] && p[1] >= w[1]; })(),
    footInside: (() => { const f = box(foot); return f[0] >= w[0] - 1 && f[2] <= w[2] + 1 && f[1] >= w[1] - 1 && f[3] <= w[3] + 1; })(), footText: foot.textContent};
})()`;
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const checks = [];
for (const [width, height] of [[2560, 1200], [2240, 1200], [1920, 1080], [1500, 900], [1300, 900], [1081, 900]]) {
  await send("Emulation.setDeviceMetricsOverride", {width, height, deviceScaleFactor: 1, mobile: false});
  await send("Page.navigate", {url: base}); await sleep(3500);
  const run = async (n) => {
    const out = await send("Runtime.evaluate", {expression: READ(n), awaitPromise: true, returnByValue: true});
    if (out.exceptionDetails) throw new Error(`${width}/${n}: ${out.exceptionDetails.exception?.description || out.exceptionDetails.text}`);
    return out.result.value;
  };
  const r3 = await run(3), r8 = await run(8), r300 = await run(300);
  checks.push({name: `${width}: the 300-item phase leaves the ribbon and every card box as the 3-item phase had them`, ok: same(r3.cards, r300.cards) && same(r3.ribbon, r300.ribbon), got: {r3: r3.cards, r300: r300.cards}});
  checks.push({name: `${width}: the 8-item phase leaves them the same too`, ok: same(r3.cards, r8.cards) && same(r3.ribbon, r8.ribbon), got: {r3: r3.cards, r8: r8.cards}});
  checks.push({name: `${width}: all 300 nodes are in the page and their track scrolls (overflow-y auto, taller than its box)`, ok: r300.nodes === 300 && ["auto", "scroll"].includes(r300.overflowY) && r300.scrolls, got: {nodes: r300.nodes, overflowY: r300.overflowY, scrolls: r300.scrolls}});
  checks.push({name: `${width}: the 3-item phase does not scroll`, ok: r3.nodes === 3 && !r3.scrolls, got: {nodes: r3.nodes, scrolls: r3.scrolls}});
  checks.push({name: `${width}: the corner picker and the "0 of 300 Build Items" footer stay inside the card`, ok: r300.pickInside && r300.footInside && /300 Build Items/.test(r300.footText), got: {pick: r300.pickInside, foot: r300.footInside, text: r300.footText}});
  checks.push({name: `${width}: the card is size-contained (it adds nothing to the row)`, ok: /size/.test(r300.contain), got: r300.contain});
  if (width === 1920) {
    const shot = await send("Page.captureScreenshot", {format: "png", clip: {x: r300.ribbon[0], y: r300.ribbon[1], width: r300.ribbon[2] - r300.ribbon[0], height: r300.ribbon[3] - r300.ribbon[1], scale: 1}});
    console.log("1920 ribbon with a 300-item phase: png", shot.data.length, "base64 chars");
  }
}
checks.push({name: "no page exceptions", ok: errors.length === 0, got: errors});
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`); ws.close();
for (const c of checks) console.log(`${c.ok ? "PASS" : "FAIL"} ${c.name}${c.ok ? "" : ` (got ${JSON.stringify(c.got)})`}`);
console.log(`${checks.filter((c) => c.ok).length}/${checks.length} passed`);
process.exit(checks.every((c) => c.ok) ? 0 : 1);
