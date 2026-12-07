import assert from "node:assert/strict";
import test from "node:test";
import {teamChip, teamChipText, TEAM_TIP} from "../panels/team-chip.mjs";

test("a member shows its label and its LEAD", () => {
  assert.equal(teamChipText({team: "alpha", team_label: "Routing", lead: "lead1"}), "Routing · LEAD lead1");
});

test("a team with no LEAD says no lead, and a record that would not read falls back to the id", () => {
  assert.equal(teamChipText({team: "beta", team_label: "Roster", lead: null}), "Roster · no lead");
  assert.equal(teamChipText({team: "beta", team_label: null, lead: null}), "beta · no lead");
});

test("a seat on no team, or an old row with no team keys, gets no chip", () => {
  assert.equal(teamChip({team: null, team_label: null, lead: null}), "");
  assert.equal(teamChip({}), "");
  assert.equal(teamChip(undefined), "");
});

test("the chip escapes its text and says the gates are shared", () => {
  const out = teamChip({team: "a", team_label: '<b>"x"</b>', lead: "l&1"});
  assert.match(out, /class="chip team-chip"/);
  assert.match(out, /&lt;b&gt;&quot;x&quot;&lt;\/b&gt; · LEAD l&amp;1/);
  assert.doesNotMatch(out, /<b>/);
  assert.match(out, /gates \(REVW, QC_A, VALI, Desk\) are shared/);
  assert.ok(TEAM_TIP.includes("shared"));
});
