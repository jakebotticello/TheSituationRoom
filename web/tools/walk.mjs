// walk.mjs — the walk runner (walk390 r3; orch 594502, REV 594465/594486): one headless Chrome at a true phone viewport,
// driven over --remote-debugging-pipe (no TCP port, nothing else can attach), on a fresh profile, through walk_proxy.mjs.
//   node web/tools/walk.mjs < spec.json  ->  one JSON result on stdout
// The daemon (room/walk.py) composes the spec and runs this inside a kill-on-close job; it is never run by hand.
// spec: {url, steps: [{op, ...}], device: {width, height, dpr, ua}, hosts: ["example.com"], profile, out_dir, stamp,
//        deadline_ms, read_bytes, total_read_bytes}  — and, from a test only: ports, allow, http (walk_proxy's seams).
// The fence here: a main-frame document (each redirect hop included) must be https on a listed host, by frame identity, so
// iframes are held only to the proxy; popups are closed as they open; downloads are denied; dialogs are dismissed.
// The viewport is Emulation.setDeviceMetricsOverride: --window-size clamps at 500 wide (probe, VAL 594253).
import {execFileSync, spawn} from "node:child_process";
import {mkdirSync, readFileSync, rmSync, writeFileSync} from "node:fs";
import path from "node:path";
import {pathToFileURL} from "node:url";
import {startProxy} from "./walk_proxy.mjs";

const CHROME = "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe";
const LOAD_MS = 30_000, WAIT_MAX_MS = 10_000, SETTLE_MS = 600, CONSOLE_MAX = 50, SHOT_MAX_H = 8000;
const NAME = /^[\w-]{1,40}$/;
const SWAPPING = /Execution context was destroyed|Cannot find context with specified id|Inspected target navigated or closed/;
const KEYS = {Enter: [13, "\r"], Tab: [9], Escape: [27], Backspace: [8], ArrowUp: [38], ArrowDown: [40], ArrowLeft: [37], ArrowRight: [39]};
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const J = JSON.stringify;

// One CDP connection over Chrome's pipe: fd 3 is Chrome's input, fd 4 its output, each message NUL-terminated.
// fail(err) ends it once (P23-66, QCA 595591 F1): every pending call and next() waiter rejects with err, later sends reject
// at once and later messages are dropped, so nothing waits on a dead Chrome or a blocked page. Either pipe closing or
// failing is a fail; so is the walk's deadline and Chrome's exit (walk() calls it). onFail hears the first.
export class Cdp {
  constructor(toChrome, fromChrome) {
    this.id = 0; this.pending = new Map(); this.listeners = new Set(); this.waiters = new Set(); this.out = toChrome;
    this.dead = null; this.onFail = null;
    let buf = "";
    fromChrome.on("data", (chunk) => {
      buf += chunk.toString("utf8");
      for (let i; (i = buf.indexOf("\0")) >= 0;) { const raw = buf.slice(0, i); buf = buf.slice(i + 1); this.receive(JSON.parse(raw)); }
    });
    for (const pipe of [toChrome, fromChrome]) {
      pipe.on("error", (e) => this.fail(new Error(`Chrome's pipe failed: ${e.message}`)));
      pipe.on("close", () => this.fail(new Error("Chrome closed its pipe")));
    }
  }
  fail(err) {
    if (this.dead) return;
    this.dead = err;
    for (const {rej} of this.pending.values()) rej(err);
    this.pending.clear();
    for (const stop of [...this.waiters]) stop(err);
    this.onFail?.(err);
  }
  receive(msg) {
    if (this.dead) return;
    if (msg.id && this.pending.has(msg.id)) {
      const {res, rej, method} = this.pending.get(msg.id); this.pending.delete(msg.id);
      return msg.error ? rej(new Error(`${method}: ${msg.error.message}`)) : res(msg.result);
    }
    for (const fn of this.listeners) fn(msg);
  }
  send(method, params = {}, sessionId) {
    if (this.dead) return Promise.reject(this.dead);
    return new Promise((res, rej) => {
      const id = ++this.id; this.pending.set(id, {res, rej, method});
      this.out.write(J({id, method, params, ...(sessionId ? {sessionId} : {})}) + "\0");
    });
  }
  // The next `method` event on `sessionId`, or a rejection after `ms` or at fail().
  next(method, sessionId, ms) {
    if (this.dead) return Promise.reject(this.dead);
    return new Promise((res, rej) => {
      const done = () => { clearTimeout(t); this.listeners.delete(fn); this.waiters.delete(stop); };
      const fn = (m) => { if (m.method === method && m.sessionId === sessionId) { done(); res(m.params); } };
      const stop = (err) => { done(); rej(err); };
      const t = setTimeout(() => { done(); rej(new Error(`${method} did not arrive in ${ms / 1000} s`)); }, ms);
      this.listeners.add(fn); this.waiters.add(stop);
    });
  }
}

// Why `url` may not be a main-frame document, or null when it may.
export function offList(url, spec) {
  let u;
  try { u = new URL(url); } catch { return `not a URL: ${url}`; }
  if (!(spec.http ? ["https:", "http:"] : ["https:"]).includes(u.protocol)) return `scheme ${u.protocol} is not allowed`;
  if (!spec.hosts.includes(u.host)) return `host ${u.host} is not on the room's list`;
  return null;
}

function cut(value, budget) {
  const s = typeof value === "string" ? value : J(value);
  const bytes = Buffer.byteLength(s);
  if (bytes <= budget.read && bytes <= budget.left) { budget.left -= bytes; return {value, truncated: false}; }
  const keep = Buffer.from(s).subarray(0, Math.max(0, Math.min(budget.read, budget.left))).toString("utf8");
  budget.left -= Buffer.byteLength(keep);
  return {value: keep, truncated: true};
}

// -> the result object. `seams.lookup` reaches the proxy; `seams.chrome` is the executable (tests).
export async function walk(spec, seams = {}) {
  const out = {ok: false, final_url: null, viewport: null, steps: [], shots: [], console: [], refusals: [], error: null};
  const proxy = await startProxy({ports: spec.ports, allow: spec.allow, http: spec.http, lookup: seams.lookup});
  out.refusals = proxy.refusals;                                   // the proxy's own record; main-frame and popup refusals join it
  mkdirSync(spec.profile, {recursive: true});
  mkdirSync(spec.out_dir, {recursive: true});
  const chrome = spawn(seams.chrome || CHROME, ["--headless=new", "--remote-debugging-pipe", `--user-data-dir=${spec.profile}`,
    `--proxy-server=http://127.0.0.1:${proxy.port}`, "--proxy-bypass-list=<-loopback>", "--disable-quic",
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp", "--no-first-run", "--no-default-browser-check",
    "--disable-extensions", "--disable-sync", "--disable-background-networking", "--disable-component-update",
    "--disable-default-apps", "about:blank"], {stdio: ["ignore", "ignore", "ignore", "pipe", "pipe"], windowsHide: true});
  const exited = new Promise((res) => chrome.once("exit", res));
  let ended = null, mainFrame = null;                              // a main-frame refusal ends the walk
  // The stop path (P23-66, QCA 595591 F1+F2): the deadline, a pipe failure or Chrome's exit before the walk is done stops
  // it mid-step. The step loses its race against `stopped`, the connection fails so nothing in flight can send again, and
  // the steps and shots so far come back with the named failure, inside the daemon's job ceiling.
  let stopWhy = null, done = false, rejectStop;
  const stopped = new Promise((_, rej) => { rejectStop = rej; });
  stopped.catch(() => {});
  const cdp = new Cdp(chrome.stdio[3], chrome.stdio[4]);
  const stop = (why) => { if (done || stopWhy) return; stopWhy = why; rejectStop(new Error(why)); cdp.fail(new Error(why)); };
  cdp.onFail = (err) => stop(err.message);
  chrome.once("exit", (code, signal) => cdp.fail(new Error(`Chrome exited (${code ?? signal})`)));
  const deadline = setTimeout(() => stop(`deadline of ${spec.deadline_ms} ms`), spec.deadline_ms);
  try {
    const known = new Set((await cdp.send("Target.getTargets")).targetInfos.map((t) => t.targetId));
    const {targetId} = await cdp.send("Target.createTarget", {url: "about:blank"});
    known.add(targetId);
    const {sessionId} = await cdp.send("Target.attachToTarget", {targetId, flatten: true});
    const s = (method, params) => cdp.send(method, params, sessionId);
    cdp.listeners.add((m) => {
      if (m.method === "Target.targetCreated" && m.params.targetInfo.type === "page" && !known.has(m.params.targetInfo.targetId)) {
        known.add(m.params.targetInfo.targetId);
        out.refusals.push({via: "popup", url: m.params.targetInfo.url, reason: "popups are closed as they open"});
        cdp.send("Target.closeTarget", {targetId: m.params.targetInfo.targetId}).catch(() => {});
      } else if (m.sessionId !== sessionId) {
        return;
      } else if (m.method === "Fetch.requestPaused") {
        const {requestId, frameId, request} = m.params;
        const why = frameId === mainFrame ? offList(request.url, spec) : null;
        if (!why) return void s("Fetch.continueRequest", {requestId}).catch(() => {});
        ended = ended || `main frame refused: ${why}`;
        out.refusals.push({via: "main-frame", url: request.url, reason: why});
        s("Fetch.failRequest", {requestId, errorReason: "BlockedByClient"}).catch(() => {});
      } else if (m.method === "Page.javascriptDialogOpening") {
        out.console.push(`dialog ${m.params.type} dismissed: ${m.params.message}`);
        s("Page.handleJavaScriptDialog", {accept: false}).catch(() => {});
      } else if (m.method === "Runtime.consoleAPICalled" && ["error", "warning"].includes(m.params.type) && out.console.length < CONSOLE_MAX) {
        out.console.push(`${m.params.type}: ${m.params.args.map((a) => a.value ?? a.description ?? a.type).join(" ")}`);
      } else if (m.method === "Runtime.exceptionThrown" && out.console.length < CONSOLE_MAX) {
        out.console.push(`exception: ${m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text}`);
      }
    });
    await cdp.send("Target.setDiscoverTargets", {discover: true});
    await cdp.send("Browser.setDownloadBehavior", {behavior: "deny"});
    await s("Page.enable"); await s("Runtime.enable");
    mainFrame = (await s("Page.getFrameTree")).frameTree.frame.id;
    const d = spec.device;
    await s("Emulation.setDeviceMetricsOverride", {width: d.width, height: d.height, deviceScaleFactor: d.dpr, mobile: true});
    await s("Emulation.setTouchEmulationEnabled", {enabled: true, maxTouchPoints: 5});
    if (d.ua) await s("Emulation.setUserAgentOverride", {userAgent: d.ua});
    await s("Fetch.enable", {patterns: [{resourceType: "Document", requestStage: "Request"}]});

    const ev = async (expression) => {
      const r = await s("Runtime.evaluate", {expression, returnByValue: true, awaitPromise: true});
      if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
      return r.result.value;
    };
    const budget = {read: spec.read_bytes, left: spec.total_read_bytes};
    const center = (sel) => ev(`(() => { const e = document.querySelector(${J(sel)}); if (!e) return null;
      e.scrollIntoView({block: "center", inline: "center", behavior: "instant"}); const r = e.getBoundingClientRect();
      return {x: r.x + r.width / 2, y: r.y + r.height / 2, tag: e.tagName.toLowerCase()}; })()`);
    const ops = {
      async goto({url}) {
        const why = offList(url, spec);
        if (why) { out.refusals.push({via: "main-frame", url, reason: why}); throw new Error(`refused: ${why}`); }
        const loaded = cdp.next("Page.loadEventFired", sessionId, LOAD_MS);
        loaded.catch(() => {});                                    // awaited below; a navigate that throws first must not leave it unhandled
        const r = await s("Page.navigate", {url});
        if (r.errorText) throw new Error(ended || `navigate: ${r.errorText}`);
        await loaded;
        return {url: await ev("location.href")};
      },
      async click({sel}) {
        const at = await center(sel);
        if (!at) throw new Error(`no element matches ${sel}`);
        for (const type of ["mouseMoved", "mousePressed", "mouseReleased"])
          await s("Input.dispatchMouseEvent", {type, x: at.x, y: at.y, button: "left", clickCount: 1});
        await sleep(SETTLE_MS);
        return at;
      },
      async type({sel, text}) {
        if (!(await ev(`(() => { const e = document.querySelector(${J(sel)}); if (!e) return false; e.focus(); return true; })()`)))
          throw new Error(`no element matches ${sel}`);
        await s("Input.insertText", {text});
        return {typed: text.length};
      },
      async press({key}) {
        const [code, text] = KEYS[key];
        await s("Input.dispatchKeyEvent", {type: "keyDown", key, code: key, windowsVirtualKeyCode: code, ...(text ? {text} : {})});
        await s("Input.dispatchKeyEvent", {type: "keyUp", key, code: key, windowsVirtualKeyCode: code});
        await sleep(SETTLE_MS);
        return {key};
      },
      async scroll({y, sel}) {
        if (sel !== undefined && !(await center(sel))) throw new Error(`no element matches ${sel}`);
        return {scroll_y: await ev(sel !== undefined ? "scrollY" : `(scrollTo(0, ${Number(y)}), scrollY)`)};
      },
      async wait({ms, sel}) {
        if (sel === undefined) { await sleep(Math.min(Number(ms), WAIT_MAX_MS)); return {waited_ms: Math.min(Number(ms), WAIT_MAX_MS)}; }
        for (const t0 = Date.now(); Date.now() - t0 < WAIT_MAX_MS; await sleep(200)) {
          try {
            if (await ev(`!!document.querySelector(${J(sel)})`)) return {found: sel};
          } catch (e) {
            if (!SWAPPING.test(e.message)) throw e;                // the previous step's navigation is replacing the document: poll again
          }
        }
        throw new Error(`${sel} did not appear in ${WAIT_MAX_MS / 1000} s`);
      },
      async read({sel, what = "text"}) {
        const got = await ev(`(() => { const all = document.querySelectorAll(${J(sel)}), e = all[0]; if (!e) return null;
          if (${J(what)} === "html") return {count: all.length, value: e.outerHTML};
          if (${J(what)} === "text") return {count: all.length, value: e.innerText};
          const r = e.getBoundingClientRect(), c = getComputedStyle(e);
          return {count: all.length, value: {x: r.x, y: r.y, width: r.width, height: r.height, display: c.display,
            overflow: c.overflow, font_size: c.fontSize, scroll_width: e.scrollWidth, client_width: e.clientWidth}}; })()`);
        if (!got) throw new Error(`no element matches ${sel}`);
        return {count: got.count, ...cut(got.value, budget)};
      },
      async shot({name, full = false}, i) {
        if (!NAME.test(name)) throw new Error(`shot name ${J(name)} is not 1-40 letters, digits, _ or -`);
        const params = {format: "png"};
        if (full) {
          const {cssContentSize: c} = await s("Page.getLayoutMetrics");
          Object.assign(params, {captureBeyondViewport: true, clip: {x: 0, y: 0, width: c.width, height: Math.min(c.height, SHOT_MAX_H), scale: 1}});
        }
        const file = path.join(spec.out_dir, `${spec.stamp}_${i}_${name}.png`);
        writeFileSync(file, Buffer.from((await s("Page.captureScreenshot", params)).data, "base64"));
        out.shots.push(file);
        return {file};
      },
    };
    const steps = [{op: "goto", url: spec.url}, ...spec.steps];
    for (const [i, step] of steps.entries()) {
      try {
        if (stopWhy || ended) throw new Error(stopWhy || ended);
        const result = await Promise.race([ops[step.op](step, i), stopped]);
        if (ended) throw new Error(ended);
        out.steps.push({i, op: step.op, ok: true, result});
      } catch (e) {
        out.steps.push({i, op: step.op, ok: false, error: e.message});
        out.error = `step ${i} (${step.op}): ${e.message}`;
        break;
      }
    }
    out.final_url = await ev("location.href").catch(() => null);
    out.viewport = await ev(`({width: innerWidth, height: innerHeight, client_width: document.documentElement.clientWidth,
      dpr: devicePixelRatio, phone_media: matchMedia("(max-width: ${d.width}px)").matches})`).catch(() => null);
    if (stopWhy) out.error = out.error || stopWhy;                 // a stop while reading these is a failed walk, not one with no metadata
    out.ok = !out.error;
    done = true;                                                   // from here Chrome closing is the walk ending, not a failure
    await Promise.race([cdp.send("Browser.close"), sleep(3000)]).catch(() => {});
  } catch (e) {
    out.error = out.error || e.message;
  } finally {
    done = true;
    clearTimeout(deadline);
    try { execFileSync("taskkill", ["/PID", String(chrome.pid), "/T", "/F"], {stdio: "ignore"}); } catch { /* already gone */ }
    await Promise.race([exited, sleep(5000)]);
    await proxy.close();
    for (let n = 0; n < 10; n++) { try { rmSync(spec.profile, {recursive: true, force: true}); break; } catch { await sleep(300); } }
  }
  return out;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  let out;
  try { out = await walk(JSON.parse(readFileSync(0, "utf8"))); } catch (e) { out = {ok: false, error: `walk runner: ${e.message}`}; }
  process.stdout.write(J(out), () => process.exit(0));
}
