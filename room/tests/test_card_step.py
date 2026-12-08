"""P46-10: the Create Room flow's card step (room/card_step.py): a starter card is written and the flow waits on its review.

    python -m unittest room.tests.test_card_step
"""
import json
import pathlib
import re
import tempfile
import unittest
from unittest import mock

from room import canon, card_step, create_flow, roomconfig, roster_seed, starter_card
from room.tests import universal_fixture
from room.tests.universal_fixture import set_up as setUpModule, tear_down as tearDownModule

REL = "canon/anchors/beta_arc/Anchor_Card.md"


class CardStepTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.project, self.uni = self.root / "beta", self.root / "universal"
        self.fnd = self.project / "canon" / "foundation"
        self.uni.mkdir()
        self.fnd.mkdir(parents=True)
        for name in universal_fixture.OWNER_DOCS:
            (self.uni / name).write_text(f"universal {name}\n", encoding="utf-8")
        (self.fnd / "Beta_Project_Canon.md").write_text("---\ntype: index\ndescription: Beta canon\n---\n## §0 — Rules\n\nFILL IN\n", encoding="utf-8")
        self.row = {"id": "beta", "display_name": "Beta", "project_dir": str(self.project), "arc": "beta_arc",
                    "canon_foundation": str(self.fnd)}
        for patcher in (mock.patch("room.card_step.registry.get", side_effect=lambda room_id: dict(self.row)),
                        mock.patch("room.card_step.universal_root", side_effect=lambda: str(self.uni))):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.store = create_flow.Store(self.root / "creates")
        record = create_flow.new_record(self.store, {"display_name": "Beta", "project_dir": str(self.project)}, ["card"])
        record["room_id"] = "beta"
        self.store.save(record)
        self.sent, self.reply = [], lambda receipt: (200, {"receipt": {"id": receipt}, "outcome": "ok", "detail": "logged room:1"}, receipt)
        self.flow = create_flow.Flow(self.store, {"card": card_step.CardStep(call=self.call)}, record["create_id"])
        self.card = pathlib.Path(starter_card.card_path(str(self.fnd), "beta_arc"))

    def call(self, room_id, endpoint, body=None, receipt_id=None):
        self.sent.append((room_id, endpoint, body, receipt_id))
        return self.reply(receipt_id)

    def step(self):
        return self.flow.record()["steps"][0]

    def review(self, line):
        self.card.write_text(re.sub(r"(?m)^review: .*$", f"review: {line}", self.card.read_text(encoding="utf-8"), count=1), encoding="utf-8")

    def test_the_starter_is_written_and_the_flow_waits_on_its_review_with_a_path_free_echo(self):
        self.flow.advance()
        step = self.step()
        self.assertEqual((step["state"], step["reason"]), ("waiting", "the starter card is written and unreviewed; orch was asked to fill it in"))
        self.assertEqual(step["echo"]["asked"], "sent")
        self.assertEqual(step["echo"]["state"], "starter")
        self.assertEqual((step["echo"]["card"], step["echo"]["written"]), (REL, True))
        self.assertIsNone(step["prompt"])                                          # a sent ask names no prompt: the watch polls it
        self.assertEqual(starter_card.read_state(str(self.card), str(self.fnd), str(self.uni))["state"], "starter")
        self.assertEqual(create_flow.outcome(self.flow.record()), "waiting")
        self.assertNotIn(str(self.root).replace("\\", "/"), json.dumps(create_flow.view(self.flow.record())).replace("\\\\", "/"))

    def test_a_sent_ask_finishes_without_a_resume_once_the_card_is_reviewed_with_one_ask_and_the_card_unchanged(self):
        self.flow.advance()
        self.flow.advance()                                       # no resume, still a starter: judged again, still waiting
        self.assertEqual(self.step()["state"], "waiting")
        self.review("PASS revw room:1")
        written = self.card.read_bytes()
        self.flow.advance()                                       # no resume: the sent wait names no prompt, so the watch's advance finishes it
        step = self.step()
        self.assertEqual((step["state"], step["echo"]["state"], step["echo"]["written"]), ("done", "reviewed", True))
        self.assertEqual(self.card.read_bytes(), written)
        self.assertEqual(len(self.sent), 1)

    def test_the_watch_finishes_the_card_when_the_review_lands_between_ticks_and_goes_on_to_the_next_step(self):
        class Verify(create_flow.Step):
            name = "verify"

            def prepare(self, ctx):
                return {}
        record = self.flow.record()
        record["steps"].append(create_flow._row("verify"))
        self.store.save(record)
        flow = create_flow.Flow(self.store, {"card": card_step.CardStep(call=self.call), "verify": Verify()}, record["create_id"])
        now, ticks = [0.0], []

        def sleep(seconds):
            now[0] += seconds
            ticks.append(now[0])
            if len(ticks) == 2:
                self.review("PASS revw room:1")                   # the new room's OC and revw finish while the watch sleeps
        thread = create_flow.arm_watch(lambda create_id: flow, self.store, flow.create_id, say=lambda text: None, window_s=100, tick_s=10,
                                       sleep=sleep, clock=lambda: now[0])
        thread.join(5)
        self.assertFalse(thread.is_alive())
        record = flow.record()
        self.assertEqual((create_flow.outcome(record), record["watch"]["state"], record["watch"]["why"]), ("green", "ended", "green"))
        self.assertEqual(len(self.sent), 1)

    def test_the_watch_window_is_long_enough_for_a_new_rooms_review_and_a_lapsed_one_pauses_the_flow(self):
        self.assertEqual(create_flow.WATCH_WINDOW_S, 1800)
        now = [0.0]

        def sleep(seconds):
            now[0] += seconds
        thread = create_flow.arm_watch(lambda create_id: self.flow, self.store, self.flow.create_id, say=lambda text: None, window_s=30, tick_s=10,
                                       sleep=sleep, clock=lambda: now[0])
        thread.join(5)
        record = self.flow.record()
        self.assertEqual((record["watch"]["state"], create_flow.outcome(record)), ("ended", "paused"))
        self.assertIn("Resume", record["watch"]["why"])

    def test_a_pass_card_that_was_already_there_is_kept_and_the_step_is_done(self):
        starter_card.write(str(self.card), starter_card.build("Beta", str(self.fnd), str(self.uni)))
        self.review("PASS revw room:1")
        before = self.card.read_bytes()
        self.flow.advance()
        step = self.step()
        self.assertEqual((step["state"], step["echo"]["written"]), ("done", False))
        self.assertEqual(self.card.read_bytes(), before)

    def test_a_reviewed_card_whose_source_moved_waits_again_and_names_the_file(self):
        self.flow.advance()
        self.review("PASS revw room:1")
        (self.fnd / "Beta_Project_Canon.md").write_text("changed\n", encoding="utf-8")
        self.flow.advance(resume=True)
        step = self.step()
        self.assertEqual(step["state"], "waiting")
        self.assertIn("Beta_Project_Canon.md", step["reason"])
        self.assertEqual(step["echo"]["state"], "stale")
        self.assertIsNone(step["prompt"])

    def test_a_review_line_that_is_not_a_pass_keeps_the_wait_and_says_what_it_reads(self):
        self.flow.advance()
        self.review("FAIL revw room:2")
        self.flow.advance(resume=True)
        self.assertEqual(self.step()["state"], "waiting")
        self.assertEqual(self.step()["reason"], "the card's review line is `FAIL revw room:2`, not a PASS; orch was asked to fill it in")

    def test_a_crash_after_the_write_adopts_the_card_that_is_there_and_still_waits(self):
        self.flow.advance()
        record = self.flow.record()
        record["steps"][0].update(state="running", applied=None)   # the card is on disk, the outcome was not recorded
        self.store.save(record)
        self.flow.advance(resume=True)
        step = self.step()
        self.assertEqual((step["state"], step["echo"]["state"]), ("waiting", "starter"))
        self.assertEqual(step["applied"], {"card": "kept", "asked": "sent"})           # the ask was recorded sent: adopted, not asked again
        self.assertEqual(len(self.sent), 1)

    def test_the_ask_is_one_say_to_the_new_oc_with_the_review_steps_under_one_receipt(self):
        self.flow.advance()
        [(room_id, endpoint, body, receipt)] = self.sent
        self.assertEqual((room_id, endpoint, set(body), body["to"]), ("beta", "say", {"to", "body"}, "orch"))
        self.assertIn(REL, body["body"])
        self.assertIn("revw reviews it", body["body"])
        self.assertIn("continues by itself once the card reads reviewed", body["body"])
        self.assertIn("only needed if its watch window ended", body["body"])
        self.assertNotIn("then Resume", body["body"])
        self.assertNotIn(str(self.root).replace("\\", "/"), body["body"].replace("\\", "/"))
        self.assertEqual(receipt, card_step.receipt_id(self.flow.record()["create_id"]))
        self.assertRegex(receipt, r"[0-9a-f]{32}\Z")
        self.flow.advance(resume=True)                                             # judged again, never asked again
        self.assertEqual(len(self.sent), 1)

    def test_a_card_reviewed_before_the_step_ran_is_adopted_without_an_ask(self):
        starter_card.write(str(self.card), starter_card.build("Beta", str(self.fnd), str(self.uni)))
        self.review("PASS revw room:1")
        self.flow.advance()
        self.assertEqual((self.step()["state"], self.sent), ("done", []))

    def test_a_crash_before_the_ask_was_recorded_asks_it_under_the_same_receipt(self):
        self.flow.advance()
        record = self.flow.record()
        record["steps"][0].update(state="running", applied=None, echo=None)         # the card is on disk, no verdict and no ask recorded
        self.store.save(record)
        self.flow.advance(resume=True)
        self.assertEqual([s[3] for s in self.sent], [self.sent[0][3]] * 2)
        self.assertEqual((self.step()["state"], self.step()["echo"]["asked"]), ("waiting", "sent"))

    def test_an_unconfirmed_ask_waits_and_a_resume_keeps_the_card_and_asks_again_under_the_same_receipt(self):
        def lost(receipt):
            raise card_step.steward_link.StewardLinkError("timeout", "no answer")
        self.reply = lost
        self.flow.advance()
        step, written = self.step(), self.card.read_bytes()
        self.assertEqual((step["state"], step["echo"]["asked"]), ("waiting", "unconfirmed (timeout)"))
        self.assertIn("Resume asks again under the same receipt", step["reason"])
        self.assertIn("revw reviews it", step["prompt"])
        self.assertTrue(step["prompt"].endswith("then Resume"))
        self.assertIsNone(step["applied"])
        self.reply = lambda receipt: (200, {"receipt": {"id": receipt}, "outcome": "ok", "replayed": True, "detail": "logged room:1"}, receipt)
        self.flow.advance()                                                        # the watch never retries a prompt wait
        self.assertEqual(len(self.sent), 1)
        self.flow.advance(resume=True)
        step = self.step()
        self.assertEqual((step["state"], step["echo"]["asked"], len(self.sent)), ("waiting", "sent", 2))
        self.assertEqual(self.sent[0][3], self.sent[1][3])
        self.assertEqual(self.card.read_bytes(), written)
        self.assertEqual(step["reason"], "the starter card is written and unreviewed; orch was asked to fill it in")

    def test_a_pending_receipt_says_it_needs_reconciling_and_does_not_promise_a_resume_clears_it(self):
        self.reply = lambda receipt: (409, {"error": "this receipt id has an intent with no outcome yet; reconcile in the log, do not rerun"}, receipt)
        self.flow.advance()
        step = self.step()
        self.assertEqual((step["state"], step["echo"]["asked"]), ("waiting", "pending"))
        self.assertIn("needs reconciling in the room log", step["reason"])
        self.assertIn("a Resume only asks again", step["reason"])
        self.assertIn("revw reviews it", step["prompt"])
        self.flow.advance(resume=True)
        self.assertEqual((self.step()["echo"]["asked"], len(self.sent)), ("pending", 2))

    def test_a_wait_with_no_recorded_ask_keeps_its_prompt_and_the_watch_leaves_it_to_a_resume(self):
        self.flow.advance()
        record = self.flow.record()
        record["steps"][0]["applied"] = {"card": "written"}                         # a record written before the ask existed
        self.store.save(record)
        self.flow.advance(resume=True)
        step = self.step()
        self.assertEqual(step["state"], "waiting")
        self.assertIn("revw reviews it", step["prompt"])
        self.flow.advance()
        self.assertEqual(self.step()["attempt"], 2)                                 # the watch's advance did not run it again
        self.assertEqual(len(self.sent), 1)

    def test_an_answer_that_is_not_ok_for_our_receipt_never_counts_as_sent(self):
        answers = {"another receipt": lambda r: (200, {"receipt": {"id": "0" * 32}, "outcome": "ok"}, r),
                   "outcome refused": lambda r: (200, {"receipt": {"id": r}, "outcome": "refused"}, r),
                   "not logged": lambda r: (503, {"error": "the say was not logged (OSError)"}, r),
                   "no body": lambda r: (200, None, r)}
        for name, reply in answers.items():
            with self.subTest(name):
                self.setUp()
                self.reply = reply
                self.flow.advance()
                self.assertEqual(self.step()["state"], "failed")
                self.assertTrue(self.step()["echo"]["asked"].startswith("refused"))
                self.assertTrue(self.card.exists())

    def test_no_foundation_and_an_unreadable_universal_fail_by_name_and_write_nothing(self):
        self.row["canon_foundation"] = None
        self.flow.advance()
        self.assertEqual(self.step()["state"], "failed")
        self.assertIn("no canon foundation configured", self.step()["reason"])
        self.row["canon_foundation"] = str(self.fnd)
        with mock.patch("room.card_step.universal_root", side_effect=canon.CanonError("universal snapshot: gone")):
            self.flow.advance(resume=True)
        self.assertEqual(self.step()["state"], "failed")
        self.assertIn("universal snapshot: gone", self.step()["reason"])
        self.assertFalse(self.card.exists())

    def test_state_of_reads_the_card_live_for_verify(self):
        self.assertEqual(card_step.state_of({"steps": []}), "not built")
        self.assertEqual(card_step.state_of(self.flow.record()), "not started")
        self.flow.advance()
        self.assertEqual(card_step.state_of(self.flow.record()), "starter")
        self.review("PASS revw room:1")
        self.assertEqual(card_step.state_of(self.flow.record()), "reviewed")
        (self.fnd / "Beta_Project_Canon.md").write_text("changed\n", encoding="utf-8")
        self.assertEqual(card_step.state_of(self.flow.record()), "stale")           # a step done earlier does not keep Verify green
        (self.uni / "OWNER-RULES.md").unlink()
        self.assertEqual(card_step.state_of(self.flow.record()), "unknown")

    def seed(self, *roster):
        """A real roster seed in a room home on the registry row: the OC plus `roster`."""
        home = self.root / "home"
        home.mkdir(exist_ok=True)
        cfg = roomconfig.current()
        roster_seed.write(str(home), roster_seed.build(str(self.project), list(roster), cfg), str(self.project), cfg)
        self.row["room_home"] = str(home)

    def seat_list(self, seats):
        """The room answers `state` with `seats`; every other call keeps the default sent-ask answer."""
        sent_ok = self.reply

        def call(room_id, endpoint, body=None, receipt_id=None):
            if endpoint == "state":
                return 200, {"data": {"seats": seats}}, "r"
            self.sent.append((room_id, endpoint, body, receipt_id))
            return sent_ok(receipt_id)
        self.flow.steps["card"].call = call

    def test_a_room_with_no_reviewer_skips_the_card_with_no_write_and_no_ask_and_verify_accepts_it(self):
        self.seed()
        self.seat_list({"orch": {"roles": ["OC"]}})
        self.flow.advance()
        step = self.step()
        self.assertEqual((step["state"], step["reason"], step["echo"]), ("skipped", card_step.NO_REVIEWER_WHY, {"skip": card_step.NO_REVIEWER}))
        self.assertEqual((self.sent, self.card.exists()), ([], False))
        self.assertEqual(card_step.state_of(self.flow.record()), card_step.NO_REVIEWER)

    def test_a_record_already_waiting_on_a_review_is_skipped_when_judged_again_and_its_card_is_left(self):
        self.flow.advance()                                       # no room home yet: no proof, so it waits as it did before the skip existed
        self.assertEqual((self.step()["state"], len(self.sent)), ("waiting", 1))
        written = self.card.read_bytes()
        self.seed()
        self.seat_list({"orch": {"roles": ["OC"]}})
        self.flow.advance()                                       # the watch's advance, no resume
        step = self.step()
        self.assertEqual((step["state"], step["echo"]["skip"], step["echo"]["state"]), ("skipped", card_step.NO_REVIEWER, "starter"))
        self.assertEqual((self.card.read_bytes(), len(self.sent)), (written, 1))
        self.assertEqual(card_step.state_of(self.flow.record()), card_step.NO_REVIEWER)

    def test_a_record_waiting_on_an_unconfirmed_ask_is_skipped_by_a_resume_without_asking_again(self):
        def lost(receipt):
            raise card_step.steward_link.StewardLinkError("timeout", "no answer")
        self.reply = lost
        self.flow.advance()                                       # applied is not kept for an unconfirmed ask, so a Resume reaches apply
        self.assertEqual((self.step()["state"], self.step()["applied"], len(self.sent)), ("waiting", None, 1))
        self.seed()
        self.seat_list({"orch": {"roles": ["OC"]}})
        self.flow.advance(resume=True)
        self.assertEqual((self.step()["state"], self.step()["echo"]["skip"], len(self.sent)), ("skipped", card_step.NO_REVIEWER, 1))

    def test_a_configured_reviewer_or_no_proof_of_none_keeps_the_review_gate(self):
        alone = {"orch": {"roles": ["OC"]}}
        cases = {"seeded with a reviewer, gone from the seat list": (("REV",), alone),
                 "a reviewer added after the seed, not running": ((), {**alone, "revw": {"roles": ["REV"]}}),
                 "seat list not built": ((), {"unknown": "seats could not be built"}),
                 "a seat with no readable roles": ((), {**alone, "x": {}}),
                 "no OC in the list": ((), {})}
        for name, (roster, seats) in cases.items():
            with self.subTest(name):
                self.setUp()
                self.seed(*roster)
                self.seat_list(seats)
                self.flow.advance()
                self.assertEqual((self.step()["state"], len(self.sent)), ("waiting", 1))
        with self.subTest("an unreadable seed"):
            self.setUp()
            self.seed()
            (pathlib.Path(self.row["room_home"]) / roster_seed.SEED_FILE).write_text("{", encoding="utf-8")
            self.seat_list(alone)
            self.flow.advance()
            self.assertEqual((self.step()["state"], len(self.sent)), ("waiting", 1))

    def test_relative_names_the_card_under_the_project_or_from_its_anchors_folder(self):
        self.assertEqual(card_step.relative(str(self.card), str(self.project)), REL)
        self.assertEqual(card_step.relative(str(self.card), str(self.root / "elsewhere")), "anchors/beta_arc/Anchor_Card.md")


if __name__ == "__main__":
    unittest.main()
