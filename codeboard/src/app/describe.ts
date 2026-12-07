// The words the header and outline use for a target, a revision and a block.
import type {Block, Pins, Rev, Target} from "../contracts/types.ts";

const short = (sha: string): string => sha.slice(0, 8);

export function describeTarget(target: Target): string {
  if (target.kind === "plan") return "Plan";
  if (target.kind === "snapshot") return `Working snapshot ${target.snapshot}${target.worktree ? ` · ${target.worktree}` : ""}`;
  const base: string | undefined = target.base;
  const range = base ? `${short(base)}…${short(target.head)}` : short(target.head);
  if (target.kind === "pr") return `PR #${target.number} · ${range}`;
  const names = target.headRef ? ` (${target.baseRef ? `${target.baseRef}…` : ""}${target.headRef})` : "";
  return `Commits ${range}${names}`;
}

const describeRev = (rev: Rev): string => `${rev.repo} @ ${rev.commit ? short(rev.commit) : `snapshot ${rev.snapshot}`}`;

export function describePins(pins: Pins): string {
  const parts = [pins.base && `base ${describeRev(pins.base)}`, pins.head && `head ${describeRev(pins.head)}`].filter(Boolean);
  return parts.length ? parts.join(" · ") : "no source pinned";
}

export function describeBlock(block: Block): string {
  if (block.kind === "section") return block.title;
  if (block.kind === "markdown") return block.text.split("\n").find((line) => line.trim())?.replace(/^#+\s*/, "") ?? "Empty text";
  const title = "title" in block ? block.title : undefined;
  return title ?? block.kind.replaceAll("_", " ");
}
