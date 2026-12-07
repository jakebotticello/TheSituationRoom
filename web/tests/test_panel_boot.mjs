// test_panel_boot.mjs — web/panel.js boot(): a healthy pop-out boots; a panel that will not import, that mounts without a
// {title}, or whose room.start() rejects shows the failure banner (not a dead panel). Theme (P52-40): the page is light
// only when the stored Settings choice says so, banner included; every boot runs under a system that asks for light, and
// with nothing stored it must still paint dark. The cockpit's Settings toggle flips both ways.
// Failures are injected by answering /web/panels/chair.js and /web/fixtures.js through the DevTools Fetch domain.
// Run: node web/tests/test_panel_boot.mjs [cockpit-url] [cdp-port]   (headless Chrome first; see web/tools/shot.mjs)
// Records its result on the test board as web.panel_boot (web/tools/testboard.mjs).
import {record} from "../tools/testboard.mjs";
import {CDP_PORT} from "./cdp_port.mjs";
// 🔴 Aborts unless every URL carries fixtures=1: nothing here may reach the live daemon.
const base = process.argv[2] || "http://127.0.0.1:8787/?fixtures=1", port = process.argv[3] || CDP_PORT;
const url = new URL("/web/chair.html?chair=oc&fixtures=1", base).href;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let fails = 0, checks = 0;
const check = (name, ok, got) => { console.log(`${ok ? "PASS" : "FAIL"} ${name}${got !== undefined ? " :: " + JSON.stringify(got) : ""}`); checks++; if (!ok) fails++; };

// What the page painted. `light`: the system emulation took, so a dark page is the page's own doing. Luminance is 0..1.
const PAINT = `(() => { const lum = (c) => { const [r, g, b] = c.match(/[\\d.]+/g).map(Number); return +((.2126 * r + .7152 * g + .0722 * b) / 255).toFixed(2); };
  const h2 = document.querySelector(".panel > header h2"), panel = h2?.closest(".panel");
  return {theme: document.documentElement.dataset.theme, stored: localStorage.getItem("tsar.theme"),
    light: matchMedia("(prefers-color-scheme: light)").matches, bg: getComputedStyle(document.documentElement).getPropertyValue("--bg").trim(),
    panel: panel ? lum(getComputedStyle(panel).backgroundColor) : null, ink: h2 ? lum(getComputedStyle(h2).color) : null}; })()`;

async function boot(inject, {stored = "light", page = url, clicks = 0} = {}) {
  if (!/[?&]fixtures=1\b/.test(page)) { console.error("ABORT: not a fixtures URL: " + page); process.exit(2); }
  const t = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
  const ws = new WebSocket(t.webSocketDebuggerUrl);
  let id = 0; const pending = new Map();
  const send = (method, params = {}) => new Promise((res, rej) => { const i = ++id; pending.set(i, {res, rej}); ws.send(JSON.stringify({id: i, method, params})); });
  ws.addEventListener("message", (m) => { const msg = JSON.parse(m.data);
    if (msg.id && pending.has(msg.id)) { const {res, rej} = pending.get(msg.id); pending.delete(msg.id); msg.error ? rej(new Error(msg.error.message)) : res(msg.result); }
    if (msg.method === "Fetch.requestPaused") {
      const {requestId, request} = msg.params, hit = Object.keys(inject).find((k) => request.url.includes(k));
      if (!hit) { send("Fetch.continueRequest", {requestId}); return; }
      const [code, body] = inject[hit];
      send("Fetch.fulfillRequest", {requestId, responseCode: code, body: Buffer.from(body).toString("base64"),
        responseHeaders: [{name: "Content-Type", value: "text/javascript"}]});
    } });
  await new Promise((r) => ws.addEventListener("open", r));
  try {
    await send("Page.enable");
    await send("Emulation.setDeviceMetricsOverride", {width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false});
    await send("Emulation.setEmulatedMedia", {features: [{name: "prefers-color-scheme", value: "light"}]});
    await send("Page.addScriptToEvaluateOnNewDocument", {source: stored
      ? `localStorage.setItem("tsar.theme", JSON.stringify(${JSON.stringify(stored)}))` : `localStorage.removeItem("tsar.theme")`});
    await send("Fetch.enable", {patterns: [{urlPattern: "*/web/panels/chair.js*"}, {urlPattern: "*/web/fixtures.js*"}]});
    await send("Page.navigate", {url: page});
    await sleep(3500);
    const evaluate = async (expression) => (await send("Runtime.evaluate", {returnByValue: true, expression})).result.value;
    const result = await evaluate(`({...${PAINT},
      error: document.querySelector(".error")?.textContent || null, h2: document.querySelector("h2")?.textContent || "",
      sub: document.querySelector(".sub")?.textContent || "", reload: !!document.querySelector("[data-reload]"),
      toggle: !!document.getElementById("theme")})`);
    result.flips = [];
    for (let i = 0; i < clicks; i++) {
      await evaluate(`document.getElementById("theme")?.click()`);
      await sleep(300);
      result.flips.push(await evaluate(PAINT));
    }
    return result;
  } finally {
    await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`);
    ws.close();
  }
}

const painted = (r) => r.panel !== null && r.ink !== null;
const dark = (r) => r.light && r.theme === "dark" && r.bg === "#07101f" && painted(r) && r.panel < .3 && r.ink > .6;
const lit = (r) => r.theme === "light" && r.bg === "#f3f5f8" && painted(r) && r.panel > .85 && r.ink < .4;
const ok = await boot({});
check("healthy boot with light stored: heading, FIXTURES status, no banner, light panel and dark heading", ok.h2 && ok.sub === "FIXTURES" && !ok.error && lit(ok), ok);
const unset = await boot({}, {stored: null});
check("nothing stored under a light system: dark", unset.h2 && !unset.error && unset.stored === null && dark(unset), unset);
const none = await boot({"/web/panels/chair.js": [200, "export const mount = () => undefined;"]});
check("a mount with no {title} shows the banner, light", /did not return \{title\}/.test(none.error || "") && none.reload && lit(none), none);
const late = await boot({"/web/panels/chair.js": [200, "export const mount = () => ({title: 'x'});"], "/web/fixtures.js": [200, "throw new Error('fixtures broke');"]});
check("a rejected room.start() shows the banner", /fixtures broke/.test(late.error || "") && late.reload, late);
const gone = await boot({"/web/panels/chair.js": [404, "nope"]});
check("a panel that will not import shows the banner, light", !!gone.error && gone.reload && lit(gone), gone);
const home = await boot({}, {stored: null, page: new URL("/web/index.html?fixtures=1", base).href, clicks: 2});
const [on, off] = home.flips;
check("cockpit with nothing stored is dark and offers the toggle", home.toggle && home.stored === null && dark(home), home);
check("the toggle turns the cockpit light and stores it", on && lit(on) && on.stored === '"light"', on);
check("the toggle turns it back dark and stores it", off && dark(off) && off.stored === '"dark"', off);
console.log(`${checks - fails}/${checks} passed`);
record("panel_boot", checks - fails, checks);
process.exitCode = fails ? 1 : 0;
