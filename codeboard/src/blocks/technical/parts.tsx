// What the four technical views share: which subunit is selected, moving between items by arrow keys, and source links.
import {useEffect, useState, type KeyboardEvent, type ReactNode} from "react";
import type {BlockActions, BlockProps} from "../../contracts/renderers.ts";
import type {Id, SourceRef} from "../../contracts/types.ts";

/** The selected subunit of this block. The host's selection leads when it names one; a local pick is told to the host. */
export function useSelected({block, selection, actions}: BlockProps): [Id | undefined, (subId: Id) => void] {
  const held = selection?.blockId === block.id ? selection.subId : undefined;
  const [subId, setSubId] = useState(held);
  useEffect(() => {
    if (held) setSubId(held);
  }, [held]);
  return [subId, (next) => {
    setSubId(next);
    actions.select({blockId: block.id, subId: next});
  }];
}

/** ArrowUp and ArrowDown move through the `data-cbt-item` buttons under the element listening, selecting as they go. */
export function stepFocus(event: KeyboardEvent<HTMLElement>): void {
  const move = event.key === "ArrowDown" ? 1 : event.key === "ArrowUp" ? -1 : 0;
  if (!move) return;
  const items = [...event.currentTarget.querySelectorAll<HTMLElement>("[data-cbt-item]")];
  const at = items.indexOf(event.target as HTMLElement);
  if (at < 0) return;
  event.preventDefault();
  items[at + move]?.focus();
  items[at + move]?.click();
}

export const describeRef = (ref: SourceRef): string =>
  `${ref.path}:${ref.startLine}${ref.endLine > ref.startLine ? `-${ref.endLine}` : ""} (${ref.side})`;

/** One button per anchor. The host gets the document's own object, which is how it finds an inherited pin. */
export function Sources({refs, actions, label = "Source"}: {refs: SourceRef[] | undefined; actions: BlockActions; label?: string}) {
  if (!refs?.length) return <p className="cbt-none">{label}: none cited.</p>;
  return (
    <ul className="cbt-refs" aria-label={label}>
      {refs.map((ref, index) => (
        <li key={index}><button type="button" className="cbt-ref" onClick={() => actions.openSource(ref)}>{describeRef(ref)}</button></li>
      ))}
    </ul>
  );
}

export function Panel({kind, title, children}: {kind: string; title: string | undefined; children: ReactNode}) {
  return (
    <figure className={`cbt cbt-${kind}`} aria-label={title ?? kind.replaceAll("_", " ")}>
      {title && <figcaption>{title}</figcaption>}
      {children}
    </figure>
  );
}

export function Detail({title, children}: {title: string; children: ReactNode}) {
  return (
    <section className="cbt-detail" aria-label="Selected">
      <h4>{title}</h4>
      {children}
    </section>
  );
}
