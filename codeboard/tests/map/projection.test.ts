import { describe, expect, it } from "vitest";
import type { MapElement, MapRelation, Rev, StructuralComparison } from "../../src/contracts/types.ts";
import { check } from "../../src/contracts/model.ts";
import { createLayout, graph } from "../../src/map/layout.ts";
import { addElement, initiallyOpen, links, model, overlay, removeElement, reveal, search, snapshot, visible } from "../../src/map/projection.ts";

const element = (id: string, level: MapElement["level"], parent?: string, path?: string, line = 1): MapElement => ({
  id, label: id, level, provenance: "discovered", ...(parent ? { parent } : {}),
  ...(path ? { refs: [{ path, side: "head" as const, startLine: line, endLine: line + 1 }] } : {}),
});
const relation = (id: string, from: string, to: string): MapRelation => ({ id, from, to, label: "imports", provenance: "discovered" });

const elements = [element("sys", "system"), element("app", "container", "sys"), element("web", "container", "sys"),
  element("main", "component", "app", "app/main.py"), element("serve", "code", "main", "app/main.py", 7),
  element("page", "component", "web", "web/page.js"), element("db", "store")];
const relations = [relation("r1", "page", "main"), relation("r2", "serve", "db"), relation("r3", "main", "serve")];

describe("map projection", () => {
  const map = model(elements, relations);

  it("shows what is open and rolls relations up to it", () => {
    const closed = initiallyOpen(model(elements.filter((item) => item.id !== "db"), relations));
    expect([...closed]).toEqual(["sys"]);
    const shown = visible(map, closed).map((row) => row.element.id);
    expect(shown).toEqual(["sys", "app", "web", "db"]);
    expect(links(map, closed).map((link) => link.id)).toEqual(["web>app", "app>db"]);
    const deeper = reveal(map, closed, "serve");
    expect(visible(map, deeper).map((row) => row.element.id)).toContain("serve");
    expect(links(map, deeper).map((link) => link.id)).toEqual(["web>main", "serve>db"]);
  });

  it("takes the view on screen as a map of its own, one relation per drawn link", () => {
    const view = snapshot(map, new Set(["sys"]));
    expect(view.elements.map((item) => item.id)).toEqual(["sys", "app", "web", "db"]);
    expect(view.relations.map((item) => [item.id, item.from, item.to, item.label])).toEqual(
      [["r1", "web", "app", "imports"], ["r2", "app", "db", "imports"]]);
    const cited = (line: number) => ({ path: "app/main.py", side: "head" as const, startLine: line, endLine: line });
    const twice = Array.from({ length: 7 }, (_, at) => ({ ...relation(`c${at}`, "page", "main"), refs: [cited((at % 6) + 1)] }));
    const grouped = snapshot(model(elements, twice), new Set(["sys"])).relations;
    expect(grouped.map((item) => [item.id, item.label, item.refs!.map((ref) => ref.startLine)]))
      .toEqual([["c0", "imports ×7", [1, 2, 3, 4, 5]]]);
    const block = { id: "map", kind: "software_map" as const, ...view };
    expect(check("SoftwareMapBlock", block)).toEqual([]);
  });

  it("finds by name and by path", () => {
    expect(search(map, "serve")[0].id).toBe("serve");
    expect(search(map, "web/page").map((item) => item.id)).toEqual(["page"]);
  });

  it("lays a comparison over the elements and adds back what is gone", () => {
    const rev = (letter: string): Rev => ({ repo: "demo", commit: letter.repeat(40) });
    const comparison: StructuralComparison = {
      base: rev("a"), head: rev("b"), groups: [], truncated: false,
      files: [{ path: "app/main.py", mode: "structural", hunks: ["h1"], units: [
        { id: "u1", kind: "function", name: "serve", change: "changed", hunks: ["h1"],
          head: { path: "app/main.py", side: "head", startLine: 7, endLine: 8 } },
        { id: "u2", kind: "function", name: "old", change: "removed", hunks: ["h1"],
          base: { path: "app/main.py", side: "base", startLine: 2, endLine: 3, pin: rev("a") } },
      ] }],
    };
    const laid = overlay(elements, comparison);
    const by = (label: string) => laid.find((item) => item.label === label)!;
    expect([by("serve").change, by("old").change, by("main").change, by("app").change, by("sys").change, by("web").change])
      .toEqual(["changed", "removed", "changed", "changed", "changed", undefined]);
    expect(by("old").parent).toBe("main");
    for (const item of laid) expect(check("MapElement", item)).toEqual([]);
  });

  it("reads a file as gone only when the diff deleted it, and follows a rename", () => {
    const rev = (letter: string): Rev => ({ repo: "demo", commit: letter.repeat(40) });
    const removed = (path: string) => ({ id: `${path}#u`, kind: "function" as const, name: "old", change: "removed" as const,
      hunks: ["h1"], base: { path, side: "base" as const, startLine: 2, endLine: 3, pin: rev("a") } });
    const laid = overlay(elements, { base: rev("a"), head: rev("b"), groups: [], truncated: false, files: [
      // lost a function, still there, not on the map
      { path: "app/other.py", status: "modified", mode: "structural", hunks: ["h1"], units: [removed("app/other.py")] },
      // deleted, held by the map, with nothing parsed
      { path: "web/page.js", status: "deleted", mode: "raw", hunks: [], units: [] },
      // deleted, not on the map
      { path: "logo.png", status: "deleted", mode: "raw", hunks: [], units: [] },
      { path: "app/renamed.py", oldPath: "app/main.py", status: "renamed", mode: "structural", hunks: ["h2"], units: [
        { id: "u1", kind: "function", name: "serve", change: "changed", hunks: ["h2"],
          head: { path: "app/renamed.py", side: "head", startLine: 7, endLine: 8 } },
      ] },
    ] });
    const added = laid.filter((item) => !elements.some((held) => held.id === item.id));
    expect(added.map((item) => [item.label, item.change])).toEqual([["logo.png", "removed"]]);
    const by = (id: string) => laid.find((item) => item.id === id)!;
    expect([by("page").change, by("main").change, by("serve").change]).toEqual(["removed", "changed", "changed"]);
    for (const item of laid) expect(check("MapElement", item)).toEqual([]);
  });

  it("authored edits keep the block well formed", () => {
    const grown = addElement({ elements, relations }, { id: "jake", label: "Jake", level: "person" });
    expect(grown.elements.at(-1)!.provenance).toBe("authored");
    const cut = removeElement(grown, "app");
    expect(cut.elements.map((item) => item.id)).toEqual(["sys", "web", "page", "db", "jake"]);
    expect(cut.relations).toEqual([]);
  });

  it("nests open boxes for layout and drops a layout that is no longer wanted", async () => {
    const open = new Set(["sys"]);
    const laid = graph(visible(map, open), links(map, open));
    expect(laid.children!.map((node) => node.id)).toEqual(["sys", "db"]);
    expect(laid.children![0].children!.map((node) => node.id)).toEqual(["app", "web"]);
    const waiting: Array<() => void> = [];
    let ended = 0;
    const layout = createLayout(async () => ({
      layout: (input: any) => new Promise((resolve) => waiting.push(() => resolve(input))),
      terminateWorker: () => { ended += 1; },
    }));
    const first = layout.run(visible(map, open), []);
    const second = layout.run(visible(map, new Set()), []);
    await new Promise((resolve) => setTimeout(resolve, 0));
    waiting.forEach((release) => release());
    expect(await first).toBeNull();
    expect([...(await second)!.boxes.keys()]).toEqual(["sys", "db"]);
    layout.dispose();
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(ended).toBe(1);
  });
});
