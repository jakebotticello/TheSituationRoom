// P53-1 (owner room:1457413): the milestone dropdown in the Project card. A ledger with no stored milestone has the implicit open M1 and shows no dropdown; with
// stored milestones the board opens on the newest OPEN one, closed ones stay selectable, and the pick scopes the Project count, list and modal AND the
// Phase picker. A pick survives a repaint (and keeps its dropdown element), clears when the arc changes, and never opens the Project modal from the select.
// Run: node web/tests/run_page.mjs test_milestone_picker.mjs   (the runner's static server on the checkout, fixtures page only)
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
  const phases = (ids) => ids.map((pid) => ({id: pid, name: 'Phase ' + pid, observations: obs(2)}));
  const done = (...ids) => ids.flatMap((n) => [1, 2].map((i) => ({phase: n, observation: 'Check ' + i})));
  const M1 = {id: 1, name: 'Milestone 1', from_phase: 0, closed: true}, M2 = {id: 2, name: 'Interface', from_phase: 2, closed: false};
  let ledger;
  const none = {phases: phases([1, 2, 3]), passed: [{phase: 1}], observed: done(1)};
  const two = {...none, milestones: [M1, M2]};
  api.get = async (path) => path === '/api/phases' ? ledger : originalGet(path);
  const handlers = new Map(), fake = {arc: 'A', on: (k, fn) => handlers.set(k, fn)};
  const el = document.createElement('section'), projectEl = document.createElement('section');
  el.className = 'telemetry-card phase-progress'; el.style.cssText = 'display:block;width:240px;height:110px;position:relative';
  projectEl.className = 'telemetry-card project-progress'; projectEl.style.cssText = 'width:240px;height:110px;position:relative';
  document.body.append(projectEl, el);
  ledger = none;
  walk.mount(el, fake, projectEl);
  await sleep0();
  const ms = () => projectEl.querySelector('.milestone-pick'), pick = () => el.querySelector('.phase-pick');
  const count = () => projectEl.querySelector('.telemetry-heading strong')?.textContent;
  const kicker = () => el.querySelector('.telemetry-kicker')?.textContent;
  const labels = (s) => [...s.options].map((o) => o.textContent).join('|');
  const modalOpen = () => { const m = document.querySelector('.progress-modal'); return Boolean(m && !m.hidden); };
  const closeModal = () => document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));
  const choose = async (v) => { ms().value = String(v); ms().dispatchEvent(new Event('change', {bubbles: true})); await sleep0(); };
  const reload = async (key = 'phases') => { await handlers.get(key)(); await sleep0(); };
  const r = {};
  r.noStoredMilestoneShowsNoDropdown = ms().hidden === true && count() === '1 of 3 phases' && kicker() === 'Phase 2';
  ledger = two; await reload();
  r.opensOnTheNewestOpenMilestone = labels(ms()) === 'Milestone 1 (closed)|Interface (current)' && ms().value === '2' && !ms().hidden;
  r.projectAndPhasePickerAreScopedToIt = count() === '0 of 2 phases' && kicker() === 'Phase 2' && labels(pick()) === '2 (current)|3';
  await choose(1);
  r.aClosedMilestoneStaysSelectable = count() === '1 of 1 phase' && labels(pick()) === '1' && /Every phase has passed/.test(el.textContent) && ms().value === '1';
  const keep = ms();
  await reload();
  r.pickSurvivesRepaintAndKeepsItsElement = ms() === keep && ms().value === '1' && count() === '1 of 1 phase';
  ms().dispatchEvent(new MouseEvent('click', {bubbles: true}));
  await sleep0();
  r.theSelectNeverOpensTheModal = !modalOpen();
  projectEl.click(); await sleep0();
  r.projectModalListsOnlyTheChosenMilestone = modalOpen() && document.querySelectorAll('.progress-modal .project-phase-row').length === 1;
  closeModal(); await sleep0();
  await choose(2);
  r.backToTheOpenOneRescopes = count() === '0 of 2 phases' && labels(pick()) === '2 (current)|3';
  await choose(1);
  fake.arc = 'B';
  await reload('state');
  r.roomChangeResetsThePick = ms().value === '2' && count() === '0 of 2 phases';
  ledger = {...none, milestones: [{...M1}, {...M2, closed: true}]}; await reload();
  r.allClosedShowsTheNewestAsClosedNeverCurrent = labels(ms()) === 'Milestone 1 (closed)|Interface (closed)' && ms().value === '2' && !/current/.test(labels(ms()));
  ledger = none; await reload();
  r.backToNoMilestonesHidesItAgain = ms().hidden === true && count() === '1 of 3 phases';
  api.get = originalGet; el.remove(); projectEl.remove();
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
