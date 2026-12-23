// Steward: the Steward's read-only status page inside this console (orch#66), framed like Projects.
import {frameSteward} from "./projects.js";

export const mount = (body, opts) => frameSteward(body, "Steward", "steward", opts);
