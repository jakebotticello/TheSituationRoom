// P54-42 + P54-43 (owner room:1694360, 1694414, 1711438): each Conversation message carries a header line, Time (ET) | Turn | Generation |
// Message #, and a window resize or a return to the window (focus, or the page turning visible) takes the Conversation and the Activity
// lanes to their newest entry from a scrolled-up place. Fixtures only; /api/conversation is held in the page.
// Run: node web/tests/run_page.mjs test_conversation_header_snap.mjs "http://127.0.0.1:<port>/web/index.html?fixtures=1"
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: conversation header and snap pin requires fixtures=1");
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
  const oc = {arc, chair: 'oc', instance: 'oc', session_id: 'oc-session', generation: 1, role: 'OC', seat: 'OC', declared: true, origin: 'room'};
  const filler = (n) => ({id: 'room:' + n, seq: n, arc, from: 'oc', to: ['jake'], kind: 'say', body: 'row ' + n + ' ' + 'text '.repeat(30), meta: {}, ts: '2026-10-23T12:00:00Z'});
  const events = Array.from({length: 57}, (_, i) => filler(1000 + i));
  events.push({id: 'room:1711660', seq: 1711660, arc, from: 'oc', to: ['jake'], kind: 'say', body: 'stamped', turn: 12, meta: {turn: 12, generation: 5}, ts: '2026-12-20T05:50:24Z'});
  events.push({id: 'room:1711661', seq: 1711661, arc, from: 'jake', to: ['oc'], kind: 'say', body: 'from owner', meta: {}, ts: '2026-12-20T05:51:00Z'});
  events.push({id: 'room:1711662', seq: 1711662, arc, from: 'oc', to: ['jake'], kind: 'say', body: 'old send, no stamps', meta: {}, ts: '2026-12-20T05:52:00Z'});
  api.get = async (path) => {
    if (path.startsWith('/api/conversation?')) return {identity: {arc, seat: 'OC', chair: 'oc'}, events, older_before: null, more: false};
    if (path.startsWith('/api/chair/')) throw new Error('fixture transcript unavailable');
    return oldGet(path);
  };
  room.state.roster = [oc];
  const wrap = document.createElement('div'); wrap.style.cssText = 'position:fixed;inset:0;z-index:99999;background:#000'; document.body.appendChild(wrap);
  const body = document.createElement('div'); body.style.cssText = 'height:360px;display:flex;flex-direction:column'; wrap.appendChild(body);
  const mine = ['resize', 'focus', 'visibilitychange'], added = [], removed = [], undo = [];
  for (const target of [window, document]) {
    const add = target.addEventListener, remove = target.removeEventListener;
    target.addEventListener = function (type, fn, opt) { if (mine.includes(type)) added.push([target, type, fn]); return add.call(this, type, fn, opt); };
    target.removeEventListener = function (type, fn, opt) { if (mine.includes(type)) removed.push([target, type, fn]); return remove.call(this, type, fn, opt); };
    undo.push(() => { target.addEventListener = add; target.removeEventListener = remove; });
  }
  const panel = chair.mount(body, {chair: oc.session_id, events: 'oc', split: true});
  panel.setChair(oc.session_id, 'oc'); await wait(500);
  const conv = body.querySelector('[data-conversation]'), act = body.querySelector('[data-activity]');
  const st = document.createElement('style'); st.textContent = '.tx .ln{content-visibility:visible !important}'; document.head.append(st);
  const header = (id) => body.querySelector('[data-id="' + id + '"] .t')?.textContent.replace(/\\s+/g, ' ').trim();
  const out = {};

  // P54-42: the header line, per kind of sender
  out.stamped = header('room:1711660');
  out.owner = header('room:1711661');
  out.unstamped = header('room:1711662');
  // the page's own zone, read from the room-zone meta the way the daemon serves it (a static server has none: UTC); the label is "ET" for New York, else the zone's name
  const zone = document.querySelector('meta[name="room-zone"]')?.content || 'UTC', zoneLabel = zone === 'America/New_York' ? 'ET' : zone;
  const time = (iso) => new Intl.DateTimeFormat('en-GB', {timeZone: zone, hour: '2-digit', minute: '2-digit', hourCycle: 'h23'}).format(new Date(iso)) + ' ' + zoneLabel;
  const stampedOk = out.stamped === time('2026-12-20T05:50:24Z') + '|Turn: 12|Generation: 5|Message #: 1711660';
  const ownerOk = out.owner ===time('2026-12-20T05:51:00Z') + '|Message #: 1711661';
  const unstampedOk = out.unstamped === time('2026-12-20T05:52:00Z') + '|Message #: 1711662';

  // P54-43: two lanes that scroll, each scrolled up
  for (let i = 0; i < 80; i++) { const d = document.createElement('div'); d.className = 'ln'; d.textContent = 'activity ' + i; d.style.minHeight = '24px'; act.appendChild(d); }
  await wait(100);
  const gap = (el) => el.scrollHeight - el.scrollTop - el.clientHeight;
  const scrollable = conv.scrollHeight > conv.clientHeight + 200 && act.scrollHeight > act.clientHeight + 200;
  const up = async () => { conv.scrollTop = 200; act.scrollTop = 100; await wait(150); return gap(conv) > 100 && gap(act) > 100; };
  out.controlUp = await up();
  await wait(250);
  out.controlStays = gap(conv) > 100 && gap(act) > 100;           // no event, no snap: the pin below can fail
  const fire = async (name, el) => { if (!(await up())) return 'could not scroll up'; (el || window).dispatchEvent(new Event(name)); await wait(250); return gap(conv) < 5 && gap(act) < 5; };
  out.resize = await fire('resize');
  out.focus = await fire('focus');
  out.visible = await fire('visibilitychange', document);
  out.burst = await (async () => { await up(); window.dispatchEvent(new Event('resize')); window.dispatchEvent(new Event('focus')); document.dispatchEvent(new Event('visibilitychange')); await wait(250); return gap(conv) < 5 && gap(act) < 5; })();

  // dispose removes every one of the page-level listeners the panel added (the snap's three at least), and a later event throws nothing
  const snapAdded = added.filter(([t, type]) => (t === window && (type === 'resize' || type === 'focus')) || (t === document && type === 'visibilitychange'));
  panel.dispose();
  const left = snapAdded.filter(([t, type, fn]) => !removed.some(([t2, type2, fn2]) => t2 === t && type2 === type && fn2 === fn));
  out.added = added.length; out.left = left.length;
  window.dispatchEvent(new Event('resize')); window.dispatchEvent(new Event('focus')); document.dispatchEvent(new Event('visibilitychange')); await wait(250);
  out.disposedClean = snapAdded.length >= 3 && left.length === 0;

  for (const fn of undo) fn();
  wrap.remove(); api.get = oldGet; room.state.roster = oldRoster;
  const checks = {stampedOk, ownerOk, unstampedOk, scrollable, controlUp: out.controlUp, controlStays: out.controlStays,
                  resize: out.resize === true, focus: out.focus === true, visible: out.visible === true, burst: out.burst, disposedClean: out.disposedClean};
  return {ok: Object.values(checks).every(Boolean), checks, out};
})()`});
const value = result.result?.value ?? result;
if (!value?.checks) console.log(`NO CHECKS :: raw evaluate result ${JSON.stringify(result)}`);
console.log(`${value.ok && !errors.length ? "PASS" : "FAIL"} conversation header and snap :: ${JSON.stringify({...value, errors})}`);
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`); ws.close();
setTimeout(() => process.exit(value.ok && !errors.length ? 0 : 1), 300);
