// F4: final disposal releases the five bus listeners and observer; late reads and queued work cannot revive a removed card.
// Isolated module context, no room.start or index bootstrap. Counts are lifecycle evidence, not a memory estimate.
import {CDP_PORT} from "./cdp_port.mjs";
const base = process.argv[2] || "http://127.0.0.1:8799/web/index.html?fixtures=1&timers=0", port = process.argv[3] || CDP_PORT;
if (new URL(base).searchParams.get("fixtures") !== "1") throw new Error("REFUSED: chair disposal requires fixtures=1");
const isolated = new URL(base); isolated.searchParams.set("f4-isolated", "1");
const target = await (await fetch("http://127.0.0.1:" + port + "/json/new?about:blank", {method: "PUT"})).json();
const ws = new WebSocket(target.webSocketDebuggerUrl), pending = new Map(), errors = [];
let next = 0;
ws.addEventListener("message", (message) => {
  const item = JSON.parse(message.data);
  if (item.id && pending.has(item.id)) {
    const p = pending.get(item.id); pending.delete(item.id);
    item.error ? p.reject(new Error(item.error.message)) : p.resolve(item.result);
  }
  if (item.method === "Runtime.exceptionThrown") errors.push(item.params.exceptionDetails.exception?.description || item.params.exceptionDetails.text);
  if (item.method === "Fetch.requestPaused") send("Fetch.fulfillRequest", {requestId: item.params.requestId, responseCode: 200,
    responseHeaders: [{name: "Content-Type", value: "text/html"}],
    body: Buffer.from("<!doctype html><html><head><meta charset='utf-8'></head><body></body></html>").toString("base64")})
    .catch((e) => errors.push(e.message));
});
await new Promise((resolve) => ws.addEventListener("open", resolve));
const send = (method, params = {}) => new Promise((resolve, reject) => {
  const id = ++next; pending.set(id, {resolve, reject}); ws.send(JSON.stringify({id, method, params}));
});
async function scenario() {
  const {room, api} = await import("/web/room.js"), chair = await import("/web/panels/chair.js"), tiles = await import("/web/panels/tiles.js");
  const wait = (ms = 0) => new Promise((r) => setTimeout(r, ms));
  room.arc = "F4_FIXTURE"; room.state = {roster: [], cursor: 0};
  const old = {get: api.get, roster: room.state.roster, add: room.addEventListener, remove: room.removeEventListener,
    Observer: window.ResizeObserver, interval: window.setInterval, clearInterval: window.clearInterval, timeout: window.setTimeout, whenFree: room.whenFree};
  const arc = room.arc, checks = {}, details = {}, unexpected = [], calls = [], gates = [], subscriptions = new Map(), observers = new Set(), intervals = new Map(), retries = [];
  let tracking = false, timerId = -1, transcript = "hold", history = "hold", stream = "ready", ring = "hold", ringBoot = "one";
  const assert = (key, value) => { checks[key] = !!value; };
  const defer = (kind) => new Promise((resolve, reject) => gates.push({kind, resolve, reject}));
  const flush = async () => { await Promise.resolve(); await Promise.resolve(); await wait(20); };
  room.addEventListener = function (type, fn, ...rest) {
    if (tracking && ["append", "state", "roster", "reset", "error"].includes(type)) subscriptions.set(fn, type);
    return old.add.call(this, type, fn, ...rest);
  };
  room.removeEventListener = function (type, fn, ...rest) { subscriptions.delete(fn); return old.remove.call(this, type, fn, ...rest); };
  window.ResizeObserver = class extends old.Observer {
    constructor(fn) { super(fn); this.tracked = tracking; if (tracking) observers.add(this); }
    disconnect() { observers.delete(this); return super.disconnect(); }
  };
  window.setInterval = (fn) => { const id = timerId--; intervals.set(id, fn); return id; };
  window.clearInterval = (id) => { intervals.delete(id); old.clearInterval.call(window, id); };
  // The ring retry is the only zero-delay timeout created by these request paths. Hold it so disposal can beat it.
  window.setTimeout = (fn, ms, ...args) => {
    if (ms === undefined) { retries.push(fn); return timerId--; }
    return old.timeout.call(window, fn, ms, ...args);
  };
  api.get = async (path) => {
    if (path.startsWith("/api/chair/f4-")) {
      calls.push(["transcript", path]);
      if (transcript === "hold") return defer("transcript");
      if (transcript === "reject") throw new Error("fixture no transcript");
      return {cursor: 1, total: 1, lines: [{type: "assistant", text: "fresh transcript"}]};
    }
    if (path.startsWith("/api/conversation?")) {
      calls.push(["history", path]);
      if (history === "hold") return defer(path.includes("before=") ? "older" : "history");
      return {identity: {arc, chair: "f4-seat"}, events: [], more: true, older_before: "room:123"};
    }
    if (path.startsWith("/api/stream?") && (path.includes("from=f4-") || path.includes("limit=2000"))) {
      calls.push(["stream", path]);
      if (stream === "hold") return defer("stream");
      return {events: []};
    }
    if (path.startsWith("/api/activity?chair=f4-")) {
      calls.push(["ring", path]);
      if (ring === "hold") return defer("ring");
      return {boot_id: ringBoot, cursor: 1, items: ring === "empty" ? [] : [{kind: "text", body: "ring fixture"}]};
    }
    unexpected.push(path); throw new Error("Unexpected fixture GET " + path);
  };
  const oldPost = api.post;
  api.post = async (path) => { unexpected.push(path); throw new Error("Unexpected fixture POST " + path); };
  const row = (session = "f4-session", role = "OC") => ({arc, instance: "f4-seat", chair: "f4-seat", session_id: session,
    role, seat: role, origin: "room", declared: true, presence: "room", state: "busy", activity: "busy"});
  room.state.roster = [row(), row("f4-next", "ENG")];
  const panels = [], hosts = [];
  const mount = (opts = {}) => {
    const body = document.createElement("div"); document.body.append(body); hosts.push(body);
    tracking = true; let info;
    try { info = chair.mount(body, {chair: "f4-session", events: "f4-seat", ...opts}); } finally { tracking = false; }
    panels.push(info); return {body, info};
  };
  const settle = async (kind, fail = false) => {
    const selected = gates.filter((g) => g.kind === kind);
    for (const g of selected) {
      gates.splice(gates.indexOf(g), 1);
      if (fail) g.reject(new Error("late fixture failure"));
      else g.resolve(kind === "transcript" ? {cursor: 1, total: 1, lines: [{type: "assistant", text: "LATE"}]}
        : kind === "ring" ? {boot_id: "one", cursor: 1, items: [{kind: "text", body: "LATE"}]}
        : kind === "stream" ? {events: []} : {identity: {arc, chair: "f4-seat"}, events: [], more: false});
    }
    await flush(); return selected.length;
  };
  try {
    assert("isolatedRoomNotStarted", !room.started);
    let delivered = 0;
    const off = room.on("f4-unsubscribe", () => delivered++);
    room.dispatchEvent(new CustomEvent("f4-unsubscribe")); off(); off();
    room.dispatchEvent(new CustomEvent("f4-unsubscribe"));
    assert("unsubscribeIsIdempotent", delivered === 1);
    for (let n = 0; n < 6; n++) {
      const p = mount({compact: true});
      assert("mountOwnsFiveListenersAndObserver" + n, subscriptions.size === 5 && observers.size === 1);
      p.info.dispose(); p.info.dispose(); p.info.setChair("f4-next", "f4-next"); p.info.rebind();
      assert("repeatDisposeReleasesAll" + n, subscriptions.size === 0 && observers.size === 0 && !p.body.children.length);
    }

    // Held transcript success and failure: neither can publish or fall back to a new stream after disposal.
    for (const fail of [false, true]) {
      const p = mount(); p.info.setChair("f4-session", "f4-seat");
      const held = gates.filter((g) => g.kind === "transcript").length;
      p.info.dispose(); const before = calls.length;
      await settle("transcript", fail);
      assert("lateTranscriptInert" + fail, held > 0 && calls.length === before && !p.body.children.length && intervals.size === 0);
    }
    // A rejected OC-history request must not initiate the stream fallback.
    for (const fail of [false, true]) {
      const p = mount({split: true}); p.info.setChair("f4-session", "f4-seat");
      const held = gates.filter((g) => g.kind === "history").length;
      p.info.dispose(); const before = calls.length;
      await settle("history", fail); await settle("transcript", true);
      assert("lateHistoryInert" + fail, held > 0 && calls.length === before && !p.body.children.length && intervals.size === 0);
    }
    history = "ready";
    const older = mount({split: true}); older.info.setChair("f4-session", "f4-seat"); await flush();
    history = "hold"; const olderButton = older.body.querySelector("[data-load-older]");
    assert("olderPagePrerequisiteButtonPresent", !!olderButton); olderButton?.click();
    const olderHeld = gates.filter((g) => g.kind === "older").length;
    older.info.dispose(); const olderCalls = calls.length;
    await settle("older"); await settle("transcript", true);
    assert("lateOlderPageInert", olderHeld > 0 && calls.length === olderCalls && !older.body.children.length);

    transcript = "reject"; stream = "hold";
    const events = mount(); events.info.setChair("f4-session", "f4-seat"); await flush();
    const streamHeld = gates.filter((g) => g.kind === "stream").length;
    events.info.dispose(); const eventCalls = calls.length;
    await settle("stream");
    assert("lateEventsInert", streamHeld > 0 && calls.length === eventCalls && !events.body.children.length && intervals.size === 0);

    // Steward ring response and its restart retry: both are held until after disposal.
    stream = "ready"; history = "ready";
    const activity = mount({split: true, steward: () => true}); activity.info.setChair("f4-session", "f4-seat"); await flush();
    const ringHeld = gates.filter((g) => g.kind === "ring").length;
    activity.info.dispose(); const ringCalls = calls.length;
    await settle("ring");
    assert("lateRingInert", ringHeld > 0 && calls.length === ringCalls && !activity.body.children.length && intervals.size === 0);
    ring = "ready"; ringBoot = "one";
    const retry = mount({split: true, steward: () => true}); retry.info.setChair("f4-session", "f4-seat"); await flush();
    ring = "empty"; ringBoot = "two";
    for (const fn of [...intervals.values()]) fn();
    await flush();
    const queued = retries.splice(0);
    retry.info.dispose(); const retryCalls = calls.length;
    for (const fn of queued) fn(); await flush();
    assert("queuedRingRetryInert", queued.length > 0 && calls.length === retryCalls && intervals.size === 0);

    // Selection-held poll callbacks are already in the shared queue; flushing them after disposal does no read.
    transcript = "ready"; const heldCallbacks = [];
    room.whenFree = (fn) => heldCallbacks.push(fn);
    const selected = mount(); selected.info.setChair("f4-session", "f4-seat"); await flush();
    for (const fn of [...intervals.values()]) fn();
    selected.info.dispose(); const heldCalls = calls.length;
    for (const fn of heldCallbacks) fn(); await flush();
    assert("selectionHeldPollInert", heldCallbacks.length > 0 && calls.length === heldCalls && intervals.size === 0);
    room.whenFree = old.whenFree;

    // Stop remains reversible, and a surviving role can switch to its successor without disposal.
    const reopened = mount(); reopened.info.setChair("f4-session", "f4-seat"); await flush();
    reopened.info.stop(); const stopped = calls.length;
    reopened.info.setChair("f4-next", "f4-next"); await flush();
    assert("stopThenReopenAndOccupantReplacementWork", calls.length > stopped && reopened.body.textContent.includes("fresh transcript") && intervals.size === 1);
    reopened.info.dispose();

    // Drive the real tiles painter directly, avoiding unrelated cockpit paints in this instrumentation sample.
    const tileHost = document.createElement("div"); document.body.append(tileHost); hosts.push(tileHost);
    const wsState = {tiles: {showAll: false, pick: {}}, colors: {}};
    room.state.roster = [];
    tracking = true; let grid;
    try { grid = tiles.mount(tileHost, {ws: wsState, save() {}, arc: () => arc, exclude: () => ""}); } finally { tracking = false; }
    const baseline = subscriptions.size;
    let previous = null;
    for (let n = 0; n < 4; n++) {
      room.state.roster = [row("f4-role-" + n, "ENG")];
      tracking = true; try { grid.paint(); } finally { tracking = false; }
      await flush();
      const card = tileHost.querySelector(".tile");
      assert("tileReappearsFresh" + n, !!card && card !== previous && subscriptions.size === baseline + 5 && observers.size === 1);
      previous = card;
      room.state.roster = []; grid.paint(); await flush();
      assert("vanishedTileReleasesResources" + n, !tileHost.querySelector(".tile") && subscriptions.size === baseline && observers.size === 0 && intervals.size === 0);
    }
    // Dispatch each owned event after all measured chair mounts have been retired. The isolated bus has no index.loadRecent listener.
    room.state.roster = old.roster;
    for (const type of ["append", "state", "roster", "reset", "error"]) {
      const detail = type === "append" ? {id: "room:f4-after", arc, from: "f4-seat", to: [], kind: "say", body: "AFTER DISPOSE"}
        : type === "error" ? new Error("fixture retired panel") : type === "state" ? room.state : type === "roster" ? [] : "fixture-boot";
      const before = {reads: calls.length, timers: intervals.size, listeners: subscriptions.size, observers: observers.size};
      room.dispatchEvent(new CustomEvent(type, {detail})); await flush();
      const retired = hosts.filter((h) => h !== tileHost);
      assert(type + "RetiredDOMUnchanged", retired.every((h) => !h.children.length));
      assert(type + "NoOwnedReads", calls.length === before.reads);
      assert(type + "NoTimerRearm", intervals.size === before.timers);
      assert(type + "NoListenerOrObserverRearm", subscriptions.size === before.listeners && observers.size === before.observers);
      details[type] = {retiredRoots: retired.length, nonemptyRoots: retired.filter((h) => h.children.length).length,
        newReads: calls.slice(before.reads), timers: intervals.size, listeners: subscriptions.size, observers: observers.size};
    }
    assert("noUnexpectedTraffic", unexpected.length === 0);
    return {checks, details, unexpected};
  } catch (e) {
    checks.fixturePrerequisitesCompleted = false; details.error = e.stack;
    return {checks, details, unexpected};
  } finally {
    for (const info of panels) info.dispose();
    for (const g of gates.splice(0)) g.reject(new Error("fixture cleanup"));
    api.get = old.get; api.post = oldPost; room.state.roster = old.roster; room.addEventListener = old.add; room.removeEventListener = old.remove;
    window.ResizeObserver = old.Observer; window.setInterval = old.interval; window.clearInterval = old.clearInterval;
    window.setTimeout = old.timeout; room.whenFree = old.whenFree;
    for (const h of hosts) h.remove();
  }
}
try {
  await send("Runtime.enable"); await send("Page.enable"); await send("Network.enable"); await send("Network.setCacheDisabled", {cacheDisabled: true});
  await send("Fetch.enable", {patterns: [{urlPattern: "*f4-isolated=1*", resourceType: "Document"}]});
  await send("Page.navigate", {url: isolated.href});
  await new Promise((r) => setTimeout(r, 1200));
  const result = await send("Runtime.evaluate", {expression: "(" + scenario.toString() + ")()", awaitPromise: true, returnByValue: true});
  if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
  const got = result.result.value, ok = Object.values(got.checks).every(Boolean) && !errors.length && !got.unexpected.length;
  console.log((ok ? "PASS" : "FAIL") + " chair dispose :: " + JSON.stringify({...got, errors}));
  process.exitCode = ok ? 0 : 1;
} catch (e) {
  console.log("FAIL chair dispose :: " + JSON.stringify({error: e.stack, errors})); process.exitCode = 1;
} finally {
  await fetch("http://127.0.0.1:" + port + "/json/close/" + target.id);
  if (ws.readyState !== WebSocket.CLOSED) await new Promise((resolve) => { ws.addEventListener("close", resolve, {once: true}); ws.close(); });
}
