// Phase 14: Messages newest-first with full search, and a ref jump that loads its target (oc room:124743). Messages opens
// at the newest page, a search goes to the server and finds what no loaded page holds, an Older page keeps the reader
// within a screen of his place and carries the server filters, and a ref chip jumps to a held row, fetches an unheld one, names a missing one,
// and leaves a relay file alone. Runs on fixtures, whose 600-event archive gives Messages an older page.
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: Messages paging browser test requires fixtures=1");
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
// The rig's Chrome outlives a run, so its cache would serve the panel as it was on an earlier run.
await send("Network.enable"); await send("Network.setCacheDisabled", {cacheDisabled: true});
await send("Page.navigate", {url: base}); await sleep(2500);
const result = await send("Runtime.evaluate", {awaitPromise: true, returnByValue: true, expression: `(async () => {
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const {api} = await import('/web/room.js');
  const seen = [], get = api.get;
  api.get = function (path, ...rest) { seen.push(path); return get.call(this, path, ...rest); };
  document.querySelector('.nav-item[data-go="stream"]').click(); await wait(300);
  const view = document.getElementById('view-stream'), scroll = view.querySelector('.scroll');
  const f = (name) => view.querySelector('[data-f=' + name + ']');
  const change = async (el, value) => { el.value = value; el.dispatchEvent(new Event(el.type === 'search' ? 'input' : 'change')); await wait(600); };
  view.querySelector('[data-tab=all]').click(); await wait(50);
  const rows = () => [...scroll.querySelectorAll('article.ev')];
  const has = (text) => rows().some((r) => r.textContent.includes(text));

  // Opens at the newest: pinned to the bottom, the oldest archived report not held, an Older control on top.
  const opensAtNewest = rows().length > 400 && !has('The oldest archived report.') && !!scroll.querySelector('[data-older]')
    && scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 80;

  // A search goes to the server and finds the oldest report; clearing it restores the newest page.
  seen.length = 0;
  await change(f('q'), 'oldest archived');
  const searchServed = seen.some((p) => /[?&]q=oldest\\+archived/.test(p) && /[?&]before=\\d+/.test(p))
    && rows().length === 1 && has('The oldest archived report.');
  await change(f('q'), '');
  const searchCleared = rows().length > 400 && !has('The oldest archived report.');

  // An Older page under a chair filter: the request carries the filter, rows land above, and the reader
  // stays within a screen of his row (exact place-keeping is deferred, oc room:125670).
  await change(f('from'), 'archivist');
  const filteredFirst = rows().length === 500 && rows().every((r) => r.querySelector('.meta').textContent.includes('archivist'));
  scroll.scrollTop = 200; await wait(50);
  const topOf = (el) => el.getBoundingClientRect().top - scroll.getBoundingClientRect().top;
  const anchor = rows().find((r) => topOf(r) + r.offsetHeight > 0), anchorId = anchor.dataset.id, was = topOf(anchor);
  seen.length = 0;
  scroll.querySelector('[data-older]').click(); await wait(400);
  const olderFiltered = seen.some((p) => /[?&]from=archivist/.test(p) && /[?&]before=\\d+/.test(p));
  const olderRows = rows().length === 600 && has('The oldest archived report.') && !scroll.querySelector('[data-older]');
  const now = topOf(rows().find((r) => r.dataset.id === anchorId));
  const olderKeepsPlace = Math.abs(now - was) < scroll.clientHeight || {anchorId, was, now, view: scroll.clientHeight};
  await change(f('from'), '');

  // Ref jumps, from the newest archived report's four chips.
  // A jump repaints, so the carrier row is found again for every chip.
  const carrier = () => rows().find((r) => r.textContent.includes('Archived report citing four refs.'));
  const chip = (ref) => carrier().querySelector('a.ref[data-ref="' + ref + '"]');
  seen.length = 0;
  chip('room:1598').click(); await wait(100);
  const held = rows().find((r) => r.dataset.id === 'room:1598');
  const heldJump = !!held && held.classList.contains('flash') && !seen.some((p) => p.includes('id='));
  chip('room:12').click(); await wait(300);
  const fetched = rows().find((r) => r.dataset.id === 'room:12');
  const unheldJump = seen.some((p) => p.includes('id=room%3A12')) && !!fetched && fetched.classList.contains('revealed')
    && fetched.classList.contains('flash') && /jumped to/.test(fetched.querySelector('.meta').textContent);
  const missing = chip('room:999');
  missing.click(); await wait(300);
  const missingNamed = missing.classList.contains('missing') && /not in the room log/.test(missing.textContent);
  const relay = carrier().querySelector('a.ref[data-ref^="relay:"]'), before = seen.length;
  relay.click(); await wait(100);
  const relayLeft = seen.length === before && /not a room event/.test(relay.title);
  api.get = get;
  return {opensAtNewest, searchServed, searchCleared, filteredFirst, olderFiltered, olderRows, olderKeepsPlace, heldJump, unheldJump, missingNamed, relayLeft};
})()`});
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });
if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
const got = result.result.value, ok = Object.values(got || {}).every((v) => v === true) && !logs.length;
console.log(`${ok ? "PASS" : "FAIL"} Messages newest-first, search and ref jump :: ${JSON.stringify(got)}`);
if (logs.length) console.error(logs.join("\n"));
process.exitCode = ok ? 0 : 1;
