"""P23-7: the Steward's check-in and grace timers (room/steward_timers.py), on a fake clock, with every effect injected and the
OC-activity read on a temp room log. No live state.

    python -m unittest room.tests.test_steward_timers
"""
import pathlib
import tempfile
import unittest

from room import db, steward_link, steward_timers as timers
from room.store import Store

MIN = 60


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class CheckInTimer(unittest.TestCase):
    def setUp(self):
        self.clock, self.posts, self.acted, self.oc = Clock(), [], set(), ["oc"]
        self.empty, self.alarms = "up", []             # empty: what the seat probe answers, "vacant", "dead", "up" or None (unknown)
        self.values = {"checkin_min": 30, "grace_min": 10}
        self.timer = timers.CheckIn(self.post, lambda ev, holders: bool(self.acted & set(holders)), lambda: self.oc,
                                    self.settings, lambda oc: self.empty, lambda oc, how, since: self.alarms.append((oc, how, since)),
                                    clock=self.clock, wall=lambda: 5000 + self.clock.t)

    def post(self, oc, body, meta):
        self.posts.append((oc, meta))
        return {"id": f"room:{len(self.posts)}"}

    def settings(self):
        if isinstance(self.values, Exception):
            raise self.values
        return self.values

    def test_the_first_check_in_waits_a_full_interval(self):
        self.timer.pass_()
        self.clock.t += 30 * MIN - 1
        self.timer.pass_()
        self.assertEqual(self.posts, [])
        self.clock.t += 1
        self.assertEqual(self.timer.pass_(), {"id": "room:1"})
        self.assertEqual(self.posts, [("oc", {"event": "steward_checkin", "checkin_min": 30})])

    def answered_then_quiet_for_an_interval(self):
        """The OC acts on the outstanding check-in: no post at once, none at interval - 1, one at the interval."""
        self.acted.add("oc")
        self.assertIsNone(self.timer.pass_())
        posts = len(self.posts)
        self.clock.t += 30 * MIN - 1
        self.timer.pass_()
        self.assertEqual(len(self.posts), posts, "a full quiet interval after the answer is detected")
        self.clock.t += 1
        self.timer.pass_()
        self.assertEqual(len(self.posts), posts + 1)

    def test_a_late_answer_waits_a_full_interval_and_nothing_catches_up(self):
        self.clock.t += 30 * MIN
        self.timer.pass_()
        for _ in range(4):
            self.clock.t += 30 * MIN
            self.timer.pass_()
        self.assertEqual(len(self.posts), 1, "nothing more while the OC has not acted")
        self.answered_then_quiet_for_an_interval()
        self.assertEqual(len(self.posts), 2, "never the missed four")

    def test_an_early_answer_also_restarts_the_interval(self):
        self.clock.t += 30 * MIN
        self.timer.pass_()
        self.clock.t += 5 * MIN
        self.answered_then_quiet_for_an_interval()

    def test_no_or_two_oc_holders_are_named_only_when_a_check_in_is_due(self):
        for holders, word in (([], "no OC holder"), (["oc", "oc2"], "oc, oc2")):
            with self.subTest(holders=holders):
                self.oc = holders
                self.assertIsNone(self.timer.pass_(), "nothing due: no error")
                self.clock.t += 30 * MIN
                with self.assertRaises(RuntimeError) as cm:
                    self.timer.pass_()
                self.assertIn(word, str(cm.exception))
                self.clock.t -= 30 * MIN
        self.assertEqual(self.posts, [])

    def test_an_outstanding_check_in_with_no_oc_holder_waits_without_an_error(self):
        self.clock.t += 30 * MIN
        self.timer.pass_()
        self.oc = []
        self.clock.t += 60 * MIN
        self.assertIsNone(self.timer.pass_())
        self.assertEqual(len(self.posts), 1)

    def test_a_settings_error_skips_the_pass(self):
        self.clock.t += 30 * MIN
        self.values = ValueError("settings.json: checkin_min is out of bounds")
        with self.assertRaises(ValueError):
            self.timer.pass_()
        self.assertEqual(self.posts, [])

    def test_the_outstanding_check_in_survives_the_oc_moving(self):
        self.clock.t += 30 * MIN
        self.timer.pass_()
        self.oc = ["oc2"]
        self.clock.t += 30 * MIN
        self.timer.pass_()
        self.assertEqual(len(self.posts), 1)
        self.acted.add("oc2")
        self.timer.pass_()
        self.assertEqual(len(self.posts), 1, "the same rule after a handoff: no post at once")
        self.clock.t += 30 * MIN
        self.timer.pass_()
        self.assertEqual(self.posts[-1][0], "oc2")
        self.assertEqual(len(self.posts), 2)

    def test_a_down_seat_gets_no_check_in_and_one_alarm_naming_how_when_one_falls_due(self):
        for how in ("vacant", "dead"):
            with self.subTest(how=how):
                self.setUp()
                self.empty = how
                self.clock.t += 30 * MIN - 1
                self.timer.pass_()
                self.assertEqual(self.alarms, [], "nothing is due yet: a boot into a vacant seat is not told at once")
                self.clock.t += 1
                for _ in range(3):
                    self.assertIsNone(self.timer.pass_())
                    self.clock.t += 30 * MIN
                self.assertEqual((self.posts, self.alarms), ([], [("oc", how, 5000 + 1000 + 30 * MIN - 1)]),
                                 "since is the first observation, a pass before the alarm fell due")

    def test_a_vacancy_clears_an_outstanding_check_in_and_the_next_vacancy_is_told_again(self):
        self.clock.t += 30 * MIN
        self.timer.pass_()
        self.assertEqual(len(self.posts), 1)
        self.empty = "dead"
        self.clock.t += 30 * MIN
        self.timer.pass_()
        self.assertEqual(self.alarms, [("oc", "dead", 5000 + 1000 + 3600)],
                         "the seat test runs before the outstanding check-in's early return")
        self.empty = "up"
        self.timer.pass_()
        self.assertEqual(len(self.posts), 2, "up again: the pending one was cleared, so the next check-in goes at once")
        self.empty = "vacant"
        self.clock.t += 30 * MIN
        self.timer.pass_()
        self.assertEqual([a[:2] for a in self.alarms], [("oc", "dead"), ("oc", "vacant")], "reset by the seat being positively up")

    def test_an_unknown_read_neither_ends_the_episode_nor_starts_another(self):
        self.empty = "dead"
        self.clock.t += 30 * MIN
        self.timer.pass_()
        first = self.alarms[0]
        for read in (None, "dead", None, None, "dead"):
            self.empty = read
            self.clock.t += 30 * MIN
            self.assertIsNone(self.timer.pass_(), "no check-in into a seat that may be dead")
        self.assertEqual((self.alarms, self.posts), ([first], []), "one episode, one alarm, its first observation kept")
        self.empty = "up"
        self.timer.pass_()
        self.assertEqual(len(self.posts), 1)
        self.assertIsNone(self.timer.episode)

    def test_an_unknown_read_with_no_episode_is_a_normal_pass(self):
        self.empty = None
        self.clock.t += 30 * MIN
        self.timer.pass_()
        self.assertEqual((len(self.posts), self.alarms), (1, []))

    def test_the_vacancy_of_one_of_two_holders_is_not_this_alarm(self):
        self.oc, self.empty = ["oc", "oc2"], "vacant"
        self.clock.t += 30 * MIN
        with self.assertRaises(RuntimeError):
            self.timer.pass_()
        self.assertEqual(self.alarms, [])


class Activity(unittest.TestCase):
    """activity_after on a real log: log order and kind, never the text."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store, self.log = Store(), db.Log(pathlib.Path(tmp.name) / "room.db")
        self.addCleanup(self.log.close)

    def rec(self, frm, kind, to=("room",)):
        return db.record(self.log, self.store, frm=frm, to=list(to), kind=kind, arc="ARC", body="x")

    def test_only_a_say_or_report_from_a_holder_after_the_check_in_counts(self):
        self.rec("oc", "say")
        ev = self.rec("room", "say", to=("oc",))
        self.rec("oc", "system")
        self.rec("engi", "say")
        self.assertFalse(timers.activity_after(self.log, ev, ["oc"]), "before it, a system row, another chair")
        self.rec("oc", "report")
        self.assertTrue(timers.activity_after(self.log, ev, ["oc"]))
        self.assertFalse(timers.activity_after(self.log, ev, ["oc2"]))


class GraceTimer(unittest.TestCase):
    def setUp(self):
        self.clock, self.sent, self.answers, self.empty = Clock(), [], [], ["VAL"]
        self.values = {"checkin_min": 30, "grace_min": 10}
        self.timer = timers.Grace(lambda: self.empty, self.settings, self.send, clock=self.clock, wall=lambda: 1792500000)
        self.timer.pass_()               # the first pass that sees VAL empty starts its episode

    def settings(self):
        if isinstance(self.values, Exception):
            raise self.values
        return self.values

    def send(self, kind, fields, event_id=None, now=None):
        """steward_link.send_event's shape: an answer is a state, (state, link) or an exception."""
        self.sent.append((kind, fields, event_id, now))
        answer = self.answers.pop(0) if self.answers else "accepted"
        if isinstance(answer, Exception):
            raise answer
        state, link = answer if isinstance(answer, tuple) else (answer, "0123456789abcdef")
        return steward_link.SendResult(state, event_id, "the steward room answered 403" if state == "refused" else "", link)

    def run_pass(self):
        try:
            self.timer.pass_()
            return None
        except RuntimeError as e:
            return str(e)

    def test_one_send_once_grace_has_passed(self):
        self.run_pass()
        self.clock.t += 10 * MIN - 1
        self.run_pass()
        self.assertEqual(self.sent, [])
        self.clock.t += 1
        self.assertIsNone(self.run_pass())
        [(kind, fields, event_id, now)] = self.sent
        self.assertEqual((kind, fields, now), ("role_unseated", {"role": "VAL", "since": 1792500000, "grace_s": 600}, 1792500000))
        self.assertRegex(event_id, r"^[0-9a-f]{32}$")
        self.clock.t += 60 * MIN
        self.run_pass()
        self.assertEqual(len(self.sent), 1, "accepted: never again this episode")

    def test_a_send_not_accepted_is_named_and_retried_later_with_the_same_id_and_ts(self):
        self.answers = ["unknown", OSError("reset"), "accepted"]
        self.clock.t += 10 * MIN
        self.assertIn("VAL: unknown", self.run_pass())
        self.clock.t += timers.RETRY_S - 1
        self.run_pass()
        self.assertEqual(len(self.sent), 1, "no tight loop")
        self.clock.t += 1
        self.assertIn("unknown (OSError)", self.run_pass())
        self.clock.t += timers.RETRY_S
        self.assertIsNone(self.run_pass())
        self.assertEqual(len({(s[2], s[3]) for s in self.sent}), 1, "one event_id and ts for every retry")

    def test_a_retry_after_a_settings_change_sends_the_same_envelope(self):
        self.answers = ["unknown", "accepted"]
        self.clock.t += 10 * MIN
        self.run_pass()
        self.values = {"checkin_min": 30, "grace_min": 25}
        self.clock.t += timers.RETRY_S
        self.assertIsNone(self.run_pass(), "a sent episode is retried; the longer grace governs only what was never sent")
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.sent[0], self.sent[1], "kind, fields, event_id and now all identical")

    def test_an_echo_of_another_id_is_not_a_send(self):
        self.timer.send = lambda kind, fields, event_id=None, now=None: steward_link.SendResult("accepted", "0" * 32, "", None)
        self.clock.t += 10 * MIN
        self.assertIn("VAL: unknown", self.run_pass())

    def test_a_refusal_is_named_and_retried_until_accepted_without_a_reset(self):
        self.answers = ["refused", "accepted"]
        self.clock.t += 10 * MIN
        self.assertIn("VAL: refused (the steward room answered 403)", self.run_pass())
        self.clock.t += timers.RETRY_S
        self.assertIsNone(self.run_pass())
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.sent[0], self.sent[1])
        self.clock.t += 60 * MIN
        self.run_pass()
        self.assertEqual(len(self.sent), 2, "accepted ends it")

    def test_a_room_with_no_link_retries_quietly_and_a_linked_one_is_named(self):
        self.answers = [("not-linked", None), ("not-linked", "0123456789abcdef")]
        self.clock.t += 10 * MIN
        self.assertIsNone(self.run_pass(), "no token: nobody to tell, not an error")
        self.clock.t += timers.RETRY_S
        self.assertIn("VAL: not-linked", self.run_pass())
        self.assertEqual(len(self.sent), 2)

    def test_recovery_ends_the_episode_and_the_next_waits_a_full_grace_with_a_new_id(self):
        self.clock.t += 10 * MIN
        self.run_pass()
        self.empty = []
        self.run_pass()
        self.empty = ["VAL"]
        self.run_pass()
        self.clock.t += 10 * MIN - 1
        self.run_pass()
        self.assertEqual(len(self.sent), 1)
        self.clock.t += 1
        self.run_pass()
        self.assertEqual(len(self.sent), 2)
        self.assertNotEqual(self.sent[0][2], self.sent[1][2])

    def test_a_settings_error_sends_nothing(self):
        self.clock.t += 10 * MIN
        self.values = ValueError("settings.json will not read")
        with self.assertRaises(ValueError):
            self.timer.pass_()
        self.assertEqual(self.sent, [])


if __name__ == "__main__":
    unittest.main()
