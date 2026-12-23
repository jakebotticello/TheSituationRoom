"""Agent Hours: terminal events, boot replay, the boot checkpoint, and room-arc identity persistence."""
import contextlib
import io
import pathlib
import tempfile
import unittest
from unittest.mock import patch

from room import agenthours, arcid, db, jsonstore, roomconfig


class _Store:
    def upsert_event(self, event):
        pass


class AgentHours(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = pathlib.Path(self.tmp.name)
        self.log = db.Log(root / "room.db")
        self.addCleanup(self.log.close)
        self.path = root / "arc_identity.json"
        self.store = _Store()
        times = iter(f"2026-01-01T{hour:02d}:00:00Z" for hour in range(12))
        clock = patch.object(db, "utc_now", side_effect=lambda: next(times))
        clock.start()
        self.addCleanup(clock.stop)
        cfg = roomconfig.RoomConfig(chairs={"cc1": roomconfig.Chair(vendor="claude"),
                                          "cx1": roomconfig.Chair(vendor="codex")})
        current = roomconfig.current
        roomconfig.current = lambda: cfg
        self.addCleanup(setattr, roomconfig, "current", current)

    def event(self, chair, name, generation, **meta):
        return db.record(self.log, self.store, frm="room", to=[chair], kind="system", arc="HARNESS_tsar",
                         body=name, meta={"chair": chair, "event": name, "generation": generation, **meta})

    def test_seed_replay_and_future_end_credit_once(self):
        self.event("cc1", "spawn", 1, action="spawn")
        self.event("cc1", "occupant_vacated", 1)
        self.event("cx1", "spawn", 1, action="spawn")
        agenthours.Tracker(self.log, self.path)
        totals = arcid.load(self.path)["HARNESS_tsar"]["agent_hours"]
        self.assertEqual(totals["claude"], 1)
        self.assertEqual(totals["codex"], 0)
        cursor = arcid.load(self.path)["HARNESS_tsar"]["agent_hours_cursor"]
        second = agenthours.Tracker(self.log, self.path)
        self.assertEqual(arcid.load(self.path)["HARNESS_tsar"]["agent_hours"], totals)
        self.assertEqual(arcid.load(self.path)["HARNESS_tsar"]["agent_hours_cursor"], cursor)
        second.record(self.store, chair="cx1", event="occupant_vacated", body="ended",
                      arc="HARNESS_tsar", generation=1)
        ended = arcid.load(self.path)["HARNESS_tsar"]
        self.assertEqual(ended["agent_hours"]["codex"], 1)
        self.assertGreater(ended["agent_hours_cursor"], cursor)
        third = agenthours.Tracker(self.log, self.path)
        self.assertEqual(arcid.load(self.path)["HARNESS_tsar"]["agent_hours"], ended["agent_hours"])
        self.assertEqual(third.totals["HARNESS_tsar"], ended["agent_hours"])

    def test_fresh_spawn_closes_predecessor_resume_does_not(self):
        tracker = agenthours.Tracker(self.log, self.path)
        tracker.record(self.store, chair="cc1", event="spawn", body="up", arc="HARNESS_tsar",
                       generation=1, action="spawn")
        tracker.record(self.store, chair="cc1", event="spawn", body="resume", arc="HARNESS_tsar",
                       generation=1, action="resume")
        self.assertEqual(tracker.totals.get("HARNESS_tsar", {})["claude"], 0)
        tracker.record(self.store, chair="cc1", event="spawn", body="replacement", arc="HARNESS_tsar",
                       generation=2, action="spawn", predecessor=1)
        hours = arcid.load(self.path)["HARNESS_tsar"]["agent_hours"]["claude"]
        self.assertEqual(hours, 2, "resume keeps the generation's original start")
        tracker.record(self.store, chair="cc1", event="occupant_vacated", body="late", arc="HARNESS_tsar",
                       generation=1)
        self.assertEqual(arcid.load(self.path)["HARNESS_tsar"]["agent_hours"]["claude"], hours)

    def test_cross_vendor_swap_bills_the_predecessor_to_its_own_vendor(self):
        """P37-7 R32: the registry already names the successor's vendor at a swap; the spawn row's stamp bills each generation."""
        for chair, stamp in (("cc1", "claude"), ("cc1", "codex")):     # the registry (cc1 = claude) is wrong for the second
            self.event(chair, "spawn", 1 if stamp == "claude" else 2, action="spawn", vendor=stamp,
                       **({"predecessor": 1} if stamp == "codex" else {}))
        self.event("cc1", "occupant_vacated", 2)
        # hour 0 spawn g1 (claude), hour 1 spawn g2 (codex) ends g1: 1h claude; hour 2 g2 vacated: 1h codex
        live = agenthours.Tracker(self.log, self.path)
        self.assertEqual((live.totals["HARNESS_tsar"]["claude"], live.totals["HARNESS_tsar"]["codex"]), (1, 1))
        # the same history through the live path
        fresh = pathlib.Path(self.tmp.name) / "arc2.json"
        log2 = db.Log(pathlib.Path(self.tmp.name) / "room2.db")
        self.addCleanup(log2.close)
        tracker = agenthours.Tracker(log2, fresh)
        tracker.record(self.store, chair="cc1", event="spawn", body="up", arc="A", generation=1, action="spawn", vendor="claude")
        tracker.record(self.store, chair="cc1", event="spawn", body="swap", arc="A", generation=2, action="spawn",
                       vendor="codex", predecessor=1)
        tracker.record(self.store, chair="cc1", event="occupant_vacated", body="end", arc="A", generation=2)
        self.assertEqual((tracker.totals["A"]["claude"], tracker.totals["A"]["codex"]), (1, 1))

    def test_an_untagged_spawn_row_falls_back_to_the_current_vendor(self):
        self.event("cc1", "spawn", 1, action="spawn")
        self.event("cc1", "occupant_vacated", 1)
        self.assertEqual(agenthours.Tracker(self.log, self.path).totals["HARNESS_tsar"]["claude"], 1)

    def test_identity_edit_preserves_counters(self):
        agenthours.Tracker(self.log, self.path)
        with patch.object(arcid, "PATH", self.path):
            arcid.set_identity("HARNESS_tsar", project_name="The Situation Room")
        self.assertEqual(arcid.load(self.path)["HARNESS_tsar"]["agent_hours"],
                         {"claude": 0.0, "codex": 0.0})

    def test_restart_replays_end_appended_before_counter_write(self):
        self.event("cc1", "spawn", 1, action="spawn")
        agenthours.Tracker(self.log, self.path)
        self.event("cc1", "occupant_vacated", 1)
        agenthours.Tracker(self.log, self.path)
        self.assertEqual(arcid.load(self.path)["HARNESS_tsar"]["agent_hours"]["claude"], 1)
        agenthours.Tracker(self.log, self.path)
        self.assertEqual(arcid.load(self.path)["HARNESS_tsar"]["agent_hours"]["claude"], 1)

    def test_handoff_activation_ends_predecessor_and_candidate_failure_ends_candidate(self):
        tracker = agenthours.Tracker(self.log, self.path)
        tracker.record(self.store, chair="cc1", event="spawn", body="up", arc="HARNESS_tsar",
                       generation=1, action="spawn")
        tracker.record(self.store, chair="cc1", event="occupant_candidate", body="candidate", arc="HARNESS_tsar",
                       generation=2, predecessor=1)
        tracker.record(self.store, chair="cc1", event="occupant_candidate_failed", body="failed",
                       arc="HARNESS_tsar", generation=2)
        self.assertEqual(tracker.totals["HARNESS_tsar"]["claude"], 1)
        tracker.record(self.store, chair="cc1", event="occupant_candidate", body="successor", arc="HARNESS_tsar",
                       generation=3, predecessor=1)
        tracker.record(self.store, chair="cc1", event="occupant_activated", body="active", arc="HARNESS_tsar",
                       generation=3, predecessor=1)
        self.assertEqual(tracker.totals["HARNESS_tsar"]["claude"], 5)

    # P54-3: work hours, the elapsed time of finished turns.
    HOUR = 3_600_000

    def work(self):
        return arcid.load(self.path)["HARNESS_tsar"]

    def receipt(self, *rows):
        return self.event("cc1", "usage_receipt", 1, rows=list(rows))

    def test_a_finished_codex_turn_credits_codex_and_a_started_one_credits_nothing(self):
        self.event("cx1", "turn", 1, status="inProgress", duration_ms=None)
        self.event("cx1", "turn", 1, status="inProgress", duration_ms=5 * self.HOUR)    # not terminal, whatever it carries
        self.event("cx1", "turn", 1, status="completed", duration_ms=self.HOUR // 2)
        self.event("cx1", "turn", 1, status="interrupted", duration_ms=self.HOUR // 2)
        tracker = agenthours.Tracker(self.log, self.path)
        self.assertEqual(tracker.work["HARNESS_tsar"], {"claude": 0.0, "codex": 1.0})
        self.assertEqual(self.work()["work_hours"], {"claude": 0.0, "codex": 1.0})

    def test_a_claude_turn_row_credits_claude_and_a_mod_receipt_turn_row_credits_nothing(self):
        """P54-3c: the daemon's `claude_turn` row is the Claude source. The room-receipts mod's turn rows credit nothing, so a
        seat that had the mod on is counted once (the red control: the old build credited every one of these)."""
        self.event("cc1", "claude_turn", 1, turn=3, duration_ms=self.HOUR)
        self.event("cc1", "claude_turn", 1, turn=4)                                             # no duration
        self.receipt({"key": "a", "kind": "turn", "duration_ms": self.HOUR},
                     {"key": "b", "kind": "turn", "agent_id": None, "duration_ms": 9 * self.HOUR},
                     {"key": "c", "kind": "turn", "duration_ms": 9 * self.HOUR, "source": "reviewer"})
        tracker = agenthours.Tracker(self.log, self.path)
        self.assertEqual(tracker.work["HARNESS_tsar"], {"claude": 1.0, "codex": 0.0})

    def test_a_claude_turn_the_tracker_records_is_credited_at_once_and_not_again_by_catch_up(self):
        tracker = agenthours.Tracker(self.log, self.path)
        tracker.record(self.store, chair="cc1", event="claude_turn", body="cc1 turn finished", arc="HARNESS_tsar",
                       turn=2, duration_ms=self.HOUR)
        self.assertEqual(tracker.work["HARNESS_tsar"]["claude"], 1.0)
        tracker.catch_up()
        self.assertEqual(tracker.work["HARNESS_tsar"]["claude"], 1.0)
        self.assertEqual(self.work()["work_hours"]["claude"], 1.0)

    def test_a_duration_outside_zero_to_the_bound_credits_nothing(self):
        top = agenthours.MAX_TURN_MS
        for bad in (-1, float("nan"), float("inf"), "5", True, None, [1], {}, top + 1, 1e300, 10 ** 400):
            self.assertIsNone(agenthours._ms(bad), repr(bad))
        self.assertEqual((agenthours._ms(0), agenthours._ms(2.5), agenthours._ms(top)), (0, 2.5, top))
        self.event("cx1", "turn", 1, status="completed", duration_ms=-5)
        self.event("cx1", "turn", 1, status="completed", duration_ms="5")
        self.event("cc1", "claude_turn", 1, duration_ms=-1)
        tracker = agenthours.Tracker(self.log, self.path)
        self.assertEqual(tracker.work["HARNESS_tsar"], {"claude": 0.0, "codex": 0.0})

    def test_a_huge_logged_duration_credits_nothing_and_wedges_neither_boot_nor_catch_up(self):
        """A 400-digit int raised OverflowError out of the old validator before the cursor moved, so every boot and every
        catch_up pass died on the same row. Now it is refused like any bad figure and the rows after it still credit."""
        self.event("cx1", "turn", 1, status="completed", duration_ms=10 ** 400)
        tracker = agenthours.Tracker(self.log, self.path)
        self.event("cx1", "turn", 1, status="completed", duration_ms=10 ** 400)
        self.event("cx1", "turn", 1, status="completed", duration_ms=self.HOUR)
        tracker.catch_up()
        self.assertEqual(tracker.work["HARNESS_tsar"]["codex"], 1.0)
        self.assertEqual(agenthours.Tracker(self.log, self.path).work["HARNESS_tsar"]["codex"], 1.0)

    def test_a_replay_credits_nothing_twice_and_a_crash_before_the_write_credits_once(self):
        self.event("cx1", "turn", 1, status="completed", duration_ms=self.HOUR)
        agenthours.Tracker(self.log, self.path)
        again = agenthours.Tracker(self.log, self.path)
        self.assertEqual(again.work["HARNESS_tsar"]["codex"], 1.0)
        self.assertEqual(self.work()["work_hours"]["codex"], 1.0)
        # the file written BEFORE a later turn: the next boot credits that turn, once
        self.event("cx1", "turn", 1, status="completed", duration_ms=self.HOUR)
        self.assertEqual(agenthours.Tracker(self.log, self.path).work["HARNESS_tsar"]["codex"], 2.0)
        self.assertEqual(agenthours.Tracker(self.log, self.path).work["HARNESS_tsar"]["codex"], 2.0)

    def test_work_cursor_is_apart_from_the_tenure_cursor(self):
        """A record written by the old build has agent_hours_cursor at the head and no work cursor: the boot scan must still
        credit the whole log, or the card would start from zero and say 'since' a date it does not cover."""
        self.event("cx1", "turn", 1, status="completed", duration_ms=self.HOUR)
        jsonstore.write_atomic(self.path, {"HARNESS_tsar": {"agent_hours": {"claude": 7, "codex": 7},
                                                                  "agent_hours_cursor": self.log.head()}})
        tracker = agenthours.Tracker(self.log, self.path)
        self.assertEqual(tracker.work["HARNESS_tsar"]["codex"], 1.0)
        self.assertEqual(tracker.totals["HARNESS_tsar"], {"claude": 7.0, "codex": 7.0}, "tenure totals are left as they were")

    def test_catch_up_credits_only_new_rows_and_never_reads_a_quiet_tail_twice(self):
        tracker = agenthours.Tracker(self.log, self.path)
        self.assertEqual(tracker.scanned, self.log.head())
        self.event("cx1", "turn", 1, status="completed", duration_ms=self.HOUR)
        self.event("cc1", "spawn", 1, action="spawn")                                 # a row catch_up reads and ignores
        tracker.catch_up()
        self.assertEqual(self.work()["work_hours"]["codex"], 1.0)
        self.assertEqual(tracker.scanned, self.log.head())
        calls = []
        real = self.log.hour_events
        with patch.object(self.log, "hour_events", side_effect=lambda *a: calls.append(a) or real(*a)):
            tracker.catch_up()                                                        # nothing new: no query at all
        self.assertEqual(calls, [])
        self.event("cc1", "spawn", 2, action="spawn")                                 # new but not a turn: read once, credits nothing
        with patch.object(self.log, "hour_events", side_effect=lambda *a: calls.append(a) or real(*a)):
            tracker.catch_up()
            tracker.catch_up()
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0], (tracker.scanned - 1, tracker.scanned))
        self.assertEqual(self.work()["work_hours"]["codex"], 1.0)
        # a restart over the same log and file lands on the same figure
        self.assertEqual(agenthours.Tracker(self.log, self.path).work["HARNESS_tsar"]["codex"], 1.0)

    def test_work_hours_survive_an_identity_edit_and_stay_off_the_card(self):
        self.event("cx1", "turn", 1, status="completed", duration_ms=self.HOUR)
        agenthours.Tracker(self.log, self.path)
        with patch.object(arcid, "PATH", self.path):
            arcid.set_identity("HARNESS_tsar", project_name="The Situation Room")
        kept = self.work()
        self.assertEqual((kept["work_hours"]["codex"], kept["work_hours_cursor"]), (1.0, self.log.head()))
        card = arcid.annotate([{"arc": "HARNESS_tsar"}], self.path)[0]
        self.assertNotIn("work_hours", card)
        self.assertNotIn("work_hours_cursor", card)

    def checkpoint(self, path=None):
        path = path or self.path
        return path.with_name(path.stem + "_hours_checkpoint.json")

    def boot(self, path=None):
        """-> (the tracker, the rowid its boot scan read after, what it printed)"""
        real, calls, out = self.log.hour_events, [], io.StringIO()
        with patch.object(self.log, "hour_events", side_effect=lambda *a: calls.append(a) or real(*a)):
            with contextlib.redirect_stdout(out):
                tracker = agenthours.Tracker(self.log, path or self.path)
        return tracker, calls[0][0], out.getvalue()

    @staticmethod
    def state(t):
        return t.starts, t.vendors, t.closed, t.totals, t.cursors, t.work, t.work_cursors, t.scanned

    def test_a_resumed_fold_equals_a_full_scan_at_every_split(self):
        self.event("cc1", "spawn", 1, action="spawn", vendor="claude")
        self.event("cx1", "spawn", 1, action="spawn", vendor="codex")
        self.event("cx1", "turn", 1, status="completed", duration_ms=self.HOUR)
        self.event("cc1", "spawn", 2, action="spawn", vendor="codex", predecessor=1)
        self.event("cc1", "claude_turn", 1, duration_ms=self.HOUR)       # a late row re-adds the ended generation's start
        self.event("cc1", "handoff_lease_granted", 1)                    # and only `closed` stops a second credit
        self.event("cx1", "spawn", 1, action="resume")
        self.event("cc1", "spawn", 3, action="spawn", vendor="claude")   # no predecessor: the newest live one below it
        self.event("cx1", "occupant_candidate_failed", 1)
        self.event("cc1", "occupant_activated", 4, predecessor=3)
        self.event("cc1", "occupant_vacated", 4)
        self.event("cx1", "spawn", 2, action="spawn", vendor="codex")    # still live at the end, with its stamp
        root, head = self.path.parent, self.log.head()
        full = self.boot(root / "full.json")[0]
        self.assertTrue(full.closed and full.vendors and full.totals["HARNESS_tsar"]["codex"], "a history that exercises both")
        for split in range(head + 1):
            with self.subTest(split=split):
                path = root / f"split{split}.json"
                with patch.object(self.log, "head", return_value=split):
                    self.boot(path)
                resumed, after, printed = self.boot(path)
                self.assertEqual((after, printed), (split, ""))
                self.assertEqual(self.state(resumed), self.state(full))

    def test_rows_after_the_checkpoint_replay_once_when_the_daemon_dies(self):
        self.event("cc1", "spawn", 1, action="spawn")
        first = self.boot()[0]
        scanned = self.log.head()
        first.record(self.store, chair="cc1", event="occupant_vacated", body="ended", arc="HARNESS_tsar", generation=1)
        self.event("cx1", "turn", 1, status="completed", duration_ms=self.HOUR)       # written, never caught up
        again, after, _ = self.boot()                                                 # no checkpoint since the first boot
        self.assertEqual(after, scanned)
        self.assertEqual((again.totals["HARNESS_tsar"]["claude"], again.work["HARNESS_tsar"]["codex"]), (1, 1))

    def test_a_crash_between_the_totals_and_the_checkpoint_cannot_count_a_row_twice(self):
        self.event("cc1", "spawn", 1, action="spawn")
        self.boot()
        scanned = self.log.head()
        self.event("cc1", "occupant_vacated", 1)
        self.event("cx1", "turn", 1, status="completed", duration_ms=self.HOUR)
        with patch.object(agenthours, "write_checkpoint", side_effect=OSError("died here")):
            printed = self.boot()[2]                                  # totals saved, checkpoint still the older one
        self.assertIn("was not written", printed)
        again, after, _ = self.boot()                                 # replays those rows over totals that hold them
        self.assertEqual(after, scanned)
        self.assertEqual((again.totals["HARNESS_tsar"]["claude"], again.work["HARNESS_tsar"]["codex"]), (1, 1))

    def test_a_checkpoint_that_cannot_be_trusted_means_a_loud_full_scan(self):
        self.event("cc1", "spawn", 1, action="spawn")
        self.event("cc1", "occupant_vacated", 1)
        self.boot()
        good = jsonstore.load(self.checkpoint())
        self.assertEqual(good["scanned"], self.log.head())
        broken = {
            "missing": lambda: self.checkpoint().unlink(),
            "corrupt": lambda: self.checkpoint().write_text("{", encoding="utf-8"),
            "unknown key": lambda: jsonstore.write_atomic(self.checkpoint(), dict(good, extra=1)),
            "old version": lambda: jsonstore.write_atomic(self.checkpoint(), dict(good, version=0)),
            "bad row": lambda: jsonstore.write_atomic(self.checkpoint(), dict(good, starts=[["a"]])),
            "past the head": lambda: jsonstore.write_atomic(self.checkpoint(), dict(good, scanned=good["scanned"] + 99)),
            "arc record lost": lambda: self.path.unlink(),
        }
        for name, break_it in broken.items():
            with self.subTest(name):
                break_it()
                tracker, after, printed = self.boot()
                self.assertEqual(after, 0)
                self.assertIn("scanning the whole log", printed)
                self.assertEqual(tracker.totals["HARNESS_tsar"]["claude"], 1)
                self.assertEqual(self.boot()[1:], (self.log.head(), ""), "the full scan left a usable checkpoint")

    def test_a_stop_row_that_names_no_generation_does_not_block_the_checkpoint(self):
        self.event("cx1", "boot_resume_failed", None)
        printed = self.boot()[2]
        self.assertNotIn("was not written", printed)
        self.assertEqual(self.boot()[1:], (self.log.head(), ""), "the next boot resumes from the checkpoint")

    def test_the_writer_echoes_what_it_stored_and_refuses_an_unknown_key_by_name(self):
        self.event("cc1", "spawn", 1, action="spawn")
        self.boot()
        good = jsonstore.load(self.checkpoint())
        self.assertEqual(agenthours.write_checkpoint(self.checkpoint(), good), good)
        with self.assertRaisesRegex(ValueError, "extra"):
            agenthours.write_checkpoint(self.checkpoint(), dict(good, extra=1))
        self.assertEqual(jsonstore.load(self.checkpoint()), good)


if __name__ == "__main__":
    unittest.main()
