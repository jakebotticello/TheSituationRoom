// G97: the Control grid and the usage gauges repaint only when their HTML changed. Routine events (desk, permdue, tests, usage, state)
// that leave the rendered HTML equal replace nothing (so they never reach keepScroll's all-descendants scroll read); a changed
// test row still repaints the grid. Runs only against fixtures. Writes are counted with MutationObservers on the two hosts.
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: the control paint test requires fixtures=1");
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
await send("Emulation.setDeviceMetricsOverride", {width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false, screenWidth: 1920, screenHeight: 1080});
await send("Page.navigate", {url: base}); await sleep(2500);
const result = await send("Runtime.evaluate", {awaitPromise: true, returnByValue: true, expression: `(async () => {
  const {room} = await import('/web/room.js');
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  document.querySelector('.nav-item[data-go="dashboard"]')?.click(); await wait(300);
  const control = document.querySelector('.control-overview'), usage = document.getElementById('usage');
  const out = {hosts: !!control && !!usage};
  if (!out.hosts) return out;
  let writes = 0;
  const watch = new MutationObserver((records) => { writes += records.length; });
  watch.observe(control, {childList: true}); watch.observe(usage, {childList: true});
  const count = async (act) => { watch.takeRecords(); writes = 0; await act(); await wait(120); writes += watch.takeRecords().length; return writes; };
  room.emit('desk'); await wait(120);                                 // settle: one routine paint of the current state
  out.routineSame = await count(async () => { for (const type of ['desk', 'permdue', 'tests', 'usage']) room.emit(type); });
  const rows = Array.isArray(room.state.tests) ? room.state.tests : [];
  room.state.tests = [...rows, {ok: false, section: 'skip-probe', name: 'probe', error: 'probe', arc: rows[0]?.arc}];
  out.testRowChanged = await count(async () => { room.emit('tests'); });
  out.testRowShown = /skip-probe/.test(control.textContent);
  room.state.tests = rows;
  await count(async () => { room.emit('tests'); });
  return out;
})()`});
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });
if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
const got = result.result.value;
const ok = got.hosts && got.routineSame === 0 && got.testRowChanged > 0 && got.testRowShown && !logs.length;
console.log(`${ok ? "PASS" : "FAIL"} control and usage skip an unchanged routine repaint and repaint a changed test row :: ${JSON.stringify(got)}`);
if (!ok) process.exitCode = 1;
