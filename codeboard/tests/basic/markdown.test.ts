// The markdown block's GFM text is the stored form, so what ProseMirror writes back must mean what it read.
import {describe, expect, it} from "vitest";
import {parseMarkdown, serializeMarkdown} from "../../src/blocks/basic/markdown.ts";
import board from "../fixtures/board_v1.json";

const again = (text: string): string => serializeMarkdown(parseMarkdown(text));
const nodes = (text: string, type: string) => {
  const found: Record<string, unknown>[] = [];
  parseMarkdown(text).descendants((node) => void (node.type.name === type && found.push(node.attrs)));
  return found;
};

const SAMPLE = [
  "## Heading",
  "Some **bold**, *slanted*, ~~gone~~ and `code`, a [link](cb:a1).",
  "- plain\n- [ ] open\n- [x] done\n  1. nested",
  "> quoted",
  "```python\nprint('a|b')\n```",
  "| left | middle | right |\n| :--- | :---: | ---: |\n| a \\| b | **c** |  |",
].join("\n\n");

describe("GFM through ProseMirror", () => {
  it("keeps the fixture's heading, tasks, anchor link and table", () => {
    const text = (board.blocks[0] as {text: string}).text;
    expect(again(text)).toBe("# Plan\n\n- [x] read the [loader](cb:a1)\n- [ ] move the store\n\n| step | owner |\n| --- | --- |\n| load | **orch** |");
  });

  it("means the same after a round trip, and settles after one", () => {
    const once = again(SAMPLE);
    expect(parseMarkdown(once).toJSON()).toEqual(parseMarkdown(SAMPLE).toJSON());
    expect(again(once)).toBe(once);
  });

  it("reads tasks, plain items and column alignment", () => {
    expect(nodes(SAMPLE, "list_item").map((attrs) => attrs.checked)).toEqual([null, false, true, null]);
    expect(nodes(SAMPLE, "table_header").map((attrs) => attrs.align)).toEqual(["left", "center", "right"]);
  });

  it("keeps a checked task that opens with a heading or a code block", () => {
    const text = "- [x]\n  ## Heading\n- [ ]\n  ```\n  code\n  ```";
    expect(nodes(text, "list_item").map((attrs) => attrs.checked)).toEqual([true, false]);
    expect(parseMarkdown(text).firstChild!.firstChild!.firstChild!.type.name).toBe("heading");
    expect(again(text)).toBe(text);
  });

  it("keeps brackets that are not a task as text", () => {
    expect(nodes("- \\[maybe\\] later", "list_item")[0].checked).toBe(null);
    expect(parseMarkdown(again("[ ] not in a list")).textContent).toBe("[ ] not in a list");
  });

  it("never turns HTML into elements", () => {
    expect(parseMarkdown("<img src=x onerror=alert(1)>").textContent).toBe("<img src=x onerror=alert(1)>");
    expect(nodes("<img src=x>", "image")).toEqual([]);
  });

  it("accepts an empty block", () => {
    expect(again("")).toBe("");
  });
});
