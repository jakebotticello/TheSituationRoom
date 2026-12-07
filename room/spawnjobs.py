"""Seat spawn and recover as admitted jobs (oc#242; REV room:269940, 270087).

A Codex app-server slow to answer initialize held `POST /api/chair/spawn` for about six minutes, and the answer died with
the client. Now the POST checks only its own body, then ADMITS the work: it answers 202 {id} at once, and a worker thread
runs the spawn. Every outcome, a refusal included, is one terminal event; no error's class is read off how fast it came.

    Jobs.start(chair, verb, work)   -> (id, running): admit `work()`, or the chair's running id with running=True (one
                                       flight per chair, so a reload then a second click cannot start a second pane)
    Jobs.report()                   -> {running: [...], latest: {chair: {id, verb, state, ...}}} for GET /api/spawns
    JobFailed(status, error, detail, echo)   what `work` raises for a refusal the page should read by name

Two log events, both `system` from the room, both records and neither mail: `spawn_accepted` {id, chair, verb} when
admitted, `spawn_result` {id, chair, verb, ok, echo | status, error, detail, echo} when it ends. The log is the store, so
a reloaded page reads them; a daemon restart mid-spawn leaves an accepted event with no result and no running job, which
the page reads as "interrupted, outcome unknown" (state "interrupted") and never as a spinner.
"""
import secrets
import threading
import time

from . import db

ACCEPTED, RESULT = "spawn_accepted", "spawn_result"
ECHO_KEYS = ("chair", "action", "generation", "pid", "child_pid", "session_id", "at", "wt_window")   # what the page shows; never argv or files


class JobFailed(Exception):
    """A refusal or failure `work` reports by name. `echo` is the adapter's partial record, if it left one."""

    def __init__(self, status, error, detail, echo=None):
        super().__init__(detail)
        self.status, self.error, self.detail, self.echo = status, error, detail, echo


def _echo(echo):
    return {k: echo[k] for k in ECHO_KEYS if isinstance(echo, dict) and echo.get(k) is not None}


class Jobs:
    def __init__(self, store, log, arc_of):
        self.store, self.log, self.arc_of = store, log, arc_of
        self._lock = threading.Lock()
        self._running = {}                              # chair -> {"id", "verb", "since"}

    def start(self, chair, verb, work):
        with self._lock:
            held = self._running.get(chair)
            if held is not None:
                return held["id"], True
            job = {"id": "S" + secrets.token_hex(4), "verb": verb, "since": time.time()}
            self._running[chair] = job
            try:
                self._record(chair, ACCEPTED, f"seat-spawn accepted {chair}: {verb} {job['id']}",
                             {"id": job["id"], "chair": chair, "verb": verb})
            except Exception:
                del self._running[chair]
                raise
        threading.Thread(target=self._run, args=(chair, job, work), name=f"spawn-{chair}", daemon=True).start()
        return job["id"], False

    def _record(self, chair, event, body, meta):
        return db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=self.arc_of(chair), body=body,
                         meta=dict(meta, event=event))

    def _run(self, chair, job, work):
        meta = {"id": job["id"], "chair": chair, "verb": job["verb"]}
        try:
            try:
                meta.update(ok=True, echo=_echo(work()))
            except JobFailed as e:
                meta.update(ok=False, status=e.status, error=e.error, detail=e.detail, echo=_echo(e.echo))
            except Exception as e:                      # noqa: BLE001 — a spawn that dies is a result, never a lost job
                meta.update(ok=False, status=500, error=type(e).__name__, detail=str(e), echo={})
            said = "ok" if meta["ok"] else f"{meta['error']}: {meta['detail']}"
            try:
                self._record(chair, RESULT, f"seat-spawn result {chair}: {said}"[:400], meta)
            except Exception:                           # noqa: BLE001 — the log refused it: the page reads 'interrupted'
                pass
        finally:
            with self._lock:
                self._running.pop(chair, None)

    def report(self):
        """The running jobs, and per chair its newest accepted job with where it stands: done (ok or not) from its result
        event, running from the registry, else interrupted (a daemon restart killed it before a result)."""
        with self._lock:
            running = {c: dict(j) for c, j in self._running.items()}
        accepted, results = {}, {}
        for ev in self.store.bucket(("event", ACCEPTED), ("event", RESULT)):
            meta = ev.get("meta") or {}
            if meta.get("event") == ACCEPTED:
                accepted[meta["chair"]] = (meta, ev)
            elif meta.get("event") == RESULT:
                results[meta.get("id")] = (meta, ev)
        latest = {}
        for chair, (meta, ev) in accepted.items():
            row = {"id": meta["id"], "verb": meta.get("verb"), "at": ev.get("ts")}
            done = results.get(meta["id"])
            if done is not None:
                got = done[0]
                row.update(state="done", ok=bool(got.get("ok")), echo=got.get("echo") or {}, finished=done[1].get("ts"),
                           **{k: got[k] for k in ("status", "error", "detail") if k in got})
            elif running.get(chair, {}).get("id") == meta["id"]:
                row["state"] = "running"
            else:
                row["state"] = "interrupted"
            latest[chair] = row
        return {"running": [dict(j, chair=c) for c, j in running.items()], "latest": latest}
