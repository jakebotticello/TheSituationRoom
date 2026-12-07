// The basic block renderers: prose, code, divider, code peek, section, callout, image and trace quote.
import {useEffect, useState, type ComponentType} from "react";
import {BlockHost} from "../../app/compose.tsx";
import type {BlockActions, BlockModule, BlockProps} from "../../contracts/renderers.ts";
import type {
  Block, CalloutBlock, CodeBlock, CodePeekBlock, ImageBlock, MarkdownBlock, SectionBlock, SourceRef, TraceQuoteBlock,
} from "../../contracts/types.ts";
import {edit, FORMS, Inputs, leaving, message, Unsaved, useDraft} from "./forms.tsx";
import {wide} from "./grid.ts";
import {Prose} from "./Prose.tsx";
import "./basic.css";

function SourceLink({source, actions}: {source: SourceRef; actions: BlockActions}) {
  const lines = source.startLine === source.endLine ? `${source.startLine}` : `${source.startLine}-${source.endLine}`;
  return (
    <button type="button" className="cb-source" onClick={() => actions.openSource(source)}>
      {source.path}:{lines} <span>{source.side}</span>
    </button>
  );
}

function Markdown({block, actions, editable}: BlockProps<MarkdownBlock> & {editable: boolean}) {
  const openLink = (href: string) => {
    if (href.startsWith("cb:")) {
      const anchor = block.anchors?.find((held) => held.id === href.slice(3));
      if (anchor) actions.openSource(anchor.ref);
    } else if (/^https?:/i.test(href)) window.open(href, "_blank", "noopener,noreferrer");
  };
  return <Prose text={block.text} editable={editable} openLink={openLink}
    save={(text) => actions.mutate([{op: "update", id: block.id, set: {text}}])} />;
}

function FormEditor({block, actions}: BlockProps<Block>) {
  const form = FORMS[block.kind]!;
  const draft = useDraft(form.read(block), (values) => actions.mutate([edit(form, block, values)]));
  return (
    <div onBlur={leaving(draft.commit)}
      onKeyDown={(event) => event.key === "Enter" && (event.ctrlKey || event.metaKey) && draft.commit()}>
      <Inputs fields={form.fields} values={draft.values} change={draft.change} />
      <Unsaved problem={draft.problem} discard={draft.discard} />
    </div>
  );
}

function Code({block}: BlockProps<CodeBlock>) {
  return (
    <figure className="cb-code">
      <figcaption>{block.title ? `${block.title} · ` : ""}{block.language}</figcaption>
      <pre tabIndex={0}><code>{block.text}</code></pre>
    </figure>
  );
}

function Peek({block, actions}: BlockProps<CodePeekBlock>) {
  return (
    <div className="cb-peek">
      {block.title && <strong>{block.title}</strong>}
      <SourceLink source={block.ref} actions={actions} />
      {block.note && <p>{block.note}</p>}
    </div>
  );
}

function Section(props: BlockProps<SectionBlock>) {
  const {block} = props;
  const [open, setOpen] = useState(!block.collapsed);
  return (
    <section className="cb-section">
      <h2><button type="button" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? "▾" : "▸"} {block.title}</button></h2>
      {open && (
        <div className="cb-flow">
          {block.children.map((child, index) => (
            <div key={child.id} data-block={child.id} data-wide={wide(block.children, index) || undefined}>
              <BlockHost {...props} block={child} />
            </div>
          ))}
        </div>
      )}
    </section>
  );
}

function Callout({block}: BlockProps<CalloutBlock>) {
  return (
    <aside className="cb-callout" data-tone={block.tone}>
      <strong>{block.title ?? block.tone}</strong>
      <p>{block.text}</p>
    </aside>
  );
}

function Picture({block, actions}: BlockProps<ImageBlock>) {
  const [loaded, setLoaded] = useState<{assetId: string; source?: string; problem?: string}>();
  useEffect(() => {
    let current = true;
    actions.loadAsset(block.assetId).then(
      ({asset, base64}) => current && setLoaded(asset.mediaType.startsWith("image/")
        ? {assetId: block.assetId, source: `data:${asset.mediaType};base64,${base64}`}
        : {assetId: block.assetId, problem: `${asset.name} is not an image`}),
      (error) => current && setLoaded({assetId: block.assetId, problem: message(error)}),
    );
    return () => void (current = false);
  }, [block.assetId]);
  const shown = loaded?.assetId === block.assetId ? loaded : undefined;
  return (
    <figure className="cb-image">
      {shown?.source ? <img src={shown.source} alt={block.alt} width={block.width} height={block.height} />
        : <p className={shown ? "cb-fault" : "cb-note"}>{shown?.problem ?? "Loading the image…"}</p>}
      {block.caption && <figcaption>{block.caption}</figcaption>}
    </figure>
  );
}

function TraceQuote({block, actions}: BlockProps<TraceQuoteBlock>) {
  return (
    <figure className="cb-quote">
      <blockquote>{block.quote}</blockquote>
      <figcaption>
        {block.from} · <button type="button" className="cb-source" onClick={() => actions.openEvent(block.event)}>{block.event}</button>
      </figcaption>
      {block.explanation && <p><span>Reading: </span>{block.explanation}</p>}
      {block.refs?.map((source, index) => <SourceLink key={index} source={source} actions={actions} />)}
    </figure>
  );
}

const Divider = () => <hr className="cb-divider" />;

/** A form-edited block: the view stays on screen above its fields. */
function formEdited<B extends Block>(kind: B["kind"], View: ComponentType<BlockProps<B>>): BlockModule {
  return {
    kinds: [kind],
    View: View as ComponentType<BlockProps<any>>,
    Editor: (props: BlockProps<any>) => (
      <>
        <View {...props} />
        <details className="cb-edit">
          <summary>Edit</summary>
          <FormEditor {...props} />
        </details>
      </>
    ),
  };
}

export const blocks: BlockModule[] = [
  {kinds: ["markdown"], View: (props) => <Markdown {...props} editable={false} />, Editor: (props) => <Markdown {...props} editable />},
  formEdited<CodeBlock>("code", Code),
  {kinds: ["divider"], View: Divider},
  formEdited<CodePeekBlock>("code_peek", Peek),
  // The board editor lists a section's children itself, so each has its own controls: this Editor is the heading only.
  {kinds: ["section"], View: Section, Editor: FormEditor},
  formEdited<CalloutBlock>("callout", Callout),
  formEdited<ImageBlock>("image", Picture),
  formEdited<TraceQuoteBlock>("trace_quote", TraceQuote),
];
