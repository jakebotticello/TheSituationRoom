// Project/Phase detail modals and the compatible build-item ledger reader.
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: progress modal browser test requires fixtures=1");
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
await send("Page.navigate", {url: base}); await sleep(2500);
const result = await send("Runtime.evaluate", {awaitPromise: true, returnByValue: true, expression: `(async () => {
  const waitFor = async (label, ready) => {
    const deadline = performance.now() + 5000;
    while (performance.now() < deadline) {
      const value = ready();
      if (value) return value;
      await new Promise((resolve) => setTimeout(resolve, 50));
    }
    throw new Error('Prerequisite failed: ' + label);
  };
  await waitFor('fixture project and phase ledger ready', () =>
    document.querySelector('#projectProgress .telemetry-heading > strong')
    && document.querySelector('#walk .progress-node'));
  const walk = await import('/web/panels/walk.js');
  const legacy = walk.buildItemsOf({id: 5, observations: ['Legacy acceptance']})[0];
  const rich = walk.buildItemsOf({id: 6, observations: [{name: 'Named build item', description: 'One technical line.', acceptance: 'Exact acceptance'}]})[0];
  const legacyShape = legacy.phase === 5 && legacy.name === 'Unnamed' && legacy.acceptance === 'Legacy acceptance' && legacy.legacy;
  const richShape = rich.phase === 6 && rich.name === 'Named build item' && rich.description === 'One technical line.' && rich.acceptance === 'Exact acceptance' && !rich.legacy;
  const noAliases = walk.buildItemsOf({id: 5, items: [{title: 'Unofficial', acceptance_test: 'No'}]}).length === 0;
  const synthetic = {phases: [{id: 5, observations: ['Accepted', 'Waiting']}], passed: [], observed: [
    {phase: 5, observation: 'Accepted'}, {phase: 5, observation: 'Stale acceptance'}]};
  const progress = walk.phaseProgress(synthetic, synthetic.phases[0]);
  const staleIgnored = progress.done === 1 && progress.items.length === 2 && progress.entries[0]?.observation === 'Accepted' && !progress.entries[1];
  const topLabel = /Build Items/.test(document.querySelector('#walk')?.textContent || '');
  const phaseLinksRemoved = !document.querySelector('#walk .progress-link');
  const doneNodes = document.querySelectorAll('#walk .progress-node.done').length;
  const everyDoneIsDiamond = doneNodes > 0 && document.querySelectorAll('#walk .progress-node.done.latest-done').length === doneNodes;
  // owner room:77526: fixture phase 2 has two unobserved items, and both show as pending (purple), none queued.
  const everyOpenPending = document.querySelectorAll('#walk .progress-node.active').length === 2 && !document.querySelector('#walk .progress-node.queued');
  const {api: phaseApi} = await import('/web/room.js'), originalGet = phaseApi.get;
  try {
  // P22-12: the Project card is a serpentine worm, vertical runs of 5 that reverse, joined by U-turns. Each case mounts a fresh
  // card of the real shape (width 210, height by content) over a ledger of \`count\` phases, the first \`passed\` of them passed.
  const projectCase = async (count, passed, observedPhase) => {
    const card = document.createElement('section'), handlers = new Map();
    card.className = 'telemetry-card project-progress';
    card.style.cssText = 'position:absolute;left:-9999px;top:0;width:210px';
    document.body.appendChild(card);
    const ledger = {phases: Array.from({length: count}, (_, i) => ({id: i + 1, name: 'P' + (i + 1), observations: ['Check']})),
      passed: Array.from({length: passed}, (_, i) => ({phase: i + 1})), observed: observedPhase ? [{phase: observedPhase, observation: 'Check'}] : []};
    phaseApi.get = async (path) => path === '/api/phases' ? ledger : originalGet(path);
    walk.mount(document.createElement('section'), {on: (kind, fn) => handlers.set(kind, fn)}, card);
    await new Promise((r) => setTimeout(r, 0));
    const shown = Math.min(count, 50), runCount = Math.ceil(shown / 5);
    const runs = [...card.querySelectorAll('.progress-run')], nodes = [...card.querySelectorAll('.progress-node')];
    const turns = [...card.querySelectorAll('.progress-turn')], box = (el) => el.getBoundingClientRect();
    const cardBox = box(card), head = box(card.querySelector('.telemetry-heading'));
    const foot = {top: cardBox.bottom - parseFloat(getComputedStyle(card).paddingBottom)};           // no footer: the body ends at the card's padding
    const parts = [...nodes, ...turns].map(box);
    const worm = parts.length ? {left: Math.min(...parts.map((b) => b.left)), right: Math.max(...parts.map((b) => b.right)),
      top: Math.min(...parts.map((b) => b.top)), bottom: Math.max(...parts.map((b) => b.bottom))} : null;
    const runNodes = runs.map((run) => [...run.querySelectorAll('.progress-node')]);
    const result = {
      count, runs: runs.length === runCount && runNodes.every((r, i) => r.length === (i < runCount - 1 || shown % 5 === 0 ? 5 : shown % 5)),
      order: nodes.length === shown && nodes.every((n, i) => n.title === 'P' + (i + 1)),
      up: runs.every((run, i) => run.classList.contains('up') === (i % 2 === 1))
        && runNodes.every((r, i) => r.length < 2 || (i % 2 ? box(r[0]).top > box(r[r.length - 1]).top : box(r[0]).top < box(r[r.length - 1]).top)),
      turns: turns.length === Math.max(0, runCount - 1) && turns.every((t, i) => t.classList.contains(i % 2 ? 'top' : 'bottom')
        && (t.classList.contains('unlit') ? getComputedStyle(t).visibility === 'visible' && getComputedStyle(t).borderLeftColor === 'rgba(150, 156, 166, 0.45)' : getComputedStyle(t).visibility === 'visible' && getComputedStyle(t).borderTopLeftRadius + getComputedStyle(t).borderBottomLeftRadius !== '0px0px')),
      joined: turns.every((t, i) => { const a = runNodes[i][runNodes[i].length - 1], b = runNodes[i + 1][0];
        const mid = (el, side) => (box(el)[side] + box(el)[side === 'left' ? 'right' : 'bottom']) / 2;     // a latest-done diamond is rotated: compare centers
        return Math.abs(mid(a, 'top') - mid(b, 'top')) <= 1 && Math.abs(box(t).left - mid(a, 'left')) <= 1.5 && Math.abs(box(t).right - mid(b, 'left')) <= 1.5; }),
      heading: card.querySelector('.telemetry-heading > strong')?.textContent === passed + ' of ' + count + (count === 1 ? ' phase' : ' phases'),
      footer: !card.querySelector('.progress-gauge > b'),
      states: card.querySelectorAll('.progress-node.done').length === Math.min(passed, shown) && nodes.every((n) => /\\b(done|active|queued)\\b/.test(n.className)),
      centered: !worm || (Math.abs((worm.left + worm.right) / 2 - (cardBox.left + cardBox.right) / 2) <= 1.5
        && Math.abs((worm.top + worm.bottom) / 2 - (head.bottom + foot.top) / 2) <= 3),
      clear: !worm || (worm.top >= head.bottom - 0.5 && worm.bottom <= foot.top + 0.5 && worm.left >= cardBox.left && worm.right <= cardBox.right),
    };
    phaseApi.get = originalGet;
    card.remove();
    return {name: result.count, ...result};
  };
  const projectCases = [];
  for (const [count, passed, observed] of [[0, 0], [1, 1], [5, 3], [6, 6], [11, 6, 9], [22, 20], [50, 25], [51, 40]]) projectCases.push(await projectCase(count, passed, observed));
  const projectWorm = projectCases.every(({name, count, ...checks}) => Object.values(checks).every(Boolean));
  const scratchProject = document.createElement('section'), handlers = new Map();
  scratchProject.className = 'telemetry-card project-progress';
  scratchProject.style.cssText = 'position:absolute;left:-9999px;width:210px';
  document.body.appendChild(scratchProject);
  let phaseLedger = {phases: Array.from({length: 11}, (_, i) => ({id: i + 1, name: 'P' + (i + 1), observations: ['Check']})), passed: Array.from({length: 6}, (_, i) => ({phase: i + 1})), observed: [{phase: 9, observation: 'Check'}]};
  phaseApi.get = async (path) => path === '/api/phases' ? phaseLedger : originalGet(path);
  walk.mount(document.createElement('section'), {on: (kind, fn) => handlers.set(kind, fn)}, scratchProject);
  await new Promise((r) => setTimeout(r, 0));
  const observedLaterActive = scratchProject.querySelector('.progress-node[title="P9"]')?.classList.contains('active');
  // Unpassed phases stay queued: their links and the turn into them are hidden until lit. P5 -> P6 is lit (P6 is in progress); P10 -> P11 is not.
  phaseLedger = {...phaseLedger, passed: phaseLedger.passed.slice(0, 5)};
  await handlers.get('phases')();
  const turnsNow = scratchProject.querySelectorAll('.progress-turn');
  const queuedTurn = turnsNow[1], firstTurnLit = turnsNow[0]?.classList.contains('active') && getComputedStyle(turnsNow[0]).visibility === 'visible';
  // owner room:658483: phases listed but not yet joined draw a visible gray connector, never a hidden one.
  const GRAY = 'rgba(150, 156, 166, 0.45)';
  const queuedTurnGray = firstTurnLit && queuedTurn?.classList.contains('unlit') && getComputedStyle(queuedTurn).visibility === 'visible'
    && getComputedStyle(queuedTurn).borderLeftColor === GRAY;
  const queuedLinksGray = [...scratchProject.querySelectorAll('.progress-run:nth-child(2) .progress-link')].every((link) =>
    link.classList.contains('unlit') && getComputedStyle(link).visibility === 'visible' && getComputedStyle(link).backgroundColor === GRAY);
  phaseApi.get = originalGet;
  scratchProject.remove();
  document.querySelector('#projectProgress').click();
  const modal = await waitFor('Project modal, body, Back and phase rows', () => {
    const node = document.querySelector('.progress-modal:not([hidden])');
    return node?.querySelector('.progress-modal-body')
      && node.querySelector('.progress-modal-back') && node.querySelector('.project-phase-row') && node;
  });
  const projectOpen = !!modal && !modal.hidden && modal.querySelectorAll('.project-phase-row').length > 0;
  const projectFormat = /^Phase 1 - .+ -/.test(modal?.querySelector('.project-phase-row h3')?.textContent?.trim() || '');
  // owner room:52532: Project -> a phase -> Back returns to the Project list at the scroll they left it.
  const body = modal?.querySelector('.progress-modal-body'), back = modal?.querySelector('.progress-modal-back');
  const backHiddenOnProject = !!back && back.hidden;
  body.style.height = '40px'; body.scrollTop = 25; const savedScroll = body.scrollTop;
  modal.querySelector('.project-phase-row:last-child').click();
  const backShownOnPhase = !back.hidden && modal.querySelectorAll('.phase-build-item').length > 0;
  back.click();
  const backReturns = back.hidden && modal.querySelectorAll('.project-phase-row').length > 0 && savedScroll > 0 && body.scrollTop === savedScroll;
  body.style.height = '';
  modal?.querySelector('.progress-modal-close')?.click();
  document.querySelector('#walk')?.click(); await new Promise((r) => setTimeout(r, 30));
  const phaseOpen = !!modal && !modal.hidden && modal.querySelectorAll('.phase-build-item').length > 0;
  const noBackFromGauge = back.hidden;
  const phaseFields = !!modal?.querySelector('.phase-build-item header') && !!modal?.querySelector('.phase-build-item h3')
    && !!modal?.querySelector('.build-item-description') && !!modal?.querySelector('.acceptance-test');
  // A DB revision/status SSE event makes the tracker refetch /api/phases without a reload.
  const {room, api} = await import('/web/room.js'), asked = [], priorGet = api.get, priorStream = room.stream;
  class FakeEventSource { constructor() { this.l = new Map(); } addEventListener(t, f) { this.l.set(t, f); } close() {} }
  try {
    room.stream = () => new FakeEventSource(); room.openSse();
    api.get = async (p) => { asked.push(p); return priorGet(p); };
    room.es.l.get('phases')({data: JSON.stringify({version: 2, cursor: 20, export: {status: 'error'}})});
    await new Promise((r) => setTimeout(r, 50));
  } finally { api.get = priorGet; room.stream = priorStream; }
  const phasesLive = asked.includes('/api/phases');
  // Recorded times render on the page's zone clock, labelled with it: a January and a July entry, and no time where none was recorded. The
  // oracle holds the two zones a machine runs on (New York, UTC); any other zone leaves timesNY false by name.
  const zoneName = document.querySelector('meta[name="room-zone"]')?.content || 'UTC';
  const [zl, zWinter, zSummer] = {'America/New_York': ['ET', '12:30', '12:05'], UTC: ['UTC', '17:30', '16:05']}[zoneName] || [null];
  const timeLedger = {phases: [{id: 1, name: 'Times', observations: ['Seen', 'Parked', 'Waiting', 'Seen untimed']}, {id: 2, name: 'Passed with a deferral', observations: ['Parked in a passed phase']}],
    passed: [{phase: 2}], observed: [
      {phase: 1, observation: 'Seen', at: '2026-01-15T17:30:00Z', by: 'orch', evidence: 'ok'},
      {phase: 1, observation: 'Parked', at: '2026-07-04T16:05:00Z', by: 'orch', evidence: 'later', deferred: true},
      {phase: 1, observation: 'Seen untimed', by: 'orch', evidence: 'ok'},
      {phase: 2, observation: 'Parked in a passed phase', by: 'orch', evidence: 'later', deferred: true}]};
  const timeCard = document.createElement('section'), timeGet = api.get;
  api.get = async (path) => path === '/api/phases' ? timeLedger : timeGet(path);
  const timeWalk = walk.mount(timeCard, {on() {}}, null);
  await new Promise((r) => setTimeout(r, 0));
  const timeModals = () => [...document.querySelectorAll('.progress-modal')].at(-1);
  const itemTexts = (id, sel) => { timeWalk.openPhase(id); return [...timeModals().querySelectorAll('.phase-build-item')].map((a) => a.querySelector(sel)?.textContent.trim() ?? ''); };
  const labels = itemTexts(1, 'header em'), evidence = itemTexts(1, '.phase-evidence span');
  const bare = itemTexts(2, 'header em');
  api.get = timeGet;
  const timesNY = zl !== null && labels[0] === 'Completed · 01/15/26 ' + zWinter + ' ' + zl && labels[1] === 'Deferred · 07/04/26 ' + zSummer + ' ' + zl
    && evidence[0] === 'Evidence · 01/15/26 ' + zWinter + ' ' + zl + ' · orch' && evidence[1] === 'Deferred · 07/04/26 ' + zSummer + ' ' + zl + ' · orch';
  const timesBare = labels[2] === 'Pending' && labels[3] === 'Completed' && evidence[3] === 'Evidence · no time · orch' && bare[0] === 'Deferred';   // a pass never repaints a deferred item as completed (orch#246)
  const stage = document.createElement('div');
  stage.style.cssText = 'position:absolute;left:16px;top:16px;z-index:10000;display:grid;gap:12px;padding:16px;background:#07101f';
  document.body.appendChild(stage);
  const phaseGeometry = [];
  const phaseGet = api.get;
  try {
    for (const [name, count, width] of [['one', 1, 230], ['two', 2, 230], ['three', 3, 230], ['many', 12, 230], ['narrow', 12, 140]]) {
      const card = document.createElement('section');
      card.className = 'telemetry-card phase-progress';
      card.style.cssText = 'display:block;width:' + width + 'px';
      stage.appendChild(card);
      const observations = Array.from({length: count}, (_, i) => ({name: 'Item ' + (i + 1), acceptance: 'Check ' + (i + 1)}));
      const ledger = {phases: [{id: 1, name: 'Spacing fixture', observations}], passed: [],
        observed: observations.slice(0, Math.ceil(count / 2)).map((item) => ({phase: 1, observation: item.acceptance}))};
      api.get = async (path) => path === '/api/phases' ? ledger : phaseGet(path);
      walk.mount(card, {on() {}}, null);
      await new Promise((r) => setTimeout(r, 0));
      const nodes = [...card.querySelectorAll('.progress-node')];
      const rows = new Map();
      for (const node of nodes) {
        const row = rows.get(node.offsetTop) || [];
        row.push(node); rows.set(node.offsetTop, row);
      }
      const track = card.querySelector('.progress-track');
      const centered = [...rows.values()].every((row) => {
        const first = row[0], last = row[row.length - 1];
        return Math.abs((first.offsetLeft + last.offsetLeft + last.offsetWidth) / 2 - (track.offsetLeft + track.clientWidth / 2)) <= 1;
      });
      const fixedGap = [...rows.values()].every((row) => row.slice(1).every((node, i) =>
        node.offsetLeft - row[i].offsetLeft - row[i].offsetWidth === 36));
      const boxes = nodes.map((node) => node.getBoundingClientRect());
      const nonOverlap = boxes.every((a, i) => boxes.slice(i + 1).every((b) =>
        a.right <= b.left || b.right <= a.left || a.bottom <= b.top || b.bottom <= a.top));
      const cardBox = card.getBoundingClientRect(), countBox = card.querySelector('.progress-gauge > b').getBoundingClientRect();
      const contained = boxes.every((box) => box.left >= cardBox.left && box.right <= cardBox.right
        && box.top >= cardBox.top && box.bottom <= cardBox.bottom)
        && countBox.top > Math.max(...boxes.map((box) => box.bottom)) && countBox.bottom <= cardBox.bottom
        && countBox.left >= cardBox.left && countBox.right <= cardBox.right;
      const statesRetained = nodes.length === count && nodes.every((node, i) => node.title === 'Check ' + (i + 1)
        && node.classList.contains(i < Math.ceil(count / 2) ? 'done' : 'active')
        && node.classList.contains('latest-done') === (i < Math.ceil(count / 2)))
        && !card.querySelector('.progress-link') && card.querySelector('.progress-gauge > b').textContent === Math.ceil(count / 2) + ' of ' + count + ' Build Items';
      phaseGeometry.push({name, centered, fixedGap, nonOverlap, contained, statesRetained,
        wraps: count <= 3 ? rows.size === 1 : rows.size > 1,
        clip: {x: cardBox.x, y: cardBox.y, width: cardBox.width, height: cardBox.height, scale: 1}});
    }
  } finally { api.get = phaseGet; }
  const phaseSpacing = phaseGeometry.every(({clip, name, ...checks}) => Object.values(checks).every(Boolean));
  return {projectCases, checks: {legacyShape, richShape, noAliases, staleIgnored, topLabel, phaseLinksRemoved, everyDoneIsDiamond, everyOpenPending, projectWorm, observedLaterActive, queuedLinksGray, queuedTurnGray, projectOpen, projectFormat, backHiddenOnProject, backShownOnPhase, backReturns, phaseOpen, noBackFromGauge, phaseFields, phasesLive, timesNY, timesBare, phaseSpacing}, phaseGeometry};
  } finally { phaseApi.get = originalGet; }
})()`});
if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
const got = result.result.value;
if (process.argv[4]) {
  const fs = await import('node:fs/promises');
  for (const item of got.phaseGeometry.filter((item) => item.name !== 'two')) {
    const shot = await send('Page.captureScreenshot', {format: 'png', captureBeyondViewport: true, clip: item.clip});
    const out = process.argv[4] + '_' + item.name + '.png';
    await fs.writeFile(out, Buffer.from(shot.data, 'base64'));
    console.log('wrote ' + out);
  }
}
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });
const ok = Object.values(got?.checks || {}).every(Boolean) && !logs.length;
console.log(`${ok ? "PASS" : "FAIL"} Project/Phase modals and build-item ledger shapes :: ${JSON.stringify(got)}`);
if (logs.length) console.error(logs.join("\n"));
process.exitCode = ok ? 0 : 1;
