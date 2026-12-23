// Isolated frame lifecycle with the real receiver HTML/modules, followed by actual fixture index startup.
import {CDP_PORT} from "./cdp_port.mjs";
import {readFileSync} from "node:fs";
const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1&timers=0", port = process.argv[3] || CDP_PORT;
if (new URL(base).searchParams.get("fixtures") !== "1") throw new Error("REFUSED: frame activation requires fixtures=1");
const isolated = new URL(base); isolated.searchParams.set("f4-isolated", "1");
const target = await (await fetch("http://127.0.0.1:" + port + "/json/new?about:blank", {method: "PUT"})).json();
const ws = new WebSocket(target.webSocketDebuggerUrl), pending = new Map(), errors = [], documents = [];
let next = 0;
const send = (method, params = {}) => new Promise((resolve, reject) => {
  const id = ++next; pending.set(id, {resolve, reject}); ws.send(JSON.stringify({id, method, params}));
});
const children = Object.fromEntries([["projects", "index"], ["steward", "steward"], ["console", "console"]].map(([key, name]) => [key,
  readFileSync(new URL(`../switchboard/${name}.html`, import.meta.url), "utf8")
    .replace('href="/switchboard.css"', 'href="/web/switchboard/switchboard.css"')
    .replace('src="/switchboard.mjs"', 'src="/web/switchboard/switchboard.mjs"')
    .replace('src="/steward.mjs"', 'src="/web/switchboard/steward.mjs"')]));
ws.addEventListener("message", (message) => {
  const item = JSON.parse(message.data);
  if (item.id && pending.has(item.id)) {
    const p = pending.get(item.id); pending.delete(item.id);
    item.error ? p.reject(new Error(item.error.message)) : p.resolve(item.result);
  }
  if (item.method === "Runtime.exceptionThrown") errors.push(item.params.exceptionDetails.exception?.description || item.params.exceptionDetails.text);
  if (item.method === "Fetch.requestPaused") {
    const url = new URL(item.params.request.url), isChild = url.pathname.startsWith("/__f4") || ["/console", "/steward"].includes(url.pathname);
    if (url.pathname === "/api/steward/settings") {
      const readOnly = item.params.request.method === "GET";
      if (!readOnly) errors.push("Unexpected fixture settings write");
      send("Fetch.fulfillRequest", {requestId: item.params.requestId, responseCode: readOnly ? 200 : 405,
        responseHeaders: [{name: "Content-Type", value: "application/json"}],
        body: Buffer.from(JSON.stringify(readOnly ? {source: "file", checkin_min: 15, grace_min: 5} : {error: "fixture is read-only"})).toString("base64")})
        .catch((e) => errors.push(e.message));
      return;
    }
    if (isChild) documents.push(item.params.request.url);
    send("Fetch.fulfillRequest", {requestId: item.params.requestId, responseCode: 200,
      responseHeaders: [{name: "Content-Type", value: "text/html"}],
      body: Buffer.from(isChild ? children[url.pathname.endsWith("console") ? "console" : url.pathname.endsWith("steward") ? "steward" : "projects"]
        : "<!doctype html><html><head><meta charset='utf-8'></head><body></body></html>").toString("base64")})
      .catch((e) => errors.push(e.message));
  }
});
await new Promise((resolve) => ws.addEventListener("open", resolve));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function evaluate(fn, arg) {
  const out = await send("Runtime.evaluate", {expression: "(" + fn.toString() + ")(" + JSON.stringify(arg ?? null) + ")", awaitPromise: true, returnByValue: true});
  if (out.exceptionDetails) throw new Error(out.exceptionDetails.exception?.description || out.exceptionDetails.text);
  return out.result.value;
}
async function moduleCases() {
  const {room, api} = await import("/web/room.js"), projects = await import("/web/panels/projects.js"), steward = await import("/web/panels/steward.js");
  const {cockpitAppearance, followTheme, themedSrc} = await import("/web/panels/theme_frame.js");
  const {stewardCardFrameHtml} = await import("/web/panels/active-rooms.js");
  const {paletteVars} = await import("/web/panels/room-palette.mjs");
  const roleNames = Object.keys(paletteVars("#2EAE73", "light"));
  const checks = {}, details = {}, unexpected = [], mounted = [], hosts = [], stops = [];
  const check = (key, value) => { checks[key] = !!value; };
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const ready = async (body) => {
    for (let n = 0; n < 100; n++) {
      const f = body.querySelector("iframe");
      if (f?.contentDocument?.body?.dataset.stewardReady === "1") { await wait(100); return f; }
      await wait(30);
    }
    return null;
  };
  const mount = (mod, opts) => {
    const body = document.createElement("div"); document.body.append(body); hosts.push(body);
    const info = mod.mount(body, opts); mounted.push(info); return {body, info};
  };
  api.get = async (path) => { unexpected.push(path); throw new Error("Unexpected fixture GET " + path); };
  api.post = async (path) => { unexpected.push(path); throw new Error("Unexpected fixture POST " + path); };
  // There is deliberately no room.start or index bootstrap here.
  let releaseRooms;
  room.refetchRooms = () => new Promise((r) => { releaseRooms = r; });
  room.rooms = null;
  const reply = {rooms: [], current: "fixture", steward: location.origin + "/__f4_first/"};
  try {
    check("isolatedRoomNotStarted", !room.started);
    document.documentElement.dataset.theme = "dark";
    const p = mount(projects, {active: false});
    check("inactiveHasNoDocument", !p.body.querySelector("iframe"));
    p.info.setActive(true);
    check("activeWaitsForRooms", !p.body.querySelector("iframe"));
    room.emit("rooms-error", new Error("fixture address unreadable"));
    check("addressErrorVisible", p.body.textContent.includes("fixture address unreadable"));
    document.documentElement.dataset.theme = "light";
    document.documentElement.style.setProperty("--arc-theme", "#2EAE73");
    room.rooms = reply; room.emit("rooms", reply); releaseRooms(reply);
    const f = await ready(p.body);
    check("firstActivationCreatesDocument", !!f);
    if (f) {
      const src = f.src, doc = f.contentDocument, win = f.contentWindow;
      check("creationUsesCurrentLightTheme", new URL(src).searchParams.get("theme") === "light" && doc.documentElement.dataset.theme === "light");
      doc.getElementById("create-toggle").click();
      const draft = doc.querySelector('[name="display_name"]');
      draft.value = "unsent draft"; draft.focus(); draft.setSelectionRange(2, 6); win.localOperationMarker = "fixture-operation";
      doc.scrollingElement.scrollTop = Math.min(70, doc.scrollingElement.scrollHeight - doc.scrollingElement.clientHeight);
      const scroll = doc.scrollingElement.scrollTop;
      p.info.setActive(false); room.emit("rooms", {...reply}); p.info.setActive(true);
      document.documentElement.dataset.theme = "dark";
      document.documentElement.style.setProperty("--arc-theme", "#FFFF00");
      for (let n = 0; n < 100 && doc.documentElement.dataset.theme !== "dark"; n++) await wait(20);
      check("sameFrameAndSrcAfterHideShowRefresh", p.body.querySelector("iframe") === f && f.src === src);
      check("sameDocumentDraftAndLocalMarker", f.contentDocument === doc && draft.value === "unsent draft" && win.localOperationMarker === "fixture-operation");
      check("themeToggleDoesNotReload", doc.documentElement.dataset.theme === "dark" && f.src === src && f.contentDocument === doc);
      check("seedToggleDoesNotReload", doc.documentElement.style.getPropertyValue("--room-marker") === "#FFFF00" && f.contentDocument === doc);
      check("appearanceKeepsFocusSelectionScroll", doc.activeElement === draft && draft.selectionStart === 2 && draft.selectionEnd === 6 && doc.scrollingElement.scrollTop === scroll);
      details.retention = "Real receiver fixture: unsent draft, focus/selection/scroll and local marker; no production operation tracking.";
    } else {
      check("creationUsesCurrentLightTheme", false); check("sameFrameAndSrcAfterHideShowRefresh", false);
      check("sameDocumentDraftAndLocalMarker", false); check("themeToggleDoesNotReload", false);
    }
    const s = mount(steward, {active: false});
    const latest = {...reply, steward: location.origin + "/__f4_latest/"};
    room.emit("rooms", reply); room.emit("rooms", latest);
    check("unvisitedStewardStaysWithoutDocument", !s.body.querySelector("iframe"));
    s.info.setActive(true); const sf = await ready(s.body);
    check("stewardUsesLatestAddressAndCurrentDarkTheme", !!sf && new URL(sf.src).pathname === "/__f4_latest/steward" && sf.contentDocument.documentElement.dataset.theme === "dark"
      && sf.contentDocument.documentElement.style.getPropertyValue("--room-marker") === "#FFFF00");
    s.info.setActive(false); s.info.setActive(true);
    check("stewardReactivationRetainsFrame", !!sf && s.body.querySelector("iframe") === sf);
    // The already-visited Projects address changed above: wait for that allowed rebuild before cleanup.
    check("visitedAddressChangeSettles", !!(await ready(p.body)));
    const standalone = mount(projects);
    check("standaloneDefaultsActive", !!standalone.body.querySelector("iframe"));
    check("standaloneDocumentReady", !!(await ready(standalone.body)));
    // The baseline's real rail click is retained in the room receipt; corrected frames must not expose that navigation.
    document.documentElement.dataset.theme = "light"; document.documentElement.style.setProperty("--arc-theme", "#2EAE73");
    const navigation = mount(steward), nf = navigation.body.querySelector("iframe");
    nf.style.cssText = "width:900px;height:550px";
    const snapshot = (frame) => {
      const doc = frame.contentDocument, rail = doc.querySelector(".rail"), stage = doc.querySelector(".stage"), root = doc.documentElement;
      const status = doc.querySelector('[role="status"]');
      return {url: frame.contentWindow.location.href, referrer: doc.referrer, mode: root.dataset.theme,
        painted: root.dataset.roomPalette || null, seed: root.style.getPropertyValue("--room-marker"),
        railVisible: !!rail?.getClientRects().length && getComputedStyle(rail).display !== "none",
        status: [...doc.querySelectorAll('[role="status"]')].map((e) => e.textContent),
        columns: getComputedStyle(doc.body).gridTemplateColumns, viewport: frame.contentWindow.innerWidth,
        available: doc.documentElement.clientWidth, statusColumn: status ? getComputedStyle(status).gridColumn : null,
        statusRect: status ? {left: status.getBoundingClientRect().left, width: status.getBoundingClientRect().width} : null,
        rail: rail ? {left: rail.getBoundingClientRect().left, width: rail.getBoundingClientRect().width} : null,
        stage: stage ? {left: stage.getBoundingClientRect().left, width: stage.getBoundingClientRect().width} : null};
    };
    const navReady = await ready(navigation.body), framed = navReady ? snapshot(nf) : null;
    check("framedRailInstrumentReady", !!navReady && framed.mode === "light" && framed.seed === "#2EAE73");
    if (!checks.framedRailInstrumentReady) throw new Error("Framed rail instrument did not reach the known positive appearance");
    const railLink = nf.contentDocument.querySelector('a[href="/console#projects"]'); railLink.focus();
    check("framedRailHiddenAndUnfocusable", !framed.railVisible && nf.contentDocument.activeElement !== railLink);
    check("framedStageFullWidth", framed.stage.left === 0 && Math.abs(framed.stage.width - framed.available) < 1);
    details.framedRail = framed;
    // Real console HTML is post-load coverage; its deliberately refused binding still needs a full-width stage/status.
    for (const binding of ["missing", "conflicting"]) {
      const host = document.createElement("div"), frame = document.createElement("iframe"); hosts.push(host); document.body.append(host);
      const bad = new URL(location.origin + "/__f4_layout/console#projects");
      if (binding === "conflicting") bad.searchParams.set("parentOrigin", "http://127.0.0.1:1");
      frame.style.cssText = "width:900px;height:550px"; frame.src = bad.href; host.append(frame);
      const loaded = await ready(host), layout = loaded ? snapshot(frame) : null;
      check(`console.${binding}.statusAndStageFullWidth`, !!layout && layout.status[0] === "Room appearance is unavailable in this view."
        && layout.statusColumn === "1 / -1" && layout.statusRect.left === 0 && Math.abs(layout.statusRect.width - layout.available) < 1
        && layout.stage.left === 0 && Math.abs(layout.stage.width - layout.available) < 1 && !layout.railVisible);
      details[`console.${binding}.layout`] = layout;
    }
    // Separate disposable controls exercise cold first paint and no-referrer/reload without touching the retained draft frame.
    for (const name of ["projects", "steward"]) {
      const host = document.createElement("div"), frame = document.createElement("iframe"); hosts.push(host); document.body.append(host);
      frame.referrerPolicy = "no-referrer";
      document.documentElement.dataset.theme = "light"; document.documentElement.style.setProperty("--arc-theme", "#000000");
      frame.src = themedSrc(location.origin + "/__f4_control/" + (name === "steward" ? "steward" : ""), cockpitAppearance(document.documentElement));
      host.append(frame);
      for (const phase of ["cold", "reload"]) {
        const loaded = await ready(host), doc = loaded?.contentDocument, win = loaded?.contentWindow;
        const marks = win?.performance.getEntriesByName("tsar-appearance") || [], paints = win?.performance.getEntriesByName("first-contentful-paint") || [];
        const beforePaint = !!marks.length && !!paints.length && marks[0].startTime <= paints[0].startTime;
        check(`${name}.${phase}.firstPaint`, beforePaint && doc.documentElement.dataset.roomPalette === "on");
        check(`${name}.${phase}.emptyReferrer`, doc?.referrer === "");
        details[`${name}.${phase}.timing`] = {appearance: marks[0]?.startTime, firstContentfulPaint: paints[0]?.startTime};
        const updated = {...cockpitAppearance(document.documentElement), tsarTheme: "dark", tsarSeed: "#FFFFFF"};
        const {paletteVars} = await import("/web/panels/room-palette.mjs"); updated.tsarPalette = paletteVars(updated.tsarSeed, updated.tsarTheme);
        win?.postMessage(updated, location.origin);
        for (let n = 0; n < 50 && doc?.documentElement.dataset.theme !== "dark"; n++) await wait(20);
        check(`${name}.${phase}.updateRetainsDocument`, loaded?.contentDocument === doc && doc?.documentElement.dataset.theme === "dark"
          && doc.documentElement.style.getPropertyValue("--room-marker") === "#FFFFFF");
        const before = doc?.documentElement.getAttribute("style");
        win?.dispatchEvent(new win.MessageEvent("message", {source: window, origin: "http://127.0.0.1:1", data: cockpitAppearance(document.documentElement)}));
        win?.dispatchEvent(new win.MessageEvent("message", {source: win, origin: location.origin, data: cockpitAppearance(document.documentElement)}));
        win?.postMessage({tsarTheme: "light", tsarSeed: "#FFFF00", tsarPalette: {}}, location.origin);
        await wait(40); check(`${name}.${phase}.foreignMalformedIgnored`, doc?.documentElement.getAttribute("style") === before);
        if (phase === "cold" && win) {
          const reloaded = new Promise((resolve) => frame.addEventListener("load", resolve, {once: true}));
          frame.src = frame.src; await reloaded;
        }
      }
      for (const binding of ["missing", "conflicting"]) {
        const bad = new URL(frame.src);
        binding === "missing" ? bad.searchParams.delete("parentOrigin") : bad.searchParams.set("parentOrigin", "http://127.0.0.1:1");
        frame.removeAttribute("referrerpolicy");
        const loaded = new Promise((resolve) => frame.addEventListener("load", resolve, {once: true})); frame.src = bad.href; await loaded;
        const doc = frame.contentDocument;
        check(`${name}.${binding}.visibleStatus`, doc.documentElement.dataset.roomPalette !== "on"
          && doc.body.textContent.includes("Room appearance is unavailable in this view."));
      }
    }
    const cleared = (doc) => !doc.documentElement.dataset.roomPalette
      && roleNames.every((name) => doc.documentElement.style.getPropertyValue(name) === "");
    const until = async (predicate) => { for (let n = 0; n < 100 && !predicate(); n++) await wait(20); return predicate(); };
    for (const name of ["projects", "steward"]) {
      document.documentElement.dataset.window = "steward"; document.documentElement.dataset.theme = "light";
      const host = document.createElement("div"), frame = document.createElement("iframe"); hosts.push(host); document.body.append(host);
      frame.src = themedSrc(location.origin + "/__f4_neutral/" + (name === "steward" ? "steward" : ""), cockpitAppearance(document.documentElement));
      stops.push(followTheme(frame, location.origin)); host.append(frame);
      const loaded = await ready(host), doc = loaded?.contentDocument, win = loaded?.contentWindow;
      if (!doc) throw new Error(name + " neutral document did not become ready");
      const mark = win.performance.getEntriesByName("tsar-appearance")[0], paint = win.performance.getEntriesByName("first-contentful-paint")[0];
      check(`${name}.neutral.firstPaint`, !!mark && !!paint && mark.startTime <= paint.startTime && cleared(doc)
        && doc.documentElement.dataset.theme === "light" && !doc.querySelector('.appearance-status[role="status"]'));
      details[`${name}.neutral.timing`] = {appearance: mark?.startTime, firstContentfulPaint: paint?.startTime};
      doc.documentElement.style.setProperty("--unrelated", "keep"); win.localOperationMarker = "retained";
      delete document.documentElement.dataset.window; document.documentElement.style.setProperty("--arc-theme", "#2EAE73");
      check(`${name}.neutral.toColored`, await until(() => doc.documentElement.dataset.roomPalette === "on"
        && doc.documentElement.style.getPropertyValue("--room-marker") === "#2EAE73") && frame.contentDocument === doc);
      const before = doc.documentElement.getAttribute("style");
      win.dispatchEvent(new win.MessageEvent("message", {source: win, origin: location.origin, data: {tsarTheme: "dark", tsarNeutral: true}}));
      win.dispatchEvent(new win.MessageEvent("message", {source: window, origin: "http://127.0.0.1:1", data: {tsarTheme: "dark", tsarNeutral: true}}));
      win.postMessage({tsarTheme: "dark", tsarNeutral: true, tsarSeed: "#2EAE73"}, location.origin);
      await wait(40);
      check(`${name}.neutral.malformedForeignIgnored`, doc.documentElement.getAttribute("style") === before && !doc.querySelector('.appearance-status[role="status"]'));
      document.documentElement.dataset.window = "steward"; document.documentElement.dataset.theme = "dark";
      check(`${name}.neutral.resetWithoutReload`, await until(() => cleared(doc) && doc.documentElement.dataset.theme === "dark")
        && frame.contentDocument === doc && win.localOperationMarker === "retained" && doc.documentElement.style.getPropertyValue("--unrelated") === "keep");
      document.documentElement.dataset.theme = "light";
      check(`${name}.neutral.modeFollows`, await until(() => doc.documentElement.dataset.theme === "light") && cleared(doc));
    }
    // The real formatter's card starts bound and keeps pending settings through identity/mode updates.
    const cardHost = document.createElement("div"); hosts.push(cardHost); document.body.append(cardHost);
    cardHost.innerHTML = stewardCardFrameHtml(location.origin, "steward-settings", null, cockpitAppearance(document.documentElement), location.origin);
    const cardFrame = cardHost.querySelector("iframe"); stops.push(followTheme(cardFrame, location.origin));
    const cardLoaded = await ready(cardHost), cardDoc = cardLoaded?.contentDocument;
    check("card.initialBoundNeutral", !!cardDoc && cleared(cardDoc) && cardDoc.body.dataset.card === "steward-settings"
      && new URL(cardFrame.src).searchParams.get("parentOrigin") === location.origin && !cardDoc.querySelector('[role="status"]'));
    const setting = cardDoc?.querySelector('[data-setting="checkin_min"]');
    if (!setting) throw new Error("Real Steward settings card did not load");
    setting.value = "37"; setting.focus();
    delete document.documentElement.dataset.window; document.documentElement.dataset.theme = "dark";
    document.documentElement.style.setProperty("--arc-theme", "#FFFF00");
    check("card.updatesRetainPendingSetting", await until(() => cardDoc.documentElement.style.getPropertyValue("--room-marker") === "#FFFF00")
      && cardFrame.contentDocument === cardDoc && setting.value === "37" && cardDoc.activeElement === setting);
  } catch (e) { checks.modulePrerequisitesCompleted = false; details.error = e.stack; }
  finally {
    for (const stop of stops) stop();
    for (const info of mounted) info.dispose();
    for (const body of hosts) body.remove();
  }
  check("noUnexpectedModuleTraffic", unexpected.length === 0);
  return {checks, details, unexpected};
}
async function startup(expected) {
  const {store} = await import("/web/room.js");
  for (let n = 0; n < 100; n++) {
    if (document.body.dataset.view && (expected !== "projects" || document.querySelector("#view-projects iframe"))) break;
    await new Promise((r) => setTimeout(r, 30));
  }
  const view = document.body.dataset.view, projects = document.querySelector("#view-projects iframe"), steward = document.querySelector("#view-steward iframe");
  return {expected, stored: store.get("cockpit.view", null), view,
    ok: view === expected && (expected === "projects" ? !!projects && !steward : !projects && !steward)};
}
const checks = {}, details = {};
try {
  await send("Runtime.enable"); await send("Page.enable"); await send("Network.enable"); await send("Network.setCacheDisabled", {cacheDisabled: true});
  await send("Fetch.enable", {patterns: [{urlPattern: "*f4-isolated=1*", resourceType: "Document"}, {urlPattern: "*__f4*", resourceType: "Document"},
    {urlPattern: new URL(base).origin + "/api/steward/settings"},
    ...["/console*", "/steward*"].map((path) => ({urlPattern: new URL(base).origin + path, resourceType: "Document"}))]});
  await send("Page.navigate", {url: isolated.href}); await sleep(500);
  const modules = await evaluate(moduleCases);
  Object.assign(checks, modules.checks); details.modules = modules.details; details.unexpected = modules.unexpected;
  details.moduleChildDocuments = documents.length;
  // Direct top-level pages keep the rail; this click uses its real visible link, with no framed-navigation simulation.
  await send("Page.navigate", {url: new URL("/steward?theme=light", base).href}); await sleep(500);
  const direct = await evaluate(async function () {
    for (let n = 0; n < 100 && document.body.dataset.stewardReady !== "1"; n++) await new Promise((r) => setTimeout(r, 30));
    const rail = document.querySelector(".rail"), link = document.querySelector('a[href="/console#projects"]');
    const visible = !!rail?.getClientRects().length && getComputedStyle(rail).display !== "none";
    if (visible) link.click();
    return {visible, direct: window.parent === window, framed: document.body.dataset.framed || null};
  });
  checks.directStewardRailVisible = direct.visible && direct.direct && !direct.framed;
  await sleep(500);
  const directConsole = await evaluate(async function () {
    for (let n = 0; n < 100 && document.body.dataset.stewardReady !== "1"; n++) await new Promise((r) => setTimeout(r, 30));
    const rail = document.querySelector(".rail"), stage = document.querySelector(".stage");
    return {path: location.pathname, hash: location.hash, visible: !!rail?.getClientRects().length && getComputedStyle(rail).display !== "none",
      columns: getComputedStyle(document.body).gridTemplateColumns, stageLeft: stage?.getBoundingClientRect().left,
      direct: window.parent === window, framed: document.body.dataset.framed || null};
  });
  checks.directRailClickReachesConsole = directConsole.path === "/console" && directConsole.hash === "#projects"
    && directConsole.visible && directConsole.stageLeft === 180 && directConsole.direct && !directConsole.framed;
  details.directRail = {steward: direct, console: directConsole};
  // Set valid JSON in the ready same-origin page. Parsed readback is a prerequisite to clean navigation.
  for (const view of ["dashboard", "projects"]) {
    const seeded = await evaluate(async function (view) {
      const {store} = await import("/web/room.js");
      localStorage.setItem("tsar.cockpit.view", JSON.stringify(view));
      return {parsed: JSON.parse(localStorage.getItem("tsar.cockpit.view")), throughStore: store.get("cockpit.view", null)};
    }, view);
    const seedOk = seeded.parsed === view && seeded.throughStore === view;
    checks[view + "SeedParsedReadback"] = seedOk;
    if (!seedOk) { checks[view + "Startup"] = false; details[view] = {prerequisite: "seed failed", seeded}; continue; }
    await send("Fetch.disable");
    await send("Page.navigate", {url: base}); await sleep(1200);
    const result = await evaluate(startup, view); details[view] = result;
    checks[view + "Startup"] = result.ok;
  }
  checks.noRuntimeOrInterceptionErrors = errors.length === 0;
} catch (e) { checks.harnessPrerequisitesCompleted = false; details.error = e.stack; }
finally {
  console.log((Object.values(checks).every(Boolean) && Object.keys(checks).length && !errors.length ? "PASS" : "FAIL")
    + " frame activation :: " + JSON.stringify({checks, details, errors}));
  process.exitCode = Object.values(checks).every(Boolean) && Object.keys(checks).length && !errors.length ? 0 : 1;
  await fetch("http://127.0.0.1:" + port + "/json/close/" + target.id);
  if (ws.readyState !== WebSocket.CLOSED) await new Promise((resolve) => { ws.addEventListener("close", resolve, {once: true}); ws.close(); });
}
