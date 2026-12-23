"""P23-235: the Steward room brings its own OC back (room/steward_heal.py), on a fake clock with every effect injected, and through
CheckIn to prove when the alarm waits. No live state.

    python -m unittest room.tests.test_steward_heal
"""
import types
import unittest

from room import steward_heal as heal, steward_timers as timers

MIN = 60


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class Rig(unittest.TestCase):
    def setUp(self):
        self.clock, self.acts, self.rows, self.epoch = Clock(), [], [], 0
        self.fail = None                    # an exception the next acts raise, or None for an accepted resume
        self.during = None                  # a callback run inside act: a stop landing in the attempt's own flight
        self.heal = heal.Heal(self.act, lambda oc: self.epoch, lambda text, meta: self.rows.append((text, meta)), clock=self.clock)

    def act(self, oc, guard):
        self.acts.append(self.clock.t)
        self.guard = guard
        if self.during:
            self.during()
        if self.fail:
            raise self.fail
        return {"action": "resume"}

    def outcomes(self):
        return [m["outcome"] for _, m in self.rows]


class Attempts(Rig):
    def test_the_first_attempt_is_at_once_and_an_accepted_resume_is_started_not_up(self):
        self.assertTrue(self.heal.step("oc", "dead"))
        self.assertEqual(self.acts, [1000.0])
        self.assertEqual(self.outcomes(), ["started"])
        self.assertIn("not yet seen up", self.rows[0][0])

    def test_attempts_follow_the_backoff_on_a_30s_pass_not_the_checkin_cadence(self):
        self.fail = RuntimeError("no thread")
        for _ in range(100):                                    # 50 minutes of 30 s passes
            self.heal.step("oc", "dead")
            self.clock.t += 30
        gaps = [later - earlier for earlier, later in zip(self.acts, self.acts[1:])]
        self.assertEqual(gaps, [60, 120, 240, 480, 900, 900], "1, 2, 4, 8, 15 min, the last repeated")

    def test_a_slow_attempt_gets_the_full_backoff_after_it_returns_accepted_or_refused(self):
        """Fable F4: next_at counts from when act returns, so a resume that takes 100 s still waits 60 s before the next."""
        for fail in (None, RuntimeError("x")):
            with self.subTest(fail=fail):
                self.setUp()
                self.fail = fail
                self.during = lambda: setattr(self.clock, "t", self.clock.t + 100)
                self.heal.step("oc", "dead")                    # attempt 1 at 1000, returns at 1100
                self.clock.t = 1159
                self.heal.step("oc", "dead")
                self.assertEqual(len(self.acts), 1, "59 s after it returned: still waiting")
                self.clock.t = 1160
                self.heal.step("oc", "dead")
                self.assertEqual(len(self.acts), 2)

    def test_a_refused_attempt_is_a_failure_named_in_its_row(self):
        self.fail = RuntimeError("generation 3 is stale")
        self.heal.step("oc", "dead")
        text, meta = self.rows[0]
        self.assertEqual((meta["outcome"], meta["failures"]), ("refused", 1))
        self.assertIn("RuntimeError: generation 3 is stale", text)

    def test_the_alarm_waits_for_three_failures(self):
        self.fail = RuntimeError("x")
        held = []
        for _ in range(3):
            held.append(self.heal.step("oc", "dead"))
            self.clock.t += 15 * MIN
        self.assertEqual(held, [True, True, False])

    def test_an_accepted_resume_that_dies_again_counts_once_and_keeps_its_backoff(self):
        self.heal.step("oc", "dead")                            # attempt 1 at 1000: accepted
        self.clock.t += 30
        self.assertTrue(self.heal.step("oc", "dead"))
        self.assertEqual(self.outcomes(), ["started", "re-died"])
        self.assertEqual(len(self.acts), 1, "next_at (60 s) is not reset by the death: no second attempt at 30 s")
        self.assertEqual(self.rows[1][1]["failures"], 1)
        self.clock.t += 30
        self.heal.step("oc", "dead")
        self.assertEqual(len(self.acts), 2)
        self.assertEqual(self.heal.ep["failures"], 1, "the death was counted once, not on every pass")


class Vacancy(Rig):
    def test_a_vacancy_nobody_s_failed_resume_made_is_left_to_the_alarm(self):
        self.assertFalse(self.heal.step("oc", "vacant"))
        self.assertEqual((self.acts, self.rows), ([], []))

    def test_a_vacancy_a_recover_left_with_no_episode_is_started_at_once_and_holds_the_alarm(self):
        """P38-23 A: a restart lost the episode and the boot resume skips a vacated row; left_vacant is what still starts the seat."""
        self.heal.left_vacant = lambda oc: True
        self.assertTrue(self.heal.step("oc", "vacant"))
        self.assertEqual((self.acts, self.outcomes()), ([1000.0], ["started"]))

    def test_that_start_is_fenced_by_the_stop_epoch_like_any_other(self):
        self.heal.left_vacant = lambda oc: True
        self.epoch = 1                                          # a stop reached the seat since it was last up (base 0)
        self.assertFalse(self.heal.step("oc", "vacant"))
        self.assertEqual((self.acts, self.rows), ([], []))
        self.epoch = 0
        self.heal.step("oc", "vacant")                          # opens at epoch 0; the guard it handed Occupancy now sees a later stop
        self.epoch = 2
        with self.assertRaises(heal.Fenced):
            self.guard()

    def test_a_vacancy_left_by_a_stop_is_not_started(self):
        self.heal.left_vacant = lambda oc: False                # Occupancy.own_vacancy is False for how=stop or a migration abort
        self.assertFalse(self.heal.step("oc", "vacant"))
        self.assertEqual(self.acts, [])

    def test_unknown_reads_start_nothing_even_for_a_vacancy_a_recover_left(self):
        self.heal.left_vacant = lambda oc: True
        self.assertFalse(self.heal.step("oc", None))            # runtime's seat read is None until the boot resume settles
        self.assertEqual(self.acts, [])

    def test_the_vacancy_its_own_failed_resume_leaves_is_retried(self):
        self.fail = RuntimeError("thread/resume timed out")
        self.heal.step("oc", "dead")
        self.clock.t += 60
        self.assertTrue(self.heal.step("oc", "vacant"))
        self.assertEqual(len(self.acts), 2, "recover vacated it, the next pass resumes it again")

    def test_a_stop_before_the_next_attempt_ends_the_episode_and_the_vacancy_is_alarmed(self):
        self.fail = RuntimeError("x")
        self.heal.step("oc", "dead")
        self.epoch += 1                                         # the owner stopped the seat
        self.clock.t += 60
        self.assertFalse(self.heal.step("oc", "vacant"))
        self.assertEqual(len(self.acts), 1)
        self.assertEqual(self.outcomes()[-1], "dropped")
        self.assertIsNone(self.heal.ep)

    def test_a_stop_during_the_attempt_s_own_flight_is_not_a_failure_and_is_never_retried(self):
        self.fail = RuntimeError("this resume was abandoned while it started")
        self.during = lambda: setattr(self, "epoch", self.epoch + 1)
        self.assertFalse(self.heal.step("oc", "dead"))
        self.assertIsNone(self.heal.ep)
        self.assertEqual(self.outcomes(), ["dropped"])
        self.assertIn("a stop landed during the attempt", self.rows[0][0])
        self.clock.t += 60
        self.assertFalse(self.heal.step("oc", "vacant"))
        self.assertEqual(len(self.acts), 1)

    def test_the_guard_the_act_receives_refuses_once_a_stop_has_moved_the_epoch(self):
        self.heal.step("oc", "dead")
        self.guard()                                            # unmoved: admits
        self.epoch += 1
        with self.assertRaises(heal.Fenced):
            self.guard()

    def test_a_stop_before_admission_fences_the_act_and_drops_the_episode(self):
        """The Stop lands after the heal's last read and before Occupancy's guard: the guard raises, so nothing is admitted."""
        def stop_then_admit():
            self.epoch += 1
            self.guard()                                        # what Occupancy runs under its lock before it vacates or starts
        self.during = stop_then_admit
        self.assertFalse(self.heal.step("oc", "dead"))
        self.assertIsNone(self.heal.ep)
        self.assertEqual(self.outcomes(), ["dropped"])

    def test_a_stop_after_an_accepted_attempt_returns_ends_it_too(self):
        self.during = lambda: setattr(self, "epoch", self.epoch + 1)
        self.assertFalse(self.heal.step("oc", "dead"))
        self.assertEqual(self.outcomes(), ["dropped"])

    def test_a_dead_seat_a_stop_left_current_stays_down_and_is_never_reopened(self):
        """Fable F1 (room:1130944): a refused stop moves the epoch and leaves the dead occupant seated; the heal must not reopen."""
        self.fail = RuntimeError("x")
        self.heal.step("oc", "dead")
        self.epoch += 1
        for _ in range(5):
            self.clock.t += 60
            self.assertFalse(self.heal.step("oc", "dead"))
        self.assertEqual(len(self.acts), 1, "no attempt after the stop")
        self.assertIsNone(self.heal.ep)
        self.assertEqual(self.outcomes().count("dropped"), 1)

    def test_a_stop_before_the_first_dead_read_keeps_the_seat_down(self):
        """Fable F2: the stop lands, the seat reads unknown then dead; no episode ever saw epoch 0, so none may open at 1."""
        self.epoch = 1
        self.assertFalse(self.heal.step("oc", None))
        self.assertFalse(self.heal.step("oc", "dead"))
        self.assertEqual((self.acts, self.rows, self.heal.ep), ([], [], None))

    def test_a_seat_seen_up_again_after_a_stop_is_healed_when_it_next_dies(self):
        self.epoch = 1
        self.assertFalse(self.heal.step("oc", "dead"))
        self.heal.step("oc", "up")                              # the owner started it: the new epoch is the baseline
        self.assertTrue(self.heal.step("oc", "dead"))
        self.assertEqual((len(self.acts), self.heal.ep["epoch"]), (1, 1))

    def test_an_unknown_read_never_refreshes_the_baseline(self):
        self.heal.step("oc", "up")
        self.epoch += 1
        self.heal.step("oc", None)
        self.assertFalse(self.heal.step("oc", "dead"))
        self.assertEqual(self.acts, [])

    def test_another_holder_ends_the_episode(self):
        self.fail = RuntimeError("x")
        self.heal.step("oc", "dead")
        self.assertFalse(self.heal.step("oc2", "vacant"))
        self.assertIsNone(self.heal.ep)


class Stability(Rig):
    def test_up_observed_once_then_stable_after_600s_of_continuous_up_ends_the_episode(self):
        self.heal.step("oc", "dead")
        self.clock.t += 30
        self.heal.step("oc", "up")
        self.heal.step("oc", "up")
        self.assertEqual(self.outcomes(), ["started", "up"], "up observed once")
        self.clock.t += 599
        self.heal.step("oc", "up")
        self.assertIsNotNone(self.heal.ep)
        self.clock.t += 1
        self.heal.step("oc", "up")
        self.assertIsNone(self.heal.ep)
        self.assertEqual(self.outcomes()[-1], "dropped")

    def test_a_death_between_up_reads_restarts_the_600s(self):
        self.heal.step("oc", "dead")
        self.clock.t += 30
        self.heal.step("oc", "up")
        self.clock.t += 400
        self.heal.step("oc", "dead")                            # died: counted once, and attempt 2 is due and accepted
        self.assertIsNone(self.heal.ep["up_since"])
        self.assertEqual((self.heal.ep["failures"], self.heal.ep["attempts"]), (1, 2))
        self.clock.t += 30
        self.heal.step("oc", "up")
        self.clock.t += 599
        self.heal.step("oc", "up")
        self.assertIsNotNone(self.heal.ep, "600 s counts from the second up read, not the first")

    def test_unknown_reads_break_the_continuous_up_and_start_no_act_and_no_failure(self):
        self.heal.step("oc", "dead")
        self.clock.t += 30
        self.heal.step("oc", "up")
        self.clock.t += 500
        self.assertFalse(self.heal.step("oc", None))
        self.assertIsNone(self.heal.ep["up_since"])
        self.assertEqual((len(self.acts), self.heal.ep["failures"]), (1, 0))
        self.clock.t += 30
        self.heal.step("oc", "up")                              # 500 s of up before the unknown must not count
        self.clock.t += 599
        self.heal.step("oc", "up")
        self.assertIsNotNone(self.heal.ep)
        self.clock.t += 1
        self.heal.step("oc", "up")
        self.assertIsNone(self.heal.ep)
        self.assertEqual(self.outcomes().count("up"), 1, "up observed is said once, not again after an unknown")

    def test_an_unknown_read_with_no_episode_does_nothing(self):
        self.assertFalse(self.heal.step("oc", None))
        self.assertEqual((self.acts, self.rows), ([], []))

    def test_the_seat_coming_back_without_an_accepted_attempt_ends_the_episode(self):
        self.fail = RuntimeError("x")
        self.heal.step("oc", "dead")
        self.heal.step("oc", "up")
        self.assertIsNone(self.heal.ep)


class Alarm(unittest.TestCase):
    """Through CheckIn: the alarm of a dead seat waits for the heal, and a deliberate vacancy keeps it."""

    def setUp(self):
        self.clock, self.alarms, self.read, self.epoch, self.fail = Clock(), [], "dead", 0, RuntimeError("x")
        self.heal = heal.Heal(self.act, lambda oc: self.epoch, lambda *a: None, clock=self.clock)
        self.timer = timers.CheckIn(lambda *a: {"id": "p"}, lambda *a: False, lambda: ["oc"], lambda: {"checkin_min": 30, "grace_min": 10},
                                    lambda oc: self.read, lambda oc, how, since: self.alarms.append((oc, how)), clock=self.clock,
                                    wall=lambda: 5000 + self.clock.t, heal=self.heal)

    def act(self, oc, guard):
        if self.fail:
            raise self.fail

    def run_for(self, minutes):
        for _ in range(minutes * 2):
            self.timer.pass_()
            self.clock.t += 30

    def test_a_dead_seat_is_alarmed_only_after_three_failed_heals_and_a_due_check_in(self):
        self.run_for(29)
        self.assertEqual(self.alarms, [], "check-in not yet due")
        self.run_for(2)
        self.assertEqual(self.alarms, [("oc", "dead")], "3 failures by minute 3, and the alarm's own rule at 30")

    def test_a_dead_seat_that_heals_is_never_alarmed(self):
        self.fail = None
        self.timer.pass_()                                      # dead: the resume is accepted
        self.read = "up"
        self.run_for(40)
        self.assertEqual(self.alarms, [])

    def test_a_deliberately_vacant_seat_is_alarmed_as_before_and_never_started(self):
        self.read = "vacant"
        self.run_for(31)
        self.assertEqual(self.alarms, [("oc", "vacant")])
        self.assertIsNone(self.heal.ep)

    def test_a_stop_during_the_heal_hands_the_vacancy_to_the_alarm(self):
        self.heal.step("oc", "dead")
        self.epoch += 1
        self.read = "vacant"
        self.run_for(31)
        self.assertEqual(self.alarms, [("oc", "vacant")])

    def test_up_then_unknown_then_up_through_checkin_does_not_count_the_earlier_up(self):
        self.fail = None
        self.timer.pass_()                                      # dead: accepted
        self.read = "up"
        self.clock.t += 30
        self.timer.pass_()                                      # up_since set
        self.clock.t += 500
        self.read = None
        self.timer.pass_()                                      # unknown: breaks the run
        self.read = "up"
        self.clock.t += 30
        self.timer.pass_()
        self.clock.t += 570
        self.timer.pass_()                                      # 600 s after the FIRST up, only 570 after the second
        self.assertIsNotNone(self.heal.ep)
        self.clock.t += 30
        self.timer.pass_()
        self.assertIsNone(self.heal.ep)

    def test_no_heal_is_the_old_behaviour(self):
        self.timer.heal = None
        self.run_for(31)
        self.assertEqual(self.alarms, [("oc", "dead")])


class Revival(Rig):
    """P54-44: Revive, the non-Steward rooms' one boot-time heal of a dead OC, over the same Heal."""

    def setUp(self):
        super().setUp()
        self.heal = heal.Heal(self.act, lambda oc: self.epoch, lambda text, meta: self.rows.append((text, meta)), clock=self.clock,
                              left_vacant=lambda oc: self.own, label="OC revive")
        self.own, self.settled, self.holders, self.reads = False, True, ["oc"], []
        self.seat = None
        self.revive = heal.Revive(lambda: self.holders, self.read, self.heal, lambda: self.settled)

    def read(self, oc):
        self.reads.append(oc)
        return self.seat

    def run_passes(self, how, n=1, step=30):
        self.seat = how
        for _ in range(n):
            self.revive.pass_()
            self.clock.t += step

    def test_a_dead_oc_after_boot_is_resumed_once_and_the_row_says_oc_revive(self):
        self.run_passes("dead")
        self.assertEqual(self.acts, [1000.0])
        self.assertTrue(self.rows[0][0].startswith("OC revive oc: "))
        self.run_passes("up", n=3)
        self.assertEqual(len(self.acts), 1, "it is back: no second spawn")

    def test_nothing_is_read_or_done_before_the_boot_resume_settles(self):
        self.settled = False
        self.run_passes("dead", n=3)
        self.assertEqual((self.reads, self.acts), ([], []))
        self.settled = True
        self.run_passes("dead")
        self.assertEqual(len(self.acts), 1)

    def test_an_oc_that_is_up_at_the_first_read_ends_the_driver_and_a_later_death_is_not_revived(self):
        self.run_passes("up")
        self.assertTrue(self.revive.done)
        self.run_passes("dead", n=5)
        self.assertEqual((self.acts, self.reads), ([], ["oc"]), "after done it does not even read")

    def test_a_seat_empty_by_a_stop_stays_down_and_one_the_room_left_empty_is_resumed(self):
        self.run_passes("vacant", n=3)
        self.assertEqual((self.acts, self.revive.done), ([], True))
        self.setUp()
        self.own = True
        self.run_passes("vacant")
        self.assertEqual(len(self.acts), 1)

    def test_an_unknown_read_neither_acts_nor_ends_the_driver(self):
        self.run_passes(None, n=3)
        self.assertEqual((self.acts, self.revive.done), ([], False))
        self.run_passes("dead")
        self.assertEqual(len(self.acts), 1)

    def test_no_holder_or_two_holders_do_nothing(self):
        for holders in ([], ["oc", "oc2"]):
            with self.subTest(holders=holders):
                self.setUp()
                self.holders = holders
                self.run_passes("dead", n=3)
                self.assertEqual((self.reads, self.acts, self.revive.done), ([], [], False))

    def test_a_stop_that_reaches_the_seat_drops_the_episode_and_the_seat_stays_down(self):
        self.run_passes("dead")
        self.epoch = 1                                          # an explicit stop
        self.run_passes("dead", n=5)
        self.assertEqual((len(self.acts), self.revive.done), (1, True))
        self.assertEqual(self.outcomes()[-1], "dropped")

    def test_it_gives_up_after_REVIVE_ATTEMPTS_refused_tries_and_names_it(self):
        self.fail = RuntimeError("no thread")
        self.run_passes("dead", n=100)                          # 50 minutes of 30 s passes
        self.assertEqual(len(self.acts), heal.REVIVE_ATTEMPTS)
        self.assertTrue(self.revive.done)
        self.assertEqual(self.outcomes()[-1], "dropped")
        self.assertIn("gave up after 5 attempts", self.rows[-1][0])

    def test_five_accepted_then_dead_tries_are_never_followed_by_a_sixth(self):
        """The budget is checked before Heal.step can dispatch: an accepted try that dies again, past the 900 s backoff, was retried."""
        self.run_passes("dead", n=200)                         # every try is accepted, and the seat is dead again at the next read
        self.assertEqual(len(self.acts), heal.REVIVE_ATTEMPTS)
        self.assertTrue(self.revive.done)
        self.assertEqual(self.outcomes()[-1], "dropped")
        self.assertIn("gave up after 5 attempts", self.rows[-1][0])

    def test_a_stop_after_the_budget_is_spent_is_dropped_by_heal_not_called_a_give_up(self):
        self.run_passes("dead", n=31)                          # the fifth accepted try is made at 1900 s, in the 31st pass; the next read would give up unless a stop moved first
        self.assertEqual(self.heal.ep["attempts"], heal.REVIVE_ATTEMPTS)
        self.epoch = 1
        self.run_passes("dead")
        self.assertIn("explicit stop", self.rows[-1][0])
        self.assertNotIn("gave up", self.rows[-1][0])
        self.assertEqual((len(self.acts), self.revive.done), (heal.REVIVE_ATTEMPTS, True))

    def test_a_holder_change_after_the_budget_is_spent_takes_heals_own_drop_path(self):
        self.run_passes("dead", n=31)
        self.holders = ["oc2"]
        self.run_passes("dead")
        self.assertIn("holder changed", self.rows[-2][0])      # the old episode is dropped by Heal, not given up on
        self.assertNotIn("gave up", " ".join(text for text, _ in self.rows))
        self.assertEqual(self.heal.ep["oc"], "oc2")            # and the new holder's own episode is the deferred F4: pinned as it is

    def test_unknown_reads_keep_the_episode_open_and_a_later_dead_read_is_still_within_its_budget(self):
        self.run_passes("dead")
        self.run_passes(None, n=40)                            # 20 minutes of unknown reads: the episode stays open
        self.assertFalse(self.revive.done)
        self.run_passes("dead", n=60)
        self.assertLessEqual(len(self.acts), heal.REVIVE_ATTEMPTS)

    def test_a_resume_that_holds_ends_the_episode_and_the_driver(self):
        self.run_passes("dead")
        self.run_passes("up", n=heal.STABLE_S // 30 + 3)
        self.assertEqual((len(self.acts), self.revive.done), (1, True))


class Resume(unittest.TestCase):
    """The act: a dead occupant goes through recover, a vacant seat through a vacant-only resume spawn."""

    def occ(self, ref):
        calls = []
        o = types.SimpleNamespace(ref=lambda oc: ref,
                                  recover=lambda *a, **kw: calls.append(("recover", a, kw)) or "r",
                                  spawn=lambda *a, **kw: calls.append(("spawn", a, kw)) or "s")
        return o, calls

    def test_an_occupant_is_recovered_on_its_generation_by_the_room(self):
        o, calls = self.occ(types.SimpleNamespace(generation=4))
        guard = object()
        self.assertEqual(heal.resume(o, "http://o", "oc", guard), "r")
        self.assertEqual(calls, [("recover", ("oc", 4, "resume", "http://o"), {"by": "room", "guard": guard})])

    def test_a_vacant_seat_is_resumed_vacant_only(self):
        o, calls = self.occ(None)
        guard = object()
        self.assertEqual(heal.resume(o, "http://o", "oc", guard), "s")
        self.assertEqual(calls, [("spawn", ("oc", "http://o"), {"resume": True, "by": "room", "vacant_only": True,
                                                                  "guard": guard})])


if __name__ == "__main__":
    unittest.main()
