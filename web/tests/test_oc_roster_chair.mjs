// P36-22 (orch#264): the Roster's Switch, Replace and Stop OC controls follow the row's OC role and send the ROW'S OWN chair, so a
// room whose OC is `orch` has them, the legacy `oc` row is unchanged, and an edit opened on one OC row never shows on or posts for another.
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8799/web/roster.html?fixtures=1&timers=0", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: OC roster chair test requires fixtures=1");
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
await send("Page.navigate", {url: base}); await sleep(1800);
for (let attempt = 0; attempt < 20; attempt++) {                       // the fixtures roster must be in before the rows are replaced
  const ready = await send("Runtime.evaluate", {returnByValue: true, awaitPromise: true,
    expression: `import('/web/room.js').then(({room}) => Boolean(room.state?.roster?.length))`});
  if (ready.result.value) break;
  await sleep(250);
}
const result = await send("Runtime.evaluate", {awaitPromise: true, returnByValue: true, expression: `(async () => {
  const {room, api} = await import('/web/room.js');
  if (!room.state) return {diagnostic: 'room.state is null; page says: ' + document.body.innerText.slice(0, 400)};
  const arc = room.arc || 'HARNESS_tsar', prior = room.state.roster, priorPost = api.post, priorCfg = room.state.config;
  const seat = (name, extra = {}) => ({arc, chair: name, instance: name, session_id: 'sess-' + name, role: 'ENG', seat: 'CC', origin: 'room',
    declared: true, presence: 'occupied', state: 'idle', activity: 'idle', vendor: 'claude', model: 'claude-opus-5-5', generation: 7, ...extra});
  const rows = [seat('orch', {role: 'OC', seat: 'OC'}), seat('oc', {role: 'OC', seat: 'OC', generation: 3}),
                seat('engi3', {state: 'stopping'}), seat('relay-oc', {role: 'OC', seat: 'OC', origin: 'relay'})];
  const posts = [];
  api.post = async (path, body) => { posts.push([path, body]); if (path === '/api/chair/target' && body.clear) return {chair: body.chair, cleared: true}; throw new Error('fixture refuses ' + path); };
  room.state.roster = rows; room.emit('roster', rows);
  await new Promise((resolve) => setTimeout(resolve, 200));
  const rowOf = (name) => [...document.querySelectorAll('tbody tr')].find((tr) => tr.textContent.includes(name === 'oc' ? 'oc' : name) && tr.querySelector('[data-oc-chair]') && tr.querySelector('[data-oc-chair]').dataset.ocChair === name);
  const has = (name, sel) => !!rowOf(name)?.querySelector(sel);
  const out = {};
  out.orchHasReplaceAndStop = has('orch', '[data-oc-repl-open]') && has('orch', '[data-oc-stop]');
  out.ocRowUnchanged = has('oc', '[data-oc-repl-open]') && has('oc', '[data-oc-stop]');
  const allButtons = [...document.querySelectorAll('[data-oc-chair]')].map((b) => b.dataset.ocChair);
  // A row the room says is stopping is a normal state, never painted as the error-styled unknown (QCA F2, Fable 812368).
  const stoppingChip = [...document.querySelectorAll('tbody tr')].find((tr) => tr.textContent.includes('engi3'))?.querySelector('.st');
  out.stoppingNotUnknown = !!stoppingChip && stoppingChip.classList.contains('stopping') && !stoppingChip.classList.contains('unknown');
  out.noControlsOnEngOrRelay = !allButtons.includes('engi3') && !allButtons.includes('relay-oc');
  // Stop on the orch row: the confirmation belongs to orch alone, and the POST names orch with the row's generation.
  rowOf('orch').querySelector('[data-oc-stop]').click();
  await new Promise((resolve) => setTimeout(resolve, 100));
  out.stopConfirmOnlyOnOrch = has('orch', '[data-oc-stop-go]') && !has('oc', '[data-oc-stop-go]');
  rowOf('orch').querySelector('[data-oc-stop-go]').click();
  await new Promise((resolve) => setTimeout(resolve, 150));
  out.stopPost = JSON.stringify(posts.filter(([p]) => p === '/api/chair/stop'));
  // Replace on the legacy oc row: the editor opens on oc only, and Set pick posts the target for oc, never orch.
  rowOf('oc').querySelector('[data-oc-repl-open]').click();
  await new Promise((resolve) => setTimeout(resolve, 100));
  out.replaceEditorOnlyOnOc = has('oc', '[data-oc-repl-set]') && !has('orch', '[data-oc-repl-set]');
  // F4: cancelling the pick on the orch row must not close the editor open on the oc row.
  rows[0].oc_target = {vendor: 'codex', models: {}}; room.emit('roster', rows);
  await new Promise((resolve) => setTimeout(resolve, 100));
  rowOf('orch').querySelector('[data-oc-clear]').click();
  await new Promise((resolve) => setTimeout(resolve, 150));
  out.otherRowsEditorSurvives = has('oc', '[data-oc-repl-set]');
  rowOf('oc').querySelector('[data-oc-repl-set]').click();
  await new Promise((resolve) => setTimeout(resolve, 150));
  out.targetPost = JSON.stringify(posts.filter(([p]) => p === '/api/chair/target').map(([p, b]) => b.chair));
  api.post = priorPost; room.state.roster = prior; room.state.config = priorCfg; room.emit('roster', prior);
  return out;
})()`});
const v = result.result?.value;
console.log(JSON.stringify(v));
if (v?.diagnostic) console.error(v.diagnostic);
if (result.exceptionDetails) console.error("page exception: " + (result.exceptionDetails.exception?.description || result.exceptionDetails.text));
const failures = [];
const want = {orchHasReplaceAndStop: true, ocRowUnchanged: true, noControlsOnEngOrRelay: true, stoppingNotUnknown: true, otherRowsEditorSurvives: true, stopConfirmOnlyOnOrch: true, replaceEditorOnlyOnOc: true,
  stopPost: JSON.stringify([["/api/chair/stop", {chair: "orch", generation: 7}]]), targetPost: JSON.stringify(["orch", "oc"])};
for (const [k, x] of Object.entries(want)) if (v?.[k] !== x) failures.push(`${k}: ${JSON.stringify(v?.[k])} != ${JSON.stringify(x)}`);
if (errors.length) failures.push("page errors: " + errors.join(" | "));
ws.close(); await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`).catch(() => {});
if (failures.length) { console.error("FAIL\n" + failures.join("\n")); process.exit(1); }
console.log("OK");
