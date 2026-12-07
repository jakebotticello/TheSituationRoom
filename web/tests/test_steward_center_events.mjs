// P36 Stew console (orch 818598): a handoff successor has no spawn event, so the center's transcript read fails with "no spawn event for
// session ...". In the Steward window the center falls back to the bound row's room events (events follows the bound row on every
// bind and pin); in an ordinary room window the loud "transcript unreadable" error stays. Each run fails the transcript read, pins
// another session in the center's picker, and reads what the center shows.
import {CDP_PORT} from "./cdp_port.mjs";
import {isFixturesUrl} from "./fixtures_url.mjs";
const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!isFixturesUrl(base)) throw new Error("REFUSED: steward center events test requires fixtures=1");
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
try { if (!(await fetch(base, {signal: AbortSignal.timeout(3000)})).ok) throw new Error("not ok"); }
catch (e) { throw new Error(`REFUSED: nothing serves ${base} (${e.message}); start the server or pass a base`); }
const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(target.webSocketDebuggerUrl);
let nextId = 0; const pending = new Map(), errors = [];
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
const evaluate = async (expression) => (await send("Runtime.evaluate", {returnByValue: true, awaitPromise: true, expression})).result.value;
const probe = `(async () => {
  const {api} = await import('/web/room.js');
  const get = api.get;
  api.get = async (path, ...rest) => { if (/[/]transcript/.test(path)) throw new Error('no transcript: no spawn event for session 01a19301'); return get.call(api, path, ...rest); };
  const center = document.querySelector('[data-panel="center"] [data-chair]');
  const sessions = [...center.options].map((o) => o.value).filter(Boolean);
  if (!sessions.length) return {sessions: 0};
  center.value = sessions[sessions.length - 1]; center.dispatchEvent(new Event('change', {bubbles: true}));
  const panel = document.querySelector('[data-panel="center"]');
  // The failing read comes from the next poll tick (POLL_MS 2000), so wait for the outcome (the loud error or the events fallback) rather than a fixed beat.
  for (let waited = 0; waited < 8000; waited += 250) {
    if (panel.querySelector('.err') || /room events/.test(panel.querySelector('[data-sid]')?.textContent || '')) break;
    await new Promise((r) => setTimeout(r, 250));
  }
  const sid = panel.querySelector('[data-sid]')?.textContent || '';
  const loud = !!panel.querySelector('.error, .err, [data-error]') || /transcript unreadable/.test(panel.textContent);
  api.get = get;
  return {sessions: sessions.length, sid, loud};
})()`;
const out = {};
await send("Page.navigate", {url: base + "&as=steward"}); await sleep(2500);
out.steward = await evaluate(probe);
await send("Page.navigate", {url: base}); await sleep(2500);
out.plain = await evaluate(probe);
console.log(JSON.stringify(out));
const failures = [];
if (!out.steward?.sessions) failures.push("steward: the center picker offered no session to pin");
else if (!/room events/.test(out.steward.sid)) failures.push(`steward: the center did not fall back to room events: ${JSON.stringify(out.steward)}`);
else if (out.steward.loud) failures.push("steward: the loud transcript error still shows");
if (!out.plain?.sessions) failures.push("plain: the center picker offered no session to pin");
else if (/room events/.test(out.plain.sid) || !out.plain.loud) failures.push(`plain: the ordinary window must keep the loud error: ${JSON.stringify(out.plain)}`);
if (errors.length) failures.push("page errors: " + errors.join(" | "));
ws.close(); await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`).catch(() => {});
if (failures.length) { console.error("FAIL\n" + failures.join("\n")); process.exit(1); }
console.log("OK");
