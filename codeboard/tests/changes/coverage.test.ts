import {describe, expect, it} from "vitest";
import {fileMarks, fileViewed, hunkKey, inFilter, markKeys, reach, reconcile, REMAINDER, viewedLines} from "../../src/changes/coverage.ts";
import {check} from "../../src/contracts/model.ts";
import {base, head, raw, record, structure} from "./fixture.ts";

const comparison = {base, head};

describe("change accounting", () => {
  it("is built on a well-formed review", () => {
    expect(check("VersionRecord", record)).toEqual([]);
    expect(check("RawComparison", raw)).toEqual([]);
    expect(check("StructuralComparison", structure)).toEqual([]);
  });

  it("splits every changed line between the lenses and the remainder", () => {
    const lenses = reach(record.document, comparison);
    const account = reconcile(raw, lenses);
    expect([account.total, account.remainder]).toEqual([5, 3]);
    expect(Object.fromEntries(account.byLens)).toEqual({values: 2, art: 0, old: 0});
    expect(lenses.map((lens) => lens.elsewhere)).toEqual([0, 0, 1]);     // a range pinned to another revision covers nothing here
    expect(account.unlined.map((file) => file.path)).toEqual(["assets/logo.png"]);
    const code = account.shares.get(hunkKey("app/main.py", "h1"));
    const art = account.shares.get(hunkKey("assets/logo.png"));
    expect([inFilter(code, REMAINDER), inFilter(code, "values"), inFilter(code, "art")]).toEqual([true, true, false]);
    expect([inFilter(art, REMAINDER), inFilter(art, "art")]).toEqual([false, true]);
  });

  it("counts a file as viewed by its hunks, or by itself when it has no lines", () => {
    const account = reconcile(raw, []);
    const [code, art] = raw.files;
    expect(fileMarks(code, true)).toEqual([{path: "app/main.py", hunk: "h1"}]);
    expect(fileMarks(art, true)).toEqual([{path: "assets/logo.png"}]);
    const viewed = markKeys(fileMarks(code, true));
    expect([fileViewed(viewed, code), fileViewed(viewed, art), viewedLines(raw, account, viewed)]).toEqual([true, false, 5]);
  });
});
