// Run: node web/tests/test_detached_panes.mjs
// G94 (B): the Steward window swaps the Roster pane out of the page, and the page used to rebuild it on every roster,
// append, desk, permdue and tests event anyway. paintTeam and paintControl return at their entry while their pane is not
// connected, and paintStewardProfile paints the Roster straight after it re-attaches it (G97: Control stays attached in every room). A source pin (the page code is a module script,
// so the functions cannot be imported); the live proof is a renderer CPU sample in the frame.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";

const html = readFileSync(new URL("../index.html", import.meta.url), "utf8").replace(/\r\n/g, "\n");
const body = (name) => {
  const start = html.indexOf(`function ${name}(`);
  assert.ok(start >= 0, `${name} exists`);
  return html.slice(start, html.indexOf("\n}\n", start));
};

// the skip: the first statement of each painter, so every caller (roster, append, desk, permdue, tests) is covered at once
assert.match(body("paintTeam"), /^function paintTeam\([^)]*\) \{\n  if \(!teamEl\.isConnected\) return;/);
assert.match(body("paintControl"), /^function paintControl\([^)]*\) \{\n  if \(!controlEl\.isConnected\) \{ paintMasthead\(s\); return; \}/);     // the Steward window's masthead paints through here (P38-2)
assert.match(body("paintMasthead"), /^function paintMasthead\([^)]*\) \{\n  if \(!mastEl\.isConnected \|\| typingInMast\(\)\) return;/);

// the re-attach: leaving the Steward profile puts both panes back and paints both in the same branch
const profile = body("paintStewardProfile");
assert.match(profile, /els\.left\.replaceChildren\(steward \? stewLeftEl : teamEl\)/);
assert.match(profile, /paintControl\(\);\n    if \(!steward\) paintTeam\(\);/);
assert.ok(profile.indexOf("els.left.replaceChildren") < profile.indexOf("paintTeam()"), "paint follows the re-attach");

// G97: the Steward window has no terminal iframe (it made the frame lag). P38-2: its right pane is the masthead, swapped for Control on the
// profile change and back, and the masthead's body is mounted after the swap; the pane's name stays Control
assert.doesNotMatch(html, /terminalEl|terminalHtml\(/);
assert.match(profile, /els\.right\.replaceChildren\(steward \? mastEl : controlEl\);\n    if \(steward\) showMastTab\(\); else hideMast\(\);/);
assert.match(html, /right: "Control"\}/);
assert.doesNotMatch(html, /right: "Terminal"/);

console.log("PASS detached panes");
