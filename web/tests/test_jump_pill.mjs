// test_jump_pill.mjs — owner 49272: the Conversation pane's "N new ↓" pill sits in the message FEED, clear of the input
// box below it. Measured from real rects on the cockpit's centre pane (the split Conversation lane) and on the
// standalone chair page (the one-column reader), both on fixtures.
// Run: node web/tests/test_jump_pill.mjs [cockpit-url] [cdp-port]   (headless Chrome first; see web/tools/shot.mjs)
// Records its result on the test board as web.jump_pill (web/tools/testboard.mjs).
import {record} from "../tools/testboard.mjs";
import {CDP_PORT} from "./cdp_port.mjs";
// 🔴 Aborts unless every URL carries fixtures=1: nothing here may reach the live daemon.
const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", port = process.argv[3] || CDP_PORT;
const chairUrl = new URL("/web/chair.html?chair=oc&fixtures=1", base).href;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let fails = 0, checks = 0;
const check = (name, ok, got) => { console.log(`${ok ? "PASS" : "FAIL"} ${name}${got !== undefined ? " :: " + JSON.stringify(got) : ""}`); checks++; if (!ok) fails++; };

async function measure(url, lane) {
  if (!/[?&]fixtures=1\b/.test(url)) { console.error("ABORT: not a fixtures URL: " + url); process.exit(2); }
  const t = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
  const ws = new WebSocket(t.webSocketDebuggerUrl);
  let id = 0; const pending = new Map(), errors = [];
  ws.addEventListener("message", (m) => { const msg = JSON.parse(m.data);
    if (msg.id && pending.has(msg.id)) { const {res, rej} = pending.get(msg.id); pending.delete(msg.id); msg.error ? rej(new Error(msg.error.message)) : res(msg.result); }
    if (msg.method === "Runtime.exceptionThrown") errors.push(msg.params.exceptionDetails.exception?.description || msg.params.exceptionDetails.text); });
  await new Promise((r) => ws.addEventListener("open", r));
  const send = (method, params = {}) => new Promise((res, rej) => { const i = ++id; pending.set(i, {res, rej}); ws.send(JSON.stringify({id: i, method, params})); });
  try {
    await send("Runtime.enable");
    await send("Emulation.setDeviceMetricsOverride", {width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false});
    await send("Page.navigate", {url});
    await sleep(3500);
    // Show the pill the way followTail does (display:block with a count), then read where it actually lands.
    const r = await send("Runtime.evaluate", {returnByValue: true, expression: `(() => {
      const root = document.querySelector(${JSON.stringify(lane)});
      const feed = root?.querySelector('[data-conversation]'), jump = root?.querySelector('.jump'), say = root?.querySelector('[data-say]');
      if (!feed || !jump || !say) return {error: 'missing', feed: !!feed, jump: !!jump, say: !!say};
      jump.textContent = '3 new ↓'; jump.style.display = 'block';
      const box = (el) => { const b = el.getBoundingClientRect(); return {top: Math.round(b.top), bottom: Math.round(b.bottom), left: Math.round(b.left), right: Math.round(b.right)}; };
      return {jump: box(jump), feed: box(feed), say: box(say), feedScrolls: getComputedStyle(feed).overflowY};
    })()`});
    return {got: r.result.value, errors};
  } finally {
    await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`);
    ws.close();
  }
}

for (const [name, url, lane] of [["cockpit centre Conversation lane", base, '.panel[data-panel="center"] .conversation-lane'],
                                 ["standalone chair page", chairUrl, ".panel > .body"]]) {
  const {got, errors} = await measure(url, lane);
  if (got?.error) { check(`${name}: feed, pill and input box all render`, false, got); continue; }
  check(`${name}: the pill ends above the input box`, got.jump.bottom <= got.say.top, got);
  check(`${name}: the pill sits inside the feed`, got.jump.top >= got.feed.top && got.jump.bottom <= got.feed.bottom
        && got.jump.left >= got.feed.left && got.jump.right <= got.feed.right);
  // The wrapper must not let the feed grow over the input: it stays a bounded scroll box above it.
  check(`${name}: the feed stays a scroll box above the input`, got.feedScrolls === "auto" && got.feed.bottom <= got.say.top + 1);
  check(`${name}: no page exceptions`, !errors.length, errors);
}
console.log(`${checks - fails}/${checks} passed`);
record("jump_pill", checks - fails, checks);
process.exitCode = fails ? 1 : 0;
