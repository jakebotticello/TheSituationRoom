// G83 / P36-32: the Progress card's whole ring set fits the card with no clipping, at more than one window size (owner room:830077;
// his frame was 3840x1009). For 3 and 10 rings at each size: the card does not scroll, and every ring's label and percentage end at or
// above the bottom of the Control card that holds them. Run through run_page.mjs (fixtures page only):
//   node web/tests/run_page.mjs test_progress_fit.mjs
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: the progress fit test requires fixtures=1");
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

const measure = (gridBound) => `(() => {
  const host = document.querySelector('.signal-summary'), card = document.querySelector('.signal-summary .progress-card');
  if (!host || !card) return null;
  const grid = host.closest('.control-grid'), gb = grid && ${gridBound} ? grid.getBoundingClientRect().bottom : Infinity;
  const hb = Math.min(host.getBoundingClientRect().bottom, gb), rings = Array.from(card.querySelectorAll('.progress-ring'));
  const low = (el) => el.getBoundingClientRect().bottom;
  const dials = rings.map((r) => r.querySelector('.progress-dial').getBoundingClientRect()), cen = dials.map((d) => [d.left + d.width / 2, d.top + d.height / 2]);
  let gap = Infinity; for (let i = 0; i < dials.length; i++) for (let j = i + 1; j < dials.length; j++) gap = Math.min(gap, Math.hypot(cen[i][0] - cen[j][0], cen[i][1] - cen[j][1]) - (dials[i].width + dials[j].width) / 2);
  const hit = (a, b) => a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom, cross = [];
  rings.forEach((r, i) => { for (const b of [r.querySelector('.progress-label'), r.querySelector('.progress-num.pct')]) dials.forEach((d, j) => { if (i !== j && hit(b.getBoundingClientRect(), d)) cross.push(i + '>' + j); }); });
  const worst = Math.max(...rings.flatMap((r) => [low(r), low(r.querySelector('.progress-label')), ...Array.from(r.querySelectorAll('.progress-num')).map(low)]));
  return {rings: rings.length, hostBottom: hb, worstBottom: worst, over: worst - hb, scrollOver: card.scrollHeight - card.clientHeight, view: innerHeight, host: host.getBoundingClientRect().height, visible: hb - host.getBoundingClientRect().top, dial: rings[0].querySelector('.progress-dial').getBoundingClientRect().width,
    cols: getComputedStyle(card.querySelector('.progress-grid')).gridTemplateColumns.split(' ').length, zig: card.querySelector('.progress-grid').classList.contains('zigzag'),
    drop: dials.length > 1 ? dials[1].top - dials[0].top : 0, edgeGap: gap, crossings: cross.length, numMin: Math.min(...rings.flatMap((r) => Array.from(r.querySelectorAll('.progress-num')).map((e) => parseFloat(getComputedStyle(e).fontSize)))), labMin: Math.min(...rings.map((r) => parseFloat(getComputedStyle(r.querySelector('.progress-label')).fontSize)))};
})()`;
const checks = [];
// A card with no stored size takes the rows left in the Control grid, so at a short window it must still end inside the grid's visible
// area (cs null: the shipped default, grid-bounded). A stored size is the owner's own: then the set must end inside that card, and the grid
// scrolls to it like any tall card (grid-bounded false). The default cases are the live clip (owner room:833862, frame 3840x1009 with
// the card cut near 290 px); the stored cases follow the card down and up.
const CASES = [[3840, 1009, null, null], [3840, 900, null, null], [1920, 1080, null, null], [1920, 860, null, null],
  [3840, 1009, 12, 24], [1920, 1080, 8, 24], [1920, 1080, 12, 16], [1920, 1080, 8, 14], [3840, 1009, 12, 18], [3840, 1009, 12, 40], [1920, 1080, 12, 40]];
for (const [w, h, cs, rs] of CASES) {
  await send("Emulation.setDeviceMetricsOverride", {width: w, height: h, deviceScaleFactor: 1, mobile: false});
  for (const n of (cs === null && h >= 1009 ? [3, 5, 6, 8, 10] : [3, 10])) {
    await send("Page.navigate", {url: `${base}&progress=${n}`}); await sleep(3000);
    if (cs !== null) await js(`(() => { const s = document.querySelector('.signal-summary').style; s.removeProperty('--fit'); s.setProperty('--cs', '${cs}'); s.setProperty('--rs', '${rs}'); })()`);
    await sleep(400);
    const m = await js(measure(cs === null));
    const tag = cs === null ? "default" : `spans ${cs}x${rs}`;
    console.log(`${w}x${h} ${tag} n=${n}: ${JSON.stringify(m)}`);
    checks.push({name: `${w}x${h}, ${tag}, ${n} rings: set ends inside the card`, ok: !!m && m.rings === n && m.over <= 1 && m.scrollOver <= 1, got: m});
    // One row through ten rings (owner room:838985): one column per ring, and at the pictured 3840x1009 card the ten dials stay readable
    // (revw 839121 floor: dial about 90 px, numbers and percent 11 px, label 10 px).
    // Layout pins (owner room:842151, cxconsole 842238): up to 7 rings one row, one column per ring; from 8 a zigzag whose lower rings drop
    // exactly half a dial, no two dials closer than the near-touch gap, and (at the wide card) no label or percent over another ring.
    if (cs === null && n < 8) checks.push({name: `${w}x${h}, default, ${n} rings: one row, one column per ring`, ok: !!m && m.cols === n && !m.zig, got: m});
    if (cs === null && n >= 8) checks.push({name: `${w}x${h}, default, ${n} rings: zigzag, drop is half a dial, rings clear`, ok: !!m && m.zig && Math.abs(m.drop - m.dial / 2) <= 1 && m.edgeGap >= 5 && (w < 3840 || m.crossings === 0), got: m});
    if (cs === null && w === 3840 && h === 1009 && n === 10) checks.push({name: "3840x1009, default, 10 rings: dial >= 90 px, numbers >= 11 px, label >= 10 px", ok: !!m && m.dial >= 90 && m.numMin >= 11 && m.labMin >= 10, got: m});
  }
}
// The grip on a fitted (default) card follows the pointer and stores what was shown (qc_a Fable F1, room:835910). 3840x900 fits the
// card to 280 px; a 32 px drag down must show 32 px taller while held and after release, not pin at the fit or jump to the 24-row default.
{
  await send("Emulation.setDeviceMetricsOverride", {width: 3840, height: 900, deviceScaleFactor: 1, mobile: false});
  await send("Page.navigate", {url: `${base}&progress=3`}); await sleep(3000);
  const card = () => js(`document.querySelector('.signal-summary').getBoundingClientRect().height`);
  const grip = await js(`(() => { const r = document.querySelector('.signal-summary .card-grip').getBoundingClientRect(); return {x: r.left + r.width / 2, y: r.top + r.height / 2}; })()`);
  const h0 = await card(), mouse = (type, y) => send("Input.dispatchMouseEvent", {type, x: grip.x, y, button: "left", buttons: type === "mouseReleased" ? 0 : 1, clickCount: 1, pointerType: "mouse"});
  await mouse("mousePressed", grip.y); await mouse("mouseMoved", grip.y + 16); await mouse("mouseMoved", grip.y + 32);
  const held = await card(); await mouse("mouseReleased", grip.y + 32); await sleep(500);
  const after = await card();
  console.log(`grip drag +32 on a fitted card: start ${h0}, held ${held}, released ${after}`);
  checks.push({name: "a grip drag on a fitted card follows the pointer while held", ok: Math.abs(held - (h0 + 32)) <= 1, got: {h0, held}});
  checks.push({name: "a grip drag on a fitted card keeps the size it showed on release", ok: Math.abs(after - (h0 + 32)) <= 1, got: {h0, after}});
}
// A cancelled drag puts the card back as it was: an unstored card still refits when the window grows (revw 836765).
{
  await send("Emulation.setDeviceMetricsOverride", {width: 3840, height: 900, deviceScaleFactor: 1, mobile: false});
  await send("Page.navigate", {url: `${base}&progress=3`}); await sleep(3000);
  await js(`localStorage.clear()`);                                         // the drag above stored a size; this card must start unstored
  await send("Page.navigate", {url: `${base}&progress=3`}); await sleep(3000);
  const card = () => js(`document.querySelector('.signal-summary').getBoundingClientRect().height`);
  const grip = await js(`(() => { const r = document.querySelector('.signal-summary .card-grip').getBoundingClientRect(); return {x: r.left + r.width / 2, y: r.top + r.height / 2}; })()`);
  const h0 = await card(), mouse = (type, y) => send("Input.dispatchMouseEvent", {type, x: grip.x, y, button: "left", buttons: type === "mouseReleased" ? 0 : 1, clickCount: 1, pointerType: "mouse"});
  await mouse("mousePressed", grip.y); await mouse("mouseMoved", grip.y + 32);
  await js(`document.querySelector('.signal-summary .card-grip').dispatchEvent(new PointerEvent('pointercancel', {bubbles: true, pointerId: 1}))`);
  await mouse("mouseReleased", grip.y + 32); await sleep(300);
  const back = await card();
  await send("Emulation.setDeviceMetricsOverride", {width: 3840, height: 1009, deviceScaleFactor: 1, mobile: false}); await sleep(600);
  const grown = await card();
  console.log(`cancelled grip drag: start ${h0}, after cancel ${back}, after the window grows ${grown}`);
  checks.push({name: "a cancelled grip drag puts the card back", ok: Math.abs(back - h0) <= 1, got: {h0, back}});
  checks.push({name: "after a cancelled drag the unstored card still refits to a taller window", ok: grown >= 376 - 1, got: {grown}});
}
await send("Target.closeTarget", {targetId: target.id}).catch(() => {});
ws.close();
for (const c of checks) console.log(`${c.ok ? "PASS" : "FAIL"} ${c.name}${c.ok ? "" : ` (got ${JSON.stringify(c.got)})`}`);
process.exit(checks.every((c) => c.ok) ? 0 : 1);
