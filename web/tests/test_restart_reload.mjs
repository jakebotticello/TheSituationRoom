// oc#30 (oc g48 room:31021): a new boot_id reloads the page, so a landing is live in the frame window after the
// restart that ships it. Runs in the headless page like test_sse_reconnect, on fresh room.js modules: room.js loads its siblings by
// browser-absolute path (/web/...), which Node cannot resolve. PARAMS is read once when a module loads, so the live branch imports with
// the page's query dropped (history.replaceState) and the fixtures branch with it restored.
//   node web/tests/run_page.mjs test_restart_reload.mjs <fixtures-url>      or, direct:
//   node web/tests/test_restart_reload.mjs [http://127.0.0.1:8787/?fixtures=1] [cdp-port]
import {CDP_PORT} from "./cdp_port.mjs";

const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) { console.error("ABORT: fixtures URL required"); process.exit(2); }
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
let checks = 0, fails = 0;
const check = (name, ok, got) => { checks++; if (!ok) fails++; console.log(`${ok ? "PASS" : "FAIL"} ${name}${ok ? "" : ` (got ${JSON.stringify(got)})`}`); };
const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(target.webSocketDebuggerUrl), pending = new Map(), errors = [];
let nextId = 0;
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
await send("Page.navigate", {url: base}); await sleep(2500);
const run = await send("Runtime.evaluate", {awaitPromise: true, returnByValue: true, expression: `(async () => {
  const keep = location.href, stamp = Date.now();
  history.replaceState(null, "", location.pathname);                            // no ?fixtures=1 while the live module loads
  const live = await import('/web/room.js?restart-reload=live' + stamp);
  history.replaceState(null, "", keep);
  const fx = await import('/web/room.js?restart-reload=fixtures' + stamp);
  const r = live.room, out = {liveFixtures: live.FIXTURES, fxFixtures: fx.FIXTURES};
  let reloads = 0; r.reload = () => { reloads++; };
  r.refetchState = async () => {};
  const seen = []; r.on("reset", (nb) => seen.push(nb));
  r.bootId = "b1"; r.state = {x: 1}; r.cursor = 9;
  r.reset("b2");
  Object.assign(out, {resetReloads: reloads, seen: [...seen], stateAfter: r.state});     // a copy: the append below resets again
  r.bootId = "b2"; reloads = 0;
  r.append({boot_id: "b3", seq: 1});
  out.appendReloads = reloads;
  r.bootId = "b3"; reloads = 0;
  r.append({boot_id: "b3", seq: 2});
  out.sameBootReloads = reloads;
  let fxReloads = 0; fx.room.reload = () => { fxReloads++; };
  fx.room.bootId = "f1"; fx.room.reset("f2");
  out.fxReloads = fxReloads;
  return out;
})()`});
if (run.exceptionDetails) { console.error(run.exceptionDetails.exception?.description || run.exceptionDetails.text); process.exit(1); }
const o = run.result.value;
check("the live module loaded without fixtures and the fixtures module with them (the branches below are the ones named)", o.liveFixtures === false && o.fxFixtures === true, o);
check("a new boot reloads the page", o.resetReloads === 1, o.resetReloads);
check("the reset event still fires first (the restart banner), with the new boot", JSON.stringify(o.seen) === JSON.stringify(["b2"]), o.seen);
check("reset drops the state", o.stateAfter === null, o.stateAfter);
check("an appended event from another boot reloads too", o.appendReloads === 1, o.appendReloads);
check("control: the same boot never reloads", o.sameBootReloads === 0, o.sameBootReloads);
check("fixtures never reload", o.fxReloads === 0, o.fxReloads);
check("no page exceptions", errors.length === 0, errors);
console.log(`${checks - fails}/${checks} passed`);
ws.close();
process.exit(fails ? 1 : 0);
