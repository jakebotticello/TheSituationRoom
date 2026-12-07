// G97 fix 2: transcript rows (.tx .ln) skip layout while offscreen (content-visibility: auto, as stream's .ev), and the tail stays pinned
// when many rows are appended below a scrolled lane. Runs only against fixtures, on the standalone chair page. The pin is the one followTail
// makes: scrollTop = scrollHeight, then again on the next frame (web/panel.js pin).
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: the row content-visibility test requires fixtures=1");
const url = new URL("/web/chair.html?chair=oc&fixtures=1", base).href;
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(target.webSocketDebuggerUrl);
let nextId = 0; const pending = new Map(), logs = [];
ws.addEventListener("message", (message) => {
  const item = JSON.parse(message.data);
  if (item.id && pending.has(item.id)) {
    const {resolve, reject} = pending.get(item.id); pending.delete(item.id);
    item.error ? reject(new Error(item.error.message)) : resolve(item.result);
  }
  if (item.method === "Runtime.exceptionThrown") logs.push(item.params.exceptionDetails.exception?.description || item.params.exceptionDetails.text);
});
await new Promise((resolve) => ws.addEventListener("open", resolve));
const send = (method, params = {}) => new Promise((resolve, reject) => {
  const id = ++nextId; pending.set(id, {resolve, reject}); ws.send(JSON.stringify({id, method, params}));
});
await send("Runtime.enable");
await send("Emulation.setDeviceMetricsOverride", {width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false, screenWidth: 1920, screenHeight: 1080});
await send("Page.navigate", {url}); await sleep(3000);
const result = await send("Runtime.evaluate", {awaitPromise: true, returnByValue: true, expression: `(async () => {
  const frame = () => new Promise((r) => requestAnimationFrame(() => r()));
  const scroll = document.querySelector('.scroll.tx');
  const out = {host: !!scroll};
  if (!out.host) return out;
  const pin = () => { scroll.scrollTop = scroll.scrollHeight; requestAnimationFrame(() => { scroll.scrollTop = scroll.scrollHeight; }); };
  const rows = [];
  for (let i = 0; i < 400; i++) {
    const row = document.createElement('div');
    row.className = 'ln assistant probe-row';
    const text = document.createElement('span');                  // the skipped contents are the row's children: the row itself is never "skipped"
    text.textContent = 'probe row ' + i + ' ' + 'lorem ipsum dolor sit amet '.repeat(1 + (i % 7) * 4);
    row.appendChild(text);
    scroll.appendChild(row); rows.push(row); pin();
    if (i % 50 === 49) await frame();
  }
  await frame(); await frame(); await frame();
  out.cv = getComputedStyle(rows[0]).contentVisibility;
  out.firstSkipped = rows[0].firstChild.checkVisibility({contentVisibilityAuto: true}) === false;
  out.lastShown = rows[rows.length - 1].firstChild.checkVisibility({contentVisibilityAuto: true}) === true;
  out.gap = Math.round(scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight);
  out.scrolls = scroll.scrollHeight > scroll.clientHeight * 2;
  return out;
})()`});
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });
if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
const got = result.result.value;
const ok = got.host && got.cv === "auto" && got.firstSkipped && got.lastShown && got.scrolls && got.gap >= 0 && got.gap <= 2 && !logs.length;
console.log(`${ok ? "PASS" : "FAIL"} offscreen transcript rows skip layout and the tail stays pinned after 400 appends :: ${JSON.stringify(got)}`);
if (!ok) process.exitCode = 1;
