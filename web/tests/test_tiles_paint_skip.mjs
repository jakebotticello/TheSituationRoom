// G97: the Roles tiles (web/panels/tiles.js) repaint only when a rendered input changed. Runs only against fixtures.
// A roster push with the same rendered content writes nothing to the tiles; a changed meter tooltip, task or state repaints; a
// resize still re-attaches the cards (and so re-measures). The writes are counted with MutationObservers on the tab strips and the
// card container, not on the chair panels inside the cards (they poll on their own).
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: the tiles paint test requires fixtures=1");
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
  const {room} = await import('/web/room.js');
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const prior = structuredClone(room.state.roster || []), arc = room.arc || 'HARNESS_tsar';
  const row = (name, role, extra = {}) => ({arc, chair: name, instance: name, session_id: 'tiles-skip-' + name, role, seat: 'CC', declared: true,
    origin: 'room', presence: 'room', state: 'busy', activity: 'busy', task: {text: 'task ' + name}, context: {pct: 20, window: 100, source: 'probe'}, ...extra});
  const push = async (rows) => { room.state.roster = structuredClone(rows); room.emit('roster', room.state.roster); await wait(60); };
  const rows = [row('skipa', 'ENG'), row('skipb', 'REV', {state: 'idle', activity: 'idle'})];
  await push(rows);
  const host = document.getElementById('workroomTiles');
  const strips = [...host.querySelectorAll('.seat-tabs')];
  let writes = 0;
  const watch = new MutationObserver((records) => { writes += records.length; });
  watch.observe(host, {childList: true});
  for (const strip of strips) watch.observe(strip, {childList: true, subtree: true, characterData: true, attributes: true});
  const count = async (act) => { watch.takeRecords(); writes = 0; await act(); await wait(60); writes += watch.takeRecords().length; return writes; };
  const out = {strips: strips.length >= 2};
  out.sameRosterTwice = await count(async () => { await push(rows); await push(rows); });
  out.unrenderedFieldIgnored = await count(() => push(rows.map((r) => ({...r, internal_counter: 5}))));
  const meterRows = rows.map((r) => r.instance === 'skipa' ? {...r, context: {...r.context, pct: 55}} : r);
  out.meterChanged = await count(() => push(meterRows));
  out.meterTooltipShown = [...host.querySelectorAll('.seat-tab .headroom')].some((e) => /55% used/.test(e.title));
  const titleRows = meterRows.map((r) => r.instance === 'skipa' ? {...r, context: {...r.context, source: 'other source'}} : r);
  out.tooltipOnlyChanged = await count(() => push(titleRows));
  out.tooltipOnlyShown = [...host.querySelectorAll('.seat-tab .headroom')].some((e) => /other source/.test(e.title));
  const taskRows = titleRows.map((r) => r.instance === 'skipb' ? {...r, task: {text: 'a new task'}} : r);
  out.taskChanged = await count(() => push(taskRows));
  out.taskShown = [...host.querySelectorAll('.tab-task')].some((e) => e.textContent === 'a new task');
  out.stateChanged = await count(() => push(taskRows.map((r) => r.instance === 'skipb' ? {...r, state: 'busy', activity: 'busy'} : r)));
  out.resizeReattaches = await count(async () => { dispatchEvent(new Event('resize')); });
  // A saved pick that differs with every rendered field equal (a workspace switch) must repaint: pick the second ENG tab,
  // which moves ctx.ws.tiles.pick, then re-emit the same roster.
  const engRows = [...taskRows, row('skipc', 'ENG')];
  await push(engRows);
  const tab = [...host.querySelectorAll('.seat-tab')].find((b) => b.dataset.seatKey && /skipc/.test(b.textContent + b.dataset.seatKey));
  out.pickTabFound = !!tab;
  if (tab) { tab.click(); await wait(60); }
  out.pickOnlyChanged = await count(() => push(engRows));
  watch.disconnect();
  // F1: Role feeds painted while hidden measures height 0 and would keep short-cards after the view opens. Hide it, change the card set,
  // then open it: the cards must be measured at the real height (no short-cards, a non-selected tab laid out).
  const go = (name) => document.querySelector('.nav-item[data-go="' + name + '"]').click();
  go('dashboard'); await wait(150);
  await push([...engRows, row('skipd', 'QCA')]);
  out.hiddenHeight = host.clientHeight;
  go('workroom'); await wait(300);
  const hiddenTab = [...host.querySelectorAll('.seat-tab')].find((b) => b.getAttribute('aria-selected') === 'false');
  out.shownHeight = host.clientHeight;
  out.shownNotShort = !host.classList.contains('short-cards');
  out.shownTabLaidOut = !!hiddenTab && hiddenTab.offsetHeight > 0;
  out.shownBodyLaidOut = [...host.querySelectorAll('.panel.tile > .body')].some((b) => b.offsetHeight > 0);
  await push(prior);
  return out;
})()`});
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });
if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
const got = result.result.value;
const ok = got.strips && got.sameRosterTwice === 0 && got.unrenderedFieldIgnored === 0
  && got.meterChanged > 0 && got.meterTooltipShown && got.tooltipOnlyChanged > 0 && got.tooltipOnlyShown
  && got.taskChanged > 0 && got.taskShown && got.stateChanged > 0 && got.resizeReattaches > 0
  && got.pickTabFound && got.pickOnlyChanged > 0
  && got.hiddenHeight === 0 && got.shownHeight > 300 && got.shownNotShort && got.shownTabLaidOut && got.shownBodyLaidOut && !logs.length;
console.log(`${ok ? "PASS" : "FAIL"} tiles paint skips an unchanged roster and repaints a changed meter, tooltip, task, state and a resize :: ${JSON.stringify(got)}`);
if (!ok) process.exitCode = 1;
