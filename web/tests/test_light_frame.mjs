// Run: node web/tests/test_light_frame.mjs
// Initial appearance, exact parent/origin binding and updates without navigation use one receiver on every framed page.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {cockpitAppearance, cockpitTheme, followTheme, themedSrc} from "../panels/theme_frame.js";
import {paletteVars} from "../panels/room-palette.mjs";
import * as steward from "../switchboard/steward.mjs";
import * as board from "../switchboard/switchboard.mjs";
import * as appearance from "../switchboard/appearance.mjs";

for (const page of [steward, board]) for (const name of Object.keys(appearance))
  assert.equal(page[name], appearance[name], `the served page reuses the shared ${name}`);

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");

// the cockpit's theme is light only when its data-theme says so
assert.equal(cockpitTheme({dataset: {theme: "light"}}), "light");
for (const t of ["dark", undefined, "", "LIGHT", "sepia"]) assert.equal(cockpitTheme({dataset: {theme: t}}), "dark", String(t));

// the first-load address: light adds the parameter; dark adds none and clears a stale one; path, card, op and hash survive
assert.equal(themedSrc("http://127.0.0.1:8780/", "light"), "http://127.0.0.1:8780/?theme=light");
assert.equal(themedSrc("http://127.0.0.1:8780/", "dark"), "http://127.0.0.1:8780/");
assert.equal(themedSrc("http://127.0.0.1:8780/steward", "light"), "http://127.0.0.1:8780/steward?theme=light");
assert.equal(themedSrc("http://127.0.0.1:8780/?card=steward-seat&op=ab1#top", "light"), "http://127.0.0.1:8780/?card=steward-seat&op=ab1&theme=light#top");
assert.equal(themedSrc("http://127.0.0.1:8780/?theme=light&card=x", "dark"), "http://127.0.0.1:8780/?card=x");
assert.equal(themedSrc("http://127.0.0.1:8780/?theme=dark", "light"), "http://127.0.0.1:8780/?theme=light");
for (const odd of ["", "about:blank", "/relative", "javascript:1"]) assert.equal(themedSrc(odd, "light"), odd, `not http(s): ${odd}`);

// the follower: filtered observer, posts to the frame's own origin on a change and on load, and stops cleanly
{ const posts = [], listeners = {}, calls = [];
  const frame = {contentWindow: {postMessage: (...a) => posts.push(a)}, addEventListener: (n, f) => { listeners[n] = f; }, removeEventListener: (n, f) => { if (listeners[n] === f) delete listeners[n]; }};
  let observer;
  const Observer = class { constructor(cb) { this.cb = cb; observer = this; } observe(...a) { calls.push(["observe", ...a]); } disconnect() { calls.push(["disconnect"]); } };
  let seed = "#6AA9FF";
  const root = {dataset: {theme: "dark"}, style: {getPropertyValue: () => seed}};
  const stop = followTheme(frame, "http://127.0.0.1:8780", root, Observer);
  assert.deepEqual(calls[0], ["observe", root, {attributes: true, attributeFilter: ["data-theme", "style", "data-window"]}]);
  root.dataset.theme = "light"; observer.cb();
  assert.deepEqual(posts.at(-1), [cockpitAppearance(root), "http://127.0.0.1:8780"], "complete appearance, exact target origin");
  observer.cb(); assert.equal(posts.length, 1, "unrelated style mutations do not post");
  seed = "#2eae73"; observer.cb();
  assert.equal(posts.at(-1)[0].tsarSeed, "#2EAE73", "seed-only preview posts normalized roles");
  root.dataset.theme = "dark"; listeners.load();
  assert.deepEqual(posts.at(-1), [cockpitAppearance(root), "http://127.0.0.1:8780"], "load sends the latest appearance");
  listeners.load(); assert.equal(posts.length, 4, "load resends even with an unchanged key");
  root.dataset.window = "steward"; observer.cb();
  assert.deepEqual(posts.at(-1)[0], {tsarTheme: "dark", tsarNeutral: true}, "identity alone clears the room palette");
  seed = "#FFFF00"; observer.cb(); assert.equal(posts.length, 5, "neutral seed changes have no visible effect");
  root.dataset.theme = "light"; observer.cb();
  assert.deepEqual(posts.at(-1)[0], {tsarTheme: "light", tsarNeutral: true});
  delete root.dataset.window; observer.cb();
  assert.equal(posts.at(-1)[0].tsarSeed, "#FFFF00", "leaving Steward restores the latest room seed");
  stop();
  assert.deepEqual(calls.at(-1), ["disconnect"]); assert.equal(listeners.load, undefined, "stopped: no observer, no load listener");
  const gone = {contentWindow: null, addEventListener() {}, removeEventListener() {}};       // a frame with no window yet is no crash
  followTheme(gone, "http://x", root, Observer); observer.cb(); }

// The URL preserves operation context while carrying public resolved roles and the real parent origin.
const origin = "http://127.0.0.1:8787", own = "http://127.0.0.1:8780";
const packet = (seed = "#2EAE73", mode = "light") => ({tsarTheme: mode, tsarSeed: seed, tsarPalette: paletteVars(seed, mode)});
const neutral = {tsarTheme: "light", tsarNeutral: true};
const query = (p = packet(), binding = origin) => new URL(themedSrc(own + "/steward?card=steward-seat&op=ab1#top", p, binding)).search;
const url = new URL(themedSrc(own + "/steward?card=x&op=ab1#top", packet(), origin));
assert.equal(url.pathname, "/steward"); assert.equal(url.searchParams.get("card"), "x");
assert.equal(url.searchParams.get("op"), "ab1"); assert.equal(url.hash, "#top");
assert.equal(url.searchParams.get("parentOrigin"), origin);
url.searchParams.set("old", "boot");
const neutralUrl = new URL(themedSrc(url.href, neutral, origin));
assert.equal(neutralUrl.searchParams.get("roomNeutral"), "1");
assert.equal(neutralUrl.searchParams.has("roomSeed"), false); assert.equal(neutralUrl.searchParams.has("roomPalette"), false);
assert.equal(neutralUrl.searchParams.get("card"), "x"); assert.equal(neutralUrl.searchParams.get("op"), "ab1");
assert.equal(neutralUrl.searchParams.get("old"), "boot"); assert.equal(neutralUrl.hash, "#top");
assert.equal(new URL(themedSrc(neutralUrl.href, packet(), origin)).searchParams.has("roomNeutral"), false);

// Supported inputs apply atomically; a foreign, malformed or partially valid packet has no effect.
const PARENT = {name: "parent"}, OTHER = {name: "other"};
for (const m of [appearance]) {
  assert.equal(m.themeParam("?theme=light"), "light");
  assert.equal(m.themeParam("?card=steward-seat&theme=light"), "light");
  for (const s of ["", "?theme=dark", "?theme=Light", "?theme=", "?theme=light%20", "?card=x"]) assert.equal(m.themeParam(s), "dark", s);
  for (const seed of ["#6AA9FF", "#2EAE73", "#000000", "#FFFFFF", "#FFFF00"]) for (const mode of ["dark", "light"]) {
    const p = packet(seed, mode), q = query(p);
    assert.deepEqual(m.appearanceSnapshot(p), p); assert.deepEqual(m.initialAppearance(q), p);
    assert.equal(m.parentOriginFor(q, origin + "/?x=1", own), origin);
    assert.equal(m.parentOriginFor(q, "", own), origin, "empty referrer retains the validated binding");
    assert.deepEqual(m.appearanceFromMessage({source: PARENT, origin, data: p}, PARENT, origin), p);
  }
  const malformed = [null, "light", 5, {}, {tsarTheme: "light"}, {...packet(), tsarTheme: "sepia"},
    {...packet(), tsarNeutral: true}, {...packet(), tsarNeutral: false}, {...neutral, tsarSeed: undefined},
    {...neutral, tsarPalette: {}}, {...neutral, tsarNeutral: "true"}, {...neutral, tsarTheme: "sepia"},
    {...packet(), tsarSeed: "#2eae73"}, {...packet(), tsarSeed: "#fff"}, {...packet(), tsarSeed: "#000000"},
    {...packet(), tsarPalette: {...packet().tsarPalette, "--evil": "#FFFFFF"}},
    {...packet(), tsarPalette: {...packet().tsarPalette, "--room-card": "url(x)"}},
    {...packet(), tsarPalette: {...packet().tsarPalette, "--room-edge": "#12345678"}}];
  const missing = packet(); delete missing.tsarPalette["--room-edge"]; malformed.push(missing);
  for (const p of malformed) {
    const writes = [], root = {dataset: {theme: "dark"}, style: {setProperty: (...a) => writes.push(a)}};
    assert.equal(m.appearanceSnapshot(p), null); assert.equal(m.applyAppearance(root, p), false);
    assert.equal(root.dataset.theme, "dark"); assert.equal(writes.length, 0, "no partial writes");
  }
  for (const [source, from, binding] of [[OTHER, origin, origin], [PARENT, own, origin], [PARENT, "", origin], [PARENT, "null", origin], [PARENT, origin, null]])
    assert.equal(m.appearanceFromMessage({source, origin: from, data: packet()}, PARENT, binding), null);
  for (const bad of ["https://127.0.0.1:8787", "http://localhost:8787", "http://127.0.0.1:0", "http://127.0.0.1:65536",
    "http://127.0.0.1:8787/", origin + "/path", origin + "?x=1", origin + "#x", "http://user@127.0.0.1:8787", "http://127.0.0.1.evil:8787", "null", ""])
    assert.equal(m.parentOriginFor(query(packet(), bad), "", own), null, bad);
  assert.equal(m.parentOriginFor(query(), own + "/", own), null, "conflicting referrer");
  assert.equal(m.parentOriginFor("", origin + "/", own), null, "missing parameter is not supplied by a referrer");
  for (const bad of ["{", " ".repeat(2049), "[]", "null"]) {
    const q = new URLSearchParams(query()); q.set("roomPalette", bad);
    assert.equal(m.initialAppearance(q.toString()), null);
  }
  // Start the real receiver with a tiny DOM. The binding is captured once, foreign packets cannot alter it or the status.
  const fakeView = (search, referrer = "", direct = false) => {
    const values = {}, notices = [], listeners = {};
    const root = {dataset: {}, style: {setProperty: (n, v) => { values[n] = v; }, removeProperty: (n) => { delete values[n]; }}};
    const view = {location: {search, origin: own}, parent: PARENT, addEventListener: (n, f) => { listeners[n] = f; },
      document: {documentElement: root, referrer, body: {dataset: {}, prepend: (n) => notices.push(n)},
        createElement: () => ({setAttribute() {}, remove() { notices.splice(notices.indexOf(this), 1); }})}};
    if (direct) view.parent = view;
    return {view, values, notices, listeners, root};
  };
  const direct = fakeView(query(), "", true); m.startAppearance(direct.view);
  assert.equal(direct.root.dataset.theme, "light"); assert.deepEqual(direct.values, {}); assert.deepEqual(direct.listeners, {});
  assert.deepEqual(direct.view.document.body.dataset, {}, "direct page keeps its rail layout");
  assert.deepEqual(m.initialAppearance(query(neutral)), neutral);
  for (const q of [query(neutral) + "&roomSeed=", query(neutral) + "&roomPalette={}", query(neutral).replace("roomNeutral=1", "roomNeutral=0")])
    assert.equal(m.initialAppearance(q), null, "mixed or malformed neutral URLs are refused");
  const initialNeutral = fakeView(query(neutral)); m.startAppearance(initialNeutral.view);
  assert.equal(initialNeutral.root.dataset.theme, "light"); assert.deepEqual(initialNeutral.values, {});
  assert.equal(initialNeutral.notices.length, 0); assert.equal(initialNeutral.view.document.body.dataset.framed, "1");
  const good = fakeView(query()); m.startAppearance(good.view); assert.deepEqual(good.values, packet().tsarPalette);
  good.view.location.search = query(packet(), own);
  good.listeners.message({source: PARENT, origin: own, data: packet("#FFFF00", "dark")});
  assert.equal(good.root.dataset.theme, "light", "a later URL change cannot rebind the receiver");
  good.listeners.message({source: PARENT, origin, data: packet("#FFFF00", "dark")});
  assert.equal(good.root.dataset.theme, "dark"); assert.equal(good.values["--room-marker"], "#FFFF00");
  good.root.style.setProperty("--unrelated", "keep");
  for (const data of malformed) good.listeners.message({source: PARENT, origin, data});
  good.listeners.message({source: OTHER, origin, data: neutral});
  good.listeners.message({source: PARENT, origin: own, data: neutral});
  assert.equal(good.values["--room-marker"], "#FFFF00", "malformed or foreign resets cannot clear a valid palette");
  good.listeners.message({source: PARENT, origin, data: neutral});
  assert.equal(good.root.dataset.theme, "light"); assert.equal(good.root.dataset.roomPalette, undefined);
  assert.deepEqual(good.values, {"--unrelated": "keep"}, "reset clears every role and preserves other styles");
  good.listeners.message({source: PARENT, origin, data: packet()});
  assert.deepEqual(good.values, {...packet().tsarPalette, "--unrelated": "keep"}, "colored appearance can return on the same root");
  for (const ref of ["", own + "/"]) {
    const bad = fakeView(ref ? query() : "?theme=light", ref); m.startAppearance(bad.view);
    assert.equal(bad.notices.length, 1); assert.equal(bad.notices[0].textContent, "Room appearance is unavailable in this view.");
    assert.match(bad.notices[0].className, /appearance-status/);
    bad.listeners.message({source: PARENT, origin, data: packet()});
    bad.listeners.message({source: PARENT, origin, data: neutral});
    assert.deepEqual(bad.values, {}); assert.equal(bad.notices.length, 1);
  }
}

// the CSS: a light block exists and sets every variable the dark :root sets, so no framed page keeps a dark value in light
{ const css = read("../switchboard/switchboard.css");
  const names = (block) => [...block.matchAll(/(--[\w-]+):/g)].map((m) => m[1]).sort();
  const dark = css.match(/^:root \{([^}]*)\}/m)[1], light = css.match(/^:root\[data-theme="light"\] \{([^}]*)\}/m)[1];
  assert.deepEqual(names(light), names(dark));
  assert.match(light, /color-scheme: light/); assert.match(dark, /color-scheme: dark/); }

// the panel wires it: the address carries the theme, the follower starts for an http(s) frame and stops on repaint and dispose
{ const src = read("../panels/projects.js");
  assert.match(src, /import \{cockpitAppearance, followTheme, themedSrc\} from "\/web\/panels\/theme_frame\.js"/);
  assert.match(src, /src="\$\{esc\(themedSrc\(src, cockpitAppearance\(document\.documentElement\)\)\)\}"/);
  assert.match(src, /stopTheme = followTheme\(host\.firstElementChild, new URL\(src\)\.origin\)/);
  assert.equal(src.match(/stopTheme\?\.\(\)/g).length, 2, "stopped before a repaint and in dispose"); }

console.log("test_light_frame: ok");
