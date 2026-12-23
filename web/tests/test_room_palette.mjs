// Run: node web/tests/test_room_palette.mjs
// P53-5 slice 1 (Cockpit Design Guide, Tokens and Palette §2.1): the room palette derived from the saved theme_color. The guide's four
// example rows are reproduced exactly, the contrast rules hold for the example, extreme and a coarse grid of seeds in both modes, the
// seed is validated, the Steward window is left neutral, and room.css only reads variables the palette writes. No DOM: a fake root.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {DEFAULT_SEED, applyPalette, clearPalette, contrast, derive, fromHex, mix, paletteVars, seedOrDefault, toHex} from "../panels/room-palette.mjs";

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const BLUE = "#6AA9FF", GREEN = "#2EAE73";

// the guide's reference swatches (§2.1 second table)
const ROWS = [
  ["dark", BLUE, "#162232", "#202F41", "#334F70", "#76B0FF", "#94C1FF"],
  ["dark", GREEN, "#0F2321", "#18302D", "#215146", "#3FB47E", "#73C9A1"],
  ["light", BLUE, "#E1EAF5", "#F6FAFF", "#D8E6F8", "#4B78B5", "#406599"],
  ["light", GREEN, "#DBEAE7", "#F2FAF7", "#CEE7E1", "#238659", "#1E714B"],
];
for (const [mode, seed, canvas, card, bubble, fill, accent] of ROWS) {
  const v = paletteVars(seed, mode);
  assert.deepEqual([v["--room-canvas"], v["--room-card"], v["--room-bubble"], v["--room-fill"], v["--room-accent-ink"]],
    [canvas, card, bubble, fill, accent], `${mode} ${seed}`);
}

// helpers: sRGB mix rounds each channel; contrast is WCAG
assert.deepEqual(mix([0, 0, 0], [255, 255, 255], 0.5), [128, 128, 128]);
assert.equal(toHex([10, 171, 255]), "#0AABFF");
assert.deepEqual(fromHex("#0AABFF"), [10, 171, 255]);
assert.equal(contrast([0, 0, 0], [255, 255, 255]), 21);
assert.equal(contrast([119, 119, 119], [119, 119, 119]), 1);

// the seed: an opaque six-digit hex, upper-cased; anything else is the default
assert.equal(seedOrDefault("#2eae73"), "#2EAE73");
for (const bad of [undefined, null, "", "#fff", "#2EAE73FF", "2EAE73", "red", "#GGGGGG", 5, {}]) assert.equal(seedOrDefault(bad), DEFAULT_SEED, String(bad));
assert.deepEqual(paletteVars("nonsense", "dark"), paletteVars(DEFAULT_SEED, "dark"));
assert.deepEqual(paletteVars(BLUE, "sepia"), paletteVars(BLUE, "dark"), "an unknown mode is dark");

// the contrast rules (§1.3, §2.1): ink 4.5 and required edge 3 on every structural surface; label 4.5 on the fill in rest, hover and
// pressed; the fill 3 and accent ink 4.5 on every structural surface. The decorative divider is not a background or a required edge.
const seeds = [BLUE, GREEN, "#000000", "#FFFFFF", "#FFE600", "#FF0000", "#00FF00", "#0000FF"];
for (const r of [0, 85, 170, 255]) for (const g of [0, 85, 170, 255]) for (const b of [0, 85, 170, 255]) seeds.push(toHex([r, g, b]));
for (const mode of ["dark", "light"]) for (const seed of new Set(seeds)) {
  const d = derive(seed, mode), at = `${mode} ${seed}`;
  const entries = Object.entries(d.surfaces).filter(([role]) => role !== "divider"), backgrounds = entries.map(([, rgb]) => rgb);
  for (const [role, bg] of entries) {
    assert.ok(contrast(d.ink, bg) >= 4.5, `ink ${at}`);
    assert.ok(contrast(d.ink2, bg) >= 4.5, `secondary ink ${at}`);
    if (role !== "bubble") assert.ok(contrast(d.edge, bg) >= 3, `control edge ${at}`);   // The owner's bubble ring is decorative (P54-14)
    assert.ok(contrast(d.accentInk, bg) >= 4.5, `accent ink ${at}`);
    for (const [state, c] of [["fill", d.fill], ["hover", d.fillHover], ["pressed", d.fillPress]]) assert.ok(contrast(c, bg) >= 3, `${state} on surface ${at}`);
  }
  for (const [state, c] of [["fill", d.fill], ["hover", d.fillHover], ["pressed", d.fillPress]]) assert.ok(contrast(d.label, c) >= 4.5, `label on ${state} ${at}`);
}

// The owner's dark bubble is clamped per seed (P54-14): the default blue clears the table's 24% (a lighter bubble than before) and the white seed,
// which cannot afford it, keeps exactly the table value. Light is the table value for every seed.
{ const darkBubble = (seed) => derive(seed, "dark").surfaces.bubble, at = (seed, pct) => mix(fromHex("#1B2932"), fromHex(seed), pct / 100);
  assert.notDeepEqual(darkBubble(BLUE), at(BLUE, 24)); assert.ok(darkBubble(BLUE).reduce((a, b) => a + b) > at(BLUE, 24).reduce((a, b) => a + b), "blue is lighter than the table value");
  assert.deepEqual(darkBubble("#FFFFFF"), at("#FFFFFF", 24), "white keeps the table value");
  for (const seed of seeds) assert.deepEqual(derive(seed, "light").surfaces.bubble, mix(fromHex("#EFF3F7"), fromHex(seed), 0.17), `light ${seed}`); }

// hover and pressed move 6% and 10% further toward the endpoint (white in dark, black in light)
{ const d = derive(BLUE, "dark");
  assert.deepEqual(d.fillHover, mix(d.fill, [255, 255, 255], 0.06)); assert.deepEqual(d.fillPress, mix(d.fill, [255, 255, 255], 0.10));
  const l = derive(BLUE, "light");
  assert.deepEqual(l.fillHover, mix(l.fill, [0, 0, 0], 0.06)); assert.deepEqual(l.fillPress, mix(l.fill, [0, 0, 0], 0.10)); }

// only --room-* names, so a fixed identity, semantic or vendor color can never be written by the palette
for (const name of Object.keys(paletteVars(BLUE, "light"))) assert.match(name, /^--room-[a-z0-9-]+$/);
assert.equal(paletteVars(BLUE, "dark")["--room-marker"], BLUE, "the raw seed is the decorative marker");

// the root: painted for the mode data-theme says; the Steward window is cleared, not painted
function fakeRoot(dataset) {
  const style = new Map();
  return {dataset, style: {setProperty: (k, v) => style.set(k, v), removeProperty: (k) => style.delete(k)}, vars: style};
}
{ const root = fakeRoot({theme: "light"});
  assert.deepEqual(applyPalette(root, GREEN), paletteVars(GREEN, "light"));
  assert.equal(root.vars.get("--room-canvas"), "#DBEAE7"); assert.equal(root.dataset.roomPalette, "on", "a painted root is marked for the hover rules");
  root.dataset.theme = "dark"; applyPalette(root, GREEN);
  assert.equal(root.vars.get("--room-canvas"), "#0F2321", "a theme change repaints in the other mode");
  applyPalette(root, "bogus");
  assert.equal(root.vars.get("--room-canvas"), paletteVars(DEFAULT_SEED, "dark")["--room-canvas"], "a bad seed paints the default");
  root.dataset.window = "steward";
  assert.equal(applyPalette(root, GREEN), null); assert.equal(root.vars.size, 0, "the Steward window keeps its neutral identity");
  assert.equal(root.dataset.roomPalette, undefined, "and is not marked");
  delete root.dataset.window; applyPalette(root, GREEN); assert.ok(root.vars.size > 10);
  clearPalette(root); assert.equal(root.vars.size, 0); assert.equal(root.dataset.roomPalette, undefined); }

// room.css: the roots read the palette with their old literal as the fallback, every --room-* it reads is one the palette writes, and
// the fixed status and vendor roles are not mapped onto it
{ const css = read("../room.css").replace(/\/\*[\s\S]*?\*\//g, ""), written = new Set(Object.keys(paletteVars(BLUE, "dark")));
  const used = new Set([...css.matchAll(/var\((--room-[a-z0-9-]+)/g)].map((m) => m[1]));
  assert.ok(used.size >= 10, "room.css reads the palette");
  for (const name of used) assert.ok(written.has(name), `room.css reads ${name}, which the palette never writes`);
  for (const role of ["--bg", "--panel", "--panel2", "--control", "--jake", "--line", "--accent", "--on-accent", "--ink", "--muted"])
    assert.equal([...css.matchAll(new RegExp(`^\\s*(?:[^{]*\\s)?${role}: var\\(--room-[a-z0-9-]+, [^;]+;`, "gm"))].length >= 2, true, `${role} maps in both modes`);
  for (const fixed of ["--ok", "--ok-bg", "--warn", "--warn-bg", "--bad", "--bad-bg", "--busy", "--idle", "--vacant"])
    assert.doesNotMatch(css, new RegExp(`${fixed}: [^;]*--room-`), `${fixed} stays fixed`);
  // P53 slice 2, the Dashboard: hover and pressed move --btn-bg, which only a button painting from the fill reads (the plain button and Send);
  // the shell and the Dashboard's panes read the rail, selected, incoming, bubble, code and card roles; one zero-specificity focus ring.
  assert.match(css, /^button \{ cursor: pointer; background: var\(--btn-bg, var\(--room-fill, var\(--accent\)\)\);/m, "the plain button paints from the fill");
  assert.match(css, /^:root\[data-room-palette\] button:not\(:disabled\):hover \{ --btn-bg: var\(--room-fill-hover\); \}/m);
  assert.match(css, /^:root\[data-room-palette\] button:not\(:disabled\):active \{ --btn-bg: var\(--room-fill-press\); \}/m);
  assert.match(css, /^\.chair-composer \[data-send\] \{ background: var\(--btn-bg, var\(--room-fill, #1a9bb0\)\)/m, "Send follows them");
  assert.match(css, /^:root\[data-theme="light"\] \.chair-composer \[data-send\] \{ background: var\(--btn-bg, var\(--room-fill, #12717f\)\); \}/m);
  assert.match(css, /^:root\[data-room-palette\] \.chair-composer \[data-send\]:hover:not\(:disabled\) \{ filter: none; \}/m, "a painted Send is not also brightened");
  assert.match(css, /^:where\(:root\[data-room-palette\] \.nav-rail, :root\[data-room-palette\] \.command-header, :root\[data-room-palette\] body\[data-view="dashboard"\] \.workspace\) :focus-visible\s*\{ outline: 2px solid var\(--room-accent-ink\); outline-offset: 2px; \}/m);
  const rule = (selector) => [...css.matchAll(new RegExp("^" + selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + " \\{([^}]*)\\}", "gm"))].map((m) => m[1]).join(" ");   // every rule of that selector
  assert.match(css, /body\.cockpit-app \{ overflow: hidden; background: var\(--room-canvas,/, "the Dashboard canvas is the canvas role");
  assert.match(rule(".nav-rail"), /background: var\(--room-rail, /);
  assert.match(rule(".command-header"), /background: var\(--room-rail, /);
  assert.match(rule(".nav-item.active"), /background: var\(--room-selected, /);
  assert.match(rule(".telemetry-card"), /background: var\(--room-card, /);
  assert.match(rule(".activity-lane"), /background: var\(--room-code, /);
  assert.match(rule(".conversation-lane .tx .ln"), /background: var\(--room-incoming, /);
  assert.match(rule(".conversation-lane .tx .ln.user"), /background: var\(--room-bubble, /);
  assert.match(css, /--roster-card-bg: var\(--room-raised, [^;]+; --roster-card-hover: var\(--room-selected, /, "roster cards sit on the raised role");
  assert.match(rule(".composer-right"), /margin-left: auto/, "Send keeps the trailing edge when a narrow dock wraps it");
  // P53 slice 3, the Workroom (guide §5.1): role cards keep the heavier shadow token than a Dashboard panel (orch 1498474), the page title at
  // 24/30, equal columns by default and one column under 1100 px of page (a container query on the view, not the window), with rows tall
  // enough to read and the page scrolling.
  assert.match(rule(".panel.tile"), /box-shadow: var\(--shadow\);/, "a role card wears the shadow token");
  assert.match(css, /--shadow: 0 12px 34px rgba\(0, 5, 18, \.35\);/, "the token is the deeper 12px 34px shadow");
  assert.match(rule(".panel"), /box-shadow: 0 8px 22px var\(--lt-shadow, /, "a Dashboard panel's is the lighter 8px 22px, so the role card is heavier");
  assert.match(rule(".workroom-view"), /container-type: inline-size; overflow-y: auto;/);
  assert.match(rule(".workroom-view .view-intro h2"), /font-size: 24px; line-height: 30px;/);
  assert.match(rule(".tiles"), /grid-template-columns: repeat\(2, minmax\(0, 1fr\)\)/, "two equal columns by default");
  const narrow = css.match(/@container \(max-width: 1100px\) \{([\s\S]*?)\n\}/)?.[1] ?? "";
  assert.match(narrow, /\.workroom-view \.tiles \{ flex: none; grid-template-columns: minmax\(0, 1fr\); grid-auto-rows: auto max\(360px, 55vh\); \}/);
  assert.match(narrow, /font-size: 22px; line-height: 28px;/);
  // P53 slice 4, Since Last Check (guide §5.2): the title at 24/30, a panel as tall as its content up to a reading width (so an empty result
  // is one compact card), the check time and scope as the line under the title, each kind a bordered card with aligned time/text rows that
  // keep their pointer and focus cues, the stale "reading…" card hidden under a load error, and the time over the text in a narrow page.
  assert.match(rule('[data-view="away"]'), /container-type: inline-size; overflow-y: auto;/);
  assert.match(rule('[data-view="away"] .detail-head h2'), /font-size: 24px; line-height: 30px;/);
  assert.match(rule('[data-view="away"] .detail-host > .panel'), /flex: 0 1 auto; width: 100%; max-height: 100%;/);
  assert.match(rule('[data-view="away"] .panel > .body > .note'), /padding: 13px 15px 0;/, "the check time and scope sit directly under the title");
  assert.match(rule('[data-view="away"] .panel > .body:has(> .err) .away .empty'), /display: none;/, "a failed load shows the error, not the stale reading card");
  assert.match(rule(".away .empty"), /border: 1px solid var\(--lt-line, [^;]+; border-radius: 11px; background: var\(--lt-raised, /, "the empty result is one card");
  assert.match(rule(".away .empty"), /font-style: normal;/);
  assert.match(rule(".away-kind"), /border: 1px solid var\(--lt-line, [^;]+; border-radius: 11px; background: var\(--lt-raised, [^;]+; overflow: hidden;/);
  assert.match(rule(".away-line"), /display: grid; grid-template-columns: 9\.5rem minmax\(0, 1fr\);[^}]*cursor: pointer;/, "a row is an aligned time column and a text column");
  assert.match(rule(".away-line:hover"), /background: var\(--lt-tint, /);
  assert.match(rule(".away-line:focus-visible"), /outline: 2px solid var\(--lt-line-accent, /, "a keyboard-focused row shows a ring");
  assert.match(css, /@container \(max-width: 560px\) \{ \.away-line \{ grid-template-columns: minmax\(0, 1fr\); gap: 2px; \} \}/);
  // P53-7 Workroom: one sizing rule for any number of roles. A card is a header row and a feed row (a subgrid, so paired transcripts start
  // level), the feed row has a readable floor, and the body is size-contained so a transcript's length never sizes a row. At 1500 px and
  // under the menu track is the rail's width, so a keyboard ring on a row stays inside the rail.
  assert.match(rule(".tiles"), /grid-auto-rows: auto minmax\(14rem, 1fr\);/, "header rows are natural height, feed rows have a floor and share the page");
  assert.match(rule(".panel.tile"), /grid-row: span 2; grid-template-rows: subgrid; row-gap: 0;/);
  assert.match(rule(".panel.tile > .body"), /contain: size;/);
  assert.doesNotMatch(css, /short-cards|--tile-rows/, "no second sizing rule");
  const railFit = css.match(/@media \(max-width: 1500px\) \{([\s\S]*?)\n\}/)?.[1] ?? "";
  assert.match(rule(".nav-rail nav"), /grid-template-columns: minmax\(0, 1fr\);/, "the menu track is the rail's width");
  assert.match(railFit, /\.nav-item \{ min-width: 0; gap: 6px; padding: 7px 8px; \}/);
  assert.match(css, /\.app-shell \{ grid-template-columns: 150px minmax\(0, 1fr\); \}/, "the rail is 150 px at this width");
  const awayJs = read("../panels/away.js");
  assert.match(awayJs, /role="button" tabindex="0" data-go=/, "the rows keep the button role, focus stop and link the styling relies on");
  const page = read("../index.html");
  assert.match(page, /import \* as roomPalette from "\/web\/panels\/room-palette\.mjs"/);
  assert.match(page, /roomPalette\.applyPalette\(root, shownSeed\)/, "the page paints the seed it shows");
  assert.match(page, /new MutationObserver\(paintPalette\)\.observe\(document\.documentElement, \{attributes: true, attributeFilter: \["data-theme", "data-window"\]\}\)/,
    "a theme or window change repaints");
  assert.match(page, /shownSeed = roomPalette\.seedOrDefault\(arcThemeEl\.value\); paintPalette\(\);/, "the picker previews through the palette");
  assert.match(page, /paintArcIdentity\(undefined, failed && room\.arc === arc\)/, "a failed save restores the issuing room's saved palette"); }

// P53-5: what stayed default blue under another room's seed. The phase-dot rings are state colors and stay fixed in every room (owner
// room:663376, the Project and Phase screens); the headroom fill is the status color; the hour bar is the solid room fill, which the
// loop above holds at 3:1 against its raised-role track.
{ const css = read("../room.css").replace(/\/\*[\s\S]*?\*\//g, "");
  const body = (selector) => css.split("\n").find((line) => line.startsWith(selector + " {")) ?? "";
  for (const [state, token, dark] of [["done", "done", "#6aa9ff"], ["active", "active", "#8d99ff"]])
    for (const selector of [`.progress-node.${state}`, `.project-phase-row.${state} .progress-row-state i`])
      assert.ok(body(selector).includes(`border-color: var(--lt-dot-${token}, ${dark});`), `${selector} keeps its own ring`);
  for (const selector of [".progress-node.active", ".project-phase-row.active .progress-row-state i"])
    assert.ok(body(selector).includes("background: radial-gradient(circle, #8d99ff 0 30%, var(--lt-surface, #14263c) 34%);"), `${selector} is an outline with a centre dot`);
  assert.match(css, /--lt-dot-done: #1f6fe0; --lt-dot-active: #5b63d3;/, "the light rings are fixed too");
  assert.match(body(".mini-headroom b"), /background: var\(--ok\);/);
  assert.match(body(".hour-row u"), /background: var\(--room-fill, var\(--accent\)\); text-decoration: none;/); }

console.log("test_room_palette: ok");
