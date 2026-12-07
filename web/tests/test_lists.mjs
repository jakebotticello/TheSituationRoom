// oc#177, the Lists tab on the Control grid's signal card, on fixture bytes. One item per card: "N of M", a bold lede, the
// description, a link button only for a safe link, ◀ ▶ that stop at the ends, and Complete / Defer / Dismiss at the lower right. A mark
// advances the card only after the daemon's echo, a re-click reverts it, a refusal shows and does not advance, and the last
// item stays put. A list event on the live append stream refreshes the tab and never shows as a signal; an answer for an arc
// that has since changed never repaints. Run: node web/tests/test_lists.mjs [fixtures-url] [cdp-port].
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
const card = () => ev(`(() => { const c = document.querySelector('.signal-summary .lists-card'); if (!c) return null;
  const q = (s) => c.querySelector(s), link = q('.lists-text .list-link'), pick = q('[data-list-pick]'), on = (s) => q(s)?.getAttribute('aria-pressed');
  return {pos: q('.lists-pos')?.textContent, state: q('.list-state')?.textContent, lede: q('.lists-text strong')?.textContent,
    desc: q('.lists-text p')?.textContent, link: link ? {text: link.textContent, href: link.getAttribute('href'), rel: link.rel, target: link.target} : null,
    prevOff: q('[data-list-nav="-1"]')?.disabled, nextOff: q('[data-list-nav="1"]')?.disabled, busy: q('[data-list-mark="complete"]')?.disabled,
    complete: on('[data-list-mark="complete"]'), defer: on('[data-list-mark="defer"]'), error: q('.lists-error')?.textContent || "",
    face: pick?.selectedOptions[0]?.textContent, options: pick ? [...pick.options].map((o) => o.textContent) : [],
    bold: getComputedStyle(q('.lists-text strong')).fontWeight}; })()`);
const click = (sel) => ev(`document.querySelector('.signal-summary ${sel}').click()`);
const settle = () => sleep(700);
await send("Runtime.enable");
await send("Emulation.setDeviceMetricsOverride", {width: 1920, height: 900, deviceScaleFactor: 1, mobile: false});
await send("Page.navigate", {url: base});
for (let i = 0; i < 40; i++) { if (await ev(`import('/web/room.js').then(({room}) => Boolean(room.state && room.arc))`)) break; await sleep(250); }
try {
  // Recorded times show on the page's own zone (its room-zone meta, UTC with none), labelled "ET" for New York, else the zone's name. The
  // oracle holds the two zones a machine runs on; any other zone refuses by name rather than passing on a guess.
  const zone = await ev(`document.querySelector('meta[name="room-zone"]')?.content || "UTC"`);
  const ZONES = {"America/New_York": {label: "ET", winter: "12:30", summer: "12:05"}, UTC: {label: "UTC", winter: "17:30", summer: "16:05"}};
  if (!ZONES[zone]) throw new Error(`the page's zone ${zone} has no oracle here (New York or UTC only)`);      // the finally below still closes the tab
  const {label, winter, summer} = ZONES[zone];
  const markedAs = (word) => new RegExp(`^${word} · \\d\\d/\\d\\d/\\d\\d \\d\\d:\\d\\d ${label}$`);
  await ev(`Object.keys(localStorage).filter((k) => k.startsWith('tsar.lists.')).forEach((k) => localStorage.removeItem(k))`);
  await ev(`import('/web/room.js').then(({room}) => room.setArc('HARNESS_tsar'))`);
  await sleep(400);

  check("the card opens on Signals, with both tabs", await ev(`(() => { const s = document.querySelector('.signal-summary');
    return Boolean(s.querySelector('.signal-list')) && s.querySelector('[data-list-tab="signals"]').getAttribute('aria-pressed') === 'true'
      && s.querySelector('[data-list-tab="lists"]').textContent === 'Lists'; })()`), null);

  await click('[data-list-tab="lists"]');
  await settle();
  let c = await card();
  check("the Lists tab shows ONE item: '1 of 3', its bold lede and description", c?.pos === "1 of 3" && c.lede === "Staff Engineer, Acme"
    && c.desc === "Remote, platform team." && Number(c.bold) >= 600, c);
  check("the dropdown's closed face is the current list's title and it holds one option per open list", c.face === "Jobs to apply to"
    && JSON.stringify(c.options) === '["Jobs to apply to","Repos to audit"]', c);
  check("a safe link is a button that opens a new tab with noopener noreferrer", c.link?.text === "Apply" && c.link.href === "https://example.com/jobs/1"
    && c.link.target === "_blank" && /noopener/.test(c.link.rel) && /noreferrer/.test(c.link.rel), c.link);
  check("the first item disables ◀ and enables ▶; it starts Open", c.prevOff === true && c.nextOff === false && c.state === "Open", c);
  check("Signals is gone from the card while Lists is open", await ev(`!document.querySelector('.signal-summary .signal-list')`), null);

  // A mark advances the card only after the echo.
  await click('[data-list-mark="complete"]');
  const busy = await card();
  check("while the mark is in flight the buttons and arrows are disabled and the card has not moved", busy.busy === true && busy.nextOff === true && busy.pos === "1 of 3", busy);
  await settle();
  c = await card();
  check("after the echo the card advances to the next item", c.pos === "2 of 3" && c.lede === "Principal Engineer, Globex", c);
  check("an item with no link draws no button", c.link === null, c.link);
  await click('[data-list-nav="-1"]');
  c = await card();
  check("the marked item is still in the rotation and shows Complete, its button pressed", c.pos === "1 of 3" && markedAs("Complete").test(c.state) && c.complete === "true", c);
  await click('[data-list-mark="complete"]');
  await settle();
  c = await card();
  check("the active button again reverts to Open and does not advance", c.pos === "1 of 3" && c.state === "Open" && c.complete === "false", c);

  // A refusal shows and does not advance.
  await click('[data-list-nav="1"]');
  await ev(`import('/web/fixtures.js?fixtures=1').then((f) => f.failNextMark('list refused: the room said no'))`);
  await click('[data-list-mark="defer"]');
  await settle();
  c = await card();
  check("a refused mark shows its cause, does not advance, and re-enables the buttons", c.pos === "2 of 3" && /the room said no/.test(c.error) && c.busy === false && c.state === "Open", c);
  await click('[data-list-mark="defer"]');
  await settle();
  c = await card();
  check("Defer marks it Deferred (and advances)", c.pos === "3 of 3", c);

  // The hostile link and the last item.
  check("a javascript: link in the data draws no button", c.link === null && c.lede === "Architect, Initech", c);
  check("the last item disables ▶", c.nextOff === true && c.prevOff === false, c);
  await click('[data-list-mark="complete"]');
  await settle();
  c = await card();
  check("marking the last item keeps the card on it, marked", c.pos === "3 of 3" && markedAs("Complete").test(c.state), c);

  // The dropdown and per-arc persistence.
  await ev(`(() => { const s = document.querySelector('.signal-summary [data-list-pick]'); s.value = s.options[1].value; s.dispatchEvent(new Event('change', {bubbles: true})); })()`);
  await sleep(300);
  c = await card();
  check("picking another list shows its first item", c.face === "Repos to audit" && c.pos === "1 of 2" && c.lede === "tsar", c);
  const kept = await ev(`JSON.parse(localStorage.getItem('tsar.lists.view.HARNESS_tsar') || 'null')`);
  check("the tab and the list are kept per viewer and arc", kept?.tab === "lists" && kept.listId === "Lfix0002", kept);

  // Every-arc view labels each choice with its arc.
  await ev(`import('/web/room.js').then(({room}) => room.setArc(''))`);
  await sleep(400);
  check("a view with no saved choice opens on Signals", await card() === null, null);
  await click('[data-list-tab="lists"]');
  await sleep(600);
  c = await card();
  check("in the every-arc view each option names its arc", c?.options.length === 3 && c.options.every((o) => /^\[[^\]]+\] /.test(o)), c?.options);

  // A stale answer never repaints another arc.
  await ev(`localStorage.setItem('tsar.lists.view.Spare_Board', JSON.stringify({tab: 'lists'}))`);
  await ev(`import('/web/room.js').then(({room}) => { room.setArc('HARNESS_tsar'); room.setArc('Spare_Board'); })`);
  await sleep(700);
  c = await card();
  check("a rapid arc change ends on the last arc's lists only", c?.options.length === 1 && /Board cleanup/.test(c.options[0]), c?.options);
  await ev(`import('/web/room.js').then(({room}) => room.setArc('HARNESS_tsar'))`);
  await sleep(600);

  // The owner's comment: a textarea with no Save button, sent with Complete or Defer, and never lost before that.
  const comment = () => ev(`document.querySelector('.signal-summary [data-list-comment]')?.value`);
  const type = (text) => ev(`(() => { const ta = document.querySelector('.signal-summary [data-list-comment]'); ta.value = ${JSON.stringify(text)};
    ta.dispatchEvent(new Event('input', {bubbles: true})); })()`);
  const drafts = () => ev(`JSON.parse(localStorage.getItem('tsar.lists.drafts') || '{}')`);
  await ev(`(() => { const s = document.querySelector('.signal-summary [data-list-pick]'); s.value = s.options[1].value; s.dispatchEvent(new Event('change', {bubbles: true})); })()`);
  await sleep(300);
  c = await card();
  const buttons = await ev(`[...document.querySelectorAll('.signal-summary .lists-card button')].map((b) => b.textContent)`);
  check("the card has a comment box and no Save button", c?.lede === "tsar" && await comment() === "" && !buttons.some((b) => /save/i.test(b)), buttons);
  await type("hello");
  await click('[data-list-nav="1"]');
  await click('[data-list-nav="-1"]');
  check("typed text survives ◀ ▶", await comment() === "hello", await comment());
  check("the unsent draft is kept on this device per arc, list and item", (await drafts())["HARNESS_tsar/Lfix0002/r1"] === "hello", await drafts());
  await ev(`import('/web/fixtures.js?fixtures=1').then((f) => f.failNextMark('list refused: not now'))`);
  await click('[data-list-mark="defer"]');
  await settle();
  check("a refused mark keeps the draft, on the card and on the device", /not now/.test((await card()).error) && await comment() === "hello"
    && (await drafts())["HARNESS_tsar/Lfix0002/r1"] === "hello", await drafts());
  await click('[data-list-mark="defer"]');
  await settle();
  check("Defer sends the comment: the card advances to an empty box", (await card()).pos === "2 of 2" && await comment() === "", await comment());
  await click('[data-list-nav="-1"]');
  check("the sent comment is shown back from the echo, and its draft is gone", await comment() === "hello" && !("HARNESS_tsar/Lfix0002/r1" in await drafts()), await drafts());
  await click('[data-list-nav="1"]');
  await type("draft two");
  await send("Page.navigate", {url: base});
  for (let i = 0; i < 40; i++) { if (await ev(`import('/web/room.js').then(({room}) => Boolean(room.state && room.arc))`).catch(() => false)) break; await sleep(250); }
  await sleep(900);
  check("a reload does not erase an unsent draft", await comment() === "draft two", await comment());

  // OC's two checks: the live append stream carries a list event, and Signals shows nothing for it.
  await ev(`import('/web/fixtures.js?fixtures=1').then((f) => f.publishList({id: 'Lfix0009', arc: 'HARNESS_tsar', title: 'Fresh list from eng_cc5',
    items: [{key: 'f1', lede: 'Fresh item', description: '', links: [], state: 'open'}], counts: {}}))`);
  await sleep(700);
  c = await card();
  check("a list event on the live append stream refreshes the open tab", c?.options.includes("Fresh list from eng_cc5"), c?.options);
  await click('[data-list-tab="signals"]');
  const rows = await ev(`[...document.querySelectorAll('.signal-summary .signal-row')].map((r) => r.textContent)`);
  check("Signals shows nothing for the list event", rows.length > 0 && !rows.some((r) => /list published|Fresh list/.test(r)), rows.slice(0, 3));
  // oc#277: one item whose buttons mix a web link, a folder and a document; local paths in the text are links too, and every
  // local path asks the daemon for the Lists policy (via: list).
  const mixed = {id: "Lfix0010", arc: "HARNESS_tsar", title: "Mixed targets", counts: {}, items: [{key: "m1", state: "open",
    lede: "Apply, then see C:\\Users\\someone\\Jobs\\run.ps1 <img src=x onerror=1>", description: "Posting https://example.com/p and C:\\Users\\someone\\Jobs\\notes.txt",
    links: [{label: "Apply", url: "https://example.com/jobs/9"}, {label: "Folder", url: "C:\\Users\\someone\\Jobs"},
            {label: "Cover letter", url: "C:/Users/someone/Jobs/Cover Letter.pdf"}, {label: "", url: "javascript:alert(1)"}]}]};
  await click('[data-list-tab="lists"]');                                // the check above left the card on Signals
  await settle();
  await ev(`import('/web/fixtures.js?fixtures=1').then((f) => f.publishList(${JSON.stringify(mixed)}))`);
  await sleep(700);
  await ev(`(() => { const s = document.querySelector('.signal-summary [data-list-pick]'); s.value = [...s.options].find((o) => /Mixed targets/.test(o.textContent)).value;
    s.dispatchEvent(new Event('change', {bubbles: true})); })()`);
  await sleep(400);
  const cardLinks = () => ev(`(() => { const c = document.querySelector('.signal-summary .lists-card');
    const kind = (e) => ({tag: e.tagName.toLowerCase(), href: e.getAttribute('href'), target: e.target, rel: e.rel, file: e.dataset.openFile, via: e.dataset.openVia});
    return {buttons: [...c.querySelectorAll('.list-links .list-link')].map((e) => ({text: e.textContent, ...kind(e)})),
      text: [...c.querySelectorAll('.lists-text a')].filter((e) => !e.classList.contains('list-link')).map((e) => ({text: e.textContent, ...kind(e)})),
      imgs: c.querySelectorAll('img').length, lede: c.querySelector('.lists-text strong').textContent}; })()`);
  const lk = await cardLinks();
  check("one item mixes an https button, a folder button and a document button, in order, and draws none for the hostile url",
    lk.buttons.length === 3 && lk.buttons[0].text === "Apply" && lk.buttons[0].tag === "a" && lk.buttons[0].target === "_blank" && /noopener/.test(lk.buttons[0].rel)
    && lk.buttons[1].tag === "button" && lk.buttons[1].file === "C:\\Users\\someone\\Jobs" && lk.buttons[1].via === "list"
    && lk.buttons[2].text === "Cover letter" && lk.buttons[2].file === "C:/Users/someone/Jobs/Cover Letter.pdf" && lk.buttons[2].via === "list", lk.buttons);
  check("paths and addresses in the lede and description are links, local ones asking for the Lists policy",
    lk.text.length === 3 && lk.text[0].file === "C:\\Users\\someone\\Jobs\\run.ps1" && lk.text[0].via === "list"
    && lk.text[1].tag === "a" && lk.text[1].target === "_blank" && lk.text[2].file === "C:\\Users\\someone\\Jobs\\notes.txt" && lk.text[2].via === "list", lk.text);
  check("markup in the text stays text", lk.imgs === 0 && lk.lede.includes("<img src=x onerror=1>"), [lk.imgs, lk.lede]);
  const noteAfter = (sel) => ev(`(() => { const n = document.querySelector('.signal-summary ${sel}')?.nextElementSibling; return n?.matches('.file-note') ? n.textContent : ''; })()`);
  const folder = '.lists-card button[data-open-file$="Jobs"]', pdf = '.lists-card button[data-open-file$="Cover Letter.pdf"]';
  const script = '.lists-card .lists-text a[data-open-file$="run.ps1"]';
  for (const sel of [folder, pdf, script]) { await click(sel); await sleep(300); }
  await settle();
  check("clicking the folder button opens it", /opened in its default app/.test(await noteAfter(folder)), await noteAfter(folder));
  check("clicking the document button opens it", /opened in its default app/.test(await noteAfter(pdf)), await noteAfter(pdf));
  check("a script path in the lede is shown in Explorer, not opened", /shown in Explorer, not opened \(\.ps1/.test(await noteAfter(script)), await noteAfter(script));
  // Dismiss is the third ruling and reads like the others: the room's recorded time on the chip, a re-click reverts to a bare Open.
  await click('[data-list-mark="dismiss"]');
  await settle();
  c = await card();
  check("Dismiss marks the item Dismissed with the echoed time, its button pressed", markedAs("Dismissed").test(c.state)
    && await ev(`document.querySelector('.signal-summary [data-list-mark="dismiss"]').getAttribute('aria-pressed')`) === "true", c.state);
  await click('[data-list-mark="dismiss"]');
  await settle();
  c = await card();
  check("the active Dismiss again reverts to a bare Open", c.state === "Open", c.state);
  // Recorded times render on the page's zone clock (New York: EST in January, EDT in July); open, or no recorded time, stays bare.
  const stamped = {id: "Lfix0011", arc: "HARNESS_tsar", title: "Stamped", counts: {}, items: [
    {key: "s1", lede: "winter", state: "complete", marked_at: "2026-01-15T17:30:00Z"},
    {key: "s2", lede: "summer", state: "defer", marked_at: "2026-07-04T16:05:00Z"},
    {key: "s3", lede: "dismissed", state: "dismiss", marked_at: "2026-01-15T17:30:00Z"},
    {key: "s4", lede: "untimed", state: "complete"}, {key: "s5", lede: "open", state: "open"}].map((i) => ({description: "", links: [], comment: "", ...i}))};
  await ev(`import('/web/fixtures.js?fixtures=1').then((f) => f.publishList(${JSON.stringify(stamped)}))`);
  await sleep(700);
  await ev(`(() => { const s = document.querySelector('.signal-summary [data-list-pick]'); s.value = [...s.options].find((o) => /Stamped/.test(o.textContent)).value;
    s.dispatchEvent(new Event('change', {bubbles: true})); })()`);
  await sleep(400);
  const chips = [];
  for (let i = 0; i < 5; i++) { chips.push((await card()).state); if (i < 4) await click('[data-list-nav="1"]'); }
  check(`recorded times show on the page's ${zone} clock, and open or untimed stays bare`, JSON.stringify(chips) === JSON.stringify([
    `Complete · 01/15/26 ${winter} ${label}`, `Deferred · 07/04/26 ${summer} ${label}`, `Dismissed · 01/15/26 ${winter} ${label}`, "Complete", "Open"]), chips);
  check("no page exceptions", !errors.length, errors);
} finally {
  await ev(`Object.keys(localStorage).filter((k) => k.startsWith('tsar.lists.')).forEach((k) => localStorage.removeItem(k))`).catch(() => {});
  await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`); ws.close();
}
console.log(`${checks - fails}/${checks} passed`);
record("lists", checks - fails, checks);
process.exitCode = fails ? 1 : 0;
