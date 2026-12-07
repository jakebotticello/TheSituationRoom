"""The read-only log measurement (orch#163 step 1), against a temporary database. Never state\\room.db."""
import contextlib
import hashlib
import pathlib
import sqlite3
import tempfile
import unittest
from unittest import mock

from room import db, dbmeasure


class Measure(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = pathlib.Path(self._tmp.name) / "room.db"
        self.log = db.Log(self.path)
        dbmeasure._cache.clear()
        dbmeasure._failed.clear()
        self.addCleanup(dbmeasure._cache.clear)
        self.addCleanup(dbmeasure._failed.clear)

    def tearDown(self):
        self.log.close()
        self._tmp.cleanup()

    def fill(self):
        for i in range(3):
            self.log.append(frm="c1", to="oc", kind="say", body="hello", arc="A")
        for i in range(2):
            self.log.append(frm="room", to="room", kind="system", body="é" * 10, meta={"event": "delivered"})
        self.log.append(frm="room", to="room", kind="system", body="x", meta={"event": "boot"})

    def test_counts_bytes_and_bounds_per_event_and_kind(self):
        self.fill()
        out = dbmeasure.read(self.path)
        self.assertTrue(out["complete"])
        self.assertIsNone(out["error"])
        self.assertEqual((out["totals"]["rows"], out["totals"]["min_rowid"], out["totals"]["max_rowid"]), (6, 1, 6))
        by = {(g["event"], g["kind"]): g for g in out["by_event"]}
        self.assertEqual(set(by), {(None, "say"), ("delivered", "system"), ("boot", "system")})
        self.assertEqual((by[(None, "say")]["rows"], by[(None, "say")]["min_rowid"], by[(None, "say")]["max_rowid"]), (3, 1, 3))
        self.assertEqual(by[("delivered", "system")]["rows"], 2)
        self.assertEqual(sum(g["payload_bytes"] for g in out["by_event"]), out["totals"]["payload_bytes"])
        self.assertEqual(out["omitted"], {"groups": 0, "rows": 0, "payload_bytes": 0})
        self.assertEqual([g["payload_bytes"] for g in out["by_event"]],
                         sorted((g["payload_bytes"] for g in out["by_event"]), reverse=True), "heaviest first")

    def test_bytes_are_bytes_not_characters(self):
        self.log.append(frm="room", to="room", kind="system", body="é" * 100, meta={"event": "delivered"})
        row = dbmeasure.read(self.path)["by_event"][0]
        with contextlib.closing(sqlite3.connect(self.path)) as conn:
            cols = conn.execute("SELECT subject, body, to_json, refs_json, meta_json FROM events").fetchone()
        exact = sum(len(c.encode("utf-8")) for c in cols)
        self.assertGreater(exact, sum(len(c) for c in cols), "the row has multi-byte text, so bytes and characters differ")
        self.assertEqual(row["payload_bytes"], exact, "the sum is UTF-8 bytes, not characters")

    def test_file_metadata_and_side_table_counts_and_no_paths(self):
        self.fill()
        out = dbmeasure.read(self.path)
        self.assertEqual(out["file"]["db_bytes"], out["file"]["pages"] * out["file"]["page_size"])
        self.assertIn("freelist_pages", out["file"])
        self.assertIn("wal_bytes", out["file"])
        self.assertEqual(out["tables"]["jake_asks"], 0)
        self.assertEqual(out["tables"]["conv_index"], 0)
        self.assertNotIn(str(self.path.parent), repr(out), "the answer names no path")

    def test_it_changes_nothing_in_the_log(self):
        self.fill()
        self.log.close()
        digest = lambda: hashlib.sha256(self.path.read_bytes()).hexdigest()
        before = digest()
        out = dbmeasure.read(self.path)
        self.assertTrue(out["complete"])
        self.assertEqual(digest(), before)
        self.log = db.Log(self.path)

    def test_a_scan_past_its_deadline_is_named_aborted_and_is_not_cached(self):
        self.fill()
        with mock.patch.object(dbmeasure, "PROGRESS_EVERY", 1):
            out = dbmeasure.read(self.path, budget_s=-1)
        self.assertFalse(out["complete"])
        self.assertTrue(out["error"].startswith("deadline"), out["error"])
        self.assertNotIn(self.path, dbmeasure._cache)

    def test_after_an_aborted_scan_the_same_answer_is_served_through_a_cooldown_then_it_measures_again(self):
        self.fill()
        now = [1000.0]
        clock = lambda: now[0]
        with mock.patch.object(dbmeasure, "PROGRESS_EVERY", 1):
            first = dbmeasure.read(self.path, budget_s=-1, clock=clock)
        self.assertFalse(first["complete"])
        now[0] += 30
        with mock.patch.object(dbmeasure, "_scan") as scan:
            cooled = dbmeasure.read(self.path, clock=clock)
        scan.assert_not_called()
        self.assertFalse(cooled["complete"])
        self.assertEqual(cooled["cooling_down_s"], dbmeasure.COOLDOWN_S - 30)
        now[0] += dbmeasure.COOLDOWN_S
        again = dbmeasure.read(self.path, clock=clock)
        self.assertTrue(again["complete"], "past the cooldown it measures again")
        self.assertNotIn(self.path, dbmeasure._failed)

    def test_one_pass_over_events_and_the_totals_equal_every_group_with_the_omitted_tail(self):
        self.fill()
        real, seen = sqlite3.connect, []
        def spy(*a, **k):
            conn = real(*a, **k)
            conn.set_trace_callback(seen.append)
            return conn
        with mock.patch.object(dbmeasure.sqlite3, "connect", spy), mock.patch.object(dbmeasure, "TOP", 1):
            out = dbmeasure.read(self.path)
        self.assertEqual(len([s for s in seen if "FROM events" in s]), 1, "one statement reads events")
        self.assertEqual(len(out["by_event"]), 1)
        self.assertEqual(out["omitted"]["groups"], 2)
        self.assertEqual(out["totals"]["rows"], 6)
        self.assertEqual(out["totals"]["rows"], out["by_event"][0]["rows"] + out["omitted"]["rows"])
        self.assertEqual(out["totals"]["payload_bytes"], out["by_event"][0]["payload_bytes"] + out["omitted"]["payload_bytes"])
        self.assertEqual((out["totals"]["min_rowid"], out["totals"]["max_rowid"]), (1, 6))

    def test_an_empty_log_has_zero_totals_and_no_rowid_bounds(self):
        out = dbmeasure.read(self.path)
        self.assertTrue(out["complete"])
        self.assertEqual(out["totals"], {"rows": 0, "payload_bytes": 0, "min_rowid": None, "max_rowid": None})

    def test_the_scan_closes_its_connection_so_the_wal_is_not_held(self):
        self.fill()
        real, opened = sqlite3.connect, []
        def spy(*a, **k):
            conn = real(*a, **k)
            opened.append(conn)
            return conn
        with mock.patch.object(dbmeasure.sqlite3, "connect", spy):
            dbmeasure.read(self.path)
        self.assertEqual(len(opened), 1)
        with self.assertRaises(sqlite3.ProgrammingError):
            opened[0].execute("SELECT 1")                      # closed

    def test_a_finished_answer_is_served_again_and_says_how_old_it_is(self):
        self.fill()
        ticks = iter(range(0, 1000, 10))
        clock = lambda: float(next(ticks))
        with mock.patch.object(dbmeasure, "_scan", wraps=dbmeasure._scan) as scan:
            first = dbmeasure.read(self.path, clock=clock)
            second = dbmeasure.read(self.path, clock=clock)
        self.assertEqual(scan.call_count, 1)
        self.assertEqual(first["age_s"], 0.0)
        self.assertGreater(second["age_s"], 0)
        self.assertEqual(second["totals"], first["totals"])

    def test_a_second_scan_while_one_runs_is_refused_by_name(self):
        with dbmeasure._lock:
            with self.assertRaisesRegex(dbmeasure.Busy, "already running"):
                dbmeasure.read(self.path)

    def test_a_file_that_is_not_there_is_an_error_not_a_crash(self):
        out = dbmeasure.read(pathlib.Path(self._tmp.name) / "nope.db")
        self.assertFalse(out["complete"])
        self.assertTrue(out["error"].startswith("open:"), out["error"])
        self.assertFalse((pathlib.Path(self._tmp.name) / "nope.db").exists(), "a read-only open creates nothing")


if __name__ == "__main__":
    unittest.main()
