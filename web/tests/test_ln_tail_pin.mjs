// G97 fix 2b: a bulk load of transcript rows must leave the lane at its tail. The page's real followTail (web/panel.js) is attached to a fresh
// .scroll.tx box, 200 rows of mixed height (most conversation-sized, some tall) land in ONE fragment as poll() appends them, then tail.added(200).
// With rows that skip layout while offscreen the first pin can land short of the real bottom; this asserts the gap is under 80 px after 3 frames
// and that the tail is still being followed. Runs only against fixtures, on the standalone chair page.
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: the tail pin test requires fixtures=1");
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
  const {followTail} = await import('/web/panel.js');
  const frame = () => new Promise((r) => requestAnimationFrame(() => r()));
  const box = document.createElement('div');
  box.className = 'scroll tx';
  box.style.cssText = 'position:fixed;left:20px;top:20px;width:380px;height:420px;z-index:99999;background:#000;';
  document.body.appendChild(box);
  const jump = document.createElement('button');
  const tail = followTail(box, jump);
  await frame();
  const words = 'the quick brown fox jumps over the lazy dog while the transcript row wraps across several lines of text '.split(' ');
  const frag = document.createDocumentFragment();
  for (let i = 0; i < 200; i++) {
    const row = document.createElement('div');
    row.className = 'ln assistant';
    const n = i % 9 === 0 ? 150 : 25 + (i % 5) * 18;      // most rows 5-17 lines at this width, every ninth very tall
    const span = document.createElement('span');
    span.textContent = 'row ' + i + ' ' + Array.from({length: n}, (_, k) => words[(i + k) % words.length]).join(' ');
    row.appendChild(span);
    frag.appendChild(row);
  }
  box.appendChild(frag);
  tail.added(200);
  await frame(); await frame(); await frame();
  const out = {rows: box.children.length, gap: Math.round(box.scrollHeight - box.scrollTop - box.clientHeight), following: tail.following,
               tall: box.scrollHeight > box.clientHeight * 5, cv: getComputedStyle(box.firstChild).contentVisibility};
  box.remove();
  return out;
})()`});
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });
if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
const got = result.result.value;
const ok = got.rows === 200 && got.tall && got.gap >= 0 && got.gap < 80 && got.following && !logs.length;
console.log(`${ok ? "PASS" : "FAIL"} a bulk load of 200 mixed-height rows leaves the lane at its tail :: ${JSON.stringify(got)}`);
if (!ok) process.exitCode = 1;
