// panels/spawnwait.js — oc#242. A seat spawn or recover is ADMITTED, not run, by its POST: the daemon answers 202 {accepted}
// at once and the outcome is one `spawn_result` log event (room/spawnjobs.py). This is the page's half: wait for that result
// by id, find it again after a reload through GET /api/spawns, and say plainly when a daemon restart killed the job.
import {room, api, shortId} from "/web/room.js";

// The daemon's echo for a start must carry these, or the start did not happen as far as the owner knows. An ok result without
// them is this project's signature defect (tsar_Project_Canon §0.4), painted red. Not wt_window: a chair is headless by
// default (oc#16 b2), so its echo names no window, and a Codex chair's never did.
export const SPAWN_ECHO = ["chair", "action", "pid", "session_id", "at"];
const POLL_MS = 5000;       // backstop: the SSE append can be held while text is selected, or missed across a reconnect

// {running: [...], latest: {chair: row}} with the chair folded into each row.
export async function latestSpawn() {
  const out = await api.get("/api/spawns");
  const latest = {};
  for (const [chair, row] of Object.entries(out?.latest || {})) latest[chair] = {...row, chair};
  return {running: out?.running || [], latest};
}

// Settles with the row once job `id` is no longer running: done (ok or not) or interrupted. If the chair's newest job is
// gone or is a different one, this job was lost, which reads as interrupted and never as an older result.
export function awaitSpawn(chair, id) {
  return new Promise((resolve) => {
    let over = false, looking = false, timer = null;
    const finish = (row) => {
      if (over) return;
      over = true; clearInterval(timer); room.removeEventListener("append", onAppend); resolve(row);
    };
    const look = async () => {
      if (over || looking) return;
      looking = true;
      try {
        const cur = (await latestSpawn()).latest[chair];
        if (!cur || cur.id !== id) finish({id, chair, verb: cur?.verb || "start", state: "interrupted"});
        else if (cur.state !== "running") finish(cur);
      } catch (_) { /* the daemon is away; the next poll or event looks again */ }
      finally { looking = false; }
    };
    const onAppend = (e) => { const m = e.detail?.meta; if (m?.event === "spawn_result" && m.id === id) look(); };
    room.addEventListener("append", onAppend);
    timer = setInterval(look, POLL_MS);
    look();
  });
}

// ONE POST. A 202 carries the job id; a 409 "already starting" means this chair's job is running, so attach to it (never a
// second start). Any other refusal throws, in the daemon's own words. Resolves with the finished row.
export async function startSpawn(path, payload) {
  const chair = payload.chair;
  let id;
  try { id = (await api.post(path, payload))?.accepted; }
  catch (e) {
    if (!/^already starting/.test(e.message)) throw e;
    const cur = (await latestSpawn()).latest[chair];
    if (cur?.state !== "running") throw e;
    id = cur.id;
  }
  if (!id) throw new Error("the daemon said OK and returned no job id; do not assume it started");
  return awaitSpawn(chair, id);
}

export const startingText = (verb, chair) =>
  `${verb} ${chair}: starting… the room keeps going if you reload, and the result shows here`;

// {cls, text} for the result line.
export function render(row) {
  const {verb, chair} = row;
  if (row.state === "interrupted")
    return {cls: "warn", text: `${verb} ${chair}: interrupted, outcome unknown (the daemon restarted mid-start). Check the roster before trying again.`};
  if (!row.ok) return {cls: "warn", text: `${verb} ${chair} REFUSED: ${row.error}${row.detail ? ": " + row.detail : ""}`};
  const r = row.echo || {};
  const missing = SPAWN_ECHO.filter((k) => r[k] == null || r[k] === "");
  if (missing.length)
    return {cls: "bad", text: `${verb} ${chair}: the daemon said OK and reported nothing done — its answer has no ${missing.join(", ")}. Do not assume it started; ${r.wt_window ? `look at the '${r.wt_window}' Terminal window` : "open its Screen tab"}.`};
  const where = r.wt_window ? `pane up in Terminal window '${r.wt_window}'` : "up headless, on its Screen tab";
  return {cls: "ok", text: `${r.action} ${r.chair}: ${where}, pid ${r.pid}${r.child_pid ? ` (claude ${r.child_pid})` : ""}, session ${shortId(r.session_id)}, at ${r.at}.`};
}
