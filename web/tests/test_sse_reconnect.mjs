// oc#63: the cockpit reopens a live stream the browser has given up on, and a backfill too long for one page reloads
// the state instead of dropping the rest. A fresh room.js module is driven by a fake EventSource;
// the panel repaint is checked on the page's own room.
//   node web/tests/test_sse_reconnect.mjs [http://127.0.0.1:8787/?fixtures=1] [9333]
import {CDP_PORT} from "./cdp_port.mjs";

const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: this browser test requires fixtures=1");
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
  const mod = await import('/web/room.js?sse-reconnect=' + Date.now());
  const r = mod.room, made = [];
  class FakeEventSource {
    static CONNECTING = 0; static OPEN = 1; static CLOSED = 2;
    constructor() { this.readyState = 0; this.closed = false; this.listeners = new Map(); made.push(this); }
    addEventListener(kind, fn) { this.listeners.set(kind, fn); }
    emit(kind) { this.listeners.get(kind)?.({data: '{}', lastEventId: ''}); }
    close() { this.closed = true; this.readyState = 2; }
  }
  r.stream = () => new FakeEventSource();
  let refetches = 0; r.refetchState = async () => { refetches++; };
  r.state = {};
  // (a) a source the browser gave up on is replaced on the next tick, once
  r.openSse(); made[0].readyState = FakeEventSource.CLOSED;
  r.tick();
  const reopened = made.length === 2 && made[0].closed && r.es === made[1];
  made[1].readyState = FakeEventSource.OPEN; r.tick();
  const onlyOnce = made.length === 2;
  refetches = 0;
  made[1].emit('tests_by_arc'); made[1].emit('reviews_by_arc');
  const perArcRefetched = refetches === 2;
  // (b) a network drop the browser is retrying itself (CONNECTING) is left alone
  made[1].readyState = FakeEventSource.CONNECTING; made[1].onerror(); r.tick();
  const leftRetrying = made.length === 2 && !made[1].closed && r.connected === false;
  // (c) backfill: more than one page reloads the state, and fetches no second page
  const pages = []; const priorGet = mod.api.get;
  mod.api.get = async (path) => { pages.push(path); return {boot_id: "b1", events: [{seq: 6}], more: true}; };
  r.bootId = "b1"; r.cursor = 5; refetches = 0;
  await r.backfill();
  const reloaded = refetches === 1 && pages.length === 1 && r.cursor === 5;
  mod.api.get = async (path) => { pages.push(path); return {boot_id: "b1", events: [{seq: 6}], more: false}; };
  refetches = 0; await r.backfill();
  const pageApplied = refetches === 0 && r.cursor === 6;                         // control: one page, no reload
  mod.api.get = priorGet;
  // (c) the reload's state event repaints Conversation and the stream panel (the page's own room). A hidden Stream is
  // suspended and fetches nothing (index.html showView, P23-67), so the Stream view is opened first (P46-35): each panel's
  // own request is asserted, Conversation's page read and the Stream panel's older-page read.
  document.querySelector('.nav-item[data-go="stream"]').click();
  await new Promise((resolve) => setTimeout(resolve, 500));
  const page = await import('/web/room.js'), seen = [], pageGet = page.api.get;
  page.api.get = async (path) => { seen.push(path); return {boot_id: page.room.bootId, events: [], cursor: 0}; };
  page.room.emit('state', page.room.state);
  await new Promise((resolve) => setTimeout(resolve, 300));
  page.api.get = pageGet;
  const streamReads = seen.filter((p) => p.startsWith('/api/stream?'));
  const repainted = streamReads.some((p) => p.includes('before=')) && streamReads.some((p) => p.includes('since=') && p.includes('limit=2000'));
  // (d) G123: the Steward window refetches its room list every tick, a tab that is not visible or any other room waits for the 30 s timer
  let listFetches = 0; r.refetchRooms = async () => { listFetches++; };
  const upRow = {id: "tsar", status: {up: true}};
  const tickWith = (current, visibility) => {
    Object.defineProperty(document, "visibilityState", {value: visibility, configurable: true});
    r.rooms = {current, rooms: [upRow]}; listFetches = 0; r.tick(); return listFetches;
  };
  const stewardRefetches = tickWith("steward", "visible") === 1;
  const stewardHiddenWaits = tickWith("steward", "hidden") === 0;
  const otherRoomWaits = tickWith("tsar", "visible") === 0;
  r.rooms = {current: "tsar", rooms: [{id: "x", status: {up: null}}]}; listFetches = 0; r.tick();
  const unknownStillRefetches = listFetches === 1;                       // the up==null rule is unchanged
  delete document.visibilityState;
  return {reopened, onlyOnce, perArcRefetched, leftRetrying, reloaded, pageApplied, repainted, stewardRefetches, stewardHiddenWaits, otherRoomWaits, unknownStillRefetches};
})()`});
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });
if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
const got = result.result.value, ok = Object.values(got || {}).every(Boolean) && !logs.length;
console.log(`${ok ? "PASS" : "FAIL"} SSE reopen after a restart and the long-backfill reload :: ${JSON.stringify(got)}`);
if (logs.length) console.error(logs.join("\n"));
process.exitCode = ok ? 0 : 1;
