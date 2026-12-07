// Roster, orch#9: a repaint keeps the owner's scroll place and a focused card. orch#10's compact rows went with the cards
// (orch#82): three across, the list just scrolls.
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1";
const port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: Roster compact test requires fixtures=1");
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
await send("Page.enable");
await send("Emulation.setDeviceMetricsOverride", {width: 3440, height: 1100, deviceScaleFactor: 1, mobile: false});
await send("Page.navigate", {url: base}); await sleep(1800);
for (let attempt = 0; attempt < 20; attempt++) {
  const ready = await send("Runtime.evaluate", {returnByValue: true, expression: `import('/web/room.js').then(({room}) => Boolean(room.state?.roster?.length))`, awaitPromise: true});
  if (ready.result.value) break;
  await sleep(250);
}
await send("Runtime.evaluate", {expression: `document.querySelector('.nav-item[data-go="dashboard"]').click()`});
const result = await send("Runtime.evaluate", {awaitPromise: true, returnByValue: true, expression: `(async () => {
  const {room} = await import('/web/room.js');
  const arc = room.arc || 'HARNESS_tsar', prior = room.state.roster;
  const seat = (name) => ({arc, chair: name, instance: name, session_id: 'cmp-' + name, role: 'ENG', seat: 'CC',
    origin: 'room', declared: true, presence: 'occupied', state: 'busy', activity: 'busy', vendor: 'codex', model: 'gpt-6.1-sol',
    context: {pct: 37, window: 100000}});
  const set = (n) => { const list = Array.from({length: n}, (_, i) => seat('cmp-' + i)); room.state.roster = list; room.emit('roster', list); return list; };
  const scroll = () => document.querySelector('.team-scroll');
  const card = (i) => document.querySelector('.team-card[data-session="cmp-cmp-' + i + '"]');
  // A short pane, so the list scrolls. Each repaint makes a new .team-scroll, so the size goes on the card's own flex box
  // instead: the pulse card's height.
  const pulse = document.querySelector('.team-pulse'); pulse.style.height = '420px'; pulse.style.flex = 'none';
  await new Promise((r) => setTimeout(r, 50));
  // Scroll place: a repaint (any roster push) keeps it. The pane is short, so twelve cards (four rows of three) scroll.
  const list = set(12);
  const el = scroll();
  el.scrollTop = 120;
  const before = scroll().scrollTop;
  Object.assign(list[0], {context: {pct: 50, window: 100000}}); room.emit('roster', list);
  const kept = scroll() !== el && Math.abs(scroll().scrollTop - before) <= 1 && before > 60;
  // Focus: a focused card is focused again after the repaint without moving the scroll; a permission control is never stolen from.
  const target5 = card(5); target5.focus({preventScroll: true});
  const heldAt = scroll().scrollTop;
  room.emit('roster', list);
  const refocused = document.activeElement === card(5) && Math.abs(scroll().scrollTop - heldAt) <= 1;
  const input = document.createElement('input'); document.body.appendChild(input); input.focus();
  room.emit('roster', list);
  const notStolen = document.activeElement === input; input.remove();
  pulse.style.height = ''; pulse.style.flex = '';
  room.state.roster = prior; room.emit('roster', prior);
  return {kept, refocused, notStolen};
})()`});
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });
if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
const got = result.result.value;
const ok = got?.kept && got?.refocused && got?.notStolen && !errors.length;
console.log(`${ok ? "PASS" : "FAIL"} Roster compact :: ${JSON.stringify(got)}`);
if (errors.length) console.error(errors.join("\n"));
process.exitCode = ok ? 0 : 1;
