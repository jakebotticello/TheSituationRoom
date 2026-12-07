// Composer focus pin (G101): the Conversation box keeps focus through a send, so the owner can send message after message without a click.
// The box is read-only while sending (never disabled: a disabled focused box drops focus). Sends are intercepted; nothing leaves the page.
import {CDP_PORT} from "./cdp_port.mjs";

const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: composer focus pin requires fixtures=1");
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
await send("Emulation.setFocusEmulationEnabled", {enabled: true});
await send("Page.navigate", {url: base}); await sleep(1800);
const result = await send("Runtime.evaluate", {awaitPromise: true, returnByValue: true, expression: `(async () => {
  const {room, api} = await import('/web/room.js');
  const {mount} = await import('/web/panels/chair.js');
  const oldRoster = room.state.roster, oldArcs = room.state.arcs, oldGet = api.get, oldPost = api.post, oldArc = room.arc;
  const arc = room.arc || 'HARNESS_tsar'; room.arc = arc;
  const oc = {arc, chair: 'oc', instance: 'oc', role: 'OC', session_id: 'oc-session', origin: 'room', declared: true};
  room.state.roster = [oc];
  room.state.arcs = [{arc, supersede_target: 'from_jake_to_all_001.md'}];
  api.get = async (path) => path.startsWith('/api/chair/') ? {lines: [], cursor: 0, total: 0} : {messages: [], events: [], arcs: [{arc}]};
  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  let during = null, onPost = null;
  api.post = async (path, payload) => {
    await wait(40); if (onPost) onPost();
    during = {active: document.activeElement === input, readOnly: input.readOnly, disabled: input.disabled};
    return path === '/api/broadcast' ? {room: arc, seq: 5} : {seq: 1, kind: payload.kind, to: [payload.chair]};
  };
  const body = document.createElement('div'); document.body.append(body);
  const panel = mount(body, {chair: oc.session_id, split: true}); panel.setChair(oc.session_id);
  const c = body.querySelector('[data-say]'), q = (s) => c.querySelector(s), input = q('[data-msg]');
  const type = (text) => { input.value = text; input.dispatchEvent(new Event('input', {bubbles: true})); };
  await wait(30);
  const out = {};
  input.focus(); type('first'); q('[data-send]').click(); await wait(120);
  out.routeDuring = !!during && during.active && during.readOnly && !during.disabled;
  out.routeAfter = document.activeElement === input && !input.readOnly && !input.disabled && input.value === '';
  type('second'); q('[data-send]').click(); await wait(120);
  out.routeSecond = document.activeElement === input && input.value === '';
  const select = q('[data-target]'); select.value = 'broadcast'; select.dispatchEvent(new Event('change', {bubbles: true}));
  during = null; input.focus(); type('to all'); q('[data-send]').click(); await wait(160);
  out.broadcastDuring = !!during && during.active && during.readOnly && !during.disabled;
  out.broadcastAfter = document.activeElement === input && !input.readOnly && !input.disabled && input.value === '';
  // P20-9: a real mouse click focuses the Send button, which then disables while sending and drops focus to the page. Focus the
  // button first (script .click() alone never does). Kept on the button or nowhere: back in the box. Moved by the owner: left alone.
  select.value = 'route'; select.dispatchEvent(new Event('change', {bubbles: true}));
  const btn = q('[data-send]'), other = document.createElement('input'); body.append(other);
  type('third'); btn.focus(); btn.click(); await wait(120);
  out.clickRefocus = document.activeElement === input && input.value === '';
  onPost = () => other.focus();
  type('fourth'); btn.focus(); btn.click(); await wait(120);
  out.clickMovedAway = document.activeElement === other;
  onPost = null; type('fifth'); other.focus(); btn.click(); await wait(120);
  out.clickFromElsewhere = document.activeElement === other;
  panel.stop(); body.remove();
  api.get = oldGet; api.post = oldPost; room.state.roster = oldRoster; room.state.arcs = oldArcs; room.arc = oldArc;
  return out;
})()`});
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });
if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
const got = result.result.value, ok = Object.values(got || {}).every(Boolean) && !errors.length;
console.log(`${ok ? "PASS" : "FAIL"} composer focus pin :: ${JSON.stringify(got)}`);
if (errors.length) console.error(errors.join("\n"));
process.exitCode = ok ? 0 : 1;
