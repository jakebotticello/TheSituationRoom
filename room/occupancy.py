"""Who holds each chair (W1: cxc `_29`, as cut by oc `_324`, `_327` and `_336`).

    occ = Occupancy(seating, adapters, chairs, room, approvals)
    occ.spawn(chair, origin, resume=False)   a plain spawn or resume: the chair's next occupant, the old one stopped
    occ.handoff(chair, origin, doc)          warm handoff: doc exists, predecessor idle (an OC's may be busy: its candidate
                                             boots and waits, oc#181), candidate, activate, lease
    occ.principal(chair, token)              who a chair's credential is: current | candidate | prev, or Stale
    occ.pass_(chair, store, log, arc, relay_root, waker)
                                             the bridge pass for one chair: mail in, ignition, wake, lease and
                                             candidate upkeep

THE GENERATION lives on the seating record and only moves up: a fresh spawn and a handoff take the next one, a
resume of the recorded session keeps it, and a failed candidate burns its number. A row with no generation is the
layout from before generations and reads as g1. Each generation gets its own credential (mcp.Chairs, `c1.g7`), so
the model can never claim a generation, and a credential from any generation the chair no longer grants is a loud
`409 stale occupant`, recorded, before it reaches a tool, the ladder or delivery.

THE LEASE is the predecessor's, after a handoff, and it is narrow: read the room, read mail addressed to
`<chair>.prev`, say to the current chair or oc, and `room.wrap`. Everything else is denied before the ladder and
recorded. It closes on wrap, on the predecessor's exit, or on a cancel, and a daemon restart closes it too: an open
lease is never carried across a boot. A non-OC's also closes at its successor's ack; an OC's outlives it and closes on
LEASE_IDLE_S without a tool call from the predecessor (requests.py, oc#181).

The room delivers every ignition (p1 §2.1), never a vendor: it is held on the OccupantRef until the chair is idle,
and nothing else reaches the chair first.
"""
import contextlib
import dataclasses
import math
import os
import pathlib
import threading
import time

from . import batches, brake, bridge, canon, chair_tmp, commands, config, db, prompts, resolve, roles as role_table, room_stop, roomconfig, shim, sop, spawn, transcript
from .migrate import OPEN as MIGRATING
from .adapter import LIVE, AdapterError, SpawnRequest, Unsupported, pane_drawn
from .seating import generation_of
from .snapshot import SnapshotError, snapshot_doc

HANDOFF_START_S = 180               # a candidate that is not idle in this long has failed
BRIDGE_GATE_GROUPS = {
    "relay": None,  # the arc is supplied by the pass
    "spawn": (("event", "spawn"),),
    "roles": (("event", "seat_roles"),),
    "abort": (("event", "abort_replay"),),
    "seat": bridge.SEAT_KEYS,
    "carry": bridge.CARRY_KEYS,
}
# A missed boot ack alerts OC (or the owner if no OC can be told); a missed handoff ack also alerts the owner.
NOT_GOING_S = 300
# A Codex chair's boot ack gets twice that: gpt-6.1-sol 429s make the vendor wait out a retry before the first turn runs, up to
# 495 s seen on 10-26-26 (room:702005). A Claude boot and every handoff-ack alarm keep NOT_GOING_S.
CODEX_BOOT_ACK_S = 600
# oc#270: a typed ignition with no sign of a started turn this long gets ONE bare Enter; SUBMIT_FAIL_S after that attempt, it fails loud.
SUBMIT_RETRY_S, SUBMIT_FAIL_S = 3, 5
# P37-26 (generalizes P37-2's cold window): every wake keeps its Enter at SUBMIT_RETRY_S, but the retry_unwitnessed/retry_refused alarm
# waits until this long after arming. Measured 11-4-26: first user line 18.7 s and 49.2 s after arming on two warm idle panes
# (rooms 889101, 889170) and 30-80 s on three cold ones (room:887442); the pairing to the armed wake is unverified, and the cause of
# the delay (a backed-up pane or a late transcript flush) is not measured. The lock_held and state_not_idle alarms are unchanged and
# immediate, so a cold or slow pane can still alarm on them. Cost: a wake that is truly stuck reaches OC about 110 s later, and
# nothing heals it after the alarm either way (no second Enter: P37-26, revw 889336).
WAKE_ALARM_S = 120
# oc#181 (owner room:131575): an OC predecessor's lease outlives the successor's ack, and closes on its wrap or after this long
# with no authenticated tool call from it (each call, from either hook, starts the clock again).
LEASE_IDLE_S = 300
# oc#81: a Claude chair the vendor calls busy that has made no tool call and had no forced wake this long is woken anyway.
# A turn that ends with a background task still running reads busy for as long as the task lives (measured 9-26,
# _scratch/probes/oc81_selfprobe.txt), and a server never ends.
QUIET_WAKE_S = 180
# orch#105: a chair holding mail this old (and not woken) gets a wake_held row, at most one per chair, generation and reason
# in WAKE_HELD_THROTTLE_S. Fresh mail is normal (the FYI hold alone is 30 s), so it stays silent; a look that finds nothing old
# waits WAKE_HELD_SCAN_S before the next, so a row can lag the age floor by that much.
WAKE_HELD_MIN_S, WAKE_HELD_THROTTLE_S, WAKE_HELD_SCAN_S = 120, 300, 30
ROLES = ("current", "candidate", "prev")
# The lease's whole surface. A room tool not named here is denied to a predecessor. A candidate may look, and `say` its
# boot ack to `room` only (say_allowed): that ack is what promotes it (oc#88, boot_ack).
LEASE_TOOLS = {"prev": {"log", "status", "inbox", "say", "wrap"}, "candidate": {"log", "status", "say"}}
# orch#178 (owner room:682176): after the OC handoff exchange completes, the predecessor's lease stays open to reconcile its ledger window,
# and only then does it gain these reads and writes (the `phase` tool stays current-only). RECONCILE_MAX_S runs from the exchange's
# completion, apart from the 3x ack ceiling; the check is throttled because the windowed snapshot sieves every hot event.
RECONCILE_TOOLS = frozenset({"ledger_unhomed", "ledger_open", "ledger_item", "ledger_add", "ledger_query", "ledger_update"})
RECONCILE_MAX_S, RECONCILE_CHECK_S = 3 * LEASE_IDLE_S, 15
# The events that say whether a chair was left up (left_up): the chair's newest one decides. UP_EVENTS put it up, the
# rest take it down. occupant_stopping is here so a chair whose stop was claimed before the daemon died is not resumed at
# boot: restore() finishes that stop instead (cxc2 F1 on the stop route). occupant_stop_failed is UP, not merely known: a
# stop that did not prove itself leaves the occupant current, so a restart must resume it like any live chair (F4).
# occupant_activated is UP too: a handoff successor is made current with no spawn event of its own, so without it the
# seat reads down at the next boot and is never resumed (P23-222).
UP_EVENTS = {"spawn", "occupant_stop_failed", "occupant_activated"}
# The reaper (oc g59 room:41001) leaves a live pane alone this long after its shim started: a launch still in flight has
# no ref yet in every path, and spawn's own reap_late already owns a shim that reports in after its deadline.
ORPHAN_GRACE_S = 300
HOLD_S = 3600                      # an OC generation stays up this long after its handoff; every other seat closes at once (owner room:906655)
BOOT_LIFECYCLE = UP_EVENTS | {"occupant_vacated", "occupant_stopping", "detached", "boot_resume_failed",
                                "occupant_spawn_abandoned"}
# oc#104: a spawn or resume in flight this long is taken for dead, and the next spawn or handoff supersedes it. Generous
# on purpose: a clean-boot Codex resume took 142 s (room:45691), and a "hung" one on 9-26 succeeded late.
SPAWN_DEADLINE_S = 600
IDLE_STOP = "idle timeout"


def _identity(handle):
    """True when a pane's handle records its shim's (pid, created): what the adapter stops it by, later, with proof."""
    shim_id = handle.get("shim") if isinstance(handle, dict) else None
    return bool(isinstance(shim_id, dict) and shim_id.get("pid") and shim_id.get("created"))


class Stale(Exception):
    """A credential for a generation this chair no longer grants: the HTTP answer is 409."""


class BadGeneration(ValueError):
    """A generation that is not an integer: the HTTP answer is 400."""


class Refused(Exception):
    """A handoff the room will not start, by name: the HTTP answer is 409 and the predecessor stays current."""


@dataclasses.dataclass(frozen=True)
class Principal:
    chair: str
    generation: int
    role: str = "current"

    @property
    def address(self):
        """Who this occupant is in the log and its inbox: the chair, or `<chair>.prev` for the predecessor."""
        return self.chair if self.role == "current" else f"{self.chair}.{self.role}"


@dataclasses.dataclass
class OccupantRef:
    chair: str
    generation: int
    session_id: str
    handle: object
    echo: dict
    role: str = "current"
    pending_ignition: str = None
    booting: dict = None               # oc#49: its canon manifest until it acks it (the ignition's fence)
    since: float = dataclasses.field(default_factory=time.time)
    doc: dict = None
    stopping: bool = False             # a stop is claimed and not yet proven: no spawn, handoff or delivery over it
    claim: str = None                  # that stop's receipt in the credential store (mcp.Chairs.claim_stop)
    ready_at: float = None             # a candidate's first idle: past it, HANDOFF_START_S no longer applies (oc#88)
    ignite_error: str = None           # a candidate's last ignition failure, so each distinct one is logged once
    ignited: dict = None               # oc#97: when the ignition was typed, what the pane took, the readiness it went on
    booted_at: float = None            # when its boot ack released the fence: the OC cap's grace counts from here
    promote_ready: bool = False        # a candidate that acked while its predecessor was busy: promoted when it goes idle
    after_boot: str = None             # a candidate's next step (read the handoff document, ack it), typed once it is current
    submit_check: dict = None          # oc#270: what proves its typed ignition was submitted, until it does (_check_submitted)
    wake_check: dict = None            # P23-8: the same proof for its newest typed wake (_check_wake_submitted)
    adapter: object = None             # oc#264: the adapter THIS generation runs on when it is not the chair's (a target's, a predecessor's)
    launch: dict = None                # oc#264: the launch row (a roomconfig chair_row) a target generation was started from
    target_by: str = None              # P37-19: who picked that target ("jake"), from the handoff request's FROZEN target; None is checked
    sop: dict = None                   # P21-26: the SOP card its first message carries ({"sha256"}), or {"unavailable"}; None: none


@dataclasses.dataclass
class Flight:
    """A spawn or resume between its reservation and its claim (oc#104): the adapter starts it outside the lock."""
    generation: int
    action: str                        # "spawn" | "resume"
    since: float
    cand: OccupantRef = None           # a fresh spawn's candidate reservation; a resume has none


class Occupancy:
    def __init__(self, seating, adapters, chairs, room, approvals=None, ignition=None, clock=time.time, stopper=None,
                 relay_seated=None, canon=None, free_ram=None, hours=None, mode=None):
        self.seating, self.adapters, self.chairs, self.room = seating, adapters, chairs, room
        self.hours = hours
        self.mode = mode or (lambda: "live")
        self.free_ram = free_ram or shim.free_ram     # bytes free now; the reaper's RAM floor reads it
        self._reaping = set()             # (chair, generation) whose orphan stop is in flight: one stop each
        self._stopped_holds = set()       # proven held stops are not later mistaken for fresh orphans in this run
        # relay_seated(chair) -> True while a relay seat of the chair's name is declared on this arc (oc `_362` §6).
        self._relay_declared = relay_seated or (lambda chair: False)
        self.approvals, self.clock = approvals, clock
        # stopper(fn) runs a lease's process stop; a thread by default, because a stop that proves itself is slow.
        self.stopper = stopper or (lambda fn: threading.Thread(target=fn, name="occupant-stop", daemon=True).start())
        self.ignition = ignition          # ignition(chair, cwd) -> text, or None for none
        self.canon = canon                # canon(chair, generation) -> the written canon manifest (room/canon.py) | None
        self.on_activated = None          # on_activated(chair) once a candidate is current: drift's held late verdicts (oc#225)
        self.archive_codex = None          # (chair, thread_id, live_handle, later): terminal Codex cleanup
        self.appserver_threads = lambda: ()    # set by the room: the thread ids every live Codex app-server and in-flight resume holds
        self.active_threads = lambda: ()       # set by the room: the same without the persisted seating ids (the archive guard)
        # oc#264, bound by __main__: build_adapter(chair, launch row) -> an adapter on that row's vendor and model, publish(chair,
        # launch row, check) writes it into the seat registry (seatreg.Seats.publish_target), drop_adapter(chair, a) is the
        # vendor's side of an adapter no occupant runs on any more.
        self.build_adapter = self.publish = self.drop_adapter = None
        self.defer = lambda fn: threading.Thread(target=fn, name="on-activated", daemon=True).start()   # a test runs it inline
        self._refs = {}                   # chair -> {"current": ref, "candidate": ref, "prev": ref}
        self._lock = threading.RLock()
        self._chair_locks = {}             # chair -> its lifecycle lock (see _chair)
        self._flights = {}                 # chair -> its Flight, read and written under that chair's lock (oc#104)
        self._stops = {}                   # chair -> how many explicit stops (stop, vacate) reached it: P23-235's one cancel fence
        self._not_going = set()            # (chair, generation) already posted by not_going: once per generation
        self._boot_vendor_seen = set()     # terminal vendor error already reported for a booting generation
        self._started = clock()            # this daemon's start: the quiet clock's floor, so a restart wakes no one at once
        self._active = {}                  # address -> its last tool call (either hook) or forced wake (oc#81)
        self._steer_wanted = set()         # G50: Codex chairs whose tool just finished: the Waker may steer them this pass
        self._steer_open = {}              # G50: chair -> the steer attempt awaiting its echo and progress (memory only)
        self._steer_pending = {}           # G50: chair -> the claimed batch the next deliver sends
        self._stale_heard = [0, 0.0]       # G50: [events dropped from a replaced generation, last time one was reported]
        self._reconcile_seen = {}          # chair -> (generation, at, status): reconcile_status's throttle
        self._bridge_seen = {}             # chair -> last successful mail/relay and seating state
        self._bridge_gate_lock = threading.Lock()
        self._bridge_gate = {}             # chair -> cumulative skip/work/failure and overlapping change counts
        self._bridge_passes = 0
        self._bridge_pass_last_ms = None
        self._stale_told = set()           # oc#80: vendors whose stale-meter episode is already on the owner's Desk
        self.typing = set()                # oc#96 slice 2: inject ids whose a.deliver has not returned (see _type)
        self._held_next = {}               # (chair, generation, reason) -> the earliest time wake_held looks again
        self._sweep = False                # the boot's ledger sweep (swept): False none on record, None unreadable, else its rows

    # ---- the record ----------------------------------------------------------------------------
    def _event(self, chair, event, body, **meta):
        if self.hours is not None:
            return self.hours.record(self.room.store, chair=chair, event=event, body=body,
                                     arc=self.room._arc(chair), **meta)
        return db.record(self.room.log, self.room.store, frm="room", to=[chair], kind="system", arc=self.room._arc(chair),
                         body=body, meta=dict(meta, event=event, chair=chair))

    def generation(self, chair):
        """The current generation from the seating record: 0 unseated, 1 for a row from before generations."""
        return generation_of(self.seating.last(chair))

    def _next_generation(self, chair):
        row = self.seating.last(chair) or {}
        return max(generation_of(row), row.get("generation_high") or 0) + 1

    def ref(self, chair, role="current"):
        with self._lock:
            return (self._refs.get(chair) or {}).get(role)

    def _set(self, chair, role, ref):
        with self._lock:
            self._refs.setdefault(chair, {})[role] = ref

    def live_thread_rows(self):
        """P42-3, ids only, for the Steward's cross-room read: one row {chair, generation, slot, thread_id} per thread this room holds.
        slot is current, candidate or prev (a held ref's session id), seating (a chair's persisted session id, which restore() has or has
        not rebuilt into a ref) or appserver (a live Codex app-server or in-flight resume, whatever ref names it). No token or path."""
        with self._lock:
            rows = [{"chair": chair, "generation": r.generation, "slot": slot, "thread_id": r.session_id}
                    for chair, roles in self._refs.items() for slot, r in roles.items() if r is not None and r.session_id]
            chairs = list(self.adapters)
        for chair in chairs:
            row = self.seating.last(chair) or {}
            if row.get("session_id"):
                rows.append({"chair": chair, "generation": generation_of(row), "slot": "seating", "thread_id": row["session_id"]})
        return rows + [{"slot": "appserver", "thread_id": t} for t in sorted(self.appserver_threads())]

    def live_thread_ids(self):
        """Every thread id a held occupant (current, candidate, prev, in any chair) names: what the Codex archive sweep may
        never archive (P42-3). A ref with no session id yet (a start in flight) names none, which the sweep's quiet window covers.
        Also every chair's persisted seating session id: before restore() has rebuilt the refs, a later chair's resumable thread
        is named only there."""
        with self._lock:
            held = {r.session_id for roles in self._refs.values() for r in roles.values() if r is not None and r.session_id}
            chairs = list(self.adapters)
        for chair in chairs:
            row = self.seating.last(chair) or {}
            if row.get("session_id"):
                held.add(row["session_id"])
        return held

    def restore(self):
        """At boot: each seated chair's current occupant from its record, and every open lease CLOSED (fail closed:
        the token hole W1 exists to close). Any credential for a generation the chair no longer grants is revoked,
        so a candidate that was in flight when the daemon stopped is dead, and says so. Every stop receipt left open is
        then settled (oc#23): a claimed row finishes its own stop; anything else is rolled back or closed by the row."""
        receipts, owned = self.chairs.claims(), set()
        for chair, a in self.adapters.items():
            row = self.seating.last(chair)
            if not row or row.get("vacated") or not row.get("session_id"):
                # A chair whose stop was proven stays empty across a restart. So does one whose row names no session: a failed
                # spawn's burned number (generation_high alone) is metadata, never an occupant (seating._row reads it the same way).
                self.revoke_stale(chair)
                continue
            g = generation_of(row)
            handle = a.handle_of(row) if hasattr(a, "handle_of") else None
            ref = OccupantRef(chair, g, row.get("session_id"), handle, row, launch=row.get("launch"))
            self._set(chair, "current", ref)
            claimed = row.get("stopping")
            if claimed and claimed.get("generation") == g:
                # The daemon died between claiming this stop and proving it: finish it now, on the very handle the row
                # recorded (its (pid, created)), never on a successor, since no spawn went over a stopping occupant.
                ref.stopping = True
                # The row owns its receipt only if its stop could settle it: this chair and generation's, naming no key but
                # its own (cxc2 F1, room:6412). A row from before receipts, or one naming a receipt it could never use, owns
                # none: nothing is given back if this stop fails, and an unusable receipt is named below, never hidden.
                if claimed.get("claim") and self.chairs.usable_receipt(claimed["claim"], chair, g):
                    ref.claim = claimed["claim"]
                    owned.add(ref.claim)
                why, how = claimed.get("why") or "stop", claimed.get("how") or "stop"
                self._event(chair, "occupant_stopping", f"{chair} generation {g} stopping again after a restart: {why}",
                            generation=g, why=why, how=how, after="restart")
                resume = claimed.get("resume") if how == IDLE_STOP else None
                self.stopper(lambda chair=chair, a=a, ref=ref, why=why, how=how, resume=resume:
                             self._finish_stop(chair, a, ref, why, how, resume=resume, epoch=self.stop_epoch(chair)))
            prev = row.get("prev") or {}
            if prev.get("lease_open"):
                pa = self._prev_adapter(chair, a, prev)
                self._close_recorded_lease(chair, pa, prev, "daemon restart")
                if pa is not a and self.drop_adapter is not None:
                    self.drop_adapter(chair, pa)       # built for the closed predecessor alone
            for burned in self.chairs.generations(chair) - {g}:
                self.chairs.revoke(chair, burned)
                if burned > g:
                    self._event(chair, "occupant_candidate_failed", f"{chair} generation {burned}: the daemon restarted "
                                "before it was activated", generation=burned, why="daemon restart")
        for claim, r in receipts.items():
            if claim not in owned:
                self._settle_receipt(claim, r)
        # A receipt nothing could settle (it names keys outside its own generation, or a chair this room lacks) stays,
        # and its revocation stands until a person looks; it is never quiet about it (oc room:6344).
        open_now = self.chairs.claims()
        for claim in sorted(set(open_now) - owned):
            r = open_now[claim]
            who = r.get("chair") if isinstance(r.get("chair"), str) else "room"
            self._event(who, "stop_receipt_stuck", f"a stop receipt for {r.get('chair')!r} generation "
                        f"{r.get('generation')!r} could not be settled at boot; its revocation stands until a person "
                        f"looks at it", claim=claim, receipt_chair=r.get("chair"), generation=r.get("generation"),
                        error=True)

    def _prev_adapter(self, chair, a, prev):
        """oc#264: the adapter a recorded predecessor ran on. The chair's registry already names the successor's vendor, so
        `a` is the wrong one for a swap's predecessor: rebuild from the launch row its record kept. Same vendor, no row, or a
        failed rebuild (said by name) -> `a`."""
        row = prev.get("launch")
        if not row or self.build_adapter is None or row.get("vendor") == getattr(a, "vendor", None):
            return a
        try:
            return self.build_adapter(chair, row)
        except Exception as e:      # noqa: BLE001 — a boot must not fail on it; the stop is then unproven and recorded
            self._event(chair, "prev_adapter_failed", f"{chair} generation {prev.get('generation')}: its {row.get('vendor')} "
                        f"adapter could not be rebuilt ({type(e).__name__}: {e})", error=True)
            return a

    def _settle_receipt(self, claim, r):
        """A receipt no claimed row names: the daemon died between revoking and recording the stop, or between recording
        its outcome and settling the receipt. The row decides. Its occupant still current and not stopping: nothing was
        stopped, so it gets back exactly what was revoked (a Claude pane outlives the daemon and nothing else re-mints
        it). Anything else (vacated, another generation, no chair): the revocation stands."""
        chair, g = r.get("chair"), r.get("generation")
        if chair not in self.adapters:
            return                                      # not a chair this room has: the credential store keeps it as is
        cur = self.ref(chair)
        with self._chair(chair):
            if cur is not None and cur is self.ref(chair) and not cur.stopping and cur.generation == g:
                restored = self.chairs.restore_claim(claim, chair, g)
                self._event(chair, "occupant_stop_rolled_back", f"{chair} generation {g}: a stop that was never recorded "
                            f"was rolled back at boot", generation=g, restored=restored)
            else:
                self.chairs.finish_claim(claim, chair, g)

    def left_up(self):
        """The chairs the last daemon run left up: between the boot before this one and this one, the chair's newest
        lifecycle event is an up event (a spawn or resume, or a stop that failed and left it current), not a vacate, a
        claimed stop, a death or a failed boot resume. The log decides, because a killed daemon writes nothing on its way
        down. A first boot has no last run, so nobody."""
        boots = self.room.log.boot_rowids(2)                 # two indexed reads, never the whole log
        if len(boots) < 2:
            return set()
        last = {}
        for _, m in self.room.log.lifecycle_between(BOOT_LIFECYCLE, boots[0], boots[1]):    # rowid order, so the newest wins
            if m.get("chair"):
                last[m["chair"]] = m["event"]
        return {chair for chair, ev in last.items() if ev in UP_EVENTS}

    def swept(self, rows):
        """oc#104 slice 2: record the boot's sweep of an earlier daemon's Codex app-servers (codex.Ledger.sweep).
        -> {chair: why} for each chair whose orphan could NOT be proven stopped: resume_at_boot skips it, because a
        resume beside a live orphan on the same thread is the duplicate the sweep exists to prevent (cxc2 46742).
        `rows` None is a ledger that could not be read: no sweep happened, and dead_proof must not take that for clean."""
        self._sweep = None if rows is None else list(rows)
        rows, skip = rows or [], {}
        for r in rows:
            chair, result = r.get("chair"), r.get("result")
            what = (f"{chair} generation {r.get('generation')}'s app-server pid {r.get('pid')} from boot "
                    f"{r.get('boot_id')}")
            if result == "stopped":
                self._event(chair, "codex_orphan_stopped", f"{what} was still running: stopped", pid=r.get("pid"),
                            generation=r.get("generation"), orphan_boot=r.get("boot_id"))
            elif result.startswith("NOT"):
                skip[chair] = f"{what} is still running and could not be stopped ({result})"
                self._event(chair, "codex_orphan_stop_failed", skip[chair], pid=r.get("pid"),
                            generation=r.get("generation"), orphan_boot=r.get("boot_id"), result=result, error=True)
        closed = [r for r in rows if r.get("result") in ("gone", "reused")]
        if closed:
            db.record(self.room.log, self.room.store, frm="room", to=["room"], kind="system", arc=self.room.arc,
                      body=f"{len(closed)} app-server record(s) from an earlier boot had already exited: closed",
                      meta={"event": "codex_ledger_closed", "count": len(closed)})
        return skip

    def resume_at_boot(self, origin, skip=None, stop=None):
        """Once the server listens: each chair whose vendor cannot outlive the daemon (an app-server dies with the
        daemon that owns its stdio; its thread does not) and that the last run left up is resumed on its thread. A turn
        in flight at the restart is lost. A resume that fails is recorded, and the next boot leaves the chair down.
        `skip`: {chair: why} not resumed this boot, recorded and told as a failed resume is (swept).
        -> {chair: echo or {error}}."""
        up, out = self.left_up(), {}
        for chair, a in list(self.adapters.items()):     # a snapshot: the server is up, so a seat may be added (oc#50)
            if stop is not None and stop.is_set():       # P37-1 #5: a stop keeps every LATER chair down; one in flight finishes
                break
            if not getattr(a, "resumes_at_boot", False) or chair not in up:
                continue
            if chair in (skip or {}):
                self._event(chair, "boot_resume_failed", f"{chair} was not resumed at boot: {skip[chair]}",
                            generation=self.generation(chair), why=skip[chair])
                self._tell_resume_failed(chair, skip[chair])
                out[chair] = {"error": skip[chair]}
                continue
            row = self.seating.last(chair) or {}
            if row.get("vacated") or row.get("stopping") or self.stopping(chair):
                # The durable row outranks the log (cxc2 F1 re-review): a daemon that died after writing `vacated` and
                # before logging occupant_vacated leaves the log at `spawn`, and its stopped chair must stay down.
                continue
            try:
                out[chair] = self.spawn(chair, origin, resume=True, by="room")
            except AdapterError as e:
                self._event(chair, "boot_resume_failed", f"{chair} was not resumed at boot: {e}",
                            generation=self.generation(chair), why=str(e))
                self._tell_resume_failed(chair, e)
                out[chair] = {"error": str(e)}
        return out

    def _tell_resume_failed(self, chair, why):
        """boot_resume_failed goes to the chair alone (_event), and a chair that did not come back reads nothing: cxc2
        was down 20 min after the 12:50Z restart and OC never saw room:39190 (cc10, oc g57 room:39970)."""
        self._tell_oc(chair, f"{chair} was not resumed at boot: {why}. An OC can use seat op=recover "
                             f"name={chair} generation={self.generation(chair)} action=fresh.",
                      "resume_failed_told")

    def tell_death(self, chair, sid, was):
        """A live death: the `detached` row goes to the dead chair alone. cxe1 died of a systemError at 20:49:24 and no
        chair was told (room:58442, 58446; oc note 59002). A boot never gets here: seating's _transition needs this
        daemon to have seen the session live, so a failed boot resume is told by _tell_resume_failed only."""
        self._tell_oc(chair, f"{chair} is gone: session {sid} was {was}. An OC can use seat op=recover "
                             f"name={chair} generation={self.generation(chair)} action=resume; use action=fresh "
                             "if resume fails or the thread itself is the fault.", "death_told")

    def _tell_oc(self, chair, text, event):
        """A say (a system row is nobody's mail) to the OC holders, never `chair` itself; with none left, the DESK
        holders, then the room's log. Never the owner (oc 214014)."""
        arc = self.room._arc(chair)
        db.record(self.room.log, self.room.store, frm="room", to=roomconfig.current().incident_to(arc, chair), kind="say",
                  arc=arc, body=text, meta={"event": event, "chair": chair})

    # ---- who is asking ---------------------------------------------------------------------------
    def principal(self, chair, token):
        """The principal a chair's credential is, None for no credential at all (403), or Stale (409): a token this
        chair once granted and no longer does is named, never an anonymous refusal."""
        g = self.chairs.verify(chair, token)
        if g:
            return self.principal_of(chair, g)
        old = self.chairs.revoked(chair, token)
        if old:
            current = self.generation(chair)            # 0: nobody holds the chair now, and the refusal says so
            shown = current or "none (the chair is empty)"
            self._event(chair, "stale_occupant_refused", f"{chair}: generation {old} was refused; current is {shown}",
                        generation=old, current=current)
            raise Stale(f"stale occupant: {chair} generation {old}; current {shown}")
        return None

    def principal_of(self, chair, g):
        # No seating record yet a live token: a chair from before seating, whose bare token is generation 1's.
        current = self.generation(chair) or 1
        if g == current:
            return Principal(chair, g, "current")
        for role in ("prev", "candidate"):
            ref = self.ref(chair, role)
            if ref is not None and ref.generation == g:
                return Principal(chair, g, role)
        self._event(chair, "stale_occupant_refused", f"{chair}: generation {g} was refused; current is {current}",
                    generation=g, current=current)
        raise Stale(f"stale occupant: {chair} generation {g}; current {current}")

    def lease_denies(self, principal, act):
        """None when `act` is the principal's to do; else the refusal the caller returns, already recorded."""
        if principal.role == "current":
            return None
        allowed = LEASE_TOOLS.get(principal.role, set())
        if act in allowed or (principal.role == "prev" and act in RECONCILE_TOOLS
                              and self.reconciling(principal.chair, principal.generation)):
            return None
        why = f"handoff lease denies {act}" if principal.role == "prev" else f"a candidate may not {act} before it is activated"
        self._event(principal.chair, "lease_denied", f"{principal.address}: {why}", generation=principal.generation,
                    role=principal.role, act=act)
        return why

    def guard(self, chair, generation, act):
        """For a vendor's own approval callback (Codex's): None when this occupant may go on to the ladder, else the
        deny verdict, already recorded. A stale generation is refused; a lease or a candidate that does not cover
        `act` is denied. It is the gate's fence for a caller that is not an HTTP request."""
        try:
            who = self.principal_of(chair, generation)
        except Stale as e:
            return {"decision": "deny", "rung": "stale", "reason": f"ROOM: {e}"}
        why = self.lease_denies(who, act)
        return {"decision": "deny", "rung": "lease", "reason": f"ROOM: {why}"} if why else None

    def say_allowed(self, principal, to, body=None):
        """A predecessor says only to the current chair or oc. A candidate says only its exact boot ack, only to `room`:
        anything else, a handoff ack to `<chair>.prev` before it is promoted included, is refused before it is recorded,
        never kept (oc#88, oc g41 room:27453, oc 28703). A bare chair (the room's own callers) is current."""
        role = getattr(principal, "role", "current")
        if role == "current":
            return True
        if role == "candidate":
            return set(to) <= {"room"} and self.candidate_ack_why(principal, body) is None
        escalation_to = "@" + role_table.with_behavior("receives_escalations")[0]
        return all(a in (principal.chair, "oc") or role_table.selector_address(a) == escalation_to for a in to)

    # ---- occupants: spawn, resume, handoff. Every transition is single-winner (cxc `_34`, oc `_354`) ------------
    def _chair(self, chair):
        """The chair's lifecycle lock. Every transition of its occupants (spawn, handoff start, activate, cancel,
        a timeout, a lease close) re-reads and CLAIMS the exact ref it acts on under this lock, so one contender
        wins and a stale one finds its ref gone and writes nothing."""
        with self._lock:
            return self._chair_locks.setdefault(chair, threading.RLock())

    def chair_lock(self, chair):
        """_chair's lock for the room's other services (the seat registry, feed, requests) that serialize with it."""
        return self._chair(chair)

    def _ad(self, chair, ref=None):
        """oc#264: the adapter an occupant runs on: its own when it started on another vendor or model than the chair's
        (a target candidate, the predecessor of a swap), else the chair's. `adapters[chair]` is the CURRENT generation's."""
        own = getattr(ref, "adapter", None)
        return own if own is not None else self.adapters.get(chair)

    @staticmethod
    def _kind(adapter):
        """What an adapter's handles are: its vendor and its host (a pane, a stream, an app-server)."""
        return getattr(adapter, "vendor", None), getattr(adapter, "host", None)

    def _release_adapter(self, chair, ref):
        """oc#264: `ref` has ended (a failed or cancelled candidate, a closed lease). The adapter built for it goes to the
        vendor's drop, unless the chair or another occupant still runs on it."""
        a, ref.adapter = getattr(ref, "adapter", None), None
        if a is None or self.drop_adapter is None:
            return
        with self._lock:
            used = a is self.adapters.get(chair) or any(r is not None and r is not ref and r.adapter is a
                                                        for r in (self._refs.get(chair) or {}).values())
        if not used:
            self.drop_adapter(chair, a)

    def _released(self, chair, ref, fn, *args):
        """Run a stop (`fn(*args)`) for `ref`, a closed lease or a candidate that will never be current; the adapter built
        for it goes once the stop has run, even if it raised."""
        try:
            return fn(*args)
        finally:
            self._release_adapter(chair, ref)

    def live(self, chair):
        """A live room occupant: approve.room_reachable and the migration preflight both ask this (occ D4)."""
        return self.ref(chair) is not None and self.state(chair) in LIVE

    def spawn(self, chair, origin, resume=False, window=None, by="jake", terminal=False, vacant_only=False,
              guard=None):
        """A plain spawn or resume through the cockpit. -> the echo. A resume keeps the generation; a fresh spawn
        takes the next one, stops the chair's current occupant, and revokes every older credential. Refused while a
        handoff's candidate is starting; an open lease is closed first, on the record. `terminal`: the owner's one-spawn
        diagnostic WT pane (oc#16 b2), passed to the adapter for this launch only and stored nowhere.
        oc#104: the chair's lock reserves the spawn (a Flight) and claims it, and is NOT held while the adapter starts
        the process: a Codex resume takes minutes, and a second resume queued behind it on the lock, then stopped what
        it had just started (room:45542/45548). Meanwhile another spawn or a handoff is a 409, a stop supersedes it, and
        so does a spawn once it is SPAWN_DEADLINE_S old. A superseded one stops what it started (_returned_late)."""
        a = self.adapters.get(chair)
        if a is None:
            raise AdapterError(f"{chair} has no adapter on this daemon", status=503)
        if self.relay_seated(chair):
            # Two readers of one name: the doorbell wakes the relay seat and the bridge moves the file on enqueue, so
            # whichever reads first takes the mail from the other. The relay seat undeclares, then its chair is seated.
            raise AdapterError(f"{chair} is still a declared relay seat on {self.room._arc(chair)}: it undeclares first, then "
                               "its room chair is seated", status=409)
        with self._chair(chair):
            if guard is not None:
                guard()
            if self.adapters.get(chair) is not a:
                # oc#50: the seat registry removes a seat under this same lock, so a spawn that looked first finds it gone
                raise AdapterError(f"{chair} is no longer a seat in the room", status=409)
            if vacant_only:
                why = self.vacancy(chair)
                if why:
                    raise AdapterError(f"{chair} is not vacant: {'; '.join(why)}", status=409)
            if self.stopping(chair):
                raise AdapterError(f"{chair}: its occupant is stopping; spawn once the stop is proven", status=409)
            busy = self._in_flight(chair)
            if busy:
                raise AdapterError(f"{chair}: {busy}", status=409)
            if self.ref(chair, "candidate") is not None:
                raise AdapterError(f"{chair}: a handoff's candidate is starting; cancel it first", status=409)
            if self.ref(chair, "prev") is not None:
                self.close_lease(chair, "replaced by a new spawn" if not resume else "resumed")
            row = self.seating.last(chair)
            sid = (row or {}).get("session_id") if resume else None
            if resume and not sid:
                raise AdapterError(f"{chair} has no earlier session to resume; spawn it", status=400)
            if resume and row.get("fresh_required"):
                raise AdapterError(f"{chair}: its vendor changed, so its earlier session is history and cannot resume; "
                                   "start fresh", status=409)
            if not resume:
                self._brake(chair)            # oc#80: before a token is minted or the current occupant is stopped
            g = generation_of(row) if resume else self._next_generation(chair)   # a resume has a row: checked above
            old = self.ref(chair)
            # The superseded session is archived only when ITS record says Codex made it: the adapter seated now says nothing about
            # the old session (a Claude chair re-seated as Codex), and a row written before the vendor was kept proves nothing.
            retired_codex = ((row or {}).get("session_id") if not resume and old is None
                             and getattr(a, "vendor", None) == "codex" and (row or {}).get("vendor") == "codex"
                             else None)
            replaced = None
            if old is not None and old.handle is not None:
                stopped = self._stop(chair, a, old, "replaced by a new spawn" if not resume else "resumed")
                if stopped.get("proven") is not True:
                    # R15: an occupant not proven stopped still holds its credential and its process. Nothing new is
                    # minted, reserved or launched beside it; the old ref and credential stay as they were.
                    raise AdapterError(f"{chair}: its current occupant, generation {old.generation}, was not proven stopped "
                                       f"({stopped}); nothing new was launched. Stop it, then {'resume' if resume else 'spawn'}",
                                       status=409)
                if not resume:                      # a resume goes on with the SAME thread: only a fresh replacement closes the old one
                    replaced = (old, stopped)
            # The generation this fresh spawn ends, for its temp root (P23-269 S2b): the one just proven stopped, else the one a plain
            # stop already vacated (the record is written only on proof). Closed below, once the replacement is recorded. Never on a resume.
            vacated = (row or {}).get("vacated")
            ended = None if resume else (replaced[0].generation if replaced else
                                         vacated.get("generation") if isinstance(vacated, dict) else None)
            token = self.chairs.mint(chair, g)
            # A fresh generation is a principal BEFORE its process is up: a Codex app-server authenticates to the room's
            # MCP during thread/start, inside a.spawn, and a generation that is neither current nor a candidate is a 409
            # stale occupant (cc1 room:9571, oc room:9583). So it is reserved as the candidate, as handoff reserves its
            # own (below), and the reservation never outlives this call: promoted on success, cleared on any failure.
            cand = None if resume else OccupantRef(chair, g, None, None, {}, role="candidate")
            if cand is not None:
                self._set(chair, "candidate", cand)
            flight = Flight(g, "resume" if resume else "spawn", self.clock(), cand)
            self._flights[chair] = flight
        if replaced is not None:                    # off the chair lock; archived whether or not the new launch comes up
            self._archive_retired_codex(chair, a, *replaced)
        try:
            echo, handle = a.spawn(SpawnRequest(chair, token, origin, resume=sid, generation=g, window=window,
                                                terminal=terminal))
        except Exception:
            with self._chair(chair):
                if self._flights.get(chair) is flight:  # superseded: whoever took it already cleared it
                    del self._flights[chair]
                    if cand is not None and self.ref(chair, "candidate") is cand:
                        self._set(chair, "candidate", None)
                    if not resume or vacant_only:      # a vacant_only resume's number is held by nothing live (oc#301)
                        self.chairs.revoke(chair, g)   # cxc `_37`: a spawn that never started leaves no credential
                    if not resume:                     # P37-1 #1: after the revoke, so a failed write cannot skip it
                        self.seating.update(chair, generation_high=g)    # burned: the retry takes the next number
            raise
        with self._chair(chair):
            # Claimed only if its Flight still stands and, for a fresh spawn, a cancel has not taken its candidate.
            mine = self._flights.get(chair) is flight and (cand is None or self.ref(chair, "candidate") is cand)
            if mine:
                del self._flights[chair]
                echo = dict(echo, generation=g, prev=None)
                try:
                    # Seal BEFORE the seating record: the bridge pass reads mail (enqueue, settle) OUTSIDE the chair
                    # lock, and its upkeep only try-locks it, never waiting, so a pass that sees this chair seated must
                    # already see its carry, or it reads the gap mail as history (cc2 `_163`). Never make that pass wait
                    # on this lock.
                    self._seal(chair, g)
                    # The spawn event lands before the seating record too (bridge.mail_floor reads the chair's first spawn
                    # for the session): a pass that sees the chair seated must already see it, or it falls back to the
                    # record's time and settles the mail the empty chair was owed as history (oc#221 f-r F1).
                    # Walk observation 1: the spawn itself, in the stream, before anything is delivered. `by: "jake"` is
                    # honest: this route takes the BROWSER token, and no MCP tool of a chair's can reach it. A boot resume
                    # is the room's own, so it says `by: "room"`.
                    self._event(chair, "spawn", f"{echo.get('action', 'spawn')} {chair}: {getattr(a, 'host', 'chair')} up, pid "
                                   f"{echo.get('pid')}, session {str(echo.get('session_id'))[:8]}, generation {g}",
                                action=echo.get("action", "spawn"), by=by, session_id=echo.get("session_id"),
                                pid=echo.get("pid"), rollout=echo.get("rollout"), generation=g,
                                vendor=getattr(a, "vendor", None),      # P37-7: agenthours bills the generation to this
                                **({"predecessor": old.generation} if old is not None and not resume else {}))
                    self.seating.record(echo)
                finally:
                    # The reservation ends once the record makes g current, or on any failure: never before the record,
                    # or the new process's MCP calls meet the same 409 in the gap.
                    if cand is not None and self.ref(chair, "candidate") is cand:
                        self._set(chair, "candidate", None)
                for other in self.chairs.generations(chair) - {g}:
                    self.chairs.revoke(chair, other)
                ref = OccupantRef(chair, g, echo.get("session_id"), handle, echo, since=self.clock())   # its boot clock
                if not resume and self.ignition:
                    self.arm(ref, self.ignition(chair, echo.get("workspace")), with_sop=True)
                elif resume and self.canon is not None:
                    self.arm(ref, f"ROOM: {chair} generation {g} is resumed.")    # oc#49: a resume gets a fresh packet
                self._set(chair, "current", ref)
        if not mine:
            self._returned_late(chair, a, flight, echo, handle)     # raises
        if ended is not None:
            self._end_root(chair, a, ended)       # the replacement is recorded: the old generation can no longer be resumed over its root
        if retired_codex and retired_codex != echo.get("session_id"):
            self.archive_terminal(chair, retired_codex, later=False)
        self.ignite(chair)                    # an app-server is idle at once; a pane waits for its first idle
        return echo

    def room_owned(self, chair):
        """True while the room owns this chair's mail by its own state, whatever the declarations file says. A candidate or
        a spawn in flight is a NEW admission and always owns. Otherwise a `started` or `aborted` migration is a handback
        in progress or done: the relay seat holds the name, and any ref still held is the old, stopping occupant (F1, F2);
        a new admission's record clears an old `aborted` (Seating.record). Else a current or prev occupant owns, and so does
        a chair that was once room-occupied (awaiting restart, or stopped: `vacated`) until an explicit handback, which
        is an ABORTED migration (the recorded relay seat only: migrate.relay_guard). `sealed` is written by _seal in the
        section that admits the first occupant, so it is durable admission evidence and a sealed chair stays the room's
        through stop and restart. Before the first admission the relay seat holds the name. Reads only, takes no lock:
        callers may hold the chair's lock or none."""
        if self.ref(chair, "candidate") is not None or chair in self._flights:
            return True
        row = self.seating.last(chair)
        if ((row or {}).get("migration") or {}).get("state") in ("started", "aborted"):
            return False
        if any(self.ref(chair, role) is not None for role in ("current", "prev")):
            return True
        return bool(row and (row.get("session_id") or row.get("generation")))

    def relay_seated(self, chair):
        """May this chair NOT be seated or served now, because a relay seat of its name is declared? A declaration is only
        a claim: it counts only while the room does not already own the chair (R1; a filename or a self-declared
        instance is no identity). Ownership is asked first: reading the declarations is the costly half."""
        return not self.room_owned(chair) and bool(self._relay_declared(chair))

    def _in_flight(self, chair):
        """Under the chair's lock: why a spawn in flight refuses the next spawn or handoff, or None. One that has been
        in flight SPAWN_DEADLINE_S is taken for dead and superseded instead, so a dead start never wedges the chair."""
        f = self._flights.get(chair)
        if f is None:
            return None
        age = self.clock() - f.since
        if age < SPAWN_DEADLINE_S:
            return f"a {f.action} of generation {f.generation} is in flight ({age:.0f}s); retry once it lands"
        self._abandon(chair, f, f"no answer in {SPAWN_DEADLINE_S}s")
        return None

    def _abandon(self, chair, flight, why):
        """Under the chair's lock: supersede a Flight. A fresh spawn's candidate and credential go now; what it started,
        if it ever returns, is stopped by its own call (_returned_late)."""
        del self._flights[chair]
        if flight.cand is not None:
            if self.ref(chair, "candidate") is flight.cand:
                self._set(chair, "candidate", None)
            self.chairs.revoke(chair, flight.generation)
        age = self.clock() - flight.since
        self._event(chair, "occupant_spawn_abandoned", f"{chair} generation {flight.generation}: its {flight.action}, "
                    f"in flight {age:.0f}s, was abandoned: {why}", generation=flight.generation, action=flight.action,
                    why=why, age=age, error=True)

    def _held(self, chair):
        """Under the chair's lock: the generations the chair holds now, its occupants' and a Flight's (occ room:46510:
        the sweep and a late return each built this by hand)."""
        held = {r.generation for role in ROLES if (r := self.ref(chair, role)) is not None}
        if chair in self._flights:              # oc#104: a start runs outside the lock
            held.add(self._flights[chair].generation)
        return held

    def _returned_late(self, chair, a, flight, echo, handle):
        """A start that returned after its Flight was superseded (a stop, a cancel, or a spawn past the deadline): what
        it started is stopped and the stop proven, its credential goes unless the chair's live occupant or a newer
        Flight holds that generation (a resume keeps its number), and its caller gets a 409."""
        ref = OccupantRef(chair, flight.generation, echo.get("session_id"), handle, echo, role="abandoned")
        out = self._stop(chair, a, ref, "abandoned while it started")
        self._archive_retired_codex(chair, a, ref, out)       # the guard skips a thread a newer resume holds
        with self._chair(chair):
            if self._flights.get(chair) is flight:
                del self._flights[chair]                # a cancel took its candidate and left the Flight
            if flight.generation not in self._held(chair):
                self.chairs.revoke(chair, flight.generation)
        stopped = "stopped" if out.get("proven") else f"NOT stopped ({out})"
        self._event(chair, "occupant_spawn_returned_late", f"{chair} generation {flight.generation}: its "
                    f"{flight.action} returned after it was abandoned; pid {echo.get('pid')} {stopped}",
                    generation=flight.generation,
                    action=flight.action, pid=echo.get("pid"), stop=out, error=True)
        raise AdapterError(f"{chair}: this {flight.action} was abandoned while it started; pid {echo.get('pid')} "
                           f"{stopped}", status=409)

    def _brake(self, chair):
        """oc#80 (oc g54 room:36440): a FRESH spawn of a chair whose vendor has a ceiling is refused (409) when a fresh
        sample of that vendor's long window is at or past it. Only spawn(resume=False) asks: a resume (Restore, the boot
        resume) and a handoff's candidate never do, and a running turn is never touched. A stale or missing sample allows
        the spawn out loud: an event each time, and one Desk line per vendor per stale episode, which a fresh sample ends."""
        c = roomconfig.current().chairs.get(chair)
        try:
            ceiling = brake.ceiling(c.vendor if c else None)
        except brake.BrakeConfigError as e:
            raise AdapterError(f"{chair} not spawned: {e}", status=500) from e
        if ceiling is None:
            return
        with self.room.store.lock:
            usage = self.room.store.usage
        v = brake.verdict(chair, c.vendor, ceiling, usage, self.clock())
        stale = v is not None and v["event"] == "brake_stale"
        with self._lock:
            first = stale and c.vendor not in self._stale_told
            if stale:
                self._stale_told.add(c.vendor)
            else:
                self._stale_told.discard(c.vendor)          # a fresh sample, refused or not, ends the episode
        if v is None:
            return
        self._event(chair, v["event"], v["text"], **v["meta"])
        if v["event"] == "brake_refused":
            raise AdapterError(v["text"], status=409)
        if first:
            db.record(self.room.log, self.room.store, frm="room", to=["jake"], kind="ask", arc=self.room._arc(chair),
                      body=f"- A1: {v['text']}", meta=dict(v["meta"], event="brake_stale_desk", chair=chair))

    def _seal(self, chair, g):
        """A migrating chair's first occupant SEALS the migration-owned set in the same locked section that makes it
        current (cxc `_44` S4): nothing can arrive between the set and the occupant becoming visible."""
        m = (self.seating.last(chair) or {}).get("migration") or {}
        if m.get("state") != "started":
            return
        sealed_at = self.clock()
        ids = bridge.seal(self.room.store, chair, m["carry_from"], sealed_at, lifetime=m.get("lifetime"))
        self.seating.update(chair, migration=dict(m, state="sealed", sealed_at=sealed_at, generation=g))
        self._event(chair, "carry_over", f"{chair}: migration {m['id'][:8]} sealed to generation {g}: {len(ids)} item(s) "
                    "carried over", migration_id=m["id"], generation=g, carry_from=m["carry_from"], sealed_at=sealed_at,
                    ids=list(ids), lifetime=m.get("lifetime"))

    def _sync_migration(self, chair, store):
        """The row follows the log: a sealed migration whose carry the bridge reports finished (its
        `carry_over_consumed`) is consumed, and the seat's chair is an ordinary chair again."""
        m = (self.seating.last(chair) or {}).get("migration") or {}
        if m.get("state") != "sealed" or bridge.carry_of(store, chair) is not None:
            return
        done = any((e.get("meta") or {}).get("migration_id") == m.get("id") for e in self.room.log.by_kind("carry_over_consumed"))
        if done:
            self.seating.update(chair, migration=dict(m, state="consumed"))

    def migrating(self, chair):
        return ((self.seating.last(chair) or {}).get("migration") or {}).get("state") in MIGRATING

    # ---- releasing an occupant: claimed, then proven (cxc2 F1 on the stop route) ------------------------------
    # A chair is never marked vacant on the strength of a stop that has not happened. Under the chair's lock the stop is
    # CLAIMED: the credential is revoked and the seating row says `stopping`, while the ref stays current, so the exact
    # recorded handle stays reachable for stop_all, a retry, or the next boot. No spawn, handoff or delivery goes over
    # a stopping occupant. Off the lock the adapter's own stop runs. Only its proof commits `vacated`; a stop that did
    # not prove itself leaves the occupant current with a visible `stop_failed`, to be tried again.
    # Both callers take this path, the cockpit's stop and a migration's abort (oc _822 L4: an aborted migration's chair
    # stays down across a restart too, because nobody is in it).

    def _begin_stop(self, chair, cur, why, how, resume=None):
        # Revoke first, with a receipt (oc#23): nothing acts while the stop runs, and a stop that fails gives back
        # exactly what it took. Seating names the receipt; if that write fails there is no stop, so undo it at once.
        cur.claim = self.chairs.claim_stop(chair, cur.generation)
        cur.stopping = True
        try:
            self.seating.update(chair, stopping={"generation": cur.generation, "at": self.clock(), "why": why,
                                                 "how": how, "claim": cur.claim,
                                                 **({} if resume is None else {"resume": resume})}, stop_failed=None)
        except Exception:
            self.chairs.restore_claim(cur.claim, chair, cur.generation)
            cur.stopping, cur.claim = False, None
            raise
        self._event(chair, "occupant_stopping", f"{chair} generation {cur.generation} stopping: {why}",
                    generation=cur.generation, why=why, how=how)

    def _finish_stop(self, chair, a, cur, why, how, gone=False, resume=None, epoch=None):
        if gone:
            out = {"stopped": cur.generation, "gone_by_pid": cur.echo.get("pid"), "proven": True}   # proven gone: nothing to stop
        elif cur.handle is not None:
            out = self._stop(chair, a, cur, why)
        else:
            out = {"stopped": cur.generation, "no_handle": True, "proven": True}   # nothing was running to stop
        proven = isinstance(out, dict) and out.get("proven") is True   # anything else reads as NOT proven
        with self._chair(chair):
            if self.ref(chair) is not cur:
                return out                              # nothing can replace it while it is stopping; say nothing then
            if how == IDLE_STOP:
                intent = (self.seating.last(chair) or {}).get("stopping") or {}
                resume = bool(resume and intent.get("resume") is True and self.stop_epoch(chair) == epoch)
            # The record first, the receipt last, both ways: a crash between them leaves a receipt with no claimed row,
            # which restore() settles by the row (vacated: the revocation stands; still current: roll it back).
            if proven:
                self._set(chair, "current", None)
                self.seating.update(chair, stopping=None, stop_failed=None,
                                    vacated={"generation": cur.generation, "at": self.clock(), "why": why, "how": how,
                                             # `epoch`: the stop epoch when the release began; a Stop that moved it while the chair lock was
                                             # dropped is the person's word, and is not published over as a resume
                                             **({} if resume is None else {"resume": resume and self.stop_epoch(chair) == epoch})})
                self.chairs.finish_claim(cur.claim, chair, cur.generation)     # the revocation stands
                self._event(chair, "occupant_vacated", f"{chair} generation {cur.generation} vacated: {why}",
                            generation=cur.generation, why=why, how=how, result=out)
            else:
                cur.stopping = False
                self.seating.update(chair, stopping=None, stop_failed={"generation": cur.generation, "at": self.clock(),
                                                                       "why": why, "how": how, "result": out})
                # Still this occupant (checked above, under the lock): its own credential comes back, nothing else.
                self.chairs.restore_claim(cur.claim, chair, cur.generation)
                cur.claim = None
                self._event(chair, "occupant_stop_failed", f"{chair} generation {cur.generation} NOT stopped: {out}",
                            generation=cur.generation, why=why, how=how, result=out)
        if proven and not (how == IDLE_STOP and resume):
            self._archive_retired_codex(chair, a, cur, out)
        return out

    def idle_vacancy(self, chair):
        """An automatic, proven stop whose saved session may still be resumed; never a manual stop or dead-recovery hole."""
        row = self.seating.last(chair) or {}
        vacated = row.get("vacated") or {}
        return bool(vacated.get("how") == IDLE_STOP and vacated.get("resume") is True
                    and vacated.get("generation") == generation_of(row) and row.get("session_id")
                    and not row.get("fresh_required") and not self.vacancy(chair))

    def suspend_idle(self, chair, generation, guard):
        """The idle policy's internal stop. Its eligibility is rechecked at the claim, under the generation lock."""
        with self.current_ref(chair, generation, "suspend idle") as cur:
            guard()
            a = self._ad(chair, cur)
            if (cur.stopping or not cur.session_id or cur.handle is None or self.launching(chair)
                    or self.migrating(chair) or self.ref(chair, "candidate") or self.ref(chair, "prev")
                    or self.pending(chair) or cur.booting is not None or cur.submit_check is not None
                    or cur.wake_check is not None or self.state(chair) != "idle"
                    or (self.approvals and self.approvals.outstanding(chair))):
                raise Refused(f"{chair} is no longer eligible for an idle suspension")
            epoch = self.stop_epoch(chair)
            self._begin_stop(chair, cur, "idle seat timeout", IDLE_STOP, resume=True)
        self.stopper(lambda: self._finish_stop(chair, a, cur, "idle seat timeout", IDLE_STOP, resume=True, epoch=epoch))
        return {"stopping": generation, "how": IDLE_STOP}

    def stop_epoch(self, chair):
        """P23-235: how many explicit stops have reached this chair: a stop naming its own generation (a stale or mistyped one
        never counts), or a migration's abort of its occupant. A caller that saw it move knows someone chose to take the chair
        down since it last looked. A recover, an abandoned spawn and a failed start never move it, so a self-heal's own act
        cannot cancel itself. Read without a lock: an int."""
        return self._stops.get(chair, 0)

    def vacate(self, chair, why):
        """Stop the chair's current occupant and revoke its credential (a migration's abort). The chair reads vacant once
        the stop proves itself. -> {vacated: generation} or None when nobody holds it."""
        a = self.adapters.get(chair)
        with self._chair(chair):
            cur = self.ref(chair)
            if cur is None:
                return None
            self._stops[chair] = self.stop_epoch(chair) + 1
            if cur.stopping:
                return {"vacated": cur.generation}      # already on its way down
            self._begin_stop(chair, cur, why, "migration abort")
        self.stopper(lambda: self._finish_stop(chair, a, cur, why, "migration abort"))
        return {"vacated": cur.generation}

    @contextlib.contextmanager
    def current_ref(self, chair, generation, act):
        """The chair's current occupant, ONLY if it is the generation the caller named, with the chair lock HELD for the
        whole block, so nothing can replace it between the check and the act (occ W1). The one "still the same chair"
        check for every act a click aims at one occupant: interrupt, stop and keys. A click during a handoff is refused,
        never landed on the successor.
            with occ.current_ref(chair, generation, "interrupt") as cur: ...
        Raises BadGeneration (not an integer), Refused (no occupant) or Stale (another generation holds the chair)."""
        if type(generation) is not int:
            raise BadGeneration(f"generation must be an integer, got {generation!r}")
        with self._chair(chair):
            cur = self.ref(chair)
            if cur is None:
                raise Refused(f"{chair} has no occupant to {act}")
            if cur.generation != generation:
                raise Stale(f"{chair} is at generation {cur.generation}, not {generation}: nothing sent, so no {act} "
                            f"lands on another occupant")
            yield cur

    def interrupt(self, chair, generation, by="jake"):
        """`POST /api/chair/interrupt` (oc room:5088): stop the chair's CURRENT TURN, not its process. Only the
        generation named (Stale otherwise, so a click never lands on a successor), through the chair's own adapter (a
        Claude pane: Esc through the shim; a Codex app-server: turn/interrupt), under the chair lock (current_ref). The
        occupant stays seated. -> the adapter's echo and the `interrupted` event naming who stopped it."""
        a = self.adapters.get(chair)
        with self.current_ref(chair, generation, "interrupt") as cur:
            if a is None or cur.stopping or cur.handle is None:
                raise Refused(f"{chair} generation {generation} has no live pane or thread to interrupt")
            echo = a.interrupt(cur.handle)
        ev = self._event(chair, "interrupted", f"{by} stopped {chair}'s turn (generation {generation})",
                         generation=generation, by=by)
        return {"chair": chair, "generation": generation, "echo": echo, "event": ev["id"]}

    def stop(self, chair, generation, why="stopped from the cockpit", idle_only=False, protect_handoff=False,
             exact_current=False, guard=None):
        """`POST /api/chair/stop` (oc _801): release a chair, the room's side of the owner closing a VS Code seat. Only the
        generation the caller named, and only the process the room recorded for it (the adapter's own stop: a Claude
        pane by its (pid, created), a Codex app-server's thread); never a name or a command-line match (§0.5).
        -> {"stopping": generation}. Refused (409) with the occupant untouched when the chair is empty, already
        stopping, has no recorded process to stop, has a handoff open, or `generation` is not the current one (Stale),
        so a click can never stop a successor. A failed stop leaves it current and `stop_failed`: stop it again.
        A spawn in flight never refuses a stop (oc g63 room:45789): naming its generation or the current one supersedes
        it, and the current occupant, if any, is stopped as ever; the stop button is what the owner reaches for on a chair
        hung on a spawn, and waiting out SPAWN_DEADLINE_S would rebuild that wedge."""
        a = self.adapters.get(chair)
        with self._chair(chair):
            if guard is not None:
                guard()
            flight = self._flights.get(chair)
            own = (self.generation(chair),) + ((flight.generation,) if flight is not None else ())
            if type(generation) is int and generation in own:
                self._stops[chair] = self.stop_epoch(chair) + 1   # a stop naming this chair's own generation, even one then refused
                stopping = (self.seating.last(chair) or {}).get("stopping")
                if isinstance(stopping, dict) and stopping.get("how") == IDLE_STOP:
                    self.seating.update(chair, stopping=dict(stopping, resume=False))
                vacated = (self.seating.last(chair) or {}).get("vacated")
                if isinstance(vacated, dict) and vacated.get("resume") is True:     # the epoch is memory: the stop must outlive a restart
                    self.seating.update(chair, vacated=dict(vacated, resume=False))
                    if vacated.get("how") == IDLE_STOP and self.ref(chair) is None and flight is None:
                        return {"stopping": generation, "already_stopped": True}
            if exact_current:
                if type(generation) is not int:
                    raise BadGeneration(f"generation must be an integer, got {generation!r}")
                current = self.ref(chair)
                if current is not None and current.generation != generation:
                    raise Stale(f"{chair} is at generation {current.generation}, not {generation}: nothing stopped")
                if current is None:
                    if flight is None:
                        raise Refused(f"{chair} has no occupant or spawn in flight to stop")
                    if flight.generation != generation:
                        raise Stale(f"{chair} has a spawn in flight at generation {flight.generation}, not "
                                    f"{generation}: nothing stopped")
            if protect_handoff:
                candidate = self.ref(chair, "candidate")
                if self.ref(chair, "prev") is not None or (candidate is not None and
                                                            (flight is None or candidate is not flight.cand)):
                    raise Refused(f"{chair} has a handoff open: cancel it first")
            if idle_only:
                if flight is not None:
                    raise Refused(f"{chair}: a {flight.action} of generation {flight.generation} is in flight")
                with self.current_ref(chair, generation, "stop") as current:
                    state = a.state(current.handle) if a is not None and current.handle is not None else "gone"
                    outstanding = self.approvals.outstanding(chair) if self.approvals else 0
                    if state != "idle" or outstanding:
                        raise Refused(f"{chair} generation {generation} is {state} with {outstanding} approval(s) "
                                      "outstanding; use force to stop it")
            if flight is not None and generation in (flight.generation, self.generation(chair)):
                self._abandon(chair, flight, why)
                cur = self.ref(chair)
                if cur is None or cur.stopping:
                    self.chairs.revoke(chair, flight.generation)    # a resume's number: nothing live holds it now
                    return {"stopping": flight.generation, "abandoned": flight.generation}
                self._begin_stop(chair, cur, why, "stop")          # a missing handle is proven stopped (_finish_stop)
            else:
                flight = None
                with self.current_ref(chair, generation, "stop") as cur:
                    if cur.stopping:
                        raise Refused(f"{chair} generation {generation} is already stopping")
                    if cur.handle is None:
                        raise Refused(f"{chair} generation {generation} has no recorded process the room can stop: "
                                      "stop it by hand")
                    if self.ref(chair, "candidate") is not None or self.ref(chair, "prev") is not None:
                        raise Refused(f"{chair} has a handoff open: cancel it first")
                    self._begin_stop(chair, cur, why, "stop")
        self.stopper(lambda: self._finish_stop(chair, a, cur, why, "stop"))
        return {"stopping": cur.generation, **({"abandoned": flight.generation} if flight else {})}

    def stopping(self, chair):
        cur = self.ref(chair)
        return bool(cur and cur.stopping)

    def launching(self, chair):
        """Whether a spawn or resume of this chair is in flight (its Flight stands)."""
        return chair in self._flights

    # ---- recovering a dead seat (oc#218) ------------------------------------------------------------------------------
    # A seat is released as dead only on PROOF its process is gone, never on silence, a busy or detached state, an
    # unreadable roster, or a name or pid scan. The proof is one of two things: a handle whose recorded process has
    # exited (the adapter's `exited`), or, for a Codex chair the boot left with no handle, a boot sweep on record that
    # read its ledger and left no app-server of that chair running. Then the stop receipt runs as any stop does.

    def dead_proof(self, chair, cur):
        """-> (True, how) when `cur`'s process is proven gone, else (False, why not)."""
        a = self.adapters.get(chair)
        who = f"{chair} generation {cur.generation}"
        if cur.handle is None:
            if getattr(a, "resumes_at_boot", False) is not True:
                return False, f"{who} has no recorded process, and only a Codex chair's absence can be proven (boot sweep)"
            if self._sweep is False:
                return False, f"{who}: no boot sweep of the app-server ledger is on record"
            if self._sweep is None:
                return False, f"{who}: the boot sweep could not read the app-server ledger"
            # The boot's "NOT stopped" is a moment's observation (a process still tearing down at its 5 s wait): re-read it
            # now, read-only. Only a proven absence clears a row; live or unreadable stays blocked.
            open_ = [r for r in self._sweep if r.get("chair") == chair and str(r.get("result")).startswith("NOT")
                     and room_stop.identity_state(r.get("pid"), r.get("created")) not in ("gone", "reused")]
            if open_:
                return False, f"{who}: app-server pid {open_[0].get('pid')} is still running ({open_[0].get('result')})"
            return True, "the boot sweep left no app-server of it running"
        exited = getattr(a, "exited", None)
        if exited is None:
            return False, f"{chair}'s adapter cannot prove a process exited"
        try:
            gone = exited(cur.handle)
        except Exception as e:          # noqa: BLE001 — an unreadable proof is no proof, said by name
            return False, f"{who}: its process could not be checked ({type(e).__name__}: {e})"
        if gone is True:
            return True, "its recorded process has exited"
        if self._stream_pid_gone(chair, cur):
            return True, f"its stream process (pid {cur.echo['pid']}) is gone"
        return False, f"{who}: its process is still running"

    def _stream_pid_gone(self, chair, cur):
        """True only for an occupant whose row says nothing a pane adapter can prove (a stream chair's row: a bare pid, no `runtime`)
        and whose STREAM origin the room's own log affirms: the newest spawn event for this chair and generation says "<action>
        <chair>: stream up, pid <pid>," with that very pid. The newest is chosen first and only then matched, so an older stream
        event can never stand in for a newer pane one. The pid then has to be NOT FOUND or exited (room_stop.pid_state); a live,
        reused or unreadable pid, a missing or evicted event, another host and a legacy pane row (its pid is a shim, its child may
        outlive it) are all not proof. Called under the chair's lock on the current occupant."""
        echo = cur.echo if isinstance(cur.echo, dict) else {}
        pid = echo.get("pid")
        if cur is not self.ref(chair) or not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0 or echo.get("runtime"):
            return False
        mine = [e for e in self.room.store.bucket(("event", "spawn"))
                if (e.get("meta") or {}).get("chair") == chair and (e.get("meta") or {}).get("generation") == cur.generation]
        if not mine:
            return False
        newest = max(mine, key=lambda e: e.get("seq") or 0)
        meta = newest.get("meta") or {}
        if meta.get("pid") != pid or not str(newest.get("body")).startswith(f"{meta.get('action')} {chair}: stream up, pid {pid},"):
            return False
        return room_stop.pid_state(pid) == "gone"

    def _recover_refusal(self, chair, cur, settle=False):
        """Under the chair's lock: why `cur` may not be released as dead, or None. `settle`: a Flight past SPAWN_DEADLINE_S is
        abandoned first (a mutation); a read-only caller leaves it and does not count it."""
        flight = self._flights.get(chair)
        if flight is not None:
            age = self.clock() - flight.since
            if age < SPAWN_DEADLINE_S:
                return f"a {flight.action} of generation {flight.generation} is in flight ({age:.0f}s); retry once it lands"
            if settle:
                self._abandon(chair, flight, f"no answer in {SPAWN_DEADLINE_S}s")
        if self.ref(chair, "candidate") is not None or self.ref(chair, "prev") is not None:
            return f"{chair} has a handoff open: cancel it first"
        if self.migrating(chair):
            return f"{chair} is migrating"
        if cur.stopping or any(r.get("chair") == chair for r in self.chairs.claims().values()):
            return f"a stop of {chair} generation {cur.generation} is already claimed"
        ok, why = self.dead_proof(chair, cur)
        return None if ok else why

    def recovery(self, chair):
        """What may be done for this chair's occupant if it is dead, read-only, the ONE predicate the roster and recover_dead
        share. -> {generation, resume, fresh, blocked}: `blocked` names why neither verb is offered. Never waits on the
        chair's lock (a spawn can hold it ~15 s): a chair mid-transition reads blocked."""
        lock = self._chair(chair)
        if not lock.acquire(blocking=False):
            return {"generation": None, "resume": False, "fresh": False, "blocked": f"{chair} is changing; refresh"}
        try:
            cur = self.ref(chair)
            if cur is None:
                return {"generation": None, "resume": False, "fresh": False, "blocked": f"{chair} has no occupant"}
            why = self._recover_refusal(chair, cur)
            return {"generation": cur.generation, "resume": why is None and bool(cur.session_id), "fresh": why is None,
                    "blocked": why}
        finally:
            lock.release()

    def seat_state(self, chair):
        """One read-only classification of a chair's seat under the same nonblocking guard `recovery` uses (orch#137). -> "vacant"
        (`vacancy` lists nothing), "dead" (`_recover_refusal` finds the occupant's process proven gone), "up" (the adapter's `state`
        is a LIVE word, the vendor's cached word included: a live-looking word, not a process check), or None: unknown, a chair
        mid-transition, an empty, dead or unreadable state word, or any other block. Only "up" is evidence that a seat came back;
        None is never an answer either way. Named residual: a stale cached live word can end an episode early, and the next
        dead proof re-alarms, so the cost is a duplicate alarm, never a missed one."""
        lock = self._chair(chair)
        if not lock.acquire(blocking=False):
            return None
        try:
            if not self.vacancy(chair):
                return "vacant"
            cur = self.ref(chair)
            if cur is None:
                return None
            if self._recover_refusal(chair, cur) is None:
                return "dead"
            try:                        # the adapter's own word, the one a wake is judged on: a live pane or app-server says so
                return "up" if self.state(chair) in LIVE else None
            except Exception:           # noqa: BLE001 — an unreadable seat is no evidence of anything
                return None
        finally:
            lock.release()

    def own_vacancy(self, chair):
        """True only for a seat a RESUME recovery left empty: the durable row's vacated.how is "recover dead" and vacated.resume is True
        (a fresh recover and an explicit stop leave it False, and an older row without the key never refills; the row outlives a
        restart, and the next spawn replaces it. A migration abort over a vacant row writes nothing to it: the stale-row residual,
        deferred), its saved session still resumes (no fresh_required), no
        occupant or spawn in flight, and the boot's app-server sweep ran, was readable and left no live app-server of this chair (the
        same identity re-read dead_proof makes: a sweep not run or unreadable, or one still running, is no go)."""
        row = self.seating.last(chair) or {}
        vacated = row.get("vacated")
        if (not isinstance(vacated, dict) or vacated.get("how") != "recover dead" or vacated.get("resume") is not True
                or row.get("fresh_required") or self.vacancy(chair)):
            return False
        if self._sweep is False or self._sweep is None:
            return False
        return not any(r.get("chair") == chair and str(r.get("result")).startswith("NOT")
                       and room_stop.identity_state(r.get("pid"), r.get("created")) not in ("gone", "reused") for r in self._sweep)

    def recover_dead(self, chair, generation, resume=False, guard=None):
        """Release a dead occupant of exactly `generation`, on proof (dead_proof), through the stop receipt: its credential
        is revoked, `stopping` then `vacated` (why "process gone") and the chair is vacant for a vacant_only start. The stop
        is finished HERE, not on the stopper thread, so a spawn right after finds the chair vacant. Raises BadGeneration,
        Stale or Refused (409, the occupant untouched, the reason the proof's own). `resume`: refused unless it has a session
        to resume, before anything is vacated. -> {"recovered": generation}."""
        a = self.adapters.get(chair)
        with self.current_ref(chair, generation, "recover") as cur:
            if guard is not None:
                guard()                  # the caller's authority, re-checked under the chair lock before anything is vacated
            why = self._recover_refusal(chair, cur, settle=True)
            if why is None and resume and not cur.session_id:
                why = f"{chair} generation {generation} has no session to resume"
            if why is not None:
                raise Refused(why)
            # An ex-stream occupant under a pane adapter holds a legacy handle the adapter can neither read nor stop; its process is
            # proven gone by the room's own stream record, so THIS stop skips adapter.stop. No handle is changed.
            gone = cur.handle is not None and getattr(a, "host", None) != "stream" and self._stream_pid_gone(chair, cur)
            epoch = self.stop_epoch(chair)
            self._begin_stop(chair, cur, "process gone", "recover dead")
        out = self._finish_stop(chair, a, cur, "process gone", "recover dead", gone=gone, resume=resume, epoch=epoch)
        if not (isinstance(out, dict) and out.get("proven") is True):
            raise Refused(f"{chair} generation {generation}: the release did not prove ({out}); it is current again")
        return {"recovered": generation}

    def recover(self, chair, generation, action, origin, by="jake", guard=None):
        """The owner's Resume or Start fresh for a dead seat, and OC's `seat recover`: recover_dead, then the start. `resume` is
        the same session on the same generation; `fresh` the next generation. A start that then fails leaves the chair
        VACANT and says so: it never falls back to the other verb. -> the spawn's echo."""
        if action not in ("fresh", "resume"):
            raise Refused(f"recover action must be fresh or resume, got {action!r}")
        self.recover_dead(chair, generation, resume=action == "resume", guard=guard)
        return self.spawn(chair, origin, resume=action == "resume", by=by, vacant_only=True, guard=guard)

    def vacancy(self, chair):
        """Why this chair is NOT vacant, one reason each; [] when it is. The seat registry removes only a vacant seat
        (oc#50), and asks under the chair's lock: no occupant, candidate or predecessor (a pending ignition or boot is on
        one), no live credential, no open stop receipt and no migration."""
        why = [f"it has a {role} occupant" for role in ROLES if self.ref(chair, role) is not None]
        if chair in self._flights:
            why.append("a spawn of it is in flight")
        if self.chairs.generations(chair):
            why.append("a credential of it is live")
        if any(r.get("chair") == chair for r in self.chairs.claims().values()):
            why.append("a stop of it is not settled")
        if self.migrating(chair):
            why.append("it is migrating")
        return why

    def revoke_stale(self, chair):
        """A chair nobody holds (no occupant, candidate or predecessor, no spawn in flight, no open stop receipt) has no use
        for a credential: revoke every generation left live and say so. A retired seat whose credential outlived its
        chair otherwise read "a credential of it is live" and could never be removed. -> the generations revoked."""
        if (any(self.ref(chair, role) is not None for role in ROLES) or chair in self._flights
                or any(r.get("chair") == chair for r in self.chairs.claims().values())):
            return []
        gone = self.chairs.revoke_all(chair)
        if gone:
            self._event(chair, "occupant_credential_revoked", f"{chair}: no occupant, so its live credential, generation "
                        f"{', '.join(map(str, gone))}, is revoked", generations=gone)
        return gone

    def handoff(self, chair, origin, doc, busy_ok=False, target=None, wanted=None, target_by=None):
        """Start a warm handoff. -> the candidate's echo. Refused (409) with the predecessor current when the
        document is missing, the chair is busy or has an approval outstanding (unless `busy_ok`: an OC's candidate boots
        while its predecessor works, and is promoted only when it is idle, oc#181), a handoff or lease is already open, or
        the occupant predates generations. The candidate slot is RESERVED under the chair's lock before the slow
        spawn, so two starts can never both run; the spawn itself runs outside the lock.
        `doc` is a request's snapshot record {path, sha256, bytes, request} (requests.Requests, oc#45: the document is
        never re-read here), or a path, which is snapshotted once from the chair's own workspace.
        `wanted()` is asked under the chair's lock just before the candidate is reserved: False (the request was cancelled
        in the gap since it was marked starting) refuses, so a cancelled request never spawns."""
        a = self.adapters.get(chair)
        with self._chair(chair):
            cur = self.ref(chair)
            if a is None or cur is None or a.state(cur.handle) in (None, "gone"):
                raise self._refuse(chair, "no live occupant to hand off")
            if cur.stopping:
                raise self._refuse(chair, "its occupant is stopping")
            busy = self._in_flight(chair)
            if busy:
                raise self._refuse(chair, busy)
            if self.ref(chair, "prev") is not None or self.ref(chair, "candidate") is not None:
                raise self._refuse(chair, "a handoff is already open on this chair")
            if wanted is not None and not wanted():
                raise self._refuse(chair, "the request was cancelled before its candidate was reserved")
            if isinstance(cur.handle, dict) and cur.handle.get("generation") is None:
                raise self._refuse(chair, "legacy occupant: it predates generations, so the room cannot stop it; "
                                          "respawn first")
            record = dict(doc) if isinstance(doc, dict) else self._document(chair, doc)
            state = a.state(cur.handle)
            outstanding = self.approvals.outstanding(chair) if self.approvals else 0
            if (state != "idle" or outstanding) and not busy_ok:
                raise self._refuse(chair, f"handoff busy: {chair} is {state} with {outstanding} approval(s) "
                                          "outstanding; retry")
            built = None
            if target is not None:          # oc#264: the candidate runs on its own adapter; the registry changes only at promotion
                try:
                    built = self.build_adapter(chair, target)
                except Exception as e:      # noqa: BLE001 — refused by name, the predecessor stays current
                    raise self._refuse(chair, f"target {target.get('vendor')} could not be built: {type(e).__name__}: {e}") from None
            g = self._next_generation(chair)
            self.seating.update(chair, generation_high=g)        # burned if it fails: generations only move up
            token = self.chairs.mint(chair, g)
            cand = OccupantRef(chair, g, None, None, {}, role="candidate", doc=record, adapter=built, launch=target,
                               target_by=target_by)
            self._set(chair, "candidate", cand)
            predecessor = cur.generation
        try:
            echo, handle = (built or a).spawn(SpawnRequest(chair, token, origin, generation=g))
        except Exception as e:          # noqa: BLE001 — as spawn() does: any failure frees the slot, then re-raises as it came
            reason = e.detail if isinstance(e, AdapterError) else f"{type(e).__name__}: {e}"
            with self._chair(chair):
                claimed = self.ref(chair, "candidate") is cand     # a cancel that won already wrote the record
                if claimed:
                    self._set(chair, "candidate", None)
                    self._release_adapter(chair, cand)
                    self.chairs.revoke(chair, g)
                    self._event(chair, "occupant_candidate_failed", f"{chair} generation {g} failed to start: "
                                f"{reason}", generation=g, why=reason)
            raise
        with self._chair(chair):
            claimed = self.ref(chair, "candidate") is cand      # a cancel while it started leaves it unclaimed
            if claimed:
                cand.session_id, cand.handle, cand.echo = echo.get("session_id"), handle, dict(echo, generation=g)
                cand.since = self.clock()          # HANDOFF_START_S counts from the process being up, on the room's clock
                if self.ignition:
                    # A request's successor acks by citing the sha to its predecessor (oc#45). That ack goes AFTER the boot
                    # ack: `<chair>.prev` exists only once the boot ack promotes it (oc#88), and (oc#181) a promotion can
                    # wait for a busy predecessor. So the first turn ends at the boot ack, and the read-and-ack step is
                    # kept on the ref and typed once the candidate is current (_activate_locked). arm() composes the rest.
                    cand.after_boot = (f"You are current. Read your handoff document {record['path']} and say to "
                                       f"{chair}.prev citing sha256 {record['sha256'][:16]}. That is your handoff ack."
                                       if record.get("request") else
                                       f"You are current. Read your handoff document {record['path']}.")
                    if record.get("oc_exchange"):
                        cand.after_boot += (" After this sha ack, answer your predecessor's 1-2 state questions from the "
                                            "handoff and room log. Ask it any questions you need to keep orchestrating "
                                            "consistently, or explicitly say you have none. Read its confirmations/"
                                            "corrections. You are current and keep orchestrating during the exchange. "
                                            "If the room reports the predecessor unavailable, proceed from the handoff "
                                            "and log.")
                    self.arm(cand, self.ignition(chair, echo.get("workspace")) +
                             f" You succeed generation {predecessor}; its handoff document is "
                             f"{record['path']} (sha256 {record['sha256'][:16]}).",
                             after_boot_text="Then end your turn: the room types your next step once you are current.",
                             with_sop=True)
                self._event(chair, "occupant_candidate", f"{chair} generation {g} is the candidate for generation "
                            f"{predecessor}; handoff document {record['path']}", generation=g, predecessor=predecessor,
                            doc=record["path"], sha256=record["sha256"], session_id=cand.session_id,
                            rollout=echo.get("rollout"), request=record.get("request"))
        if not claimed:
            stale = OccupantRef(chair, g, echo.get("session_id"), handle, echo, role="candidate", adapter=built)
            self.stopper(lambda: self._stop_failed(chair, built or a, stale, "cancelled while it started"))
            raise self._refuse(chair, f"generation {g} was cancelled while it started")
        self._advance(chair)
        return cand.echo

    def _document(self, chair, doc):
        """The predecessor's handoff document: an existing file inside the chair's own workspace (oc `_336`)."""
        ws = resolve.real(self.seating.workspace(chair))
        if not isinstance(doc, str) or not doc.strip():
            raise self._refuse(chair, "handoff document missing: no path given")
        path = resolve.real(doc if os.path.isabs(doc) else os.path.join(ws, doc))
        if not resolve.inside(path, ws):
            raise self._refuse(chair, f"handoff document must be in {chair}'s own workspace, not {path}")
        try:
            snap = snapshot_doc(path, config.HANDOFF_DOC_CAP)
        except SnapshotError as e:
            raise self._refuse(chair, f"handoff {e}") from None
        return {"path": snap["path"], "sha256": snap["sha256"], "bytes": snap["size"]}

    def _refuse(self, chair, why):
        self._event(chair, "handoff_refused", f"{chair}: {why}", why=why)
        return Refused(why)

    def _advance(self, chair, blocking=True):
        """A candidate that is ready is IGNITED and stays a candidate: the predecessor keeps full authority, and only the
        candidate's own authenticated boot ack promotes it (boot_ack; oc#88, oc g41 room:26739). A key-write echo is never
        a cutover. With no canon wired there is no ack to wait for, so it is promoted once its ignition is out. One that
        exits, is not idle within HANDOFF_START_S of starting, or is idle with canon wired and nothing armed (its
        manifest did not build, so no ack can ever come), has failed, and the predecessor stays current (Fable F2).
        Called at handoff and on every bridge pass (which does not wait on a busy chair)."""
        lock = self._chair(chair)
        if not lock.acquire(blocking=blocking):
            return
        ready, failed = None, None
        try:
            cand = self.ref(chair, "candidate")
            a = self._ad(chair, cand)
            if cand is None or a is None or cand.handle is None:        # none, or still reserved and starting
                return
            state = a.state(cand.handle)
            # A candidate that acked and waits for its busy predecessor (promote_ready) has nothing armed and is not unarmed.
            unarmed = (self.canon is not None and cand.booting is None and not cand.pending_ignition
                       and not cand.promote_ready)
            if state == "gone" or unarmed or (cand.ready_at is None and state != "idle"
                                              and self.clock() - cand.since > HANDOFF_START_S):
                why = ("its process exited" if state == "gone" else "its canon manifest did not build" if unarmed
                       else f"not idle within {HANDOFF_START_S}s ({state})")
                self._fail_candidate(chair, cand, why)
                failed = cand
            elif state == "idle" and (cand.pending_ignition or cand.booting is None):
                cand.ready_at = cand.ready_at or self.clock()
                ready = cand
        finally:
            lock.release()
        if ready is not None and ready.pending_ignition:
            try:
                self.ignite(chair, "candidate")
            except Exception as e:             # noqa: BLE001 — ignite put the text back; the next pass tries again
                why = f"{type(e).__name__}: {e}"
                if why != ready.ignite_error:      # each distinct failure once, not once per 2 s pass
                    ready.ignite_error = why
                    self._event(chair, "ignition_failed", f"{chair} generation {ready.generation}: its ignition did not "
                                f"go out ({why}); retried each pass", generation=ready.generation, role="candidate",
                                why=why)
                ready = None
        if ready is not None and self.canon is None and not ready.pending_ignition:
            self._activate(chair, ready)       # no canon wired, so no boot ack exists to wait for
        if failed is not None:
            self.stopper(lambda: self._stop_failed(chair, a, failed))

    def _fail_candidate(self, chair, cand, why):
        """Under the chair lock: the candidate is no longer the chair's, its credential is revoked, and the failure is
        recorded. The predecessor stays current. Its process is stopped after, by _stop_failed, on the stopper."""
        self._set(chair, "candidate", None)
        self.chairs.revoke(chair, cand.generation)
        self._event(chair, "occupant_candidate_failed", f"{chair} generation {cand.generation} failed: {why}",
                    generation=cand.generation, why=why)

    def _end_root(self, chair, a, generation):
        """P23-269 S2b: that generation's process is PROVEN gone (a proven stop or retire, never an ack, a resume, a hold or an unproven stop):
        mark its temp root retired, so the room's sweep may take it once it is quiet. chair_tmp.retire never raises; False means no root."""
        chair_tmp.retire(getattr(a, "root", None) or config.CHAIRS_ROOT, chair, generation)

    def _stop_failed(self, chair, a, cand, why="candidate failed"):
        """Stop a failed or cancelled candidate and RECORD what the stop proved, proven or not: its handoff request retries
        only on `stop.proven` for this exact generation (requests.py; cxc2 room:43498, oc g61 43519). While it runs, the
        generation is in _reaping, as _retire_or_stop's: its ref is cleared and it is past ORPHAN_GRACE_S (occ room:45634)."""
        self._reaping.add((chair, cand.generation))
        try:
            stopped = self._stop(chair, a, cand, why)
            self._archive_retired_codex(chair, a, cand, stopped)
            self._event(chair, "occupant_stopped", f"{chair} generation {cand.generation} ({why}): {stopped}",
                        generation=cand.generation, why=why, stop=stopped)
            if stopped.get("proven") is True:       # a failed candidate's number is burned and never resumes
                self._end_root(chair, a, cand.generation)
            return stopped
        finally:
            self._reaping.discard((chair, cand.generation))
            self._release_adapter(chair, cand)

    def _activate(self, chair, cand):
        """Activate this exact candidate, if it is still the chair's candidate. -> True when this call did it."""
        with self._chair(chair):
            done = self._activate_locked(chair, cand)
        if done:
            self.ignite(chair)
        return done

    def _activate_locked(self, chair, cand):
        """One seating write: the candidate is current, all roles and chair mail move to it, and the predecessor
        holds the lease. The CLAIM comes first: a contender whose candidate is no longer the chair's, or that is not
        newer than the current occupant, is stale and writes nothing."""
        old = self.ref(chair)
        if self.ref(chair, "candidate") is not cand or cand.handle is None or old is None \
                or old.generation >= cand.generation:
            return False
        prev = {"generation": old.generation, "session_id": old.session_id, "echo": old.echo, "lease_open": True,
                "at": self.clock(), "cursor": self.room.log.head()}       # cursor: the promotion's place in the log (orch#178's upper cutoff)
        if (cand.doc or {}).get("oc_exchange"):
            prev["exchange"] = {"request": cand.doc["request"], "sha256": cand.doc["sha256"],
                                "successor": cand.generation, "status": "pending"}
        if cand.launch is None:
            self.seating.record(dict(cand.echo, generation=cand.generation, prev=prev))
        else:        # oc#264: a target generation. Each generation's launch row is kept, so a restart rebuilds its adapter.
            old_row = roomconfig.chair_row(roomconfig.current().chairs[chair])
            prev["launch"] = old.launch or old_row
            if not self._record_promotion(chair, cand, old_row, dict(cand.echo, generation=cand.generation, prev=prev,
                                                                       launch=cand.launch)):
                return False
            old.adapter = old.adapter or self.adapters.get(chair)       # the predecessor keeps the vendor it ran on
            if callable(promoted := getattr(cand.adapter, "promoted", None)):
                promoted()       # future Codex starts follow the row just persisted; this generation keeps its handle
            self.adapters[chair] = cand.adapter or self.adapters[chair]
            cand.adapter = None                                          # the chair's own adapter now
        cand.role, old.role = "current", "prev"
        cand.pending_ignition, cand.after_boot, cand.promote_ready = cand.after_boot, None, False   # its next step, once idle
        self._set(chair, "current", cand)
        self._set(chair, "prev", old)
        self._set(chair, "candidate", None)
        self._event(chair, "occupant_activated", f"{chair} generation {cand.generation} is current",
                    generation=cand.generation, predecessor=old.generation,
                    vendor=getattr(self._ad(chair, cand), "vendor", None),   # a successor has no spawn row to carry it (P54-3)
                    session_id=cand.session_id, doc=(cand.doc or {}).get("path"),
                    sha256=(cand.doc or {}).get("sha256"), request=(cand.doc or {}).get("request"))
        self._event(chair, "handoff_lease_granted", f"{chair}.prev: generation {old.generation} holds the handoff "
                    "lease (read, mail to .prev, say to the chair or oc, wrap)", generation=old.generation)
        if self.on_activated is not None:           # oc#225: all three activation paths end here
            self.defer(lambda: self._activated(chair, cand.generation))
        return True

    def _record_promotion(self, chair, cand, old_row, rec):
        """oc#264: the durable commit of a target generation, under the chair's lock. The recovery point is written FIRST
        (`promotion`: the generation, the old and the target rows on the seating row), then the registry, then the seating
        record, whose write drops the intent. A failure at any step puts the old row back and fails the candidate, so the old
        OC stays current; a crash between the steps is undone at the next boot (seatreg._reconcile). -> True when committed."""
        published = False
        try:
            self.seating.update(chair, promotion={"generation": cand.generation, "old": old_row, "target": cand.launch,
                                                  "at": self.clock()})
            self.publish(chair, cand.launch, True, cand.target_by)
            published = True
            self.seating.record(rec)
            return True
        except Exception as e:      # noqa: BLE001 — every failure is the same outcome: the old OC stays
            why = f"its promotion failed ({type(e).__name__}: {e}){self._undo_promotion(chair, old_row, published)}"
        self._fail_candidate(chair, cand, why)
        self.stopper(lambda: self._stop_failed(chair, self._ad(chair, cand), cand))
        return False

    def _undo_promotion(self, chair, old_row, published):
        """Put the registry's old row back (unchecked: it passed once) and clear the intent. A rollback that cannot finish
        keeps the intent for the restart and says so loudly. -> the clause the failure reason carries."""
        try:
            if published:
                self.publish(chair, old_row, False)
            self.seating.update(chair, promotion=None)
            return ""
        except Exception as e:      # noqa: BLE001
            self._event(chair, "promotion_rollback_failed", f"{chair}: the registry could not be put back "
                        f"({type(e).__name__}: {e}); the recovery point stays and the next boot restores the old row",
                        error=True)
            return f"; ROLLBACK FAILED ({type(e).__name__}: {e}), the next boot restores the old row"

    def _activated(self, chair, generation):
        """Off the chair's lock (requests takes its own lock before the chair's, so holding this one across the hook could
        deadlock a handoff request racing the activation)."""
        try:
            self.on_activated(chair)
        except Exception as e:                      # noqa: BLE001 — the promotion is done; a held notice must not undo it
            self._event(chair, "on_activated_failed", f"{chair} generation {generation}: {type(e).__name__}: {e}",
                        generation=generation)

    # ---- the lease -------------------------------------------------------------------------------
    def _end_exchange(self, chair, record, status, why, **evidence):
        exchange = record.get("exchange") or {}
        if exchange.get("status") != "pending":
            return record
        exchange = dict(exchange, status=status, why=why, **evidence)
        if status == "incomplete":
            prior = next((e for e in self.room.store.bucket(("event", "handoff_exchange_incomplete"))
                          if e.get("from") == "room" and (e.get("meta") or {}).get("request") == exchange["request"]
                          and e["meta"].get("generation") == record["generation"]
                          and e["meta"].get("successor") == exchange["successor"]), None)
            if prior is not None:
                exchange.update(why=prior["meta"]["why"], notice=prior["id"])
                record = dict(record, exchange=exchange)
                self.seating.update(chair, prev=record)
                return record
            body = (f"OC handoff {exchange['request']}: predecessor g{record['generation']} unavailable or exchange "
                    f"incomplete ({why}); the two-way exchange was not completed. Successor g{exchange['successor']} "
                    "remains current and proceeds from the handoff and log.")
            ev, _ = commands.say_command(self.room.log, self.room.store, principal="room", arc=self.room._arc(chair),
                                         kind="say", to=["jake", chair], refs=[], body=body, stamped_body=body,
                                         command_id=f"handoff:{exchange['request']}:incomplete",
                                         generation=exchange["successor"],
                                         meta={"event": "handoff_exchange_incomplete", "chair": chair,
                                               "generation": record["generation"], **exchange})
            exchange["notice"] = ev["id"]
        record = dict(record, exchange=exchange)
        self.seating.update(chair, prev=record)
        return record

    def exchange_unavailable(self, chair, request, generation, successor):
        with self._chair(chair):
            record = (self.seating.last(chair) or {}).get("prev") or {}
            exchange = record.get("exchange") or {}
            if (record.get("generation"), exchange.get("request"), exchange.get("successor")) != (generation, request, successor):
                return None
            prev = self.ref(chair, "prev")
            a = self._ad(chair, prev)
            if not record.get("lease_open") or prev is None or prev.handle is None or a is None:
                return "predecessor detached"
            exited = getattr(a, "exited", None)
            return "predecessor exited" if exited and exited(prev.handle) else None

    def finish_exchange(self, chair, request, generation, successor, status, why, **evidence):
        """Complete only this exact lease. Explicit safety closes still bypass the exchange."""
        with self._chair(chair):
            record = (self.seating.last(chair) or {}).get("prev") or {}
            exchange = record.get("exchange") or {}
            cur, prev = self.ref(chair), self.ref(chair, "prev")
            if ((record.get("generation"), exchange.get("request"), exchange.get("successor")) != (generation, request, successor)
                    or not record.get("lease_open") or cur is None or cur.generation != successor
                    or (prev is not None and prev.generation != generation)):
                return None
            record = self._end_exchange(chair, record, status, why, **evidence)
            if status in ("confirmed", "corrected") and prev is not None and self._reconcile_applies():
                record = dict(record, reconcile={"state": "open", "at": self.clock()})
                self.seating.update(chair, prev=record)
                self._event(chair, "handoff_reconcile_open", f"{chair}.prev: the exchange is {status}; the lease stays open for its "
                            "ledger reconcile (ledger_unhomed kind=pending must reach 0 blocking rows)", generation=generation, request=request)
                return {"reconciling": generation}
            if prev is None:
                a = self._prev_adapter(chair, self.adapters.get(chair), record)
                self._close_recorded_lease(chair, a, record, why)
                return {"closed": generation, "why": why}
            return self.close_lease(chair, f"handoff exchange {record['exchange']['status']}: {why}")

    # ---- the ledger reconcile (orch#178) ---------------------------------------------------------------------------
    def _reconcile_applies(self):
        service = getattr(self.room, "phase_ledger", None)
        return bool(service is not None and service.db_enabled)

    def reconciling(self, chair, generation):
        """True while this predecessor generation's lease is open in its ledger reconcile."""
        record = (self.seating.last(chair) or {}).get("prev") or {}
        return bool(record.get("lease_open") and record.get("generation") == generation
                    and (record.get("reconcile") or {}).get("state") == "open")

    def reconcile_cutoff(self, chair, generation):
        """The log place of this predecessor's promotion: its window ends there, so the successor's later landings are not its to
        reconcile. None for a lease from before the cursor was recorded (no upper bound)."""
        record = (self.seating.last(chair) or {}).get("prev") or {}
        return record.get("cursor") if record.get("generation") == generation else None

    def reconcile_open(self, chair, request, generation, successor):
        """The open reconcile record of exactly this exchange, else None."""
        record = (self.seating.last(chair) or {}).get("prev") or {}
        exchange = record.get("exchange") or {}
        if (record.get("generation"), exchange.get("request"), exchange.get("successor")) != (generation, request, successor):
            return None
        return record["reconcile"] if self.reconciling(chair, generation) else None

    def reconcile_status(self, chair, generation, force=False):
        """-> {keyed, keyless, error, window}: the predecessor's window, read through the ledger's own snapshot. `keyed` are the
        in-window landings that no ledger check, defer or amend has dealt with (they block); `keyless` landings have no board key and
        no ledger path, so they are listed and never block. An unreadable ledger is `error`, never an empty list. Throttled."""
        now = self.clock()
        with self._lock:
            seen = self._reconcile_seen.get(chair)
        if seen and not force and seen[0] == generation and now - seen[1] < RECONCILE_CHECK_S:
            return seen[2]
        from . import ledger, ledger_tools
        window, keyed, keyless = None, [], []
        try:
            window = ledger.window_start(self.room.store, chair, generation)
            service = self.room.phase_ledger
            keyed, keyless, error = ledger_tools.pending(
                ledger.phase_snapshot(self.room.store, service.arc, phase_service=service, window=window),
                self.reconcile_cutoff(chair, generation))
        except Exception as e:                   # noqa: BLE001 - an unreadable ledger must hold the lease, not read as zero
            error = f"{type(e).__name__}: {e}"
        status = {"keyed": keyed, "keyless": keyless, "error": error, "window": window}
        with self._lock:
            self._reconcile_seen[chair] = (generation, now, status)
        return status

    def _unreconciled_row(self, chair, record, why, reconciled, status):
        """The one fail-loud row to the successor and the oversight seats; the same command id never posts twice. A status with no
        window is a ledger nobody read, and the row says so."""
        exchange = record.get("exchange") or {}
        keyed, keyless, window = status["keyed"], status["keyless"], status.get("window")
        keys = [r["key"] for r in keyed[:20]]
        words = ("UNRECONCILED: " + why) if not reconciled else "reconciled, with keyless landings that have no ledger key and no ledger path"
        span = (f"Window since room:{window.get('since')} ({window.get('basis')}). Pending keys: {', '.join(keys) or 'none listed'}"
                f"{' (+' + str(len(keyed) - 20) + ' more)' if len(keyed) > 20 else ''}." if window else "Window not read. Pending keys: not read.")
        unseen = "not read" if status.get("error") and not window else None
        body = (f"OC handoff {exchange.get('request')}: predecessor g{record.get('generation')} left its ledger window {words}. "
                f"{span} Keyless: {unseen or ', '.join(r['key'] for r in keyless[:20]) or 'none'}. Successor g{exchange.get('successor')} remains current"
                f"{'' if reconciled else ' and owns this window; it is not reconciled until each key has a recorded disposition'}.")
        commands.say_command(self.room.log, self.room.store, principal="room", arc=self.room._arc(chair), kind="say",
                             to=list(dict.fromkeys([chair, *roomconfig.current().oversight_to(self.room._arc(chair))])), refs=[],
                             body=body, stamped_body=body, command_id=f"handoff:{exchange.get('request')}:unreconciled",
                             generation=exchange.get("successor"),
                             meta={"event": "handoff_unreconciled", "chair": chair, "generation": record.get("generation"),
                                   "successor": exchange.get("successor"), "since": (window or {}).get("since"), "keys": keys,
                                   "keyless": [r["key"] for r in keyless[:20]], "reconciled": reconciled, "why": why,
                                   "unread": bool(unseen), "error": status.get("error")})

    def _owe_unreconciled(self, chair, record, why):
        """A lease that closes while its ledger reconcile is still open (the predecessor exited, the daemon restarted, a spawn or cancel
        got there first) owes the same row end_reconcile posts: the ledger was not read. Callers hold the chair lock."""
        if record.get("lease_open") and (record.get("reconcile") or {}).get("state") == "open":
            self._unreconciled_row(chair, record, f"not read: {why}", False,
                                   {"keyed": [], "keyless": [], "window": None, "error": f"not read: {why}"})

    def end_reconcile(self, chair, why, reconciled, status):
        """Close the lease after the reconcile. A window that was not reconciled, or that holds keyless landings (no ledger path), posts ONE
        fail-loud row. Under the chair lock, and only while the reconcile is still open: a close that got there first already owed the row."""
        with self._chair(chair):
            record = (self.seating.last(chair) or {}).get("prev") or {}
            if not self.reconciling(chair, record.get("generation")):
                return None
            if not reconciled or status["keyless"]:
                self._unreconciled_row(chair, record, why, reconciled, status)
            self.seating.update(chair, prev=dict(record, reconcile=dict(record["reconcile"], state="closed")))
            return self.close_lease(chair, f"ledger reconcile: {why}")

    def close_lease(self, chair, why, on_ack=False):
        """Revoke the predecessor's credential, then retire its pane, or stop it where it cannot be retired
        (_retire_or_stop). -> the close echo, or None when no lease is open (a second closer finds none and writes
        nothing). On ack, an away/dormant OC keeps the lease. The mode at close determines its disposition."""
        with self._chair(chair):
            prev = self.ref(chair, "prev")
            if prev is None:
                return None
            a = self._ad(chair, prev)
            mode = self.mode()
            record = (self.seating.last(chair) or {}).get("prev") or {}
            pending = (record.get("exchange") or {}).get("status") == "pending"
            if on_ack and pending:
                return None
            if (on_ack and role_table.has_behavior(roomconfig.current().roles_of(chair), "held_when_away")
                    and mode in ("away", "dormant")):
                return None
            self._owe_unreconciled(chair, record, why)
            record = self._end_exchange(chair, record, "incomplete", why)
            self._set(chair, "prev", None)
            # The credential is the fence and goes first, at once. Stopping the process proves itself and can take
            # lane T ~15 s, so it runs off the caller's thread (a predecessor's own `wrap` is an MCP request) and
            # is recorded when it has said what it could verify.
            self.chairs.revoke(chair, prev.generation)
            self.seating.update(chair, prev=dict(record, lease_open=False, closed=why))
            self._event(chair, "handoff_lease_closed", f"{chair}.prev: the lease closed ({why}); its credential is "
                        "revoked", generation=prev.generation, why=why,
                        **({"exchange": record["exchange"]} if record.get("exchange") else {}))

        self.stopper(lambda: self._released(chair, prev, self._retire_or_stop, chair, a, prev, why, mode) if a else
                     self._event(chair, "occupant_stopped", f"{chair} generation {prev.generation}: no adapter",
                                 generation=prev.generation, why=why, stop={"not stopped": "no adapter"}))
        return {"closed": prev.generation, "why": why}

    def _close_recorded_lease(self, chair, a, prev, why):
        mode = self.mode()
        with self._chair(chair):
            self._owe_unreconciled(chair, prev, why)
            prev = self._end_exchange(chair, prev, "incomplete", why)
            self.chairs.revoke(chair, prev.get("generation"))
            handle = a.handle_of(prev.get("echo") or {}) if hasattr(a, "handle_of") else None
            stopped = self._retire_or_stop(chair, a, OccupantRef(chair, prev.get("generation"), prev.get("session_id"),
                                                                 handle, prev.get("echo") or {}, role="prev"), why, mode)
            self.seating.update(chair, prev=dict(prev, lease_open=False, closed=why))
            self._event(chair, "handoff_lease_closed", f"{chair}.prev: the lease closed ({why})",
                        generation=prev.get("generation"), why=why, stop=stopped,
                        **({"exchange": prev["exchange"]} if prev.get("exchange") else {}))

    def wrap(self, principal):
        """`room.wrap`, the predecessor's last act."""
        with self._chair(principal.chair):
            record = (self.seating.last(principal.chair) or {}).get("prev") or {}
            if (record.get("exchange") or {}).get("status") == "pending":
                raise Refused("wrap: OC handoff exchange pending; validated result must be durably addressed to successor first")
            if self.reconciling(principal.chair, principal.generation):
                status = self.reconcile_status(principal.chair, principal.generation, force=True)
                if status["error"] or status["keyed"]:
                    raise Refused("wrap: your ledger window is not reconciled: " + (
                        f"the ledger could not be read ({status['error']})" if status["error"] else
                        f"{len(status['keyed'])} landings still need a ledger check, defer or amend (ledger_unhomed kind=pending)"))
                return self.end_reconcile(principal.chair, "reconciled", True, status)
            return self.close_lease(principal.chair, "wrap")

    def cancel(self, chair):
        """`POST /api/chair/handoff/cancel`: stop a candidate that has not activated (even one still starting), or
        close an open lease. Claimed under the chair's lock, so it and an activation cannot both win."""
        with self._chair(chair):
            cand = self.ref(chair, "candidate")
            a = self._ad(chair, cand)
            if cand is not None:
                self._set(chair, "candidate", None)
                self.chairs.revoke(chair, cand.generation)
                self._event(chair, "occupant_candidate_failed", f"{chair} generation {cand.generation}: cancelled",
                            generation=cand.generation, why="cancel")
        if cand is not None:
            if cand.handle is not None:
                self.stopper(lambda: self._stop_failed(chair, a, cand, "cancel"))
            return {"cancelled": cand.generation}      # a still-starting one is stopped and released by handoff() itself
        return self.close_lease(chair, "cancel") or {"cancelled": None}

    def _stop(self, chair, a, ref, why):
        """Stop one occupant, naming the chair's other live occupants so the stop proves they still answer. The result
        carries `proven`: True only when the adapter's stop returned without a refusal (occ _121: a stop is judged by
        this flag, never by reading a key name out of the result)."""
        if a is None or ref.handle is None:
            return {"not stopped": "no handle", "proven": False}
        with self._lock:
            # Only the siblings this adapter's own vendor runs: a pane adapter's proof reads a runtime dict, and a Codex or
            # stream sibling's handle (a swap's predecessor or candidate) has none (oc#264 f-r, occupancy F1).
            others = [r.handle for r in (self._refs.get(chair) or {}).values()
                      if r is not None and r is not ref and r.handle is not None
                      and self._kind(self._ad(chair, r)) == self._kind(a)]
        try:
            return dict(a.stop(ref.handle, others) or {"stopped": ref.generation}, proven=True)
        except (Unsupported, AdapterError) as e:
            return {"not stopped": e.detail, "proven": False}

    # ---- retired panes -----------------------------------------------------------------------------------------------
    # A predecessor whose lease closes is RETIRED where its adapter can make it read-only: its turn interrupted, every
    # process it started ended, its input refused, and the pane kept as scrollback. Each chair keeps ONE: retiring
    # generation N stops the N-1 it kept. An OC is held in Away/Dormant (below). Everything else is stopped: Remote
    # Control (phone input reaches the process around the shim), a Codex thread, a pre-generation pane, a shim older
    # than the verb, and a retire that left anything but the vendor in its job.
    def _retire_or_stop(self, chair, a, ref, why, mode):
        """-> what was done, as the record names it. `proven` as _stop's. While it runs, the generation is in _reaping:
        its ref is already cleared and it is not yet kept or held, so the orphan sweep would otherwise take it."""
        self._reaping.add((chair, ref.generation))
        try:
            not_held = None
            if role_table.has_behavior(roomconfig.current().roles_of(chair), "held_when_away"):
                if mode in ("away", "dormant") and a is self.adapters.get(chair):    # a held pane is stopped later by the chair's adapter
                    if _identity(ref.handle):
                        return self._hold(chair, ref, why)
                    not_held = "no recorded shim identity, so it cannot be held and stopped later by identity"
                else:
                    stopped = self._stop(chair, a, ref, why)
                    self._archive_retired_codex(chair, a, ref, stopped)
                    self._event(chair, "occupant_stopped", f"{chair} generation {ref.generation}: {stopped}",
                                generation=ref.generation, why=why, stop=stopped)
                    if stopped.get("proven") is True:
                        self._end_root(chair, a, ref.generation)
                    return stopped
            retire = getattr(a, "retire", None)
            refused = None
            if retire is not None and ref.handle is not None:
                try:
                    echo = retire(ref.handle)
                except (Unsupported, AdapterError) as e:
                    refused = e.detail
                else:
                    done = {"retired": ref.generation, "killed": echo.get("killed"), "proven": True}
                    self._event(chair, "occupant_retired", f"{chair} generation {ref.generation}: kept read-only, "
                                f"{len(echo.get('killed') or [])} of its processes ended", generation=ref.generation,
                                why=why, retire=done)
                    self._keep(chair, a, ref)
                    self._end_root(chair, a, ref.generation)      # its processes are ended; only the pane is kept, read-only
                    return done
            stopped = dict(self._stop(chair, a, ref, why), **({"retire_refused": refused} if refused else {}),
                           **({"not_held": not_held} if not_held else {}))
            self._archive_retired_codex(chair, a, ref, stopped)
            self._event(chair, "occupant_stopped", f"{chair} generation {ref.generation}: {stopped}",
                        generation=ref.generation, why=why, stop=stopped)
            if stopped.get("proven") is True:
                self._end_root(chair, a, ref.generation)
            return stopped
        finally:
            self._reaping.discard((chair, ref.generation))

    def _archive_retired_codex(self, chair, adapter, ref, stopped):
        if (getattr(adapter, "vendor", None) != "codex" or not ref.session_id
                or not (stopped.get("proven") or ref.handle is None)):
            return
        self.archive_terminal(chair, ref.session_id, closing=ref)

    def _thread_in_play(self, thread_id, closing=None):
        """Whether a current, candidate or prev occupant of any chair, a live app-server or an in-flight resume holds `thread_id`.
        The persisted seating row is history, not play: a stopped chair's thread is exactly the one to archive. `closing` is the very
        ref just proven stopped (a fresh replacement stops its predecessor while it still sits in `current`): only that object is
        exempt, never another ref that happens to share its chair, generation and thread."""
        with self._lock:
            if any(r is not None and r.session_id == thread_id and r is not closing
                   for roles in self._refs.values() for r in roles.values()):
                return True
        return thread_id in self.active_threads()

    def archive_terminal(self, chair, thread_id, later=True, closing=None):
        """Use the current Codex app-server after a terminal transition, or remember until its next start."""
        if self.archive_codex is None:
            return
        if self._thread_in_play(thread_id, closing):
            self._event(chair, "codex_thread_archive", f"{chair} thread {thread_id}: not archived, a live occupant or resume holds it",
                        thread_id=thread_id, result="in play")
            return
        current = self.ref(chair)
        handle = (current.handle if current is not None and current.session_id != thread_id
                  and getattr(self._ad(chair, current), "vendor", None) == "codex" else None)
        self.archive_codex(chair, thread_id, handle, later)

    # ---- OC holds (oc#101) --------------------------------------------------------------------------------------------
    # An OC's predecessor keeps running for the owner's remote review, room-detached: its credential is revoked, so its room
    # and hooked tool calls are 409 stale, though his phone input still reaches it (accepted, room:47262). Never
    # shim.retire, which ends the process. One `hold` entry per generation, each stopped at its own expires_at.
    def _hold(self, chair, ref, why):
        """Hold `ref` until HOLD_S after its handoff (the lease record's `at`, written at activation), never after a
        restart. Idempotent by generation: a lease close replayed after a crash keeps the entry and expiry it finds."""
        with self._chair(chair):
            row = self.seating.last(chair) or {}
            entries = list(row.get("hold") or [])
            entry = next((e for e in entries if e.get("generation") == ref.generation), None)
            if entry is None:
                prev = row.get("prev") or {}
                at = prev.get("at") if prev.get("generation") == ref.generation and prev.get("at") else self.clock()
                entry = {"generation": ref.generation, "runtime": ref.handle, "held_at": at, "expires_at": at + HOLD_S}
                self.seating.update(chair, hold=entries + [entry])
        done = {"held": ref.generation, "expires_at": entry["expires_at"]}
        self._event(chair, "occupant_held", f"{chair} generation {ref.generation}: held for the owner's remote review, "
                    f"room-detached, for {HOLD_S // 3600} h from its handoff", generation=ref.generation, why=why, hold=done)
        return done

    def _reap_holds(self):
        """Stop each held OC whose expires_at has passed, on the stopper, one stop at a time per generation."""
        now = self.clock()
        attempted = set()
        for chair, a in list(self.adapters.items()):
            for entry in (self.seating.last(chair) or {}).get("hold") or []:
                g = entry.get("generation")
                if now < (entry.get("expires_at") or 0) or (chair, g) in self._reaping:
                    continue
                self._reaping.add((chair, g))
                attempted.add((chair, g))
                self.stopper(lambda chair=chair, a=a, entry=entry: self._stop_hold(chair, a, entry))
        return attempted

    def _stop_hold(self, chair, a, entry, why="held expired", free=None):
        """Proven: the entry goes. Not proven: it stays, the next pass tries again, and only the first failure is
        recorded (the entry's `stop_failed` stamp), so a pane that will not stop is one event, not one a minute."""
        g = entry.get("generation")
        try:
            stopped = self._stop(chair, a, OccupantRef(chair, g, None, entry.get("runtime"), {}, role="held"),
                                 why)
            with self._chair(chair):
                entries = (self.seating.last(chair) or {}).get("hold") or []
                if stopped.get("proven"):
                    self.seating.update(chair, hold=[e for e in entries if e.get("generation") != g])
                    self._stopped_holds.add((chair, g))
                elif entry.get("stop_failed"):
                    return stopped
                else:
                    self.seating.update(chair, hold=[dict(e, stop_failed=self.clock()) if e.get("generation") == g
                                                     else e for e in entries])
            self._event(chair, "occupant_stopped", f"{chair} generation {g} (held {HOLD_S // 3600} h): {stopped}",
                        generation=g, why=why, stop=stopped, **({"free": free} if free is not None else {}))
            return stopped
        finally:
            self._reaping.discard((chair, g))

    def _keep(self, chair, a, ref):
        """Record `ref` as the chair's one retired pane, and stop the one it replaces."""
        with self._chair(chair):
            old = (self.seating.last(chair) or {}).get("retired")
            self.seating.update(chair, retired={"generation": ref.generation, "runtime": ref.handle, "at": self.clock()})
        if old and old.get("generation") != ref.generation:
            self._stop_kept(chair, a, old, "retention")

    def _stop_kept(self, chair, a, kept, why, **meta):
        stopped = self._stop(chair, a, OccupantRef(chair, kept.get("generation"), None, kept.get("runtime"), {},
                                                   role="retired"), why)
        label = "orphan" if why == "orphan" else "retired"      # the live pass's first orphan read "(retired)" (44111)
        self._event(chair, "occupant_stopped", f"{chair} generation {kept.get('generation')} ({label}): {stopped}",
                    generation=kept.get("generation"), why=why, stop=stopped, **meta)
        return stopped

    def release(self, chair):
        """Before the seat registry removes `chair`: stop its kept pane, since no reaper loops a chair with no adapter.
        The stop is synchronous, so a remove waits on it; the slot is cleared only on a proven stop, so an unproven
        one stays for the retry (cxc2 room:65272). -> None, or why the pane was not stopped."""
        row = self.seating.last(chair) or {}
        for entry in row.get("hold") or []:                # a held OC predecessor is a live pane too (oc#200 occupancy F1)
            g = entry.get("generation")
            if (chair, g) in self._reaping:
                return f"its held pane, generation {g}, is already being stopped; retry the remove"
            self._reaping.add((chair, g))                  # the reaper skips a generation this remove is stopping
            try:
                stopped = self._stop(chair, self.adapters.get(chair),
                                     OccupantRef(chair, g, None, entry.get("runtime"), {}, role="held"), "seat removed")
            finally:
                self._reaping.discard((chair, g))
            self._event(chair, "occupant_stopped", f"{chair} generation {g} (held): {stopped}", generation=g,
                        why="seat removed", stop=stopped)
            if not stopped.get("proven"):
                return f"its held pane, generation {g}, was not stopped ({stopped})"
            self.seating.update(chair, hold=[e for e in (self.seating.last(chair) or {}).get("hold") or []
                                             if e.get("generation") != g])
        kept = row.get("retired")
        if not kept:
            return None
        stopped = self._stop_kept(chair, self.adapters.get(chair), kept, "seat removed")
        if not stopped.get("proven"):
            return f"its kept pane, generation {kept.get('generation')}, was not stopped ({stopped})"
        self.seating.update(chair, retired=None)
        return None

    def reap(self):
        """The retired-pane poller: expired holds, retired panes, the RAM floor, then orphans. Stops run on the stopper."""
        attempted = self._reap_holds()
        self._reap_retired(attempted)
        self._reap_floor(attempted)
        self._reap_orphans(attempted)

    def _reap_retired(self, attempted):
        """Stop every chair's kept pane on the next pass: it retires read-only first, then closes. Also catches panes
        an older daemon kept."""
        for chair, a in list(self.adapters.items()):
            lock = self._chair(chair)
            if not lock.acquire(blocking=False):
                continue                       # a transition holds the chair: the next pass looks again
            try:
                old = (self.seating.last(chair) or {}).get("retired")
                g = (old or {}).get("generation")
                if not old or (chair, g) in self._reaping or (chair, g) in attempted:
                    continue
                self.seating.update(chair, retired=None)
                self._reaping.add((chair, g))      # until the stop ends, the orphan sweep must not take the live pane
                attempted.add((chair, g))
            finally:
                lock.release()
            self.stopper(lambda chair=chair, a=a, old=old: self._stop_retired(chair, a, old))

    def _stop_retired(self, chair, a, old):
        try:
            self._stop_kept(chair, a, old, "retired closed")
        finally:
            self._reaping.discard((chair, old.get("generation")))

    def _reap_floor(self, attempted=None):
        """Below the RAM floor, stop one held OC first, otherwise the oldest retired pane."""
        attempted = attempted if attempted is not None else set()
        free = self.free_ram()                 # a failure is the poller's to record (__main__.poller), once per kind
        if free >= config.RAM_FLOOR_BYTES:
            return
        held = sorted((bool(entry.get("stop_failed")), entry.get("held_at") or 0, chair,
                       entry.get("generation")) for chair in self.adapters
                      for entry in (self.seating.last(chair) or {}).get("hold") or []
                      if (chair, entry.get("generation")) not in self._reaping
                      and (chair, entry.get("generation")) not in attempted)
        kept = [(row["retired"].get("at") or 0, chair) for chair in self.adapters
                if (row := self.seating.last(chair)) and row.get("retired")]
        for failed, _, chair, g in held:
            if failed and kept:
                break                   # a stop that failed before must not starve a retired pane
            with self._chair(chair):
                entry = next((e for e in (self.seating.last(chair) or {}).get("hold") or []
                              if e.get("generation") == g), None)
                if entry is None or (chair, g) in self._reaping:
                    continue
                self._reaping.add((chair, g))
                attempted.add((chair, g))
            a = self.adapters[chair]
            self.stopper(lambda chair=chair, a=a, entry=entry: self._stop_hold(chair, a, entry, "ram floor", free))
            return
        if not kept:
            return
        chair = min(kept)[1]
        with self._chair(chair):
            old = (self.seating.last(chair) or {}).get("retired")
            if not old:
                return
            self.seating.update(chair, retired=None)
            attempted.add((chair, old.get("generation")))
        a = self.adapters.get(chair)
        self.stopper(lambda: self._stop_kept(chair, a, old, "ram floor", free=free))

    def _reap_orphans(self, attempted=()):
        """A live pane of a room chair that is none of its current, candidate, predecessor, retired or held generations:
        typically an earlier daemon's. Found by its own report, stopped by its recorded (pid, created) through the
        adapter, never by a name or a command line (§0.5). The reports are shim.live_reports'."""
        for chair, a in list(self.adapters.items()):
            if getattr(a, "host", None) != "pane":
                continue
            for g, r, gdir in shim.live_reports(pathlib.Path(getattr(a, "root", None) or config.CHAIRS_ROOT) / chair):
                if self.clock() - (r.get("started_at") or 0) < ORPHAN_GRACE_S:
                    continue
                lock = self._chair(chair)
                if not lock.acquire(blocking=False):
                    continue                   # a transition holds the chair: the next pass looks again
                try:
                    row = self.seating.last(chair) or {}
                    kept = (row.get("retired") or {}).get("generation")
                    holding = {e.get("generation") for e in row.get("hold") or []}
                    if (g in self._held(chair) or g == kept or g in holding or (chair, g) in self._reaping
                            or (chair, g) in attempted or (chair, g) in self._stopped_holds):
                        continue
                    self._reaping.add((chair, g))
                finally:
                    lock.release()
                runtime = spawn._runtime(r, spawn.key(chair, g), g, gdir, orphan=True)   # the one constructor: it carries the bound pipe; found on disk, so never force-ended (R13a)
                self.stopper(lambda chair=chair, a=a, g=g, runtime=runtime: self._stop_orphan(chair, a, g, runtime))

    def _stop_orphan(self, chair, a, g, runtime):
        try:
            self._stop_kept(chair, a, {"generation": g, "runtime": runtime}, "orphan")
        finally:
            self._reaping.discard((chair, g))

    # ---- delivery and state -----------------------------------------------------------------------
    def _for(self, address):
        chair, _, role = address.partition(".")
        return chair, (role or "current")

    def state(self, address):
        chair, role = self._for(address)
        ref = self.ref(chair, role)
        a = self._ad(chair, ref)
        return a.state(ref.handle) if ref is not None and a is not None and ref.handle is not None else None

    def heard(self, address):
        """A tool call from the occupant at `address`, from either hook (oc#81): its quiet clock starts again."""
        self._active[address] = self.clock()

    def heard_codex(self, chair, generation):
        """G50: any notification from a Codex chair's app-server is life, as a tool call is for a Claude pane. Only the
        current occupant's generation counts; a late event from a replaced one is dropped and counted, and reported as one
        aggregate row at most once a minute, never one per notification."""
        ref = self.ref(chair)
        if ref is not None and ref.generation == generation:
            self.heard(chair)
            return True
        self._stale_heard[0] += 1
        now = self.clock()
        if now - self._stale_heard[1] >= 60:
            n, self._stale_heard = self._stale_heard[0], [0, now]
            self._event(chair, "stale_codex_events", f"{n} notification(s) from a replaced {chair} generation were dropped",
                        generation=generation, count=n)
        return False

    def _steers(self, chair, ref):
        """Whether the chair's adapter reaches a busy occupant by turn/steer (G50), never by a second turn/start."""
        return getattr(self._ad(chair, ref), "wake_busy", None) == "steer"

    def _claim_hold(self, chair, ref, seen, store):
        """G50: a busy steer-capable chair with a claim nothing has closed is held, not woken."""
        return seen == "busy" and self._steers(chair, ref) and bool(batches.unresolved(store, chair))

    def want_steer(self, chair, generation):
        """G50: a tool of the current Codex occupant just finished, so mail waiting for it may be steered in this pass
        (the Claude PostToolUse analogue). Only a flag: the sink never sends, the Waker does."""
        ref = self.ref(chair)
        if ref is not None and ref.generation == generation:
            self._steer_wanted.add(chair)

    def wakeable(self, address, seen):
        """May the Waker type into this occupant? Idle, or an occupant the vendor calls busy that has been quiet for
        QUIET_WAKE_S: no tool call on either hook, no notification, no forced wake, not seated and not a daemon start in that
        long. A Codex occupant (its adapter's wake_busy is "steer") is also reachable the pass after a tool finished.
        A separate predicate, so `state` stays the vendor's word (cxc2 room:32536)."""
        if seen == "idle":
            return True
        chair, role = self._for(address)
        ref = self.ref(chair, role)
        a = self._ad(chair, ref) if ref is not None else None
        how = getattr(a, "wake_busy", None) or ("type" if getattr(a, "vendor", None) == "claude" else None)
        if seen != "busy" or how is None:
            return False
        return (how == "steer" and role == "current" and chair in self._steer_wanted) or self.quiet_s(address) >= QUIET_WAKE_S

    def quiet_s(self, address):
        """Seconds since this occupant last showed life: a tool call on either hook, its arrival, or the daemon's start.
        0 for an address with no occupant."""
        chair, role = self._for(address)
        ref = self.ref(chair, role)
        return 0.0 if ref is None else self.clock() - max(self._active.get(address, 0), ref.since, self._started)

    def idle_activity(self, chair):
        """Activity token for the monotonic idle timer; the timestamp itself is not an elapsed-time clock."""
        return self._active.get(chair)

    def deliver(self, address, text):
        """A turn for the chair (`c1`) or its predecessor (`c1.prev`). A pending ignition goes first, whoever
        asks: nothing reaches a fresh chair before it."""
        chair, role = self._for(address)
        ref = self.ref(chair, role)
        a = self._ad(chair, ref)
        if ref is None or a is None or ref.handle is None:
            raise AdapterError(f"{address} has no live occupant in this daemon")
        if ref.stopping:
            raise AdapterError(f"{address} is stopping: nothing is delivered to it", status=409)
        pend = self._steer_pending.pop(address, None)          # made by wake_payload in this same pass, whatever the wake text became
        if pend is not None:
            return self._steer(address, chair, ref, a, pend)
        if self._steers(chair, ref) and a.state(ref.handle) == "busy":
            raise AdapterError(f"{address} is a busy Codex chair: it is steered with a claimed batch or not at all", status=409)
        self.ignite(chair, role, force=True)
        check = self._wake_check_for(chair, ref, a, text)
        try:
            echo = self._type(chair, ref, a, text, "wake")
        except AdapterError as e:
            if check is None or not isinstance(e.__cause__, shim.ShimTimeout):
                raise                               # a lock refusal or a dead pipe typed nothing: the Waker retries as before
            # The pane's talk thread may still write it, late (10-19: a "refused" wake landed in the next prompt). So it
            # counts as typed: the check judges it, and the Waker is NOT told to type the same mail again.
            self._arm_wake(ref, check)
            return {"maybe_typed": str(e)}
        self._arm_wake(ref, check)
        return echo

    def _wake_check_for(self, chair, ref, a, text):
        """P23-8: the oc#270 proof for a typed wake, captured BEFORE it is typed (offset, digest, generation, session). None
        while the ref is still booting (the boot checks own that window) and for a vendor with no bare-Enter retry."""
        if ref.booting is not None or not callable(getattr(a, "submit", None)):
            return None
        check = self._submit_check_for(chair, ref, a, text, a.state(ref.handle))
        return dict(check, wake=True) if check else None

    def _arm_wake(self, ref, check):
        """Stamp the wake's own clock and make it the ref's one pending wake: a newer injection replaces an older, so the
        older's Enter can never fire (its text is already in the pane either way)."""
        if check is not None:
            check["at"] = float(self.clock())
            ref.wake_check = check

    def _codex(self, address):
        chair, role = self._for(address)
        return getattr(self._ad(chair, self.ref(chair, role)), "vendor", None) == "codex"

    def wake_payload(self, store, log, address, arc, since, generation, session):
        """A Codex chair has no prompt hook, so its wake carries the mail in the turn itself (room/batches.py). A Claude
        chair gets None and is typed the bare WAKE_LINE: Claude Code reads a long typed burst as a paste and swallows the
        CR after it (d4f57d3), so the batch reaches it through its UserPromptSubmit hook instead."""
        if not self._codex(address):
            return None
        if self.state(address) == "busy":
            return self._claim_steer(store, log, address, arc, since, generation, session)
        got = batches.make(store, log, address, arc, since, generation, session, "wake",
                           epoch=batches.door_epoch(store, address))
        if got:
            got["turn_ack"] = True
        return got

    def _claim_steer(self, store, log, address, arc, since, generation, session):
        """G50: a busy Codex chair's mail is CLAIMED before it is steered, the same fence a native transport uses, so a
        restart or an unanswered send can never resend it. The target (generation, handle, turn) is frozen first: with no
        running turn nothing is claimed. Its text rides to deliver in `_steer_pending`; the batch is acked by the echo and
        later progress (`_steer_settle`), never by the plain turn-progress rule (`turn_ack` False)."""
        chair, role = self._for(address)
        ref = self.ref(chair, role)
        a = self._ad(chair, ref)
        if ref is None or a is None or ref.handle is None:
            return None
        turn = a.turn_of(ref.handle)
        if not turn or ref.generation != generation or ref.session_id != session:
            return None
        epoch = batches.door_epoch(store, address)
        got = batches.claim(store, log, address, arc, since, generation, session, batches.LEGACY, epoch)
        if not got:
            return None
        self._steer_pending[address] = dict(got, store=store, log=log, arc=arc, generation=generation, session=session,
                                            handle=ref.handle, turn=turn, epoch=epoch)
        return dict(got, turn_ack=False)

    @staticmethod
    def wake_sent(store, log, address, arc, generation, session, batch_id, echo):
        """The turn the typed wake started (a Codex deliver answers with its id): its first item acks the batch."""
        batches.sent(store, log, address, arc, generation, session, batch_id, echo.get("turn") if isinstance(echo, dict) else echo)

    def _steer(self, address, chair, ref, a, pend):
        """G50: send the claimed batch into the frozen turn with turn/steer. Nothing is acked here. The reply naming the
        frozen turn is acceptance evidence `rpc_reply`; an unanswered request is `ambiguous` (it may have landed: the echo can
        still settle it, a turn ending without one cannot, and nothing is resent); a refusal is logged and the claim STANDS for
        the OC/owner release route, which this code never calls. The turn's ring is pinned first, so a fast echo is not lost."""
        if ref.handle is not pend["handle"] or ref.generation != pend["generation"]:
            raise AdapterError(f"{address} is no longer the occupant the batch was claimed for; the claim stands")
        store, log, turn = pend["store"], pend["log"], pend["turn"]
        if ref.session_id != pend["session"] or not batches.claim_owned(
                store, address, pend["generation"], pend["session"], pend["batch_id"], pend["claim_id"], batches.LEGACY,
                pend["epoch"], pend["body_sha256"]):
            self._event(chair, "steer_not_sent", f"turn/steer into {turn} was not sent: the session, claim or transport epoch "
                        "moved since the batch was claimed; the claim stands for the OC/owner release",
                        generation=ref.generation, session_id=ref.session_id, turn=turn, claim_id=pend["claim_id"])
            raise AdapterError(f"{address}: ownership of the claimed batch moved before the steer; nothing was sent")
        a.ring_pin(ref.handle, turn)
        self._steer_open[address] = dict(pend, accepted=False)
        mark = dict(store=store, log=log, chair=address, arc=pend["arc"], generation=pend["generation"], session=pend["session"],
                    batch_id=pend["batch_id"], transport=batches.LEGACY, epoch=pend["epoch"], body_sha256=pend["body_sha256"],
                    claim_id=pend["claim_id"])
        try:
            echo = self._type(chair, ref, a, pend["text"], "steer", send=lambda h, t: {"turn": a.steer(h, t, turn)})
        except AdapterError as e:
            if getattr(e, "unanswered", False):
                self._steer_receipt(mark, "ambiguous", "no_reply", turn)
                return {"maybe_typed": str(e)}               # taken for sent: the Waker does not send it again
            self._steer_open.pop(address, None)
            a.ring_pin(ref.handle, turn, False)
            self._event(chair, "steer_refused", f"turn/steer into {turn} was refused: {e}; the claim stands for the OC/owner release",
                        generation=ref.generation, session_id=ref.session_id, turn=turn, claim_id=pend["claim_id"])
            raise
        if echo.get("turn") == turn:
            self._steer_open[address]["accepted"] = self._steer_receipt(mark, "accepted", "rpc_reply", turn)
        return echo

    @staticmethod
    def _steer_receipt(mark, stage, evidence, source):
        m = dict(mark)
        return batches.receipt(m.pop("store"), m.pop("log"), m.pop("chair"), m.pop("arc"), m.pop("generation"), m.pop("session"),
                               m.pop("batch_id"), stage, evidence, source, **m)

    def _steer_settle(self, chair, store, log, arc, ref, a):
        """G50: each pass, judge an open steer from its turn's ring. The batch's own `[room claim ...]` line echoed as a user
        message in the frozen turn is acceptance (before or after the reply); the batch is acked only when an item STARTED
        after that echo, or the turn completed successfully after it. A tool that finished late, having started before the
        echo, proves nothing. No ring, no echo, or an echo that fell off the ring is UNKNOWN: the claim stands, nothing is
        inferred, and nothing is released here. The ring drops its oldest facts first, so a retained echo means every newer
        fact is retained too, and facts lost from before it prove nothing either way. An attempt whose claim was released,
        acked elsewhere or moved is forgotten here: its pin is dropped, nothing is acked, released or resent."""
        pend = self._steer_open.get(chair)
        if pend is None:
            return
        if pend["generation"] != ref.generation or ref.handle is not pend["handle"]:
            self._steer_open.pop(chair, None)                # a replaced occupant: its claim stays unresolved for OC
            return
        if not batches.claim_owned(store, chair, pend["generation"], pend["session"], pend["batch_id"], pend["claim_id"],
                                   batches.LEGACY, pend["epoch"], pend["body_sha256"]):
            self._steer_open.pop(chair, None)
            a.ring_pin(ref.handle, pend["turn"], False)
            return
        view = a.ring(ref.handle, pend["turn"])
        if view is None:
            return
        facts, _ = view
        echo = next((f for f in facts if pend["claim_id"] in f["claims"] and f["type"] == "userMessage"), None)
        if echo is None:
            return
        mark = dict(store=store, log=log, chair=chair, arc=arc, generation=pend["generation"], session=pend["session"],
                    batch_id=pend["batch_id"], transport=batches.LEGACY, epoch=pend["epoch"], body_sha256=pend["body_sha256"],
                    claim_id=pend["claim_id"])
        if not pend["accepted"]:
            pend["accepted"] = self._steer_receipt(mark, "accepted", "echo", pend["turn"]) or pend["accepted"]
        after = [f for f in facts if f["seq"] > echo["seq"]]
        if any(f["started"] and f["type"] != "userMessage" for f in after) or any(f["end"] == "completed" for f in after):
            if batches.ack(store, log, chair, arc, pend["generation"], pend["session"], pend["batch_id"], via="progress",
                           transport=batches.LEGACY, epoch=pend["epoch"], body_sha256=pend["body_sha256"],
                           evidence="steer_progress", source=pend["turn"]):
                self._steer_open.pop(chair, None)
                a.ring_pin(ref.handle, pend["turn"], False)

    def _type(self, chair, ref, a, text, why, send=None):
        """THE one caller of a.deliver (oc#96 slice 2, oc g61 room:43588): `inject` before it, with the text's digest and
        never the text (cxc2 43572), and `inject_done` after, ok or error. prompts.Tailer subtracts these from what the
        occupant's transcript shows it got, and files the rest as the owner's; a match on an inject still in `typing` waits.
        -> the adapter's echo, carrying `inj` when it is a dict."""
        inj = self._event(chair, "inject", f"typing the {why} into {chair}", generation=ref.generation,
                          session_id=ref.session_id, sha256=prompts.digest(text), why=why)["id"]
        self.typing.add(inj)
        try:
            echo = (send or a.deliver)(ref.handle, text)
        except Exception as e:
            self._event(chair, "inject_done", f"{why} to {chair} refused: {e}", inj=inj, outcome="error")
            raise
        else:
            self._event(chair, "inject_done", f"{why} typed into {chair}", inj=inj, outcome="ok")
            return dict(echo, inj=inj) if isinstance(echo, dict) else echo
        finally:
            self.typing.discard(inj)          # after inject_done is recorded, so no reader sees neither

    # ---- the canon manifest (oc#49; owner room:13046, oc g21 room:13100) ---------------------------------------------
    def _sop(self, ref):
        """The SOP card's block for `ref`'s first message, read ONCE here so a refused-submit retry resends the same
        payload and status. A card that cannot be read never blocks the spawn: it is logged and the notice goes in its place."""
        card = self._sop_card(ref)
        return f" {sop.UNAVAILABLE}" if card is None else f" {sop.block(card)}"

    def _sop_card(self, ref):
        """-> the card's text, or None when it cannot be read (logged as sop_card_unavailable). Sets ref.sop either way."""
        try:
            card, digest = sop.read()
        except sop.SopError as e:
            ref.sop = {"unavailable": True}
            self._event(ref.chair, "sop_card_unavailable", f"{ref.chair} generation {ref.generation} boots without the "
                        f"SOP card: {e}", generation=ref.generation, why=str(e))
            return None
        ref.sop = {"sha256": digest}
        return card

    def arm(self, ref, text, after_boot_text=None, with_sop=False):
        """Set an occupant's first turn. With canon wired, the room writes its canon MANIFEST now (room/canon.py) and
        the one-line turn names it and the exact ack; the occupant is then BOOTING until that ack, which is the fence:
        no wake, inbox page or nudge reaches it before then, and it may read the manifest's own paths (rules.py). A
        manifest that will not build fails the ignition VISIBLY: `canon_manifest_failed` names the file and why, and
        nothing is delivered in its place.
        `after_boot_text`: what the occupant does once it has booted (a successor's handoff read and ack), placed AFTER
        the boot ack here, the one composer, so the order read is the order done (oc#88; occ 28367, oc g43 28439)."""
        tail = f" {after_boot_text}" if after_boot_text else ""
        if self.canon is None:
            ref.pending_ignition = text + (self._sop(ref) if with_sop else "") + tail
            return
        # orch#220: a first ignition (with_sop) types only a stub, the manifest sentence and the ack. Its standing text (the
        # identity facts, then the SOP card's original bytes) rides the manifest as its first two READ files, because a raw
        # typed burst loses every full 1024-char chunk of itself (S0 run 3). An unreadable card is named in the identity file.
        head, extras = text, {}
        if with_sop:
            card = self._sop_card(ref)
            head = f"ROOM IGNITION. You are chair {ref.chair}."
            extras = {"identity": text if card is not None else f"{text} {sop.UNAVAILABLE}", "sop": card}
        try:
            m = self.canon(ref.chair, ref.generation, **extras)
        except Exception as e:                # noqa: BLE001 — CanonError or an unwritable folder: named, never silent
            ref.pending_ignition, ref.booting = None, None
            self._event(ref.chair, "canon_manifest_failed", f"{ref.chair} generation {ref.generation} is NOT ignited: its "
                        f"canon manifest did not build: {e}", generation=ref.generation, why=str(e))
            return
        ack = f"booted {m['project']} {m['count']} {m['sha256']}"
        ref.booting = dict(m, ack=ack)
        ref.pending_ignition = (f"{head} Before any work, read your canon manifest {m['path']} and then each READ file it "
                                f"lists, in order, with your Read tool (with no Read tool: cat or Get-Content, each path "
                                f"exactly as written, unquoted). Then {canon.ACK_HOWTO}. The ack: {ack}{tail}")

    def booting(self, chair, role="current"):
        """The occupant's manifest (the current one's by default) while it has not acked it, else None."""
        ref = self.ref(chair, role)
        return ref.booting if ref is not None else None

    def handoff_phase(self, chair):
        """Where a warm handoff of `chair` stands now, for the roster (oc#262): None, or {"phase", "candidate_generation",
        "since"}. A READ of the refs under the lock, nothing else moves. booting: a candidate with no boot ack yet (reserved,
        spawning or armed); waiting: it acked and its predecessor is still working (promote_ready); promoting: acked, promotion not yet written;
        lease: the successor is current and the predecessor still holds its lease. An open request with no candidate yet is
        the caller's ("requested", from Requests). ready_at (first idle) is not a witness and is not read."""
        with self._lock:
            cand, prev = self.ref(chair, "candidate"), self.ref(chair, "prev")
            if cand is not None:
                # Only the boot ack (booted_at) proves it is past its boot; a reserved or unarmed candidate has none.
                phase = "booting" if cand.booted_at is None else "waiting" if cand.promote_ready else "promoting"
                return {"phase": phase, "candidate_generation": cand.generation, "since": cand.since}
            lease = ((self.seating.last(chair) or {}).get("prev") or {})
            if prev is not None and lease.get("lease_open") and lease.get("generation") == prev.generation:
                return {"phase": "lease", "candidate_generation": None, "since": lease.get("at")}
        return None

    def boot_reads(self, chair):
        """What a booting occupant may read by the narrow grant (rules.py): the manifest and its READ paths, nothing
        else, and nothing once it has booted. The current occupant's, and a handoff candidate's, which boots BEFORE it is
        promoted (oc#88)."""
        paths = set()
        for role in ("current", "candidate"):
            m = self.booting(chair, role)
            if m:
                paths.update([m["path"], *m["reads"]])
        return frozenset(paths)

    def boot_door(self, chair, generation):
        """Is `generation` this chair's candidate, still booting? Then its one door past the lease is its own boot reads
        (approve.Approvals.boot_door_verdict), asked before the lease deny, for the hook and a Codex callback alike (oc#88)."""
        cand = self.ref(chair, "candidate")
        return bool(cand is not None and cand.generation == generation and cand.booting)

    @staticmethod
    def _ack_mismatch(ref, generation, role, line):
        """Why `line` is not `ref`'s boot ack from `generation`, else None. PURE, and the ONE owner of the match: the
        candidate's pre-record gate (candidate_ack_why) and the promotion (boot_ack) both ask it, so they can never
        disagree (occ 28717, cxc2 28718). The caller holds self._lock and `ref.booting` is set."""
        if generation != ref.generation:
            return f"generation {generation} is not the {role} occupant ({ref.generation})"
        if ref.pending_ignition:
            return "the ignition has not gone out yet"
        if line != ref.booting["ack"]:
            return f"expected exactly: {ref.booting['ack']}"
        return None

    def candidate_ack_why(self, principal, body):
        """The candidate's pre-record gate (oc#88; cxc2 28680, oc 28703): None when `body` is its exact boot ack, with
        its ignition out, else the reason, the same string boot_ack would give. It changes nothing: boot_ack, after
        the say is recorded, stays the only promotion."""
        line = body.strip() if isinstance(body, str) else ""
        with self._lock:
            ref = self.ref(principal.chair, "candidate")
            if ref is None or ref.booting is None:
                return f"generation {principal.generation} is not this chair's booting candidate"
            return self._ack_mismatch(ref, principal.generation, "candidate", line)

    def boot_ack(self, who, body, event_id=None):
        """A say from `who`: if it is the exact ack of the occupant it authenticated as, after its ignition went out, the
        fence releases. A CANDIDATE's ack also promotes it (oc#88): the principal is its own generation's credential
        (principal_of), so the ack is bound to that occupant, and the same text from any other generation does nothing.
        -> {"booted": True[, "promoted": True]} | {"booted": False, "why"} for a `booted …` line that does not do | None."""
        chair, generation = getattr(who, "chair", who), getattr(who, "generation", None)
        role = getattr(who, "role", "current")
        if role not in ("current", "candidate") or not isinstance(body, str):
            return None
        line = body.strip()
        if not line.startswith("booted "):
            return None
        promoted = waiting = False
        with self._chair(chair):                # a promotion is a transition: the chair's lock, then the ref's
            with self._lock:
                ref = self.ref(chair, role)
                m = ref.booting if ref is not None else None
                if m is None:
                    return None
                why = self._ack_mismatch(ref, generation, role, line)
            if why is None and role == "candidate":
                if self._predecessor_free(chair):
                    promoted = self._activate_locked(chair, ref)
                    if not promoted:
                        why = ("not promoted: its promotion failed (see the occupant_candidate_failed event), it is no "
                               "longer this chair's candidate, or there is no occupant for it to succeed")
                else:
                    waiting = ref.promote_ready = True       # oc#181: recorded as ready, promoted when it goes idle
            if why is None:
                ref.booting, ref.booted_at = None, self.clock()
        if why:
            self._event(chair, "boot_ack_refused", f"{chair}: not booted: {why}", generation=generation, why=why,
                        ack=event_id, role=role)
            return {"booted": False, "why": why}
        self._event(chair, "booted", f"{chair} generation {generation} booted {m['project']}: {m['count']} files read "
                    f"(manifest {m['sha256'][:16]}); " + ("it waits for its predecessor to go idle before it is promoted"
                                                          if waiting else "its mail is released"),
                    generation=generation, ack=event_id, manifest=m["path"], sha256=m["sha256"], count=m["count"],
                    docs=canon.boot_docs(m.get("entries") or ()),           # P46: names, modes and hashes the Steward's read `anchor` serves
                    promoted=promoted, **({"waiting": True} if waiting else {}))
        exe = (ref.echo or {}).get("exe")
        if exe:             # P11-14: what this generation LAUNCHED. Its accepted boot ack is its own-generation tool echo.
            self._event(chair, "vendor_gen_ready", f"{chair} generation {generation} is up on {exe['path']}",
                        generation=generation, exe=exe["path"], exe_sha256=exe["sha256"],
                        candidate=(ref.launch or {}).get("exe"), promoted=promoted)
        return {"booted": True, **({"promoted": True} if promoted else {}),
                **({"waiting": "your predecessor is still working: end your turn; the room promotes you when it is "
                               "idle and types your next step"} if waiting else {})}

    def _predecessor_free(self, chair):
        """True when the chair's current occupant can hand over: idle with no approval outstanding, or there is none (then
        the promotion's own refusal speaks). An OC past its hard stop counts as idle, busy or not: it stays current until
        this very promotion (owner room:214319), so the successor must not wait out its turn. A held approval it owes is
        never dropped. The one test the boot ack and the bridge pass share (oc#181).
        oc#286: a predecessor whose adapter PROVES it exited (`exited`: Codex's app-server return code, a stream's process,
        a pane's shim and vendor child by pid and creation time) can take no turn and holds nothing, so it is free too; state
        "gone" alone is not that proof. A pane's witness is shim.alive, which is False on ANY OpenProcess failure, so an
        unreadable live pane could read as exited (harden when a promotion lands over a pane still alive)."""
        cur, a = self.ref(chair), self.adapters.get(chair)
        if cur is None or a is None or cur.handle is None:
            return True
        if self.approvals and self.approvals.outstanding(chair):
            return False
        exited = getattr(a, "exited", None)
        return (a.state(cur.handle) == "idle" or bool(self.approvals and self.approvals.oc_past_hard(chair))
                or bool(exited and exited(cur.handle)))

    def lease_idle(self, chair, acked_at):
        """The chair's open lease has had no authenticated tool call from its predecessor for LEASE_IDLE_S, counted from
        the later of the successor's handoff ack (`acked_at`) and the predecessor's last call (oc#181; cxqc F1: a slow
        ack must not leave the predecessor no quiet window)."""
        prev = self.ref(chair, "prev")
        if prev is None:
            return False
        last = max(acked_at or 0, self._active.get(Principal(chair, prev.generation, "prev").address, 0))
        return bool(last) and self.clock() - last >= LEASE_IDLE_S

    def _promote_waiting(self, chair):
        """A candidate that acked while its predecessor worked is promoted the pass the predecessor is free (oc#181).
        Under the chair's lock, so it and a cancel or a failure cannot both win. -> True when it promoted."""
        with self._chair(chair):
            cand = self.ref(chair, "candidate")
            if cand is None or not cand.promote_ready or not self._predecessor_free(chair):
                return False
            return self._activate_locked(chair, cand)

    def _boot_alarm_recipients(self, chair, generation):
        cur = self.ref(chair)
        silent = cur is not None and cur.generation == generation
        return roomconfig.current().incident_to(self.room._arc(chair), chair if silent else None)

    @staticmethod
    def _not_going_s(chair, missing):
        c = roomconfig.current().chairs.get(chair)
        return CODEX_BOOT_ACK_S if missing == "boot ack" and c is not None and c.vendor == "codex" else NOT_GOING_S

    def not_going(self, chair, generation, missing, since, **meta):
        """THE one "spawned chair not going" alarm (oc#88: oc g41 room:26739, 27453, oc g42 27899; cxc2 26943, 27437,
        27891). Each detector passes its own phase clock `since`: a boot ack counts from the generation's SPAWN, a handoff
        ack from its promotion. This owns the NOT_GOING_S compare, the recipients, the text and ONE event per (chair,
        generation). -> True once `since` is NOT_GOING_S old (due, whether or not this call is the one that spoke), else
        False. The alarm is one say to the OC holders, else the DESK holders, else the room's log; never an ask to
        the owner (oc 214014). The silent current occupant is excluded from OC holders (it cannot answer);
        a candidate's chair is still its working predecessor, so that one is told. Safe
        metadata only, no screen text, which can hold a secret (cxc2 26943). Nothing goes to the silent generation."""
        if since is None or self.clock() - since < self._not_going_s(chair, missing):
            return False
        with self._lock:
            if (chair, generation) in self._not_going:
                return True
            self._not_going.add((chair, generation))
        arc = self.room._arc(chair)
        elapsed = int(self.clock() - since)
        what = "sent its boot ack" if missing == "boot ack" else "acked its handoff document"
        # The Screen of THAT generation (oc#97): a candidate's pane is not the chair's current one, and only this link shows it.
        # A pane that has not drawn may be parked at Claude's trust dialog, which the room cannot read (adapter.drawn): a guess, worded as one
        hint = " (it may be waiting at Claude's folder-trust dialog)" if missing == "boot ack" and meta.get("state") == "starting" \
            and meta.get("screen") else ""
        text = (f"{chair} generation {generation} has not {what} after {elapsed // 60} min{hint}; open its Screen: "
                f"/web/screen.html?chair={chair}&generation={generation}")
        meta = dict(meta, event="not_going", chair=chair, generation=generation, missing=missing, elapsed_s=elapsed)
        gone = meta.get("state") == "gone"
        if gone:                                    # it died booting: nothing on the owner's Desk to open (owner room:38219)
            text = f"{chair} generation {generation} is gone before its {missing}"
        # A handoff candidate's boot ack: _watch_boot fails it and its request retries once (oc g61 room:43519 #4).
        recovering = missing == "boot ack" and meta.get("role") == "candidate"
        if recovering:
            text += "; it is being failed and stopped, and its handoff request decides on one fresh retry"
        db.record(self.room.log, self.room.store, frm="room",
                  to=self._boot_alarm_recipients(chair, generation), kind="say", arc=arc,
                  body=text, meta=meta)
        return True

    def boot_vendor_error(self, chair, generation, meta):
        """Report a terminal Codex vendor failure during this generation's fenced boot, once.
        The normalized vendor row is already in the log; this raises it to OC and the owner. A current occupant stays fenced; a
        handoff candidate is failed and stopped, so its request takes its one fresh retry (requests.py)."""
        event = meta.get("event")
        if event == "vendor_error" and meta.get("will_retry") is False:
            message = meta.get("message")
        elif event == "turn" and meta.get("status") == "failed" and meta.get("error"):
            message = meta["error"]
        elif event == "failed" and meta.get("status"):  # _on_status emits status only for systemError
            message = meta["status"]
        else:
            return False
        if not isinstance(message, str) or not message.strip():
            return False
        with self._chair(chair):
            ref = next((r for role in ("current", "candidate")
                        if (r := self.ref(chair, role)) is not None and r.generation == generation), None)
            key = (chair, generation)
            if ref is None or ref.booting is None or key in self._boot_vendor_seen:
                return False
            arc = self.room._arc(chair)
            recipients = list(dict.fromkeys([*self._boot_alarm_recipients(chair, generation), "jake"]))
            reason = message.strip()  # codex.room_events already redacts and caps every vendor reason at 300
            candidate = self.ref(chair, "candidate") is ref
            what = ("It is being failed and stopped, and its handoff request decides on one fresh retry." if candidate else
                    "The boot ack is still fenced; recover the seat or change its model.")
            db.record(self.room.log, self.room.store, frm="room", to=recipients, kind="say", arc=arc,
                      body=f"{chair} generation {generation} could not boot: {reason} {what}",
                      meta={"event": "boot_vendor_error", "chair": chair, "generation": generation,
                            "vendor_message": reason})
            self._boot_vendor_seen.add(key)  # only a durable alert cancels the timer
            if candidate:
                a = self._ad(chair, ref)             # before the slot is cleared
                self._fail_candidate(chair, ref, "terminal vendor error at boot")
        if candidate:
            self.stopper(lambda: self._stop_failed(chair, a, ref))     # outside the chair lock, as _fail_unacked
        return True

    def _submit_check_for(self, chair, ref, a, text, readiness):
        """oc#270: what proves this ignition's turn started, captured BEFORE it is typed: its digest, the transcript's size
        (so an older user line never counts) and the idle state (busy proves a start only as a flip from idle). None for a
        vendor with no bare-Enter retry: a Codex deliver answers with its turn id already."""
        if not callable(getattr(a, "submit", None)):
            return None
        path = transcript.transcript_path((ref.echo or {}).get("workspace") or self.seating.workspace(chair), ref.session_id)
        try:
            offset = os.path.getsize(path)
        except OSError:
            offset = 0
        return {"sha": prompts.digest(text), "path": path, "offset": offset, "idle_before": readiness == "idle",
                "generation": ref.generation, "session": ref.session_id, "retry_at": None, "refused": None}

    def _witnessed(self, chair, ref, role, v):
        """True when this ignition's turn is seen to have started (see _submit_check_for)."""
        if prompts.prompt_seen(v["path"], v["offset"], None if v.get("wake") else v["sha"]):
            return True
        if v.get("wake") and prompts.activity_seen(v["path"], v["offset"]):      # G11: mid-turn, the wake queued behind it
            return True
        return v["idle_before"] and self.state(Principal(chair, ref.generation, role).address) == "busy"

    def _check_submitted(self, chair):
        """oc#270: a typed ignition is not a started turn. Once it is SUBMIT_RETRY_S old with no witness (a transcript user
        line with its digest, or a flip idle -> busy), send ONE bare Enter, never the text again; SUBMIT_FAIL_S old, say it
        was never submitted. Distinct from not_going's "submitted, no boot ack". Each slot's own ref is read here, so a
        candidate is covered and a replaced or stopping occupant never is."""
        for role in ("candidate", "current"):
            ref = self.ref(chair, role)
            v = getattr(ref, "submit_check", None)
            if not v or ref.stopping or ref.booting is None or ref.ignited is None:
                continue                       # nothing armed, or it is going away, or its boot ack proves it started
            now = float(self.clock())
            if self._witnessed(chair, ref, role, v):
                ref.submit_check = None
            elif v["retry_at"] is None:
                if now - ref.ignited["at"] >= SUBMIT_RETRY_S:
                    self._retry_enter(chair, ref, role, v, now)
            elif now - v["retry_at"] >= SUBMIT_FAIL_S:
                ref.submit_check = None
                self._not_submitted(chair, ref, role, v)

    def _retry_enter(self, chair, ref, role, v, now):
        """The one Enter, under the chair's transition lock (busy: next pass), ownership and witness re-checked first."""
        lock = self._chair(chair)
        if not lock.acquire(blocking=False):
            return
        try:
            if self.ref(chair, role) is not ref or ref.stopping or ref.booting is None \
                    or (ref.generation, ref.session_id) != (v["generation"], v["session"]) \
                    or self._witnessed(chair, ref, role, v):
                return
            v["retry_at"] = now
            self._send_enter(chair, ref, v)
        finally:
            lock.release()

    def _send_enter(self, chair, ref, v, what="ignition"):
        """-> False only when a WAKE's Enter was refused on the pane's lock (shim.ShimBusy: nothing was sent, so the attempt is
        not spent); otherwise None, the Enter went or was refused for another reason."""
        try:
            self._ad(chair, ref).submit(ref.handle)         # oc#264: a candidate's own adapter, not the chair's
        except AdapterError as e:
            if what == "wake" and isinstance(e.__cause__, shim.ShimBusy):
                return False
            v["refused"] = str(e)
            self._event(chair, f"{what}_enter_failed", f"the retry Enter into {chair} was refused: {e}",
                        generation=ref.generation)
        else:
            self._event(chair, f"{what}_enter_retry", f"{chair}'s {what} showed no started turn after "
                        f"{SUBMIT_RETRY_S} s: one more Enter sent", generation=ref.generation)

    def _not_submitted(self, chair, ref, role, v):
        recipients = list(dict.fromkeys([*self._boot_alarm_recipients(chair, ref.generation), "jake"]))
        how = f"the retry Enter was refused ({v['refused']})" if v["refused"] else "one more Enter did not start it"
        db.record(self.room.log, self.room.store, frm="room", to=recipients, kind="say", arc=self.room._arc(chair),
                  body=f"{chair} generation {ref.generation}: its ignition was typed and never submitted: {how}. "
                       "The room has given up on it: recover the seat.",
                  meta={"event": "ignition_not_submitted", "chair": chair, "generation": ref.generation,
                        "role": role, "refused": v["refused"]})

    def _check_wake_submitted(self, chair):
        """P23-8: a typed wake is not a started turn either (10-19: three logged CRs sat in the input box ~10 h). Once
        the wake is SUBMIT_RETRY_S old with no witness (any new user input in the transcript, or a flip idle -> busy), send ONE
        bare Enter, never the text again; WAKE_ALARM_S after arming, say so once. A busy chair gets no Enter: its wake only queues
        behind the turn, so the check ends unjudged. A state that cannot support the Enter fails loud instead of guessing.
        Limits: any new user input proves input progress, not that THIS wake's text was the one submitted. One Enter submits
        our text sitting in the input box; it does not clear a dialog or a draft, and the room cannot
        see the box, so a stale "idle" is not proof the Enter lands. The Enter and the alarm are on the log; a check cleared
        because the chair read busy ends unjudged and writes no event. An Enter refused on the pane's lock (ShimBusy) sent
        nothing and does not spend the attempt: it is tried again each pass until at + SUBMIT_RETRY_S + SUBMIT_FAIL_S, then
        alarms once; an Enter that may have reached the pane (sent, or timed out) is the one attempt."""
        for role in ("candidate", "current", "prev"):
            ref = self.ref(chair, role)
            v = getattr(ref, "wake_check", None)
            if not v or ref.stopping or ref.booting is not None or (ref.generation, ref.session_id) != (v["generation"], v["session"]):
                continue
            now = float(self.clock())
            seen = self.state(Principal(chair, ref.generation, role).address)
            if self._witnessed(chair, ref, role, v):
                ref.wake_check = None
            elif v["retry_at"] is None:
                if now - v["at"] < SUBMIT_RETRY_S:
                    continue
                if v.get("contended") and now - v["at"] >= SUBMIT_RETRY_S + SUBMIT_FAIL_S:
                    ref.wake_check = None           # the lock stayed held to the fixed deadline: no Enter ever reached the pane
                    self._wake_not_submitted(chair, ref, role, "the pane's lock stayed held, so no Enter reached it", v, "lock_held")
                elif seen == "busy":
                    ref.wake_check = None
                elif seen != "idle":
                    ref.wake_check = None
                    self._wake_not_submitted(chair, ref, role, f"its state is {seen!r}, so no Enter was sent", v, "state_not_idle")
                else:
                    self._retry_wake_enter(chair, ref, role, v, now)
            elif now - v["at"] >= WAKE_ALARM_S:
                ref.wake_check = None
                self._wake_not_submitted(chair, ref, role, f"the retry Enter was refused ({v['refused']})" if v["refused"]
                                         else "no submission witness after the retry Enter", v,
                                         "retry_refused" if v["refused"] else "retry_unwitnessed")

    def _retry_wake_enter(self, chair, ref, role, v, now):
        """The one Enter, under the chair's transition lock (busy: next pass), with the same wake still the ref's pending one,
        its occupant unchanged, no witness yet and the pane idle."""
        lock = self._chair(chair)
        if not lock.acquire(blocking=False):
            return
        try:
            if self.ref(chair, role) is not ref or ref.wake_check is not v or ref.stopping or ref.booting is not None \
                    or (ref.generation, ref.session_id) != (v["generation"], v["session"]) \
                    or self.state(Principal(chair, ref.generation, role).address) != "idle" \
                    or self._witnessed(chair, ref, role, v):
                return
            v["retry_at"] = now
            if self._send_enter(chair, ref, v, "wake") is False:
                v["retry_at"], v["contended"] = None, True      # nothing was sent: try again next pass, inside the same deadline
        finally:
            lock.release()

    def _snapshot(self, v, reason):
        """G11: an ALARM-TIME SNAPSHOT for the event's meta, from the armed check `v` alone (its path, offset, generation, session
        and arm time), never a fresh reconstruction. One read; no record content. A hypothesis aid, not a verdict: a line that
        arrived since the last check can show here. A failed read leaves the alarm to go out without it."""
        try:
            return dict(prompts.witness_snapshot(v["path"], v["offset"]), reason=reason, taken_at=float(self.clock()),
                        armed_at=v["at"], generation=v["generation"], session=v["session"])
        except Exception as e:                                 # noqa: BLE001 — the alarm must go out
            return {"read": "failed", "reason": reason, "error": type(e).__name__}

    def _wake_not_submitted(self, chair, ref, role, how, v=None, reason=None):
        """Once per failed wake. An OC chair's stuck wake goes to the owner (nobody else can relay it); any other chair's goes to its
        own room's OC holders, resolved now. incident_to falls back to the room log alone, so the owner is added then. `v` is the
        check that armed it: its alarm-time snapshot rides in the meta."""
        cfg, arc = roomconfig.current(), self.room._arc(chair)
        recipients = ["jake"] if chair in cfg.oc_of(arc) else cfg.incident_to(arc)
        if recipients == ["room"]:
            recipients = ["room", "jake"]
        db.record(self.room.log, self.room.store, frm="room", to=recipients, kind="say", arc=arc,
                  body=f"{chair} generation {ref.generation}: no submission witness was observed for a wake the room sent to its pane: {how}. "
                       "The text may still be sitting in its input box.",
                  meta={"event": "wake_not_submitted", "chair": chair, "generation": ref.generation, "role": role,
                        **({"snapshot": self._snapshot(v, reason)} if v is not None else {})})

    def _watch_boot(self, chair):
        """The boot-ack detector: a booting current occupant or candidate whose spawn is NOT_GOING_S old. The clock is
        the SPAWN, never the ignition's delivery, so an ignition that never landed is caught too (oc g42 27899).
        A handoff CANDIDATE that is due has failed (g60, 9-26: idle once, then no ack for an hour, and nothing ended it):
        it is failed and stopped here, and its request decides on one fresh retry (requests.py). A current occupant is
        only alarmed, as before."""
        for role in ("candidate", "current"):
            ref = self.ref(chair, role)
            if ref is not None and ref.booting is not None and (chair, ref.generation) not in self._boot_vendor_seen:
                due = self.not_going(chair, ref.generation, "boot ack", ref.since, role=role,
                                     state=self.state(Principal(chair, ref.generation, role).address),
                                     screen=isinstance(ref.handle, dict) and bool(ref.handle.get("dir")),
                                     ignition=ref.ignited or {"delivered": False, "error": ref.ignite_error})
                if due and role == "candidate":
                    self._fail_unacked(chair, ref)

    def _fail_unacked(self, chair, ref):
        lock = self._chair(chair)
        if not lock.acquire(blocking=False):
            return                             # a transition holds the chair: the next pass looks again
        try:
            if self.ref(chair, "candidate") is not ref or ref.booting is None:
                return                         # it acked, or another path already failed it
            self._fail_candidate(chair, ref, f"no boot ack in {self._not_going_s(chair, 'boot ack') // 60} min")
        finally:
            lock.release()
        a = self._ad(chair, ref)
        self.stopper(lambda: self._stop_failed(chair, a, ref))

    def ignite(self, chair, role="current", force=False):
        """Deliver a pending ignition once the occupant is idle (or at once with `force`, from deliver). The
        ignition is taken under the lock, so two threads can never both send it. -> the echo, or None."""
        with self._lock:
            ref = self.ref(chair, role)
            a = self._ad(chair, ref)
            if ref is None or ref.stopping or not ref.pending_ignition or a is None or ref.handle is None:
                return None
            readiness = "forced" if force else a.state(ref.handle)
            if readiness not in ("idle", "forced"):
                return None
            text, ref.pending_ignition = ref.pending_ignition, None
        limit, size = getattr(a, "TYPED_MAX", None), len(text.encode("utf-8"))
        if limit is not None and size > limit:
            self._too_long(chair, ref, size, limit)
            return None
        check = self._submit_check_for(chair, ref, a, text, readiness)
        try:
            echo = self._type(chair, ref, a, text, "ignition")
        except Exception:
            with self._lock:
                ref.pending_ignition = text            # the pane refused: it stays pending, never lost
            raise
        took = echo.get("bytes") if isinstance(echo, dict) else None
        ref.ignited = {"delivered": True, "at": float(self.clock()), "bytes": took, "readiness": readiness}
        ref.submit_check = check
        m = ref.booting
        card, ref.sop = ref.sop, None          # the card rode this message only: a later one (after_boot) reports none
        # The manifest's path, sha and count only: the file itself (on disk, per generation) is the entry list (occ R1).
        # What the room saw before it typed, and what the pane took: a stall after this is not the room's delivery (oc#97).
        self._event(chair, "ignition", f"ignited {chair}", generation=ref.generation, readiness=readiness, bytes=took,
                    **({"manifest": m["path"], "sha256": m["sha256"], "count": m["count"], "project": m["project"]}
                       if m else {}),
                    **({"sop_sha256": card["sha256"]} if card and "sha256" in card else
                       {"sop": "unavailable"} if card else {}))
        return echo

    def _too_long(self, chair, ref, size, limit):
        """A typed pane turn over the adapter's TYPED_MAX is refused BEFORE it is typed: past the bound a raw burst loses its
        head silently (orch#220). Its text is already cleared, so this speaks once. One routed say to the incident readers
        (the not_going recipients), safe metadata only. The initial ignition keeps its boot fence and no-ack timeout; a
        promoted successor's handoff step (booting already None) is reported undelivered and gets no new fence."""
        phase = "ignition" if ref.booting is not None else "after_boot"
        what = ("its ignition", "the room did not type it, so the chair has not booted") if phase == "ignition" else \
               ("its handoff instruction after the boot ack", "it was NOT typed, so the chair has not received it")
        db.record(self.room.log, self.room.store, frm="room", to=self._boot_alarm_recipients(chair, ref.generation),
                  kind="say", arc=self.room._arc(chair),
                  body=f"{chair} generation {ref.generation}: {what[0]} is {size} bytes, over the {limit}-byte limit for a "
                       f"typed pane line; {what[1]}",
                  meta={"event": "ignition_too_long", "chair": chair, "generation": ref.generation, "phase": phase,
                        "bytes": size, "limit": limit})

    def since_of(self, address, store):
        """The mail cutoff for an occupant, including the current predecessor lease's opening second."""
        chair, role = self._for(address)
        if role == "current":
            return bridge.mail_floor(store, chair, self.seating.last(chair))
        ref = self.ref(chair, role)
        prev = (self.seating.last(chair) or {}).get("prev") or {}
        if not ref or not prev.get("lease_open") or prev.get("generation") != ref.generation:
            return None
        at = prev.get("at")
        return math.floor(at) if isinstance(at, (int, float)) else None

    def pending(self, chair):
        """The ignition is not done: not yet delivered, or (oc#49) delivered and its canon not yet acked. The bridge
        pass wakes no mail while this holds, so the ack releases it once, on the next pass."""
        ref = self.ref(chair)
        return bool(ref and (ref.pending_ignition or ref.booting))

    def stop_all(self):
        """Daemon shutdown: the app-servers this daemon owns go with it. A pane outlives the daemon by design."""
        for chair, roles in list(self._refs.items()):
            for ref in roles.values():
                a = self._ad(chair, ref)
                if ref is not None and a is not None and getattr(a, "host", None) == "app-server":
                    self._stop(chair, a, ref, "daemon stop")

    # ---- the bridge pass, per chair ------------------------------------------------------------------
    def bridge_pass_done(self, elapsed):
        """Measure the whole poller pass, including lifecycle and prompt work, without changing store revisions."""
        with self._bridge_gate_lock:
            self._bridge_passes += 1
            self._bridge_pass_last_ms = round(elapsed * 1000, 1)

    def bridge_gate_status(self):
        """In-memory diagnostic snapshot; reading it cannot reopen a bridge gate."""
        with self._bridge_gate_lock:
            return {"passes": self._bridge_passes, "last_ms": self._bridge_pass_last_ms,
                    "chairs": {chair: {"skip": row["skip"], "work": row["work"], "fail": row["fail"],
                                       "changed": dict(row["changed"])}
                               for chair, row in self._bridge_gate.items()}}

    def _bridge_mail(self, chair, store, log, arc, relay_root, seated_at, seat):
        """Run the relay/Desk walks on first pass or when mail, relay, seating or carry state changed."""
        cfg = roomconfig.current()
        revisions = {name: store.key_revision(*((("relay", arc),) if keys is None else keys))
                     for name, keys in BRIDGE_GATE_GROUPS.items()}
        addresses = bridge.mail_addresses(chair, cfg, include_room=True)
        revisions["mail"] = store.key_revision(*(("mail_to", arc, address) for address in addresses))
        token = (revisions, seated_at, (seat or {}).get("session_id"), (seat or {}).get("generation"))
        prior = self._bridge_seen.get(chair)
        with self._bridge_gate_lock:
            row = self._bridge_gate.setdefault(chair, {"skip": 0, "work": 0, "fail": 0, "changed": {}})
        if prior and prior[0] == token and prior[1] is cfg:
            with self._bridge_gate_lock:
                row["skip"] += 1
            return
        changed = (["initial"] if prior is None else
                   [name for name, revision in revisions.items() if prior[0][0][name] != revision] +
                   (["seating"] if prior[0][1:] != token[1:] else []) +
                   (["cfg"] if prior[1] is not cfg else []))
        with self._bridge_gate_lock:
            row["work"] += 1
            for name in changed:
                row["changed"][name] = row["changed"].get(name, 0) + 1
        try:
            made = bridge.enqueue(store, log, chair, arc, relay_root, seated_at=seated_at,
                                  occupant_at=bridge.occupant_since(store, chair, seat))
            # settle walks the chair's whole undelivered history (cold reads), and a fresh say is stamped after the floor so
            # it cannot create settle work: it runs on the first pass, on any change but new mail alone, or when enqueue
            # made events (a relay twin can carry an old time). A failed pass keeps the old token, so it retries whole.
            if made or changed != ["mail"]:
                bridge.settle(store, log, chair, arc, seated_at)
        except Exception:
            with self._bridge_gate_lock:
                row["fail"] += 1
            raise
        self._bridge_seen[chair] = (token, cfg)  # an exception leaves the old token to retry; later writes differ next pass

    def _wake_held(self, chair, store, reason, since=None, **fields):
        """orch#105: say why a chair with old waiting mail was not woken this pass. Throttled first, then one read-only scan of
        the mail the Waker would count; a chair with none, or only young mail, records nothing. `fields` are the calling
        branch's own values, so this never recomputes what decides a wake. System kind, no refs: it is not mail."""
        try:
            self._wake_held_look(chair, store, reason, since, fields)
        except Exception as e:                    # noqa: BLE001 — an instrument never stops the pass that carries it
            store.set_error(f"wake_held:{chair}", f"{type(e).__name__}: {e}")
        else:
            store.set_error(f"wake_held:{chair}", None)      # this chair's own clean pass clears this chair's error only

    def _wake_held_look(self, chair, store, reason, since, fields):
        ref = self.ref(chair)
        if ref is None:                           # no occupant: nobody to wake, and nothing here worth a row
            return
        key, now = (chair, ref.generation, reason), self.clock()
        if now < self._held_next.get(key, 0):
            return
        if since is None:
            since = bridge.mail_floor(store, chair, self.seating.last(chair))
        if not since:
            return
        stamps = [t for t in map(bridge.epoch_of, bridge.waiting_mail(store, chair, since, ref.generation, self.mode()).values())
                  if t is not None]
        oldest = now - min(stamps) if stamps else 0
        if oldest < WAKE_HELD_MIN_S:
            self._held_next[key] = now + WAKE_HELD_SCAN_S      # nothing old to say: look again soon, not every pass
            return
        if fields.get("drawn") is True:           # asked for: the witness is read only for a row that is being recorded
            fields["drawn"] = self._pane_drawn(chair)
        # `held_generation`, not `generation`: agenthours folds any system row carrying `generation` into a lifecycle start.
        self._event(chair, "wake_held", f"{chair} holds {len(stamps)} unread, oldest {int(oldest)}s: {reason}",
                    held_generation=ref.generation, reason=reason, unread=len(stamps), oldest_age_s=int(oldest),
                    quiet_s=round(self.quiet_s(chair), 1), **fields)
        self._held_next[key] = now + WAKE_HELD_THROTTLE_S      # only once the row is written: a failed write tries again

    def _prev_wake_held(self, chair, address, prev, store, waker, state, since):
        """P19-93: why a predecessor in a pending OC exchange, holding an old unread prompt, was not typed into this pass. One
        `wake_held` row (slot prev, the predecessor's own address and generation) with its raw state, the idle gate, quiet_s, the room's
        mode and the Waker's own skip reason (bridge.Waker.outcome), so an idle predecessor that was skipped shows the Waker branch.
        Throttled like _wake_held; an instrument, so it never stops the pass and changes no wake."""
        try:
            record = (self.seating.last(chair) or {}).get("prev") or {}
            if since is None or (record.get("exchange") or {}).get("status") != "pending":
                return
            key, now = (address, prev.generation, "prev_wake"), self.clock()
            if now < self._held_next.get(key, 0):
                return
            mode = self.mode()
            # Scanned as Live whatever the mode: Dormant's filter drops the room-authored exchange prompt, the very mail this explains.
            stamps = [t for t in map(bridge.epoch_of, bridge.waiting_mail(store, address, since, prev.generation, "live").values())
                      if t is not None]
            oldest = now - min(stamps) if stamps else 0
            if oldest < WAKE_HELD_MIN_S:
                self._held_next[key] = now + WAKE_HELD_SCAN_S
                return
            outcome, quiet = getattr(waker, "outcome", {}).get(address), round(self.quiet_s(address), 1)
            self._event(chair, "wake_held", f"{address} holds {len(stamps)} unread, oldest {int(oldest)}s: not typed into "
                        f"(state {state}, idle {state == 'idle'}, waker {outcome}, mode {mode}, quiet {quiet}s)",
                        held_generation=prev.generation, slot="prev", address=address, reason="prev_not_typed", state=state,
                        idle=state == "idle", waker=outcome, mode=mode, unread=len(stamps),
                        oldest_age_s=int(oldest), quiet_s=quiet)
            self._held_next[key] = now + WAKE_HELD_THROTTLE_S
        except Exception as e:                    # noqa: BLE001 — an instrument never stops the pass that carries it
            store.set_error(f"prev_wake_held:{chair}", f"{type(e).__name__}: {e}")
        else:
            store.set_error(f"prev_wake_held:{chair}", None)

    def _pane_drawn(self, chair):
        """The status line's `drawn` word for a Claude pane (None: not a pane, or no readable report)."""
        ref = self.ref(chair)
        pane = (getattr(ref, "handle", None) or {}).get("dir") if getattr(self._ad(chair, ref), "vendor", None) == "claude" else None
        return pane_drawn(pane) if pane else None

    def pass_(self, chair, store, log, arc, relay_root, waker):
        """What the bridge does for one chair each pass (moved out of __main__.main)."""
        self._sync_migration(chair, store)
        if self.relay_seated(chair):
            # Its relay seat is declared, so the relay seat is the one reader: the bridge serves this chair nothing (oc _531:
            # the retired oc chair was moving oc's relay mail to read\ behind the retaken relay seat).
            self._bridge_seen.pop(chair, None)
            self._wake_held(chair, store, "relay_seated")
            return
        seat = self.seating.last(chair)
        seated_at = bridge.mail_floor(store, chair, seat)
        if seated_at:
            self._bridge_mail(chair, store, log, arc, relay_root, seated_at, seat)
        # The lifecycle upkeep never waits on a chair another transition holds (a spawn can take ~15 s); it tries
        # again next pass. Inside the lock each step claims its own ref, so a close here and a wrap elsewhere
        # cannot both write.
        self._check_submitted(chair)            # oc#270: a typed ignition that never started a turn
        self._check_wake_submitted(chair)       # P23-8: the same for a typed wake
        self._watch_boot(chair)                 # oc#88: the one not-going alarm's boot-ack detector
        lock = self._chair(chair)
        if lock.acquire(blocking=False):
            try:
                self._advance(chair)
                self._promote_waiting(chair)
                prev = self.ref(chair, "prev")
                if prev is not None and self.state(Principal(chair, prev.generation, "prev").address) == "gone":
                    record = (self.seating.last(chair) or {}).get("prev") or {}
                    if not record.get("exchange") or self.exchange_unavailable(
                            chair, record["exchange"]["request"], prev.generation, record["exchange"]["successor"]):
                        self.close_lease(chair, "prev exited")
            finally:
                lock.release()
        prev = self.ref(chair, "prev")
        if prev is not None:
            address = Principal(chair, prev.generation, "prev").address       # the one builder of `<chair>.prev`
            state, since = self.state(address), self.since_of(address, store)
            # G111: the current chair's rule, idle or a busy occupant quiet for QUIET_WAKE_S, else a busy predecessor never gets its exchange prompt.
            typed = waker.pass_(store, log, address, arc, idle=self.wakeable(address, state),
                                since=since, generation=prev.generation, session=prev.session_id)
            if typed is not None and state != "idle":
                self._active[address] = self.clock()      # a forced wake starts a new quiet epoch: one per epoch, not per pass
            if typed is None:
                self._prev_wake_held(chair, address, prev, store, waker, state, since)
        seen = self.state(chair)
        if seen not in LIVE:
            # `state` is the adapter's raw word (None: no report; unreadable; gone), `drawn` the statusline witness beside it.
            self._wake_held(chair, store, f"state_{seen or 'none'}", seated_at, state=seen, drawn=True)
            return
        if self.pending(chair):
            # A fresh chair's first delivery is its ignition, whatever mail waits (p1 §2.1). A pane may be at its
            # trust dialog until it is idle, so the ignition waits for that, and so does the mail.
            self._wake_held(chair, store, "pending_ignition", seated_at, state=seen)
            if seen == "idle":
                self.ignite(chair)
            return
        # The generation, so a migration's sealed set reaches only the occupant it was sealed to (cc2 `_156`).
        ref = self.ref(chair)
        if self._codex(chair):
            batches.settle_progress(store, log, chair, arc, ref.generation, ref.session_id,
                                    epoch=batches.door_epoch(store, chair))
            self._steer_settle(chair, store, log, arc, ref, self._ad(chair, ref))
        wakeable = self.wakeable(chair, seen)
        held = wakeable and self._claim_hold(chair, ref, seen, store)
        try:
            # G50: a busy Codex chair with an unresolved claim is not woken at all: no wake, no second batch, mail stays
            # unannounced so it wakes after the claim resolves (its turn ending normally acks it) or OC releases it.
            typed = None if held else waker.pass_(store, log, chair, arc, idle=wakeable, since=seated_at,
                                                  generation=ref.generation, session=ref.session_id)
        finally:
            self._steer_pending.pop(chair, None)      # made for this pass's delivery only, whatever the Waker did
            self._steer_wanted.discard(chair)
        if typed is None:                         # the Waker is told apart: not allowed to type, or reached and typed nothing
            self._wake_held(chair, store, "unresolved_claim" if held else "waker_none" if wakeable else "not_wakeable", seated_at,
                            state=seen, wakeable=wakeable, drawn=True)
        if typed is not None and seen != "idle":
            self._active[chair] = self.clock()        # a forced wake starts a new quiet epoch: one per epoch, not per pass
