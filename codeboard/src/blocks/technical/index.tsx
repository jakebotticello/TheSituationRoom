// The technical explanations: sequence, flow, call-stack comparison and database lens. The registry finds this file by
// its path.
import type {BlockModule} from "../../contracts/renderers.ts";
import {DatabaseEditor, DatabaseView} from "./database.tsx";
import {FlowEditor, FlowView} from "./flow.tsx";
import {SequenceEditor, SequenceView} from "./sequence.tsx";
import {StackEditor, StackView} from "./stack.tsx";
import "./technical.css";

export const blocks: BlockModule[] = [
  {kinds: ["sequence"], View: SequenceView, Editor: SequenceEditor},
  {kinds: ["flow"], View: FlowView, Editor: FlowEditor},
  {kinds: ["call_stack_diff"], View: StackView, Editor: StackEditor},
  {kinds: ["database_lens"], View: DatabaseView, Editor: DatabaseEditor},
];
