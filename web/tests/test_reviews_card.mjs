// The compact Reviews card shows QCA's Fable queue: what awaits a decision, what was approved, what was declined.
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: Reviews browser test requires fixtures=1");
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(target.webSocketDebuggerUrl);
let nextId = 0; const pending = new Map(), logs = [];
ws.addEventListener("message", (message) => {
  const item = JSON.parse(message.data);
  if (item.id && pending.has(item.id)) {
    const {resolve, reject} = pending.get(item.id); pending.delete(item.id);
    item.error ? reject(new Error(item.error.message)) : resolve(item.result);
  }
  if (item.method === "Runtime.exceptionThrown") logs.push(item.params.exceptionDetails.exception?.description || item.params.exceptionDetails.text);
});
await new Promise((resolve) => ws.addEventListener("open", resolve));
const send = (method, params = {}) => new Promise((resolve, reject) => {
  const id = ++nextId; pending.set(id, {resolve, reject}); ws.send(JSON.stringify({id, method, params}));
});
await send("Runtime.enable");
await send("Page.navigate", {url: base}); await sleep(2500);
const result = await send("Runtime.evaluate", {awaitPromise: true, returnByValue: true, expression: `(async () => {
  const {room} = await import('/web/room.js');
  const oldState = room.state;
  const state = {...oldState, reviews: {
    due: [{file: 'never-block-on.py', path: 'C:/work/never-block-on.py', seat: 'eng_cc1'},
      {file: 'commit-report.py', path: 'C:/work/commit-report.py'}],
    approved: ['board.py', 'mcp.py', 'seating.py', 'stream.py'].map((file, i) => ({file, path: 'C:/work/' + file, state: i ? 'reviewed' : 'pending'})),
    declined: [{file: 'note.md', path: 'C:/work/note.md', reason: 'a date'}]
  }};
  room.state = state; room.emit('state', state);
  document.querySelector('[data-region="right"]').click();
  const card = () => document.querySelector('.reviews-summary');
  const chips = (lane) => [...card().querySelectorAll('.review-lane.' + lane + ' .review-chip')];
  // One chip per lane, its name and the hover text; the rest are counted in the label.
  const read = (lane) => chips(lane).map((c) => [c.querySelector('strong').textContent, c.querySelector('em')?.textContent || '',
    c.title.split(' · ')[1]].join(':')).join(',');
  const count = card().querySelector('.review-due-total strong').textContent === '2';
  const due = read('due') === 'never-block-on.py::from eng_cc1';
  const approved = read('done') === 'board.py:pending:pending';
  const declined = read('declined') === 'note.md::a date';
  const labels = [...card().querySelectorAll('.review-lane > b')].map((b) => b.textContent).join(',') === 'To Decide+1,Approved+3,Declined';
  const threeLanes = getComputedStyle(card().querySelector('.review-lanes')).gridTemplateRows.split(' ').length === 3;
  // Each lane's chip and the exception note are drawn whole: three lanes once left only their labels visible.
  const inside = (el, outer) => { const a = el.getBoundingClientRect(), b = outer.getBoundingClientRect();
    return a.height >= 8 && a.top >= b.top - 1 && a.bottom <= b.bottom + 1; };
  const sizes = ['due', 'done', 'declined'].map((lane) => {
    const chip = chips(lane)[0], outer = chip.closest('.review-lane');
    return [outer.getBoundingClientRect().height, chip.getBoundingClientRect().height, chip.querySelector('strong').getBoundingClientRect().width].map(Math.round).join('/');
  }).join(' ');
  const visible = ['due', 'done', 'declined'].every((lane) => inside(chips(lane)[0], chips(lane)[0].closest('.review-lane'))
      && chips(lane)[0].querySelector('strong').getBoundingClientRect().width >= 40)
    && inside(card().querySelector('.review-note'), card());
  const exception = card().querySelector('.review-note').textContent === 'excl. room-written canon';
  // An empty card reads as quiet, never as unavailable.
  room.emit('state', Object.assign(state, {reviews: {due: [], approved: [], declined: []}}));
  const quiet = [...card().querySelectorAll('.review-empty')].map((e) => e.textContent).join(',') === 'Nothing waiting,No approvals,No declines'
    && !card().querySelector('.review-feed-wait');
  room.state = oldState;
  return {count, due, approved, declined, labels, threeLanes, visible, sizes, exception, quiet};
})()`});
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });
if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
const got = result.result.value, ok = Object.values(got || {}).every(Boolean) && !logs.length;
console.log(`${ok ? "PASS" : "FAIL"} Reviews card count, lanes, generated-output note and layout :: ${JSON.stringify(got)}`);
if (logs.length) console.error(logs.join("\n"));
process.exitCode = ok ? 0 : 1;
