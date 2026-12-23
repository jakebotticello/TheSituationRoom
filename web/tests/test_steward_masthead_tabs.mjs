// P38-3: the Steward masthead's Signals, Lists and Commands tabs, driven through the masthead's OWN tab buttons (revw2 1112116 cond 3,
// 1137779, 1137949). test_steward_tabs.mjs proves lists.mountHost on a plain host element; this file proves the wiring: in the Steward window
// (fixtures &as=steward) a click on each real [data-mast-tab] button mounts that tab into the masthead's [data-mast-body], and
// the normal console's Control card still works in the window that has no masthead. Covered: the three tabs by click; a fresh event in Signals;
// a press held across an update; a Lists mark with a comment and its echo; the owner's typed draft and focus held across an event and across a tab switch
// away and back; a Commands press posting exactly {arc, id}; the chosen tab stored; and the non-Steward window's own Control card after.
// Run through the runner against a STATIC server of the tree, never the live daemon (the plain fixtures URL carries no `&`; the profile is the test's):
//   python <worktree>/web/tests/serve.py 8798 --bind 127.0.0.1 --directory <worktree>
//   node <worktree>/web/tests/run_page.mjs test_steward_masthead_tabs.mjs http://127.0.0.1:8798/web/index.html?fixtures=1
import {record} from "../tools/testboard.mjs";
import {CDP_PORT} from "./cdp_port.mjs";
import {isFixturesUrl} from "./fixtures_url.mjs";

const plain = process.argv[2] || "http://127.0.0.1:8798/web/index.html?fixtures=1", given = process.argv[3], port = CDP_PORT;
const profile = given === undefined || /^[0-9]+$/.test(given) ? "steward" : given;
if (!isFixturesUrl(plain)) { console.error("ABORT: fixtures URL required"); process.exit(2); }
if (!/^[a-z]+$/.test(profile)) { console.error("ABORT: the window profile is a lower-case word"); process.exit(2); }
const base = `${plain}&as=${profile}`;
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
const body = (sel) => `document.querySelector('.stew-masthead [data-mast-body] ${sel}')`;
const rowsOf = () => ev(`[...document.querySelectorAll('.stew-masthead [data-mast-body] .signal-row')].map((r) => r.textContent)`);
const selected = () => ev(`[...document.querySelectorAll('.stew-masthead .mast-tab[aria-selected="true"]')].map((e) => e.dataset.mastTab).join()`);
const tab = async (name) => { await ev(`document.querySelector('.stew-masthead .mast-tab[data-mast-tab="${name}"]').click(); 1`); await sleep(700); };
const press = async (sel) => { await ev(`${body(sel)}.click(); 1`); await sleep(700); };
const append = (key, text) => ev(`import('/web/room.js').then(({room}) => room.append({id: 'fx-mt-${key}', seq: ${999900 + key.length * 7 + key.charCodeAt(0)}, arc: room.arc, from: 'eng_cc1', to: ['room'], kind: 'say',
  subject: ${JSON.stringify(text)}, body: ${JSON.stringify(text)}, ts: new Date().toISOString()}))`);
const clean = () => ev(`Object.keys(localStorage).filter((k) => k.startsWith('tsar.lists.') || k === 'tsar.stew.mastTab').forEach((k) => localStorage.removeItem(k))`).catch(() => {});
await send("Runtime.enable");
await send("Emulation.setFocusEmulationEnabled", {enabled: true});     // a headless page has no window focus, so focus and blur would fire no focusout
await send("Network.enable");
await send("Network.setCacheDisabled", {cacheDisabled: true});
await send("Emulation.setDeviceMetricsOverride", {width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false, screenWidth: 1920, screenHeight: 1080});
// The dashboard is built after room.js has its state and the Steward profile is painted a fetch later: wait for the masthead itself, not a sleep.
const open = async (url, pane) => {
  await send("Page.navigate", {url});
  for (let i = 0; i < 40; i++) { if (await ev(`import('/web/room.js').then(({room}) => Boolean(room.state && room.arc))`).catch(() => false)) break; await sleep(250); }
  for (let i = 0; i < 60; i++) { if (await ev(`Boolean(document.querySelector('.region[data-region="right"] > ${pane}'))`).catch(() => false)) break; await sleep(250); }
  await sleep(400);
};
try {
  await open(base, ".stew-masthead");
  await clean();
  await ev(`import('/web/room.js').then(({room}) => room.setArc('HARNESS_tsar'))`);      // the fixture lists and commands are this arc's
  await sleep(500);
  check("the Steward window shows the masthead on Control, the default tab", await selected() === "control" && await ev(`Boolean(${body(".mast-control")})`), await selected());

  // Signals, by the real tab button.
  await tab("signals");
  const first = await rowsOf();
  check("the Signals tab is selected and its body draws rows", await selected() === "signals" && first.length > 0, [await selected(), first.length]);
  check("the Control body is gone while Signals shows", await ev(`!${body(".mast-control")}`), null);
  await append("a", "masthead fresh note");
  await sleep(700);
  check("a fresh event shows in the Signals tab", (await rowsOf()).some((r) => r.includes("masthead fresh note")), (await rowsOf()).slice(0, 2));
  await ev(`(() => { window.__row = ${body(".signal-row")}; window.__row.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true})); })()`);
  await append("bb", "while pressed");
  await sleep(700);
  check("a press held across an update keeps its row in place", await ev(`window.__row.isConnected`) && !(await rowsOf()).some((r) => r.includes("while pressed")), (await rowsOf()).slice(0, 2));
  await ev(`document.dispatchEvent(new PointerEvent('pointerup', {bubbles: true}))`);
  await sleep(700);
  check("on release the held update is drawn", (await rowsOf()).some((r) => r.includes("while pressed")), (await rowsOf()).slice(0, 2));

  // Lists, by the real tab button: a draft survives an event and a trip to another tab; a mark echoes back.
  await tab("lists");
  check("the Lists tab is selected and opens on the first item", await selected() === "lists" && await ev(`${body(".lists-pos")}?.textContent`) === "1 of 3", await ev(`${body("")}?.innerHTML.slice(0, 200)`));
  await ev(`(() => { const ta = ${body("[data-list-comment]")}; ta.focus(); ta.value = 'from the masthead'; ta.dispatchEvent(new Event('input', {bubbles: true})); })()`);
  await append("c", "while typing");
  await sleep(700);
  check("an event while the owner types leaves the box, its text and its focus alone", await ev(`(() => { const ta = ${body("[data-list-comment]")};
    return ta === document.activeElement && ta.value === 'from the masthead'; })()`), null);
  await ev(`document.activeElement.blur()`);
  await tab("signals");
  check("Signals replaces the Lists body on a tab switch", await ev(`!${body("[data-list-comment]")}`) && (await rowsOf()).length > 0, await selected());
  await tab("lists");
  check("back on Lists the unsent draft is still in the box", await ev(`${body("[data-list-comment]")}?.value`) === "from the masthead", await ev(`${body("[data-list-comment]")}?.value`));
  await press('[data-list-mark="complete"]');
  check("Complete advances only after the echo", await ev(`${body(".lists-pos")}?.textContent`) === "2 of 3", await ev(`${body(".lists-pos")}?.textContent`));
  await press('[data-list-nav="-1"]');
  check("the marked item shows Complete and the comment back from the echo", await ev(`(() => ({state: ${body(".list-state")}.textContent, comment: ${body("[data-list-comment]")}.value}))()`)
    .then((c) => /^Complete/.test(c.state) && c.comment === "from the masthead"), await ev(`${body(".list-state")}.textContent`));

  // Commands, by the real tab button: the Completed press posts exactly {arc, id}.
  await ev(`(async () => { const {api, room} = await import('/web/room.js'); window.__posts = [];
    const get = api.get.bind(api); api.get = async (p, ...r) => /^\\/api\\/cmds/.test(p) ? {arc: room.arc, batches: [{id: 'Cm1', arc: room.arc, title: 'Check the build', by: 'oc', items: [{text: 'git status', label: ''}]}]} : get(p, ...r);
    api.post = async (p, body) => { window.__posts.push([p, body]); return {action: 'clear'}; }; return 1; })()`);
  await tab("commands");
  check("the Commands tab is selected and shows the batch's command exactly", await selected() === "commands" && await ev(`${body(".cmd-text")}?.textContent`) === "git status", await ev(`${body("")}?.innerHTML.slice(0, 200)`));
  await press('[data-cmd-done="Cm1"]');
  check("Completed posts exactly {arc, id} to /api/cmds/clear", await ev(`import('/web/room.js').then(({room}) => JSON.stringify(window.__posts) === JSON.stringify([['/api/cmds/clear', {arc: room.arc, id: 'Cm1'}]]))`), await ev(`window.__posts`));
  check("the chosen tab is stored", await ev(`String(localStorage.getItem('tsar.stew.mastTab')).includes('commands')`), await ev(`localStorage.getItem('tsar.stew.mastTab')`));
  await tab("control");
  check("Control comes back with its three cards and nothing left of Commands", await ev(`${"document.querySelectorAll('.stew-masthead .mast-control > .summary-card').length"} === 3 && !${body(".cmd-text")}`), null);

  // The window that has no masthead keeps the normal console's own Control card, and its tabs work.
  await clean();
  await open(plain, ".control-overview");
  check("another window has no masthead and keeps its Control grid", await ev(`!document.querySelector('.stew-masthead') || getComputedStyle(document.querySelector('.stew-masthead')).display === 'none' || document.querySelector('.stew-masthead').getClientRects().length === 0`)
    && await ev(`Boolean(document.querySelector('.signal-summary'))`), null);
  await ev(`import('/web/room.js').then(({room}) => room.setArc('HARNESS_tsar'))`);
  await sleep(500);
  await ev(`document.querySelector('.signal-summary [data-list-tab="signals"]').click()`);
  await sleep(500);
  check("the Control card's own Signals tab shows rows", await ev(`Boolean(document.querySelector('.signal-summary .signal-list .signal-row'))`), null);
  await ev(`document.querySelector('.signal-summary [data-list-tab="lists"]').click()`);
  await sleep(700);
  check("and its Lists tab opens on the first item", await ev(`document.querySelector('.signal-summary .lists-pos')?.textContent`) === "1 of 3", await ev(`document.querySelector('.signal-summary')?.innerHTML.slice(0, 160)`));
  check("no page exceptions", !errors.length, errors);
} catch (e) { check("the run finished", false, String(e.message || e)); }
finally {
  await clean();
  await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`); ws.close();
}
console.log(`${checks - fails}/${checks} passed`);
record("steward_masthead_tabs", checks - fails, checks);
process.exitCode = fails ? 1 : 0;
