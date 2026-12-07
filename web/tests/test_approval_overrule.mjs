// Real DOM controls on fixture bytes; every permission POST is intercepted in the test tab.
import {openTab} from "../tools/cdp.mjs";
import {CDP_PORT} from "./cdp_port.mjs";
import {record} from "../tools/testboard.mjs";

const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1";
const port = Number(process.argv[3] || CDP_PORT);
if (!/[?&]fixtures=1\b/.test(base) || port === 9222) {
  console.error("ABORT: fixture URL and test Chrome port required"); process.exit(2);
}
const tab = await openTab(port);
const evaluate = async (expression) => {
  const out = await tab.send("Runtime.evaluate", {expression, returnByValue: true, awaitPromise: true});
  if (out.exceptionDetails) throw new Error(out.exceptionDetails.exception?.description || out.exceptionDetails.text);
  return out.result.value;
};
const until = async (expression) => {
  const deadline = performance.now() + 5000;
  do {
    if (await evaluate(expression)) return true;
    await new Promise((r) => setTimeout(r, 50));
  } while (performance.now() < deadline);
  return false;
};
let count = 0, failed = 0;
const check = (name, ok) => { count++; if (!ok) failed++; console.log(`${ok ? "PASS" : "FAIL"} ${name}`); };
try {
  await tab.send("Page.navigate", {url: base});
  if (!await until("Boolean(document.querySelector('.nav-item'))")) throw new Error("fixture page did not load");
  if (!await until("(async () => { const {room} = await import('/web/room.js'); return Boolean(room.state && room.bootId); })()")) {
    throw new Error("fixture room state did not load");
  }
  await evaluate(`(async () => {
    const {room, api} = await import('/web/room.js');
    const {mountAction} = await import('/web/panels/approval-overrule.js');
    const target = 'room:900001', digest = 'a'.repeat(64);
    const row = {approval: target, chair: 'fixture-chair', generation: 1, call_sha256: digest,
                 state: 'denied', mode: 'retry', available: true, arc: room.arc};
    const calls = [], preview = {approval: target, chair: row.chair, generation: 1,
      call_sha256: digest, state: 'denied', mode: 'retry',
      call: {tool_name: 'Write', tool_input: {content: '<img src=x onerror="window.overruleInjected=1">' + 'full-call-'.repeat(60)}}};
    const originalGet = api.getPrivate;
    let echo = 'valid';
    let dismissEcho = 'valid';
    const test = {perm: {approvals: [row], answered: [], due: 1}};     // the list read: {approvals, answered, due}, or an Error for a failed read
    api.getPrivate = async (url) => {
      if (!url.startsWith('/api/approvals/overrules')) return originalGet(url);
      if (test.perm instanceof Error) throw test.perm;
      return structuredClone(test.perm);
    };
    api.post = async (url, body) => {
      calls.push({url, body});
      if (url === '/api/approvals/preview') return structuredClone(preview);
      if (url === '/api/approvals/dismiss') {
        if (dismissEcho === 'wrong') return {id: 'room:900004', approval: 'room:900999', call_sha256: digest, state: 'dismissed'};
        return {id: 'room:900004', approval: body.approval, call_sha256: body.call_sha256, chair: row.chair, state: 'dismissed'};
      }
      if (url !== '/api/approvals/overrule') throw new Error('test refused unexpected POST ' + url);
      if (echo === 'missing') return {ok: true};
      if (echo === 'wrong') return {id: 'room:900002', approval: 'room:900999', call_sha256: digest, state: 'issued'};
      return {id: 'room:900002', approval: target, call_sha256: digest, chair: row.chair, state: 'issued', mode: 'retry'};
    };
    const host = document.createElement('section'); host.id = 'overrule-test'; document.body.appendChild(host);
    const reset = (next = row) => { host.replaceChildren(); mountAction(host, structuredClone(next), {api}); };
    // The open asks the dashboard counts beside the permission calls (index.html selectedDeskItems, same filter).
    const base = () => (room.state.desk || []).filter((a) => !room.arc || !a.arc || a.arc === room.arc).flatMap((a) => a.items || [])
      .filter((i) => (!i.arc || !room.arc || i.arc === room.arc) && (!i.state || i.state === 'open')).length;
    window.overruleTest = Object.assign(test, {room, api, row, calls, reset, host, base, setEcho: (x) => {echo = x;}, setDismissEcho: (x) => {dismissEcho = x;}});
    reset();
  })()`);
  await evaluate("document.querySelector('#overrule-test [data-overrule-preview]').click()");
  check("complete preview loads before permission can be issued", await until("Boolean(document.querySelector('#overrule-test [data-overrule-issue]'))"));
  check("preview retains content past the summary limit", await evaluate("document.querySelector('#overrule-test').textContent.includes('full-call-'.repeat(60))"));
  check("call preview renders inert text", await evaluate("!window.overruleInjected && !document.querySelector('#overrule-test img')"));
  await evaluate("document.querySelector('#overrule-test [data-overrule-issue]').click()");
  check("button echoes recorded target and raw digest", await until("overruleTest.calls.some(c=>c.url==='/api/approvals/overrule' && c.body.approval===overruleTest.row.approval && c.body.call_sha256===overruleTest.row.call_sha256)"));
  check("issued is distinct from allowed or ran", await evaluate("document.querySelector('#overrule-test').textContent.toLowerCase().includes('issued') && !document.querySelector('#overrule-test').textContent.toLowerCase().includes('ran successfully')"));

  await evaluate("overruleTest.reset(); document.querySelector('#overrule-test [data-overrule-preview]').click()");
  await until("Boolean(document.querySelector('#overrule-test [data-overrule-word]'))");
  await evaluate(`(() => { const x=document.querySelector('#overrule-test [data-overrule-word]'); x.value='please chimichanga';
    x.dispatchEvent(new Event('input', {bubbles:true})); document.querySelector('#overrule-test [data-overrule-reply]').click(); })()`);
  check("substring safe word never issues permission", await evaluate("overruleTest.calls.filter(c=>c.url==='/api/approvals/overrule').length===1"));
  await evaluate(`(() => { const x=document.querySelector('#overrule-test [data-overrule-word]'); x.value='  CHIMICHANGA  ';
    x.dispatchEvent(new Event('input', {bubbles:true})); document.querySelector('#overrule-test [data-overrule-reply]').click(); })()`);
  check("exact word uses the same bound endpoint", await until("overruleTest.calls.filter(c=>c.url==='/api/approvals/overrule').length===2"));
  check("word reply carries one target", await evaluate("overruleTest.calls.at(-1).body.approval===overruleTest.row.approval && overruleTest.calls.at(-1).body.body.trim().toLowerCase()==='chimichanga'"));

  for (const echo of ["missing", "wrong"]) {
    await evaluate(`overruleTest.setEcho('${echo}'); overruleTest.reset(); document.querySelector('#overrule-test [data-overrule-preview]').click()`);
    await until("Boolean(document.querySelector('#overrule-test [data-overrule-issue]'))");
    await evaluate("document.querySelector('#overrule-test [data-overrule-issue]').click()");
    check(`${echo} echo is visibly refused`, await until("/echo|record|mismatch|unreadable/i.test(document.querySelector('#overrule-test').textContent) && !/permission issued/i.test(document.querySelector('#overrule-test').textContent)"));
  }
  await evaluate("overruleTest.reset({...overruleTest.row,state:'expired'});");
  check("expired permission cannot be issued again", await evaluate("!document.querySelector('#overrule-test [data-overrule-issue]') || document.querySelector('#overrule-test [data-overrule-issue]').disabled"));
  await evaluate("overruleTest.reset({...overruleTest.row,available:false,reason:'legacy call has no complete input'});");
  check("legacy unavailable call has a visible reason", await evaluate("document.querySelector('#overrule-test').textContent.includes('no complete input') && !document.querySelector('#overrule-test [data-overrule-issue]')"));

  // Dismiss: a bound, echo-checked set-aside on a plain deny only. A held, issued or already-finished call never offers it.
  await evaluate("overruleTest.reset()");
  check("a denied call offers Dismiss", await evaluate("Boolean(document.querySelector('#overrule-test [data-dismiss]'))"));
  await evaluate("document.querySelector('#overrule-test [data-dismiss]').click()");
  check("Dismiss posts the bound target and digest", await until("overruleTest.calls.some(c=>c.url==='/api/approvals/dismiss' && c.body.approval===overruleTest.row.approval && c.body.call_sha256===overruleTest.row.call_sha256 && Object.keys(c.body).length===2)"));
  check("a matching echo settles the card as dismissed", await until("/dismissed/i.test(document.querySelector('#overrule-test').textContent) && !document.querySelector('#overrule-test [data-overrule-preview]')"));
  await evaluate("overruleTest.setDismissEcho('wrong'); overruleTest.reset(); document.querySelector('#overrule-test [data-dismiss]').click()");
  check("a wrong dismiss echo is visibly refused and leaves the call actionable", await until("/mismatch/i.test(document.querySelector('#overrule-test').textContent) && Boolean(document.querySelector('#overrule-test [data-overrule-preview]'))"));
  for (const state of ["issued", "consumed", "expired", "superseded"]) {
    await evaluate(`overruleTest.reset({...overruleTest.row,state:'${state}'})`);
    check(`a ${state} call offers no Dismiss`, await evaluate("!document.querySelector('#overrule-test [data-dismiss]')"));
  }
  await evaluate("overruleTest.reset({...overruleTest.row,state:'pending',mode:'held'})");
  check("a held original call offers no Dismiss", await evaluate("!document.querySelector('#overrule-test [data-dismiss]')"));
  await evaluate("overruleTest.reset({...overruleTest.row,state:'superseded',reason:'a later identical call was allowed'})");
  check("a superseded call says why", await evaluate("document.querySelector('#overrule-test').textContent.includes('a later identical call was allowed')"));

  await evaluate(`(async () => {
    overruleTest.setEcho('valid'); overruleTest.setDismissEcho('valid');
    const desk=await import('/web/panels/desk.js'), stream=await import('/web/panels/stream.js');
    const deskHost=document.createElement('div'), streamHost=document.createElement('div');
    deskHost.id='overrule-desk-test'; streamHost.id='overrule-stream-test'; document.body.append(deskHost,streamHost);
    desk.mount(deskHost); stream.mount(streamHost);
    overruleTest.room.emit('state', {...overruleTest.room.state, desk: []});
  })()`);
  if (!await until("/\\d+ of \\d+ shown/.test(document.querySelector('#overrule-stream-test .count')?.textContent || '')")) {
    throw new Error("synthetic Stream host did not finish loading");
  }
  await evaluate(`(() => {
    overruleTest.room.emit('append', {id: overruleTest.row.approval, seq: 900001, arc: overruleTest.room.arc,
      from:'room',to:['fixture-chair'],kind:'system',body:'synthetic permission deny',source:{type:'room'},
      meta:{event:'approval',decision:'deny',chair:'fixture-chair',call_sha256:overruleTest.row.call_sha256}});
  })()`);
  check("Decision Desk offers stalled permission control", await until("Boolean(document.querySelector('#overrule-desk-test [data-overrule-preview]'))"));
  check("red denied Stream row offers the same control", await until("Boolean(document.querySelector('#overrule-stream-test [data-overrule-preview]'))"));
  // One number everywhere: the Desk's own count, the nav badge and the dashboard card all read the same list, and a failed read is "+?".
  check("the Desk counts the permission call it lists", await until("/ 1 permission call( |$)/.test(document.querySelector('#overrule-desk-test .count')?.textContent || '')"));
  check("the nav badge and the dashboard card count it too", await until(`overruleTest.room.permDue.due === 1 && document.getElementById('navAskCount').textContent === String(overruleTest.base() + 1)
    && (document.querySelector('.desk-card strong')?.textContent || '').startsWith(overruleTest.base() + 1 + ' open')`));
  await evaluate(`overruleTest.perm = {approvals: [], answered: [{...overruleTest.row, approval: 'room:900003', state: 'superseded', reason: 'a later identical call was allowed'}], due: 0};
    overruleTest.room.emit('append', {id: 'room:900005', seq: 900005, arc: overruleTest.room.arc, from: 'room', to: ['room'], kind: 'system', body: 'x', meta: {event: 'approval_dismissed'}})`);
  check("nothing due: no permission card under Open and the count drops", await until("!document.querySelector('#overrule-desk-test .permission-list [data-overrule-preview]') && /0 permission calls/.test(document.querySelector('#overrule-desk-test .count').textContent) && document.getElementById('navAskCount').textContent === (overruleTest.base() || '') + ''"));
  await evaluate("document.querySelector('#overrule-desk-test [data-view=\"answered\"]').click()");
  check("Answered lists the history read-only", await until("document.querySelector('#overrule-desk-test .permission-list')?.textContent.includes('superseded') && !document.querySelector('#overrule-desk-test .permission-list [data-overrule-preview]')"));
  await evaluate("document.querySelector('#overrule-desk-test [data-view=\"open\"]').click(); overruleTest.perm = new Error('HTTP 403: X-Room-Token missing or stale');\n    overruleTest.room.emit('append', {id: 'room:900006', seq: 900006, arc: overruleTest.room.arc, from: 'room', to: ['room'], kind: 'system', body: 'x', meta: {event: 'approval_dismissed'}})");
  check("a failed read says unavailable, never zero", await until("/permission calls unavailable/.test(document.querySelector('#overrule-desk-test .count').textContent) && overruleTest.room.permDue.due === null && document.getElementById('navAskCount').textContent.endsWith('+?')"));
  // The real non-fixtures helper, on a synthetic token and an intercepted fetch: the private list read carries the token and refuses redirects.
  const privateRead = await evaluate(`(async () => {
    const {privateGet} = await import('/web/room.js');
    const seen = [], realFetch = window.fetch, metas = [...document.querySelectorAll('meta[name="room-token"]')];
    const added = metas.length ? null : document.head.appendChild(Object.assign(document.createElement('meta'), {name: 'room-token'}));   // a static server injects none
    if (added) metas.push(added);
    const metaWas = metas.map((m) => m.content), legacyWas = localStorage.getItem('tsar.token');
    let status = 200;
    window.fetch = async (path, init) => { seen.push({path, init}); return new Response(JSON.stringify({approvals: []}), {status}); };
    for (const m of metas) m.content = 'synthetic-token';      // token() takes the injected meta: the page's own token is never read or returned
    try {
      await privateGet('/api/approvals/overrules?arc=x');
      const stored = localStorage.getItem('tsar.token');        // R3: reading the token writes no copy
      for (const m of metas) m.content = '';                    // a page served without a token has none, and no stored fallback
      localStorage.setItem('tsar.token', JSON.stringify('synthetic-legacy'));
      await privateGet('/api/approvals/overrules?arc=x');
      const mine = seen.filter((s) => String(s.path).startsWith('/api/approvals/overrules'));      // the page makes its own calls too
      const bare = mine[1]?.init?.headers?.['X-Room-Token'];
      await import('/web/room.js?legacy=1');                    // a fresh load of the module removes a copy an earlier build left
      const removed = localStorage.getItem('tsar.token');
      status = 403; let refused = '';
      try { await privateGet('/api/approvals/overrules?arc=x'); } catch (e) { refused = e.message; }
      const init = mine[0]?.init || {};
      return {sent: init.headers?.['X-Room-Token'] === 'synthetic-token', redirect: init.redirect === 'error', noStore: init.cache === 'no-store',
        refused: refused !== '', stored, bare, removed};
    } finally { window.fetch = realFetch; metas.forEach((m, i) => { m.content = metaWas[i]; }); if (added) added.remove();
      if (legacyWas === null) localStorage.removeItem('tsar.token'); else localStorage.setItem('tsar.token', legacyWas); }
  })()`);
  check("the private list read sends the room token, no-store, and refuses redirects", privateRead.sent && privateRead.redirect && privateRead.noStore);
  check("a 403 on it names the refusal", privateRead.refused);
  check("R3: the token is never stored, a page without one sends none, and a fresh load removes an old copy",
    privateRead.stored === null && privateRead.bare === '' && privateRead.removed === null);
  check("no page exceptions", tab.errors.length === 0);
} finally {
  await tab.close();
}
record("approval_overrule", count - failed, count);
process.exitCode = failed ? 1 : 0;
