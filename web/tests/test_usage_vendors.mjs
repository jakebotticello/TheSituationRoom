import assert from "node:assert/strict";
import {render, pace, tone, freshness} from "../panels/usage.js";

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const now = Date.parse("2026-09-25T12:00:00Z");
const at = "2026-09-25T14:30:00Z";
const window = (id, label, used_pct) => ({id, label, minutes: 300, used_pct, resets_at: at});
const reporter = (id, label, windows) => ({id, label, windows, source: "fixture", read_at: at});
const claude = reporter("claude", "Claude", [window("five_hour", "Session", 49)]);
const codex = reporter("codex", "Codex", [window("w300", "Session", 42)]);
const jev = reporter("jev", "JEV", [window("w60", "1h", 13)]);
const html = (reporters, absent = {}) => render({reporters, absent}, esc, now, new Map());     // a fresh page every call
const ids = (markup) => [...markup.matchAll(/data-reporter-id="([^"]+)"/g)].map((hit) => hit[1]);
const visible = (markup) => markup.replace(/ title="[^"]*"/g, "");
const onlyDialsAndLabels = (markup) => {
  assert.doesNotMatch(markup, /usage-age|usage-meta|usage-late|usage-stale/, "no text containers beside the gauges");
  assert.doesNotMatch(visible(markup), /\b(?:ago|STALE|Last Updated|Readings are Current|last reported time unknown)\b/, "no freshness text outside tooltips");
  assert.match(markup, /class="usage-label"/, "reporter and window labels stay");
  assert.match(markup, /class="usage-gauge /, "gauges stay");
};

assert.deepEqual(ids(html([claude])), ["claude"], "Claude-only has no invented Codex row");
assert.deepEqual(ids(html([codex])), ["codex"], "Codex-only has no invented Claude row");
assert.deepEqual(ids(html([claude, codex])), ["claude", "codex"], "room order survives");
assert.deepEqual(ids(html([claude, codex, jev])), ["claude", "codex", "jev"], "a third registered vendor renders without special code");
assert.match(html([reporter("jev", "JEV", [window("w60", "1h", 0)])]), />0%<\/strong>/, "zero used is present");
assert.match(html([reporter("jev", "JEV", [window("w60", "1h", 100)])]), />100%<\/strong>/, "exhausted usage is present");
assert.equal(html([], {claude: "no reading", codex: "no reading"}), "", "no reporters hides the whole card");
assert.ok(!html([claude], {codex: "secret diagnostics"}).includes("secret diagnostics"), "absent reasons stay off the page");
assert.match(html([reporter("third", "<Third>", [window("w60", "1h", 5)])]), /&lt;Third&gt;/, "room-provided labels are escaped");
assert.equal(pace(at, 300, now), 50, "allowance pace is derived from the reported window");
assert.equal(tone(49, 50), "warn");
assert.equal(tone(70, 50), "danger");
// Pace only, no absolute floor: over pace is red, on pace or within 5 points under is yellow, 5 or more under is good (owner
// room:607630); unknown used or unknown pace is neutral.
for (const [used, paced, want] of [[74, 74, "warn"], [75, 75, "warn"], [89, 89, "warn"], [90, 90, "warn"], [100, 100, "warn"],
    [74, null, "neutral"], [75, null, "neutral"], [89, null, "neutral"], [90, null, "neutral"], [null, 95, "neutral"], [null, null, "neutral"],
    [50.1, 50, "danger"], [50, 50, "warn"], [45.1, 50, "warn"], [45, 50, "good"], [44.9, 50, "good"],
    [55, 50, "danger"], [56, 50, "danger"], [66, 50, "danger"], [70, 50, "danger"], [80, 20, "danger"], [20, 80, "good"]]) assert.equal(tone(used, paced), want, `tone(${used}, ${paced})`);
assert.match(html([reporter("jev", "JEV", [{id: "w60", label: "1h", minutes: 60, used_pct: 95, resets_at: null}])]), /usage-gauge neutral/, "high usage with no reset renders neutral");
// Owner room:687772: the strip never shows text in place of a dial. room_tokens (P23-2 N4), a reporter with no windows and a vendor that
// is absent draw nothing; the backend fields stay.
{ const vendor = (id, label, tokens, steps, incomplete) => ({id, label, tokens, steps, incomplete});
  const rt = {since: "2026-10-20T18:05:00+00:00", vendors: [vendor("codex", "Codex", 21224, 2, 0), vendor("claude", "Claude", null, 0, 0)], gaps: {dropped: 2, failed: 0, silent: 1, unattributed: 0}};
  const card = render({reporters: [codex], absent: {}, room_tokens: rt}, esc, now);
  assert.deepEqual(ids(card), ["codex"], "room_tokens renders no card beside the dials");
  assert.doesNotMatch(card, /room-tokens|This room|21,224|no receipts|gaps:|since /, "no room-token text");
  assert.equal(render({reporters: [], absent: {codex: "no reading"}, room_tokens: rt}, esc, now), "", "room_tokens alone shows nothing");
  const empty = reporter("jev", "JEV", []);
  assert.equal(html([empty]), "", "a reporter with no windows alone shows nothing");
  const mixed = html([claude, empty]);
  assert.deepEqual(ids(mixed), ["claude"], "a windowless reporter beside a dial draws no card");
  assert.doesNotMatch(mixed, /no windows reported|usage-no-windows|JEV/);
  assert.equal(render({error: "not read yet"}, esc, now), "", "the store's first value renders nothing"); }
// P19-76: the reading's age stays in the gauge title, never beside the dial.
{ const ago = (min) => new Date(now - min * 60000).toISOString();
  const withRead = (read_at, windows = [window("w10080", "Weekly", 75)]) => ({...reporter("codex", "Codex", windows), read_at});
  assert.deepEqual(freshness(ago(0), now), {stale: false, text: ""}, "a live reading shows no age");
  assert.deepEqual(freshness(ago(1), now), {stale: false, text: ""}, "under 2 min stays quiet");
  assert.deepEqual(freshness(ago(5), now), {stale: false, text: "reported 5m ago"});
  assert.deepEqual(freshness(ago(30), now), {stale: false, text: "reported 30m ago"}, "30 min is not yet stale");
  assert.deepEqual(freshness(ago(31), now), {stale: true, text: "STALE · reported 31m ago"});
  assert.equal(freshness(ago(180), now).text, "STALE · reported 3h ago");
  assert.equal(freshness(ago(3 * 1440), now).text, "STALE · reported 3d ago");
  for (const bad of [undefined, null, "", "garbage", ago(-30)]) assert.deepEqual(freshness(bad, now), {stale: false, text: "last reported time unknown"}, `unknown for ${bad}`);
  const stale = html([withRead(ago(120))]);
  onlyDialsAndLabels(stale);
  assert.match(stale, /title="Codex Weekly: 75% used[^"]*STALE · reported 2h ago"/, "the title repeats it");
  assert.match(stale, />75%<\/strong>/, "the last reported percent is kept");
  onlyDialsAndLabels(html([withRead(ago(0))]));
  const unknown = html([withRead("garbage", [window("w10080", "Weekly", 100)])]);
  onlyDialsAndLabels(unknown);
  assert.match(unknown, /title="[^"]*last reported time unknown"/);
  assert.match(unknown, />100%<\/strong>/, "unknown age never changes the percent");
  // A vendor absent now, seen or not, draws nothing: no "unavailable" card, no reason text.
  const gone = html([{...claude, read_at: ago(0)}], {codex: "no rollout carries rate_limits (checked /secret/path)"});
  assert.deepEqual(ids(gone), ["claude"]);
  assert.doesNotMatch(gone, /unavailable|Codex|secret|rate_limits/);
  assert.equal(html([], {claude: "x", codex: "y"}), "", "only absent vendors: nothing at all"); }
// P23-82: an on_turn reporter (Codex) is quiet, not STALE, until a window's reset has passed; everyone else keeps the age rule.
{ const ago = (min) => new Date(now - min * 60000).toISOString();
  const open = [window("w300", "Session", 42)], lapsed = [{...window("w300", "Session", 42), resets_at: ago(5)}];
  assert.deepEqual(freshness(ago(37), now, true, open), {stale: false, text: "last turn 37m ago"}, "quiet fleet: no STALE");
  assert.deepEqual(freshness(ago(180), now, true, open), {stale: false, text: "last turn 3h ago"});
  assert.deepEqual(freshness(ago(37), now, true, lapsed), {stale: true, text: "STALE · reported 37m ago"}, "a passed reset is stale");
  assert.deepEqual(freshness(ago(37), now, true, [{...open[0], resets_at: null}]), {stale: false, text: "last turn 37m ago"}, "no reset time: not stale");
  assert.deepEqual(freshness(ago(1), now, true, lapsed), {stale: false, text: ""}, "under 2 min stays quiet");
  assert.deepEqual(freshness("garbage", now, true, open), {stale: false, text: "last reported time unknown"});
  assert.deepEqual(freshness(ago(37), now), {stale: true, text: "STALE · reported 37m ago"}, "default reporters unchanged");
  const quiet = html([{...reporter("codex", "Codex", open), read_at: ago(37), refresh: "on_turn"}]);
  onlyDialsAndLabels(quiet);
  assert.match(quiet, /title="[^"]*last turn 37m ago"/);
  onlyDialsAndLabels(html([{...reporter("codex", "Codex", lapsed), read_at: ago(37), refresh: "on_turn"}]));
  const third = html([{...reporter("third", "<Third>", [window("w60", "1h", 5)]), read_at: ago(6)}]);
  onlyDialsAndLabels(third);
  assert.match(third, /&lt;Third&gt;/);
}
console.log("PASS vendor-neutral usage: Claude-only, Codex-only, both, third vendor, zero, exhausted, none, ordering, escaping, pace");
