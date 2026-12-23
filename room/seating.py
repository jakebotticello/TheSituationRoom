"""The room's own chairs: which are configured, what each was last spawned as, and its roster row.

    Seating(path).record(echo)        after a spawn: remember the chair's session id and workspace
    Seating.last(chair)               the last spawn echo kept, or None
    Seating.merge(relay_rows)         the roster with one ROOM row per configured chair

A room row is {origin: "room", chair, instance, arc, vendor, session_id, state, can[], ...}:

    no occupant: never spawned, its      state vacant     can [spawn]   nothing to resume: a vacated row
      stop was proven (vacated), or no                                  carries `vacated`, a migration's
      session (a migration's first write)                               row its `migration`
    a stop is claimed, not yet proven    state stopping   can []        nothing goes over it until the
                                                                        stop proves itself or fails
    its shim is gone or exited           state detached   can [resume, spawn]
    no pane report yet, spawned under    state starting   can []
      STARTING_S ago
    no pane report, the vendor lists it  the vendor's     can []        but `starting` where the vendor
                                           word                         says idle: never idle unwitnessed
    up, this pane has not drawn          state starting   can []        it may be at the trust dialog,
                                                                        and a wake would type into it
    up, drawn, the vendor says idle      state idle       can []
    up, drawn, the vendor says anything  state busy       can []        never guessed idle
      else, or does not list the session
    the pane report could not be read    the last state   the last can  one pass: the shim replaces it
                                                                        atomically, so a failed read is
                                                                        a moment, not a death

The Claude pane's own witnesses (up, past its dialog, idle) live beside ClaudeAdapter in adapter.py.

A chair's session id is known before Claude is up (spawn passes --session-id), so the join is by
session id and never by name: three live sessions can be called `oc`.
"""
import json
import os
import threading
import time

from . import config, roomconfig

STARTING_S = 60
KEEP = ("chair", "action", "session_id", "workspace", "pid", "child_pid", "at", "wt_window", "runtime", "rollout",
        "generation", "prev", "model", "launch", "vendor")      # vendor: what made session_id, so an archive never trusts the adapter now seated


def generation_of(row):
    """A chair's current generation from its seating record: 0 when there is none (unseated), and 1 for a record from
    before generations, which names none. The ONE owner of that rule: occupancy and the roster both call it (occ D2)."""
    return (row.get("generation") or 1) if row else 0


def _can(state):
    """What the owner may do to a seated chair in this state: a detached one can be resumed or respawned, nothing else can."""
    return ["resume", "spawn"] if state == "detached" else []


def _state_of(seen, agent, last, was, now):
    """(state, can) for a seated chair, from its adapter's one word `seen` (adapter.STATES), the vendor's roster
    row `agent`, the seating record `last` and the state `was` last shown for this session."""
    if seen == "unreadable":
        # A false `detached` would offer Spawn on an occupied chair: keep what was last known.
        state = was or "starting"
        return state, _can(state)
    if seen not in (None, "gone"):
        return seen, []
    if seen is None and agent:
        # No pane has reported: the vendor's word stands, except idle, which needs the pane too.
        status = agent.get("status") or "unknown"
        return ("starting" if status == "idle" else status), []
    if seen is None and now - (last.get("recorded") or 0) < STARTING_S:
        return "starting", []
    return "detached", _can("detached")


class Seating:
    def __init__(self, path=None, chairs=None, arc=None, clock=time.time, on_detach=None, witness=None):
        self.path = str(path or config.SEATING)
        self._chairs = tuple(chairs) if chairs is not None else None     # a test's fixed set; None: the live registry
        # chair -> its one adapter (room/adapter.py); __main__ binds them. It names the vendor, the lane and what
        # the chair can do. The witness is the room's Occupancy, which holds each occupant's handle.
        self.adapters = {}
        self.arc = arc or config.ROOM_ARC
        self.clock = clock
        # `merge` is the only place the room learns a chair's session is gone, so it records the death once,
        # when live flips to gone. __main__ passes the recorder.
        self.on_detach = on_detach
        # The vendor's status per session id, from the last roster pass. Empty until the first one, so a
        # chair is never idle before the vendor has spoken.
        self._vendor = {}
        self.witness = witness or (lambda chair: None)            # __main__ binds Occupancy.state
        # chair -> the roles it holds, from the rules; __main__ binds it once the rules are loaded.
        self.roles_of = lambda chair: ()
        self._live = {}
        self._lock = threading.Lock()
        self._rows = self._load()

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    @property
    def chairs(self):
        """The configured chairs, asked on every read: a seat added or removed (oc#50) is in the next roster pass."""
        return self._chairs if self._chairs is not None else tuple(roomconfig.current().chairs)

    def vendor_status(self, session_id):
        """The vendor's status for a session, from the last roster pass, or None."""
        return self._vendor.get(session_id)

    def configured(self, chair):
        return chair in self.chairs

    def record(self, echo):
        row = {k: echo.get(k) for k in KEEP}
        row["recorded"] = self.clock()
        with self._lock:
            rows = dict(self._rows)                       # built, saved, then published (A1): a failed save changes nothing
            # A burned candidate's number stays burned across a resume: generations only move up.
            old = rows.get(echo["chair"]) or {}
            if generation_of(old) == generation_of(row) and old.get("idle_busy"):
                row["idle_busy"] = old["idle_busy"]
            row["generation_started_at"] = (old.get("generation_started_at") or old.get("at")) \
                if generation_of(old) == generation_of(row) else echo.get("at")
            high = old.get("generation_high")
            if high:
                row["generation_high"] = max(high, generation_of(row))
            if old.get("migration") and old["migration"].get("state") != "aborted":
                row["migration"] = old["migration"]       # a spawn is the seal's moment, not the migration's end;
                                                          # an ABORTED one is over: a later admission must not inherit its handback
            for kept in ("retired", "hold"):              # a kept or held pane is not the occupant's: a new record keeps it
                if old.get(kept):
                    row[kept] = old[kept]
            rows[echo["chair"]] = row
            self._save(rows)
            self._rows = rows
        return row

    def update(self, chair, **fields):
        """Change fields of a chair's row in one atomic write. A chair with no row gets one."""
        with self._lock:
            row = dict(self._rows.get(chair) or {"chair": chair})
            row.update(fields)
            rows = {**self._rows, chair: row}
            self._save(rows)                              # published only once it is on disk (A1)
            self._rows = rows
            return dict(row)

    def _save(self, rows):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(rows, fh, indent=1)
        os.replace(tmp, self.path)

    def last(self, chair):
        with self._lock:
            row = self._rows.get(chair)
            return dict(row) if row else None

    def workspace(self, chair):
        """The chair's tree: room.toml's when it names one, else where it was last spawned, else its own work folder."""
        c = roomconfig.current().chairs.get(chair)
        if c is not None and c.workspace:
            return c.workspace
        row = self.last(chair)
        return (row or {}).get("workspace") or str(config.CHAIRS_ROOT / chair / "work")

    def _transition(self, chair, sid, state):
        """One `detached` event per death, never one per roster pass."""
        was = self._live.get(chair)
        self._live[chair] = (sid, state)
        if self.on_detach and state == "detached" and was is not None and was[0] == sid and was[1] != "detached":
            try:
                self.on_detach(chair, sid, was[1])
            except Exception:        # noqa: BLE001 — a recorder that fails must not stop the roster
                pass

    def merge(self, relay_rows):
        """The roster the owner sees: a room row per configured chair, then every other row."""
        live = {r.get("session_id"): r for r in relay_rows if r.get("session_id")}
        self._vendor = {sid: r.get("status") for sid, r in live.items()}
        taken = set()
        out = [self._row(chair, live, taken) for chair in self.chairs]
        return out + [r for r in relay_rows if r.get("session_id") not in taken]

    def _row(self, chair, live, taken):
        """One configured chair's room row. A session the row claims is added to `taken`."""
        last, a = self.last(chair), self.adapters.get(chair)
        row = {"origin": "room", "chair": chair, "instance": chair,
               "arc": roomconfig.current().arc_of(chair) or self.arc,
               "seat": getattr(a, "seat", None), "vendor": getattr(a, "vendor", None), "lane": getattr(a, "lane", None),
               "capabilities": a.capabilities() if a else {}, "session_id": None, "state": "vacant",
               "can": ["spawn"], "declared": True, "unread": None, "spawned_at": None,
               "roles": list(self.roles_of(chair))}
        if not last:
            return row
        if last.get("vacated"):
            # Its stop was proven (oc _801): empty until the next spawn, whose record replaces this row.
            suspended = (last["vacated"].get("how") == "idle timeout" and last["vacated"].get("resume") is True
                         and last["vacated"].get("generation") == generation_of(last) and last.get("session_id")
                         and not last.get("fresh_required"))
            return dict(row, vacated=last["vacated"], generation=generation_of(last),
                        idle_busy=last.get("idle_busy"),
                        idle_suspended=last["vacated"] if suspended else None,
                        can=["resume", "spawn"] if suspended else row["can"])
        sid = last.get("session_id")
        if not sid:
            # A record with no session never had an occupant (a migration's first write, or its abort): empty, never
            # `detached`, and Spawn only, since there is nothing to resume (Fable seating F3).
            return dict(row, **({"migration": last["migration"]} if last.get("migration") else {}))
        agent = live.get(sid)
        prev = last.get("prev") or {}
        # `model`: the occupant's EFFECTIVE model from its spawn echo (oc#40 slice 1), None for a record from before it
        row.update(session_id=sid, spawned_at=last.get("generation_started_at") or last.get("at"),
                   idle_busy=last.get("idle_busy"),
                   pid=last.get("pid"), cwd=last.get("workspace"),
                   generation=generation_of(last), model=last.get("model"),
                   lease={"generation": prev.get("generation")} if prev.get("lease_open") else None)
        if agent:
            taken.add(sid)
            row.update(name=agent.get("name"), last_event_age_s=agent.get("last_event_age_s"),
                       started_at=agent.get("started_at"), transcript=agent.get("transcript"), unread=agent.get("unread"))
        was = self._live.get(chair)
        state, can = _state_of(self.witness(chair), agent, last, was[1] if was and was[0] == sid else None, self.clock())
        if last.get("stopping"):
            # A stop is claimed and not yet proven: the occupant is still this one, and nothing may be done over it.
            state, can = "stopping", []
        row.update(state=state, can=can)
        if last.get("stop_failed"):
            row["stop_failed"] = last["stop_failed"]  # it did not prove itself: still this occupant, stop it again
        self._transition(chair, sid, state)
        return row
