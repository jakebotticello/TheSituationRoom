// How a board's blocks sit in the reading grid, in their saved order, and which of them head the reading outline.
import type {Block} from "../../contracts/types.ts";

/** The kinds short enough to sit side by side. */
const COLUMN = new Set<Block["kind"]>(["markdown", "code", "code_peek", "callout", "trace_quote"]);

/** Whether `blocks[index]` takes the whole row: any other kind always, a column kind with no neighbor to sit beside. */
export function wide(blocks: Block[], index: number): boolean {
  const column = (at: number) => at >= 0 && at < blocks.length && COLUMN.has(blocks[at].kind);
  return !column(index) || (!column(index - 1) && !column(index + 1));
}

/** The blocks the board itself heads: a text opening on a heading, a titled section or drawing. */
export const heads = (blocks: Block[]): Block[] => blocks.filter((block) =>
  block.kind === "markdown" ? /^\s*#{1,6}\s/.test(block.text) : !COLUMN.has(block.kind) && "title" in block && !!block.title);
