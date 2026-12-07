// orch#250 / P22-42: the Files tree is a connected hierarchy run left to right. An open folder's children sit in a column BESIDE
// its summary, direct files flow into balanced columns of at most 12 rows, closing a folder hides everything under it and keeps
// the state of the rest, a reveal lands inside the Files scrollport on both axes, and repository strings are escaped text.
// Run: node web/tests/run_page.mjs test_projectmap_tree.mjs http://127.0.0.1:<port>/web/index.html?fixtures=1   (a static server on the checkout)
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: requires fixtures=1");
const t = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(t.webSocketDebuggerUrl), pend = new Map(); let n = 0;
ws.onmessage = (m) => { const i = JSON.parse(m.data); if (pend.has(i.id)) pend.get(i.id)(i); };
await new Promise((r) => { ws.onopen = r; });
const send = (method, params = {}) => new Promise((r) => { pend.set(++n, r); ws.send(JSON.stringify({id: n, method, params})); });
const evaluate = async (expression) => {
  const {result: {result, exceptionDetails}} = await send("Runtime.evaluate", {awaitPromise: true, returnByValue: true, expression});
  if (exceptionDetails) throw new Error(JSON.stringify(exceptionDetails));
  return result.value;
};
await send("Network.enable"); await send("Network.setCacheDisabled", {cacheDisabled: true});
await send("Page.navigate", {url: base}); await new Promise((r) => setTimeout(r, 2500));

// The page-side checks, one set per (window width, UI scale). Geometry is read from the Files pane's own measured width.
const geometry = (width, scale) => `(async () => {
  const wait = (ms) => new Promise((r) => setTimeout(r, ms)), out = {};
  document.documentElement.style.setProperty('--ui-scale', '${scale}'); await wait(150);
  const pane = document.querySelector('[data-pane="files"]'), R = (el) => el.getBoundingClientRect();
  const dir = (p) => pane.querySelector('.projmap-dir[data-dir="' + p + '"]');
  out.paneWidth = Math.round(pane.querySelector('[data-out]').clientWidth);
  const room = dir('room'), sum = R(room.querySelector(':scope > summary')), kid = R(room.querySelector(':scope > .projmap-kids').firstElementChild);
  out.sideBySide = kid.left >= sum.right + 8 && kid.top < sum.bottom;
  const rootsEl = pane.querySelector('.projmap-roots'), cs = getComputedStyle(rootsEl);
  const inner = R(rootsEl).width - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);    // the bands fill the roots' content box
  out.bandWidths = [Math.round(inner), ...[...pane.querySelectorAll('.projmap-group')].map((g) => Math.round(R(g).width))];
  out.fullWidthBands = out.bandWidths.slice(1).every((w) => Math.abs(w - inner) <= 2);
  return out;
})()`;

let ok = false, got = {};
try {
  await send("Emulation.setDeviceMetricsOverride", {width: 1920, height: 1000, deviceScaleFactor: 1, mobile: false});
  got = await evaluate(`(async () => {
    const wait = (ms) => new Promise((r) => setTimeout(r, ms)), out = {};
    document.querySelector('.nav-item[data-go="map"]').click(); await wait(100);
    document.querySelector('[data-tab="files"]').click(); await wait(900);
    const pane = document.querySelector('[data-pane="files"]'), port = pane.querySelector('[data-out]');
    const R = (el) => el.getBoundingClientRect();
    const dir = (p) => pane.querySelector('.projmap-dir[data-dir="' + p + '"]');

    // 2. direct files flow into balanced columns of at most 12: 12 => 1; 13 => 7+6; 14 => 7+7; 25 => 9+9+7. Order kept, none lost or doubled.
    const cols = (p) => [...dir(p).querySelectorAll(':scope > .projmap-kids > .projmap-files .projmap-filecol')].map((c) => [...c.querySelectorAll('.projmap-file')].map((f) => f.dataset.path));
    const shape = (p, sizes, total) => {
      const c = cols(p), flat = c.flat();
      return JSON.stringify(c.map((x) => x.length)) === JSON.stringify(sizes) && flat.length === total && new Set(flat).size === total
        && flat.every((f, i) => f === p + '/file' + String(i).padStart(2, '0') + '.py');
    };
    out.chunking = {c12: shape('cols12', [12], 12), c13: shape('cols13', [7, 6], 13), c14: shape('dense', [7, 7], 14), c25: shape('cols25', [9, 9, 7], 25)};
    out.denseSideBySide = new Set([...dir('cols25').querySelectorAll('.projmap-filecol')].map((c) => Math.round(R(c).left))).size === 3;

    // 3. closing a folder hides every descendant and its outgoing rail; reopening brings them back, and sibling and descendant state survive.
    const room = dir('room'), roomSummary = room.querySelector(':scope > summary'), file = pane.querySelector('.projmap-file[data-path="room/server.py"]');
    const tests = dir('room/tests'), web = dir('web'), webWas = web.open;
    tests.open = true;
    roomSummary.click(); await wait(100);
    out.closedHides = room.open === false && file.offsetParent === null && getComputedStyle(roomSummary, '::after').content === 'none';
    roomSummary.click(); await wait(100);
    out.reopened = room.open === true && file.offsetParent !== null && tests.open === true && web.open === webWas;
    tests.open = false;

    // 1b. one rail smoke: an only child draws no vertical rail, a branch among siblings does.
    const only = dir('odd').querySelector(':scope > .projmap-kids > .projmap-files'), among = room.querySelector(':scope > .projmap-kids').firstElementChild;
    out.onlyChildNoRail = getComputedStyle(only, '::after').display === 'none' && getComputedStyle(among, '::after').display !== 'none';

    // 6. repository strings are text: a markup-like name with quotes is shown literally and creates no element.
    const odd = pane.querySelector('.projmap-file[data-path*="onclick"]');
    out.escaped = !!odd && odd.querySelector('.projmap-file-name').textContent === '<b onclick=x>"q\\'.py' && !pane.querySelector('.projmap-tree b');
    out.longEllipsis = (() => { const l = pane.querySelector('.projmap-file[title$="ellipsis-to-fit.py"] .projmap-file-name'); return !!l && l.scrollWidth > l.clientWidth; })();

    // 4. reveal, with the folders closed: a deep file, a root-level file, and a same-basename pair that must not cross-match.
    const qo = document.querySelector('[data-qo]');
    const reveal = async (q, pick) => {
      for (const d of pane.querySelectorAll('details')) if (d.dataset.dir !== undefined && !d.parentElement.matches('.projmap-group')) d.open = false;
      qo.dispatchEvent(new Event('focus')); await wait(300);
      qo.value = q; qo.dispatchEvent(new Event('input')); await wait(100);
      const btn = [...document.querySelectorAll('[data-qo-i]')].find((b) => pick(b.textContent)); btn.click(); await wait(900);
      const hits = pane.querySelectorAll('.projmap-hit'), pr = R(port), hr = hits.length ? R(hits[0]) : null;
      return {n: hits.length, path: hits[0]?.dataset.path, inView: !!hr && hr.left >= pr.left - 1 && hr.right <= pr.right + 1 && hr.top >= pr.top - 1 && hr.bottom <= pr.bottom + 1};
    };
    const deep = await reveal('test_x', (s) => s.includes('test_x'));
    const root = await reveal('AGENTS', (s) => s.includes('AGENTS'));
    const dup = await reveal('same', (s) => s.includes('dup/b/same.py'));
    out.reveal = {deep, root, dup};
    out.revealOk = deep.n === 1 && deep.path === 'room/tests/test_x.py' && deep.inView && root.n === 1 && root.path === 'AGENTS.md' && root.inView
      && dup.n === 1 && dup.path === 'dup/b/same.py' && dup.inView;
    return out;
  })()`);
  // 5 / 1: the geometry at the wide panes, then one tree check at a narrower pane and a larger UI scale.
  got.widths = {};
  for (const [w, s] of [[1280, 1], [1920, 1], [900, 1.5]]) {
    await send("Emulation.setDeviceMetricsOverride", {width: w, height: 1000, deviceScaleFactor: 1, mobile: false});
    got.widths[`${w}@${s}`] = await evaluate(geometry(w, s));
  }
  const g = Object.values(got.widths);
  ok = got.chunking.c12 && got.chunking.c13 && got.chunking.c14 && got.chunking.c25 && got.denseSideBySide && got.closedHides && got.reopened
    && got.onlyChildNoRail && got.escaped && got.longEllipsis && got.revealOk && g.length === 3 && g.every((x) => x.sideBySide && x.fullWidthBands);
} finally { await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`).catch(() => {}); ws.close(); }
console.log(`${ok ? "PASS" : "FAIL"} Files tree is a connected left-to-right hierarchy :: ${JSON.stringify(got)}`);
process.exitCode = ok ? 0 : 1;
