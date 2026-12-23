// The Steward window's console layout (P38-1 / P38-2, owner room:802321), on fixture bytes and a real browser. In the Steward window (fixtures
// &as=steward) the three panes are the left, the centre and the masthead in thirds, the left holding Active Rooms and the Push Broker column side by
// side in equal halves (one above the other when narrow; the column never collapses, and each of the log's four states draws a line; no terminal
// is built); the masthead is a tab bar (Control, Signals, Lists, Commands) over a body whose Control tab is the Decision Desk, Standing Orders
// and Current Goals (P38-14), a third of the height each. Any other window keeps its Control grid and shows no masthead. The pure markup of
// panels/stew-masthead.js is checked first, with no browser.
// Run through the runner against a STATIC server of the tree, never the live daemon. The URL is the plain fixtures page, so the command has no `&`;
// the window profile is the test's own (the runner's third argument is the CDP port, which reads as "no profile given": steward):
//   python <worktree>/web/tests/serve.py 8798 --bind 127.0.0.1 --directory <worktree>
//   node <worktree>/web/tests/run_page.mjs test_steward_layout.mjs http://127.0.0.1:8798/web/index.html?fixtures=1
import {CDP_PORT} from "./cdp_port.mjs";
import {isFixturesUrl} from "./fixtures_url.mjs";
import * as mast from "../panels/stew-masthead.js";

const plain = process.argv[2] || "http://127.0.0.1:8798/web/index.html?fixtures=1", given = process.argv[3], port = CDP_PORT;
const profile = given === undefined || /^[0-9]+$/.test(given) ? "steward" : given;
if (!isFixturesUrl(plain)) { console.error("ABORT: fixtures URL required"); process.exit(2); }
if (!/^[a-z]+$/.test(profile)) { console.error("ABORT: the window profile is a lower-case word"); process.exit(2); }
const base = `${plain}&as=${profile}`;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let checks = 0, fails = 0;
const check = (name, ok, got) => { checks++; if (!ok) fails++; console.log(`${ok ? "PASS" : "FAIL"} ${name}${ok ? "" : ` (got ${JSON.stringify(got)})`}`); };

// ---- the pure markup ----------------------------------------------------------------------------------------------------
check("the tabs are Control, Signals, Lists, Commands, in that order", mast.TABS.map(([, label]) => label).join() === "Control,Signals,Lists,Commands", mast.TABS);
check("a stored tab that is not one of the four reads as Control", mast.tabOf("progress") === "control" && mast.tabOf(undefined) === "control" && mast.tabOf("lists") === "lists");
const shell = mast.shellHtml("lists");
check("the shell has four tab buttons and only the chosen one selected", (shell.match(/data-mast-tab=/g) || []).length === 4 && (shell.match(/aria-selected="true"/g) || []).length === 1
  && /data-mast-tab="lists" aria-selected="true"/.test(shell), shell);
const desk = mast.deskHtml({label: "3", title: "2 open asks · 1 permission calls", count: 3, text: "<b>x</b> & y"});
check("the Decision Desk card opens the Desk, shows its own count and escapes the item text", /data-go="desk"/.test(desk) && />3</.test(desk) && /&lt;b&gt;x&lt;\/b&gt; &amp; y/.test(desk) && !/<b>x/.test(desk), desk);
check("the Desk card's empty state says nothing is waiting, and one item is singular", /Nothing is waiting on you\./.test(mast.deskHtml({label: "1", title: "", count: 1, text: ""})) && /open item</.test(mast.deskHtml({label: "1", title: "", count: 1, text: ""})));
check("Control holds the Desk first (P38-14), then Orders, then Goals", mast.controlHtml("<i>o</i>", "<i>g</i>", "<i>d</i>") === '<div class="mast-control"><i>d</i><i>o</i><i>g</i></div>');

// ---- the page --------------------------------------------------------------------------------------------------------------
const t = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(t.webSocketDebuggerUrl), pending = new Map(), errors = [];
let id = 0;
ws.addEventListener("message", (m) => { const msg = JSON.parse(m.data);
  if (msg.id && pending.has(msg.id)) { const {res, rej} = pending.get(msg.id); pending.delete(msg.id);
    msg.error ? rej(new Error(msg.error.message)) : res(msg.result); }
  if (msg.method === "Runtime.exceptionThrown") errors.push(msg.params.exceptionDetails.text); });
await new Promise((r) => ws.addEventListener("open", r));
const send = (method, params = {}) => new Promise((res, rej) => { const i = ++id; pending.set(i, {res, rej}); ws.send(JSON.stringify({id: i, method, params})); });
const ev = async (expression) => { const r = await send("Runtime.evaluate", {expression, returnByValue: true, awaitPromise: true});
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text); return r.result.value; };
await send("Runtime.enable");
await send("Emulation.setFocusEmulationEnabled", {enabled: true});     // a headless page has no system focus, so without this focus and blur events don't fire
await send("Network.enable");
await send("Network.setCacheDisabled", {cacheDisabled: true});
const size = (w, h) => send("Emulation.setDeviceMetricsOverride", {width: w, height: h, deviceScaleFactor: 1, mobile: false, screenWidth: w, screenHeight: h});
// `pane` is the element the window under test must have in its right pane before anything is probed: the dashboard is built after room.js has
// its state, and the Steward profile is painted a fetch later, so a fixed sleep probes a page that is not built yet on a slow box.
const open = async (url, w, h, pane) => {
  await size(w, h);
  await send("Page.navigate", {url});
  for (let i = 0; i < 40; i++) { if (await ev(`import('/web/room.js').then(({room}) => Boolean(room.state && room.arc))`).catch(() => false)) break; await sleep(250); }
  for (let i = 0; i < 60; i++) { if (await ev(`Boolean(document.querySelector('.region[data-region="right"] > ${pane}'))`).catch(() => false)) break; await sleep(250); }
  await sleep(400);
};
// What the console shows: each pane's width, the masthead's tabs and the Control cards' boxes.
const look = () => ev(`(() => { const q = (s) => document.querySelector(s), qa = (s) => [...document.querySelectorAll(s)];
  const w = (e) => e ? Math.round(e.getBoundingClientRect().width) : 0, h = (e) => e ? e.getBoundingClientRect().height : 0;
  const shown = (e) => !!e && getComputedStyle(e).display !== 'none' && e.getClientRects().length > 0;
  const body = q('[data-mast-body]'), cards = qa('.mast-control > .summary-card');
  const box = (e) => { const r = e?.getBoundingClientRect(); return r ? {x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height)} : null; };
  return {left: w(q('.region[data-region="left"]')), center: w(q('.region[data-region="center"]')), right: w(q('.region[data-region="right"]')),
    rooms: box(q('.stew-left > .active-rooms')), column: box(q('.stew-left > .push-column')), columnText: (q('.push-column')?.innerText || '').replace(/\\s+/g, ' ').trim(),
    mast: shown(q('.stew-masthead')), control: shown(q('.control-overview:not(.stew-masthead)')),
    tabs: qa('.mast-tab').map((e) => e.textContent.trim()), selected: qa('.mast-tab[aria-selected="true"]').map((e) => e.textContent.trim()),
    bodyH: h(body), cards: cards.map((e) => ({kicker: e.querySelector('.summary-kicker')?.textContent.replace(/\\s+/g, ' ').trim(), h: h(e), desk: e.dataset.go || ''})),
    terminal: qa('iframe[title="Terminal"], iframe.terminal-frame').length, frames: qa('iframe').map((e) => e.title || e.src.slice(0, 60))}; })()`);
try {
  for (const [w, h] of [[3840, 1080], [1920, 1080]]) {
    await open(base, w, h, ".stew-masthead");
    const s = await look();
    check(`${w}: the masthead is shown in place of the Control grid`, s.mast && !s.control, s);
    check(`${w}: the panes are thirds, left, centre and masthead equal (3% slack)`,
      s.center > 0 && Math.abs(s.center - s.right) <= s.center * 0.03 && Math.abs(s.left - s.center) <= s.center * 0.03, s);
    check(`${w}: Active Rooms and the Push Broker column are equal halves of the left pane, side by side`,
      !!s.rooms && !!s.column && s.rooms.w > 0 && Math.abs(s.rooms.w - s.column.w) <= s.left * 0.03 && Math.abs(s.rooms.y - s.column.y) <= 2 && s.column.x > s.rooms.x, s);
    check(`${w}: the tabs are Control, Signals, Lists, Commands and Control is selected`, s.tabs.join() === "Control,Signals,Lists,Commands" && s.selected.join() === "Control", s);
    check(`${w}: Control shows the Decision Desk, Standing Orders and Current Goals, in that order (P38-14)`,
      s.cards.length === 3 && s.cards[0].desk === "desk" && /^Standing Orders/.test(s.cards[1].kicker) && /^Current Goals/.test(s.cards[2].kicker), s.cards);
    check(`${w}: the three cards are equal thirds of the body (2px slack)`, s.cards.length === 3 && s.cards.every((c) => Math.abs(c.h - s.cards[0].h) <= 2)
      && Math.abs(s.cards.reduce((n, c) => n + c.h, 0) - s.bodyH) <= 20, s);
    check(`${w}: no terminal frame is built`, s.terminal === 0, s.frames);
    check(`${w}: the column's top line says control is not sampled yet, and the log lists each sampled room and its rows`,
      /Control not sampled yet/.test(s.columnText) && /tsar/.test(s.columnText) && /website/.test(s.columnText) && /no pushes in this sample/.test(s.columnText) && /origin\/main/.test(s.columnText), s.columnText);
  }
  // P53-7: at a laptop width and a narrow one the ribbon wraps, every command label stays in its button and Open OC stays reachable.
  for (const [w, h] of [[1366, 768], [1000, 700]]) {
    await open(base, w, h, ".stew-masthead");
    await ev("document.querySelector('[data-region=left]').click(); true"); await sleep(400);      // narrow shows one region at a time
    const fit = await ev(`(() => { const qa = (s) => [...document.querySelectorAll(s)].filter((e) => e.getClientRects().length), r = document.querySelector('.status-ribbon');
      return {ribbon: r.scrollWidth - r.clientWidth, spilled: qa('.steward-card-buttons button').filter((b) => b.scrollWidth > b.clientWidth).map((b) => b.textContent),
        buttons: qa('.steward-card-buttons button').length,
        openOc: qa('.stew-left .room-card-oc').map((b) => Math.round(b.getBoundingClientRect().right - b.closest('.active-rooms').getBoundingClientRect().right))}; })()`);
    check(`${w}: the ribbon never scrolls sideways`, fit.ribbon <= 0, fit);
    check(`${w}: no Stew Commands label spills out of its button`, fit.buttons > 0 && fit.spilled.length === 0, fit);
    check(`${w}: every Open OC sits inside its column`, fit.openOc.length > 0 && fit.openOc.every((n) => n <= 0), fit);
  }
  // The column never collapses: each of the log's four states draws a line, as mounted (the page's own seeded answer, one load each).
  let seed = null;
  const withLog = async (source) => {
    if (seed) await send("Page.removeScriptToEvaluateOnNewDocument", {identifier: seed});
    seed = (await send("Page.addScriptToEvaluateOnNewDocument", {source})).identifier;
    await open(base, 1920, 1080, ".stew-masthead");
    return (await look()).columnText;
  };
  await send("Page.enable");
  const failed = await withLog(`globalThis.__fixturePushLog = () => { throw new Error("the cache is down"); };`);
  check("state 1, the read failed: the column says unavailable and why", /Unavailable: the cache is down/.test(failed) && /Control not sampled yet/.test(failed), failed);
  const none = await withLog(`globalThis.__fixturePushLog = () => ({rows: [], cut: 0, limit: 200, rooms: []});`);
  check("state 2, no room sampled: the column says nothing is known, not that there were no pushes", /No room has been sampled yet/.test(none) && !/No pushes/.test(none), none);
  const zero = await withLog(`globalThis.__fixturePushLog = () => ({rows: [], cut: 0, limit: 200, rooms: [{room: "tsar", sampled_at: Date.now() / 1000 - 300, rows: 0, more: 0}]});`);
  check("state 3, sampled with zero rows: the column names the room and its read time and says there were no pushes", /tsar/.test(zero) && /as of 5m ago/.test(zero) && /No pushes in the rooms' samples/.test(zero), zero);
  await send("Page.removeScriptToEvaluateOnNewDocument", {identifier: seed}); seed = null;
  // Narrow: the pair stacks inside the Active Rooms tab, one above the other at the same width.
  await open(base, 1000, 700, ".stew-masthead");
  await ev("document.querySelector('[data-region=left]').click(); true"); await sleep(400);
  const narrow = await look();
  check("narrow: Active Rooms and the Push Broker column stack, equal width, the column below", !!narrow.rooms && !!narrow.column && narrow.column.y > narrow.rooms.y && Math.abs(narrow.rooms.x - narrow.column.x) <= 2
    && Math.abs(narrow.rooms.w - narrow.column.w) <= 2 && narrow.column.h > 0, narrow);
  // The saved split: a Steward split still at the old default moves to thirds, any other saved split wins, and the panes stay three.
  const saved = await ev(`(async () => { const L = await import('/web/layout.js'), {store} = await import('/web/room.js'), key = 'ws.probe.p38'; const out = {};
    store.set(L.stewKey(key), {cols: [0.2, 0.4, 0.4]}); out.old = L.loadStewWorkspace(key).cols;
    store.set(L.stewKey(key), {cols: [0.205, 0.395, 0.4]}); out.near = L.loadStewWorkspace(key).cols;
    store.set(L.stewKey(key), {cols: [0.3, 0.3, 0.4]}); out.own = L.loadStewWorkspace(key).cols;
    store.set(L.stewKey(key), null); out.first = L.loadStewWorkspace(key).cols; return out; })()`);
  const third = (c) => Array.isArray(c) && c.length === 3 && c.every((f) => Math.abs(f - 1 / 3) < 1e-9);
  check("a saved Steward split at the old default (also within 0.01 of it) loads as thirds", third(saved.old) && third(saved.near), saved);
  check("any other saved Steward split wins, and a first load takes thirds; the panes stay three", saved.own.join() === "0.3,0.3,0.4" && third(saved.first), saved);
  // The hold and its release: a repaint waits while the owner is in an Orders box (their focus survives it), and focus leaving by keyboard with no pointer event
  // paints the held change. The typed draft changes the card's markup, so a painted body replaces the sentinel set on the Desk card first.
  await open(base, 1920, 1080, ".stew-masthead");
  const hold = await ev(`(async () => { const q = (s) => document.querySelector(s), wait = (ms) => new Promise((r) => setTimeout(r, ms));
    const box = q('.mast-control [data-dir-new="orders"]'); if (!box) return {box: false};
    let outs = 0; q('.stew-masthead').addEventListener('focusout', () => { outs++; });
    box.focus(); box.value = 'probe'; box.dispatchEvent(new Event('input', {bubbles: true}));
    q('.mast-control .decision-summary').dataset.probe = '1';
    await (await import('/web/panels/directives.js')).refresh(); await wait(700);
    const held = {sentinel: !!q('.mast-control .decision-summary[data-probe]'), focus: document.activeElement === box};
    q('.nav-rail .nav-item').focus(); await wait(900);      // focus moves to a control outside the masthead, as Tab out would, with no pointer event
    const after = q('.mast-control [data-dir-new="orders"]');
    return {box: true, ...held, outs, selecting: !!getSelection()?.rangeCount && !getSelection().isCollapsed, released: !q('.mast-control .decision-summary[data-probe]'), draft: after?.value}; })()`);
  check("while the owner is in an Orders box a repaint waits and their focus survives it", hold.box && hold.sentinel && hold.focus, hold);
  check("focus leaving the box with no pointer event paints the held change, draft kept", hold.released === true && hold.draft === "probe", hold);
  // P38-9: the Build Board showed in the Steward's Stew Commands slot after a load, because the room identity arrived (the "rooms" answer) after the slot was
  // painted and nothing repainted it. The order that broke: the slot painted under another identity, THEN the Steward's "rooms" event; the slot must be the
  // Stew Commands card at once, with no further state paint in between.
  await open(base, 1920, 1080, ".stew-masthead");
  const slot = await ev(`(async () => { const {api, room} = await import('/web/room.js'), q = (s) => document.querySelector(s);
    const answer = await api.get('/api/rooms'), view = () => ({steward: q('#buildTelemetry').classList.contains('steward-card'), text: q('#buildTelemetry').textContent});
    room.emit('rooms', {...answer, current: 'tsar'}); room.emit('state', room.state);      // a state paint under the other identity, as a load's first paint is
    await new Promise((r) => setTimeout(r, 400)); const before = view();
    room.emit('rooms', {...answer, current: 'steward'}); const after = view();      // read in the same tick: no state paint can come between
    return {before, after}; })()`);
  check("P38-9: under another identity the slot is the Build Board", !slot.before.steward && /Build Board/.test(slot.before.text), slot.before);
  check("P38-9: the Steward's rooms event repaints the slot to Stew Commands at once, with no state paint between", slot.after.steward && /Stew Commands/.test(slot.after.text) && !/Build Board/.test(slot.after.text), slot.after);
  await open(plain, 1920, 1080, ".control-overview");
  const p = await look();
  check("another window keeps its Control grid and has no masthead", p.control && !p.mast, p);
  check("no page exceptions", errors.length === 0, errors);
} catch (e) { check("the run finished", false, String(e.message || e)); }
console.log(`${checks - fails}/${checks} passed`);
ws.close();
process.exit(fails ? 1 : 0);
