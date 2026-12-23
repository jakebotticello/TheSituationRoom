"""P36-26 2b: the Steward's model-free pull of every paired room's push read, so the cockpit's push control stays fresh without a Steward model
asking. Steward room only. It collects; it decides nothing and holds no credential: each read goes through steward_link.call (which
authenticates the Steward ROOM and keeps the token inside), the reply counts only with mcp._echoes' receipt echo (pure, no OC session; the tool gate
mcp._steward_gate is not involved), and a verified answer is stored by steward_topbar.ingest_push exactly as the tool path stores it.

    lease     the page's own read of /api/steward/pushlog stamps a monotonic time (server); a pass pulls only while it is at most LEASE_S old, so a
              cached GET never means "open forever" and a closed window stops the pulls.
    pass      one thread (runtime.poller), so passes never overlap. Each paired room is read once; stop and the lease are checked before EVERY room,
              and BUDGET_S is a between-call cutoff (one read may still take its own timeout), after which the next pass resumes where this one stopped.
    failure   a room that is down, slow, answers non-200, fails its echo or whose sample will not store keeps its LAST sample untouched (its age keeps
              growing, so the column says last observed and never shows a timer) and writes ONE outage event per episode (and one when it recovers).
              Nothing on a failure renews a sample time. There is no retry state: the poller's start-to-start CADENCE_S is the retry, so a failed room is
              read again on the next scheduled pass, and a late room's interval is whatever that cadence and the budget's resume give it.
    unpaired  a room whose pairing is absent or will not read is skipped silently: no summary, no event, no retry.
    records   every attempted read writes the same safe-summary `steward_call` record the tool path writes.
Named residual: "served" and "recovered" mean a VERIFIED read, not control health. Such a read may store no usable control (absent or malformed rows,
ingest_push's rule) or fail its append, so not every verified read persists a sample; a room whose control is unusable still counts as served."""
import secrets
import threading
import time

from . import db, mcp, registry, steward, steward_link, steward_topbar

CADENCE_S = 60              # the poller's interval; the page treats a control older than STALE_S (180) as not live
LEASE_S = 90                # how long after a page read the pulls keep going
BUDGET_S = 40               # a pass starts no new room after this long
BODY = {"kind": "push", "params": {"limit": steward_topbar.PUSH_ROWS_MAX}}


class PushPull:
    def __init__(self, log, store, arc, lease, stopped, clock=time.monotonic, wall=time.time, rooms=None, paired=None, call=None):
        self.log, self.store, self.arc, self.lease, self.stopped, self.clock, self.wall = log, store, arc, lease, stopped, clock, wall
        self.rooms = rooms or (lambda: [r for r in registry.listing() if r != steward.ROOM_ID])
        self.paired = paired or (lambda room: steward_link.Links().paired(room))
        self.call = call or steward_link.call
        self.offset, self.down = 0, {}                          # where the next pass starts; room -> the outage's reason

    def _open(self):
        seen = self.lease()
        return seen is not None and self.clock() - seen <= LEASE_S

    def pass_(self):
        ids = sorted(self.rooms())
        if not ids or not self._open():
            return
        began, start = self.clock(), self.offset % len(ids)
        for n, room in enumerate(ids[start:] + ids[:start]):
            if self.stopped() or not self._open() or self.clock() - began > BUDGET_S:
                self.offset = (start + n) % len(ids)              # the next pass resumes here, so a slow room cannot starve the ones after it
                return
            self._room(room)
        self.offset = 0

    def _room(self, room):
        try:
            if not self.paired(room):
                return
        except Exception:                                          # noqa: BLE001: a link state that will not read is a room that is not paired
            return
        receipt, stamps, began = secrets.token_hex(16), {}, self.clock()
        failed, answer = self._read(room, receipt, stamps)
        read_s = round(self.clock() - began, 3)
        if failed is None:
            try:
                missed = steward_topbar.ingest_push(self.log, self.store, self.arc, room, receipt, answer, wall=self.wall, read_s=read_s)
            except Exception as e:                                 # noqa: BLE001: this room's episode; its old sample stays and the later rooms still read
                failed = f"failed: {type(e).__name__}"
        if failed is None:
            outcome = ("served" if answer["receipt"]["logged"] else "served; the room could not log it") + (f"; {missed}" if missed else "")
        else:
            outcome = failed
        mcp.steward_summary(self.log, self.store, self.arc, room, "read:push", receipt, outcome, stamps=stamps)
        self._episode(room, failed is None, outcome)

    def _read(self, room, receipt, stamps):
        """-> (None, the verified answer) or (the failure word, None). One room's trouble of any kind stays this room's."""
        try:
            status, answer, _ = self.call(room, "read", dict(BODY), receipt_id=receipt, stamps=stamps)
        except steward_link.StewardLinkError as e:
            return f"failed: {e.kind}", None
        except Exception as e:                                     # noqa: BLE001: named by type; the rest of the pass still runs
            return f"failed: {type(e).__name__}", None
        if status != 200:
            return f"answered {status}", None
        if not mcp._echoes("read", receipt, answer):
            return "unverified reply", None
        return None, answer

    def _episode(self, room, ok, outcome):
        """One event when a room goes down and one when it is back, never one per pass."""
        if ok:
            if self.down.pop(room, None) is not None:
                self._event(room, "recovered", "a verified read")
            return
        if room not in self.down:
            self.down[room] = outcome
            self._event(room, "down", outcome)

    def _event(self, room, state, reason):
        try:
            db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=self.arc, body=f"push control pull of {room} is {state}: {reason}",
                      meta={"event": "steward_pushpull", "room": room, "state": state, "reason": reason})
        except Exception:                                          # noqa: BLE001: the episode is still tracked; the pass goes on
            pass


def start(log, store, arc, lease, stop, poller):
    """Build the collector and run it on its own poller thread (runtime calls this on the Steward room only). -> the PushPull."""
    pull = PushPull(log, store, arc, lease, stop.is_set)
    threading.Thread(target=poller, args=("steward_pushpull", CADENCE_S, pull.pass_, store, stop), name="poll-steward-pushpull", daemon=True).start()
    return pull
