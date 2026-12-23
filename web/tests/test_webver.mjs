// oc#198: an open page whose code is older than main's shows a Refresh bar on its 5 s tick, never reloads by itself, and
// keeps a typed draft. The daemon's version is stubbed; test_webver.py pins the daemon's side. Run against a STATIC
// server of the tree, never the live daemon:
//   python <worktree>/web/tests/serve.py 8799 --bind 127.0.0.1 --directory <worktree>
//   node web/tests/test_webver.mjs http://127.0.0.1:8799/web/index.html?fixtures=1 <cdp port>
import {record} from "../tools/testboard.mjs";
import {CDP_PORT} from "./cdp_port.mjs";

const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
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
await send("Runtime.enable");
await send("Network.enable");
await send("Network.setCacheDisabled", {cacheDisabled: true});   // the bytes under test, never a cached module from an earlier run
await send("Page.navigate", {url: base});
for (let i = 0; i < 40; i++) { if (await ev(`import('/web/room.js').then(({room}) => Boolean(room.state && room.arc))`)) break; await sleep(250); }
try {
  // The page was served at "aaa". The tick runs with the stream stubbed open, so only its web check does anything.
  const got = await ev(`import('/web/room.js').then(async ({room, api}) => {
    const meta = document.createElement('meta'); meta.name = 'room-web'; meta.content = 'aaa'; document.head.append(meta);
    let served = 'aaa', reloads = 0; const oldGet = api.get;
    api.get = async (p) => p === '/api/web-version' ? {version: served} : oldGet.call(api, p);
    room.es = {readyState: 1, close() {}}; room.reload = () => { reloads++; };
    const box = document.querySelector('.oc-panel [data-say] [data-msg]'); box.value = 'unsent draft';
    const tick = async () => { room.tick(); await new Promise((r) => setTimeout(r, 100)); };
    await tick(); const same = !document.getElementById('webBar');
    served = 'bbb'; await tick();
    const bar = document.getElementById('webBar');
    const shown = {bar: !!bar, text: bar?.textContent || '', reloads, draft: box.value};
    bar?.querySelector('button').click();
    return {same, shown, afterClick: reloads}; })`);
  check("a page at main's version shows no bar", got.same, got);
  check("a newer version shows the Refresh bar, reloads nothing and keeps the draft",
    got.shown.bar && /changed on main/.test(got.shown.text) && got.shown.reloads === 0 && got.shown.draft === "unsent draft", got.shown);
  check("Refresh reloads the page once", got.afterClick === 1, got);
  check("no page exceptions", !errors.length, errors);
} finally {
  await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`); ws.close();
}
console.log(`${checks - fails}/${checks} passed`);
record("webver", checks - fails, checks);
process.exitCode = fails ? 1 : 0;
