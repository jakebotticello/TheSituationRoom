// P36-32: the Progress tab. Ten rings with long labels fit the card; each ring's label sits under it; Current is above Goal with a
// line between; the blue arc, the white tick and the percentage all read the room's one `pct`; the percentage has the same font size
// and color as Current and Goal; the done arc is the room's accent ink and the undone arc is the Project Card's purple; nothing in the page is markup; a stale answer is dropped;
// the tab makes one GET and no write. Run against a STATIC server of the tree, never the live daemon:
//   python <worktree>/web/tests/serve.py 8799 --bind 127.0.0.1 --directory <worktree>
//   node web/tests/test_progress.mjs http://127.0.0.1:8799/web/index.html?fixtures=1 <cdp port>
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: the progress test requires fixtures=1");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(target.webSocketDebuggerUrl);
let id = 0; const pending = new Map();
ws.addEventListener("message", (m) => { const it = JSON.parse(m.data); if (it.id && pending.has(it.id)) { const p = pending.get(it.id); pending.delete(it.id); it.error ? p.reject(new Error(it.error.message)) : p.resolve(it.result); } });
await new Promise((r) => ws.addEventListener("open", r));
const send = (method, params = {}) => new Promise((resolve, reject) => { const n = ++id; pending.set(n, {resolve, reject}); ws.send(JSON.stringify({id: n, method, params})); });
const js = async (expression) => {          // a page-side throw fails the test by its own words, never as a silent undefined
  const out = await send("Runtime.evaluate", {expression, awaitPromise: true, returnByValue: true});
  if (out.exceptionDetails) throw new Error(out.exceptionDetails.exception?.description || out.exceptionDetails.text);
  return out.result.value;
};
await send("Runtime.enable");
await send("Network.enable"); await send("Network.setCacheDisabled", {cacheDisabled: true});
await send("Page.navigate", {url: base}); await sleep(2500);

const checks = [];
const check = (name, ok, got) => checks.push({name, ok: !!ok, got});
const pctOf = (current, goal) => Math.min(100, Math.max(0, Math.floor((current / goal) * 100 + 0.5)));
const RINGS = [["Phase 1", 40, 40], ["Phase 2", 18, 24], ["Phase 3", 7, 30], ["Number of Boogers", 1234, 5000], ["Landed this week", 12, 10],
  ["Observed on the installed tip of the room", 0, 8], ["Phase 7", 33, 99], ["Gated", 5, 6], ["Deferred with trigger", 2, 3], ["<b>x</b> &amp; <script>window.__ran = 1</script>", 1, 100]]
  .map(([label, current, goal]) => ({label, current, goal, pct: pctOf(current, goal), over: current > goal}));
const card = {arc: "A", title: "P36 build <i>progress</i>", by: "oc", event: "e1", seq: 1, rings: RINGS};

await js(`(async () => {
  const {api} = await import('/web/room.js'); const progress = await import('/web/panels/progress.js');
  window.__requests = []; window.__posts = [];
  api.get = async (p) => { window.__requests.push(p); return {arc: 'A', progress: window.__card}; };
  api.post = async (p) => { window.__posts.push(p); return {}; };
  window.__card = ${JSON.stringify(card)};
  document.body.replaceChildren(); const b = document.createElement('div'); b.id = 'probe-progress';
  b.style.cssText = 'position:fixed;left:0;top:0;width:1270px;height:380px;background:#0d1d31;display:flex;flex-direction:column';
  document.body.appendChild(b);
  window.__progress = progress; progress.init(() => { b.innerHTML = progress.body(); }, () => true);
  await progress.refresh(); return 1; })()`);
await sleep(300);

// The share of the card the rings take: each ring's drawn square (outer diameter, stroke included, at the svg's own scale) over the card.
await js(`window.__ringShare = () => {
  const host = document.querySelector('#probe-progress'), hb = host.getBoundingClientRect();
  const squares = [...host.querySelectorAll('.progress-ring')].map((r) => {
    const c = r.querySelector('.progress-undone'), scale = r.querySelector('svg').getScreenCTM().a, d = (2 * Number(c.getAttribute('r')) + parseFloat(getComputedStyle(c).strokeWidth)) * scale;
    return d * d;
  });
  return squares.reduce((s, a) => s + a, 0) / (hb.width * hb.height);
}; 1`);
const geo = await js(`(() => {
  const host = document.querySelector('#probe-progress'), hb = host.getBoundingClientRect();
  const rings = [...host.querySelectorAll('.progress-ring')].map((r) => {
    // labOver allows 4px: a clamped last line's ellipsis measured 2px over once (A9); labSide keeps the box itself inside its cell.
    const svg = r.querySelector('.progress-dial').getBoundingClientRect(), lab = r.querySelector('.progress-label'), lb = lab.getBoundingClientRect(), cell = r.getBoundingClientRect();
    const nums = [...r.querySelectorAll('.progress-num')], cs = (e) => getComputedStyle(e);
    const done = r.querySelector('.progress-done'), und = r.querySelector('.progress-undone');
    const tick = r.querySelector('.progress-tick'), at = (n) => Number(tick.getAttribute(n));
    return {label: lab.textContent, svgBottom: svg.bottom, svgW: svg.width, svgH: svg.height, labTop: lb.top, labBottom: lb.bottom, labOver: lab.scrollWidth > lab.clientWidth + 4, labSide: lb.left >= cell.left - 1 && lb.right <= cell.right + 1, labW: [lab.scrollWidth, lab.clientWidth], cellBottom: cell.bottom, hostBottom: hb.bottom,
      inside: cell.left >= hb.left - 1 && cell.right <= hb.right + 1 && cell.top >= hb.top - 1 && cell.bottom <= hb.bottom + 1,
      texts: nums.map((n) => n.textContent), sizes: nums.map((n) => cs(n).fontSize), fills: nums.map((n) => cs(n).color), pctBox: nums[2].getBoundingClientRect().toJSON(), dialBox: svg.toJSON(),
      dash: done.getAttribute('stroke-dasharray'), doneStroke: cs(done).stroke, undoneStroke: cs(und).stroke, tickStroke: cs(tick).stroke,
      tickAngle: (Math.atan2(at('x2') - 50, -(at('y2') - 50)) * 180 / Math.PI + 360) % 360,
      ys: nums.slice(0, 2).map((n) => n.getBoundingClientRect().top), bar: !!r.querySelector('.progress-bar')};
  });
  return {rings, ringShare: window.__ringShare(), hostArea: hb.width * hb.height, title: host.querySelector('.progress-title').innerHTML, titleText: host.querySelector('.progress-title').textContent,
    cols: getComputedStyle(host.querySelector('.progress-grid')).gridTemplateColumns.split(' ').length, ran: window.__ran, accentInk: getComputedStyle(document.documentElement).getPropertyValue('--room-accent-ink').trim(), bTags: host.querySelectorAll('b, i, script').length};
})()`);

check("ten rings are drawn, one per ring in the card", geo.rings.length === 10, geo.rings.length);
check("ten rings fit inside the card, one row of ten columns", geo.rings.every((r) => r.inside) && geo.cols === 10, geo.rings.map((r) => r.inside));
check("every label sits under its ring, not over it", geo.rings.every((r) => r.labTop >= r.svgBottom - 1), geo.rings.map((r) => [r.labTop, r.svgBottom]));
// A percentage that spills into the gap must stay inside the card and clear of every other ring's dial and every other percentage.
const hit = (a, b) => a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;
check("every percentage stays inside the card and clear of the other rings and percentages",
  geo.rings.every((r, i) => r.pctBox.left >= 0 && r.pctBox.right <= 1270 && r.pctBox.top >= 0 && r.pctBox.bottom <= 380 &&
    geo.rings.every((o, j) => i === j || (!hit(r.pctBox, o.dialBox) && !hit(r.pctBox, o.pctBox)))), geo.rings.map((r) => [r.pctBox.left, r.pctBox.right]));
// The rings' share of the card, measured (orch 820571 asked for more than half; the percentage text's margin caps it, see the shots report).
// FLOOR is a regression floor under the measured share, not the goal: a change that shrinks the rings fails here.
const FLOOR = 0.2;
check(`ten rings take at least ${FLOOR * 100}% of the card (measured ${(geo.ringShare * 100).toFixed(1)}%)`, geo.ringShare >= FLOOR, [geo.ringShare, geo.rings[0].dialBox, geo.rings[0].svgBottom]);
// The pictured card (owner room:838985, about 1270x380): one row of ten, and revw's readability floor (839121) holds there.
check("at the pictured card the ten dials are at least 90 px, numbers at least 11 px", geo.rings.every((r) => r.svgW >= 90 && r.sizes.every((s) => parseFloat(s) >= 11)), geo.rings.map((r) => [r.svgW, r.sizes[0]]));
check("Current is above Goal with a line between, in each ring", geo.rings.every((r, n) => r.texts[0] === String(RINGS[n].current) && r.texts[1] === String(RINGS[n].goal) && r.ys[0] < r.ys[1] && r.bar), geo.rings.map((r) => r.texts));
check("the percentage reads the room's pct, and an over-goal ring says 100", geo.rings.every((r, n) => r.texts[2] === RINGS[n].pct + "%") && geo.rings[4].texts[2] === "100%", geo.rings.map((r) => r.texts[2]));
check("the percentage has the same font size and color as Current and Goal", geo.rings.every((r) => new Set(r.sizes).size === 1 && new Set(r.fills).size === 1), geo.rings.map((r) => [r.sizes, r.fills]));
check("the blue arc length is the pct", geo.rings.every((r, n) => r.dash === `${RINGS[n].pct} 100`), geo.rings.map((r) => r.dash));
check("the white tick sits at the pct's angle", geo.rings.every((r, n) => Math.abs(r.tickAngle - RINGS[n].pct * 3.6) % 360 < 0.5 || Math.abs(r.tickAngle - RINGS[n].pct * 3.6) % 360 > 359.5), geo.rings.map((r) => r.tickAngle));
// The done arc paints the room's accent ink (room.css maps --lt-line-accent to the palette's --room-accent-ink, P53-5), blue #6aa9ff only
// where no palette is applied; purple and the white tick are fixed.
const doneWant = /^#[0-9a-f]{6}$/i.test(geo.accentInk) ? `rgb(${[1, 3, 5].map((i) => parseInt(geo.accentInk.slice(i, i + 2), 16)).join(", ")})` : "rgb(106, 169, 255)";
check("the done arc is the room's accent ink, purple is undone, the tick is white",
  geo.rings.every((r) => r.doneStroke === doneWant && r.undoneStroke === "rgb(141, 153, 255)" && r.tickStroke === "rgb(255, 255, 255)"), [doneWant, geo.rings[0].doneStroke, geo.rings[0].undoneStroke, geo.rings[0].tickStroke]);
check("a long label stays inside its cell (clamped, full text in the tooltip)", geo.rings.every((r) => !r.labOver && r.labSide && r.labBottom <= r.cellBottom + 1), geo.rings.map((r) => [r.labW, r.labBottom, r.cellBottom, r.hostBottom]));
check("nothing in the card became markup", geo.bTags === 0 && geo.ran === undefined && geo.titleText === card.title, geo.title);

// The tab is read-only and cheap: a refresh is one GET of /api/progress?arc= and never a write; a stale answer is dropped.
await js(`window.__requests.length = 0; window.__progress.refresh(); 1`); await sleep(300);
check("a refresh is one GET and no write", JSON.stringify(await js(`window.__requests`)) === JSON.stringify([`/api/progress?arc=${await js(`import('/web/room.js').then((m) => encodeURIComponent(m.room.arc || ''))`)}`]) && (await js(`window.__posts.length`)) === 0, await js(`window.__requests`));
await js(`(async () => {
  const {api} = await import('/web/room.js'); let release;
  api.get = () => new Promise((res) => { release = () => res({arc: 'A', progress: {...window.__card, title: 'STALE'}}); });
  const slow = window.__progress.refresh();
  api.get = async () => ({arc: 'A', progress: {...window.__card, title: 'FRESH'}});
  await window.__progress.refresh(); release(); await slow; return 1; })()`);
await sleep(300);
check("an answer overtaken by a newer one is dropped", (await js(`document.querySelector('.progress-title')?.textContent`)) === "FRESH", await js(`document.querySelector('.progress-title')?.textContent`));

// One ring, and no card at all.
await js(`(async () => {
  const {api} = await import('/web/room.js'); const one = {...window.__card, title: 'One', rings: [window.__card.rings[0]]};
  api.get = async () => ({arc: 'A', progress: one}); await window.__progress.refresh(); return 1; })()`);
await sleep(200);
check("one ring is drawn, one column", (await js(`document.querySelectorAll('.progress-ring').length`)) === 1 && (await js(`getComputedStyle(document.querySelector('.progress-grid')).gridTemplateColumns.split(' ').length`)) === 1, null);
await js(`(async () => {
  const {api} = await import('/web/room.js'); const tiny = {...window.__card, title: 'Tiny', rings: [{label: 'tiny', current: 0.009, goal: 0.01, pct: 90, over: false}]};
  api.get = async () => ({arc: 'A', progress: tiny}); await window.__progress.refresh(); return 1; })()`);
await sleep(200);
check("a stored 0.009 of 0.01 is shown as 0.009 and 0.01, and its tooltip carries both whole (revw 821548)",
  (await js(`[...document.querySelectorAll('.progress-num')].map((n) => n.textContent).join('|')`)) === "0.009|0.01|90%" &&
  (await js(`document.querySelector('.progress-ring').title`)) === "tiny: 0.009 of 0.01", await js(`document.querySelector('.progress-ring').title`));
await js(`(async () => {
  const {api} = await import('/web/room.js'); const big = {...window.__card, title: 'Big', rings: [{label: 'big', current: 1234567, goal: 2000000, pct: 62, over: false}]};
  api.get = async () => ({arc: 'A', progress: big}); await window.__progress.refresh(); return 1; })()`);
await sleep(200);
check("a whole number past six digits is shown exactly (1234567, not 1234570)",
  (await js(`[...document.querySelectorAll('.progress-num')].map((n) => n.textContent).join('|')`)) === "1234567|2000000|62%", await js(`[...document.querySelectorAll('.progress-num')].map((n) => n.textContent).join('|')`));
check("an arc switch never draws the old arc's card (the card is drawn only for the arc it was read for)",
  await js(`(async () => { const {room} = await import('/web/room.js'); const was = room.arc; room.arc = 'some-other-arc';
    const html = window.__progress.body(); room.arc = was; return /No progress yet/.test(html) && !/>Big</.test(html) && !/progress-ring/.test(html); })()`), null);
await js(`(async () => {
  const {api} = await import('/web/room.js'); const three = {...window.__card, title: 'Three', rings: window.__card.rings.slice(0, 3)};
  api.get = async () => ({arc: 'A', progress: three}); await window.__progress.refresh(); return 1; })()`);
await sleep(200);
const share3 = await js(`window.__ringShare()`);
check(`three rings take at least ${FLOOR * 100}% of the card (measured ${(share3 * 100).toFixed(1)}%)`, share3 >= FLOOR, share3);
await js(`(async () => {
  const {api} = await import('/web/room.js'); api.get = async () => ({arc: 'A', progress: null}); await window.__progress.refresh(); return 1; })()`);
await sleep(200);
check("no card says so", /No progress yet/.test(await js(`document.querySelector('#probe-progress').textContent`)), null);

await send("Target.closeTarget", {targetId: target.id}).catch(() => {});
ws.close();
const failed = checks.filter((c) => !c.ok);
for (const c of checks) console.log(`${c.ok ? "PASS" : "FAIL"} ${c.name}${c.ok ? "" : ` (got ${JSON.stringify(c.got)})`}`);
console.log(failed.length ? `FAILED ${failed.length} of ${checks.length}` : `OK ${checks.length} of ${checks.length}`);
process.exit(failed.length ? 1 : 0);
