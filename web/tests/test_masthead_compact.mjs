// P39-5: the compact masthead as the owner sees it. Opens the fixtures page at 1920x1080 (two rows), 2240 (two rows), 2241 (one row) and 1081 (two
// rows, the lowest width the block covers), checks the seven cards, the row split, no page-level horizontal overflow and the Agents chip, and
// writes shot_masthead_1920.png (the ribbon alone) and shot_masthead_1920_page.png into the worktree root, for orch to read before the freeze.
// Run through run_page.mjs, never against the live daemon:
//   node web/tests/run_page.mjs test_masthead_compact.mjs http://127.0.0.1:8799/web/index.html?fixtures=1
import {writeFileSync} from "node:fs";
import path from "node:path";
import {fileURLToPath} from "node:url";
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: the masthead shots require fixtures=1");
const OUT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(target.webSocketDebuggerUrl);
let id = 0; const pending = new Map();
ws.addEventListener("message", (m) => { const it = JSON.parse(m.data); if (it.id && pending.has(it.id)) { const p = pending.get(it.id); pending.delete(it.id); it.error ? p.reject(new Error(it.error.message)) : p.resolve(it.result); } });
await new Promise((r) => ws.addEventListener("open", r));
const send = (method, params = {}) => new Promise((resolve, reject) => { const n = ++id; pending.set(n, {resolve, reject}); ws.send(JSON.stringify({id: n, method, params})); });
const js = async (expression) => {
  const out = await send("Runtime.evaluate", {expression, awaitPromise: true, returnByValue: true});
  if (out.exceptionDetails) throw new Error(out.exceptionDetails.exception?.description || out.exceptionDetails.text);
  return out.result.value;
};
await send("Runtime.enable"); await send("Page.enable");
await send("Network.enable"); await send("Network.setCacheDisabled", {cacheDisabled: true});

// The seven cards' top and bottom edges, the ribbon's box, the page's horizontal overflow and the Agents chips, read in one go.
const READ = `(() => {
  const sel = ["#projectProgress", "#walk", "#buildTelemetry", "#usage", ".agents-card", ".desk-card", ".hours-card"];
  const cards = sel.map((s) => { const e = document.querySelector(s); if (!e) return {s, missing: true}; const b = e.getBoundingClientRect(); return {s, top: Math.round(b.top), bottom: Math.round(b.bottom), width: Math.round(b.width), shown: b.width > 0 && b.height > 0}; });
  const r = document.querySelector(".status-ribbon").getBoundingClientRect();
  const nodes = [...document.querySelectorAll(".agent-node")].map((n) => ({full: n.querySelector(".a-full").textContent, short: n.querySelector(".a-short").textContent, label: n.getAttribute("aria-label"), shortShown: getComputedStyle(n.querySelector(".a-short")).display !== "none", fullShown: (() => { const b = n.querySelector(".a-full").getBoundingClientRect(); return b.width > 4 && b.height > 4; })(), fontPx: parseFloat(getComputedStyle(n).fontSize)}));
  return {cards, ribbon: {x: r.x, y: r.y, width: r.width, height: r.height}, overflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth, nodes};
})()`;
const checks = [], rowsOf = (cards) => new Set(cards.map((c) => c.top)).size;
const at = async (width, height) => {
  await send("Emulation.setDeviceMetricsOverride", {width, height, deviceScaleFactor: 1, mobile: false});
  await send("Page.navigate", {url: base}); await sleep(3500);
  return js(READ);
};

const w1920 = await at(1920, 1080);
const shown = w1920.cards.filter((c) => c.shown);
// The fixtures carry no usage reading, so Usage is hidden by design (usage.render returns ""); every other card must draw.
const usageHidden = w1920.cards.find((c) => c.s === "#usage").shown === false;
checks.push({name: "1920: all seven cards are drawn (Usage only when a reading exists)", ok: shown.length === (usageHidden ? 6 : 7) && w1920.cards.filter((c) => c.s !== "#usage").every((c) => c.shown), got: w1920.cards});
const row1 = w1920.cards.slice(0, 4).filter((c) => c.shown), row2 = w1920.cards.slice(4);
checks.push({name: "1920: Project, Phase, Build Board and Usage share row one", ok: new Set(row1.map((c) => c.top)).size === 1 && row1.length >= 3, got: row1});
checks.push({name: "1920: Agents, Decision Desk and Agent Hours sit in row two, below row one", ok: row2.every((c) => c.top > Math.max(...row1.map((x) => x.bottom)) - 1), got: row2});
checks.push({name: "1920: two rows of at least 82px each (12 tracks), so the ribbon is under 210px", ok: w1920.ribbon.height < 210 && w1920.cards.filter((c) => c.shown).every((c) => c.bottom - c.top >= 82), got: w1920.ribbon.height});
// P39-5 (revw DESIGN YES 865470): 12 equal tracks, Project 3 / Phase 2 / Build 3 / Usage 4 over Agents 5 / Decision Desk 3 / Hours 4. Usage is hidden here (no reading), so its 4 tracks are
// Build's neighbours' no-usage 4/3/5 split: only the second row's 5/3/4 is exact in the fixtures.
const track = (w1920.ribbon.width - 11 * 6) / 12 + 6;      // one track plus its 6px gap; a card n tracks wide is n * track - 6
const spans = w1920.cards.slice(4).map((c) => Math.round((c.width + 6) / track));
checks.push({name: "1920: row two is Agents 5 / Decision Desk 3 / Agent Hours 4 tracks", ok: spans.join() === "5,3,4", got: spans});
checks.push({name: "1920: no page-level horizontal overflow", ok: w1920.overflowX <= 0, got: w1920.overflowX});
checks.push({name: "1920: every Agents chip shows its full name (never the short code), at 11px or more", ok: w1920.nodes.length > 0 && w1920.nodes.every((n) => n.label === n.full && n.fullShown && !n.shortShown && n.fontPx >= 11), got: w1920.nodes});
checks.push({name: "1920: every chip carries its runtime tag exactly once, as [CC]/[CX], never as (CC)", ok: w1920.nodes.length > 0 && w1920.nodes.every((n) => !/\)\s*$/.test(n.full) && (n.full.match(/\[(CC|CX)\]/g) || []).length === 1), got: w1920.nodes});
console.log("1920 cards", JSON.stringify(w1920.cards.map((c) => [c.s, c.top, c.bottom, c.width])), "ribbon", JSON.stringify(w1920.ribbon));
const page = await send("Page.captureScreenshot", {format: "png"});
writeFileSync(path.join(OUT, "shot_masthead_1920_page.png"), Buffer.from(page.data, "base64"));
const ribbon = await send("Page.captureScreenshot", {format: "png", clip: {...w1920.ribbon, scale: 2}});
writeFileSync(path.join(OUT, "shot_masthead_1920.png"), Buffer.from(ribbon.data, "base64"));
console.log("wrote shot_masthead_1920.png and shot_masthead_1920_page.png");

// Four Usage dials (two reporters, two windows each) and a name that already carries its tag, injected as state after the page boots. Reads
// whether any card or the dials clip or overflow, and the chip for the pre-tagged name.
const FOUR = `(async () => {
  const {room} = await import('/web/room.js');
  const old = room.state, readAt = new Date(Date.now() - 60000).toISOString(), resetAt = new Date(Date.now() + 86400000).toISOString();
  const win = (id, label, pct) => ({id, label, minutes: 1440, used_pct: pct, resets_at: resetAt});
  const roster = (old.roster || []).map((r, i) => i === 0 ? {...r, display_name: "ENGI9 [CC]"} : r);
  room.state = {...old, roster, usage: {reporters: [
    {id: 'claude', label: 'Claude', read_at: readAt, windows: [win('five_hour', '5h', 11), win('seven_day', 'Weekly', 76)]},
    {id: 'codex', label: 'Codex', read_at: readAt, windows: [win('c5', '5h', 42), win('c7', 'Weekly', 63)]}], absent: {}}};
  room.emit('state', room.state);
  await new Promise((r) => setTimeout(r, 400));
  const ribbon = document.querySelector('.status-ribbon'), rr = ribbon.getBoundingClientRect();
  const sel = ['#projectProgress', '#walk', '#buildTelemetry', '#usage', '.agents-card', '.desk-card', '.hours-card'];
  const cards = sel.map((s) => { const e = document.querySelector(s), b = e.getBoundingClientRect(); return {s, l: Math.round(b.left), r: Math.round(b.right), t: Math.round(b.top), b: Math.round(b.bottom), clipX: e.scrollWidth - e.clientWidth, clipY: e.scrollHeight - e.clientHeight}; });
  const gauges = document.querySelector('.usage-gauges'), u = cards[3];
  const out = {dials: document.querySelectorAll('#usage .usage-gauge').length, cards, ribbonRight: Math.round(rr.right), ribbonScroll: ribbon.scrollWidth - ribbon.clientWidth, gaugesClip: gauges.scrollWidth - gauges.clientWidth,
    overlap: cards.some((a, i) => cards.some((c, j) => j > i && a.l < c.r - 1 && c.l < a.r - 1 && a.t < c.b - 1 && c.t < a.b - 1)),
    tagged: [...document.querySelectorAll('.agent-node')].map((n) => n.querySelector('.a-full').textContent).find((t) => /ENGI9/.test(t)), usageInside: u.r <= Math.round(rr.right)};
  return out;      // the injected state stays for the screenshot; the next step reloads the page
})()`;
for (const [w, h] of [[1920, 1080], [1100, 900]]) {
  await send("Emulation.setDeviceMetricsOverride", {width: w, height: h, deviceScaleFactor: 1, mobile: false});
  await send("Page.navigate", {url: base}); await sleep(3500);
  const f = await js(FOUR);
  console.log(`${w} four dials`, JSON.stringify({dials: f.dials, usage: f.cards[3], ribbonRight: f.ribbonRight, ribbonScroll: f.ribbonScroll, gaugesClip: f.gaugesClip, overlap: f.overlap, cardClips: f.cards.map((c) => [c.s, c.clipX, c.clipY])}));
  checks.push({name: `${w}: four Usage dials draw, inside the ribbon, with no card overlap or horizontal clipping`, ok: f.dials === 4 && f.usageInside && !f.overlap && f.ribbonScroll <= 0 && f.gaugesClip <= 0 && f.cards.every((c) => c.clipX <= 1), got: f});
  checks.push({name: `${w}: a name that already carries [CC] shows it once`, ok: f.tagged === "ENGI9 [CC]", got: f.tagged});
  if (w === 1920) { const shot = await send("Page.captureScreenshot", {format: "png"}); writeFileSync(path.join(OUT, "shot_masthead_1920_four.png"), Buffer.from(shot.data, "base64")); }
}

const w2240 = await at(2240, 1200), w2241 = await at(2241, 1200), w1081 = await at(1081, 900);
checks.push({name: "2240: the compact two-row masthead applies at the boundary", ok: rowsOf(w2240.cards.filter((c) => c.shown)) === 2, got: rowsOf(w2240.cards)});
checks.push({name: "2241: the wide single row returns, with no reload", ok: rowsOf(w2241.cards.filter((c) => c.shown)) === 1, got: w2241.cards.map((c) => [c.s, c.top])});
checks.push({name: "2241: wide mode shows the full chip, not the short one", ok: w2241.nodes.every((n) => !n.shortShown), got: w2241.nodes});
checks.push({name: "1081: still two rows, no horizontal overflow", ok: rowsOf(w1081.cards.filter((c) => c.shown)) === 2 && w1081.overflowX <= 0, got: {rows: rowsOf(w1081.cards), overflowX: w1081.overflowX}});

await send("Target.closeTarget", {targetId: target.id}).catch(() => {});
ws.close();
for (const c of checks) console.log(`${c.ok ? "PASS" : "FAIL"} ${c.name}${c.ok ? "" : ` (got ${JSON.stringify(c.got)})`}`);
process.exit(checks.every((c) => c.ok) ? 0 : 1);
