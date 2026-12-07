// Gated board rows in the phase modal (oc g144 room:128795, cxs2 room:128786). A phase's `gated` rows show in their own
// section with count, key, name and trigger, and never move the build-item gauge; a phase with none renders no section.
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: phase gated browser test requires fixtures=1");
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
  const gaugeUnchanged = /3 of 6 Build Items · 1 deferred/.test(document.querySelector('#walk')?.textContent || '');
  document.querySelector('#walk')?.click(); await wait(30);
  const modal = document.querySelector('.progress-modal');
  const section = modal.querySelector('.phase-gated');
  const rows = [...(section?.querySelectorAll('.phase-gated-row') || [])];
  const countShown = /^Gated · 2$/.test(section?.querySelector('h3')?.textContent || '');
  const rowsShown = rows.length === 2 && rows[1].querySelector('code')?.textContent === 'eng_cc9#902'
    && /Fixture gated row two/.test(rows[1].textContent) && /Trigger\\s+The owner asks for it/.test(rows[1].textContent);
  const nameEscaped = /Fixture gated row <b>one<\\/b>/.test(rows[0]?.textContent || '') && !rows[0]?.querySelector('b');
  const notBuildItems = modal.querySelectorAll('.phase-build-item').length === 6 && !section?.closest('.phase-build-list');
  document.querySelector('#projectProgress')?.click(); await wait(30);
  modal.querySelector('[data-phase-detail="3"]')?.click(); await wait(30);
  const noneWithoutGated = /second vendor/.test(modal.querySelector('#progressModalTitle')?.textContent || '')
    && modal.querySelectorAll('.phase-build-item').length === 3 && !modal.querySelector('.phase-gated');
  modal.querySelector('.progress-modal-close').click();
  return {gaugeUnchanged, countShown, rowsShown, nameEscaped, notBuildItems, noneWithoutGated};
})()`});
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });
if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
const got = result.result.value, ok = Object.values(got || {}).every(Boolean) && !logs.length;
console.log(`${ok ? "PASS" : "FAIL"} gated rows in the phase modal :: ${JSON.stringify(got)}`);
if (logs.length) console.error(logs.join("\n"));
process.exitCode = ok ? 0 : 1;
