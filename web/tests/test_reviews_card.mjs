// The compact Reviews card preserves due ownership and recent clears without losing the big count.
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
    due: [{file: 'never-block-on.py', path: 'C:/work/never-block-on.py', seat: 'eng_cc1', reviewer: 'rev_cx3'},
      {file: 'commit-report.py', path: 'C:/work/commit-report.py', seat: 'eng_cc5'}],
    completed: ['board.py', 'mcp.py', 'seating.py', 'stream.py'].map((file) => ({file, path: 'C:/work/' + file}))
  }};
  room.state = state; room.emit('state', state);
  document.querySelector('[data-region="right"]').click();
  const card = document.querySelector('.reviews-summary');
  const due = [...card.querySelectorAll('.review-lane.due .review-chip')];
  const done = [...card.querySelectorAll('.review-lane.done .review-chip')];
  const count = card.querySelector('.review-due-total strong').textContent === '2';
  const ownership = due.length === 2 && due[0].querySelector('strong').textContent === 'never-block-on.py'
    && due[0].querySelector('em').textContent === 'rev_cx3'
    && due[1].querySelector('em').textContent === 'from eng_cc5';
  const recent = done.length === 3 && done.map((row) => row.querySelector('strong').textContent).join(',') === 'board.py,mcp.py,seating.py'
    && card.querySelector('.review-lane.done .review-more').textContent === '+1';
  const labels = card.querySelector('.review-lane.due > b').textContent === 'To review'
    && card.querySelector('.review-lane.done > b').textContent === 'Cleared recently';
  const twoLines = getComputedStyle(due[0]).display === 'grid'
    && getComputedStyle(card.querySelector('.review-lanes')).gridTemplateRows.split(' ').length === 2;
  // oc#72: the card names its source and last activity; a quiet room reads as quiet, and there is no legacy label.
  state.reviews = {...state.reviews, source: 'room', last_activity: '2026-09-25T18:00:00Z'};
  room.emit('state', state);
  const src = () => document.querySelector('.reviews-summary .review-source')?.textContent || '';
  const source = src().startsWith('global · room · last ') && !src().includes('legacy');
  state.reviews = {...state.reviews, last_activity: null};
  room.emit('state', state);
  const quiet = src().includes('no reviews yet') && !src().includes('legacy')
    && !document.querySelector('.reviews-summary .review-feed-wait');
  room.state = oldState;
  return {count, ownership, recent, labels, twoLines, source, quiet};
})()`});
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });
if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
const got = result.result.value, ok = Object.values(got || {}).every(Boolean) && !logs.length;
console.log(`${ok ? "PASS" : "FAIL"} Reviews card count, ownership, recent clears and layout :: ${JSON.stringify(got)}`);
if (logs.length) console.error(logs.join("\n"));
process.exitCode = ok ? 0 : 1;
