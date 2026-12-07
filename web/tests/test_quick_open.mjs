// oc#149, quick-open on the Project map: a box that searches what the page holds (the Files and Git reads, the roster) and
// opens the hit: a file in the Files tree, a worktree row in Git, a chair's modal. Two chairs with one display name are two
// hits. An arc switch drops the held file and worktree lists, so the box never offers the previous repo's paths.
// Run: node web/tests/test_quick_open.mjs [fixtures-url] [cdp-port].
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
const type = (q) => ev(`(() => { const i = document.querySelector('#view-map [data-qo]'); i.focus(); i.value = ${JSON.stringify(q)};
  i.dispatchEvent(new Event('input', {bubbles: true})); })()`);
const hitList = () => ev(`[...document.querySelectorAll('#view-map .projmap-qo-hit')].map((b) => ({kind: b.querySelector('.projmap-qo-kind').textContent,
  label: b.children[1].textContent, sub: b.querySelector('small').textContent}))`);
const clickHit = (i) => ev(`document.querySelectorAll('#view-map .projmap-qo-hit')[${i}].click()`);
await send("Runtime.enable");
await send("Emulation.setFocusEmulationEnabled", {enabled: true});   // a headless page is never focused, so focus events would not fire
await send("Emulation.setDeviceMetricsOverride", {width: 1920, height: 900, deviceScaleFactor: 1, mobile: false});
await send("Page.navigate", {url: base});
for (let i = 0; i < 40; i++) { if (await ev(`import('/web/room.js').then(({room}) => Boolean(room.state && room.arc))`)) break; await sleep(250); }
try {
  await ev(`document.querySelector('.nav-item[data-go="map"]').click()`);
  await sleep(300);

  // "/" focuses the box from anywhere on the map view.
  await ev(`document.body.dispatchEvent(new KeyboardEvent('keydown', {key: '/', bubbles: true}))`);
  check("/ focuses the quick-open box on the map view", await ev(`document.activeElement === document.querySelector('#view-map [data-qo]')`), null);
  await sleep(400);                                                   // the first focus starts the Files and Git reads

  // A file: opens down to it in Files, highlighted.
  await type("room/server");
  const files = await hitList();
  check("a file fragment lists that file", files.length === 1 && files[0].kind === "file" && files[0].label === "room/server.py", files);
  await clickHit(0);
  await sleep(300);
  const f = await ev(`(() => { const pane = document.querySelector('#view-map [data-pane="files"]'), row = pane.querySelector('.projmap-hit');
    return {shown: !pane.hidden, path: row?.dataset.path, open: row?.closest('details')?.open}; })()`);
  check("opening a file shows Files with that row highlighted and its folder open", f.shown && f.path === "room/server.py" && f.open, f);

  // A worktree: the Git row, highlighted.
  await type("projmap");
  const trees = await hitList();
  check("a worktree fragment lists that worktree", trees.length === 1 && trees[0].kind === "worktree" && trees[0].label === "_scratch/wt/projmap", trees);
  await clickHit(0);
  await sleep(300);
  const g = await ev(`(() => { const pane = document.querySelector('#view-map [data-pane="git"]'), row = pane.querySelector('.projmap-hit');
    return {shown: !pane.hidden, wt: row?.dataset.wt}; })()`);
  check("opening a worktree shows Git with that row highlighted", g.shown && g.wt === "_scratch/wt/projmap", g);

  // Chairs: two with one display name are two hits, and each opens its own modal.
  await ev(`import('/web/room.js').then(({room}) => { const base = room.state.roster.find((r) => r.instance === "eng_cc1");
    room.state.roster.push({...base, instance: "twin-a", session_id: "aaaaaaaa-0000-4000-8000-000000000001", display_name: "twin"},
      {...base, instance: "twin-b", session_id: "aaaaaaaa-0000-4000-8000-000000000002", display_name: "twin"}); })`);
  await type("twin");
  const chairs = await hitList();
  check("two chairs with one display name are two distinct hits", chairs.length === 2 && chairs.every((c) => c.kind === "chair" && c.label === "twin")
    && new Set(chairs.map((c) => c.sub)).size === 2, chairs);
  await clickHit(1);
  await sleep(300);
  const m = await ev(`(() => { const root = document.querySelector('.agent-modal-card')?.parentElement; return {open: Boolean(root && !root.hidden),
    who: root?.querySelector('.agent-modal-identity')?.textContent}; })()`);
  check("opening a chair opens its own modal", m.open && /twin/.test(m.who), m);
  await ev(`document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}))`);

  // An arc switch drops the held lists: the same fragment offers no file until the new arc's read is back.
  await type("room/");
  check("before the switch the fragment lists files", (await hitList()).some((h) => h.kind === "file"), await hitList());
  await ev(`import('/web/room.js').then(({room}) => { room.setArc(room.state.arcs.map((a) => a.arc).find((a) => a !== room.arc)); })`);
  check("right after an arc switch the box offers no file from the old arc", !(await hitList()).some((h) => h.kind === "file"), await hitList());
  await sleep(500);
  check("and lists the new arc's files once its read is back", (await hitList()).some((h) => h.kind === "file"), await hitList());
  check("no page exceptions", !errors.length, errors);
} finally {
  await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`); ws.close();
}
console.log(`${checks - fails}/${checks} passed`);
record("quick_open", checks - fails, checks);
process.exitCode = fails ? 1 : 0;
