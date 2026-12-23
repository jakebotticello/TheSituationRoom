"""oc#33, the silence alarm, as the owner set it (room:14514; oc room:14544): when no chair has done anything for 30 minutes,
the room wakes the seated OC once, with who holds open work. It never wakes any other chair.

    python -m unittest room.tests.test_silence
"""
import pathlib
import tempfile
import time
import unittest
import unittest.mock

from room import activity, board, clock, db, roles, roomconfig, seats, silence
from room.store import Store
from room.tests.test_slice3 import LadderRig

ARC = "T_arc"
MIN = 60


class SilenceAlarm(unittest.TestCase):
    """Owner room:14514, oc room:14544: the ROOM gone quiet 30 min -> ONE wake, to the seated OC only, naming who holds
    open work; any chair's activity resets it; pending, never spent, while no room OC (cxc2 room:11566)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.store = Store()
        self.log = db.Log(self.tmp / "room.db")
        self._was = roomconfig.freeze(roomconfig.RoomConfig(chairs={
            "oc": roomconfig.Chair("claude", roles=("OC",), arc=ARC),
            "cc6": roomconfig.Chair("claude", roles=("ENG",), arc=ARC),
            "cc5": roomconfig.Chair("claude", roles=("ENG",), arc=ARC)}))
        self.t0 = time.time()
        self.clock = self.t0
        self.reach = {"cc6": True, "cc5": True, "oc": True}         # room_reachable
        self.relay = {"cxu"}
        self.turns = {}
        self.path = self.tmp / "silence.json"                       # P12-4: never the real state/silence.json
        patch = unittest.mock.patch.object(silence, "PATH", self.path)
        patch.start()
        self.addCleanup(patch.stop)

    def tearDown(self):
        roomconfig.freeze(self._was)
        self.log.close()
        self._tmp.cleanup()

    def alarm(self, store=None, **kw):
        seat = lambda c: "room chair" if self.reach.get(c) else "relay seat" if c in self.relay else "not seated"
        return silence.Silence(store or self.store, self.log, ARC, reachable=lambda c: self.reach.get(c, False),
                               seat_of=seat, turn_at=lambda c: self.turns.get(c), now=lambda: self.clock, **kw)

    def op(self, chair, op, key, arc=ARC, **item):
        board.record(self.log, self.store, chair, arc, op, key, item)

    def say(self, chair, at=None):
        ev = db.record(self.log, self.store, frm=chair, to=["room"], kind="say", arc=ARC, body="where I am")
        if at is not None:              # the log stamps whole seconds; a test places the post where it really falls
            self.store.events[ev["id"]]["ts"] = silence._iso(at)
        return ev

    def events(self, event, store=None):
        return [e for e in (store or self.store).events.values() if (e.get("meta") or {}).get("event") == event]

    def claim(self, chair, key):
        self.op("oc", "add", key, lede=f"item {key}")
        self.op(chair, "claim", key)

    # ---- one wake, to OC ------------------------------------------------------------------------------------------
    def test_moved_owner_flag_is_scoped_and_pending_episode_is_not_spent(self):
        roomconfig.freeze(roomconfig.RoomConfig(chairs={
            "other": roomconfig.Chair("claude", roles=("REV",), arc="B_arc"),
            "default": roomconfig.Chair("claude", roles=("REV",)),
            "cc6": roomconfig.Chair("claude", roles=("ENG",), arc=ARC)}))
        table = {key: dict(row, behaviors=tuple(f for f in row["behaviors"] if f != "owner_tools"))
                 for key, row in roles.ROLE_TABLE.items()}
        table["REV"]["behaviors"] += ("owner_tools",)
        self.reach.update(other=True, default=True, local=True)
        self.claim("cc6", "oc#33")
        self.clock += 31 * MIN + 1
        s = self.alarm()
        with unittest.mock.patch.object(roles, "ROLE_TABLE", table):
            pending = s.pass_()
            self.assertEqual((pending["to"], pending["meta"]["event"]), (["room"], "silence_pending"))
            chairs = dict(roomconfig.current().chairs, local=roomconfig.Chair("claude", roles=("REV", "ENG"), arc=ARC))
            roomconfig.freeze(roomconfig.RoomConfig(chairs=chairs))
            out = s.pass_()
            self.assertEqual((out["to"], out["arc"]), (["local"], ARC))
            self.assertIsNone(s.pass_())
    def test_a_quiet_room_wakes_oc_once_and_no_other_chair(self):
        self.claim("cc6", "oc#33")
        self.claim("cc5", "oc#20")
        self.op("oc", "add", "oc#50", lede="nobody's yet")
        self.clock = self.t0 + 31 * MIN + 1         # +1 s: the ops are stamped in whole seconds after t0
        s = self.alarm()
        out = s.pass_()
        self.assertEqual((out["to"], out["kind"], out["from"]), (["oc"], "say", "room"))
        with self.store.lock:
            to_chairs = [e for e in self.store.events.values() if e.get("from") == "room"
                         and set(e.get("to") or ()) - {"oc", "room"}]
        self.assertEqual(to_chairs, [])                                # no other chair is ever woken
        self.assertIn("the room has been quiet 31 min; open work: cc5 (oc#20); cc6 (oc#33); 1 open item unclaimed",
                      out["body"])
        self.clock += 30 * MIN
        self.assertIsNone(s.pass_())                                   # the same quiet: nothing more
        self.assertEqual(len(self.events("silence_summary")), 1)

    def test_under_the_threshold_is_not_quiet(self):
        self.claim("cc6", "oc#33")
        self.clock = self.t0 + 29 * MIN
        self.assertIsNone(self.alarm().pass_())

    def test_the_threshold_is_the_callers(self):
        self.claim("cc6", "oc#33")
        self.clock = self.t0 + 3 * MIN
        self.assertIsNotNone(self.alarm(quiet_s=2 * MIN).pass_())      # room.toml [silence] quiet_min, via __main__

    # ---- P12-4: The owner's cockpit override (state/silence.json) over room.toml's default ------------------------------------
    def test_the_override_sets_the_threshold_and_off_silences_both_alarms(self):
        self.claim("cc6", "oc#33")
        self.clock = self.t0 + 3 * MIN
        s = self.alarm()                                            # default 30 min: quiet 3 min is not quiet
        self.assertIsNone(s.pass_())
        silence.save(2, True)
        self.assertIn("Silence alarm (after 2 min quiet; at most once every 30 min in Away)", s.pass_()["body"])   # the override, read on the next pass, no restart
        silence.save(2, False)
        self.clock += 60 * MIN
        self.reach["oc"] = False
        self.assertIsNone(s.pass_())                                # off: not even the pending notice
        self.assertEqual(self.events("silence_pending"), [])

    def test_off_then_on_does_not_realarm_a_delivered_episode(self):
        self.claim("cc6", "oc#33")
        self.clock = self.t0 + 31 * MIN + 1
        s = self.alarm()
        self.assertIsNotNone(s.pass_())
        silence.save(30, False)
        self.assertIsNone(s.pass_())
        silence.save(30, True)
        self.assertIsNone(s.pass_())                                # the recorded `since` still covers it
        self.assertEqual(len(self.events("silence_summary")), 1)

    def test_an_undelivered_episode_still_wakes_oc_after_reenable(self):
        self.claim("cc6", "oc#33")
        self.clock = self.t0 + 31 * MIN + 1
        silence.save(30, False)
        s = self.alarm()
        self.assertIsNone(s.pass_())
        silence.save(30, True)
        self.assertEqual(s.pass_()["meta"]["event"], "silence_summary")

    def test_a_corrupt_override_is_an_error_not_the_owners_word(self):
        self.path.write_text("{not json", encoding="utf-8")
        got = silence.settings(30)
        self.assertEqual((got["minutes"], got["enabled"], got["source"]), (30, True, "error"))
        self.assertIn("silence.json", got["error"])
        self.claim("cc6", "oc#33")
        self.clock = self.t0 + 31 * MIN + 1
        self.assertIsNotNone(self.alarm().pass_())                  # the alarm stays ON, at the default
        self.assertIn("silence.json", self.store.errors["silence"]["detail"])
        silence.save(30, True)
        self.alarm().pass_()
        self.assertNotIn("silence", self.store.errors)              # a good file clears it

    def test_settings_refuses_what_check_refuses(self):
        for raw in ('{"minutes": 0, "enabled": true}', '{"minutes": true, "enabled": true}',
                    '{"minutes": 5, "enabled": "yes"}', '{"minutes": 5}', '{"minutes": 5, "enabled": true, "x": 1}', '[]'):
            with self.subTest(raw=raw):
                self.path.write_text(raw, encoding="utf-8")
                self.assertEqual(silence.settings(30)["source"], "error")
        self.assertEqual(silence.settings(30, self.tmp / "none.json")["source"], "toml")
        with self.assertRaises(ValueError):
            silence.save(1441, True)

    def test_the_line_names_open_work_through_claims_itself(self):
        """occ Q1 (room:12685): the S1 pins test `claims()`, so the line must be built through it, not a copy."""
        self.claim("cc6", "oc#33")
        self.clock = self.t0 + 31 * MIN
        with unittest.mock.patch.object(silence, "claims", wraps=silence.claims) as spy:
            self.alarm().pass_()
        self.assertTrue(spy.called)
        with unittest.mock.patch.object(silence, "claims", return_value={}):
            out = self.alarm(store=self._replayed()).pass_()
        self.assertIn("open work: none", out["body"])                 # claims() says none, so the line says none

    def _replayed(self):
        """A store holding everything logged so far except earlier alarms: the same board, a fresh quiet."""
        fresh = Store()
        for ev in self.log.since(0):
            if (ev.get("meta") or {}).get("event") != "silence_summary":
                fresh.upsert_event(ev)
        return fresh

    # ---- what is activity ------------------------------------------------------------------------------------------
    def test_any_chairs_activity_resets_the_quiet(self):
        """Any chair's post, turn or disposition, OC's included (an OC at work is not asleep): the room is not quiet."""
        self.claim("cc6", "oc#33")
        self.clock = self.t0 + 31 * MIN
        for who, how in (("cc5", "say"), ("oc", "say"), ("cc6", "turn")):
            with self.subTest(who=who, how=how):
                self.turns.clear()
                store = self._replayed()
                if how == "say":
                    ev = db.record(self.log, store, frm=who, to=["room"], kind="say", arc=ARC, body="x")
                    store.events[ev["id"]]["ts"] = silence._iso(self.clock - 5 * MIN)
                else:
                    self.turns[who] = self.clock - 5 * MIN
                self.assertIsNone(self.alarm(store=store).pass_())

    def test_an_empty_board_still_wakes_oc(self):
        """The overnight failure (owner room:11607): everyone finished and nobody was re-tasked. Quiet is quiet."""
        self.clock = self.t0 + 31 * MIN
        out = self.alarm().pass_()
        self.assertEqual(out["to"], ["oc"])
        self.assertIn("open work: none", out["body"])

    def test_a_disposed_claim_is_no_longer_named(self):
        self.claim("cc6", "oc#33")
        self.op("cc6", "done", "oc#33")
        self.clock = self.t0 + 60 * MIN
        self.assertIn("open work: none", self.alarm().pass_()["body"])

    def test_another_arcs_activity_and_board_do_not_count(self):
        self.op("oc", "add", "x#1", arc="OTHER", lede="x")
        self.op("cc6", "claim", "x#1", arc="OTHER")
        ev = db.record(self.log, self.store, frm="cc5", to=["room"], kind="say", arc="OTHER", body="x")
        self.store.events[ev["id"]]["ts"] = silence._iso(self.t0 + 55 * MIN)
        self.clock = self.t0 + 60 * MIN
        out = self.alarm().pass_()
        self.assertIsNotNone(out)                                      # OTHER's post does not keep this room awake
        self.assertIn("open work: none", out["body"])

    def test_another_arcs_delivered_summary_does_not_suppress_this_arcs_alarm(self):
        """cc11#4: a silence_summary on another arc, as new as this episode, must not read as this arc's delivered one."""
        self.clock = self.t0 + 31 * MIN
        for mode in ("live", "away"):
            with self.subTest(mode=mode):
                store = Store()
                db.record(self.log, store, frm="room", to=["oc"], kind="say", arc="OTHER", body="x",
                          meta={"event": "silence_summary", "sinces": {silence.ROOM: None}})
                for e in store.events.values():
                    e["ts"] = silence._iso(self.clock - 60)       # inside AWAY_TICK_S, so an unfiltered away scan is silent
                out = self.alarm(store, mode=lambda m=mode: m).pass_()
                self.assertIsNotNone(out)
                self.assertEqual((out["arc"], out["meta"]["event"]), (ARC, "silence_summary"))

    def test_a_system_event_from_a_chair_is_not_activity(self):
        self.claim("cc6", "oc#33")
        ev = db.record(self.log, self.store, frm="cc6", to=["room"], kind="system", arc=ARC, body="x",
                       meta={"event": "delivered"})
        self.store.events[ev["id"]]["ts"] = silence._iso(self.t0 + 25 * MIN)   # 6 min ago: it WOULD mask the quiet
        self.clock = self.t0 + 31 * MIN
        self.assertIsNotNone(self.alarm().pass_())

    def test_a_turn_at_work_is_activity(self):
        self.claim("cc6", "oc#33")
        self.clock = self.t0 + 31 * MIN
        self.turns["cc6"] = self.clock - 5 * MIN
        self.assertIsNone(self.alarm().pass_())

    def test_another_projects_turn_does_not_mute_this_arcs_alarm(self):
        """P37-3: a project the room hosts beside this one has its own chairs in the registry; their transcripts moving is not this
        arc's activity. The same turn from a chair of THIS arc is, which is the control that the alarm reads turns at all."""
        self.claim("cc6", "oc#33")
        self.clock = self.t0 + 31 * MIN
        for jb_arc, muted in ((ARC, True), ("B_arc", False)):        # the control first: it records nothing, so the second pass is fresh
            with self.subTest(jb_arc=jb_arc):
                chairs = dict(roomconfig.current().chairs, jb=roomconfig.Chair("claude", roles=("ENG",), arc=jb_arc))
                roomconfig.freeze(roomconfig.RoomConfig(chairs=chairs))
                self.turns["jb"] = self.clock - 5 * MIN
                out = self.alarm().pass_()
                self.assertEqual(out is None, muted, out)

    def test_unclaimed_open_items_are_counted(self):
        self.op("oc", "add", "oc#50", lede="next thing")
        self.op("oc", "add", "oc#51", lede="and this")
        self.clock = self.t0 + 31 * MIN
        self.assertIn("open work: 2 open items unclaimed", self.alarm().pass_()["body"])

    def test_the_alarms_own_mail_never_resets_the_quiet(self):
        self.clock = self.t0 + 31 * MIN
        s = self.alarm()
        s.pass_()                                                      # the wake is from `room`, to oc
        self.assertLess(silence.last_activity(list(self.store.events.values()),
                                              set(roomconfig.current().chairs), ARC) or 0, self.t0 + MIN)

    def test_activity_clears_the_quiet_and_a_new_quiet_alarms_again(self):
        self.op("oc", "add", "oc#50", lede="x")
        self.clock = self.t0 + 31 * MIN
        s = self.alarm()
        s.pass_()
        self.say("cc5", at=self.t0 + 40 * MIN)
        self.clock = self.t0 + 50 * MIN
        self.assertIsNone(s.pass_())
        self.clock = self.t0 + 71 * MIN
        self.assertIsNotNone(s.pass_())
        self.assertEqual(len(self.events("silence_summary")), 2)

    # ---- pending, never spent (cxc2 room:11566) ---------------------------------------------------------------------
    def test_a_relay_oc_is_pending_then_the_next_room_oc_gets_exactly_one_wake(self):
        self.claim("cc6", "oc#33")
        self.claim("cc5", "oc#20")
        self.reach["oc"] = False
        self.relay.add("oc")
        self.clock = self.t0 + 31 * MIN
        s = self.alarm()
        out = s.pass_()
        self.assertEqual((out["kind"], out["meta"]["event"]), ("system", "silence_pending"))
        self.assertIn("NOT DELIVERED", out["body"])
        self.assertIn("oc (relay seat)", out["body"])
        self.assertEqual(self.events("silence_summary"), [])           # zero wakes, to anyone
        self.clock += MIN
        self.assertIsNone(s.pass_())                                   # one pending alarm per episode state
        self.reach["oc"] = True                                        # a room OC is seated; the quiet set unchanged
        self.clock += MIN
        wake = s.pass_()
        self.assertEqual((wake["to"], wake["meta"]["event"]), (["oc"], "silence_summary"))
        self.clock += 10 * MIN
        self.assertIsNone(s.pass_())
        self.assertEqual((len(self.events("silence_summary")), len(self.events("silence_pending"))), (1, 1))

    def test_with_nobody_holding_oc_it_is_pending(self):
        roomconfig.freeze(roomconfig.RoomConfig(chairs={"cc6": roomconfig.Chair("claude", roles=("ENG",))}))
        self.claim("cc6", "oc#33")
        self.clock = self.t0 + 31 * MIN
        out = self.alarm().pass_()
        self.assertEqual(out["meta"]["event"], "silence_pending")
        self.assertIn("nobody holds OC", out["body"])

    # ---- restarts and boot (Fable F1/F2, occ G1) --------------------------------------------------------------------
    def test_a_restart_never_repeats_an_alarm(self):
        self.claim("cc6", "oc#33")
        self.clock = self.t0 + 31 * MIN
        self.alarm().pass_()
        fresh = Store()
        db.replay(self.log, fresh)
        self.assertIsNone(self.alarm(fresh).pass_())

    def test_f1_nothing_is_judged_before_the_room_knows_who_is_reachable(self):
        self.claim("cc6", "oc#33")
        self.clock = self.t0 + 31 * MIN
        settled = {"yes": False}
        s = self.alarm(ready=lambda: settled["yes"])
        self.assertIsNone(s.pass_())
        self.assertEqual((self.events("silence_summary"), self.events("silence_pending")), ([], []))
        settled["yes"] = True
        self.assertEqual(s.pass_()["to"], ["oc"])

    def test_f1_the_daemon_gates_the_alarm_on_the_boot_resume(self):
        import inspect
        from room import runtime
        src = inspect.getsource(runtime._boot)
        self.assertTrue("ready=settled.is_set" in src, "the runtime's boot must gate the alarm")
        resume = src[src.index("def boot_resume"):src.index("name=\"boot-resume\"")]
        self.assertLess(resume.index("resume_at_boot"), resume.index("finally:"))
        self.assertTrue("settled.set()" in resume[resume.index("finally:"):])
        self.assertEqual(src.count("settled.set()"), 1)
        self.assertTrue("quiet_s=cfg.silence_quiet_min * 60" in src, "the threshold comes from room.toml")

    def test_f2_a_restart_that_forgets_the_turn_stream_does_not_repeat(self):
        self.claim("cc6", "oc#33")
        self.clock = self.t0 + 45 * MIN
        self.turns["cc6"] = self.t0 + 10 * MIN
        self.assertIsNotNone(self.alarm().pass_())
        self.clock += 5 * MIN
        self.assertIsNone(self.alarm().pass_())                        # the turn still known: no repeat
        self.turns.clear()                                             # the restart: the activity ring is empty
        fresh = Store()
        db.replay(self.log, fresh)
        self.assertIsNone(self.alarm(fresh).pass_())
        self.assertEqual(len(self.events("silence_summary", fresh)), 1)

    def test_g1_silent_work_then_quiet_again_alarms_again(self):
        self.claim("cc6", "oc#33")
        self.clock = self.t0 + 31 * MIN
        s = self.alarm()
        self.assertIsNotNone(s.pass_())
        self.turns["cc6"] = self.t0 + 40 * MIN
        self.clock = self.t0 + 50 * MIN
        self.assertIsNone(s.pass_())
        self.clock = self.t0 + 71 * MIN
        self.assertIsNotNone(s.pass_())
        self.assertEqual(len(self.events("silence_summary")), 2)

    # ---- oc#346: an unchanged wait on the owner backs the wake off ----------------------------------------------------------
    QUIET = 10 * MIN                  # the live override today; the gaps after a wake are QUIET * 2**min(n, 3), n from 0

    def ask_owner(self, chair="cc6", tags=("D1",), at=None):
        body = "\n".join(f"- {tag}: choose {tag}" for tag in tags)
        ev = db.record(self.log, self.store, frm=chair, to=["jake"], kind="ask", arc=ARC, subject="pick", body=body)
        self.store.events[ev["id"]]["ts"] = silence._iso(self.clock if at is None else at)
        return ev

    def owner_answers(self, ask, tag):
        ev = db.record(self.log, self.store, frm="jake", to=["room"], kind="answer", arc=ARC, body="ok", refs=[ask["id"]],
                       meta={"tag": tag, "disposition": "approved"})
        self.store.events[ev["id"]]["ts"] = silence._iso(self.clock)

    def wake(self, s):
        """A pass at the test clock; a delivered summary is stamped at that clock, as the daemon's real time would be."""
        out = s.pass_()
        if out is not None:
            self.store.events[out["id"]]["ts"] = silence._iso(self.clock)
        return out

    def backoff_room(self, tags=("D1",)):
        self.claim("cc6", "oc#33")
        self.ask_owner(tags=tags, at=self.t0)
        self.clock = self.t0 + self.QUIET + 1
        s = self.alarm(quiet_s=self.QUIET)
        first = self.wake(s)
        self.assertEqual((first["meta"]["event"], first["meta"]["backoff"]), ("silence_summary", 0))
        self.assertEqual(len(first["meta"]["jake_wait"]), len(tags))
        return s

    def test_an_unchanged_the_owner_wait_backs_the_wake_off_10_20_40_80_and_holds_the_cap(self):
        s = self.backoff_room()
        wake_at = self.clock
        for n, gap in ((0, 10), (1, 20), (2, 40), (3, 80), (4, 80), (5, 80)):
            self.say("oc", at=wake_at)                               # the OC's reply to each wake: not new work
            self.clock = wake_at + gap * MIN - 1
            self.assertIsNone(self.wake(s), f"n={n}: nothing before {gap} min")
            self.clock = wake_at + gap * MIN
            out = self.wake(s)
            self.assertEqual(out["meta"]["backoff"], n + 1, f"n={n}")
            self.assertIn("waiting on the owner: 1 open Desk item", out["body"])
            wake_at = self.clock

    def test_non_owner_work_clears_the_backoff(self):
        s = self.backoff_room()
        wake1 = self.clock
        self.clock = wake1 + 10 * MIN
        self.wake(s)                                                  # wake 2, backoff 1: the next gap is 20 min
        wake2 = self.clock
        self.say("cc5", at=wake2 + MIN)                               # a non-OC chair posts: the room is working
        self.clock = wake2 + 11 * MIN + 1
        out = self.wake(s)                                            # back to the plain quiet window, not the 20-min gap
        self.assertEqual(out["meta"]["backoff"], 0)

    def second_wake(self, tags=("D1",)):
        s = self.backoff_room(tags)
        self.clock += 10 * MIN
        self.assertIsNotNone(self.wake(s))                            # wake 2, backoff 1: the next gap is 20 min
        self.say("oc", at=self.clock + MIN)                           # the OC's reply
        return s

    def quiet_after_the_reply(self, s):
        self.clock += 14 * MIN                                        # 13 min after the reply, 14 after the wake: inside the gap
        return self.wake(s)

    def test_the_ocs_own_board_op_clears_the_backoff(self):
        s = self.second_wake()
        self.op("oc", "add", "oc#99", lede="new work")
        newest = max(self.store.events, key=lambda i: int(i.split(":")[1]))
        self.store.events[newest]["ts"] = silence._iso(self.clock + 2 * MIN)
        self.assertEqual(self.quiet_after_the_reply(s)["meta"]["backoff"], 0)

    def test_a_new_ask_to_the_owner_clears_the_backoff(self):
        s = self.second_wake()
        self.ask_owner("oc", ("D2",), at=self.clock + 2 * MIN)
        self.assertEqual(self.quiet_after_the_reply(s)["meta"]["backoff"], 0)

    def test_answering_one_of_two_open_items_clears_the_backoff(self):
        s = self.second_wake(("D1", "D2"))
        ask = next(e for e in self.store.events.values() if e.get("kind") == "ask")
        self.owner_answers(ask, "D1")                                  # D2 stays open: the wait is not the same wait
        self.assertEqual(self.quiet_after_the_reply(s)["meta"]["jake_wait"], [ask["id"] + ":D2"])

    def test_the_owners_answers_alone_re_arm_a_delivered_episode_with_no_chair_activity(self):
        """REV 418206: The owner is no chair, so an answer makes no `since` newer; the moved wait itself must re-arm the wake."""
        s = self.backoff_room(("D1", "D2"))
        ask = next(e for e in self.store.events.values() if e.get("kind") == "ask")
        self.clock += MIN
        self.owner_answers(ask, "D1")                                  # no OC reply, no chair post: only the owner's answer
        partial = self.wake(s)
        self.assertEqual((partial["meta"]["jake_wait"], partial["meta"]["backoff"]), ([ask["id"] + ":D2"], 0))
        self.assertIsNone(self.wake(s))                               # the same wait again: no repeat inside the gap
        self.clock += MIN
        self.owner_answers(ask, "D2")
        final = self.wake(s)
        self.assertEqual(final["meta"]["jake_wait"], [])
        self.clock += 20 * MIN
        self.assertIsNone(self.wake(s))                               # nothing open, nothing moved: the dedupe holds again

    def test_a_restart_keeps_the_backoff(self):
        s = self.backoff_room()
        self.clock += 10 * MIN
        self.wake(s)
        stamped = {e["id"]: e["ts"] for e in self.store.events.values() if (e.get("meta") or {}).get("event") == "silence_summary"}
        fresh = Store()
        for ev in self.log.since(0):
            fresh.upsert_event(dict(ev, ts=stamped.get(ev["id"], ev["ts"])))
        again = self.alarm(fresh, quiet_s=self.QUIET)
        self.clock += 19 * MIN
        self.assertIsNone(again.pass_())                               # the 20-min gap survived the replay
        self.clock += MIN
        self.assertEqual(again.pass_()["meta"]["backoff"], 2)

    def test_no_the_owner_wait_leaves_the_plain_cadence(self):
        self.claim("cc6", "oc#33")
        self.clock = self.t0 + self.QUIET + 1
        s = self.alarm(quiet_s=self.QUIET)
        self.wake(s)
        wake1 = self.clock
        self.say("oc", at=wake1 + MIN)                                # no ask to the owner: the OC's reply re-arms the quiet, as before
        self.clock = wake1 + 10 * MIN
        self.assertIsNone(self.wake(s))
        self.clock = wake1 + 12 * MIN
        self.assertEqual(self.wake(s)["meta"]["backoff"], 0)

    def test_away_keeps_its_own_cap_and_no_backoff(self):
        self.claim("cc6", "oc#33")
        self.ask_owner(at=self.t0)
        self.clock = self.t0 + 31 * MIN + 1
        a = self.alarm(mode=lambda: "away")
        self.assertEqual(self.wake(a)["meta"]["backoff"], 0)
        self.clock += silence.AWAY_TICK_S
        self.assertEqual(self.wake(a)["meta"]["backoff"], 0)

    # ---- Away with no open work (orch#556) ------------------------------------------------------------------------
    def idle_room(self):
        """An Away room with an empty board, after its first wake, at the usual 30 minutes."""
        self.say("cc5", at=self.t0)
        s = self.alarm(mode=lambda: "away")
        self.clock = self.t0 + 29 * MIN
        self.assertIsNone(self.wake(s))
        self.clock = self.t0 + 30 * MIN
        first = self.wake(s)
        self.assertEqual(first["meta"]["idle_n"], 0)
        return s

    def stamped_op(self, chair, op, key, at, **item):
        self.op(chair, op, key, **item)
        newest = max(self.store.events, key=lambda i: int(i.split(":")[1]))
        self.store.events[newest]["ts"] = silence._iso(at)

    def test_away_with_no_open_work_backs_off_30_60_120_240_and_holds_the_cap(self):
        s = self.idle_room()
        for n, gap in ((0, 30), (1, 60), (2, 120), (3, 240), (4, 240)):
            wake_at = self.clock
            self.say("oc", at=wake_at)                               # the OC's reply to each wake: not new work
            self.clock = wake_at + gap * MIN - 1
            self.assertIsNone(self.wake(s), f"n={n}: nothing before {gap} min")
            self.clock = wake_at + gap * MIN
            self.assertEqual(self.wake(s)["meta"]["idle_n"], n + 1, f"n={n}")

    def test_a_mode_switch_carries_no_backoff_either_way(self):
        mode = ["live"]
        self.ask_owner(at=self.t0)                                    # an empty board and an owner wait: Live's own backoff
        s = self.alarm(mode=lambda: mode[0])
        self.clock = self.t0 + 30 * MIN
        self.assertEqual(self.wake(s)["meta"]["backoff"], 0)
        for n, gap in ((0, 30), (1, 60), (2, 120)):
            self.clock += gap * MIN
            self.assertEqual(self.wake(s)["meta"]["backoff"], n + 1)
        mode[0] = "away"
        for idle_n, gap in ((0, 30), (1, 30), (2, 60)):              # Away starts at 30 min, not Live's 240
            self.clock += gap * MIN
            self.assertEqual(self.wake(s)["meta"]["idle_n"], idle_n)
        mode[0] = "live"
        self.clock += 30 * MIN                                       # and Live starts at 30, not Away's 120
        self.assertEqual(self.wake(s)["meta"]["backoff"], 1)

    def after_the_second_idle_wake(self, act):
        """`act(at)` one minute after the second idle wake (the next gap is 60 min), then the pass 31 minutes after that wake."""
        s = self.idle_room()
        self.clock += 30 * MIN
        self.assertEqual(self.wake(s)["meta"]["idle_n"], 1)
        act(self.clock + MIN)
        self.clock += 31 * MIN
        return self.wake(s)

    def test_the_ocs_reply_does_not_clear_the_idle_backoff(self):
        self.assertIsNone(self.after_the_second_idle_wake(lambda at: self.say("oc", at=at)))

    def test_another_chairs_post_clears_the_idle_backoff(self):
        out = self.after_the_second_idle_wake(lambda at: self.say("cc5", at=at))
        self.assertEqual(out["meta"]["idle_n"], 0)

    def test_a_board_op_that_leaves_the_board_empty_clears_the_idle_backoff(self):
        def add_and_close(at):
            self.stamped_op("oc", "add", "oc#99", at, lede="quick one")
            self.stamped_op("oc", "done", "oc#99", at)

        out = self.after_the_second_idle_wake(add_and_close)
        self.assertEqual(out["meta"]["idle_n"], 0)

    def test_a_new_open_item_restores_the_plain_cadence(self):
        out = self.after_the_second_idle_wake(lambda at: self.stamped_op("jake", "add", "jake#1", at, lede="new work"))
        self.assertIsNone(out["meta"]["idle_n"])                     # the owner is no chair: the item alone does it

    def test_a_restart_keeps_the_idle_backoff(self):
        s = self.idle_room()
        self.clock += 30 * MIN
        self.wake(s)
        stamped = {e["id"]: e["ts"] for e in self.store.events.values()}
        fresh = Store()
        for ev in self.log.since(0):
            fresh.upsert_event(dict(ev, ts=stamped.get(ev["id"], ev["ts"])))
        again = self.alarm(fresh, mode=lambda: "away")
        self.clock += 59 * MIN
        self.assertIsNone(again.pass_())                             # the 60-min gap survived the replay
        self.clock += MIN
        self.assertEqual(again.pass_()["meta"]["idle_n"], 2)

    def test_a_claimant_nobody_can_reach_reads_unstaffed_and_stays_on_the_line(self):
        self.claim("cc6", "oc#33")
        self.claim("cc5", "oc#20")
        self.reach["cc6"] = False
        self.clock = self.t0 + 31 * MIN + 1
        out = self.alarm().pass_()
        self.assertIn("open work: cc5 (oc#20); unstaffed: cc6 (oc#33)", out["body"])
        self.assertEqual(silence.claims(self.store, ARC), {"cc6": ["oc#33"], "cc5": ["oc#20"]})   # the board is untouched

    def fired(self):
        """The emit calls of one pass at 31 minutes' quiet, and the alarm it recorded."""
        self.clock = self.t0 + 31 * MIN + 1
        with unittest.mock.patch.object(silence.steward_emit, "emit") as sent:
            out = self.alarm().pass_()
        return sent, out

    def test_work_claimed_by_a_reachable_chair_does_not_tell_the_steward(self):
        self.claim("cc6", "oc#33")
        sent, out = self.fired()
        self.assertIsNotNone(out)
        sent.assert_not_called()

    def test_an_unclaimed_item_tells_the_steward_with_the_counts(self):
        self.claim("cc6", "oc#33")
        self.op("oc", "add", "oc#50", lede="nobody's yet")
        sent, out = self.fired()
        self.assertEqual(out["meta"]["event"], "silence_summary")
        sent.assert_called_once_with(self.log, self.store, ARC, "silence", {"quiet_min": 30, "unclaimed_items": 1, "claimed_items": 1})

    def test_an_unreachable_claimant_tells_the_steward(self):
        self.claim("cc6", "oc#33")
        self.reach["cc6"] = False
        sent, out = self.fired()
        self.assertEqual(out["meta"]["event"], "silence_summary")
        sent.assert_called_once_with(self.log, self.store, ARC, "silence", {"quiet_min": 30, "unclaimed_items": 0, "claimed_items": 1})

    def test_a_pending_alarm_with_unstaffed_work_tells_the_steward(self):
        self.claim("cc6", "oc#33")
        self.reach["oc"] = False
        self.reach["cc6"] = False
        sent, out = self.fired()
        self.assertEqual(out["meta"]["event"], "silence_pending")
        sent.assert_called_once()

    def folds(self, mode):
        """How many times one fired pass folds the board (P55-16 F10), with an unclaimed item so the Steward is told too."""
        self.claim("cc6", "oc#33")
        self.op("oc", "add", "oc#50", lede="nobody's yet")
        self.clock = self.t0 + 31 * MIN + 1
        with unittest.mock.patch.object(silence.steward_emit, "emit") as sent, \
                unittest.mock.patch.object(silence.board, "build_board", wraps=board.build_board) as fold:
            out = self.alarm(mode=lambda: mode).pass_()
        self.assertEqual(out["meta"]["event"], "silence_summary")
        sent.assert_called_once()                                      # the pass reached _work and _tell_steward
        return fold.call_count

    def test_a_fired_pass_folds_the_board_once_in_live_and_in_away(self):
        self.assertEqual(self.folds("live"), 1, "the line and the Steward's tell read one fold")

    def test_a_fired_away_pass_folds_the_board_once_with_its_idle_check_too(self):
        self.assertEqual(self.folds("away"), 1, "the line, the idle check and the Steward's tell read one fold")

    def test_a_pass_that_finds_the_room_busy_folds_no_board(self):
        self.claim("cc6", "oc#33")
        self.clock = self.t0 + 5 * MIN
        with unittest.mock.patch.object(silence.board, "build_board", wraps=board.build_board) as fold:
            self.assertIsNone(self.alarm().pass_())
        fold.assert_not_called()

    def test_a_backoff_wake_also_waits_for_the_room_to_be_quiet(self):
        s = self.backoff_room()
        wake1 = self.clock
        self.say("oc", at=wake1 + 9 * MIN)                            # the OC is mid-turn when the 10-min gap runs out
        self.clock = wake1 + 10 * MIN
        self.assertIsNone(self.wake(s))
        self.clock = wake1 + 19 * MIN
        self.assertEqual(self.wake(s)["meta"]["backoff"], 1)

    def test_leaving_dormant_restarts_the_quiet_clock(self):
        self.claim("cc6", "oc#33")
        left = self.t0 + 40 * MIN
        ev = db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=ARC, body="room mode dormant -> live by the owner",
                       meta={"event": "mode", "mode": "live", "was": "dormant", "by": "jake"})
        self.store.events[ev["id"]]["ts"] = silence._iso(left)
        s = self.alarm()
        self.clock = left + 29 * MIN
        self.assertIsNone(s.pass_())                                  # quiet since t0, but the room only just woke
        self.clock = left + 30 * MIN
        self.assertIsNotNone(s.pass_())

    def test_an_unreachable_oc_still_raises_the_pending_alarm_inside_a_backoff(self):
        s = self.backoff_room()
        self.reach["oc"] = False
        self.say("oc", at=self.clock + MIN)
        self.say("cc5", at=self.clock + 2 * MIN)                      # a non-OC post clears the backoff; the room quiets again
        self.clock += 14 * MIN
        out = self.wake(s)
        self.assertEqual(out["meta"]["event"], "silence_pending")      # pending, delivery key unspent: as before oc#346


class SilenceConfig(unittest.TestCase):
    """room.toml [silence] quiet_min: the live proof's knob (oc room:11620), a config value, never a code edit."""

    BASE = '[chairs.cc6]\nvendor = "claude"\n'

    def test_default_and_value(self):
        self.assertEqual(roomconfig.parse(self.BASE).silence_quiet_min, 30)
        self.assertEqual(roomconfig.parse(self.BASE + "[silence]\nquiet_min = 2\n").silence_quiet_min, 2)
        self.assertEqual(roomconfig.parse(self.BASE + "[silence]\nquiet_min = 2\n").summary()["silence_quiet_min"], 2)

    def test_refusals_name_the_key(self):
        for bad in ("quiet_min = 0", "quiet_min = 1441", 'quiet_min = "5"', "quiet_min = true", "quiet_min = 2.5",
                    "quiet = 5"):
            with self.subTest(bad=bad), self.assertRaises(roomconfig.RoomConfigError) as cm:
                roomconfig.parse(self.BASE + f"[silence]\n{bad}\n")
            self.assertIn("[silence]", str(cm.exception))


class OneClaimant(unittest.TestCase):
    """occ S1 (room:9938), oc room:9976: "claimed" has ONE owner, board.build_board's `claimed_by` (claim ops only), and
    the alarm reads it. The roster tile's broader word is TASK: a relay seat's own imported item is its task, never its
    claim, so the alarm leaves it out on purpose."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store()
        self.log = db.Log(pathlib.Path(self._tmp.name) / "room.db")
        self.addCleanup(self.log.close)

    def tile_key(self, chair):
        row = {"origin": "room", "chair": chair, "instance": chair, "arc": ARC, "state": "idle", "vendor": "claude",
               "session_id": None}
        with unittest.mock.patch.object(seats.config, "ROOM_ARC", ARC):
            out = seats.annotate([row], self.store, roomconfig.RoomConfig(), decls={}, now=time.time())
        task = out[0].get("task") or {}
        return task.get("key") if task.get("source") == "board" else None

    def test_a_relay_seats_own_imported_item_is_its_task_but_never_a_claim(self):
        board.record(self.log, self.store, "cxw", ARC, "add", "hid#3", {"lede": "relay item"}, strict=False,
                     owner="cxw", session="hid", source_file="hid.json")
        self.assertEqual(self.tile_key("cxw"), "hid#3")                        # the tile's task
        self.assertEqual(silence.claims(self.store, ARC), {})                  # not work to the alarm, by design
        it = board.build_board(board.events(self.store), self.store.roster)["boards"][0]["items"][0]
        self.assertIsNone(it.get("claimed_by"))

    def test_a_plain_add_is_nobodys_claim_to_either(self):
        board.record(self.log, self.store, "oc", ARC, "add", "oc#40", {"lede": "unassigned"})
        self.assertIsNone(self.tile_key("oc"))
        self.assertEqual(silence.claims(self.store, ARC), {})

    def test_a_claim_moves_it_for_both(self):
        board.record(self.log, self.store, "oc", ARC, "add", "oc#41", {"lede": "assigned"})
        board.record(self.log, self.store, "cc6", ARC, "claim", "oc#41", {})
        self.assertEqual(self.tile_key("cc6"), "oc#41")
        self.assertEqual(silence.claims(self.store, ARC), {"cc6": ["oc#41"]})

    def test_claimed_by_is_the_claim_ops_author_only(self):
        board.record(self.log, self.store, "oc", ARC, "add", "oc#42", {"lede": "x"})
        items = lambda: {it["key"]: it for b in board.build_board(board.events(self.store), self.store.roster)["boards"] for it in b["items"]}
        self.assertIsNone(items()["oc#42"].get("claimed_by"))                 # added, unclaimed
        board.record(self.log, self.store, "cc5", ARC, "claim", "oc#42", {})
        self.assertEqual(items()["oc#42"]["claimed_by"], "cc5")


class RoomReachable(LadderRig):
    """Fable room:11301 (occ room:11330): the alarm writes its wake with db.record, which reaches a ROOM chair's doorbell
    and never crosses to a relay seat. So only a room-reachable OC can be woken: the occupancy half of `reachable`, a
    second named test beside the ladder's, which still counts a relay seat (the ladder's ask crosses via _relay_out)."""

    class Occ:
        def __init__(self, up):
            self.up = up

        def live(self, chair):
            return chair in self.up

    def test_a_relay_seat_is_reachable_to_the_ladder_but_not_to_the_alarm(self):
        from room.approve import Approvals
        a = Approvals(self.room)
        self.room.occupancy = self.Occ(set())                 # no room chair is up
        self.assertTrue(a.reachable("oc"))                    # the rig's roster: oc as a declared relay seat
        self.assertFalse(a.room_reachable("oc"))
        self.room.occupancy = self.Occ({"cc6"})
        self.assertTrue(a.room_reachable("cc6"))
        self.assertFalse(a.room_reachable("cxu"))

    def test_the_daemon_wires_the_alarm_to_room_reachable(self):
        import inspect
        from room import runtime
        src = inspect.getsource(runtime._boot)
        self.assertTrue("reachable=approvals.room_reachable," in src, "the runtime's boot must wire room_reachable")


class OneEpoch(unittest.TestCase):
    """occ S2 (room:9938): one public ISO-to-epoch helper; seats, activity and silence all use it."""

    def test_the_forms(self):
        self.assertEqual(clock.epoch("2026-09-25T10:00:00Z"), clock.epoch("2026-09-25T10:00:00.000+00:00"))
        self.assertEqual(clock.epoch("2026-09-25T10:00:00"), clock.epoch("2026-09-25T10:00:00Z"))   # naive is UTC
        for bad in (None, "", "not a time", 5):
            self.assertIsNone(clock.epoch(bad))

    def test_no_private_copy_is_left_in_the_files_this_change_touches(self):
        import inspect
        for mod in (seats, activity, silence):
            self.assertFalse("fromisoformat" in inspect.getsource(mod), f"{mod.__name__} parses ISO itself")
        src = inspect.getsource(silence)
        self.assertFalse("board._events" in src or "from .seats import _ts" in src, "silence imports a private name")


class ActivityLastAt(unittest.TestCase):
    def test_the_newest_item_stamp_or_the_arrival_time(self):
        a = activity.Activity(Store(), {})
        self.assertIsNone(a.last_at("cc6"))
        a._emit("cc6", 1, 1, "2026-09-25T10:00:00.000Z", "tool", "Bash x")
        a._emit("cc6", 1, 1, "2026-09-25T09:00:00Z", "result", "ok")         # an older stamp never moves it back
        self.assertEqual(a.last_at("cc6"), clock.epoch("2026-09-25T10:00:00Z"))
        before = time.time()
        a._emit("x1", 1, 1, None, "text", "codex has no stamp")               # a Codex item: when it arrived
        self.assertGreaterEqual(a.last_at("x1"), before)


if __name__ == "__main__":
    unittest.main()
