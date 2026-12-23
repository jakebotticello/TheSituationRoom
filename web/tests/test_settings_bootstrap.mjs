// Execute the cockpit's entry handler and final boot statements without a browser or live API.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {test} from "node:test";
import {Script} from "node:vm";

const html = readFileSync(new URL("../index.html", import.meta.url), "utf8");
const nav = html.match(/document.addEventListener\("click", \(e\) => \{\r?\n  const go = e.target.closest\("\[data-go\]"\);[\s\S]*?\r?\n\}\);/);
assert.ok(nav, "the real navigation handler is present");
const entryStart = html.indexOf(`document.addEventListener("click", (e) => { if (e.target.closest('[data-go="settings"]'))`);
const entryEnd = html.indexOf("\n// oc#223: the Roster card", entryStart);
const helperStart = html.lastIndexOf("\nfunction loadSettings()", entryStart);
assert.ok(entryStart >= 0 && entryEnd > entryStart, "the real Settings entry wiring is present");
const entry = html.slice(helperStart < 0 ? entryStart : helperStart, entryEnd);
const bootStart = html.lastIndexOf("\napplyScale();");
const bootEnd = html.indexOf("</script>", bootStart);
assert.ok(bootStart >= 0 && bootEnd > bootStart, "the final boot statements are present");
const boot = html.slice(bootStart, bootEnd);
const sources = ["guests", "phones", "pairing", "logins", "apiAuth"];

function start(savedView) {
  const calls = [], clicks = [];
  const document = {body: {dataset: {}}, addEventListener(type, fn) {
    assert.equal(type, "click"); clicks.push(fn);
  }};
  const refresh = (source) => () => calls.push({source, view: document.body.dataset.view});
  const context = {document, activeView: savedView, applyScale() {}, buildDashboard() {}, room: {start() {}},
    showView(view) { document.body.dataset.view = view; },
    loadGuests: refresh("guests"), loadPhones: refresh("phones"), loadPairing: refresh("pairing"),
    loadLogins: refresh("logins"), apiAuthPanel: {refresh: refresh("apiAuth")}};
  new Script(nav[0] + "\n" + entry + "\n" + boot).runInNewContext(context);
  return {calls, document, click(view) {
    const target = {closest(selector) {
      return selector === "[data-go]" || (selector === '[data-go="settings"]' && view === "settings")
        ? {dataset: {go: view}} : null;
    }};
    clicks.forEach((fn) => fn({target}));
  }};
}

const expected = () => sources.map((source) => ({source, view: "settings"}));

test("restored Settings loads all five sources once after view activation, without a nav click", () => {
  const page = start("settings");
  assert.equal(page.document.body.dataset.view, "settings");
  assert.deepEqual(page.calls, expected());
});

test("Dashboard boot loads no Settings sources; Settings nav entry loads all five once", () => {
  const page = start("dashboard");
  assert.deepEqual(page.calls, []);
  page.click("settings");
  assert.deepEqual(page.calls, expected());
});

test("other navigation does not refresh Settings sources", () => {
  const page = start("dashboard");
  page.click("workroom");
  assert.deepEqual(page.calls, []);
});
