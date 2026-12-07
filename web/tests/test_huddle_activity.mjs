// The Huddle's left lane (oc g162, room:147002): ticked chairs' activity merged by time, striped by chair. Transcript
// reads are intercepted in the page; nothing here reads a live chair.
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: huddle activity pin requires fixtures=1");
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
await send("Page.navigate", {url: base}); await sleep(1800);
const result = await send("Runtime.evaluate", {awaitPromise: true, returnByValue: true, expression: `(async () => {
  const {room, api, chairColor} = await import('/web/room.js');
  const lane = await import('/web/panels/huddle-activity.js?fresh=' + Date.now());   // never a cached copy of the bytes under test
  const oldGet = api.get, oldRoster = room.state.roster;
  const at = (s) => '2026-10-01T11:00:0' + s + 'Z';
  const transcripts = {
    ha: [{n: 1, type: 'assistant', role: 'assistant', ts: at(1), text: 'alpha first'},
         {n: 2, type: 'user', role: 'user', ts: at(2), text: 'a direct conversation line'},
         {n: 3, type: 'assistant', role: 'assistant', ts: at(5), text: '[tool_use Read] {"file_path": "C:/x/alpha.py"}'}],
    hb: [{n: 1, type: 'assistant', role: 'assistant', ts: at(3), text: 'bravo middle'}],
  };
  const reads = [];
  api.get = async (path) => {
    const m = path.match(/^\\/api\\/chair\\/([^/]+)\\/transcript\\?since=(\\d+)/);
    if (!m) return oldGet(path);
    reads.push(m[1]);
    const lines = transcripts[m[1]];
    if (!lines) throw new Error('no transcript for ' + m[1]);
    const since = Number(m[2]);
    return {chair: m[1], lines: lines.slice(since), cursor: lines.length, total: lines.length};
  };
  room.state.roster = [{chair: 'hc', instance: 'hc', origin: 'room', vendor: 'codex'}];
  const el = document.createElement('div'); document.body.appendChild(el);
  const view = lane.mountHuddleActivity(el, {arc: 'HARNESS_tsar'});
  const emptyFirst = !!el.querySelector('.empty');
  view.setMembers(['ha', 'hb', 'hx', 'hc']);
  await new Promise((resolve) => setTimeout(resolve, 200));
  const rows = [...el.children].map((n) => ({chair: n.dataset.chair, text: n.textContent.replace(/\\s+/g, ' ').trim(), stripe: n.style.borderLeft}));
  const work = rows.filter((r) => !/no activity stream/.test(r.text));
  const merged = work.map((r) => r.chair).join(',') === 'ha,hb,ha' && /alpha first/.test(work[0].text)
    && /bravo middle/.test(work[1].text) && /Read · alpha\\.py/.test(work[2].text);
  const conversationLeftOut = !rows.some((r) => /direct conversation/.test(r.text));
  const probe = document.createElement('div'); probe.style.borderLeft = '3px solid ' + chairColor('ha');
  const striped = rows.every((r) => r.chair && r.stripe) && work[0].stripe === probe.style.borderLeft;
  const noStream = rows.some((r) => r.chair === 'hx' && /no activity stream: no transcript for hx/.test(r.text))
    && rows.some((r) => r.chair === 'hc' && /Codex chair has no transcript/.test(r.text)) && !reads.includes('hc');
  view.setMembers(['hb']);
  const narrowed = [...el.children].every((n) => n.dataset.chair === 'hb') && el.children.length === 1;
  view.setMembers([]);
  const emptyAgain = !!el.querySelector('.empty');
  view.destroy();
  const destroyed = el.children.length === 0;
  const times = lane.lineTime({ts: at(3)}) === Date.parse(at(3)) && lane.lineTime({timestamp: at(4)}) === Date.parse(at(4))
    && Math.abs(lane.lineTime('not json') - Date.now()) < 1000;
  el.remove(); api.get = oldGet; room.state.roster = oldRoster;
  return {emptyFirst, merged, conversationLeftOut, striped, noStream, narrowed, emptyAgain, destroyed, times};
})()`});
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });
if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
const got = result.result.value, ok = Object.values(got || {}).every(Boolean) && !errors.length;
console.log(`${ok ? "PASS" : "FAIL"} huddle activity lane :: ${JSON.stringify(got)}`);
if (errors.length) console.error(errors.join("\n"));
process.exitCode = ok ? 0 : 1;
