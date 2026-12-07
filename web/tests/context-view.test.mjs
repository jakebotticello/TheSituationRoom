import assert from "node:assert/strict";
import test from "node:test";
import {contextView, meterHtml} from "../panels/context-view.mjs";

const at = (used, seam, limit) => contextView({context: {used, seam, limit, window: 1_000_000, source: "fixture"}});

test("450k handoff limit turns negative and red only past the limit", () => {
  const over = at(460_000, 350_000, 450_000);
  assert.equal(over.tone, "critical");
  assert.ok(over.headroom < 0);
  assert.equal(over.headroom.toFixed(0), "-2");
  assert.equal(over.bar, 0);
  assert.match(over.title, /full context window 1,000,000/);
  assert.equal(at(450_000, 350_000, 450_000).tone, "warn");
});

test("350k seam turns a 450k seat yellow", () => {
  const view = at(360_000, 350_000, 450_000);
  assert.equal(view.tone, "warn");
  assert.equal(view.headroom, 20);
});

test("OC uses its 500k limit and an unknown role keeps the full-window meter", () => {
  const oc = at(360_000, 400_000, 500_000);
  assert.equal(oc.tone, "ok");
  assert.equal(oc.headroom, 28);
  const fallback = contextView({context: {used: 360_000, pct: 36, window: 1_000_000}});
  assert.equal(fallback.headroom, 64);
  assert.match(fallback.title, /Full context window/);
});

test("one meter renderer serves all three views and escapes the tooltip", () => {
  const over = meterHtml(at(460_000, 350_000, 450_000));
  assert.match(over, /class="headroom critical"/);
  assert.match(over, />-2% free</);
  assert.match(over, /width:0%/);
  assert.match(meterHtml(at(360_000, 350_000, 450_000), {unit: "headroom"}), /20% headroom/);
  const unknown = contextView({context: {error: '<missing "usage">'}});
  const dashboard = meterHtml(unknown, {cls: "mini-headroom", unknown: "context ?"});
  assert.match(dashboard, /class="mini-headroom ok"/);
  assert.match(dashboard, /title="&lt;missing &quot;usage&quot;&gt;"/);
  assert.match(dashboard, /context \?/);
});
