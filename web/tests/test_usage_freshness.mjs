// Live usage is measured data: SSE pushes it, and a page becoming visible refetches it (the interval timer is untested).
// Also the composer's Broadcast send paths (Conversation lane, target Broadcast).
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: usage browser test requires fixtures=1");
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(target.webSocketDebuggerUrl);
let nextId = 0; const pending = new Map(), logs = [];
ws.addEventListener("message", (message) => {
  const item = JSON.parse(message.data);
  if (item.id && pending.has(item.id)) {
    const {resolve, reject} = pending.get(item.id); pending.delete(item.id);
    item.error ? reject(new Error(item.error.message)) : resolve(item.result);
  }
  if (item.method === "Runtime.exceptionThrown") logs.push(item.params.exceptionDetails.exception?.description || item.params.exceptionDetails.text);
});
await new Promise((resolve) => ws.addEventListener("open", resolve));
const send = (method, params = {}) => new Promise((resolve, reject) => {
  const id = ++nextId; pending.set(id, {resolve, reject}); ws.send(JSON.stringify({id, method, params}));
});
await send("Runtime.enable");
await send("Network.enable");
await send("Network.setCacheDisabled", {cacheDisabled: true});   // the bytes under test, never a cached page from an earlier run
// A fixed sleep raced the fixtures boot: ready is room.state populated, polled up to 15 s.
// The old document is marked first, so a ready state on it can't pass for the new page.
const load = async () => { await send("Runtime.evaluate", {expression: "window.__oldPage = true"}); await send("Page.navigate", {url: base});
  for (let i = 0; i < 150; i++) {
    if ((await send("Runtime.evaluate", {returnByValue: true, awaitPromise: true, expression: `!window.__oldPage ? import('/web/room.js').then(({room}) => !!room.state) : false`})).result.value) return;
    await sleep(100); } throw new Error("fixtures page never populated room.state"); };
await load();
const result = await send("Runtime.evaluate", {awaitPromise: true, returnByValue: true, expression: `(async () => {
  const {room} = await import('/web/room.js');
  const oldState = room.state, oldStream = room.stream, oldRefetch = room.refetchState;
  room.state = {...oldState, usage: {claude: {five_hour: {pct: 90}}}}; room.emit('state', room.state);
  const preUpgradeHidden = document.querySelector('#usage').hidden;
  const state = {...oldState, desk: [], usage: {reporters: [], absent: {claude: 'not reporting', codex: 'not reporting'}}};
  room.state = state; room.emit('state', state);
  const emptyHidden = document.querySelector('#usage').hidden && !document.querySelector('#usage').textContent.includes('not reporting');
  class FakeEventSource {
    constructor() { this.listeners = new Map(); }
    addEventListener(type, fn) { this.listeners.set(type, fn); }
    emit(type, payload) { this.listeners.get(type)?.({data: JSON.stringify(payload)}); }
    close() {}
  }
  room.stream = () => new FakeEventSource(); room.openSse();
  const future = new Date(Date.now() + 120 * 60000).toISOString();
  room.es.emit('usage', {reporters: [
    {id: 'claude', label: 'Claude', windows: [{id: 'five_hour', label: 'Session', minutes: 300, used_pct: 49, resets_at: future}]},
    {id: 'codex', label: 'Codex', windows: [{id: 'w300', label: 'Session', minutes: 300, used_pct: 42, resets_at: future}]}
  ], absent: {}});
  const pushed = !document.querySelector('#usage').hidden
    && document.querySelector('[data-reporter-id="claude"] .gauge-core strong').textContent === '49%'
    && document.querySelector('[data-reporter-id="codex"] .gauge-core strong').textContent === '42%';
  document.querySelector('[data-region="right"]').click();
  const composer = () => document.querySelector('.oc-panel [data-say]');
  const toBroadcast = () => { const t = composer().querySelector('[data-target]'); if (t.value !== 'broadcast') { t.value = 'broadcast'; t.dispatchEvent(new Event('change', {bubbles: true})); } };
  const draft = composer().querySelector('[data-msg]'); draft.value = 'Unsent draft'; draft.focus();
  const draftBefore = draft.isConnected && document.activeElement === draft;
  let calls = 0;
  room.refetchState = async () => { calls++; state.usage = {reporters: [
      {id: 'claude', label: 'Claude', windows: [{id: 'five_hour', label: 'Session', minutes: 300, used_pct: 50, resets_at: future}]}
    ], absent: {codex: 'not reporting'}};
    state.desk = [{items: [{tag: 'D1', state: 'open', text: 'A decision'}]}]; room.state = state; room.emit('state', state); };
  Object.defineProperty(document, 'visibilityState', {configurable: true, value: 'visible'});
  document.dispatchEvent(new Event('visibilitychange'));
  await new Promise((resolve) => setTimeout(resolve, 30));
  const heartbeat = calls === 1 && document.querySelector('[data-reporter-id="claude"] .gauge-core strong').textContent === '50%'
    && !document.querySelector('[data-reporter-id="codex"]')   // absent now draws nothing, no "unavailable" card (usage.js:47-51 render; test_usage_vendors.mjs:75-79)
    && document.querySelector('.desk-card').textContent.includes('1 open');
  const draftKept = draft.isConnected && draft.value === 'Unsent draft';
  // Composer Broadcast: a POST that succeeded stays green when only the follow-up /api/state read fails, and a sent body is
  // cleared even when the supersede echo is missing, so one Enter can't send it to every chair again.
  const {api} = await import('/web/room.js'), oldPost = api.post, oldGet = api.get;
  const quick = async (text, supersede) => { const c = composer(), box = c.querySelector('[data-msg]'); toBroadcast();
    if (supersede) c.querySelector('[data-bc-supersedes]').click();
    box.value = text; box.dispatchEvent(new Event('input', {bubbles: true}));
    c.querySelector('[data-send]').click(); await new Promise((resolve) => setTimeout(resolve, 50));
    const res = c.querySelector('.result'); return {text: res?.textContent || '', bad: !!res?.classList.contains('bad'), left: box.value}; };
  api.post = async (p, b) => p === '/api/broadcast' ? {room: 'HARNESS_tsar', seq: 7} : oldPost.call(api, p, b);
  api.get = async (p) => { if (p === '/api/state') throw new Error('state read down'); return oldGet.call(api, p); };
  const stateDown = await quick('first quick note');
  const quickSentStaysSent = /^Sent as HARNESS_tsar #7 · state not refreshed: state read down$/.test(stateDown.text) && !stateDown.bad && stateDown.left === '';
  if (!(state.arcs || []).some((a) => a.arc === room.arc)) room.arc = state.arcs[0].arc;   // a stale or empty stored arc has no row
  room.state = {...state, arcs: (state.arcs || []).map((a) => a.arc === room.arc ? {...a, supersede_target: 'from_jake_to_all_001.md'} : a)}; room.emit('state', room.state);
  const noEcho = await quick('second quick note', true);
  const quickSupersedeMissClears = /supersede was not recorded/.test(noEcho.text) && noEcho.bad && noEcho.left === '';
  api.post = oldPost; api.get = oldGet;
  room.es.close(); room.stream = oldStream; room.refetchState = oldRefetch; room.state = oldState;
  return {preUpgradeHidden, emptyHidden, pushed, heartbeat, draftKept, draftBefore, quickSentStaysSent, quickSupersedeMissClears, stateDown, noEcho};
})()`});
// Real mouse presses after typing (owner room:153883): a repaint between mousedown and mouseup replaces the control under
// the pointer and the click is lost. Neither focus leaving the box nor a room event mid-press may cause one. A focused
// flag is not typing, so the card still repaints. A fresh page: the checks above leave stubs and state behind.
const ev = async (expression) => (await send("Runtime.evaluate", {expression, awaitPromise: true, returnByValue: true})).result.value;
await load();
await send("Emulation.setFocusEmulationEnabled", {enabled: true});
await ev(`import('/web/room.js').then(({api}) => { window.quickPosts = 0;
  api.post = async (p) => { if (p !== '/api/broadcast') throw new Error('unexpected POST ' + p); window.quickPosts++; return {room: 'HARNESS_tsar', seq: 8}; };
  document.querySelector('[data-region="right"]').click(); document.querySelector('.oc-panel [data-say] [data-msg]').scrollIntoView({block: 'center'}); })`);
const typeThenClick = async (text, selector, midPress = "") => {
  const at = await ev(`(() => { const c = document.querySelector('.oc-panel [data-say]'), box = c.querySelector('[data-msg]'), t = c.querySelector('[data-target]');
    if (t.value !== 'broadcast') { t.value = 'broadcast'; t.dispatchEvent(new Event('change', {bubbles: true})); } box.focus();
    box.value = ${JSON.stringify(text)}; box.dispatchEvent(new Event('input', {bubbles: true}));
    const r = c.querySelector('${selector}').getBoundingClientRect(), x = r.x + r.width / 2, y = r.y + r.height / 2;
    const hit = document.elementFromPoint(x, y);
    return {x, y, hit: hit ? hit.outerHTML.slice(0, 70) : null, vh: innerHeight, disabled: c.querySelector('[data-send]').disabled}; })()`);
  await send("Input.dispatchMouseEvent", {type: "mousePressed", x: at.x, y: at.y, button: "left", clickCount: 1});
  await sleep(50); if (midPress) await ev(midPress); await sleep(50);   // the focusout timer runs between press and release
  await send("Input.dispatchMouseEvent", {type: "mouseReleased", x: at.x, y: at.y, button: "left", clickCount: 1});
  await sleep(300);
  probes.push({text, at, result: await ev(`document.querySelector('.oc-panel [data-say] .result').textContent`)});
};
const probes = [];
await typeThenClick("first click", "[data-send]");
const firstClickSends = await ev(`window.quickPosts`) === 1;
await typeThenClick("mid-click event", "[data-send]", `import('/web/room.js').then(({room}) => room.append({id: 'fx-midclick',
  seq: 999999, arc: room.arc, from: 'eng_cc1', to: ['room'], kind: 'say', body: 'mid-click', ts: new Date().toISOString()}))`);
const appendMidClickSends = await ev(`window.quickPosts`) === 2;
await typeThenClick("flag first", "[data-bc-priority]");
const flagFirstClickTicks = await ev(`document.querySelector('.oc-panel [data-bc-priority]').checked`);
// cc1#23 F1: pressing a flag's label TEXT after typing blurs the box to the body (a label press focuses nothing), and the
// tick must still land, so it is toggled back off here.
await typeThenClick("label text", ".composer-flags label");
const labelTextPressTicks = await ev(`document.querySelector('.oc-panel [data-bc-priority]').checked`) === false;
const flagFocusRepaints = await ev(`(async () => { const {room} = await import('/web/room.js');
  const flag = document.querySelector('.oc-panel [data-bc-priority]'); flag.focus(); room.emit('board', room.state?.board);
  return flag.isConnected && document.activeElement === flag; })()`);
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });
if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
const got = {...result.result.value, probes, firstClickSends, appendMidClickSends, flagFirstClickTicks, labelTextPressTicks, flagFocusRepaints}, ok = !!result.result.value && Object.values(got).every(Boolean) && !logs.length;
console.log(`${ok ? "PASS" : "FAIL"} usage SSE, visibility refetch and composer Broadcast :: ${JSON.stringify(got)}`);
if (logs.length) console.error(logs.join("\n"));
process.exitCode = ok ? 0 : 1;
