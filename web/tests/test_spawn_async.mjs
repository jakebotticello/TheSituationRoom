// test_spawn_async.mjs — oc#242 on FIXTURES: a seat spawn is admitted then settles by its spawn_result event, a reload finds a
// running job again, a second start attaches instead of spawning, and a restart-killed job reads "interrupted".
// Run: node web/tests/test_spawn_async.mjs [url] [cdp-port]   (headless Chrome first; see web/tests/run_page.mjs)
// 🔴 Aborts unless every URL it opens carries fixtures=1: nothing here may POST to the live daemon.
import {record} from "../tools/testboard.mjs";
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", port = process.argv[3] || CDP_PORT;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let fails = 0, checks = 0;
const check = (name, ok, got) => { console.log(`${ok ? "PASS" : "FAIL"} ${name}${got !== undefined ? " :: " + JSON.stringify(got) : ""}`); checks++; if (!ok) fails++; };

const BUTTON = 'section[data-panel=roster] button[data-spawn="c1"]';
async function open(url) {
  if (!/[?&]fixtures=1\b/.test(url)) { console.error("ABORT: not a fixtures URL: " + url); process.exit(2); }
  const t = await (await fetch(`http://127.0.0.1:${port}/json/new?${encodeURIComponent(url)}`, {method: "PUT"})).json();
  const ws = new WebSocket(t.webSocketDebuggerUrl);
  let id = 0; const pending = new Map(); const logs = [];
  ws.addEventListener("message", (m) => { const msg = JSON.parse(m.data);
    if (msg.id && pending.has(msg.id)) { const {res, rej} = pending.get(msg.id); pending.delete(msg.id); msg.error ? rej(new Error(msg.error.message)) : res(msg.result); }
    if (msg.method === "Runtime.exceptionThrown") logs.push("EXCEPTION " + (msg.params.exceptionDetails.exception?.description || msg.params.exceptionDetails.text));
    if (msg.method === "Runtime.consoleAPICalled" && msg.params.type === "error") logs.push("console.error " + msg.params.args.map((a) => a.value ?? a.description).join(" ")); });
  await new Promise((r) => ws.addEventListener("open", r));
  const send = (method, params = {}) => new Promise((res, rej) => { const i = ++id; pending.set(i, {res, rej}); ws.send(JSON.stringify({id: i, method, params})); });
  await send("Runtime.enable");
  const ev = async (expr) => { const r = await send("Runtime.evaluate", {expression: expr, returnByValue: true, awaitPromise: true});
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text); return r.result.value; };
  await sleep(1500);
  for (let i = 0; i < 40 && !(await ev(`!!document.querySelector(${JSON.stringify(BUTTON)})`)); i++) await sleep(500);
  const close = async () => { await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`); ws.close(); };
  return {ev, logs, close};
}
const line = `(() => { const r = document.querySelector('section[data-panel=roster] [data-spawnres]'); const b = document.querySelector(${JSON.stringify(BUTTON)});
  return {cls: r.className, text: r.textContent, hidden: r.hidden, disabled: !!b && b.disabled}; })()`;     // a started chair has no spawn button left
const settled = async (p, want) => {
  let r;
  for (let i = 0; i < 40; i++) { r = await p.ev(line); if (!r.hidden && want.test(r.text)) return r; await sleep(250); }
  return r;
};
const finish = (p) => { if (p.logs.length) { console.log(p.logs.join("\n")); fails++; } return p.close(); };

// ---- a. click: admitted, the line says starting, then the result event paints ok ----
{
  const p = await open(base + "&spawn=ok");
  await p.ev(`document.querySelector(${JSON.stringify(BUTTON)}).click()`);
  const early = await p.ev(line);
  check("a the click answers at once: starting line, button disabled", /starting…/.test(early.text) && early.disabled, early);
  const done = await settled(p, /\bup headless\b/);
  check("a the result event paints ok with pid and session", /\bok\b/.test(done.cls) && /pid \d+/.test(done.text), done);
  await finish(p);
}
// ---- b. a reload mid-start: the running job is found again, and its result renders ----
{
  const p = await open(base + "&spawnstate=running");
  const early = await p.ev(line);
  check("b after a reload the spinner is back and the button is held", /starting…/.test(early.text) && early.disabled, early);
  const done = await settled(p, /\bup headless\b/);
  check("b the running job's result renders when it lands", /\bok\b/.test(done.cls) && !done.disabled, done);
  await finish(p);
}
// ---- c. a second start while one runs attaches to it: no second spawn ----
{
  const p = await open(base + "&spawnstate=running");
  const got = await p.ev(`(async () => { const {startSpawn} = await import("/web/panels/spawnwait.js"); const {api} = await import("/web/room.js");
    const row = await startSpawn("/api/chair/spawn", {chair: "c1"}); const rep = await api.get("/api/spawns");
    return {id: row.id, state: row.state, ok: row.ok, latest: rep.latest.c1.id}; })()`);
  check("c the second start attached to the running id and started nothing", got.id === "Sfixrun" && got.state === "done" && got.ok === true && got.latest === "Sfixrun", got);
  await finish(p);
}
// ---- d. a job a daemon restart killed reads interrupted, not a spinner and not an older ok ----
{
  const p = await open(base + "&spawnstate=interrupted");
  const r = await settled(p, /interrupted/);
  check("d interrupted, outcome unknown: amber, no spinner, button free", /\bwarn\b/.test(r.cls) && /interrupted, outcome unknown/.test(r.text) && !/starting…/.test(r.text) && !r.disabled, r);
  await finish(p);
}
console.log(fails ? `\n${fails} FAILED` : "\nALL PASS");
record("spawn_async", checks - fails, checks);
setTimeout(() => process.exit(fails ? 1 : 0), 300);
