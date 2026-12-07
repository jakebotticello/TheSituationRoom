// The real layout engine on the stored Push map, whose labels piled up and whose lines ran through boxes when the canvas
// drew its own: what ELK is asked to keep clear is measured on what it returns.
import Elk from "elkjs/lib/elk.bundled.js";
import { describe, expect, it } from "vitest";
import type { MapElement, MapRelation } from "../../src/contracts/types.ts";
import { type Box, graph, placed } from "../../src/map/layout.ts";
import { ancestors, links, model, visible } from "../../src/map/projection.ts";

const element = (id: string, parent?: string): MapElement =>
  ({ id, label: id, level: "component", provenance: "authored", ...(parent ? { parent } : {}) });
const elements = [element("desk"), element("room"), element("tool", "room"), element("client", "room"), element("log", "room"),
  element("broker"), element("svc", "broker"), element("grants", "broker"), element("git", "broker"), element("jake"), element("gh")];
const said: [string, string, string][] = [["desk", "tool", "one commit"], ["tool", "client", "submit"],
  ["client", "svc", "push"], ["svc", "grants", "admit()"], ["grants", "jake", "ask, when no grant"],
  ["jake", "grants", "approve / deny"], ["svc", "git", "queued job"], ["git", "gh", "push, then read back"],
  ["client", "svc", "polls results"], ["client", "log", "push broker events"]];

type Point = [number, number];
const meet = (a: Box, b: Box) => a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height;
const onSide = ([x, y]: Point, box: Box, side: number) => Math.abs(x - side) < 0.5 && y > box.y - 0.5 && y < box.y + box.height + 0.5;
/** An orthogonal run crosses a box's inside. */
const crosses = ([a, b]: [Point, Point], box: Box) => Math.min(a[0], b[0]) < box.x + box.width - 0.5
  && Math.max(a[0], b[0]) > box.x + 0.5 && Math.min(a[1], b[1]) < box.y + box.height - 0.5 && Math.max(a[1], b[1]) > box.y + 0.5;

describe("map layout", () => {
  it.each<[string, string[], typeof said]>([["closed", [], []], ["with one box open", ["broker"], []],
    ["with both open", ["room", "broker"], []],
    ["with lines to and from an open box itself", ["room", "broker"], [["desk", "room", "uses"], ["room", "gh", "mirrors"]]]])(
    "keeps words and lines clear of boxes, %s", async (_, opened, more) => {
      const map = model(elements, [...said, ...more]
        .map(([from, to, label], at): MapRelation => ({ id: `r${at}`, from, to, label, provenance: "authored" })));
      const open = new Set<string>(opened);
      const shown = visible(map, open), drawn = links(map, open);
      const { boxes, routes } = placed(await new Elk().layout(graph(shown, drawn)));
      expect([...routes.keys()].sort()).toEqual(drawn.map((link) => link.id).sort());

      const where = new Map<string, Box>();                      // each box in canvas coordinates; parents come first
      for (const { element } of shown) {
        const own = boxes.get(element.id)!, above = element.parent ? where.get(element.parent)! : { x: 0, y: 0 };
        where.set(element.id, { ...own, x: own.x + above.x, y: own.y + above.y });
      }
      const lines = drawn.map((link) => {
        const parts = routes.get(link.id)!.path.split("M").filter(Boolean)
          .map((part) => part.split("L").map((at) => at.split(" ").map(Number) as Point));
        const runs = parts.flatMap((points) => points.slice(1).map((to, at): [Point, Point] => [points[at], to]));
        return { link, runs, start: parts[0][0], end: parts.at(-1)!.at(-1)!, label: routes.get(link.id)!.label };
      });
      const faults: string[] = [];
      for (const [at, line] of lines.entries()) {
        const { link, runs, label } = line;
        const from = where.get(link.from)!, to = where.get(link.to)!;
        if (!onSide(line.start, from, from.x + from.width)) faults.push(`${link.id} does not leave its source on the right`);
        if (!onSide(line.end, to, to.x)) faults.push(`${link.id} does not reach its target on the left`);
        const middle: Point = [label.x + label.width / 2, label.y + label.height / 2];
        const near = runs.some(([a, b]) => middle[0] >= Math.min(a[0], b[0]) - 1 && middle[0] <= Math.max(a[0], b[0]) + 1
          && middle[1] >= Math.min(a[1], b[1]) - 1 && middle[1] <= Math.max(a[1], b[1]) + 1);
        if (!near) faults.push(`${link.id}'s words are off its line`);
        for (const { element, open: isOpen } of shown) {
          const box = where.get(element.id)!;
          const holds = [link.from, link.to].some((end) => ancestors(map, end).includes(element.id));
          if (!isOpen && meet(label, box)) faults.push(`${link.id}'s words meet ${element.id}`);
          if (!holds && runs.some((run) => crosses(run, box))) faults.push(`${link.id} runs through ${element.id}`);
        }
        for (const [other, their] of lines.entries()) {
          if (other > at && meet(label, their.label)) faults.push(`${link.id} and ${their.link.id}: words meet`);
          if (other !== at && their.runs.some((run) => crosses(run, label))) faults.push(`${their.link.id} runs over ${link.id}'s words`);
        }
      }
      expect(faults).toEqual([]);
    });
});
