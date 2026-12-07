// P20-9 (owner room:957046): a view hop (display:none, then shown) must give the Conversation back its place. Chrome fixtures do not
// reset the box on their own (the live reset is measured by test_conversation_place.mjs), so this STANDS IN for the reset: on re-show
// it sets scrollTop = 0 one step after the box regains size. Red without chair.js's place observer, green with it.
// Fixtures only; /api/conversation is held in the page.
// Run: node web/tests/run_page.mjs test_conversation_hide_show.mjs "http://127.0.0.1:<port>/web/index.html?fixtures=1"
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: conversation hide/show pin requires fixtures=1");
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
  const frame = () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  const {room, api} = await import('/web/room.js');
  const chair = await import('/web/panels/chair.js');
  const oldGet = api.get, oldRoster = room.state.roster, arc = room.arc || 'HARNESS_tsar';
  const oc = {arc, chair: 'oc', instance: 'oc', session_id: 'oc-session', generation: 1, role: 'OC', seat: 'OC', declared: true, origin: 'room'};
  const ev = (n) => ({id: 'room:' + n, seq: n, arc, from: 'oc', to: ['jake'], kind: 'say', body: 'row ' + n + ' ' + 'text '.repeat(30), meta: {}, ts: '2026-10-23T12:00:00Z'});
  api.get = async (path) => {
    if (path.startsWith('/api/conversation?')) return {identity: {arc, seat: 'OC', chair: 'oc'}, events: Array.from({length: 120}, (_, i) => ev(1000 + i)), older_before: null, more: false};
    if (path.startsWith('/api/chair/')) throw new Error('fixture transcript unavailable');
    return oldGet(path);
  };
  room.state.roster = [oc];
  const wrap = document.createElement('div'); wrap.style.cssText = 'position:fixed;inset:0;z-index:99999;background:#000'; document.body.appendChild(wrap);
  const body = document.createElement('div'); body.style.cssText = 'height:360px;display:flex;flex-direction:column'; wrap.appendChild(body);
  const panel = chair.mount(body, {chair: oc.session_id, events: 'oc', split: true});
  panel.setChair(oc.session_id, 'oc'); await wait(400);
  const conv = body.querySelector('[data-conversation]');
  // content-visibility:auto rows re-measure as they render and move scrollTop on their own; this test is about the place, not that
  const st = document.createElement('style'); st.textContent = '.tx .ln{content-visibility:visible !important}'; document.head.append(st); await wait(100);
  const gap = () => conv.scrollHeight - conv.scrollTop - conv.clientHeight;
  const near = (a, b) => Math.abs(a - b) <= 3;
  const firstRow = () => Array.from(conv.children).find((k) => k.offsetTop + k.offsetHeight > conv.scrollTop);
  const scrolls = conv.scrollHeight > conv.clientHeight + 500;
  // hide, let the zero-size callback run, show, then the stand-in reset
  const hop = async (resetAfter = true, hiddenScroll = false) => {
    wrap.style.display = 'none'; await frame();
    if (hiddenScroll) conv.dispatchEvent(new Event('scroll'));
    wrap.style.display = ''; if (resetAfter) conv.scrollTop = 0;
    await frame(); await frame();
  };
  const out = {};
  // up: a place mid-box survives the hop
  conv.scrollTop = 900; await frame(); await frame(); const at = conv.scrollTop;
  await hop(); out.upKept = near(conv.scrollTop, at); out.up = [at, conv.scrollTop];
  // up, then an append lands after the return: the reader is not pulled to the tail
  room.emit('append', ev(5000)); await wait(150); out.upNotPinned = gap() > 80;
  // tail: following survives the hop
  conv.scrollTop = conv.scrollHeight; await frame(); await frame();
  await hop(); out.tailKept = gap() < 5;
  // rapid scroll, then the hop with no frame between: the same first visible row comes back
  conv.scrollTop = 1500; conv.dispatchEvent(new Event('scroll')); const rapidRow = firstRow();
  await hop(); out.rapidRowKept = firstRow() === rapidRow;
  // a scroll event fired while hidden does not overwrite the place
  conv.scrollTop = 700; await frame(); await frame(); const hiddenRow = firstRow();
  await hop(true, true); out.hiddenScrollIgnored = firstRow() === hiddenRow;

  // a width change (the window resized): rows rewrap taller. A reader at the tail stays at the tail; one scrolled up is not pulled down
  conv.scrollTop = conv.scrollHeight; await frame(); await frame();
  body.style.width = '420px'; await frame(); await frame(); await frame(); out.resizeTailKept = gap() < 5; out.resizeTail = Math.round(gap());
  body.style.width = ''; await frame(); await frame(); await frame();
  conv.scrollTop = 900; await frame(); await frame();
  body.style.width = '420px'; await frame(); await frame(); await frame(); out.resizeUpNotPinned = gap() > 80; out.resizeUp = Math.round(gap());
  body.style.width = '';

  panel.stop(); wrap.remove(); api.get = oldGet; room.state.roster = oldRoster;
  const checks = {scrolls, upKept: out.upKept, upNotPinned: out.upNotPinned, tailKept: out.tailKept, rapidRowKept: out.rapidRowKept, hiddenScrollIgnored: out.hiddenScrollIgnored, resizeTailKept: out.resizeTailKept, resizeUpNotPinned: out.resizeUpNotPinned};
  return {ok: Object.values(checks).every(Boolean), checks, out};
})()`});
const value = result.result?.value ?? result;
console.log(`${value.ok && !errors.length ? "PASS" : "FAIL"} conversation hide/show :: ${JSON.stringify({...value, errors})}`);
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`); ws.close();
setTimeout(() => process.exit(value.ok && !errors.length ? 0 : 1), 300);
