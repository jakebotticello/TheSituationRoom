import assert from "node:assert/strict";
import test from "node:test";
import {attrs, dragged, load, save, LIMITS} from "../panels/card-size.mjs";

const fake = (initial) => { const kept = new Map(initial ? [["control.sizes.A", initial]] : []);
  return {get: (k, d) => kept.has(k) ? kept.get(k) : d, set: (k, v) => kept.set(k, v), kept}; };

test("no stored size is no style: the CSS default stands", () => {
  assert.deepEqual(load(fake(), "A"), {});
  assert.equal(attrs({}, "tests"), ' data-card="tests"');
});

test("a stored size is clamped on read and bad entries are dropped, so a card cannot be hidden", () => {
  const got = load(fake({tests: {c: 99, r: 0}, goals: {c: "x", r: 5}, signal: null, orders: {c: 6.4, r: 20}}), "A");
  assert.deepEqual(got, {tests: {c: LIMITS.c[1], r: LIMITS.r[0]}, orders: {c: 6, r: 20}});
  assert.equal(attrs(got, "orders"), ' data-card="orders" style="--cs:6;--rs:20"');
  assert.deepEqual(load(fake("junk"), "A"), {});
});

test("sizes are per arc and round-trip through the store", () => {
  const store = fake();
  save(store, "A", {tests: {c: 5, r: 12}});
  assert.deepEqual(load(store, "A"), {tests: {c: 5, r: 12}});
  assert.deepEqual(load(store, "B"), {});
});

test("a drag snaps to whole spans and stays inside the limits", () => {
  const width = 1200, colPitch = (width - 88) / 12 + 8;
  assert.deepEqual(dragged({c: 4, r: 10}, colPitch * 2, 32, width), {c: 6, r: 12});
  assert.deepEqual(dragged({c: 4, r: 10}, -5000, -5000, width), {c: LIMITS.c[0], r: LIMITS.r[0]});
  assert.deepEqual(dragged({c: 4, r: 10}, 5000, 5000, width), {c: LIMITS.c[1], r: LIMITS.r[1]});
});
