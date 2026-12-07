// P19 credential path, the browser pin: web/room.js sendPost sends redirect:"error", so a redirected POST rejects and
// X-Room-Token never reaches the redirect target. The page is the live one (not fixtures); CDP's Fetch domain answers the
// probe POST with a 302 to another origin, so the daemon is never hit. Without redirect:"error" Chrome would follow it
// and a second request to the target would pause. Run: node web/tests/test_redirect_error.mjs [page-url] [cdp-port].
import {record} from "../tools/testboard.mjs";
import {CDP_PORT} from "./cdp_port.mjs";

const base = process.argv[2] || "http://127.0.0.1:8787/", port = process.argv[3] || CDP_PORT;
if (/[?&]fixtures=1\b/.test(base)) { console.error("ABORT: the real page is required, fixtures mode skips sendPost"); process.exit(2); }
const PROBE = "/api/__redirect_probe", TARGET = "http://127.0.0.1:9/elsewhere";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let checks = 0, fails = 0;
const check = (name, ok, got) => { checks++; if (!ok) fails++; console.log(`${ok ? "PASS" : "FAIL"} ${name}${ok ? "" : ` (got ${JSON.stringify(got)})`}`); };
const t = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(t.webSocketDebuggerUrl), pending = new Map(), errors = [], paused = [];
let id = 0;
const send = (method, params = {}) => new Promise((res, rej) => { const i = ++id; pending.set(i, {res, rej}); ws.send(JSON.stringify({id: i, method, params})); });
ws.addEventListener("message", (m) => { const msg = JSON.parse(m.data);
  if (msg.id && pending.has(msg.id)) { const {res, rej} = pending.get(msg.id); pending.delete(msg.id);
    msg.error ? rej(new Error(msg.error.message)) : res(msg.result); }
  if (msg.method === "Runtime.exceptionThrown") errors.push(msg.params.exceptionDetails.text);
  if (msg.method === "Fetch.requestPaused") {
    const {requestId, request} = msg.params;
    paused.push({url: request.url, method: request.method, token: request.headers["X-Room-Token"] ?? null});
    // the probe gets a cross-origin 302; anything else (the redirect target, were it followed) is failed, never sent
    const answer = request.url.endsWith(PROBE)
      ? send("Fetch.fulfillRequest", {requestId, responseCode: 302, responseHeaders: [{name: "Location", value: TARGET}]})
      : send("Fetch.failRequest", {requestId, errorReason: "Failed"});
    answer.catch(() => {});
  } });
await new Promise((r) => ws.addEventListener("open", r));
const ev = async (expression) => { const r = await send("Runtime.evaluate", {expression, returnByValue: true, awaitPromise: true});
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text); return r.result.value; };
await send("Runtime.enable");
await send("Page.navigate", {url: base});
for (let i = 0; i < 40; i++) { if (await ev(`import('/web/room.js').then(({room}) => Boolean(room.state && room.arc))`)) break; await sleep(250); }
try {
  await send("Fetch.enable", {patterns: [{urlPattern: `*${PROBE}*`}, {urlPattern: "http://127.0.0.1:9/*"}]});
  const out = await ev(`import('/web/room.js').then(({api}) => api.post('${PROBE}', {x: 1}).then((v) => ({ok: true, v}), (e) => ({ok: false, name: e.name, message: String(e.message)})))`);
  check("the probe reached the browser's network layer once, with the token", paused.filter((p) => p.url.endsWith(PROBE)).length === 1
    && !!paused.find((p) => p.url.endsWith(PROBE))?.token, paused);
  check("a redirected POST rejects", out.ok === false, out);
  check("no request reached the redirect target", !paused.some((p) => p.url.startsWith("http://127.0.0.1:9/")), paused);
  check("no page exceptions", !errors.length, errors);
} finally {
  await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`); ws.close();
}
console.log(`${checks - fails}/${checks} passed`);
record("redirect_error", checks - fails, checks);
process.exitCode = fails ? 1 : 0;
