// The Huddle tab (oc#195, oc#196), on fixture bytes and a real browser. The centre's header IS its Orchestrator | Huddle tab
// strip, with ↗ popping out whichever tab is open and no title, subtitle or •••. The Huddle draws with the Orchestrator's own
// split, divider and bubbles; it lists a tick box per live chair under its seat label and Settings colour, POSTs the members
// and shows only what the daemon echoed, and refuses to send with nobody ticked. The owner's bubble is plain and on the right; a
// chair's is on the left with its seat label and its seat colour as a stripe, the same colour its Activity rows carry.
// Run against a STATIC server of the tree, never the live daemon:
//   python <worktree>/web/tests/serve.py 8799 --bind 127.0.0.1 --directory <worktree>
//   node web/tests/test_huddle.mjs http://127.0.0.1:8799/web/index.html?fixtures=1 <cdp port>
import {record} from "../tools/testboard.mjs";
import {CDP_PORT} from "./cdp_port.mjs";

const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) { console.error("ABORT: fixtures URL required"); process.exit(2); }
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
await send("Network.enable");
await send("Network.setCacheDisabled", {cacheDisabled: true});   // the bytes under test, never a cached module from an earlier run
await send("Page.navigate", {url: base});
for (let i = 0; i < 40; i++) { if (await ev(`import('/web/room.js').then(({room}) => Boolean(room.state && room.arc))`)) break; await sleep(250); }
const body = `document.querySelector('.oc-panel > .body')`, header = `document.querySelector('.oc-panel > header')`;
// A CSS colour as its 8-bit "r,g,b", whatever form the browser writes it in (a fixture hex, rgb(), or the color(srgb ...) a color-mix() computes to);
// null when it does not parse, so a bad value fails the compare rather than matching another.
const rgb = `((c) => { const k = document.createElement('canvas').getContext('2d'); k.fillStyle = '#010203'; k.fillStyle = c; k.fillRect(0, 0, 1, 1);
  const v = [...k.getImageData(0, 0, 1, 1).data].slice(0, 3).join(); return v === '1,2,3' ? null : v; })`;
// Which side of its feed a bubble sits on: the browser names align-self differently from one release to the next, the position does not move.
const centre = `((e) => { const r = e.getBoundingClientRect(); return r.left + r.width / 2; })`;
// The seat colour Settings shows for a role: the fixture's room.toml profile, read at run time, never a hex written here.
const profile = (role) => `import('/web/room.js').then(({room}) => ${rgb}(room.state.config.roles['${role}'].color))`;
try {
  const head = await ev(`(() => { const h = ${header}; return {tabs: [...h.querySelectorAll('.center-tabs button')].map((b) => b.textContent).join('|'),
    h2: !!h.querySelector('h2'), sub: !!h.querySelector('.sub'), menu: !!h.querySelector('.menu-trigger'), pop: h.querySelector('a.pop')?.getAttribute('href')}; })()`);
  check("the centre header is the Orchestrator | Huddle tabs and ↗, with no title, subtitle or •••",
    head.tabs === "Orchestrator|Huddle" && !head.h2 && !head.sub && !head.menu && /\/web\/chair\.html/.test(head.pop), head);
  check("the other panels keep their •••", await ev(`!!document.querySelector('section[data-panel=stream] > header .menu-trigger')`), null);
  check("the Huddle starts closed and the Orchestrator content shows", await ev(`document.querySelector('.huddle').hidden && getComputedStyle(${body}.querySelector('[data-chair-split]')).display !== 'none'`), null);

  // The live daemon gives each roster row its seat label (seats.labels); these fixture rows predate the field.
  await ev(`import('/web/room.js').then(({room}) => { for (const r of room.state.roster) if (r.chair === 'oc') r.seat_label = 'OC_cc'; else if (r.chair === 'eng_cc1') r.seat_label = 'CC_cc';
    room.emit('roster', room.state.roster); })`);
  await ev(`document.querySelector('[data-center-tab="huddle"]').click()`); await sleep(500);
  check("the Huddle tab shows and hides the Orchestrator content", await ev(`!document.querySelector('.huddle').hidden && getComputedStyle(${body}.querySelector(':scope > [data-chair-split]')).display === 'none'`), null);
  check("↗ pops out the Huddle while its tab is open", /^\/web\/huddle\.html\?fixtures=1$/.test(await ev(`${header}.querySelector('a.pop').getAttribute('href')`)), null);
  const split = await ev(`(() => { const h = document.querySelector('.huddle'); return {split: !!h.querySelector('[data-chair-split] > .activity-lane + .transcript-divider + .conversation-lane'),
    cards: h.querySelectorAll('.huddle-card, .huddle-split, .huddle-lane').length}; })()`);
  check("the Huddle is the Orchestrator's Activity | divider | Conversation split, not its own cards", split.split && !split.cards, split);
  const ticks = await ev(`[...document.querySelectorAll('.huddle-tick')].map((l) => ({chair: l.querySelector('input').value, label: l.textContent.trim(), color: ${rgb}(getComputedStyle(l).color)}))`);
  check("a tick box per live chair, none for a vacant one", ticks.some((x) => x.chair === "eng_cc1") && ticks.some((x) => x.chair === "oc") && !ticks.some((x) => x.chair === "c1"), ticks);
  const ocTick = ticks.find((x) => x.chair === "oc"), ccTick = ticks.find((x) => x.chair === "eng_cc1");
  check("each tick reads as its seat label in its Settings colour", ocTick?.label === "OC_cc" && ocTick.color === await ev(profile("OC"))
    && ccTick?.label === "CC_cc" && ccTick.color === await ev(profile("CC")), ticks);
  check("Send is off while nobody is ticked", await ev(`document.querySelector('.huddle [data-send]').disabled`), null);

  const tick = async (chair) => { await ev(`(() => { const i = document.querySelector('.huddle-tick input[value="${chair}"]'); i.checked = !i.checked; i.dispatchEvent(new Event('change', {bubbles: true})); })()`); await sleep(500); };
  await tick("eng_cc1"); await tick("oc");
  check("a tick is kept once the daemon echoes it", await ev(`[...document.querySelectorAll('.huddle-tick input:checked')].map((i) => i.value).sort().join()`) === "eng_cc1,oc", null);
  check("Send is on with a member ticked", await ev(`!document.querySelector('.huddle [data-send]').disabled`), null);
  // The ticks are the daemon's list, not the boxes this test set: another window's save arrives as a "huddle" event.
  const ticked = `[...document.querySelectorAll('.huddle-tick input:checked')].map((i) => i.value).sort().join()`;
  // It comes through room.js's own SSE listener, on a stand-in EventSource (the fixtures page opens none).
  const echo = await ev(`import('/web/room.js').then(async ({room}) => { const read = () => ${ticked}, Real = room.stream, was = room.es;
    room.stream = () => new (class { constructor() { this.on = new Map(); } addEventListener(t, fn) { this.on.set(t, fn); } close() {}
      emit(t, v) { this.on.get(t)?.({data: JSON.stringify(v)}); } })();
    try { room.openSse(); const sse = room.es;
      sse.emit('huddle', {arc: room.arc, members: ['oc']}); const other = read();
      sse.emit('huddle', {arc: 'HARNESS_other', members: []}); const foreign = read();
      sse.emit('huddle', {arc: room.arc, members: ['eng_cc1', 'oc']}); return {other, foreign, back: read()};
    } finally { room.es?.close(); room.es = was; room.stream = Real; } })`);
  check("the ticks follow the daemon's echo from another window, and ignore another arc's", echo.other === "oc" && echo.foreign === "oc" && echo.back === "eng_cc1,oc", echo);
  // oc#200: a saved member whose seat is on the roster but vacant (c1) keeps its tick row, so it can be unticked; a dead id has none.
  const vacant = await ev(`import('/web/room.js').then(async ({room}) => { const rows = () => [...document.querySelectorAll('.huddle-tick input')].map((i) => i.value + (i.checked ? '*' : '')).sort().join(),
    Real = room.stream, was = room.es;
    room.stream = () => new (class { constructor() { this.on = new Map(); } addEventListener(t, fn) { this.on.set(t, fn); } close() {}
      emit(t, v) { this.on.get(t)?.({data: JSON.stringify(v)}); } })();
    try { room.openSse(); const sse = room.es;
      sse.emit('huddle', {arc: room.arc, members: ['eng_cc1', 'oc', 'c1', 'long_gone']}); const withVacant = rows();
      sse.emit('huddle', {arc: room.arc, members: ['eng_cc1', 'oc']}); return {withVacant, back: rows()};
    } finally { room.es?.close(); room.es = was; room.stream = Real; } })`);
  check("a vacant saved member keeps a ticked row, a dead id gets none", /(^|,)c1\*(,|$)/.test(vacant.withVacant) && !/long_gone/.test(vacant.withVacant) && !/(^|,)c1\*?(,|$)/.test(vacant.back), vacant);

  await ev(`(() => { const m = document.querySelector('.huddle [data-msg]'); m.value = 'status, both of you'; document.querySelector('.huddle [data-send]').click(); })()`); await sleep(700);
  const mine = await ev(`(() => { const b = document.querySelector('.huddle [data-conversation] .ln'); return b && {text: b.textContent, user: b.classList.contains('user'),
    stamp: !!b.querySelector('.t'), stripe: getComputedStyle(b).borderLeftWidth, right: ${centre}(b) > ${centre}(b.parentElement),
    note: document.querySelector('.huddle .result').textContent, left: document.querySelector('.huddle [data-msg]').value}; })()`);
  check("The owner's message is a plain right-aligned bubble: no name, no time, no stripe", mine && mine.text.trim() === "status, both of you"
    && mine.user && !mine.stamp && mine.stripe === "0px" && mine.right, mine);
  check("the box says where it went and clears", mine && /→ (eng_cc1, oc|oc, eng_cc1)$/.test(mine.note) && mine.left === "", mine);

  // A chair's reply, as the daemon appends it: every member's copy opens with the routing prefix.
  await ev(`import('/web/room.js').then(({room}) => room.emit('append', {id: 'room:990001', seq: 990001, ts: new Date().toISOString(), arc: room.arc, from: 'oc', to: ['jake', 'eng_cc1'],
    kind: 'say', meta: {huddle: true}, body: '[huddle with jake, oc, eng_cc1: reply with to="huddle"]\\nall green here'}))`); await sleep(200);
  const reply = await ev(`(() => { const b = document.querySelector('.huddle [data-conversation] .ln[data-id="room:990001"]'); return b && {text: b.textContent, assistant: b.classList.contains('assistant'),
    who: b.querySelector('.huddle-who')?.textContent, whoColor: ${rgb}(getComputedStyle(b.querySelector('.huddle-who')).color), stripe: ${rgb}(getComputedStyle(b).borderLeftColor),
    width: getComputedStyle(b).borderLeftWidth, left: ${centre}(b) < ${centre}(b.parentElement)}; })()`);
  const ocColor = await ev(profile("OC"));
  check("a chair's reply is a left bubble named by its seat label, routing prefix cut", reply && reply.assistant && reply.left
    && reply.who === "OC_cc" && /all green here/.test(reply.text) && !/huddle with/.test(reply.text), reply);
  check("its stripe and name are its Settings seat colour", reply && reply.width === "3px" && reply.stripe === ocColor && reply.whoColor === ocColor, {reply, ocColor});

  // The Activity lane names and colours each line from the same seat profile (the fixture oc transcript has no activity).
  // The lane's own "no activity stream" note carries the same chair, title and stripe, so it never counts as activity.
  let rows = [];
  const activityOf = (chair) => rows.filter((r) => r.chair === chair && !/no activity stream/.test(r.text));
  for (let i = 0; i < 20 && !activityOf("eng_cc1").length; i++) { await sleep(250);
    rows = await ev(`[...document.querySelectorAll('.huddle [data-activity] > [data-chair]')].map((n) => ({chair: n.dataset.chair, title: n.title, stripe: ${rgb}(getComputedStyle(n).borderLeftColor), text: n.textContent}))`); }
  const ccRows = activityOf("eng_cc1"), ccColor = await ev(profile("CC"));
  check("the eng_cc1 Activity rows carry its seat label and Settings colour", ccRows.length && ccRows.every((r) => r.title === "CC_cc" && r.stripe === ccColor), {rows: rows.slice(0, 6), ccColor});

  await ev(`document.querySelector('[data-center-tab="orchestrator"]').click()`); await sleep(200);
  check("the Orchestrator tab brings its content back and ↗ back to its chair page", await ev(`document.querySelector('.huddle').hidden && getComputedStyle(${body}.querySelector('[data-chair-split]')).display !== 'none'
    && /\\/web\\/chair\\.html/.test(${header}.querySelector('a.pop').getAttribute('href'))`), null);

  // oc#207: unread badges on the two tabs. Only Conversation messages count, only while the tab is hidden; opening it clears.
  const emit = (e) => ev(`import('/web/room.js').then(({room}) => room.emit('append', Object.assign({seq: 1, ts: new Date().toISOString(), arc: room.arc, kind: 'say', meta: {}}, ${JSON.stringify(e)})))`);
  // What the owner SEES: the count only when the badge is laid out, so a CSS rule hiding it (the Huddle tab's own attribute once did) fails.
  const badge = (tab) => ev(`(() => { const b = document.querySelector('[data-center-tab="${tab}"] .tab-badge'); return b.hidden || !b.getBoundingClientRect().width ? '' : b.textContent; })()`);
  const huddleMsg = {from: "oc", to: ["jake", "eng_cc1"], meta: {huddle: true}};
  await emit({id: "room:990101", ...huddleMsg}); await emit({id: "room:990101", ...huddleMsg});
  check("a Huddle message badges the hidden Huddle tab once, even replayed", await badge("huddle") === "1" && await badge("orchestrator") === "", {h: await badge("huddle"), o: await badge("orchestrator")});
  await emit({id: "room:990102", ...huddleMsg, arc: "HARNESS_other"});
  await emit({id: "room:990103", from: "oc", to: ["room"], kind: "system", body: "tool call", meta: {event: "tool"}});
  await emit({id: "room:990104", ...huddleMsg, from: "jake", to: ["oc"]});
  check("another arc's huddle message, an Activity event and the owner's own message never badge",
    await badge("huddle") === "1" && await badge("orchestrator") === "", {h: await badge("huddle"), o: await badge("orchestrator")});
  await ev(`document.querySelector('[data-center-tab="huddle"]').click()`); await sleep(200);
  check("opening the Huddle clears its count", await badge("huddle") === "", await badge("huddle"));
  await emit({id: "room:990105", ...huddleMsg});
  await emit({id: "room:990106", from: "oc", to: ["jake"]});
  check("the open tab never badges itself; the hidden Orchestrator counts its Conversation message",
    await badge("huddle") === "" && await badge("orchestrator") === "1", {h: await badge("huddle"), o: await badge("orchestrator")});
  await ev(`document.querySelector('[data-center-tab="orchestrator"]').click()`); await sleep(200);
  check("opening the Orchestrator clears its count", await badge("orchestrator") === "", await badge("orchestrator"));

  // An arc switch emits only "arc" (room.setArc); a send right after it must post to the new arc, not the old arc's chairs.
  const switched = await ev(`import('/web/room.js').then(async ({room, api}) => { const was = room.arc, post = api.post, sent = [];
    const other = (room.state.roster || []).map((r) => r.arc).find((a) => a && a !== was) || 'HARNESS_other';
    api.post = (path, body) => { if (path === '/api/say') sent.push(body.arc); return post.call(api, path, body); };
    try { room.setArc(other); const offAtOnce = document.querySelector('.huddle [data-send]').disabled;   // the old arc's members are gone
      await new Promise((r) => setTimeout(r, 600));                                                        // until load() brings the new arc's
      const m = document.querySelector('.huddle [data-msg]'); m.value = 'after the switch'; document.querySelector('.huddle [data-send]').click();
      await new Promise((r) => setTimeout(r, 300)); return {other, sent, offAtOnce};
    } finally { api.post = post; room.setArc(was); } })`);
  check("an arc switch drops the old arc's members at once, and the next send posts to the new arc",
    switched.offAtOnce && switched.sent.length === 1 && switched.sent[0] === switched.other, switched);
  await sleep(300);   // the switch back remounts the lane and reloads: let it settle before reading page errors
  check("no page exceptions", !errors.length, errors);
} finally {
  await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`); ws.close();
}
console.log(`${checks - fails}/${checks} passed`);
record("huddle", checks - fails, checks);
process.exitCode = fails ? 1 : 0;
