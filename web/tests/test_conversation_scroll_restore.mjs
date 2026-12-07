// P20-9 (owner room:953711): the Conversation keeps the reader's place. A repaint of the SAME conversation (start() clears the box,
// chair.js loadRoomConversation) returns to the place, or to the tail when following; a repaint of a CHANGED conversation (other seat)
// starts at its tail instead. (A hidden display:none view keeps scrollTop on its own in Chrome: measured, VAL 954862.)
// Fixtures only; /api/conversation is held in the page.
// Run: node web/tests/run_page.mjs test_conversation_scroll_restore.mjs "http://127.0.0.1:<port>/web/index.html?fixtures=1"
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: conversation scroll restore pin requires fixtures=1");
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
  const oldGet = api.get, oldRoster = room.state.roster, arc = room.arc || 'HARNESS_tsar';
  const row = (name) => ({arc, chair: name, instance: name, session_id: name + '-session', generation: 1, role: 'OC', seat: 'OC', declared: true, origin: 'room'});
  const oc = row('oc'), oc2 = row('oc2');
  const ev = (n, who) => ({id: 'room:' + n, seq: n, arc, from: who, to: ['jake'], kind: 'say', body: 'row ' + n + ' ' + 'text '.repeat(30), meta: {}, ts: '2026-10-23T12:00:00Z'});
  let seat = 'oc';
  api.get = async (path) => {
    if (path.startsWith('/api/conversation?')) return {identity: {arc, seat: 'OC', chair: seat}, events: Array.from({length: 60}, (_, i) => ev(1000 + i, seat)), older_before: null, more: false};
    if (path.startsWith('/api/chair/')) throw new Error('fixture transcript unavailable');
    return oldGet(path);
  };
  room.state.roster = [oc, oc2];
  const wrap = document.createElement('div'); wrap.style.cssText = 'position:fixed;inset:0;z-index:99999;background:#000'; document.body.appendChild(wrap);
  const body = document.createElement('div'); body.style.cssText = 'height:360px;display:flex;flex-direction:column'; wrap.appendChild(body);
  const panel = chair.mount(body, {chair: oc.session_id, events: 'oc', split: true});
  panel.setChair(oc.session_id, 'oc'); await wait(400);
  const conv = body.querySelector('[data-conversation]');
  const gap = () => conv.scrollHeight - conv.scrollTop - conv.clientHeight;
  const near = (a, b) => Math.abs(a - b) <= 3;
  const out = {scrolls: conv.scrollHeight > conv.clientHeight + 200, startsAtTail: gap() < 5};

  // content-visibility:auto rows re-measure as they render and move scrollTop on their own; this test is about the place, not that
  const st = document.createElement('style'); st.textContent = '.tx .ln{content-visibility:visible !important}'; document.head.append(st); await wait(100);

  // a repaint of the same conversation returns to the place (and to the tail when following); a changed one starts at its tail
  conv.scrollTop = 300; await wait(120); const at = conv.scrollTop;
  panel.setChair(oc.session_id, 'oc'); await wait(400);
  out.v = {at, same: conv.scrollTop};
  out.sameKept = near(conv.scrollTop, at);
  conv.scrollTop = conv.scrollHeight; await wait(120);
  panel.setChair(oc.session_id, 'oc'); await wait(400);
  out.sameTail = gap() < 5;
  conv.scrollTop = 300; await wait(120);
  seat = 'oc2'; panel.setChair(oc2.session_id, 'oc2'); await wait(400);
  out.changedAtTail = gap() < 5;

  panel.stop(); wrap.remove(); api.get = oldGet; room.state.roster = oldRoster;
  const checks = {scrolls: out.scrolls, startsAtTail: out.startsAtTail, sameKept: out.sameKept, sameTail: out.sameTail, changedAtTail: out.changedAtTail};
  return {ok: Object.values(checks).every(Boolean), checks, out};
})()`});
const value = result.result?.value ?? result;
console.log(`${value.ok && !errors.length ? "PASS" : "FAIL"} conversation scroll restore :: ${JSON.stringify({...value, errors})}`);
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`); ws.close();
setTimeout(() => process.exit(value.ok && !errors.length ? 0 : 1), 300);
