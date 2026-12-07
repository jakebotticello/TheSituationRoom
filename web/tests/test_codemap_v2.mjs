// Code map v2 viewer: the inert web/codemap/* modules mounted on a synthetic graph (fixtures/codemap_v2_render.mjs).
// Run: node web/tests/run_page.mjs test_codemap_v2.mjs   (it serves this checkout on its own loopback port; no daemon, no cockpit)
// Every assertion counts DOM ELEMENTS (tsar_Project_Canon §0.1). Records its result on the test board as codemap_v2.
import {record} from "../tools/testboard.mjs";
import http from "node:http";
import {mkdir, readFile, writeFile} from "node:fs/promises";
import path from "node:path";
import {fileURLToPath, pathToFileURL} from "node:url";
import {CDP_PORT} from "./cdp_port.mjs";
import {HOSTILE} from "./fixtures/codemap_v2_render.mjs";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const TYPES = {".html": "text/html", ".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css", ".woff2": "font/woff2", ".png": "image/png"};
const server = http.createServer(async (req, res) => {
  try {
    const rel = decodeURIComponent(new URL(req.url, "http://x").pathname);
    const file = path.resolve(ROOT, "." + rel);
    if (!file.startsWith(ROOT + path.sep) || rel.includes("..")) { res.writeHead(403).end(); return; }
    const body = await readFile(file);
    res.writeHead(200, {"Content-Type": TYPES[path.extname(file)] || "application/octet-stream", "Cache-Control": "no-store"}).end(body);
  } catch { res.writeHead(404).end(); }
});
await new Promise((r) => server.listen(0, "127.0.0.1", r));
const base = `http://127.0.0.1:${server.address().port}/web/tests/codemap_v2_harness.html`, port = process.argv[3] || CDP_PORT;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let fails = 0, checks = 0;
const check = (name, ok, got) => { console.log(`${ok ? "PASS" : "FAIL"} ${name}${got !== undefined ? " :: " + JSON.stringify(got) : ""}`); checks++; if (!ok) fails++; };

const t = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(t.webSocketDebuggerUrl);
let id = 0; const pending = new Map(), errors = [];
ws.addEventListener("message", (m) => { const msg = JSON.parse(m.data);
  if (msg.id && pending.has(msg.id)) { const {res, rej} = pending.get(msg.id); pending.delete(msg.id); msg.error ? rej(new Error(msg.error.message)) : res(msg.result); }
  if (msg.method === "Runtime.exceptionThrown") errors.push(msg.params.exceptionDetails.exception?.description || msg.params.exceptionDetails.text); });
await new Promise((r) => ws.addEventListener("open", r));
const send = (method, params = {}) => new Promise((res, rej) => { const i = ++id; pending.set(i, {res, rej}); ws.send(JSON.stringify({id: i, method, params})); });
const ev = async (expr) => { const r = await send("Runtime.evaluate", {expression: expr, returnByValue: true, awaitPromise: true});
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text); return r.result.value; };
const until = async (expr, ms = 8000) => { for (let i = 0; i < ms / 100; i++) { if (await ev(expr)) return true; await sleep(100); } return false; };
const q = (sel) => `document.querySelector(${JSON.stringify(sel)})`;
const n = (sel) => ev(`document.querySelectorAll(${JSON.stringify(sel)}).length`);
const text = (sel) => ev(`${q(sel)}?.textContent ?? null`);
const card = (label) => `[...document.querySelectorAll('.cmx-card:not(.boundary)')].find((c) => c.querySelector('h3').textContent === ${JSON.stringify(label)})`;
const crumbs = () => ev(`[...document.querySelectorAll('.cmx-crumbs button')].map((b) => b.textContent)`);

await send("Runtime.enable");
await send("Emulation.setDeviceMetricsOverride", {width: 1280, height: 900, deviceScaleFactor: 1, mobile: false});
await send("Page.navigate", {url: base});
await until(`window.__ready === true`);

// One mount over the synthetic doc. `mode` flips the fetch to a failure; `slow` holds a response so a project switch can race it.
await ev(`(() => {
  const {mount, doc} = window.__cm, events = new EventTarget(), ctx = {arc: "A", events};
  window.T = {mode: "ok", calls: 0, opened: [], ctx, events};
  window.T.handle = mount(document.getElementById("host"), {
    context: () => ctx, openFile: (p) => window.T.opened.push(p),
    fetchGraph: async () => { window.T.calls++; if (window.T.mode === "fail") throw new Error("scan_timeout"); return doc(); },
  });
})()`);
try {
  check("an inactive mount starts no scan", await ev(`window.T.calls`) === 0);
  await ev(`T.handle.setActive(true)`);
  check("the top level draws one card per part", await until(`document.querySelectorAll('.cmx-card:not(.boundary)').length === 4`), await n(".cmx-card:not(.boundary)"));
  check("three display wires join the parts", await n(".cmx-wire") === 3, await n(".cmx-wire"));
  check("a part with no wire is still drawn", await ev(`!!${card("Tools")}`));
  check("the summary reads complete within policy", (await text(".cmx-cover")).startsWith("Complete within policy"), await text(".cmx-cover"));
  const outside = `(() => { const s = ${q(".cmx-stage")}.getBoundingClientRect();      // the camera fits just after the cards paint, so wait for it
    return [...document.querySelectorAll('.cmx-card')].filter((c) => { const r = c.getBoundingClientRect(); return !(r.left >= s.left - 1 && r.right <= s.right + 1 && r.top >= s.top - 1 && r.bottom <= s.bottom + 1); })
      .map((c) => c.querySelector('h3').textContent); })()`;
  const k = await ev(`new DOMMatrixReadOnly(getComputedStyle(${q(".cmx-world")}).transform).a`);
  check("the first framing at the top level shows every card inside the pane", await until(`${outside}.length === 0`, 3000), await ev(outside));
  check("the scale chip reads the fit as a percent", (await text(".cmx-scale span")).startsWith(`${Math.round(k * 100)}%`), [await text(".cmx-scale span"), k]);
  const faces = await ev(`(() => { const f = (e) => getComputedStyle(e).fontFamily, c = ${q(".cmx-card:not(.boundary)")}; return [f(${q(".cmx")}), f(c.querySelector('h3')), f(c.querySelector('p'))]; })()`);
  check("card names and summaries use the map's own font, not the display face", faces[1] === faces[0] && faces[2] === faces[0], faces);

  await ev(`document.getElementById('host').style.width = '800px'`);
  check("an untouched overview refits when its container narrows", await until(`${outside}.length === 0 && ${q(".cmx-side")}.getBoundingClientRect().top >= ${q(".cmx-stage")}.getBoundingClientRect().bottom - 1`, 3000), await ev(outside));
  await ev(`document.getElementById('host').style.width = '100%'`);
  check("and refits again when it widens", await until(`${outside}.length === 0`, 3000), await ev(outside));

  await ev(`${card("Room core")}.click()`);
  check("selecting a part opens its inspector", await text(".cmx-side h3") === "Room core");
  check("selection leaves the camera and cards in place", await n(".cmx-card:not(.boundary)") === 4);
  check("the selected card is marked", await ev(`${card("Room core")}.getAttribute('aria-pressed')`) === "true");
  check("the inspector offers the drill action", await ev(`[...document.querySelectorAll('.cmx-side .cmx-actions button')].some((b) => b.textContent === 'Open inside')`));

  await ev(`${card("Room core")}.dispatchEvent(new MouseEvent('dblclick', {bubbles: true}))`);
  check("opening a group shows its files", await until(`document.querySelectorAll('.cmx-card:not(.boundary)').length === 5`), await n(".cmx-card:not(.boundary)"));
  check("its outside connections are boundary connectors", await n(".cmx-card.boundary") === 3, await n(".cmx-card.boundary"));
  check("a boundary names the part on the other side", await ev(`[...document.querySelectorAll('.cmx-card.boundary h3')].map((h) => h.textContent).sort().join()`) === "Approvals,Approvals,Cockpit");
  check("each boundary connector is wired to its card, and only real connections are clickable", await n(".cmx-wire") - await n(".cmx-hit") === 3, [await n(".cmx-wire"), await n(".cmx-hit")]);
  check("every card and boundary connector is inside the pane at first framing", await until(`${outside}.length === 0`, 3000), await ev(outside));
  check("the breadcrumb says where we are", JSON.stringify(await crumbs()) === JSON.stringify(["TSaR", "Room core"]), await crumbs());
  check("the missing file is marked", await ev(`${card("ghost.py")}.querySelector('.cmx-tag.status')?.textContent`) === "missing");
  check("hostile text renders as text", await ev(`!!${card(HOSTILE)} && document.querySelectorAll('.cmx img').length === 0 && window.__pwned === undefined`));

  await ev(`${card("server.py")}.click()`);
  check("a file offers Show in Files, and opens only that path", await ev(`(() => { [...document.querySelectorAll('.cmx-side .cmx-actions button')].find((b) => b.textContent === 'Show in Files').click(); return T.opened.join(); })()`) === "room/server.py");

  await ev(`${q('.cmx-hit')}.dispatchEvent(new MouseEvent('click', {bubbles: true}))`);
  check("selecting a wire shows its supporting locations", await until(`document.querySelector('.cmx-side h4')?.textContent === 'Supporting locations'`));

  await ev(`${card("mcp.py")}.click()`);
  await ev(`document.querySelector('.cmx-side button.why').click()`);
  check("a connection's evidence opens from the inspector's list, by button", await until(`document.querySelector('.cmx-side h4')?.textContent === 'Supporting locations'`)
    && (await text(".cmx-eyebrow")).startsWith("Connection ·"), await text(".cmx-eyebrow"));
  await ev(`${card("server.py")}.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}))`);
  await ev(`${card("server.py")}.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}))`);
  check("Escape clears the selection, then goes up a level", await until(`document.querySelectorAll('.cmx-card:not(.boundary)').length === 4`), await n(".cmx-card:not(.boundary)"));
  check("going back keeps the part where it was", await ev(`${card("Room core")}.getAttribute('aria-pressed')`) === "true");

  await ev(`(() => { const s = ${q(".cmx-search")}; s.value = "rules"; s.dispatchEvent(new Event('input', {bubbles: true})); })()`);
  check("search lists what matched and where", await until(`document.querySelectorAll('.cmx-side li').length >= 1`) && (await text(".cmx-side h3")) === "Search results");
  await ev(`document.querySelector('.cmx-side li button').click()`);
  check("a hit takes you to that entity among its siblings", await until(`document.querySelector('.cmx-side h3')?.textContent === 'rules.py'`) && JSON.stringify(await crumbs()) === JSON.stringify(["TSaR", "Approvals"]), await crumbs());
  check("search clears itself on arrival", await ev(`${q(".cmx-search")}.value`) === "");

  await ev(`${crumbsTop()}.click()`);
  await until(`document.querySelectorAll('.cmx-card:not(.boundary)').length === 4`);
  await ev(`(() => { const f = ${q(".cmx-flow")}; f.value = 'approval'; f.dispatchEvent(new Event('change', {bubbles: true})); })()`);
  check("a flow opens at step 1 of 5", await until(`document.querySelector('.cmx-eyebrow')?.textContent === 'Flow · step 1 of 5'`));
  check("the step names its ends and note", (await text(".cmx-step strong")) === "mcp.py → rules.py", await text(".cmx-step strong"));
  check("the active wire is visibly on, the rest dimmed", await n(".cmx-wire.on") >= 1 && await n(".cmx-wire.dim") >= 1);
  const nextBtn = `[...document.querySelectorAll('.cmx-side .cmx-actions button')].find((b) => b.textContent === 'Next')`;
  for (let i = 0; i < 4; i++) await ev(`${nextBtn}.click()`);
  check("the unresolved step says so, not a guess", (await text(".cmx-step strong")) === "No evidence for this step", await text(".cmx-step strong"));
  await ev(`${nextBtn}.click()`);
  check("Next wraps to step 1", await text(".cmx-eyebrow") === "Flow · step 1 of 5");
  await ev(`[...document.querySelectorAll('.cmx-side .cmx-actions button')].find((b) => b.textContent === 'Exit flow').click()`);
  check("exiting a flow resets the control and the panel", await ev(`${q(".cmx-flow")}.value`) === "" && (await text(".cmx-side h3")) === "TSaR", await text(".cmx-side h3"));

  await ev(`${q(".cmx-changed")}.click()`);
  check("Changed code marks the part with a readable word", await ev(`${card("Approvals")}.querySelector('.cmx-tag.change')?.textContent`) === "1 changed");
  check("and recedes the others", await n(".cmx-card.dim") === 3);
  await ev(`${q(".cmx-changed")}.click()`);

  await ev(`T.mode = "fail"; ${q(".cmx-refresh")}.click()`);
  check("a failed refresh keeps the last good snapshot and says so", await until(`!document.querySelector('.cmx-banner').hidden`)
    && (await text(".cmx-banner")).includes("last good snapshot") && await n(".cmx-card:not(.boundary)") === 4, await text(".cmx-banner"));
  check("the banner takes layout space above the map", await ev(`${q(".cmx-banner")}.getBoundingClientRect().bottom <= ${q(".cmx-main")}.getBoundingClientRect().top`));
  const calls = await ev(`T.calls`);
  await ev(`T.mode = "ok"; [...document.querySelectorAll('.cmx-banner button')].find((b) => b.textContent === 'Retry').click()`);
  check("Retry reads again and clears the banner", await until(`document.querySelector('.cmx-banner').hidden`) && await ev(`T.calls`) === calls + 1);
  const before = await ev(`T.calls`);
  await ev(`${q(".cmx-refresh")}.click(); ${q(".cmx-refresh")}.click()`);
  await sleep(300);
  check("two quick refreshes coalesce into one request", await ev(`T.calls`) === before + 1, await ev(`T.calls`) - before);

  // Screenshots for the design owner: overview and an opened group, wide and 900px.
  const shots = process.env.CODEMAP_SHOTS ? pathToFileURL(process.env.CODEMAP_SHOTS + "/") : new URL("../../_scratch/codemap-v2-shots/", import.meta.url);
  await mkdir(shots, {recursive: true});
  const shoot = async (name) => { await sleep(250); await writeFile(new URL(name, shots), Buffer.from((await send("Page.captureScreenshot", {format: "png"})).data, "base64")); };
  await shoot("overview-dark-1280.png");
  await ev(`${card("Room core")}.dispatchEvent(new MouseEvent('dblclick', {bubbles: true}))`);
  await until(`document.querySelectorAll('.cmx-card:not(.boundary)').length === 5`);
  await ev(`${card("server.py")}.click()`);
  await shoot("group-selected-dark-1280.png");
  await send("Emulation.setDeviceMetricsOverride", {width: 900, height: 900, deviceScaleFactor: 1, mobile: false});
  await shoot("group-selected-dark-900.png");
  await send("Emulation.setDeviceMetricsOverride", {width: 1280, height: 900, deviceScaleFactor: 1, mobile: false});

  // A narrow container inside a wide viewport: the container query, not the viewport, must stack the inspector (codemapcx 742506/525).
  await ev(`document.getElementById('host').style.width = '800px'`);
  check("in an 800px container the inspector stacks under the map", await until(`${q(".cmx-side")}.getBoundingClientRect().top >= ${q(".cmx-stage")}.getBoundingClientRect().bottom - 1`),
    await ev(`[${q(".cmx-side")}.getBoundingClientRect().top, ${q(".cmx-stage")}.getBoundingClientRect().bottom]`));
  check("nothing in it scrolls the page sideways", await ev(`document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1`), await ev(`[document.documentElement.scrollWidth, document.documentElement.clientWidth]`));
  // This group was entered with its saved camera, so a resize keeps it: it must then say so rather than crop silently, and Fit frames everything.
  check("a kept camera that now crops says so in the chip", await until(`${outside}.length === 0 || ${q(".cmx-scale span")}.textContent.includes('drag to pan')`, 3000), await text(".cmx-scale span"));
  await shoot("group-selected-dark-container800.png");
  await ev(`${q(".cmx-fit")}.click()`);
  check("Fit in the narrow container frames every card", await until(`${outside}.length === 0`, 3000), await ev(outside));
  await ev(`document.getElementById('host').style.width = '100%'`);

  // A response that lands after a project switch must not paint.
  // Project A's response is held; the switch to B loads B at once; A's late answer must not replace B's.
  await ev(`(() => {
    const {mount, doc} = window.__cm, h2 = document.createElement("div"); h2.id = "host2"; document.body.append(h2);
    let release; const held = new Promise((r) => { release = r; });
    window.T2 = {arc: "A", events: new EventTarget(), release, asked: []};
    const named = (label, key) => { const d = doc(); d.entities[0].label = label; d.project.repoKey = key; return d; };
    window.T2.handle = mount(h2, {context: () => ({arc: T2.arc, events: T2.events}), fetchGraph: async (arc) => {
      T2.asked.push(arc);
      if (arc === "A") { await held; return named("TSaR-A-late", "rk-A"); }
      return named("TSaR-B", "rk-B");
    }});
    T2.handle.setActive(true);
  })()`);
  await ev(`T2.arc = "B"; T2.events.dispatchEvent(new Event("arc"))`);
  check("the project switch loads the new project at once", await until(`document.querySelectorAll('#host2 .cmx-card:not(.boundary)').length === 4`) && await text("#host2 .cmx-crumbs button") === "TSaR-B", await text("#host2 .cmx-crumbs button"));
  await ev(`T2.release()`);
  await sleep(400);
  check("a late response for the old project paints nothing", await text("#host2 .cmx-crumbs button") === "TSaR-B" && await ev(`T2.asked.join()`) === "A,B", await ev(`T2.asked.join()`));
  await ev(`T2.handle.dispose()`);

  await ev(`T.handle.dispose()`);
  check("dispose empties the mount", await ev(`document.getElementById('host').childElementCount`) === 0);
  check("no page exceptions", !errors.length, errors);
} finally {
  await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`);
  ws.close();
  server.close();
}
console.log(`${checks - fails}/${checks} passed`);
record("codemap_v2", checks - fails, checks);
process.exitCode = fails ? 1 : 0;

function crumbsTop() { return `document.querySelector('.cmx-crumbs button')`; }
