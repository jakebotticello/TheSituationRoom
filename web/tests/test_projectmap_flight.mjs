// oc#91: Project map reads are single-flight: two Redraw clicks make one /api/projectmap fetch; one after it settles reads again.
// P19 (Fable projectmap.js f9ba586e, QCA room:193946): a reveal waits on the CURRENT read (F1), only the newest diff open paints
// (F3), an arc switch closes the diff (F4), a failed read frees quick-open's "still being read" (F5), a non-Error rejection
// still paints (F6).
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: requires fixtures=1");
const t = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(t.webSocketDebuggerUrl), pend = new Map(); let n = 0;
ws.onmessage = (m) => { const i = JSON.parse(m.data); if (pend.has(i.id)) pend.get(i.id)(i); };
await new Promise((r) => { ws.onopen = r; });
const send = (method, params = {}) => new Promise((r) => { pend.set(++n, r); ws.send(JSON.stringify({id: n, method, params})); });
await send("Network.enable"); await send("Network.setCacheDisabled", {cacheDisabled: true});
await send("Page.navigate", {url: base}); await new Promise((r) => setTimeout(r, 2500));
let ok = false, got;
try {
  const {result: {result, exceptionDetails}} = await send("Runtime.evaluate", {awaitPromise: true, returnByValue: true, expression: `(async () => {
    const wait = (ms) => new Promise((r) => setTimeout(r, ms));
    const {api, room} = await import('/web/room.js'), get = api.get, seen = [];
    let hook = null;                                   // a per-test override: (path, call) -> response promise, or undefined
    api.get = async function (p, ...a) {
      if (!p.includes('/api/projectmap')) return get.call(this, p, ...a);
      seen.push(p); await wait(300);
      return (hook && hook(p)) || get.call(this, p, ...a);
    };
    const out = {};
    try {
      document.querySelector('.nav-item[data-go="map"]').click(); await wait(100);
      document.querySelector('[data-tab="files"]').click(); await wait(700);
      const pane = document.querySelector('[data-pane="files"]'), b = pane.querySelector('[data-redraw]'); seen.length = 0;
      b.click(); await wait(50); b.click(); await wait(800);
      const joined = seen.length; seen.length = 0;
      b.click(); await wait(800);
      out.joined = joined === 1; out.again = seen.length === 1; out.counts = [joined, seen.length];

      // F1: the Code map's "Show in Files" used while a Redraw is in flight waits for that read, finds the row and highlights it.
      // room/server.py is a file entity in codemap_v2.json and a row in PROJECTMAP.tree.
      document.querySelector('[data-tab="code"]').click(); await wait(700);
      const cmx = document.querySelector('[data-pane="code"]'), search = cmx.querySelector('.cmx-search');
      search.value = 'server.py'; search.dispatchEvent(new Event('input', {bubbles: true})); await wait(200);
      [...cmx.querySelectorAll('.cmx-side li button')].find((x) => x.textContent.includes('server.py'))?.click(); await wait(200);
      b.click(); await wait(50);
      [...cmx.querySelectorAll('.cmx-side .cmx-actions button')].find((x) => x.textContent === 'Show in Files')?.click();
      await wait(900);
      out.revealWaits = !!pane.querySelector('.projmap-hit') && !pane.textContent.includes("not in git's file list");

      // F3: two diff opens, the older answer landing last: only the newer paints.
      document.querySelector('[data-tab="git"]').click(); await wait(700);
      let calls = 0;
      hook = (p) => p.includes('view=diff') ? (async () => { const d = await get.call(api, p), who = ++calls === 1 ? 'STALE' : 'FRESH';
        if (calls === 1) await wait(500); return {...d, chair: who}; })() : undefined;
      const btn = document.querySelector('[data-pane="git"] [data-diff]');
      btn.click(); await wait(20); btn.click(); await wait(1500);
      const modal = document.querySelector('.projmap-diff');
      out.newestDiffWins = calls === 2 && modal.textContent.includes('FRESH') && !modal.textContent.includes('STALE');
      hook = null;

      // F6 + F5: a non-Error rejection paints in the tab, and quick-open then stops saying the lists are still being read.
      const qo = document.querySelector('[data-qo]'); qo.dispatchEvent(new Event('focus')); await wait(700);
      hook = () => Promise.reject('boom');
      b.click(); await wait(800); hook = null;
      out.nonErrorPaints = pane.querySelector('[data-sum]').textContent === 'not read' && pane.textContent.includes('boom');
      qo.value = 'zzzz-no-such'; qo.dispatchEvent(new Event('input')); await wait(50);
      out.quickOpenFreed = !document.querySelector('[data-qo-list]').textContent.includes('still being read');
      qo.value = ''; qo.dispatchEvent(new Event('input'));

      // F4: an arc switch closes the open diff.
      modal.hidden = false; const was = room.arc || '';
      room.setArc(was + '-other'); await wait(100);
      out.arcClosesDiff = modal.hidden === true;
      room.setArc(was); await wait(100);
    } finally { api.get = get; }
    return out;
  })()`});
  got = result?.value || exceptionDetails;
  ok = !exceptionDetails && ["joined", "again", "revealWaits", "newestDiffWins", "nonErrorPaints", "quickOpenFreed", "arcClosesDiff"].every((k) => got[k]);
} finally { await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`).catch(() => {}); ws.close(); }
console.log(`${ok ? "PASS" : "FAIL"} Project map single-flight, reveal, diff and failure paths :: ${JSON.stringify(got)}`);
process.exitCode = ok ? 0 : 1;
