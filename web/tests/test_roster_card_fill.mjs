// Roster cards (orch#82): one card per seat, three across, two or one as the pane narrows, and the list scrolls. Each card
// stacks the name, then roles and model pills on one wrapping line, then the context meter, then the Permissions line with
// the arrows and pin at its right (orch#95).
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1";
const port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: Roster card test requires fixtures=1");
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
await send("Runtime.enable");
await send("Page.enable");
await send("Emulation.setDeviceMetricsOverride", {width: 3440, height: 1100, deviceScaleFactor: 1, mobile: false});
await send("Page.navigate", {url: base}); await sleep(1800);
for (let attempt = 0; attempt < 20; attempt++) {
  const ready = await send("Runtime.evaluate", {returnByValue: true, expression: `import('/web/room.js').then(({room}) => Boolean(room.state?.roster?.length))` , awaitPromise: true});
  if (ready.result.value) break;
  await sleep(250);
}
await send("Runtime.evaluate", {expression: `document.querySelector('.nav-item[data-go="dashboard"]').click()`});
const result = await send("Runtime.evaluate", {awaitPromise: true, returnByValue: true, expression: `(async () => {
  const {room} = await import('/web/room.js');
  const arc = room.arc || 'HARNESS_tsar', prior = room.state.roster;
  const seat = (name, extra = {}) => ({arc, chair: name, instance: name, session_id: 'fill-' + name, role: 'ENG', seat: 'CC',
    origin: 'room', declared: true, presence: 'occupied', state: 'busy', activity: 'busy', vendor: 'codex', model: 'gpt-6.1-sol', context: {pct: 37, window: 100000},
    ...extra});
  const few = [seat('fill-a'), seat('fill-b'), seat('fill-c')];
  room.state.roster = few; room.emit('roster', few);
  // Every roster push repaints the card, so each read looks the nodes up again.
  const scroll = () => document.querySelector('.team-scroll'), rows = () => [...document.querySelectorAll('.team-grid .team-row')];
  const card = (name) => document.querySelector('.team-card[data-session="fill-' + name + '"]');
  const box = (el) => el.getBoundingClientRect();
  const pills = (name) => [...card(name).querySelectorAll('.team-model-pill')].map((p) => p.textContent);
  const {modelPills} = await import('/web/panels/roster.js');
  const mapped = [
    ['codex', 'gpt-5.6-sol', 'Sol 5.6'], ['codex', 'gpt-6-sol', 'Sol 6'], ['codex', 'gpt-6.1-sol', 'Sol 6.1'],
    ['claude', 'claude-opus-5-5', 'Opus 5.5'], ['claude', 'claude-opus-5-5[1m]', 'Opus 5.5'],
    ['claude', 'claude-sonnet-5[1m]', 'Sonnet 5'], ['claude', 'claude-sonnet-5-5', 'Sonnet 5.5'],
    ['claude', 'claude-fable-5-2', 'Fable 5.2']
  ].every(([vendor, model, label]) => {
    const el = document.createElement('div'); el.innerHTML = modelPills({vendor, model});
    return el.lastElementChild.lastElementChild.textContent === label && el.lastElementChild.lastElementChild.title === 'Launched model: ' + model;
  });
  const unknown = document.createElement('div');
  unknown.innerHTML = modelPills({vendor: '<vendor>', model: '<img src=x onerror=alert(1)>'});
  const escaped = !unknown.querySelector('img') && unknown.querySelectorAll('.team-model-pill')[0].textContent === '<vendor>'
    && unknown.querySelectorAll('.team-model-pill')[1].title === 'Launched model: <img src=x onerror=alert(1)>';
  const wrongVendor = document.createElement('div'); wrongVendor.innerHTML = modelPills({vendor: 'claude', model: 'gpt-6.1-sol'});
  const exactPair = wrongVendor.querySelectorAll('.team-model-pill')[1].textContent === 'gpt-6.1-sol';
  const tint = (vendor) => { const el = document.createElement('div'); el.innerHTML = modelPills({vendor, model: 'm'});
    return [...el.querySelectorAll('.team-model-pill')].map((p) => p.className).join('|'); };
  const tinted = tint('claude') === 'team-model-pill vendor-claude|team-model-pill vendor-claude'
    && tint('codex') === 'team-model-pill vendor-codex|team-model-pill vendor-codex' && tint('<x>') === 'team-model-pill|team-model-pill';
  const configured = room.state.config?.chairs?.['fill-a'];
  if (room.state.config?.chairs) room.state.config.chairs['fill-a'] = {vendor: 'claude', models: {codex: 'gpt-6-sol'}};
  room.emit('roster', few);
  const launched = JSON.stringify(pills('fill-a')) === JSON.stringify(['Codex', 'Sol 6.1']);
  if (room.state.config?.chairs) {
    if (configured) room.state.config.chairs['fill-a'] = configured; else delete room.state.config.chairs['fill-a'];
  }
  Object.assign(few[1], {vendor: 'claude', model: 'claude-opus-5-5[1m]'});
  Object.assign(few[2], {model: null}); room.emit('roster', few);
  const missingModel = pills('fill-c')[1] === 'model unknown';
  Object.assign(few[2], {state: 'vacant', presence: 'vacant'}); room.emit('roster', few);
  const distinctions = pills('fill-b')[1] === 'Opus 5.5' && missingModel && !card('fill-c');
  const mid = (el) => { const b = box(el); return (b.top + b.bottom) / 2; };
  const identityOrder = ['.team-name', '.team-roles', '.team-models'].map((s) => card('fill-a').querySelector(s));
  const stacked = box(identityOrder[0]).bottom <= box(identityOrder[1]).top && Math.abs(mid(identityOrder[1]) - mid(identityOrder[2])) < 2
    && box(identityOrder[1]).right <= box(identityOrder[2]).left && getComputedStyle(card('fill-a').querySelector('.team-tags')).flexWrap === 'wrap';
  // The arrows sit on a real Permissions line, so these seats get a permission to offer while the geometry is read.
  const savedConfig = room.state.config;
  room.state.config = {...savedConfig, permissions: {...savedConfig?.permissions, readonly_shell: 'read-only shell'},
    chairs: {...savedConfig?.chairs, 'fill-a': {permissions: []}, 'fill-0': {permissions: []}}};
  room.emit('roster', few);
  const onPermLine = (name) => {
    const c = card(name), toggle = c?.querySelector('.team-controls > [data-team-perm-open]'), gutter = c?.querySelector('.team-controls > .team-arrows');
    return !!toggle && !!gutter && Math.abs(mid(gutter) - mid(toggle)) < 2 && box(gutter).left >= box(toggle).right
      && box(gutter).right <= box(c).right && Math.abs(box(c).bottom - box(c.closest('.team-row')).bottom) < 0.5;
  };
  const gutter = card('fill-a').querySelector('.team-arrows'), tops = gutter ? [...gutter.children].map((b) => Math.round(box(b).top)) : [];
  const gutterOrder = !!gutter && gutter.children[0].dataset.teamMove === '-1' && gutter.children[1].hasAttribute('data-team-pin')
    && gutter.children[2].dataset.teamMove === '1' && !card('fill-a').querySelector('.rename-trigger')
    && gutter.children[0].textContent === '←' && gutter.children[2].textContent === '→'
    && new Set(tops).size === 1 && onPermLine('fill-a');
  // The card stacks the seat block, the context meter, then the permissions control; no task or latest-update feed.
  const parts = ['.team-seat', '.team-context', '.team-controls'].map((s) => box(card('fill-a').querySelector(s)));
  const cardStack = parts[0].bottom <= parts[1].top && parts[1].bottom <= parts[2].top
    && !card('fill-a').querySelector('.team-task, .team-activity') && !document.querySelector('.team-head');
  Object.assign(few[2], {state: 'busy', presence: 'occupied'}); room.emit('roster', few);
  const label = (name) => card(name)?.querySelector('.state-label')?.textContent.trim();
  // The idle age: transcript age first, then the newest room event, else plain idle.
  const a = few[0];
  Object.assign(a, {state: 'idle', activity: 'idle', last_event_age_s: 600}); room.emit('roster', few);
  const ageLabel = label('fill-a');
  Object.assign(a, {last_event_age_s: null, last_active_at: new Date(Date.now() - 17 * 60000).toISOString()}); room.emit('roster', few);
  const activeLabel = label('fill-a');
  Object.assign(a, {last_active_at: null}); room.emit('roster', few);
  const plainLabel = label('fill-a'), busyLabel = label('fill-b');
  Object.assign(a, {last_event_age_s: 7500}); room.emit('roster', few);
  const hourLabel = label('fill-a');
  // oc#223: the fixtures' GET /api/guests gives three live guests and one revoked. They sit in the grid after the seats, so
  // the page test runs on a real guest render rather than an error note.
  const guestNames = () => [...document.querySelectorAll('.team-grid .team-guest')].map((g) => g.dataset.guest);
  for (let i = 0; i < 30 && guestNames().length < 3; i++) await new Promise((r) => setTimeout(r, 100));
  const guestRows = guestNames(), cowork = document.querySelector('.team-guest[data-guest="cowork"]')?.textContent || '';
  const guestChip = document.querySelector('.team-count')?.textContent || '', guestErr = !!document.querySelector('.team-grid .note.bad');
  const meter = card('fill-b')?.querySelector('.mini-headroom'), figure = meter?.querySelector('span');
  const bar = meter?.querySelector('i'), fill = bar?.querySelector('b'), barWidth = bar?.getBoundingClientRect().width || 0;
  const meterOk = figure?.textContent.trim() === '63% free' && barWidth > 0 && box(bar).top >= box(figure).bottom
    && Math.abs(box(fill).width / barWidth - .63) < .02;
  // Many seats: three across on the wide pane, two and then one as the pane narrows, and the list scrolls. Each repaint
  // makes a new grid, so the width goes on the card's own box, the pulse card, which is a flex item: flex none lets the
  // width hold.
  const many = Array.from({length: 24}, (_, i) => seat('fill-' + i));
  room.state.roster = many; room.emit('roster', many);
  const columns = () => new Set(rows().map((r) => Math.round(box(r).left))).size;
  const pulse = document.querySelector('.team-pulse'), widths = {};
  for (const w of ['', '600px', '360px']) {
    pulse.style.width = w; pulse.style.flex = w ? 'none' : ''; room.emit('roster', many);
    widths[w || 'wide'] = {pane: Math.round(box(pulse).width), columns: columns(), minCard: Math.round(Math.min(...rows().map((r) => box(r).width))),
      permLine: onPermLine('fill-0')};
  }
  pulse.style.width = ''; pulse.style.flex = '';
  room.state.config = savedConfig;
  const threeTwoOne = widths.wide.columns === 3 && widths['600px'].columns === 2 && widths['360px'].columns === 1
    && widths['600px'].minCard >= 240 && Object.values(widths).every((x) => x.permLine);
  const scrolls = rows().length === 24 && scroll().scrollHeight > scroll().clientHeight + 10;
  // No seats and no guests: the empty note shows (the card's rows-plus-guests-or-empty fallback). The guest read is the 5 s tick's,
  // so the page's own api answers an empty list for it until the card has repainted.
  const {api} = await import('/web/room.js'), realGet = api.get;
  api.get = async (p, ...rest) => p === '/api/guests' ? {guests: []} : realGet.call(api, p, ...rest);
  room.state.roster = []; room.emit('roster', []);
  const emptyNote = () => document.querySelector('.team-grid .empty')?.textContent || '';
  for (let i = 0; i < 70 && !emptyNote(); i++) await new Promise((r) => setTimeout(r, 100));
  const emptyShown = emptyNote(), emptyGuests = document.querySelectorAll('.team-grid .team-guest').length;
  api.get = realGet;
  room.state.roster = prior; room.emit('roster', prior);
  return {mapped, escaped, exactPair, tinted, launched, distinctions, stacked, gutterOrder, cardStack, emptyShown, emptyGuests, ageLabel, activeLabel, plainLabel, busyLabel, hourLabel, meterOk, threeTwoOne, scrolls,
    widths, guestRows, cowork, guestChip, guestErr};
})()`});
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });
if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
const got = result.result.value;
const ok = got?.ageLabel === 'idle (10m)' && got?.activeLabel === 'idle (17m)' && got?.plainLabel === 'idle' && got?.busyLabel === 'busy'
  && got?.hourLabel === 'idle (2h5m)' && got?.meterOk
  && got?.threeTwoOne && got?.scrolls && !errors.length
  && got?.mapped && got?.escaped && got?.exactPair && got?.tinted && got?.launched && got?.distinctions && got?.stacked && got?.gutterOrder && got?.cardStack
  && JSON.stringify(got?.guestRows) === JSON.stringify(['chatgpt', 'cowork', 'cursor']) && /2 unread/.test(got?.cowork)
  && /3 guests/.test(got?.guestChip) && got?.guestErr === false
  && got?.emptyShown === 'No other active windows on this arc.' && got?.emptyGuests === 0;
console.log(`${ok ? "PASS" : "FAIL"} Roster card fill :: ${JSON.stringify(got)}`);
if (errors.length) console.error(errors.join("\n"));
process.exitCode = ok ? 0 : 1;
