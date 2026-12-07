// P52-6's slot in the workspace registry: the Board surface.
import type {SurfaceModule} from "../contracts/renderers.ts";
import {BoardEditor} from "./BoardEditor.tsx";

export const surface: SurfaceModule = {id: "board", title: "Board", Component: BoardEditor};
