// P52-14: the Project map's temporary Workspace tab and web/codeboard/mount.js, the page's side of the Code Map bundle. The adapter is
// driven with a stand-in bundle (what the host hands it, setActive and dispose around a load still in flight, a load that fails, the
// token on `send`); then the tab itself mounts the built bundle from web/codeboard/assets, so this fails on a tree with no build.
// Run through the runner against a STATIC server of the tree, never the live daemon:
//   python <worktree>/web/tests/serve.py 8799 --bind 127.0.0.1 --directory <worktree>
//   node web/tests/run_page.mjs test_codeboard_workspace.mjs "http://127.0.0.1:8799/web/index.html?fixtures=1"
import {CDP_PORT} from "./cdp_port.mjs";
import {isFixturesUrl} from "./fixtures_url.mjs";
import {DEFAULT_SEED, fromHex, paletteVars} from "../panels/room-palette.mjs";

const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!isFixturesUrl(base)) { console.error("ABORT: fixtures URL required"); process.exit(2); }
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

// The adapter against a stand-in bundle whose load the check releases by hand.
const adapter = `(async () => {
  const {mount} = await import('/web/codeboard/mount.js'), {room} = await import('/web/room.js');
  const tick = () => new Promise((r) => setTimeout(r, 20)), out = {};
  const stand = () => {
    const seen = {mounts: 0, active: [], disposed: 0};
    const bundle = {mount: (body, host) => { seen.mounts++; seen.body = body; seen.host = host;
      return {setActive: (on) => seen.active.push(on), dispose: () => seen.disposed++}; }};
    let release; const load = new Promise((r) => { release = () => r(bundle); });
    return {seen, release, load: () => load};
  };
  const body = document.createElement('div'), a = stand(), handle = mount(body, {load: a.load});
  handle.setActive(true);                                                    // before the bundle is there
  a.release(); await tick();
  handle.setActive(false); handle.dispose();
  out.host = a.seen.body === body && a.seen.host.context().arc === room.arc && a.seen.host.context().events === room;
  out.arc = room.arc;
  out.active = a.seen.active; out.disposed = a.seen.disposed;
  const roster = room.state.roster, row = (chair, over) => ({origin: 'room', chair, instance: chair, arc: room.arc, role: 'ENG',
    state: 'idle', activity: 'idle', presence: 'room', ...over});
  room.state.roster = [row('engi9', {seat_label: 'ENG_cc9'}), row('empty', {state: 'vacant', activity: 'vacant', presence: 'vacant'}),
    row('relayed', {origin: 'relay', presence: 'relay'}), row('away', {arc: 'Other_arc'})];
  try { out.chairs = a.seen.host.chairs(); } finally { room.state.roster = roster; }
  let n = 0;
  const logged = (arc, event) => room.dispatchEvent(new CustomEvent('append', {detail: {id: 'room:' + (990000 + ++n), seq: 990000 + n,
    ts: new Date().toISOString(), arc, from: 'room', to: ['room'], kind: 'system', subject: '', body: 'codeboard', attachments: [],
    read_by: [], meta: {event, boardId: 'b1', version: n}}}));
  out.heard = [];
  const stop = a.seen.host.watch((e) => out.heard.push(e));
  logged(room.arc, 'codeboard_board_save'); logged('Other_arc', 'codeboard_board_save'); logged(room.arc, 'approval');
  stop(); logged(room.arc, 'codeboard_board_save');
  const b = stand(), early = mount(document.createElement('div'), {load: b.load});
  early.dispose(); b.release(); await tick();
  out.disposedEarly = b.seen.mounts;
  const failed = document.createElement('div');
  mount(failed, {load: () => Promise.reject(new Error('no such build'))}); await tick();
  out.failed = failed.textContent;
  const real = window.fetch, meta = document.createElement('meta');
  meta.name = 'room-token'; meta.content = 'tok-1'; document.head.prepend(meta);
  window.fetch = async (path, init) => { out.sent = {path, init}; return new Response('{}'); };
  try { await a.seen.host.send('/api/codeboard', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'}); }
  finally { window.fetch = real; meta.remove(); }
  return out;
})()`;

try {
  await send("Runtime.enable"); await send("Page.enable"); await send("Network.enable");
  await send("Network.setCacheDisabled", {cacheDisabled: true});
  await send("Page.navigate", {url: base});
  for (let i = 0; i < 40; i++) { if (await ev(`import('/web/room.js').then(({room}) => Boolean(room.state && room.arc))`).catch(() => false)) break; await sleep(250); }
  await sleep(600);

  const a = await ev(adapter);
  check("the host names the project on screen and its events", Boolean(a.arc) && a.host, a);
  check("an activation made before the load is applied, and later ones are passed on", JSON.stringify(a.active) === "[true,false]", a.active);
  check("dispose reaches the workspace", a.disposed === 1, a.disposed);
  check("the chairs to ask are the project's occupied room chairs", JSON.stringify(a.chairs) === JSON.stringify([{id: "engi9", label: "ENG_cc9"}]), a.chairs);
  check("a board write on this project is heard until unsubscribed, and nothing else is",
    JSON.stringify(a.heard) === JSON.stringify([{type: "board", boardId: "b1", version: 1}]), a.heard);
  check("a panel disposed before the load mounts nothing", a.disposedEarly === 0, a.disposedEarly);
  check("a failed load is named in the pane", /THE CODE MAP WORKSPACE DID NOT LOAD/.test(a.failed) && /no such build/.test(a.failed), a.failed);
  check("send adds the page's token, keeps the headers and refuses redirects", a.sent?.path === "/api/codeboard" && a.sent.init.redirect === "error"
    && a.sent.init.headers["X-Room-Token"] === "tok-1" && a.sent.init.headers["Content-Type"] === "application/json", a.sent);

  await ev("document.querySelector('.nav-item[data-go=\"map\"]').click(); true");
  const tabs = await ev("[...document.querySelectorAll('.projmap-tabs [role=tab]')].map((b) => b.textContent + (b.getAttribute('aria-selected') === 'true' ? '*' : ''))");
  check("the tabs are Code, Workspace, Files, Git, opening on Code", JSON.stringify(tabs) === JSON.stringify(["Code*", "Workspace", "Files", "Git"]), tabs);
  await ev("document.querySelector('[data-tab=\"workspace\"]').click(); true");
  let shown = false;
  for (let i = 0; i < 40 && !shown; i++) { await sleep(250); shown = await ev("Boolean(document.querySelector('[data-pane=\"workspace\"] .cb-root'))"); }
  const pane = await ev("(() => { const p = document.querySelector('[data-pane=\"workspace\"]'), r = p.querySelector('.cb-root'); return {hidden: p.hidden, text: p.textContent.slice(0, 200), height: r ? r.getBoundingClientRect().height : 0, pane: p.getBoundingClientRect().height}; })()");
  check("the Workspace tab mounts the built bundle", shown && !pane.hidden, pane);
  check("the workspace fills its pane", shown && pane.height >= pane.pane - 2 && pane.height > 200, pane);

  // P52-39, P52-40: the page's stamp turns the whole page light, the Workspace and a share with it. Computed through the
  // real section.panel that wraps the Project map, which paints over anything set on the screen behind it.
  const paint = `(() => { const css = (s) => getComputedStyle(document.querySelector(s));
    const share = document.body.appendChild(document.createElement('div')); share.className = 'cb-root cb-share';
    const out = {panel: css('#view-map section.panel').backgroundColor, text: css('#view-map .cb-root').color,
      share: getComputedStyle(share).color, root: getComputedStyle(document.documentElement).getPropertyValue('--bg').trim()};
    share.remove(); return out; })()`;
  const dark = await ev(paint);
  await ev("document.documentElement.dataset.theme = 'light'; true");
  const lit = await ev(paint);
  // P53-5: the fixtures room has no saved color, so the page paints the default room palette; its light card and canvas are the guide's.
  const roomLight = paletteVars(DEFAULT_SEED, "light"), rgb = (hex) => `rgb(${fromHex(hex).join(", ")})`;
  check("stamped light, the Workspace panel turns light with dark text", dark.panel !== lit.panel
    && lit.panel === rgb(roomLight["--room-card"]) && lit.text === rgb(roomLight["--room-ink"]), {dark, lit});
  check("...as do a share's text and the root's own tokens", lit.share === rgb(roomLight["--room-ink"]) && lit.root.toUpperCase() === roomLight["--room-canvas"], lit);
  await ev("document.querySelector('[data-tab=\"files\"]').click(); true");
  const files = await ev(paint);
  check("on the Files tab the panel stays light", files.panel === lit.panel, {lit, files});
  await ev("document.documentElement.dataset.theme = 'dark'; true");
} finally {
  await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`).catch(() => {}); ws.close();
}
check("no page error was thrown", errors.length === 0, errors);
console.log(`${checks - fails}/${checks} checks passed`);
process.exitCode = fails ? 1 : 0;      // let the loop drain: process.exit() while the socket is still closing is the Windows UV_HANDLE_CLOSING assert
