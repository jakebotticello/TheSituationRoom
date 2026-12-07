// P52-8's exports for the registry: the Map view and the software map block.
import type { BlockModule, SurfaceModule } from "../contracts/renderers.ts";
import { MapBlockEditor, MapBlockView } from "./MapBlock.tsx";
import { MapSurface } from "./MapSurface.tsx";

export const surface: SurfaceModule = { id: "map", title: "Map", Component: MapSurface };

export const blocks: BlockModule[] = [{ kinds: ["software_map"], View: MapBlockView, Editor: MapBlockEditor }];
