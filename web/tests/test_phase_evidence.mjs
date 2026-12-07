// Phase 14: phase evidence in the phase modal (oc room:123097). Each observed or deferred item shows its evidence, each
// literal room:<digits> is a chip, a chip opens that event's full detail inline, and an unknown id says not found.
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: phase evidence browser test requires fixtures=1");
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
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  document.querySelector('#walk')?.click(); await wait(30);
  const modal = document.querySelector('.progress-modal');
  const blocks = [...modal.querySelectorAll('.phase-evidence')];
  const evidenceShown = blocks.length === 4 && /Evidence · .+ · oc/.test(blocks[0].querySelector('span').textContent)
    && /chair appeared in the live roster/.test(blocks[0].textContent);
  const deferredLabelled = blocks.filter((b) => b.querySelector('span').textContent.startsWith('Deferred')).length === 1;
  const chips = [...modal.querySelectorAll('button.phase-cite')].map((c) => c.dataset.eventId);
  const onlyRoomIdsAreChips = JSON.stringify(chips) === '["room:12","room:999"]' && /from_oc_to_jake_12\\.md/.test(blocks[0].textContent)
    && /room:fixture-203/.test(blocks[2].textContent);
  const box = blocks[0].querySelector('.phase-event');
  const closedAtFirst = box.hidden;
  blocks[0].querySelector('[data-event-id="room:12"]').click(); await wait(300);
  const pre = box.querySelector('pre');
  const detailOpens = !box.hidden && /room:12 · report/.test(box.querySelector('header')?.textContent || '')
    && /oc → jake/.test(box.textContent);
  const fullBody = /^Chair c1 is in the live roster/.test(pre?.textContent || '') && /END OF EVIDENCE$/.test(pre.textContent);
  const scrollsNotClips = pre.scrollHeight > pre.clientHeight && getComputedStyle(pre).overflowY === 'auto';
  blocks[0].querySelector('[data-event-id="room:12"]').click(); await wait(30);
  const secondClickCloses = box.hidden;
  blocks[1].querySelector('[data-event-id="room:999"]').click(); await wait(300);
  const miss = blocks[1].querySelector('.phase-event');
  const unknownNamed = !miss.hidden && /room:999: not found: no event room:999/.test(miss.querySelector('.bad')?.textContent || '');
  modal.querySelector('.progress-modal-close').click();
  return {evidenceShown, deferredLabelled, onlyRoomIdsAreChips, closedAtFirst, detailOpens, fullBody, scrollsNotClips, secondClickCloses, unknownNamed};
})()`});
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });
if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
const got = result.result.value, ok = Object.values(got || {}).every(Boolean) && !logs.length;
console.log(`${ok ? "PASS" : "FAIL"} phase evidence in the phase modal :: ${JSON.stringify(got)}`);
if (logs.length) console.error(logs.join("\n"));
process.exitCode = ok ? 0 : 1;
