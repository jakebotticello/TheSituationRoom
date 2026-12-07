// Composer target pin (orch#2 / P22-6): the Conversation lane's Orchestrator | Broadcast select, on fixture bytes.
// Sends are intercepted in the page; no live chair or arc receives a message.
import {CDP_PORT} from "./cdp_port.mjs";

const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: composer target pin requires fixtures=1");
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
  const {room, api} = await import('/web/room.js');
  const {mount} = await import('/web/panels/chair.js');
  const oldRoster = room.state.roster, oldArcs = room.state.arcs, oldGet = api.get, oldPost = api.post, oldArc = room.arc;
  const arc = room.arc || 'HARNESS_tsar'; room.arc = arc;
  const oc = {arc, chair: 'oc', instance: 'oc', role: 'OC', session_id: 'oc-session', origin: 'room', declared: true};
  const eng = {arc, chair: 'engi', instance: 'engi', role: 'ENG', session_id: 'eng-session', origin: 'room', declared: true};
  room.state.roster = [oc, eng];
  room.state.arcs = [{arc, supersede_target: 'from_jake_to_all_001.md'}];
  api.get = async (path) => path.startsWith('/api/chair/') ? {lines: [], cursor: 0, total: 0} : {messages: [], events: [], arcs: [{arc, supersede_target: 'from_jake_to_all_002.md'}]};
  const posts = [];
  let reply = (path, payload) => path === '/api/broadcast' ? {room: arc, seq: 5, supersedes: payload.supersedes ? 'from_jake_to_all_001.md' : undefined} : {seq: 1, kind: payload.kind, to: [payload.chair]};
  api.post = async (path, payload) => { posts.push({path, payload}); return reply(path, payload); };
  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const body = document.createElement('div'); document.body.append(body);
  const panel = mount(body, {chair: oc.session_id, split: true}); panel.setChair(oc.session_id);
  const c = body.querySelector('[data-say]'), q = (s) => c.querySelector(s), input = q('[data-msg]'), select = q('[data-target]');
  const pick = (value) => { select.value = value; select.dispatchEvent(new Event('change', {bubbles: true})); };
  const flagsShown = () => !q('[data-bc-flags]').hidden;
  const labelOc = select.options[0].textContent === 'Orchestrator' && select.value === 'route' && !select.hidden && !flagsShown();
  panel.setChair(eng.session_id); await wait(30);
  const labelEng = select.options[0].textContent === 'engi';
  panel.setChair(oc.session_id); await wait(30);
  pick('broadcast');
  const flagsAppear = flagsShown() && q('[data-order]').disabled && q('[data-attachwrap]').disabled && !q('[data-bc-supersedes]').disabled;
  input.value = 'visible text'; input.dispatchEvent(new Event('input', {bubbles: true}));
  const file = new File(['x'], 'notes.txt', {type: 'text/plain'});
  const paste = new Event('paste', {bubbles: true, cancelable: true});
  Object.defineProperty(paste, 'clipboardData', {value: {files: [file]}});
  input.dispatchEvent(paste);
  const drop = new Event('drop', {bubbles: true, cancelable: true});
  Object.defineProperty(drop, 'dataTransfer', {value: {files: [file]}});
  c.dispatchEvent(drop);
  const filesBlocked = paste.defaultPrevented && drop.defaultPrevented && q('[data-files]').hidden && /no files/.test(q('.result').textContent);
  // Files queued on the bound route, then Broadcast: the send is refused and the file stays visible.
  pick('route');
  const route = new Event('paste', {bubbles: true, cancelable: true});
  Object.defineProperty(route, 'clipboardData', {value: {files: [file]}});
  input.dispatchEvent(route);
  pick('broadcast');
  q('[data-send]').click(); await wait(40);
  const queuedRefused = posts.length === 0 && /remove the 1 attached file/.test(q('.result').textContent) && q('.result').classList.contains('bad')
    && !q('[data-files]').hidden && input.value === 'visible text';
  q('[data-files] button').click();
  q('[data-bc-priority]').click(); q('[data-bc-supersedes]').click();
  q('[data-send]').click(); await wait(60);
  const p = posts[0];
  const sentDetail = {posts: posts.length, payload: p && p.payload, path: p && p.path, text: q('.result').textContent, cls: q('.result').className, value: input.value};
  const sent = posts.length === 1 && p.path === '/api/broadcast' && p.payload.arc === arc && p.payload.target === 'all' && p.payload.kind === 'priority'
    && p.payload.body === 'visible text' && p.payload.supersedes === true && !('attachments' in p.payload)
    && /^Sent as [^ ]+ #5$/.test(q('.result').textContent) && !q('.result').classList.contains('bad') && input.value === '';
  const resetAfterSend = select.value === 'route' && !flagsShown() && !q('[data-bc-priority]').checked && !q('[data-bc-supersedes]').checked;
  // The target follows the chair: changing the bound chair while Broadcast is chosen puts it back on the route.
  pick('broadcast'); panel.setChair(eng.session_id); await wait(30);
  const resetOnChair = select.value === 'route' && /target reset/.test(q('.result').textContent);
  panel.setChair(oc.session_id); await wait(30);
  // The target follows the arc too (orch F3): the chair is unchanged, the arc is not, and a broadcast's destructive intent must not
  // carry over to the other arc's supersede target. Checked on the OC-bound route and on an ENG-bound one (no OC), before any send.
  const arcReset = async () => {
    pick('broadcast'); q('[data-bc-priority]').click(); q('[data-bc-supersedes]').click();
    const before = posts.length;
    room.arc = 'OTHER_arc'; room.emit('state', room.state); await wait(30);
    const out = select.value === 'route' && !flagsShown() && !q('[data-bc-priority]').checked && !q('[data-bc-supersedes]').checked
      && /arc changed/.test(q('.result').textContent) && posts.length === before;
    room.arc = arc; room.emit('state', room.state); await wait(30);
    return out;
  };
  const resetOnArcOc = await arcReset();
  panel.setChair(eng.session_id); await wait(30);
  const resetOnArcEng = await arcReset();
  panel.setChair(oc.session_id); await wait(30);
  // A supersede the daemon did not echo is loud, and the text is still gone.
  pick('broadcast'); q('[data-bc-supersedes]').click();
  reply = () => ({room: arc, seq: 6}); input.value = 'second'; input.dispatchEvent(new Event('input', {bubbles: true}));
  q('[data-send]').click(); await wait(60);
  const noEcho = /supersede was not recorded/.test(q('.result').textContent) && q('.result').classList.contains('bad') && input.value === '';
  // A fresh mount starts on the bound route.
  panel.stop(); body.remove();
  const body2 = document.createElement('div'); document.body.append(body2);
  const panel2 = mount(body2, {chair: oc.session_id, split: true}); panel2.setChair(oc.session_id);
  const freshDefault = body2.querySelector('[data-target]').value === 'route';
  panel2.stop(); body2.remove();
  const plain = document.createElement('div'); document.body.append(plain);
  const panel3 = mount(plain, {chair: oc.session_id}); panel3.setChair(oc.session_id);
  const plainHasNoSelect = plain.querySelector('[data-target]').hidden;
  panel3.stop(); plain.remove();
  api.get = oldGet; api.post = oldPost; room.state.roster = oldRoster; room.state.arcs = oldArcs; room.arc = oldArc;
  return {sentDetail, labelOc, labelEng, flagsAppear, filesBlocked, queuedRefused, sent, resetAfterSend, resetOnChair, resetOnArcOc, resetOnArcEng, noEcho, freshDefault, plainHasNoSelect};
})()`});
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });
if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
const got = result.result.value, ok = Object.values(got || {}).every(Boolean) && !errors.length;
console.log(`${ok ? "PASS" : "FAIL"} composer target pin :: ${JSON.stringify(got)}`);
if (errors.length) console.error(errors.join("\n"));
process.exitCode = ok ? 0 : 1;
