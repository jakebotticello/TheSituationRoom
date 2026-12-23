// test_cockpit_v2.mjs — cockpit v2 (p7 §14.1) on FIXTURES: fit at three widths, the three regions, role
// tiles, the center's OC binding (oc `_228`), stream families, the roster merge, workspaces per key.
// Run: node web/tests/test_cockpit_v2.mjs [url] [cdp-port]   (headless Chrome first; see web/tools/shot.mjs)
// Records its result on the test board as web.cockpit_v2 (web/tools/testboard.mjs).
import {record} from "../tools/testboard.mjs";
import {CDP_PORT} from "./cdp_port.mjs";
// Every assertion counts DOM ELEMENTS or calls the page's own exported functions (tsar_Project_Canon §0.1).
// 🔴 Aborts unless every URL it opens carries fixtures=1: nothing here may POST to the live daemon.
const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", port = process.argv[3] || CDP_PORT;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let fails = 0, checks = 0;
const check = (name, ok, got) => { console.log(`${ok ? "PASS" : "FAIL"} ${name}${got !== undefined ? " :: " + JSON.stringify(got) : ""}`); checks++; if (!ok) fails++; };

async function open(url, w, h) {
  if (!/[?&]fixtures=1\b/.test(url)) { console.error("ABORT: not a fixtures URL: " + url); process.exit(2); }
  const t = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
  const ws = new WebSocket(t.webSocketDebuggerUrl);
  let id = 0; const pending = new Map(); const logs = [];
  ws.addEventListener("message", (m) => { const msg = JSON.parse(m.data);
    if (msg.id && pending.has(msg.id)) { const {res, rej} = pending.get(msg.id); pending.delete(msg.id); msg.error ? rej(new Error(msg.error.message)) : res(msg.result); }
    if (msg.method === "Runtime.exceptionThrown") logs.push("EXCEPTION " + (msg.params.exceptionDetails.exception?.description || msg.params.exceptionDetails.text));
    if (msg.method === "Runtime.consoleAPICalled" && msg.params.type === "error") logs.push("console.error " + msg.params.args.map((a) => a.value ?? a.description).join(" ")); });
  await new Promise((r) => ws.addEventListener("open", r));
  const send = (method, params = {}) => new Promise((res, rej) => { const i = ++id; pending.set(i, {res, rej}); ws.send(JSON.stringify({id: i, method, params})); });
  await send("Runtime.enable");
  // The viewport AND the screen: the workspace key reads `screen`, so a monitor is part of what is emulated.
  await send("Emulation.setDeviceMetricsOverride", {width: w, height: h, deviceScaleFactor: 1, mobile: false, screenWidth: w, screenHeight: h});
  await send("Page.navigate", {url});
  await sleep(4500);
  const ev = async (expr) => { const r = await send("Runtime.evaluate", {expression: expr, returnByValue: true, awaitPromise: true});
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text); return r.result.value; };
  const resize = async (nextWidth, nextHeight) => {
    await send("Emulation.setDeviceMetricsOverride", {width: nextWidth, height: nextHeight, deviceScaleFactor: 1, mobile: false,
      screenWidth: w, screenHeight: h});
    await sleep(150);
  };
  const close = async () => { await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`); ws.close(); };
  return {ev, resize, logs, close};
}

// What fits: the page never scrolls sideways, and no panel's box ends past the window's right edge.
const FIT = `(() => ({inner: innerWidth, docScroll: document.documentElement.scrollWidth, bodyScroll: document.body.scrollWidth,
  widest: Math.max(...[...document.querySelectorAll('.panel')].filter((p) => p.offsetParent).map((p) => Math.round(p.getBoundingClientRect().right))),
  regions: [...document.querySelectorAll('.region')].map((r) => ({name: r.dataset.region, w: Math.round(r.getBoundingClientRect().width), shown: !!r.offsetParent})),
  narrow: document.body.classList.contains('narrow')}))()`;

// Workspaces persist by design (a pin, sizes, colours), so a previous run's pin would bind this run's
// center. Start from none: the headless profile is shared by every tab.
{
  const p = await open(base, 1920, 1080);
  const n = await p.ev(`(() => { const ks = Object.keys(localStorage).filter((k) => k.startsWith("tsar.ws.")); ks.forEach((k) => localStorage.removeItem(k)); localStorage.removeItem('tsar.cockpit.view'); return ks.length; })()`);
  console.log(`  cleared ${n} saved workspace(s) from earlier runs`);
  await p.close();
}

for (const [w, h] of [[3840, 1080], [1920, 1080]]) {
  const p = await open(base, w, h);
  const f = await p.ev(FIT);
  check(`${w}x${h}: no horizontal scroll, every panel inside the window`, f.docScroll <= f.inner && f.bodyScroll <= f.inner && f.widest <= f.inner + 1, f);
  check(`${w}x${h}: three regions, all shown, each wider than 200px, not narrow mode`,
        f.regions.length === 3 && f.regions.every((r) => r.shown && r.w > 200) && !f.narrow, f.regions);
  if (p.logs.length) { console.log(p.logs.join("\n")); fails++; }
  await p.close();
}
{
  const p = await open(base, 821, 581);
  const f = await p.ev(FIT);
  check("821x581: narrow mode, exactly one region shown, tabs visible, no horizontal scroll",
        f.narrow && f.regions.filter((r) => r.shown).length === 1 && f.docScroll <= f.inner
        && (await p.ev(`!!document.getElementById('regionTabs').offsetParent`)), f);
  const shown = await p.ev(`(() => { document.querySelector('#regionTabs [data-region=right]').click(); return [...document.querySelectorAll('.region')].filter((r) => r.offsetParent).map((r) => r.dataset.region); })()`);
  check("821x581: the Console tab shows the right region and only it", shown.length === 1 && shown[0] === "right", shown);
  if (p.logs.length) { console.log(p.logs.join("\n")); fails++; }
  await p.close();
}

// The dashboard roster uses one card per window and keeps three columns at the owner's monitor sizes.
for (const [w, h] of [[3856, 1048], [2688, 722]]) {
  const q = await open(base, w, h);
  const roles = await q.ev(`(async () => { const {room} = await import('/web/room.js');
    const prior = structuredClone(room.state.roster), arc = room.arc;
    room.state.roster = Array.from({length: 15}, (_, i) => ({arc, instance: 'seat' + i,
      chair: 'seat' + i, session_id: 'test-seat-' + i, role: i < 8 ? 'ENG' : i < 12 ? 'REV' : 'QCA',
      seat: i < 8 ? 'CC' : 'CX', vendor: i < 8 ? 'claude' : 'codex', declared: true,
      origin: 'room', presence: 'room', activity: i % 3 ? 'busy' : 'idle', task: {text: 'Current task ' + i}}));
    room.emit('roster', room.state.roster); await new Promise((z) => setTimeout(z, 180));
    const grid = document.querySelector('.team-grid');
    const cards = [...grid.querySelectorAll('.team-card')].map((t) => ({
      name: t.querySelector('.team-name strong')?.textContent, role: t.querySelector('.team-role')?.textContent,
      state: t.querySelector('.state-label')?.textContent, task: !!t.querySelector('.team-task'),
      x: Math.round(t.getBoundingClientRect().x)}));
    room.state.roster = prior; room.emit('roster', prior); return {cards}; })()`);
  // orch#82: cards sit at most three across, two or one when the pane is narrow; no card carries a task.
  check(`${w}x${h}: 15 windows are one Roster card each with role, name and state, at most three across`,
    roles.cards.length === 15 && new Set(roles.cards.map((r) => r.x)).size <= 3
      && roles.cards.every((r) => /^seat\d+$/.test(r.name) && r.role && /^(busy|idle)/.test(r.state) && !r.task), roles);
  const dash = await q.ev(`(() => { const top = document.getElementById('top').getBoundingClientRect();
    const ribbon = [...document.querySelectorAll('.status-ribbon > :not([hidden])')].map((x) => x.id);
    const right = document.querySelector('.region[data-region=right]').getBoundingClientRect();
    const panels = [...document.querySelectorAll('.control-overview .summary-card')].map((x) => {
      const r = x.getBoundingClientRect(); return {id: x.dataset.panel, h: Math.round(r.height), top: r.top, bottom: r.bottom}; });
    const grid = document.querySelector('.control-overview .control-grid');
    const before = grid.scrollTop; grid.scrollTop = before + 1; const advances = grid.scrollTop > before; grid.scrollTop = before;       // a clipped container cannot advance
    const scroll = {scrollTop: before, scrollHeight: grid.scrollHeight, clientHeight: grid.clientHeight, top: grid.getBoundingClientRect().top,
      overflowY: getComputedStyle(grid).overflowY, advances};
    const askStat = Number.parseInt(document.querySelector('.desk-card .telemetry-heading strong')?.textContent, 10);
    const deskAsk = document.querySelectorAll('.control-overview .decision-summary').length;      // the Control grid no longer carries a Decision Desk card
    const agentStat = Number.parseInt(document.querySelector('.agents-card .telemetry-heading strong')?.textContent, 10);
    const rosterCount = document.querySelectorAll('.team-grid .team-card').length;
    return {top: Math.round(top.height), ribbon, askStat, deskAsk, agentStat, rosterCount,
      statCount: document.querySelectorAll('#stats .telemetry-card').length,
      right: {top: right.top, bottom: right.bottom}, panels, scroll}; })()`);
  check(`${w}x${h}: top line has Project, Phase, Build and three room metrics`,
    dash.top <= 190 && ['projectProgress', 'walk', 'buildTelemetry', 'stats'].every((id) => dash.ribbon.includes(id))
      && dash.statCount === 3, dash);
  check(`${w}x${h}: the top row's Decision Desk card shows a count and the Control grid has none`,
    Number.isFinite(dash.askStat) && dash.deskAsk === 0, {stat: dash.askStat, controlDeskCards: dash.deskAsk});
  check(`${w}x${h}: Agents count equals the dashboard Roster count`,
    Number.isFinite(dash.agentStat) && dash.agentStat === dash.rosterCount, {stat: dash.agentStat, roster: dash.rosterCount});
  check(`${w}x${h}: six Control cards are visible and contained in the dashboard or its scroll area`,
    dash.panels.length === 6 && dash.panels.every((x) => x.h >= 48 && x.top >= dash.right.top - 1)
      // fits the pane: all six end inside it. Too tall for the pane (the shipped fixed-row grid, orch#54): .control-grid scrolls and every card sits in its scroll area.
      && (dash.panels.every((x) => x.bottom <= dash.right.bottom + 1)
        || (dash.scroll.scrollHeight > dash.scroll.clientHeight && /^(auto|scroll)$/.test(dash.scroll.overflowY) && dash.scroll.advances
          && dash.panels.every((x) => x.bottom - dash.scroll.top + dash.scroll.scrollTop <= dash.scroll.scrollHeight + 1))), {panels: dash.panels, scroll: dash.scroll, right: dash.right});
  if (q.logs.length) { console.log(q.logs.join("\n")); fails++; }
  await q.close();
}

// Workroom still has role cards. When many roles compress their rows, the selected tab stays legible.
{
  const q = await open(base, 2688, 722);
  const short = await q.ev(`(async () => { const {room} = await import('/web/room.js'); const prior = structuredClone(room.state.roster), arc = room.arc;
    document.querySelector('[data-go="workroom"]').click();
    room.state.roster = Array.from({length: 20}, (_, i) => ({arc, instance: 'tiny' + i, chair: 'tiny' + i,
      session_id: 'test-tiny-' + i, role: 'R' + i, seat: 'CX', vendor: 'codex', origin: 'room',
      declared: true, presence: 'room', activity: 'busy', task: {text: 'Task ' + i}}));
    room.emit('roster', room.state.roster); await new Promise((z) => setTimeout(z, 180));
    const grid = document.getElementById('workroomTiles');
    const view = grid.closest('.view');
    const cards = [...grid.querySelectorAll('section.tile')].map((t) => ({
      id: t.querySelector('.seat-line strong')?.textContent, state: t.querySelector('.seat-state')?.textContent,
      task: t.querySelector('.seat-task')?.textContent, clip: t.scrollWidth - t.clientWidth,
      body: Math.round(t.querySelector('.body')?.getBoundingClientRect().height || 0)}));
    const scrolls = view.scrollHeight > view.clientHeight;
    room.state.roster = prior; room.emit('roster', prior);
    document.querySelector('[data-go="dashboard"]').click(); return {cards, scrolls}; })()`);
  check("twenty Workroom roles each keep their seat's summary and a readable feed, unclipped, and the page scrolls",
    short.scrolls && short.cards.length === 20 && short.cards.every((t) => t.body >= 200 && t.clip === 0
      && t.state === 'busy' && t.task === `Task ${t.id.slice(4)}`), short);
  if (q.logs.length) { console.log(q.logs.join("\n")); fails++; }
  await q.close();
}

// ---- the rest at 1920 ----
const p = await open(base, 1920, 1080);
const center = await p.ev(`(() => { const c = document.querySelector('.region[data-region=center] section[data-panel=center]');
  return {tabs: [...c?.querySelectorAll(':scope > header .center-tabs button') || []].map((b) => b.textContent).join('|'), h2: !!c?.querySelector('h2'),
          sub: !!c?.querySelector('.sub'), why: c?.querySelector('select[data-chair]')?.title, say: !!c?.querySelector('[data-say]:not([hidden])'),
          lines: c?.querySelectorAll('.tx .ln').length}; })()`);
check("center: its header is the Orchestrator | Huddle tabs; it binds the arc's one OC and shows the owner's message box",
      center.tabs === "Orchestrator|Huddle" && !center.h2 && !center.sub && /the one OC seat on/.test(center.why) && center.say, center);

const team = await p.ev(`[...document.querySelectorAll('.team-pulse .team-card')].map((t) => ({role: t.querySelector('.team-role')?.textContent,
  name: t.querySelector('.team-name strong')?.textContent, meter: !!t.querySelector('.team-context .mini-headroom'),
  state: t.querySelector('.state-label')?.textContent}))`);
check("dashboard Roster: each active window has role, name, state and its context meter in its own card",
      team.length >= 3 && team.every((t) => t.role && t.name && t.state && t.meter), team);

const tiles = await p.ev(`[...document.querySelectorAll('#workroomTiles section.tile')].map((t) => ({role: t.dataset.role,
  seat: t.dataset.seat, label: t.getAttribute('aria-label'), pop: t.querySelector('a.pop')?.getAttribute('href') || "",
  tabs: [...t.querySelectorAll('.seat-tab')].map((b) => { const [id, state, task] = b.title.split(' · '); return {id, state, task}; }),
  hasSay: !!t.querySelector('[data-say]:not([hidden])'), sayPainted: t.querySelector('[data-say]')?.getBoundingClientRect().height > 0,
  picker: !!t.querySelector('.toolbar:not([hidden])'), pickerPainted: t.querySelector('.toolbar')?.getBoundingClientRect().height > 0}))`);
check("Workroom: active fixture seats remain grouped by role with an informative tab per seat",
      tiles.length === 2 && tiles.reduce((n, t) => n + t.tabs.length, 0) === 3
      && tiles.every((t) => t.label === `${t.role} role seats` && t.tabs.every((x) => x.id && /^(busy|idle)$/.test(x.state) && x.task)), tiles);

const readable = await p.ev(`(async () => { const {room} = await import('/web/room.js');
  const prior = structuredClone(room.state.roster), arc = room.arc;
  room.state.roster = prior.map((r) => r.instance === "c1" ? {...r, hidden: true} : r.instance === "eng_cc1" ?
    {...r, role: "ENG", label: "Engineer + Desk", task: {text: "Land the readable room", source: "board", key: "oc#5", at: "2026-09-23T21:47:00Z"}} : r)
    .concat([{arc, instance: "cxv", seat: "CX", role: "REVIEW", label: "Codex seat", origin: "relay", presence: "relay", state: "vacant", activity: "idle",
      last_active_at: "2026-09-23T21:30:00-04:00", task: {text: "Make every seat readable", source: "board", key: "oc#6", at: "2026-09-23T21:49:00Z"}}]);
  room.emit("roster", room.state.roster); await new Promise((z) => setTimeout(z, 100));
  const tabs = [...document.querySelectorAll('.seat-tab')].map((b) => { const [id, state, task] = b.title.split(' · '); return {id, state, task}; });
  const out = {hiddenGone: !tabs.some((x) => x.id === 'c1'), tabs,
    showAll: document.querySelector('[data-show-all]').textContent, roles: [...document.querySelectorAll('#workroomTiles section.tile')].map((t) => t.dataset.role)};
  room.state.roster = prior; room.emit("roster", prior); await new Promise((z) => setTimeout(z, 100)); return out; })()`);
check("tiles: hidden test chairs disappear while role tabs show chair id, idle timestamp and current task",
      readable.hiddenGone && readable.roles.includes("ENG") && readable.roles.includes("REVIEW")
      && readable.tabs.some((x) => x.id === 'eng_cc1' && x.state === 'busy' && x.task === 'Land the readable room')
      && readable.tabs.some((x) => x.id === 'cxv' && /^idle since \d{2}:\d{2}$/.test(x.state) && x.task === 'Make every seat readable'), readable);

const showAll = await p.ev(`(async () => { const b = document.querySelector('[data-show-all]'); b.click(); await new Promise((z) => setTimeout(z, 80));
  const shown = [...document.querySelectorAll('.seat-tab')].map((x) => { const [id, state, task] = x.title.split(' · '); return {id, state, task}; });
  b.click(); return {shown, label: b.textContent}; })()`);
check("tiles: show all never resurrects a vacant chair and toggles back to the active-room default",
      !showAll.shown.some((x) => x.id === "c1" && x.state === "vacant") && showAll.label === "show all", showAll);

const scales = await p.ev(`(async () => { const feed = document.getElementById('feedScale'); feed.value = '1.25';
  feed.dispatchEvent(new Event('change')); await new Promise((z) => setTimeout(z, 320));
  const {room} = await import('/web/room.js'), L = await import('/web/layout.js');
  const out = {css: getComputedStyle(document.documentElement).getPropertyValue('--feed-scale').trim(),
    saved: L.loadWorkspace(L.workspaceKey(room.arc)).ui.feed};
  feed.value = '1'; feed.dispatchEvent(new Event('change')); await new Promise((z) => setTimeout(z, 320)); return out; })()`);
check("font controls apply immediately and persist in this arc/monitor workspace", scales.css === "1.25" && scales.saved === 1.25, scales);

// ---- Phase 3 row 1, "appears in the cockpit": the Codex chair's tile, from what Codex actually sent ----
// cx2's log is cxc's recorded wire replayed through room.codex.room_events (web/fixtures_codex.js).
await sleep(1500);
const cx2 = await p.ev(`(() => { const t = [...document.querySelectorAll('#workroomTiles section.tile')].find((t) => t.querySelector('h2').textContent === "CX");
  if (!t) return "no CX tile";
  const ln = [...t.querySelectorAll('.tx .ln.ev')];
  return {sid: t.querySelector('[data-sid]').textContent, err: !!t.querySelector('.err'), n: ln.length,
          agent: ln.filter((l) => l.classList.contains('assistant')).map((l) => { const body = l.cloneNode(true); body.querySelector('.t')?.remove(); return body.textContent.trim(); }),
          user: ln.filter((l) => l.classList.contains('user')).length,
          tools: ln.filter((l) => l.classList.contains('tool')).map((l) => l.querySelector('.line').textContent),
          turns: ln.filter((l) => l.classList.contains('sys')).length}; })()`);
check("Workroom CX tile renders Codex room events without a transcript or vendor branch",
      typeof cx2 === "object" && /room events/.test(cx2.sid) && !cx2.err, cx2);
check("CX tile shows the real traffic: 9 agent replies incl. ALPHA-42, 7 user turns, 14 turn lines",
      cx2.agent?.length === 9 && cx2.agent.some((a) => a.includes("ALPHA-42")) && cx2.user === 7 && cx2.turns === 14, cx2);
check("CX tile shows compact command and file chips with failure marks for both declines",
      cx2.tools?.length === 2 && cx2.tools.every((t) => /✗ .*declined ⚠/.test(t)) && cx2.tools.some((t) => /Command · Set-Content/.test(t))
      && cx2.tools.some((t) => /Files · patch_should_not_exist\.txt/.test(t)), cx2.tools);
check("Workroom role cards are read-only and pop out to the selected seat's full shoulder-surf",
      tiles.every((t) => !t.hasSay && !t.sayPainted && !t.picker && !t.pickerPainted
        && /\/web\/chair\.html\?chair=.+fixtures=1/.test(t.pop)), tiles);

// ---- the center's binding, as the pure rule (oc _228) ----
const bind = await p.ev(`(async () => { const {bindCenter} = await import('/web/panels/chair.js');
  const oc = (arc, sid, extra = {}) => ({instance: "oc", seat: "OC", arc, session_id: sid, declared: true, status: "idle", ...extra});
  const two = [oc("A", "s-a"), oc("B", "s-b")];
  const stale = [oc("A", "s-old", {instance: "ocr"}), oc("C", "s-real", {instance: "oc_tsar"})];
  return {
    twoArcs: bindCenter(two, "A", "").key,
    twoOnOne: bindCenter([...two, oc("A", "s-a2")], "A", "").key,
    noArc: bindCenter(two, "", "").key,
    undeclaredIgnored: bindCenter([oc("A", "s-a"), oc("A", "s-u", {declared: false})], "A", "").key,
    foreignPinIgnored: bindCenter(stale, "A", {arc: "C", chair: "oc_tsar"}).key,
    staleWithoutPin: bindCenter(stale, "A", "").key,
    pinGone: bindCenter(stale, "A", {arc: "C", chair: "gone"}).key,
    engPinIgnored: bindCenter([...two, {instance: "eng_cx3", role: "ENG", arc: "A", session_id: "s-e", declared: true}], "A", {arc: "A", chair: "eng_cx3"}).key,
  }; })()`);
check("binding: two oc rows on different arcs -> the cockpit's arc", bind.twoArcs === "s-a", bind);
check("binding: two OC seats on one arc, or no arc -> no guess", bind.twoOnOne === "" && bind.noArc === "", bind);
check("binding: an undeclared OC seat is not a candidate", bind.undeclaredIgnored === "s-a", bind);
check("binding: a foreign pin is ignored and a vanished pin falls back to the arc's OC",
      bind.foreignPinIgnored === "s-old" && bind.staleWithoutPin === "s-old" && bind.pinGone === "s-old", bind);
check("binding: a stored pin on a non-OC chair is ignored, so a stuck workroom-tile pin clears on load",
      bind.engPinIgnored === "s-a", bind);

// the picker pins, and the pin survives a rebind
const pinned = await p.ev(`(async () => { const s = document.querySelector('section[data-panel=center] select[data-chair]');
  const o = [...s.options].find((o) => o.value && o.value !== ""); if (!o) return "no candidate";
  s.value = o.value; s.dispatchEvent(new Event("change")); await new Promise((z) => setTimeout(z, 400));
  const {room} = await import('/web/room.js'); room.emit("roster", room.state.roster);
  const out = {sub: s.title, sel: s.value};
  s.value = ""; s.dispatchEvent(new Event("change")); await new Promise((z) => setTimeout(z, 400));   // unpin: leave no state behind
  out.after = s.title;
  return out; })()`);
check("picker: choosing a session pins the center, a roster push keeps the pin, and auto unpins",
      /pinned/.test(pinned.sub) && pinned.sel !== "" && /the one OC seat on/.test(pinned.after), pinned);

// The picker emits an arc event without waiting for another state tick. Shell data must change in that same turn.
const arcShell = await p.ev(`(async () => { const {room} = await import('/web/room.js');
  const [a, b] = room.state.arcs, oldA = {project_name: a.project_name, theme_color: a.theme_color},
    oldB = {project_name: b.project_name, theme_color: b.theme_color};
  Object.assign(a, {project_name: 'Project A', theme_color: '#AA1111'});
  Object.assign(b, {project_name: 'Project B', theme_color: '#11BB22'});
  const snap = () => ({name: document.querySelector('#projectName').value,
    accent: document.documentElement.style.getPropertyValue('--arc-theme'),
    footer: document.querySelector('#footerArc').textContent,
    board: document.querySelector('#buildTelemetry').textContent,
    team: document.querySelectorAll('.team-pulse .team-card').length,
    desk: document.querySelector('.desk-card strong')?.textContent,
    signals: document.querySelectorAll('.signal-summary .signal-row').length,
    agents: document.querySelector('.agents-card strong')?.textContent});
  room.setArc(a.arc); const first = snap(); room.setArc(b.arc); const second = snap();
  Object.assign(a, oldA); Object.assign(b, oldB); room.setArc(a.arc);
  return {a: a.arc, b: b.arc, first, second}; })()`);
check("arc picker: A to B repaints identity, accent, footer, board, team and Control/Topline before a state tick",
      arcShell.first.name === "Project A" && arcShell.first.accent === "#AA1111"
      && arcShell.first.board.includes("2 open") && Number.parseInt(arcShell.first.desk, 10) > 0
      && arcShell.second.name === "Project B" && arcShell.second.accent === "#11BB22"
      && arcShell.second.footer === arcShell.b && arcShell.second.board.includes("0 open")
      && arcShell.second.team === 1 && arcShell.second.desk === "0 open" && arcShell.second.signals === 0
      && arcShell.second.agents === "1 windows", arcShell);

const arcReviews = await p.ev(`(async () => { const {room} = await import('/web/room.js');
  const prior = room.state.reviews, priorByArc = room.state.reviews_by_arc;
  const a = room.state.arcs[0].arc, b = room.state.arcs[1].arc;
  room.state.reviews = {source: 'A reviews', due: [{file: 'A.md'}], completed: []};
  room.state.reviews_by_arc = {[b]: {source: 'B reviews', due: [{file: 'B.md'}], completed: []}};
  room.setArc(b); const onB = document.querySelector('.reviews-summary').textContent;
  room.setArc(a); const onA = document.querySelector('.reviews-summary').textContent;
  room.state.reviews = prior; room.state.reviews_by_arc = priorByArc; room.setArc(a);
  return {onB, onA}; })()`);
check("Control reviews: B uses B's review projection and A uses the room arc feed without a state tick",
      arcReviews.onB.includes("B.md") && !arcReviews.onB.includes("A.md")
      && arcReviews.onA.includes("A.md") && !arcReviews.onA.includes("B.md"), arcReviews);

// ---- a CX tile renders a chair with NO transcript from room events (oc _227) ----
const cx = await p.ev(`(async () => { const {room} = await import('/web/room.js'); room.setArc(room.state.arcs[1].arc);
  await new Promise((z) => setTimeout(z, 2500));
  const t = [...document.querySelectorAll('#workroomTiles section.tile')].find((t) => t.querySelector('h2').textContent === "CX");
  return t ? {sid: t.querySelector('[data-sid]').textContent, err: !!t.querySelector('.err'), lines: t.querySelectorAll('.tx .ln').length,
              empty: t.querySelector('.empty')?.textContent || ""} : "no CX tile"; })()`);
check("CX tile: a Codex chair with no transcript falls back to its room events, no error box",
      typeof cx === "object" && /room events/.test(cx.sid) && !cx.err, cx);

// ---- stream families ----
const fam = await p.ev(`(async () => { const {room} = await import('/web/room.js'); room.setArc(room.state.arcs[0].arc); await new Promise((z) => setTimeout(z, 300));
  const s = document.querySelector('section[data-panel=stream] select[data-f=kind]');
  const fams = [...s.options].filter((o) => o.value.startsWith("fam:")).map((o) => o.value);
  // Messages holds rows only while it is the view shown (P23-67).
  document.querySelector('.nav-item[data-go="stream"]').click(); await new Promise((z) => setTimeout(z, 300));
  document.querySelector('section[data-panel=stream] [data-tab=all]').click();
  s.value = "fam:orders"; s.dispatchEvent(new Event("change"));
  const tags = [...document.querySelectorAll('section[data-panel=stream] .scroll article.ev .tag')].map((t) => t.textContent);
  s.value = ""; s.dispatchEvent(new Event("change"));
  document.querySelector('.nav-item[data-go="dashboard"]').click();
  return {fams, tags}; })()`);
check("stream: six families offered; 'orders' shows only orders, specs, corrections and priority",
      fam.fams.length === 6 && fam.tags.length > 0 && fam.tags.every((t) => ["order", "priority", "correction", "spec"].includes(t)), fam);

// ---- roster merge ----
const merge = await p.ev(`(async () => { const {mergeRows} = await import('/web/panels/roster.js');
  const out = mergeRows([{arc: "A", instance: "oc", status: "idle", session_id: "r1"}, {arc: "A", instance: "oc", origin: "room", state: "busy", session_id: "r2"},
                         {arc: "B", instance: "oc", status: "idle", session_id: "r3"}, {instance: null, status: "busy"}]);
  return out.map((r) => ({arc: r.arc, origin: r.origin || "relay", w: (r.witnesses || []).length})); })()`);
check("roster: one row per (arc, instance), the room's row wins with the other as a witness; other arcs stay separate",
      merge.length === 3 && merge[0].origin === "room" && merge[0].w === 1 && merge[1].arc === "B", merge);

// ---- workspaces: per arc AND per monitor; every accepted share vector obeys one constraint contract ----
const wsk = await p.ev(`(async () => { const L = await import('/web/layout.js');
  const a = L.workspaceKey("A", "3840x1080@0,0x1.00"), b = L.workspaceKey("A", "2560x1440@0,-1440x1.00"), c = L.workspaceKey("B", "3840x1080@0,0x1.00");
  const vectors = [[0.28, 0.34, 0.38], [0.001, 0.001, 0.998], [12, 1, 1], [1, 1, 1]];
  const projected = vectors.map((input) => L.normalise(input, L.MIN_REGION));
  const invariant = projected.every((out) => Math.abs(out.reduce((sum, n) => sum + n, 0) - 1) < 1e-12
    && out.every((n) => Number.isFinite(n) && n >= L.MIN_REGION));
  const preserved = projected[0].every((n, i) => Math.abs(n - vectors[0][i]) < 1e-12);

  const invalid = [[null, 0.25, 0.75], ["0.5", 0.25, 0.25], [0, 0.5, 0.5], [-1, 1, 1]];
  const fallbacks = invalid.map((cols) => { localStorage.setItem("tsar." + a, JSON.stringify({cols})); return L.loadWorkspace(a).cols; });
  L.saveWorkspace(a, {...L.DEFAULT, cols: [0.5, 0.25, 0.25]});
  await new Promise((resolve) => setTimeout(resolve, 300));
  const got = L.loadWorkspace(a).cols, other = L.loadWorkspace(b).cols, defaults = L.DEFAULT.cols;

  const {room} = await import('/web/room.js'), live = L.workspaceKey(room.arc);
  localStorage.setItem("tsar." + live, JSON.stringify({...L.DEFAULT, cols: [0.001, 0.001, 0.998]}));
  localStorage.removeItem("tsar." + a);
  return {distinct: new Set([a, b, c]).size, got, other, defaults, projected, invariant, preserved, min: L.MIN_REGION,
    fallbacks, live, v1gone: localStorage.getItem("tsar.layout") === null}; })()`);
check("workspace: keyed by arc and monitor, save/load round-trips, and v1's pixel layout key is gone",
      wsk.distinct === 3 && wsk.got.join() === "0.5,0.25,0.25" && wsk.other.join() === wsk.defaults.join() && wsk.v1gone, wsk);
check("workspace: projection preserves valid shares and every positive vector sums to one above MIN_REGION",
      wsk.invariant && wsk.preserved, wsk.projected);
check("workspace: non-finite, non-numeric, zero, and negative saved shares fall back deterministically",
      wsk.fallbacks.every((cols) => cols.join() === wsk.defaults.join()), wsk.fallbacks);

// P21-67: Projects is the Steward's own page framed (its origin from GET /api/rooms, no room-level forms), and the picker lists active rooms only.
const projectsPane = await p.ev(`(async () => {
  // Projects frames the Steward only while it is the view shown (F4/P55-6), so open it, read, and go back to the dashboard.
  document.querySelector('.nav-item[data-go="projects"]').click();
  const deadline = performance.now() + 5000;
  let frame;
  while (performance.now() < deadline && !(frame = document.querySelector('#view-projects iframe'))) await new Promise((done) => setTimeout(done, 100));
  const picker = [...document.querySelector('#arc').options].map((option) => option.value);
  const result = {src: frame?.getAttribute('src'), forms: document.querySelectorAll('#view-projects form, [data-create]').length, picker};
  document.querySelector('.nav-item[data-go="dashboard"]').click();
  return result; })()`);
check("Projects: the panel frames the Steward origin from /api/rooms with no room-level forms, and the picker lists active rooms only",
      projectsPane.src === 'about:blank' && projectsPane.forms === 0 && projectsPane.picker.join() === 'tsar,kestrel', projectsPane);   // about:blank is fixtures.js's steward

// The page hides these with the hidden attribute (chair.js's Codex [thinking] lines, index.html's failed /api/layouts); no rule may show them.
const hiddenWins = await p.ev(`(() => { const lane = document.createElement('div'); lane.className = 'activity-lane';
  lane.innerHTML = '<div class="ln ev assistant" hidden>[thinking] x</div>'; document.body.append(lane);
  const thinking = getComputedStyle(lane.firstChild).display; lane.remove();
  const l = document.getElementById('layouts'); l.hidden = true; const layouts = getComputedStyle(l).display; l.hidden = false;
  return {thinking, layouts}; })()`);
check("hidden: a Codex [thinking] line in the split Activity lane and a failed #layouts stay hidden",
      hiddenWins.thinking === "none" && hiddenWins.layouts === "none", hiddenWins);

if (p.logs.length) { console.log("PAGE CONSOLE:\n" + p.logs.join("\n")); fails++; } else console.log("page console: clean");
await p.close();

// A pathological saved split is constrained before paint. Narrow mode changes visibility only: returning
// to the same monitor restores the same constrained wide shares, rather than saving a tab as geometry.
{
  const p = await open(base, 1920, 1080);
  const wide = await p.ev(FIT), cols = await p.ev(`getComputedStyle(document.querySelector('.regions')).gridTemplateColumns`);
  await p.resize(821, 581);
  const narrow = await p.ev(FIT);
  await p.resize(1920, 1080);
  const restored = await p.ev(FIT), restoredCols = await p.ev(`getComputedStyle(document.querySelector('.regions')).gridTemplateColumns`);
  const paintedTotal = wide.regions.reduce((sum, r) => sum + r.w, 0);
  check("layout: an extreme saved split paints three wide regions at or above MIN_REGION",
        wide.regions.every((r) => r.w / paintedTotal >= wsk.min - 0.001), {regions: wide.regions, cols});
  check("layout: narrow shows one tab without horizontal scroll, then wide geometry returns unchanged",
        narrow.narrow && narrow.regions.filter((r) => r.shown).length === 1 && narrow.docScroll <= narrow.inner
        && !restored.narrow && restored.regions.every((r) => r.shown) && restoredCols === cols,
        {narrow, restored: restored.regions, cols, restoredCols});
  await p.ev(`localStorage.removeItem("tsar." + ${JSON.stringify(wsk.live)})`);
  if (p.logs.length) { console.log("PAGE CONSOLE:\n" + p.logs.join("\n")); fails++; }
  await p.close();
}
// P54-2: a monitor with no saved workspace and a window under 1700 starts at 30/33/37 so the OC conversation keeps a usable width, the 1080
// boundary flips narrow mode on the same pixel as room.css, and a saved split (the 49-inch's) is never replaced. Each page is a fresh monitor key.
for (const [w, h] of [[1280, 800], [1081, 800], [1699, 900], [1700, 900]]) {
  const p = await open(base, w, h);
  const f = await p.ev(FIT);
  const cols = await p.ev(`(async () => { const L = await import('/web/layout.js');
    const saved = L.workspaceKey("A", "3840x1080@0,0x1.00"); localStorage.setItem("tsar." + saved, JSON.stringify({cols: [0.4, 0.2, 0.4]}));
    return {fresh: L.loadWorkspace(L.workspaceKey("P54-2", "fresh-" + innerWidth)).cols, saved: L.loadWorkspace(saved).cols}; })()`);
  const center = f.regions.find((r) => r.name === "center");
  const small = w < 1700, want = small ? [0.3, 0.33, 0.37] : [0.4, 0.2, 0.4], near = (a) => a.every((x, i) => Math.abs(x - want[i]) < 1e-9);
  check(`${w}x${h}: fresh monitor loads ${want.join("/")}, a saved 0.4/0.2/0.4 split is untouched, three regions, no sideways scroll${small ? ", center over 280px" : ""}`,
        near(cols.fresh) && cols.saved.join() === "0.4,0.2,0.4" && !f.narrow && f.regions.every((r) => r.shown)
        && f.docScroll <= f.inner && (!small || center.w > 280), {cols, f});
  await p.ev(`Object.keys(localStorage).filter((k) => k.includes("3840x1080@0,0x1.00")).forEach((k) => localStorage.removeItem(k))`);
  if (p.logs.length) { console.log(p.logs.join("\n")); fails++; }
  await p.close();
}
{
  const p = await open(base, 1080, 800);
  const f = await p.ev(FIT);
  check("1080x800: narrow mode on exactly at NARROW (the 1080 css block applies there), one region, tabs visible, no sideways scroll",
        f.narrow && f.regions.filter((r) => r.shown).length === 1 && f.docScroll <= f.inner
        && (await p.ev(`!!document.getElementById('regionTabs').offsetParent`)), f);
  await p.resize(1081, 800);
  const wide = await p.ev(FIT);
  check("1081x800 by resize: narrow mode off, three regions shown", !wide.narrow && wide.regions.every((r) => r.shown), wide);
  if (p.logs.length) { console.log(p.logs.join("\n")); fails++; }
  await p.close();
}

console.log(fails ? `\n${fails} FAILED` : "\nALL PASS");
record("cockpit_v2", checks - fails, checks);
setTimeout(() => process.exit(fails ? 1 : 0), 300);
