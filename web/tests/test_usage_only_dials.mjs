// The shared usage strip shows dials and labels in the normal and Steward windows.
// Run with run_page.mjs against a static server of this worktree's fixtures page.
import {CDP_PORT} from "./cdp_port.mjs";
import {isFixturesUrl} from "./fixtures_url.mjs";

const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1&as=steward";
const port = process.argv[3] || CDP_PORT;
if (!isFixturesUrl(base)) throw new Error("fixtures URL required");
const plain = base.replace(/&as=steward/, "");
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(target.webSocketDebuggerUrl);
const pending = new Map();
let nextId = 0;
ws.addEventListener("message", ({data}) => {
  const message = JSON.parse(data);
  if (!message.id || !pending.has(message.id)) return;
  const {resolve, reject} = pending.get(message.id);
  pending.delete(message.id);
  message.error ? reject(new Error(message.error.message)) : resolve(message.result);
});
await new Promise((resolve) => ws.addEventListener("open", resolve));
const send = (method, params = {}) => new Promise((resolve, reject) => {
  const id = ++nextId;
  pending.set(id, {resolve, reject});
  ws.send(JSON.stringify({id, method, params}));
});
const evalPage = async (expression) => {
  const result = await send("Runtime.evaluate", {expression, awaitPromise: true, returnByValue: true});
  if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
  return result.result.value;
};
await send("Runtime.enable");
await send("Network.enable");
await send("Network.setCacheDisabled", {cacheDisabled: true});

let passed = 0;
try {
  for (const [label, url] of [["Steward", base], ["normal", plain]]) {
    await send("Page.navigate", {url});
    let ready = false;
    for (let i = 0; i < 60; i++) {
      ready = await evalPage("import('/web/room.js').then(({room}) => Boolean(room.state && room.arc))").catch(() => false);
      if (ready) break;
      await sleep(250);
    }
    if (!ready) throw new Error(`${label}: fixtures page did not boot`);
    const got = await evalPage(`(async () => {
      const {room} = await import('/web/room.js');
      const old = room.state;
      const readAt = new Date(Date.now() - 3 * 3600000).toISOString();
      const resetAt = new Date(Date.now() + 5 * 86400000).toISOString();
      room.state = {...old, usage: {reporters: [{id: 'claude', label: 'Claude', read_at: readAt,
        windows: [{id: 'seven_day', label: 'Weekly', minutes: 10080, used_pct: 85, resets_at: resetAt}]}], absent: {}}};
      room.emit('state', room.state);
      const card = document.querySelector('#usage');
      const result = {shown: !card.hidden, text: card.textContent, label: card.querySelector('.usage-label')?.textContent,
        value: card.querySelector('.gauge-core strong')?.textContent,
        title: card.querySelector('.usage-gauge-wrap')?.title,
        extra: !!card.querySelector('.usage-age, .usage-meta, .usage-late, .usage-stale')};
      room.state = old;
      room.emit('state', old);
      return result;
    })()`);
    const ok = got.shown && got.label === "ClaudeWeekly" && got.value === "85%" &&
      !got.extra && !/STALE|reported|Last Updated|Readings are Current/.test(got.text) &&
      /STALE · reported 3h ago/.test(got.title);
    console.log(`${ok ? "PASS" : "FAIL"} ${label} usage strip ${JSON.stringify(got)}`);
    if (!ok) throw new Error(`${label}: usage strip has unexpected text`);
    passed++;
  }
} finally {
  await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
  ws.close();
}
console.log(`${passed}/2 usage window probes passed`);
