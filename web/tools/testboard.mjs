// testboard.mjs — a web test writes its result to the test board, the same shape room.testrun writes:
//   <TESTS_BOARD>\web.<label>.json = {suite, section, label, passed, total, ok, ran_at, checkout, revision, dirty}. Last result only.
// The board is where the daemon reads it, resolved in room/config.py's own order (the room's state lives beside the
// repo, never in it, oc `_366`): ROOM_TESTS_BOARD, else ROOM_STATE\tests\tsar, else ROOM_HOME\state\tests\tsar, else
// <repo parent>\<repo name>-room\state\tests\tsar. `??`, as Python's environ.get: a variable set to "" still counts as set.
import {execFileSync} from "node:child_process";
import {mkdirSync, writeFileSync, renameSync} from "node:fs";
import path from "node:path";
import {fileURLToPath} from "node:url";
const REPO = path.resolve(fileURLToPath(new URL("../../", import.meta.url)));
const env = process.env;
const HOME = env.ROOM_HOME ?? path.join(path.dirname(REPO), `${path.basename(REPO)}-room`);
export const DIR = env.ROOM_TESTS_BOARD ?? path.join(env.ROOM_STATE ?? path.join(HOME, "state"), "tests", "tsar");
// Where this run happened, as room/testrun.py's provenance: the checkout, its HEAD, and whether it was dirty.
const git = (...args) => execFileSync("git", ["-C", REPO, ...args], {encoding: "utf8", timeout: 20000}).trim();
export function provenance() {
  try { return {checkout: REPO, revision: git("rev-parse", "HEAD"), dirty: git("status", "--porcelain") !== ""}; }
  catch { return {checkout: REPO, revision: "", dirty: true}; }
}
export function record(label, passed, total) {
  mkdirSync(DIR, {recursive: true});
  const row = {suite: `web.${label}`, section: "web", label, passed, total, ok: total > 0 && passed === total, ran_at: new Date().toISOString().replace(/\.\d{3}Z$/, "Z"), ...provenance()};
  const tmp = path.join(DIR, `web.${label}.json.tmp`); writeFileSync(tmp, JSON.stringify(row, null, 1)); renameSync(tmp, path.join(DIR, `web.${label}.json`));
  return row;
}
