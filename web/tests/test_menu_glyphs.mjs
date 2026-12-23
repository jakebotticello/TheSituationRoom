// P53-6, the left-rail pictograms, on fixture bytes: the 13 files are the reviewed ones (pinned sha256), each rail item paints its own
// file through a 28 x 28 mask in the item's own colour (rest and selected), the slot and the item do not move when they load, a
// collapsed rail keeps every aria-label and badge, and a missing file or forced colours leave the Unicode fallback. The cache is off
// for the whole run, so the blocked-asset case fetches fresh and cannot pass on a cached copy.
// Run: node web/tests/test_menu_glyphs.mjs [fixtures-url] [cdp-port].
import {createHash} from "node:crypto";
import {record} from "../tools/testboard.mjs";
import {CDP_PORT} from "./cdp_port.mjs";

const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) { console.error("ABORT: fixtures URL required"); process.exit(2); }
const SHA = {   // cxarchitect's review.md, P53-6; revw VISUAL/SOURCE YES room:1498960
  dashboard: "d436829f71c259c0096908c1960ba3e47192f8114db093c1d06ad098973733c8", workroom: "7833fc6dd5f10bbd2d552eafca0cf63d804da5c0f1ce3e0aa8b29d048faa0d65",
  away: "a4ffb4964aba21f11b8f544f413e17e57d57f8fe2b339e4b9d1a79d13aff31a7", desk: "dcaa8558b0a580b2d51c020808c8890ac6fa5c870421d3d843d78cecd71ea490",
  tests: "5d56678ee98b01b98173ad8f7db9513f13bdfaeb9115d88eb7f5de7221b3cabe", stream: "166eaaa1a3e592ca80a9573e7aa6475cb671c34975683ac0256e93a314e558f9",
  board: "f74763eaed09c08732ad505184f864e4459d5ac94a4b1e9b2594dc43e9ba02eb", projects: "7ff0c13b8c5a515f669e1c8b6e7e0ca4a0117615d4bac6956dead91860dac062",
  steward: "4a17afba074586e820044de56b632abaa1e979aae79e0f190c18450efde0dcca", map: "311cd5f603e06c22fffea4c3ff387f9c20b5cc7e74f1ff02b898be4ca60a30ed",
  roster: "d1467377b611b076e2d4e29bc3ba12983fa0c587714b94c659bb5afe4fe7614b", broadcast: "b58f6e0bd695acb2d0d8dd590848100bb0c6d19e3aa74346d51c0cd0638666fd",
  settings: "ee1d665936d203d85178f5d0bd75e5148bfcbe3c9e005ffd23624e4076abe62f",
};
const KEYS = Object.keys(SHA);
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
const origin = new URL(base).origin;

// Load the page fresh and wait for the rail, then for `glyphs-on` (or a settle when it is expected to stay off).
async function load(expectOn) {
  await send("Page.navigate", {url: base});
  for (let i = 0; i < 40; i++) { if (await ev(`Boolean(document.querySelector('.nav-item[data-go]'))`)) break; await sleep(250); }
  if (expectOn) for (let i = 0; i < 40; i++) { if (await ev(`document.documentElement.classList.contains('glyphs-on')`)) break; await sleep(250); }
  else await sleep(1500);
}
const rail = () => ev(`[...document.querySelectorAll('.nav-item[data-go]')].map((item) => { const icon = item.querySelector('.nav-icon');
  const cs = getComputedStyle(icon), r = icon.getBoundingClientRect(), ir = item.getBoundingClientRect();
  return {key: item.dataset.go, mask: cs.maskImage || cs.webkitMaskImage, bg: cs.backgroundColor, color: getComputedStyle(item).color,
    fontSize: cs.fontSize, text: icon.textContent.trim(), w: r.width, h: r.height, itemH: ir.height, label: item.getAttribute('aria-label'), title: item.title}; })`);

await send("Runtime.enable");
await send("Network.enable");
await send("Network.setCacheDisabled", {cacheDisabled: true});
await send("Emulation.setDeviceMetricsOverride", {width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false});
try {
  // The files themselves.
  const bad = [];
  for (const [key, want] of Object.entries(SHA)) {
    const res = await fetch(`${origin}/web/assets/menu/${key}.png`);
    const got = createHash("sha256").update(Buffer.from(await res.arrayBuffer())).digest("hex");
    if (res.status !== 200 || res.headers.get("content-type") !== "image/png" || got !== want) bad.push({key, status: res.status, type: res.headers.get("content-type"), got});
  }
  check("all 13 files answer 200 image/png with the reviewed bytes", bad.length === 0, bad);

  // Loaded, expanded rail.
  await load(true);
  await ev(`localStorage.removeItem('tsar.cockpit.navCollapsed'); true`);
  const wasCollapsed = await ev(`document.body.classList.contains('nav-collapsed')`);
  if (wasCollapsed) await ev(`document.getElementById('navCollapse').click()`);
  await sleep(300);
  const on = await rail();
  check("glyphs-on is set once the 13 files load", await ev(`document.documentElement.classList.contains('glyphs-on')`), null);
  check("the rail has the 13 items", JSON.stringify(on.map((r) => r.key)) === JSON.stringify(KEYS), on.map((r) => r.key));
  check("each item masks its own file", on.every((r) => r.mask.includes(`/web/assets/menu/${r.key}.png`)), on.map((r) => [r.key, r.mask]));
  check("each slot is 28 x 28, expanded", on.every((r) => r.w === 28 && r.h === 28), on.map((r) => [r.key, r.w, r.h]));
  check("the Unicode text is out of sight while the art shows", on.every((r) => r.fontSize === "0px"), on.map((r) => r.fontSize));
  check("at rest each glyph is painted in its item's colour", on.every((r) => r.bg === r.color), on.map((r) => [r.key, r.bg, r.color]));

  // Selected.
  await ev(`document.querySelector('.nav-item[data-go="workroom"]').click()`);
  await sleep(300);
  const sel = await ev(`(() => { const item = document.querySelector('.nav-item.active'); const icon = item.querySelector('.nav-icon');
    return {key: item.dataset.go, bg: getComputedStyle(icon).backgroundColor, color: getComputedStyle(item).color}; })()`);
  check("a selected item's glyph takes its selected colour", sel.key === "workroom" && sel.bg === sel.color && sel.color !== on.find((r) => r.key === "workroom").color, sel);
  await ev(`document.querySelector('.nav-item[data-go="dashboard"]').click()`);

  // Collapsed rail.
  await ev(`document.getElementById('navCollapse').click()`);
  await sleep(300);
  const col = await rail();
  check("the rail is collapsed", await ev(`document.body.classList.contains('nav-collapsed')`), null);
  check("each slot is still 28 x 28, collapsed", col.every((r) => r.w === 28 && r.h === 28), col.map((r) => [r.key, r.w, r.h]));
  check("collapsed, every item keeps its accessible name", col.every((r) => r.label && r.label === r.title), col.map((r) => [r.key, r.label, r.title]));
  const badges = await ev(`['navAwayCount', 'navAskCount', 'navTestCount'].map((i) => { const b = document.getElementById(i); return b && getComputedStyle(b).position; })`);
  check("collapsed, the three badges are still anchored on their items", badges.every((p) => p === "absolute"), badges);
  await ev(`document.getElementById('navCollapse').click()`);        // back to expanded
  await sleep(300);

  // Forced colours: the mask goes and the text is back.
  await send("Emulation.setEmulatedMedia", {features: [{name: "forced-colors", value: "active"}]});
  await sleep(300);
  const forced = await rail();
  check("forced colours drop the mask and bring the text back", forced.every((r) => (r.mask === "none" || r.mask === "") && r.fontSize !== "0px" && r.text), forced.map((r) => [r.key, r.mask, r.fontSize, r.text]));
  await send("Emulation.setEmulatedMedia", {features: [{name: "forced-colors", value: "none"}]});

  // One file blocked, fetched fresh (the cache is off): glyphs-on stays off, the text is everywhere, nothing moves.
  await send("Network.setBlockedURLs", {urls: ["*/web/assets/menu/tests.png"]});
  await load(false);
  const off = await rail();
  check("with one file blocked glyphs-on stays off", !(await ev(`document.documentElement.classList.contains('glyphs-on')`)), null);
  check("with one file blocked every item shows its Unicode text", off.every((r) => r.text && r.fontSize !== "0px"), off.map((r) => [r.key, r.text, r.fontSize]));
  check("the slot and the item do not move between the two states", off.every((r, i) => r.w === on[i].w && r.h === on[i].h && r.itemH === on[i].itemH), off.map((r, i) => [r.key, r.itemH, on[i].itemH]));
  await send("Network.setBlockedURLs", {urls: []});
  check("no page exceptions", !errors.length, errors);
} finally {
  await ev(`localStorage.removeItem('tsar.cockpit.navCollapsed'); true`).catch(() => {});
  await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`); ws.close();
}
console.log(`${checks - fails}/${checks} passed`);
record("menu_glyphs", checks - fails, checks);
process.exitCode = fails ? 1 : 0;
