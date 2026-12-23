// P36-26 2a: each room's push control in the Steward window's Push Broker column (panels/pushbroker.js controlRoomsHtml), on fixture bytes and a real browser.
// The column's top half shows one block per room: a live sample's grant and waiting request with a countdown and one "Open <room>" button, a last-observed
// sample with no clock and no button, and a sampled room with no control as "control not sampled". Only the control body is written by the one-second clock,
// which runs while some room has a live sample and the column is on screen; it stops on another view, a hidden document, a held pointer and a selection.
// A sample older than 180 s in total reads last observed. Run through the runner against a STATIC server of the tree, never the live daemon:
//   python <worktree>/web/tests/serve.py 8799 --bind 127.0.0.1 --directory <worktree>
//   node web/tests/run_page.mjs test_push_column_control.mjs "http://127.0.0.1:8799/web/index.html?fixtures=1"
import {CDP_PORT} from "./cdp_port.mjs";
import {isFixturesUrl} from "./fixtures_url.mjs";

const plain = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!isFixturesUrl(plain)) { console.error("ABORT: fixtures URL required"); process.exit(2); }
const base = plain + "&as=steward";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let checks = 0, fails = 0;
const check = (name, ok, got) => { checks++; if (!ok) fails++; console.log(`${ok ? "PASS" : "FAIL"} ${name}${ok ? "" : ` (got ${JSON.stringify(got)})`}`); };
const t = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(t.webSocketDebuggerUrl), pending = new Map(), errors = [], blocked = [];
let id = 0;
ws.addEventListener("message", (m) => { const msg = JSON.parse(m.data);
  if (msg.id && pending.has(msg.id)) { const {res, rej} = pending.get(msg.id); pending.delete(msg.id); msg.error ? rej(new Error(msg.error.message)) : res(msg.result); }
  if (msg.method === "Runtime.exceptionThrown") errors.push(msg.params.exceptionDetails.text);
  if (msg.method === "Fetch.requestPaused") { blocked.push(msg.params.request.url); send("Fetch.failRequest", {requestId: msg.params.requestId, errorReason: "BlockedByClient"}); } });
await new Promise((r) => ws.addEventListener("open", r));
const send = (method, params = {}) => new Promise((res, rej) => { const i = ++id; pending.set(i, {res, rej}); ws.send(JSON.stringify({id: i, method, params})); });
const ev = async (expression) => { const r = await send("Runtime.evaluate", {expression, returnByValue: true, awaitPromise: true});
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text); return r.result.value; };
await send("Runtime.enable"); await send("Page.enable"); await send("Network.enable"); await send("Network.setCacheDisabled", {cacheDisabled: true});
// The seeded Steward push log (the page's own answer, read each minute): tsar has a live control sample (a grant and one waiting request, both ending
// `secs` after the page's start, taken `ageS` ago), jade a last-observed one, website none. The broker's clock is the page's.
const RID = "a".repeat(32), OID = "abcdef0123456789abcdef0123456789abcdef01";
const seed = (secs, ageS = 1) => `globalThis.__pushT0 = Date.now() / 1000; globalThis.__fixturePushLog = () => { const t = globalThis.__pushT0 - ${ageS};
  const room = (r) => ({room: r, sampled_at: t, rows: 0, more: 0});
  return {rows: [], cut: 0, limit: 200, rooms: [room("tsar"), room("website"), room("jade")], control: [
    {room: "tsar", sampled_at: t, read_s: 1, state: "observed", reason: null, age_s: 0, asks: {${JSON.stringify(RID)}: "room:55"},
     data: {broker_now: t, grant: {destination: "o/r", expires_utc: globalThis.__pushT0 + ${secs}}, pending: [{request_id: ${JSON.stringify(RID)}, destination: "o/r", commit_oid: ${JSON.stringify(OID)}, expires_utc: globalThis.__pushT0 + ${secs}}], pending_omitted: 0}},
    {room: "jade", sampled_at: t, read_s: 1, state: "last-observed", reason: "broker poll failed", age_s: 400, asks: {}, data: {broker_now: t, grant: null, pending: [], pending_omitted: 0}}]}; };`;
let script = null;
const open = async (secs, ageS) => {
  if (script) await send("Page.removeScriptToEvaluateOnNewDocument", {identifier: script});
  script = (await send("Page.addScriptToEvaluateOnNewDocument", {source: seed(secs, ageS)})).identifier;
  await send("Emulation.setDeviceMetricsOverride", {width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false, screenWidth: 1920, screenHeight: 1080});
  await send("Page.navigate", {url: base});
  for (let i = 0; i < 60; i++) { if (await ev(`Boolean(document.querySelector('.pb-ctl-body .pb-croom'))`).catch(() => false)) break; await sleep(250); }
  await sleep(600);
  await ev(`window.__ctl = 0; window.__log = 0; window.__kids = 0; new MutationObserver((list) => { for (const m of list) {
      const n = m.target.nodeType === 1 ? m.target : m.target.parentElement;
      if (n === document.querySelector('.push-column') && m.removedNodes.length) window.__kids++; else if (n?.closest('.pb-ctl-body')) window.__ctl++; else if (n?.closest('.pb-log-body')) window.__log++; } })
    .observe(document.querySelector('.push-column'), {childList: true, subtree: true, characterData: true}); true`);
};
// Writes to the control body and the log body over `ms`: the clock writes the first every second, nothing writes the second.
const writes = async (ms) => { const a = await ev("[__ctl, __log]"); await sleep(ms); const b = await ev("[__ctl, __log]"); return {ctl: b[0] - a[0], log: b[1] - a[1]}; };
const blockText = (room) => ev(`(document.querySelector('.pb-croom[data-room-ctl="${room}"]')?.innerText || '').replace(/\\s+/g, ' ').trim()`);
const buttons = (room) => ev(`document.querySelectorAll('.pb-croom[data-room-ctl="${room}"] .pb-open-room').length`);
const view = () => ev("document.body.dataset.view");
try {
  await open(600);
  const tsar = await blockText("tsar");
  check("a live sample shows its grant and waiting request with a countdown and one Open tsar button", /as of/.test(tsar) && /Grant o\/r/.test(tsar) && /left/.test(tsar) && (await buttons("tsar")) === 1 && /Open tsar/.test(tsar), tsar);
  const jade = await blockText("jade");
  check("a last-observed sample says so, with no clock and no button", /last observed/.test(jade) && /not live/.test(jade) && !/ left/.test(jade) && (await buttons("jade")) === 0, jade);
  const web = await blockText("website");
  check("a sampled room with no control reads control not sampled", /control not sampled/.test(web), web);
  const w1 = await writes(2500);
  check("the clock writes the control body every second and nothing else: no log write, no column child replaced", w1.ctl >= 2 && w1.log === 0 && (await ev("__kids")) === 0, [w1, await ev("__kids")]);
  await ev(`import('/web/room.js').then(({room}) => room.append({id: 'room:9000001', seq: 0, arc: room.arc, from: 'cx9', to: ['room'], kind: 'tool_call', ts: new Date().toISOString(), body: 'noise'})).then(() => true)`);
  const w2 = await writes(1200);
  check("an unchanged append leaves the log body and the column alone", w2.log === 0 && (await ev("__kids")) === 0, [w2, await ev("__kids")]);
  await ev("document.querySelector('[data-go=desk]').click(); true");
  check("another view stops the clock", (await view()) === "desk" && (await writes(2500)).ctl === 0, await view());
  await ev("document.querySelector('[data-go=dashboard]').click(); true");
  check("back on the dashboard the clock restarts", (await writes(3500)).ctl >= 2, null);
  await ev("Object.defineProperty(document, 'visibilityState', {configurable: true, get: () => 'hidden'}); document.dispatchEvent(new Event('visibilitychange')); true");
  check("a hidden document stops the clock", (await writes(2500)).ctl === 0, null);
  await ev("delete document.visibilityState; document.dispatchEvent(new Event('visibilitychange')); true");
  check("a visible document restarts it", (await writes(3500)).ctl >= 2, null);
  await ev("document.querySelector('.push-column').dispatchEvent(new PointerEvent('pointerdown', {bubbles: true})); true");
  check("a pressed pointer on the column holds the write", (await writes(2500)).ctl === 0, null);
  await ev("document.dispatchEvent(new PointerEvent('pointerup', {bubbles: true})); true");
  check("releasing it lets the clock write again", (await writes(2500)).ctl >= 1, null);
  await ev("(() => { const r = document.createRange(); r.selectNodeContents(document.querySelector('.pb-croom .pb-ctl-room')); getSelection().removeAllRanges(); getSelection().addRange(r); })(); true");
  check("selected text holds the write", (await writes(2500)).ctl === 0, null);
  await ev("getSelection().removeAllRanges(); true");
  check("clearing the selection lets the clock write again", (await writes(2500)).ctl >= 1, null);

  // G137 P3: Approve and Deny. Deny posts once on one click; Approve arms first and posts on the confirming click, with the exact body; the page says what the echo said.
  const text = (sel) => ev(`(document.querySelector(${JSON.stringify(sel)})?.innerText || '').replace(/\\s+/g, ' ').trim()`);
  const bodies = () => ev("globalThis.__decideBodies || []");
  check("a live request draws Approve and Deny beside Open", (await ev(`document.querySelectorAll('.pb-croom[data-room-ctl="tsar"] [data-decide]').length`)) === 2, await blockText("tsar"));
  await ev("document.querySelector('.pb-approve').click(); true"); await sleep(100);
  await ev("document.querySelector('.pb-approve').click(); true"); await sleep(100);      // the second half of a double-click, inside the 500 ms dwell
  check("a confirming tap inside the dwell sends nothing and the arm stays", /Confirm approve o\/r · 24h/.test(await text(".pb-approve")) && (await bodies()).length === 0, [await text(".pb-approve"), await bodies()]);
  await sleep(500);
  check("the first Approve tap arms the confirmation and sends nothing", /Confirm approve o\/r · 24h/.test(await text(".pb-approve")) && (await bodies()).length === 0, [await text(".pb-approve"), await bodies()]);
  await ev("document.querySelector('.pb-approve').click(); true"); await sleep(900);
  check("the confirming tap posts exactly {room, request, action} once, and the note names the echo", JSON.stringify(await bodies()) === JSON.stringify([{room: "tsar", request: RID, action: "approve"}]) && /Approved on tsar/.test(await text(".pb-decide-note")), [await bodies(), await text(".pb-decide-note")]);
  await ev("globalThis.__decideBodies = []; globalThis.__fixtureDecide = (b) => ({room: 'other', request: b.request, action: b.action, state: 'confirmed', outcome: 'denied', ask: 'room:55', publication: 'published'}); document.querySelector('.pb-deny').click(); true"); await sleep(900);
  check("Deny is one click, and an echo for another room is never shown as a success", (await bodies()).length === 1 && /No answer confirmed for tsar/.test(await text(".pb-decide-note")) && !/Denied on/.test(await text(".pb-decide-note")), [await bodies(), await text(".pb-decide-note")]);
  await ev("globalThis.__fixtureDecide = (b) => ({room: b.room, request: b.request, action: b.action, state: 'confirmed', outcome: 'denied', ask: 'room:99', publication: 'published'}); document.querySelector('.pb-deny').click(); true"); await sleep(900);
  check("an echo for another ask than the one clicked is never shown as a success", /did not match the request you clicked/.test(await text(".pb-decide-note")) && !/Denied on/.test(await text(".pb-decide-note")), await text(".pb-decide-note"));
  await ev("delete globalThis.__fixtureDecide; true");

  // A sample whose total age crosses 180 s while the page watches: the room turns to last observed, the button goes, and the clock stops.
  await open(600, 170);
  check("a sample just under the limit is still live", /as of/.test(await blockText("tsar")) && (await buttons("tsar")) === 1, await blockText("tsar"));
  await sleep(11000);
  const stale = await blockText("tsar");
  check("past 180 s in total the room reads last observed, with no clock and no button", /last observed/.test(stale) && /not live/.test(stale) && !/ left/.test(stale) && (await buttons("tsar")) === 0, stale);
  check("the clock has stopped once nothing is live", (await writes(2500)).ctl === 0, null);

  // Open <room> opens that room's cockpit root (blocked here, so the live daemon is never reached): one navigation, to the room's own port.
  await open(600);
  await send("Fetch.enable", {patterns: [{urlPattern: "http://127.0.0.1:8787/*"}]});
  await ev("document.querySelector('.pb-open-room').click(); true");
  await sleep(1200);
  // The switch stamp (P54-50, switchstamp.js withId) puts one ?_sw= on the target; drop only that param, then the whole href must be the bare root.
  const opened = blocked.length === 1 ? new URL(blocked[0]) : null;
  opened?.searchParams.delete("_sw");
  check("the button asks for that room's cockpit and nothing else", opened?.href === "http://127.0.0.1:8787/", blocked);
} finally {
  await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`).catch(() => {}); ws.close();
}
check("no page error was thrown", errors.length === 0, errors);
console.log(`${checks - fails}/${checks} checks passed`);
process.exitCode = fails ? 1 : 0;
