"""P23-235 (orch GO 1124222, revw3 1124574 and 1124997): the Steward room brings its own OC back after a proven death.

    Heal.step(oc, how)   one look per check-in pass; -> True while the alarm should wait (a heal is still being tried)
    resume(o, origin, oc)   the act: the room's own recover (proof, vacate, resume) or, after a failed resume, its own vacant start

An EPISODE starts at the first "dead" read of the seat, or at a "vacant" read of a seat the room's own recover left empty
(left_vacant: a restart loses the episode, and the boot resume skips a vacated row), and keeps going through the "vacant" its own
failed resume leaves, because Occupancy.recover vacates first. A vacancy is the heal's own only while the episode lives and Occupancy.stop_epoch(oc) has not moved
since it began: any explicit stop (a click, a migration's abort) moves it, drops the episode and leaves the seat to the existing
alarm. That holds for a dead occupant a refused stop left current too (Fable f-r F1, room:1130944): an episode opens only at the
epoch the seat last read "up" at (`base`), or at epoch 0 before any "up" read (a daemon's epochs start at 0), so a stop before the
first dead read (F2) or a dropped episode never reopens at the post-stop epoch. An "up" read refreshes `base`: the seat is back,
whoever brought it. Nothing else gates it: the act is Occupancy's own recover or vacant-only spawn, so stale generations, a spawn in
flight and a handoff refuse by name there. Attempts follow BACKOFF from the first at once, independent of the check-in cadence,
each timed from when the attempt returns, not when it began (F4). An accepted resume is "started", never "up": the seat's cached
live word is only seen later, and a death before it has stayed up STABLE_S in a row is a failure. The alarm waits for ALARM_AFTER
failures, then runs on CheckIn's normal rule. Every attempt and outcome is a row.
In memory only: a daemon restart starts fresh; the boot resume covers a seat left up, and left_vacant a seat its recover left empty.
"""
import time

BACKOFF = (60, 120, 240, 480, 900)      # seconds after the Nth attempt, the last repeated: a vendor limit holds, then resumes
ALARM_AFTER = 3                         # failed attempts (refused, or died before it held) before the alarm is allowed
STABLE_S = 600                          # continuous live reads that end an episode
REVIVE_ATTEMPTS = 5                     # tries Revive makes (about 15 minutes of backoff) before it leaves the seat to the Steward's Grace


class Fenced(Exception):
    """The admission guard: an explicit stop reached the chair since the episode began, so nothing is vacated or started."""


def resume(o, origin, oc, guard=None):
    """The room's own act on Stew's seat: a dead occupant goes through recover (dead_proof, vacate, resume on its session); a seat
    its failed resume left vacant is resumed on the same row. `guard` is Occupancy's own admission guard, run under the chair's lock
    before anything is vacated (recover_dead) and again before anything is started (spawn), so a Stop that bumped the epoch first is
    refused there, never undone after. Raises what Occupancy raises, which the caller names."""
    ref = o.ref(oc)
    if ref is not None:
        return o.recover(oc, ref.generation, "resume", origin, by="room", guard=guard)
    return o.spawn(oc, origin, resume=True, by="room", vacant_only=True, guard=guard)


class Heal:
    def __init__(self, act, epoch, record, clock=time.monotonic, left_vacant=lambda oc: False, label="Stew self-heal"):
        """act(oc, guard) -> the echo, or raises (it passes `guard` to Occupancy); epoch(oc) -> the chair's stop epoch; record(text, meta)
        writes the room's row; left_vacant(oc) -> whether the seat is empty because the room's own recover left it so (Occupancy.own_vacancy),
        which a restart's lost episode must not hide. `label` heads each row's text."""
        self.act, self.epoch, self.record, self.clock, self.left_vacant = act, epoch, record, clock, left_vacant
        self.label = label
        self.ep = None                   # {oc, epoch, attempts, failures, next_at, started, up_since, up_told}
        self.base = {}                   # oc -> the stop epoch at its last "up" read; absent means 0, the epoch of a daemon no stop has reached

    def _row(self, ep, event, text, **meta):
        self.record(f"{self.label} {ep['oc']}: {text}", dict(meta, event="steward_self_heal", chair=ep["oc"], outcome=event,
                                                              attempts=ep["attempts"], failures=ep["failures"]))

    def _drop(self, why):
        ep, self.ep = self.ep, None
        self._row(ep, "dropped", why)

    def step(self, oc, how):
        """how: "vacant", "dead", "up" or None (CheckIn's read; None is unknown). -> True while the alarm waits."""
        now, ep = self.clock(), self.ep
        if ep is not None and (ep["oc"] != oc or self.epoch(oc) != ep["epoch"]):
            self._drop("an explicit stop or another holder ended it" if ep["oc"] == oc else "the Steward's OC holder changed")
            ep = None
        if how is None:                  # unknown breaks "continuously up", and is neither a death nor a reason to act
            if ep is not None:
                ep["up_since"] = None
            return False
        if how == "up":
            self.base[oc] = self.epoch(oc)
            if ep is None:
                return False
            if not ep["started"]:
                self._drop("the seat is up again without it")
            elif ep["up_since"] is None:
                ep["up_since"] = now
                if not ep["up_told"]:
                    ep["up_told"] = True
                    self._row(ep, "up", "up observed (the adapter's live word, not a process check)")
            elif now - ep["up_since"] >= STABLE_S:
                self._drop(f"up for {STABLE_S}s in a row")
            return False
        if how == "vacant" and ep is None and not self.left_vacant(oc):
            return False                 # a vacancy no recover left (a stop, a never-seated seat): the existing alarm, never a start
        if ep is None:
            epoch = self.epoch(oc)
            if epoch != self.base.get(oc, 0):
                return False             # a stop reached the seat since it was last up: it stays down, for the alarm
            ep = self.ep = {"oc": oc, "epoch": epoch, "attempts": 0, "failures": 0, "next_at": 0, "started": False,
                            "up_since": None, "up_told": False}
        ep["up_since"] = None
        if ep["started"]:                # an accepted resume is dead again before it held: counted once
            ep["started"], ep["up_told"] = False, False
            ep["failures"] += 1
            self._row(ep, "re-died", f"the resume died again ({how})")
        if now >= ep["next_at"]:
            self._attempt(oc, ep)
        return self.ep is not None and self.ep["failures"] < ALARM_AFTER

    def _attempt(self, oc, ep):
        ep["attempts"] += 1

        def fence():                     # under Occupancy's chair lock, where a Stop's bump is also made: one order or the other
            if self.epoch(oc) != ep["epoch"]:
                raise Fenced(f"{oc}: an explicit stop reached it since the heal began")
        failure = None
        try:
            self.act(oc, fence)
        except Exception as e:           # noqa: BLE001 — the refusal is the row's text: stale generation, a spawn in flight, a failed start
            failure = e
        ep["next_at"] = self.clock() + BACKOFF[min(ep["attempts"] - 1, len(BACKOFF) - 1)]    # from when the attempt returns (F4)
        if self.epoch(oc) != ep["epoch"]:
            return self._drop("a stop landed during the attempt" + (f" ({type(failure).__name__})" if failure else ""))
        if failure is not None:
            ep["failures"] += 1
            return self._row(ep, "refused", f"resume refused: {type(failure).__name__}: {str(failure)[:160]}")
        ep["started"] = True
        self._row(ep, "started", f"resume accepted (attempt {ep['attempts']}); not yet seen up")


class Revive:
    """P54-44 (owner 1696209, orch 1711483, revw 1711973/1712848): a room that is not the Steward's brings its OC back once after a boot, by
    the same Heal. The first read after the boot resume settles decides: a seat proven dead (a PC reboot kills a Claude pane the boot
    resume leaves alone) or left empty by the room's own recover is healed; a seat that is up, or empty by anyone's stop, is left, and the
    driver is done for this daemon's life. A death later in the run is not revived once the driver is done. While an episode is open
    (unknown reads keep it open) the seat is retried within that episode's budget; the episode ends when the seat has stayed up STABLE_S,
    a stop or another holder drops it, or REVIVE_ATTEMPTS tries are spent and the seat is still dead or empty (then the Steward's Grace
    is the voice). The budget is the episode's, not the daemon's: a holder change opens a new episode (F4, deferred)."""

    def __init__(self, holders, seat_state, heal, ready):
        """holders() -> this room's OC holders; seat_state(oc) -> "vacant" | "dead" | "up" | None; ready() -> whether the boot resume has settled."""
        self.holders, self.seat_state, self.heal, self.ready = holders, seat_state, heal, ready
        self.done = False

    def pass_(self):
        if self.done or not self.ready():
            return
        oc = list(self.holders())
        if len(oc) != 1:                 # none, or ambiguous: nothing to act on, and a later pass may see one
            return
        how = self.seat_state(oc[0])
        ep = self.heal.ep
        # The budget is checked before Heal.step could dispatch another try, and only for the episode's own holder and stop epoch: a
        # holder or epoch that moved takes Heal.step's own drop path first.
        if (ep is not None and ep["oc"] == oc[0] and self.heal.epoch(oc[0]) == ep["epoch"]
                and ep["attempts"] >= REVIVE_ATTEMPTS and how in ("dead", "vacant")):
            self.heal._drop(f"gave up after {ep['attempts']} attempts")
            self.done = True
            return
        self.heal.step(oc[0], how)
        if self.heal.ep is None:
            self.done = how is not None  # an unknown read keeps looking; any other read with no episode means nothing to heal, or healed
