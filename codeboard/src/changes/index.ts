// P52-9's Changes view, as the registry finds it.
import type {SurfaceModule} from "../contracts/renderers.ts";
import {ChangesSurface} from "./ChangesSurface.tsx";

export const surface: SurfaceModule = {id: "changes", title: "Changes", Component: ChangesSurface};
