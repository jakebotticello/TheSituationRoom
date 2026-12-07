// P34 desk.js F5/F6 (qc_a 1140243/1140250): on the REAL Desk panel, (F5) an ask that arrives on an EMPTY Desk announces itself, the alert
// leaves when its card does, and asks that return after a daemon reset are not arrivals; (F6) ticking an action item shows done without
// writing it, so unticking takes it back and an explicit pick or a text draft survives the tick.
// Fixture bytes only (fixtures=1); every post is intercepted in the page.
//   node web/tests/test_desk_arrival.mjs [url] [cdp port]
import {CDP_PORT} from "./cdp_port.mjs";

const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: the arrival pin requires fixtures=1");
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

await send("Runtime.enable");
await send("Page.navigate", {url: base}); await sleep(1800);
const got = await run(`(async () => {
  const {room, api} = await import('/web/room.js');
  const deskPanel = await import('/web/panels/desk.js');
  const drafts = await import('/web/panels/drafts.js');
  const arc = room.arc || 'HARNESS_tsar';
  const mk = (id, items) => ({ask: id, id, arc, file: id + '.md', from: 'desk', written_at: new Date().toISOString(), age_s: 5, approvable: false, items});
  const item = (tag, text) => ({tag, text, state: 'open'});
  const old = {post: api.post}; const posts = [];
  api.post = async (path, payload) => { posts.push({path, payload}); return {answered: payload.answers.map((_, i) => 'room:' + (i + 1)), filename: null}; };
  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const panel = document.createElement('section'); panel.className = 'panel'; const body = document.createElement('div'); panel.append(body);
  document.body.append(panel);
  deskPanel.mount(body);
  const sec = (id) => body.querySelector('[data-ask="' + id + '"]'), sendBtn = () => body.querySelector('[data-send]');
  const fire = (el, type) => el.dispatchEvent(new Event(type, {bubbles: true}));
  const out = {};

  // F5: empty first paint, then an arrival
  room.emit('desk', []); await wait(80);
  room.emit('desk', [mk('room:first', [item('D1', 'first?')])]); await wait(80);
  out.askOnAnEmptyDeskPulses = !!sec('room:first')?.classList.contains('new') && panel.classList.contains('alert');
  // and the alert leaves with its card, instead of sticking for a card that is gone
  room.emit('desk', []); await wait(80);
  out.alertClearsWhenTheDeskEmpties = !panel.classList.contains('alert');
  // a daemon reset, then the asks that were already open: restored, not arrivals
  room.emit('reset'); await wait(40);
  room.emit('desk', [mk('room:back1', [item('D1', 'kept?')]), mk('room:back2', [item('D1', 'also kept?')])]); await wait(80);
  out.asksAfterAResetAreNotArrivals = !!sec('room:back1') && !!sec('room:back2') && !sec('room:back1').classList.contains('new') && !sec('room:back2').classList.contains('new')
    && !panel.classList.contains('alert');      // reset also forgets the earlier flash, so room:first's 8 s pulse is gone too
  // a genuinely new one after that still pulses
  room.emit('desk', [mk('room:back1', [item('D1', 'kept?')]), mk('room:back2', [item('D1', 'also kept?')]), mk('room:late', [item('D1', 'new one?')])]); await wait(80);
  out.aNewAskAfterTheResetPulses = !!sec('room:late')?.classList.contains('new');
  // and one that just flashed, then returns with the SAME id after another reset, is a restored ask, not an arrival
  room.emit('reset'); await wait(40);
  room.emit('desk', [mk('room:late', [item('D1', 'new one?')])]); await wait(80);
  out.aFlashedAskRestoredAfterAResetDoesNotPulse = !!sec('room:late') && !sec('room:late').classList.contains('new') && !panel.classList.contains('alert');

  // F6: tick then untick
  const keyOf = (id, tag) => drafts.deskKey(arc, id, tag);
  room.emit('desk', [mk('room:tick', [item('A1', 'do it')])]); await wait(80);
  let box = sec('room:tick').querySelector('[data-check]'), sel = sec('room:tick').querySelector('[data-disp]');
  box.checked = true; fire(box, 'change');
  out.tickShowsDoneAndCountsOne = sel.value === 'done' && sendBtn().textContent === 'Send 1 answer';
  box.checked = false; fire(box, 'change');
  out.untickTakesTheDoneBack = sel.value === '' && sendBtn().textContent === 'Send 0 answers' && sendBtn().disabled === true;
  drafts.put(keyOf('room:tick', 'A1'), null);
  // a ticked draft restored on a repaint marks exactly one option, done, never the placeholder beside it
  drafts.put(keyOf('room:ticked', 'A1'), {text: '', disp: '', checked: true});
  room.emit('desk', [mk('room:ticked', [item('A1', 'ticked before')])]); await wait(80);
  const tickedSel = sec('room:ticked').querySelector('[data-disp]');
  out.aTickedDraftMarksOneOptionDone = tickedSel.querySelectorAll('option[selected]').length === 1 && tickedSel.value === 'done';
  drafts.put(keyOf('room:ticked', 'A1'), null);

  // an explicit pick survives a tick and an untick
  room.emit('desk', [mk('room:pick', [item('A1', 'pick it')])]); await wait(80);
  box = sec('room:pick').querySelector('[data-check]'); sel = sec('room:pick').querySelector('[data-disp]');
  sel.value = 'deferred'; fire(sel, 'change');
  box.checked = true; fire(box, 'change'); box.checked = false; fire(box, 'change');
  posts.length = 0; sendBtn().click(); await wait(80);
  out.explicitPickSurvivesTickAndUntick = sel.value === 'deferred' && posts.length === 1
    && JSON.stringify(posts[0].payload.answers) === JSON.stringify([{tag: 'A1', disposition: 'deferred', text: ''}]);

  // ticking and then picking deferred sends deferred: the pick replaces the tick, and the box shows it
  room.emit('desk', [mk('room:swap', [item('A1', 'swap it')])]); await wait(80);
  box = sec('room:swap').querySelector('[data-check]'); sel = sec('room:swap').querySelector('[data-disp]');
  box.checked = true; fire(box, 'change'); sel.value = 'deferred'; fire(sel, 'change');
  posts.length = 0; const swapChecked = box.checked; sendBtn().click(); await wait(80);
  out.pickAfterATickReplacesIt = swapChecked === false && posts.length === 1
    && JSON.stringify(posts[0].payload.answers) === JSON.stringify([{tag: 'A1', disposition: 'deferred', text: ''}]);

  // a text draft (and its auto done) survives a tick and an untick
  room.emit('desk', [mk('room:text', [item('A1', 'say it')])]); await wait(80);
  box = sec('room:text').querySelector('[data-check]');
  const text = sec('room:text').querySelector('[data-text]'); text.value = 'my reply'; fire(text, 'input');
  box.checked = true; fire(box, 'change'); box.checked = false; fire(box, 'change');
  posts.length = 0; sendBtn().click(); await wait(80);
  out.textDraftSurvivesTickAndUntick = posts.length === 1
    && JSON.stringify(posts[0].payload.answers) === JSON.stringify([{tag: 'A1', disposition: 'done', text: 'my reply'}]);

  api.post = old.post; panel.remove();
  for (const [id, tag] of [['room:tick', 'A1'], ['room:pick', 'A1'], ['room:text', 'A1']]) drafts.put(keyOf(id, tag), null);
  return out;
})()`);
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });

const ok = Object.values(got).every(Boolean) && !errors.length;
console.log(`${ok ? "PASS" : "FAIL"} desk arrival and untick pin :: ${JSON.stringify(got)}`);
if (errors.length) console.error(errors.join("\n"));
process.exitCode = ok ? 0 : 1;
