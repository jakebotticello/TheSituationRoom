// P38-3: the Steward masthead's Signals, Lists and Commands tabs, on fixture bytes. lists.mountHost(el, name) makes any element
// the shown body of a tab: Signals draws the same rows as the Control card and follows a fresh event; Lists marks with a comment and
// shows the echo back; Commands posts Completed as exactly {arc, id}; a box the owner is typing in is never repainted away; and the
// normal card still works after the host lets go. The host here is a plain element outside the Control grid, which is where the
// masthead's body sits. Run: node web/tests/test_steward_tabs.mjs [fixtures-url] [profile, default tsar]  (or through run_page.mjs).
import {record} from "../tools/testboard.mjs";
import {CDP_PORT} from "./cdp_port.mjs";
import {isFixturesUrl} from "./fixtures_url.mjs";

const given = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", third = process.argv[3] ?? "";
if (!isFixturesUrl(given)) { console.error("ABORT: fixtures URL required"); process.exit(2); }
// The third argument is the window profile as a plain word (default tsar, a plain room window) or, from run_page.mjs, the CDP port. A runner
// argument can't carry an &, so the fixture's &as=<profile> is added here. The default is not the Steward's: that window shows the masthead in
// place of the Control grid (index.html:549), so the card comparison and the card click below need a window that has the grid.
const profile = /^[a-z]+$/.test(third) ? third : "tsar", port = /^\d+$/.test(third) ? third : CDP_PORT;
const base = (() => { const u = new URL(given); u.searchParams.set("as", profile); return u.href; })();
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let checks = 0, fails = 0;
const check = (name, ok, got) => { checks++; if (!ok) fails++; console.log(`${ok ? "PASS" : "FAIL"} ${name}${ok ? "" : ` (got ${JSON.stringify(got)})`}`); };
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
const mast = (sel) => `document.querySelector('#mast ${sel}')`;
const mount = (name) => ev(`import('/web/panels/lists.js').then((m) => { m.mountHost(document.getElementById('mast'), ${JSON.stringify(name)}); return 1; })`);
const press = async (sel) => { await ev(`${mast(sel)}.click(); 1`); await sleep(700); };
await send("Runtime.enable");
await send("Emulation.setFocusEmulationEnabled", {enabled: true});     // a headless page has no window focus, so focus and blur would fire no focusout
await send("Emulation.setDeviceMetricsOverride", {width: 1920, height: 900, deviceScaleFactor: 1, mobile: false});
await send("Page.navigate", {url: base});
for (let i = 0; i < 40; i++) { if (await ev(`import('/web/room.js').then(({room}) => Boolean(room.state && room.arc))`)) break; await sleep(250); }
try {
  await ev(`Object.keys(localStorage).filter((k) => k.startsWith('tsar.lists.')).forEach((k) => localStorage.removeItem(k))`);
  await ev(`import('/web/room.js').then(({room}) => room.setArc('HARNESS_tsar'))`);
  await sleep(500);
  await ev(`(() => { const d = document.createElement('div'); d.id = 'mast'; d.style.cssText = 'position:fixed;right:0;top:0;width:560px;height:520px;overflow:auto;background:#111;z-index:9';
    document.body.appendChild(d); return 1; })()`);
  const rowsOf = (root) => ev(`[...document.querySelectorAll(${JSON.stringify(root + " .signal-row")})].map((r) => r.textContent)`);

  // Signals: the host draws the card's rows, and follows a fresh event without a reload.
  await mount("signals");
  await sleep(500);
  const hostRows = await rowsOf("#mast"), cardRows = await rowsOf(".signal-summary");
  check("the Signals host draws rows, the same ones the Control card draws", hostRows.length > 0 && JSON.stringify(hostRows) === JSON.stringify(cardRows), [hostRows.length, cardRows.length]);
  await ev(`import('/web/room.js').then(({room}) => room.append({id: 'fx-mast-1', seq: 999990, arc: room.arc, from: 'eng_cc1', to: ['room'], kind: 'say',
    subject: 'masthead fresh note', body: 'masthead fresh note', ts: new Date().toISOString()}))`);
  await sleep(700);
  check("a fresh event shows in the Signals host", (await rowsOf("#mast")).some((r) => r.includes("masthead fresh note")), (await rowsOf("#mast")).slice(0, 2));

  // A press held across an update keeps its button; the update is drawn on release.
  await ev(`(() => { window.__row = document.querySelector('#mast .signal-row'); window.__row.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true})); })()`);
  await ev(`import('/web/room.js').then(({room}) => room.append({id: 'fx-mast-p', seq: 999989, arc: room.arc, from: 'eng_cc1', to: ['room'], kind: 'say',
    subject: 'while pressed', body: 'while pressed', ts: new Date().toISOString()}))`);
  await sleep(700);
  check("a press held across an update keeps its button in place", await ev(`window.__row.isConnected`) && !(await rowsOf("#mast")).some((r) => r.includes("while pressed")), (await rowsOf("#mast")).slice(0, 2));
  await ev(`document.dispatchEvent(new PointerEvent('pointerup', {bubbles: true}))`);
  await sleep(700);
  check("on release the held update is drawn", (await rowsOf("#mast")).some((r) => r.includes("while pressed")), (await rowsOf("#mast")).slice(0, 2));

  // Lists: a mark with a comment, echoed back; the typed box is never repainted away by an event.
  await mount("lists");
  await sleep(700);
  check("the Lists host opens on the first item", await ev(`${mast(".lists-pos")}?.textContent`) === "1 of 3", await ev(`document.getElementById('mast').innerHTML.slice(0, 200)`));
  await ev(`(() => { const ta = ${mast("[data-list-comment]")}; ta.focus(); ta.value = 'from the masthead'; ta.dispatchEvent(new Event('input', {bubbles: true})); })()`);
  await ev(`import('/web/room.js').then(({room}) => room.append({id: 'fx-mast-2', seq: 999991, arc: room.arc, from: 'eng_cc1', to: ['room'], kind: 'say',
    subject: 'while typing', body: 'while typing', ts: new Date().toISOString()}))`);
  await sleep(700);
  check("an event while the owner types leaves the box, its text and its focus alone", await ev(`(() => { const ta = ${mast("[data-list-comment]")};
    return ta === document.activeElement && ta.value === 'from the masthead'; })()`), null);
  await ev(`document.activeElement.blur()`);                // a real click moves focus to the button; a scripted click does not
  await press('[data-list-mark="complete"]');
  check("Complete advances only after the echo", await ev(`${mast(".lists-pos")}?.textContent`) === "2 of 3", await ev(`${mast(".lists-pos")}?.textContent`));
  await press('[data-list-nav="-1"]');
  check("the marked item shows Complete and the comment back from the echo", await ev(`(() => ({state: ${mast(".list-state")}.textContent, comment: ${mast("[data-list-comment]")}.value}))()`)
    .then((c) => /^Complete/.test(c.state) && c.comment === "from the masthead"), await ev(`${mast(".list-state")}.textContent`));

  // A change that lands while the owner is in the box waits, and is drawn when focus leaves.
  await ev(`${mast("[data-list-comment]")}.focus()`);
  await ev(`import('/web/fixtures.js?fixtures=1').then((f) => f.publishList({id: 'Lfix0020', arc: 'HARNESS_tsar', title: 'Queued while typing',
    items: [{key: 'q1', lede: 'Queued item', description: '', links: [], state: 'open', comment: ''}], counts: {}}))`);
  await sleep(700);
  const options = () => ev(`[...${mast("[data-list-pick]")}.options].map((o) => o.textContent)`);
  check("a list that lands while the box has focus is held", !(await options()).includes("Queued while typing"), await options());
  await ev(`${mast("[data-list-comment]")}.blur()`);
  await sleep(700);
  check("and it is drawn once focus leaves", (await options()).includes("Queued while typing"), await options());

  // Commands: the Completed press posts exactly {arc, id}.
  await ev(`(async () => { const {api, room} = await import('/web/room.js'); window.__posts = [];
    const get = api.get.bind(api); api.get = async (p, ...r) => /^\\/api\\/cmds/.test(p) ? {arc: room.arc, batches: [{id: 'Cm1', arc: room.arc, title: 'Check the build', by: 'oc', items: [{text: 'git status', label: ''}]}]} : get(p, ...r);
    api.post = async (p, body) => { window.__posts.push([p, body]); return {action: 'clear'}; }; return 1; })()`);
  await mount("commands");
  await sleep(700);
  check("the Commands host shows the batch and its command exactly", await ev(`${mast(".cmd-text")}?.textContent`) === "git status", await ev(`document.getElementById('mast').innerHTML.slice(0, 200)`));
  await press('[data-cmd-done="Cm1"]');
  check("Completed posts exactly {arc, id} to /api/cmds/clear", await ev(`import('/web/room.js').then(({room}) => JSON.stringify(window.__posts) === JSON.stringify([['/api/cmds/clear', {arc: room.arc, id: 'Cm1'}]]))`), await ev(`window.__posts`));

  // Letting go: the host stops painting, and the normal card still works.
  await ev(`import('/web/panels/lists.js').then((m) => m.unmountHost(document.getElementById('mast')))`);
  const frozen = await ev(`document.getElementById('mast').innerHTML`);
  await ev(`import('/web/room.js').then(({room}) => room.append({id: 'fx-mast-3', seq: 999992, arc: room.arc, from: 'eng_cc1', to: ['room'], kind: 'say',
    subject: 'after unmount', body: 'after unmount', ts: new Date().toISOString()}))`);
  await sleep(700);
  check("an unmounted host is left as it was", await ev(`document.getElementById('mast').innerHTML`) === frozen, null);
  await ev(`document.querySelector('.signal-summary [data-list-tab="signals"]').click()`);
  await sleep(500);
  check("the Control card's own tabs still work", await ev(`Boolean(document.querySelector('.signal-summary .signal-list .signal-row'))`), null);
  check("no page exceptions", !errors.length, errors);
} finally {
  await ev(`Object.keys(localStorage).filter((k) => k.startsWith('tsar.lists.')).forEach((k) => localStorage.removeItem(k))`).catch(() => {});
  await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`); ws.close();
}
console.log(`${checks - fails}/${checks} passed`);
record("steward_tabs", checks - fails, checks);
process.exitCode = fails ? 1 : 0;
