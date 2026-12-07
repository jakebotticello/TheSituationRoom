// OC reply tint belongs to the message's generation, not the current occupant of the pane.
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: OC tint test requires fixtures=1");
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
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
await send("Page.navigate", {url: base}); await sleep(2500);
const result = await send("Runtime.evaluate", {awaitPromise: true, returnByValue: true, expression: `(async () => {
  const {room, api} = await import('/web/room.js');
  const chair = await import('/web/panels/chair.js');
  const originalGet = api.get, originalRoster = room.state.roster;
  const arc = room.arc || 'HARNESS_tsar';
  const seatName = 'orchestrator-test';
  const old = {arc, chair: seatName, instance: seatName, session_id: 'old-oc', seat: 'OC', declared: true, origin: 'room'};
  const next = {...old, session_id: 'new-oc'};
  const event = (id, from, to, body, generation) => ({id: 'room:' + id, seq: id, arc, from, to: [to], body, meta: generation ? {generation} : {}, ts: '2026-09-25T12:00:00Z'});
  const history = [event(1, 'jake', seatName, 'Owner before handoff'), event(2, seatName, 'jake', 'Old OC reply', 19), event(3, seatName, 'jake', 'New OC reply', 20)];
  api.get = async (path) => {
    if (path.startsWith('/api/stream?arc=')) return {events: history, more: false};
    if (path.startsWith('/api/chair/')) throw new Error('fixture transcript unavailable');
    if (path.startsWith('/api/stream?from=')) return {events: [event(4, seatName, 'room', 'Activity should not tint', 20)]};
    return originalGet(path);
  };
  room.state.roster = [old];
  const body = document.createElement('div'); document.body.appendChild(body);
  const panel = chair.mount(body, {chair: old.session_id, events: seatName, split: true});
  panel.setChair(old.session_id, seatName);
  await new Promise((resolve) => setTimeout(resolve, 180));
  const bubble = (id) => body.querySelector('[data-conversation] [data-id="room:' + id + '"]');
  const color = (el) => getComputedStyle(el).backgroundColor;
  const beforeOld = color(bubble(2)), beforeNew = color(bubble(3)), beforeOwner = color(bubble(1));
  const onlyReplies = bubble(2).classList.contains('oc-reply') && bubble(3).classList.contains('oc-reply')
    && !bubble(1).classList.contains('oc-reply') && !body.querySelector('[data-activity] .oc-reply');
  const classes = bubble(2).classList.contains('gen-a') && bubble(3).classList.contains('gen-b')
    && !bubble(1).classList.contains('gen-a') && !bubble(1).classList.contains('gen-b');
  const distinct = beforeOld !== beforeNew && beforeOwner !== beforeOld && beforeOwner !== beforeNew;
  room.state.roster = [next]; panel.setChair(next.session_id, seatName);
  await new Promise((resolve) => setTimeout(resolve, 180));
  const persistent = color(bubble(2)) === beforeOld && color(bubble(3)) === beforeNew && color(bubble(1)) === beforeOwner;
  room.emit('append', event(5, seatName, 'jake', 'Fresh reply', 20));
  const live = bubble(5)?.classList.contains('gen-b') && color(bubble(5)) === beforeNew;
  const fallback = chair.generationClass(0) === '' && chair.generationClass(undefined) === '';
  panel.stop(); body.remove(); api.get = originalGet; room.state.roster = originalRoster;
  return {onlyReplies, classes, distinct, persistent, live, fallback};
})()`});
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });
if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
const got = result.result.value, ok = Object.values(got || {}).every(Boolean) && !errors.length;
console.log(`${ok ? "PASS" : "FAIL"} OC generation tint :: ${JSON.stringify(got)}`);
if (errors.length) console.error(errors.join("\n"));
process.exitCode = ok ? 0 : 1;
