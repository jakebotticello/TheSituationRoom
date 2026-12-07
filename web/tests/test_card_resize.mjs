// P22-20 (orch#54): a Control card resizes by its grip. Real mouse events on fixture bytes: a default card carries no stored size; a drag
// changes its spans live, survives a repaint tick, and is stored on release; a reload keeps it; a double-click resets one card and
// "Reset sizes" all; a size stored for another arc does not apply; a stored out-of-range size is clamped. Run: node web/tests/test_card_resize.mjs [fixtures-url] [cdp-port].
import {record} from "../tools/testboard.mjs";
import {CDP_PORT} from "./cdp_port.mjs";

const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) { console.error("ABORT: fixtures URL required"); process.exit(2); }
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let checks = 0, fails = 0;
const check = (name, ok, got) => { checks++; if (!ok) fails++; console.log(`${ok ? "PASS" : "FAIL"} ${name}${ok ? "" : ` (got ${JSON.stringify(got)})`}`); };
const t = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(t.webSocketDebuggerUrl), pending = new Map(), errors = [];
let id = 0;
ws.addEventListener("message", (m) => { const msg = JSON.parse(m.data);
  if (msg.id && pending.has(msg.id)) { const {res, rej} = pending.get(msg.id); pending.delete(msg.id);
    msg.error ? rej(new Error(msg.error.message)) : res(msg.result); }
  if (msg.method === "Runtime.exceptionThrown") errors.push(msg.params.exceptionDetails.text); });
await new Promise((r) => ws.addEventListener("open", r));
const send = (method, params = {}) => new Promise((res, rej) => { const i = ++id; pending.set(i, {res, rej}); ws.send(JSON.stringify({id: i, method, params})); });
const ev = async (expression) => { const r = await send("Runtime.evaluate", {expression, returnByValue: true, awaitPromise: true});
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text); return r.result.value; };
const ARC = "HARNESS_tsar", KEY = "tsar.control.sizes." + ARC;
const settle = () => sleep(700);
const card = (name) => ev(`(() => { const c = document.querySelector('[data-card="${name}"]'); if (!c) return null;
  return {col: getComputedStyle(c).gridColumnStart, inline: c.getAttribute("style") || ""}; })()`);
const mouse = (type, x, y) => send("Input.dispatchMouseEvent", {type, x, y, button: "left", buttons: type === "mouseReleased" ? 0 : 1, clickCount: 1});
const gripAt = (name) => ev(`(() => { const r = document.querySelector('[data-card="${name}"] [data-resize]').getBoundingClientRect(); return {x: r.x + r.width / 2, y: r.y + r.height / 2}; })()`);
const setStore = (value) => ev(`localStorage.setItem(${JSON.stringify(KEY)}, ${JSON.stringify(JSON.stringify(value))})`);
const setArc = () => ev(`import('/web/room.js').then(({room}) => room.setArc(${JSON.stringify(ARC)}))`);
await send("Runtime.enable");
await send("Emulation.setDeviceMetricsOverride", {width: 1920, height: 1000, deviceScaleFactor: 1, mobile: false});
await send("Page.navigate", {url: base});
for (let i = 0; i < 40; i++) { if (await ev(`import('/web/room.js').then(({room}) => Boolean(room.state && room.arc))`)) break; await sleep(250); }
try {
  await setStore({});
  await setArc(); await sleep(800);
  let d = await card("tests");
  check("a card with no stored size carries no inline size", d && d.inline === "" && /span 4/.test(d.col), d);
  const g = await gripAt("tests");
  await mouse("mousePressed", g.x, g.y); await mouse("mouseMoved", g.x - 120, g.y + 40);
  d = await card("tests");
  check("dragging the grip changes the card's spans live", /--cs/.test(d.inline), d);
  await sleep(3500);                                   // a state tick passes mid-drag: the card must not be rebuilt
  check("a repaint tick during the drag does not undo it", /--cs/.test((await card("tests")).inline));
  await mouse("mouseReleased", g.x - 120, g.y + 40);
  await settle();
  const after = await card("tests"), keep = JSON.parse(await ev(`localStorage.getItem(${JSON.stringify(KEY)})`));
  check("release stores the size and the repaint redraws it from the store", keep?.tests && after.inline.includes(`--cs:${keep.tests.c}`), {after, keep});
  await send("Page.reload"); await sleep(2500);
  check("the size survives a reload", (await card("tests"))?.inline.includes(`--cs:${keep.tests.c}`), await card("tests"));
  await ev(`document.querySelector('[data-card="tests"] [data-resize]').dispatchEvent(new MouseEvent("dblclick", {bubbles: true}))`);
  await settle();
  check("a double-click on the grip resets that card", (await card("tests")).inline === "", await card("tests"));
  await setStore({tests: {c: 5, r: 12}, signal: {c: 6, r: 20}});
  await setArc(); await settle();
  check("stored sizes apply to several cards", (await card("tests")).inline.includes("--cs:5") && (await card("signal")).inline.includes("--cs:6"));
  await ev(`document.querySelector("[data-resize-reset]").click()`);
  await settle();
  check("Reset sizes clears every card", (await card("tests")).inline === "" && !/--(cs|rs)/.test((await card("signal")).inline));   // --fit is the fitted default, not a stored size
  await ev(`localStorage.setItem("tsar.control.sizes.ELSEWHERE", ${JSON.stringify(JSON.stringify({tests: {c: 5, r: 12}}))})`);
  await setArc(); await settle();
  check("a size stored for another arc does not apply here", (await card("tests")).inline === "");
  await setStore({tests: {c: 99, r: 0}});
  await setArc(); await settle();
  check("an out-of-range stored size is clamped, never hides the card", /--cs:12;--rs:6/.test((await card("tests")).inline), await card("tests"));
  check("no page exceptions", !errors.length, errors);
} finally {
  await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`); ws.close();
}
console.log(`${checks - fails}/${checks} passed`);
record("card_resize", checks - fails, checks);
process.exitCode = fails ? 1 : 0;
