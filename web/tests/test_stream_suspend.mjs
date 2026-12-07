// P23-67: the cockpit's Messages panel (stream.js) fetches and draws nothing while another view is shown. State refreshes
// and appends leave it empty, a page in flight when it is hidden is dropped, showing it loads the newest page from the
// current cursor, and the pop-out (always active) loads on its own. P23-69: hiding stores the "since I last looked"
// watermark, showing again follows the newest row, and a ref jump in flight when hidden draws nothing. Runs on fixtures.
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: stream suspend pin requires fixtures=1");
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
await send("Page.navigate", {url: base}); await sleep(2500);
const result = await send("Runtime.evaluate", {awaitPromise: true, returnByValue: true, expression: `(async () => {
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const {room, api, store} = await import('/web/room.js');
  const go = async (view) => { document.querySelector('.nav-item[data-go="' + view + '"]').click(); await wait(400); };
  const view = document.getElementById('view-stream'), scroll = view.querySelector('.scroll');
  const rows = () => scroll.querySelectorAll('article.ev').length;
  // The Messages panel's own reads are its pages: /api/stream with before= (other panels read since=).
  const pages = [], get = api.get;
  let gate = null, jumpGate = null;
  api.get = function (path, ...rest) {
    if (/^\\/api\\/stream\\?id=/.test(path) && jumpGate) return jumpGate.then(() => ({event: {id: 'room:999999', seq: 999999, arc: room.arc,
      from: 'jake', to: ['room'], kind: 'say', ts: new Date().toISOString(), body: 'jumped to'}}));
    if (/^\\/api\\/stream\\?/.test(path) && /[?&]before=/.test(path)) { pages.push(path); if (gate) return gate.then(() => get.call(this, path, ...rest)); }
    return get.call(this, path, ...rest);
  };

  // Hidden: a state refresh and appends fetch nothing and draw nothing.
  await go('dashboard');
  const emptyHidden = rows() === 0;
  pages.length = 0;
  await room.refetchState(); await wait(300);
  room.append({id: 'room:suspend-1', seq: 0, arc: room.arc, from: 'jake', to: ['room'], kind: 'say', ts: new Date().toISOString(), body: 'while hidden'});
  await wait(100);
  const quietHidden = pages.length === 0 && rows() === 0 || {pages: pages.length, rows: rows()};

  // A page in flight when Messages is hidden again is dropped.
  let open; gate = new Promise((r) => { open = r; });
  await go('stream');
  const asked = pages.length === 1;
  await go('dashboard');
  open(); gate = null; await wait(300);
  const inFlightDropped = asked && rows() === 0 || {asked, rows: rows()};

  // Shown again: the newest page from the current cursor, under the panel's filters, drawn.
  pages.length = 0;
  await go('stream');
  const reentry = pages.length === 1 && pages[0].includes('before=' + ((room.cursor || 0) + 1)) && rows() > 0 || {pages, rows: rows()};

  // Live while shown: an append lands as a row.
  room.append({id: 'room:suspend-2', seq: 0, arc: room.arc, from: 'jake', to: ['room'], kind: 'say', ts: new Date().toISOString(), body: 'while shown'});
  await wait(100);
  const liveShown = [...scroll.querySelectorAll('article.ev')].some((r) => r.textContent.includes('while shown'));
  // P23-69 F4: hiding stores the watermark, since that is the moment the page leaves his view.
  const shownMax = Number(view.querySelector('.count').textContent.match(/up to #(\\d+)/)?.[1] || 0);
  store.set('stream.lastLooked', 0);
  await go('dashboard');
  const clearedOnHide = rows() === 0;
  const watermarkKept = shownMax > 0 && store.get('stream.lastLooked', 0) === shownMax || {shownMax, stored: store.get('stream.lastLooked', 0)};

  // F1: a reader who scrolled up and left comes back to the newest row, not the top of the newest page.
  await go('stream');
  scroll.scrollTop = 0; scroll.dispatchEvent(new Event('scroll')); await wait(100);
  const tall = scroll.scrollHeight > scroll.clientHeight + 200;
  await go('dashboard'); await go('stream'); await wait(200);
  const gapAfter = scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight;
  const resumeAtNewest = tall && gapAfter < 80 || {tall, gapAfter};

  // F2: a ref jump still being fetched when the panel is hidden draws nothing into it.
  let openJump; jumpGate = new Promise((r) => { openJump = r; });
  const ref = document.createElement('a'); ref.className = 'ref'; ref.dataset.ref = 'room:999999'; ref.textContent = 're #room:999999';
  scroll.appendChild(ref); ref.click(); await wait(50);
  await go('dashboard');
  openJump(); jumpGate = null; await wait(300);
  const jumpDropped = rows() === 0 || {rows: rows()};
  api.get = get;

  // The pop-out has no cockpit around it and loads by itself.
  const frame = document.createElement('iframe');
  frame.style.cssText = 'width:800px;height:600px'; frame.src = '/web/stream.html?fixtures=1';
  document.body.appendChild(frame); await wait(2500);
  const popoutLoads = frame.contentDocument.querySelectorAll('article.ev').length > 0;
  frame.remove();
  return {emptyHidden, quietHidden, inFlightDropped, reentry, liveShown, clearedOnHide, watermarkKept, resumeAtNewest, jumpDropped, popoutLoads};
})()`});
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });
if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
const got = result.result.value, ok = Object.values(got || {}).every((v) => v === true) && !errors.length;
console.log(`${ok ? "PASS" : "FAIL"} Messages suspended while hidden :: ${JSON.stringify(got)}`);
if (errors.length) console.error(errors.join("\n"));
process.exitCode = ok ? 0 : 1;
