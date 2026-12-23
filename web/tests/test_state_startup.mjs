// P54-50 Fix 2: the cockpit's startup reads. The live stream opens before the first /api/state (it never queues behind the page's
// fetches), the first load shares one state read, a burst of nudges costs at most two, and a stream append that lands before the
// state is held and replayed only past the state's cursor. A fresh room.js module is driven by a fake EventSource and a stubbed api.get.
//   node web/tests/test_state_startup.mjs [http://127.0.0.1:8787/?fixtures=1] [9333]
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
  const tick = (ms = 20) => new Promise((resolve) => setTimeout(resolve, ms));
  const priorGet = (await import('/web/room.js')).api.get;
  // One fresh Room per case: a fake stream that records what it was told, and an api.get that counts its /api/state reads and
  // answers each one only when the case lets it (so a read can be "in flight").
  async function rig(cursor = 5) {
    const mod = await import('/web/room.js?state-startup=' + Date.now() + Math.random());
    const r = mod.room, made = [], reads = [], gates = [];
    class FakeEventSource {
      constructor() { this.readyState = 0; this.listeners = new Map(); made.push(this); }
      addEventListener(kind, fn) { this.listeners.set(kind, fn); }
      emit(kind, data = {}, id = '') { return this.listeners.get(kind)?.({data: JSON.stringify(data), lastEventId: id}); }
      close() { this.readyState = 2; }
    }
    r.stream = () => new FakeEventSource();
    mod.api.get = (path) => {
      if (!path.startsWith('/api/state')) return Promise.resolve({});
      reads.push(path);
      return new Promise((resolve) => gates.push(() => resolve({boot_id: 'b1', cursor, roster: [], errors: {}})));
    };
    const appended = []; r.on('append', (ev) => appended.push(ev.seq));
    const release = async () => { while (gates.length) gates.shift()(); await tick(); };
    return {r, made, reads, gates, appended, release, hello: () => made[0].emit('hello', {boot_id: 'b1', cursor})};
  }
  const out = {};
  const check = async (name, fn) => { try { out[name] = !!(await fn()); } catch (e) { out[name] = false; out[name + 'Err'] = String(e); } };

  // (a) the stream opens with no state read at all, and a hello before start() leaves the first read to start()
  await check('helloBeforeStartReadsNothing', async () => {
    const t = await rig(); t.r.openSse(); t.hello(); await tick();
    return t.made.length === 1 && t.reads.length === 0;
  });
  // (b) start's read and the hello that follows it share ONE /api/state read
  await check('startAndHelloShareOneRead', async () => {
    const t = await rig(); t.r.openSse(); t.r.started = true;
    const first = t.r.needState(); t.hello(); await tick(); const second = t.r.needState();    // hello waits on the read, so it is not awaited here
    await t.release(); await Promise.all([first, second]);
    return t.reads.length === 1 && t.r.state !== null;
  });
  // (c) a burst of nudges while one read is in flight costs exactly one more read, never one each
  await check('burstCostsAtMostTwoReads', async () => {
    const t = await rig(); t.r.openSse();
    const first = t.r.refetchState();
    for (let i = 0; i < 6; i++) t.r.refetchState();
    await t.release(); await t.release(); await first; await tick();
    return t.reads.length === 2 && t.gates.length === 0;
  });
  // (d) a nudge that lands mid-read is not lost: the second read starts only after the first ended
  await check('midReadNudgeIsNotLost', async () => {
    const t = await rig(); t.r.openSse();
    const first = t.r.refetchState(); t.r.refetchState();
    const before = t.reads.length; await t.release(); await first; await tick();
    return before === 1 && t.reads.length === 2;
  });
  // (e) an append that arrives before the state is held, not emitted; after the state it replays only what is past the cursor
  await check('earlyAppendsReplayPastCursor', async () => {
    const t = await rig(5); t.r.openSse();
    t.made[0].emit('append', {seq: 4}, '4'); t.made[0].emit('append', {seq: 7}, '7');
    const heldMeanwhile = t.appended.length === 0;
    const read = t.r.refetchState(); await t.release(); await read;
    return heldMeanwhile && t.appended.length === 1 && t.appended[0] === 7 && t.r.cursor === 7;
  });
  // (f) an append after the state is emitted at once, as before
  await check('lateAppendIsLive', async () => {
    const t = await rig(5); t.r.openSse();
    const read = t.r.refetchState(); await t.release(); await read;
    t.made[0].emit('append', {seq: 6}, '6');
    return t.appended.length === 1 && t.appended[0] === 6;
  });
  (await import('/web/room.js')).api.get = priorGet;
  return out;
})()`});
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });
if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
const got = result.result.value, ok = Object.entries(got || {}).filter(([k]) => !k.endsWith("Err")).every(([, v]) => v === true) && !logs.length;
console.log(`${ok ? "PASS" : "FAIL"} cockpit startup reads :: ${JSON.stringify(got)}`);
if (logs.length) console.error(logs.join("\n"));
process.exitCode = ok ? 0 : 1;
