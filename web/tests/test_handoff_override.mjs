// The owner's OC hold control on fixture bytes. Run: node web/tests/test_handoff_override.mjs [fixtures-url] [cdp-port].
import {record} from "../tools/testboard.mjs";
import {CDP_PORT} from "./cdp_port.mjs";

const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) { console.error("ABORT: fixtures URL required"); process.exit(2); }
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let checks = 0, fails = 0;
const check = (name, ok) => { checks++; if (!ok) fails++; console.log(`${ok ? "PASS" : "FAIL"} ${name}`); };
const t = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(t.webSocketDebuggerUrl), pending = new Map(), errors = [];
let id = 0;
ws.addEventListener("message", (m) => { const msg = JSON.parse(m.data);
  if (msg.id && pending.has(msg.id)) { const {res, rej} = pending.get(msg.id); pending.delete(msg.id);
    msg.error ? rej(new Error(msg.error.message)) : res(msg.result); }
  if (msg.method === "Runtime.exceptionThrown") errors.push(msg.params.exceptionDetails.text); });
await new Promise((r) => ws.addEventListener("open", r));
const send = (method, params = {}) => new Promise((res, rej) => { const i = ++id; pending.set(i, {res, rej}); ws.send(JSON.stringify({id: i, method, params})); });
const ev = async (expression) => { const r = await send("Runtime.evaluate", {expression, returnByValue: true, awaitPromise: true});
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text); return r.result.value; };
await send("Runtime.enable");
await send("Emulation.setDeviceMetricsOverride", {width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false});
await send("Page.navigate", {url: base});
for (let i = 0; i < 40; i++) { if (await ev(`import('/web/room.js').then(({room}) => Boolean(room.state?.roster?.length))`)) break; await sleep(250); }
// The page's first render is one synchronous block of 200 to 600 ms in the page's own thread, and it can land after room.state exists. A click made
// before it has its 200 ms fixture timer held behind it, so the fixed sleeps below read an unpainted note. Two animation frames mean it has run.
await ev(`new Promise((r) => { requestAnimationFrame(() => requestAnimationFrame(() => r(true))); setTimeout(() => r(false), 3000); })`);
try {
  await ev(`document.querySelector('.nav-item[data-go="roster"]').click()`);
  await sleep(250);
  check("Claude OC has the hold control", await ev(`!!document.querySelector('[data-hold-open="oc"]')`));
  check("other chairs have no standing unsupported label", !await ev(`document.querySelector('.view[data-view="roster"]')?.textContent.includes('hold not supported')`));
  await ev(`document.querySelector('[data-hold-open="oc"]').click()`);
  await ev(`(() => { const x = document.querySelector('[data-hold-value="oc"]'); x.value = '70'; x.dispatchEvent(new Event('input', {bubbles:true})); document.querySelector('[data-hold-set="oc"]').click(); })()`);
  await sleep(500);
  check("set shows target and expiry", await ev(`document.querySelector('.view[data-view="roster"]')?.textContent.includes('Handoff held until turn 70') && document.querySelector('.view[data-view="roster"]')?.textContent.includes('expires')`));
  check("set names the cancelled request", await ev(`document.querySelector('[data-seatres]')?.textContent.includes('rq-fixture-pending')`));
  await ev(`document.querySelector('[data-hold-clear="oc"]').click()`);
  const clearDeadline = performance.now() + 5000;
  while (performance.now() < clearDeadline) {
    if (await ev(`!!document.querySelector('[data-hold-open="oc"]')`)) break;
    const remaining = clearDeadline - performance.now();
    if (remaining > 0) await sleep(Math.min(100, remaining));
  }
  check("clear restores the control", await ev(`!!document.querySelector('[data-hold-open="oc"]')`));
  if (!await ev(`!!document.querySelector('[data-hold-open="oc"]')`)) console.log('hold clear state :: ' + JSON.stringify(await ev(`({result: document.querySelector('[data-seatres]')?.textContent, controls: [...document.querySelectorAll('[data-hold-open], [data-hold-clear], [data-hold-set]')].map((b) => b.outerHTML)})`)));
  // A Codex OC gets the same control, its context target capped at its own 84% (the room enforces 85, the UI only guides).
  await ev(`import('/web/room.js').then(({room}) => { room.state.roster.find((r) => r.chair === 'oc').vendor = 'codex'; room.emit('roster', room.state.roster); })`);
  await sleep(250);
  check("Codex OC has the hold control", await ev(`!!document.querySelector('[data-hold-open="oc"]')`));
  await ev(`document.querySelector('[data-hold-open="oc"]').click()`);
  await ev(`(() => { const s = document.querySelector('[data-hold-mode="oc"]'); s.value = 'pct'; s.dispatchEvent(new Event('change', {bubbles:true})); })()`);
  check("Codex OC context target is capped at 84", await ev(`document.querySelector('[data-hold-value="oc"]')?.max === '84'`));
  await ev(`document.querySelector('[data-hold-dismiss="oc"]').click()`);
  check("no page exceptions", !errors.length);
} finally {
  await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`); ws.close();
}
console.log(`${checks - fails}/${checks} passed`);
record("handoff_override", checks - fails, checks);
process.exitCode = fails ? 1 : 0;
