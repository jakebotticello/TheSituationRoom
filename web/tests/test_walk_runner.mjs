// test_walk_runner.mjs — walk390: the walk runner (web/tools/walk.mjs + walk_proxy.mjs) in a real headless Chrome, against
// loopback fixtures. Run: node web/tests/test_walk_runner.mjs   (no Chrome first: the runner starts its own, over a pipe)
// The spec here uses the proxy's test seams the daemon never composes: http, the fixtures' exact host:port exceptions, and
// the TRAP port as an ACCEPTED port, so a refusal there is the proxy's address check, not its port check (REV 594486).
// Fence controls (orch 594502 B): each refused request is (1) attempted by code that demonstrably ran (the page, the
// iframe and the service worker each report "attempt:<name>" before they fetch), (2) recorded as the PROXY's refusal with
// its reason and address, and (3) never reaches the trap server, which counts every hit. A browser-policy failure would
// show as an attempt with no proxy refusal, and fails here.
import dns from "node:dns";
import {EventEmitter} from "node:events";
import {mkdtempSync, readFileSync, rmSync} from "node:fs";
import http from "node:http";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import {nonPublic, resolve, startProxy} from "../tools/walk_proxy.mjs";
import {Cdp, offList, walk} from "../tools/walk.mjs";

let fails = 0, checks = 0;
const check = (name, ok, got) => { checks++; if (!ok) fails++; console.log(`${ok ? "PASS" : "FAIL"} ${name}${ok || got === undefined ? "" : " :: " + JSON.stringify(got)}`); };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const until = async (cond, ms = 5000) => { for (const t0 = Date.now(); !cond() && Date.now() - t0 < ms;) await sleep(20); };

// ---- unit: the address check ----
for (const a of ["127.0.0.1", "10.1.2.3", "100.64.0.1", "169.254.169.254", "172.16.5.4", "192.168.1.1", "0.0.0.0", "224.0.0.1",
  "255.255.255.255", "::1", "::", "fc00::1", "fd12::1", "fe80::1", "ff02::1", "::ffff:127.0.0.1", "::ffff:7f00:1", "::127.0.0.1",
  "64:ff9b::a00:1", "64:ff9b:1::a00:1", "64:ff9b:1:ffff::1", "2002:c0a8:101::1", "not-an-ip"]) check(`non-public ${a}`, nonPublic(a) === true);
for (const a of ["93.184.216.34", "8.8.8.8", "2606:4700::1111", "::ffff:8.8.8.8", "2002:0808:0808::1", "64:ff9b::808:808"])
  check(`public ${a}`, nonPublic(a) === false);
const fake = async (host) => ({"mixed.test": [{address: "93.184.216.34", family: 4}, {address: "127.0.0.1", family: 4}],
  "private.test": [{address: "10.0.0.5", family: 4}], "public.test": [{address: "93.184.216.34", family: 4}], "empty.test": []})[host]
  ?? dns.promises.lookup(host, {all: true});
check("resolve: one private answer among public ones refuses", (await resolve("mixed.test", fake)).reason === "non-public address 127.0.0.1");
check("resolve: a public answer is the address connected to", (await resolve("public.test", fake)).addr === "93.184.216.34");
check("resolve: an empty answer refuses", (await resolve("empty.test", fake)).reason === "dns: empty answer");
check("resolve: a failed lookup refuses", /^dns: /.test((await resolve("nosuch.invalid", fake)).reason || ""));
{
  const calls = [], p = await startProxy({lookup: fake, connect: (port, host) => {
    calls.push([port, host]); const up = new EventEmitter(); up.destroy = () => {}; setImmediate(() => up.emit("error", new Error("fake"))); return up;
  }});
  const tunnel = (target) => new Promise((res) => {
    let reply = "";
    const s = net.connect(p.port, "127.0.0.1", () => s.write(`CONNECT ${target} HTTP/1.1\r\nHost: ${target}\r\n\r\n`));
    s.on("data", (d) => { reply += d; }); s.on("close", () => res(reply)); s.on("error", () => res(reply));
  });
  await tunnel("public.test:443");
  check("proxy: a CONNECT goes to the address it checked, never the name", calls.length === 1 && calls[0][0] === 443 && calls[0][1] === "93.184.216.34", calls);
  check("proxy: mixed answers refuse before any connect", /^HTTP\/1\.1 403/.test(await tunnel("mixed.test:443")) && calls.length === 1, calls);
  check("proxy: a port other than 443 refuses", /^HTTP\/1\.1 403/.test(await tunnel("public.test:8443")) && calls.length === 1
    && p.refusals.some((r) => r.port === 8443 && /not accepted/.test(r.reason)), p.refusals);
  await p.close();
}
{ // P23-66 (QCA 595519 F1): a CONNECT the browser drops while its lookup is in flight dials nothing; the control, kept open, dials once
  let release, lookups = 0;
  const latch = new Promise((r) => { release = r; });
  const calls = [], p = await startProxy({lookup: async (host, o) => { lookups++; await latch; return fake(host, o); },
    connect: (port, host) => { calls.push([port, host]); const up = new EventEmitter(); up.destroy = () => {}; setImmediate(() => up.emit("error", new Error("fake"))); return up; }});
  const open = () => { const s = net.connect(p.port, "127.0.0.1", () => s.write("CONNECT public.test:443 HTTP/1.1\r\nHost: public.test:443\r\n\r\n")); s.on("error", () => {}); return s; };
  const dropped = open();
  await until(() => lookups === 1);
  dropped.destroy();
  await sleep(200);                                                // the proxy sees the close while the lookup still waits
  release();
  await sleep(200);
  check("proxy: a CONNECT closed during its lookup dials nothing", lookups === 1 && calls.length === 0, {lookups, calls});
  const kept = open();
  await until(() => calls.length === 1);
  check("proxy: control, the same CONNECT kept open dials the checked address once", calls.length === 1 && calls[0][1] === "93.184.216.34", calls);
  kept.destroy();
  await p.close();
}
{ // P23-66 (QCA 595591 F1): a closed pipe fails the connection once; pending calls, waiters and later sends all reject with it
  const to = new EventEmitter(), from = new EventEmitter();
  to.write = () => true;
  const cdp = new Cdp(to, from);
  let heard = null;
  cdp.onFail = (e) => { heard = e.message; };
  const settle = (pr) => pr.then(() => "resolved", (e) => e.message);
  const pending = settle(cdp.send("Page.enable")), waiter = settle(cdp.next("Page.loadEventFired", "s", 60_000));
  from.emit("close");
  cdp.fail(new Error("a second cause"));
  const got = {pending: await pending, waiter: await waiter, later: await settle(cdp.send("Page.reload")), heard,
    waiters: cdp.waiters.size, pendingLeft: cdp.pending.size};
  check("Cdp: a closed pipe rejects the pending call, the waiter and a later send, once", got.pending === "Chrome closed its pipe"
    && got.waiter === got.pending && got.later === got.pending && got.heard === got.pending && !got.waiters && !got.pendingLeft, got);
}
check("offList: https on a listed host only", offList("https://a.com/x", {hosts: ["a.com"]}) === null
  && /scheme/.test(offList("http://a.com/", {hosts: ["a.com"]})) && /not on the room's list/.test(offList("https://b.a.com/", {hosts: ["a.com"]})));

// ---- fixtures ----
const hits = {trap: [], side: []};
const listen = (handler) => new Promise((res) => { const s = http.createServer(handler); s.listen(0, "127.0.0.1", () => res(s)); });
const trap = await listen((req, res) => { hits.trap.push(req.url); res.end("trap"); });
const TRAP = trap.address().port;
const side = await listen((req, res) => {
  hits.side.push(req.url);
  if (req.url === "/frame") {
    res.setHeader("content-type", "text/html");
    return res.end(`<script>parent.postMessage("attempt:frame", "*");
      fetch("http://127.0.0.1:${TRAP}/frame", {mode: "no-cors"}).then(() => parent.postMessage("frame:ok", "*"), () => parent.postMessage("frame:err", "*"));</script>`);
  }
  res.end("side main frame");
});
const SIDE = side.address().port;
const PROBES = {literal: `http://127.0.0.1:${TRAP}/literal`, tunnel: `https://127.0.0.1:${TRAP}/tunnel`, localhost: `http://localhost:${TRAP}/localhost`,
  v6: `http://[::1]:${TRAP}/v6`, metadata: `http://169.254.169.254:${TRAP}/metadata`, mixed: `http://mixed.test:${TRAP}/mixed`,
  private: `http://private.test:${TRAP}/private`};
const page = (MAIN) => `<!doctype html><meta name=viewport content="width=device-width,initial-scale=1">
<style>body{margin:0;font:16px sans-serif} #w{width:100%} @media (max-width:400px){#w{background:rgb(255,0,0)}}</style>
<div id=w>wide</div><button id=btn onclick="this.textContent='clicked'">tap</button><input id=in oninput="echo.textContent=this.value"><p id=echo></p>
<a id=pop href="/" target=_blank>pop</a> <a id=off href="http://127.0.0.1:${SIDE}/">off</a> <a id=redir href="/redir">redir</a>
<iframe src="http://127.0.0.1:${SIDE}/frame"></iframe><div style="height:2000px"></div><pre id=out></pre>
<script>
const out = (s) => { document.getElementById("out").textContent += s + "\\n"; };
const want = new Set(${JSON.stringify(Object.keys(PROBES))}.concat(["frame", "sw"]));
const done = (k) => { want.delete(k); if (!want.size) document.body.insertAdjacentHTML("beforeend", "<i id=done></i>"); };
addEventListener("message", (e) => { out(e.data); if (/^frame:/.test(e.data)) done("frame"); });
navigator.serviceWorker.addEventListener("message", (e) => { out(e.data); if (/^sw:/.test(e.data)) done("sw"); });
for (const [k, u] of Object.entries(${JSON.stringify(PROBES)})) {
  out("attempt:" + k);
  fetch(u, {mode: "no-cors"}).then(() => { out(k + ":ok"); done(k); }, () => { out(k + ":err"); done(k); });
}
navigator.serviceWorker.register("/sw.js").then(() => navigator.serviceWorker.ready).then((r) => r.active.postMessage("go"));
</script>`;
const SW = `self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));
self.addEventListener("message", (e) => { e.source.postMessage("attempt:sw");
  fetch("http://127.0.0.1:${TRAP}/sw", {mode: "no-cors"}).then(() => e.source.postMessage("sw:ok"), () => e.source.postMessage("sw:err")); });`;
// P23-66 pages: a click that blocks the page's thread forever; a button far below a smooth-scrolling (or plain) page; a
// link to a page whose response takes 800 ms.
const PAGES = {
  "/busy": `<button id=spin onclick="for (;;) {}">spin</button>`,
  "/smooth": `<style>html{scroll-behavior:smooth}</style><div style="height:3000px"></div><button id=far onclick="this.textContent='hit'">far</button>`,
  "/plain": `<div style="height:3000px"></div><button id=far onclick="this.textContent='hit'">far</button>`,
  "/go": `<a id=next href="/slow">next</a>`,
  "/slow": `<i id=arrived>here</i>`,
};
const main = await listen(async (req, res) => {
  if (req.url === "/sw.js") { res.setHeader("content-type", "text/javascript"); return res.end(SW); }
  if (req.url === "/redir") { res.writeHead(302, {location: `http://127.0.0.1:${SIDE}/`}); return res.end(); }
  res.setHeader("content-type", "text/html");
  if (req.url === "/slow") await sleep(800);
  if (PAGES[req.url]) return res.end(`<!doctype html><meta name=viewport content="width=device-width,initial-scale=1">${PAGES[req.url]}`);
  res.end(page(MAIN));
});
const MAIN = main.address().port;

const tmp = mkdtempSync(path.join(os.tmpdir(), "walk-runner-"));
const spec = (steps, url = `http://127.0.0.1:${MAIN}/`, more = {}) => ({url, steps, device: {width: 390, height: 844, dpr: 3}, hosts: [`127.0.0.1:${MAIN}`],
  profile: path.join(tmp, `p${Date.now()}`), out_dir: path.join(tmp, "shots"), stamp: "t", deadline_ms: 90_000,
  read_bytes: 8192, total_read_bytes: 32768, http: true, ports: [TRAP], allow: [`127.0.0.1:${MAIN}`, `127.0.0.1:${SIDE}`], ...more});

try {
  // ---- A: viewport, steps, and the network controls ----
  const a = await walk(spec([{op: "wait", sel: "#done"}, {op: "read", sel: "#out"}, {op: "read", sel: "#w", what: "box"},
    {op: "click", sel: "#btn"}, {op: "read", sel: "#btn"}, {op: "type", sel: "#in", text: "hello"}, {op: "read", sel: "#echo", what: "html"},
    {op: "shot", name: "top"}, {op: "shot", name: "full", full: true}, {op: "click", sel: "#pop"}, {op: "wait", ms: 1000},
    {op: "click", sel: "#off"}, {op: "read", sel: "#out"}]), {lookup: fake});
  const step = (i) => a.steps.find((x) => x.i === i);
  check("A viewport is a true 390 phone", a.viewport?.width === 390 && a.viewport.client_width === 390 && a.viewport.dpr === 3 && a.viewport.phone_media, a.viewport);
  check("A the page lays out at 390", step(3)?.result?.value?.width === 390, step(3));
  check("A click, type and read", step(5)?.result?.value === "clicked" && /hello/.test(step(7)?.result?.value || ""), [step(5), step(7)]);
  check("A two shots written, the full one taller than the viewport",
    a.shots.length === 2 && readFileSync(a.shots[0]).readUInt32BE(16) === 1170 && readFileSync(a.shots[1]).readUInt32BE(20) > 2532, a.shots);
  const text = step(2)?.result?.value || "";
  const proxy = (host) => a.refusals.filter((r) => r.via === "proxy" && r.host === host && r.port === TRAP);
  for (const [k, host, addr] of [["literal", "127.0.0.1", "127.0.0.1"], ["tunnel", "127.0.0.1", "127.0.0.1"], ["localhost", "localhost"],
    ["v6", "::1", "::1"], ["metadata", "169.254.169.254", "169.254.169.254"], ["mixed", "mixed.test", "127.0.0.1"], ["private", "private.test", "10.0.0.5"]]) {
    const r = proxy(host).filter((x) => /^non-public address/.test(x.reason) && (!addr || x.addr === addr));
    check(`A ${k}: the page ran its request and the proxy refused it by address`, text.includes(`attempt:${k}`) && text.includes(`${k}:err`) && r.length > 0,
      {text: text.split("\n").filter((l) => l.startsWith(k) || l.endsWith(k)), refusals: proxy(host)});
  }
  check("A tunnel: refused on the CONNECT path", proxy("127.0.0.1").some((r) => r.kind === "connect"), proxy("127.0.0.1"));
  check("A iframe ran its request and it was refused", text.includes("attempt:frame") && text.includes("frame:err"), text);
  check("A service worker ran its request and it was refused", text.includes("attempt:sw") && text.includes("sw:err"), text);
  check("A the trap server saw nothing", hits.trap.length === 0, hits.trap);
  check("A the iframe from an unlisted host loaded (frame identity, not the host list)", hits.side.includes("/frame"), hits.side);
  check("A the popup was closed and named", a.refusals.some((r) => r.via === "popup"), a.refusals);
  check("A the off-list link ended the walk at the main frame, unsent", !a.ok && /main frame refused/.test(a.error || "")
    && a.refusals.some((r) => r.via === "main-frame" && r.url === `http://127.0.0.1:${SIDE}/`) && !hits.side.includes("/"), {error: a.error, side: hits.side});
  check("A no step ran after the refusal", !step(13), a.steps.map((x) => [x.i, x.op, x.ok]));

  // ---- B: a main-frame redirect off the list is refused at its hop; a goto off the list is refused before it is sent ----
  const b = await walk(spec([], `http://127.0.0.1:${MAIN}/redir`), {lookup: fake});
  check("B a redirect hop off the list is refused, unsent", !b.ok && b.refusals.some((r) => r.via === "main-frame" && r.url === `http://127.0.0.1:${SIDE}/`)
    && !hits.side.includes("/"), {error: b.error, refusals: b.refusals});
  const c = await walk(spec([{op: "goto", url: "https://example.com/"}]), {lookup: fake});
  check("B a goto off the list is refused by name", !c.ok && /not on the room's list/.test(c.error || ""), c.error);

  // ---- D: the stop path (P23-66, QCA 595591 F1+F2). Each walk returns its own named failure and the earlier steps and shot,
  // well before the daemon's 120 s job ceiling; nothing outside the runner kills it here. ----
  const at = `http://127.0.0.1:${MAIN}`, timed = async (s) => { const t0 = Date.now(); const r = await walk(s, {lookup: fake}); return [r, Date.now() - t0]; };
  const [d1, d1ms] = await timed(spec([{op: "shot", name: "before"}, {op: "click", sel: "#spin"}, {op: "read", sel: "#spin"}], `${at}/busy`, {deadline_ms: 4000}));
  check("D a page that blocks its thread ends at the deadline, named, with the steps and shot before it", !d1.ok
    && /^step \d \((click|read)\): deadline of 4000 ms$/.test(d1.error || "") && d1.steps[0]?.ok && d1.steps[1]?.ok && d1.shots.length === 1
    && d1ms < 4000 + 15_000, {error: d1.error, steps: d1.steps.map((x) => [x.i, x.op, x.ok]), shots: d1.shots.length, ms: d1ms});
  const [d2, d2ms] = await timed(spec([{op: "wait", sel: "#never"}], `${at}/go`, {deadline_ms: 3000}));
  check("D a wait longer than the deadline ends at the deadline, not at its own 10 s", !d2.ok
    && d2.error === "step 1 (wait): deadline of 3000 ms" && d2.steps[0]?.ok && d2ms < 3000 + 15_000, {error: d2.error, ms: d2ms});

  // ---- E: a click below a smooth-scrolling page hits its target (F4); a wait across the navigation a click started (F5) ----
  const e = await walk(spec([{op: "click", sel: "#far"}, {op: "read", sel: "#far"}, {op: "goto", url: `${at}/plain`},
    {op: "click", sel: "#far"}, {op: "read", sel: "#far"}, {op: "goto", url: `${at}/go`}, {op: "click", sel: "#next"},
    {op: "wait", sel: "#arrived"}], `${at}/smooth`), {lookup: fake});
  const eStep = (i) => e.steps.find((x) => x.i === i);
  check("E a click below a smooth-scrolling page lands on its target", eStep(2)?.result?.value === "hit", eStep(2));
  check("E control: the same click on a plain page", eStep(5)?.result?.value === "hit", eStep(5));
  // A smoke, not proof of the race: whether this wait meets a destroyed context on this box is not deterministic.
  check("E smoke: a wait across the navigation a click started finds the new page", e.ok && eStep(8)?.result?.found === "#arrived",
    {error: e.error, step: eStep(8)});
} finally {
  for (const s of [trap, side, main]) s.close();
  rmSync(tmp, {recursive: true, force: true});
}
console.log(`${checks - fails}/${checks} passed`);
process.exit(fails ? 1 : 0);
