// The TypeScript reader against the fixtures room/tests/test_codeboard_model.py holds the Python one to.
//   node codeboard/tests/contracts/contracts.test.ts
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { apply, BLOCK_KINDS, CALLS, check, CodeboardError, copyBlock, readBoard, sourceRefs } from "../../src/contracts/model.ts";

const load = (name: string): any => JSON.parse(readFileSync(new URL(`../fixtures/${name}`, import.meta.url), "utf-8"));
const at = (value: any, path: Array<string | number>): any => path.reduce((node, step) => node[step], value);
const board = load("board_v1.json");
const ops = load("ops_v1.json");
const calls = load("calls_v1.json");
const outline = (blocks: any[]): any[] => blocks.map((b) => (b.kind === "section" ? [b.id, ...outline(b.children)] : b.id));
const find = (blocks: any[], id: string): any =>
  blocks.reduce((hit, b) => hit ?? (b.id === id ? b : b.kind === "section" ? find(b.children, id) : undefined), undefined);

test("the fixture covers every family and round-trips", () => {
  const kinds = new Set<string>();
  const walk = (blocks: any[]): void => blocks.forEach((b) => { kinds.add(b.kind); walk(b.children ?? []); });
  walk(board.blocks);
  assert.deepEqual([...kinds].sort(), [...BLOCK_KINDS].sort());
  assert.equal(BLOCK_KINDS.length, 16);
  assert.deepEqual(check("BoardDocument", board, "board"), []);
  assert.deepEqual(readBoard(JSON.parse(JSON.stringify(readBoard(board)))), load("board_v1.json"));
});

test("invalid boards fail by name", () => {
  for (const row of load("invalid_v1.json")) {
    const bad = structuredClone(board);
    for (const [path, value] of row.set ?? []) at(bad, path.slice(0, -1))[path.at(-1)] = value;
    for (const path of row.delete ?? []) delete at(bad, path.slice(0, -1))[path.at(-1)];
    assert.deepEqual(check("BoardDocument", bad, "board"), row.problems, row.name);
  }
});

test("source refs inherit their pins", () => {
  const got = sourceRefs(board).map((s) => [s.owner, s.path, s.pin!.commit ?? s.pin!.snapshot]);
  assert.deepEqual(got, ops.sources);
  assert.equal(sourceRefs(board)[1].ref, board.blocks[3].ref);              // the document's own object
});

test("ops", () => {
  for (const row of ops.applied) {
    const input = structuredClone(row.ops);
    const { document, changed } = apply(board, input);
    assert.deepEqual(changed, row.changed, row.name);
    if (row.outline) assert.deepEqual(outline(document.blocks), row.outline, row.name);
    for (const [path, value] of row.probes) assert.deepEqual(at(document, path), value, row.name);
    assert.deepEqual([board, input], [load("board_v1.json"), row.ops], `${row.name}: apply changed its input`);
  }
});

test("refused ops name the problem and change nothing", () => {
  for (const row of ops.refused) {
    assert.throws(() => apply(board, row.ops), (error: unknown) => {
      assert.ok(error instanceof CodeboardError, row.name);
      assert.deepEqual(error.body.problems, row.problems, row.name);
      return true;
    });
    assert.deepEqual(board, load("board_v1.json"), row.name);
  }
});

test("a copy takes fresh ids and its refs follow", () => {
  for (const row of ops.copies) {
    let count = 0;
    const copied = copyBlock(find(board.blocks, row.id), () => `k${++count}`);
    assert.deepEqual(copied, row.expect, row.id);
    assert.deepEqual(apply(board, [{ op: "insert", block: copied }]).document.blocks.at(-1), row.expect, row.id);
    assert.deepEqual(board, load("board_v1.json"), row.id);
  }
});

test("every call has a well-formed example", () => {
  assert.deepEqual(calls.calls.map((row: any) => row.call), Object.keys(CALLS));
  for (const row of calls.calls) {
    assert.deepEqual(check(CALLS[row.call].args, row.args, "args"), [], row.call);
    assert.deepEqual(check(CALLS[row.call].result, row.result, "result"), [], row.call);
  }
  for (const body of calls.errors) assert.deepEqual(check("ErrorBody", body), []);
});

test("a relations write carries the version it read", () => {
  const row = calls.twoWriters;
  for (const args of [row.first, row.second]) assert.deepEqual(check("BoardRelateArgs", args), []);
  const { expectedRelationsVersion, ...blind } = row.second;
  assert.deepEqual(check("BoardRelateArgs", blind, "args"), ["args: missing field 'expectedRelationsVersion'"]);
  assert.deepEqual(check("Relations", row.firstRelations), []);
  assert.deepEqual(check("ErrorBody", row.secondError), []);
  assert.equal(expectedRelationsVersion, row.first.expectedRelationsVersion);
  assert.equal(row.secondError.currentVersion, row.firstRelations.version);
});

test("a commits target may pin only its head", () => {
  const row = calls.headOnly;
  assert.deepEqual(check("TargetRequest", row.request), []);
  assert.deepEqual(check("TargetResolveResult", row.result), []);
  assert.deepEqual(check("BoardDocument", row.document, "board"), []);
  for (const call of ["compare.raw", "compare.structural"]) {
    assert.deepEqual(check(CALLS[call].args, { head: row.result.pins.head }, "args"), ["args: missing field 'base'"]);
  }
});

test("refused args fail with the same words", () => {
  for (const row of calls.refused.filter((r: any) => r.problems)) {
    assert.deepEqual(check(CALLS[row.call].args, row.args, "args"), row.problems, row.call);
  }
});
