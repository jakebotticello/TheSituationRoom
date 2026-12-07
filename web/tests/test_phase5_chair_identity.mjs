// Phase 5 chair continuity and Stop fence. Runs only against fixtures; no live POST is possible.
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: Phase 5 browser test requires fixtures=1");
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(target.webSocketDebuggerUrl);
let nextId = 0; const pending = new Map(), logs = [];
ws.addEventListener("message", (message) => {
  const item = JSON.parse(message.data);
  if (item.id && pending.has(item.id)) {
    const {resolve, reject} = pending.get(item.id); pending.delete(item.id);
    item.error ? reject(new Error(item.error.message)) : resolve(item.result);
  }
  if (item.method === "Runtime.exceptionThrown") logs.push(item.params.exceptionDetails.exception?.description || item.params.exceptionDetails.text);
});
await new Promise((resolve) => ws.addEventListener("open", resolve));
const send = (method, params = {}) => new Promise((resolve, reject) => {
  const id = ++nextId; pending.set(id, {resolve, reject}); ws.send(JSON.stringify({id, method, params}));
});
await send("Runtime.enable");
await send("Emulation.setDeviceMetricsOverride", {width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false, screenWidth: 1920, screenHeight: 1080});
await send("Page.navigate", {url: base}); await sleep(2500);
const result = await send("Runtime.evaluate", {awaitPromise: true, returnByValue: true, expression: `(async () => {
  const {room, api} = await import('/web/room.js');
  const tiles = await import('/web/panels/tiles.js');
  const priorRoster = structuredClone(room.state.roster || []), priorPost = api.post, priorStream = room.stream;
  const arc = room.arc || 'HARNESS_tsar', streams = [], posts = [];
  class FakeEventSource {
    constructor(url) { this.url = url; this.listeners = new Map(); this.closed = false; streams.push(this); }
    addEventListener(name, fn) { this.listeners.set(name, fn); }
    emit(name, data) { this.listeners.get(name)?.({data: JSON.stringify(data)}); }
    close() { this.closed = true; }
  }
  room.stream = (url) => new FakeEventSource(url);
  let resolveStop;
  api.post = (path, payload) => { posts.push({path, payload}); return new Promise((resolve) => { resolveStop = resolve; }); };
  const row = (session, name) => ({arc, chair: 'cc7', instance: 'cc7', session_id: session, display_name: name,
    role: 'ENG', seat: 'CC', declared: true, origin: 'room', presence: 'room', state: 'busy', activity: 'busy',
    task: {text: 'Phase 5'}, context: {pct: 20, window: 100}});
  const first = row('phase5-s1', 'First occupant'), successor = row('phase5-s2', 'Successor occupant');
  const relayTwin = {...first, arc: null, session_id: 'phase5-relay-twin', display_name: 'Relay twin',
    declared: false, origin: 'relay', presence: 'relay', state: 'idle', activity: 'idle'};
  const relayOnly = {...relayTwin, chair: 'relay-only', instance: 'relay-only', session_id: 'phase5-relay-only'};
  const stableKey = tiles.chairKey(first) === tiles.chairKey(successor);
  const activeArcFallback = tiles.chairIdentity({chair: 'cc7'}).arc === room.arc;
  const vacantHidden = tiles.seatsOf([{...first, session_id: 'gone', presence: 'vacant', state: 'vacant', activity: 'vacant'}], arc, '', true).length === 0;
  room.setArc(''); room.state.roster = [relayOnly]; room.emit('roster', room.state.roster); await new Promise((r) => setTimeout(r, 40));
  document.querySelector('.team-card[data-agent-key="phase5-relay-only"]')?.click(); await new Promise((r) => setTimeout(r, 20));
  const refusedModal = document.querySelector('.agent-modal'), arcLessOpenRefused = !refusedModal || refusedModal.hidden;
  refusedModal?.querySelector('.agent-modal-close')?.click();
  room.setArc(arc);
  room.state.roster = [first]; room.emit('roster', room.state.roster); await new Promise((r) => setTimeout(r, 80));
  document.querySelector('.team-card[data-agent-key="phase5-s1"]')?.click();
  const modal = document.querySelector('.agent-modal');
  room.state.roster = [first, relayTwin]; room.emit('roster', room.state.roster); await new Promise((r) => setTimeout(r, 40));
  const arcLessTwinIgnored = !modal?.hidden && /First occupant/.test(modal?.querySelector('.agent-modal-identity')?.textContent || '');
  document.querySelector('[data-agent-view="screen"]')?.click(); await new Promise((r) => setTimeout(r, 20));
  streams.at(-1)?.emit('feed', {generation: 7, cols: 80, rows: 24, reset: true, data: btoa('working')});
  const stop = document.querySelector('[data-screen-stop]'), enabledAtSeven = !!stop && !stop.disabled;
  stop?.click(); await Promise.resolve();
  document.querySelector('[data-agent-view="screen"]')?.click();
  streams.at(-1)?.emit('feed', {generation: 7, cols: 80, rows: 24, reset: false, data: btoa('still working')});
  document.querySelector('[data-screen-stop]')?.click(); await Promise.resolve();
  const sameViewKeptOneStream = streams.length === 1;
  room.state.roster = [successor]; room.emit('roster', room.state.roster); await new Promise((r) => setTimeout(r, 40));
  resolveStop?.({event: 'room:old-stop'}); await new Promise((r) => setTimeout(r, 20));
  const identityFollowed = /Successor occupant/.test(modal?.querySelector('.agent-modal-identity')?.textContent || '');
  const staleResultDropped = !/old-stop|stop sent/.test(modal?.querySelector('[data-screen-status]')?.textContent || '');
  const exactPost = posts.length === 1 && posts[0].path === '/api/chair/interrupt' && posts[0].payload.chair === 'cc7' && posts[0].payload.generation === 7;
  room.state.roster = []; room.emit('roster', room.state.roster); await new Promise((r) => setTimeout(r, 20));
  const removedClosed = !!modal?.hidden;
  api.post = priorPost; room.stream = priorStream; room.state.roster = priorRoster; room.emit('roster', priorRoster);
  return {stableKey, activeArcFallback, vacantHidden, arcLessOpenRefused, arcLessTwinIgnored, enabledAtSeven, sameViewKeptOneStream, exactPost, identityFollowed, staleResultDropped, removedClosed};
})()`});
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });
if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
const got = result.result.value, ok = Object.values(got || {}).every(Boolean) && !logs.length;
console.log(`${ok ? "PASS" : "FAIL"} Phase 5 logical-chair handoff and generation-fenced Stop :: ${JSON.stringify(got)}`);
if (logs.length) console.error(logs.join("\n"));
process.exitCode = ok ? 0 : 1;
