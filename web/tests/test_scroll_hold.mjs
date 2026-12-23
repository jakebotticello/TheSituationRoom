// P36-29 (orch#271, owner room:802488): a pane that repaints wholesale keeps the reader's place. The Control grid (Signals, Orders,
// Goals) replaces its innerHTML on every update, which recreated each scroller at the top. Each run scrolls a list down, forces a real repaint, and checks the NEW node holds its place.
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: scroll hold test requires fixtures=1");
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
try { if (!(await fetch(base, {signal: AbortSignal.timeout(3000)})).ok) throw new Error("not ok"); }
catch (e) { throw new Error(`REFUSED: nothing serves ${base} (${e.message}); start the server or pass a base`); }
const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(target.webSocketDebuggerUrl);
let nextId = 0; const pending = new Map(), errors = [];
ws.addEventListener("message", (message) => {
  const item = JSON.parse(message.data);
  if (item.id && pending.has(item.id)) {
    const {resolve, reject} = pending.get(item.id); pending.delete(item.id);
    item.error ? reject(new Error(item.error.message)) : resolve(item.result);
  }
  if (item.method === "Runtime.exceptionThrown") errors.push(item.params.exceptionDetails.exception?.description || item.params.exceptionDetails.text);
});
await new Promise((resolve) => ws.addEventListener("open", resolve));
const send = (method, params = {}) => new Promise((resolve, reject) => {
  const id = ++nextId; pending.set(id, {resolve, reject}); ws.send(JSON.stringify({id, method, params}));
});
await send("Runtime.enable");
const evaluate = async (expression) => (await send("Runtime.evaluate", {returnByValue: true, awaitPromise: true, expression})).result.value;
// Make the lists short enough to scroll (a persistent style, so it survives the repaint), scroll one to `top`, repaint through the
// Control grid's own focusout path, and report whether the list in the NEW card kept its place.
// `axis` "x" caps the width and scrolls sideways; `setup` runs first (code that makes the pane exist). `scrolls` is true only when the
// pane really overflows on that axis AND the place set is above 0; `replaced` is true only when the repaint made a new node.
const probe = (selector, repaint, cap = 34, at = 20, axis = "y", setup = "") => {
  const [size, view, pos, css] = axis === "x" ? ["scrollWidth", "clientWidth", "scrollLeft", `max-width:${cap}px !important;overflow-x:auto !important`]
    : ["scrollHeight", "clientHeight", "scrollTop", `max-height:${cap}px !important;overflow-y:auto !important`];
  return `(async () => {
  ${setup}
  const st = document.createElement('style'); st.textContent = '${selector}{${css}}'; document.head.append(st);
  await new Promise((r) => setTimeout(r, 100));
  const before = document.querySelector('${selector}');
  if (!before) return {found: false};
  const room = before.${size} > before.${view};
  before.${pos} = ${at}; const set = before.${pos};
  ${repaint}
  await new Promise((r) => setTimeout(r, 400));
  const after = document.querySelector('${selector}');
  return {found: true, scrolls: room && set > 0, replaced: after !== before, held: after ? after.${pos} === set : false, set, now: after?.${pos}};
})()`;
};
const control = "document.querySelector('.control-overview').dispatchEvent(new FocusEvent('focusout', {bubbles: true, relatedTarget: null}));";
const out = {};
// 1. The Control grid, in an ordinary room window: Signals, Orders and Goals.
await send("Page.navigate", {url: base}); await sleep(2500);
out.signals = await evaluate(probe(".signal-list", control));
out.orders = await evaluate(probe(".directive-orders .directive-list", control, 8, 4));
out.goals = await evaluate(probe(".directive-goals .directive-list", control, 8, 4));
// 2. (The Steward window's Orders and Goals ribbon slots are gone, P38-9: their lists live on the Control tab, probed in 1.)
await send("Page.navigate", {url: base + "&as=steward"}); await sleep(2500);
// 3. P36-29 (revw 819408): the Active Rooms list in the Steward window. A new registered room changes the list's html, so the pane is
//    repainted through the page's own "rooms" handler (the same path as /api/rooms). Capped to 8px so even two fixture rooms overflow.
out.activeRooms = await evaluate(probe(".active-rooms .team-scroll", `{ const {room, api} = await import('/web/room.js');
  const cur = await api.get('/api/rooms'); const extra = {...cur.rooms[0], id: 'probe_room', display_name: 'Probe room', arc: 'probe_room', status: {up: true}};
  room.emit('rooms', {...cur, rooms: [...cur.rooms, extra]}); }`, 8, 4));
// 4. The usage gauges scroll SIDEWAYS. The fixture has no usage reporters, so the probe gives the page twelve windows, caps the strip
//    to 60px wide and repaints through the page's own "usage" handler (paintUsage replaces #usage's html when it changed, G97, so the probe
//    moves one window's percentage by a point first).
await send("Page.navigate", {url: base}); await sleep(2500);
const windows = Array.from({length: 12}, (_, i) => `{id: 'w${i}', label: 'w${i}', used_pct: ${10 + i}, minutes: 300, resets_at: Date.now() / 1000 + 3600}`).join(",");
out.usageGauges = await evaluate(probe("#usage .usage-gauges", `{ const {room} = await import('/web/room.js'); room.state.usage.reporters[0].windows[0].used_pct += 1; room.emit('usage'); }`, 60, 20, "x",
  `{ const {room} = await import('/web/room.js'); room.state.usage = {reporters: [{id: 'probe', label: 'P', read_at: new Date().toISOString(), refresh: 'on_turn', windows: [${windows}]}]}; room.emit('usage'); }`));
const failures = [];
for (const [name, v] of Object.entries(out)) {
  console.log(name, JSON.stringify(v));
  if (!v?.found) failures.push(`${name}: list not found`);
  else if (!v.scrolls) failures.push(`${name}: fixture list did not overflow, so nothing was proved (set ${v.set})`);
  else if (!v.replaced) failures.push(`${name}: the repaint did not replace the list, so nothing was proved`);
  else if (!v.held) failures.push(`${name}: place lost, set ${v.set}, now ${v.now}`);
}
if (errors.length) failures.push("page errors: " + errors.join(" | "));
ws.close(); await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`).catch(() => {});
if (failures.length) { console.error("FAIL\n" + failures.join("\n")); process.exit(1); }
console.log("OK");
