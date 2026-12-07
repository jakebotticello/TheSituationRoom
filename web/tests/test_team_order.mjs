// Dashboard roster order: arrows, drag, pin and browser persistence on the page (team-order.test.mjs pins the rules).
// Fixtures only.
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8787/web/index.html?fixtures=1";
const port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: team order pin requires fixtures=1");
const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(target.webSocketDebuggerUrl);
let nextId = 0;
const pending = new Map(), errors = [];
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
await send("Page.navigate", {url: base});
await new Promise((resolve) => setTimeout(resolve, 1800));
const result = await send("Runtime.evaluate", {awaitPromise: true, returnByValue: true, expression: `(async () => {
  const {room} = await import('/web/room.js');
  const arc = room.arc || 'HARNESS_tsar';
  const original = room.state.roster;
  const row = (name, ...roles) => ({arc, chair: name, instance: name, role: roles[0], seat: roles[0], seat_roles: roles,
    session_id: 'order-' + name, origin: 'room', declared: true, presence: 'occupied', state: 'idle',
    activity: 'idle', context: {pct: 20, window: 100000}});
  const rows = () => [...document.querySelectorAll('.team-grid .team-row')];
  const names = () => rows().map((c) => c.querySelector('.team-name strong')?.textContent).join(',');
  const byName = (name) => rows().find((c) => c.querySelector('.team-name strong')?.textContent === name);
  const arrow = (name, d) => byName(name).querySelector('[data-team-move="' + d + '"]');
  const key = 'tsar.teamOrder.' + (room.arc || 'all');   // the page's own key (index.html teamOrderKey)
  localStorage.removeItem(key);
  room.state.roster = [row('eng-b', 'ENG'), row('qc', 'QCA'), row('oc', 'OC'), row('val', 'VAL'), row('dsk', 'ENG', 'DESK'), row('eng-a', 'ENG'), row('cxs2', 'REV')];
  room.state.config = {...room.state.config, role_table: {ENG: {role: 'Engineer'}, DESK: {role: 'Desk'}}};   // fixtures carry no role_table
  room.emit('roster', room.state.roster);
  const defaults = names() === 'oc,cxs2,dsk,qc,val,eng-a,eng-b';
  const badges = [...byName('dsk').querySelectorAll('.team-role')].map((b) => b.textContent).join(',') === 'Engineer,Desk';
  const edges = arrow('oc', -1).disabled && arrow('eng-b', 1).disabled && !arrow('oc', 1).disabled;
  const controlKeys = [...byName('val').querySelectorAll('.team-arrows button')].every((b) => ['Enter', ' '].every((key) => {
    const e = new KeyboardEvent('keydown', {key, bubbles: true, cancelable: true}); b.dispatchEvent(e);
    return !e.defaultPrevented && !document.body.classList.contains('agent-modal-open');
  }));
  arrow('val', -1).click();
  const arrowed = names() === 'oc,cxs2,dsk,val,qc,eng-a,eng-b';
  byName('eng-a').querySelector('[data-team-pin]').click();
  const pinned = names() === 'eng-a,oc,cxs2,dsk,val,qc,eng-b' && byName('eng-a').classList.contains('pinned')
    && arrow('eng-a', -1).disabled && arrow('eng-a', 1).disabled && arrow('oc', -1).disabled;
  const drag = (from, to) => { const dt = new DataTransfer();
    byName(from).querySelector('.team-seat[draggable="true"]').dispatchEvent(new DragEvent('dragstart', {bubbles: true, cancelable: true, dataTransfer: dt}));
    byName(to).querySelector('.team-card').dispatchEvent(new DragEvent('drop', {bubbles: true, cancelable: true, dataTransfer: dt})); };
  drag('eng-b', 'oc');
  const dragged = names() === 'eng-a,eng-b,oc,cxs2,dsk,val,qc';
  drag('qc', 'eng-a');
  const crossRefused = names() === 'eng-a,eng-b,oc,cxs2,dsk,val,qc';
  room.emit('roster', room.state.roster);
  const persisted = names() === 'eng-a,eng-b,oc,cxs2,dsk,val,qc' && JSON.parse(localStorage.getItem(key))?.pins?.length === 1;
  room.state.roster.push(row('eng-c', 'ENG')); room.emit('roster', room.state.roster);
  const fallback = names().endsWith(',eng-c');
  document.querySelector('[data-team-reset]').click();
  const reset = names() === 'oc,cxs2,dsk,qc,val,eng-a,eng-b,eng-c' && localStorage.getItem(key) === null;
  room.state.roster = original; room.emit('roster', original);
  const controlsStayOutOfModal = !document.body.classList.contains('agent-modal-open');
  return {controlKeys, controlsStayOutOfModal, defaults, badges, edges, arrowed, pinned, dragged, crossRefused, persisted, fallback, reset};
})()`});
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });
if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
const got = result.result.value;
const ok = Object.values(got || {}).every(Boolean) && !errors.length;
console.log(`${ok ? "PASS" : "FAIL"} team order :: ${JSON.stringify(got)}`);
if (errors.length) console.error(errors.join("\n"));
process.exitCode = ok ? 0 : 1;
