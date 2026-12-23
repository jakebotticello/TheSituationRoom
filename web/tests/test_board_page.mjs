// Run: node web/tests/test_board_page.mjs [url] [port]   (headless Chrome on :9333 first; see web/tools/shot.mjs)
// Records its result on the test board as web.board_page (web/tools/testboard.mjs).
// The Build Board page on FIXTURES: counts, the one list on screen, its states, the tabs, and where focus goes when
// the board changes under it. Counts DOM ELEMENTS, never text grep.
import {record} from "../tools/testboard.mjs";
import {CDP_PORT} from "./cdp_port.mjs";
const [url = "http://127.0.0.1:8787/?fixtures=1", port = CDP_PORT] = process.argv.slice(2);
if (!/[?&]fixtures=1\b/.test(url)) { console.error("ABORT: not a fixtures URL"); process.exit(2); }
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let fails = 0, checks = 0;
const check = (name, ok, got) => { console.log(`${ok ? "PASS" : "FAIL"} ${name}${got !== undefined ? " :: " + JSON.stringify(got) : ""}`); checks++; if (!ok) fails++; };

const t = await (await fetch(`http://127.0.0.1:${port}/json/new?${encodeURIComponent(url)}`, {method: "PUT"})).json();
const ws = new WebSocket(t.webSocketDebuggerUrl);
let id = 0; const pending = new Map(); const logs = [];
ws.addEventListener("message", (m) => { const msg = JSON.parse(m.data);
  if (msg.id && pending.has(msg.id)) { const {res, rej} = pending.get(msg.id); pending.delete(msg.id); msg.error ? rej(new Error(msg.error.message)) : res(msg.result); }
  if (msg.method === "Runtime.exceptionThrown") logs.push("EXCEPTION " + (msg.params.exceptionDetails.exception?.description || msg.params.exceptionDetails.text));
  if (msg.method === "Runtime.consoleAPICalled" && msg.params.type === "error") logs.push("console.error " + msg.params.args.map((a) => a.value ?? a.description).join(" ")); });
await new Promise((r) => ws.addEventListener("open", r));
const send = (method, params = {}) => new Promise((res, rej) => { const i = ++id; pending.set(i, {res, rej}); ws.send(JSON.stringify({id: i, method, params})); });
await send("Runtime.enable");
const ev = async (expr) => { const r = await send("Runtime.evaluate", {expression: expr, returnByValue: true, awaitPromise: true});
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text); return r.result.value; };
const group = async (name, fn) => { try { await fn(); } catch (e) { check(`${name}: the cases ran`, false, e.message.split("\n")[0]); } };
// A static server sends no cache headers, so Chrome may hand back the module from the run before: load it all again.
await send("Page.enable"); await send("Page.reload", {ignoreCache: true}); await sleep(1500);
for (let i = 0; i < 100 && !(await ev(`import('/web/room.js').then(({room}) => !!room.state && !!document.querySelector('section[data-panel=board]'))`)); i++) await sleep(150);
await sleep(500);                                       // the fixtures' first state has painted every panel
await ev(`import('/web/room.js').then(({room}) => {
  room.setArc('HARNESS_tsar'); document.querySelector('[data-go="board"]').click();
  const long = 'Walk a fresh installation through the bundled project room, capture the account setup views, then verify the first response.';
  const rig = window.rig = {room, long};
  rig.base = () => ({dir: 'room log', error: null, boards: [
    {arc: 'HARNESS_tsar', instance: 'lead2', items: [
      {key: 'oc#5', id: '5', section: 'tobuild', lede: 'First five', summary: 'Short line.', owner: 'engi51'},
      {key: 'engi2#5', id: '5', section: 'tobuild', lede: 'Second five', summary: long, temp_path: '_scratch/x', temp_blocker: 'Keep until walked.'},
      {key: 'oc#6', id: '6', section: 'built', lede: 'Built one'},
      {key: 'oc#7', id: '7', section: 'deferred', lede: 'Later one', home: 'P53', temp_path: '_scratch/y'},
      {key: 'oc#8', id: '8', section: 'skipped', lede: 'Not one', reason: 'Already covered.'},
    ]},
    {arc: 'HARNESS_tsar', seat: 'desk', items: [
      {key: 'desk#1', id: '1', section: 'tobuild', lede: 'Seat owner', summary: long},
      {key: 'desk#2', id: '2', section: 'built', lede: 'Built two'},
    ]},
    {arc: 'HARNESS_tsar', items: [{key: 'x#1', id: '1', section: 'built', lede: 'No owner'}]},
    {arc: 'Catchall_Board', instance: 'oc', items: [{key: 'oc#9', id: '9', section: 'tobuild', lede: 'Elsewhere'}]},
  ]});
  rig.push = (b) => { room.state.board = b; room.emit('board', b); };
  rig.p = () => document.querySelector('section[data-panel=board]');
  rig.q = (s) => rig.p().querySelector(s);
  rig.all = (s) => [...rig.p().querySelectorAll(s)];
  rig.tab = (k) => rig.q('[role=tab][data-status="' + k + '"]');
  rig.sum = (k) => rig.all('[data-fk]').find((el) => el.dataset.fk === k);
  rig.shown = () => ({total: rig.q('[data-total]').textContent, counts: rig.all('[role=tab] [data-n]').map((n) => n.textContent),
    meter: rig.all('[data-meter] > span').map((s) => s.style.flexGrow), meterOff: rig.q('[data-meter]').hidden,
    titles: rig.all('[data-item] h4').map((h) => h.textContent), head: rig.q('.bp-head').hidden, note: rig.q('[data-note]').textContent,
    caveat: rig.q('[data-caveat]').textContent, active: document.activeElement?.dataset?.status || document.activeElement?.dataset?.fk
      || (document.activeElement?.matches('[data-note]') ? 'note' : document.activeElement?.id || document.activeElement?.tagName)});
  rig.push(rig.base());
})`);

await group("counts", async () => {
  const a = await ev(`rig.shown()`);
  check("tabs run To build, Built, Deferred, Skipped with this project's counts", a.counts.join() === "3,3,1,1" && a.total === "8 items", a);
  check("meter segments take the counts' shares", a.meter.join() === "3,3,1,1" && !a.meterOff, a.meter);
  check("only the To build list is on screen, in source order", a.titles.join() === "First five,Second five,Seat owner", a.titles);
  const rows = await ev(`rig.all('[data-item]').map((li) => ({owner: li.querySelector('[data-owner]').textContent, hold: li.querySelector('.bp-hold')?.textContent || '',
    inline: li.querySelector('.bp-desc')?.textContent || '', details: li.querySelector('details .bp-body')?.textContent || ''}))`);
  check("owner reads the item's, then the board's instance, then its seat", rows.map((r) => r.owner).join() === "Owner · engi51,Owner · lead2,Owner · desk", rows.map((r) => r.owner));
  check("a short summary is inline with no disclosure, a long one is inside it",
    rows[0].inline === "Short line." && rows[0].details === "" && rows[2].inline === "" && rows[2].details.startsWith("Walk a fresh"), rows);
  check("a held temp path says so and gives path and reason", rows[1].hold === "OC held" && rows[1].details.includes("_scratch/x") && rows[1].details.includes("Keep until walked."), rows[1]);
  const later = await ev(`(() => { rig.tab('deferred').click(); const li = rig.q('[data-item]');
    return {hold: li.querySelector('.bp-hold')?.textContent, pairs: [...li.querySelectorAll('dt')].map((d) => d.textContent + '=' + d.nextElementSibling.textContent)}; })()`);
  check("Deferred gives Home and Trigger, a missing one Unknown", later.hold === "Temporary path open" && later.pairs.join("|") === "Home=P53|Trigger=Unknown|Temporary Path=_scratch/y", later);
  const skip = await ev(`(() => { rig.tab('skipped').click(); return rig.q('[data-item] dl').textContent; })()`);
  check("Skipped gives its reason", skip === "Skip ReasonAlready covered.", skip);
  const none = await ev(`(() => { rig.tab('built').click(); return rig.all('[data-item] [data-owner]').at(-1).textContent; })()`);
  check("an item with no owner anywhere reads a dash", none === "Owner · —", none);
  await ev(`rig.tab('tobuild').click()`);
});

await group("states", async () => {
  const partial = await ev(`(() => { rig.push({...rig.base(), error: 'a.json: ValueError; 2 item(s) deferred or skipped without a home and a trigger'}); return rig.shown(); })()`);
  check("a caveat shows whole, above the rows it covers", partial.caveat.includes("a.json: ValueError; 2 item(s) deferred or skipped without a home and a trigger")
    && partial.caveat.includes("Counts cover the items the room returned.") && partial.titles.length === 3, partial.caveat);
  const zero = await ev(`(() => { rig.push({boards: [{arc: 'HARNESS_tsar', instance: 'oc', items: []}]}); return rig.shown(); })()`);
  check("a valid empty board shows four zeros and no meter", zero.counts.join() === "0,0,0,0" && zero.total === "0 items" && zero.meterOff && !zero.head
    && zero.caveat === "" && await ev(`rig.q('[data-list]').textContent`) === "No items in To Build for this project.", zero);
  const absent = await ev(`(() => { rig.push({boards: []}); return rig.shown(); })()`);
  check("no board has its own state", absent.head && absent.note === "No build boards are available yet.", absent);
  const other = await ev(`(() => { rig.push({boards: rig.base().boards.slice(-1)}); return rig.shown(); })()`);
  check("boards only on another project has its own state", other.head && other.note === "No board for HARNESS_tsar. Other projects have boards.", other);
  const bad = await ev(`(() => { rig.push(null); rig.room.emit('error', Object.assign(new Error('board: unreadable'), {source: 'board'})); return rig.shown(); })()`);
  check("an unreadable board has its own state", bad.head && bad.note === "Build Board unavailable. The room's board data could not be read.", bad);
  const stale = await ev(`(() => { rig.push(rig.base()); rig.room.emit('error', Object.assign(new Error('board: desk fold failed'), {source: 'board'})); return rig.shown(); })()`);
  check("a board error after a good board keeps its counts and rows, names the error and marks both as the last returned", !stale.head && stale.note === ""
    && stale.titles.length === 3 && stale.total === "8 items"
    && stale.caveat === "△ board: desk fold failed\nThe counts and rows shown are the last the room returned.", stale);
  const cleared = await ev(`(() => { rig.push(rig.base()); return rig.shown().caveat; })()`);
  check("the next board clears the mark", cleared === "", cleared);
  const bare = await ev(`(() => { rig.push({boards: [], error: 'boards dir not found'}); return rig.shown(); })()`);
  check("beside a message the caveat gives the error alone, with no word about counts", bare.head && bare.caveat === "△ boards dir not found", bare);
  const reset = await ev(`(() => { rig.push(rig.base()); rig.room.emit('reset'); rig.room.setArc('HARNESS_tsar'); return rig.shown(); })()`);
  check("a daemon reset waits for fresh data, and a project change does not bring the old board back", reset.head && reset.note === "Daemon restarted: waiting for the board.", reset);
  await ev(`rig.push(rig.base())`);
});

await group("tabs", async () => {
  const keys = await ev(`(() => { const hit = (k) => { document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {key: k, bubbles: true}));
      return document.activeElement.dataset.status + ':' + rig.all('[role=tab][aria-selected="true"]').map((x) => x.dataset.status); };
    rig.tab('tobuild').focus(); return [hit('End'), hit('Home'), hit('ArrowLeft'), hit('ArrowRight'), hit('ArrowRight')]; })()`);
  check("End, Home, Left and Right select and focus, wrapping", keys.join() === "skipped:skipped,tobuild:tobuild,skipped:skipped,tobuild:tobuild,built:built", keys);
  const held = await ev(`(() => { rig.tab('tobuild').click(); rig.tab('tobuild').focus();
    const taken = ['altKey', 'ctrlKey', 'metaKey'].map((m) => { const e = new KeyboardEvent('keydown', {key: 'ArrowRight', bubbles: true, cancelable: true, [m]: true});
      document.activeElement.dispatchEvent(e); return e.defaultPrevented; });
    const on = rig.q('[role=tab][aria-selected="true"]').dataset.status; rig.tab('built').click(); return {taken, on}; })()`);
  check("an arrow with Alt, Ctrl or Meta is left to the browser", held.taken.join() === "false,false,false" && held.on === "tobuild", held);
  const kept = await ev(`(() => { rig.room.setArc('Catchall_Board'); rig.room.setArc('HARNESS_tsar'); rig.push(rig.base());
    return rig.q('[role=tab][aria-selected="true"]').dataset.status; })()`);
  check("the selected tab stays across updates and project changes", kept === "built", kept);
  await ev(`rig.tab('tobuild').click()`);
});

await group("disclosures", async () => {
  const same = await ev(`(async () => { rig.sum('engi2#5').click(); await new Promise((r) => setTimeout(r, 30));
    const b = rig.base(); b.boards[0].items.push({key: 'oc#10', id: '10', section: 'tobuild', lede: 'New one'}); rig.push(b);
    return {open: rig.all('details[open]').map((d) => d.dataset.open), n: rig.all('[data-item]').length}; })()`);
  check("an open disclosure stays open across a refresh, and only that item's", same.open.join() === "engi2#5" && same.n === 4, same);
  const claimed = await ev(`(() => { const b = rig.base(), [moved] = b.boards[0].items.splice(1, 1); b.boards[1].items.push(moved); rig.push(b);
    return rig.all('details[open]').map((d) => d.dataset.open); })()`);
  check("it stays open when a claim moves the item to another board", claimed.join() === "engi2#5", claimed);
});

await group("focus", async () => {
  const stays = await ev(`(() => { rig.push(rig.base()); const was = rig.sum('engi2#5'); was.focus();
    const b = rig.base(); b.boards[0].items.unshift({key: 'oc#11', id: '11', section: 'tobuild', lede: 'Above'}); rig.push(b);
    return {...rig.shown(), replaced: rig.sum('engi2#5') !== was}; })()`);
  check("focus stays on the same item across a repaint", stays.replaced && stays.active === "engi2#5", stays);
  const moved = await ev(`(() => { const b = rig.base(); b.boards[0].items[1].section = 'built'; rig.push(b); return rig.shown(); })()`);
  check("an item that changed status sends focus to the selected tab, which stays selected", moved.active === "tobuild" && moved.titles.length === 2, moved);
  const reset = await ev(`(() => { rig.push(rig.base()); rig.sum('engi2#5').focus(); rig.room.emit('reset'); return rig.shown(); })()`);
  check("a reset sends an item's focus to the status message", reset.active === "note" && reset.head, reset);
  const back = await ev(`(() => { rig.push(rig.base()); return rig.shown(); })()`);
  check("focus on the message goes to the selected tab when the board returns", back.active === "tobuild", back);
  const tabbed = await ev(`(() => { rig.tab('tobuild').focus(); rig.push({boards: []}); return rig.shown(); })()`);
  check("a hidden status tab hands focus to the status message", tabbed.active === "note", tabbed);
  const away = await ev(`(() => { rig.push(rig.base()); const other = document.body.appendChild(document.createElement('input')); other.id = 'elsewhere'; other.focus();
    const b = rig.base(); b.boards[0].items.splice(0, 2); rig.push(b); rig.room.emit('reset'); const seen = rig.shown().active; other.remove(); return seen; })()`);
  check("focus outside the page is never moved", away === "elsewhere", away);
});

await group("compact", async () => {
  await ev(`rig.push(rig.base())`);
  await send("Emulation.setDeviceMetricsOverride", {width: 430, height: 900, deviceScaleFactor: 1, mobile: false});
  await sleep(300);
  const narrow = await ev(`getComputedStyle(rig.q('[role=tablist]')).gridTemplateColumns.split(' ').length`);
  check("at compact width the statuses form two columns", narrow === 2, narrow);
});

if (logs.length) { console.log("PAGE CONSOLE:\n" + logs.join("\n")); fails++; } else console.log("page console: clean");
console.log(fails ? `\n${fails} FAILED` : "\nALL PASS");
record("board_page", checks - fails, checks);
await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`); ws.close();
setTimeout(() => process.exit(fails ? 1 : 0), 300);
