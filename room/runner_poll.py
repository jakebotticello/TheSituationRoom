"""P21-56: the room's own poll of the elevated runner's outbox (engi3 r3 §2; orch 477958 corrects the scope back to this,
not a read-path shortcut). Every INTERVAL_S it checks each submitted nonce that has no durable receipt yet: a result
logs ONE allowlisted `system` event (dedup on the nonce, so a later reread never double-logs); nothing back after
NO_RESULT_S logs `no_result` once. A privileged update gets a room receipt whether or not a chair ever calls `read`.
"""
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

    def _submitted(self):
        """{nonce: its submission ts} off every runner_submit event on this arc."""
        out = {}
        for ev in self.log.by_kind("runner_submit", arc=self.arc):
            meta = ev.get("meta")
            if isinstance(meta, dict) and isinstance(meta.get("nonce"), str):
                out[meta["nonce"]] = ev["ts"]
        return out

    def _logged(self, kind):
        """The nonces `kind` (runner_result | runner_no_result) has already been logged for, on this arc."""
        return {ev["meta"]["nonce"] for ev in self.log.by_kind(kind, arc=self.arc)
               if isinstance(ev.get("meta"), dict) and isinstance(ev["meta"].get("nonce"), str)}

    def pass_(self, now=None, reader=runner.read):
        now = time.time() if now is None else now
        submitted = self._submitted()
        if not submitted:
            return
        done = self._logged("runner_result") | self._logged("runner_no_result")
        for nonce, ts in submitted.items():
            if nonce in done:
                continue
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
