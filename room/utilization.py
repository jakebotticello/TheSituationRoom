"""Chair utilization (owner room:130687; oc ruling note room:130846 on cxs2 room:130831): a 300 s heartbeat over roles with
more than one chair. It RECOMMENDS to the seated OC and never closes or launches anything; the room notifies, the seat acts.

    u = Utilization(store, log, arc, chairs_of=..., roles_of=..., state_of=..., stamp_of=..., blockers_of=...,
                    claims_of=..., oc_of=..., reachable=..., ready=...)
    u.pass_()                 the poller's tick: -> the reports it recorded

CLOSE. A group is (arc, role) over its live chairs, OC and DESK never in one. A chair in a group of more than one is a
candidate when it is idle with no blocker, its idle stamp (its newest activity, else when this pass first saw it) is at least
IDLE_S old, and two passes in a row saw that SAME stamp: a turn in between moves the stamp and restarts the count, so one
free snapshot never counts as ten minutes. A blocker is a live worktree bind, a claimed or tobuild row it owns, unread mail,
an approval outstanding or a handoff open (`blockers_of`). One report per idle stretch, naming every candidate and how many
of the group must stay; the last holder is never named.
LAUNCH. An ENG chair whose state was busy for IDLE_S with no idle pass between, and at least QUEUE_MIN claimed build rows. An
idle chair holding a claim may only be waiting on VAL or QC, so it is no evidence. Orders are not counted in v1: an order
event carries no work identity, and two of them need not be two jobs (cxs2 room:130978). If a same-arc ENG is idle with no
blocker the report says reassign to it; otherwise it is ONE STRONG report naming the rows. Repeats are suppressed until the
chair goes idle or its rows fall under QUEUE_MIN. No structured signal says nothing: bound worktrees and says are not load.
A report is `kind=report` from the room to the reachable OC holders: system events never reach an inbox. With none
reachable nothing is recorded and nothing is spent, so the next tick tries again. State is in memory: a restart restarts every
count, which errs toward silence, and can repeat one report.
"""
import time

from . import board, db, roles as role_table

IDLE_S = 10 * 60
QUEUE_MIN = 2
MARK = "utilization"                     # meta key on every event this records


def owned_rows(store, arc):
    """{chair: [keys]} of the open (TO BUILD) rows on `arc`'s board each chair owns or claimed; deferred rows never pin."""
    out = {}
    for b in board.build_board(board.events(store), store.roster)["boards"]:
        for it in b["items"]:
            if it["section"] == "tobuild" and it.get("project") == arc:
                for who in {it.get("owner"), it.get("claimed_by")} - {None}:
                    out.setdefault(who, []).append(it["key"])
    return out


def _mins(seconds):
    return f"{int(seconds // 60)} min"


class Utilization:
    def __init__(self, store, log, arc, chairs_of, roles_of, state_of, stamp_of, blockers_of, claims_of, oc_of,
                 reachable=None, ready=None, now=time.time):
        """`chairs_of()`: the arc's chair names. `roles_of(chair)`, `state_of(chair)` (idle/busy/... or None when nobody sits
        there), `stamp_of(chair)` (epoch of its newest activity or arrival, or None), `blockers_of(chair)` (why it is not
        free: a list of words, empty when free), `claims_of()` ({chair: [open claimed row keys]}), `oc_of()` (the OC holders), `reachable(chair)` (a live room occupant)."""
        self.store, self.log, self.arc = store, log, arc
        self.chairs_of, self.roles_of, self.state_of = chairs_of, roles_of, state_of
        self.stamp_of, self.blockers_of = stamp_of, blockers_of
        self.claims_of, self.oc_of = claims_of, oc_of
        self.reachable = reachable or (lambda chair: False)
        self.ready = ready or (lambda: True)
        self.now = now
        self._free = {}                  # chair -> (stamp, passes seen free at it)
        self._first = {}                 # chair -> when this pass first saw it
        self._busy = {}                  # chair -> when it was first seen busy, this stretch
        self._told = set()               # ("close", chair, stamp) and ("launch", chair): what OC was already told

    def _record(self, body, **meta):
        to = [h for h in self.oc_of() if self.reachable(h)]
        if not to:
            return None
        return db.record(self.log, self.store, frm="room", to=to, kind="report", arc=self.arc, body=body,
                         meta=dict(meta, **{MARK: True}))

    def _free_chairs(self, chairs, t):
        """{chair: stamp} of the chairs idle with no blocker now; counts a pass per chair at an unchanged stamp."""
        out = {}
        for c in chairs:
            free = self.state_of(c) == "idle" and not self.blockers_of(c)
            first = self._first.setdefault(c, t)
            stamp = max(self.stamp_of(c) or 0, first)
            was = self._free.get(c)
            if not free:
                self._free.pop(c, None)
                continue
            self._free[c] = (stamp, was[1] + 1 if was and was[0] == stamp else 1)
            out[c] = stamp
        return out

    def pass_(self):
        if not self.ready():
            return 0
        t = self.now()
        chairs = [c for c in self.chairs_of() if self.state_of(c) not in (None, "gone")]
        for c in list(self._first):
            if c not in chairs:                          # a chair that left starts over when it comes back
                for d in (self._first, self._free, self._busy):
                    d.pop(c, None)
        roles = {c: set(self.roles_of(c)) for c in chairs}
        free = self._free_chairs(chairs, t)
        over = self._overloaded(chairs, roles, t)
        return self._close(chairs, roles, free, over, t) + self._launch(chairs, roles, free, over, t)

    # ---- close ---------------------------------------------------------------------------------------------------
    def _close(self, chairs, roles, free, over, t):
        sent = 0
        groups = {}
        for c in chairs:
            if role_table.has_behavior(roles[c], "excluded_from_surplus"):
                continue
            for r in roles[c]:
                groups.setdefault(r, []).append(c)
        for role, members in sorted(groups.items()):
            if len(members) < 2 or over.keys() & set(members):
                continue                                # a group with an overloaded chair wants its idle peer, not a close
            due = [(c, free[c]) for c in members
                   if c in free and self._free[c][1] >= 2 and t - free[c] >= IDLE_S
                   and ("close", c, free[c]) not in self._told]
            if not due:
                continue
            keep = max(len(members) - len(due), 1)
            named = due[:len(members) - keep]           # never the last holder
            lines = ", ".join(f"{c} (idle {_mins(t - s)}, no activity since the last two 5-min looks)" for c, s in named)
            ev = self._record(f"UTILIZATION {role}: surplus chair idle, safe to close: {lines}. The {role} group has "
                              f"{len(members)} live chairs; keep at least {keep}. Recommendation only, nothing was stopped.",
                              event="close", role=role, chairs=[c for c, _ in named])
            if ev is None:
                continue
            self._told.update(("close", c, s) for c, s in due)      # the kept chair too: it is not named later
            sent += 1
        return sent

    # ---- launch --------------------------------------------------------------------------------------------------
    def _overloaded(self, chairs, roles, t):
        """{ENG chair: its claimed rows} for each one busy for IDLE_S with no idle look between and QUEUE_MIN rows claimed.
        Also ends a load stretch (forgets its report) when the chair stops being busy or its rows fall under QUEUE_MIN."""
        claims, over = self.claims_of(), {}
        for c in chairs:
            if (not role_table.has_behavior(roles[c], "builds") or role_table.has_behavior(roles[c], "commits")
                    or role_table.has_behavior(roles[c], "excluded_from_surplus")):
                continue
            if self.state_of(c) == "busy":
                self._busy.setdefault(c, t)
            else:
                self._busy.pop(c, None)
            rows = claims.get(c) or []
            if len(rows) >= QUEUE_MIN and c in self._busy:
                if t - self._busy[c] >= IDLE_S:
                    over[c] = rows
            else:
                self._told.discard(("launch", c))
        return over

    def _launch(self, chairs, roles, free, over, t):
        sent = 0
        for c, rows in over.items():
            key = ("launch", c)
            if key in self._told:
                continue
            what = f"{len(rows)} claimed build rows ({', '.join(rows)})"
            peers = [p for p in chairs if p in free and p not in over and role_table.has_behavior(roles[p], "builds")
                     and not role_table.has_behavior(roles[p], "commits")
                     and not role_table.has_behavior(roles[p], "excluded_from_surplus")]
            if peers:
                body = (f"UTILIZATION ENG: {c} has been busy {_mins(t - self._busy[c])} with {what}; {peers[0]} is idle "
                        f"with no work claimed. Recommend reassigning to {peers[0]} rather than launching a chair.")
            else:
                body = (f"UTILIZATION ENG STRONG: {c} has been busy {_mins(t - self._busy[c])} with {what}, and no other "
                        "ENG chair is free. Recommend launching one more ENG chair. A report, not an ask.")
            if self._record(body, event="launch", chair=c, queue=rows, peer=peers[0] if peers else None) is None:
                continue
            self._told.add(key)
            sent += 1
        return sent
