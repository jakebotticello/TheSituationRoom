"""The silence alarm (oc#33, as the owner set it, room:14514: "The only silence alarm is for OC when the room has gone quiet
for 30 minutes. Throwing this at each seat is not ok."; oc room:14544): when NO chair has done anything for QUIET_S, the
room wakes the seated OC ONCE (in Live; Away recurs, see MODES), with one line naming who holds open work. It never wakes
any other chair.

    s = Silence(store, log, arc, reachable=..., seat_of=..., turn_at=..., ready=...)
    s.pass_()                 the daemon tick's poll: -> the event it recorded (a wake or a pending alarm), or None
    settings() / save()       the owner's cockpit override (state/silence.json {minutes, enabled}) over room.toml's quiet_min;
                              enabled=false silences the wake AND the pending alarm, and leaves the dedupe untouched

THE ROOM IS QUIET when no chair has posted (any non-system event from it on this arc), made a board disposition, or moved
its turn (its newest activity-stream item, `turn_at`) for QUIET_S. Every chair counts, OC included: an OC at work is not
asleep. Only the room's own authors (room, jake, all, doorbell) and system events never count, so the alarm's own mail
never resets it. It fires whether or not the board has open work: the overnight failure (owner room:11607) is a room where
everyone finished and nobody was re-tasked, board empty or not.
THE LINE says how long the room has been quiet and who holds open work: each claim-holder with its claims
(board.build_board's `claimed_by`, occ S1), plus how many open items nobody has claimed, or "no open work".
DEDUPE (Live), durable because it is in the log and replayed at boot: each delivered wake records the room's `since`. A
pass alarms only when the room's `since` is NEWER than the one recorded, so real activity re-arms it and nothing else does
(occ G1; Fable F2: after a restart turn_at is empty, so `since` is never newer than what was recorded).
DELIVERY: to the current OC holder, resolved at send time, and only if it is a live ROOM occupant (`reachable`, the
occupancy half: this wake is db.record mail, which never crosses to a relay seat). With none, the episode stays PENDING:
one durable, visible `silence_pending` alarm per episode state, and the dedupe key is NOT spent. When a room-reachable OC
is seated with the episode still live, it gets exactly one wake (cxc2 room:11566).
MODES (mode.py): DORMANT is silent: no wake and no pending alarm, and nothing is spent. AWAY (P11-5) replaces the
once-per-episode dedupe with a cap: a quiet room wakes the OC again once AWAY_TICK_S has passed since the newest delivered
`silence_summary`, read from the log, so a restart cannot fire a catch-up burst. The OC's woken turn is activity, so the
room must be quiet for QUIET_S again first: the cadence is the larger of the two, and a quiet_min override above 30
stretches it. The cap is global, so it also holds a NEW episode (and a pending alarm) inside the tick after a summary; that
shows only when quiet_min is overridden below 30, and is the intended limit on Away's wakes (QCA, room:178988).
IDLE (orch#556): once an Away wake finds no open work, the next one waits quiet_s as usual, and each further idle wake
doubles the gap (quiet_s * 2**min(n, BACKOFF_CAP), n = the wake's idle count, 0 at the first idle wake) while the board stays
empty and nothing has cleared it; the OC's own reply does not clear it.
"""
import functools
import time
from datetime import datetime, timezone

from . import board, clock, config, db, desk, jsonstore, roles, roomconfig, steward_emit

QUIET_S = 30 * 60
AWAY_TICK_S = 30 * 60               # Away: at most one wake per this long while the room stays quiet
BACKOFF_CAP = 3                     # an unchanged owner wait (Live) or an idle board (Away): the gap is quiet_s * 2**min(n, 3), n from 0
NOT_CHAIRS = frozenset(roomconfig.RESERVED | {"doorbell"})       # the room's own authors: never a chair's activity
ROOM = "room"                       # the one line in `sinces`: the room's quiet
PATH = config.STATE / "silence.json"        # The owner's cockpit override {minutes, enabled}; room.toml is the default


def check(minutes, enabled):
    """Raise ValueError naming what is wrong with a silence setting; the one rule the file and the POST share."""
    lo, hi = roomconfig.SILENCE_QUIET_RANGE
    if isinstance(minutes, bool) or not isinstance(minutes, int) or not lo <= minutes <= hi:
        raise ValueError(f"minutes must be a whole number, {lo} to {hi}, got {minutes!r}")
    if not isinstance(enabled, bool):
        raise ValueError(f"enabled must be true or false, got {enabled!r}")


def settings(default_min, path=None):
    """{minutes, enabled, source}: source is "toml" (no override file), "state" (the owner's override) or "error". An override
    that cannot be read or fails `check` is never taken for the owner's word: it reads as the room.toml default with the alarm
    ON, source "error" and `error` naming why."""
    default = {"minutes": default_min, "enabled": True}
    try:
        raw = jsonstore.load(path or PATH, strict=True)
        if set(raw) != {"minutes", "enabled"}:
            raise ValueError(f"expected exactly minutes and enabled, got {sorted(raw)}")
        check(raw["minutes"], raw["enabled"])
    except FileNotFoundError:
        return {**default, "source": "toml"}
    except (OSError, ValueError) as e:
        return {**default, "source": "error", "error": f"{path or PATH}: {e}"}
    return {"minutes": raw["minutes"], "enabled": raw["enabled"], "source": "state"}


def save(minutes, enabled, path=None):
    check(minutes, enabled)
    jsonstore.write_atomic(path or PATH, {"minutes": minutes, "enabled": enabled})


def open_items(store, arc):
    """[(key, lede, claimed_by or None)] of the items open (TO BUILD) on `arc`'s board: the board's own fold."""
    out = []
    for b in board.build_board(board.events(store), store.roster)["boards"]:
        for it in b["items"]:
            if it["section"] == "tobuild" and it.get("project") == arc:
                out.append((it["key"], it.get("lede") or "", it.get("claimed_by")))
    return sorted(out)


def claims(store, arc, items=None):
    """{chair: [keys]} of the items open on `arc`'s board that the chair claimed (`claimed_by`, occ S1). The ONE
    derivation: the alarm's episode calls it too, so the pins test the code that decides (occ Q1)."""
    out = {}
    for key, _, who in (open_items(store, arc) if items is None else items):
        if who:
            out.setdefault(who, []).append(key)
    return out


def last_activity(events, who, arc=None):
    """Epoch of the newest post or board op by `who` (one author, or a set of them) on `arc` (None: any), or None. A
    system event is not activity, except an author's own board disposition (board.record writes those as system)."""
    authors = {who} if isinstance(who, str) else set(who)
    newest = None
    for e in events:
        if e.get("from") not in authors:
            continue
        if arc is not None and e.get("arc") not in (None, arc):
            continue
        m = e.get("meta") or {}
        if e.get("kind") == "system" and m.get("event") != "board":
            continue
        t = clock.epoch(e.get("ts"))
        if t is not None and (newest is None or t > newest):
            newest = t
    return newest


def _iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _mins(seconds):
    return f"{int(seconds // 60)} min"


class Silence:
    def __init__(self, store, log, arc, reachable=None, seat_of=None, turn_at=None, quiet_s=QUIET_S, now=time.time,
                 ready=None, mode=None):
        """`reachable(chair)`: a live ROOM occupant (Approvals.room_reachable): only such an OC can be woken.
        `seat_of(chair)`: "room chair" | "relay seat" | "not seated", naming an OC that cannot be woken in the pending
        alarm. `turn_at(chair)`: epoch of the
        chair's newest activity-stream item, or None. `ready()`: the room knows who is reachable (occupancy built, boot
        resume done); until then no pass judges anything (Fable F1). `quiet_s`: room.toml [silence] quiet_min."""
        self.store, self.log, self.arc = store, log, arc
        self.reachable = reachable or (lambda chair: False)
        self.seat_of = seat_of or (lambda chair: "room chair" if self.reachable(chair) else "not seated")
        self.turn_at = turn_at or (lambda chair: None)
        self.ready = ready or (lambda: True)
        self.mode = mode or (lambda: "live")      # the room's mode (mode.py): Dormant is silent, Away re-fires at most every AWAY_TICK_S, with idle backoff, Live once per episode
        self.default_quiet_s, self.quiet_s, self.now = quiet_s, quiet_s, now

    # ---- what the log says was already raised --------------------------------------------------------------------
    def _recorded(self, events, event):
        """{line: the newest `since` any `event` recorded for it}. None (no activity at all) reads as -inf."""
        out = {}
        for e in events:
            m = e.get("meta") or {}
            if e.get("from") == "room" and m.get("event") == event and e.get("arc") == self.arc:
                for line, since in (m.get("sinces") or {}).items():
                    at = float("-inf") if since is None else since
                    out[line] = max(out.get(line, at), at)
        return out

    @staticmethod
    def _newer(sinces, recorded):
        return any(line not in recorded or (float("-inf") if s is None else s) > recorded[line]
                   for line, s in sinces.items())

    def _arc_chairs(self, events):
        """The chairs whose turns count here: this arc's. A chair the registry puts in another arc has its turn_at read nowhere, or a
        project the room hosts beside this one would keep this alarm quiet (P37-3). An author the registry doesn't know (a relay
        seat) still counts: its posts are arc-scoped by last_activity and its turn_at is empty."""
        cfg = roomconfig.current()
        return {c for c in ({e.get("from") for e in events if e.get("from")} | set(cfg.chairs)) if cfg.arc_of(c) in (None, self.arc)}

    # ---- the one episode: the room gone quiet ----------------------------------------------------------------------
    def _episode(self, events, now, items):
        """({"room": since}, [the one line]) when no chair has done anything for QUIET_S, else ({}, []). `items`: pass_'s
        one-fold-per-pass memo of open_items."""
        chairs = self._arc_chairs(events) - NOT_CHAIRS
        left_dormant = [clock.epoch(e.get("ts")) for e in events if e.get("from") == "room" and e.get("arc") == self.arc
                        and (e.get("meta") or {}).get("event") == "mode" and e["meta"].get("was") == "dormant"]
        seen = [t for t in [last_activity(events, chairs, self.arc)] + [self.turn_at(c) for c in chairs] + left_dormant
                if t is not None]
        since = max(seen) if seen else None
        if since is not None and now - since < self.quiet_s:
            return {}, []
        quiet = f"the room has been quiet {_mins(now - since)}" if since is not None else "no chair activity on record"
        return {ROOM: since}, [f"{quiet}; open work: {self._work(items)}"]

    def _staffed(self, chair):
        return self.reachable(chair) or self.seat_of(chair) != "not seated"

    def _tell_steward(self, items):
        """G28 S2: a recorded alarm reaches the Steward only with unstaffed work, an open item nobody claimed or one whose claimant nobody
        can reach. The alarm is durable before this runs; the send is steward_emit's, off this thread."""
        items = items()
        unclaimed = sum(1 for _, _, who in items if not who)
        if unclaimed or not all(self._staffed(chair) for chair in claims(self.store, self.arc, items)):
            steward_emit.emit(self.log, self.store, self.arc, "silence", {"quiet_min": self.quiet_s // 60, "unclaimed_items": unclaimed,
                                                                           "claimed_items": len(items) - unclaimed})

    def _work(self, items):
        """Who holds open work. A claimant nobody can reach (not a live room chair, not a relay seat) reads `unstaffed`: its
        items stay on the line, and the board is never touched."""
        items = items()
        held = claims(self.store, self.arc, items)
        unclaimed = sum(1 for _, _, who in items if not who)
        staffed = self._staffed
        work = [f"{chair} ({', '.join(held[chair])})" for chair in sorted(held) if staffed(chair)]
        work += [f"unstaffed: {chair} ({', '.join(held[chair])})" for chair in sorted(held) if not staffed(chair)]
        if unclaimed:
            work.append(f"{unclaimed} open item{'s' if unclaimed != 1 else ''} unclaimed")
        return "; ".join(work) if work else "none"

    # ---- an unchanged wait on the owner (oc#346) -------------------------------------------------------------------------
    @staticmethod
    def _jake_wait(pair, arc):
        """The open items of this arc's Decision Desk asks, as sorted "<ask id>:<tag>": the room's explicit owner-wait. Answering one
        item while another stays open changes it. `pair`: the Desk's open set, (asks, answers)."""
        return desk.open_wait(desk.desk_rows(*pair), arc)

    def _last_summary(self, events):
        mine = [e for e in events if e.get("from") == "room" and e.get("arc") == self.arc
                and (e.get("meta") or {}).get("event") == "silence_summary"]
        return max(mine, key=lambda e: clock.epoch(e.get("ts")) or 0, default=None)

    def _wait_moved(self, events, wait):
        """Whether the owner wait differs from the newest wake's own record (a wake before oc#346 records none): the owner's answer
        is no chair's activity, so it cannot make `since` newer, and this is what lets it re-arm a delivered episode."""
        meta = (self._last_summary(events) or {}).get("meta") or {}
        return "jake_wait" in meta and meta["jake_wait"] != wait

    def _cleared_since(self, events, then, holders):
        """Whether anything after `then` re-arms the alarm: a post or turn by a chair that is not a current owner-role
        holder, or a board op by anyone. An owner-role holder's own posts and turns, and the room's own traffic, are the
        reply to the wake, not new work."""
        others = self._arc_chairs(events) - NOT_CHAIRS - set(holders)
        seen = [last_activity(events, others, self.arc)] + [self.turn_at(c) for c in others]
        seen += [clock.epoch(e.get("ts")) for e in events
                 if e.get("from") in holders and e.get("kind") == "system" and e.get("arc") in (None, self.arc)
                 and (e.get("meta") or {}).get("event") == "board"]
        return any(t is not None and t > then for t in seen)

    def _backoff(self, events, wait, holders):
        """(the newest wake, its backoff n) while the SAME owner wait stands and nothing has cleared it since that wake,
        else None. Live only (the caller): Away has its own cap."""
        last = self._last_summary(events) if wait else None
        meta = (last or {}).get("meta") or {}
        then = clock.epoch((last or {}).get("ts"))
        if last is None or then is None or meta.get("jake_wait") != wait or self._cleared_since(events, then, holders):
            return None
        return last, meta.get("backoff") or 0

    def pass_(self):
        if not self.ready():
            return None
        cfg = settings(self.default_quiet_s // 60)
        self.store.set_error("silence", cfg.get("error"))
        mode = self.mode()
        if not cfg["enabled"] or mode == "dormant":
            return None                           # off: no summary, no pending; the recorded episodes stay as they are
        self.quiet_s = cfg["minutes"] * 60 if cfg["source"] == "state" else self.default_quiet_s
        now = self.now()
        items = functools.cache(lambda: open_items(self.store, self.arc))      # the board is folded once per pass, when first needed
        with self.store.lock:                         # one acquisition: the wait is never of a different moment than `events`
            events = list(self.store.events.values())
            pair = desk.fold_set(self.store)
        if pair is None:                              # no fold, or a named desk_fold error: the log's own read, outside the lock
            pair = desk.open_set(self.store)
        current = roomconfig.current()
        holders = list(dict.fromkeys(h for role in roles.with_behavior("owner_tools")
                                    for h in current.holders(role, self.arc)))
        target = [h for h in holders if self.reachable(h)]           # resolved now, at send time
        wait, n = self._jake_wait(pair, self.arc), 0
        idle_n, idle = 0, False         # Away's own counter (orch#556), apart from `backoff`, which Live reads; idle: an empty board
        back = self._backoff(events, wait, holders) if mode == "live" and target else None
        if back:
            # oc#346: the same owner wait, nothing cleared since the last wake. The OC's own reply is not new work, so the
            # quiet clock is not reset by it: the next wake waits quiet_s * 2**min(n, BACKOFF_CAP), n from 0 at a first wake.
            last, n = back
            then = clock.epoch(last["ts"])
            if now - then < self.quiet_s * 2 ** min(n, BACKOFF_CAP) or not self._episode(events, now, items)[0]:
                return None                       # inside the gap, or a chair (the OC too) or a Dormant exit is inside quiet_s
            sinces = (last.get("meta") or {}).get("sinces") or {ROOM: None}
            lines = [f"no new activity since the last alarm ({_mins(now - then)}); waiting on the owner: {len(wait)} open Desk "
                     f"item{'s' if len(wait) != 1 else ''}; open work: {self._work(items)}"]
            n += 1
        else:
            sinces, lines = self._episode(events, now, items)
            if not sinces:
                return None                       # nothing quiet
            if mode == "away":
                # Away (P11-5): the wake recurs while the quiet lasts. The newest delivered summary's own ts, read from the log,
                # is the clock, so a restart can never fire a catch-up burst: at most one per AWAY_TICK_S.
                last = self._last_summary(events) or {}
                then = clock.epoch(last.get("ts")) or 0
                if now - then < AWAY_TICK_S:
                    return None
                prior, idle = last.get("meta") or {}, not items()
                if target and idle and prior.get("idle_n") is not None and not self._cleared_since(events, then, holders):
                    idle_n = prior["idle_n"]
                    if now - then < self.quiet_s * 2 ** min(idle_n, BACKOFF_CAP):
                        return None
                    idle_n += 1
            elif not self._newer(sinces, self._recorded(events, "silence_summary")) and not self._wait_moved(events, wait):
                return None                       # this episode was already delivered, and the owner's wait has not moved since
        body = f"Silence alarm (after {self.quiet_s // 60} min quiet; at most once every {AWAY_TICK_S // 60} min in Away): " + " · ".join(lines)
        meta = {"sinces": sinces, "lines": lines, "jake_wait": wait, "backoff": n, "idle_n": idle_n if idle else None}
        if target:
            ev = db.record(self.log, self.store, frm="room", to=target, kind="say", arc=self.arc,
                           body=body + ". Rouse whoever you need.", meta=dict(meta, event="silence_summary"))
            self._tell_steward(items)
            return ev
        # No room-reachable OC: PENDING. Say so once per episode state; the delivery key is not spent (cxc2 room:11566).
        if not self._newer(sinces, self._recorded(events, "silence_pending")):
            return None
        who = ", ".join(f"{h} ({self.seat_of(h)})" for h in holders) or "nobody holds OC"
        ev = db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=self.arc,
                       body=f"{body}. NOT DELIVERED: no room-reachable OC to wake ({who}); it goes to the next "
                            f"seated OC.", meta=dict(meta, event="silence_pending", oc=holders))
        self._tell_steward(items)
        return ev
