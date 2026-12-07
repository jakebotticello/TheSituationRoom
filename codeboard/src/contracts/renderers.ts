// What a feature package exports for P52-5's registry to compose. Types only.
import type { ComponentType } from "react";
import type { HostBridge } from "./bridge.ts";
import type { AskContext, AssetGetResult, Block, BoardDocument, Op, Receipt, SourceRef, VersionRecord } from "./types.ts";

export interface Selection {
  blockId?: string;
  subId?: string;                                          // a step, node, element, frame, table...
  ref?: SourceRef;
}

export interface BlockActions {
  openSource(ref: SourceRef): void;                        // the document's own object: the host resolves its pin
  openEvent(event: string): void;
  mutate(ops: Op[]): Promise<Receipt>;                     // the host adds requestId and expectedVersion
  ask(context: AskContext): void;
  select(selection: Selection): void;
  focus(blockId: string | null): void;                     // the human edit lease follows it
  loadAsset(assetId: string): Promise<AssetGetResult>;
}

export interface BlockProps<B extends Block = Block> {
  block: B;
  board: BoardDocument;
  readOnly: boolean;
  selection?: Selection;
  actions: BlockActions;
}

export interface BlockModule {
  kinds: ReadonlyArray<Block["kind"]>;
  View: ComponentType<BlockProps<any>>;
  Editor?: ComponentType<BlockProps<any>>;
}

export interface SurfaceProps {
  bridge: HostBridge;
  record?: VersionRecord;                                  // absent for an unsaved overview or the catalog
  readOnly: boolean;                                       // a historical, trashed or shared version
  selection?: Selection;
  actions: BlockActions;
}

export interface SurfaceModule {
  id: string;
  title: string;
  Component: ComponentType<SurfaceProps>;
}
