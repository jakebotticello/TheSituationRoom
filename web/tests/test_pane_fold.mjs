// P39-1/3: the three console panes fold to a rail and unfold with their content intact. Needs the fixture server and a CDP Chrome, like test_nav_collapse.
import {CDP_PORT} from "./cdp_port.mjs";

const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1";
const port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: pane test requires fixtures=1");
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
const evaluate = async (expression) => {
  const result = await send("Runtime.evaluate", {expression, returnByValue: true, awaitPromise: true});
  if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
  return result.result.value;
};
// Every node look() reads must be painted before it runs: a first-paint race threw here once (room:845843). Bounded, and it fails naming the node.
const NEEDS = [".region[data-region=left]", ".region[data-region=center]", ".region[data-region=right]", ".pane-toggle[data-pane=left]", ".pane-toggle[data-pane=center]",
  ".pane-toggle[data-pane=right]", ".oc-panel textarea", ".team-pulse .overview-head", ".team-card .seat-compact", ".control-grid > .summary-card", ".signal-tab"];
const ready = async () => {
  let missing = NEEDS;
  for (let i = 0; i < 40 && missing.length; i++) {
    missing = await evaluate(`${JSON.stringify(NEEDS)}.filter((s) => !document.querySelector(s))`);
    if (missing.length) await sleep(250);
  }
  if (missing.length) throw new Error(`page never painted: ${missing.join(", ")}`);
};
// Widths of the three regions, each toggle's state, the saved workspace, and whether the centre's textarea is still the same node with its draft.
const look = () => evaluate(`(() => {
  const w = (n) => Math.round(document.querySelector('.region[data-region=' + n + ']').getBoundingClientRect().width);
  const t = (n) => { const b = document.querySelector('.pane-toggle[data-pane=' + n + ']'); const r = b.getBoundingClientRect();
    return {expanded: b.getAttribute('aria-expanded'), glyph: b.querySelector('.pane-glyph').classList.contains('flip') ? '‹' : '›', maskImg: getComputedStyle(b.querySelector('.pane-glyph')).maskImage, rail: b.querySelector('.pane-name').textContent, label: b.getAttribute('aria-label'), shown: getComputedStyle(b).display !== 'none' && r.width > 0, w: Math.round(r.width)}; };
  const key = Object.keys(localStorage).find((k) => k.startsWith('tsar.ws.'));
  const saved = key ? JSON.parse(localStorage.getItem(key)) : null;
  const ta = document.querySelector('.oc-panel textarea');
  const shown = (el) => !!el && getComputedStyle(el).display !== 'none' && el.getBoundingClientRect().height > 0;
  const seats = [...document.querySelectorAll('.team-card .seat-compact')], ids = [...document.querySelectorAll('.cc-ids .cc-chip')];
  const compact = {seats: seats.length, seatsShown: seats.filter(shown).length, roleChips: [...new Set(seats.map((s) => s.querySelector('.seat-chip.role').textContent))],
    roleChipIsBadge: seats.every((s) => s.querySelector('.seat-chip.role').textContent === s.closest('.team-card').querySelector('.team-role').textContent),     // the same role-table name the expanded card shows, whole
    modelChips: seats.filter((s) => !s.querySelectorAll('.seat-chip')[1]?.textContent).length, cardH: Math.round(document.querySelector('.team-card')?.getBoundingClientRect().height || 0),
    otherHidden: !shown(document.querySelector('.team-card .team-seat')), idsShown: ids.filter(shown).length, ids: ids.length,
    idLabelled: ids.every((c) => c.title && c.getAttribute('aria-label').startsWith(c.textContent + ': ')),
    ctl: [...document.querySelectorAll('.control-grid > .summary-card')].map((c) => [c.querySelector('.summary-kicker')?.textContent.slice(0, 12), shown(c.querySelector('.cc-compact')), Math.round(c.getBoundingClientRect().height)]),
    seatClipped: seats.filter((s) => s.closest('.team-card').scrollHeight > s.closest('.team-card').clientHeight + 1).length,     // the owner's walk 849275: nothing in a folded card is cut off
    kickerClipped: [...document.querySelectorAll('.control-grid > .summary-card .summary-kicker')].filter((k) => shown(k) && k.scrollWidth > k.clientWidth + 1).length,
    cardClipped: [...document.querySelectorAll('.control-grid > .summary-card:not(.tests-summary)')].filter((c) => c.scrollHeight > c.clientHeight + 1).length,
    toggleHit: ['left', 'center', 'right'].map((n) => { const b = document.querySelector('.pane-toggle[data-pane=' + n + ']'), r = b.getBoundingClientRect(), t = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2); return b.contains(t); }),     // a real click lands on the toggle, not the header over it
    sameNode: !!ta && ta === window.__ta,     // the very node typed into, not another textarea (qc_a 845643)
    tabsReachable: [...document.querySelectorAll('.signal-tab')].filter((b) => getComputedStyle(b).display !== 'none' && b.getBoundingClientRect().height > 0).length,
    labelsShown: shown(document.querySelector('.cc-labels')),
    labelPx: parseFloat(getComputedStyle(document.querySelector('.cc-labels')).fontSize),     // P39-8: the enlarged size really applies (a later .cc-compact rule once beat it)
    labelsSideClip:(() => { const c = document.querySelector('.signal-summary'); return !!c && c.scrollWidth > c.clientWidth + 1; })(),
    labelTops:[...document.querySelectorAll('.cc-labels > span')].map((l) => Math.round(l.getBoundingClientRect().top)),     // P39-8: one tab per line
    midWordBreak: [...document.querySelectorAll('.control-grid .summary-kicker')].filter((k) => { const n = k.firstChild; if (!shown(k) || n?.nodeType !== 3) return false;     // a word split over two lines has two client rects
      return (n.textContent.match(/\\S+/g) || []).some((w) => { const i = n.textContent.indexOf(w), r = document.createRange(); r.setStart(n, i); r.setEnd(n, i + w.length); return r.getClientRects().length > 1; }); }).length,
    headRot: getComputedStyle(document.querySelector('.team-pulse .overview-head')).writingMode};
  const gut = [...document.querySelectorAll('#cockpit > .gutter.v')].filter((g) => getComputedStyle(g).display !== 'none').length * 8, rootW = document.getElementById('cockpit').clientWidth;
  return {fill: Math.round(w('left') + w('center') + w('right') + gut - rootW), paneW: parseInt(document.querySelector('.region[data-region=center]').style.getPropertyValue('--pane-w'), 10) || 0, compact,w: [w('left'), w('center'), w('right')], t: {left: t('left'), center: t('center'), right: t('right')}, saved,
    key, narrow: document.body.classList.contains('narrow'), draft: ta ? ta.value : null, taLive: !!ta && ta.isConnected,
    taVisible: !!ta && getComputedStyle(ta).visibility !== 'hidden', sx: document.documentElement.scrollWidth <= innerWidth};
})()`);
const click = (n) => evaluate(`document.querySelector('.pane-toggle[data-pane=${n}]').click()`);
await send("Runtime.enable");
await send("Page.enable");
await send("Emulation.setFocusEmulationEnabled", {enabled: true});   // a headless target is never the focused page, so chip.focus()/blur() would fire no focus events without this
await send("Emulation.setDeviceMetricsOverride", {width: 2560, height: 1100, deviceScaleFactor: 1, mobile: false});
await send("Page.navigate", {url: base}); await sleep(1800);
await evaluate("Object.keys(localStorage).filter((k) => k.startsWith('tsar.ws.')).forEach((k) => localStorage.removeItem(k))");
await send("Page.reload", {ignoreCache: true}); await sleep(1800);
await ready();
const start = await look();
await evaluate("(() => { const ta = document.querySelector('.oc-panel textarea'); window.__ta = ta; ta.value = 'unsent draft'; ta.dispatchEvent(new Event('input', {bubbles: true})); })()");
await click("center"); await sleep(300);
const centerFolded = await look();
await click("left"); await click("right"); await sleep(300);
const allFolded = await look();
{   // the folded console, for a human eye (the owner's walk closes the visual): web/tests/screenshots/pane-fold-all.png, as test_nav_collapse writes its own
  const {mkdirSync, writeFileSync} = await import("node:fs"), {fileURLToPath} = await import("node:url");
  mkdirSync(fileURLToPath(new URL("./screenshots/", import.meta.url)), {recursive: true});
  const r = await send("Page.captureScreenshot", {format: "png", captureBeyondViewport: false});
  writeFileSync(fileURLToPath(new URL("./screenshots/pane-fold-all.png", import.meta.url)), Buffer.from(r.data, "base64"));
}
// Fable 848400 F1: a focused chip in the folded Control keeps its node and focus through a real incoming event ("tests" rewrites the grid whole), and the grid
// refreshes once focus leaves Control (qc_a 848897). F3: four test sections in the folded card scroll inside the 72px card instead of clipping.
const chipFocus = await evaluate(`(async () => {
  const {room} = await import("/web/room.js"), wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const chip = document.querySelector('.cc-ids .cc-chip'); if (!chip) return {noChip: true};
  chip.focus(); window.__chip = chip; room.emit("tests"); await wait(250);
  const kept = {same: document.activeElement === chip, connected: chip.isConnected};
  chip.blur(); await wait(250);
  return {...kept, refreshed: document.querySelector('.cc-ids .cc-chip') !== chip};
})()`);
const tests4 = await evaluate(`(async () => {
  const {room} = await import("/web/room.js"), wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const saved = room.state.tests; room.state.tests = ["a", "b", "c", "d"].map((s) => ({suite: s + ".x", section: s, label: s, ok: true, passed: 1, total: 1}));
  room.emit("tests"); await wait(250);
  const c = document.querySelector('.tests-summary .cc-compact'), card = document.querySelector('.tests-summary');
  const out = {pairs: c.querySelectorAll('.cc-pair').length, scrolls: c.scrollHeight > c.clientHeight, overflowY: getComputedStyle(c).overflowY, cardH: Math.round(card.getBoundingClientRect().height)};
  room.state.tests = saved; room.emit("tests"); await wait(100);
  return out;
})()`);
await click("center"); await click("left"); await click("right"); await sleep(300);
const back = await look();
let drag = 0, cancelled = {};
{   // Fable 847112 F1 and F3, real mouse and a cancelled pointer. With the Roster folded, a 100 px drag of the OC|Control gutter must move it ~100 px.
  await click("left"); await sleep(200);
  const centerW = () => evaluate("document.querySelector('.region[data-region=center]').getBoundingClientRect().width");
  const g = await evaluate("(() => { const r = document.querySelectorAll('.gutter.v')[1].getBoundingClientRect(); return {x: r.x + r.width / 2, y: r.y + r.height / 2}; })()");
  const before = await centerW();
  const mouse = (type, x, y) => send("Input.dispatchMouseEvent", {type, x, y, button: "left", buttons: type === "mouseReleased" ? 0 : 1, clickCount: 1});
  await mouse("mousePressed", g.x, g.y); await mouse("mouseMoved", g.x + 50, g.y); await mouse("mouseMoved", g.x + 100, g.y); await mouse("mouseReleased", g.x + 100, g.y);
  await sleep(300);
  drag = (await centerW()) - before;
  cancelled = await evaluate(`(() => { const g = document.querySelectorAll('.gutter.v')[1];
    g.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true, pointerId: 7, clientX: 10, clientY: 10}));
    const during = document.body.classList.contains('resizing');
    g.dispatchEvent(new PointerEvent('pointercancel', {bubbles: true, pointerId: 7}));
    return {during, after: document.body.classList.contains('resizing'), dragClass: g.classList.contains('drag')}; })()`);
  await click("left"); await sleep(200);
}
await click("right"); await sleep(400);
await send("Page.reload", {ignoreCache: true}); await sleep(1800);
await ready();
const reloaded = await look();
await send("Emulation.setDeviceMetricsOverride", {width: 900, height: 900, deviceScaleFactor: 1, mobile: false});
await sleep(500);
const narrow = await look();
await send("Emulation.setDeviceMetricsOverride", {width: 2560, height: 1100, deviceScaleFactor: 1, mobile: false});
await sleep(500);
await evaluate(`(() => { const k = Object.keys(localStorage).find((x) => x.startsWith('tsar.ws.')); const v = JSON.parse(localStorage.getItem(k)); v.collapsed = {left: 'yes', center: 1, right: null}; localStorage.setItem(k, JSON.stringify(v)); })()`);
await send("Page.reload", {ignoreCache: true}); await sleep(1800);
await ready();
const junk = await look();
const near = (a, b) => Math.abs(a - b) <= 2;
const checks = {
  // F1 (the gutter follows the pointer, not 1.6x it), F3 (a cancelled pointer unwinds), F5 (the chevron flips with the fold), F2 (a folded pane keeps a real width).
  // NOT reached by fixtures, UNPROVEN: F2's rebuild while the dashboard view is hidden, and F6 (the Steward window).
  // the open panes fill the row (a fold must not leave a blank strip: fr factors under 1 claim only a fraction of the space)
  openPanesFill: [start, centerFolded, allFolded, back].filter((x) => x !== allFolded).every((x) => Math.abs(x.fill) <= 2),
  foldedDragFollowsPointer: Math.abs(drag - 100) <= 4,
  cancelUnwinds: cancelled.during === true && cancelled.after === false && cancelled.dragClass === false,
  glyphFlips: start.t.left.glyph === "‹" && allFolded.t.left.glyph === "›" && start.t.right.glyph === "›" && allFolded.t.right.glyph === "‹" && start.t.center.glyph === "‹" && allFolded.t.center.glyph === "›",
  chevronIsTheSvg: ["left", "center", "right"].every((n) => start.t[n].maskImg.includes("img/chevron.svg")),
  foldedKeepsWidth: centerFolded.paneW >= 100 && allFolded.paneW >= 100,
  startOpen: start.t.left.expanded === "true" && start.t.center.expanded === "true" && start.t.right.expanded === "true" && start.t.left.shown && start.w.every((x) => x > 200),
  centerRail: centerFolded.w[1] === 28 && centerFolded.t.center.expanded === "false" && centerFolded.t.center.label === "Expand Orchestrator" && centerFolded.t.center.rail === "Orchestrator — Activity / Conversation" && centerFolded.saved.collapsed.center === true,
  draftKept: centerFolded.compact.sameNode && back.compact.sameNode && centerFolded.taLive && !centerFolded.taVisible && centerFolded.draft === "unsent draft" && back.taLive && back.taVisible && back.draft === "unsent draft",
  sideRails: allFolded.w[0] === 144 && allFolded.w[2] === 124 && allFolded.w[1] === 28,
  colsUntouched: JSON.stringify(allFolded.saved.cols) === JSON.stringify(start.saved?.cols ?? allFolded.saved.cols) && JSON.stringify(back.saved.cols) === JSON.stringify(allFolded.saved.cols),
  widthsRestored: back.w.every((x, i) => near(x, start.w[i])) && back.t.left.expanded === "true",
  persisted: reloaded.t.right.expanded === "false" && reloaded.w[2] === 124 && reloaded.t.left.expanded === "true",
  narrowKeepsTabs: narrow.narrow && !narrow.t.right.shown && narrow.saved.collapsed.right === true,
  junkReadsOpen: junk.t.left.expanded === "true" && junk.t.center.expanded === "true" && junk.t.right.expanded === "true",
  compactRoster: allFolded.compact.seats > 0 && allFolded.compact.seatsShown === allFolded.compact.seats && allFolded.compact.otherHidden && allFolded.compact.cardH === 64 && allFolded.compact.seatClipped === 0
    && allFolded.compact.roleChipIsBadge && allFolded.compact.roleChips.every((c) => !/^(Orch|Engi|Revw|QC_A|Vali)$/.test(c)) && allFolded.compact.modelChips === 0 && allFolded.compact.headRot === "vertical-rl",
  compactControl: allFolded.compact.ids > 0 && allFolded.compact.idsShown === allFolded.compact.ids && allFolded.compact.idLabelled
    && allFolded.compact.ctl.length >= 5 && allFolded.compact.ctl.every(([, , h]) => h === 72) && allFolded.compact.ctl.filter(([, on]) => on).length >= 4
    && allFolded.compact.kickerClipped === 0 && allFolded.compact.cardClipped === 0,
  togglesHitByRealClick: [start, centerFolded, allFolded, back].every((x) => x.compact.toggleHit.every(Boolean)),
  labelsOnePerLine: allFolded.compact.labelTops.length === 4 && new Set(allFolded.compact.labelTops).size === 4 && !allFolded.compact.labelsSideClip && allFolded.compact.labelPx >= 13 &&allFolded.compact.midWordBreak === 0,
  foldedTabsAreLabels: allFolded.compact.tabsReachable === 0 && allFolded.compact.labelsShown && start.compact.tabsReachable === 4 && !start.compact.labelsShown,
  expandedUnchanged: start.compact.seatsShown === 0 && start.compact.idsShown === 0 && !start.compact.otherHidden && back.compact.seatsShown === 0 && back.compact.idsShown === 0,
  focusedChipSurvivesRepaint: chipFocus.same === true && chipFocus.connected === true && chipFocus.refreshed === true,
  fourTestSectionsScroll: tests4.pairs === 4 && tests4.scrolls && tests4.overflowY === "auto" && tests4.cardH === 72,
  noSideScroll: [start, centerFolded, allFolded, back].every((x) => x.sx),
};
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });
const ok = Object.values(checks).every(Boolean) && !errors.length;
console.log(`${ok ? "PASS" : "FAIL"} pane fold :: ${JSON.stringify({checks, chipFocus, tests4, start, centerFolded, allFolded, back, reloaded, narrow, junk})}`);
if (errors.length) console.error(errors.join("\n"));
process.exitCode = ok ? 0 : 1;
