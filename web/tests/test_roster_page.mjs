// P53-7: the Full Roster on fixtures. No sideways scroll at 1366 and 1920 (lead2 1632635) or narrow, closed Details with the
// seat controls inside, focus kept across a repaint, one result line under its own row, a relay namesake never inheriting it,
// and Add seat confirmed only when the stored workspace agrees. Run: node web/tests/test_roster_page.mjs [index-url] [cdp-port].
import {record} from "../tools/testboard.mjs";
import {CDP_PORT} from "./cdp_port.mjs";

const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) { console.error("ABORT: fixtures URL required"); process.exit(2); }
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let checks = 0, fails = 0;
const check = (name, ok, got) => { checks++; if (!ok) fails++; console.log(`${ok ? "PASS" : "FAIL"} ${name}${ok || got === undefined ? "" : " :: " + JSON.stringify(got)}`); };
const t = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(t.webSocketDebuggerUrl), pending = new Map(), errors = [];
let id = 0;
ws.addEventListener("message", (m) => { const msg = JSON.parse(m.data);
  if (msg.id && pending.has(msg.id)) { const {res, rej} = pending.get(msg.id); pending.delete(msg.id);
    msg.error ? rej(new Error(msg.error.message)) : res(msg.result); }
  if (msg.method === "Runtime.exceptionThrown") errors.push(msg.params.exceptionDetails.exception?.description || msg.params.exceptionDetails.text); });
await new Promise((r) => ws.addEventListener("open", r));
const send = (method, params = {}) => new Promise((res, rej) => { const i = ++id; pending.set(i, {res, rej}); ws.send(JSON.stringify({id: i, method, params})); });
const ev = async (expression) => { const r = await send("Runtime.evaluate", {expression, returnByValue: true, awaitPromise: true});
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text); return r.result.value; };
const VIEW = `document.querySelector('.view[data-view="roster"]')`;
try {
  await send("Runtime.enable");
  await send("Emulation.setDeviceMetricsOverride", {width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false});
  await send("Page.navigate", {url: base});
  for (let i = 0; i < 40; i++) { if (await ev(`import('/web/room.js').then(({room}) => Boolean(room.state?.roster?.length))`)) break; await sleep(250); }
  await ev(`document.querySelector('.nav-item[data-go="roster"]').click()`);
  await sleep(400);
  // A long name, a namesake relay row on another project, and a room chair to act on.
  await ev(`import('/web/room.js').then(({room, api}) => {
    const arc = room.arc, seat = (name, extra = {}) => ({arc, chair: name, instance: name, session_id: 'sess-' + name, role: 'ENG', seat: 'CC', origin: 'room',
      declared: true, state: 'idle', vendor: 'claude', model: 'claude-opus-5-5', generation: 7, cwd: 'C:/projects/sample/tsar/_scratch/wt/a-long-worktree-name-for-' + name, ...extra});
    const rows = [seat('engi1'), seat('engi2', {state: 'vacant', session_id: null, can: ['spawn']}),
      seat('reviewer', {display_name: 'Reviewer for the distribution installer and bundled project room'}),
      seat('engi1', {arc: 'OTHER', origin: 'relay', chair: 'engi1', session_id: 'sess-other'})];
    room.state.config = {...(room.state.config || {}), permissions: {readonly_shell: 'read-only shell', edit_skills: 'Edit Skills', git_push: 'Git Push'},
      launch_permissions: ['edit_skills'], chairs: {engi1: {vendor: 'claude', roles: ['ENG'], permissions: []}, engi2: {vendor: 'claude', roles: ['ENG'], permissions: []}}};
    room.state.roster = rows; room.emit('roster', rows);
  })`);
  await sleep(200);
  const widths = () => ev(`(() => { const s = ${VIEW}.querySelector('.scroll'), d = document.documentElement;      // the old page's too: the red run
    return {panel: s.scrollWidth - s.clientWidth, page: d.scrollWidth - d.clientWidth}; })()`);
  check("Details start closed", await ev(`[...${VIEW}.querySelectorAll('.detail-row')].every((r) => r.hidden)`));
  check("another project's row is not listed", await ev(`${VIEW}.querySelectorAll('.chair-row').length`) === 3);
  for (const open of [false, true]) {
    if (open) await ev(`${VIEW}.querySelectorAll('[data-details]').forEach((b, i) => ${VIEW}.querySelectorAll('[data-details]')[i].click())`);
    for (const width of [1920, 1366, 900, 600]) {
      await send("Emulation.setDeviceMetricsOverride", {width, height: 1080, deviceScaleFactor: 1, mobile: false});
      await sleep(200);
      const got = await widths();
      check(`no sideways scroll at ${width}, details ${open ? "open" : "closed"}`, got.panel === 0 && got.page === 0, got);
    }
  }
  await send("Emulation.setDeviceMetricsOverride", {width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false});
  check("Details reports its state", await ev(`[...${VIEW}.querySelectorAll('[data-details]')].every((b) => b.getAttribute('aria-expanded') === 'true')`));
  const box = `${VIEW}.querySelector('input[data-seat-perm="engi1"][data-perm="git_push"]')`;
  await ev(`(() => { ${box}.focus(); return import('/web/room.js').then(({room}) => room.emit('roster', room.state.roster)); })()`);
  check("a repaint keeps focus on the same control", await ev(`document.activeElement === ${box}`));
  // A refused permission: one line, under engi1's row alone.
  await ev(`import('/web/room.js').then(({api}) => { api.post = async () => { throw new Error('fixture says no'); }; })`);
  await ev(`${box}.click()`);
  await sleep(300);
  const lines = await ev(`[...${VIEW}.querySelectorAll('.result')].map((n) => ({key: n.closest('tr')?.dataset.key || '', text: n.textContent}))`);
  check("one result line, under its own row", lines.length === 1 && lines[0].key.endsWith('|engi1') && /REFUSED: fixture says no/.test(lines[0].text), lines);
  await ev(`import('/web/room.js').then(({room}) => { room.arc = 'OTHER'; room.emit('arc', 'OTHER'); })`);
  await sleep(200);
  check("a relay namesake on another project inherits no result", await ev(`${VIEW}.querySelectorAll('.chair-row').length === 1 && !${VIEW}.querySelector('.result')`));
  await ev(`import('/web/room.js').then(({room}) => { room.arc = room.state.roster[0].arc; room.emit('arc', room.arc); })`);
  await sleep(200);
  // Add seat: a 200 whose stored row has no workspace field confirms nothing; a matching row does.
  // Fixtures publish no role or model catalog, and the form offers only the room's.
  await ev(`import('/web/room.js').then(({room}) => { Object.assign(room.state.config, {role_keys: ['ENG'], catalog: {claude: {ids: ['claude-opus-5-5']}}});
    room.emit('state', room.state); })`);
  await ev(`${VIEW}.querySelector('[data-add-toggle]').click()`);
  const add = async (stored) => {
    await ev(`import('/web/room.js').then(({room, api}) => {
      api.post = async () => ({seat: 'engi9'});
      room.refetchState = async () => { const q = (s) => ${VIEW}.querySelector(s).value, vendor = q('[data-seat-vendor]'), model = q('[data-seat-model]');
        room.state.config.chairs.engi9 = {vendor, roles: [q('[data-seat-role]')], models: model ? {[vendor]: model} : {}, ...${JSON.stringify(stored)}}; };
    })`);
    await ev(`${VIEW}.querySelector('[data-seat-add]').click()`);
    await sleep(200);
    return ev(`(() => { const n = ${VIEW}.querySelector('[data-addres]'); return {cls: n?.className || '', text: n?.textContent || ''}; })()`);
  };
  const missing = await add({});
  check("a row without a workspace field is unconfirmed", /\bbad\b/.test(missing.cls) && /does not confirm/.test(missing.text), missing);
  const own = await add({workspace: null});
  check("an own-folder row confirms an own-folder add", /\bok\b/.test(own.cls) && /Added seat engi9/.test(own.text), own);
  const filled = await add({workspace: null, models: {claude: 'claude-opus-5-5'}});
  check("a role default the room filled in still confirms the add", /\bok\b/.test(filled.cls) && /Added seat engi9/.test(filled.text), filled);
  // Choosing another vendor keeps the editor open, with that vendor's models, for a seat's pick and the OC's Replace.
  await ev(`import('/web/room.js').then(({room}) => {
    room.state.config.catalog = {claude: {ids: ['claude-opus-5-5']}, codex: {ids: ['codex-model']}};
    room.state.config.chairs.oc = {vendor: 'claude', roles: ['OC']};
    room.state.roster = [...room.state.roster, {...room.state.roster[0], chair: 'oc', instance: 'oc', session_id: 'sess-oc', role: 'OC'}];
    room.emit('roster', room.state.roster);
  })`);
  const toCodex = (open, vendor, model) => ev(`(() => { const q = (s) => ${VIEW}.querySelector(s); q('${open}').click();
    const pick = q('${vendor}'); pick.value = 'codex'; pick.dispatchEvent(new Event('change', {bubbles: true}));
    return q('${vendor}')?.value === 'codex' && Boolean(q('${model} option[value="codex-model"]')); })()`);
  check("a seat's vendor change keeps its editor", await toCodex('[data-pick-open="engi2"]', '[data-pick-vendor]', '[data-pick-model]'));
  check("the OC's vendor change keeps its editor", await toCodex('[data-oc-repl-open]', '[data-oc-repl-vendor]', '[data-oc-repl-model]'));
  // Density (owner 1651368, 1651957): a 72-chair room on a 3840x1009 pane shows every chair at once, with no scroll.
  await send("Emulation.setDeviceMetricsOverride", {width: 3840, height: 1009, deviceScaleFactor: 1, mobile: false});
  await send("Page.navigate", {url: base});      // a fresh page: no open form, details or result lines from the checks above
  await sleep(1500);
  await ev(`document.querySelector('.nav-item[data-go="roster"]').click()`);
  await sleep(400);
  await ev(`import('/web/room.js').then(({room}) => {
    const one = {arc: room.arc, role: 'ENG', seat: 'CC next', origin: 'room', declared: true, generation: 7};
    window.rosterLongNote = 'The saved session "retained" is still finishing its current tool call; recovery waits until the room confirms its process and handoff state.';
    room.state.roster = Array.from({length: 72}, (_, i) => ({...one, chair: 'engi' + (100 + i), instance: 'engi' + (100 + i), session_id: 'many-' + i,
      vendor: i % 2 ? 'codex' : 'claude', model: i % 2 ? 'gpt-6.1-terra long launched model label' : 'claude-sonnet-5-5[1m]',
      ...(i % 3 === 0 ? {recover: {blocked: window.rosterLongNote, generation: 7}} : i % 3 === 1 ? {handoff: {phase: 'waiting', candidate_generation: 8}} : {idle_suspended: true}),
      display_name: i === 0 ? 'Reviewer for the distribution installer, shared project room and every installed cockpit acceptance check' : 'Seat ' + (100 + i),
      state: i < 6 ? 'busy' : i < 16 ? 'idle' : 'vacant', unread: i % 9 ? 2 : 123456, last_event_age_s: i % 2 ? 52020 : 840,
      context: {pct: 37, window: 100000}, team: 'p53', team_label: 'G151 Cockpit design, live Roster density and complete labels across every supported installed viewport', lead: 'lead2'}));
    room.emit('roster', room.state.roster);
  })`);
  await sleep(300);
  const dense = await ev(`(() => { const s = ${VIEW}.querySelector('.scroll'), cards = [...${VIEW}.querySelectorAll('.chair-row')];
    const h = (el) => Math.round(el.getBoundingClientRect().height);
    return {chairs: cards.length, columns: new Set(cards.map((c) => Math.round(c.getBoundingClientRect().left))).size,
      card: Math.max(...cards.map(h)), cells: [...cards[0].children].map((c) => [c.dataset.label || c.tagName, h(c)]), pane: s.clientHeight,
      parts: [...s.children].map((c) => [c.className || c.tagName, h(c)]), over: s.scrollHeight - s.clientHeight, side: s.scrollWidth - s.clientWidth,
      guests: s.querySelectorAll('.roster-guests tr').length,
      titles: cards.every(c => { const status = c.querySelector('[data-label="Status"]'), model = c.querySelector('.team-model-pill:last-child');
        return [...status.querySelectorAll('.note')].every(n => status.title.includes(n.textContent)) && model.title.startsWith('Launched model: '); }),
      blockedTitle: cards.some(c => c.querySelector('[data-label="Status"]').title.includes(window.rosterLongNote)),
      ageSeed: cards.some(c => c.textContent.includes('14m ago')),
      nameTitle: cards.some(c => { const n=c.querySelector('.roster-name'); return n.textContent.length>80 && n.clientWidth>0 && n.title.includes(n.textContent) && n.title.includes('look over'); }),
      teamTitles: cards.every(c => { const chip=c.querySelector('.team-chip'); return chip.title.includes(chip.textContent); })}; })()`);
  console.log(`dense ${JSON.stringify(dense)}`);
  if (process.env.ROSTER_SHOT) (await import("node:fs")).writeFileSync(process.env.ROSTER_SHOT, Buffer.from((await send("Page.captureScreenshot", {format: "png"})).data, "base64"));
  check("72 chairs plus Guests fit a 3840x1009 pane without scrolling", dense.chairs === 72 && dense.columns >= 4 && dense.guests > 0 && dense.over <= 0 && dense.side === 0, dense);
  check("long status notes and launched models keep full titles", dense.titles && dense.blockedTitle, dense);
  check("multi-word ages, long names and team labels keep their source", dense.ageSeed && dense.nameTitle && dense.teamTitles, dense);
  check("no page exceptions", !errors.length, errors);
} finally {
  await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`); ws.close();
}
console.log(`${checks - fails}/${checks} passed`);
record("roster_page", checks - fails, checks);
process.exitCode = fails ? 1 : 0;
