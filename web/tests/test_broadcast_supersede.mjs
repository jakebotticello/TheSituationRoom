// sup18.mjs — board #18 on FIXTURES: the supersede label is the daemon's field and nothing else.
// Run: node web/tests/test_broadcast_supersede.mjs [url]   (headless Chrome on :9333 first; see web/tools/shot.mjs)
// Records its result on the test board as web.broadcast_supersede (web/tools/testboard.mjs).
import {record} from "../tools/testboard.mjs";
import {CDP_PORT} from "./cdp_port.mjs";
// (1) label == state.arcs[].supersede_target  (2) a Desk answer, newer than the last broadcast,
// does NOT move it  (3) the owner's own broadcast DOES move it to the new file  (4) the echo names the target.
// Aborts unless the page is in fixtures mode: nothing here may POST to the live daemon.
const [url = "http://127.0.0.1:8787/?fixtures=1", port = CDP_PORT] = process.argv.slice(2);
if (!/[?&]fixtures=1\b/.test(url)) { console.error("ABORT: not a fixtures URL"); process.exit(2); }
const t = await (await fetch(`http://127.0.0.1:${port}/json/new?${encodeURIComponent(url)}`, {method: "PUT"})).json();
const ws = new WebSocket(t.webSocketDebuggerUrl);
let id = 0; const pending = new Map(); const logs = [];
const send = (method, params = {}) => new Promise((res, rej) => { const i = ++id; pending.set(i, {res, rej}); ws.send(JSON.stringify({id: i, method, params})); });
ws.addEventListener("message", (m) => { const msg = JSON.parse(m.data);
  if (msg.id && pending.has(msg.id)) { const {res, rej} = pending.get(msg.id); pending.delete(msg.id); msg.error ? rej(new Error(msg.error.message)) : res(msg.result); }
  if (msg.method === "Runtime.exceptionThrown") logs.push("EXCEPTION " + (msg.params.exceptionDetails.exception?.description || msg.params.exceptionDetails.text));
  if (msg.method === "Runtime.consoleAPICalled" && msg.params.type === "error") logs.push("console.error " + msg.params.args.map((a) => a.value ?? a.description).join(" "));
});
await new Promise((r) => ws.addEventListener("open", r));
await send("Runtime.enable");
const ev = async (expr) => { const r = await send("Runtime.evaluate", {expression: expr, returnByValue: true, awaitPromise: true});
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text); return r.result.value; };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
await sleep(4000);

const read = `(async () => {
  if (!/[?&]fixtures=1/.test(location.search)) throw new Error("not fixtures");
  const fx = await import("/web/fixtures.js?fixtures=1");
  const s = await fx.get("/api/state");
  const box = document.querySelector("[data-sup-text]").closest(".bc");
  const arc = box.querySelector("[data-arc]").value;
  return {arc, field: (s.arcs.find((a) => a.arc === arc) || {}).supersede_target ?? null,
          label: box.querySelector("[data-sup-text]").textContent, disabled: box.querySelector("[data-supersedes]").disabled};
})()`;
let fails = 0, checks = 0;
const check = (name, ok, got) => { console.log(`${ok ? "PASS" : "FAIL"} ${name} :: ${JSON.stringify(got)}`); checks++; if (!ok) fails++; };

const a = await ev(read);
check("1 label == daemon field", a.label === (a.field ? `Previous broadcast ${a.field}` : "No previous broadcast on this project to supersede.") && a.disabled === !a.field, a);

// A Desk answer from the owner, numbered AFTER the last broadcast.
const d = await ev(`(async () => {
  const fx = await import("/web/fixtures.js?fixtures=1");
  const s = await fx.get("/api/state"); const ask = s.desk[0];
  const r = await fx.post("/api/desk/answer", {ask: ask.ask, answers: ask.items.filter((i) => i.state === "open").map((i) => ({tag: i.tag, disposition: "done", text: "sup18"}))});
  return r.filename;
})()`);
await sleep(1500);
const b = await ev(read);
check("2 Desk answer " + d + " does not move the target", b.label === a.label && b.field === a.field && !/_to_all_/.test(d), {desk: d, ...b});

// The owner's own broadcast, through the real Send button, with supersedes ticked.
await ev(`(() => { const box = document.querySelector("[data-sup-text]").closest(".bc");
  box.querySelector("[data-body]").value = "sup18 check"; box.querySelector("[data-supersedes]").click();
  box.querySelector("[data-send]").click(); })()`);
await sleep(2500);
const c = await ev(read);
const result = await ev(`document.querySelector("[data-sup-text]").closest(".bc").querySelector(".result").textContent`);
const wrote = (result.match(/(from_jake_to_all_\d+\.md) \(#\d+\) written/) || [])[1];
check("3 own broadcast moves the target to the new file", c.field === wrote && c.label === `Previous broadcast ${wrote}`, {wrote, ...c});
check("4 echo names the retired file", result.includes(`It supersedes ${a.field}.`), result);
if (logs.length) { console.log(logs.join("\n")); fails++; } else console.log("page console: clean");
console.log(fails ? `\n${fails} FAILED` : "\nALL PASS");
record("broadcast_supersede", checks - fails, checks);
// Exiting inside the socket's close trips a libuv assert on Windows (exit -1073740791 after ALL PASS, cc1 9-23):
// close, then exit on a timer, as the other suites do.
await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`); ws.close(); setTimeout(() => process.exit(fails ? 1 : 0), 300);
