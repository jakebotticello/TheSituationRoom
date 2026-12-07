// Settings renders role identity and authority read-only; lifecycle limits retain their live save path.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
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
assert.match(card, /2 chairs hold ENG: cc1, cc6/);
assert.match(R.card("QCA", cfg, esc), /No chair holds QCA/);
// orch#89: a role's new_seat default shows as one row; a role with none shows no row.
const seats = {...cfg, role_seats: {QCA: {vendor: "claude", model: "claude-sonnet-5-5"}, REV: {vendor: "codex"}}};
assert.match(R.card("QCA", seats, esc), /New seat<span>claude claude-sonnet-5-5</);
assert.match(R.card("REV", seats, esc), /New seat<span>codex</);
assert.doesNotMatch(card, /New seat/);
assert.match(R.card("ENG", cfg, esc, "#ffffff"), /data-clear-override/);
assert.doesNotMatch(card, /data-field|data-model|data-propose|data-send|<select|<textarea/);
assert.equal([...card.matchAll(/<input\b/g)].length, 3, "only the three limits are inputs");
assert.deepEqual([...card.matchAll(/data-limit="(\w+)"/g)].map(m => m[1]), ["seam", "handoff", "hard"]);
assert.equal(R.toml, undefined);
assert.equal(R.order, undefined);

const html = readFileSync(new URL("../index.html", import.meta.url), "utf8");
const wiring = html.slice(html.indexOf('const roleCards ='), html.indexOf('// ---- Settings > Silence wake'));
assert.match(wiring, /cfg.role_keys/);
assert.match(wiring, /roles.card\(role, cfg, esc/);
assert.match(wiring, /api.post\("\/api\/roles\/limits"/);
assert.doesNotMatch(wiring, /roleDrafts|data-propose|roles.sent|roles.order|\/api\/say/);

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
console.log("PASS roles settings: frozen fields, read-only wiring, limits, save result");
