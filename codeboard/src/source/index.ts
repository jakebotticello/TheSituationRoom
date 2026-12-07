// P52-9's source inspector, as the registry finds it.
import type {SurfaceModule} from "../contracts/renderers.ts";
import {SourceSurface} from "./SourceSurface.tsx";

export const surface: SurfaceModule = {id: "source", title: "Source", Component: SourceSurface};
