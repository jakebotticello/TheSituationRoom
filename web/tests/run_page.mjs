// run_page.mjs — the one way to run a page test: cc1#15, cc1#18, oc#56 (P19 Test tooling; oc 201689, 201747; REV 201737).
//   node web/tests/run_page.mjs test_<name>.mjs [url]
// It owns the whole run, so a killed, hung or crashed page test leaves no stale green and no test Chrome of its own:
//  · the test is a test_*.mjs in this folder, and the URL (if given) is exactly the fixtures page (fixtures_url.mjs);
//    test_redirect_error.mjs needs the real page and is run directly, never here;
//  · CDP port 9333, loopback only. An occupied port is refused, never attached to or killed (9222 is the owner's Chrome);
//  · it launches a headless Chrome on a unique profile under _scratch/wt and kills only the pids it started, on a normal
//    exit, a timeout or SIGINT/SIGTERM. A hard kill of this process runs no cleanup: its Chrome can stay (named residual);
//  · a test that records to the board gets a RED row first, so a kill can't leave the last green. The test itself records
//    to a private board; only this runner publishes its rows, and only after the test exits 0.
import {execFileSync, spawn} from "node:child_process";
import {copyFileSync, existsSync, mkdirSync, readFileSync, readdirSync, renameSync, rmSync} from "node:fs";
import net from "node:net";
import path from "node:path";
import {fileURLToPath, pathToFileURL} from "node:url";
import {DIR as PUBLIC_BOARD, record} from "../tools/testboard.mjs";
import {CDP_PORT} from "./cdp_port.mjs";
import {isFixturesUrl} from "./fixtures_url.mjs";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const REPO = path.resolve(HERE, "../..");
const CHROME = "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe";
const TIMEOUT_MS = 300_000;
const NEEDS_THE_REAL_PAGE = new Set(["test_redirect_error.mjs"]);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

export function checkArgs(argv) {
  const [name, url, ...extra] = argv;
  if (!name || extra.length) throw new Error("usage: node web/tests/run_page.mjs test_<name>.mjs [url]");
  if (!/^test_[\w.-]+\.mjs$/.test(name) || name.includes("..")) throw new Error(`${name} is not a test_*.mjs in web/tests`);
  if (NEEDS_THE_REAL_PAGE.has(name)) throw new Error(`${name} needs the real page: run it directly, not through the runner`);
  if (!existsSync(path.join(HERE, name))) throw new Error(`${name} is not in web/tests`);
  if (url !== undefined && !isFixturesUrl(url)) throw new Error(`not the fixtures page (fixtures must be exactly 1): ${url}`);
  return {script: path.join(HERE, name), url};
}

const label = (script) => path.basename(script).replace(/^test_/, "").replace(/\.mjs$/, "");
const records = (script) => readFileSync(script, "utf8").includes(`record("${label(script)}"`);   // not every page test records
const killTree = (pid) => { try { execFileSync("taskkill", ["/PID", String(pid), "/T", "/F"], {stdio: "ignore"}); } catch { /* already gone */ } };
const listening = (port) => new Promise((res) => {
  const s = net.connect(port, "127.0.0.1"); s.once("connect", () => { s.destroy(); res(true); }); s.once("error", () => res(false));
});

async function launchChrome(port, profile) {
  const child = spawn(CHROME, ["--headless=new", `--remote-debugging-port=${port}`, `--user-data-dir=${profile}`,
    "--window-size=1600,1000", "--no-first-run", "about:blank"], {stdio: "ignore", windowsHide: true});
  const gone = new Promise((res) => child.once("exit", () => res(false)));
  const up = (async () => { for (let i = 0; i < 100; i++) { if (await listening(port)) return true; await sleep(150); } return false; })();
  if (!(await Promise.race([up, gone]))) { killTree(child.pid); throw new Error("the test Chrome did not come up"); }
  return child.pid;
}

// Run one page test. -> {code, why}. `spawnChrome(port, profile) -> pid` and `timeoutMs` are the test seams.
export async function runPage({script, url, port = CDP_PORT, spawnChrome = launchChrome, timeoutMs = TIMEOUT_MS}) {
  if (await listening(port)) throw new Error(`port ${port} is occupied: not attached to, not killed`);
  // Always under a _scratch\wt tree (gitignored, so a run that dies before its cleanup adds nothing to a freeze's hashes).
  const inTree = REPO.includes(`${path.sep}_scratch${path.sep}wt${path.sep}`);
  const base = path.join(REPO, "_scratch", ...(inTree ? [] : ["wt"]), "_cdp");
  const profile = path.join(base, `cdp_${process.pid}_${Date.now().toString(36)}`), priv = path.join(profile, "board");
  mkdirSync(priv, {recursive: true});
  const started = Date.now();
  if (records(script)) record(label(script), 0, 0);                    // red until this runner publishes a pass
  let chrome = null, child = null, over = false;
  const cleanup = () => { for (const pid of [child?.pid, chrome]) if (pid) killTree(pid); chrome = null; };
  const onSignal = () => { over = true; cleanup(); process.exit(130); };
  process.once("SIGINT", onSignal); process.once("SIGTERM", onSignal); process.once("exit", cleanup);
  try {
    chrome = await spawnChrome(port, profile);
    const env = {...process.env, ROOM_TESTS_BOARD: priv, CDP_PORT: String(port)};
    child = spawn(process.execPath, [script, ...(url ? [url, String(port)] : [])], {env, stdio: "inherit", windowsHide: true});
    const out = await new Promise((res) => {
      const timer = setTimeout(() => { killTree(child.pid); res({code: 124, why: `timeout after ${timeoutMs} ms`}); }, timeoutMs);
      child.once("exit", (code) => { clearTimeout(timer); res({code: code ?? 1, why: code === 0 ? "" : `exit ${code}`}); });
      child.once("error", (e) => { clearTimeout(timer); res({code: 1, why: String(e)}); });
    });
    if (!over) {                                                        // a green is published only after a clean exit
      mkdirSync(PUBLIC_BOARD, {recursive: true});
      for (const f of readdirSync(priv).filter((n) => /^web\..+\.json$/.test(n))) {
        const row = JSON.parse(readFileSync(path.join(priv, f), "utf8"));
        if (out.code !== 0 && row.ok) continue;                         // a pass the run did not finish clean stays red
        const tmp = path.join(PUBLIC_BOARD, `${f}.tmp`); copyFileSync(path.join(priv, f), tmp); renameSync(tmp, path.join(PUBLIC_BOARD, f));
      }
    }
    return {...out, ms: Date.now() - started};
  } finally {
    cleanup();
    process.removeListener("SIGINT", onSignal); process.removeListener("SIGTERM", onSignal); process.removeListener("exit", cleanup);
    try { rmSync(profile, {recursive: true, force: true}); } catch { /* a handle still closing: _scratch is gitignored */ }
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  try {
    const {code, why} = await runPage(checkArgs(process.argv.slice(2)));
    if (why) console.error(`run_page: ${why}`);
    process.exit(code);
  } catch (e) { console.error(`run_page: ${e.message}`); process.exit(2); }
}
