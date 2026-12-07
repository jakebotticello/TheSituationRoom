// P21-71, the title over a panel's error box. A source error the daemon reported while answering (state.errors, e.g. push_broker)
// reads "<SOURCE> ERROR" and keeps the daemon's own words; only a failed fetch reads "CANNOT REACH THE ROOM". Run: node web/tests/test_error_label.mjs [fixtures-url] [cdp-port].
import {record} from "../tools/testboard.mjs";
import {CDP_PORT} from "./cdp_port.mjs";

const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) { console.error("ABORT: fixtures URL required"); process.exit(2); }
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let checks = 0, fails = 0;
const check = (name, ok, got) => { checks++; if (!ok) fails++; console.log(`${ok ? "PASS" : "FAIL"} ${name}${ok ? "" : ` (got ${JSON.stringify(got)})`}`); };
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
const titles = () => ev(`[...document.querySelectorAll('.err:has(small)')].map((e) => e.firstChild.textContent.trim())`);
await send("Runtime.enable");
await send("Emulation.setDeviceMetricsOverride", {width: 1920, height: 900, deviceScaleFactor: 1, mobile: false});
await send("Page.navigate", {url: base});
for (let i = 0; i < 40; i++) { if (await ev(`import('/web/room.js').then(({room}) => Boolean(room.state && room.arc))`)) break; await sleep(250); }
try {
  check("a source error is titled by its source", await ev(`import('/web/room.js').then(({errorLabel}) => errorLabel(Object.assign(new Error("x"), {source: "push_broker"})))`) === "push_broker error", null);
  check("a failed fetch is cannot reach the room", await ev(`import('/web/room.js').then(({errorLabel}) => errorLabel(new Error("fetch failed")))`) === "cannot reach the room", null);
  await ev(`import('/web/room.js').then(({room}) => room.emit("error", Object.assign(new Error("push_broker: Refused: x"), {source: "push_broker"})))`);
  let seen = await titles();
  check("every panel shows the source title, none says unreadable or cannot reach for it", seen.length >= 4 && seen.every((x) => x === "⚠ PUSH_BROKER ERROR"), seen);
  await ev(`import('/web/room.js').then(({room}) => room.emit("error", new Error("fetch failed")))`);
  seen = await titles();
  check("a fetch failure keeps each panel's own title", seen.some((x) => x === "⚠ CANNOT REACH THE ROOM") && seen.some((x) => /UNREADABLE$/.test(x)) && !seen.some((x) => /PUSH_BROKER/.test(x)), seen);
  check("no page exceptions", !errors.length, errors);
} finally {
  await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`); ws.close();
}
console.log(`${checks - fails}/${checks} passed`);
record("error_label", checks - fails, checks);
process.exitCode = fails ? 1 : 0;
