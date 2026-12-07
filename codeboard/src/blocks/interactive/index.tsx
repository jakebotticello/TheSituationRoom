// The interactive explanations: diagram, animation and clip. The registry finds this file by its path.
import type {BlockModule} from "../../contracts/renderers.ts";
import {AnimationEditor, ClipEditor, DiagramEditor} from "./editors.tsx";
import {AnimationView, ClipView, DiagramView} from "./player.tsx";
import "../technical/technical.css";
import "./interactive.css";

export const blocks: BlockModule[] = [
  {kinds: ["diagram"], View: DiagramView, Editor: DiagramEditor},
  {kinds: ["animation"], View: AnimationView, Editor: AnimationEditor},
  {kinds: ["clip"], View: ClipView, Editor: ClipEditor},
];
