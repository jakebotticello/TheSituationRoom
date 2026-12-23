// Run: node web/tests/test_test_board.mjs [url] [port]   (headless Chrome on :9333 first; see web/tools/shot.mjs)
// Records its result on the test board as web.test_board (web/tools/testboard.mjs).
// The test board panel on FIXTURES: sections, one card per suite (failed and unreadable first), a `tests` push turning
// a red card green, then Dismiss and Undo with api.post stubbed in the page. Counts DOM ELEMENTS, never text grep.
import {record} from "../tools/testboard.mjs";
import {CDP_PORT} from "./cdp_port.mjs";
const [url = "http://127.0.0.1:8787/?fixtures=1", port = CDP_PORT] = process.argv.slice(2);
if (!/[?&]fixtures=1\b/.test(url)) { console.error("ABORT: not a fixtures URL"); process.exit(2); }
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let fails = 0, checks = 0;
const check = (name, ok, got) => { console.log(`${ok ? "PASS" : "FAIL"} ${name}${got !== undefined ? " :: " + JSON.stringify(got) : ""}`); checks++; if (!ok) fails++; };

const t = await (await fetch(`http://127.0.0.1:${port}/json/new?${encodeURIComponent(url)}`, {method: "PUT"})).json();
const ws = new WebSocket(t.webSocketDebuggerUrl);
let id = 0; const pending = new Map(); const logs = [];
ws.addEventListener("message", (m) => { const msg = JSON.parse(m.data);
  if (msg.id && pending.has(msg.id)) { const {res, rej} = pending.get(msg.id); pending.delete(msg.id); msg.error ? rej(new Error(msg.error.message)) : res(msg.result); }
  if (msg.method === "Runtime.exceptionThrown") logs.push("EXCEPTION " + (msg.params.exceptionDetails.exception?.description || msg.params.exceptionDetails.text));
  if (msg.method === "Runtime.consoleAPICalled" && msg.params.type === "error") logs.push("console.error " + msg.params.args.map((a) => a.value ?? a.description).join(" ")); });
await new Promise((r) => ws.addEventListener("open", r));
const send = (method, params = {}) => new Promise((res, rej) => { const i = ++id; pending.set(i, {res, rej}); ws.send(JSON.stringify({id: i, method, params})); });
await send("Runtime.enable");
const ev = async (expr) => { const r = await send("Runtime.evaluate", {expression: expr, returnByValue: true, awaitPromise: true});
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text); return r.result.value; };
await sleep(4500);
await ev(`import('/web/room.js').then(({room}) => { room.setArc('HARNESS_tsar'); document.querySelector('[data-go="tests"]').click(); })`);

const board = `(() => { const p = document.querySelector('section[data-panel=tests]'); if (!p) return null;
  return {sections: [...p.querySelectorAll('.tsec h4')].map((h) => h.textContent),
          rows: [...p.querySelectorAll('.trow')].map((r) => ({ok: r.classList.contains('ok'), lbl: r.querySelector('.lbl').textContent,
            status: r.querySelector('.status')?.textContent || '', cnt: r.querySelector('.cnt')?.textContent || '',
            err: r.querySelector('.read-error')?.textContent || '', rev: r.querySelector('.rev')?.textContent || '', stale: r.querySelector('.stale')?.title || ''})),
          sum: [...p.querySelectorAll('[data-sum] li')].map((li) => li.textContent).join(' · ')}; })()`;
const a = await ev(board);
check("the panel is in the cockpit", a !== null, a && a.sum);
if (a) {
  check("two sections, Room then Web", JSON.stringify(a.sections) === '["Room","Web"]', a.sections);
  check("one card per suite: 6", a.rows.length === 6, a.rows.length);
  check("failed first in its section, then by name", a.rows.slice(0, 4).map((r) => r.lbl).join() === "writes,bridge,shim,spawn", a.rows.map((r) => r.lbl));
  check("the failed suite reads Failed with its fraction", a.rows[0]?.status === "Failed" && !a.rows[0].ok && a.rows[0].cnt === "13/14 passed", a.rows[0]);
  check("an unreadable suite is a red card with its reason, not a missing one",
        a.rows.some((r) => !r.ok && r.lbl === "web.broadcast_supersede" && r.status === "Unreadable" && /unreadable/.test(r.err)), a.rows.filter((r) => !r.ok));
  check("the summary counts attention and stale", a.sum === "6 suites · 2 need attention · 1 stale", a.sum);
  // P10-7: a card names the revision it ran on; one from another checkout is marked stale with the daemon's reason.
  const bridge = a.rows.find((r) => r.lbl === "bridge"), spawn = a.rows.find((r) => r.lbl === "spawn");
  check("a card shows its revision, + when the run was dirty", bridge?.rev === "198c48b9+" && spawn?.rev === "1d09332f", {bridge: bridge?.rev, spawn: spawn?.rev});
  check("only the other-checkout card is stale, and it says why", /another checkout/.test(bridge?.stale) && spawn?.stale === "" && a.rows.filter((r) => r.stale).length === 1, a.rows.filter((r) => r.stale));
  await ev(`import('/web/room.js').then(({room}) => {
    room.state.tests_by_arc = {Spare_Board: []};
    room.setArc('Spare_Board'); room.emit('state', room.state);
  })`);
  const otherArc = await ev(`(() => { const p = document.querySelector('section[data-panel=tests]');
    return {rows: p.querySelectorAll('.trow').length, label: p.querySelector('.tests')?.textContent.trim()}; })()`);
  check("another arc with no runs shows its own empty state",
        otherArc.rows === 0 && otherArc.label === "No test runs on Spare_Board", otherArc);
  await ev(`import('/web/room.js').then(({room}) => {
    room.state.tests_by_arc.Spare_Board = [{...room.state.tests[0], suite: 'room.b_only', label: 'b_only', ok: true}];
    room.emit('state', room.state);
  })`);
  const ownArc = await ev(board);
  check("another arc shows only its own test card", ownArc.rows.length === 1 && ownArc.rows[0].lbl === "b_only", ownArc.rows);
  const emptyWeb = await ev(`document.querySelector('section[data-panel=tests] [data-section=web] .empty')?.textContent || ''`);
  check("a section with no results says so", emptyWeb === "No Web suites have reported a result.", emptyWeb);
  await ev(`import('/web/room.js').then(({room}) => room.setArc('HARNESS_tsar'))`);
  check("returning to tsar restores its cards", (await ev(board))?.rows.length === 6);
  await sleep(17000);                                   // fixtures push: writes goes green at t+20s
  const b = await ev(board);
  check("a tests push turns the red suite green", b.rows.find((r) => r.lbl === "writes")?.ok === true && b.sum === "6 suites · 1 need attention · 1 stale", {writes: b.rows.find((r) => r.lbl === "writes"), sum: b.sum});

  // Dismiss and Undo on rows of the test's own, after the fixtures' one push.
  try {
    await ev(`import('/web/room.js').then(({room, api}) => {
      const ran_at = new Date().toISOString();
      const rows = () => [
        {suite: 'room.writes', file: 'room.writes.json', sig: '1:1', section: 'room', label: 'writes', passed: 13, total: 14, ok: false, ran_at},
        {suite: 'room.spawn', file: 'room.spawn.json', sig: '2:1', section: 'room', label: 'spawn', passed: 19, total: 19, ok: true, ran_at},
        {suite: 'web.a_long_suite_name_that_needs_the_full_row', file: 'web.long.json', sig: '3:1', section: 'web', ok: false, error: 'unreadable: Expecting value: line 1 column 1'},
      ];
      room.state.tests = rows(); room.state.tests_by_arc.Catchall_Board = rows().slice(0, 1);
      const rig = window.rig = {room, posts: [], reply: null, echo: null, gate: null};
      rig.hold = () => { let go; rig.gate = new Promise((r) => { go = r; }); return () => { rig.gate = null; go(); }; };   // a reply in flight
      rig.publish = () => room.emit('tests', room.state.tests);
      api.post = async (path, body) => { rig.posts.push({path, body}); await rig.gate; if (rig.reply) throw new Error(rig.reply);
        return {event: 'room:1', arc: body.arc, suite: body.suite, sig: body.sig, action: body.undo ? 'undo' : 'dismiss', why: body.undo ? null : body.why, ...rig.echo}; };
      rig.q = (s) => document.querySelector('section[data-panel=tests] ' + s);
      rig.writes = () => rig.room.state.tests.find((r) => r.suite === 'room.writes');
      rig.type = (text) => { const box = rig.q('[data-why]'); box.value = text; box.dispatchEvent(new Event('input', {bubbles: true})); };
      rig.submit = () => rig.q('form[data-reason] [type=submit]').click();
      room.emit('state', room.state);
    })`);
    const fit = await ev(`(() => { const name = [...document.querySelectorAll('section[data-panel=tests] .lbl')].find((h) => /full_row/.test(h.textContent));
      return {name: name.getBoundingClientRect().width, card: name.closest('.trow').getBoundingClientRect().width}; })()`);
    check("a long unreadable name keeps the full card row", fit.name > fit.card * 0.85, fit);
    const opened = await ev(`(() => { rig.q('[data-open-dismiss="room.writes.json"]').click(); return document.activeElement?.matches('[data-why]') === true; })()`);
    check("Dismiss opens the reason box with focus", opened);
    const typing = await ev(`(async () => {
      rig.type('flaky'); const box = rig.q('[data-why]'); box.setSelectionRange(1, 3);
      Object.assign(rig.writes(), {passed: 14, ok: true, sig: '1:2'}); rig.room.emit('tests', rig.room.state.tests); rig.room.emit('state', rig.room.state);
      return {same: document.activeElement === box && box.isConnected, sel: [box.selectionStart, box.selectionEnd]};
    })()`);
    check("a push while typing keeps the box and its selection", typing.same && typing.sel.join() === "1,3", typing);
    const refused = await ev(`(async () => {
      rig.reply = 'a newer result than the one on the card'; rig.submit(); await new Promise((r) => setTimeout(r, 50));
      return {post: rig.posts[0], value: rig.q('[data-why]')?.value, error: rig.q('form[data-reason] [role=alert]')?.textContent,
        focused: document.activeElement?.matches('[data-why]'), green: rig.q('[data-why]')?.closest('.trow').classList.contains('ok')};
    })()`);
    check("the post carries the project and the result the box was opened on",
          refused.post?.path === "/api/tests/dismiss" && JSON.stringify(refused.post.body) === '{"arc":"HARNESS_tsar","suite":"room.writes","sig":"1:1","why":"flaky"}', refused.post);
    check("a refusal shows by the box, the reason kept, even after the suite went green",
          refused.value === "flaky" && /newer result/.test(refused.error) && refused.focused === true && refused.green === true, refused);
    const wrong = await ev(`(async () => {
      rig.reply = null; const seen = [];
      for (const echo of [{arc: 'Catchall_Board'}, {why: 'someone else'}]) {
        rig.echo = echo; rig.q('form[data-reason] [type=submit]')?.click(); await new Promise((r) => setTimeout(r, 50));
        seen.push({value: rig.q('[data-why]')?.value, error: rig.q('form[data-reason] [role=alert]')?.textContent || ''});
      }
      rig.echo = null; return seen;
    })()`);
    check("an echo for another project or reason is not a confirmation", wrong.every((w) => w.value === "flaky" && /does not match/.test(w.error)), wrong);
    const switched = await ev(`(async () => {
      rig.room.setArc('Catchall_Board'); const there = !!rig.q('[data-why]');
      rig.room.setArc('HARNESS_tsar'); return {there, back: rig.q('[data-why]')?.value};
    })()`);
    check("the reason stays with its own project", switched.there === false && switched.back === "flaky", switched);
    const cancelled = await ev(`(() => {
      Object.assign(rig.writes(), {passed: 13, ok: false}); rig.q('[data-cancel]').click();
      return {box: !!rig.q('[data-why]'), focus: document.activeElement?.dataset?.openDismiss};
    })()`);
    check("Cancel returns focus to the card's Dismiss", !cancelled.box && cancelled.focus === "room.writes.json", cancelled);
    const confirmed = await ev(`(async () => {
      rig.reply = null; rig.q('[data-open-dismiss="room.writes.json"]').click(); rig.type('  known flake  '); rig.submit();
      await new Promise((r) => setTimeout(r, 50));
      const group = rig.q('[data-section=room] details.gone');            // nothing published yet: the echo alone moves the card
      return {why: rig.posts.at(-1)?.body.why,box: !!rig.q('[data-why]'), open: group?.open, title: group?.querySelector('summary').textContent,
        focus: document.activeElement?.dataset?.undo, sum: [...rig.q('[data-sum]').children].map((li) => li.textContent)};
    })()`);
    check("a confirmed dismissal moves to the open Dismissed group before any publish, on Undo",
          confirmed.why === "known flake" && !confirmed.box && confirmed.open === true && confirmed.title === "Dismissed Results (1)"
          && confirmed.focus === "room.writes" && confirmed.sum.join("|") === "3 suites|1 need attention|1 dismissed", confirmed);
    const undone = await ev(`(async () => {
      rig.writes().dismissed = {by: 'jake', why: 'known flake', event: 'room:1'}; rig.publish();   // the board catches up
      rig.q('[data-undo="room.writes"]').click(); await new Promise((r) => setTimeout(r, 50));
      return {post: rig.posts.at(-1)?.body,focus: document.activeElement?.dataset?.openDismiss, group: !!rig.q('details.gone')};
    })()`);
    check("a confirmed Undo restores the card before any publish, on Dismiss", undone.post?.undo === true && undone.focus === "room.writes.json" && !undone.group, undone);
    const inflight = await ev(`(async () => {
      delete rig.writes().dismissed; rig.publish();
      rig.q('[data-open-dismiss="room.writes.json"]').click(); rig.type('late'); const release = rig.hold(); rig.submit();
      const cancelOff = rig.q('[data-cancel]').disabled;
      rig.writes().sig = '1:9'; rig.publish(); release(); await new Promise((r) => setTimeout(r, 50));
      return {cancelOff, gone: !!rig.q('details.gone'), box: !!rig.q('[data-why]'),
        status: rig.q('[data-open-dismiss="room.writes.json"]')?.closest('.trow').querySelector('.status').textContent};
    })()`);
    check("Cancel is off while the reply is in flight", inflight.cancelOff === true, inflight);
    check("a reply for an older result leaves the newer one alone", inflight.gone === false && inflight.box === false && inflight.status === "Failed", inflight);
    const stays = await ev(`(async () => {
      const other = document.body.appendChild(document.createElement('input'));
      rig.q('[data-open-dismiss="room.writes.json"]').click(); rig.type('away'); const release = rig.hold(); rig.submit();
      other.focus(); release(); await new Promise((r) => setTimeout(r, 50));
      other.blur(); rig.writes().dismissed = {by: 'jake', why: 'away', event: 'room:3'}; rig.publish();
      const focus = document.activeElement.dataset.fk || document.activeElement.tagName;
      other.remove(); delete rig.writes().dismissed; rig.publish(); return focus;
    })()`);
    check("focus that left the Board is not pulled back later", stays === "BODY", stays);
    const held = await ev(`(async () => {
      rig.q('[data-open-dismiss="room.writes.json"]').click(); rig.writes().passed = 12; rig.room.emit('tests', rig.room.state.tests);
      const count = () => rig.q('[data-why]').closest('.trow').querySelector('.cnt').textContent;
      const before = count(); document.activeElement.blur(); await new Promise((r) => setTimeout(r, 50));
      return {before, after: count()};
    })()`);
    check("a held push paints once focus leaves the box", held.before === "13/14 passed" && held.after === "12/14 passed", held);
    await send("Emulation.setDeviceMetricsOverride", {width: 430, height: 900, deviceScaleFactor: 1, mobile: false});
    await sleep(300);
    const narrow = await ev(`[...document.querySelectorAll('section[data-panel=tests] .tgrid')].map((g) => getComputedStyle(g).gridTemplateColumns.split(' ').length)`);
    check("compact width is one column", narrow.length > 0 && narrow.every((n) => n === 1), narrow);
    // P54-1 (orch#571): the dashboard's Test Board card and the Tests menu badge count a red that is not dismissed, as the board does.
    const counts = await ev(`(async () => {
      const wait = (ms) => new Promise((r) => setTimeout(r, ms)), tests = rig.room.state.tests;
      const read = async () => { rig.room.emit('state', rig.room.state); await wait(150);
        const card = document.querySelector('.tests-summary');
        return {badge: document.getElementById('navTestCount').textContent, status: card?.querySelector('.preview-status')?.textContent || '',
          titles: [...(card?.querySelectorAll('.cc-pair') || [])].map((p) => p.title),
          lights: [...(card?.querySelectorAll('.health-light') || [])].map((l) => l.classList.contains('bad') ? 'bad' : l.classList.contains('ok') ? 'ok' : 'neutral').join()}; };
      document.querySelector('[data-go="dashboard"]').click(); await wait(300);
      const out = {open: await read()};
      tests.find((r) => r.suite === 'room.writes').dismissed = {by: 'jake', why: 'flake', event: 'room:9'};
      out.oneDismissed = await read();
      tests.find((r) => r.file === 'web.long.json').dismissed = {by: 'jake', why: 'old', event: 'room:10'};
      out.allDismissed = await read();
      return out;
    })()`);
    check("an undismissed red counts on the card and the badge", counts.open.badge === "2" && /2 need attention/.test(counts.open.status) && counts.open.lights === "bad,ok,bad", counts.open);
    check("a dismissed red leaves the card, its light and the badge", counts.oneDismissed.badge === "1" && /1 need attention/.test(counts.oneDismissed.status)
          && counts.oneDismissed.lights === "neutral,ok,bad", counts.oneDismissed);
    check("with every red dismissed the badge clears and the card does not say all green",
          counts.allDismissed.badge === "" && /none need attention/.test(counts.allDismissed.status) && !/all green/.test(counts.allDismissed.status), counts.allDismissed);
    check("a section with dismissed reds is titled a neutral count, never green",
          counts.oneDismissed.titles.join("|") === "room: 2 suites, none need attention|web: 1 of 1 need attention"
          && counts.allDismissed.titles.every((t) => /none need attention/.test(t) && !/green/.test(t)), {one: counts.oneDismissed.titles, all: counts.allDismissed.titles});
  } catch (e) { check("the dismiss cases ran", false, e.message); }
}
if (logs.length) { console.log("PAGE CONSOLE:\n" + logs.join("\n")); fails++; } else console.log("page console: clean");
console.log(fails ? `\n${fails} FAILED` : "\nALL PASS");
record("test_board", checks - fails, checks);
await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`); ws.close();
setTimeout(() => process.exit(fails ? 1 : 0), 300);
