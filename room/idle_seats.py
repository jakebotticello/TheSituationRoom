"""Stop continuously idle room occupants; resume only vacancies this policy owns, on original wake-eligible mail."""
import copy
import time

from . import batches, bridge, db, desk, roles, roomconfig
from .occupancy import Refused

SCAN_S = 30
EXEMPT = frozenset({"OC", "STEW", "DESK", "VAL"})


def busy_mark(cfg, chair, row):
    mark = row.get("idle_busy") or {}
    actor, target = cfg.chairs.get(mark.get("by")), cfg.chairs.get(chair)
    if not (mark.get("busy") is True and mark.get("generation") == row.get("generation", 1) and actor and target
            and cfg.arc_of(mark["by"]) == cfg.arc_of(chair)):
        return False
    if roles.has_behavior(actor.roles, "manages_seats"):
        return True
    return (roles.has_behavior(actor.roles, "manages_team") and target.roles == ("ENG",)
            and actor.team is not None and actor.team == target.team == mark.get("team"))


class Watch:
    def __init__(self, occupancy, jobs, origin, *, activity_at, worktrees_of, runs_of, handoffs_of, ready,
                 asks_of=None, now=time.monotonic):
        self.o, self.jobs, self.origin = occupancy, jobs, origin
        self.store, self.log = occupancy.room.store, occupancy.room.log
        self.activity_at, self.worktrees_of = activity_at, worktrees_of
        self.runs_of, self.handoffs_of, self.ready, self.now = runs_of, handoffs_of, ready, now
        self.asks_of = asks_of or (lambda: desk.open_set(self.store))
        self._idle, self._attempted, self._mail_seen = {}, {}, {}
        self._next_scan = 0
        self._asks_key, self._asks = None, set()
        self._unavailable("not_scanned")

    def _unavailable(self, reason, *, ready=None, error=None):
        self._snapshot = {"available": False, "ready": ready, "reason": reason, "error": error,
                          "idle_stop_minutes": None, "sampled_at": None, "rows": []}

    def snapshot(self):
        """A copy of the last complete scan, never a new eligibility evaluation. Timers are as of sampled_at."""
        out = copy.deepcopy(self._snapshot)
        at = out.pop("_at", None)
        out["scan_age_s"] = round(max(0, self.now() - at), 3) if at is not None else None
        return out

    def _open_asks(self, cfg):
        token = (self.store.key_revision(("desk",)), id(cfg))
        if token != self._asks_key:
            asks, answers = self.asks_of()
            self._asks = {ev.get("from") for ev in asks if desk._ask_row(ev, answers)["open"]}
            self._asks_key = token
        return self._asks

    def _shared(self, cfg):
        owners = set(self.worktrees_of().values())
        runs = self.runs_of()
        if any(not isinstance(r.get("chair"), str) for r in runs):
            raise ValueError("a test-run hold has no chair")
        launching = {r["chair"] for r in self.jobs.report()["running"]}
        return owners, {r["chair"] for r in runs}, self._open_asks(cfg), launching

    def _eligible(self, chair, cfg, shared, decision=None):
        o, ref = self.o, self.o.ref(chair)
        if decision is not None:
            decision["generation"] = ref.generation if ref is not None else None

        def blocked(reason):
            if decision is not None:
                decision["reason"] = reason
            return None

        if ref is None:
            return blocked("no_occupant")
        if EXEMPT.intersection(cfg.roles_of(chair)):
            return blocked("protected_role")
        if o.relay_seated(chair):
            return blocked("relay_seated")
        if ref.stopping:
            return blocked("stopping")
        if not ref.session_id:
            return blocked("no_session")
        if ref.handle is None:
            return blocked("no_handle")
        if ref.booting is not None:
            return blocked("booting")
        if ref.submit_check is not None:
            return blocked("submit_check")
        if ref.wake_check is not None:
            return blocked("wake_check")
        if o.pending(chair):
            return blocked("pending")
        if o.launching(chair):
            return blocked("launching")
        if o.migrating(chair):
            return blocked("migrating")
        if o.ref(chair, "candidate"):
            return blocked("candidate")
        if o.ref(chair, "prev"):
            return blocked("predecessor")
        if self.handoffs_of(chair):
            return blocked("handoff")
        if o.state(chair) != "idle":
            return blocked("not_idle")
        for held, reason in zip(shared, ("worktree", "test_run", "open_ask", "launch_job")):
            if chair in held:
                return blocked(reason)
        if o.approvals and o.approvals.outstanding(chair):
            return blocked("approval")
        if any(r.get("chair") == chair for r in o.chairs.claims().values()):
            return blocked("approval_claim")
        row = o.seating.last(chair) or {}
        if busy_mark(cfg, chair, row):
            return blocked("busy_mark")
        if batches.unresolved(self.store, chair):
            return blocked("delivery_batch")
        names = roomconfig.address_names(chair)
        if any(bridge._wakes(ev, chair, names) for ev in
               bridge.unread(self.store, chair, o.since_of(chair, self.store), ref.generation)):
            return blocked("unread_mail")
        if decision is not None:
            decision["eligible"] = True
        return (ref.generation, ref.session_id, ref.since, o.idle_activity(chair), self.activity_at(chair))

    def _mail(self, chair, row):
        return bridge.waiting_mail(self.store, chair, bridge.mail_floor(self.store, chair, row),
                                   self.o.generation(chair), self.o.mode())

    def _resume(self, chair, cfg):
        o = self.o
        row = o.seating.last(chair) or {}
        vacated = row.get("vacated") or {}
        marker = (o.generation(chair), row.get("session_id"), vacated.get("at"))
        addresses = bridge.mail_addresses(chair, cfg, include_room=True)
        revision = self.store.key_revision(*(("mail_to", cfg.arc_of(chair), a) for a in addresses))
        if any(roomconfig.ROLE_ADDRESS.fullmatch(a) and bridge.role_arc(a[1:], cfg.arc_of(chair)) == "*"
               for a in addresses):
            revision = max(revision, self.store.key_revision(("mail",)))
        token = (marker, revision, self.store.key_revision(*bridge.CARRY_KEYS, *bridge.SEAT_KEYS), id(cfg), o.mode())
        if self._mail_seen.get(chair) == token:
            return
        mail = self._mail(chair, row)
        if not mail:
            self._mail_seen[chair] = token
            return
        trigger = max(mail, key=lambda i: int(i.rsplit(":", 1)[-1]))
        attempt = (marker, trigger)
        if self._attempted.get(chair) == attempt:
            self._mail_seen[chair] = token
            return

        def guard():
            current = o.seating.last(chair) or {}
            current_marker = (o.generation(chair), current.get("session_id"), (current.get("vacated") or {}).get("at"))
            if current_marker != marker or not o.idle_vacancy(chair) or not self._mail(chair, current):
                raise Refused(f"{chair}: automatic resume no longer owns this vacancy or its mail")

        def work():
            try:
                return o.spawn(chair, self.origin, resume=True, vacant_only=True, by="room", guard=guard)
            except Exception as e:
                o._tell_oc(chair, f"{chair} idle resume failed: {type(e).__name__}: {e}", "idle_resume_failed")
                raise

        _, running = self.jobs.start(chair, "idle resume", work)
        if not running:
            self._attempted[chair] = attempt
            self._mail_seen[chair] = token

    def _consider_stop(self, chair, cfg, shared, now):
        decision = {"chair": chair, "generation": None, "eligible": False, "reason": None,
                    "reset": [], "idle_s": None, "remaining_s": None,
                    "stop_attempted": False, "stop_claim": "not_attempted", "stop_proven": None}
        stamp = self._eligible(chair, cfg, shared, decision)
        if stamp is None:
            if self._idle.pop(chair, None) is not None:
                decision["reset"] = ["blocked"]
            return decision
        previous = self._idle.get(chair)
        since = previous[1] if previous and previous[0] == stamp else now
        fields = ("generation", "session", "since", "occupancy_activity", "transcript_activity")
        decision["reset"] = ([name for name, old, new in zip(fields, previous[0], stamp) if old != new]
                             if previous else ["first_eligible"])
        decision.update(idle_s=round(now - since, 3), remaining_s=round(max(0, cfg.idle_stop_minutes * 60 - (now - since)), 3))
        self._idle[chair] = (stamp, since)
        if now - since < cfg.idle_stop_minutes * 60:
            decision["reason"] = "waiting_timeout"
            return decision

        def guard(chair=chair, stamp=stamp):
            current = roomconfig.current()
            if (current is not cfg or self._eligible(chair, current, self._shared(current)) != stamp
                    or self.now() - since < current.idle_stop_minutes * 60):
                raise Refused(f"{chair}: idle eligibility changed before the stop claim")

        self._idle.pop(chair, None)
        decision.update(reason="timeout", stop_attempted=True, stop_claim="attempted")
        try:
            self.o.suspend_idle(chair, stamp[0], guard)
        except Refused:
            decision["stop_claim"] = "refused"
        else:
            decision["stop_claim"] = "accepted"   # the asynchronous finish is not evidence this scan observes
        return decision

    def pass_(self):
        try:
            self._pass()
        except Exception as e:
            self._unavailable("scan_error", error=type(e).__name__)
            raise

    def _pass(self):
        if not self.ready():
            self._unavailable("not_ready", ready=False)
            return
        cfg, o = roomconfig.current(), self.o
        chairs = set(cfg.chairs)
        for chair in list(self._attempted.keys() | self._mail_seen.keys()):
            # A resume Flight temporarily owns the vacancy. Keep its trigger even if that launch later fails.
            if chair not in chairs:
                self._attempted.pop(chair, None)
                self._mail_seen.pop(chair, None)
        for chair in sorted(chairs):
            if o.idle_vacancy(chair):
                self._resume(chair, cfg)
        now = self.now()
        if now < self._next_scan:
            return
        self._next_scan = now + SCAN_S
        try:
            shared = self._shared(cfg)
        except Exception:
            self._idle.clear()
            raise
        for chair in set(self._idle) - chairs:
            del self._idle[chair]
        rows = [self._consider_stop(chair, cfg, shared, now) for chair in sorted(chairs)]
        self._snapshot = {"available": True, "ready": True, "reason": None, "error": None,
                          "idle_stop_minutes": cfg.idle_stop_minutes, "sampled_at": db.utc_now(), "_at": now, "rows": rows}
