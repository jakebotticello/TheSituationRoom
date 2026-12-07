// shot.mjs — screenshot a page that holds an SSE connection open.
// --virtual-time-budget never fires on such a page (the network never goes idle), so drive Chrome
// over the DevTools protocol instead: open the tab, wait a real wall-clock delay, capture, close.
// usage: node shot.mjs <url> <out.png> [waitMs] [port]
// Chrome first, with a throwaway profile so the owner's browser is never touched, and stop it by ITS pid after:
//   chrome --headless=new --remote-debugging-port=9333 --user-data-dir=<scratch>\cdp --window-size=3840,1080 about:blank
import {CDP_PORT} from "../tests/cdp_port.mjs";
const [url, out, waitMs = "9000", port = CDP_PORT] = process.argv.slice(2);
const fs = await import("node:fs/promises");

const targets = await (await fetch(`http://127.0.0.1:${port}/json/new?${encodeURIComponent(url)}`, {method: "PUT"})).json();
const ws = new WebSocket(targets.webSocketDebuggerUrl);
let id = 0;
const pending = new Map();
const send = (method, params = {}) => new Promise((res, rej) => { const i = ++id; pending.set(i, {res, rej}); ws.send(JSON.stringify({id: i, method, params})); });
ws.addEventListener("message", (m) => {
  const msg = JSON.parse(m.data);
  if (msg.id && pending.has(msg.id)) { const {res, rej} = pending.get(msg.id); pending.delete(msg.id);
    msg.error ? rej(new Error(msg.method + ": " + msg.error.message)) : res(msg.result); }
});
const logs = [];
await new Promise((r) => ws.addEventListener("open", r));
await send("Runtime.enable");
ws.addEventListener("message", (m) => { const msg = JSON.parse(m.data);
  if (msg.method === "Runtime.consoleAPICalled" && ["error", "warning"].includes(msg.params.type))
    logs.push(msg.params.type + ": " + msg.params.args.map((a) => a.value ?? a.description ?? a.type).join(" "));
  if (msg.method === "Runtime.exceptionThrown") logs.push("EXCEPTION: " + (msg.params.exceptionDetails.exception?.description || msg.params.exceptionDetails.text));
});
await new Promise((r) => setTimeout(r, Number(waitMs)));
const shot = await send("Page.captureScreenshot", {format: "png", captureBeyondViewport: false});
await fs.writeFile(out, Buffer.from(shot.data, "base64"));
console.log(`wrote ${out}`);
if (logs.length) console.log("PAGE CONSOLE:\n" + logs.slice(0, 20).join("\n")); else console.log("page console: clean");
await fetch(`http://127.0.0.1:${port}/json/close/${targets.id}`);
// Let the loop drain instead of process.exit(): exiting with the socket still closing trips a libuv assert (exit 9) on Node 24.
await new Promise((resolve) => { ws.addEventListener("close", resolve, {once: true}); ws.close(); setTimeout(resolve, 1000); });
process.exitCode = 0;
