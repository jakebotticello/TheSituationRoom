// P37-5 #1: the OC pane's history load (chair.js loadRoomConversation) must not erase what arrives while the fetch is in flight.
// A) a live append that lands during the fetch survives the repaint, once.  B) the owner's optimistic echo is not doubled when the fetched page already
// carries his same text.  C) the echo survives when the page does not carry it yet.  Fixtures only; /api/conversation and /api/say are held in the page.
// Run: node web/tests/run_page.mjs test_conversation_live_load.mjs "http://127.0.0.1:<port>/web/index.html?fixtures=1"
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: conversation live-load pin requires fixtures=1");
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(target.webSocketDebuggerUrl);
let nextId = 0; const pending = new Map(), errors = [];
ws.addEventListener("message", (message) => {
  const item = JSON.parse(message.data);
  if (item.id && pending.has(item.id)) {
    const {resolve, reject} = pending.get(item.id); pending.delete(item.id);
    item.error ? reject(new Error(item.error.message)) : resolve(item.result);
  }
  if (item.method === "Runtime.exceptionThrown") errors.push(item.params.exceptionDetails.exception?.description || item.params.exceptionDetails.text);
});
await new Promise((resolve) => ws.addEventListener("open", resolve));
const send = (method, params = {}) => new Promise((resolve, reject) => {
  const id = ++nextId; pending.set(id, {resolve, reject}); ws.send(JSON.stringify({id, method, params}));
});
await send("Runtime.enable");
await send("Network.enable"); await send("Network.setCacheDisabled", {cacheDisabled: true});
await send("Page.navigate", {url: base}); await sleep(1800);
const result = await send("Runtime.evaluate", {awaitPromise: true, returnByValue: true, expression: `(async () => {
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const {room, api} = await import('/web/room.js');
  const chair = await import('/web/panels/chair.js');
  const oldGet = api.get, oldPost = api.post, oldRoster = room.state.roster, arc = room.arc || 'HARNESS_tsar';
  const ocRow = {arc, chair: 'oc', instance: 'oc', session_id: 'live-oc-session', generation: 1, role: 'OC', seat: 'OC', declared: true, origin: 'room'};
  const ev = (n, from, body) => ({id: 'room:' + n, seq: n, arc, from, to: [from === 'jake' ? 'oc' : 'jake'], kind: 'say', body, meta: {}, ts: '2026-10-23T12:00:00Z'});
  const identity = {arc, seat: 'OC', chair: 'oc'};
  let page = [], gate = null;
  api.get = async (path) => {
    if (path.startsWith('/api/conversation?')) { await gate; return {identity, events: page, older_before: null, more: false}; }
    if (path.startsWith('/api/chair/')) throw new Error('fixture transcript unavailable');
    return oldGet(path);
  };
  api.post = async (path, payload) => { if (path === '/api/say') return new Promise(() => {}); return oldPost(path, payload); };   // an echo stays pending
  room.state.roster = [ocRow];
  const opened = async (rows) => {      // a fresh pane whose history fetch is held; returns its body and the gate's release
    page = rows; let release; gate = new Promise((r) => { release = r; });
    const body = document.createElement('div'); body.style.cssText = 'height:500px;display:flex;flex-direction:column'; document.body.appendChild(body);
    const panel = chair.mount(body, {chair: ocRow.session_id, events: 'oc', split: true});
    panel.setChair(ocRow.session_id, 'oc'); await wait(200);
    return {body, release, conv: () => body.querySelector('[data-conversation]')};
  };
  const count = (conv, text) => conv.textContent.split(text).length - 1;
  const out = {};

  // A: a live append during the fetch
  { const p = await opened([ev(1000, 'oc', 'old one'), ev(1001, 'jake', 'old two')]);
    room.emit('append', ev(3000, 'oc', 'LIVE ROW'));
    await wait(100); const during = count(p.conv(), 'LIVE ROW');
    p.release(); await wait(300);
    out.A = {during, after: count(p.conv(), 'LIVE ROW'), page: count(p.conv(), 'old one') + count(p.conv(), 'old two'), ids: [...p.conv().querySelectorAll(':scope > .ln')].map((r) => r.dataset.id)}; }

  // B: the page carries the owner's same text; the echo must not double it
  const echo = async (p) => { const msg = p.body.querySelector('[data-msg]'); msg.value = 'echo text'; p.body.querySelector('[data-say] [data-send]').click(); await wait(150); };
  { const p = await opened([ev(1000, 'oc', 'before echo'), ev(1005, 'jake', 'echo text')]);
    await echo(p); const during = count(p.conv(), 'echo text');
    p.release(); await wait(300);
    out.B = {during, after: count(p.conv(), 'echo text')}; }

  // C: the page does not carry it yet; the echo stays
  { const p = await opened([ev(1000, 'oc', 'before echo')]);
    await echo(p); const during = count(p.conv(), 'echo text');
    p.release(); await wait(300);
    out.C = {during, after: count(p.conv(), 'echo text'), optimistic: p.conv().querySelectorAll('.optimistic').length}; }

  api.get = oldGet; api.post = oldPost; room.state.roster = oldRoster;
  const checks = {
    liveAppendSurvivesTheLoad: out.A.during === 1 && out.A.after === 1 && out.A.page === 2,
    echoNotDoubledWhenPageCarriesIt: out.B.during === 1 && out.B.after === 1,
    echoSurvivesWhenPageLacksIt: out.C.during === 1 && out.C.after === 1 && out.C.optimistic === 1,
  };
  return {ok: Object.values(checks).every(Boolean), checks, out};
})()`});
const value = result.result?.value ?? result;
console.log(`${value.ok && !errors.length ? "PASS" : "FAIL"} conversation live load :: ${JSON.stringify({...value, errors})}`);
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`); ws.close();
setTimeout(() => process.exit(value.ok && !errors.length ? 0 : 1), 300);
