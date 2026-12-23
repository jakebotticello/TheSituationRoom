// P36-26 C: the room's own push card (panels/pushbroker.js) mounted in the Control grid, on fixture bytes and a real browser. A room's window shows the card
// (grant and waiting request, Approve and Deny per live ask: Approve arms "Confirm approve" first, then posts the Desk's own answer; no Open on Desk); the Steward window shows none. The card's one-second clock runs
// only while the card is on screen with a live countdown: it stops on another view, a hidden document, a folded Control pane and a narrow region that is not shown, and
// it waits for a pressed pointer and for selected text; coming back repaints from the clock before any button shows. A countdown reaching zero asks for one fresh read.
// Run through the runner against a STATIC server of the tree, never the live daemon:
//   python <worktree>/web/tests/serve.py 8799 --bind 127.0.0.1 --directory <worktree>
//   node web/tests/run_page.mjs test_push_control_mount.mjs "http://127.0.0.1:8799/web/index.html?fixtures=1"
import {CDP_PORT} from "./cdp_port.mjs";
import {isFixturesUrl} from "./fixtures_url.mjs";

const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!isFixturesUrl(base)) { console.error("ABORT: fixtures URL required"); process.exit(2); }
const steward = base + "&as=steward";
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
await send("Runtime.enable");
await send("Page.enable");
await send("Network.enable");
await send("Network.setCacheDisabled", {cacheDisabled: true});
const size = (w, h) => send("Emulation.setDeviceMetricsOverride", {width: w, height: h, deviceScaleFactor: 1, mobile: false, screenWidth: w, screenHeight: h});
// A grant and one waiting request that both end `secs` after the page's own start; the broker's clock is the page's, so remaining() counts down honestly.
const RID = "a".repeat(32), OID = "abcdef0123456789abcdef0123456789abcdef01";
const seed = (secs) => `globalThis.__pushT0 = Date.now() / 1000; globalThis.__fixturePush = () => ({state: "observed", reason: null, age_s: 0, room_id: "tsar", asks: {[${JSON.stringify(RID)}]: "room:55"},
  data: {room_id: "tsar", broker_now: Date.now() / 1000, grant: {destination: "o/r", approved_utc: globalThis.__pushT0 - 100, expires_utc: globalThis.__pushT0 + ${secs}},
    pending: [{request_id: ${JSON.stringify(RID)}, destination: "o/r", commit_oid: ${JSON.stringify(OID)}, expires_utc: globalThis.__pushT0 + ${secs}}]}});`;
let script = null;
const open = async (url, w, h, secs) => {
  if (script) await send("Page.removeScriptToEvaluateOnNewDocument", {identifier: script});
  script = (await send("Page.addScriptToEvaluateOnNewDocument", {source: seed(secs)})).identifier;
  await size(w, h);
  await send("Page.navigate", {url});
  for (let i = 0; i < 40; i++) { if (await ev(`import('/web/room.js').then(({room}) => Boolean(room.state && room.arc))`).catch(() => false)) break; await sleep(250); }
  await sleep(900);
  if ((await ev("typeof globalThis.__fixturePush")) !== "function") { console.error("ABORT: the seeded push status did not reach the page"); process.exit(2); }
  await ev(`window.__mut = 0; new MutationObserver((list) => { for (const m of list) { const n = m.target.nodeType === 1 ? m.target : m.target.parentElement; if (n && n.closest('.pb-body')) window.__mut++; } })
    .observe(document.querySelector('.control-overview'), {childList: true, subtree: true, characterData: true}); true`);
};
const card = () => ev(`(() => { const c = document.querySelector('[data-push-control]'); return c && {text: c.innerText, approve: c.querySelectorAll('.pb-approve').length, deny: c.querySelectorAll('.pb-deny').length, open: c.querySelectorAll('.pb-open, .pb-act').length}; })()`);
// The page's own api.post is replaced by a recorder; window.__answer(body) may shape the receipt (default: the broker recorded what was clicked).
const record = () => ev(`(async () => { const {api} = await import('/web/room.js'); window.__posts = [];
  api.post = async (path, body) => { window.__posts.push({path, body}); return window.__answer ? window.__answer(body) : {ask: body.ask, status: body.answers[0].disposition === 'approve' ? 'approved' : 'denied', publication: 'published', answered: ['room:9']}; }; return true; })()`);
const posts = () => ev("window.__posts");
const note = () => ev("document.querySelector('[data-push-control] .pb-decide-note')?.innerText || ''");
const label = (sel) => ev(`document.querySelector('[data-push-control] ${sel}')?.innerText || ''`);
// A tap as a pointer makes it: down, up, then click in the same task, before the pointer-up's own timer releases the press gate.
const tap = (sel) => ev(`(() => { const b = document.querySelector('[data-push-control] ${sel}'), o = document.querySelector('.control-overview');
  o.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true})); document.dispatchEvent(new PointerEvent('pointerup', {bubbles: true})); b.click(); return true; })()`);
// Mutations of the card's body over `ms`: the clock running writes it every second, a stopped clock writes nothing.
const writes = async (ms) => { const before = await ev("window.__mut"); await sleep(ms); return (await ev("window.__mut")) - before; };
const view = () => ev("document.body.dataset.view");
try {
  await open(steward, 1920, 1080, 60);
  check("the Steward window has no push card", (await card()) === null, await card());

  await open(base, 1920, 1080, 6);
  let c = await card();
  check("a room's window shows its push card with the grant, the waiting request, Approve and Deny, and no Open on Desk", c && /Room tsar only/.test(c.text) && /Grant o\/r/.test(c.text) && c.approve === 1 && c.deny === 1 && c.open === 0 && !/Open on Desk/.test(c.text), c);
  await record();
  await tap(".pb-approve"); await sleep(300);
  check("one pointer tap on Approve relabels it Confirm approve o/r · 24h at once and posts nothing", /^Confirm approve o\/r · 24h$/.test(await label(".pb-approve")) && (await posts()).length === 0, [await label(".pb-approve"), await posts()]);
  const ticking = await writes(2500);
  check("the card's clock writes its body while a countdown is live", ticking >= 2, ticking);
  check("the arming survives the one-second clock", /^Confirm approve o\/r · 24h$/.test(await label(".pb-approve")) && (await posts()).length === 0, await label(".pb-approve"));
  await sleep(5000);
  c = await card();
  check("when the countdowns end the card says expired, and no Approve, Deny or Confirm remains (an armed request that runs out is cleared)", c && /expired/.test(c.text) && c.approve === 0 && c.deny === 0 && !/Confirm/.test(c.text), c);
  check("the armed request that ran out posted nothing", (await posts()).length === 0, await posts());
  const reads = await ev("globalThis.__pushReads");
  check("the end of the countdowns asked for exactly one fresh read (the first load made the other)", reads === 2, reads);
  check("the clock has stopped once nothing is live", (await writes(2500)) === 0, null);

  // A held selection (the owner copying a commit id) must not hide the arm: the first tap's "Confirm approve" shows at once, so the second tap is a confirmation they saw.
  await open(base, 1920, 1080, 600);
  await record();
  await ev(`(() => { const r = document.createRange(); r.selectNodeContents(document.querySelector('[data-push-control] .pb-oid')); getSelection().removeAllRanges(); getSelection().addRange(r); })(); true`);
  await tap(".pb-approve"); await sleep(400);
  check("a held selection does not hide the arm: Approve reads Confirm approve o/r · 24h at once", /^Confirm approve o\/r · 24h$/.test(await label(".pb-approve")), await label(".pb-approve"));
  await ev("getSelection().removeAllRanges(); true");

  // Deciding: Approve arms then posts once to the Desk's answer path with the exact body; Deny posts at once; the note says what the echo said, never more.
  await open(base, 1920, 1080, 600);
  await record();
  await tap(".pb-approve"); await sleep(100);
  await tap(".pb-approve"); await sleep(100);      // the second half of a double-click, inside the 500 ms dwell
  check("a confirming tap inside the dwell posts nothing and the arm stays", (await posts()).length === 0 && /^Confirm approve o\/r · 24h$/.test(await label(".pb-approve")), [await posts(), await label(".pb-approve")]);
  await sleep(500);
  await tap(".pb-approve"); await sleep(600);      // a new tap past the dwell confirms
  const body = {ask: "room:55", answers: [{tag: "A1", disposition: "approve", text: ""}]};
  check("the confirming tap posts exactly one /api/desk/answer with the A1 approve body", JSON.stringify(await posts()) === JSON.stringify([{path: "/api/desk/answer", body}]), await posts());
  check("the note shows the recorded receipt, above the card", /^Approved for 24 hours; explicitly resubmit the push; recorded room:9$/.test(await note()), await note());
  await tap(".pb-deny"); await sleep(600);
  check("Deny posts at once, with no confirmation", (await posts()).length === 2 && (await posts())[1].body.answers[0].disposition === "deny" && /^Denied; recorded room:9$/.test(await note()), [await posts(), await note()]);
  await ev("window.__answer = (b) => ({ask: 'room:99', status: 'denied', publication: 'published', answered: ['room:9']}); true");
  await tap(".pb-deny"); await sleep(600);
  check("a receipt for another ask is never shown as a success", /No answer confirmed/.test(await note()) && !/Denied;/.test(await note()), await note());
  await ev("window.__answer = (b) => ({ask: b.ask, status: 'approval_expired', publication: 'published', answered: ['room:9']}); true");
  await tap(".pb-approve"); await sleep(600); await tap(".pb-approve"); await sleep(600);
  check("an expired outcome is reported as expired, never Approved", /^Approval expired;/.test(await note()) && !/Approved/.test(await note()), await note());
  await ev("window.__answer = () => { throw new Error('lost reply'); }; true");
  await tap(".pb-deny"); await sleep(600);
  check("a failed post says No answer confirmed and sends nothing more", /No answer confirmed: lost reply/.test(await note()) && (await posts()).length === 5, [await note(), await posts()]);

  // P36-63: +4h and +24h beside the live grant. One tap posts the expiry the button carried, both are disabled until the answer, and the note says only what the echo said.
  await open(base, 1920, 1080, 600);
  await record();
  const plus = '.pb-extend[data-extend="4"]';
  const shown = await ev(`Number(document.querySelector('[data-push-control] ${plus}')?.dataset.expires)`);
  const before = await ev("globalThis.__pushReads");
  await ev("window.__answer = (b) => new Promise((r) => { window.__release = () => r({room: 'tsar', hours: b.hours, status: 'extended', expires_utc: b.expires_utc + b.hours * 3600}); }); true");
  await tap(plus); await sleep(200);
  const off = await ev("document.querySelectorAll('[data-push-control] .pb-extend:disabled').length");
  await tap(plus); await sleep(200);
  check("one tap on +4h posts exactly the drawn expiry once, and both extend buttons are disabled in flight", off === 2 && JSON.stringify(await posts()) === JSON.stringify([{path: "/api/push/extend", body: {hours: 4, expires_utc: shown}}]), [off, await posts(), shown]);
  await ev("window.__release(); true"); await sleep(600);
  check("the note shows the echoed new expiry, and one fresh read follows", /^Added 4h\. Expires .+\.$/.test(await note()) && (await ev("globalThis.__pushReads")) === before + 1, [await note(), await ev("globalThis.__pushReads"), before]);
  await ev("window.__answer = (b) => ({room: 'tsar', hours: b.hours, status: 'refused', reason: 'grant changed; refresh and tap again'}); true");
  await tap(plus); await sleep(600);
  check("a broker refusal reads Nothing added with its reason", (await note()) === "Nothing added: grant changed; refresh and tap again.", await note());
  await ev("window.__answer = () => { throw new Error('lost reply'); }; true");
  await tap('.pb-extend[data-extend="24"]'); await sleep(600);
  check("a failed post is unconfirmed, and nothing more is sent", (await note()) === "Extension unconfirmed; read the card before tapping again." && (await posts()).length === 3, [await note(), await posts()]);

  // The read that follows belongs to the tap: while it is held the note already shows, both stay disabled and a second tap sends nothing; a failed read releases the card.
  await open(base, 1920, 1080, 600);
  await record();
  await ev("window.__answer = (b) => ({room: 'tsar', hours: b.hours, status: 'extended', expires_utc: b.expires_utc + b.hours * 3600}); true");
  await ev("(async () => { const {api} = await import('/web/room.js'), get = api.get; api.get = (p) => p === '/api/push/status' ? new Promise((_, rej) => { window.__failRead = () => rej(new Error('read lost')); }) : get(p); return true; })()");
  await tap(plus); await sleep(400);
  const offHeld = await ev("document.querySelectorAll('[data-push-control] .pb-extend:disabled').length");
  await tap(plus); await sleep(200);
  check("while the read after +4h is held the note shows, both stay disabled and a second tap posts nothing", offHeld === 2 && /^Added 4h\. /.test(await note()) && (await posts()).length === 1, [offHeld, await note(), await posts()]);
  await ev("window.__failRead(); true"); await sleep(600);
  c = await card();
  // The failed read drops the view, so no button is left. A probe button tells a released card from a busy one: a busy card ignores its tap.
  await ev("(() => { const b = document.createElement('button'); b.dataset.extend = '4'; document.querySelector('[data-push-control] .pb-body').append(b); b.click(); return true; })()"); await sleep(300);
  check("a failed read releases the card, and nothing more is sent", /Unavailable: read lost/.test(c?.text) && (await note()) === "That grant is no longer shown as it was; nothing was sent." && (await posts()).length === 1, [c, await note(), await posts()]);

  // A long countdown: the clock stops and restarts around each way the card leaves and returns to the screen.
  await open(base, 1920, 1080, 600);
  check("a long countdown ticks", (await writes(2500)) >= 2, null);
  await ev("document.querySelector('[data-go=desk]').click(); true");
  check("the Desk view is showing", (await view()) === "desk", await view());
  check("another view stops the clock", (await writes(2500)) === 0, null);
  await ev("document.querySelector('[data-go=dashboard]').click(); true");
  check("back on the dashboard the clock restarts", (await writes(3500)) >= 2, null);

  await ev("Object.defineProperty(document, 'visibilityState', {configurable: true, get: () => 'hidden'}); document.dispatchEvent(new Event('visibilitychange')); true");
  check("a hidden document stops the clock", (await writes(2500)) === 0, null);
  await ev("delete document.visibilityState; document.dispatchEvent(new Event('visibilitychange')); true");
  check("a visible document restarts it", (await writes(3500)) >= 2, null);

  await ev("document.querySelector('.pane-toggle[data-pane=right]').click(); true");
  check("a folded Control pane stops the clock", (await writes(2500)) === 0, null);
  await ev("document.querySelector('.pane-toggle[data-pane=right]').click(); true");
  check("an unfolded Control pane restarts it", (await writes(3500)) >= 2, null);

  await ev("(() => { const e = document.querySelector('.control-overview'); e.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true})); })(); true");
  check("a pressed pointer in the Control pane holds the write", (await writes(2500)) === 0, null);
  await ev("document.dispatchEvent(new PointerEvent('pointerup', {bubbles: true})); true");
  check("releasing it lets the clock write again", (await writes(2500)) >= 1, null);

  await ev("(() => { const r = document.createRange(); r.selectNodeContents(document.querySelector('.control-overview .reviews-summary .summary-kicker')); getSelection().removeAllRanges(); getSelection().addRange(r); })(); true");
  check("selected text holds the write", (await writes(2500)) === 0, null);
  await ev("getSelection().removeAllRanges(); true");
  check("clearing the selection lets the clock write again", (await writes(2500)) >= 1, null);

  // A read landing under a held selection (the countdowns end and ask for one): the Control pane is not replaced, the selection survives and the card keeps
  // its held body; on release the card shows the newest status (the broker now answers with no grant and no request).
  await open(base, 1920, 1080, 4);
  await ev(`globalThis.__fixturePush = () => ({state: "observed", reason: null, age_s: 0, room_id: "tsar", asks: {}, data: {room_id: "tsar", broker_now: Date.now() / 1000, grant: null, pending: []}});
    window.__rep = 0; new MutationObserver((list) => { for (const m of list) if (m.target.classList?.contains('control-overview') && m.removedNodes.length) window.__rep++; }).observe(document.querySelector('.control-overview'), {childList: true});
    const r = document.createRange(); r.selectNodeContents(document.querySelector('.control-overview .reviews-summary .summary-kicker')); getSelection().removeAllRanges(); getSelection().addRange(r); true`);
  await sleep(5500);
  const held = await ev("({reads: globalThis.__pushReads, rep: window.__rep, sel: getSelection().toString().length > 0, text: document.querySelector('[data-push-control]')?.innerText || ''})");
  check("a read landing under a selection leaves the Control pane and the selection alone", held.reads === 2 && held.rep === 0 && held.sel, held);
  check("the card keeps its held body until the selection is released", /Grant o\/r/.test(held.text) && !/No live grant/.test(held.text), held.text);
  await ev("getSelection().removeAllRanges(); true");
  await sleep(700);
  c = await card();
  check("on release the card shows the newest status", c && /No live grant/.test(c.text) && /No push request is waiting/.test(c.text) && c.approve === 0 && c.deny === 0, c);

  await open(base, 1000, 700, 600);
  await ev("document.querySelector('[data-region=center]').click(); true");
  check("narrow: another region shown stops the clock", (await writes(2500)) === 0, null);
  await ev("document.querySelector('[data-region=right]').click(); true");
  check("narrow: switching to the Control region restarts it", (await writes(3500)) >= 2, null);
} finally {
  await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`).catch(() => {}); ws.close();
}
check("no page error was thrown", errors.length === 0, errors);
console.log(`${checks - fails}/${checks} checks passed`);
process.exitCode = fails ? 1 : 0;      // let the loop drain (test_lists.mjs): process.exit() while the socket is still closing is the Windows UV_HANDLE_CLOSING assert
