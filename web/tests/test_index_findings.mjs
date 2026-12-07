// P19-6 (cc1#20, cc1#23): the live-path defects the Fable reviews of index.html found, each pinned where a user hits it.
// Rename from the keyboard, a failed or cancelled rename save, an arc identity save across an arc switch, an event that
// appends while the recent-events fetch runs, and the Reviews card on "every arc". fixtures=1, a fresh page.
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: index findings browser test requires fixtures=1");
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
await send("Network.enable");
await send("Network.setCacheDisabled", {cacheDisabled: true});   // the bytes under test, never a cached page from an earlier run
await send("Page.navigate", {url: base}); await sleep(2500);
const result = await send("Runtime.evaluate", {awaitPromise: true, returnByValue: true, expression: `(async () => {
  const {room, api} = await import('/web/room.js');
  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const oldPost = api.post, oldGet = api.get, got = {};
  const key = (k, extra = {}) => new KeyboardEvent('keydown', {key: k, bubbles: true, cancelable: true, ...extra});
  const seat = room.state.roster.find((r) => r.chair === 'eng_cc1'), other = room.state.roster.find((r) => r.chair === 'eng_cc2');
  const arcs = [{arc: 'A', project_name: 'Alpha', theme_color: '#112233'}, {arc: 'B', project_name: 'Beta', theme_color: '#445566'}];
  document.querySelector('.nav-item[data-go="roster"]').click(); await wait(100);
  const roster = () => document.querySelector('.view[data-view="roster"]');
  const editFor = (r) => roster().querySelector('[data-roster-name-edit="' + r.session_id + '"]');

  // F3/F2: Enter and Space on the rename buttons are the button's own, never an open-card key.
  const edit = editFor(seat);
  const enter = key('Enter'); edit.dispatchEvent(enter);
  got.renameKeyIsTheButtons = !enter.defaultPrevented && !document.body.classList.contains('agent-modal-open');

  // F2: a rename saved with Enter that the server refuses shows its error.
  edit.click(); await wait(50);
  let input = roster().querySelector('[data-roster-name]'); input.focus(); input.value = 'Nope';
  input.dispatchEvent(new Event('input', {bubbles: true}));
  api.post = async (p) => { if (p === '/api/seat/name') throw new Error('name refused'); return oldPost.call(api, p); };
  input.dispatchEvent(key('Enter')); await wait(80);
  got.enterFailureShowsError = /name refused/.test(roster().querySelector('[data-renameres]')?.textContent || '');
  roster().querySelector('[data-roster-name-cancel]').click(); await wait(30);

  // F4: Escape while a save is in flight still names the seat that was saved, and leaves the closed editor closed.
  let release; api.post = (p) => p === '/api/seat/name' ? new Promise((resolve) => { release = () => resolve({display_name: 'Saved Name'}); }) : oldPost.call(api, p);
  editFor(seat).click(); await wait(50);
  input = roster().querySelector('[data-roster-name]'); input.focus(); input.value = 'Saved Name';
  input.dispatchEvent(new Event('input', {bubbles: true}));
  input.dispatchEvent(key('Enter')); await wait(30);
  roster().querySelector('[data-roster-name]').dispatchEvent(key('Escape')); await wait(30);
  editFor(other).click(); await wait(30);
  release(); await wait(80);
  got.cancelledSaveStillNamesTheSeat = room.state.roster.find((r) => r.session_id === seat.session_id).display_name === 'Saved Name'
    && !room.state.roster.some((r) => r.session_id === other.session_id && r.display_name === 'Saved Name');
  got.oldSuccessKeepsNewEditor = roster().querySelector('[data-roster-name]')?.value === (other.display_name || other.chair || other.instance);
  roster().querySelector('[data-roster-name-cancel]').click();

  // An older failed POST must not unlock or discard a newer save, even for the same seat.
  const pendingNames = [];
  api.post = (p) => p === '/api/seat/name' ? new Promise((resolve, reject) => pendingNames.push({resolve, reject})) : oldPost.call(api, p);
  editFor(seat).click(); await wait(30);
  roster().querySelector('[data-roster-name]').dispatchEvent(key('Enter')); await wait(30);
  roster().querySelector('[data-roster-name]').dispatchEvent(key('Escape')); await wait(30);
  editFor(seat).click(); await wait(30);
  input = roster().querySelector('[data-roster-name]'); input.value = 'Newer Name';
  input.dispatchEvent(new Event('input', {bubbles: true})); input.dispatchEvent(key('Enter')); await wait(30);
  pendingNames[0].reject(new Error('old failure')); await wait(50);
  got.oldFailureKeepsNewSaveLocked = roster().querySelector('[data-roster-name]')?.value === 'Newer Name'
    && roster().querySelector('[data-roster-name-save]')?.disabled === true
    && !roster().querySelector('[data-renameres]')?.textContent.includes('old failure');
  pendingNames[1].resolve({display_name: 'Newer Name'}); await wait(50);
  got.newSaveCompletes = !roster().querySelector('[data-roster-name]')
    && room.state.roster.find((r) => r.session_id === seat.session_id).display_name === 'Newer Name';
  api.post = oldPost;
  document.querySelector('.nav-item[data-go="dashboard"]').click(); await wait(50);
  got.noDashboardRename = !document.querySelector('.team-card .rename-trigger');

  // The arcs the rest runs on (the roster cards above are done with).
  room.state = {...room.state, arcs}; room.setArc('A'); room.emit('state', room.state); await wait(100);

  // cc1#20 F5: arc A's identity response lands on arc A even when B is selected by the time it arrives.
  let done; api.post = (p) => p === '/api/arc/identity' ? new Promise((resolve) => { done = () => resolve({arc: 'A', project_name: 'Alpha 2'}); }) : oldPost.call(api, p);
  const name = document.getElementById('projectName'); name.value = 'Alpha 2'; name.dispatchEvent(new Event('change', {bubbles: true})); await wait(30);
  room.setArc('B'); await wait(30); done(); await wait(80);
  const rowOf = (a) => room.state.arcs.find((r) => r.arc === a);
  got.identityLandsOnItsArc = rowOf('A').project_name === 'Alpha 2' && rowOf('B').project_name === 'Beta';
  api.post = oldPost;

  // F8: an event that appends while the recent fetch runs is still there when the fetch lands.
  room.setArc('A'); room.emit('state', room.state); await wait(300);   // earlier fetches settle first, so the stubbed one is the only one in flight
  let land; api.get = (p) => /^\\/api\\/stream\\?/.test(p) ? new Promise((resolve) => { land = () => resolve({events: [], cursor: 1}); }) : oldGet.call(api, p);
  room.state = {...room.state, cursor: (room.state.cursor || 0) + 1}; room.emit('state', room.state); await wait(30);
  room.append({id: 'fx-midfetch', seq: 999998, arc: 'A', from: 'eng_cc1', to: ['room'], kind: 'say', subject: 'midfetch note', body: 'midfetch note', ts: new Date().toISOString()});
  land(); await wait(100);
  got.appendDuringFetchSurvives = [...document.querySelectorAll('.signal-row')].some((row) => row.textContent.includes('midfetch note'));   // Signals, not the Messages pane that shows every append
  api.get = oldGet;

  // F14 (cc1#20): "every arc" reads the room's review feed, not "unavailable".
  room.setArc(''); await wait(30);
  room.state = {...room.state, reviews: {due: [], completed: [], source: 'fx'}}; room.emit('state', room.state); await wait(50);
  got.everyArcReviewsKnown = document.querySelector('.review-due-total strong')?.textContent === '0';
  return got;
})()`});
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });
if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
const got = result.result.value, ok = !!got && Object.values(got).every(Boolean) && !logs.length;
console.log(`${ok ? "PASS" : "FAIL"} index.html review findings :: ${JSON.stringify(got)}`);
if (logs.length) console.error(logs.join("\n"));
process.exitCode = ok ? 0 : 1;
