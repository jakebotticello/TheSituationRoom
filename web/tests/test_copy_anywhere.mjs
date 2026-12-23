// Owner (room:49421): "I want to be able to copy anything from any window and any card." One cockpit-wide rule: while a
// selection is live, room updates are held (a pill says so) and flushed after the copy or when the selection clears.
// The full cockpit on fixtures, a real CDP drag on six surfaces, then the update that repaints each one: the selection
// must survive, Ctrl+C must put exactly it on the clipboard, and the held update must land afterwards.
// Run against a STATIC server of the tree, never the live daemon:
//   python <worktree>/web/tests/serve.py 8801 --bind 127.0.0.1 --directory <worktree>
//   node web/tests/test_copy_anywhere.mjs http://127.0.0.1:8801/web/index.html?fixtures=1 <cdp port>
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8801/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: copy-anywhere test requires fixtures=1");
import {openTab, watchLoads} from "../tools/cdp.mjs";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
// p's value, or `fallback` once ms have passed; p itself may never settle.
const within = (p, ms, fallback) => { let t; return Promise.race([p, new Promise((r) => { t = setTimeout(() => r(fallback), ms); })]).finally(() => clearTimeout(t)); };
const tab = await openTab(port), {send, errors, close} = tab, loads = watchLoads(tab);
const js = async (expression) => (await send("Runtime.evaluate", {expression, awaitPromise: true, returnByValue: true})).result.value;
await send("Network.enable"); await send("Log.enable"); await send("Network.setCacheDisabled", {cacheDisabled: true});
await send("Emulation.setDeviceMetricsOverride", {width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false});
await send("Emulation.setFocusEmulationEnabled", {enabled: true});
await send("Browser.grantPermissions", {origin: new URL(base).origin, permissions: ["clipboardReadWrite", "clipboardSanitizedWrite"]}).catch(() => {});
// The fixture's scripted demo timers (a 30 s Desk emit, a 120 s reset, ...) would race the checks; this test makes its own
// events, so it runs with them off (orch#86).
const target = new URL(base); target.searchParams.set("timers", "0");
await send("Page.navigate", {url: target.href});
// The cockpit must have booted on its fixtures before any drag (orch#103): room.start() ran, the fixture state arrived and
// the dashboard shows its summary card. orch#86's run 6 was a page whose module graph never loaded, and it read as 33 drag
// failures. The 20 s is wall-clock: one probe at a time, and a probe that never settles still ends the wait. No reload.
const READY = `(async () => { try { const {room} = await import('/web/room.js');
  return {started: !!room.started, hasState: !!room.state, view: document.body.dataset.view || null, card: !!document.querySelector('.signal-summary')};
  } catch (e) { return {probe: String(e?.message || e)}; } })()`;
const BOOT_MS = 20000, bootBy = Date.now() + BOOT_MS;
let boot = null, ready = false;
while (!ready && Date.now() < bootBy) {
  boot = (await within(js(READY).catch((e) => ({probe: e.message})), bootBy - Date.now(), null)) ?? boot;
  ready = !!(boot && boot.started && boot.hasState && boot.view === "dashboard" && boot.card);
  if (!ready) await sleep(100);
}
if (!ready) {
  console.log(`FAIL fixture bootstrap: the cockpit did not start in ${BOOT_MS / 1000} s (got ${JSON.stringify({last: boot, loadErrors: loads.slice(0, 10), errors: errors.slice(0, 5)})})`);
  await within(close(), 2000);
  process.exit(1);
}

const mouse = (type, x, y) => send("Input.dispatchMouseEvent", {type, x, y, button: "left", clickCount: 1});
const click = async (x, y) => { await mouse("mousePressed", x, y); await mouse("mouseReleased", x, y); };
const key = async (k, code, vk, modifiers = 0, commands, text) => {
  await send("Input.dispatchKeyEvent", {type: text ? "keyDown" : "rawKeyDown", modifiers, key: k, code, windowsVirtualKeyCode: vk, ...(text ? {text} : {}), ...(commands ? {commands} : {})});
  await send("Input.dispatchKeyEvent", {type: "keyUp", modifiers, key: k, code, windowsVirtualKeyCode: vk});
};
const rectOf = (sel) => js(`(() => { const n = document.querySelector(${JSON.stringify(sel)}); if (!n) return null; n.scrollIntoView({block: "center"});
  const r = n.getBoundingClientRect(); return {x: r.x, y: r.y, w: Math.min(r.width, 320), h: Math.min(r.height, 18)}; })()`);
async function drag(sel) {
  // A flushed state reloads a panel asynchronously and re-pins its scroll: drag only once the target holds still.
  let r = await rectOf(sel);
  for (let i = 0; r && i < 10; i++) { await sleep(300); const again = await rectOf(sel); if (again && again.x === r.x && again.y === r.y) break; r = again; }
  if (!r) return `(no element matches ${sel})`;
  const y = r.y + r.h / 2, x0 = r.x + 2, x1 = r.x + r.w - 2;
  await mouse("mousePressed", x0, y);
  for (let i = 1; i <= 8; i++) await send("Input.dispatchMouseEvent", {type: "mouseMoved", x: x0 + (x1 - x0) * i / 8, y, button: "left"});
  await mouse("mouseReleased", x1, y);
  await sleep(150);
  return js(`String(getSelection())`);
}
const selNow = () => js(`String(getSelection())`);
const clearSel = async () => { await js(`getSelection().removeAllRanges(); 1`); await sleep(500); };
const go = async (view) => { await clearSel(); await js(`document.querySelector('.nav-item[data-go="${view}"]').click(); 1`); await sleep(1200); };
async function copyToClipboard() {
  await js(`navigator.clipboard.writeText('(clipboard not written)').catch(() => {}); 1`);
  await key("c", "KeyC", 67, 2, ["copy"]);
  await sleep(300);
  return String(await js(`navigator.clipboard.readText().catch((e) => 'unreadable: ' + e.message)`)).replace(/\r\n/g, "\n");   // Windows clipboard line ends
}
const pillShown = () => js(`(() => { const p = document.getElementById('heldPill'); return !!p && !p.hidden && /held/i.test(p.textContent); })()`);
// Page-side helpers: the page's own room module, and room events shaped the way the daemon sends them.
await js(`(async () => {
  const {room, api} = await import('/web/room.js'); window.__room = room; window.__api = api;
  const arc = () => room.arc || ((room.state && room.state.roster) || []).find((r) => r.arc)?.arc || 'HARNESS_tsar';
  let n = 0;
  window.__ev = (o) => ({seq: room.cursor + (++n) * 10, id: 'room:t' + Date.now() + '-' + n, ts: new Date().toISOString(), arc: arc(),
    from: 'eng_cc1', to: ['oc'], kind: 'report', subject: '', body: '', attachments: [], read_by: [], refs: [], meta: {}, source: {type: 'room'}, ...o});
  window.__append = (o) => { const e = window.__ev(o); room.append(e); return e; };
  window.__newAsk = (text) => { const desk = [...((room.state && room.state.desk) || []), {id: 'HARNESS_tsar/from_cc6_to_jake_t' + (++n) + '.md', arc: arc(),
    file: 'from_cc6_to_jake_t' + n + '.md', from: 'cc6', written_at: new Date().toISOString(), age_s: 0, items: [{tag: 'D1', text, state: 'open', answer: null}]}];
    if (room.state) room.state.desk = desk; room.emit('desk', desk); };
  return 1; })()`);

const checks = [];
const check = (name, ok, got) => checks.push({name, ok: !!ok, got});
// No signal row to act on fails both row checks with the page's state; the run then ends through the normal close and a
// nonzero exit. The card head says whether it held the empty note or the Lists tab.
const missingRow = async () => {
  const state = await js(`JSON.stringify({view: document.body.dataset.view, card: (document.querySelector('.signal-summary')?.innerHTML || 'no .signal-summary').slice(0, 300), stream: document.querySelectorAll('#view-stream .ev').length})`);
  check("dashboard: a plain click on a signal row opens Messages", false, `no signal row: ${state}`);
  check("dashboard: Enter on a signal row opens Messages", false, "no signal row");
};

// Each surface: where it lives, what to drag, the room update that repaints it, and proof the held update landed.
const SURFACES = [
  {name: "dashboard signal row", view: "dashboard", sel: ".signal-list [data-go] > span",
   fire: `__append({body: 'HELD-SIGNAL arrived while the owner was selecting'}); 1`,
   landed: `document.querySelector('.signal-list').textContent.includes('HELD-SIGNAL')`},
  {name: "roster team card", view: "dashboard", sel: ".team-card .team-context .mini-headroom > span",
   fire: `__room.state.roster.forEach((r) => { r.context = {pct: 12, window: 100000}; }); __room.emit('roster', __room.state.roster); 1`,
   landed: `[...document.querySelectorAll('.team-card .team-context')].some((c) => c.textContent.includes('88% free'))`},
  {name: "Desk summary card", view: "dashboard", sel: ".desk-card .desk-peek",
   fire: `__newAsk('HELD-DESKCARD a new ask'); 1`,
   landed: `(() => { const n = Number.parseInt(document.querySelector('.desk-card strong')?.textContent, 10); return n === __room.state.desk.flatMap((a) => a.items).filter((i) => !i.state || i.state === 'open').length; })()`},
  {name: "Conversation message", view: "dashboard", sel: "[data-panel=\"center\"] .ln p",
   prep: `__append({from: 'jake', to: ['oc'], body: 'The owner asks OC a question worth copying'}); 1`,
   fire: `__append({from: 'jake', to: ['oc'], body: 'HELD-CONVO from the owner'}); __room.emit('state', __room.state); 1`,
   landed: `document.querySelector('[data-panel="center"]').textContent.includes('HELD-CONVO')`},
  {name: "Messages row", view: "stream", sel: "#view-stream .ev .md p",
   fire: `(async () => { const row = document.querySelector('#view-stream .ev .md p').closest('.ev');
     const r = await __api.get('/api/stream?since=0&limit=5000'); const ev = r.events.find((e) => e.id === row.dataset.id);
     window.__updated = {id: row.dataset.id, seq: String(__room.cursor + 1000)};
     __room.append({...ev, seq: __room.cursor + 1000, read_by: [...(ev.read_by || []), 'eng_cc1']}); return 1; })()`,
   landed: `[...document.querySelectorAll('#view-stream .ev')].find((r) => r.dataset.id === window.__updated.id)?.dataset.seq === window.__updated.seq`},
  {name: "Desk view card", view: "desk", sel: "#view-desk .txt",
   fire: `__newAsk('HELD-DESKVIEW a new ask'); 1`,
   landed: `document.getElementById('view-desk').textContent.includes('HELD-DESKVIEW')`},
];

for (const s of SURFACES) {
  await go(s.view);
  if (s.prep) { await js(s.prep); await sleep(600); }
  const picked = await drag(s.sel), got = picked.trim().length > 3 && !picked.startsWith("(no element");
  check(`${s.name}: a drag selects text`, got, picked);
  if (s.name === "roster team card") {
    check(`${s.name}: the drag's release opens no agent window`, !(await js(`document.body.classList.contains('agent-modal-open')`)), null);
    await key("Escape", "Escape", 27);
  }
  await js(s.fire);
  await sleep(500);
  const after = await selNow();
  check(`${s.name}: the selection survives the update`, got && after === picked, after);
  check(`${s.name}: the held-updates pill shows`, await pillShown(), null);
  const clip = await copyToClipboard();
  check(`${s.name}: Ctrl+C puts exactly the selection on the clipboard`, got && clip === picked, clip);
  await sleep(500);
  check(`${s.name}: after the copy, the held update is painted`, await js(s.landed), null);
  await clearSel();
  check(`${s.name}: once the selection clears, the pill is gone`, !(await pillShown()), null);
}

// Held appends replay in order, once each: no duplicate row in the stream and the three held rows in sequence. The total
// is not asserted: it counts every row the page holds, not only this test's.
await go("stream");
await drag("#view-stream .ev .md p");
await js(`['HELD-ORDER-1', 'HELD-ORDER-2', 'HELD-ORDER-3'].forEach((b) => __append({body: b})); 1`);
await sleep(400);
await clearSel();
const rows = await js(`(() => { const r = [...document.querySelectorAll('#view-stream .ev')]; const ids = r.map((x) => x.dataset.id);
  return {n: r.length, dupes: ids.length - new Set(ids).size, order: r.map((x) => x.textContent.match(/HELD-ORDER-\\d/)?.[0]).filter(Boolean)}; })()`);
check("stream: the collapse flush adds each held append once, in order", rows.dupes === 0
  && rows.order.join() === "HELD-ORDER-1,HELD-ORDER-2,HELD-ORDER-3", rows);

// A plain click on a signal row still opens Messages; so does Enter on it.
await go("dashboard");
const row = await rectOf(".signal-list [data-go]");
if (!row) await missingRow();
else {
  await click(row.x + row.w / 2, row.y + row.h / 2);
  await sleep(600);
  check("dashboard: a plain click on a signal row opens Messages", (await js(`document.body.dataset.view`)) === "stream", await js(`document.body.dataset.view`));
  await go("dashboard");
  await js(`document.querySelector('.signal-list [data-go]').focus(); 1`);
  await key("Enter", "Enter", 13, 0, null, "\r");
  await sleep(600);
  check("dashboard: Enter on a signal row opens Messages", (await js(`document.body.dataset.view`)) === "stream", await js(`document.body.dataset.view`));
}

check("the page threw no errors", !errors.length, errors.slice(0, 5));
check("no resource-load errors observed", !loads.length, loads.slice(0, 5));
await close();
const failed = checks.filter((c) => !c.ok);
for (const c of checks) console.log(`${c.ok ? "PASS" : "FAIL"} ${c.name}${c.ok ? "" : ` (got ${JSON.stringify(c.got)})`}`);
console.log(failed.length ? `FAILED ${failed.length} of ${checks.length}` : `OK ${checks.length} of ${checks.length}`);
process.exit(failed.length ? 1 : 0);
