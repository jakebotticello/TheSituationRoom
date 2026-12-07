// probe.mjs — count how many times each <select> on the live cockpit is REBUILT while the daemon
// pushes roster/state/board. Before the fix, a rebuild every few seconds under the owner's cursor is what
// locked the native popup. After the fix, a stable list must produce ZERO rebuilds after settling.
// usage: node probe.mjs <url> [watchMs] [port]   (Chrome must already be running; see shot.mjs)
import {CDP_PORT} from "../tests/cdp_port.mjs";
const [url, watchMs = "20000", port = CDP_PORT] = process.argv.slice(2);
const t = await (await fetch(`http://127.0.0.1:${port}/json/new?${encodeURIComponent(url)}`, {method: "PUT"})).json();
const ws = new WebSocket(t.webSocketDebuggerUrl);
let id = 0; const pending = new Map();
const send = (method, params = {}) => new Promise((res, rej) => { const i = ++id; pending.set(i, {res, rej}); ws.send(JSON.stringify({id: i, method, params})); });
ws.addEventListener("message", (m) => { const msg = JSON.parse(m.data);
  if (msg.id && pending.has(msg.id)) { const {res, rej} = pending.get(msg.id); pending.delete(msg.id);
    msg.error ? rej(new Error(msg.error.message)) : res(msg.result); } });
await new Promise((r) => ws.addEventListener("open", r));
await send("Runtime.enable");

const evaluate = async (expr) => {
  const r = await send("Runtime.evaluate", {expression: expr, returnByValue: true, awaitPromise: true});
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
  return r.result.value;
};

await new Promise((r) => setTimeout(r, 9000));           // let the page load and settle
const found = await evaluate(`(() => {
  window.__rebuilds = {};
  const sels = [...document.querySelectorAll("select")];
  sels.forEach((s, i) => {
    const name = s.id ? s.id : s.dataset.arc !== undefined ? "arc" : s.dataset.target !== undefined ? "target"
               : s.dataset.chair !== undefined ? "chair" : s.dataset.kind !== undefined ? "kind"
               : s.dataset.f ? "stream." + s.dataset.f : s.dataset.disp !== undefined ? "disp" : "select" + i;
    const key = name + "#" + i;
    window.__rebuilds[key] = 0;
    new MutationObserver((ms) => { for (const m of ms) if (m.addedNodes.length || m.removedNodes.length) window.__rebuilds[key]++; })
      .observe(s, {childList: true});
  });
  return {count: sels.length, keys: Object.keys(window.__rebuilds)};
})()`);
console.log(`watching ${found.count} selects: ${found.keys.join(", ")}`);

await new Promise((r) => setTimeout(r, Number(watchMs)));
const res = await evaluate(`({rebuilds: window.__rebuilds, cursor: document.querySelector("#boot")?.textContent || ""})`);
console.log("cursor now:", res.cursor);
const rows = Object.entries(res.rebuilds);
for (const [k, v] of rows) console.log(`  ${v === 0 ? "ok  " : "CHURN"} ${k}: ${v} rebuild(s) in ${Number(watchMs) / 1000}s`);
console.log(rows.every(([, v]) => v === 0) ? "\nPASS: no select was rebuilt while the daemon pushed." : "\nFAIL: a select is still churning.");

// And the focus guard: focus a select, force a rebuild with a changed list, confirm the DOM is untouched.
const guard = await evaluate(`(async () => {
  const m = await import("/web/room.js");
  const s = document.querySelector("select");
  s.focus();
  const before = s.innerHTML;
  const touched = m.setOptions(s, [{value: "zzz", label: "forced change"}], "zzz");
  const unchangedWhileFocused = (s.innerHTML === before) && touched === false;
  s.blur();
  await new Promise((r) => setTimeout(r, 50));
  const appliedAfterBlur = s.innerHTML !== before;
  return {unchangedWhileFocused, appliedAfterBlur};
})()`);
console.log(`\nfocus guard: held while focused = ${guard.unchangedWhileFocused}; applied after blur = ${guard.appliedAfterBlur}`);
await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`);
ws.close(); process.exit(0);
