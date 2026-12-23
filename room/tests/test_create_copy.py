"""P54-5: the Create Room page's plain words (room/create_copy.py).

    python -m unittest room.tests.test_create_copy
"""
import unittest

from room import create_copy, create_flow


class Copy(unittest.TestCase):
    def test_every_step_has_a_title_and_a_line_and_nothing_else_has_an_entry(self):
        self.assertEqual(set(create_copy.STEPS), set(create_flow.STEP_NAMES))
        for step, (title, line) in create_copy.STEPS.items():
            with self.subTest(step=step):
                self.assertTrue(title.strip() and line.strip())

    def test_only_the_steps_that_wait_in_a_normal_run_have_a_hint(self):
        reasons = {"boot": create_copy.BOOT_NOT_ISSUED, "guest": "waiting for guest g1 to join: give it the join prompt", "push": "approval pending: tap, then Resume"}
        for step in create_flow.STEP_NAMES:
            with self.subTest(step=step):
                got = create_copy.hint(step, reasons.get(step, "not yet"), 10, create_flow.WATCH_WINDOW_S, False)
                self.assertEqual(got is not None, step in ("boot", "guest", "push", "seats", "card", "verify"))

    def test_boot_switches_to_the_late_line_at_the_late_second_and_not_before(self):
        before = create_copy.hint("boot", create_copy.BOOT_NOT_ISSUED, create_copy.BOOT_LATE_S - 1, 1800, False)
        at = create_copy.hint("boot", create_copy.BOOT_NOT_ISSUED, create_copy.BOOT_LATE_S, 1800, False)
        self.assertIn("usually takes several minutes", before)
        self.assertEqual(at, "Taking longer than expected: check the room's task on the Projects page, then Resume.")

    def test_the_late_line_makes_no_fault_claim(self):
        late = create_copy.hint("boot", create_copy.BOOT_NOT_ISSUED, 9999, 1800, False)
        for word in ("not valid", "failed", "stuck", "broken"):
            self.assertNotIn(word, late)

    def test_a_boot_with_no_elapsed_reads_the_usual_line_and_a_boot_reason_that_is_not_the_normal_wait_has_none(self):
        self.assertIn("usually", create_copy.hint("boot", create_copy.BOOT_NOT_ISSUED + "; the boot watcher is being armed", None, 1800, False))
        self.assertIsNone(create_copy.hint("boot", "the credential pair is not valid and matching: delivery", 9999, 1800, False))
        self.assertIsNone(create_copy.hint("boot", None, 5, 1800, False))

    def test_guest_and_push_say_waiting_for_you_only_for_the_reasons_that_wait_on_the_person(self):
        you = (("guest", "waiting for guest g1 to join: give it the join prompt"), ("push", "approval pending: tap, then Resume"),
               ("push", "the owner has no enrolled credential: enroll the key, then Resume"))
        for step, reason in you:
            with self.subTest(reason=reason):
                self.assertEqual(create_copy.hint(step, reason, 5, 1800, False), f"Waiting for you: {reason}")
        # the producers' other waits (push_step 274/275/195, guest_step 117/120/128-132, a step with no body) are not on the person: the raw reason stands alone
        not_you = (("push", "the push is submitted (attempt 1) and the broker has not finished it; it is not resubmitted"),
                   ("push", "the push may have reached the broker; its outcome is in the room's log and it is not resubmitted"),
                   ("push", "the remote head could not be read: timed out"),
                   ("guest", "the guest list could not be read (OSError); polling"),
                   ("guest", "the room did not take the add (OSError); adding again"),
                   ("guest", "guest g1 joined but its wake is off, not armed: no reason given"),
                   ("guest", "step body not built: guest"), ("guest", None), ("push", None), ("push", 7))
        for step, reason in not_you:
            with self.subTest(reason=reason):
                self.assertIsNone(create_copy.hint(step, reason, 5, 1800, False))

    def test_the_watch_steps_name_their_own_subject_and_a_window_per_watch_and_promise_no_time_left(self):
        seats, card, verify = (create_copy.hint(step, "x", 5, 1800, False) for step in ("seats", "card", "verify"))
        self.assertEqual(len({seats, card, verify}), 3)                # one line per step, not a shared one
        self.assertTrue(seats.startswith("Waiting for the seats to finish booting: x."))
        self.assertTrue(card.startswith("Waiting for the OC to fill in the starter card and REVW to review it: x."))
        self.assertTrue(verify.startswith("Waiting for the final check: first anchor, seats, card, remote head: x."))
        for line in (seats, card, verify):
            self.assertIn("The room checks for up to 30 minutes at a time, and pauses sooner when it needs you", line)
            self.assertNotRegex(line, r"whole setup|at most|remain|left|more minutes")      # every Resume and daemon start arms a new window: no total is claimed
        self.assertIn("up to 10 minutes at a time", create_copy.hint("card", "x", 5, 600, False))

    def test_a_paused_watch_step_claims_no_elapsed_time_because_a_card_that_needs_a_person_ends_the_watch_early(self):
        paused = create_copy.hint("card", "the card needs reconciling in the room log", 5, 1800, True)
        self.assertIn("The watch on the whole setup has ended; Resume continues it.", paused)
        self.assertIn("needs reconciling in the room log", paused)
        self.assertNotRegex(paused, r"\d+ minutes|30")

    def test_a_read_error_reason_is_in_the_watch_steps_line_and_a_reason_that_ends_in_a_period_is_not_doubled(self):
        line = create_copy.hint("seats", "the seat state could not be read (OSError)", 5, 1800, False)
        self.assertIn("could not be read (OSError).", line)
        self.assertNotIn("..", create_copy.hint("seats", "not booted.", 5, 1800, False))


if __name__ == "__main__":
    unittest.main()
