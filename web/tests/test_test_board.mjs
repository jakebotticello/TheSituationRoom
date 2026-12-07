// Run: node web/tests/test_test_board.mjs [url]   (headless Chrome on :9333 first; see web/tools/shot.mjs)
// Records its result on the test board as web.test_board (web/tools/testboard.mjs).
// The test board panel on FIXTURES: sections, one line per suite, red for a failed and for an unreadable
// suite, and a `tests` push turning a red row green. Counts DOM ELEMENTS, never text grep.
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
await ev(`import('/web/room.js').then(({room}) => room.setArc('HARNESS_tsar'))`);

const board = `(() => { const p = document.querySelector('section[data-panel=tests]'); if (!p) return null;
  return {sections: [...p.querySelectorAll('.tsec h4')].map((h) => h.textContent),
          rows: [...p.querySelectorAll('.trow')].map((r) => ({ok: r.classList.contains('ok'), lbl: r.querySelector('.lbl').textContent, cnt: r.querySelector('.cnt').textContent,
            rev: r.querySelector('.rev')?.textContent || '', stale: r.querySelector('.stale')?.title || ''})),
          sum: p.querySelector('[data-sum]').textContent}; })()`;
const a = await ev(board);
check("the panel is in the cockpit", a !== null, a && a.sum);
if (a) {
  check("two sections, room then web", JSON.stringify(a.sections) === '["room","web"]', a.sections);
  check("one row per suite: 6", a.rows.length === 6, a.rows.length);
  check("red rows first in their section, the failed one shows 13/14", a.rows[0]?.lbl === "writes" && !a.rows[0].ok && a.rows[0].cnt === "13/14", a.rows[0]);
  check("an unreadable suite is a red row with its reason, not a missing one",
        a.rows.some((r) => !r.ok && r.lbl === "web.broadcast_supersede" && /unreadable/.test(r.cnt)), a.rows.filter((r) => !r.ok));
  check("the summary counts the red and the stale", a.sum === "6 suites · 2 red · 1 stale", a.sum);
  // P10-7: a row names the revision it ran on; one from another checkout is marked stale with the daemon's reason.
  const bridge = a.rows.find((r) => r.lbl === "bridge"), spawn = a.rows.find((r) => r.lbl === "spawn");
  check("a row shows its revision, + when the run was dirty", bridge?.rev === "198c48b9+" && spawn?.rev === "1d09332f", {bridge: bridge?.rev, spawn: spawn?.rev});
  check("only the other-checkout row is stale, and it says why", /another checkout/.test(bridge?.stale) && spawn?.stale === "" && a.rows.filter((r) => r.stale).length === 1, a.rows.filter((r) => r.stale));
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
  check("another arc shows only its own test row", ownArc.rows.length === 1 && ownArc.rows[0].lbl === "b_only", ownArc.rows);
  await ev(`import('/web/room.js').then(({room}) => room.setArc('HARNESS_tsar'))`);
  check("returning to tsar restores its test rows", (await ev(board))?.rows.length === 6);
  await sleep(17000);                                   // fixtures push: writes goes green at t+20s
  const b = await ev(board);
  check("a tests push turns the red suite green", b.rows.find((r) => r.lbl === "writes")?.ok === true && b.sum === "6 suites · 1 red · 1 stale", {writes: b.rows.find((r) => r.lbl === "writes"), sum: b.sum});
}
if (logs.length) { console.log("PAGE CONSOLE:\n" + logs.join("\n")); fails++; } else console.log("page console: clean");
console.log(fails ? `\n${fails} FAILED` : "\nALL PASS");
record("test_board", checks - fails, checks);
await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`); ws.close();
setTimeout(() => process.exit(fails ? 1 : 0), 300);
