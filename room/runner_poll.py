"""P21-56: the room's own poll of the elevated runner's outbox (engi3 r3 §2; orch 477958 corrects the scope back to this,
not a read-path shortcut). Every INTERVAL_S it checks each submitted nonce that has no durable receipt yet: a result
logs ONE allowlisted `system` event (dedup on the nonce, so a later reread never double-logs); nothing back after
NO_RESULT_S logs `no_result` once. A privileged update gets a room receipt whether or not a chair ever calls `read`.
"""
import threading
import time
from datetime import datetime, timezone

from . import db, runner

INTERVAL_S = 15
NO_RESULT_S = 120


def _epoch(iso_ts):
    """The log's event ts is an ISO-8601 'Z' string (db.utc_now/store.utc_now), never a number (bridge.py:142, desk.py:112,
    receipts.py:186 parse it the same way); a bare `now - ts` here would be a float-minus-str TypeError on its first run."""
    return datetime.strptime(iso_ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


class RunnerPoll:
    def __init__(self, log, store, arc):
        self.log, self.store, self.arc = log, store, arc
        self._lock = threading.Lock()
        self._floors = {kind: 0 for kind in ("runner_submit", "runner_result", "runner_no_result")}
        self._pending, self._closed = {}, set()

    def _sync(self):
        """Fold new runner events and return a copy of the pending submissions. A failed read advances nothing."""
        with self._lock:
            submitted = self.log.by_kind("runner_submit", arc=self.arc, floor_rowid=self._floors["runner_submit"])
            if not submitted and not self._pending:
                return {}
            rows = {"runner_submit": submitted}
            for kind in ("runner_result", "runner_no_result"):
                rows[kind] = self.log.by_kind(kind, arc=self.arc, floor_rowid=self._floors[kind])
            # Finish every read before changing either the floors or their folded state.
            for kind in ("runner_result", "runner_no_result"):
                for ev in rows[kind]:
                    meta = ev.get("meta")
                    if isinstance(meta, dict) and isinstance(meta.get("nonce"), str):
                        self._closed.add(meta["nonce"])
                        self._pending.pop(meta["nonce"], None)
            for ev in submitted:
                meta = ev.get("meta")
                if isinstance(meta, dict) and isinstance(meta.get("nonce"), str) and meta["nonce"] not in self._closed:
                    self._pending[meta["nonce"]] = ev["ts"]
            for kind, events in rows.items():
                if events:
                    self._floors[kind] = events[-1]["source"]["rowid"]
            return dict(self._pending)

    def owed(self):
        """-> the nonces submitted on this arc and not yet closed by a logged `runner_result` or `runner_no_result` (the terminal events
        pass_ writes). Whatever the log cannot answer raises: the park gate reads that as unknown, never as none owed."""
        return list(self._sync())

    def pass_(self, now=None, reader=runner.read):
        now = time.time() if now is None else now
        submitted = self._sync()
        for nonce, ts in submitted.items():
            result = None
            try:
                result = reader(nonce)
            except runner.RunnerError as e:
                self.store.set_error("runner_poll", f"{nonce}: {e}")  # the timeout below still records no_result
            if result is not None:
                db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=self.arc,
                          body=f"runner result {result.get('verb')} {nonce}",
                          meta={"event": "runner_result", "nonce": nonce, "result": result})
            elif now - _epoch(ts) > NO_RESULT_S:
                db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=self.arc,
                          body=f"runner no_result {nonce}", meta={"event": "runner_no_result", "nonce": nonce})
