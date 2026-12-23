// oc#103 (owner room:44534/44567/44591): the owner could not copy from the Desk or the Messages stream, because a room update
// repainted the panel and destroyed his selection (the Desk about once a second: desk.py stamps age_s every pass). A real
// mouse drag over CDP, then the events the daemon sends: the selection must survive, Ctrl+C must copy it, the held
// repaint must run with the NEWEST update once the selection clears, and a command's copy button must fill the clipboard.
// Run against a STATIC server of the tree, never the live daemon:
//   python <worktree>/web/tests/serve.py 8799 --bind 127.0.0.1 --directory <worktree>
//   node web/tests/test_copy_selection.mjs http://127.0.0.1:8799/web/index.html?fixtures=1 <cdp port>
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: copy-selection test requires fixtures=1");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(target.webSocketDebuggerUrl);
let id = 0; const pending = new Map();
ws.addEventListener("message", (m) => { const it = JSON.parse(m.data); if (it.id && pending.has(it.id)) { const p = pending.get(it.id); pending.delete(it.id); it.error ? p.reject(new Error(it.error.message)) : p.resolve(it.result); } });
await new Promise((r) => ws.addEventListener("open", r));
const send = (method, params = {}) => new Promise((resolve, reject) => { const n = ++id; pending.set(n, {resolve, reject}); ws.send(JSON.stringify({id: n, method, params})); });
const js = async (expression) => (await send("Runtime.evaluate", {expression, awaitPromise: true, returnByValue: true})).result.value;
await send("Runtime.enable");
await send("Network.enable"); await send("Network.setCacheDisabled", {cacheDisabled: true});
await send("Browser.grantPermissions", {origin: new URL(base).origin, permissions: ["clipboardReadWrite", "clipboardSanitizedWrite"]}).catch(() => {});
await send("Page.navigate", {url: base}); await sleep(2500);

const click = async (x, y) => { for (const type of ["mousePressed", "mouseReleased"]) await send("Input.dispatchMouseEvent", {type, x, y, button: "left", clickCount: 1}); };
async function drag(rect) {
  const y = rect.y + rect.h / 2, x0 = rect.x + 2, x1 = rect.x + rect.w - 2;
  await send("Input.dispatchMouseEvent", {type: "mousePressed", x: x0, y, button: "left", clickCount: 1});
  for (let i = 1; i <= 8; i++) await send("Input.dispatchMouseEvent", {type: "mouseMoved", x: x0 + (x1 - x0) * i / 8, y, button: "left"});
  await send("Input.dispatchMouseEvent", {type: "mouseReleased", x: x1, y, button: "left", clickCount: 1});
}
async function copied() {
  await js(`window.__copied = null; document.addEventListener('copy', () => { window.__copied = String(getSelection()); }, {once: true}); 1`);
  await send("Input.dispatchKeyEvent", {type: "rawKeyDown", modifiers: 2, key: "c", code: "KeyC", windowsVirtualKeyCode: 67, commands: ["copy"]});
  await send("Input.dispatchKeyEvent", {type: "keyUp", modifiers: 2, key: "c", code: "KeyC", windowsVirtualKeyCode: 67});
  await sleep(100);
  return js(`window.__copied`);
}
const rectOf = (sel) => js(`(() => { const r = document.querySelector(${JSON.stringify(sel)}).getBoundingClientRect(); return {x: r.x, y: r.y, w: Math.min(r.width, 400), h: r.height}; })()`);
const checks = [];
const check = (name, ok, got) => checks.push({name, ok: !!ok, got});

// ---- the Desk ----
await js(`(async () => {
  const {room} = await import('/web/room.js'); const desk = await import('/web/panels/desk.js');
  document.body.replaceChildren(); const b = document.createElement('div'); b.id = 'probe-desk'; b.style.cssText = 'position:fixed;left:0;top:0;width:900px;height:500px;background:#123';
  document.body.appendChild(b); desk.mount(b);
  window.__asks = [{id: 'room:1', ask: 'room:1', arc: 'HARNESS_tsar', file: 'room:1', from: 'oc', written_at: '2026-09-26T15:00:00Z', age_s: 60,
    items: [{tag: 'A1', text: 'Run this in PowerShell: \`git -C C:/projects/sample/tsar status --short\` then paste the output', state: 'open'}]}];
  room.emit('desk', window.__asks); return 1; })()`);
await sleep(300);
await drag(await rectOf("#probe-desk .txt"));
const deskSel = await js(`String(getSelection())`);
check("desk: a drag selects text", deskSel.length > 10, deskSel);
await js(`(async () => { const {room} = await import('/web/room.js');
  room.emit('desk', window.__asks.map((a) => ({...a, age_s: a.age_s + 1})));
  room.emit('desk', [{...window.__asks[0], items: [{tag: 'A1', text: 'NEWEST: \`echo newest\`', state: 'open'}]}]); return 1; })()`);
await sleep(300);
check("desk: the selection survives two desk events", (await js(`String(getSelection())`)) === deskSel, await js(`String(getSelection())`));
check("desk: Ctrl+C copies the selection", (await copied()) === deskSel, null);
await click(880, 480);
await sleep(300);
const deskText = await js(`document.querySelector('#probe-desk .txt')?.textContent`);
check("desk: once the selection clears, the NEWEST ask is painted", String(deskText).startsWith("NEWEST: echo newest"), deskText);
const [bx, by] = await js(`(() => { const r = document.querySelector('#probe-desk [data-copy]').getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; })()`);
await click(bx, by);
await sleep(300);
const clip = await js(`navigator.clipboard.readText().catch((e) => 'unreadable: ' + e.message)`);
check("desk: the copy button puts the command on the clipboard", clip === "echo newest", clip);
// Every update waits for the selection (room:49421), a new ask included, and paints once it clears.
await drag(await rectOf("#probe-desk .txt"));
const heldSel = await js(`String(getSelection())`);
await js(`(async () => { const {room} = await import('/web/room.js'); const a = {...window.__asks[0], items: [{tag: 'A1', text: 'NEWEST: \`echo newest\`', state: 'open'}]};
  room.emit('desk', [a, {id: 'room:2', ask: 'room:2', arc: 'HARNESS_tsar', file: 'room:2', from: 'oc', written_at: '2026-09-26T16:00:00Z', age_s: 1,
    items: [{tag: 'D1', text: 'A NEW ask that must show', state: 'open'}]}]); return 1; })()`);
await sleep(300);
check("desk: with a selection held, a new ask doesn't wipe it", (await js(`String(getSelection())`)) === heldSel && heldSel.length > 3, heldSel);
await js(`getSelection().removeAllRanges(); 1`);
await sleep(300);
const shown = await js(`[...document.querySelectorAll('#probe-desk .txt')].map((n) => n.textContent)`);
check("desk: once the selection clears, the new ask paints", shown.some((t) => t.includes("A NEW ask that must show")), shown);

// ---- the Messages stream ----
await js(`(async () => {
  const {room} = await import('/web/room.js'); const stream = await import('/web/panels/stream.js');
  document.body.replaceChildren(); const b = document.createElement('div'); b.id = 'probe-stream'; b.style.cssText = 'position:fixed;left:0;top:0;width:900px;height:600px;background:#123';
  document.body.appendChild(b); stream.mount(b); room.emit('state', room.state); return 1; })()`);
await sleep(1500);
await drag(await rectOf("#probe-stream .ev .md"));
const streamSel = await js(`String(getSelection())`);
check("stream: a drag selects text", streamSel.length > 10, streamSel);
await js(`(async () => { const {room} = await import('/web/room.js'); room.emit('state', room.state); return 1; })()`);
await sleep(800);
check("stream: the selection survives a state event", (await js(`String(getSelection())`)) === streamSel, await js(`String(getSelection())`));
check("stream: Ctrl+C copies the selection", (await copied()) === streamSel, null);
// Rows are kept across a repaint (P54-36), so the proof is a changed state: two held states, only the newest painted.
// A held state replaces the one before it (Room.hold), so HELD_OLDER never reaches the project filter.
await js(`(async () => { const {room} = await import('/web/room.js');
  for (const arc of ['HELD_OLDER', 'HELD_NEWEST']) room.emit('state', {...room.state, arcs: [...room.state.arcs, arc]}); return 1; })()`);
await sleep(300);
const heldArcs = () => js(`[...document.querySelectorAll('#probe-stream select[data-f=arc] option')].map((o) => o.value).filter((v) => v.startsWith('HELD_'))`);
const underSelection = await heldArcs();
check("stream: a new state is not painted under the selection", underSelection.length === 0, underSelection);
await click(880, 590);
await sleep(1200);
const painted = await heldArcs();
check("stream: once the selection clears, only the NEWEST held state is painted", painted.join() === "HELD_NEWEST", painted);

// ---- the markdown copy buttons ----
const mdOut = await js(`(async () => { const {md} = await import('/web/room.js');
  return {fence: md('run:\\n\`\`\`\\nnode x.mjs\\n\`\`\`'), line: md('\`git status\`'), prose: md('the \`room.js\` file')}; })()`);
check("md: a fenced block gets a copy button", /<\/pre><button[^>]*data-copy/.test(mdOut.fence), mdOut.fence);
check("md: a line that is only a code span gets one", /<\/code><button[^>]*data-copy/.test(mdOut.line), mdOut.line);
check("md: a code span inside prose does not", !/data-copy/.test(mdOut.prose), mdOut.prose);

await send("Target.closeTarget", {targetId: target.id}).catch(() => {});
ws.close();
const failed = checks.filter((c) => !c.ok);
for (const c of checks) console.log(`${c.ok ? "PASS" : "FAIL"} ${c.name}${c.ok ? "" : ` (got ${JSON.stringify(c.got)})`}`);
console.log(failed.length ? `FAILED ${failed.length} of ${checks.length}` : `OK ${checks.length} of ${checks.length}`);
process.exit(failed.length ? 1 : 0);
