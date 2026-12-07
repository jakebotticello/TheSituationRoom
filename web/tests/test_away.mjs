// P13-5, the since-away list, on fixture bytes: a first look only starts the marker, the badge reads without moving it,
// opening the view renders the four kinds with exact counts and a remainder, moves the marker to the answer's watermark,
// and a line opens its panel. Run: node web/tests/test_away.mjs [fixtures-url] [cdp-port].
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
const mark = `import('/web/room.js').then(({room, store}) => store.get('away.' + room.arc, null))`;
await send("Runtime.enable");
await send("Emulation.setDeviceMetricsOverride", {width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false});
await send("Page.navigate", {url: base});
for (let i = 0; i < 40; i++) { if (await ev(`import('/web/room.js').then(({room}) => Boolean(room.state && room.arc))`)) break; await sleep(250); }
try {
  // A clean device: no marker for any arc, and the dashboard showing.
  await ev(`(() => { for (const k of Object.keys(localStorage)) if (k.startsWith('tsar.away.')) localStorage.removeItem(k);
    document.querySelector('.nav-item[data-go="dashboard"]').click(); })()`);
  await ev(`import('/web/room.js').then(({room}) => room.emit('state', room.state))`);
  await sleep(500);
  const first = await ev(mark);
  check("a first look starts the marker at the watermark", first?.rowid === 900 && !!first?.at, first);
  check("a first look shows no badge", await ev(`document.getElementById('navAwayCount').textContent`) === "", null);

  // The badge reads since the marker and does not move it.
  await ev(`import('/web/room.js').then(({room, store}) => { store.set('away.' + room.arc, {rowid: 5, at: '2026-09-30T00:00:00Z'}); room.emit('state', room.state); })`);
  await sleep(500);
  const badge = await ev(`document.getElementById('navAwayCount').textContent`);
  check("the badge counts all four kinds", badge === "26", badge);
  check("the badge leaves the marker where it was", (await ev(mark))?.rowid === 5, await ev(mark));

  // Opening the view renders, then moves the marker.
  await ev(`document.querySelector('.nav-item[data-go="away"]').click()`);
  await sleep(600);
  const shown = await ev(`(() => { const v = document.querySelector('.view[data-view="away"]');
    return {active: v.classList.contains('active'), kinds: [...v.querySelectorAll('[data-away-kind]')].map((s) => s.dataset.awayKind),
            board: v.querySelectorAll('[data-away-kind="board"] .away-line').length, rest: v.querySelector('[data-away-rest]')?.textContent,
            note: v.querySelector('[data-away-note]').textContent}; })()`);
  check("the view is showing", shown.active, shown);
  check("all four kinds render, in order", JSON.stringify(shown.kinds) === JSON.stringify(["desk", "tests", "board", "failures"]), shown.kinds);
  check("20 board lines and the remainder", shown.board === 20 && shown.rest === "+3 more", shown);
  check("the note says what it covers", /Covers Desk asks, red tests, build board moves and chair failures only/.test(shown.note), shown.note);
  check("the marker moved to the answer's watermark", (await ev(mark))?.rowid === 900, await ev(mark));
  check("the badge cleared", await ev(`document.getElementById('navAwayCount').textContent`) === "", null);

  // A line opens its panel.
  await ev(`document.querySelector('[data-away-kind="desk"] .away-line').click()`);
  await sleep(300);
  check("a Desk line opens the Desk", await ev(`document.body.dataset.view`) === "desk", await ev(`document.body.dataset.view`));
  check("no page exceptions", !errors.length, errors);
} finally {
  await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`); ws.close();
}
console.log(`${checks - fails}/${checks} passed`);
record("away", checks - fails, checks);
process.exitCode = fails ? 1 : 0;
