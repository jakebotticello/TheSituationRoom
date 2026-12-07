import assert from "node:assert/strict";
import test from "node:test";
import {arrange, dropOn, rank, rowKey, step, togglePin} from "../panels/team-order.mjs";

const seat = (chair, ...roles) => ({arc: "A", chair, instance: chair, role: roles[0], seat_roles: roles});
const ROWS = [seat("eng-b", "ENG"), seat("qc", "QCA"), seat("oc", "OC"), seat("val", "VAL"), seat("dsk", "ENG", "DESK"),
  seat("eng-a", "ENG"), seat("cxs2", "REV")];
const EMPTY = {order: [], pins: []};
const names = (saved) => arrange(ROWS, saved).map((r) => r.chair).join(",");
const key = (chair) => rowKey(seat(chair));

test("default order ranks each seat by its best role, ties on chair id", () => {
  assert.equal(names(EMPTY), "oc,cxs2,dsk,qc,val,eng-a,eng-b");
  assert.equal(rank(seat("dsk", "ENG", "DESK")), 2);
});

test("an arrow swaps a seat with its neighbour and saves the whole displayed order", () => {
  const saved = step(ROWS, EMPTY, key("val"), -1);
  assert.equal(names(saved), "oc,cxs2,dsk,val,qc,eng-a,eng-b");
  assert.equal(saved.order.length, ROWS.length);
});

test("arrows stop at a group edge", () => {
  assert.equal(step(ROWS, EMPTY, key("oc"), -1), null);
  assert.equal(step(ROWS, EMPTY, key("eng-b"), 1), null);
});

test("a pin floats the seat to the end of the pinned group, and arrows stay inside each group", () => {
  let saved = togglePin(ROWS, EMPTY, key("val"));
  assert.equal(names(saved), "val,oc,cxs2,dsk,qc,eng-a,eng-b");
  saved = togglePin(ROWS, saved, key("eng-a"));
  assert.equal(names(saved), "val,eng-a,oc,cxs2,dsk,qc,eng-b");
  assert.equal(step(ROWS, saved, key("oc"), -1), null);      // top of the unpinned group
  assert.equal(step(ROWS, saved, key("eng-a"), 1), null);    // bottom of the pinned group
  assert.equal(names(step(ROWS, saved, key("eng-a"), -1)), "eng-a,val,oc,cxs2,dsk,qc,eng-b");
});

test("unpin returns the seat to the top of the rest", () => {
  const saved = togglePin(ROWS, togglePin(ROWS, EMPTY, key("val")), key("val"));
  assert.equal(names(saved), "val,oc,cxs2,dsk,qc,eng-a,eng-b");
  assert.deepEqual(saved.pins, []);
});

test("a drop is the same move as the arrows, and is refused across groups", () => {
  assert.equal(names(dropOn(ROWS, EMPTY, key("eng-b"), key("oc"))), "eng-b,oc,cxs2,dsk,qc,val,eng-a");
  const pinned = togglePin(ROWS, EMPTY, key("val"));
  assert.equal(dropOn(ROWS, pinned, key("eng-b"), key("val")), null);
  assert.equal(dropOn(ROWS, EMPTY, key("oc"), key("oc")), null);
});

test("a seat the saved order doesn't know goes after the saved ones", () => {
  const saved = step(ROWS, EMPTY, key("val"), -1);
  assert.equal(arrange([...ROWS, seat("aaa", "OC")], saved).at(-1).chair, "aaa");
});
