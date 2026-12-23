// P14-9 (oc#170), the Build Board card's labels open the board, on fixture bytes: Built, Next and Deferred are buttons
// that open one modal listing every section, anchored at the one clicked; the rest of the card opens at TO BUILD;
// Enter on a label opens it; the list scrolls, never the page; a repaint keeps the list where it was. Phase 14's Board row
// detail: a row's Detail shows its fields and the room:N ids its text cites, and stays open through a repaint.
// Run: node web/tests/test_build_modal.mjs [fixtures-url] [cdp-port].
import {record} from "../tools/testboard.mjs";
import {CDP_PORT} from "./cdp_port.mjs";

const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", port = process.argv[3] || CDP_PORT;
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
// The open modal as the test sees it. `anchored`: the section's heading sits at the list's top padding, or the list is
// scrolled as far as it goes with that heading in view.
const modal = (section) => ev(`(() => { const root = document.querySelector('.build-modal'), list = root?.querySelector('.build-open-list');
  if (!root || root.hidden) return {open: false};
  const lr = list.getBoundingClientRect(), pad = parseFloat(getComputedStyle(list).paddingTop);
  const head = list.querySelector('[data-build-section="${section}"] .build-open-head'), top = head.getBoundingClientRect().top;
  const atEnd = Math.abs(list.scrollTop - (list.scrollHeight - list.clientHeight)) <= 1;
  return {open: true, title: root.querySelector('#buildModalTitle').textContent, pageY: window.scrollY, scrollTop: list.scrollTop,
          scrolls: list.scrollHeight > list.clientHeight + 50, focused: document.activeElement === head,
          heads: [...list.querySelectorAll('.build-open-head')].map((h) => h.textContent),
          anchored: Math.abs(top - (lr.top + pad)) <= 2 || (atEnd && top >= lr.top && top < lr.bottom)}; })()`);
const close = async () => { await send("Input.dispatchKeyEvent", {type: "keyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27});
  await send("Input.dispatchKeyEvent", {type: "keyUp", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27}); await sleep(150); };
await send("Runtime.enable");
// A short window, so the four sections overflow the modal's list and an anchor has somewhere to scroll.
await send("Emulation.setDeviceMetricsOverride", {width: 1920, height: 500, deviceScaleFactor: 1, mobile: false});
await send("Page.navigate", {url: base});
for (let i = 0; i < 40; i++) { if (await ev(`import('/web/room.js').then(({room}) => Boolean(room.state && room.arc))`)) break; await sleep(250); }
try {
  await ev(`document.querySelector('.nav-item[data-go="dashboard"]').click()`);
  await sleep(300);
  const card = await ev(`[...document.querySelectorAll('#buildTelemetry [data-build-section]')].map((b) => ({tag: b.tagName, key: b.dataset.buildSection, n: b.querySelector('strong').textContent}))`);
  check("the card's three labels are buttons carrying their section", JSON.stringify(card.map((c) => [c.tag, c.key])) ===
    JSON.stringify([["BUTTON", "built"], ["BUTTON", "tobuild"], ["BUTTON", "deferred"]]), card);
  const want = ["Built · 3", "To Build · 2", "Deferred · 2", "Skipped · 1"];
  check("the fixture counts on the card are the ones the modal must repeat", card.map((c) => c.n).join() === "3,2,2", card);

  for (const section of ["built", "tobuild", "deferred"]) {
    await ev(`document.querySelector('#buildTelemetry [data-build-section="${section}"]').click()`);
    // The page focuses the heading in its next animation frame, and headless Chrome (no window focus) can take ~0.5 s to produce the
    // first one after the first open. Wait up to 1.5 s for the focus, then read: a focus that never lands still fails the check below.
    let m = await modal(section);
    for (let i = 0; i < 30 && !(m.open && m.focused); i++) { await sleep(50); m = await modal(section); }
    check(`${section}: the modal opens titled Build Board`, m.open && m.title === "Build Board", m);
    check(`${section}: every section is listed, in order, with the card's counts`, JSON.stringify(m.heads) === JSON.stringify(want), m.heads);
    check(`${section}: its heading is at the top of the list and focused`, m.anchored && m.focused, m);
    check(`${section}: only the list scrolled, not the page`, m.pageY === 0, m.pageY);
    if (section === "built") check("built: the list is long enough to scroll, and Built opens it at 0", m.scrolls && m.scrollTop === 0, m);
    else check(`${section}: the list scrolled to reach it`, m.scrollTop > 0, m.scrollTop);
    await close();
  }
  check("Escape closes the modal", !(await modal("tobuild")).open, null);

  // The rest of the card is still the old target: TO BUILD.
  await ev(`document.querySelector('#buildTelemetry .telemetry-heading').click()`);
  await sleep(200);
  const rest = await modal("tobuild");
  check("a click off the labels opens at TO BUILD", rest.open && rest.anchored && rest.scrollTop > 0, rest);
  await close();

  // Enter on a focused label is the button's own click.
  await ev(`document.querySelector('#buildTelemetry [data-build-section="deferred"]').focus()`);
  await send("Input.dispatchKeyEvent", {type: "keyDown", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13, text: "\r"});
  await send("Input.dispatchKeyEvent", {type: "keyUp", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13});
  await sleep(200);
  const key = await modal("deferred");
  check("Enter on the Deferred label opens at DEFERRED", key.open && key.anchored, key);

  // Deferred and skipped rows say why; a state tick repaints without moving the list.
  const why = await ev(`[...document.querySelectorAll('.build-open-section[data-build-section="deferred"] .build-open-item, .build-open-section[data-build-section="skipped"] .build-open-item')].map((a) => a.querySelector('p:last-of-type').textContent)`);
  check("deferred rows carry home and trigger, skipped rows the reason",
    why.length === 3 && why.slice(0, 2).every((w) => /^home: .+ · trigger: .+/.test(w)) && /^why: p4 §5\.9/.test(why[2]), why);
  await ev(`import('/web/room.js').then(({room}) => room.emit('state', room.state))`);
  await sleep(200);
  const after = await modal("deferred");
  check("a repaint keeps the list's scroll", after.scrollTop === key.scrollTop, {before: key.scrollTop, after: after.scrollTop});

  // Board row detail: a row's Detail reveals its fields and the room:N ids its text cites, shown and not followed; the
  // detail survives a state tick by the row's key, and a second click closes it.
  const detail = (k) => ev(`(() => { const b = document.querySelector('.build-open-list [data-build-detail="${k}"]'), d = b.closest('.build-open-item').querySelector('.build-open-detail');
    return {expanded: b.getAttribute('aria-expanded'), focused: document.activeElement === b,
            facts: d ? Object.fromEntries([...d.querySelectorAll('dt')].map((t) => [t.textContent, t.nextElementSibling.textContent])) : null,
            cited: d ? [...d.querySelectorAll('[data-cited]')].map((c) => ({text: c.textContent, tag: c.tagName, link: c.hasAttribute('href') || c.hasAttribute('data-ref')})) : null}; })()`);
  await ev(`document.querySelector('[data-build-detail="eng_cc2#6"]').click()`);
  await sleep(150);
  const d6 = await detail("eng_cc2#6");
  check("a deferred row's Detail opens with key, owner, provenance, home and trigger", d6.expanded === "true" && d6.focused && d6.facts?.Key === "eng_cc2#6"
    && d6.facts.Owner === "eng_cc2" && d6.facts.Provenance === "claimed by eng_cc2" && d6.facts.Home === "Phase 2" && /room:4250/.test(d6.facts.Trigger), d6);
  check("its cited room ids are deduped chips under 'Cited in This Row', not links", JSON.stringify(d6.cited?.map((c) => c.text)) === '["room:4242","room:4250"]'
    && d6.cited.every((c) => c.tag === "SPAN" && !c.link) && d6.facts["Cited in This Row"] === "room:4242 room:4250", d6);
  check("its own add, claim and defer events are chips under 'Row Events' (cc5#8)",
    d6.facts["Row Events"] === "add room:4200 claim room:4210 defer room:4250", d6.facts);
  await ev(`document.querySelector('[data-build-detail="eng_cc2#8"]').click()`);
  await sleep(150);
  const d8 = await detail("eng_cc2#8");
  check("a skipped row's Detail shows its reason and 'none' cited", /^p4 §5\.9/.test(d8.facts?.Reason || "") && d8.facts["Cited in This Row"] === "none" && d8.facts["Row Events"] === "none", d8);
  await ev(`import('/web/room.js').then(({room}) => room.emit('state', room.state))`);
  await sleep(200);
  check("a state tick keeps both details open", (await detail("eng_cc2#6")).expanded === "true" && (await detail("eng_cc2#8")).expanded === "true", null);
  await ev(`document.querySelector('[data-build-detail="eng_cc2#6"]').click()`);
  await sleep(150);
  const shut = await detail("eng_cc2#6");
  check("a second click closes it", shut.expanded === "false" && shut.facts === null, shut);
  await close();
  check("no page exceptions", !errors.length, errors);
} finally {
  await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`); ws.close();
}
console.log(`${checks - fails}/${checks} passed`);
record("build_modal", checks - fails, checks);
process.exitCode = fails ? 1 : 0;
