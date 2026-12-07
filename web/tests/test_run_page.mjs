// test_run_page.mjs — the page-test runner (web/tests/run_page.mjs; cc1#15, cc1#18, oc#56) with a fake Chrome and stub tests:
// no real Chrome, no page. A killed, hung or failing run must leave no stale green and no process of the runner's own.
// Run: node web/tests/test_run_page.mjs
import {mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync, existsSync} from "node:fs";
import {spawn} from "node:child_process";
import net from "node:net";
import path from "node:path";
import {fileURLToPath} from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const scratch = path.join(HERE, "../../_scratch"); mkdirSync(scratch, {recursive: true});
const tmp = mkdtempSync(path.join(scratch, "tmp_run_page_")), board = path.join(tmp, "board"); mkdirSync(board);
process.env.ROOM_TESTS_BOARD = board;                                   // the runner's PUBLIC board, before it is imported
const {runPage, checkArgs} = await import("./run_page.mjs");
const {isFixturesUrl} = await import("./fixtures_url.mjs");

let fails = 0, checks = 0;
const check = (name, ok, got) => { console.log(`${ok ? "PASS" : "FAIL"} ${name}${got !== undefined ? " :: " + JSON.stringify(got) : ""}`); checks++; if (!ok) fails++; };
const alive = (pid) => { try { process.kill(pid, 0); return true; } catch { return false; } };
const freePort = () => new Promise((res) => { const s = net.createServer().listen(0, "127.0.0.1", () => { const p = s.address().port; s.close(() => res(p)); }); });
const row = () => { const f = path.join(board, "web.stub.json"); return existsSync(f) ? JSON.parse(readFileSync(f, "utf8")) : null; };
const stub = (body) => { const f = path.join(tmp, "test_stub.mjs"); writeFileSync(f, `// record("stub"\n${body}`); return f; };
const privateRow = (ok, passed, total) => `import {writeFileSync} from "node:fs"; import path from "node:path";
writeFileSync(path.join(process.env.ROOM_TESTS_BOARD, "web.stub.json"), JSON.stringify({suite: "web.stub", label: "stub", ok: ${ok}, passed: ${passed}, total: ${total}}));\n`;
let chromePid = null;
const fakeChrome = async () => { const c = spawn(process.execPath, ["-e", "setTimeout(() => {}, 600000)"], {stdio: "ignore", windowsHide: true}); chromePid = c.pid; return c.pid; };
const run = async (body, extra = {}) => { chromePid = null; rmSync(path.join(board, "web.stub.json"), {force: true});
  return runPage({script: stub(body), port: await freePort(), spawnChrome: fakeChrome, ...extra}); };

// ---- the shared predicate is the page's own: exactly fixtures=1 ----
check("fixtures predicate: exactly 1 passes, in any position",
  isFixturesUrl("http://127.0.0.1:8787/?fixtures=1") && isFixturesUrl("http://x/web/chair.html?chair=c1&fixtures=1&a=2"));
check("fixtures predicate: 1.5, 10, 1x, '1 ', empty, absent and garbage fail",
  ["fixtures=1.5", "fixtures=10", "fixtures=1x", "fixtures=1%20", "fixtures=", "other=1"].every((q) => !isFixturesUrl(`http://127.0.0.1:8787/?${q}`)) && !isFixturesUrl("not a url"));

// ---- arguments ----
const refuses = (...argv) => { try { checkArgs(argv); return false; } catch (e) { return e.message; } };
check("args: a good test and a fixtures URL are accepted", checkArgs(["test_away.mjs", "http://127.0.0.1:8787/?fixtures=1"]).script.endsWith("test_away.mjs"));
check("args: the real-page test, a path, a non-test and a missing file are refused",
  /real page/.test(refuses("test_redirect_error.mjs")) && refuses("../tools/testboard.mjs") && refuses("run_page.mjs") && refuses("test_nope_nothing.mjs"));
check("args: a loose fixtures URL is refused", /fixtures/.test(refuses("test_away.mjs", "http://127.0.0.1:8787/?fixtures=1.5")));

// ---- a hung test: timeout, red row, nothing left running ----
{
  const pidFile = path.join(tmp, "child.pid").replace(/\\/g, "/");
  const out = await run(`import {writeFileSync} from "node:fs"; writeFileSync("${pidFile}", String(process.pid)); setInterval(() => {}, 1000);\n`, {timeoutMs: 1500});
  await new Promise((r) => setTimeout(r, 300));
  check("hung test: reported as a timeout", out.code === 124, out);
  check("hung test: the board holds a RED row, not the last green", row()?.ok === false, row());
  check("hung test: its Chrome and the test are both dead", chromePid && !alive(chromePid) && !alive(Number(readFileSync(pidFile, "utf8"))), {chromePid});
}
// ---- a pass the run did not finish clean stays red ----
{
  const out = await run(privateRow(true, 5, 5) + "process.exit(3);\n");
  check("a green row from a test that exited non-zero is not published", out.code === 3 && row()?.ok === false, {out, row: row()});
}
// ---- a clean pass is published ----
{
  const out = await run(privateRow(true, 5, 5));
  check("a clean pass is published to the board", out.code === 0 && row()?.ok === true && row()?.passed === 5, {out, row: row()});
  check("a clean run leaves no Chrome of its own", chromePid && !alive(chromePid));
}
// ---- a failing run publishes its real counts ----
{
  const out = await run(privateRow(false, 2, 3) + "process.exit(1);\n");
  check("a failing run publishes its own counts", out.code === 1 && row()?.ok === false && row()?.passed === 2 && row()?.total === 3, row());
}
// ---- an occupied port is refused, never attached to ----
{
  const port = await freePort(); const s = net.createServer().listen(port, "127.0.0.1"); await new Promise((r) => s.once("listening", r));
  let launched = false, msg = "";
  try { await runPage({script: stub("\n"), port, spawnChrome: async () => { launched = true; return 0; }}); } catch (e) { msg = e.message; }
  s.close();
  check("an occupied port is refused with no Chrome launched", /occupied/.test(msg) && !launched, msg);
}

rmSync(tmp, {recursive: true, force: true});
console.log(fails ? `\n${fails} FAILED` : "\nALL PASS");
setTimeout(() => process.exit(fails ? 1 : 0), 200);
