// P23-67(a): a chair pane's Conversation lane keeps the newest 300 rows against LIVE appends (chair.js MAX_CONVERSATION).
// The OC pane paged from /api/conversation re-points "load older" at the oldest row it kept, so what was trimmed is one click
// away; the page that click loads is kept (the cap rises to what the reader now holds); a one-scroll pane says how many went and
// leaves its activity rows to the activity cap. Transcript, stream and conversation reads are intercepted in the page.
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: conversation cap pin requires fixtures=1");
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

  // ---- the OC pane, paged from the route ----
  const ocRow = {arc, chair: 'oc', instance: 'oc', session_id: 'cap-oc-session', generation: 1, role: 'OC', seat: 'OC', declared: true, origin: 'room'};
  const ev = (n) => ({id: 'room:' + n, seq: n, arc, from: n % 2 ? 'jake' : 'oc', to: [n % 2 ? 'oc' : 'jake'], kind: 'say', body: 'msg ' + n, meta: {}, ts: '2026-10-23T12:00:00Z'});
  const hist = []; for (let n = 1000; n < 1900; n++) hist.push(ev(n));
  const identity = {arc, seat: 'OC', chair: 'oc'}, calls = [];
  api.get = async (path) => {
    if (path.startsWith('/api/conversation?')) {
      const q = new URL(path, location.origin).searchParams, before = q.get('before'); calls.push(before || '');
      const cut = before ? Number(before.slice(5)) : Infinity, older = hist.filter((e) => e.seq < cut), page = older.slice(-Number(q.get('limit') || 50));
      return {identity, events: page, older_before: older.length > page.length ? page[0].id : null, more: older.length > page.length};
    }
    if (path.startsWith('/api/chair/')) throw new Error('fixture transcript unavailable');
    return oldGet(path);
  };
  room.state.roster = [ocRow];
  const body = document.createElement('div'); body.style.cssText = 'height:500px;display:flex;flex-direction:column'; document.body.appendChild(body);
  const panel = chair.mount(body, {chair: ocRow.session_id, events: 'oc', split: true});
  panel.setChair(ocRow.session_id, 'oc'); await wait(300);
  const conv = () => body.querySelector('[data-conversation]');
  const rows = () => [...conv().querySelectorAll(':scope > .ln')];
  const ids = () => rows().map((r) => r.dataset.id);
  const opened = rows().length === 200 && ids()[0] === 'room:1700';
  for (let n = 2000; n < 2400; n++) { const e = ev(n); hist.push(e); room.emit('append', e); }
  await wait(300);
  const capped = rows().length === 300 && ids()[0] === 'room:2100' && ids().at(-1) === 'room:2399'
    || {n: rows().length, first: ids()[0], last: ids().at(-1)};
  const pointer = !!conv().querySelector('[data-load-older]') || 'no load older button after the trim';
  conv().querySelector('[data-load-older]').click(); await wait(300);
  const askedFor = calls.at(-1) === 'room:2100' || {calls};
  const trimmedReachable = ids().includes('room:2000') && ids().includes('room:2099') && ids().includes('room:1800') && rows().length === 500
    || {n: rows().length, has2000: ids().includes('room:2000'), first: ids()[0]};
  const e2 = ev(2400); hist.push(e2); room.emit('append', e2); await wait(200);
  const keptAfterLoad = rows().length === 501 && ids().includes('room:1800') || {n: rows().length};
  panel.stop(); body.remove();

  // ---- a one-scroll pane (a role tile): no pager, so a note says how many went ----
  const reply = (n) => ({n, type: 'assistant', role: 'assistant', ts: '2026-10-23T12:00:00Z', text: 'reply ' + n});
  const tool = (n) => ({n, type: 'assistant', role: 'assistant', ts: '2026-10-23T12:00:00Z', text: '[tool_use Read] {"file_path": "C:/x/f' + n + '.py"}'});
  const lines = []; for (let n = 0; n < 50; n++) lines.push(reply(n));
  api.get = async (path) => {
    const m = path.match(/^\\/api\\/chair\\/(cap9)\\/transcript\\?since=(\\d+)&limit=(\\d+)/);
    if (m) { const since = Number(m[2]), cursor = Math.min(lines.length, since + Number(m[3])); return {chair: 'cap9', lines: lines.slice(since, cursor), cursor, total: lines.length}; }
    return oldGet(path);
  };
  room.state.roster = [...oldRoster, {chair: 'cap9', instance: 'cap9', arc, origin: 'room'}];
  const tile = document.createElement('div'); tile.style.cssText = 'height:400px;display:flex;flex-direction:column'; document.body.appendChild(tile);
  const tilePanel = chair.mount(tile, {chair: 'cap9', compact: true}); tilePanel.setChair('cap9'); await wait(400);
  for (let n = 50; n < 700; n++) lines.push(n % 7 === 0 ? tool(n) : reply(n));
  await wait(3000);
  const box = tile.querySelector('[data-conversation]');
  const replies = [...box.querySelectorAll(':scope > .ln.assistant:not([data-lane="activity"])')];
  const tools = box.querySelectorAll(':scope > [data-lane="activity"]').length;
  const tileRows = replies.length === 300 && /reply 699/.test(replies.at(-1).textContent) && tools > 0 && tools < 600
    || {n: replies.length, tools, last: replies.at(-1)?.textContent};
  const tileNote = /^\\d+ older conversation lines trimmed$/.test(box.querySelector(':scope > [data-conv-trimmed]')?.textContent || '')
    || box.querySelector('[data-conv-trimmed]')?.textContent;
  const noPager = !box.querySelector('[data-load-older]');
  tilePanel.stop(); tile.remove();
  api.get = oldGet; room.state.roster = oldRoster;
  return {opened, capped, pointer, askedFor, trimmedReachable, keptAfterLoad, tileRows, tileNote, noPager};
})()`});
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });
if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
const got = result.result.value, ok = Object.values(got || {}).every((v) => v === true) && !errors.length;
console.log(`${ok ? "PASS" : "FAIL"} conversation lane cap :: ${JSON.stringify(got)}`);
if (errors.length) console.error(errors.join("\n"));
process.exitCode = ok ? 0 : 1;
