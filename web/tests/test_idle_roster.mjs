// Execute the roster's real verb renderer and spawn handler with isolated collaborators; no browser or daemon writes.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import vm from "node:vm";

const source = readFileSync(new URL("../panels/roster.js", import.meta.url), "utf8").replace(/\r\n/g, "\n");
const body = (name, async = false) => {
  const start = source.indexOf(`${async ? "async " : ""}function ${name}(`);
  assert.ok(start >= 0, `${name} exists`);
  return source.slice(start, source.indexOf("\n  }\n", start) + 4);
};
const calls = [], results = [], inflight = new Set(), said = [];
const scope = {esc: String, stateOf: (row) => row.state, inflight, say: (chair, kind, cls, text) => said.push({chair, kind, cls, text}),
  recoverButtons: () => { throw new Error("an idle suspension is not dead recovery"); }, paint: () => {},
  show: (result) => results.push(result), spawnWait: {
    startingText: (verb, chair) => `${verb} ${chair}`,
    startSpawn: async (path, payload) => { calls.push([path, payload]); return {ok: true}; }
  }};
vm.createContext(scope);
vm.runInContext(body("spawnVerbs") + "\n" + body("seatExtras") + "\n" + body("spawn", true), scope);

const row = {origin: "room", instance: "eng", state: "vacant", generation: 7, can: ["resume", "spawn"]};
const html = scope.spawnVerbs(row);
assert.match(html, /data-verb="resume"/);
assert.doesNotMatch(html, /data-verb="spawn"/);
assert.match(scope.seatExtras(row), /data-seat-remove="eng"/);
assert.match(source, /r\.idle_suspended \? ' <small class="note">Idle suspension · resumes on mail<\/small>'/);
await scope.spawn("eng", "resume");
assert.equal(JSON.stringify(calls), JSON.stringify([["/api/chair/spawn", {chair: "eng", resume: true}]]));
assert.equal(results.length, 1);
assert.equal(inflight.size, 0);
calls.length = 0;
scope.spawnWait.startSpawn = async (path, payload) => { calls.push([path, payload]); throw new Error("resume failed"); };
await scope.spawn("eng", "resume");
assert.equal(calls.length, 1, "a failed Resume never falls back to fresh spawn");
assert.match(said.at(-1).text, /resume eng REFUSED: resume failed/);
assert.match(scope.spawnVerbs({...row, can: ["spawn"]}), /data-verb="spawn"/);
assert.equal(scope.spawnVerbs({...row, can: []}), "");
assert.equal(scope.spawnVerbs({...row, origin: "relay"}), "");
console.log("PASS idle roster: Resume, label, request, failure without fresh fallback, ordinary vacancies");
