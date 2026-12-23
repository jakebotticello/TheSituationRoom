// Settings renders role identity and authority read-only; lifecycle limits retain their live save path.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {Script} from "node:vm";
import * as R from "../panels/roles.js";

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const row = {role: "Engineer", name: "ENGI", purpose: "Build <quality>", skill: "engineer",
  aliases: ["ENG", "Engineer"], permissions: ["use_disk"], behaviors: ["builds", "routine_writes"], color: "#5b9cff"};
const cfg = {role_keys: ["ENG"], role_table: {ENG: row}, role_models: {ENG: {codex: "gpt-5.6-sol"}},
  role_limits: {ENG: {seam: 350000, handoff: 450000, hard: 550000}},
  chairs: {cc1: {roles: ["ENG", "DESK"]}, cc6: {roles: ["ENG"]}, oc: {roles: ["OC"]}}};
assert.deepEqual(R.live(cfg, "ENG"), row);
assert.deepEqual(R.live(cfg, "QCA"), {});
const card = R.card("ENG", cfg, esc);
for (const text of ["Engineer", "ENGI", "Build &lt;quality&gt;", "engineer", "ENG, Engineer",
                    "use_disk", "builds, routine_writes", "gpt-5.6-sol"])
  assert.ok(card.includes(text), text);
assert.match(card, /<dt>Codex Model<\/dt>/, "the vendor key is capitalized in its label");
assert.deepEqual(R.holders(cfg, "ENG"), ["cc1", "cc6"]);
assert.match(card, /Chairs With This Role \(2\)/);
assert.match(card, /<li>cc1<\/li><li>cc6<\/li>/);
assert.ok(card.indexOf('class="role-limits"') < card.indexOf('data-role-detail="definition"'), "live limits precede read-only role metadata");
assert.match(card, /data-role-detail="holders"/);
assert.match(R.card("QCA", cfg, esc), /No chair holds QCA/);
// orch#89: a role's new_seat default shows as one row; a role with none shows no row.
const seats = {...cfg, role_seats: {QCA: {vendor: "claude", model: "claude-sonnet-5-5"}, REV: {vendor: "codex"}}};
assert.match(R.card("QCA", seats, esc), /New Seat<\/dt><dd>claude claude-sonnet-5-5</);
assert.match(R.card("REV", seats, esc), /New Seat<\/dt><dd>codex</);
assert.doesNotMatch(card, /New Seat/);
assert.match(R.card("ENG", cfg, esc, "#ffffff"), /data-clear-override/);
assert.doesNotMatch(card, /data-field|data-model|data-propose|data-send|<select|<textarea/);
assert.equal([...card.matchAll(/<input\b/g)].length, 3, "only the three limits are inputs");
assert.deepEqual([...card.matchAll(/data-limit="(\w+)"/g)].map(m => m[1]), ["seam", "handoff", "hard"]);
assert.equal(R.toml, undefined);
assert.equal(R.order, undefined);
assert.deepEqual(R.idleBody("30"), {minutes: 30});
for (const value of ["", "0", "-1", "1.5", "1e2", "abc", "9007199254740992"])
  assert.equal(R.idleBody(value), null, value);
assert.match(R.idleBox({idle_stop_minutes: 30}, undefined, esc), /data-idle-save disabled/);
assert.match(R.idleBox({idle_stop_minutes: 30}, "60", esc), /data-idle-save>/);
assert.match(R.idleBox({idle_stop_minutes: 30}, "0", esc), /data-idle-save disabled/);
assert.equal(R.idleResult({minutes: 30, event: "room:1"}, 30).tone, "ok");
assert.equal(R.idleResult({minutes: 60, event: "room:1"}, 30).tone, "bad");
assert.equal(R.idleResult({minutes: 30}, 30).tone, "bad");
assert.equal(R.idleResult({minutes: 30, audit_error: "audit failed"}, 30).tone, "warn");

const html = readFileSync(new URL("../index.html", import.meta.url), "utf8");
const inline = html.slice(html.indexOf('<script type="module">') + '<script type="module">'.length, html.lastIndexOf("</script>"));
new Script(inline.replace(/^import .+;\r?$/gm, ""), {filename: "index.html inline module (imports omitted)"});
const wiring = html.slice(html.indexOf('const roleCards ='), html.indexOf('// ---- Settings > Silence wake'));
assert.match(wiring, /cfg.role_keys/);
assert.match(wiring, /roles.card\(role, cfg, esc/);
assert.match(wiring, /api.post\("\/api\/roles\/limits"/);
assert.doesNotMatch(wiring, /roleDrafts|data-propose|roles.sent|roles.order|\/api\/say/);

// Run the real save and paint handlers: role selection and state updates must retain the idle-save echo.
{
  const cards = [], handlers = {}, posts = [], doc = {activeElement: null};
  function idleNode(host, markup) {
    const input = {value: /data-idle-minutes[^>]*value="([^"]*)"/.exec(markup)[1], matches: (s) => s === "[data-idle-minutes]"};
    const result = {textContent: "", className: "note"};
    const button = {disabled: markup.includes("data-idle-save disabled"),
      closest: (s) => s === "[data-idle-save]" ? button : s === "[data-idle-policy]" ? idle : null};
    const idle = {parentElement: host, contains: (node) => [input, button, result].includes(node),
      querySelector: (s) => ({"[data-idle-minutes]": input, "[data-idle-save]": button, "[data-idle-result]": result})[s],
      set outerHTML(value) { this.parentElement.idle = value ? idleNode(this.parentElement, value) : null; }};
    return idle;
  }
  function roleNode(role) {
    return {dataset: {role}, hidden: false, idle: null,
      contains(node) { return !!this.idle?.contains(node); },
      querySelectorAll: () => [], querySelector: () => ({textContent: "", className: "note"}),
      insertAdjacentHTML(_where, markup) { this.idle = markup ? idleNode(this, markup) : null; },
      append(node) { if (node.parentElement) node.parentElement.idle = null; this.idle = node; node.parentElement = this; },
      set outerHTML(_value) { cards[cards.indexOf(this)] = roleNode(role); }};
  }
  cards.push(roleNode("ENG"), roleNode("QCA"));
  const buttons = cards.map((card) => ({dataset: {pickRole: card.dataset.role}, pressed: "false",
    setAttribute(name, value) { if (name === "aria-pressed") this.pressed = value; }}));
  const roleCards = {children: cards, addEventListener: (name, fn) => { handlers[name] = fn; },
    querySelectorAll: () => cards,
    querySelector: (s) => s === "[data-idle-policy]" ? cards.find((card) => card.idle)?.idle :
      s === "[data-idle-save]" ? cards.find((card) => card.idle)?.idle.querySelector(s) : cards.find((card) => s === `[data-role="${card.dataset.role}"]`)};
  const rolePicker = {querySelectorAll: () => buttons, contains: () => false, addEventListener() {}};
  doc.getElementById = (id) => id === "roleCards" ? roleCards : rolePicker;
  const room = {state: {config: {...cfg, role_keys: ["ENG", "QCA"], idle_stop_minutes: 30}}};
  const context = {document: doc, room, roles: R, esc, ws: {colors: {}}, api: {
    post: async (path, body) => { posts.push([path, body.minutes]); return {minutes: body.minutes, event: "room:12"}; }}};
  new Script(wiring).runInNewContext(context);
  context.paintRoles();
  let idle = roleCards.querySelector("[data-idle-policy]");
  const field = idle.querySelector("[data-idle-minutes]");
  field.value = "60"; handlers.input({target: field});
  await handlers.click({target: idle.querySelector("[data-idle-save]")});
  assert.deepEqual(posts, [["/api/roles/idle", 60]]);
  const saved = idle.querySelector("[data-idle-result]").textContent;
  assert.match(saved, /Saved 60 minutes as room:12/);
  context.selectRole("QCA");
  assert.equal(idle.parentElement, cards[1]);
  assert.deepEqual(cards.map((card) => card.hidden), [true, false]);
  assert.deepEqual(buttons.map((button) => button.pressed), ["false", "true"]);
  context.selectRole("ENG");
  assert.equal(idle.parentElement, cards[0]);
  assert.deepEqual(cards.map((card) => card.hidden), [false, true]);
  assert.deepEqual(buttons.map((button) => button.pressed), ["true", "false"]);
  assert.equal(idle.querySelector("[data-idle-minutes]").value, "60");
  assert.equal(idle.querySelector("[data-idle-result]").textContent, saved);
  room.state.config.idle_stop_minutes = 60;
  context.paintRoles();
  idle = roleCards.querySelector("[data-idle-policy]");
  assert.equal(idle.querySelector("[data-idle-result]").textContent, saved, "idle save echo survives ordinary state paint");
  room.state.config.role_table = {ENG: {...row, purpose: "Updated purpose"}};
  context.paintRoles();
  idle = roleCards.querySelector("[data-idle-policy]");
  assert.equal(idle.querySelector("[data-idle-result]").textContent, saved, "idle save echo survives role-card repaint");
}

assert.deepEqual(R.liveLimits(cfg, "ENG"), {seam: "350", handoff: "450", hard: "550"});
assert.equal(R.liveLimits({}, "ENG"), null);
assert.equal(R.checkLimits({seam: "300", handoff: "400", hard: "500"}), "");
for (const bad of [{seam: "400", handoff: "400", hard: "500"}, {seam: "0", handoff: "1", hard: "2"},
                  {seam: "1.5", handoff: "2", hard: "3"}, {seam: "", handoff: "2", hard: "3"}])
  assert.notEqual(R.checkLimits(bad), "", JSON.stringify(bad));
assert.deepEqual(R.limitsBody("OC", {seam: "300", handoff: "400", hard: "500"}),
  {role: "OC", seam: 300000, handoff: 400000, hard: 500000});
assert.match(card, /data-limits-save disabled/, "unchanged: Save is off");
assert.match(R.card("ENG", cfg, esc, undefined, {seam: "300", handoff: "450", hard: "550"}), /data-limits-save>/);
assert.match(R.card("ENG", cfg, esc, undefined, {seam: "500", handoff: "450", hard: "550"}), /data-limits-save disabled/);
assert.doesNotMatch(R.card("ENG", {}, esc), /role-limits/, "no published limits: no box");
assert.deepEqual(R.limitsResult({role: "ENG", event: "room:12"}), {tone: "ok", text: "Saved as room:12; live now."});
const unrecorded = R.limitsResult({role: "ENG", audit_error: "disk full"});
assert.equal(unrecorded.tone, "warn");
assert.match(unrecorded.text, /not recorded: disk full/);
for (const r of [{role: "ENG"}, {role: "ENG", event: "a room event"}, undefined]) {
  assert.equal(R.limitsResult(r).tone, "bad", JSON.stringify(r));
  assert.doesNotMatch(R.limitsResult(r).text, /Saved as/);
}
// Run the actual section controller against mounted controls, keeping draft values in the hidden panels.
{
  let horizontal = false;
  const handlers = {}, attrs = {}, panels = new Map(), keys = ["display", "behavior", "accounts", "access", "roles"];
  const doc = {activeElement: null};
  const tabs = keys.map((key, index) => {
    panels.set("settings-" + key, {hidden: index !== 0, draft: "unsaved " + key});
    const attributes = {"aria-controls": "settings-" + key, "aria-selected": String(index === 0)};
    return {tabIndex: index ? -1 : 0, getAttribute: (name) => attributes[name], setAttribute: (name, value) => { attributes[name] = value; },
      closest() { return this; }, focus() { doc.activeElement = this; }};
  });
  const nav = {querySelectorAll: () => tabs, setAttribute: (name, value) => { attrs[name] = value; }, addEventListener: (name, fn) => { handlers[name] = fn; }};
  doc.getElementById = (id) => id === "settingsSections" ? nav : panels.get(id);
  doc.querySelector = () => ({});
  const controller = html.slice(html.indexOf("// Settings sections stay mounted"), html.indexOf("// ---- Settings > Roles"));
  new Script(controller).runInNewContext({document: doc,
    getComputedStyle: () => ({getPropertyValue: () => horizontal ? "1" : "0"}),
    ResizeObserver: class { constructor(callback) { this.callback = callback; } observe() { this.callback(); } }});
  const keydown = (index, key) => { let prevented = false; handlers.keydown({target: tabs[index], key, preventDefault() { prevented = true; }}); return prevented; };
  const selected = (index) => {
    assert.deepEqual(tabs.map((t) => t.getAttribute("aria-selected")), keys.map((_, i) => String(i === index)));
    assert.deepEqual(tabs.map((t) => t.tabIndex), keys.map((_, i) => i === index ? 0 : -1));
    assert.deepEqual([...panels.values()].map((p) => p.hidden), keys.map((_, i) => i !== index));
  };
  handlers.click({target: tabs[1]}); selected(1);
  assert.ok(keydown(1, "ArrowDown")); selected(2); assert.equal(doc.activeElement, tabs[2]);
  assert.ok(keydown(2, "Home")); selected(0);
  assert.ok(keydown(0, "End")); selected(4);
  horizontal = true;
  assert.ok(keydown(4, "ArrowRight")); selected(0); assert.equal(attrs["aria-orientation"], "horizontal");
  assert.ok(keydown(0, "ArrowLeft")); selected(4);
  assert.equal(keydown(4, "ArrowDown"), false); selected(4);
  assert.deepEqual([...panels.values()].map((p) => p.draft), keys.map((key) => "unsaved " + key));
}
console.log("PASS roles settings: read-only fields, limits/results, inline syntax and mounted section keyboard navigation");
