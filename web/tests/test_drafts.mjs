// Phase 14, unsent drafts survive a restart: the REAL chair composer and the REAL Desk panel, a real page reload between
// typing and looking, then the send echoes. Fixture bytes only (fixtures=1); every send is intercepted in the page.
//   node web/tests/test_drafts.mjs [url] [cdp port]
import {CDP_PORT} from "./cdp_port.mjs";

const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: the drafts pin requires fixtures=1");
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
const run = async (expression) => {
  const out = await send("Runtime.evaluate", {awaitPromise: true, returnByValue: true, expression});
  if (out.exceptionDetails) throw new Error(out.exceptionDetails.exception?.description || out.exceptionDetails.text);
  return out.result.value;
};

// Shared by both phases: two room chairs, one open Desk ask, api stubs that record what would have been sent.
const rig = `
  const {room, api} = await import('/web/room.js');
  const drafts = await import('/web/panels/drafts.js');
  const chairPanel = await import('/web/panels/chair.js');
  const deskPanel = await import('/web/panels/desk.js');
  const arc = room.arc || 'HARNESS_tsar';
  const chairA = {arc, chair: 'draft-a', instance: 'draft-a', session_id: 'sess-a', origin: 'room', declared: true};
  const chairB = {arc, chair: 'draft-b', instance: 'draft-b', session_id: 'sess-b', origin: 'room', declared: true};
  const ask = {ask: 'room:draft-ask', arc, file: 'draft.md', from: 'oc', written_at: new Date().toISOString(), age_s: 5,
               items: [{tag: 'D1', text: 'ship it?', state: 'open'}]};
  const keyA = drafts.chairKey(arc, 'draft-a'), keyB = drafts.chairKey(arc, 'draft-b'), keyD = drafts.deskKey(arc, ask.ask, 'D1');
  const old = {roster: room.state.roster, get: api.get, post: api.post};
  room.state.roster = [chairA, chairB];
  api.get = async (path) => path.startsWith('/api/chair/') ? {lines: [], cursor: 0, total: 0} : {messages: [], events: []};
  const posts = []; let answer = (path, payload) => path === '/api/say' ? {seq: posts.length, kind: payload.kind, to: [payload.chair]} : {answered: ['room:1'], filename: 'x.md'};
  api.post = async (path, payload) => { posts.push({path, payload}); return answer(path, payload); };
  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const chairBody = document.createElement('div'), deskBody = document.createElement('div'); document.body.append(chairBody, deskBody);
  const panel = chairPanel.mount(chairBody, {chair: chairA.session_id});
  deskPanel.mount(deskBody);
  const box = chairBody.querySelector('[data-msg]'), sendBtn = chairBody.querySelector('[data-send]');
  const typeInto = (el, text) => { el.value = text; el.dispatchEvent(new Event('input', {bubbles: true})); };
  const deskText = () => deskBody.querySelector('input[data-text]');
  const finish = () => { panel.stop(); chairBody.remove(); deskBody.remove(); api.get = old.get; api.post = old.post; room.state.roster = old.roster; };
`;

await send("Runtime.enable");
await send("Page.navigate", {url: base}); await sleep(1800);
const typed = await run(`(async () => { ${rig}
  for (const k of [keyA, keyB, keyD]) drafts.put(k, null);
  panel.setChair(chairA.session_id); room.emit('desk', [ask]); await wait(50);
  typeInto(box, 'draft for A');
  panel.setChair(chairB.session_id);
  const bStartsEmpty = box.value === '';
  typeInto(box, 'draft for B');
  panel.setChair(chairA.session_id);
  const aComesBack = box.value === 'draft for A';
  typeInto(deskText(), 'desk reply');
  const stored = drafts.get(keyA) === 'draft for A' && drafts.get(keyB) === 'draft for B' && drafts.get(keyD)?.text === 'desk reply';
  finish();
  return {bStartsEmpty, aComesBack, stored};
})()`);

await send("Page.navigate", {url: base}); await sleep(1800);     // the reload a landing causes
const after = await run(`(async () => { ${rig}
  const restoredBefore = drafts.get(keyA) === 'draft for A';
  panel.setChair(chairA.session_id); room.emit('desk', [ask]); await wait(50);
  const chairRestored = box.value === 'draft for A';
  const deskRestored = deskText()?.value === 'desk reply';
  const out = {restoredBefore, chairRestored, deskRestored};

  // a failed send and a send whose echo has no seq both keep the draft, in the store and in the box
  answer = () => { throw new Error('boom'); };
  sendBtn.click(); await wait(60);
  out.failedKeeps = box.value === 'draft for A' && drafts.get(keyA) === 'draft for A';
  answer = () => ({seq: null, kind: 'say', to: ['draft-a']});
  sendBtn.click(); await wait(60);
  out.mismatchKeeps = box.value === 'draft for A' && drafts.get(keyA) === 'draft for A';

  // a delayed echo for A lands after the owner switched to B: it clears A's draft, and never B's box or B's draft
  let release; answer = (path, payload) => new Promise((resolve) => { release = () => resolve({seq: 9, kind: payload.kind, to: [payload.chair]}); });
  sendBtn.click(); await wait(30);
  panel.setChair(chairB.session_id);
  out.switchedToB = box.value === 'draft for B';
  release(); await wait(60);
  out.delayedSpares = box.value === 'draft for B' && drafts.get(keyB) === 'draft for B' && drafts.get(keyA) === null;

  // a line typed for A while its send was in flight survives that send's echo
  panel.setChair(chairA.session_id);
  out.aEmpty = box.value === '';
  typeInto(box, 'first'); answer = (path, payload) => new Promise((resolve) => { release = () => resolve({seq: 10, kind: payload.kind, to: [payload.chair]}); });
  sendBtn.click(); await wait(30);
  typeInto(box, 'first and more'); release(); await wait(60);
  out.newerSurvives = drafts.get(keyA) === 'first and more' && box.value === 'first and more';

  // the Desk: an echo that recorded the wrong count keeps the reply, a matching echo clears it
  const deskSend = deskBody.querySelector('[data-send]');
  answer = () => ({answered: [], filename: 'x.md'});
  deskSend.click(); await wait(60);
  out.deskKeeps = drafts.get(keyD)?.text === 'desk reply';
  answer = () => ({answered: ['room:2'], filename: 'x.md'});
  deskSend.click(); await wait(60);
  out.deskClears = drafts.get(keyD) === null;

  // storage that refuses writes leaves the text in the box
  const realSet = Storage.prototype.setItem; Storage.prototype.setItem = () => { throw new Error('quota'); };
  typeInto(box, 'kept in the box');
  Storage.prototype.setItem = realSet;
  out.failSoft = box.value === 'kept in the box';

  for (const k of [keyA, keyB, keyD]) drafts.put(k, null);
  finish();
  return out;
})()`);
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });

const got = {...typed, ...after}, ok = Object.values(got).every(Boolean) && !errors.length;
console.log(`${ok ? "PASS" : "FAIL"} unsent drafts pin :: ${JSON.stringify(got)}`);
if (errors.length) console.error(errors.join("\n"));
process.exitCode = ok ? 0 : 1;
