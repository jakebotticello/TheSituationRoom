"""P46-1: the Create Room flow engine (room/create_flow.py): the record, the four-phase runner with crash adoption by stamp, the computed
outcome, and the finite watch.

    python -m unittest room.tests.test_create_flow
"""
import json
import pathlib
import tempfile
import unittest
from unittest import mock

from room import create_copy, create_flow
from room.create_flow import Step, StepError, done, skipped, waiting


class Probe(Step):
    """A step whose four phases are scripted by the test; `calls` records the order they ran in."""

    def __init__(self, name, calls, prepare=None, apply=None, readback=None, provenance="none", verdict=None, adopted=None):
        self.name, self.calls = name, calls
        self._prepare, self._apply, self._readback, self._prov, self._verdict, self._adopted = prepare, apply, readback, provenance, verdict, adopted

    def prepare(self, ctx):
        self.calls.append(f"{self.name}.prepare")
        return self._prepare(ctx) if self._prepare else {"id": self.name}

    def apply(self, ctx, intent):
        self.calls.append(f"{self.name}.apply")
        return self._apply(ctx, intent) if self._apply else {"made": self.name}

    def readback(self, ctx, intent):
        self.calls.append(f"{self.name}.readback")
        return self._readback(ctx, intent) if self._readback else {}

    def provenance(self, ctx, intent, observed):
        return self._prov

    def adopted(self, ctx, intent, observed):
        return self._adopted(ctx, intent, observed) if self._adopted else {}

    def verdict(self, ctx, intent, applied, observed):
        return self._verdict(ctx, intent, applied, observed) if self._verdict else done({"ok": self.name})


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = create_flow.Store(pathlib.Path(tmp.name) / "creates")
        self.calls = []

    def flow(self, *steps, form=None):
        table = {step.name: step for step in steps}
        record = create_flow.new_record(self.store, form or {"display_name": "X", "project_dir": "C:/p/x"}, list(table))
        return create_flow.Flow(self.store, table, record["create_id"])

    def steps(self, flow):
        return {step["step"]: step for step in flow.record()["steps"]}


class Runner(Base):
    def test_steps_run_in_order_each_persisted_and_the_flow_is_green_only_when_verify_is_done(self):
        flow = self.flow(Probe("a", self.calls), Probe("b", self.calls), Probe("verify", self.calls))
        record = flow.advance()
        self.assertEqual([s["state"] for s in record["steps"]], ["done"] * 3)
        self.assertEqual(create_flow.outcome(record), "green")
        self.assertEqual(self.calls, ["a.prepare", "a.apply", "a.readback", "b.prepare", "b.apply", "b.readback", "verify.prepare",
                                      "verify.apply", "verify.readback"])
        flow2 = self.flow(Probe("a", self.calls), Probe("b", self.calls))
        self.assertEqual(create_flow.outcome(flow2.advance()), "running")        # all finished but no verify step: not green

    def test_the_intent_is_on_disk_before_the_effect_and_the_applied_facts_after(self):
        seen = {}

        def apply(ctx, intent):
            seen["intent"] = self.steps(flow)["a"]["intent"]
            seen["applied"] = self.steps(flow)["a"]["applied"]
            return {"made": 1}
        flow = self.flow(Probe("a", self.calls, apply=apply))
        flow.advance()
        self.assertEqual((seen["intent"], seen["applied"]), ({"id": "a"}, None))
        self.assertEqual(self.steps(flow)["a"]["applied"], {"made": 1})

    def test_a_step_stops_the_flow_at_failed_or_waiting_and_until_stops_after_the_named_step(self):
        flow = self.flow(Probe("a", self.calls), Probe("b", self.calls, verdict=lambda *a: waiting("not yet", "ask 1")), Probe("c", self.calls))
        record = flow.advance()
        self.assertEqual([s["state"] for s in record["steps"]], ["done", "waiting", "pending"])
        self.assertEqual((record["steps"][1]["reason"], record["steps"][1]["prompt"]), ("not yet", "ask 1"))
        flow = self.flow(Probe("a", self.calls), Probe("b", self.calls), Probe("c", self.calls))
        self.assertEqual([s["state"] for s in flow.advance(until="b")["steps"]], ["done", "done", "pending"])

    def test_an_exception_is_a_failed_step_with_its_type_and_a_step_error_carries_its_status(self):
        flow = self.flow(Probe("a", self.calls, apply=lambda c, i: 1 / 0), Probe("b", self.calls))
        record = flow.advance()
        self.assertEqual((record["steps"][0]["state"], record["steps"][0]["reason"]), ("failed", "ZeroDivisionError: division by zero"))
        self.assertEqual(record["steps"][1]["state"], "pending")
        refuse = self.flow(Probe("a", self.calls, prepare=lambda c: (_ for _ in ()).throw(StepError(409, "named refusal"))))
        step = refuse.advance()["steps"][0]
        self.assertEqual((step["state"], step["reason"], step["echo"]), ("failed", "named refusal", {"status": 409}))

    def test_a_failed_step_is_retried_only_by_a_resume_and_counts_the_attempt(self):
        flow = self.flow(Probe("a", self.calls, apply=lambda c, i: 1 / 0))
        flow.advance()
        flow.advance()                                         # the watch's advance: no retry
        self.assertEqual(self.steps(flow)["a"]["attempt"], 1)
        flow.steps["a"]._apply = lambda c, i: {"made": 1}
        record = flow.advance(resume=True)
        self.assertEqual((record["steps"][0]["state"], record["steps"][0]["attempt"]), ("done", 2))

    def test_prepare_can_finish_a_step_without_an_effect(self):
        flow = self.flow(Probe("a", self.calls, prepare=lambda c: skipped("not asked")), Probe("b", self.calls, prepare=lambda c: done()))
        record = flow.advance()
        self.assertEqual([s["state"] for s in record["steps"]], ["skipped", "done"])
        self.assertNotIn("a.apply", self.calls)

    def test_a_step_with_an_applied_effect_is_judged_again_never_applied_again(self):
        verdicts = iter([waiting("the world has not caught up"), done()])
        flow = self.flow(Probe("a", self.calls, verdict=lambda *a: next(verdicts)))
        flow.advance()
        self.assertEqual(self.steps(flow)["a"]["state"], "waiting")
        flow.advance()
        self.assertEqual(self.steps(flow)["a"]["state"], "done")
        self.assertEqual(self.calls.count("a.apply"), 1)

    def test_a_verdict_that_asks_again_waits_and_the_next_resume_applies_again_with_a_higher_attempt(self):
        seen = []
        verdicts = iter([create_flow.Result("waiting", "the owner's tap is owed", None, "ask 9", True), done()])
        flow = self.flow(Probe("a", self.calls, apply=lambda c, i: seen.append(c.prior("a")["attempt"]) or {"submitted": len(seen)},
                               verdict=lambda *a: next(verdicts)))
        record = flow.advance()
        self.assertEqual((record["steps"][0]["state"], record["steps"][0]["applied"], record["steps"][0]["prompt"]), ("waiting", None, "ask 9"))
        record = flow.advance(resume=True)
        self.assertEqual((record["steps"][0]["state"], seen, self.calls.count("a.apply")), ("done", [1, 2], 2))

    def test_a_step_waiting_on_a_prompt_is_not_run_by_an_ordinary_advance_only_by_a_resume(self):
        verdicts = iter([create_flow.Result("waiting", "the owner's tap is owed", None, "ask 9", True), done()])
        flow = self.flow(Probe("a", self.calls, verdict=lambda *a: next(verdicts)))
        flow.advance()
        self.assertEqual(self.calls.count("a.apply"), 1)
        record = flow.advance()                                # a watch tick: nothing runs, nothing is sent again
        self.assertEqual((self.calls.count("a.apply"), record["steps"][0]["state"], record["steps"][0]["attempt"]), (1, "waiting", 1))
        self.assertEqual(flow.advance(resume=True)["steps"][0]["state"], "done")
        self.assertEqual(self.calls.count("a.apply"), 2)

    def test_a_record_step_with_no_registered_body_is_waiting_never_green(self):
        record = create_flow.new_record(self.store, {"display_name": "X"}, ["ghost", "verify"])
        flow = create_flow.Flow(self.store, {"verify": Probe("verify", self.calls)}, record["create_id"])
        out = flow.advance()
        self.assertEqual((out["steps"][0]["state"], create_flow.outcome(out)), ("waiting", "waiting"))
        self.assertIn("not built", out["steps"][0]["reason"])


class CrashAdoption(Base):
    """A step found running with an intent and no applied is a crash: read back first, adopt only a stamped effect."""

    def crashed(self, provenance, adopted=None, **kwargs):
        step = Probe("a", self.calls, provenance=provenance, adopted=adopted, **kwargs)
        flow = self.flow(step)
        record = flow.record()
        record["steps"][0].update(state="running", intent={"id": "a"}, attempt=1)
        self.store.save(record)
        return flow

    def test_an_effect_with_this_creates_stamp_is_adopted_as_kept_and_never_applied_again(self):
        flow = self.crashed("ours", adopted=lambda c, i, o: {"room_id": "made-before-the-crash"})
        record = flow.advance()
        step = record["steps"][0]
        self.assertEqual((step["state"], step["reason"]), ("kept", "adopted after an interrupted run"))
        self.assertNotIn("a.apply", self.calls)
        self.assertEqual((record["room_id"], step["applied"]), ("made-before-the-crash", {"room_id": "made-before-the-crash"}))

    def test_no_trace_means_apply_runs(self):
        flow = self.crashed("none")
        self.assertEqual(flow.advance()["steps"][0]["state"], "done")
        self.assertIn("a.apply", self.calls)

    def test_a_foreign_effect_fails_by_name_and_only_an_explicit_adopt_passes_it(self):
        flow = self.crashed("foreign")
        step = flow.advance()["steps"][0]
        self.assertEqual(step["state"], "failed")
        self.assertIn("not provably this create's", step["reason"])
        self.assertNotIn("a.apply", self.calls)
        flow.advance()                                         # the watch does not retry it
        self.assertEqual(self.steps(flow)["a"]["attempt"], 2)
        record = flow.advance(resume=True, adopt=True)
        self.assertEqual((record["steps"][0]["state"], record["steps"][0]["reason"]), ("kept", "adopted by an explicit Resume"))
        self.assertNotIn("a.apply", self.calls)


class Outcome(Base):
    def record(self, states, form=None, watch=None):
        return {"form": form or {}, "watch": watch,
                "steps": [{"step": name, "state": state} for name, state in states]}

    def test_the_outcome_is_computed_from_the_steps(self):
        out = create_flow.outcome
        self.assertEqual(out(self.record([("a", "done"), ("verify", "done")])), "green")
        self.assertEqual(out(self.record([("a", "kept"), ("b", "skipped"), ("verify", "kept")])), "green")
        self.assertEqual(out(self.record([("a", "done"), ("b", "failed"), ("verify", "pending")])), "failed")
        self.assertEqual(out(self.record([("a", "done"), ("verify", "pending")])), "running")
        self.assertEqual(out(self.record([("a", "done"), ("verify", "waiting")])), "waiting")
        self.assertEqual(out(self.record([("a", "done")])), "running")            # no verify step: never green

    def test_a_wait_is_paused_when_start_now_is_off_or_the_watch_ended_and_unknown_is_not_green(self):
        out = create_flow.outcome
        self.assertEqual(out(self.record([("a", "done"), ("verify", "waiting")], {"start_now": False})), "paused")
        self.assertEqual(out(self.record([("a", "done"), ("verify", "waiting")], {"start_now": "false"})), "paused")      # only a literal true starts
        self.assertEqual(out(self.record([("a", "done"), ("verify", "waiting")], watch={"state": "ended"})), "paused")
        self.assertEqual(out(self.record([("a", "waiting"), ("verify", "pending")])), "waiting")      # a wait holds the steps after it
        self.assertEqual(out(self.record([("a", "running"), ("verify", "pending")])), "running")

    def test_the_view_carries_no_form_intent_or_applied(self):
        flow = self.flow(Probe("a", self.calls), form={"display_name": "X", "project_dir": "C:/secret/path"})
        text = json.dumps(create_flow.view(flow.advance()))
        for word in ("C:/secret/path", "intent", "applied", '"form"'):
            self.assertNotIn(word, text)

    def test_the_store_refuses_a_create_id_that_is_not_32_hex_and_reads_a_missing_record_as_none(self):
        with self.assertRaises(StepError):
            self.store.load("../../x")
        self.assertIsNone(self.store.load("0" * 32))


class Words(Base):
    """P54-5: a waiting step's `since`, and the plain title, elapsed time and hint the view adds."""

    def setUp(self):
        super().setUp()
        self.now = [1000.0]
        patcher = mock.patch.object(create_flow.time, "time", lambda: self.now[0])
        patcher.start()
        self.addCleanup(patcher.stop)

    def waiting_flow(self, name="boot", reason=create_copy.BOOT_NOT_ISSUED):
        return self.flow(Probe(name, self.calls, verdict=lambda ctx, intent, applied, observed: waiting(reason)))

    def step(self, record, name="boot", now=None):
        return next(s for s in create_flow.view(record, now)["steps"] if s["step"] == name)

    def test_since_is_set_on_the_first_run_kept_across_re_runs_and_started_over_by_a_resume(self):
        flow = self.waiting_flow()
        self.assertEqual(flow.advance()["steps"][0]["since"], 1000.0)
        self.now[0] = 1100.0
        self.assertEqual(flow.advance()["steps"][0]["since"], 1000.0)          # the watch re-runs a waiting step: the wait did not start over
        self.now[0] = 1200.0
        self.assertEqual(flow.advance(resume=True)["steps"][0]["since"], 1200.0)

    def test_a_step_that_failed_starts_a_new_since_when_a_resume_runs_it_again(self):
        outcomes = iter([create_flow.failed("no"), waiting("again")])
        flow = self.flow(Probe("boot", self.calls, verdict=lambda *a: next(outcomes)))
        self.assertEqual(flow.advance()["steps"][0]["since"], 1000.0)
        self.now[0] = 1500.0
        self.assertEqual(flow.advance(resume=True)["steps"][0]["since"], 1500.0)

    def test_the_view_gives_a_waiting_boot_its_title_elapsed_seconds_and_the_usual_line_then_the_late_line_with_the_raw_reason_kept(self):
        record = self.waiting_flow().advance()
        young = self.step(record, now=1045.0)
        self.assertEqual((young["title"], young["elapsed_s"]), ("Waiting for the room to wake up", 45))
        self.assertEqual(young["hint"], "A new room usually takes several minutes.")
        self.assertEqual(young["reason"], create_copy.BOOT_NOT_ISSUED)
        late = self.step(record, now=1000.0 + create_copy.BOOT_LATE_S)
        self.assertIn("Taking longer than expected", late["hint"])
        self.assertIn("Resume", late["hint"])

    def test_a_boot_that_could_not_read_or_has_a_pair_that_is_not_valid_gets_no_starting_line(self):
        for reason in ("the link or credentials could not be read (OSError); the boot watcher is being armed",
                       "the credential pair is not valid and matching: delivery"):
            with self.subTest(reason=reason):
                step = self.step(self.waiting_flow(reason=reason).advance(), now=1010.0)
                self.assertIsNone(step["hint"])
                self.assertEqual(step["reason"], reason)

    def test_a_record_with_no_since_shows_no_elapsed_and_still_reads(self):
        record = self.waiting_flow().advance()
        del record["steps"][0]["since"]
        step = self.step(record, now=5000.0)
        self.assertIsNone(step["elapsed_s"])
        self.assertEqual(step["hint"], "A new room usually takes several minutes.")

    def test_a_step_that_is_not_waiting_has_words_but_no_elapsed_or_hint(self):
        record = self.flow(Probe("boot", self.calls)).advance()
        step = self.step(record, now=1500.0)
        self.assertEqual((step["state"], step["elapsed_s"], step["hint"]), ("done", None, None))
        self.assertTrue(step["title"] and step["blurb"])

    def test_seats_card_and_verify_name_what_they_wait_on_keep_the_reason_and_call_the_30_minutes_a_window_per_watch_with_no_time_left_promised(self):
        for name, subject in (("seats", "seats to finish booting"), ("card", "starter card"), ("verify", "final check")):
            with self.subTest(name=name):
                record = self.waiting_flow(name, "oc7 not booted").advance()
                hint = self.step(record, name, 1100.0)["hint"]
                self.assertIn(subject, hint)
                self.assertIn("oc7 not booted", hint)                  # the step's specific reason is in the line the banner prints
                self.assertIn("checks for up to 30 minutes at a time, and pauses sooner when it needs you", hint)
                self.assertIn("Resume continues it", hint)
                self.assertNotRegex(hint, r"remain|left|more minutes")
                self.assertEqual(hint, self.step(record, name, 1000.0 + 1790)["hint"])      # reached near the end of the window: the same words, no countdown
                record["watch"] = {"state": "ended"}
                paused = self.step(record, name, 1100.0)["hint"]            # an early end (a step that needs a person) reads true too: no elapsed time is claimed
                self.assertIn("watch on the whole setup has ended", paused)
                self.assertNotIn("30", paused)

    def test_guest_and_push_say_they_wait_for_the_person_only_on_a_person_wait_and_keep_the_reason(self):
        for name, reason in (("guest", "waiting for guest g1 to join: give it the join prompt"), ("push", "approval pending: tap, then Resume")):
            with self.subTest(name=name):
                step = self.step(self.waiting_flow(name, reason).advance(), name, 1100.0)
                self.assertEqual(step["hint"], f"Waiting for you: {reason}")
        broker = "the push is submitted and the broker has not finished it; it is not resubmitted"
        step = self.step(self.waiting_flow("push", broker).advance(), "push", 1100.0)
        self.assertEqual((step["hint"], step["reason"]), (None, broker))      # not on the person: the raw reason stands alone


class Watch(Base):
    def run_watch(self, flow, window_s=100, tick_s=10):
        """arm_watch with a fake clock: each sleep moves it, so the thread ends without waiting."""
        now, lines = [0.0], []

        def sleep(seconds):
            now[0] += seconds
        thread = create_flow.arm_watch(lambda create_id: flow, self.store, flow.create_id, say=lines.append, window_s=window_s, tick_s=tick_s,
                                       sleep=sleep, clock=lambda: now[0])
        thread.join(5)
        self.assertFalse(thread.is_alive())
        return lines

    def test_a_watch_advances_a_flow_that_waits_on_time_until_it_is_done(self):
        verdicts = iter([waiting("booting"), waiting("booting"), done()])
        flow = self.flow(Probe("a", self.calls, verdict=lambda *a: next(verdicts)), Probe("verify", self.calls))
        lines = self.run_watch(flow)
        self.assertEqual(create_flow.outcome(flow.record()), "green")
        self.assertIn("watch ended: green", lines[-1])

    def test_a_watch_that_outlives_its_window_records_it_and_the_flow_reads_paused_not_stalled(self):
        flow = self.flow(Probe("a", self.calls, verdict=lambda *a: waiting("never")), Probe("verify", self.calls))
        lines = self.run_watch(flow, window_s=30)
        record = flow.record()
        self.assertEqual((record["watch"]["state"], create_flow.outcome(record)), ("ended", "paused"))
        self.assertIn("Resume", record["watch"]["why"])
        self.assertIn("watch ended", lines[-1])

    def test_a_watch_stops_at_a_named_prompt_and_a_failed_step_and_never_retries_one(self):
        flow = self.flow(Probe("a", self.calls, verdict=lambda *a: waiting("the owner must answer", "ask 7")), Probe("verify", self.calls))
        self.run_watch(flow)
        self.assertIn("named prompt", flow.record()["watch"]["why"])
        bad_calls = []
        bad = self.flow(Probe("a", bad_calls, apply=lambda c, i: 1 / 0))
        self.run_watch(bad)
        self.assertEqual((bad.record()["watch"]["why"], bad_calls.count("a.apply")), ("failed", 1))

    def test_rearm_arms_only_flows_that_are_running_or_waiting(self):
        running = self.flow(Probe("a", self.calls), Probe("verify", self.calls))
        green = self.flow(Probe("a", self.calls), Probe("verify", self.calls))
        green.advance()
        failed_flow = self.flow(Probe("a", self.calls, apply=lambda c, i: 1 / 0))
        failed_flow.advance()
        armed = []
        with mock.patch.object(create_flow, "arm_watch", side_effect=lambda make, store, create_id, **kw: armed.append(create_id) or "t"):
            create_flow.rearm_all(lambda i: running, self.store, say=lambda t: None)
        self.assertEqual(armed, [running.create_id])


class ResumeFailed(Base):
    """orch 994833: a Resume of a failed step clears `applied` and keeps the intent, so the run reads back first and provenance decides."""

    def failing_once(self, **kwargs):
        verdicts = iter([create_flow.failed("not yet"), done({"ok": 1})])
        return self.flow(Probe("a", self.calls, verdict=lambda *a: next(verdicts), **kwargs))

    def test_a_resume_reads_back_first_and_applies_again_under_the_kept_intent_when_nothing_is_there(self):
        flow = self.failing_once()
        flow.advance()
        first = self.steps(flow)["a"]
        self.assertEqual((first["state"], first["applied"], first["attempt"]), ("failed", {"made": "a"}, 1))
        self.calls.clear()
        flow.advance(resume=True)
        self.assertEqual(self.calls, ["a.readback", "a.apply", "a.readback"])              # no prepare: the intent stayed; the readback came first
        self.assertEqual((self.steps(flow)["a"]["state"], self.steps(flow)["a"]["intent"]), ("done", {"id": "a"}))

    def test_the_watch_never_retries_the_failed_step_and_does_not_clear_its_applied(self):
        flow = self.failing_once()
        flow.advance()
        self.calls.clear()
        flow.advance()
        self.assertEqual((self.calls, self.steps(flow)["a"]["applied"]), ([], {"made": "a"}))

    def test_a_resume_adopts_an_effect_that_is_there_and_never_applies_it_twice(self):
        flow = self.failing_once(provenance="ours")
        flow.advance()
        self.calls.clear()
        flow.advance(resume=True)
        self.assertNotIn("a.apply", self.calls)
        self.assertEqual(self.steps(flow)["a"]["state"], "kept")

    def test_a_resume_that_finds_a_foreign_effect_fails_by_name_and_only_an_adopt_resume_passes(self):
        flow = self.failing_once(provenance="foreign")
        flow.advance()
        self.calls.clear()
        flow.advance(resume=True)
        step = self.steps(flow)["a"]
        self.assertEqual((step["state"], "a.apply" in self.calls), ("failed", False))
        self.assertIn("Resume with adopt", step["reason"])
        flow.advance(resume=True, adopt=True)
        self.assertEqual(self.steps(flow)["a"]["state"], "kept")

    def test_adopt_covers_only_the_first_step_a_resume_runs_so_a_later_foreign_effect_needs_its_own_adopt(self):
        verdicts = iter([create_flow.failed("not yet"), done({"ok": 1})])
        flow = self.flow(Probe("a", self.calls, provenance="foreign", verdict=lambda *a: next(verdicts)), Probe("b", self.calls, provenance="foreign"))
        flow.advance()
        record = flow.record()
        record["steps"][1]["intent"] = {"id": "b"}                    # b crashed after its intent: its effect is there and is not provably ours
        self.store.save(record)
        flow.advance(resume=True, adopt=True)
        steps = self.steps(flow)
        self.assertEqual((steps["a"]["state"], steps["b"]["state"]), ("kept", "failed"))
        self.assertIn("Resume with adopt", steps["b"]["reason"])
        flow.advance(resume=True, adopt=True)
        self.assertEqual(self.steps(flow)["b"]["state"], "kept")


class ResumeUpgrade(Base):
    """A Resume brings a record written before a step body existed up to the table's steps (revw 984994 condition 3)."""

    def old_flow(self):
        """A green record of check, task and verify, then the flow over a table that also has `boot`."""
        old = self.flow(Probe("check", self.calls), Probe("task", self.calls), Probe("verify", self.calls))
        self.assertEqual(create_flow.outcome(old.advance()), "green")
        self.calls.clear()
        table = {name: Probe(name, self.calls) for name in ("check", "task", "boot", "verify")}
        return create_flow.Flow(self.store, table, old.create_id)

    def test_a_resume_adds_the_missing_step_in_order_and_reruns_verify_so_an_old_green_does_not_stand(self):
        flow = self.old_flow()
        record = flow.advance(resume=True)
        self.assertEqual([s["step"] for s in record["steps"]], ["check", "task", "boot", "verify"])
        self.assertEqual(self.calls, ["boot.prepare", "boot.apply", "boot.readback", "verify.prepare", "verify.apply", "verify.readback"])
        self.assertEqual(create_flow.outcome(record), "green")

    def test_a_resume_that_adds_a_step_that_waits_leaves_the_flow_waiting_not_green(self):
        flow = self.old_flow()
        flow.steps["boot"]._verdict = lambda *a: waiting("not linked")
        record = flow.advance(resume=True)
        self.assertEqual([s["state"] for s in record["steps"]], ["done", "done", "waiting", "pending"])
        self.assertEqual(create_flow.outcome(record), "waiting")

    def test_the_watch_never_changes_a_records_shape_and_an_unknown_step_name_is_left_alone(self):
        flow = self.old_flow()
        flow.advance()
        self.assertEqual([s["step"] for s in flow.record()["steps"]], ["check", "task", "verify"])
        record = flow.record()
        legacy = create_flow._row("legacy")
        legacy["state"] = "done"
        record["steps"].insert(0, legacy)
        self.store.save(record)
        out = flow.advance(resume=True)
        self.assertEqual([s["step"] for s in out["steps"]], ["legacy", "check", "task", "boot", "verify"])

    def test_a_resume_clears_an_ended_watch_so_a_waiting_flow_reads_waiting_not_paused(self):
        flow = self.flow(Probe("a", self.calls, verdict=lambda *a: waiting("booting")), Probe("verify", self.calls))
        record = flow.advance()
        record["watch"] = dict(state="ended", why="window", ts=1)
        self.store.save(record)
        self.assertEqual(create_flow.outcome(flow.record()), "paused")
        again = flow.advance(resume=True)
        self.assertEqual((again["watch"], create_flow.outcome(again)), (None, "waiting"))


class Discard(Base):
    """P46-6 F5: a refused create's record goes only when it proves nothing happened; every other record stays for a Resume."""

    def refused(self, **over):
        """A saved record whose check step failed before anything ran, then `over` damages it one way: a record-level key, or step=<n> and state/intent/applied/echo."""
        record = create_flow.new_record(self.store, {"display_name": "X", "project_dir": "C:/p/x"}, ["check", "scaffold", "registry", "verify"])
        record["steps"][0].update(state="failed", reason="display_name must be 1-40 characters", echo={"status": 400}, attempt=1)
        for key, value in over.items():
            if key == "later":
                record["steps"][1].update(value)
            elif key == "check":
                record["steps"][0].update(value)
            else:
                record[key] = value
        self.store.save(record)
        return record

    def test_a_check_that_failed_with_nothing_started_removes_its_own_record_and_only_that_one(self):
        other = create_flow.new_record(self.store, {"display_name": "Y"}, ["check"])
        record = self.refused()
        self.assertTrue(self.store.discard_unstarted(record))
        self.assertIsNone(self.store.load(record["create_id"]))
        self.assertIsNotNone(self.store.load(other["create_id"]))

    def test_every_other_record_stays_for_a_resume(self):
        cases = {"a room id": dict(room_id="beta"), "the check step has an intent": dict(check={"intent": {"x": 1}}),
                 "the check step has an applied": dict(check={"applied": {"made": 1}}), "the check step is not failed": dict(check={"state": "waiting"}),
                 "a later step started": dict(later={"state": "running"}), "a later step has an intent": dict(later={"intent": {"x": 1}}),
                 "a later step has an applied": dict(later={"applied": {"made": 1}}), "a later step has an echo": dict(later={"echo": {"status": 409}}),
                 "a later step failed": dict(later={"state": "failed"})}
        for label, over in cases.items():
            with self.subTest(label):
                record = self.refused(**over)
                self.assertFalse(self.store.discard_unstarted(record))
                self.assertIsNotNone(self.store.load(record["create_id"]))

    def test_a_record_whose_first_step_is_not_check_stays(self):
        record = create_flow.new_record(self.store, {}, ["scaffold", "check"])
        record["steps"][0].update(state="failed")
        self.store.save(record)
        self.assertFalse(self.store.discard_unstarted(record))
        self.assertIsNotNone(self.store.load(record["create_id"]))

    def test_a_record_that_will_not_unlink_stays_and_the_answer_is_false_not_a_raise(self):
        record = self.refused()
        with mock.patch.object(pathlib.Path, "unlink", side_effect=PermissionError("held open")):
            self.assertFalse(self.store.discard_unstarted(record))
        self.assertIsNotNone(self.store.load(record["create_id"]))


class Hardening(Base):
    """The Fable findings QCA ruled to fix (986349 F3, F5, F6, F7)."""

    def test_a_refused_adoption_pins_nothing_and_the_next_resume_reads_back_again(self):
        flow = self.flow(Probe("a", self.calls, provenance="foreign", adopted=lambda c, i, o: {},
                               verdict=lambda c, i, applied, o: create_flow.failed("no row is provably this create's") if not applied else done()))
        record = flow.record()
        record["steps"][0].update(state="running", intent={"id": "a"}, attempt=1)
        self.store.save(record)
        out = flow.advance(resume=True, adopt=True)
        self.assertEqual((out["steps"][0]["state"], out["steps"][0]["applied"], out["room_id"]), ("failed", None, None))
        flow.steps["a"]._prov = "none"                         # the ambiguity is cleared: apply is reachable again
        self.assertEqual(flow.advance(resume=True)["steps"][0]["state"], "done")
        self.assertIn("a.apply", self.calls)

    def test_every_transition_replaces_the_echo_so_a_stale_status_never_survives(self):
        flow = self.flow(Probe("a", self.calls, apply=lambda c, i: (_ for _ in ()).throw(StepError(409, "named"))))
        self.assertEqual(flow.advance()["steps"][0]["echo"], dict(status=409))
        flow.steps["a"]._apply = lambda c, i: dict(made=1)
        flow.steps["a"]._verdict = lambda *a: waiting("booting")
        step = flow.advance(resume=True)["steps"][0]
        self.assertEqual((step["state"], step["echo"]), ("waiting", None))

    def test_rearm_names_a_malformed_record_and_still_arms_the_ones_after_it(self):
        good = self.flow(Probe("a", self.calls), Probe("verify", self.calls))
        bad = create_flow.new_record(self.store, {}, ["a"])
        bad["steps"][0].pop("state")
        self.store.save(bad)
        armed, lines = [], []
        with mock.patch.object(create_flow, "arm_watch", side_effect=lambda make, store, create_id, **kw: armed.append(create_id) or "t"):
            create_flow.rearm_all(lambda i: good, self.store, say=lines.append)
        self.assertEqual(armed, [good.create_id])
        self.assertTrue(any(bad["create_id"][:8] in line and "not re-armed" in line for line in lines))

    def test_a_held_open_record_is_retried_and_a_save_that_still_fails_ends_the_step_failed_by_name_with_the_id(self):
        flow = self.flow(Probe("a", self.calls))
        real = create_flow.jsonstore.write_atomic
        held = iter([PermissionError("open elsewhere"), PermissionError("open elsewhere")])

        def flaky(path, data):
            exc = next(held, None)
            if exc:
                raise exc
            return real(path, data)
        with mock.patch.object(create_flow.jsonstore, "write_atomic", flaky), mock.patch.object(create_flow.time, "sleep"):
            self.assertEqual(flow.advance()["steps"][0]["state"], "done")
        fresh = self.flow(Probe("a", self.calls))
        with mock.patch.object(create_flow.jsonstore, "write_atomic", side_effect=OSError("disk full")):
            record = flow.advance(resume=True)                  # nothing to run: the final save fails and is not a raise
            self.assertEqual(record["create_id"], flow.create_id)
            out = fresh.advance()                               # every save fails: the record is returned, the step is failed by name
        step = out["steps"][0]
        self.assertEqual(step["state"], "failed")
        self.assertIn(fresh.create_id, step["reason"])
        self.assertIn("last saved record is kept", step["reason"])

    def test_a_read_denied_once_is_retried_and_returns_the_record(self):
        record = create_flow.new_record(self.store, {}, ["a"])
        reads = [PermissionError("open elsewhere"), self.store.path(record["create_id"]).read_text(encoding="utf-8")]
        with mock.patch.object(pathlib.Path, "read_text", side_effect=reads), mock.patch.object(create_flow.time, "sleep") as slept:
            self.assertEqual(self.store.load(record["create_id"]), record)
        slept.assert_called_once_with(create_flow.SAVE_WAIT_S)


class Recent(Base):
    """P46-22: create_flow.recent, the strict newest-first listing behind the Steward's `creates` read."""

    FIELDS = {"create_id", "room_id", "project_dir", "outcome", "ts"}

    def put(self, create_id, ts, name=None, **over):
        """A record file written as is (Store.save would stamp ts itself), so a test picks the ts and can spoil any field."""
        record = {"create_id": create_id, "room_id": None, "form": {"display_name": "X", "project_dir": f"C:/p/{create_id[:4]}", "git_email": "x@y.z"},
                  "watch": None, "ts": ts, "steps": [{"step": "check", "state": "done", "reason": "SECRET-STEP-TEXT"}, {"step": "verify", "state": "pending"}]}
        record.update(over)
        folder = self.store.folder()
        folder.mkdir(parents=True, exist_ok=True)
        (folder / (name or f"{create_id}.json")).write_text(json.dumps(record), encoding="utf-8")

    def test_a_missing_folder_is_the_one_honest_empty_list(self):
        self.assertEqual(create_flow.recent(self.store), {"creates": [], "skipped": 0})

    def test_rows_are_newest_first_capped_at_twenty_with_exactly_the_five_fields_and_no_form_or_step_text(self):
        for n in range(25):
            self.put(f"{n:032x}", 1000 + n, room_id="alpha" if n % 2 else None)
        out = create_flow.recent(self.store)
        self.assertEqual((len(out["creates"]), out["skipped"]), (20, 0))
        self.assertEqual([row["ts"] for row in out["creates"]], list(range(1024, 1004, -1)))
        self.assertEqual(out["creates"][0], {"create_id": f"{24:032x}", "room_id": None, "project_dir": "C:/p/0000", "outcome": "running", "ts": 1024})
        self.assertTrue(all(set(row) == self.FIELDS for row in out["creates"]))
        self.assertNotIn("SECRET-STEP-TEXT", json.dumps(out))
        self.assertNotIn("x@y.z", json.dumps(out))
        self.assertEqual(len(create_flow.recent(self.store, limit=3)["creates"]), 3)

    def test_a_record_that_will_not_read_or_hold_its_shape_is_skipped_and_counted_never_listed_and_never_fatal(self):
        good = "a" * 32
        self.put(good, 5)
        folder = self.store.folder()
        (folder / f"{'1' * 32}.json").write_text("{not json", encoding="utf-8")                  # malformed JSON
        (folder / f"{'2' * 32}.json").write_text("[1, 2]", encoding="utf-8")                      # not an object
        (folder / f"{'3' * 32}.json").mkdir()                                                    # a folder in a record's name: unreadable
        self.put("4" * 32, 5, name=f"{'5' * 32}.json")                                           # the file's id is not the record's
        self.put("6" * 32, "soon")
        self.put("7" * 32, True)
        self.put("8" * 32, float("nan"))
        self.put("9" * 32, 5, room_id=7)
        self.put("b" * 32, 5, form={"project_dir": None})
        self.put("c" * 32, 5, form=None)
        self.put("d" * 32, 5, steps=[{"step": "check"}])                                         # a step with no state: outcome cannot read it
        record = json.loads((folder / f"{good}.json").read_text(encoding="utf-8"))
        del record["steps"]
        (folder / f"{'e' * 32}.json").write_text(json.dumps(record), encoding="utf-8")           # no steps list: Store.load answers None
        (folder / "notes.txt").write_text("x", encoding="utf-8")                                 # not a record file: not counted at all
        (folder / f"{good}.json.tmp").write_text("x", encoding="utf-8")
        out = create_flow.recent(self.store)
        self.assertEqual([row["create_id"] for row in out["creates"]], [good])
        self.assertEqual(out["skipped"], 12)

    def test_an_unreadable_records_folder_is_a_named_500_never_an_empty_list(self):
        blocker = self.store.folder().parent / "creates-is-a-file"
        blocker.parent.mkdir(parents=True, exist_ok=True)
        blocker.write_text("x", encoding="utf-8")
        with self.assertRaises(StepError) as caught:
            create_flow.recent(create_flow.Store(blocker))
        self.assertEqual(caught.exception.status, 500)
        self.assertIn("will not list", caught.exception.message)
        with mock.patch.object(pathlib.Path, "iterdir", side_effect=PermissionError("denied")), self.assertRaises(StepError) as caught:
            create_flow.recent(self.store)
        self.assertEqual((caught.exception.status, "PermissionError" in caught.exception.message), (500, True))


if __name__ == "__main__":
    unittest.main()
