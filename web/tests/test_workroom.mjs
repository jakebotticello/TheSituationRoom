// P53-7 Workroom (design: role feeds): no card clips at the four cockpit widths with the rail open or folded, eleven roles, long names
// and 150% feed text; paired feeds start level on a readable floor; the seat tabs are one keyboard stop; a repaint steals no focus;
// a new role inserts without re-attaching the others; and a reader keeps their place. Fixtures page only:
//   node web/tests/run_page.mjs test_workroom.mjs http://127.0.0.1:8799/web/index.html?fixtures=1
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
  if (msg.method === "Runtime.exceptionThrown") errors.push(msg.params.exceptionDetails.exception?.description || msg.params.exceptionDetails.text); });
await new Promise((r) => ws.addEventListener("open", r));
const send = (method, params = {}) => new Promise((res, rej) => { const i = ++id; pending.set(i, {res, rej}); ws.send(JSON.stringify({id: i, method, params})); });
const ev = async (expression) => {
  const out = await send("Runtime.evaluate", {expression, awaitPromise: true, returnByValue: true});
  if (out.exceptionDetails) throw new Error(out.exceptionDetails.exception?.description || out.exceptionDetails.text);
  return out.result.value;
};
await send("Runtime.enable"); await send("Page.enable");
await send("Network.enable"); await send("Network.setCacheDisabled", {cacheDisabled: true});

// The page helpers: a roster of twelve roles (ENG holds eight seats, one with a long name and task), pushed as state. The center
// keeps the OC, so eleven of them have a card.
const SETUP = `(async () => {
  const {room} = await import('/web/room.js');
  for (let i = 0; i < 100 && !room.state; i++) await new Promise((r) => setTimeout(r, 100));
  const arc = room.arc || 'HARNESS_tsar';
  const row = (name, role, extra = {}) => ({arc, chair: name, instance: name, session_id: 'workroom-' + name, role, seat: 'CC', declared: true,
    origin: 'room', presence: 'room', state: 'busy', activity: 'busy', task: {text: 'task ' + name}, context: {pct: 20, window: 100, source: 'probe'}, ...extra});
  const long = 'distribution-walkthrough-review-chair-with-a-very-long-name';
  const rows = [...Array.from({length: 7}, (_, i) => row('engi' + i, 'ENG')),
    row(long, 'ENG', {task: {text: 'C:/projects/sample/distribution/walkthrough/receipts/independent-provider-room-installation-layout-check.txt'}}),
    ...['REV', 'QCA', 'OC', 'DESK', 'VAL', 'LEAD', 'BUILD', 'OPS', 'CI', 'STEWARD', 'DOCS'].map((role) => row(role.toLowerCase() + '-seat', role))];
  window.__rows = rows; window.__row = row;
  window.__push = async (next) => { room.state.roster = structuredClone(next); room.emit('roster', room.state.roster); await new Promise((r) => setTimeout(r, 120)); };
  document.documentElement.style.setProperty('--feed-scale', '1.5');
  document.querySelector('.nav-item[data-go="workroom"]').click();
  await window.__push(rows);
  return true;
})()`;

const FIT = `(() => {
  const tiles = [...document.querySelectorAll('#workroomTiles > section.tile')];
  const over = (e) => e ? e.scrollWidth - e.clientWidth : 0;
  const clipped = tiles.flatMap((t) => [t, t.querySelector('.tile-head'), ...t.querySelectorAll('.tile-head *:not(input), .tx')]
    .filter((e) => e && e.clientWidth && over(e) > 1).map((e) => t.dataset.role + ' ' + (e.className || e.tagName) + ' ' + over(e)));
  const outside = tiles.flatMap((t) => { const r = t.getBoundingClientRect().right;
    return [...t.querySelectorAll('.tile-head *')].filter((e) => e.getBoundingClientRect().right > r + 1).map((e) => t.dataset.role + ' ' + e.className); });
  const boxes = tiles.map((t) => { const card = t.getBoundingClientRect(), body = t.querySelector('.body').getBoundingClientRect();
    return {top: Math.round(card.top), body: Math.round(body.top), h: Math.round(body.height)}; });
  const cols = new Set(tiles.map((t) => Math.round(t.getBoundingClientRect().left))).size;
  const level = boxes.every((b) => boxes.every((o) => o.top !== b.top || o.body === b.body));
  const rem = parseFloat(getComputedStyle(document.documentElement).fontSize);
  const cw = Math.round(document.getElementById('workroomTiles').getBoundingClientRect().width);
  return {tiles: tiles.length, cols, clipped, outside, level, minBody: Math.min(...boxes.map((b) => b.h)), floor: Math.round(14 * rem),
    pageX: document.documentElement.scrollWidth - innerWidth, cw, rem};
})()`;

const checks = [];
const check = (name, ok, got) => checks.push({name, ok: !!ok, got});
for (const [width, height] of [[1366, 768], [1920, 1080], [2560, 1440], [3840, 1009]]) {
  await send("Emulation.setDeviceMetricsOverride", {width, height, deviceScaleFactor: 1, mobile: false});
  await send("Page.navigate", {url: base}); await sleep(3000);
  await ev(SETUP);
  for (const rail of ["as loaded", "toggled"]) {
    if (rail === "toggled") { await ev(`(document.getElementById('navCollapse').click(), true)`); await sleep(300); }
    const f = await ev(FIT);
    // Two columns until the page is 2000 px wide; past that it adds columns of at least 36rem, so no feed runs a 200-character line.
    const want = f.cw >= 2000 ? Math.min(11, Math.floor((f.cw + 16) / (36 * f.rem + 16))) : 2;
    check(`${width} rail ${rail}: eleven cards in ${want} columns, nothing clipped or past its card`, f.tiles === 11 && f.cols === want && !f.clipped.length && !f.outside.length && f.pageX <= 0, f);
    check(`${width} rail ${rail}: every feed keeps its floor and paired feeds start level`, f.minBody >= f.floor && f.level, f);
  }
  await ev(`(document.getElementById('navCollapse').click(), true)`);      // leave the rail as it was found
}

await send("Emulation.setDeviceMetricsOverride", {width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false});
await send("Page.navigate", {url: base}); await sleep(3000);
await ev(SETUP);

const keys = await ev(`(async () => {
  const strip = document.querySelector('.tile[data-role="ENG"] .seat-tabs');
  const at = () => [...strip.children].findIndex((b) => b.getAttribute('aria-selected') === 'true');
  const press = (key) => document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {key, bubbles: true, cancelable: true}));
  strip.children[0].click(); strip.children[0].focus();
  const out = {stops: [...strip.children].filter((b) => b.tabIndex === 0).length, n: strip.children.length, moves: []};
  for (const key of ['ArrowRight', 'ArrowLeft', 'ArrowLeft', 'Home', 'End']) { press(key); await new Promise((r) => setTimeout(r, 80)); out.moves.push([at(), [...strip.children].indexOf(document.activeElement)]); }
  return out;
})()`);
check("seat tabs: one tab stop; arrows, Home and End select and focus, wrapping", keys.stops === 1 && keys.n === 8
  && JSON.stringify(keys.moves) === JSON.stringify([[1, 1], [0, 0], [7, 7], [0, 0], [7, 7]]), keys);

const focus = await ev(`(async () => {
  const strip = document.querySelector('.tile[data-role="ENG"] .seat-tabs');
  const rows = window.__rows.map((r, i) => i === 0 ? {...r, task: {text: 'changed once'}} : r);
  await window.__push(rows);
  const kept = strip.contains(document.activeElement) && document.activeElement.getAttribute('aria-selected') === 'true';
  const gone = document.activeElement.dataset.seatKey;
  const without = rows.filter((r) => !gone.endsWith('\\u0001' + r.chair));
  await window.__push(without);
  const moved = strip.contains(document.activeElement) && document.activeElement.dataset.seatKey !== gone;
  const elsewhere = document.querySelector('.nav-item[data-go="workroom"]'); elsewhere.focus();
  await window.__push(without.map((r, i) => i === 1 ? {...r, task: {text: 'changed twice'}} : r));
  return {kept, moved, notStolen: document.activeElement === elsewhere};
})()`);
check("a repaint keeps tab focus only where it was, and a vanished seat falls to another of its role", focus.kept && focus.moved && focus.notStolen, focus);

const cards = await ev(`(async () => {
  const host = document.getElementById('workroomTiles');
  await window.__push(window.__rows.filter((r) => r.role !== 'QCA'));
  const seen = [], watch = new MutationObserver((list) => seen.push(...list));
  watch.observe(host, {childList: true});
  await window.__push(window.__rows);
  seen.push(...watch.takeRecords()); watch.disconnect();
  const added = seen.flatMap((m) => [...m.addedNodes].map((n) => n.dataset?.role)), removed = seen.flatMap((m) => [...m.removedNodes].map((n) => n.dataset?.role || n.className));
  const roles = [...host.querySelectorAll(':scope > section.tile')].map((t) => t.dataset.role);
  document.querySelector('.tile[data-role="QCA"] .seat-tab').focus();
  await window.__push(window.__rows.filter((r) => r.role !== 'QCA'));
  const to = document.activeElement;
  return {added, removed, roles, fallback: !!to.closest('.view-intro')};
})()`);
check("a role that appears is inserted at its place and no other card is re-attached", JSON.stringify(cards.added) === '["QCA"]' && !cards.removed.length && cards.roles.indexOf("QCA") === 2, cards);
check("a role that leaves with focus hands it to the page's toolbar", cards.fallback, cards);

const place = await ev(`(async () => {
  const tx = document.querySelector('.tile[data-role="ENG"] .tx');
  for (let i = 0; i < 60; i++) { const d = document.createElement('div'); d.className = 'ln'; d.textContent = 'filler line ' + i; tx.appendChild(d); }
  await new Promise((r) => setTimeout(r, 200));
  tx.scrollTop = 120; tx.dispatchEvent(new Event('scroll'));
  await new Promise((r) => setTimeout(r, 200));
  const before = tx.scrollTop;
  await window.__push(window.__rows.concat(window.__row('newcomer', 'NEW')));
  document.querySelector('.nav-item[data-go="dashboard"]').click(); await new Promise((r) => setTimeout(r, 300));
  document.querySelector('.nav-item[data-go="workroom"]').click(); await new Promise((r) => setTimeout(r, 400));
  return {before, after: tx.scrollTop, connected: tx.isConnected};
})()`);
check("a reader scrolled up keeps their place across a new role and a trip away and back", place.before > 0 && place.connected && Math.abs(place.after - place.before) <= 2, place);

check("no page exceptions", !errors.length, errors);
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`); ws.close();
for (const c of checks) console.log(`${c.ok ? "PASS" : "FAIL"} ${c.name}${c.ok ? "" : ` (got ${JSON.stringify(c.got)})`}`);
console.log(`${checks.filter((c) => c.ok).length}/${checks.length} passed`);
process.exitCode = checks.every((c) => c.ok) ? 0 : 1;   // process.exit() here trips a libuv assert on Windows and loses the code
