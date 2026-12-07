// P14, a toast opens its subject: window.roomOpen(kind, id), which the frame calls after a toast click, on fixture bytes.
// A passed phase opens its modal on the dashboard; a Desk ask on this arc opens the Desk with its card in view and
// pulsing; one on another arc switches to that arc first; one that is gone, or no ask at all, says so and lands on no
// other ask; the summary (no id) opens the Desk list. The real click and evaluate_js are the owner's walk.
// Run: node web/tests/test_toast_open.mjs [fixtures-url] [cdp-port].
import {record} from "../tools/testboard.mjs";
import {CDP_PORT} from "./cdp_port.mjs";

const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) { console.error("ABORT: fixtures URL required"); process.exit(2); }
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
const view = () => ev(`document.querySelector('.view.active').dataset.view`);
const open = (kind, ident) => ev(`window.roomOpen(${JSON.stringify(kind)}, ${JSON.stringify(ident)})`);
// The Desk as the test sees it: the card for an ask id, whether it pulses, whether it is on screen, the result line.
const card = (ask) => ev(`(() => { const c = document.querySelector('#view-desk [data-ask="${ask}"]'); if (!c) return null;
  const r = c.getBoundingClientRect(); return {pulsing: c.classList.contains('new'), onScreen: r.top >= 0 && r.bottom <= innerHeight + 1}; })()`);
const result = () => ev(`document.querySelector('#view-desk .result').textContent`);
const pulsing = () => ev(`[...new Set([...document.querySelectorAll('#view-desk .ask.new')].map((c) => c.dataset.ask))]`);   // a card per item
await send("Runtime.enable");
await send("Emulation.setDeviceMetricsOverride", {width: 1920, height: 700, deviceScaleFactor: 1, mobile: false});
await send("Page.navigate", {url: base});
for (let i = 0; i < 40; i++) { if (await ev(`import('/web/room.js').then(({room}) => Boolean(room.state && room.arc))`)) break; await sleep(250); }
try {
  check("the page defines window.roomOpen for the frame", await ev(`typeof window.roomOpen`) === "function", null);

  // A passed phase: the dashboard, and that phase's modal.
  await ev(`document.querySelector('.nav-item[data-go="tests"]').click()`);
  await open("phase", 2);
  await sleep(400);
  const ph = await ev(`(() => { const m = document.querySelector('.progress-modal'); return {open: Boolean(m && !m.hidden),
    kicker: m?.querySelector('[data-progress-kicker]').textContent, title: m?.querySelector('#progressModalTitle').textContent}; })()`);
  check("a phase toast lands on the dashboard with that phase's modal open", (await view()) === "dashboard" && ph.open && ph.kicker === "Phase 2"
    && /^One chair in the room/.test(ph.title), ph);
  await ev(`document.querySelector('.progress-modal-close').click()`);

  // An ask on this arc: the Desk, its card on screen and pulsing, no other card pulsing.
  await ev(`document.querySelector('.nav-item[data-go="tests"]').click()`);
  await open("desk", "room:9002");
  await sleep(300);
  const here = await card("room:9002");
  check("an ask on this arc opens the Desk with its card on screen and pulsing", (await view()) === "desk" && here?.pulsing && here.onScreen, here);
  check("and no other ask pulses", JSON.stringify(await pulsing()) === '["room:9002"]', await pulsing());

  // An ask on another arc: the arc switches to it, then its card shows.
  const other = await ev(`import('/web/room.js').then(({room}) => { const arc = room.state.arcs.map((a) => a.arc).find((a) => a !== room.arc);
    const extra = {id: "room:9100", ask: "room:9100", source: "room", arc, file: "from_rev_cx_to_jake_1.md", from: "rev_cx", written_at: new Date().toISOString(), age_s: 5,
      items: [{tag: "D1", text: "An ask on the other arc", state: "open", answer: null}]};
    window.__firstArc = room.arc; room.emit("desk", [...room.state.desk, extra]); return arc; })`);
  await open("desk", "room:9100");
  await sleep(300);
  const there = await card("room:9100");
  const nowArc = await ev(`import('/web/room.js').then(({room}) => room.arc)`);
  check("an ask on another arc switches to that arc and shows its card", nowArc === other && there?.pulsing && there.onScreen, {nowArc, other, there});
  await ev(`import('/web/room.js').then(({room}) => room.setArc(window.__firstArc))`);
  await sleep(200);

  // An ask that is gone: the Desk says so, and lands on no other ask.
  const before = await pulsing();                                     // the earlier click's pulse may still be running
  await open("desk", "room:no-such-ask");
  await sleep(300);
  const after = await pulsing();
  check("a gone ask says so and pulses no other ask", (await view()) === "desk" && (await result()) === "That ask is no longer open"
    && after.every((a) => before.includes(a)), {result: await result(), before, after});

  // The summary: the Desk list, nothing chosen.
  await ev(`document.querySelector('.nav-item[data-go="tests"]').click()`);
  await open("desk", null);
  await sleep(200);
  check("the summary (no id) opens the Desk list and names nothing", (await view()) === "desk", await view());
  check("no page exceptions", !errors.length, errors);
} finally {
  await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`); ws.close();
}
console.log(`${checks - fails}/${checks} passed`);
record("toast_open", checks - fails, checks);
process.exitCode = fails ? 1 : 0;
