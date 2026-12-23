// test_switch_stamps.mjs — P54-50 Fix 3: the room-switch timing stamps. The old page logs `switch_start` and carries one id to the target in
// the URL (?_sw=); the new page adopts it, cleans the address, and logs ONE `switch` line after two animation frames following its state
// and boot-id paint: request names are paths only (a query can carry a token) and the line stays within the frame's 600-char cap.
// Also pins the page's entry points: openRoomWindow and openSteward stamp before they navigate, and openSteward before its identity probe. Fixtures only.
import {openTab} from "../tools/cdp.mjs";
import {CDP_PORT} from "./cdp_port.mjs";

const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1";
const port = Number(process.argv[3] || CDP_PORT);
if (!/[?&]fixtures=1\b/.test(base) || port === 9222) throw new Error("Fixture URL and test Chrome port required");
const tab = await openTab(port);
const evaluate = async (expression) => {
  const out = await tab.send("Runtime.evaluate", {expression, returnByValue: true, awaitPromise: true});
  if (out.exceptionDetails) throw new Error(out.exceptionDetails.exception?.description || out.exceptionDetails.text);
  return out.result.value;
};
let got;
try {
  await tab.send("Page.navigate", {url: base});
  await evaluate(`(async () => { const {room} = await import('/web/room.js'); for (let i = 0; i < 100 && !room.state; i++) await new Promise((r) => setTimeout(r, 50)); })()`);
  got = await evaluate(`(async () => {
    const fresh = () => import('/web/switchstamp.js?case=' + Date.now() + Math.random());
    const out = {}, check = async (name, fn) => { try { out[name] = !!(await fn()); } catch (e) { out[name] = false; out[name + 'Err'] = String(e); } };
    const capture = (m) => { const lines = []; m.out.line = (t) => lines.push(t); return lines; };

    await check('beginLogsAndCarriesOneId', async () => {
      const m = await fresh(), lines = capture(m);
      const sw = m.begin('tsar', 'steward', 1766291000000), url = m.withId('http://127.0.0.1:8790/', sw);
      const u = new URL(url);
      return sw === 'tsar-steward-1766291000000' && lines.length === 1 && lines[0] === 'switch_start from=tsar to=steward sw=' + sw + ' at=1766291000000'
        && u.origin === 'http://127.0.0.1:8790' && u.searchParams.get('_sw') === sw;
    });
    await check('idIsSanitized', async () => {
      const m = await fresh(); capture(m);
      return /^[\\w.-]+$/.test(m.begin('a b', 'c/d?x=1', 5));
    });
    await check('cancelNamesTheId', async () => {
      const m = await fresh(), lines = capture(m); m.cancel('s1'); return lines[0] === 'switch_cancel sw=s1';
    });
    await check('adoptTakesTheIdAndCleansTheAddress', async () => {
      const keep = location.href;
      history.replaceState(null, '', location.pathname + '?fixtures=1&_sw=tsar-steward-9&x=1');
      const m = await fresh(); m.adopt();
      const q = new URLSearchParams(location.search), cleaned = !q.has('_sw') && q.get('fixtures') === '1' && q.get('x') === '1';
      const text = m.line('tsar', 'dashboard', {}, []);
      history.replaceState(null, '', keep);
      return cleaned && text.startsWith('switch room=tsar sw=tsar-steward-9 t0=');
    });
    await check('aBadIdIsDroppedNotLogged', async () => {
      const keep = location.href;
      history.replaceState(null, '', location.pathname + '?fixtures=1&_sw=' + encodeURIComponent('a b<script>'));
      const m = await fresh(); m.adopt();
      const text = m.line('tsar', 'dashboard', {}, []);
      history.replaceState(null, '', keep);
      return text.includes(' sw=- ') && !text.includes('script');
    });
    await check('noIdLeavesTheAddressAlone', async () => {
      const keep = location.href, m = await fresh(); m.adopt();
      return location.href === keep && m.line('tsar', 'dashboard', {}, []).includes(' sw=- ');
    });
    await check('marksAreFirstWriteWins', async () => {
      const m = await fresh(); m.mark('start'); const first = m.line('r', 'v', {}, []).match(/ start=(\\d+) /)?.[1];
      await new Promise((r) => setTimeout(r, 30)); m.mark('start');
      return first !== undefined && m.line('r', 'v', {}, []).match(/ start=(\\d+) /)?.[1] === first;
    });
    await check('lineHasEveryLegAndNamesPathsOnly', async () => {
      const m = await fresh(); ['start', 'events', 'state_sent', 'state_recv', 'content'].forEach((n) => m.mark(n));
      const nav = {responseStart: 41.4, domContentLoadedEventEnd: 880.6};
      const res = [
        {name: 'http://127.0.0.1:8790/web/slow.js?token=SECRET#frag', startTime: 10, requestStart: 400, responseStart: 9000, duration: 9100},
        {name: 'http://127.0.0.1:8790/api/state', startTime: 20, requestStart: 30, responseStart: 2230, duration: 2300},
        {name: 'http://127.0.0.1:8790/web/hidden.js', startTime: 5, requestStart: 0, responseStart: 0, duration: 50},
      ];
      const text = m.line('tsar', 'dashboard', nav, res);
      return /^switch room=tsar sw=- t0=\\d+ html=41 dcl=881 start=\\d+ events=\\d+ state_sent=\\d+ state_recv=\\d+ content=\\d+ view=dashboard res=3 slow=/.test(text)
        && text.includes('/web/slow.js:390/8600/9100,/api/state:10/2200/2300,/web/hidden.js:-/-/50') && !text.includes('SECRET') && !text.includes('?') && !text.includes('frag');
    });
    await check('lineStaysWithinTheFrameCap', async () => {
      const m = await fresh(), res = Array.from({length: 300}, (_, i) => ({name: 'http://127.0.0.1:8790/web/panels/a-very-long-module-name-' + i + '.js', startTime: 1, requestStart: 2, responseStart: 3, duration: 1000 + i}));
      const text = m.line('tsar', 'dashboard', {}, res);
      return text.length <= 600 && text.startsWith('switch ') && text.includes('res=300');
    });
    await check('contentWaitsTwoFramesThenReportsOnce', async () => {
      const m = await fresh(), lines = capture(m), real = window.requestAnimationFrame, queued = [];
      window.requestAnimationFrame = (fn) => { queued.push(fn); return queued.length; };
      Object.defineProperty(document, 'visibilityState', {value: 'visible', configurable: true});      // a hidden tab reports on a timer instead
      try {
        m.painted('tsar', 'dashboard'); m.painted('tsar', 'dashboard');
        const none = lines.length === 0 && queued.length === 1;
        queued.shift()(); const stillNone = lines.length === 0 && queued.length === 1;
        queued.shift()(); const one = lines.length === 1 && /^switch room=tsar sw=- /.test(lines[0]) && / content=\\d+ view=dashboard /.test(lines[0]);
        m.painted('tsar', 'dashboard');
        return none && stillNone && one && lines.length === 1 && queued.length === 0;
      } finally { window.requestAnimationFrame = real; delete document.visibilityState; }
    });
    await check('theFrameBridgeIsUsedWhenPresentAndNeverRequired', async () => {
      const m = await fresh(), sent = [], realInfo = console.info;
      console.info = () => {};
      try {
        m.out.line('switch no bridge');                                              // no pywebview here: console only, no throw
        window.pywebview = {api: {stamp: (t) => sent.push(t)}};
        m.out.line('switch with bridge');
        window.pywebview = {api: {stamp: () => { throw new Error('bridge down'); }}};
        m.out.line('switch bridge throws');                                          // a failing bridge never stops the switch
      } finally { console.info = realInfo; delete window.pywebview; }
      return sent.length === 1 && sent[0] === 'switch with bridge';
    });
    await check('linesBeforeTheBridgeWaitAndGoOutInOrderOnReady', async () => {
      const m = await fresh(), sent = [], realInfo = console.info, shown = [];
      console.info = (t) => shown.push(t);
      try {
        for (let i = 1; i <= 10; i++) m.out.line('held ' + i);                         // no bridge yet: console now, the log when it is ready
        window.pywebview = {api: {stamp: (t) => { if (t.startsWith('held ')) sent.push(t); if (t === 'held 3') throw new Error('bridge down'); }}};
        window.dispatchEvent(new Event('pywebviewready'));
        window.dispatchEvent(new Event('pywebviewready'));                              // a second ready sends nothing twice
        m.out.line('held 11');                                                         // with the bridge up a line goes straight out
      } finally { console.info = realInfo; delete window.pywebview; }
      const want = [1, 2, 3, 4, 5, 6, 7, 8, 11].map((i) => 'held ' + i);              // bounded at 8 held; a throwing line costs only itself
      return JSON.stringify(sent) === JSON.stringify(want) && shown.filter((t) => t.startsWith('held ')).length === 11;
    });
    const page = await (await fetch('/web/index.html')).text();
    await check('openRoomWindowStampsThenNavigatesWithTheId', () => /function openRoomWindow\\(id\\) \\{[^]*?location\\.assign\\(sw\\.withId\\(origin \\+ "\\/", sw\\.begin\\(currentRoomId, id\\)\\)\\)/.test(page));
    await check('openStewardStampsBeforeTheIdentityProbe', () => {
      const at = (s) => page.indexOf(s), fn = at('async function openSteward()');
      return fn > 0 && at('sw.begin(currentRoomId, "steward")') > fn && at('sw.begin(currentRoomId, "steward")') < at('await fetch(url + "api/identity"')
        && page.includes('sw.cancel(id); showView("steward")') && page.includes('location.assign(sw.withId(url, id))');
    });
    await check('contentIsStampedFromTheStatusPaintAfterTheState', () => page.includes('if (st.hasState && st.bootId) sw.painted(room.state?.room_id || "-", activeView)'));
    return out;
  })()`);
} finally { await tab.close(); }
const failed = Object.entries(got || {}).filter(([k, v]) => !k.endsWith("Err") && v !== true), errors = tab.errors;
console.log(`${failed.length || errors.length ? "FAIL" : "PASS"} switch stamps :: ${JSON.stringify(got)}`);
if (errors.length) console.error(errors.join("\n"));
process.exitCode = failed.length || errors.length ? 1 : 0;
