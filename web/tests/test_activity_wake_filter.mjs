// The room's exact inbox doorbell is transport noise, not chair activity.
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: wake-filter test requires fixtures=1");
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
await send("Page.navigate", {url: base}); await sleep(2500);
const result = await send("Runtime.evaluate", {awaitPromise: true, returnByValue: true, expression: `(async () => {
  const {room, api} = await import('/web/room.js');
  const chair = await import('/web/panels/chair.js');
  const originalGet = api.get, originalRoster = room.state.roster;
  const wake = '#room: 3 new, below. (Nothing below? Call mcp__room__inbox.)';
  const real = '#room: 3 new, below. (Nothing below? Call mcp__room__inbox.) This is a real message.';
  const row = {arc: room.arc || 'HARNESS_tsar', chair: 'wake-test', instance: 'wake-test', session_id: 'wake-test-session', declared: true, origin: 'room'};
  const event = (id, body) => ({id: 'room:' + id, seq: id, arc: row.arc, from: row.chair, to: ['room'], kind: 'say', body, ts: '2026-09-25T12:00:00Z'});
  const history = [event(1, wake), event(2, real), event(3, 'ordinary chair activity')];
  let transcriptReads = 0;
  api.get = async (path) => {
    if (path.startsWith('/api/chair/')) { transcriptReads++; throw new Error('fixture transcript unavailable'); }
    if (path.startsWith('/api/stream?from=')) return {events: history};
    if (path.startsWith('/api/stream?arc=')) return {events: [], more: false};
    return originalGet(path);
  };
  room.state.roster = [row];
  const body = document.createElement('div'); document.body.appendChild(body);
  const panel = chair.mount(body, {chair: row.session_id, events: row.chair, split: true});
  panel.setChair(row.session_id, row.chair);
  await new Promise((resolve) => setTimeout(resolve, 180));
  const initial = body.querySelector('[data-activity]').textContent;
  const initialCorrect = initial.includes(real) && initial.includes('ordinary chair activity')
    && !body.querySelector('[data-activity] [data-id="room:1"]')
    && !!body.querySelector('[data-activity] [data-id="room:2"]');
  room.emit('append', event(4, wake));
  room.emit('append', event(5, '#room: real work update'));
  const live = body.querySelector('[data-activity]').textContent;
  const liveCorrect = !body.querySelector('[data-activity] [data-id="room:4"]') && live.includes('#room: real work update');
  const transcriptCorrect = chair.renderLine({type: 'user', role: 'user', text: wake}).length === 0
    && chair.renderLine({type: 'user', role: 'user', text: real}).length === 1
    && chair.renderLine({type: 'user', message: {role: 'user', content: [{type: 'text', text: wake}]}}).length === 0
    && chair.renderLine({type: 'user', message: {role: 'user', content: [{type: 'text', text: real}]}}).length === 1;
  const sourcePreserved = history.length === 3 && history[0].body === wake && history[1].body === real;
  panel.stop(); body.remove(); api.get = originalGet; room.state.roster = originalRoster;
  return {initialCorrect, liveCorrect, transcriptCorrect, sourcePreserved, transcriptReads: transcriptReads > 0};
})()`});
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });
if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
const got = result.result.value, ok = Object.values(got || {}).every(Boolean) && !errors.length;
console.log(`${ok ? "PASS" : "FAIL"} exact room wake filter :: ${JSON.stringify(got)}`);
if (errors.length) console.error(errors.join("\n"));
process.exitCode = ok ? 0 : 1;
