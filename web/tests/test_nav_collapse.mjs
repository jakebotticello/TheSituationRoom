import {mkdirSync, writeFileSync} from "node:fs";
import {fileURLToPath} from "node:url";
import {CDP_PORT} from "./cdp_port.mjs";

const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1";
const port = process.argv[3] || CDP_PORT;
if (!/[?&]fixtures=1\b/.test(base)) throw new Error("REFUSED: nav test requires fixtures=1");
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
try { if (!(await fetch(base, {signal: AbortSignal.timeout(3000)})).ok) throw new Error("not ok"); }
catch (e) { throw new Error(`REFUSED: nothing serves ${base} (${e.message}); start the server or pass a base`); }
const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: "PUT"})).json();
const ws = new WebSocket(target.webSocketDebuggerUrl);
let nextId = 0; const pending = new Map(), errors = [];
ws.addEventListener("message", (message) => {
  const item = JSON.parse(message.data);
  if (item.id && pending.has(item.id)) {
    const {resolve, reject} = pending.get(item.id); pending.delete(item.id);
    item.error ? reject(new Error(item.error.message)) : resolve(item.result);
  }
  if (item.method === "Runtime.exceptionThrown") errors.push(item.params.exceptionDetails.exception?.description || item.params.exceptionDetails.text);
});
await new Promise((resolve) => ws.addEventListener("open", resolve));
const send = (method, params = {}) => new Promise((resolve, reject) => {
  const id = ++nextId; pending.set(id, {resolve, reject}); ws.send(JSON.stringify({id, method, params}));
});
const evaluate = async (expression) => {
  const result = await send("Runtime.evaluate", {expression, returnByValue: true});
  if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
  return result.result.value;
};
const dimensions = async () => evaluate(`(() => {
  const rail = document.querySelector('.nav-rail'), main = document.querySelector('.app-main'), toggle = document.getElementById('navCollapse');
  return {rail: rail.getBoundingClientRect().width, mainX: main.getBoundingClientRect().left,
    collapsed: document.body.classList.contains('nav-collapsed'), expanded: toggle.getAttribute('aria-expanded'),
    label: toggle.getAttribute('aria-label'), title: toggle.title,
    itemLabelsHidden: [...document.querySelectorAll('.nav-item[data-go] > span:not(.nav-icon)')].every((el) => getComputedStyle(el).display === 'none'),
    iconCount: document.querySelectorAll('.nav-item[data-go] .nav-icon').length,
    allTitled: [...document.querySelectorAll('.nav-item[data-go]')].every((el) => el.title && el.getAttribute('aria-label')),
    saved: (() => { try { return localStorage.getItem('tsar.cockpit.navCollapsed'); } catch (_) { return null; } })()};
})()`);
await send("Runtime.enable");
await send("Page.enable");
await send("Emulation.setDeviceMetricsOverride", {width: 3440, height: 1100, deviceScaleFactor: 1, mobile: false});
await send("Page.navigate", {url: base}); await sleep(1800);
await evaluate("localStorage.removeItem('tsar.cockpit.navCollapsed')");
await send("Page.reload", {ignoreCache: true}); await sleep(1800);
const expanded = await dimensions();
const screenshotDir = fileURLToPath(new URL("./screenshots/", import.meta.url));
mkdirSync(screenshotDir, {recursive: true});
const shot = async (name) => {
  const r = await send("Page.captureScreenshot", {format: "png", captureBeyondViewport: false});
  writeFileSync(fileURLToPath(new URL(`./screenshots/${name}.png`, import.meta.url)), Buffer.from(r.data, "base64"));
};
await shot("nav-expanded");
await evaluate("document.getElementById('navCollapse').click()");
const collapsed = await dimensions();
await shot("nav-collapsed");
await send("Page.reload", {ignoreCache: true}); await sleep(1800);
const restored = await dimensions();
await evaluate("document.getElementById('navCollapse').click()");
const reopened = await dimensions();
await send("Page.addScriptToEvaluateOnNewDocument", {source: "Object.defineProperty(window, 'localStorage', {configurable: true, get() { throw new Error('storage disabled'); }});"});
await send("Page.reload", {ignoreCache: true}); await sleep(1800);
const withoutStorage = await dimensions();
await evaluate("document.getElementById('navCollapse').click()");
const withoutStorageToggled = await dimensions();
await send("Emulation.setDeviceMetricsOverride", {width: 900, height: 900, deviceScaleFactor: 1, mobile: false});
await send("Page.reload", {ignoreCache: true}); await sleep(1800);
const narrowDefault = await dimensions();
await evaluate("document.getElementById('navCollapse').click()");
const narrowExpanded = await dimensions();
// P54-16: at 889 CSS px (the owner's window) the whole rail fits; shorter still, only the menu scrolls and the collapse button stays where it was.
const railFit = async (name, height) => {
  await send("Emulation.setDeviceMetricsOverride", {width: 2293, height, deviceScaleFactor: 1.5, mobile: false});
  await send("Page.reload", {ignoreCache: true}); await sleep(1800);
  if (await evaluate("document.body.classList.contains('nav-collapsed')")) await evaluate("document.getElementById('navCollapse').click()");
  const look = () => evaluate(`(() => {
    const nav = document.querySelector('.nav-rail nav'), button = document.getElementById('navCollapse'), box = button.getBoundingClientRect();
    const view = nav.getBoundingClientRect(), last = nav.querySelector('[data-go="broadcast"]').getBoundingClientRect();
    return {scrolls: nav.scrollHeight > nav.clientHeight, sideways: nav.scrollWidth > nav.clientWidth, buttonTop: box.top,
      buttonShown: box.bottom <= innerHeight && document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2)?.closest('#navCollapse') === button,
      lastShown: last.top >= view.top && last.bottom <= view.bottom};
  })()`);
  const top = await look();
  await shot(name);
  await evaluate("document.querySelector('.nav-rail nav').scrollTop = 1e6");
  return {top, end: await look()};
};
const fit889 = await railFit("nav-889", 889);
const short = await railFit("nav-640", 640);
await evaluate("document.getElementById('navCollapse').click()");
await send("Emulation.setDeviceMetricsOverride", {width: 2293, height: 889, deviceScaleFactor: 1.5, mobile: false});
await sleep(400);
await shot("nav-889-collapsed");
const fit889Collapsed = await evaluate(`(() => {
  const nav = document.querySelector('.nav-rail nav'), box = document.getElementById('navCollapse').getBoundingClientRect();
  const dots = [...document.querySelectorAll('.mode-dot')].map((el) => el.getBoundingClientRect());
  return {scrolls: nav.scrollHeight > nav.clientHeight, buttonShown: box.bottom <= innerHeight,
    stopsInARow: dots.length === 3 && dots.every((d, i) => d.top === dots[0].top && (!i || d.left > dots[i - 1].right))};
})()`);
await evaluate("document.getElementById('navCollapse').click()");
// P54-16 (owner 1510098): three stops with their labels on one row, at both rail widths; a stop or its label sets that mode.
const slider = async (width) => {
  await send("Emulation.setDeviceMetricsOverride", {width, height: 889, deviceScaleFactor: 1.5, mobile: false});
  await sleep(400);
  const row = await evaluate(`(() => {
    const rail = document.querySelector('.nav-rail').getBoundingClientRect(), outer = document.getElementById('modeSlider').getBoundingClientRect();
    const text = [...document.querySelectorAll('.mode-opt > span:not(.mode-dot)')].map((el) => el.getBoundingClientRect());
    return {rail: rail.width, control: outer.width, labels: text.map((t) => [Math.round(t.left - outer.left), Math.round(t.width)]), oneRow: text.length === 3 && text.every((t, i) => t.height < 20 && t.top === text[0].top && t.left >= outer.left && t.right <= outer.right && (!i || t.left >= text[i - 1].right))};
  })()`);
  const picked = [];
  for (const [id, part] of [["away", ".mode-dot"], ["dormant", ".mode-dot"], ["live", ".mode-dot"], ["away", "span:not(.mode-dot)"]]) {
    const hit = await evaluate(`(() => {
      const button = document.querySelector('.mode-opt[data-mode="${id}"]'), box = button.querySelector('${part}').getBoundingClientRect();
      const el = document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2);
      el?.click();
      return el?.closest('.mode-opt') === button;
    })()`);
    await sleep(600);
    picked.push(hit && await evaluate(`[...document.querySelectorAll('.mode-opt[aria-checked="true"]')].map((b) => b.dataset.mode).join() === "${id}"`));
  }
  await shot(`nav-mode-${width}`);
  return {...row, picked};
};
const wide = await slider(2293);
const narrowRail = await slider(1400);
const checks = {
  fit889Window: !fit889.top.scrolls && !fit889.top.sideways && fit889.top.buttonShown && fit889.top.lastShown,
  fit889Collapsed: !fit889Collapsed.scrolls && fit889Collapsed.buttonShown && fit889Collapsed.stopsInARow,
  modeSlider: wide.rail === 176 && narrowRail.rail === 150 && [wide, narrowRail].every((s) => s.oneRow && s.picked.every(Boolean)),
  shortWindow: short.top.scrolls && !short.top.sideways && short.top.buttonShown && !short.top.lastShown && short.end.lastShown && short.end.buttonShown && short.end.buttonTop === short.top.buttonTop,
  expanded: expanded.rail >= 170 && expanded.mainX === expanded.rail && !expanded.collapsed && expanded.expanded === "true" && !expanded.itemLabelsHidden,
  collapsed: collapsed.rail <= 60 && collapsed.mainX === collapsed.rail && collapsed.collapsed && collapsed.expanded === "false" && collapsed.itemLabelsHidden && collapsed.iconCount === 13 && collapsed.allTitled && collapsed.saved === "true",
  restored: restored.collapsed && restored.rail === collapsed.rail && restored.saved === "true",
  reopened: !reopened.collapsed && reopened.rail === expanded.rail && reopened.saved === "false",
  withoutStorage: !withoutStorage.collapsed && withoutStorage.rail === expanded.rail && withoutStorageToggled.collapsed && withoutStorageToggled.rail === collapsed.rail,
  narrow: narrowDefault.collapsed && narrowDefault.rail === collapsed.rail && !narrowExpanded.collapsed && narrowExpanded.rail >= 145,
};
await fetch(`http://127.0.0.1:${port}/json/close/${target.id}`);
await new Promise((resolve) => { if (ws.readyState === WebSocket.CLOSED) resolve(); else { ws.addEventListener("close", resolve, {once: true}); setTimeout(resolve, 1000); } });
const ok = Object.values(checks).every(Boolean) && !errors.length;
console.log(`${ok ? "PASS" : "FAIL"} nav collapse :: ${JSON.stringify({checks, expanded, collapsed, restored, reopened, withoutStorage, withoutStorageToggled, narrowDefault, narrowExpanded, fit889, short, fit889Collapsed, wide, narrowRail})}`);
if (errors.length) console.error(errors.join("\n"));
process.exitCode = ok ? 0 : 1;
