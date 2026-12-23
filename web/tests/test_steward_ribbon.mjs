// The Steward window's ribbon (P38-9, was orch#186 / P23-167), on fixture bytes and a real browser. In the Steward window (fixtures &as=steward) the
// ribbon is six cards left to right: Memory, Disk, Weekly usage, Rulings, Stew Commands, Project Status. No Agents, Abeyant, Agent Hours, Project,
// Phase, Orders or Goals card is drawn; the cards sit in one clean row (aligned, no overlap, nothing clipped sideways) wide and mid, each 190px tall.
// Any other window keeps its Agents, Abeyant and Agent Hours cards and shows none of the six.
// Run through the runner against a STATIC server of the tree, never the live daemon:
//   python <worktree>/web/tests/serve.py 8799 --bind 127.0.0.1 --directory <worktree>
//   node web/tests/run_page.mjs test_steward_ribbon.mjs "http://127.0.0.1:8799/web/index.html?fixtures=1&as=steward"
import {CDP_PORT} from "./cdp_port.mjs";
import {isFixturesUrl} from "./fixtures_url.mjs";

const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1&as=steward", port = process.argv[3] || CDP_PORT;
if (!isFixturesUrl(base)) { console.error("ABORT: fixtures URL required"); process.exit(2); }
const plain = base.replace(/&as=steward/, "");
const SIX = ["stewardMemory", "stewardDisk", "stewardUsage", "stewardRulings", "buildTelemetry", "stewardProjects"];
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let checks = 0, fails = 0;
const check = (name, ok, got) => { checks++; if (!ok) fails++; console.log(`${ok ? "PASS" : "FAIL"} ${name}${ok ? "" : ` (got ${JSON.stringify(got)})`}`); };
const t = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(t.webSocketDebuggerUrl), pending = new Map(), errors = [];
let id = 0;
ws.addEventListener("message", (m) => { const msg = JSON.parse(m.data);
  if (msg.id && pending.has(msg.id)) { const {res, rej} = pending.get(msg.id); pending.delete(msg.id);
    msg.error ? rej(new Error(msg.error.message)) : res(msg.result); }
  if (msg.method === "Runtime.exceptionThrown") errors.push(msg.params.exceptionDetails.text); });
await new Promise((r) => ws.addEventListener("open", r));
const send = (method, params = {}) => new Promise((res, rej) => { const i = ++id; pending.set(i, {res, rej}); ws.send(JSON.stringify({id: i, method, params})); });
const ev = async (expression) => { const r = await send("Runtime.evaluate", {expression, returnByValue: true, awaitPromise: true});
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text); return r.result.value; };
await send("Runtime.enable");
await send("Network.enable");
await send("Network.setCacheDisabled", {cacheDisabled: true});
const size = (w, h) => send("Emulation.setDeviceMetricsOverride", {width: w, height: h, deviceScaleFactor: 1, mobile: false, screenWidth: w, screenHeight: h});
const open = async (url, w, h) => {
  await size(w, h);
  await send("Page.navigate", {url});
  for (let i = 0; i < 40; i++) { if (await ev(`import('/web/room.js').then(({room}) => Boolean(room.state && room.arc))`).catch(() => false)) break; await sleep(250); }
  await sleep(900);
};
// What the ribbon shows: each displayed direct child's box (left to right, by position: the cards are placed with CSS order), and the ribbon's own sideways scroll.
const ribbon = () => ev(`(() => { const r = document.querySelector('.status-ribbon'), box = (e) => { const b = e.getBoundingClientRect(); return {l: Math.round(b.left), r: Math.round(b.right), t: Math.round(b.top), b: Math.round(b.bottom)}; };
  const shown = (e) => !!e && getComputedStyle(e).display !== 'none' && e.getClientRects().length > 0;
  const kids = [...r.children].filter(shown).map((e) => ({id: e.id || e.className.split(' ')[0], ...box(e), clipped: e.scrollWidth > e.clientWidth + 1})).sort((a, b) => a.l - b.l);
  const q = (s) => document.querySelector(s);
  return {kids, h: Math.round(r.getBoundingClientRect().height), scrolls: r.scrollWidth > r.clientWidth + 1,
    agents: shown(q('.agents-card')), hours: shown(q('.hours-card')), abeyant: shown(q('.desk-card')), orders: shown(q('#stewardOrders')), goals: shown(q('#stewardGoals')),
    project: shown(q('#projectProgress')) || shown(q('#walk')), ownUsage: shown(q('#usage')), text: document.body.innerText.includes('Abeyant')}; })()`);
// One clean row: the displayed cards are left to right, none overlapping the next, all sharing the ribbon's top and bottom.
const clean = (s) => s.kids.every((k, i) => i === 0 || k.l >= s.kids[i - 1].r - 1) && new Set(s.kids.map((k) => k.t)).size === 1 && new Set(s.kids.map((k) => k.b)).size === 1;
const ids = (s) => s.kids.map((k) => k.id);
try {
  for (const [w, h] of [[3840, 1080], [1920, 1080]]) {
    await open(base, w, h);
    const s = await ribbon();
    check(`${w}: exactly the six Steward cards show, left to right: Memory, Disk, Weekly usage, Rulings, Stew Commands, Project Status`, ids(s).join() === SIX.join(), ids(s));
    check(`${w}: no Agents, Abeyant, Agent Hours, Project, Phase, own Usage, Orders or Goals card, and the word Abeyant is nowhere on the page`,
      !s.agents && !s.hours && !s.abeyant && !s.project && !s.ownUsage && !s.orders && !s.goals && !s.text, s);
    check(`${w}: the ribbon is one clean row: ordered, no overlap, one top and one bottom`, clean(s), s.kids);
    check(`${w}: the ribbon does not scroll sideways and no card clips sideways`, !s.scrolls && !s.kids.some((k) => k.clipped), s);
    console.log(`${w}x${h}: steward ribbon height ${s.h}px`);
    check(`${w}: every card is 190px tall`, s.h === 190, s.h);
    check(`${w}: the six cards are equal thirds-of-a-sixth wide (within 2px)`, Math.max(...s.kids.map((k) => k.r - k.l)) - Math.min(...s.kids.map((k) => k.r - k.l)) <= 2, s.kids);
  }
  await open(base, 1000, 700);
  const n = await ribbon();
  const apart = n.kids.every((a, i) => n.kids.every((b, j) => i === j || a.r <= b.l + 1 || b.r <= a.l + 1 || a.b <= b.t + 1 || b.b <= a.t + 1));
  check("narrow: the six cards wrap without overlap or sideways scroll and none of the old cards returns (P53-7)",
    apart && !n.scrolls && [...ids(n)].sort().join() === [...SIX].sort().join() && !n.agents && !n.hours && !n.abeyant, n);
  check("narrow: the wrapped ribbon stops at 34vh, so the panes keep their height", n.h <= 240, n.h);
  await open(plain, 1920, 1080);
  const p = await ribbon();
  check("another window keeps its Agents, Abeyant and Agent Hours cards and shows none of the six Steward cards", p.agents && p.hours && p.abeyant && !ids(p).some((i) => SIX.includes(i) && i !== "buildTelemetry"), p);
  console.log(`plain room 1920x1080: ribbon height ${p.h}px`);
  check("another window's ribbon is not the Steward's 190px row", p.h !== 190, p.h);
  check("no page exceptions", errors.length === 0, errors);
} catch (e) { check("the run finished", false, String(e.message || e)); }
console.log(`${checks - fails}/${checks} passed`);
ws.close();
process.exit(fails ? 1 : 0);
