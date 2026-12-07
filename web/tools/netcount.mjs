// netcount.mjs — count the requests a page makes to one path, AFTER it has settled.
// Built for board #18: the broadcast box used to re-pull up to 500 stream events on every state
// tick; after the fix it must make none. The page's own start-up paging is excluded by the settle.
// usage: node netcount.mjs <url> <path-substring> [settleMs] [watchMs] [port]
//   (Chrome must already be running; see shot.mjs for the launch line)
import {CDP_PORT} from "../tests/cdp_port.mjs";
const [url, needle, settleMs = "9000", watchMs = "60000", port = CDP_PORT] = process.argv.slice(2);
if (!url || !needle) { console.error("usage: node netcount.mjs <url> <path-substring> [settleMs] [watchMs] [port]"); process.exit(2); }

const t = await (await fetch(`http://127.0.0.1:${port}/json/new?${encodeURIComponent(url)}`, {method: "PUT"})).json();
const ws = new WebSocket(t.webSocketDebuggerUrl);
let id = 0; const pending = new Map();
const send = (method, params = {}) => new Promise((res, rej) => { const i = ++id; pending.set(i, {res, rej}); ws.send(JSON.stringify({id: i, method, params})); });
let phase = "settle";
const hits = {settle: [], watch: []};
ws.addEventListener("message", (m) => {
  const msg = JSON.parse(m.data);
  if (msg.id && pending.has(msg.id)) { const {res, rej} = pending.get(msg.id); pending.delete(msg.id);
    msg.error ? rej(new Error(msg.error.message)) : res(msg.result); return; }
  if (msg.method === "Network.requestWillBeSent" && msg.params.request.url.includes(needle))
    hits[phase].push(msg.params.request.url.replace(/^https?:\/\/[^/]+/, ""));
});
await new Promise((r) => ws.addEventListener("open", r));
await send("Network.enable");
await send("Page.reload");                       // the tab loaded before Network was on; count from a clean load
await new Promise((r) => setTimeout(r, Number(settleMs)));
phase = "watch";
await new Promise((r) => setTimeout(r, Number(watchMs)));
console.log(`settle (${Number(settleMs) / 1000}s): ${hits.settle.length} request(s) to '${needle}'`);
console.log(`watch  (${Number(watchMs) / 1000}s): ${hits.watch.length} request(s) to '${needle}'`);
for (const u of hits.watch.slice(0, 20)) console.log("  " + u);
await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`);
ws.close(); setTimeout(() => process.exit(0), 300);   // exiting inside close trips a libuv assert on Windows
