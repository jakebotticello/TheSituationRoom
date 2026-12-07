// P52-12's slot in the workspace registry: the catalog beside the board.
import type {Slot} from "../registry.ts";
import {Catalog} from "./Catalog.tsx";

export const surface: Slot<"catalog"> = {id: "catalog", title: "Boards", Component: Catalog};
