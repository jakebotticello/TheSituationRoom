"""P23-7 (The_Steward.md 2.6, 3; orch GO 550838 under revw 550788): the Steward's two timers, as plain classes with every effect
injected.

    CheckIn   the steward room's periodic check-in: one waking say to the CURRENT Steward OC every `checkin_min`, one outstanding.
    Grace     every other room's `role_unseated` event: a required role empty for `grace_min`, sent ONCE per empty episode.

Time is monotonic and nothing is persisted: a daemon restart starts the full interval or grace again (an accepted residual).
Settings come from `settings()` -> {"checkin_min", "grace_min"} on every pass (steward_settings.load().values): absent means its
defaults, and a SettingsError propagates, so the pass does nothing and the poller names it; a timer never falls back on its own.
An absent or ambiguous OC, or a send that was not accepted, is named by raising, which the poller records under the timer's name;
none of them counts as delivered.
"""
import secrets
import time

POLL_S = 30                  # how often a timer looks; the intervals themselves are minutes
RETRY_S = 60                 # a grace send that was not accepted is tried again no sooner than this, so a down receiver is never hammered
CHECKIN_BODY = ("Steward check-in: look over every room, act on what needs you, and answer with a say or a report when done. "
                "The next check-in waits until you do.")


def activity_after(log, ev, holders):
    """"OC activity after check-in" (revw 550788): a native say or report from one of `holders` logged after the check-in `ev`.
    Log order, not text: nothing reads what the OC wrote."""
    after = ev["source"]["rowid"]
    return any(e["kind"] in ("say", "report") and e["source"]["rowid"] > after
               for oc in holders for e in log.mail_from(oc, ev["ts"]))


class CheckIn:
    def __init__(self, post, activity_after, holders, settings, down=lambda oc: None, alarm=lambda oc, how, since: None,
                 clock=time.monotonic, wall=time.time, heal=None):
        """post(oc, body, meta) -> the recorded event; activity_after(event, holders) -> whether the OC has acted since it;
        holders() -> the Steward room's current OC holders; down(oc) -> "vacant" (no occupant), "dead" (an occupant the room proves
        gone), "up" (the adapter's live state word, a cached one included) or None (unknown: a seat mid-transition, an empty, dead or unreadable word);
        alarm(oc, how, since) tells a person (runtime records the named row, the ask the owner's pager sends and the peers' notices).
        A down seat gets no check-in and no pending one. An EPISODE starts at the first down observation (`since`, its wall time, is
        the first observation, not a death time) and ends only on "up": unknown keeps it, so a flapping read cannot start a second
        one. The alarm goes once per episode, when a check-in falls due. The episode is in memory, so a daemon boot repeats the
        alarm once while the seat stays down. `heal` (steward_heal.Heal, P23-235) sees every vacant, dead and up read, tries to bring a
        dead seat back by itself, and withholds the alarm while it is still trying; a vacancy it did not make is alarmed as ever."""
        self.post, self.activity_after, self.holders, self.settings, self.clock, self.wall = post, activity_after, holders, settings, clock, wall
        self.down, self.alarm, self.heal = down, alarm, heal
        self.last = clock()              # the first check-in waits a full interval after boot
        self.pending = None              # the check-in nobody has acted on yet; a handoff keeps it, since it holds no generation
        self.episode = None              # {"since", "how"} of the seat's current down episode
        self.alarmed = False             # the current episode has been told

    def pass_(self):
        oc = list(self.holders())
        minutes = self.settings()["checkin_min"]
        how = self.down(oc[0]) if len(oc) == 1 else None
        if how is None and len(oc) == 1 and self.heal is not None:
            self.heal.step(oc[0], None)  # unknown: no act, only "continuously up" is broken
        if how in ("vacant", "dead"):
            if self.episode is None:
                self.episode = {"since": int(self.wall()), "how": how}
            self.pending = None          # a check-in left in a seat that has since gone down can never be answered, and would block the next
            healing = self.heal is not None and self.heal.step(oc[0], how)
            if not healing and not self.alarmed and self.clock() - self.last >= minutes * 60:
                self.alarm(oc[0], how, self.episode["since"])
                self.alarmed = True
            return None
        if how == "up":
            self.episode, self.alarmed = None, False
            if self.heal is not None:
                self.heal.step(oc[0], how)
        elif self.episode is not None and len(oc) == 1:
            return None                  # unknown while an episode is open: no check-in into a seat that may be dead, and no new episode
        if self.pending is not None:
            if not self.activity_after(self.pending, oc):
                return None              # one outstanding: no second check-in while nobody holding OC has acted on it
            # The next interval runs from when this pass DETECTS the activity (up to one poll after it), not from the post:
            # a late answer is never followed at once by another paid sweep (revw 556575).
            self.pending, self.last = None, self.clock()
        if self.clock() - self.last < minutes * 60:
            return None
        if len(oc) != 1:                 # named only when a check-in is due, not on every poll
            raise RuntimeError("check-in not sent: " + ("the steward room has no OC holder" if not oc
                                                       else f"Stew's seat is ambiguous ({', '.join(oc)})"))
        self.pending = self.post(oc[0], CHECKIN_BODY, {"event": "steward_checkin", "checkin_min": minutes})
        self.last = self.clock()
        return self.pending


class Grace:
    def __init__(self, missing, settings, send, clock=time.monotonic, wall=time.time):
        """missing() -> the required roles this room has no holder for (steward_seat.missing). send(kind, fields, event_id=, now=)
        -> steward_link.SendResult. Only "accepted" with this episode's event_id ends it. Anything else, a refusal included (a
        credential or route can be repaired while the role stays empty), is tried again at RETRY_S and named, except "not-linked"
        with no link: a room nobody has enrolled has nobody to tell, so that is retried without an error (orch 553729)."""
        self.missing, self.settings, self.send, self.clock, self.wall = missing, settings, send, clock, wall
        self.episodes = {}               # role -> {began, since, send, done, retry_at}: its current empty episode

    def pass_(self):
        grace_s = self.settings()["grace_min"] * 60
        now, empty = self.clock(), set(self.missing())
        for role in set(self.episodes) - empty:                       # recovered: the episode is over, the next one starts fresh
            del self.episodes[role]
        failed = []
        for role in sorted(empty):
            ep = self.episodes.setdefault(role, {"began": now, "since": int(self.wall()), "send": None, "done": False,
                                                 "retry_at": 0})
            if ep["done"] or now < ep["retry_at"] or (ep["send"] is None and now - ep["began"] < grace_s):
                continue
            if ep["send"] is None:            # fixed at the first attempt: every retry is the same envelope, whatever settings do next
                ep["send"] = ({"role": role, "since": ep["since"], "grace_s": grace_s},
                              {"event_id": secrets.token_hex(16), "now": int(self.wall())})
            fields, ident = ep["send"]
            try:
                result = self.send("role_unseated", dict(fields), **ident)
                state = result.state if result.event_id == ident["event_id"] else "unknown"
            except Exception as e:                                    # noqa: BLE001 — named below; the episode stays eligible
                result, state = None, f"unknown ({type(e).__name__})"
            if state == "accepted":
                ep["done"] = True
                continue
            ep["retry_at"] = now + RETRY_S
            if state == "not-linked" and result.link is None:
                continue
            failed.append(f"{role}: {state}" + (f" ({result.detail})" if result is not None and result.detail else ""))
        if failed:
            raise RuntimeError("role_unseated not accepted: " + "; ".join(failed))
