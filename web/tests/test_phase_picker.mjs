// orch#167, the phase strip's dropdown (owner room:658545): the strip shows the lowest incomplete phase by default; picking a phase number
// shows that phase's items, completed ones included. A pick survives a repaint, falls back when its phase leaves the ledger, clears when
// the arc changes, and never opens the strip's modal from the dropdown itself; the strip opens the shown phase. An empty ledger opens no modal.
// Run: node web/tests/run_page.mjs test_phase_picker.mjs http://127.0.0.1:8799/web/index.html?fixtures=1 (a static server on the checkout).
import {CDP_PORT} from "./cdp_port.mjs";
import {isFixturesUrl} from "./fixtures_url.mjs";

const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!isFixturesUrl(base)) { console.error("ABORT: fixtures URL required"); process.exit(2); }
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const t = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(t.webSocketDebuggerUrl), pending = new Map(), errors = [];
let id = 0;
ws.addEventListener("message", (m) => { const msg = JSON.parse(m.data);
  if (msg.id && pending.has(msg.id)) { const {res, rej} = pending.get(msg.id); pending.delete(msg.id);
    msg.error ? rej(new Error(msg.error.message)) : res(msg.result); }
  if (msg.method === "Runtime.exceptionThrown") errors.push(msg.params.exceptionDetails.text); });
await new Promise((r) => ws.addEventListener("open", r));
const send = (method, params = {}) => new Promise((res, rej) => { const i = ++id; pending.set(i, {res, rej}); ws.send(JSON.stringify({id: i, method, params})); });
await send("Runtime.enable");
await send("Page.navigate", {url: base}); await sleep(2500);
const out = await send("Runtime.evaluate", {awaitPromise: true, returnByValue: true, expression: `(async () => {
  const walk = await import('/web/panels/walk.js');
  const {api} = await import('/web/room.js'), originalGet = api.get;
  const sleep0 = () => new Promise((r) => setTimeout(r, 0));
  const obs = (n) => Array.from({length: n}, (_, i) => ({name: 'Item ' + (i + 1), acceptance: 'Check ' + (i + 1)}));
  let ledger;
  const phases = (ids) => ids.map((pid) => ({id: pid, name: 'Phase ' + pid, observations: obs(pid === 2 ? 3 : 2)}));
  const fresh = {phases: phases([1, 2, 3]), passed: [{phase: 1}], observed: [{phase: 1, observation: 'Check 1'}, {phase: 1, observation: 'Check 2'}, {phase: 2, observation: 'Check 1'}]};
  api.get = async (path) => path === '/api/phases' ? ledger : originalGet(path);
  const handlers = new Map(), fake = {arc: 'A', on: (k, fn) => handlers.set(k, fn)};
  const el = document.createElement('section');
  el.className = 'telemetry-card phase-progress'; el.style.cssText = 'display:block;width:240px;height:110px';
  document.body.appendChild(el);
  ledger = fresh;
  walk.mount(el, fake, null);
  await sleep0();
  const pick = el.querySelector('.phase-pick');
  const kicker = () => el.querySelector('.telemetry-kicker')?.textContent;
  const modal = () => document.querySelector('.progress-modal');
  const modalOpen = () => Boolean(modal() && !modal().hidden);
  const closeModal = () => document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));
  const choose = async (v) => { pick.value = String(v); pick.dispatchEvent(new Event('change', {bubbles: true})); await sleep0(); };
  const states = () => [...el.querySelectorAll('.progress-node')].map((n) => n.classList.contains('done') ? 'done' : n.classList.contains('active') ? 'active' : n.className);
  const r = {};
  r.defaultIsLowestIncomplete = kicker() === 'Phase 2' && pick.value === '2' && !pick.hidden
    && [...pick.options].map((o) => o.textContent).join('|') === '1|2 (current)|3' && states().join() === 'done,active,active';
  const box = (n) => n.getBoundingClientRect(), strip = box(el);
  r.pickerLowerRight = box(pick).right <= strip.right && box(pick).bottom <= strip.bottom && box(pick).top > strip.top + strip.height / 2;
  await choose(1);
  r.passedPhaseShowsItemsDone = kicker() === 'Phase 1' && states().join() === 'done,done';
  await handlers.get('phases')(); await sleep0();
  r.pickSurvivesRepaint = kicker() === 'Phase 1' && pick.value === '1';
  pick.dispatchEvent(new MouseEvent('click', {bubbles: true}));
  pick.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));
  pick.dispatchEvent(new KeyboardEvent('keydown', {key: ' ', bubbles: true}));
  await sleep0();
  r.dropdownEventsOpenNoModal = !modalOpen();
  el.click(); await sleep0();
  r.stripOpensTheShownPhase = modalOpen() && /Phase 1/.test(modal().textContent.slice(0, 80));
  closeModal(); await sleep0();
  ledger = {...fresh, phases: phases([2, 3])};
  await handlers.get('phases')(); await sleep0();
  r.vanishedPickFallsBack = kicker() === 'Phase 2' && pick.value === '2';
  await choose(3);
  fake.arc = 'B'; ledger = fresh;
  await handlers.get('state')(); await sleep0();
  r.arcChangeClearsPick = kicker() === 'Phase 2';
  ledger = {phases: [], passed: [], observed: []};
  await handlers.get('phases')(); await sleep0();
  el.click(); await sleep0();
  r.emptyLedgerOpensNoModal = !modalOpen() && pick.hidden;
  ledger = {phases: phases([1, 2]), passed: [{phase: 1}, {phase: 2}], observed: [1, 2].flatMap((n) => [1, 2, 3].map((i) => ({phase: n, observation: 'Check ' + i})))};
  await handlers.get('phases')(); await sleep0();
  r.allPassedStillPicks = /Every phase has passed/.test(el.textContent) && !pick.hidden && pick.options.length === 2;
  await choose(2);
  r.pickedAfterAllPassed = kicker() === 'Phase 2' && states().join() === 'done,done,done';
  api.get = originalGet; el.remove();
  return r;
})()`});
const r = out.result.value;
let checks = 0, fails = 0;
for (const [name, ok] of Object.entries(r || {})) { checks++; if (!ok) fails++; console.log(`${ok ? "PASS" : "FAIL"} ${name}`); }
if (out.exceptionDetails || !r) { fails++; console.log("FAIL page exception", out.exceptionDetails?.exception?.description || out.exceptionDetails?.text); }
checks++; if (errors.length) { fails++; console.log("FAIL no page exceptions", errors); } else console.log("PASS no page exceptions");
await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`); ws.close();
console.log(`${checks - fails}/${checks} passed`);
process.exitCode = fails ? 1 : 0;
